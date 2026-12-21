"""Platform hub services: market regime, trigger plans, 5-state lifecycle, diagnostics, and AI bypass audit."""

from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

import requests

from fills_db import FillsDB

BJ_TZ = timezone(timedelta(hours=8))

LIFECYCLE_LABELS: dict[str, str] = {
    "draft": "草稿/回测",
    "sim": "模拟验证中",
    "candidate": "实盘候选",
    "paused": "已暂停",
    "retired": "已淘汰",
}
LIFECYCLE_ORDER = ("draft", "sim", "candidate", "paused", "retired")
VALID_LIFECYCLE = frozenset(LIFECYCLE_LABELS.keys())

REGIME_META: dict[str, tuple[str, str, str]] = {
    "trend_up": ("强趋势多", "up", "顺势做多 / 趋势突破适配"),
    "trend_down": ("强趋势空", "down", "顺势做空 / 慎追 4H 反弹多"),
    "high_vol": ("高波动", "warn", "易扫止损，宜控仓或等收敛"),
    "range_up": ("震荡偏多", "neutral", "假突破多，谨防冲高回落"),
    "range_down": ("震荡偏空", "down", "反弹受压，慎追向上突破"),
    "weak_trend": ("弱趋势", "neutral", "效率偏低，趋势策略易磨损"),
    "unknown": ("数据同步中", "neutral", "等待已收盘 K 线"),
}

_REGIME_CACHE_LOCK = threading.Lock()
_REGIME_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_CLOSING_ACTIONS = frozenset(
    {
        "CLOSE_LONG",
        "CLOSE_SHORT",
        "REDUCE_LONG",
        "REDUCE_SHORT",
        "FLIP_TO_LONG",
        "FLIP_TO_SHORT",
        "MANUAL_CLOSE",
    }
)
_NON_TRADE_ACTIONS = frozenset({"FUNDING", "ADJUSTMENT"})


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _compute_er(closes: list[float], window: int = 20) -> float:
    if len(closes) < window + 1:
        return 0.0
    sub = closes[-(window + 1) :]
    change = abs(sub[-1] - sub[0])
    vol = sum(abs(sub[i] - sub[i - 1]) for i in range(1, len(sub)))
    return round(change / vol, 3) if vol > 1e-12 else 0.0


def _compute_atr_list(candles: list[dict[str, float]], period: int = 14) -> list[float]:
    if len(candles) < period + 1:
        return []
    trs: list[float] = []
    for i in range(1, len(candles)):
        h = candles[i]["h"]
        l = candles[i]["l"]
        pc = candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return []
    atr = sum(trs[:period]) / period
    out = [atr]
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
        out.append(atr)
    return out


def classify_regime_from_candles(coin: str, candles: list[dict[str, float]]) -> dict[str, Any]:
    """Deterministic regime classification using strictly closed candles."""
    if len(candles) < 25:
        lbl, tone, hint = REGIME_META["unknown"]
        return {
            "coin": coin,
            "code": "unknown",
            "label": lbl,
            "tone": tone,
            "fit_hint": hint,
            "close": candles[-1]["c"] if candles else None,
            "er": None,
            "atr_pct": None,
            "atr_rank": None,
            "ema20": None,
            "ema50": None,
            "asof": candles[-1].get("ts_iso") if candles else None,
            "source": "candles",
        }
    closes = [c["c"] for c in candles]
    last_close = closes[-1]
    ema20 = _ema_series(closes, 20)[-1]
    ema50 = _ema_series(closes, min(50, len(closes)))[-1]
    er = _compute_er(closes, 20)
    atrs = _compute_atr_list(candles, 14)
    atr_pcts = [(a / closes[i + 14] * 100.0) for i, a in enumerate(atrs) if closes[i + 14] > 0]
    atr_pct = round(atr_pcts[-1], 2) if atr_pcts else 0.0
    if len(atr_pcts) >= 5:
        recent = atr_pcts[-40:]
        cur = atr_pcts[-1]
        lt = sum(1 for x in recent if x < cur - 1e-12)
        eq = sum(1 for x in recent if abs(x - cur) <= 1e-12)
        atr_rank = round((lt + 0.5 * max(0, eq - 1)) / len(recent) * 100.0, 0)
    else:
        atr_rank = 50.0

    slope_up = last_close >= ema20 and ema20 >= ema50
    slope_down = last_close <= ema20 and ema20 <= ema50
    bias_up = last_close >= ema20

    if er >= 0.42 and slope_up:
        code = "trend_up"
    elif er >= 0.42 and slope_down:
        code = "trend_down"
    elif atr_rank >= 82.0 or atr_pct >= 5.2:
        code = "high_vol"
    elif er <= 0.25:
        code = "range_up" if bias_up else "range_down"
    else:
        code = "weak_trend"

    lbl, tone, hint = REGIME_META[code]
    return {
        "coin": coin,
        "code": code,
        "label": lbl,
        "tone": tone,
        "fit_hint": hint,
        "close": round(last_close, 4),
        "er": er,
        "atr_pct": atr_pct,
        "atr_rank": int(atr_rank),
        "ema20": round(ema20, 4),
        "ema50": round(ema50, 4),
        "asof": candles[-1].get("ts_iso"),
        "source": "okx_4h_closed",
    }


