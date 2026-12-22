"""Independent 5-minute public data collector. No API keys or order client."""
import json
import logging
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1] / "output/ai_active"
DB = ROOT / "flow.sqlite3"
from scripts.coin_pool import COINS
HORIZONS = {"15m": 3, "1h": 12, "4h": 48}
GUIDE = """
15m.flow 是收盘前已采集的快照，end为UTC秒。spot为OKX币种现货，swap为USDT永续。
net为各窗口主动买卖差占总量百分比，cvd为窗口累计买卖差，原始量单位不同不可横比。
oi为各所截至oiEnd的持仓量变化百分比。fund为上次已结算费率折算8小时百分比及历史分位。
accounts、topAccounts、topPositions分别为全体账户、大户账户、大户持仓多空比。
结合现货与永续分歧、同步增减仓及拥挤度评估假突破与反转，不单独作为买卖依据。缺失项忽略。"""


def read(path):
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.2)


def latest(coin, end):
    try:
        with closing(read(DB)) as db:
            row = db.execute("SELECT body FROM flow WHERE coin=? AND seen<=? AND end>=? ORDER BY end DESC LIMIT 1",
                             (coin, end, end-600)).fetchone()
            return json.loads(row[0]) if row else None
    except (OSError, sqlite3.Error, ValueError):
        return None


