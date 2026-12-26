"""V3 risk sizing, exchange stop management and matched exit observations (demo only)."""
import json
import math
import time
import secrets
from decimal import Decimal as D, ROUND_DOWN, ROUND_HALF_UP

from scripts import active_paper as ai
from scripts.demo_gate import DEMO

CONFIG = ai.ROOT / "risk-v3.json"
DEFAULT = dict(allocation=50, leverage=20, risk=0.5, total=5)


class RiskError(Exception):
    pass


def validate(cfg):
    if (set(cfg) != set(DEFAULT) or any(type(v) not in (float,int) or not math.isfinite(v)
                                        for v in cfg.values())
            or not 0 < cfg["allocation"] <= 100
            or not 1 <= cfg["leverage"] <= 20 or int(cfg["leverage"]) != cfg["leverage"]
            or not 0 < cfg["risk"] <= min(2,cfg["total"]) or cfg["total"] > 10):
        raise RiskError("分配比例须在 0–100% 内，杠杆 1–20 整数，单笔风险不超过 2% 和总风险，总风险不超过 10%")
    return cfg


def config():
    return validate(json.loads(CONFIG.read_text(encoding="utf8")) if CONFIG.exists() else DEFAULT.copy())


def reserves(book):
    risk = margin = 0.
    for row in book["coins"].values():
        t = row.get("tx")
        if not t:
            if row.get("pos"):
                raise RiskError("未确认持仓来源")
            continue
        if t.get("v3"):
            risk += t["risk"]
            margin += t["margin"]
        else:
            # V2: reserve full original size even after a partial fill.
            q = float(t["body"]["sz"])*float(t["ct"])
            px = float(t["body"]["px"])
            risk += q*(abs(px-t["stop"])+px*.0013)
            margin += q*px
    return risk,margin


def funds(api,book):
    cfg = config()
    balance, = api.get("account/balance",ccy="USDT")
    d, = [v for v in balance["details"] if v["ccy"]=="USDT"]
    eq,free = float(d["eq"]),float(d["availBal"])
    if not all(math.isfinite(v) and v>=0 for v in (eq,free)):
        raise RiskError("模拟账户余额无效")
    budget = eq*cfg["allocation"]/100
    used,margin = reserves(book)
    return dict(cfg=cfg, equity=eq, budget=budget, free=free, used=used,
                available=max(0,min(free,budget-margin)), limit=budget*cfg["total"]/100,
                at=int(time.time()))


def inputs(api,book,ins):
    family = ins["instFamily"]
    rates, = api.get("account/trade-fee",instType="SWAP",instFamily=family)
    fee = abs(D(next((g["taker"] for g in rates.get("feeGroup",[])
                      if g["groupId"]==ins["groupId"]),rates.get("takerU"))))
    if not 0<=fee<D(".01"):
        raise RiskError("合约费率异常")
    tiers = api.get("public/position-tiers",instType="SWAP",tdMode="isolated",instFamily=family)
    info, = api.get("account/leverage-info",instId=api.inst,mgnMode="isolated")
    f = book["funds"] = funds(api,book)
    return f,fee,tiers,info["lever"]


