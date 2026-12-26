"""Shared-account OKX demo execution. The sole account writer for AI signals."""
import hashlib
import json
import math
import queue
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from decimal import Decimal as D, ROUND_DOWN, ROUND_HALF_UP
from urllib.parse import urlencode

import requests

from scripts import coin_pool as pool, demo_v3 as v3
from scripts import active_paper as ai, review_store, signal_review, trade_funnel
from scripts.demo_gate import DEMO, gate
from web import state as st

ALGO = ("conditional","oco","trigger","move_order_stop","iceberg","twap")
QUOTE_INTERVAL = 30
EXEC_LOG_LIMIT = 300
BAR_MS = {"1m": 60_000, "5m": 300_000}
CANCEL_REASONS = {
    "0": "系统撤单",
    "1": "用户撤单",
    "2": "只减仓预挂单因保证金不足撤销",
    "3": "风控撤单",
    "13": "FOK 无法全额成交",
    "14": "IOC 未全额成交，剩余已撤",
    "15": "委托价格超出限制",
    "31": "Post-only 会吃单，已撤",
    "32": "自成交保护撤单",
}
_PATH_JOBS = queue.Queue()
_PATH_RESULTS = queue.Queue()
_PATH_THREAD = None
_PATH_LOCK = threading.Lock()


class Blocked(Exception):
    pass