def volumes(rows, end):
    data = {int(t)//1000: (float(s), float(b)) for t,s,b in rows}
    out = {}
    for key, n in HORIZONS.items():
        pairs = [data[t] for t in range(end-n*300, end, 300)]
        if not all(0 <= x < math.inf for pair in pairs for x in pair):
            raise ValueError("invalid volume")
        sell,buy = map(sum, zip(*pairs))
        if buy+sell:
            out[key] = dict(cvd=round(buy-sell,6), net=round(100*(buy-sell)/(buy+sell),2))
    return out


def funding(rows, end):
    rates = {int(x["fundingTime"])//1000:float(x.get("realizedRate") or x["fundingRate"])
             for x in rows if int(x["fundingTime"]) <= end*1000}
    times = sorted(rates)
    if end-times[-1] > 9*3600:
        raise ValueError("stale funding")
    vals = [(t, rates[t]*100*28800/(t-prev)) for prev,t in zip(times,times[1:])
            if 0<t-prev<=28800 and math.isfinite(rates[t])]
    if vals[-1][0] != times[-1]:
        raise ValueError("missing funding")
    v = vals[-1][1]
    result = dict(rate8h=round(v,6), at=times[-1])
    for days in (30,90):
        start = end-days*86400
        sample = [x for t,x in vals if t>=start]
        if times[0]<=start and len(sample)>=days*3-1:
            result[f"p{days}"] = round(100*sum((x<v)+.5*(x==v) for x in sample)/len(sample),1)
    return result


def paired_metrics(public, demo, end):
    """Use the same 15 closed 4h candles for both simple ATR14 values."""
    last = end//14400*14400
    def metrics(rows):
        points = {int(r[0])//1000+14400:tuple(map(float,r[2:5])) for r in rows if r[8]=="1"}
        bars = [points[t] for t in range(last-14*14400,last+1,14400)]
        if any(not 0<low<=close<=high<math.inf for high,low,close in bars):
            raise ValueError("invalid bar")
        tr = [max(high,prev[2])-min(low,prev[2]) for prev,(high,low,_) in zip(bars,bars[1:])]
        return bars[-1][2],sum(tr)/14
    p,a = metrics(public)
    q,b = metrics(demo)
    if min(a,b)<=0:
        raise ValueError("flat range")
    return dict(end=last,public=p,demo=q,atr=round(a,6),demoAtr=round(b,6),
                closeBps=round(10000*(q/p-1),2),atrPct=round(100*(b/a-1),2))


def fetch(coin, end, name):
    inst = coin+"-USDT-SWAP"
    sym = coin+"USDT"
    rubik = "https://www.okx.com/api/v5/rubik/stat/"
    paths = dict(spot="taker-volume",swap="taker-volume-contract",
                 OKX="contracts/open-interest-history",
                 accounts="contracts/long-short-account-ratio-contract",
                 topAccounts="contracts/long-short-account-ratio-contract-top-trader",
                 topPositions="contracts/long-short-position-ratio-contract-top-trader")
    if name=="Binance":
        url = "https://fapi.binance.com/futures/data/openInterestHist"
        params = dict(symbol=sym,period="5m",limit=60)
    elif name=="Bybit":
        url = "https://api.bybit.com/v5/market/open-interest"
        params = dict(symbol=sym,category="linear",intervalTime="5min",limit=60)
    elif name=="fund":
        url = "https://www.okx.com/api/v5/public/funding-rate-history"
        params = dict(instId=inst,limit=400)
    elif name in ("public4h","demo4h"):
        response = requests.get("https://www.okx.com/api/v5/market/candles",
                                params=dict(instId=inst,bar="4H",limit=20),
                                headers={"x-simulated-trading":"1" if name=="demo4h" else "0"},timeout=6)
        response.raise_for_status()
        return response.json()["data"]
    elif name=="prices":
        url = "https://www.okx.com/api/v5/market/candles"
        params = dict(instId=inst,bar="5m",limit=180)
    else:
        url = rubik+paths[name]
        params = dict(ccy=coin,instType="SPOT",period="5m") if name=="spot" else dict(instId=inst,period="5m",limit=60)
    r = requests.get(url, params=params, timeout=6)
    r.raise_for_status()
    data = r.json()
    if name=="Binance":
        rows = [(x["timestamp"], x["sumOpenInterest"]) for x in data]
    elif name=="Bybit":
        rows = [(x["timestamp"], x["openInterest"]) for x in data["result"]["list"]]
    else:
        rows = data["data"]
    if name=="prices":
        return [(coin,int(x[0])//1000+300,float(x[4])) for x in rows
                if x[8]=="1" and 0<float(x[4])<math.inf and int(x[0])//1000+300<=end]
    if name=="fund":
        return funding(rows,end)
    if name in ("spot","swap"):
        return volumes(rows,end)
    points = {int(x[0])//1000:float(x[1]) for x in rows if 0<float(x[1])<math.inf}
    if name in ("accounts","topAccounts","topPositions"):
        return round(points[end-300],4)
    return points


def align_oi(series, end):
    def changes(at):
        return {venue:{k:round(100*(points[at]/points[at-n*300]-1),3)
                       for k,n in HORIZONS.items()}
                for venue,points in series.items()
                if at in points and all(at-n*300 in points for n in HORIZONS.values())}
    return max(((at,changes(at)) for at in (end,end-300)),key=lambda pair:len(pair[1]))


def collect():
    end = int(time.time())//300*300
    ROOT.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(DB)) as db, ThreadPoolExecutor(6) as pool:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS flow(coin TEXT,end INTEGER,seen INTEGER,body TEXT,PRIMARY KEY(coin,end));
        CREATE TABLE IF NOT EXISTS prices(coin TEXT,end INTEGER,price REAL,PRIMARY KEY(coin,end));
        CREATE TABLE IF NOT EXISTS feed_gap(coin TEXT,end INTEGER,body TEXT,PRIMARY KEY(coin,end));
        """)
        for coin in COINS:
            body = dict(end=end,oi={})
            jobs = {k:pool.submit(fetch,coin,end,k) for k in
                    "spot swap OKX Binance Bybit accounts topAccounts topPositions fund prices".split()}
            prices = []
            for k,job in jobs.items():
                try:
                    value = job.result()
                    if k=="prices":
                        prices = value
                    elif k in ("OKX","Binance","Bybit"):
                        body["oi"][k] = value
                    else:
                        body[k] = value
                except Exception as exc:
                    logging.warning("%s %s unavailable %s",coin,k,type(exc).__name__)
            body["oiEnd"],body["oi"] = align_oi(body["oi"],end)
            # Keep diagnostic records out of the trading model's input packet.
            last = end//14400*14400
            if not db.execute("SELECT 1 FROM feed_gap WHERE coin=? AND end=?",(coin,last)).fetchone():
                try:
                    pair = list(pool.map(lambda k:fetch(coin,end,k),("public4h","demo4h")))
                    gap = paired_metrics(*pair,end)
                    with db:
                        db.execute("INSERT OR IGNORE INTO feed_gap VALUES (?,?,?)",
                                   (coin,last,json.dumps(gap,allow_nan=False)))
                except Exception as exc:
                    logging.warning("%s paired 4h unavailable %s",coin,type(exc).__name__)
            with db:
                db.executemany("INSERT OR IGNORE INTO prices VALUES (?,?,?)",prices)
                db.execute("INSERT OR IGNORE INTO flow VALUES (?,?,?,?)",
                           (coin,end,math.ceil(time.time()),json.dumps(body,allow_nan=False)))
        with db:
            for table in ("prices","flow","feed_gap"):
                db.execute(f"DELETE FROM {table} WHERE end<?",(end-35*86400,))


if __name__=="__main__":
    collect()
