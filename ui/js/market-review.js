(() => {
  const panel = $("marketReview"), symbol = $("marketSymbol"), run = $("marketRun");
  const result = $("marketResult"), status = $("marketStatus");
  const fmt = v => Number(v).toLocaleString("zh-CN",{maximumFractionDigits:5});
  const date = s => new Date(s).toLocaleString("zh-CN",{hour12:false});
  function el(parent,tag,text,cls="") {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function render(data) {
    const a = data.answer, pos = data.d5;
    const content = document.createDocumentFragment();
    el(content,"p",data.symbol+" · "+a.provider+" / "+a.model+" · "+date(data.created),"muted");
    el(content,"strong",a.overview);
    const frames = el(content,"div","","frames");
    for (const [k,title] of [["15m","15 分钟"],["1H","1 小时"],["4H","4 小时"],["1Dutc","日线"]]) {
      const f = data.frames[k], box = el(frames,"section","");
      el(box,"strong",title+" · "+f.trend);
      el(box,"div",fmt(f.close)+"  "+(f.change_pct>0?"+":"")+fmt(f.change_pct)+"%",
         f.change_pct>0?"positive":f.change_pct<0?"negative":"");
      el(box,"div","ATR "+fmt(f.atr_pct)+"%","muted");
      el(box,"div","MA20  "+fmt(f.ma20));
      el(box,"div","MA50  "+fmt(f.ma50));
      if(f.structure) {
        el(box,"div",f.structure+" · 量比 "+(f.volume_ratio==null?"—":fmt(f.volume_ratio)+"×"));
        el(box,"div","支撑 "+fmt(f.support)+" · 阻力 "+fmt(f.resistance));
        if(f.sweep_low||f.sweep_high) el(box,"div",f.sweep_low&&f.sweep_high?"双向扫高低":f.sweep_low?"跌破前低后收回":"突破前高后回落");
        if(k==="1H"&&f.vwap24) el(box,"div","24 小时量加权典型价 "+fmt(f.vwap24));
      }
      el(box,"small",date(f.asof)+" 收盘","muted");
    }
    const oi=data.frames["15m"].oi;
    el(content,"p",oi?"合约持仓量变化 · 15 分钟 "+fmt(oi.pct15m)+"% · 1 小时 "+fmt(oi.pct1h)+"% · 4 小时 "+fmt(oi.pct4h)+"% · "+date(oi.asof):"持仓量数据暂不可用","muted");
    const p = el(content,"p","");
    el(p,"b","D5 · "+pos.state);
    if (pos.stop!=null) {
      el(p,"span","止损 "+fmt(pos.stop)+" · 余量 "+fmt(pos.stop_distance_pct)+"%",
        pos.stop_distance_pct<=0?"negative":"");
    }
    if (pos.asof) el(p,"span"," · 账本 "+date(pos.asof),"muted");
    for (const [field,label] of [["alignment","周期对照"],["position","持仓诊断"],["risk","风险提示"],["watch","观察条件"]]) {
      const line = el(content,"p","");
      el(line,"b",label);
      el(line,"span",a[field]);
    }
    el(content,"small","涨跌按各周期相邻收盘计算。趋势按收盘价、MA20 和 MA50 排列判断。止损余量参考 15 分钟收盘，D5 仅在日线收盘检查。","muted");
    result.replaceChildren(content);
  }
  symbol.addEventListener("change",()=>{result.replaceChildren(); status.textContent="";});
  $("marketForm").addEventListener("submit",async e=>{
    e.preventDefault();
    if (run.disabled || panel.hidden || state.currentUser?.role!=="admin") return;
    const user = state.currentUser, coin = symbol.value;
    run.disabled = symbol.disabled = true;
    run.textContent = "分析中…";
    result.replaceChildren();
    status.textContent = "正在对齐行情并请求模型，请稍候…";
    try {
      const data = await apiFetch("/api/admin/market-review",{method:"POST",body:JSON.stringify({coin})});
      if (state.currentUser!==user || symbol.value!==coin || data.symbol!==coin) return;
      render(data);
      status.textContent = "";
    } catch (err) {
      if (state.currentUser===user) status.textContent = err.message;
    } finally {
      run.disabled = symbol.disabled = false;
      run.textContent = "一键 AI 分析";
    }
  });
})();