def build(ins,plan,snapshot,quote,inputs):
    f,fee,tiers,old = inputs
    cfg = f["cfg"]
    s = plan["side"]
    price = D(quote["askPx" if s==1 else "bidPx"])
    if not D(str(plan["low"]))<=price<=D(str(plan["high"])):
        return None
    tick,ct,lot,minimum = [D(ins[k]) for k in ("tickSz","ctVal","lotSz","minSz")]
    def rounded(value):
        return (value/tick).to_integral_value(rounding=ROUND_HALF_UP)*tick
    base = D(str(plan["distance"]))
    level = D(str(snapshot["support" if s==1 else "resistance"]))
    # Floor at 1.5 hourly ATR, plus 0.2 ATR beyond the pre-signal structure.
    dist = max(base,s*(price-level)+base*D("0.2")/D("1.5"))
    stop = rounded(price-s*dist)
    dist = s*(price-stop)
    if not tick*2<=dist<=price*D(".10") or level<=0:
        raise RiskError("结构止损过远或价格精度不足")
    target = f["budget"]*cfg["risk"]/100*(.5 if plan.get("tier")=="trial" else 1)
    if target+f["used"]>f["limit"]:
        raise RiskError("剩余计划风险不足")
    cost = fee*2+D(".0003")
    unit = dist+price*cost
    # Both margin and full-size loss are reserved until final reconciliation.
    sz = (D(str(target))/unit/ct/lot).to_integral_value(rounding=ROUND_DOWN)*lot
    tier = min((v for v in tiers if D(v["maxSz"])>=sz),key=lambda v:D(v["maxSz"]),default=None)
    if not tier or sz>min(D(ins["maxLmtSz"]),D(ins["maxMktSz"])):
        raise RiskError("超出合约档位或下单上限")
    mmr = D(tier["mmr"])
    # Leave at least another stop distance before estimated liquidation.
    leverage = int(min(D(str(cfg["leverage"])),D(ins["lever"]),D(tier["maxLever"]),
                       1/(2*dist/price+(mmr+cost)*D("1.25"))))
    if leverage<1:
        raise RiskError("强平缓冲不足")
    margin = sz*ct*price*(D(1)/leverage+cost)
    if margin>D(str(f["available"])):
        raise RiskError("可用保证金不足")
    part = (sz*D(".3")/lot).to_integral_value(rounding=ROUND_DOWN)*lot
    if part<minimum or part<=0 or sz-2*part<minimum:
        raise RiskError("小于分批止盈最小张数")
    cid = "QAI"+secrets.token_hex(11)
    body = dict(instId=ins["instId"],tdMode="isolated",posSide="net",side="buy" if s==1 else "sell",
                ordType="fok",px=format(price,"f"),sz=format(sz,"f"),clOrdId=cid,
                attachAlgoOrds=[dict(attachAlgoClOrdId=cid+"S",slTriggerPx=format(stop,"f"),
                                     slOrdPx="-1",slTriggerPxType="mark")])
    return dict(v3=True,cfg=cfg,body=body,side=s,ct=str(ct),tick=str(tick),stop=float(stop),
                base=float(base),original_stop=float(stop),fee_rate=float(fee),part=str(part),stage=0,
                t1=float(rounded(price+s*dist*D("1.5"))),t2=float(rounded(price+s*dist*3)),
                leverage=leverage,previous_lever=old,risk=float(sz*ct*unit),margin=float(margin))


class Rejected(RiskError):
    pass


def post(api,path,body):
    from web import state
    result = state.signed_demo(api.raw,"POST","/api/v5/"+path,body)
    detail=(result.get("data") or [{}])[0]
    if isinstance(detail,dict) and detail.get("sCode") in {
            "51000","51008","51020","51121","51131","51148","51169","51201","51202"}:
        raise Rejected("警告 · OKX 拒单 "+detail["sCode"])
    if result.get("code")!="0" or not result.get("data") or result["data"][0].get("sCode","0")!="0":
        raise RiskError("OKX 未确认操作 · "+str(result.get("code")))
    return result["data"][0]


def lever(api,value):
    result = post(api,"account/set-leverage",dict(instId=api.inst,lever=str(value),mgnMode="isolated"))
    if D(result["lever"])!=D(str(value)):
        raise RiskError("逐仓杠杆未确认")


def restore(api,t):
    if t.get("v3") and D(t["previous_lever"])!=t["leverage"]:
        lever(api,t["previous_lever"])


