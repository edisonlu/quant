"""Build reproducible offline attribution and two-feed execution comparisons."""
import hashlib
import json

import numpy as np
import pandas as pd

from scripts import d5_paper
from scripts.research_runs import OUT, SNAP, H, END, current_data, bt, old, lf, mt, custom, engine
from scripts.trade_paths import cycles, environment, carry_series, describe, summary


def demo(c,tf):
    bars = pd.read_csv(OUT/f"{c}-demo-{tf}.csv")
    bars.index = pd.to_datetime(bars.pop("ts"),unit="s",utc=True)
    if not bars.index.equals(pd.date_range(bars.index[0],bars.index[-1],freq={"5m":"5min","4H":"4h"}[tf])):
        raise ValueError("demo feed gap")
    return bars


def match_orders(expected, actual, interval="4h"):
    """Match in decision buckets by side and sequence. Include extra or missing orders."""
    def index(x):
        x = x.copy()
        x["bucket"] = x.time.dt.floor(interval) if len(x) else pd.Series(dtype="datetime64[ns, UTC]")
        x["direction"] = np.sign(x.delta.astype(float))
        x["sequence"] = x.groupby(["bucket","direction"]).cumcount()
        return x[["bucket","direction","sequence","time","delta","price","fee"]]
    keys = ["bucket","direction","sequence"]
    joined = index(expected).merge(index(actual),how="outer",on=keys,suffixes=("_model","_actual"),indicator=True)
    joined["matched"] = joined["_merge"]=="both"
    for col in ["delta","price","fee"]:
        joined[col+"_diff"] = joined[col+"_actual"].astype(float)-joined[col+"_model"].astype(float)
    return joined


def replay(s,c,px,rates,live,run):
    pod = next(p for p in s["pods"] if p["coins"]==[c])
    cfg = old.PodConfig(name=c,**pod)
    pid = int(cfg.pod_id.split("_")[1])
    bars = demo(c,"4H")
    start,end = pd.Timestamp(run["start"]),pd.Timestamp(run["end"])
    spec = None
    if cfg.strategy_id in s["defs"]:
        d = s["defs"][cfg.strategy_id]
        spec = custom(cfg.strategy_id,cfg.timeframe,d["engine_type"],json.loads(d["definition_json"]))
    sim,_,_ = engine(cfg,spec,bars,rates,start,end,True)
    public = pd.read_csv(OUT/(run["key"]+".csv"),parse_dates=["time"])
    fills = live[(live.pod_id==cfg.pod_id)&(live.time.dt.floor("4h")>start)&(live.time.dt.floor("4h")<=end)]
    # Older QL-001 extracts contain five columns and used demo bars only.
    audit = pd.DataFrame([r if len(r)==6 else [*r,"demo"] for r in s["bars"] if r[0]==pid],
                         columns=["pid","t","observed","position","action","bar_source"])
    audit.index = pd.to_datetime(audit.t,utc=True).dt.floor("4h")
    audit = audit.reindex(pd.date_range(start+4*H,end,freq="4h"))
    audit["coin"] = c
    orders = []
    for source,frame,prices in [("public",public,px),("demo",sim,bars)]:
        audit[source] = prices.close.reindex(audit.index)
        audit[source+"_gap"] = (audit[source]-audit.observed).abs()
        audit[source+"_delta"] = frame.groupby("time").delta.sum().reindex(audit.index,fill_value=0.)
        orders.append(match_orders(frame,fills).assign(coin=c,source=source))
    audit["actual_delta"] = fills.groupby(fills.time.dt.floor("4h")).delta.sum().reindex(audit.index,fill_value=0.)
    audit["source_gap"] = audit.demo_gap.where(audit.bar_source=="demo",audit.public_gap)
    expected = audit.demo_delta.where(audit.bar_source=="demo",audit.public_delta)
    audit["same_side"] = (np.sign(expected)==np.sign(audit.actual_delta))&audit.observed.notna()
    return audit,pd.concat(orders,ignore_index=True)


