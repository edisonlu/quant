"""Trading desk overview, demo process controls, log telemetry, and SQLite fills blotter endpoints."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import Field
import requests

from config_store import resolve_proxy_url
from fills_db import FillsDB
from fills_db import backfill_fills_from_logs
from pods_store import detect_pod_conflicts
from pods_store import load_pods_config
from pods_store import read_all_pod_ledgers
from users_store import UserRecord
from web import platform_hub as hub
from web import state as st
from scripts import active_paper, review_models, review_store, coin_pool
from scripts.demo_gate import DEMO
import sqlite3
from scripts import review_view, flow_view, trade_funnel
from web import active_overview
from scripts import market_review
from fastapi import Request
from starlette.concurrency import run_in_threadpool
from web.reconciliation import compare_positions

router = APIRouter()

_HTTP_SESSION = requests.Session()
_TICKER_CACHE: dict[str, Any] = {"ts": 0.0, "data": {}}
_TICKER_LOCK = threading.Lock()
_OKX_BAL_CACHE: dict[int, dict[str, Any]] = {}
_OKX_BAL_LOCK = threading.Lock()
_TZ_BJ = timezone(timedelta(hours=8))
_FUNDING_LOGGER = logging.getLogger("quant_lab.funding_sync")

_BAL_RE = re.compile(
    r"AccountBalance\(total=([0-9_.]+)\s+([A-Z]+),\s+locked=([0-9_.]+)\s+[A-Z]+,\s+free=([0-9_.]+)\s+[A-Z]+\)"
)
_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"DC=\[([0-9.]+),([0-9.]+)\]\s+\|\s+EMA=([0-9.]+)\s+\|\s+ER=([0-9.]+)\s+\|\s+"
    r"pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_FLIP_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"EMA=([0-9.]+)\s+\|\s+body_atr=([0-9.]+)\s+\|\s+streak=([0-9]+)\s+\|\s+"
    r"pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_GRID_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"EMA=([0-9.]+)\s+\|\s+ER=([0-9.]+)\s+\|\s+step=([0-9.]+)%\s+\|\s+"
    r"grid=([A-Z]+)\((\d+)/(\d+)\)\s+\|\s+pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+(.+)$"
)
_RULE_BAR_CLOSE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+BarClose\s+close=([0-9.]+)\s+\|\s+"
    r"ATR=([0-9.]+)\s+\|\s+SL=([^\s|]+)\s+\|\s+"
    r"pos=([A-Z]+)\s+\|\s+eq=([0-9.]+)\s+\|\s+([^|]+?)(?:\s*\|\s*detail=(.+))?$"
)
_POD_FILL_TELEM_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+Fill\s+(BUY|SELL)\s+qty=([0-9.]+)\s+@\s+([0-9.]+)\s*\|\s*"
    r"pod_qty=([+-]?[0-9.]+)\s*\|\s*pod_eq=([+-]?[0-9.]+)\s+USDT"
)
_POD_WARMUP_DONE_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+Historical warmup finished\s*\((.+)\)"
)
_POD_LEDGER_READY_RE = re.compile(
    r"\[(?:([^|\]]+)\|)?([A-Z0-9\-]+\.OKX)\]\s+Pod ledger ready:\s*qty=([+-]?[0-9.]+),\s*entry=([^,\s]+),\s*trades=(\d+)"
)
_TS_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z\s+\[([A-Z]+)\]\s+([^:]+):\s+(.*)$")


def _fmt_telem_px(px: float) -> str:
    val = abs(float(px))
    if val >= 1000.0:
        return f"{px:.1f}"
    if val >= 10.0:
        return f"{px:.2f}"
    return f"{px:.4f}"


def _format_pod_label(pod_id: str, inst_id: str, pod_meta_map: dict[str, dict[str, str]]) -> str:
    meta = pod_meta_map.get(pod_id or "")
    if meta:
        label = str(meta.get("label") or "").strip()
        if label:
            return label
    if inst_id:
        return inst_id.replace("-USDT-SWAP.OKX", "").replace(".OKX", "")
    return pod_id or "-"


def _translate_bar_action(action: str) -> tuple[str, str]:
    """Translate raw engine BarClose action token into (Chinese label, event level)."""
    act = str(action or "").strip()
    if not act or act == "HOLD":
        return "收线观望", "INFO"
    if act.startswith("WARMUP_HTF("):
        inner = act[len("WARMUP_HTF("):-1]
        return f"高周期预热({inner})", "INFO"
    if act.startswith("WARMUP("):
        inner = act[len("WARMUP("):-1]
        return f"K线预热({inner})", "INFO"
    if act.startswith("COOLDOWN("):
        inner = act[len("COOLDOWN("):-1]
        return f"冷却期(余{inner}根)", "INFO"
    if act == "HALTED_TODAY":
        return "当日已熔断暂停", "WARN"
    if act == "SKIP_SMALL_QTY":
        return "信号达标但低于最小下单量", "WARN"
    if act.startswith("OPEN_BUY"):
        return "触发开多", "SIGNAL"
    if act.startswith("OPEN_SHORT") or act.startswith("OPEN_SELL"):
        return "触发开空", "SIGNAL"
    if act == "ADD_BUY":
        return "动量增强加多", "SIGNAL"
    if act == "ADD_SELL":
        return "动量增强加空", "SIGNAL"
    if act == "REDUCE_LONG":
        return "动量减弱减多", "SIGNAL"
    if act == "REDUCE_SHORT":
        return "动量减弱减空", "SIGNAL"
    if act == "SIGNAL_EXIT":
        return "动量转平/反转平仓", "SIGNAL"
    if act == "STOP_LOSS":
        return "触发日线止损", "SIGNAL"
    if act == "DIF_EXIT":
        return "DIF过零离场", "SIGNAL"
    if act.startswith("TP_SUBMITTED("):
        return act.replace("TP_SUBMITTED", "止盈单已提交", 1), "SIGNAL"
    if act.startswith("TP_SKIPPED("):
        return act.replace("TP_SKIPPED", "已跳过止盈下单", 1), "WARN"
    if act.startswith("TP_PARTIAL("):
        inner = act[len("TP_PARTIAL("):-1]
        return f"分批止盈({inner})", "SIGNAL"
    if act.startswith("TP_FULL("):
        inner = act[len("TP_FULL("):-1]
        return f"全平止盈({inner})", "SIGNAL"
    if act == "TP_BB_MID":
        return "回归布林中轨止盈", "SIGNAL"
    if act == "TIME_STOP":
        return "超时平仓", "SIGNAL"
    if act == "REGIME_FLIP_CLOSE":
        return "宏观趋势反转平仓", "SIGNAL"
    if act == "REVERSE_CLOSE":
        return "反向信号平仓", "SIGNAL"
    if act in ("TRIGGERED_SL", "SL") or "止损" in act or "止盈" in act:
        return act, "SIGNAL"
    if act.startswith(("ENTRY_", "FLIP_", "EXIT_", "STOP_", "TP_", "CLOSE_")):
        return act, "SIGNAL"
    return act, "INFO"


class DemoStartPayload(BaseModel):
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    risk: float = Field(default=0.006, gt=0.0, le=0.05)
    max_leverage: float = Field(default=0.80, gt=0.0, le=3.0)
    donchian: int = Field(default=25, ge=5, le=100)
    er: float = Field(default=0.28, ge=0.0, le=1.0)
    trail: float = Field(default=3.0, gt=0.5, le=10.0)
    daily_loss_limit: float = Field(default=0.0, ge=0.0, le=0.5)
    margin_mode: Literal["cross", "isolated"] = "cross"
    region: Literal["global", "eea", "us"] = "global"
    close_on_stop: bool = False


@router.get("/api/demo/status")
def api_demo_status(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).status()


@router.post("/api/demo/check")
async def api_demo_check(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    mgr = st.get_proc_mgr(ws)

    def _run_check() -> dict[str, Any]:
        env = mgr.build_child_env()
        proc = subprocess.run(
            [sys.executable, str(st.ROOT_DIR / "run_okx_demo.py"), "--check"],
            cwd=str(st.ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return {"exit_code": proc.returncode, "output": st.ANSI_RE.sub("", output).strip()}

    return await asyncio.to_thread(_run_check)


@router.post("/api/demo/start")
def api_demo_start(
    payload: DemoStartPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).start(payload)


@router.post("/api/demo/stop")
def api_demo_stop(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).stop_all()


@router.get("/api/demo/logs")
def api_demo_logs(
    pod_id: str | None = None,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, list[str]]:
    return {"lines": st.get_proc_mgr(st.tenant_ws(user)).logs(pod_id=pod_id)}


def _fetch_okx_swap_tickers(coins: list[str]) -> dict[str, dict[str, float]]:
    """Fetch public OKX SWAP tickers in one batch HTTP call with 2s cache."""
    now = time.time()
    wanted_coins = {c.upper() for c in coins if c.strip()}
    with _TICKER_LOCK:
        cached = dict(_TICKER_CACHE["data"])
        if now - float(_TICKER_CACHE["ts"]) < 2.0 and wanted_coins.issubset(cached):
            return {c: cached[c] for c in wanted_coins if c in cached}

    proxy, _ = resolve_proxy_url()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    wanted_insts = {f"{c}-USDT-SWAP": c for c in wanted_coins}
    out: dict[str, dict[str, float]] = {}
    try:
        r = _HTTP_SESSION.get(
            "https://www.okx.com/api/v5/market/tickers",
            params={"instType": "SWAP"},
            proxies=proxies,
            timeout=3.5,
        )
        if r.status_code == 200:
            for row in r.json().get("data") or []:
                inst_id = row.get("instId")
                coin = wanted_insts.get(inst_id)
                if not coin:
                    continue
                last_px = float(row.get("last") or 0.0)
                open_24h = float(row.get("open24h") or 0.0)
                high_24h = float(row.get("high24h") or 0.0)
                low_24h = float(row.get("low24h") or 0.0)
                chg_pct = ((last_px / open_24h - 1.0) * 100.0) if open_24h > 0 else 0.0
                out[coin] = {
                    "last": last_px,
                    "open_24h": open_24h,
                    "high_24h": high_24h,
                    "low_24h": low_24h,
                    "change_24h_pct": round(chg_pct, 2),
                }
    except Exception:
        pass

    if out:
        with _TICKER_LOCK:
            merged = dict(_TICKER_CACHE["data"])
            merged.update(out)
            _TICKER_CACHE["ts"] = now
            _TICKER_CACHE["data"] = merged
        return out
    with _TICKER_LOCK:
        return {c: _TICKER_CACHE["data"][c] for c in wanted_coins if c in _TICKER_CACHE["data"]}


def _fetch_okx_usdt_balance(user_id: int) -> dict[str, float] | None:
    """Fetch live OKX Demo USDT equity/available/frozen breakdown with 8s per-user cache."""
    now = time.time()
    with _OKX_BAL_LOCK:
        entry = _OKX_BAL_CACHE.get(user_id)
        if entry and (now - float(entry.get("ts") or 0.0)) < 8.0:
            return dict(entry["data"])

    out: dict[str, float] | None = None
    try:
        res = st.okx_demo_signed_request(
            user_id,
            "GET",
            "/api/v5/account/balance?ccy=USDT",
            None,
            timeout=6.0,
        )
        for row in res.get("data") or []:
            for det in row.get("details") or []:
                if str(det.get("ccy") or "").upper() != "USDT":
                    continue
                eq = float(det.get("eq") or 0.0)
                free = float(det.get("availBal") or 0.0)
                raw_frozen = det.get("frozenBal")
                frozen = float(raw_frozen) if raw_frozen not in (None, "") else max(0.0, eq - free)
                ord_frozen = float(det.get("ordFrozen") or 0.0)
                upl = float(det.get("upl") or 0.0)
                out = {
                    "equity": eq,
                    "free": free,
                    "frozen": frozen,
                    "ord_frozen": ord_frozen,
                    "upl": upl,
                }
                break
            if out is not None:
                break
    except Exception:
        out = None

    if out is not None:
        with _OKX_BAL_LOCK:
            _OKX_BAL_CACHE[user_id] = {"ts": now, "data": dict(out)}
        return out

    with _OKX_BAL_LOCK:
        entry = _OKX_BAL_CACHE.get(user_id)
        if entry and (now - float(entry.get("ts") or 0.0)) < 60.0:
            return dict(entry["data"])
    return None


def _utc_str_to_bj(ts_iso: str) -> str:
    try:
        dt = datetime.strptime(ts_iso, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(_TZ_BJ).strftime("%m-%d %H:%M:%S")
    except Exception:
        return ts_iso


def _tail_file_lines(path: Path, max_bytes: int = 2_500_000, max_lines: int = 4500) -> list[str]:
    """Read only the trailing bytes of a log file so multi-hour history stays bounded and fast."""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            else:
                f.seek(0)
            chunk = f.read()
        return chunk.decode("utf-8", errors="replace").splitlines()[-max_lines:]
    except OSError:
        return []


def _collect_console_lines(
    logs_dir: Path,
    include_legacy_console: bool = False,
) -> list[tuple[str, str]]:
    """Collect recent cleaned log lines across per-pod console logs and optional legacy console log."""
    collected: list[tuple[str, str]] = []
    seen_files: set[Path] = set()

    if logs_dir.exists():
        for lp in sorted(logs_dir.glob("pod_*_console.log")):
            seen_files.add(lp.resolve())
            pod_hint = lp.stem.removeprefix("pod_").removesuffix("_console")
            for line in _tail_file_lines(lp):
                collected.append((pod_hint, st.ANSI_RE.sub("", line)))

    if include_legacy_console and st.CONSOLE_LOG_PATH.exists() and st.CONSOLE_LOG_PATH.resolve() not in seen_files:
        for line in _tail_file_lines(st.CONSOLE_LOG_PATH):
            collected.append(("", st.ANSI_RE.sub("", line)))

    return collected


def _parse_console_telemetry(
    logs_dir: Path,
    pod_tf_map: dict[str, str] | None = None,
    include_legacy_console: bool = False,
    pod_meta_map: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, dict[str, float]], list[dict[str, str]], dict[str, dict[str, Any]]]:
    """Parse latest OKX balances, chronological structured events, and latest BarClose snapshots."""
    tagged_lines = _collect_console_lines(logs_dir, include_legacy_console=include_legacy_console)
    tf_map = pod_tf_map or {}
    meta_map = pod_meta_map or {}

    balances: dict[str, dict[str, float]] = {}
    latest_bal_ts = ""
    raw_events: list[dict[str, str]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()
    latest_bar_eval: dict[str, dict[str, Any]] = {}
    latest_bar_ts: dict[str, str] = {}
    seen_port_warn = False

    for pod_hint, line in tagged_lines:
        m_ts = _TS_PREFIX_RE.match(line)
        if not m_ts:
            if line.startswith("[SYSTEM]"):
                ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                title = line.replace("[SYSTEM]", "").strip()
                k = (ts_iso, "SYSTEM", title)
                if k not in seen_event_keys:
                    seen_event_keys.add(k)
                    raw_events.append(
                        {
                            "_ts": ts_iso,
                            "ts_bj": _utc_str_to_bj(ts_iso),
                            "level": "INFO",
                            "tag": "SYSTEM",
                            "title": title,
                            "detail": "",
                            "pod_id": pod_hint,
                        }
                    )
            continue

        ts_iso = m_ts.group(1)
        lvl = m_ts.group(2)
        src = m_ts.group(3)
        msg = m_ts.group(4)

        if "Updated AccountState(" in line:
            if ts_iso >= latest_bal_ts:
                latest_bal_ts = ts_iso
                for m_bal in _BAL_RE.finditer(line):
                    tot = float(m_bal.group(1).replace("_", ""))
                    ccy = m_bal.group(2)
                    locked = float(m_bal.group(3).replace("_", ""))
                    free = float(m_bal.group(4).replace("_", ""))
                    balances[ccy] = {"total": tot, "locked": locked, "free": free}
            continue

        if "code='64010'" in msg:
            if seen_port_warn:
                continue
            seen_port_warn = True
            k = (ts_iso, "OKX", "64010")
            if k not in seen_event_keys:
                seen_event_keys.add(k)
                raw_events.append(
                    {
                        "_ts": ts_iso,
                        "ts_bj": _utc_str_to_bj(ts_iso),
                        "level": "WARN",
                        "tag": "OKX",
                        "title": "OKX WebSocket 8443 端口迁移提醒（不影响运行）",
                        "detail": "NautilusTrader 默认使用 8443 端口，当前连接正常。",
                        "pod_id": pod_hint,
                    }
                )
            continue

        def _push_event(
            level: str,
            tag: str,
            title: str,
            detail: str,
            pod_id: str = "",
            pod_label: str = "",
            action_cn: str = "",
        ) -> None:
            pid = pod_id or pod_hint
            k = (ts_iso, pid, tag, title)
            if k in seen_event_keys:
                return
            seen_event_keys.add(k)
            raw_events.append(
                {
                    "_ts": ts_iso,
                    "ts_bj": _utc_str_to_bj(ts_iso),
                    "level": level,
                    "tag": tag,
                    "title": title,
                    "detail": detail,
                    "pod_id": pid,
                    "pod_label": pod_label or _format_pod_label(pid, "", meta_map),
                    "action_cn": action_cn,
                }
            )

        m_bc = _BAR_CLOSE_RE.search(msg)
        if m_bc:
            pod_id, inst_id = m_bc.group(1) or pod_hint, m_bc.group(2)
            act_raw = m_bc.group(10).strip()
            act_cn, ev_level = _translate_bar_action(act_raw)
            pod_lbl = _format_pod_label(pod_id, inst_id, meta_map)
            close_v = float(m_bc.group(3))
            dc_lo = float(m_bc.group(4))
            dc_hi = float(m_bc.group(5))
            ema_v = float(m_bc.group(6))
            er_v = float(m_bc.group(7))
            detail_txt = f"唐奇安通道[{_fmt_telem_px(dc_lo)}~{_fmt_telem_px(dc_hi)}] · EMA={_fmt_telem_px(ema_v)} · 效率比ER={er_v:.2f}"
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": close_v,
                "dc_lower": dc_lo,
                "dc_upper": dc_hi,
                "ema": ema_v,
                "er": er_v,
                "pos": m_bc.group(8),
                "eq": float(m_bc.group(9)),
                "action": act_raw,
                "action_cn": act_cn,
                "detail": detail_txt,
                "summary": detail_txt,
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                ev_level,
                ev_tag,
                f"{pod_lbl} · 收盘 {_fmt_telem_px(close_v)}",
                detail_txt,
                pod_id=pod_id,
                pod_label=pod_lbl,
                action_cn=act_cn,
            )
            continue

        m_flip = _FLIP_BAR_CLOSE_RE.search(msg)
        if m_flip:
            pod_id, inst_id = m_flip.group(1) or pod_hint, m_flip.group(2)
            act_raw = m_flip.group(9).strip()
            act_cn, ev_level = _translate_bar_action(act_raw)
            pod_lbl = _format_pod_label(pod_id, inst_id, meta_map)
            close_v = float(m_flip.group(3))
            ema_v = float(m_flip.group(4))
            body_atr_v = float(m_flip.group(5))
            streak_v = int(m_flip.group(6))
            detail_txt = f"EMA={_fmt_telem_px(ema_v)} · 实体={body_atr_v:.2f}ATR · 连根={streak_v}"
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": close_v,
                "ema": ema_v,
                "body_atr": body_atr_v,
                "streak": streak_v,
                "summary": detail_txt,
                "detail": detail_txt,
                "pos": m_flip.group(7),
                "eq": float(m_flip.group(8)),
                "action": act_raw,
                "action_cn": act_cn,
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                ev_level,
                ev_tag,
                f"{pod_lbl} · 收盘 {_fmt_telem_px(close_v)}",
                detail_txt,
                pod_id=pod_id,
                pod_label=pod_lbl,
                action_cn=act_cn,
            )
            continue

        m_grid = _GRID_BAR_CLOSE_RE.search(msg)
        if m_grid:
            pod_id, inst_id = m_grid.group(1) or pod_hint, m_grid.group(2)
            act_raw = m_grid.group(12).strip()
            act_cn, ev_level = _translate_bar_action(act_raw)
            pod_lbl = _format_pod_label(pod_id, inst_id, meta_map)
            close_v = float(m_grid.group(3))
            ema_v = float(m_grid.group(4))
            er_v = float(m_grid.group(5))
            step_pct = float(m_grid.group(6))
            dir_str = m_grid.group(7)
            dir_cn = "做多" if dir_str == "LONG" else ("做空" if dir_str == "SHORT" else dir_str)
            filled_n = int(m_grid.group(8))
            total_n = int(m_grid.group(9))
            detail_txt = f"{dir_cn}网格 {filled_n}/{total_n}格 · 间距 {step_pct:.2f}% · ER={er_v:.2f}"
            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": close_v,
                "ema": ema_v,
                "er": er_v,
                "step_pct": step_pct,
                "summary": detail_txt,
                "detail": detail_txt,
                "pos": m_grid.group(10),
                "eq": float(m_grid.group(11)),
                "action": act_raw,
                "action_cn": act_cn,
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                ev_level,
                ev_tag,
                f"{pod_lbl} · 收盘 {_fmt_telem_px(close_v)}",
                detail_txt,
                pod_id=pod_id,
                pod_label=pod_lbl,
                action_cn=act_cn,
            )
            continue

        m_rule = _RULE_BAR_CLOSE_RE.search(msg)
        if m_rule:
            pod_id, inst_id = m_rule.group(1) or pod_hint, m_rule.group(2)
            pod_lbl = _format_pod_label(pod_id, inst_id, meta_map)
            close_v = float(m_rule.group(3))
            atr_v = float(m_rule.group(4))
            sl_s = m_rule.group(5)
            pos_raw = m_rule.group(6)
            act_raw = m_rule.group(8).strip()
            detail_raw = (m_rule.group(9) or "").strip()
            act_cn, ev_level = _translate_bar_action(act_raw)
            if detail_raw:
                detail_txt = detail_raw
            elif sl_s != "-" and pos_raw != "FLAT":
                detail_txt = f"当前止损 {sl_s} · ATR={_fmt_telem_px(atr_v)}"
            elif act_raw.startswith("WARMUP"):
                detail_txt = "正在补充历史K线数据"
            else:
                detail_txt = "当前空仓观望，等待条件触发"

            bar_info = {
                "ts_bj": _utc_str_to_bj(ts_iso),
                "pod_id": pod_id,
                "instrument_id": inst_id,
                "close": close_v,
                "atr": atr_v,
                "sl": sl_s,
                "summary": detail_txt,
                "detail": detail_txt,
                "pos": pos_raw,
                "eq": float(m_rule.group(7)),
                "action": act_raw,
                "action_cn": act_cn,
            }
            for k_eval in ([f"{pod_id}::{inst_id}"] if pod_id else []) + [inst_id]:
                if ts_iso >= latest_bar_ts.get(k_eval, ""):
                    latest_bar_ts[k_eval] = ts_iso
                    latest_bar_eval[k_eval] = bar_info
            tf_label = tf_map.get(pod_id, "")
            ev_tag = f"{tf_label}判定" if tf_label else "收线判定"
            _push_event(
                ev_level,
                ev_tag,
                f"{pod_lbl} · 收盘 {_fmt_telem_px(close_v)}",
                detail_txt,
                pod_id=pod_id,
                pod_label=pod_lbl,
                action_cn=act_cn,
            )
            continue

        m_fill = _POD_FILL_TELEM_RE.search(msg)
        if m_fill:
            pod_id = m_fill.group(1) or pod_hint
            inst_id = m_fill.group(2)
            pod_lbl = _format_pod_label(pod_id, inst_id, meta_map)
            side_cn = "买入" if m_fill.group(3) == "BUY" else "卖出"
            qty_s = m_fill.group(4)
            px_v = float(m_fill.group(5))
            pos_after_s = m_fill.group(6)
            eq_s = m_fill.group(7)
            _push_event(
                "FILL",
                "成交",
                f"{pod_lbl} · 成交 {side_cn} {qty_s} 张 @ {_fmt_telem_px(px_v)}",
                f"成交后持仓 {pos_after_s} 张 · 本仓权益 {eq_s} U",
                pod_id=pod_id,
                pod_label=pod_lbl,
            )
        elif "Fill " in msg and "pod_qty=" in msg:
            _push_event("FILL", "成交", msg, "")
        elif "Grid entry filled" in msg or "Grid TP filled" in msg:
            _push_event("FILL", "网格", msg, "")
        elif "Grid initialized:" in msg or "Grid reset" in msg:
            _push_event("SIGNAL", "网格", msg, "")
        elif "Submitting " in msg:
            continue
        elif "trailing stop triggered" in msg or "TP/SL triggered" in msg:
            continue
        elif "OrderRejected(" in msg or "OrderDenied(" in msg or "OrderRejected:" in msg or "OrderDenied:" in msg:
            pod_lbl = _format_pod_label(pod_hint, "", meta_map)
            _push_event("ERROR", "拒单", f"{pod_lbl} · 下单被交易所拒绝", msg)
        elif "Cannot open NETTING position" in msg and "from reduce-only fill" in msg:
            continue
        elif "Daily loss limit hit" in msg or lvl == "ERROR":
            pod_lbl = _format_pod_label(pod_hint, "", meta_map)
            _push_event("ERROR", "告警", f"{pod_lbl} · 运行异常提醒", msg)
        elif _POD_WARMUP_DONE_RE.search(msg):
            m_wd = _POD_WARMUP_DONE_RE.search(msg)
            pid = (m_wd.group(1) if m_wd else "") or pod_hint
            inst_id = m_wd.group(2) if m_wd else ""
            pod_lbl = _format_pod_label(pid, inst_id, meta_map)
            _push_event("INFO", "预热", f"{pod_lbl} · 历史K线预热完成", m_wd.group(3) if m_wd else "", pod_id=pid, pod_label=pod_lbl)
        elif "Reconciliation for OKX succeeded" in msg:
            pod_lbl = _format_pod_label(pod_hint, "", meta_map)
            _push_event("INFO", "对账", f"{pod_lbl} · OKX 账户与持仓同步完成", "")
        elif _POD_LEDGER_READY_RE.search(msg):
            m_lr = _POD_LEDGER_READY_RE.search(msg)
            pid = (m_lr.group(1) if m_lr else "") or pod_hint
            inst_id = m_lr.group(2) if m_lr else ""
            pod_lbl = _format_pod_label(pid, inst_id, meta_map)
            qty_s = m_lr.group(3) if m_lr else "0"
            tr_s = m_lr.group(5) if m_lr else "0"
            _push_event("INFO", "账本", f"{pod_lbl} · 账本状态已恢复", f"当前持仓 {qty_s} 张 · 历史成交 {tr_s} 笔", pod_id=pid, pod_label=pod_lbl)
        elif "启动独立仓节点" in msg or "进程已退出" in msg:
            pod_lbl = _format_pod_label(pod_hint, "", meta_map)
            _push_event("INFO", "节点", f"{pod_lbl} · {msg}", "")

    raw_events.sort(key=lambda e: e["_ts"], reverse=True)
    cleaned_events = [{k: v for k, v in e.items() if k != "_ts"} for e in raw_events[:200]]
    return balances, cleaned_events, latest_bar_eval


@router.get("/api/desk/positions/check")
def api_check_positions(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    """One account snapshot per check, independent of the 3-second overview refresh."""
    ws = st.tenant_ws(user)
    if not st.users_db.get_masked_credentials(user.id)["all_configured"]:
        return {"status": "unconfigured", "rows": []}
    try:
        result = st.okx_demo_signed_request(
            user.id, "GET", "/api/v5/account/positions?instType=SWAP", timeout=6.0,
        )
    except HTTPException as exc:
        raise HTTPException(502, "未能读取 OKX 持仓，请稍后重新核对") from exc
    cfg = load_pods_config(ws.pods_path, create_if_missing=False)
    ledger = read_all_pod_ledgers(ws.state_dir)
    ai, totals, notice = {}, None, None
    owner = user.is_legacy_owner and getattr(user,"role",None)=="admin"
    if owner:
        from web.reconciliation import ai_snapshot
        try:
            key = st.users_db.get_raw_credentials(user.id)["api_key"]
            if not key:
                raise ValueError("missing key")
            book = json.loads(DEMO.read_text(encoding="utf8"))
            ai, totals = ai_snapshot(book,
                                     hashlib.sha256(key.encode()).hexdigest(),int(time.time()))
            try:
                from web.desk_history import archive
                totals["points"] = archive(st.ROOT_DIR / "state/ai_history.sqlite3", book)
            except Exception:
                totals["points"] = None
        except (OSError,ValueError,KeyError,TypeError,AttributeError,ArithmeticError):
            notice = "AI 账本缺失、过期或账户不匹配，来源待核实"
    try:
        rows = compare_positions(cfg, ledger, result, ai)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    indexes = {r["instrument"]:r for r in rows}
    for remote in result["data"]:
        line = indexes.get(remote["instId"])
        if line and line["okx"] and float(remote["pos"]):
            line.setdefault("positions",[]).append({key:remote.get(key) for key in
                ("pos","lever","avgPx","markPx","upl","margin","mgnMode","posSide")})
    for inst,item in ai.items():
        indexes[inst]["ai"] = {k:v for k,v in item.items() if k not in ("qty","issue")}
    for line in rows:
        if notice and "仅交易所有仓" in line["issues"]:
            line["issues"].remove("仅交易所有仓")
            line["issues"].append("来源待核实")
    perf = None
    try:
        from web.desk_history import performance
        running = st.get_proc_mgr(ws).status().get("pods") or {}
        active = [p.pod_id for p in cfg.pods if p.enabled or (running.get(p.pod_id) or {}).get("running")]
        path = st.ROOT_DIR/"state/ai_history.sqlite3" if totals and totals.get("points") is not None else None
        perf = performance(ws.fills_db_path, active, path)
    except Exception:
        import logging
        logging.exception("desk performance unavailable")
    count = sum(bool(row["issues"]) for row in rows)
    return {"status": "attention" if count else ("unknown" if notice else "matched"), "issue_count": count,
            "performance":perf,"ai_summary":totals,"message":notice,"owner":owner,
            "checked_at": datetime.now(timezone.utc).isoformat(), "rows": rows}


def paper_snapshot():
    """Shared public-price experiment. Never read tenant or exchange balances."""
    try:
        data = json.loads((st.OUTPUT_DIR / "momentum/d5_paper.json").read_text(encoding="utf8"))
        return dict(asof=data["asof"], equity=float(data["equity"]),
                    positions={c:float(data["coins"][c]["qty"]) for c in ("BTC","ETH","SOL")})
    except (OSError, ValueError, KeyError, TypeError):
        return None


class ReviewProvider(BaseModel):
    provider: Literal["off","openai","gemini","deepseek","qwen","compatible"]


@router.get("/api/admin/d5-provider")
def provider_settings(_admin: UserRecord = Depends(st.require_admin)):
    return {"provider":review_models.selection()}


@router.put("/api/admin/d5-provider")
def set_provider(payload: ReviewProvider, _admin: UserRecord = Depends(st.require_admin)):
    with review_store.LOCK:
        try:
            review_models.select(payload.provider)
        except ValueError:
            raise HTTPException(409,"请刷新页面后使用模型管理") from None
    return {"provider":payload.provider}


class ModelSettings(BaseModel):
    provider: Literal["openai","gemini","deepseek","qwen","compatible"]
    enabled: bool
    revision: str = ""
    model: str = Field(max_length=120)
    key: str = Field(default="",max_length=512,repr=False)
    clear: bool = False
    workspace: str = Field(default="",pattern=r"^[a-zA-Z0-9-]{0,63}$")
    region: Literal["ap-southeast-1","cn-beijing"] = "ap-southeast-1"


@router.get("/api/admin/d5-models")
def get_models(_admin: UserRecord = Depends(st.require_admin)):
    try:
        return review_store.summary(review_store.read())
    except (OSError,ValueError,TypeError,AttributeError):
        raise HTTPException(503,"无法读取模型配置，请检查服务器") from None


@router.put("/api/admin/d5-models")
@router.post("/api/admin/d5-models/test")
@router.post("/api/admin/d5-models/list")
async def change_models(request: Request, _admin: UserRecord = Depends(st.require_admin)):
    # Do not echo validation inputs containing credentials in a 422 response.
    if request.headers.get("content-type","").split(";")[0].strip()!="application/json":
        raise HTTPException(415,"需要 JSON 请求")
    try:
        form = ModelSettings.model_validate_json(await request.body())
        if request.url.path.endswith("/list"):
            try:
                return await run_in_threadpool(review_store.catalog,form)
            except (ValueError,TypeError,KeyError,IndexError,AttributeError):
                raise HTTPException(400,"请检查 API Key 和服务配置。若服务未提供列表，可手动输入模型 ID。") from None
        return await run_in_threadpool(review_store.configure,form,request.method=="POST")
    except requests.HTTPError as exc:
        raise HTTPException(502,f"模型服务返回 HTTP {exc.response.status_code}，请核对密钥、权限和额度") from None
    except requests.RequestException:
        raise HTTPException(502,"模型服务连接失败或超时") from None
    except RuntimeError:
        raise HTTPException(409,"配置已被更新，请刷新后再试") from None
    except (ValueError,TypeError,KeyError,IndexError,AttributeError):
        raise HTTPException(400,"请检查密钥、模型名称和服务配置，确保模型支持 JSON 输出") from None
    except OSError:
        raise HTTPException(503,"无法读写模型配置或加密密钥") from None


_analysis_lock = threading.Lock()


class AnalysisRequest(BaseModel):
    coin: Literal["BTC","ETH","SOL"]


class ManualExit(BaseModel):
    coin: str = Field(pattern="^[A-Z0-9]{1,20}$")
    signal: int
    opened: int


@router.post("/api/admin/active-paper/exit")
def manual_exit(req: ManualExit, user: UserRecord = Depends(st.require_admin)):
    if not user.is_legacy_owner:
        raise HTTPException(403,"仅初始管理员可操作")
    result=api_check_positions(user)
    for row in result["rows"]:
        if row["instrument"]!=req.coin+"-USDT-SWAP" or row["issues"] or not row.get("positions"):
            continue
        ai=row.get("ai") or {}
        if ai.get("version")=="V4" and ai.get("signal")==req.signal and ai.get("opened")==req.opened:
            path=DEMO.parent/f"manual-{req.coin}-{req.opened}.json"
            try:
                with path.open("x") as f:
                    json.dump(dict(signal=req.signal,expires=int(time.time())+120),f)
            except FileExistsError:
                raise HTTPException(409,"该仓位已有请求，请刷新核对")
            return {"queued":True}
    raise HTTPException(409,"持仓已变化或对账未通过，请刷新")


class ActiveSwitch(BaseModel):
    paused: bool


@router.get("/api/admin/active-paper")
def active_snapshot(_admin: UserRecord = Depends(st.require_admin)):
    if not _admin.is_legacy_owner:
        raise HTTPException(403,"仅初始管理员可访问模拟账户")
    try:
        book = json.loads(DEMO.read_text(encoding="utf8")) if DEMO.exists() else {}
        active_overview.enrich_book(book)
        from scripts import demo_v3
        book["compare"]=demo_v3.summary(book.pop("shadow",[]))
        try:
            comparison = json.loads((st.ROOT_DIR/"state/exit_compare.json").read_text(encoding="utf8"))
            comparison["pending"] = sum(bool(r.get("error")) for r in comparison["rows"])
            comparison["rows"] = comparison["rows"][-30:][::-1]
            book["exit_compare"] = comparison
        except (OSError, ValueError, KeyError, TypeError):
            book["exit_compare"] = None
        book["risk_config"]=demo_v3.config()
        book["universe"] = coin_pool.universe()
        book["selected"] = coin_pool.enabled()
        book["review"] = review_view.snapshot()
        try:
            book["flow"] = flow_view.snapshot(st.tenant_ws(_admin).fills_db_path)
        except Exception:
            book["flow"] = None
        return dict(**book, **active_paper.control())
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "模拟账本不可用") from None


@router.get("/api/admin/active-paper/funnel")
def active_funnel(days: int = 1, coin: str = "", _admin: UserRecord = Depends(st.require_admin)):
    if not _admin.is_legacy_owner:
        raise HTTPException(403, "仅初始管理员可访问模拟账户")
    if days not in (1, 7, 30) or (coin and coin not in coin_pool.universe()):
        raise HTTPException(400, "请选择有效币种和统计周期")
    try:
        return trade_funnel.snapshot(days,coin)
    except sqlite3.Error:
        raise HTTPException(503, "交易漏斗暂时不可用") from None


@router.put("/api/admin/active-paper/risk")
def active_risk(payload: dict, _admin: UserRecord = Depends(st.require_admin)):
    from scripts import demo_v3
    if not _admin.is_legacy_owner:
        raise HTTPException(403,"仅初始管理员可修改模拟风险预算")
    try:
        cfg=demo_v3.validate(payload)
    except demo_v3.RiskError as exc:
        raise HTTPException(400,str(exc)) from None
    with st.gate():
        demo_v3.CONFIG.parent.mkdir(parents=True,exist_ok=True)
        active_paper.write(demo_v3.CONFIG,cfg)
    return cfg


class ActivePool(BaseModel):
    coins: list[str]


@router.put("/api/admin/active-paper/pool")
def active_pool(payload: ActivePool, _admin: UserRecord = Depends(st.require_admin)):
    if not _admin.is_legacy_owner:
        raise HTTPException(403,"仅初始管理员可修改 AI 币种池")
    try:
        selected = coin_pool.validate(payload.coins)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from None
    with st.gate():
        coin_pool.CONFIG.parent.mkdir(parents=True,exist_ok=True)
        active_paper.write(coin_pool.CONFIG,dict(excluded=[c for c in coin_pool.universe() if c not in selected]))
    return {"selected":selected}


@router.post("/api/admin/active-paper")
def active_switch(payload: ActiveSwitch, _admin: UserRecord = Depends(st.require_admin)):
    if not _admin.is_legacy_owner:
        raise HTTPException(403,"仅初始管理员可操作模拟账户")
    with review_store.LOCK, st.gate():
        active_paper.ROOT.mkdir(parents=True,exist_ok=True)
        old = active_paper.control()
        if old["paused"] != payload.paused:
            active_paper.write(active_paper.CONTROL,dict(paused=payload.paused,version=old["version"]+1))
        return active_snapshot(_admin)


@router.post("/api/admin/market-review")
def manual_review(payload: AnalysisRequest, _admin: UserRecord = Depends(st.require_admin)):
    provider,mode,spec,key = review_store.runtime()
    if mode != "ready":
        raise HTTPException(409,"请先在系统设置中配置并启用 AI 模型")
    if not _analysis_lock.acquire(blocking=False):
        raise HTTPException(429,"已有分析正在运行，请稍后再试")
    try:
        return market_review.analyze(payload.coin,st.OUTPUT_DIR/"momentum/d5_paper.json",
                                     provider,spec,key)
    except requests.HTTPError as exc:
        raise HTTPException(502,f"行情或模型服务返回 HTTP {exc.response.status_code}，请检查服务状态或模型额度") from None
    except requests.RequestException:
        raise HTTPException(502,"行情或模型请求失败，未自动重试") from None
    except (ValueError,KeyError,IndexError,TypeError,AttributeError):
        raise HTTPException(502,"已收盘行情不完整或模型响应格式异常，请稍后重试") from None
    finally:
        _analysis_lock.release()


@router.get("/api/desk/d5-review")
def d5_review(user: UserRecord = Depends(st.current_user)):
    """Public simulation only. The web process never invokes a model."""
    path = st.OUTPUT_DIR / "momentum/analysis/public.json"
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return {"pending": True}
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "模拟复盘快照暂不可读") from exc


@router.get("/api/desk/overview")
async def api_desk_overview(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    ledger = read_all_pod_ledgers(ws.state_dir)
    node_status = st.get_proc_mgr(ws).status()
    pods_proc_map = node_status.get("pods") or {}

    all_coins = [c for p in cfg.pods for c in p.coins]
    pod_tf_map = {p.pod_id: p.timeframe for p in cfg.pods}
    pod_meta_map: dict[str, dict[str, str]] = {}
    for p in cfg.pods:
        coin_s = "/".join(p.coins) if p.coins else ""
        clean_name = re.sub(r"^\s*\d+号仓\s*[-—·:：]?\s*", "", str(p.name or "")).strip()
        if clean_name and coin_s and clean_name.upper().startswith(coin_s.upper()):
            label = clean_name
        else:
            label = " · ".join(x for x in (coin_s, p.timeframe, clean_name) if x) or p.pod_id
        pod_meta_map[p.pod_id] = {"label": label, "coin": coin_s, "timeframe": p.timeframe}
    regime_coins = sorted({"BTC", "ETH", "SOL", *all_coins})
    tickers, okx_bal, market_regimes = await asyncio.gather(
        asyncio.to_thread(_fetch_okx_swap_tickers, all_coins),
        asyncio.to_thread(_fetch_okx_usdt_balance, user.id),
        asyncio.to_thread(hub.compute_market_regimes, regime_coins, None),
    )
    balances, events, latest_bar_eval = _parse_console_telemetry(
        ws.logs_dir,
        pod_tf_map,
        include_legacy_console=ws.is_legacy_owner,
        pod_meta_map=pod_meta_map,
    )
    fill_counts = FillsDB(ws.fills_db_path).count_by_pod()

    pod_rows: list[dict[str, Any]] = []
    total_initial = 0.0
    total_equity = 0.0
    total_realized = 0.0
    total_unrealized = 0.0
    active_positions = 0
    running_pods = 0

    for p in cfg.pods:
        p_proc = pods_proc_map.get(p.pod_id) or {
            "pod_id": p.pod_id,
            "running": False,
            "pid": None,
            "started_at": None,
            "exit_code": None,
        }
        is_running = bool(p_proc.get("running"))
        if is_running:
            running_pods += 1

        per_coin_init = p.initial_capital_usdt / max(1, len(p.coins))
        for coin in p.coins:
            inst_id = f"{coin}-USDT-SWAP.OKX"
            l_key = f"{p.pod_id}::{inst_id}"
            l_state = ledger.get(l_key) or {}
            init_cap = float(per_coin_init)
            realized = float(l_state.get("realized_pnl_usdt", 0.0))
            fees = float(l_state.get("total_fees_usdt", 0.0))
            v_qty = float(l_state.get("virtual_qty", 0.0))
            entry_px = l_state.get("entry_price")
            trades_cnt = int(l_state.get("trades_count", 0))
            wins_cnt = int(l_state.get("wins_count", 0))

            tk = tickers.get(coin) or {}
            mark_px = tk.get("last")
            mult = st.get_swap_ct_val(coin)
            unrealized = 0.0
            if abs(v_qty) > 1e-12 and entry_px is not None and mark_px is not None:
                unrealized = v_qty * mult * (float(mark_px) - float(entry_px))
                active_positions += 1

            eq_now = init_cap + realized - fees + unrealized
            ret_pct = ((eq_now / init_cap - 1.0) * 100.0) if init_cap > 0 else 0.0
            side = "LONG" if v_qty > 1e-12 else ("SHORT" if v_qty < -1e-12 else "FLAT")

            if p.enabled or is_running:
                total_initial += init_cap
                total_equity += eq_now
                total_realized += realized - fees
                total_unrealized += unrealized

            bar_eval = latest_bar_eval.get(l_key)
            rule_st = l_state.get("rule_state") if isinstance(l_state.get("rule_state"), dict) else {}
            sl_px: float | None = None
            for cand_sl in (rule_st.get("_stop_price"), rule_st.get("stop_price"), rule_st.get("sl_price"), (bar_eval or {}).get("sl")):
                if cand_sl is not None:
                    try:
                        v_sl = float(cand_sl)
                        if v_sl > 0:
                            sl_px = v_sl
                            break
                    except (TypeError, ValueError):
                        pass
            tp1_px: float | None = None
            ev_detail_str = str((bar_eval or {}).get("detail") or "")
            m_tp1 = re.search(r"T1\s*([0-9][0-9,]*(?:\.[0-9]+)?)", ev_detail_str)
            if m_tp1:
                try:
                    tp1_px = float(m_tp1.group(1).replace(",", ""))
                except ValueError:
                    tp1_px = None
            targets = []
            mode = None
            if v_qty and entry_px and rule_st:
                rec = st.strategies_db.get_by_id(p.strategy_id)
                if rec and rec.user_id == user.id:
                    mode = rec.definition.get("tp_mode", "rr")
                    flags = rule_st.get("_tp_hit_flags") or []
                    unit = {"rr": float(rule_st.get("_init_risk_dist") or 0),
                            "price_pct": float(entry_px) / 100,
                            "roi_pct": float(entry_px) / 100 / max(1., float(p.leverage or 1))}.get(mode)
                    if unit and unit > 0:
                        for i, tier in enumerate(rule_st.get("tiers") or []):
                            distance = float(tier["target"]) * unit
                            targets.append(dict(price=float(entry_px) + (distance if v_qty > 0 else -distance),
                                                hit=i < len(flags) and bool(flags[i])))
            row_item = {
                "targets": targets,
                "exit_mode": mode,
                "initial_distance": rule_st.get("_init_risk_dist"),
                "fees_total": fees,
                "pod_id": p.pod_id,
                "name": p.name,
                "enabled": p.enabled,
                "running": is_running,
                "pid": p_proc.get("pid"),
                "started_at": p_proc.get("started_at"),
                "exit_code": p_proc.get("exit_code"),
                "coin": coin,
                "instrument_id": inst_id,
                "strategy_id": p.strategy_id,
                "timeframe": p.timeframe,
                "margin_mode": p.margin_mode,
                "leverage": p.leverage,
                "side": side,
                "virtual_qty": round(v_qty, 4),
                "entry_price": round(float(entry_px), 4) if entry_px is not None else None,
                "mark_price": round(float(mark_px), 4) if mark_px is not None else None,
                "sl_price": round(sl_px, 4) if sl_px is not None else None,
                "tp1_price": round(tp1_px, 4) if tp1_px is not None else None,
                "change_24h_pct": tk.get("change_24h_pct"),
                "initial_usdt": round(init_cap, 2),
                "equity_usdt": round(eq_now, 2),
                "return_pct": round(ret_pct, 2),
                "realized_net_usdt": round(realized - fees, 2),
                "unrealized_usdt": round(unrealized, 2),
                "trades": trades_cnt,
                "win_rate_pct": round(wins_cnt / trades_cnt * 100.0, 1) if trades_cnt else None,
                "fill_count": int((fill_counts.get(p.pod_id) or {}).get("fill_count", 0)),
                "latest_eval": bar_eval,
            }
            row_item["trigger_plan"] = hub.extract_pod_trigger_plan(row_item)
            pod_rows.append(row_item)

    log_usdt = balances.get("USDT")
    okx_usdt = okx_bal or (
        {
            "equity": float(log_usdt.get("total", 0.0)),
            "free": float(log_usdt.get("free", 0.0)),
            "frozen": float(log_usdt.get("locked", 0.0)),
            "ord_frozen": 0.0,
            "upl": 0.0,
        }
        if log_usdt
        else None
    )
    running_ids = {pid for pid, s in pods_proc_map.items() if s.get("running")}
    active_pod_ids = [p.pod_id for p in cfg.pods if p.enabled or p.pod_id in running_ids]
    fills_db = FillsDB(ws.fills_db_path)
    p_curve = fills_db.portfolio_curve(
        pod_ids=active_pod_ids or None,
        initial_capital_usdt=total_initial,
        live_equity_usdt=total_equity,
        max_points=10000,
    )
    pod_curves: dict[str, Any] = {}
    for row in pod_rows:
        pid = row["pod_id"]
        if pid in pod_curves:
            continue
        if row.get("enabled") or row.get("running") or abs(float(row.get("virtual_qty") or 0.0)) > 1e-9:
            pod_curves[pid] = fills_db.portfolio_curve(
                pod_ids=[pid],
                initial_capital_usdt=float(row.get("initial_usdt") or 0.0),
                live_equity_usdt=float(row.get("equity_usdt") or 0.0),
                max_points=10000,
            )
    today_realized = hub.compute_today_realized_pnl(fills_db, active_pod_ids or None)
    today_pnl = round(today_realized + total_unrealized, 2)
    max_dd_pct = hub.compute_max_drawdown_pct(p_curve.get("points") or [], total_initial)
    return {
        "node_status": node_status,
        "paper_d5": paper_snapshot(),
        "market_regimes": market_regimes,
        "portfolio_curve": p_curve,
        "pod_curves": pod_curves,
        "warnings": detect_pod_conflicts(cfg, running_pod_ids=running_ids),
        "summary": {
            "enabled_pods": len(cfg.enabled_pods()),
            "running_pods": running_pods,
            "total_pods": len(cfg.pods),
            "active_positions": active_positions,
            "total_budget_usdt": round(cfg.total_budget_usdt, 2),
            "remaining_budget_usdt": round(max(0.0, cfg.total_budget_usdt - total_initial), 2),
            "total_initial_usdt": round(total_initial, 2),
            "total_equity_usdt": round(total_equity, 2),
            "total_pnl_usdt": round(total_equity - total_initial, 2),
            "today_pnl_usdt": today_pnl,
            "regular_today": round(today_realized, 6) if active_pod_ids else 0,
            "balance_cached_log": bool(okx_usdt and not okx_bal),
            "account_upl": okx_bal["upl"] if okx_bal else None,
            "max_drawdown_pct": max_dd_pct,
            "total_return_pct": round(((total_equity / total_initial - 1.0) * 100.0), 2) if total_initial > 0 else 0.0,
            "total_unrealized_usdt": round(total_unrealized, 2),
            "okx_usdt_free": round(okx_usdt["free"], 2) if okx_usdt else None,
            "okx_usdt_equity": round(okx_usdt["equity"], 2) if okx_usdt else None,
            "okx_usdt_frozen": round(okx_usdt["frozen"], 2) if okx_usdt else None,
            "okx_usdt_ord_frozen": round(okx_usdt.get("ord_frozen", 0.0), 2) if okx_usdt else None,
            "okx_usdt_upl": round(okx_usdt.get("upl", 0.0), 2) if okx_usdt else None,
        },
        "pods": pod_rows,
        "tickers": tickers,
        "events": events,
    }


@router.get("/api/desk/fills")
def api_desk_fills(
    pod_id: str | None = None,
    coin: str | None = None,
    days: int | None = None,
    category: str = "all",
    outcome: str = "all",
    limit: int = 80,
    offset: int = 0,
    group_orders: bool = True,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    pods_proc_map = (st.get_proc_mgr(ws).status().get("pods") or {})
    pod_meta_map = {
        p.pod_id: {
            "pod_id": p.pod_id,
            "name": p.name,
            "coin": p.coins[0] if p.coins else "",
            "strategy_id": p.strategy_id,
            "timeframe": p.timeframe,
            "initial_capital_usdt": float(p.initial_capital_usdt),
            "enabled": bool(p.enabled),
            "running": bool((pods_proc_map.get(p.pod_id) or {}).get("running")),
        }
        for p in cfg.pods
    }
    clean_pod_id = pod_id.strip() if pod_id and pod_id.strip() else None
    clean_coin = coin.strip().upper() if coin and coin.strip() else None
    init_cap = (
        pod_meta_map[clean_pod_id]["initial_capital_usdt"]
        if clean_pod_id and clean_pod_id in pod_meta_map
        else None
    )
    res = FillsDB(ws.fills_db_path).query_fills(
        pod_id=clean_pod_id,
        category=category.strip().lower() if category else "all",
        outcome=outcome.strip().lower() if outcome else "all",
        limit=limit,
        offset=offset,
        initial_capital_usdt=init_cap,
        coin=clean_coin,
        days=days,
        group_orders=group_orders,
    )
    for f in res.get("fills", []):
        meta = pod_meta_map.get(f.get("pod_id", ""))
        if meta:
            if not f.get("pod_name"):
                f["pod_name"] = meta["name"]
            if not f.get("strategy_id"):
                f["strategy_id"] = meta["strategy_id"]
    merged_coins: list[str] = []
    seen_coins: set[str] = set()
    for c in [c.upper() for p in cfg.pods for c in p.coins] + list(res.get("available_coins") or []):
        if c and c not in seen_coins:
            seen_coins.add(c)
            merged_coins.append(c)
    return {
        "ok": True,
        **res,
        "available_coins": merged_coins,
        "pods_meta": list(pod_meta_map.values()),
    }


@router.post("/api/desk/fills/backfill")
def api_desk_fills_backfill(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    stats = backfill_fills_from_logs(
        ws.logs_dir,
        cfg,
        ws.fills_db_path,
    )
    return {"ok": True, **stats}


def fetch_okx_funding_bills(
    user_id: int,
    max_pages: int = 8,
    include_archive: bool = True,
) -> list[dict[str, Any]]:
    """Fetch deduplicated OKX SWAP USDT funding fee bills (type=8) across recent & archive APIs."""
    endpoints: tuple[tuple[str, bool], ...] = (
        ("/api/v5/account/bills", True),
        ("/api/v5/account/bills-archive", False),
    ) if include_archive else (
        ("/api/v5/account/bills", True),
    )
    by_bill_id: dict[str, dict[str, Any]] = {}
    recent_ok = False
    last_err: Exception | None = None

    for base_path, required in endpoints:
        after = ""
        try:
            for _ in range(max_pages):
                qs = "instType=SWAP&ccy=USDT&type=8&limit=100"
                if after:
                    qs += f"&after={after}"
                res = st.okx_demo_signed_request(
                    user_id,
                    "GET",
                    f"{base_path}?{qs}",
                    None,
                    timeout=8.0,
                )
                code = str(res.get("code") or "0")
                if code != "0":
                    raise RuntimeError(res.get("msg") or f"OKX bills error code={code}")
                rows = res.get("data") or []
                if not rows:
                    break
                for row in rows:
                    bid = str(row.get("billId") or "").strip()
                    if bid and bid not in by_bill_id:
                        by_bill_id[bid] = row
                last_bid = str(rows[-1].get("billId") or "").strip()
                if len(rows) < 100 or not last_bid or last_bid == after:
                    break
                after = last_bid
            if required:
                recent_ok = True
        except Exception as exc:
            last_err = exc
            if required and not recent_ok:
                continue

    if not recent_ok and not by_bill_id and last_err is not None:
        raise last_err

    bills = list(by_bill_id.values())
    bills.sort(key=lambda r: int(r.get("ts") or 0))
    return bills


def sync_okx_funding_bills(
    user_id: int,
    fills_db_path: Path,
    max_pages: int = 8,
    include_archive: bool = True,
) -> dict[str, Any]:
    """Pull OKX SWAP USDT 8h funding fee bills into pod_fills idempotently."""
    bills = fetch_okx_funding_bills(
        user_id,
        max_pages=max_pages,
        include_archive=include_archive,
    )
    db = FillsDB(fills_db_path)
    inserted = 0
    skipped = 0
    inserted_pnl = 0.0
    total_funding = 0.0

    for row in bills:
        bid = str(row.get("billId") or "").strip()
        if not bid:
            continue
        # OKX posts isolated funding to position margin. balChg can be zero.
        raw_chg = row.get("pnl")
        if raw_chg in (None, ""):
            raw_chg = row.get("balChg")
        bal_chg = float(raw_chg or 0.0)
        if not math.isfinite(bal_chg):
            raise ValueError("无效的 OKX 资金费金额")
        if abs(bal_chg) <= 1e-9:
            continue

        total_funding += bal_chg
        ts_ms = int(row.get("ts") or 0)
        ts_dt = (
            datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
            if ts_ms > 0
            else datetime.now(timezone.utc)
        )
        inst_id = str(row.get("instId") or "").strip()
        coin = inst_id.split("-")[0].upper() if "-" in inst_id else ""
        reason = "8h 资金费率收入" if bal_chg >= 0 else "8h 资金费率支出"

        added = db.record_fill(
            {
                "ts_utc": ts_dt.isoformat(),
                "ts_ns": ts_ms * 1_000_000,
                "pod_id": "__okx_funding__",
                "pod_name": "OKX 资金费率",
                "coin": coin,
                "instrument_id": inst_id or "USDT-SWAP",
                "strategy_id": "okx_funding",
                "side": "FUNDING",
                "action": "FUNDING",
                "reason": reason,
                "order_type": "BILL",
                "liquidity": "",
                "qty": 0.0,
                "price": 0.0,
                "notional_usdt": 0.0,
                "fee_usdt": 0.0,
                "realized_pnl_usdt": round(bal_chg, 8),
                "net_pnl_usdt": round(bal_chg, 8),
                "pos_before": 0.0,
                "pos_after": 0.0,
                "entry_price_after": None,
                "equity_after": None,
                "venue_order_id": "",
                "trade_id": f"okx_funding_{bid}",
                "source": "okx_bill",
            }
        )
        if added:
            inserted += 1
            inserted_pnl += bal_chg
        else:
            skipped += 1

    return {
        "fetched": len(bills),
        "inserted": inserted,
        "skipped": skipped,
        "inserted_pnl_usdt": round(inserted_pnl, 4),
        "total_funding_usdt": round(total_funding, 4),
    }


@router.post("/api/desk/fills/sync-funding")
def api_desk_fills_sync_funding(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    try:
        stats = sync_okx_funding_bills(user.id, ws.fills_db_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"同步 OKX 资金费率账单失败: {exc}") from exc
    return {"ok": True, **stats}


def seconds_until_next_funding_sync(
    now_utc: datetime | None = None,
    minute_offset: int = 5,
) -> float:
    """Return seconds until next OKX 8h settlement sync window (00:05/08:05/16:05 UTC & BJT)."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    candidates: list[datetime] = []
    for day_offset in (0, 1):
        base_day = (now + timedelta(days=day_offset)).replace(
            hour=0,
            minute=minute_offset,
            second=0,
            microsecond=0,
        )
        for hour in (0, 8, 16):
            cand = base_day.replace(hour=hour)
            if cand > now:
                candidates.append(cand)
    nxt = min(candidates)
    return max(10.0, (nxt - now).total_seconds())


