"""AI demo universe. The historical 3-coin paper ledger remains independent."""
import json
import math
from pathlib import Path

COINS = ("BTC","ETH","SOL","XRP","DOGE","BNB","LINK","AVAX","SUI","ADA")
CONFIG = Path(__file__).resolve().parents[1]/"output/ai_active/pool.json"
SLOTS = 3
SLOT = 400.
DAILY = 36
MIN_VOLUME = 10_000_000
MAX_SPREAD = .001


def validate(values):
    if not isinstance(values,list) or not values or any(v not in COINS for v in values):
        raise ValueError("请至少选择一个支持的币种")
    return [c for c in COINS if c in values]


def enabled():
    try:
        return validate(json.loads(CONFIG.read_text(encoding="utf8")))
    except FileNotFoundError:
        return list(COINS)
    except (ValueError,OSError):
        return []  # keep reconciliation alive while blocking new orders


def liquidity_issue(quote):
    try:
        bid,ask,last,volume=(float(quote[k]) for k in ("bidPx","askPx","last","volCcy24h"))
        if all(math.isfinite(v) and v>0 for v in (bid,ask,last,volume)) and ask>=bid:
            if ask-bid > MAX_SPREAD*(bid+ask)/2:
                return "买卖价差过大"
            if last*volume<MIN_VOLUME:
                return "成交额不足"
            return ""
    except (TypeError,KeyError,ValueError):
        pass
    return "报价数据缺失"


def ready(quote):
    return not liquidity_issue(quote)


def used(book,day):
    return sum(r["calls"] for r in book["coins"].values() if r["day"]==day)


def reserved(row):
    return bool(row.get("tx") or row.get("pos"))


def capacity(book):
    rows=book["coins"].values()
    count=sum(reserved(r) for r in rows)
    # Each cash value is a reference for one coin's P&L, not separate capital.
    equity=SLOTS*SLOT+sum(r["cash"]-SLOT for r in rows)
    return 0. if count>=SLOTS else max(0.,min(SLOT,equity-count*SLOT))