def owner_credentials():
    # Worker runs with read-only access to the website's database.
    with closing(sqlite3.connect(st.users_db.db_path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""SELECT c.*,u.is_active,u.role FROM users u JOIN user_credentials c
            ON u.id=c.user_id WHERE u.is_legacy_owner=1""").fetchall()
    if len(rows)!=1:
        raise Blocked("无法确定模拟账户")
    return {k:v or "" for k,v in dict(rows[0]).items()}


def occupancy():
    registry = json.loads((st.ROOT_DIR/"state/runtime_procs.json").read_text(encoding="utf8"))
    pods = {p.pod_id:p for p in st.load_pods_config(st.ROOT_DIR/"pods.json",create_if_missing=False).pods}
    used = set()
    for pid,item in registry.items():
        # Only legacy processes without the order interlock need to be drained.
        if st.is_pid_alive(item["pid"]) and not item.get("ai_guard"):
            used.update(pods[pid].coins)
    for coin in pool.universe():
        if any(ai.ROOT.glob(f"ordinary-{coin}-*.pending")):
            used.add(coin)
    for r in st.read_all_pod_ledgers(st.ROOT_DIR/"state").values():
        if float(r["virtual_qty"]) or r.get("reconciliation") or r.get("rule_state",{}).get("pending"):
            used.add(r["instrument_id"].split("-")[0])
    return used


def allowed(raw,coin):
    coins = st.normalize_allowed_coins(raw["allowed_coins"])
    if not raw["is_active"] or raw["role"]!="admin" or (coins and coin not in coins):
        raise Blocked("账户未启用或不在白名单")
    if coin in occupancy():
        raise Blocked("普通策略持仓或委托待确认")


class Demo:
    def __init__(self,raw,coin):
        self.raw = raw
        self.fingerprint = hashlib.sha256(raw["api_key"].encode()).hexdigest()
        self.inst = coin+"-USDT-SWAP"

    def get(self,path,**query):
        url = "/api/v5/"+path+("?"+urlencode(query) if query else "")
        result = st.signed_demo(self.raw,"GET",url,timeout=6)
        if result.get("code")!="0" or not isinstance(result.get("data"),list):
            raise Blocked("OKX 查询失败 · "+str(result.get("code")))
        return result["data"]

    def positions(self):
        return [p for p in self.get("account/positions",instId=self.inst) if D(p["pos"])!=0]

    def pending(self):
        return self.get("trade/orders-pending",instId=self.inst) or any(
            self.get("trade/orders-algo-pending",instId=self.inst,ordType=t) for t in ALGO)

    def check(self):
        cfg, = self.get("account/config")
        if cfg["posMode"]!="net_mode" or "trade" not in cfg["perm"].split(","):
            raise Blocked("需净持仓模式和模拟交易权限")
        if self.pending() or self.positions():
            raise Blocked("OKX 已有挂单或仓位")
        ins, = self.get("account/instruments",instType="SWAP",instId=self.inst)
        if (ins["instId"]!=self.inst or ins["state"]!="live" or ins["ctType"]!="linear"
                or ins["ctValCcy"]!=self.inst.split("-")[0] or ins["settleCcy"]!="USDT"):
            raise Blocked("合约规格异常")
        return ins

    def bills(self,start):
        cursor = {}
        for _ in range(20):
            rows = self.get("account/bills",instId=self.inst,begin=start,limit=100,**cursor)
            yield from rows
            if len(rows)<100:
                return
            cursor = dict(after=rows[-1]["billId"])
        raise Blocked("账单分页未完成")


def num(x):
    return D(str(x))


def quote_view(quote, plan):
    side = plan["side"]
    bid = float(quote.get("bidPx") or quote.get("askPx") or quote["last"])
    ask = float(quote.get("askPx") or quote.get("bidPx") or quote["last"])
    last = float(quote.get("last") or (bid+ask)/2)
    px = ask if side==1 else bid
    low, high = float(plan["low"]), float(plan["high"])
    mid = (bid+ask)/2
    spread_bps = ((ask-bid)/mid*10000) if mid>0 else None
    return dict(bid=bid, ask=ask, last=last, px=px, low=low, high=high,
                in_range=low<=px<=high, spread_bps=None if spread_bps is None else round(spread_bps, 3),
                ts=int(quote.get("ts") or time.time()*1000))


def log_exec(book, rec):
    book.setdefault("exec_log", []).insert(0, rec)
    del book["exec_log"][EXEC_LOG_LIMIT:]


def excursion(side, entry, high, low):
    if not all(math.isfinite(x) and x>0 for x in (entry, high, low)) or high<low:
        raise ValueError("invalid excursion")
    mfe = (high-entry) if side==1 else (entry-low)
    mae = (entry-low) if side==1 else (high-entry)
    return dict(mfe_pct=mfe/entry*100, mae_pct=mae/entry*100, high=high, low=low)


def path_stats(side, entry, exit_px, high, low, *, complete=True, net_pct=None):
    raw = excursion(side, entry, high, low)
    realized = ((exit_px-entry) if side==1 else (entry-exit_px))/entry*100
    mfe = raw["mfe_pct"]
    capture = None if mfe<=0 else realized/mfe*100
    giveback = mfe-realized
    if realized-mfe > 1e-9 or (capture is not None and capture>100+1e-9) or giveback < -1e-9:
        complete = False
        capture = None
        giveback = None
    return dict(high=high, low=low, exit=exit_px,
                mfe_pct=round(raw["mfe_pct"], 4), mae_pct=round(raw["mae_pct"], 4),
                realized_pct=round(realized, 4),
                net_pct=None if net_pct is None else round(net_pct, 4),
                capture_pct=None if capture is None or not complete else round(capture, 2),
                giveback_pct=None if giveback is None or not complete else round(giveback, 4),
                path_complete=bool(complete))


def seed_extremes(entry, prices=(), mark_high=None, mark_low=None):
    vals = [float(entry)]
    vals.extend(float(x) for x in prices if x not in (None, "") and float(x)>0)
    if mark_high is not None:
        vals.append(float(mark_high))
    if mark_low is not None:
        vals.append(float(mark_low))
    return max(vals), min(vals)


def expected_complete_bars(start_ms, end_ms, step):
    ts = ((int(start_ms)+step-1)//step)*step
    out = []
    while ts+step<=end_ms:
        out.append(ts)
        ts += step
    return out


def demo_bars(inst, bar, start_ms, end_ms):
    rows, cursor = [], None
    headers = {"x-simulated-trading":"1"}
    step = BAR_MS[bar]
    recent = requests.get("https://www.okx.com/api/v5/market/candles",
                          params=dict(instId=inst, bar=bar, limit=300), headers=headers, timeout=6)
    recent.raise_for_status()
    rows.extend(recent.json().get("data") or [])
    reached = bool(rows) and min(int(x[0]) for x in rows) <= start_ms
    pages = 0
    while not reached and pages<8:
        params = dict(instId=inst, bar=bar, limit=100)
        if cursor:
            params["after"] = cursor
        elif rows:
            params["after"] = str(min(int(x[0]) for x in rows))
        response = requests.get("https://www.okx.com/api/v5/market/history-candles",
                                params=params, headers=headers, timeout=6)
        response.raise_for_status()
        data = response.json().get("data") or []
        pages += 1
        if not data:
            break
        rows.extend(data)
        cursor = data[-1][0]
        if int(cursor) <= start_ms:
            reached = True
    truncated = (not reached) and pages>=8 and bool(rows) and min(int(x[0]) for x in rows)>start_ms
    seen, out = set(), []
    for item in rows:
        ts = int(item[0])
        if ts in seen or ts+step<=start_ms or ts>=end_ms:
            continue
        high, low = float(item[2]), float(item[3])
        if 0 < low <= high < math.inf:
            seen.add(ts)
            out.append((ts, high, low))
    return out, truncated


def demo_trades(inst, start_ms, end_ms):
    headers = {"x-simulated-trading":"1"}
    cursor, out = str(end_ms+1), []
    covered = False
    for page in range(20):
        response = requests.get("https://www.okx.com/api/v5/market/history-trades",
                                params=dict(instId=inst, type="2", after=cursor, limit=100),
                                headers=headers, timeout=6)
        response.raise_for_status()
        data = response.json().get("data") or []
        if not data:
            covered = True
            break
        for item in data:
            ts, px = int(item["ts"]), float(item["px"])
            if start_ms <= ts <= end_ms and px>0:
                out.append(px)
        oldest = min(int(x["ts"]) for x in data)
        if oldest < start_ms or len(data)<100:
            covered = True
            break
        cursor = str(oldest)
    else:
        covered = False
    return out, covered


def hold_extremes(inst, start_ms, end_ms, entry, mark_high=None, mark_low=None, fills=()):
    high, low = seed_extremes(entry, fills, mark_high, mark_low)
    complete = True
    span = max(0, end_ms-start_ms)
    bar = "1m" if span <= 6*3600*1000 else "5m"
    step = BAR_MS[bar]
    try:
        bars, truncated = demo_bars(inst, bar, start_ms, end_ms)
        if not bars and bar=="1m":
            bar, step = "5m", BAR_MS["5m"]
            bars, truncated = demo_bars(inst, bar, start_ms, end_ms)
        if truncated:
            complete = False
        expected = expected_complete_bars(start_ms, end_ms, step)
        got = sorted(ts for ts,_,_ in bars if ts>=start_ms and ts+step<=end_ms)
        if got != expected:
            complete = False
        for ts, h, l in bars:
            if ts+step<=start_ms or ts>=end_ms:
                continue
            if ts>=start_ms and ts+step<=end_ms:
                high, low = max(high, h), min(low, l)
        windows = []
        if expected:
            first, last = expected[0], expected[-1]
            if start_ms < first:
                windows.append((start_ms, first-1))
            if last+step < end_ms:
                windows.append((last+step, end_ms))
        elif span>0:
            windows.append((start_ms, end_ms))
        for left, right in windows:
            if left>right:
                continue
            trades, covered = demo_trades(inst, left, right)
            if trades:
                high, low = max(high, max(trades)), min(low, min(trades))
            if not trades or not covered:
                complete = False
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError):
        complete = False
    return high, low, complete


def cancel_view(order, tx):
    code = str(order.get("cancelSource") or "")
    text = (order.get("cancelSourceReason") or "").strip() or CANCEL_REASONS.get(code, "")
    submitted = int(tx.get("submitted") or order.get("cTime") or 0)
    ended = int(order.get("uTime") or time.time()*1000)
    quote = tx.get("quote") or {}
    return dict(cancel_source=code or None, cancel_reason=text or None,
                cancel_ms=None if not submitted else max(0, ended-submitted),
                px=tx["body"].get("px"), bid=quote.get("bid"), ask=quote.get("ask"),
                fill_sz=order.get("accFillSz"))


def path_job_from_event(event):
    if event.get("action")!="已平仓" or not event.get("path_pending"):
        return None
    return dict(coin=event["coin"], signal_ts=event.get("signal_ts"), inst=event.get("inst"),
                side=event.get("side"), entry=event.get("entry_px") or event.get("entry"),
                exit=event.get("exit"), start_ms=event.get("open_fill_ms"),
                end_ms=event.get("close_fill_ms"), fills=event.get("fill_pxs") or [],
                mark_high=event.get("mark_high"), mark_low=event.get("mark_low"),
                net_pct=event.get("net_pct"), qty=event.get("qty"))


def compute_path(job):
    high, low, complete = hold_extremes(job["inst"], job["start_ms"], job["end_ms"], job["entry"],
                                        job.get("mark_high"), job.get("mark_low"), job.get("fills") or [])
    stats = path_stats(job["side"], job["entry"], job["exit"], high, low,
                       complete=complete, net_pct=job.get("net_pct"))
    stats.update(path_pending=False, path_complete=stats["path_complete"])
    return dict(job, stats=stats)


def apply_path(book, result):
    stats = result["stats"]
    coin, signal_ts = result["coin"], result.get("signal_ts")
    for event in book.get("events") or []:
        if (event.get("coin")==coin and event.get("action")=="已平仓"
                and event.get("signal_ts")==signal_ts and event.get("path_pending")):
            event.update(mfe_pct=stats["mfe_pct"], mae_pct=stats["mae_pct"],
                         capture_pct=stats["capture_pct"], giveback_pct=stats["giveback_pct"],
                         realized_pct=stats["realized_pct"], net_pct=stats.get("net_pct"),
                         path_high=stats["high"], path_low=stats["low"],
                         path_complete=stats["path_complete"], path_pending=False)
            break
    row = book["coins"].get(coin)
    if row and (row.get("path") or {}).get("signal_ts")==signal_ts:
        row["path"] = dict(stats, signal_ts=signal_ts)


def _path_worker():
    while True:
        job = _PATH_JOBS.get()
        try:
            _PATH_RESULTS.put(compute_path(job))
        except Exception:
            job = dict(job)
            stats = path_stats(job["side"], job["entry"], job["exit"],
                               *seed_extremes(job["entry"], job.get("fills") or [],
                                              job.get("mark_high"), job.get("mark_low")),
                               complete=False, net_pct=job.get("net_pct"))
            stats.update(path_pending=False, path_complete=False)
            _PATH_RESULTS.put(dict(job, stats=stats))


def ensure_path_thread():
    global _PATH_THREAD
    with _PATH_LOCK:
        if _PATH_THREAD is None or not _PATH_THREAD.is_alive():
            _PATH_THREAD = threading.Thread(target=_path_worker, name="ai-path", daemon=True)
            _PATH_THREAD.start()


def schedule_path(job):
    _PATH_JOBS.put(job)


def drain_paths(book):
    changed = False
    while True:
        try:
            apply_path(book, _PATH_RESULTS.get_nowait())
            changed = True
        except queue.Empty:
            return changed


def resume_paths(book):
    for event in book.get("events") or []:
        job = path_job_from_event(event)
        if job and job.get("inst") and job.get("start_ms") and job.get("end_ms"):
            schedule_path(job)


def path_summary(events):
    rows = [e for e in events or [] if e.get("action")=="已平仓" and e.get("path_complete")
            and e.get("mfe_pct") is not None]
    if not rows:
        return dict(n=0)
    captures = [e["capture_pct"] for e in rows if e.get("capture_pct") is not None]
    def median(xs):
        ys = sorted(xs)
        mid = len(ys)//2
        return ys[mid] if len(ys)%2 else (ys[mid-1]+ys[mid])/2
    return dict(n=len(rows), mfe_pct=median([e["mfe_pct"] for e in rows]),
                mae_pct=median([e["mae_pct"] for e in rows]),
                capture_pct=None if not captures else median(captures),
                realized_pct=median([e["realized_pct"] for e in rows if e.get("realized_pct") is not None] or [0]),
                net_pct=median([e["net_pct"] for e in rows if e.get("net_pct") is not None] or [0]))


def build(ins,plan,cash,quote):
    s = plan["side"]
    tick,lot,ct,minimum = (D(ins[k]) for k in ("tickSz","lotSz","ctVal","minSz"))
    price = D(quote["askPx" if s==1 else "bidPx"])
    if not num(plan["low"]) <= price <= num(plan["high"]):
        return None
    dist = num(plan["distance"])
    cap = num(cash)
    size = min(cap/num(plan["high"]),cap*D(".005")/(dist+price*D(".0013")))
    if plan.get("tier")=="trial":
        size /= 2
    half = (size/ct/lot/2).to_integral_value(rounding=ROUND_DOWN)*lot
    if dist<tick*2:
        raise Blocked("止损距离不足两个价格档位")
    if half<minimum or half<=0:
        raise Blocked("风险预算不足以分两批止盈")
    def target(mult):
        px = price+s*dist*num(mult)
        return format((px/tick).to_integral_value(rounding=ROUND_HALF_UP)*tick,"f")
    cid = "QAI"+secrets.token_hex(11)
    stop,t1,t2 = target(-1),target(1.5),target(3)
    legs = [dict(attachAlgoClOrdId=cid+str(i),tpTriggerPx=px,tpOrdPx="-1",sz=format(half,"f"))
            for i,px in enumerate((t1,t2))]
    legs.append(dict(attachAlgoClOrdId=cid+"2",slTriggerPx=stop,slOrdPx="-1"))
    body = dict(instId=ins["instId"],tdMode="isolated",side="buy" if s==1 else "sell",
                posSide="net",ordType="fok",sz=format(half*2,"f"),px=format(price,"f"),
                clOrdId=cid,attachAlgoOrds=legs)
    return dict(body=body,side=s,ct=str(ct),stop=float(stop),t1=float(t1),t2=float(t2))


def send(book,coin,api,tx):
    row = book["coins"][coin]
    with gate():
        raw = owner_credentials()
        allowed(raw,coin)
        if coin not in pool.enabled() or pool.capacity(book)<=0:
            raise Blocked("币种已停用或共享仓位已满")
        plan = row["plan"]
        provider,mode,spec,_ = review_store.runtime()
        switch = ai.control()
        if (raw!=api.raw or switch["paused"] or switch["version"]!=plan["version"]
                or time.time()>=plan["expiry"] or mode!="ready" or provider!=plan["provider"]
                or spec[1]!=plan["model"] or abs(time.time()-tx["quoted"])>8):
            raise Blocked("下单前校验未通过")
        if tx.get("v3"):
            if tx["cfg"]!=v3.config() or api.positions() or api.pending():
                raise Blocked("配置或持仓有变化，请等待重查")
            if abs(time.time()-tx["quoted"])>7 or time.time()>=plan["expiry"]:
                raise Blocked("报价过期")
        tx.update(signal_ts=plan.get("signal_ts"),key=api.fingerprint,submitted=int(time.time()*1000),seen={},balance=row["cash"])
        row.update(tx=tx,plan=None,status="等待 OKX 确认")
        quote = tx.get("quote") or {}
        ai.event(book,coin,int(time.time()),"委托","OKX 模拟 · "+tx["body"]["clOrdId"],
                 tier=tx.get("tier"),immediate=tx.get("immediate"),signal_ts=plan.get("signal_ts"),
                 bid=quote.get("bid"),ask=quote.get("ask"),px=tx["body"]["px"],
                 spread_bps=quote.get("spread_bps"),in_range=quote.get("in_range"))
        log_exec(book, dict(at=int(time.time()), coin=coin, action="委托",
                            signal_ts=plan.get("signal_ts"), immediate=tx.get("immediate"),
                            px=tx["body"]["px"], bid=quote.get("bid"), ask=quote.get("ask"),
                            spread_bps=quote.get("spread_bps"), sz=tx["body"]["sz"]))
        if tx.get("v3") and D(tx["previous_lever"])!=tx["leverage"]:
            tx["setting_leverage"]=True
        ai.write(DEMO,book)
        if tx.get("setting_leverage"):
            v3.lever(api,tx["leverage"])
            if abs(time.time()-tx["quoted"])>8 or time.time()>=plan["expiry"]:
                raise Blocked("报价已过期，等待恢复杠杆")
            del tx["setting_leverage"]
            ai.write(DEMO,book)
    # Never resend a timed-out POST. Resolve the durable client ID by GET.
    response = st.signed_demo(api.raw,"POST","/api/v5/trade/order",tx["body"])
    result, = response["data"]
    if result["sCode"]=="0" and result["ordId"]:
        tx["ordId"]=result["ordId"]
        if tx.get("v3"):
            ai.write(DEMO,book)
            reconcile(book,coin,api)
    elif result["sCode"] in ("51000","51008","51020","51076","51083","51089","51091","51092","51093","51121"):
        ai.event(book,coin,int(time.time()),"拒单","OKX "+result["sCode"],signal_ts=tx.get("signal_ts"))
        if tx.get("v3"):
            tx["setting_leverage"]=True
            ai.write(DEMO,book)
            v3.restore(api,tx)
        row.update(tx=None,status="OKX 拒单 "+result["sCode"])
    else:
        raise Blocked("订单待核对 · "+result["sCode"])

def account(book,coin,bills):
    row = book["coins"][coin]
    tx = row["tx"]
    for b in sorted(bills,key=lambda x:int(x["ts"])):
        if (b["instId"]!=tx["body"]["instId"] or b["ccy"]!="USDT" or
                int(b["ts"])<tx["start"] or b["type"] not in ("2","8")):
            continue
        bid = b["billId"]
        if not bid or b["mgnMode"]!="isolated":
            raise Blocked("存在非本策略账单，请核对")
        if bid in tx["seen"]:
            continue
        funding = b["type"]=="8"
        if funding:
            if b["subType"] not in ("173","174"):
                raise Blocked("资金费类型异常")
            label,qty,fee = "资金费",D(0),D(0)
        else:
            opening = b["ordId"]==tx["ordId"]
            if (b["subType"]=="1") != (opening==(tx["side"]==1)) or b["subType"] not in ("1","2"):
                raise Blocked("检测到额外交易，请核对")
            qty = D(b["sz"])*(1 if opening else -1)
            fee = D(b["fee"])
            label = ("开多" if tx["side"]==1 else "开空") if opening else "平仓成交"
            px = float(b.get("px") or 0)
            if px>0:
                tx.setdefault("fill_pxs", []).append(px)
            ts = int(b["ts"])
            if opening:
                tx["open_fill_ms"] = min(tx.get("open_fill_ms") or ts, ts)
            else:
                tx["close_fill_ms"] = max(tx.get("close_fill_ms") or 0, ts)
        pnl = D(b["pnl"])
        if not all(x.is_finite() for x in (pnl,fee,qty)):
            raise Blocked("账单数值异常")
        tx["seen"][bid]=str(qty)
        row["cash"] += float(pnl+fee)
        row["fees"] += float(fee)
        if funding:
            row["funding"] += float(pnl)
        ai.event(book,coin,int(b["ts"])//1000,label,"OKX 账单 "+bid,
                 signal_ts=tx.get("signal_ts"),delta=float(pnl+fee),fee=float(fee),fill=b.get("px",""),contracts=str(abs(qty)))


def reconcile(book,coin,api):
    row = book["coins"][coin]
    tx = row["tx"]
    if tx["key"]!=api.fingerprint:
        raise Blocked("账户变化，需核对原委托")
    body = tx["body"]
    if tx.get("setting_leverage"):
        if api.positions() or api.pending():
            raise Blocked("请核对委托状态")
        v3.restore(api,tx)
        row.update(tx=None,status="未提交或已拒单 · 已恢复杠杆")
        return
    if "start" not in tx:
        order, = api.get("trade/order",instId=api.inst,clOrdId=body["clOrdId"])
        if order["clOrdId"]!=body["clOrdId"] or order["instId"]!=api.inst:
            raise Blocked("委托标识不匹配")
        if order["state"]=="canceled" and not D(order["accFillSz"]):
            if api.positions() or api.pending():
                raise Blocked("撤单后仍有订单或仓位")
            v3.restore(api,tx)
            info = cancel_view(order, tx)
            bits = ["OKX 未全额成交"]
            if info["cancel_source"]:
                bits.append("撤单代码 "+info["cancel_source"])
            if info["cancel_reason"]:
                bits.append(info["cancel_reason"])
            reason = " · ".join(bits)
            row.update(tx=None,status="未成交 · 已撤单")
            ai.event(book,coin,int(time.time()),"撤单",reason,signal_ts=tx.get("signal_ts"), **info)
            log_exec(book, dict(at=int(time.time()), coin=coin, action="撤单",
                                signal_ts=tx.get("signal_ts"), state=order.get("state"), **info))
            return
        if order["state"]!="filled" or D(order["accFillSz"])!=D(body["sz"]):
            raise Blocked("委托尚未确认")
        avg = float(order["avgPx"])
        submit = float(body["px"])
        fill_ms = int(order.get("fillTime") or order.get("uTime") or order["cTime"])
        tx.update(ordId=order["ordId"],start=int(order["cTime"]),entry=avg,
                  avg_px=avg,submit_px=submit,slippage=round((avg-submit)*tx["side"], 8),
                  mark_high=avg,mark_low=avg,open_fill_ms=fill_ms,fill_pxs=[avg])
        if tx.get("v3"):
            v3.track(book,coin,tx,row)
        row["fill_diag"] = dict(submit=submit, avg=avg, slippage=tx["slippage"],
                                bid=(tx.get("quote") or {}).get("bid"),
                                ask=(tx.get("quote") or {}).get("ask"))
        log_exec(book, dict(at=int(time.time()), coin=coin, action="成交",
                            signal_ts=tx.get("signal_ts"), submit=submit, avg=avg,
                            slippage=tx["slippage"], sz=body["sz"]))
    positions = api.positions()
    if positions:
        p, = positions
        if (p["mgnMode"]!="isolated" or p["posSide"]!="net"
                or not 0<D(p["pos"])*tx["side"]<=D(body["sz"])):
            raise Blocked("持仓不匹配，请核对")
        mark = float(p["markPx"])
        tx["mark_high"] = max(float(tx.get("mark_high") or tx["entry"]), mark)
        tx["mark_low"] = min(float(tx.get("mark_low") or tx["entry"]), mark)
        row.update(price=mark,pos=dict(entry=tx["entry"],side=tx["side"],
                   qty=float(abs(D(p["pos"]))*D(tx["ct"])),stop=tx["stop"],t1=tx["t1"],
                   t2=tx["t2"],partial=abs(D(p["pos"]))<D(body["sz"])))
        legs = [a for kind in ("conditional","oco") for a in
                api.get("trade/orders-algo-pending",instId=api.inst,ordType=kind)]
        if not any(a.get("slTriggerPx") and float(a["slTriggerPx"])==tx["stop"]
                   and a.get("side")!=body["side"] for a in legs):
            row["status"]="警告 · 未确认交易所止损，请立即核对"
        elif not tx.get("v3") and not any(a.get("tpTriggerPx") for a in legs):
            row["status"]="警告 · 未确认止盈，请核对"
        else:
            row["status"]="OKX 持仓 · 已挂保护"
    else:
        row.update(pos=None,status="等待平仓对账")
    now = int(time.time()*1000)
    begin = max(tx["start"],tx.get("sync",tx["start"])-3600000)
    if now-begin>6*86400000:
        raise Blocked("账单同步中断，请人工核对")
    account(book,coin,api.bills(begin))
    tx["sync"]=now
    net = sum(map(D,tx["seen"].values()))
    if positions:
        if net!=abs(D(p["pos"])):
            raise Blocked("持仓与账单数量待核对")
        if tx.get("v3"):
            v3.manage(api,book,row,p,legs)
        return
    if net or sum(D(x) for x in tx["seen"].values() if D(x)>0)!=D(body["sz"]):
        raise Blocked("等待完整成交账单")
    if tx.get("v3"):
        v3.cancel_exits(api,tx)
    if now-tx.setdefault("flat",now)<60000 or api.pending() or api.positions():
        return
    v3.restore(api,tx)
    fills = [float(x) for x in (tx.get("fill_pxs") or []) if x]
    start_ms = int(tx.get("open_fill_ms") or tx["start"])
    end_ms = int(tx.get("close_fill_ms") or now)
    if end_ms < start_ms:
        end_ms = start_ms
    exit_px = float(row.get("price") or tx["entry"])
    closes = [e for e in book.get("events") or []
              if e.get("coin")==coin and e.get("action")=="平仓成交" and e.get("signal_ts")==tx.get("signal_ts")
              and e.get("fill")]
    qty = float(abs(D(body["sz"]))*D(tx["ct"]))
    if closes:
        filled = sum(float(e.get("contracts") or 0) for e in closes)
        if filled:
            exit_px = sum(float(e["fill"])*float(e.get("contracts") or 0) for e in closes)/filled
            fills.extend(float(e["fill"]) for e in closes)
    high, low = seed_extremes(tx["entry"], fills+[exit_px], tx.get("mark_high"), tx.get("mark_low"))
    notional = tx["entry"]*qty
    net = row["cash"]-tx["balance"]
    if tx.get("v3"):
        v3.finish(book,tx,row,net,end_ms)
    net_pct = None if notional<=0 else net/notional*100
    stats = path_stats(tx["side"], tx["entry"], exit_px, high, low, complete=False, net_pct=net_pct)
    stats.update(path_pending=True)
    job = dict(coin=coin, signal_ts=tx.get("signal_ts"), inst=body["instId"], side=tx["side"],
               entry=tx["entry"], exit=exit_px, start_ms=start_ms, end_ms=end_ms, fills=fills,
               mark_high=tx.get("mark_high"), mark_low=tx.get("mark_low"), net_pct=net_pct, qty=qty)
    ai.event(book,coin,now//1000,"已平仓","本轮净盈亏（含手续费、已结资金费）",
             signal_ts=tx.get("signal_ts"),delta=net,inst=body["instId"],side=tx["side"],
             entry_px=tx["entry"],qty=qty,open_fill_ms=start_ms,close_fill_ms=end_ms,
             fill_pxs=fills,mark_high=tx.get("mark_high"),mark_low=tx.get("mark_low"),
             mfe_pct=stats["mfe_pct"],mae_pct=stats["mae_pct"],capture_pct=stats["capture_pct"],
             giveback_pct=stats["giveback_pct"],realized_pct=stats["realized_pct"],
             net_pct=stats.get("net_pct"),path_high=stats["high"],path_low=stats["low"],
             exit=stats["exit"],slippage=tx.get("slippage"),path_complete=False,path_pending=True)
    log_exec(book, dict(at=now//1000, coin=coin, action="已平仓", signal_ts=tx.get("signal_ts"),
                        delta=net, **stats, slippage=tx.get("slippage")))
    row.update(tx=None,status="已平仓 · 对账完成",path=dict(stats, signal_ts=tx.get("signal_ts")))
    schedule_path(job)


def process(book,coin,end,config,switch,trace=None):
    row = book["coins"][coin]
    raw = owner_credentials()
    api = Demo(raw,coin)
    if row.get("tx"):
        reconcile(book,coin,api)
        return
    if coin not in pool.enabled():
        row.update(watch=None,plan=None,setup=None,last=end,status="已停用")
        return
    if pool.capacity(book)<=0:
        row.update(watch=None,plan=None,setup=None,last=end,status="共享仓位或预算已满")
        raise Blocked(row["status"])
    try:
        allowed(raw,coin)
    except Blocked:
        if row["plan"] or row.get("watch"):
            ai.event(book,coin,int(time.time()),"撤销","币种不可用")
        row.update(plan=None,watch=None,setup=None,snapshot=None,last=end)
        raise
    plan = row["plan"]
    if not plan:
        if row["last"]<end and config[1]=="ready" and not switch["paused"]:
            if book.get("pool_version"):
                quote, = api.get("market/ticker",instId=api.inst)
                if not pool.ready(quote):
                    row.update(last=end,setup=None,watch=None)
                    raise Blocked(pool.liquidity_issue(quote))
            if api.positions() or api.pending():
                row.update(watch=None,setup=None,snapshot=None)
                raise Blocked("OKX 已有仓位或挂单")
        ai.tick(book,coin,end,config,switch,save_path=DEMO,trace=trace,demo_v2=True)
        plan = row["plan"]
        if not plan or plan.get("signal_ts")!=end:
            return
        if trace is not None:
            trace["approval"] = (row["status"], row["setup"], row["reason"])
        ai.write(DEMO,book)
        row["status"]="等待入场"
        if time.time()-end <= 300:
            try_entry(book,coin,api,plan,immediate=True)
        return
    now = time.time()
    if (switch["paused"] or switch["version"]!=plan["version"] or config[1]!="ready"
            or config[0]!=plan["provider"] or config[2][1]!=plan["model"] or now>=plan["expiry"]):
        row.update(plan=None,status="计划过期" if now>=plan["expiry"] else "暂停或配置变化",last=end)
        ai.event(book,coin,int(now),"撤销",row["status"])
        return
    if now<plan.get("valid", 0):
        return
    if end>row["last"]:
        bars = ai.candles(coin,end,row["last"])
        row.update(last=end,status="等待入场")
        if len(bars)!=1 or any((b[2]<=plan["ref"]-plan["distance"] if plan["side"]==1 else
                                b[1]>=plan["ref"]+plan["distance"]) for _,b in bars):
            row.update(plan=None,status="行情中断或信号失效")
            ai.event(book,coin,int(now),"撤销",row["status"])
            return
    if now-row.get("quote_at",0) < QUOTE_INTERVAL:
        return
    try_entry(book,coin,api,plan,immediate=False)


def try_entry(book,coin,api,plan,*,immediate):
    row = book["coins"][coin]
    quote, = api.get("market/ticker",instId=api.inst)
    view = quote_view(quote, plan)
    row.update(quote=view, quote_at=time.time())
    if book.get("pool_version") and not pool.ready(quote):
        raise Blocked(pool.liquidity_issue(quote))
    if immediate and time.time()-plan["signal_ts"]>300:
        return
    if not view["in_range"]:
        row["status"]="报价未到入场区间 · 等待复查"
        return
    ins = api.check()
    if api.positions() or api.pending():
        raise Blocked("OKX 已有挂单或仓位")
    quote, = api.get("market/ticker",instId=api.inst)
    view = quote_view(quote, plan)
    row.update(quote=view, quote_at=time.time())
    if book.get("pool_version") and not pool.ready(quote):
        raise Blocked(pool.liquidity_issue(quote))
    if not view["in_range"]:
        row["status"]="报价未到入场区间 · 等待复查"
        return
    budget=pool.capacity(book) if book.get("policy")=="V3" else min(row["cash"],pool.capacity(book))
    if budget<=0:
        raise Blocked("共享仓位或预算已满")
    if book.get("policy")=="V3":
        params=v3.inputs(api,book,ins)
        quote, = api.get("market/ticker",instId=api.inst)
        view = quote_view(quote,plan)
        if not pool.ready(quote) or not view["in_range"]:
            raise Blocked("报价或流动性变化")
        tx = v3.build(ins,plan,row["snapshot"],quote,params)
        if tx:
            tx["guard"]=dict(lot=str(ins["lotSz"]),minimum=str(ins["minSz"]))
    else:
        tx = build(ins,plan,budget,quote)
    if tx:
        tx.update(tier=plan.get("tier","standard"), immediate=immediate,
                  quoted=int(quote["ts"])/1000, quote=view)
        send(book,coin,api,tx)
    else:
        row["status"]="报价未到入场区间 · 等待复查"


def expand(book):
    for coin, defaults in ai.initial(pool.universe())["coins"].items():
        if coin not in book["coins"]:
            book["coins"][coin]=dict(defaults,funding=0.,fees=0.,tx=None)
    book.update(pool_version=1,shared_limit=pool.DAILY,slots=pool.SLOTS,slot_budget=pool.SLOT)


def scan_order(book,end):
    coins=list(book["coins"])
    offset=(end//ai.STEP)%len(coins)
    coins=coins[offset:]+coins[:offset]
    return sorted(coins,key=lambda c:(not pool.reserved(book["coins"][c]), not book["coins"][c].get("plan")))


def run():
    import fcntl
    ai.ROOT.mkdir(parents=True,exist_ok=True)
    with (ai.ROOT/"worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if DEMO.exists():
            book = json.loads(DEMO.read_text(encoding="utf8"))
        else:
            book = ai.initial()
            for row in book["coins"].values():
                row.update(funding=0.,fees=0.,tx=None)
            book.update(venue="OKX Demo")
            ai.write(DEMO,book)
        expand(book)
        observer=signal_review.Observer()
        funnel=trade_funnel.Recorder()
        funnel.resume(book,(int(time.time())-10)//ai.STEP*ai.STEP)
        ensure_path_thread()
        resume_paths(book)
        while True:
            if drain_paths(book):
                ai.write(DEMO,book)
            end = (int(time.time())-10)//ai.STEP*ai.STEP
            config,switch = review_store.runtime(),ai.control()
            book.update(mode=config[1],provider=config[0],policy="V3",exit_policy="V4",daily_limit=12)
            try:
                expand(book)
                selected=pool.enabled()
                if time.time()-(book.get("funds") or {}).get("at",0)>45:
                    book["funds"]=v3.funds(Demo(owner_credentials(),"BTC"),book)
            except Exception as exc:
                selected=[]
                book["funds"]={}
                print("V3 refresh",type(exc).__name__)
            book.update(slots=len(selected),slot_budget=None)
            book["pool_enabled"]=selected
            for coin in scan_order(book,end):
                row = book["coins"][coin]
                if coin not in selected and not pool.reserved(row):
                    row.update(plan=None,watch=None,setup=None,last=end,status="已停用")
                    continue
                if row["last"]>=end and not (row.get("tx") or row.get("plan")):
                    continue
                previous=row.get("plan") or row.get("tx") or {}
                trace={"origin":previous.get("signal_ts"),"busy":bool(previous)}
                before=book["events"][0] if book["events"] else None
                blocked="AI 持仓或订单对账" if row.get("tx") else "已有待入场计划" if row.get("plan") else None
                fresh=row["last"]<end or bool(blocked)
                try:
                    process(book,coin,end,config,switch,trace)
                except (Blocked,v3.RiskError) as exc:
                    row["status"]=str(exc)
                    blocked=str(exc)
                except Exception as exc:
                    row["status"]="订单待核对 · 已锁定" if row.get("tx") else "查询失败 · 禁止入场"
                    blocked=row["status"]
                    print(coin,type(exc).__name__)
                book["heartbeat"]=int(time.time())
                ai.write(DEMO,book)
                if trace["busy"] or (not switch["paused"] and config[1]=="ready"):
                    funnel.capture(coin,end,trace,row,blocked if blocked==row["status"] else None,book["events"],before)
                if fresh and not switch["paused"] and config[1]=="ready":
                    observer.capture(coin,end,trace,row,blocked,config[2][1])
                if drain_paths(book):
                    ai.write(DEMO,book)
            book["heartbeat"]=int(time.time())
            try:
                v3.observe(book,Demo)
            except Exception as exc:
                print("shadow",type(exc).__name__)
            if book.get("funds"):
                try:
                    book["funds"]["used"]=v3.reserves(book)[0]
                except v3.RiskError:
                    book["funds"]={}
            book["path_summary"]=path_summary(book.get("events"))
            ai.write(DEMO,book)
            time.sleep(15)


if __name__=="__main__":
    run()
