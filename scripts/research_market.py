"""Public OKX confirmed candles for the offline execution audit."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import pandas as pd
import requests

OUT = Path("output/research")


def fetch(coin, end, demo=False, step=300):
    bar = {300:"5m",14400:"4H"}[step]
    dest = OUT/f"{coin}-{'demo-' if demo else ''}{bar}.csv"
    end = end//step*step
    start = end-(100 if step==14400 else 22)*86400
    points = {}
    if dest.exists():
        for r in pd.read_csv(dest).itertuples():
            points[r.ts] = list(r)[2:]
    sess = requests.Session()
    cursor = end
    while cursor > start:
        if cursor in points:
            cursor -= step
            continue
        for attempt in range(5):
            try:
                res = sess.get("https://www.okx.com/api/v5/market/history-candles",
                               headers={"x-simulated-trading":"1" if demo else "0"},
                               params=dict(instId=coin+"-USDT-SWAP",bar=bar,
                                           after=cursor*1000,limit=300),timeout=10)
                rows = res.json()["data"]
                if not rows or int(rows[0][0])//1000+step!=cursor:
                    raise ValueError("gap")
                break
            except (ValueError, KeyError, requests.RequestException, AssertionError):
                if attempt==4:
                    raise
                time.sleep(attempt+1)
        for row in rows:
            if row[8]=="1":
                points[int(row[0])//1000+step] = list(map(float,row[1:5]+[row[6]]))
        if cursor not in points:
            raise ValueError("missing bar")
        frame = pd.DataFrame.from_dict(points,orient="index",columns="open high low close volume".split())
        frame.sort_index().to_csv(dest,index_label="ts")
        time.sleep(.25)
    print(coin,len(points),flush=True)


if __name__=="__main__":
    end = json.loads((OUT/"snapshot.json").read_text())["end"]//300*300
    with ThreadPoolExecutor(3) as pool:
        for demo,step in [(False,300),(True,14400),(True,300)]:
            list(pool.map(lambda c:fetch(c,end,demo,step),["BTC","ETH","SOL"]))