def submit_exit(api,book,t,order,amount,px=None):
    """Intent is durable before POST. Never duplicate an unresolved instruction."""
    if order.get("attempts",0)>=4:
        raise RiskError("警告 · 减仓多次失败，请核对")
    if time.time()<order.get("retry_at",0):
        raise RiskError("警告 · 减仓待重试")
    order.update(cid="QEX"+secrets.token_hex(11),amount=str(amount),
                 attempts=order.get("attempts",0)+1)
    ai.write(DEMO,book)
    body=dict(instId=api.inst,tdMode="isolated",posSide="net",reduceOnly=True,
              side="sell" if t["side"]==1 else "buy",ordType="limit" if px else "market",
              sz=format(amount,"f"),clOrdId=order["cid"])
    if px:
        body["px"]=format(D(str(px)),"f")
    try:
        post(api,"trade/order",body)
    except Rejected:
        order.pop("cid")
        order["retry_at"]=time.time()+30
        ai.write(DEMO,book)
        raise


def sync_exit(api,order):
    """Return cumulative fills across replacements, including live partial fills."""
    done=D(order.get("done","0"))
    if not order.get("cid"):
        return done
    result,=api.get("trade/order",instId=api.inst,clOrdId=order["cid"])
    if (result["clOrdId"]!=order["cid"] or result["instId"]!=api.inst
            or str(result["reduceOnly"]).lower()!="true"):
        raise RiskError("警告 · 减仓订单标识不符")
    filled=D(result["accFillSz"])
    if not 0<=filled<=D(order["amount"]):
        raise RiskError("警告 · 减仓成交数量异常")
    if result["state"] in ("canceled","mmp_canceled","filled"):
        order["done"]=str(done+filled)
        order.pop("cid")
        if filled:
            order["attempts"]=0
    elif result["state"] not in ("live","partially_filled"):
        raise RiskError("警告 · 减仓状态未知")
    return done+filled


def cancel_exits(api,t):
    ids={o["cid"] for o in t.get("targets",[]) if o.get("cid")}
    if not ids:
        return
    for order in api.get("trade/orders-pending",instId=api.inst):
        if order.get("clOrdId") in ids and str(order.get("reduceOnly")).lower()=="true":
            post(api,"trade/cancel-order",dict(instId=api.inst,clOrdId=order["clOrdId"]))


def close_rest(api,book,t,left):
    closer=t.setdefault("closer",dict(start=str(left)))
    amount=sync_exit(api,closer)
    if D(closer["start"])-amount!=left or closer.get("cid"):
        raise RiskError("警告 · 趋势退出等待成交核对")
    submit_exit(api,book,t,closer,left)


