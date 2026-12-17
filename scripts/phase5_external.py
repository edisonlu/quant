"""Optional independent 2025 check using isolated public data. Run after scripts.phase5."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
import json
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scripts.download_perp_and_funding import download_binance_funding, download_okx_klines
from scripts.phase5 import OUT, COINS, evaluate, variants


def fetch(task, year=2025):
    coin, tf = task
    start, end = f"{year}-01-01", f"{year+1}-01-01"
    with requests.Session() as session:
        retries = Retry(total=4, backoff_factor=.7, status_forcelist=(429, 500, 502, 503, 504))
        session.mount("https://", HTTPAdapter(max_retries=retries))
        if tf == "funding":
            path = Path(f"data/{coin}USDT-funding-{year}.csv")
            download_binance_funding(session, coin + "USDT", f"{year}-01", f"{year}-12", path, Path("data/raw"))
            expected = pd.date_range(start, end, freq="8h", inclusive="left", tz="UTC")
        else:
            path = Path(f"data/OKX-{coin}-SWAP-{tf}-{year}.csv")
            download_okx_klines(session, coin + "-USDT-SWAP", f"{year}-01", f"{year}-12", path, bar=tf)
            expected = pd.date_range(start, end, freq=tf.replace("m","min"), inclusive="right", tz="UTC")
        actual = pd.DatetimeIndex(pd.to_datetime(pd.read_csv(path).timestamp, utc=True))
        if not expected.equals(actual.as_unit(expected.unit)):
            raise ValueError(f"Incomplete or duplicate data: {path} ({len(actual)} of {len(expected)})")


def main():
    plan = json.loads((OUT / "finalists.json").read_text(encoding="utf8"))
    with chdir(OUT):
        Path("data/raw").mkdir(exist_ok=True, parents=True)
        tasks = [("SOL", "15m")] + [(coin, tf) for coin in ("ETH", "BTC", "SOL") for tf in ("1h", "funding")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(fetch, tasks))
        results = []
        curves = {}
        for key in COINS:
            chosen = plan[key]["challenger"]
            if variants(key)[chosen] != plan[key]["definition"]:
                raise ValueError("Candidate definition changed after screening")
            for name in ("base", chosen):
                row, eq = evaluate((key, name, "external", ("2025-02-01", "2026-01-01")))
                results.append(row)
                curves[key, name] = eq
        pd.DataFrame(results).to_csv("external.csv", index=False)
        pd.concat(curves, names=["strategy", "variant", "utc"]).rename("equity").to_csv("external_curves.csv")


if __name__ == "__main__":
    main()
