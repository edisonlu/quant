"""Generate offline charts and anonymized diagnostics for the second screen."""
import json
import pandas as pd

from scripts.phase5b import OUT, ETH, GRID, COINS
from scripts.phase5_report import plot


def main():
    df = pd.read_csv(OUT/"comparison.csv")
    curves = pd.read_csv(OUT/"curves.csv")
    locked = json.loads((OUT/"locked.json").read_text(encoding="utf8"))
    labels = {ETH:"ETH · 日线回调", GRID:"SOL · 动态网格", "nm_1h_4h_be":"BTC · 神经动量",
              "fa_1h_4h_be":"SOL · 鳄鱼碎形"}
    descriptions = {"time24_cool":"保证金占比 50% 降到 20%，持仓上限 24 根 4H 线，冷却从 1 根延长到 6 根。",
                    "trend0.5":"增加 14 根小时线的效率比过滤，ER 达到 0.50 才允许入场。仓位参数保持不变。",
                    "er0.12_32":"暂停补网的 ER 阈值从 0.30 降至 0.12，冷却从 4 根延长到 32 根 15 分钟线。"}
    html = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Quant Lab · 策略复核 05B</title><style>
body{margin:auto;padding:3vw;background:#f1f4f6;color:#192e43;max-width:1360px;font:15px/1.65 system-ui,sans-serif}
section{margin:20px 0;border:1px solid #dae2e8;border-radius:14px;background:white;padding:20px;break-inside:avoid}
h1,h2,h3{margin:0}h1{font-size:clamp(23px,3.5vw,38px)}h2{font-size:21px}h3{font-size:15px}
b,summary,.selected{color:#007a70}summary{cursor:pointer}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,293px),1fr));gap:20px;margin-top:18px}
svg{width:100%}path{stroke:#d9e1e9;stroke-dasharray:3 3}text{font-size:11px;fill:#627489}
table{border-collapse:collapse;width:100%;font:13px/2 system-ui;font-variant-numeric:tabular-nums}
td,th{text-align:right;border-bottom:1px solid #e1e7ec}td:first-child,th:first-child{text-align:left}
small{color:#516477}.scroll{overflow:auto}a{color:#14669e}article:first-child h3{color:#895117}details{margin-top:15px}
</style><body><b>QUANT LAB　/　研究 05B</b>
<h1>回撤降低后，收益能否经得住跨年验证？</h1>
<p>四套候选在 2023 年均亏损。ETH 回撤降幅最大，但只减仓的对照组亏损更小。SOL 碎形过滤改善了近两段结果，在 2023 年未能扭亏。</p>
<p>灰线为原版，<b>绿线为候选</b>。独立账户起始 400 U。图表为每日权益，各图纵轴独立。最大回撤用小时或 15 分钟收盘价计算。每段从 2 月 1 日开始，2023–2025 年取至年底，2026 年取至 11 月 30 日零时 UTC。</p>"""
    diag = []
    for key in [ETH, "fa_1h_4h_be", "nm_1h_4h_be", GRID]:
        chosen = locked[key]["name"]
        html += f'<section><h2>{labels[key]}</h2>{descriptions[chosen]}<div class="grid">'
        for year in range(2023,2027):
            rows = df[(df.strategy == key) & (df.period == year)].set_index("variant")
            lines = curves[(curves.strategy == key) & (curves.year == year) & curves.variant.isin(["base",chosen])]
            heading = "留出复核" if year == 2023 or (year == 2024 and key == GRID) else "探索"
            html += f"<article><h3>{year} · {heading}</h3>" + plot(lines)
            html += "<table><tr><th>方案</th><th>收益 %</th><th>回撤 %</th><th>笔数</th><th>加费后 %</th></tr>"
            for v,label in [("base","原版"), (chosen,"候选"), ("1x","只减仓"),("regime","反转退")]:
                if v not in rows.index:
                    continue
                r = rows.loc[v]
                if v in ("base",chosen):
                    assert abs(lines[lines.variant==v].equity.iloc[-1]-r.end_usdt)<.006
                css = "selected" if v==chosen else ""
                html += f'<tr class="{css}"><td>{label}</td><td>{r.ret_pct:+.2f}</td><td>{r.bar_dd_pct:.2f}</td><td>{r.trades}</td><td>{r.extra_2bp_ret:+.2f}</td></tr>'
            html += "</table></article>"
            if key == ETH:
                trades = pd.read_csv(OUT/f"trades_{year}_base.csv")
                for win in (True,False):
                    g = trades[(trades.price_return_pct > 0)==win]
                    diag.append(dict(年份=year,方向="盈利" if win else "亏损",笔数=len(g),
                                     平均价差百分比=round(g.price_return_pct.mean(),2),
                                     持有小时中位数=g.hours.median(),最差价差百分比=round(g.price_return_pct.min(),2)))
        html += "</div>"
        if key == ETH:
            diag_df = pd.DataFrame(diag)
            diag_df.to_csv(OUT/"eth_diagnostics.csv",index=False,encoding="utf-8-sig")
            html += """<p>只减仓时保证金占比改为 20%，其余沿用原版。反转退出组沿用原仓位，仅在日线趋势反转时增加平仓条件。2024 年候选相对原版少亏 43.33 个百分点，其中单独降仓已经少亏 39.47 个百分点。</p>
<details open><summary>ETH 原版逐笔归因</summary><small>按多空方向计算成交价差，未加杠杆、未扣费用，只统计已平仓交易。持仓时长是事后统计，无法单独证明限时退出有效。</small><div class="scroll">"""
            html += diag_df.to_html(index=False,border=0)+"</div></details>"
        html += "</section>"
    html += """<h2>如何阅读</h2><p>探索期共 144 次回测。每套策略按收益中位数、最差收益和最差回撤的带符号数值之和除以 2 排序，每段至少 10 笔。锁定参数后使用 2023 年复核，网格另补 2024 年。留出年份早于训练年份，属于历史压力测试。</p>
<p>手续费按 Maker 0.02%、Taker 0.05% 计算。加费后收益在既有成交路径上按每笔名义金额追加 0.02% 成本，不重新定仓。2026 年 8 月 30 日 08:00 之前的资金费采用 Binance 代理，其后采用 OKX。历史回测不包含完整订单队列、盘中强平及网络延迟。</p>
<a href="comparison.csv">完整对照数据</a>　<a href="ranking.csv">探索排名</a>　<a href="locked.json">锁定参数</a>　<a href="eth_diagnostics.csv">ETH 逐笔统计</a></body></html>"""
    (OUT/"report.html").write_text(html,encoding="utf8")


if __name__ == "__main__":
    main()
