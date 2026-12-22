"""Standalone, offline, aggregate-only report. No API or web application dependency."""
from html import escape
import json
from pathlib import Path

import pandas as pd

OUT = Path("output/research")
NAMES = dict(fractal4h="4H 鳄鱼碎形",atr4h="4H ATR 趋势",nm_1h_4h_be="旧 · 神经动量",
             fa_1h_4h_be="旧 · 1H 碎形",dip_4h_1d_hwr="旧 · 日线回调",
             grid_15m_wide="旧 · 15m 网格",squeeze="4H 收缩突破",turtle="日线海龟",
             momentum="日线动量",D5="D5 动量",B15="B15 动量")
COLUMNS = dict(coin="品种",n="已平仓",net="净额 U",gross="毛利 U",fees="手续费",funding="资金费",
               win="胜率 %",pf="盈利因子",dd="最大回撤 %",expectancy="每笔 U",mfe="MFE %",
               mae="MAE %",capture="盈利捕获 %",giveback="回吐 U",no_top5="去前 5% 后 U",
               stress="静态压力 U",strategy="策略 / 仓",year="年份",trend="方向效率",
               volatility="波动率",initial="起始 U",no_best_year="去最好年份 U",
               recovery_pct="24h 恢复 %",recovery_n="可观测数",gross_to_loss="毛赚净亏笔数")


def table(df,fields,precision=2):
    frame = df[fields.split()].copy()
    if "strategy" in frame:
        frame.strategy = frame.strategy.replace(NAMES)
    frame = frame.replace({"trend":"趋势","range":"震荡","mixed":"过渡","high":"高","low":"低","unknown":"缺失"})
    return '<div class="scroll">'+frame.rename(columns=COLUMNS).to_html(
        index=False,border=0,na_rep="—",float_format=lambda x:f"{x:,.{precision}f}")+'</div>'


def build():
    def read(name):
        return pd.read_csv(OUT/(name+".csv"))
    s = read("summary")
    h = s[s.source=="history"].merge(read("engine").rename(columns={"name":"strategy"})[
        ["coin","strategy","dd","initial"]],on=["strategy","coin"],validate="1:1")
    current = h[h.strategy.isin(["fractal4h","atr4h"])].sort_values("coin")
    y,r = read("year"),read("regime")
    snap = json.loads((OUT/"snapshot.json").read_text())
    stamp = pd.Timestamp(snap["end"],unit="s",tz="UTC").strftime("%Y-%m-%d %H:%M UTC")
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Quant Lab · 策略体检</title>
<style>
*{box-sizing:border-box}body{background:#f1f4f8;color:#142a41;margin:0 auto;max-width:1280px;padding:3vw;
font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
header{background:#132c45;color:white;padding:24px;border-radius:14px}h1,h2,p{margin:8px 0}h2{font-size:20px;margin-top:24px}
section,details,article{background:white;padding:16px;border-radius:12px;margin:10px 0;min-width:0}
small{color:#48627b}header small{color:#88e1d4}summary{cursor:pointer;font-weight:bold}summary:hover{color:#0a6871}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(270px,100%),1fr));gap:12px}
strong{font-size:26px;display:block;color:#076a60}.scroll{overflow:auto}table{border-collapse:collapse;white-space:nowrap;width:100%;font-size:14px}
td,th{text-align:right;padding:8px;border-bottom:1px solid #e5edf4}th{background:#edf5fa}
tr:hover{background:#f4fbff}td:first-child,th:first-child{text-align:left}
meter{display:block;width:100%}article{margin-bottom:0} @media(max-width:600px){body{padding:12px}header{padding:14px}h1{font-size:23px}}
</style><header><small>QUANT LAB　/　离线研究　·　QL-001</small><h1>策略体检与成交核对</h1>"""
    html += f"快照 {stamp}　·　{len(h)} 组历史回测　·　{h.n.sum():,} 笔完整交易</header>"
    html += "<h2>当前 4H 配置的历史表现</h2><main>"
    for x in current.itertuples():
        html += f"""<article>{x.coin}　{NAMES[x.strategy]}<strong>{x.net:+.2f} U</strong>
        {x.n} 笔　·　最大回撤 {x.dd:.2f}%<meter min="0" max="100" value="{x.win}"></meter>
        胜率 {x.win:.1f}%　·　去前 5% 后 {x.no_top5:+.2f} U</article>"""
    html += """</main><p>上方为公开行情历史模拟，单仓初始 500 U。窗口已用于研究，不能当作未来收益预测。
    下表可横向滚动，逐策略展开年份和市场状态。</p>"""
    bars = read("bars")
    html += f"""<h2>执行一致性</h2><section>已核对 {len(bars)} 个收盘时点，按运行行情源核对的最大收盘价差 {bars.get("source_gap",bars.demo_gap).max():.4f}。
    动作方向一致 {bars.same_side.sum()} 个，含空仓等待。以下仅列有成交或模型订单的时点，D5 为内部模拟账本。"""
    execution = read("execution")
    html += table(execution.rename(columns={"bucket":"UTC","source":"行情","delta_model":"模型数量",
        "delta_actual":"实际数量","price_model":"模型价","price_actual":"实际价","fee_diff":"手续费差"}),
        "UTC coin 行情 模型数量 实际数量 模型价 实际价 手续费差",6)
    html += "</section><h2>历史策略与基准</h2><section>2021-06-01 至 2026-11-30。旧网格从 2026-02-01 起。"
    html += table(h.sort_values(["strategy","coin"]),"strategy coin initial n net dd win pf expectancy fees funding no_top5")
    html += "</section><h2>逐策略诊断</h2>"
    for _,x in h.sort_values(["strategy","coin"]).iterrows():
        def subset(frame):
            return frame[(frame.source=="history")&(frame.strategy==x.strategy)&(frame.coin==x.coin)]
        html += f"<details><summary>{x.coin}　{escape(NAMES[x.strategy])}　·　{x.n} 笔</summary>"
        html += table(subset(h),"gross net mfe mae capture giveback recovery_n recovery_pct gross_to_loss no_best_year stress")
        html += table(subset(y),"year n net win pf mfe mae")
        html += table(subset(r),"trend volatility n net expectancy win pf")
        html += "</details>"
    html += """<small>路径指标取中位数，回吐为平均金额。恢复率仅看毛亏且净亏的完整样本在平仓后 24 小时内能否收回首次入场价。
    静态压力按原成交路径再扣一次手续费和一跳估算。分组仅指入场时状态。</small>"""
    html += "<h2>OKX 模拟账户 · 已平仓</h2><section>独立统计，剔除持仓不连续的仓。部分早期费用可能无法归属。"
    html += table(s[s.source=="OKX"],"strategy coin n gross fees funding net win pf mfe mae")
    html += "</section><p>账本隔离项见 excluded.csv，完整研究口径见项目文档。仅供研究。</p></html>"
    (OUT/"index.html").write_text(html,encoding="utf8")


if __name__=="__main__":
    build()
