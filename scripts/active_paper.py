"""D: public candles and an isolated paper ledger. No exchange account access."""
import json
import math
import os
from pathlib import Path
import time
from datetime import datetime, timezone

import requests
from scripts import coin_pool
from scripts import entry_signals as signals, market_review, review_models, review_store

ROOT = Path(__file__).resolve().parents[1] / "output/ai_active"
BOOK = ROOT / "book.json"
CONTROL = ROOT / "control.json"
STEP = 900
COINS = ("BTC", "ETH", "SOL")
FEE, SLIP = .0005, .0003


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    os.replace(tmp, path)


def control():
    if not CONTROL.exists():
        return dict(paused=False, version=0)
    data = json.loads(CONTROL.read_text(encoding="utf8"))
    if type(data["paused"]) is not bool or type(data["version"]) is not int:
        raise ValueError("invalid control")
    return data


def initial(coins=COINS):
    return dict(events=[], coins={c:dict(cash=400., last=0, calls=0, day=-1, asked=0,
                                         pos=None, plan=None, status="等待行情") for c in coins})


def event(book, coin, at, action, reason, **extra):
    book["events"].insert(0, dict(coin=coin, at=at, action=action, reason=reason, **extra))
    del book["events"][500:]


def settle(book, coin, end, bar, enabled):
    """Process one complete bar. Fill only at eligible opens. Stop wins ties."""
    row = book["coins"][coin]
    if end <= row["last"]:
        return
    o,h,l,c = bar
    p = row["plan"]
    if p:
        if not enabled or end > p["expiry"]:
            event(book, coin, end, "撤销", "已过期或停止入场")
            row["plan"] = None
        elif end-STEP >= p["valid"]:
            side = p["side"]
            entry = o*(1+side*SLIP)
            if p["low"] <= entry <= p["high"]:
                d = p["distance"]
                qty = min(row["cash"]/entry, row["cash"]*.005/(d+entry*(2*FEE+SLIP)))
                row["cash"] -= qty*entry*FEE
                row["pos"] = dict(entry=entry, qty=qty, side=side, stop=entry-side*d,
                                  t1=entry+side*d*1.5, t2=entry+side*d*3, partial=False)
                row["plan"] = None
                event(book, coin, end-STEP, "开多" if side==1 else "开空", "开盘落入区间", **row["pos"])
            elif side*(o-p["ref"]) <= -p["distance"]:
                row["plan"] = None
                event(book, coin, end-STEP, "撤销", "跳空越过失效位")
    pos = row["pos"]
    if pos:
        s = pos["side"]
        bad, good = (l,h) if s==1 else (h,l)
        for level, label in (("stop","止损"),("t1","止盈一"),("t2","止盈二")):
            px = pos[level]
            if level=="stop":
                if s*(bad-px)>0:
                    continue
                px = min(s*o,s*px)*s
            elif s*(good-px)<0 or (level=="t1" and pos["partial"]):
                continue
            px *= 1-s*SLIP
            size = pos["qty"]*(.5 if level=="t1" else 1)
            delta = size*(s*(px-pos["entry"])-px*FEE)
            row["cash"] += delta
            event(book, coin, end, label, "含双边手续费", price=px,
                  pnl=delta-size*pos["entry"]*FEE)
            if level!="t1":
                row["pos"] = None
                break
            pos.update(qty=size, partial=True)
    if row["plan"] and (end>=p["expiry"] or
                        (l<=p["ref"]-p["distance"] if p["side"]==1 else h>=p["ref"]+p["distance"])):
        row["plan"] = None
        event(book, coin, end, "撤销", "触及失效位或到期")
    row.update(last=end, price=c)