def manage(api,book,row,p,legs):
    t = row["tx"]
    s,mark = t["side"],D(p["markPx"])
    size,part = D(t["body"]["sz"]),D(t["part"])
    left = abs(D(p["pos"]))
    stops = [a for a in legs if a.get("slTriggerPx") and a.get("side")!=t["body"]["side"]
             and a.get("algoClOrdId")==t["body"]["clOrdId"]+"S"]
    if len(stops)!=1 or D(stops[0]["sz"])<left:
        raise RiskError("警告 · 请核对 V3 交易所止损")
    stop = stops[0]
    current = D(stop["slTriggerPx"])
    if s*(current-D(str(t["stop"])))<0:
        raise RiskError("警告 · 交易所止损待同步")
    row["pos"]["stop"] = t["stop"] = float(current)
    liq = p.get("liqPx")
    if liq and D(liq)>0 and s*(current-D(liq))<=0:
        raise RiskError("警告 · 强平价格已越过止损")
    targets=t.setdefault("targets",[{},{}])
    fills=[sync_exit(api,o) for o in targets]
    if max(fills)>part or size-sum(fills)-D(t.get("closer",{}).get("start","0"))<0:
        raise RiskError("警告 · 分批止盈数量异常")
    g=t.get("guard") or {}
    if g and not t.get("exiting") and "closer" not in t:
        from scripts import demo_v4
        if demo_v4.handle(api,book,row,left,fills,mark):
            return
    expected=size-sum(fills)-D(g.get("order",{}).get("done","0"))
    if t.get("exiting") and "closer" not in t:
        if left!=expected:
            raise RiskError("警告 · 退出数量待核对")
        if any(o.get("cid") for o in targets):
            cancel_exits(api,t)
            row["status"]="等待止盈撤单确认"
            return
        close_rest(api,book,t,left)
        row["status"]="趋势退出待对账"
        return
    if "closer" in t:
        close_rest(api,book,t,left)
        row["status"]="趋势退出待对账"
        return
    if left!=expected:
        raise RiskError("警告 · 减仓与仓位等待核对")
    caps=[D(v) if v is not None else None for v in g.get("caps",[part,part])]
    stage=t["stage"]=sum(q==cap for q,cap in zip(fills,caps))
    if g.get("protected"):
        from scripts import demo_v4
        candidate=demo_v4.cost(t)
        if s*(mark-candidate)<=0:
            t["exiting"]=True
            ai.write(DEMO,book)
            cancel_exits(api,t)
            row["status"]="V4 已穿越保护价 · 等待退出"
            return
        if s*(candidate-current)>0:
            post(api,"trade/amend-algos",dict(instId=api.inst,algoId=stop["algoId"],cxlOnFail=False,
                 newSlTriggerPx=format(candidate,"f"),newSlOrdPx="-1",newSlTriggerPxType="mark"))
            row["status"]="V4 等待成本止损确认"
            return
    row["status"]="OKX 持仓 · 已挂保护"
    if not stage:
        for i,o in enumerate(targets):
            if caps[i] and fills[i]<caps[i] and not o.get("cid"):
                submit_exit(api,book,t,o,caps[i]-fills[i],t["t1" if not i else "t2"])
                row["status"]="交易所止损已挂 · 止盈待确认"
    if stage:
        tick = D(t["tick"])
        candidate = D(str(t["entry"]))
        if stage==2:
            if time.time()-t.get("atr_at",0)>300:
                bars = sorted((int(x[0]),D(x[2]),D(x[3]),D(x[4])) for x in
                              api.get("market/candles",instId=api.inst,bar="1H",limit=18) if x[8]=="1")[-15:]
                if len(bars)!=15 or any(b[0]-a[0]!=3600000 for a,b in zip(bars,bars[1:])):
                    raise RiskError("移动止损待更新 · 小时行情缺失")
                atr = sum(max(b[1],a[3])-min(b[2],a[3]) for a,b in zip(bars,bars[1:]))/14
                t.update(atr=str(atr),atr_at=time.time())
            trail = D(str(t["mark_high" if s==1 else "mark_low"]))-s*2*D(t["atr"])
            candidate = max(candidate*s,trail*s)*s
        candidate = (candidate/tick).to_integral_value(rounding=ROUND_HALF_UP)*tick
        if s*(mark-candidate)<=0:
            # Price already retraced through the new stop between worker polls.
            t["exiting"]=True
            ai.write(DEMO,book)
            cancel_exits(api,t)
            if any(o.get("cid") for o in targets):
                row["status"]="等待止盈撤单确认"
                return
            close_rest(api,book,t,left)
            row["status"]="OKX 持仓 · 趋势退出待核对"
            return
        if s*(candidate-current)>=tick:
            post(api,"trade/amend-algos",dict(instId=api.inst,algoId=stop["algoId"],cxlOnFail=False,
                 newSlTriggerPx=format(candidate,"f"),newSlOrdPx="-1",newSlTriggerPxType="mark"))
            row["status"]="OKX 持仓 · 等待止损更新确认"
            return
        if stage==1:
            for i,o in enumerate(targets):
                if caps[i] and fills[i]<caps[i] and not o.get("cid"):
                    submit_exit(api,book,t,o,caps[i]-fills[i],t["t1" if not i else "t2"])
                    row["status"]="交易所止损已挂 · 止盈待确认"


