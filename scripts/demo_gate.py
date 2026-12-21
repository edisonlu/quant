"""Cross-process interlock for the legacy owner's shared OKX demo account."""
from contextlib import contextmanager
import json
import os
import threading
import uuid
from fastapi import HTTPException
from scripts.active_paper import ROOT

DEMO = ROOT/"okx.json"
_mutex = threading.Lock()


@contextmanager
def gate(owner=True):
    if not owner or not ROOT.exists():
        yield
        return
    with _mutex, (ROOT/"account.lock").open("a") as lock:
        if os.name=="posix":
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def ensure_free(owner, coins=None):
    if not owner or not DEMO.exists():
        return
    try:
        rows = json.loads(DEMO.read_text(encoding="utf8"))["coins"]
        for coin in (coins or rows):
            if coin in rows and rows[coin].get("tx"):
                raise HTTPException(409, f"{coin} 正由 AI 模拟交易占用，待订单及持仓对账完成后再操作")
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        raise HTTPException(409,"无法确认 AI 模拟持仓，请先对账") from None


def reserve_regular(coin):
    """Persist until the exchange order reaches a terminal state, even across crashes."""
    ROOT.mkdir(parents=True,exist_ok=True)
    with gate():
        ensure_free(True,[coin])
        path = ROOT/f"ordinary-{coin}-{uuid.uuid4().hex}.pending"
        path.touch(exist_ok=False)
        return path

