"""SQLite (WAL mode) persistent fills ledger and historical log backfill for Quant Lab Pods."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import Any

DEFAULT_FILLS_DB_PATH = Path("state") / "quant.db"

_COIN_MULT: dict[str, float] = {
    "BTC": 0.01,
    "ETH": 0.1,
    "SOL": 1.0,
    "DOGE": 1000.0,
    "XRP": 100.0,
    "BNB": 0.01,
    "AVAX": 1.0,
    "LINK": 1.0,
    "ADA": 100.0,
    "SUI": 1.0,
}

_CLOSING_ACTIONS = (
    "CLOSE_LONG",
    "CLOSE_SHORT",
    "REDUCE_LONG",
    "REDUCE_SHORT",
    "FLIP_TO_LONG",
    "FLIP_TO_SHORT",
    "MANUAL_CLOSE",
)
_OPENING_ACTIONS = (
    "OPEN_LONG",
    "OPEN_SHORT",
    "ADD_LONG",
    "ADD_SHORT",
)

_LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+\[(\w+)\]\s+([^:]+):\s*(.*)$")
_ORDER_FILLED_RE = re.compile(
    r"OrderFilled\("
    r"instrument_id=([^,\s]+).*?"
    r"venue_order_id=([^,\s]+).*?"
    r"trade_id=([^,\s]+).*?"
    r"order_side=([^,\s]+).*?"
    r"order_type=([^,\s]+).*?"
    r"last_qty=([0-9_]+(?:\.[0-9_]+)?).*?"
    r"last_px=([0-9_]+(?:\.[0-9_]+)?)\s+\w+.*?"
    r"commission=([0-9_]+(?:\.[0-9_]+)?)\s+(\w+).*?"
    r"liquidity_side=([^,\s]+).*?"
    r"ts_event=(\d+)"
)
_POD_FILL_RE = re.compile(
    r"\[([^|\]]+)\|([^\]]+)\]\s+Fill\s+(BUY|SELL)\s+qty=([0-9.]+)\s+@\s+([0-9.]+)\s*\|\s*"
    r"pod_qty=([+-]?[0-9.]+)\s*\|\s*pod_eq=([+-]?[0-9.]+)\s+USDT"
)
_GRID_ENTRY_RE = re.compile(r"Grid entry filled:\s*(L\d+)")
_GRID_TP_RE = re.compile(r"Grid TP filled:\s*(L\d+)")
_GRID_RESET_RE = re.compile(r"Grid reset \(([^)]+)\)")


def classify_fill_action(old_qty: float, signed_fill: float, manual: bool = False) -> str:
    """Classify a fill into semantic position lifecycle action."""
    if manual:
        return "MANUAL_CLOSE"
    if abs(old_qty) <= 1e-12:
        return "OPEN_LONG" if signed_fill > 0 else "OPEN_SHORT"
    if old_qty * signed_fill > 0:
        return "ADD_LONG" if old_qty > 0 else "ADD_SHORT"
    new_qty = old_qty + signed_fill
    if abs(new_qty) <= 1e-12:
        return "CLOSE_LONG" if old_qty > 0 else "CLOSE_SHORT"
    if new_qty * old_qty < 0:
        return "FLIP_TO_LONG" if new_qty > 0 else "FLIP_TO_SHORT"
    return "REDUCE_LONG" if old_qty > 0 else "REDUCE_SHORT"


def _utc_iso_to_bj(ts_utc: str) -> str:
    """Convert a UTC ISO timestamp string to Beijing time (MM-DD HH:MM:SS)."""
    if not ts_utc:
        return ""
    try:
        clean = ts_utc.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        bj = dt.astimezone(timezone(timedelta(hours=8)))
        return bj.strftime("%m-%d %H:%M:%S")
    except Exception:
        return ts_utc[:19].replace("T", " ")


def _parse_utc_dt(ts_utc: str) -> datetime | None:
    try:
        clean = ts_utc.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


class FillsDB:
    """Thread- and multi-process-safe SQLite store (WAL mode) for pod trade fills."""

    def __init__(self, db_path: Path = DEFAULT_FILLS_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def init_db(self) -> None:
        """Create pod_fills table and indexes if they do not exist."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pod_fills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    ts_ns INTEGER NOT NULL DEFAULT 0,
                    pod_id TEXT NOT NULL,
                    pod_name TEXT NOT NULL DEFAULT '',
                    coin TEXT NOT NULL DEFAULT '',
                    instrument_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL DEFAULT '',
                    side TEXT NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    order_type TEXT NOT NULL DEFAULT '',
                    liquidity TEXT NOT NULL DEFAULT '',
                    qty REAL NOT NULL,
                    price REAL NOT NULL,
                    notional_usdt REAL NOT NULL DEFAULT 0.0,
                    fee_usdt REAL NOT NULL DEFAULT 0.0,
                    realized_pnl_usdt REAL,
                    net_pnl_usdt REAL,
                    pos_before REAL NOT NULL DEFAULT 0.0,
                    pos_after REAL NOT NULL DEFAULT 0.0,
                    entry_price_after REAL,
                    equity_after REAL,
                    venue_order_id TEXT NOT NULL DEFAULT '',
                    trade_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'live',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_pod_fills_dedup
                ON pod_fills(pod_id, trade_id)
                WHERE trade_id != '';
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pod_fills_pod_ts
                ON pod_fills(pod_id, ts_utc DESC, id DESC);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pod_fills_ts
                ON pod_fills(ts_utc DESC, id DESC);
                """
            )
            conn.commit()

    def record_fill(self, rec: dict[str, Any]) -> bool:
        """Insert a structured fill row; returns False if ignored by deduplication."""
        self.init_db()
        now_iso = datetime.now(timezone.utc).isoformat()
        ts_utc = str(rec.get("ts_utc") or now_iso)
        instrument_id = str(rec.get("instrument_id") or "")
        coin = str(rec.get("coin") or (instrument_id.split("-")[0] if "-" in instrument_id else ""))
        qty = float(rec.get("qty") or 0.0)
        price = float(rec.get("price") or 0.0)
        fee_usdt = float(rec.get("fee_usdt") or 0.0)
        realized = rec.get("realized_pnl_usdt")
        realized_f = float(realized) if realized is not None else None
        net_pnl = rec.get("net_pnl_usdt")
        if net_pnl is None and realized_f is not None:
            net_pnl_f: float | None = realized_f - fee_usdt
        else:
            net_pnl_f = float(net_pnl) if net_pnl is not None else None

        params = (
            ts_utc,
            int(rec.get("ts_ns") or 0),
            str(rec.get("pod_id") or ""),
            str(rec.get("pod_name") or ""),
            coin,
            instrument_id,
            str(rec.get("strategy_id") or ""),
            str(rec.get("side") or "").upper(),
            str(rec.get("action") or ""),
            str(rec.get("reason") or ""),
            str(rec.get("order_type") or "").upper(),
            str(rec.get("liquidity") or "").upper(),
            qty,
            price,
            float(rec.get("notional_usdt") or 0.0),
            fee_usdt,
            realized_f,
            net_pnl_f,
            float(rec.get("pos_before") or 0.0),
            float(rec.get("pos_after") or 0.0),
            float(rec["entry_price_after"]) if rec.get("entry_price_after") is not None else None,
            float(rec["equity_after"]) if rec.get("equity_after") is not None else None,
            str(rec.get("venue_order_id") or ""),
            str(rec.get("trade_id") or ""),
            str(rec.get("source") or "live"),
            str(rec.get("created_at") or now_iso),
        )
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO pod_fills (
                    ts_utc, ts_ns, pod_id, pod_name, coin, instrument_id, strategy_id,
                    side, action, reason, order_type, liquidity,
                    qty, price, notional_usdt, fee_usdt, realized_pnl_usdt, net_pnl_usdt,
                    pos_before, pos_after, entry_price_after, equity_after,
                    venue_order_id, trade_id, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                params,
            )
            conn.commit()
            return cur.rowcount > 0

    def query_fills(
        self,
        pod_id: str | None = None,
        category: str = "all",
        limit: int = 80,
        offset: int = 0,
        initial_capital_usdt: float | None = None,
        coin: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        """Query fills with coin/pod/days/category filter, aggregate KPI summary, and optional equity curve."""
        self.init_db()
        clauses: list[str] = []
        args: list[Any] = []
        if pod_id:
            clauses.append("pod_id = ?")
            args.append(pod_id)
        if coin and coin.strip():
            clauses.append("UPPER(coin) = ?")
            args.append(coin.strip().upper())
        if days is not None and int(days) > 0:
            d_val = int(days)
            if d_val == 1:
                bj_now = datetime.now(timezone(timedelta(hours=8)))
                bj_midnight = bj_now.replace(hour=0, minute=0, second=0, microsecond=0)
                cutoff = bj_midnight.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            else:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=d_val)).strftime("%Y-%m-%dT%H:%M:%S")
            clauses.append("ts_utc >= ?")
            args.append(cutoff)
        if category == "close":
            placeholders = ",".join("?" for _ in _CLOSING_ACTIONS)
            clauses.append(f"action IN ({placeholders})")
            args.extend(_CLOSING_ACTIONS)
        elif category == "open":
            placeholders = ",".join("?" for _ in _OPENING_ACTIONS)
            clauses.append(f"action IN ({placeholders})")
            args.extend(_OPENING_ACTIONS)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        with self._connect() as conn:
            coin_rows = conn.execute(
                "SELECT DISTINCT UPPER(coin) AS coin FROM pod_fills WHERE TRIM(coin) != '' ORDER BY coin ASC;"
            ).fetchall()
            rows = conn.execute(
                f"""
                SELECT * FROM pod_fills
                {where_sql}
                ORDER BY ts_utc DESC, id DESC
                LIMIT ? OFFSET ?;
                """,
                [*args, safe_limit, safe_offset],
            ).fetchall()

            sum_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_fills,
                    SUM(CASE WHEN realized_pnl_usdt IS NOT NULL THEN 1 ELSE 0 END) AS closing_fills,
                    COALESCE(SUM(COALESCE(realized_pnl_usdt, 0.0)), 0.0) AS realized_pnl_usdt,
                    COALESCE(SUM(fee_usdt), 0.0) AS total_fees_usdt,
                    SUM(CASE WHEN net_pnl_usdt IS NOT NULL AND net_pnl_usdt > 0 THEN 1 ELSE 0 END) AS wins,
                    SUM(CASE WHEN UPPER(liquidity) = 'MAKER' THEN 1 ELSE 0 END) AS maker_count,
                    SUM(CASE WHEN UPPER(liquidity) = 'TAKER' THEN 1 ELSE 0 END) AS taker_count
                FROM pod_fills
                {where_sql};
                """,
                args,
            ).fetchone()

            equity_curve: list[dict[str, Any]] = []
            if pod_id:
                eq_rows = conn.execute(
                    """
                    SELECT ts_utc, equity_after, action, price, net_pnl_usdt
                    FROM pod_fills
                    WHERE pod_id = ? AND equity_after IS NOT NULL
                    ORDER BY ts_utc ASC, id ASC;
                    """,
                    [pod_id],
                ).fetchall()
                if initial_capital_usdt is not None:
                    equity_curve.append(
                        {
                            "ts_bj": "初始",
                            "equity_after": round(float(initial_capital_usdt), 2),
                            "action": "INIT",
                            "price": None,
                            "net_pnl_usdt": None,
                        }
                    )
                for er in eq_rows:
                    equity_curve.append(
                        {
                            "ts_bj": _utc_iso_to_bj(str(er["ts_utc"])),
                            "equity_after": round(float(er["equity_after"]), 2),
                            "action": str(er["action"]),
                            "price": round(float(er["price"]), 4) if er["price"] is not None else None,
                            "net_pnl_usdt": (
                                round(float(er["net_pnl_usdt"]), 4)
                                if er["net_pnl_usdt"] is not None
                                else None
                            ),
                        }
                    )

        fills: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["ts_bj"] = _utc_iso_to_bj(str(item.get("ts_utc") or ""))
            fills.append(item)

        total_fills = int(sum_row["total_fills"] or 0) if sum_row else 0
        closing_fills = int(sum_row["closing_fills"] or 0) if sum_row else 0
        realized_sum = float(sum_row["realized_pnl_usdt"] or 0.0) if sum_row else 0.0
        fees_sum = float(sum_row["total_fees_usdt"] or 0.0) if sum_row else 0.0
        wins = int(sum_row["wins"] or 0) if sum_row else 0
        maker_cnt = int(sum_row["maker_count"] or 0) if sum_row else 0
        taker_cnt = int(sum_row["taker_count"] or 0) if sum_row else 0
        liq_total = maker_cnt + taker_cnt

        summary = {
            "total_fills": total_fills,
            "closing_fills": closing_fills,
            "realized_pnl_usdt": round(realized_sum, 4),
            "total_fees_usdt": round(fees_sum, 4),
            "net_pnl_usdt": round(realized_sum - fees_sum, 4),
            "wins": wins,
            "win_rate_pct": round(wins / closing_fills * 100.0, 1) if closing_fills > 0 else None,
            "maker_count": maker_cnt,
            "taker_count": taker_cnt,
            "maker_ratio_pct": round(maker_cnt / liq_total * 100.0, 1) if liq_total > 0 else None,
        }

        out: dict[str, Any] = {
            "fills": fills,
            "total": total_fills,
            "summary": summary,
            "available_coins": [str(r["coin"]) for r in coin_rows],
        }
        if pod_id:
            out["equity_curve"] = equity_curve
        return out

    def count_by_pod(self) -> dict[str, dict[str, Any]]:
        """Return fill counts and aggregated realized/fee stats keyed by pod_id."""
        self.init_db()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    pod_id,
                    COUNT(*) AS fill_count,
                    SUM(CASE WHEN realized_pnl_usdt IS NOT NULL THEN 1 ELSE 0 END) AS closing_count,
                    COALESCE(SUM(COALESCE(realized_pnl_usdt, 0.0)), 0.0) AS realized_pnl_usdt,
                    COALESCE(SUM(fee_usdt), 0.0) AS total_fees_usdt
                FROM pod_fills
                GROUP BY pod_id;
                """
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            realized = float(r["realized_pnl_usdt"] or 0.0)
            fees = float(r["total_fees_usdt"] or 0.0)
            out[str(r["pod_id"])] = {
                "fill_count": int(r["fill_count"] or 0),
                "closing_count": int(r["closing_count"] or 0),
                "realized_pnl_usdt": round(realized, 4),
                "total_fees_usdt": round(fees, 4),
                "net_pnl_usdt": round(realized - fees, 4),
            }
        return out


def backfill_fills_from_logs(
    logs_dir: Path,
    pods_cfg: Any,
    db_path: Path = DEFAULT_FILLS_DB_PATH,
) -> dict[str, Any]:
    """Parse historical OrderFilled + Fill lines from pod_*_console.log into SQLite."""
    db = FillsDB(db_path)
    db.init_db()
    inserted_total = 0
    skipped_total = 0
    per_pod: dict[str, dict[str, int]] = {}

    for pod in getattr(pods_cfg, "pods", []):
        pod_id = str(pod.pod_id)
        safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in pod_id.strip())
        log_path = Path(logs_dir) / f"pod_{safe_id}_console.log"
        pod_ins = 0
        pod_skip = 0
        if not log_path.exists():
            per_pod[pod_id] = {"inserted": 0, "skipped": 0}
            continue

        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        old_qty = 0.0
        entry_price: float | None = None
        last_reset_reason = ""
        last_reset_dt: datetime | None = None

        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            m_ts = _LOG_TS_RE.match(line)
            if not m_ts:
                i += 1
                continue
            ts_iso = m_ts.group(1)
            msg = m_ts.group(4)

            m_reset = _GRID_RESET_RE.search(msg)
            if m_reset:
                last_reset_reason = m_reset.group(1).strip()
                last_reset_dt = _parse_utc_dt(ts_iso)
                i += 1
                continue

            m_of = _ORDER_FILLED_RE.search(msg)
            if not m_of:
                i += 1
                continue

            inst_id = m_of.group(1)
            venue_order_id = m_of.group(2)
            trade_id = m_of.group(3)
            side = m_of.group(4).upper()
            order_type = m_of.group(5).upper()
            fill_qty = float(m_of.group(6).replace("_", ""))
            fill_px = float(m_of.group(7).replace("_", ""))
            comm_val = float(m_of.group(8).replace("_", ""))
            comm_ccy = m_of.group(9).upper()
            liquidity = m_of.group(10).upper()
            ts_ns = int(m_of.group(11))

            coin = inst_id.split("-")[0] if "-" in inst_id else ""
            mult = _COIN_MULT.get(coin, 1.0)
            fee_usdt = comm_val if comm_ccy == "USDT" else comm_val * fill_px

            # Look ahead up to 4 lines for matching Fill summary and Grid entry/TP reason
            equity_after: float | None = None
            reason = ""
            for j in range(i + 1, min(i + 5, n)):
                nxt = lines[j]
                if "OrderFilled(" in nxt:
                    break
                m_pf = _POD_FILL_RE.search(nxt)
                if m_pf and m_pf.group(1) == pod_id and m_pf.group(2) == inst_id:
                    equity_after = float(m_pf.group(7))
                    continue
                m_ge = _GRID_ENTRY_RE.search(nxt)
                if m_ge:
                    reason = f"网格开仓 {m_ge.group(1)}"
                    continue
                m_gt = _GRID_TP_RE.search(nxt)
                if m_gt:
                    reason = f"网格止盈 {m_gt.group(1)}"
                    continue

            signed_fill = fill_qty if side == "BUY" else -fill_qty
            action = classify_fill_action(old_qty, signed_fill)
            pos_before = old_qty
            realized_val: float | None = None

            if abs(old_qty) <= 1e-12:
                new_qty = signed_fill
                entry_price = fill_px
            elif old_qty * signed_fill > 0:
                total_abs = abs(old_qty) + fill_qty
                prev_px = entry_price if entry_price is not None else fill_px
                entry_price = (abs(old_qty) * prev_px + fill_qty * fill_px) / total_abs
                new_qty = old_qty + signed_fill
            else:
                closed_abs = min(abs(old_qty), fill_qty)
                old_sign = 1.0 if old_qty > 0 else -1.0
                prev_px = entry_price if entry_price is not None else fill_px
                realized_val = old_sign * closed_abs * mult * (fill_px - prev_px)
                new_qty = old_qty + signed_fill
                if abs(new_qty) <= 1e-12:
                    new_qty = 0.0
                    entry_price = None
                elif new_qty * old_qty < 0:
                    entry_price = fill_px

            if not reason and last_reset_reason and action.startswith(("CLOSE", "REDUCE", "FLIP")):
                cur_dt = _parse_utc_dt(ts_iso)
                if cur_dt and last_reset_dt and abs((cur_dt - last_reset_dt).total_seconds()) <= 15.0:
                    reason = f"网格重置({last_reset_reason})"

            net_pnl_val = (realized_val - fee_usdt) if realized_val is not None else None
            inserted = db.record_fill(
                {
                    "ts_utc": ts_iso,
                    "ts_ns": ts_ns,
                    "pod_id": pod_id,
                    "pod_name": str(pod.name),
                    "coin": coin,
                    "instrument_id": inst_id,
                    "strategy_id": str(pod.strategy_id),
                    "side": side,
                    "action": action,
                    "reason": reason,
                    "order_type": order_type,
                    "liquidity": liquidity,
                    "qty": fill_qty,
                    "price": fill_px,
                    "notional_usdt": fill_qty * mult * fill_px,
                    "fee_usdt": fee_usdt,
                    "realized_pnl_usdt": realized_val,
                    "net_pnl_usdt": net_pnl_val,
                    "pos_before": pos_before,
                    "pos_after": new_qty,
                    "entry_price_after": entry_price,
                    "equity_after": equity_after,
                    "venue_order_id": venue_order_id,
                    "trade_id": trade_id,
                    "source": "backfill",
                }
            )
            if inserted:
                pod_ins += 1
            else:
                pod_skip += 1

            old_qty = new_qty
            i += 1

        inserted_total += pod_ins
        skipped_total += pod_skip
        per_pod[pod_id] = {"inserted": pod_ins, "skipped": pod_skip}

    return {
        "inserted": inserted_total,
        "skipped": skipped_total,
        "per_pod": per_pod,
    }