def candles(coin, end, last):
    r = requests.get("https://www.okx.com/api/v5/market/candles",
                     params=dict(instId=coin+"-USDT-SWAP",bar="15m",limit=300), timeout=8)
    r.raise_for_status()
    bars = {int(x[0])//1000+STEP:tuple(map(float,x[1:5])) for x in r.json()["data"] if x[8]=="1"}
    result = []
    for t in range(last+STEP,end+1,STEP):
        o,h,l,c = bars[t]
        if not 0<l<=min(o,c)<=max(o,c)<=h<math.inf:
            raise ValueError("bad prices")
        result.append((t,bars[t]))
    return result


def tick(book, coin, end, config, switch, save_path=BOOK, trace=None, *, demo_v2=False):
    row = book["coins"][coin]
    provider, mode, spec, key = config
    enabled = mode=="ready" and not switch["paused"]
    watch = row.get("watch")
    if watch and (not enabled or watch["version"]!=switch["version"] or watch["model"]!=spec[1]
                  or watch["provider"]!=provider or end>=watch["expiry"] or end-row["last"]>STEP):
        watch = row["watch"] = None
        event(book,coin,end,"结束观察","到期、行情中断或配置变化")
    plan = row["plan"]
    if plan and (not enabled or plan["version"]!=switch["version"]
                 or plan["model"]!=spec[1] or plan["provider"]!=provider):
        row.update(plan=None,status="信号已撤销")
        event(book,coin,int(time.time()),"撤销","暂停或配置变化")
    if row["last"]>=end:
        return
    was_busy = row["pos"] or row["plan"]
    if was_busy:
        bars = candles(coin,end,row["last"])
        allow = enabled and len(bars)==1 and control()==switch
        for t, bar in bars:
            settle(book,coin,t,bar,allow)
        row["status"] = "HOLD · 持仓管理" if row["pos"] else "等待入场" if row["plan"] else "等待下轮扫描"
        return
    if not enabled or (book.get("policy")!="V3" and row["cash"]<=0):
        row.update(last=end,status="暂停入场" if not enabled else "余额不足")
        return
    frames = market_review.market(coin,datetime.fromtimestamp(end,timezone.utc))
    if trace is not None:
        trace["frames"]=frames
    fast, hour = frames["15m"], frames["1H"]
    if watch:
        side = watch["side"]
        extreme = fast["low"] if side==1 else fast["high"]
        if side*(extreme-watch["level"])<=-watch["distance"]:
            event(book,coin,end,"结束观察","越过失效价")
            watch = row["watch"] = None
    row.update(last=end,price=fast["close"],snapshot=signals.snapshot(frames),
               status="等待关键位复测" if watch else "观察 · 未出现入场形态",setup=None)
    if not fast["oi"]:
        row["status"]="持仓量数据缺失 · 本轮跳过"
        return
    setup = signals.candidate(frames,watch)
    if not setup:
        return
    setup["conflict_4h"]=signals.conflict_4h(frames,setup["side"])
    row["setup"]=setup
    distance = fast["close"]*hour["atr_pct"]*.015
    if not .003 <= distance/fast["close"] <= .10:
        row["status"] = "波动超出范围"
        return
    if row["day"]!=end//86400:
        row.update(day=end//86400,calls=0)
    if demo_v2 and coin_pool.used(book,end//86400)>=coin_pool.DAILY:
        row["status"]="共享审核额度用完"
        return
    limit, cooldown = (12, STEP) if demo_v2 else (4, 3600)
    if row["calls"]>=limit or end-row["asked"]<cooldown:
        row["status"] = "今日额度用完" if row["calls"]>=limit else "模型冷却中"
        return
    if time.time()-end>300 or control()!=switch:
        row["status"]="跳过延迟扫描"
        return
    direction = "LONG" if setup["side"]==1 else "SHORT"
    bands = signals.options(setup,fast["close"],distance)
    row.update(asked=end,calls=row["calls"]+1,status="请求模型中",reason="",risk="")
    retest = setup["kind"]=="retest"
    if demo_v2 and retest:
        row["watch"] = None
    write(save_path,book)
    trial = False
    try:
        packet = dict(coin=coin,frames=frames,candidate=direction,setup=signals.LABELS[setup["kind"]],
                      level=setup["level"],options=bands,stop_distance=distance,conflict_4h=setup["conflict_4h"])
        fields, prompt = signals.demo_policy(direction,retest) if demo_v2 else (signals.FIELDS,signals.PROMPT)
        result = review_models.structured(packet,key,provider,spec,fields,prompt,"active_signal",900)
        if demo_v2 and retest and result["decision"]=="WAIT":
            result = dict(result,decision="SKIP",entry="NONE",reason="复测后仍要求等待，结束该信号")
        if demo_v2 and result["decision"]=="TRIAL":
            trial = True
            result = dict(result, decision=direction)
        signals.check_answer(result,direction,bands)
        decision = result["decision"]
        now = int(time.time())
        if decision not in (direction,"SKIP","WAIT") or now-end>300 or control()!=switch:
            raise ValueError("invalid or stale")
    except Exception:
        row["status"]="复测未通过 · 模型无效或过期" if demo_v2 and retest else "模型失败或信号失效"
        event(book,coin,int(time.time()),"跳过",row["status"])
        return
    if demo_v2:
        setup.update(policy="V2",tier=("trial" if trial else "standard") if decision==direction else None)
    row.update(status=decision,reason=result["reason"],risk=result["risk"],watch=None)
    if decision=="WAIT":
        row["watch"] = watch or dict(**setup,distance=distance,expiry=end+(8 if demo_v2 else 16)*STEP,
                                      version=switch["version"],provider=provider,model=spec[1])
    if decision==direction:
        ref = fast["close"] if result["entry"]=="CLOSE" else setup["level"]
        row["plan"] = dict(side=setup["side"],ref=ref,distance=distance,entry=result["entry"],
                           **bands[result["entry"]],valid=end if demo_v2 else end+STEP,
                           expiry=end+16*STEP,version=switch["version"],provider=provider,model=spec[1])
        if demo_v2:
            row["plan"].update(policy="V2",tier=setup["tier"],signal_ts=end)
    event(book,coin,now,decision,result["reason"],risk=result["risk"],model=spec[1],plan=row["plan"],
          setup=setup,snapshot=row["snapshot"],watch=row["watch"])


def run():
    import fcntl
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/"worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        book = json.loads(BOOK.read_text(encoding="utf8")) if BOOK.exists() else initial()
        while True:
            end = (int(time.time())-10)//STEP*STEP
            config, switch = review_store.runtime(), control()
            book.update(mode=config[1],provider=config[0])
            for coin in COINS:
                try:
                    tick(book,coin,end,config,switch)
                except Exception as exc:
                    book["coins"][coin]["status"]="数据异常 · 等待补齐"
                    print(coin,type(exc).__name__)
                book.update(heartbeat=int(time.time()))
                write(BOOK,book)
            time.sleep(40)


if __name__=="__main__":
    run()

