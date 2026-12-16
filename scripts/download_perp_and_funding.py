"""Download Binance and OKX perpetual klines and historical funding rates."""

from __future__ import annotations

import argparse
import io
import sys
import time
import zipfile
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from download_binance_klines import INTERVAL_DELTAS  # noqa: E402
from download_binance_klines import download_zip  # noqa: E402
from download_binance_klines import iter_month_days  # noqa: E402
from download_binance_klines import iter_months  # noqa: E402
from download_binance_klines import parse_kline_zip  # noqa: E402

BINANCE_UM_MONTHLY_KLINES = "https://data.binance.vision/data/futures/um/monthly/klines"
BINANCE_UM_DAILY_KLINES = "https://data.binance.vision/data/futures/um/daily/klines"
BINANCE_UM_MONTHLY_FUNDING = "https://data.binance.vision/data/futures/um/monthly/fundingRate"
BINANCE_FAPI_FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"

OKX_HISTORY_CANDLES_URL = "https://www.okx.com/api/v5/market/history-candles"
OKX_FUNDING_HISTORY_URL = "https://www.okx.com/api/v5/public/funding-rate-history"
OKX_CDN_LIST_URL = "https://www.okx.com/priapi/v5/broker/public/orderRecord"
OKX_CDN_BASE_URL = "https://static.okx.com"


def _month_range_ms(ym: str) -> tuple[int, int]:
    """Return UTC (start_ms, end_ms) covering the full month YYYY-MM."""
    start_dt = datetime.strptime(ym, "%Y-%m").replace(tzinfo=timezone.utc)
    if start_dt.month == 12:
        next_dt = start_dt.replace(year=start_dt.year + 1, month=1)
    else:
        next_dt = start_dt.replace(month=start_dt.month + 1)
    return int(start_dt.timestamp() * 1000), int(next_dt.timestamp() * 1000) - 1