def _fetch_closed_4h_candles(coin: str, limit: int = 80) -> list[dict[str, float]]:
    url = "https://www.okx.com/api/v5/market/candles"
    resp = requests.get(url, params={"instId": f"{coin}-USDT-SWAP", "bar": "4H", "limit": str(limit)}, timeout=6)
    resp.raise_for_status()
    payload = resp.json()
    if str(payload.get("code")) != "0":
        return []
    rows = payload.get("data") or []
    closed: list[dict[str, float]] = []
    for row in rows:
        # OKX row: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        if len(row) >= 9 and str(row[8]) != "1":
            continue
        if len(row) < 5:
            continue
        ts_ms = int(row[0])
        closed.append(
            {
                "ts_ms": ts_ms,
                "ts_iso": datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat(),
                "o": float(row[1]),
                "h": float(row[2]),
                "l": float(row[3]),
                "c": float(row[4]),
            }
        )
    closed.sort(key=lambda x: x["ts_ms"])
    return closed


def compute_market_regimes(
    coins: list[str],
    tickers: dict[str, dict[str, Any]] | None = None,
    ttl_sec: float = 180.0,
) -> list[dict[str, Any]]:
    """Compute cached market regime cards for given coins; never raises."""
    norm_coins = []
    seen: set[str] = set()
    for c in coins:
        uc = str(c or "").strip().upper()
        if uc and uc not in seen:
            seen.add(uc)
            norm_coins.append(uc)

    now = time.time()
    out: list[dict[str, Any]] = []
    for coin in norm_coins:
        with _REGIME_CACHE_LOCK:
            cached = _REGIME_CACHE.get(coin)
            if cached and now - cached[0] < ttl_sec:
                out.append(cached[1])
                continue
        item: dict[str, Any] | None = None
        try:
            candles = _fetch_closed_4h_candles(coin, limit=80)
            if len(candles) >= 25:
                item = classify_regime_from_candles(coin, candles)
        except Exception:
            item = None
        if item is None:
            tk = (tickers or {}).get(coin) or {}
            chg = _safe_float(tk.get("change_24h_pct"), 0.0)
            last = tk.get("last")
            if chg >= 4.0:
                code = "trend_up"
            elif chg <= -4.0:
                code = "trend_down"
            elif chg >= 0.5:
                code = "range_up"
            elif chg <= -0.5:
                code = "range_down"
            else:
                code = "weak_trend"
            lbl, tone, hint = REGIME_META[code]
            item = {
                "coin": coin,
                "code": code,
                "label": lbl,
                "tone": tone,
                "fit_hint": hint,
                "close": round(float(last), 4) if last is not None else None,
                "er": None,
                "atr_pct": None,
                "atr_rank": None,
                "ema20": None,
                "ema50": None,
                "asof": None,
                "source": "ticker_fallback",
            }
        with _REGIME_CACHE_LOCK:
            _REGIME_CACHE[coin] = (now, item)
        out.append(item)
    return out


_FRACTAL_RANGE_RE = re.compile(r"上\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*/\s*下\s*([0-9][0-9,]*(?:\.[0-9]+)?)")
_DC_RANGE_RE = re.compile(r"DC=\[\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*,\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*\]")


