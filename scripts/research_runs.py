"""Replay frozen rules offline using the existing engines, without editing pods."""
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests

import backtest_pods as bt
from strategies.base import BasePodStrategy
from scripts import lowfreq as lf, momentum_trial as mt, phase5 as old
from scripts.research_market import OUT

H = pd.Timedelta(hours=1)
START = mt.START
END = mt.END
SNAP = OUT/"snapshot.json"


def current_data(c, px, rates, end):
    bars = pd.read_csv(OUT/f"{c}-5m.csv")
    bars.index = pd.to_datetime(bars.pop("ts"),unit="s",utc=True)
    bars = bars.loc[:end]
    if not bars.index.equals(pd.date_range(bars.index[0],end,freq="5min")):
        raise ValueError(f"{c} incomplete 5m")
    hourly = bt.resample_timeframe(bars,"1H").loc[END+H:end]
    if not hourly.index.equals(pd.date_range(END+H,end.floor("h"),freq="h")):
        raise ValueError("hourly gap")
    cached = OUT/f"{c}-rates.json"
    if not cached.exists() or max(int(r["fundingTime"]) for r in json.loads(cached.read_text())) < end.floor("8h").timestamp()*1000:
        response = requests.get("https://www.okx.com/api/v5/public/funding-rate-history",
                                params=dict(instId=c+"-USDT-SWAP",limit=400),timeout=12)
        response.raise_for_status()
        data = response.json()["data"]
        if not data:
            raise ValueError("missing funding rates")
        cached.write_text(json.dumps(data))
    actual = {pd.Timestamp(int(x["fundingTime"]),unit="ms",tz="UTC"):
              float(x.get("realizedRate") or x["fundingRate"]) for x in json.loads(cached.read_text())}
    extra = pd.Series(actual,name="funding_rate").sort_index().loc[END+H:end].to_frame()
    return pd.concat([px,hourly]),pd.concat([rates,extra]),bars


def normalize(fills):
    if not len(fills):
        return pd.DataFrame(columns=["time","delta","price","fee"])
    rows = []
    ordered = fills.sort_values("ts_event",kind="stable")
    if "trade_id" in ordered and ordered.ts_event.duplicated().any():
        seq = ordered.trade_id.astype(str).str.extract(r"^T-[0-9a-fA-F]+-([0-9]+)$",expand=False)
        if seq.isna().any():
            raise ValueError("Cannot determine same-bar execution sequence")
        ordered = ordered.assign(seq=seq.astype("int64")).sort_values(["ts_event","seq"],kind="stable")
    for r in ordered.itertuples():
        rows.append(dict(time=r.ts_event,delta=float(r.last_qty)*(1 if r.order_side=="BUY" else -1),
                         price=float(r.last_px),fee=float(str(r.commission).split()[0])))
    return pd.DataFrame(rows)


def engine(pod,spec,px,rates,start,end,replay=False):
    tf = pod.timeframe
    bars = px if tf=="15M" else bt.resample_timeframe(px,tf)
    original = bt.build_pod_strategies

    def build(**kwargs):
        kwargs["close_on_stop"] = not replay
        return original(**kwargs)

    reasons = {}
    close_position = BasePodStrategy.close_pod_position
    check_daily = BasePodStrategy.check_pod_daily_loss_limit

    def observed_limit(strategy,bar,mark_price):
        hit = check_daily(strategy,bar,mark_price)
        if hit:
            reasons[pd.Timestamp(bar.ts_event,unit="ns",tz="UTC")] = "日内熔断"
        return hit

    def observed_close(strategy,price):
        reason = getattr(strategy,"_last_fill_reason",None)
        if strategy.__class__.__name__=="PerpATRTrend":
            reason = "ATR收盘退出"
        if reason:
            reasons[pd.Timestamp(strategy.clock.timestamp_ns(),unit="ns",tz="UTC")] = reason
        return close_position(strategy,price)

    with patch.object(bt,"_window_data",return_value=(bars,px,rates)), \
            patch.object(bt,"build_pod_strategies",build), \
            patch.object(BasePodStrategy,"check_pod_daily_loss_limit",observed_limit), \
            patch.object(BasePodStrategy,"close_pod_position",observed_close):
        r = bt.run_single_pod_backtest(pod,str(start.year),spec_override=spec,
                                       window=(start,end),include_fills=True)
    result = normalize(r["fills"])
    result["reason"] = result.time.map(reasons)
    return result, r["end_usdt"]-pod.initial_capital_usdt,r["bar_dd_pct"]