def d5_check(b,c,px,rates):
    start,end = pd.Timestamp(b["start"]),pd.Timestamp(b["asof"])
    daily = bt.resample_timeframe(px,"1D")
    state = dict(qty=0.,cash=400.,funding=0.,unit=0.,stop=None,previous=0.,fills=[])
    for t,price in px.close.loc[start+H:end].items():
        bar = d5_paper.signal(daily,t-H) if t.hour==1 and t-H>start else None
        d5_paper.advance(state,c,t,price,bar,rates.funding_rate.get(t,0.))
    src = b["coins"][c]
    def frame(data):
        df = pd.DataFrame(data["fills"],columns=["time","delta","price","fee"])
        df.time = pd.to_datetime(df.time,utc=True)
        return df
    matched = match_orders(frame(state),frame(src),"1h").assign(coin=c,source="D5")
    return matched,dict(coin=c,orders=len(state["fills"]),actual=len(src["fills"]),
                        funding_gap=src["funding"]-state["funding"],equity_gap=src["equity"]-state["equity"])


def grouped(frame,columns):
    result = []
    for key,part in frame.groupby(columns):
        result.append({**dict(zip(columns,key)),**summary(part)})
    return pd.DataFrame(result)


def run():
    s = json.loads(SNAP.read_text())
    now = pd.Timestamp(s["end"],unit="s",tz="UTC").floor("5min")
    runs = json.loads((OUT/"runs.json").read_text())
    live = pd.DataFrame(s["fills"])
    live["time"] = pd.to_datetime(live.ts_ns,unit="ns",utc=True)
    bills = live[live.side=="FUNDING"].copy()
    live = live[live.side.isin(["BUY","SELL"])].copy()
    live["delta"] = np.where(live.side=="BUY",live.qty,-live.qty)
    # Venue ledgers use contracts. The replay engine sizes in base units.
    multiplier = (live.notional_usdt/live.qty/live.price).round(8)
    if not (multiplier>0).all():
        raise ValueError("unknown contract multiplier")
    for field in ("delta","pos_before","pos_after"):
        live[field] *= multiplier
    live["fee"] = live.fee_usdt
    live["realized"] = live.realized_pnl_usdt.fillna(0.)
    rows,engine_rows,feeds,orders,d5,exceptions = [],[],[],[],[],[]
    market = {}
    for c in lf.COINS:
        px,rates = lf.load(c)
        extended,all_rates,_ = current_data(c,px,rates,now)
        env = environment(px)
        fresh = demo(c,"5m").loc[:now]
        market[c] = fresh,environment(demo(c,"4H"))
        feed,check = replay(s,c,extended,all_rates,live,next(r for r in runs if r["kind"]=="replay" and r["coin"]==c))
        feeds.append(feed)
        orders.append(check)
        matched,diag = d5_check(s["d5"],c,extended,all_rates)
        d5.append(diag)
        orders.append(matched)
        for r in runs:
            if r["coin"]!=c or r["kind"]!="history":
                continue
            key = r["key"]
            fills = pd.read_csv(OUT/(key+".csv"),parse_dates=["time"])
            path = bt._load_intraday_data("okx",c,"2026","15M") if "grid" in key else px
            end = pd.Timestamp(r["end"])
            carry = carry_series(path,rates.loc[:end])
            reasons = dict(zip(fills.time,fills.reason)) if "reason" in fills else {}
            paths = []
            for legs,closed in cycles(fills):
                x = describe(legs,closed,path.loc[:end],env,carry,end)
                paths.append(dict(**x,source="history",coin=c,strategy=r["name"],key=key,
                                  reason=reasons.get(x["exit"]),
                                  slip=sum(abs(l[1]) for l in legs)*mt.SPECS[c][0]))
            diff = sum(x["net"] for x in paths)-r["net"]
            if abs(diff)>.011:
                raise ValueError(f"{key} ledger gap {diff}")
            engine_rows.append(dict(**r,gap=diff,open=sum(not x["closed"] for x in paths)))
            rows.extend(paths)
            print(key,len(paths),round(diff,5),flush=True)

    for (pod,c),part in live.groupby(["pod_id","coin"]):
        price,env = market.get(c,(None,None))
        try:
            trips = list(cycles(part))
        except ValueError as exc:
            exceptions.append(dict(pod=pod,coin=c,error=str(exc),count=len(part),net_before_funding=part.realized.sum()-part.fee.sum()))
            continue
        for legs,closed in trips:
            x = describe(legs,closed,price,env,None,now)
            if closed and abs(x["gross"]+sum(l[1]*l[2] for l in legs))>.002:
                raise ValueError(f"gross reconciliation failed for {pod}")
            rows.append(dict(**x,source="OKX",coin=c,strategy=pod,key=pod,slip=np.nan))

    df = pd.DataFrame(rows)
    actual = df.source=="OKX"
    bills["allocation"] = "unmatched"
    for i,b in bills.iterrows():
        candidates = df[actual&(df.coin==b.coin)&(df.entry<=b.time)&(df.exit.isna()|(df.exit>b.time))]
        if len(candidates)==1:
            j = candidates.index[0]
            df.loc[j,["funding","net"]] += b.realized_pnl_usdt
            bills.at[i,"allocation"] = df.loc[j,"strategy"]
    bills[["time","coin","realized_pnl_usdt","allocation"]].to_csv(OUT/"funding.csv",index=False)
    df.to_csv(OUT/"trades.csv",index=False)
    closed = df[df.closed]
    factors = []
    for key,g in closed[closed.source=="history"].groupby("key"):
        for label,mask in (("ER>=0.5",g.er>=.5),("ER<=0.25",g.er<=.25),("vol_high",g.volatility=="high")):
            hit,rest = g[mask],g[~mask]
            years = []
            for _,part in g.groupby("year"):
                a = part.loc[mask.loc[part.index],"net"]
                b = part.loc[~mask.loc[part.index],"net"]
                if len(a)>=5 and len(b)>=5:
                    years.append(a.mean()>b.mean())
            factors.append(dict(key=key,factor=label,n=len(hit),other_n=len(rest),mean=hit.net.mean(),
                                other_mean=rest.net.mean(),diff=hit.net.mean()-rest.net.mean(),
                                years=len(years),better_years=sum(years),net=hit.net.sum()))
    pd.DataFrame(factors).to_csv(OUT/"factors.csv",index=False)
    for label,fields in [("summary",[]),("year",["year"]),("regime",["trend","volatility"])]:
        report = grouped(closed,["source","strategy","coin"]+fields)
        report.loc[report.source=="OKX","stress"] = np.nan
        report.to_csv(OUT/(label+".csv"),index=False)
    pd.DataFrame(exceptions).to_csv(OUT/"excluded.csv",index=False)
    pd.DataFrame(engine_rows).to_csv(OUT/"engine.csv",index=False)
    pd.concat(feeds).to_csv(OUT/"bars.csv",index_label="close_time")
    pd.concat(orders,ignore_index=True).to_csv(OUT/"execution.csv",index=False)
    pd.DataFrame(d5).to_csv(OUT/"d5.csv",index=False)
    pd.DataFrame(s["scans"],columns=["coin","at","decision","side","r1","r4","r12"]).to_csv(OUT/"ai.csv",index=False)
    files = [SNAP,OUT/"runs.json",*OUT.glob("*-5m.csv"),*OUT.glob("*-4H.csv"),*OUT.glob("*-rates.json"),
             *OUT.glob("history-*.csv"),*OUT.glob("replay-*.csv")]
    (OUT/"manifest.json").write_text(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files},indent=2))


if __name__=="__main__":
    run()
