"""Generate a stand-alone Chinese comparison report from phase 5 CSVs."""
from html import escape
import pandas as pd

from scripts.phase5 import COINS, OUT, PRESETS

LABEL = {"risk_1.5": "单笔风险 2% → 1.5%", "lev_1.5": "网格杠杆上限 2.5 → 1.5 倍",
         "regime_exit": "启用日线趋势反转退出", "runner": "首档后仅追踪",
         "trail_1.5": "追踪 1.5 ATR", "trail_3": "追踪 3 ATR",
         "pause_0.25": "ER 暂停阈值 0.25", "min_1.3": "最小格距 1.3%",
         "stop_1": "止损外延 1 格", "timeout_18": "18 根后退出",
         "stop_7": "止损 7%", "margin_30": "保证金占比 30%", "base": "原版"}


def plot(curves):
    low, high = curves.equity.min(), curves.equity.max()
    def y(v):
        return 106 - 98 * (v - low) / max(high - low, .01)
    svg = '<svg viewBox="0 0 360 122" role="img" aria-label="每日权益，单位 USDT">'
    for value in sorted({round(low), 400, round(high)}):
        svg += f'<text x="0" y="{y(value)+4:.1f}">{value}</text><path d="M32 {y(value):.1f}h324"/>'
    for name, group in curves.groupby("variant"):
        points = " ".join(f"{32+324*i/(len(group)-1):.1f},{y(v):.1f}" for i,v in enumerate(group.equity))
        color = "#8595ac" if name == "base" else "#007a70"
        svg += f'<polyline fill="none" stroke="{color}" stroke-width="1.8" points="{points}"/>'
    return svg + "</svg>"


def main():
    results = pd.concat([pd.read_csv(OUT / name) for name in ("validation.csv", "external.csv")])
    curves = pd.concat([pd.read_csv(OUT / "curves.csv"), pd.read_csv(OUT / "external_curves.csv").assign(stage="external")])
    rank = pd.read_csv(OUT / "ranking.csv")
    html = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Quant Lab · 四套预设验证</title><style>
body{background:#f2f5f8;color:#182d43;max-width:1210px;margin:auto;padding:3vw;font:15px/1.7 system-ui,sans-serif}
section{background:white;border:1px solid #dce3e9;border-radius:14px;padding:1.5em;margin:20px 0;break-inside:avoid}
h1,h2,h3{margin:0}h1{font-size:clamp(24px,4vw,43px)}h2{font-size:20px}h3{font-size:14px}
b,summary{color:#007a70}summary{cursor:pointer}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:22px;margin:18px 0}
svg{width:100%;margin-top:6px}path{stroke:#d9e1e9;stroke-dasharray:3 3}text{font-size:11px;fill:#627489}
table{border-collapse:collapse;width:100%;font:13px/2 system-ui;font-variant-numeric:tabular-nums}
td,th{text-align:right;border-bottom:1px solid #e1e7ec}td:first-child,th:first-child{text-align:left}
small{color:#516477}section .grid tr:last-child td{color:#007a70}details{overflow:auto}details table{min-width:510px}
</style><body><b>QUANT LAB　/　研究 05</b><h1>四套预设的跨期表现</h1>
<p>灰线为原版，<b>绿线为训练期选出的候选</b>。每段从 400 USDT 空仓起步。曲线按日采样，回撤按底层行情收盘价计算。各图纵轴独立。</p>
<p>2026 年留出段仅用于本轮筛选后的验证。2025 年数据在锁定候选后补入。2024 年用于较早行情复查。没有将任何参数写入运行账户。</p>"""
    html += "<p><strong>复核结论</strong>　当前四个候选均未在所有可用验证区间实现正收益。ETH 的日线反转退出在 2025 和 2026 年验证段改善收益，但 2024 年回撤扩大。其余三个候选主要降低仓位规模，须同时比较收益和回撤。</p>"
    for key, coin in COINS.items():
        sel = results[results.strategy == key]
        candidate = sel[sel.variant != "base"].variant.iloc[0]
        html += f'<section><h2>{coin} · {escape(PRESETS[key]["name"])}</h2><b>{LABEL[candidate]}</b><div class="grid">'
        for stage, title in [("holdout","2026 年 9 月 1 日至 11 月 30 日零时"), ("external","2025 年 2–12 月"), ("history","2024 年 2–12 月")]:
            rows = sel[sel.stage == stage]
            if rows.empty:
                continue
            series = curves[(curves.strategy == key) & (curves.stage == stage)]
            assert len(rows) == 2 and series.variant.nunique() == 2
            html += f'<div><h3>{title}</h3>' + plot(series)
            html += "<table><tr><th>方案</th><th>收益</th><th>最大回撤</th><th>平仓笔数</th><th>费用 U</th></tr>"
            for r in rows.itertuples():
                assert abs(series[series.variant == r.variant].equity.iloc[-1] - r.end_usdt) < .006
                label = "原版" if r.variant == "base" else "候选"
                html += f"<tr><td>{label}</td><td>{r.ret_pct:+.2f}%</td><td>{r.bar_dd_pct:.2f}%</td><td>{r.trades}</td><td>{r.fees:.2f}</td></tr>"
            html += "</table></div>"
        html += "</div><details><summary>查看 5 组训练结果</summary><table><tr><th>方案</th><th>收益中位数</th><th>最差回撤</th><th>盈利段数</th><th>评分</th></tr>"
        for r in rank[rank.strategy == key].itertuples():
            html += f"<tr><td>{LABEL[r.variant]}</td><td>{r.median_ret:.2f}%</td><td>{r.worst_dd:.2f}%</td><td>{r.positive}/3</td><td>{r.score:.2f}</td></tr>"
        html += "</table></details></section>"
    html += """<h2>实验口径</h2><p>UTC 时间，起点只作预热。训练分界为 2026 年 2 月、4 月、6 月、9 月首日。每段至少 2 笔且合计至少 15 笔。评分为三段收益中位数减最差回撤绝对值的一半，分数高的变体进入验证。各段长度不同，收益未年化。未将原版纳入候选排名。</p>
<p>账户杠杆 5 倍，单仓日亏熔断关闭。OKX 行情，Maker 0.02%，Taker 0.05%，沿用引擎滑点模型。费用栏为手续费，净值另计资金费。2024、2025 及 2026 年 8 月 30 日 08:00 前采用 Binance 资金费率代理。2024 年未提供 SOL 15 分钟数据。K 线无法还原真实盘中成交队列、强平及所有价格路径。历史收益不能预测未来表现。</p></body></html>"""
    (OUT / "report.html").write_text(html, encoding="utf8")


if __name__ == "__main__":
    main()
