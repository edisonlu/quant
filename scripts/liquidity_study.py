"""Read-only CH-01 research. Public dashboard and OKX hourly proxy."""
import json
from pathlib import Path
import time
import sys
import requests
import pandas as pd

ROOT = Path("output/liquidity")
URL = "https://diditrading.app/api/snapshot?slim=1"
H = pd.Timedelta(hours=1)


def archive(snapshot):
    c = next(x for x in snapshot["channels"] if x["code"]=="CH-01")
    path = ROOT/"snapshots"/(str(int(snapshot["serverTimeMs"]))+".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(c,ensure_ascii=False),encoding="utf8")
        tmp.replace(path)


def hourly(symbol, start, end):
    path = ROOT/f"{symbol}_1h.csv"
    if path.exists():
        bars = pd.read_csv(path,index_col=0,parse_dates=True)
    else:
        bars = pd.DataFrame()
    cursor = end
    while cursor>start:
        if cursor in bars.index:
            cursor -= H
            continue
        response = requests.get("https://www.okx.com/api/v5/market/history-candles",
            params=dict(instId=symbol+"-USDT-SWAP",bar="1H",limit=300,after=cursor.value//10**6),timeout=20)
        response.raise_for_status()
        batch = [row[:6] for row in response.json()["data"] if row[8]=="1"]
        df = pd.DataFrame(batch,columns=["time","open","high","low","close","volume"])
        df.index = pd.to_datetime(df.pop("time").astype("int64"),unit="ms",utc=True)+H
        if cursor not in df.index:
            raise ValueError(f"Missing {symbol} candle ending {cursor}")
        bars = pd.concat([bars,df.astype(float)]).sort_index()
        bars = bars[~bars.index.duplicated()]
        bars.to_csv(path)
        time.sleep(.15)
    return bars.loc[start+H:end]


def features(b,t):
    w = b.loc[:t].tail(121)
    if not w.index.equals(pd.date_range(t-120*H,t,freq="h")):
        raise ValueError("Missing hours")
    c = w.close
    day = w.tail(24)
    tr = w.high.combine(c.shift(),max)-w.low.combine(c.shift(),min)
    vwap = ((day.high+day.low+day.close)*day.volume).sum()/day.volume.sum()/3
    return dict(asof=t.isoformat(),price=c.iloc[-1],atr14=tr.tail(14).mean(),
                vwap24_proxy=vwap,low24=day.low.min(),high24=day.high.max(),
                relative_volume=w.volume.iloc[-1]/w.volume.iloc[-21:-1].mean(),
                **{f"ret{n}":100*(c.iloc[-1]/c.iloc[-1-n]-1) for n in (1,4,24,120)})


def identity(row):
    return row["symbol"], row["dir"], int(row["closeMs"])


def split_records(snapshots):
    full, latest = {}, {}
    for ch in snapshots:
        seen = set()
        for row in ch["account"]["closedTrades"]:
            key = identity(row)
            if key in seen:
                raise ValueError(f"Ambiguous closing timestamp {key}")
            seen.add(key)
            latest[key] = row
            if all(row.get(k) is not None for k in
                   ("openTime","entryPrice","exitPrice","qty","netPnl","tradeKey")):
                full[key] = row
    return list(full.values()), [v for k,v in latest.items() if k not in full]


def study():
    snapshots, events = [], {}
    for path in sorted((ROOT/"snapshots").glob("*.json")):
        ch = json.loads(path.read_text(encoding="utf8"))
        snapshots.append(ch)
        for e in ch.get("events",[]):
            events[e["tsMs"],e["summary"]] = e
    trades, partial = split_records(snapshots)
    pd.DataFrame(partial).to_json(ROOT/"partial.jsonl", orient="records", lines=True)
    if not trades:
        print("No complete trades for entry analysis")
        return
    pd.DataFrame(events.values()).to_csv(ROOT/"events.csv",index=False)
    x = pd.DataFrame(trades)
    x.to_csv(ROOT/"closed.csv",index=False)
    x["t"] = pd.to_datetime(x.openTime).dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC").dt.floor("h")
    samples, controls = [], []
    for coin,g in x.groupby("symbol"):
        bars = hourly(coin,g.t.min()-121*H,g.t.max())
        # Retrospective same-day controls, never included in live features.
        r4 = bars.close.pct_change(4)
        local = r4.index.tz_convert("Asia/Shanghai").normalize()
        for row in g.itertuples():
            samples.append(dict(symbol=coin,tradeKey=row.tradeKey,**features(bars,row.t)))
            day = r4[local==row.t.tz_convert("Asia/Shanghai").normalize()].dropna()
            if len(day)==24:
                side = 1 if row.dir=="LONG" else -1
                controls.append(dict(tradeKey=row.tradeKey,direction=row.dir,
                                     aligned=int(side*r4.at[row.t]>0),
                                     control=(day.drop(row.t)*side>0).mean()))
    pd.DataFrame(controls).to_csv(ROOT/"controls.csv",index=False)
    f = pd.DataFrame(samples)
    f.to_json(ROOT/"context.jsonl",orient="records",lines=True)
    y = x.merge(f,on=["symbol","tradeKey"],validate="1:1")
    side = y.dir.map({"LONG":1,"SHORT":-1})
    y["pnl_gap"] = (y.exitPrice-y.entryPrice)*y.qty*side-y.netPnl
    y["entry_distance_atr"] = side*(y.entryPrice-y.price)/y.atr14
    y.to_csv(ROOT/"audit.csv",index=False)
    print(y.groupby("dir")[["ret1","ret4","ret24","ret120","entry_distance_atr","netPnl"]].median())


if __name__=="__main__":
    if sys.argv[1:]==["collect"]:
        r = requests.get(URL,timeout=20)
        r.raise_for_status()
        archive(r.json())
    elif sys.argv[1:]!=["study"]:
        raise SystemExit("collect or study")
    study()