def download_binance_perp_klines(
    session: requests.Session,
    symbol: str,
    interval: str,
    start_ym: str,
    end_ym: str,
    out_path: Path,
    raw_dir: Path,
    force: bool = False,
) -> Path:
    """Download Binance USD-M perpetual klines using monthly zips + daily fallback."""
    if out_path.exists() and not force:
        df_existing = pd.read_csv(out_path)
        if not df_existing.empty:
            print(
                f"[cache] {out_path} ({len(df_existing)} rows, "
                f"{df_existing['timestamp'].iloc[0]} -> {df_existing['timestamp'].iloc[-1]})"
            )
            return out_path

    interval_delta = INTERVAL_DELTAS[interval]
    yesterday_utc = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    frames: list[pd.DataFrame] = []

    for ym in iter_months(start_ym, end_ym):
        monthly_name = f"{symbol}-PERP-{interval}-{ym}.zip"
        monthly_url = f"{BINANCE_UM_MONTHLY_KLINES}/{symbol}/{interval}/{symbol}-{interval}-{ym}.zip"
        monthly_path = download_zip(session, monthly_url, raw_dir / monthly_name)
        if monthly_path is not None:
            frames.append(parse_kline_zip(monthly_path, interval_delta))
            continue

        print(f"[fallback] Binance UM klines {ym} -> daily")
        for day_str in iter_month_days(ym, yesterday_utc):
            daily_name = f"{symbol}-PERP-{interval}-{day_str}.zip"
            daily_url = f"{BINANCE_UM_DAILY_KLINES}/{symbol}/{interval}/{symbol}-{interval}-{day_str}.zip"
            daily_path = download_zip(session, daily_url, raw_dir / daily_name)
            if daily_path is None:
                print(f"[missing] {daily_url}")
            else:
                frames.append(parse_kline_zip(daily_path, interval_delta))

    if not frames:
        raise ValueError(f"No Binance perpetual kline data found for {symbol} {start_ym}..{end_ym}")

    combined = (
        pd.concat(frames, ignore_index=True)
        .sort_values("timestamp")
        .drop_duplicates(subset=["timestamp"])
        .reset_index(drop=True)
    )
    if combined.isna().any().any():
        raise ValueError(f"NaNs found in {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined["timestamp"] = combined["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    combined.to_csv(out_path, index=False)
    print(
        f"[saved] {out_path}: {len(combined)} rows "
        f"({combined['timestamp'].iloc[0]} -> {combined['timestamp'].iloc[-1]})"
    )
    return out_path


def _parse_binance_funding_zip(zip_path: Path) -> pd.DataFrame:
    """Parse a Binance fundingRate monthly zip into timestamp, funding_rate."""
    with zipfile.ZipFile(zip_path) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            raise ValueError(f"No CSV found in {zip_path}")
        raw_bytes = zf.read(csv_names[0])

    first_line = raw_bytes.splitlines()[0].decode("utf-8", errors="ignore").lower()
    has_header = "calc_time" in first_line or "funding" in first_line
    df = pd.read_csv(
        io.BytesIO(raw_bytes),
        header=0 if has_header else None,
        names=None if has_header else ["calc_time", "funding_interval_hours", "last_funding_rate"],
    )
    ts_raw = pd.to_numeric(df["calc_time"], errors="raise")
    unit = "us" if ts_raw.abs().median() > 1e14 else "ms"
    dt = pd.to_datetime(ts_raw, unit=unit, utc=True).dt.round("min")
    rate = pd.to_numeric(df["last_funding_rate"], errors="raise")
    return pd.DataFrame({"timestamp": dt, "funding_rate": rate})


def _fetch_binance_funding_rest(
    session: requests.Session,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> pd.DataFrame:
    """Fetch Binance USD-M funding rate history from public REST API."""
    rows: list[dict] = []
    cursor = start_ms
    while cursor <= end_ms:
        resp = session.get(
            BINANCE_FAPI_FUNDING_URL,
            params={"symbol": symbol, "startTime": cursor, "endTime": end_ms, "limit": 1000},
            timeout=30,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        rows.extend(batch)
        last_ts = int(batch[-1]["fundingTime"])
        if last_ts <= cursor or len(batch) < 1000:
            break
        cursor = last_ts + 1
        time.sleep(0.1)

    if not rows:
        return pd.DataFrame(columns=["timestamp", "funding_rate"])

    df = pd.DataFrame(rows)
    dt = pd.to_datetime(pd.to_numeric(df["fundingTime"], errors="raise"), unit="ms", utc=True).dt.round("min")
    rate = pd.to_numeric(df["fundingRate"], errors="raise")
    return pd.DataFrame({"timestamp": dt, "funding_rate": rate})


def download_binance_funding(
    session: requests.Session,
    symbol: str,
    start_ym: str,
    end_ym: str,
    out_path: Path,
    raw_dir: Path,
    force: bool = False,
) -> Path:
    """Download Binance USD-M funding rates (monthly zips + REST fallback)."""
    if out_path.exists() and not force:
        df_existing = pd.read_csv(out_path)
        if not df_existing.empty:
            print(
                f"[cache] {out_path} ({len(df_existing)} rows, "
                f"{df_existing['timestamp'].iloc[0]} -> {df_existing['timestamp'].iloc[-1]})"
            )
            return out_path

    frames: list[pd.DataFrame] = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    for ym in iter_months(start_ym, end_ym):
        zip_name = f"{symbol}-fundingRate-{ym}.zip"
        url = f"{BINANCE_UM_MONTHLY_FUNDING}/{symbol}/{zip_name}"
        zip_path = download_zip(session, url, raw_dir / zip_name)
        if zip_path is not None:
            frames.append(_parse_binance_funding_zip(zip_path))
            continue

        start_ms, end_ms = _month_range_ms(ym)
        end_ms = min(end_ms, now_ms)
        if start_ms <= end_ms:
            print(f"[fallback] Binance funding {ym} -> fapi REST")
            try:
                df_rest = _fetch_binance_funding_rest(session, symbol, start_ms, end_ms)
                if not df_rest.empty:
                    frames.append(df_rest)
            except requests.RequestException as exc:
                print(f"[warn] Binance funding REST fallback unavailable for {ym}: {exc}")

    if not frames:
        raise ValueError(f"No Binance funding data found for {symbol} {start_ym}..{end_ym}")

    combined = (
        pd.concat(frames, ignore_index=True)
        .sort_values("timestamp")
        .drop_duplicates(subset=["timestamp"])
        .reset_index(drop=True)
    )
    if combined.isna().any().any():
        raise ValueError(f"NaNs found in {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined["timestamp"] = combined["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    combined.to_csv(out_path, index=False)
    print(
        f"[saved] {out_path}: {len(combined)} rows "
        f"({combined['timestamp'].iloc[0]} -> {combined['timestamp'].iloc[-1]})"
    )
    return out_path


def download_okx_klines(
    session: requests.Session,
    inst_id: str,
    start_ym: str,
    end_ym: str,
    out_path: Path,
    force: bool = False,
    bar: str = "1H",
    max_days: int | None = None,
) -> Path:
    """Download OKX perpetual swap klines via public REST history-candles."""
    if out_path.exists() and not force:
        df_existing = pd.read_csv(out_path)
        if not df_existing.empty:
            print(
                f"[cache] {out_path} ({len(df_existing)} rows, "
                f"{df_existing['timestamp'].iloc[0]} -> {df_existing['timestamp'].iloc[-1]})"
            )
            return out_path

    bar_map = {
        "1h": ("1H", pd.Timedelta(hours=1), 3_600_000),
        "15m": ("15m", pd.Timedelta(minutes=15), 900_000),
        "5m": ("5m", pd.Timedelta(minutes=5), 300_000),
    }
    bar_api, bar_delta, bar_ms = bar_map.get(bar.strip().lower(), ("1H", pd.Timedelta(hours=1), 3_600_000))

    start_ms, _ = _month_range_ms(start_ym)
    _, end_month_last_ms = _month_range_ms(end_ym)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    target_end_open_ms = min(end_month_last_ms, now_ms)
    if max_days is not None and int(max_days) > 0:
        start_ms = max(start_ms, target_end_open_ms - int(max_days) * 86_400_000)
    cursor_ms = target_end_open_ms + bar_ms

    rows: list[list[str]] = []
    print(f"[download] OKX {inst_id} {bar_api} klines ({start_ym}..{end_ym})")
    while cursor_ms > start_ms:
        resp = session.get(
            OKX_HISTORY_CANDLES_URL,
            params={"instId": inst_id, "bar": bar_api, "after": str(cursor_ms), "limit": "300"},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != "0":
            raise RuntimeError(f"OKX API error: {payload}")
        batch = payload.get("data", [])
        if not batch:
            break

        for item in batch:
            ts_open = int(item[0])
            if start_ms <= ts_open <= target_end_open_ms:
                rows.append(item)

        oldest_ts = min(int(item[0]) for item in batch)
        if oldest_ts >= cursor_ms or oldest_ts <= start_ms:
            break
        cursor_ms = oldest_ts
        time.sleep(0.12)

    if not rows:
        raise ValueError(
            f"{inst_id} 在 {start_ym}..{end_ym} 区间无可用历史 K 线，请尝试切换为「2026 年初至今」或「近 90 天 / 近 30 天」。"
        )

    raw_df = pd.DataFrame(rows).iloc[:, :6]
    raw_df.columns = ["open_time", "open", "high", "low", "close", "volume"]
    open_dt = pd.to_datetime(pd.to_numeric(raw_df["open_time"], errors="raise"), unit="ms", utc=True)
    close_dt = open_dt + bar_delta

    out = pd.DataFrame(
        {
            "timestamp": close_dt,
            "open": pd.to_numeric(raw_df["open"], errors="raise"),
            "high": pd.to_numeric(raw_df["high"], errors="raise"),
            "low": pd.to_numeric(raw_df["low"], errors="raise"),
            "close": pd.to_numeric(raw_df["close"], errors="raise"),
            "volume": pd.to_numeric(raw_df["volume"], errors="raise"),
        }
    )
    out = out.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)
    if out.isna().any().any():
        raise ValueError(f"NaNs found in {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out["timestamp"] = out["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out.to_csv(out_path, index=False)
    print(f"[saved] {out_path}: {len(out)} rows ({out['timestamp'].iloc[0]} -> {out['timestamp'].iloc[-1]})")
    return out_path


def _try_okx_cdn_funding_month(
    session: requests.Session,
    inst_id: str,
    ym: str,
    raw_dir: Path,
) -> pd.DataFrame | None:
    """Try downloading OKX monthly swaprate zip only if per-contract or < 25 MB."""
    yyyymm = ym.replace("-", "")
    try:
        resp = session.get(
            OKX_CDN_LIST_URL,
            params={"path": f"cdn/okex/traderecords/swaprate/monthly/{yyyymm}"},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        files = payload.get("data", []) if isinstance(payload, dict) else []
    except Exception:
        return None

    if not isinstance(files, list):
        return None

    candidates = [
        f for f in files if isinstance(f, dict) and inst_id in str(f.get("fileName", ""))
    ]
    if not candidates:
        candidates = [
            f
            for f in files
            if isinstance(f, dict)
            and str(f.get("fileName", "")).endswith(".zip")
            and int(f.get("size", 999_999_999)) < 25 * 1024 * 1024
        ]
    if not candidates:
        return None

    entry = candidates[0]
    fname = str(entry["fileName"])
    url = f"{OKX_CDN_BASE_URL}/cdn/okex/traderecords/swaprate/monthly/{yyyymm}/{fname}"
    head = session.head(url, timeout=15)
    size_bytes = int(head.headers.get("Content-Length", "0") or "0")
    if size_bytes <= 0 or size_bytes >= 25 * 1024 * 1024:
        return None

    zip_path = download_zip(session, url, raw_dir / f"okx-{fname}")
    if zip_path is None:
        return None

    with zipfile.ZipFile(zip_path) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            return None
        df = pd.read_csv(io.BytesIO(zf.read(csv_names[0])))

    if "instId" in df.columns:
        df = df[df["instId"] == inst_id]
    elif "symbol" in df.columns:
        df = df[df["symbol"] == inst_id]
    if df.empty or "funding_rate" not in df.columns:
        return None

    ts_col = "event_time" if "event_time" in df.columns else "funding_time"
    if ts_col not in df.columns:
        return None

    dt = pd.to_datetime(pd.to_numeric(df[ts_col], errors="coerce"), unit="ms", utc=True).dt.round("min")
    rate = pd.to_numeric(df["funding_rate"], errors="coerce")
    out = pd.DataFrame({"timestamp": dt, "funding_rate": rate}).dropna()
    return out


def download_okx_funding(
    session: requests.Session,
    inst_id: str,
    out_path: Path,
    raw_dir: Path,
    force: bool = False,
) -> Path:
    """Download OKX BTC-USDT-SWAP funding rate history via public REST API."""
    if out_path.exists() and not force:
        df_existing = pd.read_csv(out_path)
        if not df_existing.empty:
            print(
                f"[cache] {out_path} ({len(df_existing)} rows, "
                f"{df_existing['timestamp'].iloc[0]} -> {df_existing['timestamp'].iloc[-1]})"
            )
            return out_path

    print(f"[download] OKX {inst_id} funding rate history (REST)")
    rows: list[dict] = []
    cursor: str | None = None

    for _ in range(50):
        params: dict[str, str] = {"instId": inst_id, "limit": "100"}
        if cursor is not None:
            params["after"] = cursor
        resp = session.get(OKX_FUNDING_HISTORY_URL, params=params, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != "0":
            raise RuntimeError(f"OKX funding API error: {payload}")
        batch = payload.get("data", [])
        if not batch:
            break
        rows.extend(batch)
        oldest_ts = min(int(item["fundingTime"]) for item in batch)
        if cursor is not None and str(oldest_ts) == cursor:
            break
        cursor = str(oldest_ts)
        time.sleep(0.12)

    frames: list[pd.DataFrame] = []
    if rows:
        df_rest = pd.DataFrame(rows)
        dt = pd.to_datetime(
            pd.to_numeric(df_rest["fundingTime"], errors="raise"), unit="ms", utc=True
        ).dt.round("min")
        rate_str = df_rest["realizedRate"].where(
            df_rest["realizedRate"].astype(str).str.strip() != "",
            df_rest["fundingRate"],
        )
        rate = pd.to_numeric(rate_str, errors="raise")
        frames.append(pd.DataFrame({"timestamp": dt, "funding_rate": rate}))

    if not frames:
        raise ValueError(f"No OKX funding rate history returned for {inst_id}")

    combined = (
        pd.concat(frames, ignore_index=True)
        .sort_values("timestamp")
        .drop_duplicates(subset=["timestamp"])
        .reset_index(drop=True)
    )
    if combined.isna().any().any():
        raise ValueError(f"NaNs found in {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined["timestamp"] = combined["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    combined.to_csv(out_path, index=False)
    print(
        f"[saved] {out_path}: {len(combined)} rows "
        f"({combined['timestamp'].iloc[0]} -> {combined['timestamp'].iloc[-1]})"
    )
    return out_path


def ensure_backtest_data(
    coins: list[str],
    exchange: str = "okx",
    periods: list[str] | None = None,
    data_dir: Path = Path("data"),
    proxy_url: str | None = None,
    timeframes: list[str] | None = None,
) -> list[str]:
    """Ensure required OHLCV (1h + optional 5m/15m) & funding CSVs exist for requested params."""
    norm_coins = list(dict.fromkeys(c.strip().upper() for c in coins if c and c.strip()))
    if not norm_coins:
        return []
    ex = exchange.strip().lower()
    if ex not in ("okx", "binance"):
        raise ValueError(f"Unsupported exchange: {exchange}")
    raw_periods = [str(p).strip() for p in (periods or ["2024", "2026"]) if str(p).strip()]
    now = datetime.now(timezone.utc)
    req_periods = []
    for p in raw_periods:
        if p in ("30d", "90d"):
            oldest = now - timedelta(days=int(p[:-1]) + 90)
            req_periods.extend(str(y) for y in range(oldest.year, now.year + 1))
        else:
            req_periods.append(p)
    req_periods = list(dict.fromkeys(req_periods))
    tf_alias = {"5MIN": "5M", "15MIN": "15M"}
    req_tfs = list(
        dict.fromkeys(
            tf_alias.get(str(t).strip().upper(), str(t).strip().upper())
            for t in (timeframes or [])
            if str(t).strip()
        )
    )

    tasks: dict[Path, tuple[str, tuple[Any, ...]]] = {}
    for coin in norm_coins:
        bin_sym = f"{coin}USDT"
        okx_sym = f"{coin}-USDT-SWAP"
        for period in req_periods:
            if not period.isdigit() or len(period) != 4 or int(period) > now.year:
                raise ValueError(f"Unsupported period: {period}")
            start_ym = f"{period}-01"
            end_ym = now.strftime("%Y-%m") if int(period) == now.year else f"{period}-12"

            if ex == "binance":
                kp = data_dir / f"{bin_sym}-PERP-1h-{period}.csv"
                fp = data_dir / f"{bin_sym}-funding-{period}.csv"
                tasks.setdefault(kp, ("bin_kline", (bin_sym, start_ym, end_ym, kp)))
                tasks.setdefault(fp, ("bin_fund", (bin_sym, start_ym, end_ym, fp)))
            else:
                kp = data_dir / f"OKX-{coin}-SWAP-1h-{period}.csv"
                tasks.setdefault(kp, ("okx_kline", (okx_sym, start_ym, end_ym, kp)))
                if period == "2024":
                    fp = data_dir / f"{bin_sym}-funding-2024.csv"
                    tasks.setdefault(fp, ("bin_fund", (bin_sym, "2024-01", "2024-12", fp)))
                else:
                    fp_bin = data_dir / f"{bin_sym}-funding-{period}.csv"
                    fp_okx = data_dir / f"OKX-{coin}-SWAP-funding.csv"
                    tasks.setdefault(fp_bin, ("bin_fund", (bin_sym, start_ym, end_ym, fp_bin)))
                    tasks.setdefault(fp_okx, ("okx_fund", (okx_sym, fp_okx)))

            for tf in req_tfs:
                if tf in ("5M", "15M"):
                    iv = "5m" if tf == "5M" else "15m"
                    okx_cached = data_dir / f"OKX-{coin}-SWAP-{iv}-{period}.csv"
                    if ex == "okx" and okx_cached.exists() and okx_cached.stat().st_size > 0:
                        continue
                    kp_intra = data_dir / f"{bin_sym}-PERP-{iv}-{period}.csv"
                    tasks.setdefault(
                        kp_intra,
                        ("bin_kline_iv", (bin_sym, iv, start_ym, end_ym, kp_intra, okx_sym, okx_cached)),
                    )

    missing = [
        (path, kind, args)
        for path, (kind, args) in tasks.items()
        if not path.exists() or path.stat().st_size == 0
    ]
    if not missing:
        return []

    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[str] = []
    with requests.Session() as session:
        session.headers.update({"User-Agent": "quant-lab/0.1"})
        if proxy_url:
            session.proxies = {"http": proxy_url, "https": proxy_url}
        for path, kind, args in missing:
            if kind == "bin_kline":
                bin_sym, start_ym, end_ym, out_p = args
                download_binance_perp_klines(session, bin_sym, "1h", start_ym, end_ym, out_p, raw_dir)
                downloaded.append(path.name)
            elif kind == "bin_kline_iv":
                bin_sym, iv, start_ym, end_ym, out_p, okx_sym, okx_intra_p = args
                try:
                    download_binance_perp_klines(session, bin_sym, iv, start_ym, end_ym, out_p, raw_dir)
                    downloaded.append(out_p.name)
                except (ValueError, requests.RequestException):
                    if ex != "okx":
                        raise
                    max_d = 35 if iv == "5m" else 95
                    download_okx_klines(
                        session,
                        okx_sym,
                        start_ym,
                        end_ym,
                        okx_intra_p,
                        bar=iv,
                        max_days=max_d,
                    )
                    downloaded.append(okx_intra_p.name)
            elif kind == "bin_fund":
                bin_sym, start_ym, end_ym, out_p = args
                try:
                    download_binance_funding(session, bin_sym, start_ym, end_ym, out_p, raw_dir)
                except (ValueError, requests.RequestException):
                    if ex != "okx":
                        raise
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text("timestamp,funding_rate\n", encoding="utf-8")
                downloaded.append(path.name)
            elif kind == "okx_kline":
                okx_sym, start_ym, end_ym, out_p = args
                download_okx_klines(session, okx_sym, start_ym, end_ym, out_p)
                downloaded.append(path.name)
            elif kind == "okx_fund":
                okx_sym, out_p = args
                try:
                    download_okx_funding(session, okx_sym, out_p, raw_dir)
                except ValueError:
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text("timestamp,funding_rate\n", encoding="utf-8")
                downloaded.append(path.name)
    return downloaded


def main() -> None:
    parser = argparse.ArgumentParser(description="Download Binance & OKX perpetual klines and funding rates")
    parser.add_argument("--force", action="store_true", help="Re-download even if CSV already exists")
    args = parser.parse_args()

    data_dir = Path("data")
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    coins = [
        ("BTC", "BTCUSDT", "BTC-USDT-SWAP"),
        ("ETH", "ETHUSDT", "ETH-USDT-SWAP"),
        ("SOL", "SOLUSDT", "SOL-USDT-SWAP"),
    ]

    with requests.Session() as session:
        session.headers.update({"User-Agent": "quant-lab/0.1"})

        for coin, bin_sym, okx_sym in coins:
            # 1. Binance USD-M Perp Klines
            download_binance_perp_klines(
                session, bin_sym, "1h", "2024-01", "2024-12",
                data_dir / f"{bin_sym}-PERP-1h-2024.csv", raw_dir, force=args.force,
            )
            download_binance_perp_klines(
                session, bin_sym, "1h", "2026-01", "2026-11",
                data_dir / f"{bin_sym}-PERP-1h-2026.csv", raw_dir, force=args.force,
            )

            # 2. Binance USD-M Funding Rates
            download_binance_funding(
                session, bin_sym, "2024-01", "2024-12",
                data_dir / f"{bin_sym}-funding-2024.csv", raw_dir, force=args.force,
            )
            download_binance_funding(
                session, bin_sym, "2026-01", "2026-11",
                data_dir / f"{bin_sym}-funding-2026.csv", raw_dir, force=args.force,
            )

            # 3. OKX Perpetual Swap Klines & Funding Rates
            download_okx_klines(
                session, okx_sym, "2024-01", "2024-12",
                data_dir / f"OKX-{coin}-SWAP-1h-2024.csv", force=args.force,
            )
            download_okx_klines(
                session, okx_sym, "2026-01", "2026-11",
                data_dir / f"OKX-{coin}-SWAP-1h-2026.csv", force=args.force,
            )
            download_okx_funding(
                session, okx_sym,
                data_dir / f"OKX-{coin}-SWAP-funding.csv", raw_dir, force=args.force,
            )


if __name__ == "__main__":
    main()
