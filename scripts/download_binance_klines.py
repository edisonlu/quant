"""Download monthly Binance spot klines from data.binance.vision and build a clean CSV."""

from __future__ import annotations

import argparse
import calendar
import io
import zipfile
from datetime import date
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import pandas as pd
import requests

MONTHLY_BASE_URL = "https://data.binance.vision/data/spot/monthly/klines"
DAILY_BASE_URL = "https://data.binance.vision/data/spot/daily/klines"

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_asset_volume",
    "number_of_trades",
    "taker_buy_base_asset_volume",
    "taker_buy_quote_asset_volume",
    "ignore",
]

INTERVAL_DELTAS = {
    "1m": pd.Timedelta(minutes=1),
    "3m": pd.Timedelta(minutes=3),
    "5m": pd.Timedelta(minutes=5),
    "15m": pd.Timedelta(minutes=15),
    "30m": pd.Timedelta(minutes=30),
    "1h": pd.Timedelta(hours=1),
    "2h": pd.Timedelta(hours=2),
    "4h": pd.Timedelta(hours=4),
    "6h": pd.Timedelta(hours=6),
    "8h": pd.Timedelta(hours=8),
    "12h": pd.Timedelta(hours=12),
    "1d": pd.Timedelta(days=1),
}


def iter_months(start_ym: str, end_ym: str) -> list[str]:
    """Return inclusive list of YYYY-MM strings from start_ym to end_ym."""
    start = datetime.strptime(start_ym, "%Y-%m")
    end = datetime.strptime(end_ym, "%Y-%m")
    if start > end:
        raise ValueError(f"start ({start_ym}) must be <= end ({end_ym})")

    months: list[str] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return months


def download_zip(session: requests.Session, url: str, target: Path) -> Path | None:
    """Download a zip into target unless cached; return None on HTTP 404."""
    if target.exists() and target.stat().st_size > 0:
        print(f"[skip] {target} already exists")
        return target

    print(f"[download] {url}")
    resp = session.get(url, timeout=30)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    target.write_bytes(resp.content)
    return target


def iter_month_days(ym: str, max_date: date) -> list[str]:
    """Return YYYY-MM-DD strings for days in ym up to max_date (inclusive)."""
    year, month = (int(part) for part in ym.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    month_start = date(year, month, 1)
    if month_start > max_date:
        return []
    end_date = min(date(year, month, last_day), max_date)
    return [f"{year:04d}-{month:02d}-{d:02d}" for d in range(1, end_date.day + 1)]


def download_month_or_daily_zips(
    session: requests.Session,
    symbol: str,
    interval: str,
    ym: str,
    raw_dir: Path,
    yesterday_utc: date,
) -> list[Path]:
    """Download the monthly zip, falling back to daily zips on HTTP 404."""
    monthly_name = f"{symbol}-{interval}-{ym}.zip"
    monthly_url = f"{MONTHLY_BASE_URL}/{symbol}/{interval}/{monthly_name}"
    monthly_path = download_zip(session, monthly_url, raw_dir / monthly_name)
    if monthly_path is not None:
        return [monthly_path]

    print(f"[fallback] monthly zip not found for {ym}, trying daily zips")
    paths: list[Path] = []
    for day_str in iter_month_days(ym, yesterday_utc):
        daily_name = f"{symbol}-{interval}-{day_str}.zip"
        daily_url = f"{DAILY_BASE_URL}/{symbol}/{interval}/{daily_name}"
        daily_path = download_zip(session, daily_url, raw_dir / daily_name)
        if daily_path is None:
            print(f"[missing] {daily_url}")
        else:
            paths.append(daily_path)
    return paths


def parse_kline_zip(zip_path: Path, interval_delta: pd.Timedelta) -> pd.DataFrame:
    """Parse a Binance monthly kline zip into UTC bar-close OHLCV DataFrame."""
    with zipfile.ZipFile(zip_path) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            raise ValueError(f"No CSV found in {zip_path}")
        raw_bytes = zf.read(csv_names[0])

    first_line = raw_bytes.splitlines()[0].decode("utf-8", errors="ignore")
    has_header = first_line.lower().startswith("open_time")
    df = pd.read_csv(
        io.BytesIO(raw_bytes),
        header=0 if has_header else None,
        names=None if has_header else KLINE_COLUMNS,
    )

    open_time_raw = pd.to_numeric(df["open_time"], errors="raise")
    # Binance spot files switched from milliseconds to microseconds in 2025.
    is_micro = open_time_raw.abs().median() > 1e14
    unit = "us" if is_micro else "ms"
    open_dt = pd.to_datetime(open_time_raw, unit=unit, utc=True)
    close_dt = open_dt + interval_delta

    out = pd.DataFrame(
        {
            "timestamp": close_dt,
            "open": pd.to_numeric(df["open"], errors="raise"),
            "high": pd.to_numeric(df["high"], errors="raise"),
            "low": pd.to_numeric(df["low"], errors="raise"),
            "close": pd.to_numeric(df["close"], errors="raise"),
            "volume": pd.to_numeric(df["volume"], errors="raise"),
        }
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Download Binance spot klines from data.binance.vision")
    parser.add_argument("--symbol", default="BTCUSDT", help="Spot symbol, e.g. BTCUSDT")
    parser.add_argument("--interval", default="1h", help="Kline interval, e.g. 1h")
    parser.add_argument("--start", default="2024-01", help="Start month YYYY-MM")
    parser.add_argument("--end", default="2024-12", help="End month YYYY-MM")
    parser.add_argument("--output", default=None, help="Output CSV path (default: data/<SYMBOL>-<INTERVAL>.csv)")
    args = parser.parse_args()

    if args.interval not in INTERVAL_DELTAS:
        raise ValueError(f"Unsupported interval: {args.interval}. Supported: {sorted(INTERVAL_DELTAS)}")
    interval_delta = INTERVAL_DELTAS[args.interval]

    data_dir = Path("data")
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    months = iter_months(args.start, args.end)
    frames: list[pd.DataFrame] = []

    yesterday_utc = (datetime.now(timezone.utc) - timedelta(days=1)).date()

    with requests.Session() as session:
        session.headers.update({"User-Agent": "quant-lab/0.1"})
        for ym in months:
            zip_paths = download_month_or_daily_zips(
                session, args.symbol, args.interval, ym, raw_dir, yesterday_utc
            )
            if not zip_paths:
                print(f"[warn] no data found for {ym}")
                continue
            for zip_path in zip_paths:
                frames.append(parse_kline_zip(zip_path, interval_delta))

    if not frames:
        raise ValueError("No kline data downloaded for the requested range.")

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)

    if combined.isna().any().any():
        raise ValueError("Downloaded data contains NaN values")

    out_path = Path(args.output) if args.output else data_dir / f"{args.symbol}-{args.interval}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined["timestamp"] = combined["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    combined.to_csv(out_path, index=False)

    print(
        f"Saved {len(combined)} rows to {out_path} "
        f"({combined['timestamp'].iloc[0]} -> {combined['timestamp'].iloc[-1]})"
    )


if __name__ == "__main__":
    main()
