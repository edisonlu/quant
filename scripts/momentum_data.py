"""Cache public market data only. No account configuration or order endpoints."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from scripts.download_perp_and_funding import download_binance_funding, download_okx_klines

ROOT = Path("output/momentum")
BLIND = ("XRP", "LINK", "BNB", "DOGE")


def download(job):
    coin, kind = job
    start = "2021-01"
    if coin == "BNB":
        # Include the previous hour for the first UTC close of the warm-up.
        start = "2022-12" if kind == "price" else "2023-01"
    path = ROOT / f"{coin}_{kind}.csv"
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=Retry(total=4, backoff_factor=.5,
                      status_forcelist=(429, 500, 502, 503, 504))))
        if kind == "price":
            download_okx_klines(session, coin+"-USDT-SWAP", start, "2026-11", path)
        else:
            download_binance_funding(session, coin+"USDT", start, "2026-11", path, ROOT/"raw")


if __name__ == "__main__":
    (ROOT/"raw").mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(7) as pool:
        list(pool.map(download, [(coin,k) for k in ("price","funding") for coin in BLIND]))