def sync_all_users_funding_bills(
    max_pages: int = 2,
    include_archive: bool = False,
) -> dict[str, Any]:
    """Sync recent OKX 8h funding bills for every active user with configured credentials."""
    synced_users = 0
    total_inserted = 0
    total_pnl = 0.0
    errors: list[str] = []

    for u in st.users_db.list_users():
        if not u.is_active:
            continue
        raw = st.users_db.get_raw_credentials(u.id)
        if not (raw.get("api_key") and raw.get("api_secret") and raw.get("api_passphrase")):
            continue
        try:
            ws = st.tenant_ws(u)
            stats = sync_okx_funding_bills(
                u.id,
                ws.fills_db_path,
                max_pages=max_pages,
                include_archive=include_archive,
            )
            synced_users += 1
            total_inserted += int(stats.get("inserted") or 0)
            total_pnl += float(stats.get("inserted_pnl_usdt") or 0.0)
        except Exception as exc:
            errors.append(f"user={u.id}: {exc}")
            _FUNDING_LOGGER.warning("Funding auto-sync failed for user=%s: %s", u.id, exc)

    if synced_users > 0:
        _FUNDING_LOGGER.info(
            "Funding auto-sync completed: users=%d inserted=%d pnl=%.4f errors=%d",
            synced_users,
            total_inserted,
            total_pnl,
            len(errors),
        )
    return {
        "synced_users": synced_users,
        "inserted": total_inserted,
        "inserted_pnl_usdt": round(total_pnl, 4),
        "errors": errors,
    }


async def funding_sync_loop(startup_delay_sec: float = 15.0) -> None:
    """Background loop syncing 8h OKX funding bills on startup and after each 00/08/16 settlement."""
    try:
        await asyncio.sleep(max(0.0, startup_delay_sec))
        try:
            await asyncio.to_thread(sync_all_users_funding_bills, 2, False)
        except Exception as exc:
            _FUNDING_LOGGER.warning("Startup funding sync error: %s", exc)

        while True:
            wait_sec = seconds_until_next_funding_sync()
            await asyncio.sleep(wait_sec)
            try:
                await asyncio.to_thread(sync_all_users_funding_bills, 2, False)
            except Exception as exc:
                _FUNDING_LOGGER.warning("Scheduled funding sync error: %s", exc)
    except asyncio.CancelledError:
        return