def extract_pod_trigger_plan(pod_row: dict[str, Any]) -> dict[str, Any]:
    """Build structured setup type & trigger distance summary for a pod row."""
    side = str(pod_row.get("side") or "FLAT").upper()
    mark = pod_row.get("mark_price")
    entry = pod_row.get("entry_price")
    sl = pod_row.get("sl_price")
    tp1 = pod_row.get("tp1_price")
    detail = str((pod_row.get("latest_eval") or {}).get("detail") or "")
    mark_f = float(mark) if mark is not None and _safe_float(mark) > 0 else None

    if side in ("LONG", "SHORT") and mark_f is not None:
        sl_f = float(sl) if sl is not None and _safe_float(sl) > 0 else None
        tp_f = float(tp1) if tp1 is not None and _safe_float(tp1) > 0 else None
        sl_dist = round((mark_f - sl_f) / mark_f * 100.0, 2) if (sl_f and side == "LONG") else (
            round((sl_f - mark_f) / mark_f * 100.0, 2) if (sl_f and side == "SHORT") else None
        )
        tp_dist = round((tp_f - mark_f) / mark_f * 100.0, 2) if (tp_f and side == "LONG") else (
            round((mark_f - tp_f) / mark_f * 100.0, 2) if (tp_f and side == "SHORT") else None
        )
        parts: list[str] = []
        if sl_dist is not None:
            parts.append(f"距止损 {sl_dist:.1f}%")
        if tp_dist is not None:
            parts.append(f"距T1 {tp_dist:.1f}%")
        return {
            "setup_kind": "持多中" if side == "LONG" else "持空中",
            "entry_price": entry,
            "sl_price": sl_f,
            "tp1_price": tp_f,
            "sl_dist_pct": sl_dist,
            "tp_dist_pct": tp_dist,
            "nearest_label": " · ".join(parts) if parts else "持仓跟踪中",
        }

    upper: float | None = None
    lower: float | None = None
    setup_kind = "待突破"
    m_fr = _FRACTAL_RANGE_RE.search(detail)
    if m_fr:
        upper = _safe_float(m_fr.group(1).replace(",", ""), 0.0) or None
        lower = _safe_float(m_fr.group(2).replace(",", ""), 0.0) or None
        setup_kind = "碎形突破"
    else:
        m_dc = _DC_RANGE_RE.search(detail)
        if m_dc:
            lower = _safe_float(m_dc.group(1).replace(",", ""), 0.0) or None
            upper = _safe_float(m_dc.group(2).replace(",", ""), 0.0) or None
            setup_kind = "唐奇安突破"

    if upper and lower and mark_f:
        up_pct = round((upper - mark_f) / mark_f * 100.0, 2)
        dn_pct = round((lower - mark_f) / mark_f * 100.0, 2)
        if abs(up_pct) <= abs(dn_pct):
            nearest = f"距上沿 {up_pct:+.2f}%"
            dist = up_pct
        else:
            nearest = f"距下沿 {dn_pct:+.2f}%"
            dist = dn_pct
        return {
            "setup_kind": setup_kind,
            "upper_trigger": upper,
            "lower_trigger": lower,
            "up_dist_pct": up_pct,
            "down_dist_pct": dn_pct,
            "distance_pct": dist,
            "nearest_label": nearest,
        }

    return {
        "setup_kind": "收线观望",
        "upper_trigger": None,
        "lower_trigger": None,
        "distance_pct": None,
        "nearest_label": "等待收线确认",
    }


def compute_max_drawdown_pct(points: list[dict[str, Any]], initial_capital_usdt: float) -> float:
    if not points:
        return 0.0
    peak = max(float(initial_capital_usdt or 0.0), max((_safe_float(p.get("eq")) for p in points), default=0.0))
    if peak <= 0:
        return 0.0
    run_peak = float(initial_capital_usdt or 0.0)
    max_dd = 0.0
    for p in points:
        eq = _safe_float(p.get("eq"), run_peak)
        if eq > run_peak:
            run_peak = eq
        if run_peak > 0:
            dd = (eq / run_peak - 1.0) * 100.0
            if dd < max_dd:
                max_dd = dd
    return round(max_dd, 2)


def compute_today_realized_pnl(fills_db: FillsDB, pod_ids: list[str] | None = None) -> float:
    """Compute Beijing-calendar-day realized net PnL (including fees & funding) from SQLite."""
    today_bj = datetime.now(BJ_TZ).date()
    start_utc = datetime(today_bj.year, today_bj.month, today_bj.day, tzinfo=BJ_TZ).astimezone(timezone.utc)
    start_iso = start_utc.isoformat()
    fills_db.init_db()
    clauses = ["ts_utc >= ?"]
    args: list[Any] = [start_iso]
    if pod_ids:
        ph = ",".join("?" for _ in pod_ids)
        clauses.append(f"pod_id IN ({ph})")
        args.extend(pod_ids)
    with closing(fills_db._connect()) as conn:
        rows = conn.execute(
            f"SELECT action, fee_usdt, realized_pnl_usdt, net_pnl_usdt FROM pod_fills WHERE {' AND '.join(clauses)};",
            args,
        ).fetchall()
    total = 0.0
    for r in rows:
        act = str(r["action"] or "")
        if act in _NON_TRADE_ACTIONS:
            delta = float(r["net_pnl_usdt"]) if r["net_pnl_usdt"] is not None else (
                float(r["realized_pnl_usdt"] or 0.0) - float(r["fee_usdt"] or 0.0)
            )
        else:
            delta = float(r["realized_pnl_usdt"] or 0.0) - float(r["fee_usdt"] or 0.0)
        total += delta
    return round(total, 2)


