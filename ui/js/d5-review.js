(() => {
  const button = document.getElementById("refreshD5");
  const report = document.getElementById("d5Report");
  const num = x => Number(x).toLocaleString("zh-CN", {maximumFractionDigits: 4});
  const date = t => new Date(t).toLocaleString("zh-CN", {hour12:false});
  function tag(parent, name, value, cls = "") {
    const el = document.createElement(name);
    el.className = cls;
    el.textContent = value;
    parent.append(el);
    return el;
  }
  const verdict = a => !a ? "未评估" : a.decision === "ACCEPT" ? "接受" : "跳过";
  function render(d) {
    report.replaceChildren();
    if (d.pending) {
      report.textContent = "尚无 D5 模拟复盘快照";
      return;
    }
    const stale = Date.now()-Date.parse(d.asof)>75*60000 || Date.now()-Date.parse(d.checked)>10*60000;
    const mode = {disabled:"模型未启用",off:"审核已关闭",missing_key:"缺少密钥",
      configuration:"服务配置不完整",ready:"已配置，待审核时调用"};
    const service = [d.provider,d.model,mode[d.mode] || (d.enabled?"模型已配置":"模型未启用")].filter(Boolean).join(" · ");
    tag(report,"p",(stale ? "快照过期 · " : "")+"账本 "+date(d.asof)+" · "+
        service+" · 仅观察新开仓，不影响账户",stale?"warning":"muted");
    const grid = tag(report,"div","","columns");
    for (const c of Object.values(d.coins)) {
      const box = tag(grid,"section","");
      tag(box,"strong",c.symbol+"  "+(c.qty ? (c.qty>0?"多 ":"空 ")+num(Math.abs(c.qty)):"空仓"));
      tag(box,"div","日收盘 "+num(c.close)+" · ATR "+num(c.atr_pct)+"%","muted");
      const daily = c.returns_pct[1];
      const label = c.vote > 0 ? "偏多" : c.vote < 0 ? "偏空" : "中性";
      tag(box,"div","日线"+label+" · 单日 "+num(daily)+"%"+
          (daily*c.vote<0 ? "，与动量方向相反" : ""));
      const votes = tag(box,"div","","votes");
      for (const n of [10,20,60,120]) {
        const cell = tag(votes,"span",n+"日");
        tag(cell,"b",num(c.returns_pct[n])+"%");
      }
      tag(box,"div","模拟权益 "+num(c.equity)+" U · 止损 "+(c.stop==null?"—":num(c.stop)));
      tag(box,"div","累计手续费 "+num(c.fees)+" · 资金费损益 "+num(c.funding),"muted");
      tag(box,"p",c.entry ? "入场审核 · 规则 "+verdict(c.rule)+" / AI "+verdict(c.ai) :
          c.qty ? "已有仓位 · 未补评" : "等待下一次开仓");
      if (c.failed) tag(box,"div","模型请求失败，未计入对照","warning");
      if (c.ai) tag(box,"div",c.ai.model+" · "+c.ai.reason+" · 风险 "+c.ai.risk);
      for (const f of c.fills.slice().reverse()) {
        tag(box,"div",date(f.time)+" "+(f.delta>0?"买":"卖")+num(Math.abs(f.delta))+" @ "+num(f.price),"muted");
      }
    }
    const t = d.totals;
    tag(report,"p","已平仓对照 · A 原始 D5 "+t.n+" 笔"+(t.n?"，净损益 "+num(t.pnl)+" U":"，等待新仓完成"));
    const models = Object.entries(t.models || {}).map(([k,v]) => ["C "+k,v]);
    for (const [label,v] of [["B 四周期一致",t.rule],...(models.length ? models : [["C AI 审核",t.ai]])]) {
      tag(report,"div",label+" · "+(v.n ? "接受 "+v.accepted+"/"+v.n+" 笔，净损益 "+num(v.pnl)+
        " U，较同期 A "+num(v.pnl-v.baseline)+" U" : "暂无可比样本"));
    }
    tag(report,"p","按原仓位逐笔对照，跳过记零，未评估不计入该组。含交易费和资金费，未扣模型调用费。","muted");
    for (const r of d.recent.slice().reverse()) {
      tag(report,"div",date(r.closed)+" · "+r.packet.symbol+" · A "+num(r.pnl)+" U · B "+verdict(r.rule)+" · C "+verdict(r.ai));
    }
  }
  let busy = false;
  async function refresh() {
    if (state.activeView !== "ai" || document.hidden || busy) return;
    busy = button.disabled = true;
    try { render(await apiFetch("/api/desk/d5-review",{cache:"no-store"})); }
    catch { report.textContent = "读取失败，请稍后刷新快照"; }
    finally { busy = button.disabled = false; }
  }
  button.addEventListener("click",refresh);
  document.addEventListener("visibilitychange",refresh);
  setInterval(refresh,60000);
})();
