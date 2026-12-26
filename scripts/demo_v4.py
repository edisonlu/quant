"""V4 protection overlay for new simulated V3-sized positions only."""
import time
from contextlib import closing
from decimal import Decimal as D, ROUND_DOWN, ROUND_CEILING, ROUND_FLOOR
import json
import logging

from scripts import demo_v3 as v3
from scripts.flow_data import read, DB
from web.exit_compare import votes


def snapshot(api, cut):
    with closing(read(DB)) as db:
        item = db.execute("SELECT seen,body FROM flow WHERE coin=? AND end=?",
                          (api.inst.split("-")[0],cut)).fetchone()
        if not item or not cut <= item[0] <= time.time():
            return None
        prices = {(c,t):p for c,t,p in db.execute(
            "SELECT coin,end,price FROM prices WHERE coin IN ('BTC','ETH') AND end IN (?,?)",
            (cut,cut-900))}
    market = [prices[c,cut]/prices[c,cut-900]-1 for c in ("BTC","ETH")
              if (c,cut) in prices and (c,cut-900) in prices]
    minute = {int(b[0])//1000:list(map(float,b[1:5])) for b in
              api.get("market/candles",instId=api.inst,bar="1m",limit=26) if b[8]=="1"}
    bars = [minute[t] for t in range(cut-1200,cut,60)]
    return bars,json.loads(item[1]),market


def decide(api,t):
    g = t["guard"]
    s,e = t["side"],t["entry"]
    risk = s*(e-t["original_stop"])
    if risk<=0:
        return
    best = t["mark_high" if s==1 else "mark_low"]
    if s*(best-e)<risk:
        return
    now = int(time.time())
    g.setdefault("armed",now)
    cut = now//300*300
    if cut<t.get("open_fill_ms",0)//1000+1200 or cut<g["armed"] or cut<=g.get("cut",0) or now<g.get("retry",0):
        return
    g["retry"]=now+25
    try:
        data=snapshot(api,cut)
        if not data or time.time()>=cut+300:
            g["missing"]=True
            return
        flags,full=votes(s,*data)
    except Exception:
        logging.exception("V4 observation unavailable %s",api.inst)
        g["missing"]=True
        return
    g.update(flags=flags,cut=cut,missing=not full)
    if len(flags)==3:
        g["request"]="exit"
    elif len(flags)==2 and not g.get("protected"):
        g["request"]="half"
    if g.get("request"):
        g.setdefault("events",[]).append(dict(at=now,flags=flags,request=g["request"]))


def floor(q,lot):
    return (q/lot).to_integral_value(rounding=ROUND_DOWN)*lot


def cost(t):
    fee,tick,e = D(str(t["fee_rate"])),D(t["tick"]),D(str(t["entry"]))
    s=t["side"]
    price=e*(1+s*fee)/((1-s*fee)*(1-s*D(".0003")))
    return (price/tick).to_integral_value(rounding=ROUND_CEILING if s==1 else ROUND_FLOOR)*tick


def handle(api,book,row,left,fills,mark):
    t=row["tx"]
    g=t["guard"]
    cut_order=g.setdefault("order",{})
    done=v3.sync_exit(api,cut_order)
    if left!=D(t["body"]["sz"])-sum(fills)-done:
        raise v3.RiskError("V4 减仓等待仓位核对")
    if cut_order.get("cid"):
        row["status"]="V4 减仓待成交确认"
        return True
    if t.get("open_fill_ms"):
        path=v3.DEMO.parent / ("manual-%s-%s.json"%(api.inst.split("-")[0],t["open_fill_ms"]))
        if path.exists():
            command=json.loads(path.read_text())
            if command["signal"]==t["signal_ts"] and time.time()<=command["expires"]:
                g["request"]="exit"
                g.setdefault("events",[]).append(dict(at=int(time.time()),request="manual"))
                v3.ai.write(v3.DEMO,book)
            path.unlink(missing_ok=True)
    if not g.get("request"):
        decide(api,t)
    if not g.get("request"):
        return False
    v3.ai.write(v3.DEMO,book)
    if any(o.get("cid") for o in t["targets"]):
        v3.cancel_exits(api,t)
        row["status"]="V4 等待原止盈撤单确认"
        return True
    if g["request"]=="exit" or t["side"]*(mark-cost(t))<=0:
        t["exiting"]=True
        v3.close_rest(api,book,t,left)
        row["status"]="V4 全退待确认"
        return True
    lot,minimum = D(g["lot"]),D(g["minimum"])
    goal=D(g.setdefault("goal",str(floor(left/2,lot))))
    if goal-done>=minimum and left-(goal-done)>=minimum:
        v3.submit_exit(api,book,t,cut_order,goal-done)
        row["status"]="V4 减仓待确认"
        return True
    # Preserve completed tiers; resize unfilled quantities to the remaining fraction.
    g.update(protected=True,request=None,reduced=str(done))
    caps=[]
    for fill in fills:
        rest=floor((D(t["part"])-fill)*left/(left+done),lot)
        caps.append(str(fill+rest) if rest>=minimum or fill==D(t["part"]) else None)
    g["caps"]=caps
    for o in t["targets"]:
        o["attempts"]=0
    v3.ai.write(v3.DEMO,book)
    return False


def view(t):
    g=t.get("guard")
    if not g:
        return None
    return {k:g.get(k) for k in ("armed","flags","cut","missing","protected","reduced","request","events","caps")}