class LifecycleStore:
    """Per-tenant 5-state strategy lifecycle persistence in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_lifecycle (
                    user_id INTEGER NOT NULL,
                    strategy_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, strategy_id)
                );
                """
            )
            conn.commit()

    def list_map(self, user_id: int) -> dict[str, dict[str, Any]]:
        self.init_db()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT strategy_id, status, note, updated_at FROM strategy_lifecycle WHERE user_id = ?;",
                (int(user_id),),
            ).fetchall()
        return {str(r["strategy_id"]): dict(r) for r in rows}

    def upsert(self, user_id: int, strategy_id: str, status: str, note: str = "") -> dict[str, Any]:
        if status not in VALID_LIFECYCLE:
            raise ValueError(f"不支持的生命周期状态: {status}")
        clean_note = str(note or "").strip()[:300]
        if status == "retired" and not clean_note:
            raise ValueError("标记为「已淘汰」时请填写淘汰原因，防止后续重复研究")
        self.init_db()
        now_iso = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO strategy_lifecycle (user_id, strategy_id, status, note, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, strategy_id) DO UPDATE SET
                    status = excluded.status,
                    note = excluded.note,
                    updated_at = excluded.updated_at;
                """,
                (int(user_id), str(strategy_id), status, clean_note, now_iso),
            )
            conn.commit()
        return {"strategy_id": strategy_id, "status": status, "label": LIFECYCLE_LABELS[status], "note": clean_note, "updated_at": now_iso}

    @staticmethod
    def derive_status(stored: str | None, running_pods: int, enabled_pods: int) -> str:
        if stored in VALID_LIFECYCLE:
            return stored
        if running_pods > 0 or enabled_pods > 0:
            return "sim"
        return "draft"


class AIAuditStore:
    """Bypass AI strategy audit scorecard (record-only, never blocks orders)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_audit_scores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    pod_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    coin TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    signal_ts TEXT NOT NULL,
                    signal_side TEXT NOT NULL,
                    signal_price REAL NOT NULL,
                    regime_label TEXT NOT NULL DEFAULT '',
                    ai_decision TEXT NOT NULL,
                    ai_reason TEXT NOT NULL DEFAULT '',
                    ai_risk TEXT NOT NULL DEFAULT '',
                    model_label TEXT NOT NULL DEFAULT '',
                    linked_fill_id INTEGER,
                    realized_pnl_usdt REAL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL,
                    settled_at TEXT
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_audit_user ON ai_audit_scores(user_id, created_at DESC);"
            )
            conn.commit()

    def record(self, item: dict[str, Any]) -> dict[str, Any]:
        self.init_db()
        decision = str(item.get("ai_decision") or "WAIT").upper()
        if decision not in ("APPROVE", "REJECT", "WAIT"):
            decision = "WAIT"
        now_iso = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                """
                INSERT INTO ai_audit_scores (
                    user_id, pod_id, strategy_id, coin, timeframe, signal_ts,
                    signal_side, signal_price, regime_label, ai_decision, ai_reason,
                    ai_risk, model_label, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?);
                """,
                (
                    int(item["user_id"]),
                    str(item.get("pod_id") or ""),
                    str(item.get("strategy_id") or ""),
                    str(item.get("coin") or "").upper(),
                    str(item.get("timeframe") or ""),
                    str(item.get("signal_ts") or now_iso),
                    str(item.get("signal_side") or "FLAT").upper(),
                    _safe_float(item.get("signal_price")),
                    str(item.get("regime_label") or ""),
                    decision,
                    str(item.get("ai_reason") or "")[:300],
                    str(item.get("ai_risk") or "")[:300],
                    str(item.get("model_label") or "规则基线"),
                    now_iso,
                ),
            )
            conn.commit()
            rid = int(cur.lastrowid)
        return self.get(rid) or {}

    def get(self, row_id: int) -> dict[str, Any] | None:
        self.init_db()
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM ai_audit_scores WHERE id = ?;", (int(row_id),)).fetchone()
        return dict(row) if row else None

    def list_records(self, user_id: int, limit: int = 80) -> list[dict[str, Any]]:
        self.init_db()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM ai_audit_scores WHERE user_id = ? ORDER BY id DESC LIMIT ?;",
                (int(user_id), max(1, min(200, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def settle_from_fills(self, user_id: int, fills_db: FillsDB) -> int:
        """Auto-settle open audit entries when a subsequent closing fill occurs for the same pod."""
        self.init_db()
        fills_db.init_db()
        with closing(self._connect()) as conn:
            open_rows = conn.execute(
                "SELECT * FROM ai_audit_scores WHERE user_id = ? AND status = 'open' ORDER BY id ASC;",
                (int(user_id),),
            ).fetchall()
        if not open_rows:
            return 0
        settled = 0
        with closing(fills_db._connect()) as fconn:
            for ar in open_rows:
                fill = fconn.execute(
                    """
                    SELECT id, ts_utc, realized_pnl_usdt, fee_usdt, net_pnl_usdt
                    FROM pod_fills
                    WHERE pod_id = ? AND ts_utc > ? AND action IN (?, ?, ?, ?, ?, ?, ?)
                    ORDER BY ts_utc ASC, id ASC LIMIT 1;
                    """,
                    (str(ar["pod_id"]), str(ar["signal_ts"]), *sorted(_CLOSING_ACTIONS)),
                ).fetchone()
                if fill is not None:
                    net = float(fill["net_pnl_usdt"]) if fill["net_pnl_usdt"] is not None else (
                        float(fill["realized_pnl_usdt"] or 0.0) - float(fill["fee_usdt"] or 0.0)
                    )
                    with closing(self._connect()) as conn, conn:
                        conn.execute(
                            """
                            UPDATE ai_audit_scores
                            SET linked_fill_id = ?, realized_pnl_usdt = ?, status = 'settled', settled_at = ?
                            WHERE id = ?;
                            """,
                            (int(fill["id"]), round(net, 4), str(fill["ts_utc"]), int(ar["id"])),
                        )
                        conn.commit()
                    settled += 1
        return settled

    @staticmethod
    def _calc_group_stats(pnls: list[float], base_cap: float = 1500.0) -> dict[str, Any]:
        n = len(pnls)
        if not n:
            return {"trades": 0, "win_rate_pct": None, "net_pnl_usdt": 0.0, "max_dd_pct": 0.0}
        wins = sum(1 for x in pnls if x > 0)
        net = sum(pnls)
        eq = base_cap
        peak = base_cap
        max_dd = 0.0
        for p in pnls:
            eq += p
            if eq > peak:
                peak = eq
            if peak > 0:
                dd = (eq / peak - 1.0) * 100.0
                if dd < max_dd:
                    max_dd = dd
        return {
            "trades": n,
            "win_rate_pct": round(wins / n * 100.0, 1),
            "net_pnl_usdt": round(net, 2),
            "max_dd_pct": round(max_dd, 2),
        }

    def comparison_summary(self, user_id: int) -> dict[str, Any]:
        rows = self.list_records(user_id, limit=200)
        settled = [r for r in rows if r.get("status") == "settled" and r.get("realized_pnl_usdt") is not None]
        raw_pnls = [float(r["realized_pnl_usdt"]) for r in reversed(settled)]
        flt_pnls = [float(r["realized_pnl_usdt"]) for r in reversed(settled) if r.get("ai_decision") == "APPROVE"]
        raw = self._calc_group_stats(raw_pnls)
        flt = self._calc_group_stats(flt_pnls)
        return {
            "total_records": len(rows),
            "open_records": len(rows) - len(settled),
            "settled_records": len(settled),
            "raw": raw,
            "filtered": flt,
            "delta": {
                "trades": flt["trades"] - raw["trades"],
                "win_rate_pct": round(flt["win_rate_pct"] - raw["win_rate_pct"], 1)
                if (flt["win_rate_pct"] is not None and raw["win_rate_pct"] is not None)
                else None,
                "net_pnl_usdt": round(flt["net_pnl_usdt"] - raw["net_pnl_usdt"], 2),
                "max_dd_pct": round(flt["max_dd_pct"] - raw["max_dd_pct"], 2),
            },
        }


def _load_offline_research(output_dir: Path) -> dict[str, Any]:
    rdir = output_dir / "research"
    summary_rows: list[dict[str, Any]] = []
    regime_rows: list[dict[str, Any]] = []
    factors_rows: list[dict[str, Any]] = []

    def _read_csv(path: Path, limit: int = 80) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        try:
            with path.open("r", encoding="utf-8", errors="ignore", newline="") as f:
                return list(csv.DictReader(f))[:limit]
        except Exception:
            return []

    for r in _read_csv(rdir / "summary.csv", 60):
        summary_rows.append(
            {
                "source": r.get("source") or "",
                "strategy": r.get("strategy") or "",
                "coin": r.get("coin") or "",
                "n": int(_safe_float(r.get("n"))),
                "net": round(_safe_float(r.get("net")), 2),
                "gross": round(_safe_float(r.get("gross")), 2),
                "fees": round(_safe_float(r.get("fees")), 2),
                "funding": round(_safe_float(r.get("funding")), 2),
                "win": round(_safe_float(r.get("win")), 1) if r.get("win") else None,
                "pf": round(_safe_float(r.get("pf")), 2) if r.get("pf") else None,
                "mfe": round(_safe_float(r.get("mfe")), 2) if r.get("mfe") else None,
                "mae": round(_safe_float(r.get("mae")), 2) if r.get("mae") else None,
                "capture": round(_safe_float(r.get("capture")), 1) if r.get("capture") else None,
                "giveback": round(_safe_float(r.get("giveback")), 2) if r.get("giveback") else None,
                "no_top5": round(_safe_float(r.get("no_top5")), 2) if r.get("no_top5") else None,
            }
        )
    for r in _read_csv(rdir / "regime.csv", 60):
        if int(_safe_float(r.get("n"))) <= 0:
            continue
        regime_rows.append(
            {
                "source": r.get("source") or "",
                "strategy": r.get("strategy") or "",
                "coin": r.get("coin") or "",
                "trend": r.get("trend") or "unknown",
                "volatility": r.get("volatility") or "unknown",
                "n": int(_safe_float(r.get("n"))),
                "net": round(_safe_float(r.get("net")), 2),
                "win": round(_safe_float(r.get("win")), 1) if r.get("win") else None,
                "mfe": round(_safe_float(r.get("mfe")), 2) if r.get("mfe") else None,
                "mae": round(_safe_float(r.get("mae")), 2) if r.get("mae") else None,
            }
        )
    for r in _read_csv(rdir / "factors.csv", 40):
        factors_rows.append(
            {
                "key": r.get("key") or "",
                "factor": r.get("factor") or "",
                "n": int(_safe_float(r.get("n"))),
                "other_n": int(_safe_float(r.get("other_n"))),
                "mean": round(_safe_float(r.get("mean")), 2),
                "diff": round(_safe_float(r.get("diff")), 2),
                "net": round(_safe_float(r.get("net")), 2),
            }
        )
    return {
        "has_offline": bool(summary_rows or regime_rows or factors_rows),
        "summary": summary_rows,
        "regime": regime_rows,
        "factors": factors_rows,
    }


def match_offline_for_strategy(
    strategy_id: str,
    strategy_name: str,
    offline: dict[str, Any],
) -> dict[str, Any] | None:
    """Map a registered strategy to its offline MFE/MAE & regime research rows."""
    if not offline or not offline.get("has_offline"):
        return None
    sid = str(strategy_id or "").lower()
    sname = str(strategy_name or "").lower()
    keys: set[str] = set()
    if "atr_trend" in sid or "atr 趋势" in sname or "atr趋势" in sname:
        keys.add("atr4h")
    if "tsmom" in sid or "d5" in sname or "动量" in sname and "神经" not in sname:
        keys.update({"D5", "momentum", "B15"})
    if "neural" in sid or "神经动量" in sname:
        keys.add("nm_1h_4h_be")
    if "dip" in sid or "回调" in sname:
        keys.add("dip_4h_1d_hwr")
    if "grid" in sid or "网格" in sname:
        keys.add("grid_15m_wide")
    if "鳄鱼" in sname or "碎形" in sname or "fractal" in sid or "alligator" in sid:
        keys.update({"fractal4h", "fa_1h_4h_be"})
    if "turtle" in sid or "海龟" in sname:
        keys.add("turtle")
    if "squeeze" in sid or "收缩" in sname:
        keys.add("squeeze")
    if not keys:
        return None

    sum_rows = [r for r in (offline.get("summary") or []) if r.get("strategy") in keys and int(r.get("n") or 0) > 0]
    reg_rows = [r for r in (offline.get("regime") or []) if r.get("strategy") in keys and int(r.get("n") or 0) > 0]
    if not sum_rows:
        return None
    total_n = sum(int(r["n"]) for r in sum_rows)
    w_mfe = sum(float(r["mfe"]) * int(r["n"]) for r in sum_rows if r.get("mfe") is not None)
    n_mfe = sum(int(r["n"]) for r in sum_rows if r.get("mfe") is not None)
    w_mae = sum(float(r["mae"]) * int(r["n"]) for r in sum_rows if r.get("mae") is not None)
    n_mae = sum(int(r["n"]) for r in sum_rows if r.get("mae") is not None)
    w_cap = sum(float(r["capture"]) * int(r["n"]) for r in sum_rows if r.get("capture") is not None)
    n_cap = sum(int(r["n"]) for r in sum_rows if r.get("capture") is not None)
    net_sum = sum(float(r.get("net") or 0.0) for r in sum_rows)
    fee_sum = sum(float(r.get("fees") or 0.0) for r in sum_rows)
    return {
        "samples": total_n,
        "net": round(net_sum, 2),
        "fees": round(fee_sum, 2),
        "mfe": round(w_mfe / n_mfe, 2) if n_mfe else None,
        "mae": round(w_mae / n_mae, 2) if n_mae else None,
        "capture": round(w_cap / n_cap, 1) if n_cap else None,
        "rows": sum_rows[:6],
        "regimes": reg_rows[:8],
    }


def build_diagnostics(
    fills_db: FillsDB,
    pod_name_map: dict[str, dict[str, str]],
    output_dir: Path,
    active_pod_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build live tenant attribution + offline MFE/MAE & regime research report."""
    fills_db.init_db()
    with closing(fills_db._connect()) as conn:
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM pod_fills ORDER BY ts_utc ASC, id ASC;").fetchall()
        ]

    active_coins: set[str] = set()
    if active_pod_ids is not None:
        for pid in active_pod_ids:
            meta = pod_name_map.get(pid) or {}
            c = str(meta.get("coin") or "").upper()
            if c:
                for part in c.split("/"):
                    if part.strip():
                        active_coins.add(part.strip())

    total_fees = 0.0
    total_funding = 0.0
    total_gross = 0.0
    total_net = 0.0
    filtered_count = 0
    closing_pnls: list[float] = []
    by_strat: dict[str, dict[str, Any]] = {}
    by_coin: dict[str, dict[str, Any]] = {}

    for r in rows:
        act = str(r.get("action") or "")
        pid = str(r.get("pod_id") or "")
        coin = str(r.get("coin") or "").upper() or "账户"
        if active_pod_ids is not None:
            if act == "FUNDING":
                if active_coins and coin not in active_coins:
                    continue
            elif act == "ADJUSTMENT":
                continue
            elif pid not in active_pod_ids:
                continue
        filtered_count += 1
        meta = pod_name_map.get(pid) or {}
        strat_key = str(r.get("strategy_id") or meta.get("strategy_id") or ("__funding__" if act in _NON_TRADE_ACTIONS else pid or "other"))
        fee = _safe_float(r.get("fee_usdt"))
        realized = _safe_float(r.get("realized_pnl_usdt"))
        net = _safe_float(r.get("net_pnl_usdt"), realized - fee)

        if act == "FUNDING":
            total_funding += net
            continue
        if act == "ADJUSTMENT":
            continue

        total_fees += fee
        total_gross += realized
        total_net += realized - fee
        is_close = act in _CLOSING_ACTIONS

        for bucket, key in ((by_strat, strat_key), (by_coin, coin)):
            b = bucket.setdefault(
                key,
                {
                    "key": key,
                    "label": meta.get("name") or key if bucket is by_strat else key,
                    "fills": 0,
                    "closes": 0,
                    "wins": 0,
                    "gross": 0.0,
                    "fees": 0.0,
                    "net": 0.0,
                    "pnls": [],
                },
            )
            b["fills"] += 1
            b["fees"] += fee
            b["gross"] += realized
            b["net"] += realized - fee
            if is_close:
                b["closes"] += 1
                b["pnls"].append(net)
                if net > 0:
                    b["wins"] += 1
        if is_close:
            closing_pnls.append(net)

    def _finalize(bucket: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for b in bucket.values():
            pnls = b.pop("pnls")
            pos_sum = sum(x for x in pnls if x > 0)
            neg_sum = abs(sum(x for x in pnls if x < 0))
            pf = round(pos_sum / neg_sum, 2) if neg_sum > 1e-9 else None
            no_best = round(sum(pnls) - max(pnls), 2) if len(pnls) > 1 else (0.0 if pnls else 0.0)
            out.append(
                {
                    **b,
                    "gross": round(b["gross"], 2),
                    "fees": round(b["fees"], 4),
                    "net": round(b["net"], 2),
                    "win_rate_pct": round(b["wins"] / b["closes"] * 100.0, 1) if b["closes"] else None,
                    "profit_factor": pf,
                    "expectancy": round(sum(pnls) / len(pnls), 2) if pnls else None,
                    "without_best_pnl": no_best,
                }
            )
        out.sort(key=lambda x: x["net"], reverse=True)
        return out

    wins_all = sum(1 for x in closing_pnls if x > 0)
    pos_all = sum(x for x in closing_pnls if x > 0)
    neg_all = abs(sum(x for x in closing_pnls if x < 0))
    fee_ratio = round(total_fees / abs(total_gross) * 100.0, 1) if abs(total_gross) > 1e-6 else None
    overall_net = round(total_net + total_funding, 2)

    insights: list[dict[str, Any]] = []
    if len(closing_pnls) < 15:
        insights.append(
            {
                "level": "warn",
                "title": "线上闭环样本仍偏少",
                "detail": f"当前累计闭环平仓 {len(closing_pnls)} 笔，尚不足以对策略胜率与盈亏比下统计结论；请结合下方历史回测 MFE/MAE 一起判断。",
                "sample_n": len(closing_pnls),
            }
        )
    if total_fees > 0 and (total_gross <= 0 or total_fees > total_gross * 0.4):
        insights.append(
            {
                "level": "err",
                "title": "手续费侵蚀偏高",
                "detail": f"累计交易手续费 {total_fees:.2f} U，已实现毛利 {total_gross:.2f} U（资金费率 {total_funding:+.2f} U）。需警惕小周期频繁交易。",
                "sample_n": len(rows),
            }
        )
    strat_list = _finalize(by_strat)
    coin_list = _finalize(by_coin)
    if strat_list and strat_list[-1]["net"] < -5.0:
        worst = strat_list[-1]
        insights.append(
            {
                "level": "warn",
                "title": f"亏损集中：{worst['label']}",
                "detail": f"累计净盈亏 {worst['net']:+.2f} U（平仓 {worst['closes']} 笔，胜率 {worst['win_rate_pct'] if worst['win_rate_pct'] is not None else '-'}%），建议结合市场状态复核是否暂停观察。",
                "sample_n": worst["closes"],
            }
        )
    if not insights:
        insights.append(
            {
                "level": "ok",
                "title": "当前账本成本与回撤处于受控区间",
                "detail": f"累计净盈亏（含资金费）{overall_net:+.2f} U，手续费 {total_fees:.4f} U，继续保持前向模拟验证。",
                "sample_n": len(closing_pnls),
            }
        )

    return {
        "live": {
            "total_fills": filtered_count,
            "closing_trades": len(closing_pnls),
            "win_rate_pct": round(wins_all / len(closing_pnls) * 100.0, 1) if closing_pnls else None,
            "gross_pnl_usdt": round(total_gross, 2),
            "fees_usdt": round(total_fees, 4),
            "funding_usdt": round(total_funding, 4),
            "net_pnl_usdt": overall_net,
            "profit_factor": round(pos_all / neg_all, 2) if neg_all > 1e-9 else None,
            "fee_to_gross_pct": fee_ratio,
            "by_strategy": strat_list,
            "by_coin": coin_list,
        },
        "insights": insights,
        "offline": _load_offline_research(output_dir),
    }


def evaluate_bypass_deterministic(pod_row: dict[str, Any], regime: dict[str, Any] | None) -> dict[str, str]:
    """Deterministic fallback bypass audit when LLM is disabled or unreachable."""
    reg_code = (regime or {}).get("code") or "unknown"
    reg_lbl = (regime or {}).get("label") or "未知"
    side = str(pod_row.get("side") or "FLAT").upper()
    tf = str(pod_row.get("timeframe") or "4H").upper()

    if side == "LONG" and reg_code in ("trend_down", "range_down"):
        return {
            "decision": "REJECT",
            "reason": f"当前 {tf} 市场环境偏空（{reg_lbl}），逆势做多易冲高回落。",
            "risk": "若放量反转突破关键压力位，可能错过右侧趋势。",
            "model_label": "规则基线",
        }
    if side == "SHORT" and reg_code in ("trend_up", "range_up"):
        return {
            "decision": "REJECT",
            "reason": f"当前 {tf} 市场环境偏多（{reg_lbl}），逆势做空易遭逼空止损。",
            "risk": "若遇重大利空突发下跌，可能错过左侧入场。",
            "model_label": "规则基线",
        }
    if reg_code == "high_vol":
        return {
            "decision": "WAIT",
            "reason": f"波动率偏高（{reg_lbl}），易插针扫止损，建议等待波动收敛。",
            "risk": "高波动期也可能出现急趋势行情。",
            "model_label": "规则基线",
        }
    if side == "FLAT" and reg_code in ("range_up", "range_down", "weak_trend"):
        return {
            "decision": "WAIT",
            "reason": f"当前处于{reg_lbl}，等待结构突破确认后再评估入场质量。",
            "risk": "震荡末端可能快速启动新趋势。",
            "model_label": "规则基线",
        }
    return {
        "decision": "APPROVE",
        "reason": f"信号方向与市场环境（{reg_lbl}）未发生明显冲突，符合观察条件。",
        "risk": "仍需严格执行既定止损与单笔风险预算。",
        "model_label": "规则基线",
    }


def generate_researcher_diagnosis(
    diagnostics: dict[str, Any],
    regimes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Generate structured evidence-backed diagnosis (LLM if ready, else deterministic summary)."""
    live = diagnostics.get("live") or {}
    insights = diagnostics.get("insights") or []
    offline = diagnostics.get("offline") or {}
    reg_line = "、".join(f"{r['coin']} {r['label']}" for r in regimes[:4]) or "暂无行情状态"

    summary_points = [f"{i['title']}：{i['detail']}" for i in insights[:4]]
    recommendations = [
        f"当前市场环境（{reg_line}）：震荡或逆势阶段尽量减少 4H 突破追单，优先观察信号质量。",
        f"线上闭环样本 {live.get('closing_trades', 0)} 笔，净盈亏 {live.get('net_pnl_usdt', 0):+.2f} U；样本不足 20 笔前不因短期盈亏频繁改参。",
    ]
    if offline.get("has_offline"):
        recommendations.append("已读取离线历史回测 MFE/MAE 数据，可结合策略体检页逐策略检查盈利捕获率与费用占比。")

    return {
        "model_label": "数据归因引擎（附统计依据）",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "headline": f"线上累计闭环 {live.get('closing_trades', 0)} 笔 · 净盈亏 {live.get('net_pnl_usdt', 0):+.2f} U · 手续费 {live.get('fees_usdt', 0):.2f} U",
        "findings": summary_points,
        "recommendations": recommendations,
        "sample_basis": {
            "total_fills": live.get("total_fills", 0),
            "closing_trades": live.get("closing_trades", 0),
            "offline_rows": len(offline.get("summary") or []),
        },
    }
