"""Closed-bar candidates. The model selects from bounded actions, never order size."""
LABELS = {"breakout":"放量突破","pullback":"趋势回调","sweep":"扫高低点反转","retest":"关键位复测"}
FIELDS = dict(decision=dict(type="string",enum=["LONG","SHORT","WAIT","SKIP"]),
              entry=dict(type="string",enum=["CLOSE","LEVEL","NONE"]),
              reason=dict(type="string"),risk=dict(type="string"))
PROMPT = """仅为 OKX 模拟盘评估给定的候选机会。只返回严格 JSON 对象，字段 decision、entry、reason、risk。
decision 只能是候选方向 LONG 或 SHORT、等待复测 WAIT、放弃 SKIP。禁止反向。证据不足等待，结构失效或风险高就放弃。
同意入场时 entry 从 options 中选择 CLOSE（收盘附近）或 LEVEL（关键位附近）。等待或放弃必须填 NONE。
WAIT 表示等待后续15分钟K线触及 level 后沿候选方向收回，再提交审核。reason 给依据，risk 给失效风险，均为简体中文各80字内。
"""
CONTEXT = """结合15m、1H、4H、1Dutc的结构和日线冲突，判断延续性、过度延伸、假突破。support/resistance 为此前20根低高点，
conflict_4h=true 表示与4小时趋势相反。此时评估是否出现反转，结合1小时结构、关键位收复或跌破、量比和持仓量变化，
区分反转、短时回调和假突破，在 reason 说明依据。4小时反向本身不能作为唯一否决理由，也不能单凭放量追单。
structure 对比前后两段各10根。volume_ratio 为相对前20根均量，vwap24 为24根量加权典型价，move4_atr 为4根变动的ATR倍数。
15m.oi 为同一合约持仓量与15分钟、1小时、4小时变化百分比。结合价格和成交量判断，持仓量不代表多空方向。
扫高低点只是价格形态，不能推断实际清算或挂单。缺失数据不可猜测。"""


from scripts.flow_data import GUIDE
CONTEXT += GUIDE
PROMPT += CONTEXT


def demo_policy(direction, retest):
    choices = [direction, "TRIAL", "SKIP"]
    if not retest:
        choices.append("WAIT")
    fields = dict(FIELDS, decision=dict(type="string", enum=choices))
    instructions = (
        "仅评估 OKX 模拟盘候选，判断未来1至4小时沿候选方向的机会。"
        "只输出严格 JSON 对象，字段 decision、entry、reason、risk。"
        f"decision 限 {', '.join(choices)}。{direction} 表示标准风险入场，TRIAL 表示同向半风险试探。"
        "结构清晰且有延续证据时用标准仓。有交易依据但存在局部分歧时考虑 TRIAL。"
        "不要求所有周期一致。结构失效或没有优势就 SKIP，禁止反向。"
        "标准仓或 TRIAL 必须从 options 选择 entry，CLOSE 为当前价附近，LEVEL 为关键位附近。"
        "SKIP 的 entry 必须为 NONE。reason 和 risk 各用80字以内中文。"
    )
    instructions += ("本次已经触及并收回关键位，必须作最终判断，禁止再次等待。"
                     if retest else "仅缺少明确的关键位复测时允许 WAIT，entry 为 NONE。")
    return fields, instructions + "\n" + CONTEXT


def conflict_4h(frames,side):
    return frames["4H"]["trend"]==("偏空" if side==1 else "偏多")


def candidate(frames,watch=None,*,shape_only=False):
    """shape_only is for observation, never used to authorize an entry."""
    f,h = frames["15m"],frames["1H"]
    ratio = f["volume_ratio"]
    if not ratio or f["sweep_low"] and f["sweep_high"]:
        return None
    c = f["close"]
    for side,bias,opposite in ((1,"偏多","偏空"),(-1,"偏空","偏多")):
        if side*(c-f["open"])<=0:
            continue
        touch = f["low"] if side==1 else f["high"]
        def reclaimed(level):
            return side*(touch-level)<=0<side*(c-level)
        if watch:
            if side==watch["side"] and h["trend"]!=opposite and reclaimed(watch["level"]):
                return dict(kind="retest",level=watch["level"],side=side)
            continue
        key = "support" if side==1 else "resistance"
        if f["sweep_low" if side==1 else "sweep_high"] and ratio>=1 and (shape_only or h["trend"]!=opposite):
            return dict(kind="sweep",level=f[key],side=side)
        if not shape_only and (f["trend"]!=bias or h["trend"]!=bias):
            continue
        edge = f["resistance" if side==1 else "support"]
        if side*(c-edge)>0 and ratio>=1.5:
            return dict(kind="breakout",level=edge,side=side)
        if (reclaimed(f["ma20"]) and side*(f["previous"]-f["ma20"])>0
                and (shape_only or (h["vwap24"] and side*(c-h["vwap24"])>0))):
            return dict(kind="pullback",level=f["ma20"],side=side)
    return None


def options(setup,close,distance):
    centers = {"CLOSE":close}
    if 0<setup["side"]*(close-setup["level"])<=distance*.5:
        centers["LEVEL"]=setup["level"]
    return {k:dict(low=v-distance*.25,high=v+distance*.25) for k,v in centers.items()}


def check_answer(result,direction,bands):
    decision,entry = result["decision"],result["entry"]
    if not ((decision==direction and entry in bands) or
            (decision in ("WAIT","SKIP") and entry=="NONE")):
        raise ValueError("direction or entry outside candidate")


def snapshot(frames):
    f=frames["15m"]
    return dict({k:f[k] for k in ("asof","support","resistance","structure","volume_ratio","oi","sweep_low","sweep_high")},
                trend4h=frames["4H"]["trend"],close=f["close"])

