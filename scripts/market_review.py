"""On-demand public market review, independent of D5 entry grading."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import requests
from scripts import review_models, flow_data

BARS = {"15m":900,"1H":3600,"4H":14400,"1Dutc":86400}
FIELDS = {k:{"type":"string"} for k in ("overview","alignment","position","risk","watch")}
PROMPT = """你是模拟交易观察员。仅用输入中的 OKX 已收盘 K 线统计、资金数据和 D5 模拟持仓。不要建议下单、给价格预测或编造数据。
返回严格 JSON 对象，五个字段均为简体中文短文，每项不超过100字。
overview 概括行情；alignment 比较15分钟、1小时、4小时、日线的趋势共振或分歧；
position 诊断模拟持仓与趋势冲突，无持仓或数据缺失明确说明；risk 描述反向风险与日线收盘检查止损的局限；
watch 给出可验证的观察条件。change_pct 是单根涨跌，range 是最近20根高低区间，
stop_distance_pct 是按最新15分钟收盘计算的止损余量，负数表示已越过参考位。
结合 volume_ratio（对前20根均量）、support/resistance（此前20根低高点）、structure、1H 的 vwap24 和 15m 的 oi（合约持仓量变化）。
持仓量不代表多空方向，扫高低仅为价格形态推断。缺失数据不可猜测，不得声称已看到清算或挂单。"""


PROMPT += flow_data.GUIDE


def oi_changes(rows, end):
    points = {int(r[0])//1000:float(r[1]) for r in rows if int(r[0])<=end*1000}
    latest = max(points)
    if latest%300 or end-latest>300:
        raise ValueError("stale open interest")
    values = [points[latest-lag] for lag in (0,900,3600,14400)]
    if not all(0<v<math.inf for v in values):
        raise ValueError("invalid open interest")
    return dict(asof=datetime.fromtimestamp(latest,timezone.utc).isoformat(),
                contracts=values[0], **{key:round((values[0]/v-1)*100,4) for key,v in
                zip(("pct15m","pct1h","pct4h"),values[1:])})


def interest(coin,now):
    try:
        reply = requests.get("https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history",
                             params=dict(instId=coin+"-USDT-SWAP",period="5m",limit=60),timeout=6)
        reply.raise_for_status()
        return oi_changes(reply.json()["data"],int(now.timestamp())//900*900)
    except (requests.RequestException,ValueError,KeyError,TypeError,IndexError,OverflowError):
        return None


def summarize(rows, seconds, now):
    end = int(now.timestamp())//seconds*seconds
    data = {int(r[0])//1000+seconds: r for r in rows if r[8]=="1"}
    times = range(end-59*seconds,end+1,seconds)
    if not all(t in data for t in times):
        raise ValueError("missing confirmed candles")
    bars = [tuple(map(float,data[t][1:5])) for t in times]
    for o,h,l,c in bars:
        if not (0<l<=min(o,c)<=max(o,c)<=h and all(map(math.isfinite,(o,h,l,c)))):
            raise ValueError("invalid candle")
    close = [b[3] for b in bars]
    price = close[-1]
    ma20,ma50 = sum(close[-20:])/20,sum(close[-50:])/50
    trend = "偏多" if price>ma20>ma50 else "偏空" if price<ma20<ma50 else "分歧"
    tr = [max(bars[i][1],close[i-1])-min(bars[i][2],close[i-1]) for i in range(-14,0)]
    volumes = [float(data[t][6]) for t in times][-24:]
    if not all(0<=v<math.inf for v in volumes):
        raise ValueError("invalid volume")
    avg = sum(volumes[-21:-1])/20
    vwap = sum((h+l+c)/3*v for (_,h,l,c),v in zip(bars[-24:],volumes))/sum(volumes) if sum(volumes) else None
    def bounds(window):
        return min(b[2] for b in window),max(b[1] for b in window)
    support,resistance = bounds(bars[-21:-1])
    l1,h1 = bounds(bars[-21:-11])
    l2,h2 = bounds(bars[-11:-1])
    structure = "高低点抬升" if l2>l1 and h2>h1 else "高低点下降" if l2<l1 and h2<h1 else "交错"
    o,h,l,c = bars[-1]
    return dict(asof=datetime.fromtimestamp(end,timezone.utc).isoformat(),close=price,
                open=o,high=h,low=l,previous=close[-2],support=support,resistance=resistance,
                structure=structure,volume=volumes[-1],volume_ratio=round(volumes[-1]/avg,4) if avg else None,
                sweep_low=l<support<c,sweep_high=h>resistance>c,
                vwap24=round(vwap,6) if vwap else None,move4_atr=round((price-close[-5])*14/sum(tr),3) if sum(tr) else None,
                change_pct=round((price/close[-2]-1)*100,3),trend=trend,
                ma20=round(ma20,6),ma50=round(ma50,6),atr_pct=round(sum(tr)/14/price*100,3),
                range=[min(b[2] for b in bars[-20:]),max(b[1] for b in bars[-20:])])


def market(coin,now):
    def fetch(bar):
        r = requests.get("https://www.okx.com/api/v5/market/candles",
                         params=dict(instId=coin+"-USDT-SWAP",bar=bar,limit=80),timeout=8)
        r.raise_for_status()
        return summarize(r.json()["data"],BARS[bar],now)
    with ThreadPoolExecutor(5) as pool:
        oi = pool.submit(interest,coin,now)
        frames = dict(zip(BARS,pool.map(fetch,BARS)))
        frames["15m"]["oi"] = oi.result()
        flow = flow_data.latest(coin,int(now.timestamp())//900*900)
        if flow:
            frames["15m"]["flow"] = flow
        return frames


def position(path,coin,now,price):
    try:
        book = json.loads(path.read_text(encoding="utf8"))
        age = (now-datetime.fromisoformat(book["asof"])).total_seconds()
        if not 0<=age<=4500:
            return {"state":"账本过期"}
        row = book["coins"][coin]
        qty = float(row["qty"])
        if not math.isfinite(qty):
            raise ValueError()
        if not qty:
            return dict(state="无持仓",asof=book["asof"])
        stop = float(row["stop"])
        if not 0<stop<math.inf:
            raise ValueError()
        return dict(state="持有多头" if qty>0 else "持有空头",asof=book["asof"],stop=round(stop,6),
                    stop_distance_pct=round((price-stop)/price*100*(1 if qty>0 else -1),3))
    except (TypeError,ValueError,OSError,KeyError):
        return {"state":"账本不可用"}


def analyze(coin,path,provider,spec,key):
    now = datetime.now(timezone.utc)
    frames = market(coin,now)
    packet = dict(symbol=coin,frames=frames,d5=position(path,coin,now,frames["15m"]["close"]))
    answer = review_models.structured(packet,key,provider,spec,FIELDS,PROMPT,"market_review",1200)
    return dict(**packet,answer=answer,created=now.isoformat())

