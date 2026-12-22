"""Retrospective matched controls and accounting checks on the frozen public sample."""
import json
import re
import pandas as pd
from scripts.liquidity_study import H, ROOT, hourly
from scripts.liquidity_trial import signals

OUT = ROOT/"review"
TZ = "Asia/Shanghai"


def factors(b, side):
    c = b.close
    s = signals(b)
    v = b.volume
    vw = ((b.high+b.low+c)*v).rolling(24).sum()/v.rolling(24).sum()/3
    return pd.DataFrame(dict(
        direction=side*c.diff(4)>0,
        impulse=side*c.diff(4)>=1.5*s.atr,
        volume=v>=v.shift().rolling(20).mean(),
        vwap=side*(c-vw)>0,
        rule=s.side==side))


def reconcile(r, bars, events):
    side = 1 if r.dir=="LONG" else -1
    start = pd.Timestamp(r.openTime,tz=TZ).tz_convert("UTC")
    end = pd.to_datetime(r.closeMs,unit="ms",utc=True)
    # Include the entire final hour. This widens the plausible range.
    w = bars.loc[start+H:end.ceil("h")]
    gross = (r.exitPrice-r.entryPrice)*side*r.qty
    points = []
    for e in events:
        if (e["symbol"]==r.symbol and e["type"]=="FULL_CLOSE"
                and abs(e["tsMs"]-r.closeMs)<60000):
            m = re.search(r"([+-][\d,]+) 点",e["summary"])
            if m:
                points.append(float(m[1].replace(",","")))
    return dict(id=r.id,symbol=r.symbol,reason=r.exitReason,notional=r.notional,
                reported=r.netPnl,gross=gross,gap=gross-r.netPnl,
                exit_price=r.exitPrice,low=w.low.min(),high=w.high.max(),
                implied_exit=r.entryPrice+side*r.netPnl/r.qty,
                event_gross=points[0]*r.qty if len(points)==1 else None)


def read_snapshot(stamp):
    return json.loads((ROOT/"snapshots"/f"{stamp}.json").read_text(encoding="utf8"))


def main():
    OUT.mkdir(exist_ok=True)
    first = read_snapshot(1797511422199)
    second = read_snapshot(1797562782525)
    a = first["account"]
    x = pd.DataFrame(a["closedTrades"])
    comparison = x.merge(pd.DataFrame(second["account"]["closedTrades"]),
                         on=["symbol","dir","closeMs"], how="outer",validate="1:1",
                         indicator=True,suffixes=("_old","_new"))
    comparison.to_csv(OUT/"versions.csv",index=False)
    print("Same PnL and duration",((comparison.netPnl_old==comparison.netPnl_new)
                                  & (comparison.holdHours_old==comparison.holdHours_new)).sum())
    curve = pd.DataFrame(a["curve"])
    print("Curve sum, largest equity step mismatch",curve.pnl.sum(),
          (curve.equity.diff()-curve.pnl).abs().max())
    x["time"] = pd.to_datetime(x.openTime).dt.tz_localize(TZ).dt.tz_convert("UTC")
    matched, checks = [], []
    for coin,g in x.groupby("symbol"):
        days = g.time.dt.tz_convert(TZ).dt.normalize().dt.tz_convert("UTC")
        end = pd.to_datetime(g.closeMs.max(),unit="ms",utc=True).ceil("h")
        b = hourly(coin,days.min()-121*H,max(days.max()+23*H,end))
        by_side = {side:factors(b,side) for side in (1,-1)}
        for r in g.itertuples():
            checks.append(reconcile(r,b,first["events"]))
            day = r.time.tz_convert(TZ).normalize().tz_convert("UTC")
            f = by_side[1 if r.dir=="LONG" else -1]
            other = f.loc[day:day+23*H].drop(index=g.time,errors="ignore")
            if other.empty:
                raise ValueError("No controls")
            for k in f:
                matched.append(dict(id=r.id,symbol=coin,date=r.openTime[:10],direction=r.dir,
                                    factor=k,hit=int(f.at[r.time,k]),baseline=other[k].mean()))
    m = pd.DataFrame(matched)
    m.to_csv(OUT/"matched.csv",index=False)
    checks = pd.DataFrame(checks)
    checks.to_csv(OUT/"ledger.csv",index=False)
    print(m.groupby("factor").agg({"hit":["sum","mean"],"baseline":"mean"}))
    print(m.groupby(["direction","factor"])[["hit","baseline"]].mean())
    print(checks[checks.event_gross.notna()].to_string(index=False))
    print(checks[checks.id==850].to_string(index=False))


if __name__=="__main__":
    main()