def custom(key,tf,kind,definition):
    return old.spec_from_custom_record(old.CustomStrategyRecord(key,1,key,"",kind,1,tf,definition,"",""))


def simulate(c,px,rates,name,start=START,end=END):
    # Capture the exact fills passed by each frozen simulator to its equity ledger.
    module = mt if name in ("D5","B15") else lf
    original = module._reconstruct_multi_coin_equity
    fills = []

    def capture(*args,**kw):
        fills.append(args[5])
        return original(*args,**kw)

    with patch.object(module,"_reconstruct_multi_coin_equity",capture):
        if module==mt:
            plan = mt.Plan(risk=.03,weighted=True) if name=="D5" else mt.PLANS[name]
            eq,_ = mt.simulate(c,px,rates,mt.panel(px),start,end,plan,1)
        else:
            sig = lf.signals(px,name,lf.RULES[name][1])
            _,eq = lf.replay(c,px,rates,sig,start,end)
    return normalize(fills[0]),eq.iloc[-1]-400,100*(eq/eq.cummax()-1).min()


def run():
    s = json.loads(SNAP.read_text())
    now = pd.Timestamp(s["end"],unit="s",tz="UTC").floor("5min")
    records = []

    def save(name,start,end,capital,result,kind="history"):
        fills,net,dd = result
        key = f"{kind}-{c}-{name}"
        fills.to_csv(OUT/f"{key}.csv",index=False)
        records.append(dict(key=key,kind=kind,coin=c,name=name,start=str(start),end=str(end),
                            initial=capital,net=float(net),dd=float(dd),fills=len(fills)))
        print(key,len(fills),round(net,3),flush=True)

    for c in lf.COINS:
        px,rates = lf.load(c)
        extended,actual,bars = current_data(c,px,rates,now)
        for p in s["pods"]:
            if p["coins"]!=[c]:
                continue
            pod = old.PodConfig(name=c,**p)
            key = p["strategy_id"]
            spec = None
            if key in s["defs"]:
                d = s["defs"][key]
                spec = custom(key,pod.timeframe,d["engine_type"],json.loads(d["definition_json"]))
            name = "fractal4h" if spec else "atr4h"
            save(name,START,END,pod.initial_capital_usdt,engine(pod,spec,px,rates,START,END))
            pid = int(pod.pod_id.split("_")[1])
            times = [pd.Timestamp(r[1],tz="UTC").floor("4h") for r in s["bars"] if r[0]==pid]
            start,end = min(times)-4*H,min(max(times),now.floor("4h"))
            save(name,start,end,pod.initial_capital_usdt,engine(pod,spec,extended,actual,start,end,True),"replay")
        for key,coin in old.COINS.items():
            if coin!=c:
                continue
            p = old.PRESETS[key]
            tf = p["timeframe"]
            pod = old.PodConfig("research",key,initial_capital_usdt=400,leverage=5,margin_mode="cross",
                                timeframe=tf,strategy_id=key,coins=[coin])
            spec = custom(key,tf,p["engineType"],old.variants(key)["base"])
            start = pd.Timestamp("2026-02-01",tz="UTC") if tf=="15M" else START
            source = bt._load_intraday_data("okx",c,"2026",tf) if tf=="15M" else px
            save(key,start,END,400,engine(pod,spec,source,rates,start,END))
        for name in ("D5","B15","turtle","squeeze","momentum"):
            save(name,START,END,400,simulate(c,px,rates,name))
        (OUT/"runs.json").write_text(json.dumps(records,indent=2))


if __name__=="__main__":
    run()