def track(book,coin,t,row):
    book.setdefault("shadow",[]).append(dict(coin=coin,signal=t["signal_ts"],entry=t["entry"],
        side=t["side"],base=t["base"],qty=float(t["body"]["sz"])*float(t["ct"]),fee=t["fee_rate"],
        start_funding=row["funding"],minute=t["open_fill_ms"]//60000*60000,stage=0,
        prior=0.,first=True,stop=t["original_stop"],target=t["t2"]))
    if t.get("guard"):
        book["shadow"][-1].update(v4=True,t1=t["t1"],portion=float(t["part"])/float(t["body"]["sz"]),
                                  opened=t["open_fill_ms"]//1000)


def finish(book,t,row,net,ms):
    item = next(x for x in book["shadow"] if x["coin"]==t["body"]["instId"].split("-")[0]
                and x["signal"]==t["signal_ts"])
    item["interventions"]=t.get("guard",{}).get("events",[])
    item.update(actual=net,actual_ex=net-row["funding"]+item["start_funding"],closed=ms)


def advance(x,bar):
    # V2 same entry/quantity, original ATR distance, half at each target.
    stamp = int(bar[0])
    if stamp!=x["minute"]:
        x["invalid"]=True
        return
    x["minute"]+=60000
    s,d,e = x["side"],x["base"],x["entry"]
    hi,lo = float(bar[2]),float(bar[3])
    best,worst = sorted([s*(hi-e),s*(lo-e)],reverse=True)
    if "exit" not in x:
        hit = best>=(1.5 if x["stage"]==0 else 3)*d
        sl = worst<=-d
        if (x["first"] and (hit or sl)) or (hit and sl):
            x["invalid"]=True
            return
        x["first"]=False
        def pnl(move,fraction):
            return x["qty"]*fraction*(move-(2*e+s*move)*x["fee"]-e*.0003)
        if sl:
            x.update(exit=stamp,kind="stop",prior=x["prior"]+pnl(-d,1-.5*x["stage"]))
        elif hit:
            if not x["stage"]:
                x.update(stage=1,prior=pnl(1.5*d,.5))
            if best>=3*d:
                x.update(exit=stamp,kind="tp",prior=x["prior"]+pnl(3*d,.5))
    elif stamp<=x["exit"]+43200000:
        if best>=(0 if x["kind"]=="stop" else 4*d):
            x["rebound"]=True
        if stamp==x["exit"]+43200000:
            x["reviewed"]=True


def observe(book,Demo):
    from scripts.active_demo import owner_credentials
    now=time.time()
    for x in book.get("shadow",[]):
        if x.get("v4") or x.get("invalid") or x.get("reviewed") or now-x.get("checked",0)<90:
            continue
        x["checked"]=now
        api=Demo(owner_credentials(),x["coin"])
        bars=api.get("market/candles",instId=api.inst,bar="1m",limit=300)
        for bar in sorted(bars,key=lambda b:int(b[0])):
            if int(bar[0])>=x["minute"] and bar[8]=="1":
                advance(x,bar)
                if x.get("v4") or x.get("invalid") or x.get("reviewed"):
                    break
        break


def summary(rows):
    rows=[x for x in rows if not x.get("v4")]
    pairs=[x for x in rows if "closed" in x and "exit" in x and not x.get("invalid")]
    out=dict(n=len(pairs),invalid=sum(bool(x.get("invalid")) for x in rows),
             pending=len(rows)-len(pairs)-sum(bool(x.get("invalid")) for x in rows),
             actual=sum(x["actual"] for x in pairs))
    for name,k,ts in (("v2","prior","exit"),("v3","actual_ex","closed")):
        value=peak=dd=0.
        for x in sorted(pairs,key=lambda x:x[ts]):
            value+=x[k]
            peak=max(peak,value)
            dd=max(dd,peak-value)
        out[name]=value
        out[name+"_dd"]=dd
    for kind in ("stop","tp"):
        sample=[x for x in pairs if x.get("reviewed") and x["kind"]==kind]
        out[kind]=[sum(bool(x.get("rebound")) for x in sample),len(sample)]
    return out
