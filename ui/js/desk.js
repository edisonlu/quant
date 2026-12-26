// Demo process status & logs
async function refreshDemoStatus() {
  const st = await apiFetch("/api/demo/status");
  const dot = $("nodeDot");
  const txt = $("nodeStateText");
  const btnStop = $("btnStopDemo");
  const btnCloseAll = $("btnCloseAllDemo");
  const btnPodsStop = $("btnPodsStop");
  const runningCount = Number(st.running_count || (st.running ? 1 : 0));
  if (runningCount > 0) {
    dot.classList.add("running");
    txt.textContent = `${runningCount} 币运行中`;
  } else {
    dot.classList.remove("running");
    txt.textContent = "未启动";
  }
  const hasOpenPos = Boolean(
    state.lastOverview && Array.isArray(state.lastOverview.pods)
    && state.lastOverview.pods.some((p) => Math.abs(Number(p.virtual_qty || 0)) > 1e-9)
  );
  if (btnCloseAll) btnCloseAll.disabled = (runningCount === 0 && !hasOpenPos);
  if (state.podsData && state.podsData.config) {
    state.podsData.proc_status = st;
    syncGlobalPodButtons();
  } else {
    if (btnStop) btnStop.disabled = runningCount === 0;
    if (btnPodsStop) btnPodsStop.disabled = runningCount === 0;
  }
  return st;
}

async function refreshLogs() {
  const term = $("logTerminal");
  if (!term) return;
  const sel = $("logPodSelect");
  const podId = sel ? sel.value : "";
  const url = podId ? `/api/demo/logs?pod_id=${encodeURIComponent(podId)}` : "/api/demo/logs";
  const res = await apiFetch(url);
  if (res.lines && res.lines.length > 0) {
    term.textContent = res.lines.join("\n");
    term.scrollTop = term.scrollHeight;
  } else {
    term.textContent = podId ? `暂无 ${podId} 的日志记录。` : "暂无日志记录。";
  }
}

const _diagPanel = $("settingsDiagPanel");
if (_diagPanel) {
  _diagPanel.addEventListener("toggle", () => {
    if (_diagPanel.open) refreshLogs().catch(() => {});
  });
}

const _logPodSel = $("logPodSelect");
if (_logPodSel) {
  _logPodSel.addEventListener("change", () => refreshLogs().catch(() => {}));
}

const _gotoPodsBtn = $("btnGotoPods");
if (_gotoPodsBtn) {
  _gotoPodsBtn.addEventListener("click", () => {
    switchView("pods");
  });
}

$("credBadge").addEventListener("click", () => {
  switchView("settings");
});

function _formatRemain(remSec) {
  const h = Math.floor(remSec / 3600);
  const m = Math.floor((remSec % 3600) / 60);
  const s = remSec % 60;
  return h > 0
    ? `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function updateFourHourCountdown() {
  const el = $("deskCountdown");
  if (!el) return;
  const now = new Date();
  const utcSec = now.getUTCHours() * 3600 + now.getUTCMinutes() * 60 + now.getUTCSeconds();
  const periodMap = { "5M": 5 * 60, "15M": 15 * 60, "1H": 3600, "4H": 4 * 3600, "1D": 24 * 3600 };
  const tfs = (state.activeTimeframes && state.activeTimeframes.length) ? state.activeTimeframes : ["4H"];
  el.textContent = tfs.map((tf) => {
    const p = periodMap[tf] || 4 * 3600;
    const rem = p - (utcSec % p);
    return `${tf} ${_formatRemain(rem)}`;
  }).join(" · ");
}

let positionCheck = { busy: false, next: 0 };

function resetPositionCheck() {
  // A late response from a previous session must never reach the next tenant.
  positionCheck = { busy: false, next: 0 };
  $("deskPeek").close?.();
  $("peekContent").replaceChildren();
  $("deskMetrics").replaceChildren();
  if(typeof state!=="undefined"&&state.charts?.deskHero){
    const chart=state.charts.deskHero;
    if(chart._qlClick)chart.getZr().off("click",chart._qlClick);
    chart.clear();
  }
  $("accountFilters").replaceChildren();
  $("accountHoldings").replaceChildren();
  $("deskPositionsBody")?.replaceChildren();
  if($("deskFlat")) $("deskFlat").open=false;
  $("deskAiNet").textContent=$("deskKpiTodayPnl").textContent="—";
  $("positionCheckRows").replaceChildren();
  $("positionCheckDetails").close?.();
  $("checkTime").textContent=$("checkSummary").textContent="";
  $("positionCheckStatus").textContent = "尚未核对";
  $("positionCheckStatus").dataset.status = "";
  $("btnPositionCheck").disabled = false;

}

function deskSource(row){
  if(row.local.length!==1 || !Number(row.local[0].qty) || row.okx.length!==1) return "unknown";
  return row.local[0].source==="ai"?"ai":"regular";
}

function deskNet(id,v){
  const node=$(id);
  node.className="kpi-val tabular "+(v==null?"":clsSigned(v));
  node.textContent=v==null?"—":fmtNum(v,2,true)+" U";
}

function deskTotals(){
  const ov=positionCheck.summary, snap=positionCheck.data;
  if(!ov) return;
  const owner=positionCheck.owner, ai=snap?.ai_summary;
  $("deskAiMetric").hidden=!owner;
  deskNet("deskAiNet",owner?ai?.cumulative:null);
  deskNet("deskKpiTodayPnl",ov.regular_today==null || (owner && ai?.today==null)
    ?null:ov.regular_today+(owner?ai.today:0));
}

function podControls(p,allowClose=true){
  const id=escHtml(p.pod_id), count=p.fill_count??p.trades??0;
  return `<div class="hold-actions">
    <span class="${p.running?"pos":"muted"}">${p.running?"运行中":"已停止"} · 权益 ${fmtNum(p.equity_usdt)} U · ${fmtNum(p.return_pct,2,true)}%</span>
    <button class="btn btn-sm" data-pod-drill="${id}">${count} 笔 · 胜率 ${p.win_rate_pct==null?"—":fmtNum(p.win_rate_pct,0)+"%"} ›</button>
    <button class="btn btn-sm pod-ctl-btn" data-pod-id="${id}" data-pod-action="${p.running?"stop":"start"}" ${!p.enabled&&!p.running?"disabled":""}>${p.running?"停止":"启动"}</button>
    ${allowClose&&p.side!=="FLAT"?`<button class="btn btn-sm btn-danger pod-ctl-btn" data-pod-action="close" data-pod-id="${id}" data-pod-name="${escHtml(p.name)}" data-pod-side="${p.side==="LONG"?"多":"空"}" data-pod-qty="${Number(p.virtual_qty)}">平仓</button>`:""}
  </div>`;
}

function flatStrategies(){
  const rows=positionCheck.data?.rows||[];
  const list=(positionCheck.pods||[]).filter(p=>(p.enabled||p.running||Number(p.virtual_qty))&&
    !rows.some(r=>r.positions?.length&&deskSource(r)==="regular"&&r.local[0].pod_id===p.pod_id&&r.instrument===p.coin+"-USDT-SWAP"));
  $("deskKpiPos").textContent=" · "+list.length+" 项";
  $("deskPositionsBody").innerHTML=list.map(p=>{
    const ai=rows.some(r=>r.instrument===p.coin+"-USDT-SWAP"&&r.positions?.length&&deskSource(r)==="ai");
    const note=p.latest_eval?.detail||p.latest_eval?.summary||p.trigger_plan?.nearest_label||"等待收线";
    return `<div class="flat-strategy"><div><b>${escHtml(formatCoinProfileTitle(p))}</b> · ${p.side!=="FLAT"?"持仓待核实":ai?"AI 已持仓 · 暂不入场":"空仓"}
      ${typeof stratHelpBtnHtml==="function"?stratHelpBtnHtml(p.strategy_id,p.pod_id):""}
      <small>${escHtml(note)} · 最新价 ${fmtNum(p.mark_price,_fillPriceDigits(p.coin))} · 24h ${fmtNum(p.change_24h_pct,2,true)}%</small></div>
      ${podControls(p,false)}</div>`;
  }).join("")||"暂无空仓策略";
}

function positionRail(entry,mark,stop,targets,sign){
  if(!(entry>0&&mark>0&&stop>0)) return "";
  const values=[stop,entry,mark,...targets.filter(t=>!t.hit&&t.price>0).map(t=>t.price)].map(x=>sign*x);
  const lo=Math.min(...values), span=Math.max(...values)-lo;
  if(!span) return "";
  const at=i=>2+96*(values[i]-lo)/span;
  const dot=(i,title,color)=>`<i title="${title} ${Math.abs(values[i])}" style="left:${at(i)}%;background:${color}"></i>`;
  return `<div class="hold-track" aria-label="沿盈利方向排列止损、均价、标记和未完成目标">
    <b style="left:${Math.min(at(0),at(1))}%;width:${Math.abs(at(0)-at(1))}%;background:${values[0]<values[1]?"var(--loss)":"var(--profit)"}"></b>
    <b style="left:${Math.min(at(1),at(2))}%;width:${Math.abs(at(2)-at(1))}%;background:${values[2]>=values[1]?"var(--profit)":"var(--loss)"}"></b>
    ${dot(0,"止损","var(--loss)")}${dot(1,"均价","var(--ink-muted)")}
    ${values.slice(3).map((_,i)=>dot(i+3,"止盈","var(--profit)")).join("")}
    ${dot(2,"标记","var(--accent)")}</div>`;
}

function guardStatus(ai,pod,entry,mark,sign){
  const g=ai?.guard;
  const risk=ai?Math.abs(entry-ai.initial_stop):Number(pod?.initial_distance);
  const ratio=risk>0&&mark>0?fmtNum(sign*(mark-entry)/risk,2,true)+"R · ":"";
  if(!ai) return pod?ratio+(pod.running?"运行中 · ":"已停止 · ")+formatCoinProfileTitle(pod):"来源待核对";
  let msg=ai.stage===2?"趋势跟踪":ai.stage===1?"已部分止盈":"等待第一档";
  if(g){
    const flags=g.flags||[];
    msg=g.request?"等待退出确认":g.protected?(Number(g.reduced)?"已减仓 · ":"")+"成本保护":
      !g.armed?"等待 1R 激活":flags.length?"预警 "+flags.length+"/3 · "+flags.join("、"):"盈利保护观察中";
    if(g.missing) msg+=" · 数据不全";
    if(g.armed&&(!g.cut||Date.now()/1000-g.cut>650)) msg+=" · 等待新数据";
  }
  return (ai.version||"AI")+" · "+ratio+msg;
}

function deskCoin(c){
 const [bg,shape]=({BTC:['#fa941e','<text transform="rotate(13 16 16)" x="16" y="23" font-family="Arial" font-size="21" font-weight="bold" text-anchor="middle" fill="white">₿</text>'],ETH:['#657ded','<path fill="white" d="M16 3L8 16 16 20 24 16ZM8 17.6L16 29 24 17.6 16 22Z"/><path fill="#c3d0ff" d="M16 3V20L24 16ZM16 22V29L24 17.6Z"/>'],SUI:['#4ba9f2','<path fill="none" stroke="white" stroke-width="2" d="M16 5Q2 22 15 25Q31 25 16 5ZM12 11Q11 15 17 18T20 24"/>'],SOL:['#17192c','<path fill="#54e9bb" d="M9 8H26L22 12H5ZM5 20H26L22 24H5Z"/><path fill="#aa82ff" d="M5 14H22L26 18H9Z"/>'],XAU:['#dfa42b','<path d="M6 22L10 11H21L26 22Z" fill="white"/>'],AVAX:['#e74550','<path d="M16 5L5 24H14L20 13ZM21 16L17 24H26Z" fill="white"/>'],LINK:['#315bea','<path d="M16 6L25 11V21L16 26L7 21V11Z" fill="none" stroke="white" stroke-width="3"/>']})[c]||["#637baf",'<text x="16" y="22" text-anchor="middle" fill="white">'+escHtml(c.slice(0,1))+'</text>'];
 return '<svg viewBox="0 0 32 32"><circle cx="16" cy="16" r="16" fill="'+bg+'"/>'+shape+'</svg>'
}

function accountHoldings(data){
  const root=$("accountHoldings"), filters=$("accountFilters");
  const rows=(data.rows||[]).filter(r=>r.positions?.length).sort((a,b)=>Number(!!b.issues.length)-Number(!!a.issues.length));
  const labels={all:"全部持仓",regular:"普通策略",ai:"AI 交易员",unknown:"待核实"};
  const keys=Object.keys(labels).filter(k=>k==="all"||k==="regular"||k==="ai"&&data.owner||rows.some(r=>deskSource(r)===k));
  if(!keys.includes(positionCheck.scope)) positionCheck.scope="all";
  const scope=positionCheck.scope;
  const select=k=>rows.filter(r=>k==="all"||deskSource(r)===k);
  filters.innerHTML=rows.length?keys.map(k=>`<button type="button" class="btn btn-sm" aria-pressed="${k===scope}" data-source="${k}">${labels[k]} · ${select(k).reduce((n,r)=>n+r.positions.length,0)}</button>`).join(""):"";
  const positions=select(scope).flatMap(r=>r.positions);
  const longs=positions.filter(p=>p.posSide!=="short"&&Number(p.pos)>0).length;
  if(positions.length){
    const net=positions.every(p=>p.upl!=null&&p.upl!=="")?fmtNum(positions.reduce((a,p)=>a+Number(p.upl),0),2,true)+" U":"—";
    filters.innerHTML+=`<span class="muted">浮盈亏 ${net} · 多 ${longs} / 空 ${positions.length-longs}</span>`;
  }
  if(positionCheck.pods) flatStrategies();
  const price=x=>x==null||x===""||!Number.isFinite(Number(x))?"—":Number(x).toLocaleString("zh-CN",{maximumFractionDigits:Number(x)>=100?2:8});
  const cell=(title,val,cls="",hint="")=>`<div><small>${title}</small><b class="${cls}">${escHtml(String(val))}</b><small>${escHtml(hint)}</small></div>`;
  positionCheck.cards=new Map();
  const items=select(scope).flatMap(r=>r.positions.map((p,i)=>{
    const source=deskSource(r), ai=source==="ai"?r.ai:null, coin=r.instrument.split("-")[0];
    const pod=source==="regular"?positionCheck.pods?.find(x=>x.pod_id===r.local[0].pod_id&&x.coin===coin):null;
    const side=p.posSide==="short"||Number(p.pos)<0?"空":"多";
    const stage=ai?(ai.stage===2?"趋势跟踪":ai.stage===1?"已部分止盈":"等待第一档"):"";
    const key=[r.instrument,i,side,p.avgPx,ai?.opened||pod?.pod_id||source].join("-");
    const mode=({isolated:"逐仓",cross:"全仓"})[p.mgnMode]||"未知";
    const mark=Number(p.markPx), entry=Number(p.avgPx);
    const move=entry>0&&mark>0?(mark/entry-1)*(side==="多"?100:-100):null;
    const targets=ai?[ai.t1,ai.t2].map((price,i)=>({price:ai.guard?.caps?.[i]===null?null:price,hit:ai.stage>i})):pod?.targets||[];
    const level=(name,x,done=false)=>{
      const hint=done?"✓ 已完成":mark>0&&x>0?fmtNum((x/mark-1)*100,2,true)+"%":"";
      return cell(name+(done?" ✓":""),x>0?price(x):"—",done?"pos":"",done?"已完成":hint);
    };
    const dynamic=({atr_trail:"ATR 跟踪",bb_mid:"布林中轨"})[pod?.exit_mode];
    const costs=ai?.costs;
    const sign=side==="多"?1:-1;
    const guard=ai?.guard;
    const controls=pod?podControls(pod,!r.issues.length):ai?`<div class="hold-actions">
      <a href="#/ai/trader">查看 AI 决策与成交 ›</a>
      ${guard&&!r.issues.length?`<button class="btn btn-sm btn-danger" data-manual="${escHtml(coin)}" data-opened="${Number(ai.opened)}" data-signal="${Number(ai.signal)}">平仓</button>`:""}</div>`:"";
    const detail=[ai?.opened?"持仓 "+Math.max(0,(Date.now()-ai.opened)/3600000).toFixed(1)+" 小时":"",
      ai?.budget?"初始风险 "+price(ai.budget)+" U":"",
      ai?.high&&ai?.low&&entry>0?"标记价最大浮盈 / 浮亏 "+fmtNum(sign*((sign===1?ai.high:ai.low)/entry-1)*100,2,true)+"% / "+fmtNum(sign*((sign===1?ai.low:ai.high)/entry-1)*100,2,true)+"%":"",
      pod?"本金 "+price(pod.initial_usdt)+" U · 24h "+fmtNum(pod.change_24h_pct,2,true)+"%":"",
      guard?.events?.length?"退出信号 "+guard.events.map(e=>new Date(e.at*1000).toLocaleTimeString()+" "+(e.flags?.join("、")||"手动")).join(" / "):"",
      guard?.armed?["资金","结构","大盘"].map(k=>k+(guard.flags?.includes(k)?"反向":guard.missing||!guard.cut?"待核实":"未触发")).join(" · "):"",
      "持仓 "+price(Math.abs(Number(p.pos)))+" 张",p.margin?"保证金 "+price(p.margin)+" U":"",
      costs?"手续费 "+price(costs.fees)+" U · 资金费 "+price(costs.funding)+" U"+(costs.window_partial?"（近期记录）":""):"",
      pod?.fees_total!=null?"策略累计手续费 "+price(pod.fees_total)+" U":"",
      ...targets.slice(2).map((t,i)=>"T"+(i+3)+" "+price(t.price)+(t.hit?" ✓":"")),
      ...(ai?[ai.version,stage,ai.status,ai.reason||"暂无开仓理由",ai.risk]:
      [pod?.name,pod?.latest_eval?.detail||pod?.latest_eval?.summary,source==="unknown"?"请检查持仓来源和对账明细":"普通策略控制见下方执行台"])];
    const stop=ai?.stop??pod?.sl_price;
    const dist=mark>0&&stop>0?Math.abs(stop/mark-1):Infinity;
    const pnl=p.upl==null||p.upl===""?"—":fmtNum(Number(p.upl),3,true);
    const info=escHtml(guardStatus(ai,pod,entry,mark,sign));
    const badge=ai?"AI "+(ai.version||""):labels[source];
    const alert=r.issues.length?"持仓待核实":guard?.request?"退出待确认":guard?.missing?"监控数据不全":guard?.flags?.length?info:dist<=.01?"距止损 "+fmtNum(dist*100,2)+"%":"";
    const top=`<div class="qh-top">${deskCoin(coin)}<strong>${escHtml(coin)}</strong><em class="${side==="多"?"pos":"neg"}">做${side} ${price(p.lever)}×</em><span class="${ai?"qh-ai":""}">${escHtml(badge)}</span></div>`;
    const value=`<div class="qh-pnl"><div><small>浮动盈亏</small><strong class="${clsSigned(Number(p.upl))}">${pnl} U</strong></div><div><small>方向涨跌</small><b class="${clsSigned(move)}">${move==null?"—":fmtNum(move,2,true)+"%"}</b></div></div>`;
    const quotes=`<div class="qh-quotes">${cell("开仓均价",price(p.avgPx))}${cell("标记价",price(p.markPx))}</div>`;
    const rail=positionRail(entry,mark,stop,targets,sign);
    const levels=`<div class="qh-levels">
      ${level(ai?.stage===2||pod?.exit_mode==="atr_trail"?"跟踪止损":"止损",stop)}
      ${dynamic?cell("退出方式",dynamic,"","动态调整")+cell("周期",pod.timeframe):level("止盈 T1",targets[0]?.price??pod?.tp1_price,targets[0]?.hit)+level("止盈 T2",targets[1]?.price,targets[1]?.hit)}</div>`;
    const summary=top+value+quotes+rail+levels+`<div class="qh-foot"><span>${escHtml(mode)} · ${info}</span><b>详情 ›</b></div>`+
      (alert?`<div class="qh-alert">${escHtml(alert)}</div>`:"");
    const more=`<div class="qh-full">${value+quotes+rail+levels}<p>${info}</p>
      ${[...r.issues,...detail].filter(Boolean).map(v=>"<div>"+escHtml(String(v))+"</div>").join("")}${controls}</div>`;
    positionCheck.cards.set(key,{title:coin+" · 做"+side+" · "+badge,more});
    return {dist,pnl:Number(p.upl),html:`<article tabindex="0" role="button" class="qh-item" data-contract="${escHtml(key)}">${summary}</article>`};
  }));
  const sort=$("holdSort").selectedIndex;
  if(sort===1) items.sort((a,b)=>b.pnl-a.pnl);
  if(sort===2) items.sort((a,b)=>a.dist-b.dist);
  root.innerHTML=items.map(v=>v.html).join("")||`<div class="muted">${data.status==="unknown"||data.status==="unconfigured"?"暂无已核实持仓数据":"当前无持仓"}</div>`;
  const dlg=$("deskPeek");
  if(dlg.open&&dlg.dataset.contract){
    const fresh=positionCheck.cards.get(dlg.dataset.contract);
    if(!fresh) dlg.close();
    else showPeek(fresh.title,fresh.more,dlg.dataset.contract);
  }
}

$("accountFilters").addEventListener("click",e=>{
  const b=e.target.closest("[data-source]");
  if(b && positionCheck.data){positionCheck.scope=b.dataset.source;accountHoldings(positionCheck.data);}
});
function openHolding(e){
  const key=e.target.closest("[data-contract]")?.dataset.contract;
  const card=positionCheck.cards?.get(key);
  if(card)showPeek(card.title,card.more,key);
}
$("accountHoldings").addEventListener("click",openHolding);
$("accountHoldings").addEventListener("keydown",e=>{if(e.key==="Enter")openHolding(e)});
$("holdMode").addEventListener("click",e=>{
  const mode=e.target.closest("[data-mode]")?.dataset.mode;
  if(!mode) return;
  try{localStorage.setItem("deskHoldingMode",mode)}catch{}
  holdingMode(mode);
});
function holdingMode(mode){
  $("accountHoldings").dataset.mode=mode;
  for(const b of $("holdMode").querySelectorAll("button")) b.classList.toggle("active",b.dataset.mode===mode);
}
if($("holdMode")?.querySelectorAll){
  let mode;
  try{mode=localStorage.getItem("deskHoldingMode")}catch{}
  holdingMode(mode==="list"?"list":"card");
}
$("holdSort").addEventListener("change",()=>{if(positionCheck.data)accountHoldings(positionCheck.data)});

function positionCheckText(item) {
  const mode = { cross: "全仓", isolated: "逐仓" }[item.mode] || "模式未知";
  const side = item.side === "short" ? "空" : item.side === "long" ? "多" :
    Number(item.qty) < 0 ? "空" : Number(item.qty) > 0 ? "多" : "平";
  return [item.pod_id, mode, side + String(item.qty).replace(/^-/, "") + " 张"].filter(Boolean).join(" · ");
}

function renderPositionCheck(data) {
  const status = $("positionCheckStatus");
  const rows = data.rows || [];
  const at = data.checked_at ? new Date(data.checked_at).toLocaleTimeString("zh-CN", { hour12: false }) : "";
  positionCheck.data=data;
  deskTotals();
  accountHoldings(data);
  if(typeof state!=="undefined" && state.lastOverview) renderDeskCurvePane(state.lastOverview);
  const held=rows.filter(r=>r.okx.length);
  const ai=held.filter(r=>deskSource(r)==="ai").length;
  const messages = {
    matched: held.length ? `持仓一致 · 共 ${held.length} 仓 · 普通策略 ${held.length-ai}${data.owner?" · AI "+ai:""} · ${at}` : `未发现持仓 · ${at}`,
    attention: `${data.issue_count} 个合约需复核 · ${at}`,
    unconfigured: "请先配置 OKX 模拟盘密钥",
    unknown: "未核实 · " + (data.message || "查询失败"),
  };
  const prevStatus = positionCheck.previous;
  const issues=rows.flatMap(r=>r.issues);
  const syncing=data.status==="attention" && issues.length>0 &&
    issues.every(v=>/^(AI 订单或平仓待确认|AI 成交与持仓待核对|.* 止盈订单待确认)$/.test(v));
  const label={matched:"对账一致",attention:syncing?"同步中":data.issue_count+" 项异常",
    unknown:"未核实",unconfigured:"未配置"};
  status.dataset.status = syncing?"sync":data.status;
  status.textContent = label[data.status]||"未核实";
  $("checkTime").textContent=at.slice(0,5);
  $("checkSummary").textContent=(messages[data.status]||"未核实")+
    (data.status==="attention"&&data.message?" · "+data.message:"");
  if (window.QLMotion && prevStatus && prevStatus !== data.status) QLMotion.pulseElement(status);
  positionCheck.previous = data.status;
  $("positionCheckRows").innerHTML = rows.map((row) => {
    const local = row.local.map(positionCheckText).join(" / ") || "空仓";
    const remote = row.okx.map(positionCheckText).join(" / ") || "空仓";
    return `<div class="position-check-row">
      <strong>${escHtml(row.instrument)}</strong>
      <span>本地　${escHtml(local)}</span><span>OKX　${escHtml(remote)}</span>
      <span class="${row.issues.length ? "issue" : "muted"}">${escHtml(row.issues.join(" · ") || "一致")}</span>
    </div>`;
  }).join("");
}

async function refreshPositionCheck(force = false) {
  const check = positionCheck;
  if (check.busy) {
    if (force) check.queued = true;
    return;
  }
  if (!force && Date.now() < check.next) return;
  check.busy = true;
  const button = $("btnPositionCheck");
  button.disabled = true;
  button.title = "核对中…";
  try {
    const result = await apiFetch("/api/desk/positions/check", { cache: "no-store" });
    if (check === positionCheck) renderPositionCheck(result);
  } catch (err) {
    if (check === positionCheck) renderPositionCheck({ status: "unknown", message: err.message });
  } finally {
    if (check === positionCheck) {
      check.next = Date.now() + 30000;
      check.busy = false;
      button.disabled = false;
      button.title = "立即核对";
      if (check.queued) {
        check.queued = false;
        refreshPositionCheck(true);
      }
    }
  }
}

$("openPositionCheck").addEventListener("click",()=> $("positionCheckDetails").showModal());
$("closePositionCheck").addEventListener("click",()=> $("positionCheckDetails").close());
$("positionCheckDetails").addEventListener("click",e=>{
  if(e.target===$("positionCheckDetails")) e.target.close();
});
$("btnPositionCheck").addEventListener("click", () => refreshPositionCheck(true));

function renderDeskScopeSelect(pods, ov) {
  const sel = $("deskScopeSelect");
  if (!sel) return;
  const sum = (ov && ov.summary) || {};
  const list = pods || [];
  const owner=state.currentUser?.is_legacy_owner && state.currentUser.role==="admin";
  if (state.deskSelectedPodId && !(owner && ["@regular","@ai"].includes(state.deskSelectedPodId)) && !list.some((p) => p.pod_id === state.deskSelectedPodId)) {
    state.deskSelectedPodId = "";
  }
  const opts = [
    ...(owner?['<option value="">全部交易</option>','<option value="@ai">AI 交易员</option>']:[]),
    `<option value="${owner?"@regular":""}">普通策略 (${sum.running_pods || 0}/${list.length})</option>`,
  ];
  list.forEach((p) => {
    const ret = Number(p.return_pct || 0);
    const shortStrat = typeof formatProfileShort === "function" ? formatProfileShort(p) : (p.name || p.pod_id);
    const sideStr = p.side === "LONG" ? "多" : (p.side === "SHORT" ? "空" : "空仓");
    opts.push(
      `<option value="${escHtml(p.pod_id)}">${escHtml(p.coin)} · ${escHtml(p.timeframe || "")} · ${escHtml(shortStrat)} (${sideStr} · ${fmtNum(ret, 2, true)}%)</option>`
    );
  });
  sel.innerHTML = opts.join("");
  sel.value = state.deskSelectedPodId || "";
}

function renderDeskHeroSection(ov) {
  if (!ov) return;
  const sum = ov.summary || {};

  positionCheck.summary=sum;
  positionCheck.pods=ov.pods||[];
  positionCheck.owner=state.currentUser?.is_legacy_owner && state.currentUser.role==="admin";
  deskTotals();
  deskNet("deskKpiPnl",sum.total_pnl_usdt);
  deskNet("deskKpiUnrealized",sum.account_upl);
  $("deskKpiPos").textContent=`${sum.active_positions||0} 持仓 / ${sum.running_pods||0} 运行`;
  $("deskRegularSummary").textContent=`策略权益 ${fmtNum(sum.total_equity_usdt)} U · 已分配 ${fmtNum(sum.total_initial_usdt)} / ${fmtNum(sum.total_budget_usdt)} U · 收益率 ${fmtNum(sum.total_return_pct,2,true)}% · 最大回撤 ${fmtNum(sum.max_drawdown_pct)}%`;
  if(positionCheck.data && !positionCheck.renderedPods){
    accountHoldings(positionCheck.data);
  }
  positionCheck.renderedPods=true;
  const okxEq = sum.okx_usdt_equity !== null && sum.okx_usdt_equity !== undefined
    ? sum.okx_usdt_equity
    : sum.okx_usdt_free;
  const okxEqEl = $("deskKpiOkxUsdt");
  if (okxEqEl) {
    okxEqEl.title=sum.balance_cached_log?"读取余额失败，显示最近日志快照":"";
    if (okxEq !== null && okxEq !== undefined) {
      if (window.QLMotion) {
        QLMotion.tweenNumber(okxEqEl, okxEq, (v) => `${fmtNum(v)} U`);
      } else {
        okxEqEl.textContent = `${fmtNum(okxEq)} U`;
      }
    } else {
      okxEqEl.textContent = "待连接同步";
    }
  }
  const okxSubEl = $("deskKpiOkxSub");
  if (okxSubEl) {
    if (sum.okx_usdt_free !== null && sum.okx_usdt_free !== undefined && sum.okx_usdt_frozen !== null && sum.okx_usdt_frozen !== undefined) {
      okxSubEl.textContent = (sum.balance_cached_log?"日志快照 · ":"")+`可用 ${fmtNum(sum.okx_usdt_free)} · 冻结 ${fmtNum(sum.okx_usdt_frozen)} U`;
      const ordFrozen = Number(sum.okx_usdt_ord_frozen || 0);
      const accUpl = Number(sum.okx_usdt_upl || 0);
      okxSubEl.title = `挂单冻结 ${fmtNum(ordFrozen)} U · 持仓浮盈 ${fmtNum(accUpl, 2, true)} U（各策略按分配本金下单）`;
    } else {
      okxSubEl.textContent = "按分配本金下单";
      okxSubEl.title = "";
    }
  }
}

function renderMarketRegimes(regimes) {
  const box = $("deskRegimeList");
  if (!box) return;
  const list = Array.isArray(regimes) ? regimes : [];
  if (!list.length) {
    box.innerHTML = `<div class="muted" style="font-size:12px;">暂无市场环境数据</div>`;
    return;
  }
  box.innerHTML = list.map((r,i) => {
    const tone = r.tone === "up" ? "pos" : (r.tone === "down" ? "neg" : (r.tone === "warn" ? "warn-txt" : "muted"));
    const badgeCls = `regime-badge tone-${escHtml(r.tone || "neutral")}`;
    const meta = [];
    if (r.er !== null && r.er !== undefined) meta.push(`ER ${Number(r.er).toFixed(2)}`);
    if (r.atr_pct !== null && r.atr_pct !== undefined) meta.push(`ATR ${Number(r.atr_pct).toFixed(1)}%`);
    return `
      <button class="ql-market" data-market="${i}">${deskCoin(r.coin)}
        <div class="regime-row-top">
          <span class="regime-coin">${escHtml(r.coin)}</span>
          <span class="${badgeCls}">${escHtml(r.label || "未知")}</span>
        </div>
        <div class="regime-row-meta tabular ${tone}">
          <span>${escHtml(meta.join(" · ") || "行情近似")}</span>
        </div>
      </button>
    `;
  }).join("");
}

$("deskRegimeList").addEventListener("click",e=>{
  const r=state.lastOverview?.market_regimes?.[e.target.closest("[data-market]")?.dataset.market];
  if(r)showPeek(r.coin+" · 4H 已收盘","<h3>"+escHtml(r.label||"未知")+"</h3><p>ER "+escHtml(String(r.er??"—"))+" · ATR "+escHtml(String(r.atr_pct??"—"))+"%</p><p>"+escHtml(r.fit_hint||"")+"</p>");
});

function deskTimeline(regular,ai,now,start) {
  const events=new Map();
  [regular,ai].forEach((points,i)=>{
    for(const p of points||[]){
      if(!(p.at>0)||p.at>now) continue;
      if(!events.has(p.at)) events.set(p.at,[]);
      events.get(p.at)[i]=Number(p.pnl);
    }
  });
  const times=[...events.keys()].sort((a,b)=>a-b);
  const from=start??((times[0]??now)-1);
  let a=0,b=0;
  const rows=[[from*1000,0,0]];
  for(const t of times){
    const pair=events.get(t);
    a=pair[0]??a;
    b=pair[1]??b;
    if(t<=from) rows[0]=[from*1000,a,b];
    else if(t<now) rows.push([t*1000,a,b]);
  }
  return rows;
}

function deskDay(seconds){
  return new Date((seconds+28800)*1000).toISOString().slice(0,10);
}

function deskStats(rows,days,now){
  const today=Math.floor((now+28800)/86400)*86400-28800;
  const start=days?today-(days-1)*86400:Math.floor(((rows[0]?.at??now)+28800)/86400)*86400-28800;
  const dates=new Map();
  for(let t=start;t<=today;t+=86400) dates.set(deskDay(t),{net:0,rows:[]});
  let value=0,peak=0,dd=0,win=0,loss=0,w=0,l=0,n=0;
  for(const r of rows){
    const d=dates.get(deskDay(r.at));
    if(!d) continue;
    d.rows.push(r);
    d.net+=r.delta;
    value+=r.delta;
    peak=Math.max(peak,value);
    dd=Math.max(dd,peak-value);
    if(r.closed==null) continue;
    n++;
    if(r.closed>0){win+=r.closed;w++;}
    if(r.closed<0){loss-=r.closed;l++;}
  }
  return {dates,value,dd,n,rate:n?w/n*100:null,ratio:w&&l?(win/w)/(loss/l):null};
}

function showPeek(title,body,key=""){
  const dlg=$("deskPeek");
  dlg.dataset.contract=key;
  $("peekContent").innerHTML='<header><strong>'+escHtml(title)+'</strong><button class="btn btn-sm" data-dismiss>关闭 ×</button></header>'+body;
  if(!dlg.open) { dlg.showModal(); dlg.scrollTop=0; }
}
$("deskPeek").addEventListener("click",e=>{
  if(e.target.closest("[data-dismiss],a,[data-pod-drill],.pod-ctl-btn,[data-manual]")) $("deskPeek").close();
  if(e.target===e.currentTarget){
    const r=e.target.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close();
  }
});

function dailyDetail(day,d){
  const actions={OPEN_LONG:"开多",OPEN_SHORT:"开空",CLOSE_LONG:"平多",CLOSE_SHORT:"平空",MANUAL_CLOSE:"手动平仓",
    REDUCE_LONG:"减多",REDUCE_SHORT:"减空",ADD_LONG:"加多",ADD_SHORT:"加空",ADJUSTMENT:"调整",FUNDING:"资金费"};
  showPeek(day+" · 北京时间",'<h3 class="'+clsSigned(d.net)+'">'+fmtNum(d.net,3,true)+' U</h3><small>按入账时间 · '+d.rows.length+' 条流水，含分批成交</small>'+
    d.rows.slice().reverse().map(r=>'<div class="ql-record"><small>'+new Date((r.at+28800)*1000).toISOString().slice(11,19)+'</small><b>'+escHtml(r.coin)+'</b><span>'+(r.pod==="@ai"?"AI":"普通")+' · '+escHtml(actions[r.action]||r.action)+'</span><b class="'+clsSigned(r.delta)+'">'+fmtNum(r.delta,5,true)+'</b></div>').join(""));
}

function renderDeskCurvePane(ov){
  if(!ov) return;
  const id=state.deskSelectedPodId||"", days=Number($("deskRange").value);
  const includeAI=positionCheck.owner&&(!id||id==="@ai");
  const snap=positionCheck.data;
  const ready=Array.isArray(snap?.performance)&&(!includeAI||Array.isArray(snap?.ai_summary?.points));
  const rows=(snap?.performance||[]).filter(r=>!id||(id==="@regular"?r.pod!=="@ai":r.pod===id));
  const chartEl=$("deskHeroChart"), note=$("deskCurveNote");
  const mode=positionCheck.plot||"daily";
  const kind=includeAI&&mode==="eq"?"pnl":mode;
  for(const btn of $("deskCurveModeSeg").querySelectorAll("button")){
    btn.hidden=btn.dataset.curveMode==="eq"&&includeAI;
    btn.classList.toggle("active",btn.dataset.curveMode===kind);
  }
  $("mobilePeriod").textContent=$("deskRange").selectedOptions[0].textContent+" ›";
  if(!ready){
    note.textContent=!snap?"正在同步账本":includeAI&&!snap.ai_summary?.points?"AI 账本待核对，可切换普通策略":"账本暂不可用";
    $("deskMetrics").textContent=note.textContent;
    const prev=state.charts?.deskHero;
    if(prev?._qlClick) prev.getZr().off("click",prev._qlClick);
    prev?.clear();
    return;
  }
  const s=deskStats(rows,days,Date.now()/1000);
  const pod=ov.pods?.find(p=>p.pod_id===id);
  const init=Number(pod?.initial_usdt??ov.summary.total_initial_usdt??0);
  const prior=rows.reduce((v,r)=>v+r.delta,0)-s.value;
  const stats=[["已实现净额 U",fmtNum(s.value,2,true),clsSigned(s.value)],["胜率 · "+s.n+" 笔",s.n?fmtNum(s.rate,1)+"%":"—"],
    ["平均盈亏比",s.ratio==null?"—":fmtNum(s.ratio,2)],["最大回撤 U",fmtNum(s.dd,2)]];
  $("deskMetrics").innerHTML=stats.map(([label,v,cls])=>'<div><small>'+label+'</small><b class="'+(cls||"")+'">'+v+'</b></div>').join("");
  $("deskMetrics").title="按北京时间记账，净额和回撤按已实现流水统计。胜率和平均盈亏比只含已完整平仓的交易。账户级未分配费用不计入策略。";
  note.textContent="已实现 · 点击图表查流水";
  if(!chartEl.clientWidth)return;
  const chart=ensureChart("deskHero","deskHeroChart");
  if(!chart)return;
  const ct=getChartTheme(),daily=kind==="daily";
  let running=kind==="eq"?init+prior:0;
  const labels=[...s.dates.keys()],values=[...s.dates.values()].map(d=>{
    running+=d.net;
    return +(daily?d.net:running).toFixed(6);
  });
  const wide=chartEl.clientWidth/values.length>60;
  const tone=v=>v<0?"#db5066":v>0?"#119c80":ct.axisLabel;
  if(chart.getWidth()!==chartEl.clientWidth) chart.resize();
  chart.setOption({animation:false,grid:{left:34,right:19,top:18,bottom:23},
    tooltip:{trigger:"axis",confine:true,backgroundColor:ct.tooltipBg,borderColor:ct.tooltipBorder,textStyle:{color:ct.tooltipText},
      formatter:items=>items.length?items[0].name+"<br>"+fmtNum(items[0].value,3,true)+" U":""},
    xAxis:{type:"category",data:labels,axisTick:{show:false},axisLine:{lineStyle:{color:ct.axisLine}},axisLabel:{hideOverlap:true,color:ct.axisLabel,fontSize:11,formatter:t=>t.slice(5).replace("-","/")}},
    yAxis:{type:"value",scale:!daily,splitNumber:3,axisLabel:{show:!wide,color:ct.axisLabel,fontSize:10,formatter:x=>Math.abs(x)>=1000?(x/1000).toFixed(1)+"k":x},splitLine:{show:!wide,lineStyle:{color:ct.splitLine,type:"dashed"}}},
    series:[daily?{type:"bar",data:values,barMaxWidth:36,barMinHeight:0,itemStyle:{color:o=>tone(o.value),borderRadius:3},
      label:{show:wide,position:"outside",fontSize:11,formatter:o=>fmtNum(o.value,2,true)}}:
      {type:"line",step:"end",data:values,symbolSize:5,itemStyle:{color:"#3974ff"},areaStyle:{opacity:.09}}]},true);
  if(chart._qlClick)chart.getZr().off("click",chart._qlClick);
  chart._qlClick=e=>{
    const i=chart.convertFromPixel({xAxisIndex:0},e.offsetX);
    if(labels[i])dailyDetail(labels[i],s.dates.get(labels[i]));
  };
  chart.getZr().on("click",chart._qlClick);
}
$("mobilePerformance").addEventListener("toggle",()=>renderDeskCurvePane(state.lastOverview));
$("deskTools").addEventListener("click",e=>{
  e.currentTarget.setAttribute("aria-expanded",$("view-desk").classList.toggle("ql-tools-open"));
});

async function refreshDeskOverview() {
  const ov = await apiFetch("/api/desk/overview");
  const paper = ov.paper_d5;
  const panel = $("d5Paper");
  if (panel) {
    panel.hidden = !paper;
    if (paper) {
      const stale = Date.now() - Date.parse(paper.asof) > 75 * 60000;
      const positions = Object.entries(paper.positions).map(([coin, qty]) =>
        coin + (qty ? (qty > 0 ? " 多 " : " 空 ") + Math.abs(qty) : " 空仓"));
      panel.textContent = "D5 公共模拟观察 · 未计入账户 · " + fmtNum(paper.equity)
        + " / 1,200 U · " + positions.join(" · ") + " · "
        + (stale ? "行情过期 " : "") + new Date(paper.asof).toLocaleString();
    }
  }
  const hadOverview = Boolean(state.lastOverview);
  state.lastOverview = ov;
  const allPods = ov.pods || [];
  state.latestOverviewFillTotal = allPods.reduce(
    (acc, p) => acc + Number((p.fill_count !== null && p.fill_count !== undefined ? p.fill_count : p.trades) || 0),
    0
  );
  const pods = allPods.filter((p) => p.enabled || p.running || Math.abs(Number(p.virtual_qty || 0)) > 1e-9);

  renderDeskScopeSelect(pods, ov);
  renderDeskHeroSection(ov);
  renderDeskCurvePane(ov);
  renderMarketRegimes(ov.market_regimes || []);

  const warns = ov.warnings || [];
  state.deskWarnings = warns;
  const warnBtn = $("btnDeskWarns");
  if (warnBtn) {
    if (warns.length) {
      warnBtn.style.display = "inline-flex";
      warnBtn.textContent = `⚠ ${warns.length} 条运行提示`;
    } else {
      warnBtn.style.display = "none";
    }
  }

  const tfOrder = { "5M": 0, "15M": 1, "1H": 2, "4H": 3, "1D": 4 };
  const uniqueTfs = [...new Set(pods.map((p) => p.timeframe).filter(Boolean))]
    .sort((a, b) => (tfOrder[a] || 9) - (tfOrder[b] || 9));
  if (uniqueTfs.length) {
    state.activeTimeframes = uniqueTfs;
    updateFourHourCountdown();
  }

  const logSel = $("logPodSelect");
  if (logSel) {
    const prevVal = logSel.value;
    const uniquePods = [];
    const seenPid = new Set();
    allPods.forEach((p) => {
      if (!seenPid.has(p.pod_id)) {
        seenPid.add(p.pod_id);
        uniquePods.push(p);
      }
    });
    logSel.innerHTML = `<option value="">全部方案</option>` +
      uniquePods.map((p) => `<option value="${escHtml(p.pod_id)}">${escHtml(p.pod_id)} · ${escHtml(formatCoinProfileTitle(p))}</option>`).join("");
    if ([...logSel.options].some((o) => o.value === prevVal)) {
      logSel.value = prevVal;
    }
  }

  flatStrategies();
  const startDemoBtn = $("btnStartDemo");
  const stopDemoBtn = $("btnStopDemo");
  const closeAllBtn = $("btnCloseAllDemo");
  const runningCnt = allPods.filter((p) => p.running).length;
  const hasOpenPosAny = allPods.some((p) => Math.abs(Number(p.virtual_qty || 0)) > 1e-9);
  if (startDemoBtn) {
    const startableCnt = pods.filter((p) => p.enabled && !p.running).length;
    startDemoBtn.disabled = startableCnt === 0;
    startDemoBtn.title = startableCnt === 0 ? "没有待启动的激活方案" : "";
  }
  if (stopDemoBtn) {
    stopDemoBtn.disabled = runningCnt === 0;
    stopDemoBtn.title = runningCnt === 0 ? "当前没有运行中的币种策略" : "";
  }
  if (closeAllBtn) {
    closeAllBtn.disabled = (runningCnt === 0 && !hasOpenPosAny);
    closeAllBtn.title = (runningCnt === 0 && !hasOpenPosAny)
      ? "当前没有持仓或运行中的币种策略"
      : "市价平掉所有未平持仓并停止全部运行中的币种策略";
  }

  state.lastEvents = ov.events || [];
  _syncEventsPodTabs(pods);
  renderDeskEvents();

  const tickers = ov.tickers || {};
  const tkBox = $("deskTickersBox");
  const tkCoins = Object.keys(tickers);
  if (!tkCoins.length) {
    tkBox.innerHTML = `<div class="muted" style="padding:12px 4px;">暂未获取到 OKX 实时行情（请检查代理或网络）。</div>`;
  } else {
    tkBox.innerHTML = tkCoins.map((c) => {
      const t = tickers[c];
      const lo = Number(t.low_24h || 0);
      const hi = Number(t.high_24h || 0);
      const last = Number(t.last || 0);
      const pctPos = hi > lo ? Math.max(0, Math.min(100, ((last - lo) / (hi - lo)) * 100)) : 50;
      const d = c === "BTC" ? 1 : 2;
      return `
        <div class="ticker-card">
          <div style="display:flex; justify-content:space-between; align-items:baseline;">
            <span style="font-weight:700;">${c}-USDT-SWAP</span>
            <span class="tabular" style="font-size:15px; font-weight:700;">
              ${fmtNum(last, d)}
              <span class="${clsSigned(t.change_24h_pct)}" style="font-size:12px; margin-left:6px;">${fmtNum(t.change_24h_pct, 2, true)}%</span>
            </span>
          </div>
          <div class="range-track"><div class="range-dot" style="left:${pctPos.toFixed(1)}%;"></div></div>
          <div style="display:flex; justify-content:space-between; font-size:11.5px;" class="muted tabular">
            <span>24H 低 ${fmtNum(lo, d)}</span>
            <span>24H 高 ${fmtNum(hi, d)}</span>
          </div>
        </div>
      `;
    }).join("");
  }

  const nowStr = new Date().toTimeString().slice(0, 8);
  $("deskLastSync").textContent = `同步 ${nowStr}`;
  if (!hadOverview && state.podsData && state.activeView === "pods") {
    renderPodsView();
  }
}

const FILL_ACTION_META = {
  OPEN_LONG: { label: "开多", cls: "fill-act-open" },
  OPEN_SHORT: { label: "开空", cls: "fill-act-open" },
  ADD_LONG: { label: "加多", cls: "fill-act-add" },
  ADD_SHORT: { label: "加空", cls: "fill-act-add" },
  REDUCE_LONG: { label: "减多", cls: "fill-act-reduce" },
  REDUCE_SHORT: { label: "减空", cls: "fill-act-reduce" },
  CLOSE_LONG: { label: "平多", cls: "fill-act-close" },
  CLOSE_SHORT: { label: "平空", cls: "fill-act-close" },
  FLIP_TO_LONG: { label: "反手多", cls: "fill-act-flip" },
  FLIP_TO_SHORT: { label: "反手空", cls: "fill-act-flip" },
  MANUAL_CLOSE: { label: "手动平仓", cls: "fill-act-manual" },
  FUNDING: { label: "资金费率", cls: "fill-act-funding" },
  ADJUSTMENT: { label: "账单校准", cls: "fill-act-adjust" },
};

function _fmtHoldDuration(hours) {
  if (hours === null || hours === undefined || !Number.isFinite(Number(hours))) return "";
  const h = Number(hours);
  if (h < 1) return `${Math.max(1, Math.round(h * 60))}m`;
  if (h < 48) return `${h.toFixed(1)}h`;
  return `${(h / 24).toFixed(1)}d`;
}

function _isNonTradeAction(action) {
  return action === "FUNDING" || action === "ADJUSTMENT";
}

function _fillPriceDigits(coin) {
  if (coin === "BTC") return 1;
  if (coin === "DOGE" || coin === "XRP" || coin === "ADA") return 4;
  return 2;
}

function _fmtFillQty(q) {
  const n = Number(q || 0);
  if (!Number.isFinite(n)) return "0";
  return String(Number(n.toFixed(6)));
}

function _fmtPosQty(q) {
  const n = Number(q || 0);
  if (Math.abs(n) <= 1e-9) return "0";
  return `${n > 0 ? "+" : ""}${Number(n.toFixed(4))}`;
}

function _renderActionBadge(action) {
  const m = FILL_ACTION_META[action] || { label: action || "-", cls: "fill-act-open" };
  return `<span class="fill-action-pill ${m.cls}">${escHtml(m.label)}</span>`;
}

function _renderLiqBadge(liq) {
  const u = String(liq || "").toUpperCase();
  if (!u) return "";
  if (u === "MIXED") {
    return `<span class="liq-badge liq-mixed" title="含 Maker 与 Taker 混合撮合">M/T</span>`;
  }
  const cls = u === "MAKER" ? "liq-maker" : "liq-taker";
  return `<span class="liq-badge ${cls}">${u === "MAKER" ? "M" : "T"}</span>`;
}

function _renderMergeToggleBtn(f, mergeKey) {
  if (!f || Number(f.fill_count || 1) <= 1 || !Array.isArray(f.sub_fills) || f.sub_fills.length <= 1) {
    return "";
  }
  const n = Number(f.fill_count);
  const isOpen = Boolean(state.expandedMergeKeys && state.expandedMergeKeys.has(mergeKey));
  return `<button type="button" class="fill-merge-toggle${isOpen ? " open" : ""}" data-merge-toggle="${escHtml(mergeKey)}" data-count="${n}" aria-expanded="${isOpen ? "true" : "false"}" title="同一订单被交易所拆分为 ${n} 笔部分成交，点击展开/收起明细">含 ${n} 笔撮合 ${isOpen ? "▴" : "▾"}</button>`;
}

const CONTRACT_FACE_VALUE_FALLBACK = {
  BTC: 0.01,
  ETH: 0.1,
  SOL: 1,
  XAU: 0.001,
  DOGE: 1000,
  XRP: 100,
  ADA: 100,
  SUI: 1,
  BNB: 0.01,
  LINK: 1,
  AVAX: 1,
};

function _inferContractFaceValue(fill, coinTag) {
  const notional = Number(fill && fill.notional_usdt);
  const price = Number(fill && fill.price);
  const qty = Number(fill && fill.qty);
  if (notional > 0 && price > 0 && qty > 0) {
    const raw = notional / (price * qty);
    if (Number.isFinite(raw) && raw > 0) {
      const pow10 = Math.pow(10, Math.round(Math.log10(raw)));
      if (Math.abs(raw / pow10 - 1) < 0.02) return pow10;
      return Number(raw.toPrecision(4));
    }
  }
  return CONTRACT_FACE_VALUE_FALLBACK[String(coinTag || "").toUpperCase()] || 1;
}

function _splitFillReason(reason) {
  const raw = String(reason || "").trim();
  if (!raw) return { main: "", trigger: "", formula: "" };
  const parts = raw.split(" | ").map((s) => s.trim()).filter(Boolean);
  if (parts.length <= 1) return { main: raw, trigger: "", formula: "" };
  const main = parts[0];
  let trigger = "";
  let formula = "";
  for (let i = 1; i < parts.length; i += 1) {
    const p = parts[i];
    if (/^触发[:：]/.test(p)) {
      trigger = p.replace(/^触发[:：]\s*/, "").trim();
    } else if (/^(风险定仓|保证金定仓)[:：]/.test(p)) {
      formula = p;
    } else if (!trigger) {
      trigger = p;
    } else {
      formula = formula ? `${formula} · ${p}` : p;
    }
  }
  return { main, trigger, formula };
}

function _renderFormulaCollapsible(formula, key) {
  if (!formula) return { btnHtml: "", panelHtml: "" };
  const isOpen = Boolean(state.expandedFormulaKeys && state.expandedFormulaKeys.has(key));
  return {
    btnHtml: `<button type="button" class="fill-formula-toggle${isOpen ? " open" : ""}" data-formula-toggle="${escHtml(key)}" aria-expanded="${isOpen ? "true" : "false"}" title="查看本次下单数量的具体计算公式">算量 ${isOpen ? "▴" : "▾"}</button>`,
    panelHtml: `<div class="fill-sizing-note tabular" data-formula-panel="${escHtml(key)}" style="display:${isOpen ? "block" : "none"};">${escHtml(formula)}</div>`,
  };
}

function _toggleFormulaPanel(container, toggleBtn) {
  if (!container || !toggleBtn) return;
  const key = toggleBtn.dataset.formulaToggle;
  if (!key) return;
  let panel = null;
  container.querySelectorAll("[data-formula-panel]").forEach((el) => {
    if (el.dataset.formulaPanel === key) panel = el;
  });
  if (!panel) return;
  const next = toggleBtn.getAttribute("aria-expanded") !== "true";
  if (state.expandedFormulaKeys) {
    if (next) state.expandedFormulaKeys.add(key);
    else state.expandedFormulaKeys.delete(key);
  }
  if (window.QLMotion) {
    QLMotion.toggleCollapse(panel, next);
  } else {
    panel.style.display = next ? "block" : "none";
  }
  toggleBtn.setAttribute("aria-expanded", next ? "true" : "false");
  toggleBtn.classList.toggle("open", next);
  toggleBtn.textContent = `算量 ${next ? "▴" : "▾"}`;
}

function _formatEventDetailHtml(detail) {
  const txt = String(detail || "").trim();
  if (!txt) return "";
  return txt.split(/\s+·\s+/).map((seg) => {
    const t = seg.trim();
    if (t.startsWith("✓")) return `<span class="ev-cond-ok">${escHtml(t)}</span>`;
    if (t.startsWith("✗")) return `<span class="ev-cond-wait">${escHtml(t)}</span>`;
    return escHtml(t);
  }).join(` <span class="muted">·</span> `);
}

function _formatQtyDetail(fill, coinTag, digits, hasSub, showFaceInline = true) {
  const avgTag = hasSub ? `<span class="muted" style="font-size:11px; margin-right:2px;">均价</span>` : "";
  const qtyNum = Number((fill && fill.qty) || 0);
  const qtyStr = _fmtFillQty(qtyNum);
  const ctVal = _inferContractFaceValue(fill, coinTag);
  const coinQtyStr = String(Number((qtyNum * ctVal).toFixed(6)));
  const notionalVal = Number((fill && fill.notional_usdt) || 0);
  const notionalStr = notionalVal > 0 ? `${fmtNum(notionalVal, 1)} U` : "";
  const isEntry = ["OPEN_LONG", "OPEN_SHORT", "ADD_LONG", "ADD_SHORT"].includes(String((fill && fill.action) || ""));
  const hasFormula = Boolean(_splitFillReason(fill && fill.reason).formula);
  const eqAfter = Number((fill && fill.equity_after) || 0);

  const subParts = [];
  if (Math.abs(ctVal - 1) > 1e-9) {
    subParts.push(`≈ ${coinQtyStr} ${coinTag}`);
  }
  if (notionalStr) subParts.push(`名义 ${notionalStr}`);
  if (showFaceInline && isEntry && !hasFormula) {
    subParts.push(`1张=${ctVal}${coinTag}`);
    if (eqAfter > 0 && notionalVal > 0) {
      subParts.push(`实效 ${(notionalVal / eqAfter).toFixed(2)}x`);
    }
  }
  const titleAttr = `OKX ${coinTag} 永续面值: 1 张 = ${ctVal} ${coinTag}`;
  return {
    primaryHtml: `${avgTag}${fmtNum(fill.price, digits)} × ${qtyStr} 张`,
    subHtml: subParts.length ? `<div class="fill-qty-sub tabular" title="${escHtml(titleAttr)}">${escHtml(subParts.join(" · "))}</div>` : "",
  };
}

function _buildSubFillsTableHtml(subFills, digits, coinTag) {
  if (!Array.isArray(subFills) || !subFills.length) return "";
  const rowsHtml = subFills.map((sf, idx) => {
    const pnlVal = sf.net_pnl_usdt;
    const pnlStr = pnlVal !== null && pnlVal !== undefined
      ? `<span class="${clsSigned(pnlVal)} tabular">${fmtNum(pnlVal, 2, true)} U</span>`
      : `<span class="muted">-</span>`;
    const notional = sf.notional_usdt ? `${fmtNum(sf.notional_usdt, 1)} U` : "";
    const ctVal = _inferContractFaceValue(sf, coinTag);
    const coinPart = Math.abs(ctVal - 1) > 1e-9
      ? `${Number((Number(sf.qty || 0) * ctVal).toFixed(6))} ${coinTag} · `
      : "";
    const posStr = `${_fmtPosQty(sf.pos_before)} → ${_fmtPosQty(sf.pos_after)}`;
    return `
      <tr>
        <td class="muted tabular">#${idx + 1}</td>
        <td class="muted tabular">${escHtml(sf.ts_bj || "")}</td>
        <td>${_renderActionBadge(sf.action)}</td>
        <td class="num tabular">${fmtNum(sf.price, digits)} × ${_fmtFillQty(sf.qty)} 张 <span class="muted">(${coinPart}${notional})</span></td>
        <td class="num">${pnlStr}</td>
        <td class="num tabular">-${fmtNum(sf.fee_usdt, 4)} ${_renderLiqBadge(sf.liquidity)}</td>
        <td class="num muted tabular">${posStr}</td>
      </tr>
    `;
  }).join("");
  return `
    <div class="fill-sub-wrap">
      <div class="fill-sub-hdr">同订单分笔撮合明细（共 ${subFills.length} 笔，主行已按张数加权汇总均价、手续费与净盈亏）</div>
      <table class="fill-sub-table">
        <thead>
          <tr><th>#</th><th>时间</th><th>拆分动作</th><th class="num">成交价 × 张数</th><th class="num">分笔净盈亏</th><th class="num">手续费</th><th class="num">仓位推进</th></tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
  `;
}

function _buildSubFillsListHtml(subFills, digits, coinTag) {
  if (!Array.isArray(subFills) || !subFills.length) return "";
  return subFills.map((sf, idx) => {
    const pnlVal = sf.net_pnl_usdt;
    const pnlStr = pnlVal !== null && pnlVal !== undefined
      ? `<span class="${clsSigned(pnlVal)} tabular">${fmtNum(pnlVal, 2, true)} U</span>`
      : `<span class="muted">-</span>`;
    const ctVal = _inferContractFaceValue(sf, coinTag);
    const coinSuffix = Math.abs(ctVal - 1) > 1e-9
      ? ` <span class="muted">(${Number((Number(sf.qty || 0) * ctVal).toFixed(6))} ${escHtml(coinTag)})</span>`
      : "";
    return `
      <div class="fill-sub-item">
        <div class="fill-sub-item-top">
          <span><b class="muted tabular">#${idx + 1}</b> ${_renderActionBadge(sf.action)}</span>
          <span class="muted tabular">${escHtml(sf.ts_bj || "")}</span>
        </div>
        <div class="fill-sub-item-mid tabular">
          <span>${fmtNum(sf.price, digits)} × ${_fmtFillQty(sf.qty)} 张${coinSuffix}</span>
          <span>${pnlStr} · -${fmtNum(sf.fee_usdt, 4)} ${_renderLiqBadge(sf.liquidity)}</span>
        </div>
      </div>
    `;
  }).join("");
}

function _toggleMergePanel(container, toggleBtn) {
  if (!container || !toggleBtn) return;
  const key = toggleBtn.dataset.mergeToggle;
  if (!key) return;
  let panel = null;
  container.querySelectorAll("[data-merge-panel]").forEach((el) => {
    if (el.dataset.mergePanel === key) panel = el;
  });
  if (!panel) return;
  const expanded = toggleBtn.getAttribute("aria-expanded") === "true";
  const next = !expanded;
  if (state.expandedMergeKeys) {
    if (next) state.expandedMergeKeys.add(key);
    else state.expandedMergeKeys.delete(key);
  }
  const isTr = panel.tagName === "TR";
  panel.style.display = next ? (isTr ? "table-row" : "flex") : "none";
  toggleBtn.setAttribute("aria-expanded", next ? "true" : "false");
  toggleBtn.classList.toggle("open", next);
  const cnt = Number(toggleBtn.dataset.count || 0);
  toggleBtn.textContent = `含 ${cnt} 笔撮合 ${next ? "▴" : "▾"}`;
}

function _profileStatusSuffix(m) {
  if (!m) return "";
  if (m.running) return " (运行中)";
  if (m.enabled) return " (当前)";
  return " (待命)";
}

function _syncFillsFilters(podsMeta, availableCoins) {
  if (Array.isArray(podsMeta)) state.fillsPodsMeta = podsMeta;
  const metaList = state.fillsPodsMeta || [];
  const curCoin = String(state.fillsFilter.coin || "").toUpperCase();
  const curPodId = state.fillsFilter.podId || "";

  const coinSet = [];
  const seenCoins = new Set();
  (availableCoins || []).forEach((c) => {
    const uc = String(c || "").toUpperCase();
    if (uc && !seenCoins.has(uc)) {
      seenCoins.add(uc);
      coinSet.push(uc);
    }
  });
  metaList.forEach((m) => {
    const uc = String(m.coin || "").toUpperCase();
    if (uc && !seenCoins.has(uc)) {
      seenCoins.add(uc);
      coinSet.push(uc);
    }
  });

  const coinBox = $("fillsCoinTabs");
  if (coinBox) {
    const pills = [`<button class="filter-pill ${curCoin === "" ? "active" : ""}" type="button" data-fill-coin="">全部币种</button>`];
    coinSet.forEach((c) => {
      pills.push(
        `<button class="filter-pill ${curCoin === c ? "active" : ""}" type="button" data-fill-coin="${escHtml(c)}">${escHtml(c)}</button>`
      );
    });
    coinBox.innerHTML = pills.join("");
  }

  const profSel = $("fillsProfileSelect");
  if (profSel) {
    const matched = curCoin
      ? metaList.filter((m) => String(m.coin || "").toUpperCase() === curCoin)
      : metaList;
    if (curPodId && !matched.some((m) => m.pod_id === curPodId)) {
      state.fillsFilter.podId = "";
    }
    const opts = [`<option value="">全部方案</option>`];
    matched.forEach((m) => {
      const labelBase = curCoin ? formatProfileShort(m) : formatCoinProfileTitle(m);
      const label = `${labelBase}${_profileStatusSuffix(m)}`;
      opts.push(`<option value="${escHtml(m.pod_id)}">${escHtml(label)}</option>`);
    });
    profSel.innerHTML = opts.join("");
    profSel.value = state.fillsFilter.podId || "";
  }

  const catSel = $("fillsCatSelect");
  if (catSel) catSel.value = state.fillsFilter.category || "all";
  const daysSel = $("fillsDaysSelect");
  if (daysSel) daysSel.value = String(state.fillsFilter.days || "");
}

function _buildFillsSignature(data) {
  const flt = state.fillsFilter || {};
  const sum = (data && data.summary) || {};
  const fills = (data && data.fills) || [];
  const head = [
    flt.coin || "",
    flt.podId || "",
    flt.category || "all",
    flt.outcome || "",
    flt.days || "",
    flt.page || 1,
    flt.pageSize || 20,
    (data && data.total) || 0,
    sum.total_fills || 0,
    sum.closing_fills || 0,
    sum.raw_fills || 0,
    sum.realized_pnl_usdt || 0,
    sum.total_fees_usdt || 0,
    sum.adjust_count || 0,
    sum.adjust_pnl_usdt || 0,
    sum.net_pnl_usdt || 0,
    sum.win_rate_pct ?? "",
    sum.maker_ratio_pct ?? "",
  ].join(":");
  const rowsSig = fills.map((f) => [
    f.id ?? "",
    f.ts_bj || "",
    f.action || "",
    f.price ?? "",
    f.qty ?? "",
    f.net_pnl_usdt ?? "",
    f.fill_count ?? "",
    f.hold_hours ?? "",
    f.equity_after ?? "",
  ].join("|")).join(";");
  return `${head}#${rowsSig}`;
}

function renderFillsTable(data) {
  _syncFillsFilters(data.pods_meta, data.available_coins);
  const tbody = $("deskFillsBody");
  const sig = _buildFillsSignature(data);
  if (sig === state.lastFillsSignature && tbody && tbody.dataset.rendered === "1") {
    return;
  }

  const metaMap = {};
  (state.fillsPodsMeta || []).forEach((m) => { metaMap[m.pod_id] = m; });

  const sum = data.summary || {};
  const strip = $("fillsSummaryStrip");
  if (strip) {
    const wrTxt = sum.win_rate_pct !== null && sum.win_rate_pct !== undefined ? `${fmtNum(sum.win_rate_pct, 0)}%` : "-";
    const mkTxt = sum.maker_ratio_pct !== null && sum.maker_ratio_pct !== undefined ? `${fmtNum(sum.maker_ratio_pct, 0)}%` : "-";
    const rawSuffix = Number(sum.raw_fills || 0) > Number(sum.total_fills || 0)
      ? ` · 原始撮合 ${sum.raw_fills}`
      : "";
    const hasAdj = Number(sum.adjust_count || 0) > 0 || Math.abs(Number(sum.adjust_pnl_usdt || 0)) > 1e-6;
    const adjItem = hasAdj
      ? `<div class="fill-kpi-item"><span class="muted">资金费率/校准</span><b class="tabular ${clsSigned(sum.adjust_pnl_usdt)}">${fmtNum(sum.adjust_pnl_usdt, 2, true)} U</b><span class="muted">(${sum.adjust_count || 0} 笔)</span></div>`
      : "";
    strip.innerHTML = `
      <div class="fill-kpi-item"><span class="muted">成交笔数</span><b class="tabular">${sum.total_fills || 0}</b><span class="muted">(平仓/减仓 ${sum.closing_fills || 0}${rawSuffix})</span></div>
      <div class="fill-kpi-item"><span class="muted">已实现毛利</span><b class="tabular ${clsSigned(sum.realized_pnl_usdt)}">${fmtNum(sum.realized_pnl_usdt, 2, true)} U</b></div>
      <div class="fill-kpi-item"><span class="muted">累计手续费</span><b class="tabular neg">-${fmtNum(sum.total_fees_usdt, 4)} U</b></div>
      ${adjItem}
      <div class="fill-kpi-item"><span class="muted">净盈亏</span><b class="tabular ${clsSigned(sum.net_pnl_usdt)}">${fmtNum(sum.net_pnl_usdt, 2, true)} U</b></div>
      <div class="fill-kpi-item"><span class="muted">胜率 / Maker占比</span><b class="tabular">${wrTxt} / ${mkTxt}</b></div>
    `;
  }

  const fills = data.fills || [];
  const mobBox = $("deskFillsMobile");
  const pagerBar = $("fillsPaginationBar");
  const total = Number(data.total || 0);
  const pageSize = Math.max(1, Number(state.fillsFilter.pageSize || 20));
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.max(1, Number(state.fillsFilter.page || 1));

  if (total > 0 && page > totalPages) {
    state.fillsFilter.page = totalPages;
    refreshDeskFills().catch(() => {});
    return;
  }

  if (!fills.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center; padding:18px;">暂无匹配的成交记录。</td></tr>`;
    if (mobBox) mobBox.innerHTML = `<div class="muted" style="text-align:center; padding:14px;">暂无匹配的成交记录。</div>`;
    if (pagerBar) pagerBar.style.display = "none";
    if (tbody) tbody.dataset.rendered = "1";
    state.lastFillsSignature = sig;
    return;
  }

  const mobHtml = [];
  tbody.innerHTML = fills.map((f, idx) => {
    const isNonTrade = _isNonTradeAction(f.action);
    const d = _fillPriceDigits(f.coin);
    const meta = metaMap[f.pod_id];
    const rawCoin = String(f.coin || (meta && meta.coin) || "").trim().toUpperCase();
    const coinTag = rawCoin || (isNonTrade ? "账户" : "-");
    const stratSub = isNonTrade
      ? (f.pod_name || (f.action === "FUNDING" ? "OKX 资金费率" : "账户对账校准"))
      : formatProfileShort({
          pod_id: f.pod_id,
          coin: coinTag,
          timeframe: meta ? meta.timeframe : "",
          strategy_id: f.strategy_id || (meta ? meta.strategy_id : ""),
          name: f.pod_name || (meta ? meta.name : ""),
        });
    const fillKey = String(f.id || `${f.ts_bj}_${f.pod_id}_${f.action}_${f.qty}_${idx}`);
    const mergeKey = `f_${fillKey}`;
    const hasSub = !isNonTrade && Number(f.fill_count || 1) > 1 && Array.isArray(f.sub_fills) && f.sub_fills.length > 1;
    const mergeBtn = hasSub ? _renderMergeToggleBtn(f, mergeKey) : "";
    const mergeOpen = Boolean(state.expandedMergeKeys && state.expandedMergeKeys.has(mergeKey));
    const { main: reasonMain, trigger: reasonTrigger, formula: sizingFormula } = _splitFillReason(f.reason);
    const reasonHtml = reasonMain ? `<span class="muted" style="font-size:11.5px; margin-left:4px;">${escHtml(reasonMain)}</span>` : "";
    const triggerHtml = reasonTrigger ? `<div class="fill-trigger-note tabular">${escHtml(reasonTrigger)}</div>` : "";
    const fTbl = _renderFormulaCollapsible(sizingFormula, `tbl_${mergeKey}`);
    const fMob = _renderFormulaCollapsible(sizingFormula, `mob_${mergeKey}`);
    const holdDurStr = !isNonTrade ? _fmtHoldDuration(f.hold_hours) : "";
    const holdPillHtml = holdDurStr ? `<span class="fill-hold-pill tabular" title="本次从开仓至平仓的持仓时长">持仓 ${escHtml(holdDurStr)}</span>` : "";
    const pnlVal = f.net_pnl_usdt;
    const pnlStr = pnlVal !== null && pnlVal !== undefined
      ? `<span class="${clsSigned(pnlVal)} tabular" style="font-weight:600;">${fmtNum(pnlVal, isNonTrade ? 4 : 2, true)} U</span>`
      : `<span class="muted">-</span>`;
    const feeStr = isNonTrade && Math.abs(Number(f.fee_usdt || 0)) < 1e-9
      ? `<span class="muted">-</span>`
      : `<span class="tabular">-${fmtNum(f.fee_usdt, 4)}</span> ${_renderLiqBadge(f.liquidity)}`;
    const posChange = isNonTrade
      ? `<span class="muted">-</span>`
      : `<span class="tabular muted">${_fmtPosQty(f.pos_before)} →</span> <b class="tabular">${_fmtPosQty(f.pos_after)}</b>`;
    const eqStr = f.equity_after !== null && f.equity_after !== undefined ? `${fmtNum(f.equity_after, 2)} U` : "-";
    const qtyDetail = isNonTrade
      ? { primaryHtml: `<span class="muted">-</span>`, subHtml: "" }
      : _formatQtyDetail(f, coinTag, d, hasSub);
    const coinCellHtml = isNonTrade
      ? `<span class="fill-coin-drill" style="cursor:default;"><span class="fill-coin-tag">${escHtml(coinTag)}</span><span class="fill-strat-sub">${escHtml(stratSub)}</span></span>`
      : `<button class="fill-coin-drill" type="button" data-pod-drill="${escHtml(f.pod_id)}" title="点击查看 ${escHtml(coinTag + ' · ' + stratSub)} 详情与权益曲线"><span class="fill-coin-tag">${escHtml(coinTag)}</span><span class="fill-strat-sub">${escHtml(stratSub)}</span></button>`;

    mobHtml.push(`
      <div class="fill-mobile-card" data-fill-key="${escHtml(fillKey)}">
        <div class="fill-mob-head">
          <div class="fill-mob-tags">
            ${_renderActionBadge(f.action)}
            ${coinCellHtml}
          </div>
          <span class="muted tabular fill-mob-ts">${escHtml(f.ts_bj)}</span>
        </div>
        <div class="fill-mob-main">
          <div class="tabular fill-mob-qty">${qtyDetail.primaryHtml}${qtyDetail.subHtml}</div>
          <div class="fill-mob-pnl tabular"><span class="muted" style="font-size:11px;">净盈亏 </span>${pnlStr}</div>
        </div>
        ${triggerHtml}
        ${fMob.panelHtml}
        <div class="fill-mob-foot muted">
          <span class="fill-mob-meta">${holdPillHtml}${mergeBtn}${fMob.btnHtml}${reasonMain ? `<span>${escHtml(reasonMain)}</span>` : ""}${isNonTrade ? "" : `<span>持仓 ${posChange}</span>`}</span>
          <span class="tabular">${isNonTrade ? `权益 ${eqStr}` : `费 ${feeStr} · 权益 ${eqStr}`}</span>
        </div>
        ${hasSub ? `<div class="fill-mobile-sub" data-merge-panel="${escHtml(mergeKey)}" style="display:${mergeOpen ? "flex" : "none"};">${_buildSubFillsListHtml(f.sub_fills, d, coinTag)}</div>` : ""}
      </div>
    `);

    const subRowHtml = hasSub
      ? `<tr class="fill-sub-row" data-merge-panel="${escHtml(mergeKey)}" style="display:${mergeOpen ? "table-row" : "none"};"><td colspan="8">${_buildSubFillsTableHtml(f.sub_fills, d, coinTag)}</td></tr>`
      : "";

    return `
      <tr data-fill-key="${escHtml(fillKey)}">
        <td class="tabular muted" style="font-size:12px;">${escHtml(f.ts_bj)}</td>
        <td>${coinCellHtml}</td>
        <td><div class="fill-act-cell">${_renderActionBadge(f.action)}${reasonHtml}${holdPillHtml}${mergeBtn}${fTbl.btnHtml}</div>${triggerHtml}${fTbl.panelHtml}</td>
        <td class="num tabular">${qtyDetail.primaryHtml}${qtyDetail.subHtml}</td>
        <td class="num">${pnlStr}</td>
        <td class="num">${feeStr}</td>
        <td class="num">${posChange}</td>
        <td class="num tabular">${eqStr}</td>
      </tr>${subRowHtml}
    `;
  }).join("");
  if (mobBox) mobBox.innerHTML = mobHtml.join("");
  if (tbody) tbody.dataset.rendered = "1";
  state.lastFillsSignature = sig;
  if (window.QLMotion && page === 1) {
    QLMotion.highlightNewItems(tbody, "tr[data-fill-key]", "data-fill-key", "deskFills");
    if (mobBox) QLMotion.highlightNewItems(mobBox, ".fill-mobile-card[data-fill-key]", "data-fill-key", "deskFillsMob");
  }
  if (pagerBar) {
    renderPaginationBar(pagerBar, {
      total,
      page,
      pageSize,
      unit: "笔",
      pageSizes: [20, 50, 100],
      onPageChange: (nextPage) => {
        state.fillsFilter.page = nextPage;
        refreshDeskFills().catch(() => {});
      },
      onPageSizeChange: (nextSize) => {
        state.fillsFilter.pageSize = nextSize;
        state.fillsFilter.page = 1;
        refreshDeskFills().catch(() => {});
      },
    });
  }
}

async function refreshDeskFills() {
  const params = new URLSearchParams();
  if (state.fillsFilter.coin) params.set("coin", state.fillsFilter.coin);
  if (state.fillsFilter.podId) params.set("pod_id", state.fillsFilter.podId);
  if (state.fillsFilter.category) params.set("category", state.fillsFilter.category);
  if (state.fillsFilter.outcome) params.set("outcome", state.fillsFilter.outcome);
  if (state.fillsFilter.days) params.set("days", String(state.fillsFilter.days));
  const page = Math.max(1, Number(state.fillsFilter.page || 1));
  const pageSize = Math.max(1, Number(state.fillsFilter.pageSize || 20));
  params.set("limit", String(pageSize));
  params.set("offset", String((page - 1) * pageSize));
  const data = await apiFetch(`/api/desk/fills?${params.toString()}`);
  renderFillsTable(data);
  if (state.latestOverviewFillTotal !== null) {
    state.lastSyncedFillsTotal = state.latestOverviewFillTotal;
  }
  return data;
}

function _syncEventsPodTabs(pods) {
  const list = [];
  const seen = new Set();
  (pods || []).forEach((p) => {
    if (!p || !p.pod_id || seen.has(p.pod_id)) return;
    seen.add(p.pod_id);
    list.push(p);
  });

  const curCoin = String((state.eventsFilter && state.eventsFilter.coin) || "").toUpperCase();
  const curPodId = (state.eventsFilter && state.eventsFilter.podId) || "";

  const coins = [];
  const seenCoins = new Set();
  list.forEach((p) => {
    const c = String(p.coin || "").toUpperCase();
    if (c && !seenCoins.has(c)) {
      seenCoins.add(c);
      coins.push(c);
    }
  });

  const coinBox = $("eventsCoinTabs");
  if (coinBox) {
    const pills = [`<button class="filter-pill ${curCoin === "" ? "active" : ""}" type="button" data-ev-coin="">全部币种</button>`];
    coins.forEach((c) => {
      pills.push(
        `<button class="filter-pill ${curCoin === c ? "active" : ""}" type="button" data-ev-coin="${escHtml(c)}">${escHtml(c)}</button>`
      );
    });
    coinBox.innerHTML = pills.join("");
  }

  const profSel = $("eventsProfileSelect");
  if (profSel) {
    const matched = curCoin ? list.filter((p) => String(p.coin || "").toUpperCase() === curCoin) : list;
    if (curPodId && !matched.some((p) => p.pod_id === curPodId)) {
      state.eventsFilter.podId = "";
    }
    const opts = [`<option value="">全部方案</option>`];
    matched.forEach((p) => {
      const labelBase = curCoin ? formatProfileShort(p) : formatCoinProfileTitle(p);
      opts.push(`<option value="${escHtml(p.pod_id)}">${escHtml(labelBase)}${_profileStatusSuffix(p)}</option>`);
    });
    profSel.innerHTML = opts.join("");
    profSel.value = (state.eventsFilter && state.eventsFilter.podId) || "";
  }
}

function renderDeskEvents() {
  const evBox = $("deskEventsList");
  const pagerBar = $("eventsPaginationBar");
  if (!evBox) return;

  const allPods = (state.lastOverview && state.lastOverview.pods) || [];
  const podCoinMap = {};
  allPods.forEach((p) => {
    if (p && p.pod_id && p.coin) podCoinMap[p.pod_id] = String(p.coin).toUpperCase();
  });

  const allEvents = state.lastEvents || [];
  const filter = state.eventsFilter || { coin: "", podId: "", level: "all", page: 1, pageSize: 20 };
  const fCoin = String(filter.coin || "").toUpperCase();
  const filtered = allEvents.filter((e) => {
    if (fCoin) {
      const evCoin = (e.pod_id && podCoinMap[e.pod_id]) || "";
      const txt = `${e.title || ""} ${e.detail || ""}`;
      if (evCoin !== fCoin && !txt.includes(`${fCoin}-USDT`)) return false;
    }
    if (filter.podId) {
      const pidMatch = (e.pod_id && e.pod_id === filter.podId) || String(e.title || "").includes(filter.podId);
      if (!pidMatch) return false;
    }
    if (filter.level === "key") {
      return ["FILL", "SIGNAL", "ERROR", "WARN"].includes(e.level);
    }
    if (filter.level === "eval") {
      return String(e.tag || "").includes("判定");
    }
    return true;
  });

  if (!filtered.length) {
    const emptyMsg = allEvents.length
      ? "当前筛选条件下暂无匹配事件，可切换「全部事件」或「全部币种」查看。"
      : "暂无关键事件，启动币种策略后将实时显示预热、K线收线判定与成交记录。";
    evBox.innerHTML = `<div class="muted" style="padding:12px 4px;">${emptyMsg}</div>`;
    if (pagerBar) pagerBar.style.display = "none";
    return;
  }

  const pageSize = Math.max(1, Number(filter.pageSize || 20));
  const total = filtered.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.min(totalPages, Math.max(1, Number(filter.page || 1)));
  filter.page = page;
  const start = (page - 1) * pageSize;
  const slice = filtered.slice(start, start + pageSize);

  evBox.innerHTML = slice.map((e) => {
    const actPill = e.action_cn
      ? `<span class="ev-action-pill ${escHtml(e.level)}">${escHtml(e.action_cn)}</span>`
      : "";
    const detailHtml = e.detail
      ? `<div class="ev-detail-line tabular">${_formatEventDetailHtml(e.detail)}</div>`
      : "";
    const evKey = `${e.ts_bj || ""}|${e.pod_id || ""}|${e.tag || ""}|${e.action_cn || ""}|${e.title || ""}`;
    return `
    <div class="event-row" data-ev-key="${escHtml(evKey)}">
      <span class="muted tabular">${escHtml(e.ts_bj)}</span>
      <span class="event-tag ${escHtml(e.level)}">${escHtml(e.tag)}</span>
      <div>
        <div class="ev-head-line">
          <span class="ev-title-txt">${escHtml(e.title)}</span>
          ${actPill}
        </div>
        ${detailHtml}
      </div>
    </div>`;
  }).join("");
  if (window.QLMotion && page === 1) {
    QLMotion.highlightNewItems(evBox, ".event-row[data-ev-key]", "data-ev-key", "deskEvents");
  }

  if (pagerBar) {
    renderPaginationBar(pagerBar, {
      total,
      page,
      pageSize,
      unit: "条",
      pageSizes: [10, 20, 50],
      onPageChange: (nextPage) => {
        filter.page = nextPage;
        renderDeskEvents();
      },
      onPageSizeChange: (nextSize) => {
        filter.pageSize = nextSize;
        filter.page = 1;
        renderDeskEvents();
      },
    });
  }
}

function renderDrawerEquitySvg(points, initialCap) {
  const box = $("drawerEquityChart");
  if (!box) return;
  if (!points || points.length < 2) {
    box.innerHTML = `<div class="muted" style="font-size:12px; padding:12px 4px; text-align:center;">成交点数不足（需至少 1 笔带权益快照的成交），暂不绘制权益曲线。</div>`;
    return;
  }
  const W = 520, H = 136, PAD_X = 12, PAD_Y = 16;
  const vals = points.map((p) => Number(p.equity_after));
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(maxV - minV, 0.5);
  const coords = points.map((p, idx) => {
    const x = PAD_X + (idx / Math.max(1, points.length - 1)) * (W - PAD_X * 2);
    const y = H - PAD_Y - ((Number(p.equity_after) - minV) / span) * (H - PAD_Y * 2);
    return { x, y, p };
  });
  const polyPts = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const areaPts = `${coords[0].x.toFixed(1)},${(H - PAD_Y).toFixed(1)} ${polyPts} ${coords[coords.length - 1].x.toFixed(1)},${(H - PAD_Y).toFixed(1)}`;
  const lastVal = vals[vals.length - 1];
  const baseVal = initialCap || vals[0];
  const lineColor = lastVal >= baseVal ? "var(--profit)" : "var(--loss)";
  const fillRgba = lastVal >= baseVal ? "rgba(16,185,129,0.16)" : "rgba(239,68,68,0.16)";
  const dots = coords.map((c) => {
    const tip = `${c.p.ts_bj} | 权益 ${fmtNum(c.p.equity_after, 2)} U${c.p.net_pnl_usdt !== null && c.p.net_pnl_usdt !== undefined ? ` | 净盈亏 ${fmtNum(c.p.net_pnl_usdt, 2, true)} U` : ""}`;
    return `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="3.2" fill="${lineColor}"><title>${escHtml(tip)}</title></circle>`;
  }).join("");

  box.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; font-size:12px;">
      <span class="muted">方案成交权益变化（逐笔快照）</span>
      <span class="tabular muted">最高 <b>${fmtNum(maxV, 2)} U</b> · 最低 <b>${fmtNum(minV, 2)} U</b> · 最新 <b class="${clsSigned(lastVal - baseVal)}">${fmtNum(lastVal, 2)} U</b></span>
    </div>
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block; overflow:visible;">
      <polygon points="${areaPts}" fill="${fillRgba}" />
      <polyline points="${polyPts}" fill="none" stroke="${lineColor}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
      ${dots}
    </svg>
  `;
}

async function openPodFillsDrawer(podId) {
  state.drawerPodId = podId;
  const bd = $("podFillsBackdrop");
  const dr = $("podFillsDrawer");
  if (bd) bd.classList.add("show");
  if (dr && !dr.classList.contains("open")) {
    dr.classList.add("open");
    if (typeof lockPageScroll === "function") lockPageScroll();
  }
  const meta = (state.fillsPodsMeta || []).find((m) => m.pod_id === podId);
  $("drawerPodTitle").textContent = meta ? formatCoinProfileTitle(meta) : podId;
  $("drawerPodSub").textContent = meta ? `${meta.coin}-USDT-SWAP · ${meta.timeframe} · 本金 ${fmtNum(meta.initial_capital_usdt, 0)} U` : "";
  $("drawerKpis").innerHTML = `<div class="muted" style="grid-column:1/-1; font-size:12px;">正在加载成交流水...</div>`;
  $("drawerEquityChart").innerHTML = "";
  $("drawerFillsList").innerHTML = "";

  const data = await apiFetch(`/api/desk/fills?pod_id=${encodeURIComponent(podId)}&limit=200`);
  const sum = data.summary || {};
  const wrTxt = sum.win_rate_pct !== null && sum.win_rate_pct !== undefined ? `${fmtNum(sum.win_rate_pct, 0)}%` : "-";
  const mkTxt = sum.maker_ratio_pct !== null && sum.maker_ratio_pct !== undefined ? `${fmtNum(sum.maker_ratio_pct, 0)}%` : "-";
  $("drawerKpis").innerHTML = `
    <div class="drawer-kpi"><div class="drawer-kpi-label">总成交 / 平仓</div><div class="drawer-kpi-val tabular">${sum.total_fills || 0} / ${sum.closing_fills || 0}</div></div>
    <div class="drawer-kpi"><div class="drawer-kpi-label">已实现净盈亏</div><div class="drawer-kpi-val tabular ${clsSigned(sum.net_pnl_usdt)}">${fmtNum(sum.net_pnl_usdt, 2, true)} U</div></div>
    <div class="drawer-kpi"><div class="drawer-kpi-label">累计手续费</div><div class="drawer-kpi-val tabular neg">-${fmtNum(sum.total_fees_usdt, 4)} U</div></div>
    <div class="drawer-kpi"><div class="drawer-kpi-label">胜率 / Maker</div><div class="drawer-kpi-val tabular">${wrTxt} / ${mkTxt}</div></div>
  `;
  renderDrawerEquitySvg(data.equity_curve || [], meta ? meta.initial_capital_usdt : null);

  const fills = data.fills || [];
  if (!fills.length) {
    $("drawerFillsList").innerHTML = `<div class="muted" style="text-align:center; padding:18px;">该方案暂无成交记录。</div>`;
    return;
  }
  $("drawerFillsList").innerHTML = fills.map((f, idx) => {
    const coinTag = String(f.coin || (meta && meta.coin) || "-").toUpperCase();
    const d = _fillPriceDigits(coinTag);
    const mergeKey = `df_${f.id || idx}_${idx}`;
    const hasSub = Number(f.fill_count || 1) > 1 && Array.isArray(f.sub_fills) && f.sub_fills.length > 1;
    const mergeBtn = _renderMergeToggleBtn(f, mergeKey);
    const { main: reasonMain, trigger: reasonTrigger, formula: sizingFormula } = _splitFillReason(f.reason);
    const triggerHtml = reasonTrigger ? `<div class="fill-trigger-note tabular">${escHtml(reasonTrigger)}</div>` : "";
    const fDr = _renderFormulaCollapsible(sizingFormula, `dr_${mergeKey}`);
    const pnlHtml = f.net_pnl_usdt !== null && f.net_pnl_usdt !== undefined
      ? `<span class="${clsSigned(f.net_pnl_usdt)} tabular" style="font-weight:700;">净盈亏 ${fmtNum(f.net_pnl_usdt, 2, true)} U</span>`
      : `<span class="muted">开/加仓</span>`;
    const eqStr = f.equity_after !== null && f.equity_after !== undefined ? `${fmtNum(f.equity_after, 2)} U` : "-";
    const qtyDetail = _formatQtyDetail(f, coinTag, d, hasSub);
    return `
      <div class="drawer-fill-item">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">${_renderActionBadge(f.action)}${reasonMain ? `<span class="muted">${escHtml(reasonMain)}</span>` : ""}${mergeBtn}${fDr.btnHtml}</div>
          <span class="muted tabular" style="font-size:11.5px;">${escHtml(f.ts_bj)}</span>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; margin-top:6px;">
          <div class="tabular"><b>${qtyDetail.primaryHtml}</b>${qtyDetail.subHtml}</div>
          ${pnlHtml}
        </div>
        ${triggerHtml}
        ${fDr.panelHtml}
        <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px; font-size:11.5px;" class="muted tabular">
          <span>持仓 ${_fmtPosQty(f.pos_before)} → <b style="color:var(--ink-primary);">${_fmtPosQty(f.pos_after)}</b></span>
          <span>费 -${fmtNum(f.fee_usdt, 4)} ${_renderLiqBadge(f.liquidity)} · 权益 ${eqStr}</span>
        </div>
        ${hasSub ? `<div class="drawer-fill-sub" data-merge-panel="${escHtml(mergeKey)}" style="display:none;">${_buildSubFillsListHtml(f.sub_fills, d, coinTag)}</div>` : ""}
      </div>
    `;
  }).join("");
}

function closePodFillsDrawer() {
  state.drawerPodId = "";
  const bd = $("podFillsBackdrop");
  const dr = $("podFillsDrawer");
  if (bd) bd.classList.remove("show");
  if (dr && dr.classList.contains("open")) {
    dr.classList.remove("open");
    if (typeof unlockPageScroll === "function") unlockPageScroll();
  }
}

function renderDemoPodsSummary() {
  refreshDeskOverview().catch(() => {});
}

if ($("btnDeskWarns")) {
  $("btnDeskWarns").addEventListener("click", () => {
    const warns = state.deskWarnings || [];
    if (!warns.length) return;
    const html = `<div style="display:flex;flex-direction:column;gap:8px;font-size:12.5px;line-height:1.55;">` +
      warns.map((w) => `<div style="padding:8px 10px;border-radius:6px;background:var(--bg-elevated);border:1px solid var(--border);color:var(--warn);">⚠ ${escHtml(w)}</div>`).join("") +
      `</div>`;
    openAppModal({
      title: "运行提示",
      badge: `${warns.length} 条`,
      badgeTone: "warn",
      tone: "warn",
      bodyHtml: html,
      showCancel: false,
      confirmText: "知道了",
    });
  });
}

function openPrecheckResultModal(res, title = "连通性预检详情") {
  const ok = Number(res && res.exit_code) === 0;
  const out = (res && res.output) || "(无输出)";
  if (typeof openAppModal !== "function") return;
  openAppModal({
    title,
    subtitle: ok ? "OKX 合约接口、代理连通性与逐仓配置检验通过" : `预检返回非零状态码 (exit_code=${res && res.exit_code})`,
    badge: ok ? "预检通过" : `异常 (${res && res.exit_code})`,
    badgeTone: ok ? "long" : "short",
    modalClass: "ql-modal-wide",
    bodyHtml: `<pre class="terminal" style="max-height:52vh; margin:0; white-space:pre-wrap; word-break:break-word;">${escHtml(out)}</pre>`,
    showCancel: false,
    confirmText: "关闭",
  });
}

$("btnCheckDemo").addEventListener("click", async () => {
  const btn = $("btnCheckDemo");
  btn.disabled = true;
  if (typeof showToast === "function") showToast("正在连接 OKX 并校验独立仓配置...", "info", 2200);
  try {
    const res = await apiFetch("/api/pods/demo/check", { method: "POST" });
    if ($("logTerminal")) $("logTerminal").textContent = res.output || "(无输出)";
    if (res.exit_code === 0) {
      if (typeof showToast === "function") showToast("独立仓连通性预检通过", "ok");
    } else {
      if (typeof showToast === "function") showToast(`预检返回异常 (exit_code=${res.exit_code})`, "err");
      openPrecheckResultModal(res, "连通性预检异常");
    }
  } catch (err) {
    if (typeof showToast === "function") showToast(`预检失败: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
  }
});

async function handleSinglePodAction(podId, action, btnEl = null) {
  if (action === "close") {
    const ovPod = ((state.lastOverview && state.lastOverview.pods) || []).find((x) => x.pod_id === podId) || {};
    const cfgPod = ((state.podsData && state.podsData.config && state.podsData.config.pods) || []).find((x) => x.pod_id === podId) || {};
    const podInfo = {
      pod_id: podId,
      name: formatCoinProfileTitle(ovPod.pod_id ? ovPod : cfgPod),
      coin: ovPod.coin || (Array.isArray(cfgPod.coins) && cfgPod.coins[0]) || "",
      side: ovPod.side || "",
      sideLabel: (btnEl && btnEl.dataset && btnEl.dataset.podSide) || "",
      virtual_qty: ovPod.virtual_qty !== undefined ? ovPod.virtual_qty : ((btnEl && btnEl.dataset && btnEl.dataset.podQty) ?? ""),
      entry_price: ovPod.entry_price,
      mark_price: ovPod.mark_price,
      unrealized_usdt: ovPod.unrealized_usdt,
      equity_usdt: ovPod.equity_usdt,
      return_pct: ovPod.return_pct,
      leverage: ovPod.leverage || cfgPod.leverage || "",
      strategy_id: ovPod.strategy_id || cfgPod.strategy_id || "",
    };
    if (btnEl) btnEl.disabled = true;
    try {
      const outcome = await openClosePodModal(podInfo, async () => {
        try {
          const res = await apiFetch(`/api/pods/${encodeURIComponent(podId)}/close`, { method: "POST" });
          const warnText = res && Array.isArray(res.warnings) && res.warnings.length ? ` ${res.warnings.join(" ")}` : "";
          if (typeof showToast === "function") showToast(((res && res.message) || `独立仓 ${podId} 已完成平仓`) + warnText, "ok");
          await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods(), refreshDeskFills()]);
          return res || { ok: true };
        } catch (err) {
          if (typeof showToast === "function") showToast(`${podId} 平仓失败: ${err.message}`, "err");
          throw err;
        } finally {
          refreshPositionCheck(true);
        }
      });
      if (!outcome || !outcome.confirmed) return null;
      return outcome.value;
    } finally {
      if (btnEl) btnEl.disabled = false;
    }
  }
  if (btnEl) btnEl.disabled = true;
  try {
    const res = await apiFetch(`/api/pods/${encodeURIComponent(podId)}/${action}`, { method: "POST" });
    if (typeof showToast === "function") {
      if (res && res.leverage_notice) {
        showToast(res.leverage_notice, "warn", 6500);
      } else {
        showToast(
          action === "start" ? "已启动运行，正在恢复账本与预热..." : "已停止运行",
          action === "start" ? "ok" : "info"
        );
      }
    }
    await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods(), refreshDeskFills()]);
    return res || { ok: true };
  } catch (err) {
    const actName = action === "start" ? "启动" : "停止";
    if (typeof showToast === "function") showToast(`${podId} ${actName}失败: ${err.message}`, "err");
    throw err;
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

const _onDeskPodCtlClick = async (ev) => {
  const manual=ev.target.closest("[data-manual]");
  if(manual){
    const coin=manual.dataset.manual;
    if(!confirm("确认市价平掉 "+coin+" 的 V4 模拟仓位？")) return;
    manual.disabled=true;
    try{
      await apiFetch("/api/admin/active-paper/exit",{method:"POST",body:JSON.stringify({
        coin,signal:Number(manual.dataset.signal),opened:Number(manual.dataset.opened)})});
      alert("已请求平仓，等待执行器核对与成交。");
    }catch(e){alert(e.message);manual.disabled=false;}
    return;
  }
  const drillBtn = ev.target.closest("[data-pod-drill]");
  if (drillBtn) {
    openPodFillsDrawer(drillBtn.dataset.podDrill).catch(() => {});
    return;
  }
  const btn = ev.target.closest(".pod-ctl-btn");
  if (!btn) return;
  handleSinglePodAction(btn.dataset.podId, btn.dataset.podAction, btn).catch(() => {});
};
$("deskRange")?.addEventListener("change",()=>renderDeskCurvePane(state.lastOverview));
if ($("deskScopeSelect")) {
  $("deskScopeSelect").addEventListener("change", (ev) => {
    state.deskSelectedPodId = ev.target.value || "";
    if (state.lastOverview) {
      renderDeskCurvePane(state.lastOverview);
    }
  });
}
$("deskPeek").addEventListener("click", _onDeskPodCtlClick);
$("deskPositionsBody").addEventListener("click", _onDeskPodCtlClick);
if ($("deskFillsBody")) {
  $("deskFillsBody").addEventListener("click", (ev) => {
    const mergeBtn = ev.target.closest("[data-merge-toggle]");
    if (mergeBtn) {
      ev.stopPropagation();
      _toggleMergePanel($("deskFillsBody"), mergeBtn);
      return;
    }
    const formulaBtn = ev.target.closest("[data-formula-toggle]");
    if (formulaBtn) {
      ev.stopPropagation();
      _toggleFormulaPanel($("deskFillsBody"), formulaBtn);
      return;
    }
    const drillBtn = ev.target.closest("[data-pod-drill]");
    if (drillBtn) openPodFillsDrawer(drillBtn.dataset.podDrill).catch(() => {});
  });
}
if ($("deskFillsMobile")) {
  $("deskFillsMobile").addEventListener("click", (ev) => {
    const mergeBtn = ev.target.closest("[data-merge-toggle]");
    if (mergeBtn) {
      ev.stopPropagation();
      _toggleMergePanel($("deskFillsMobile"), mergeBtn);
      return;
    }
    const formulaBtn = ev.target.closest("[data-formula-toggle]");
    if (formulaBtn) {
      ev.stopPropagation();
      _toggleFormulaPanel($("deskFillsMobile"), formulaBtn);
      return;
    }
    const drillBtn = ev.target.closest("[data-pod-drill]");
    if (drillBtn) openPodFillsDrawer(drillBtn.dataset.podDrill).catch(() => {});
  });
}
if ($("drawerFillsList")) {
  $("drawerFillsList").addEventListener("click", (ev) => {
    const mergeBtn = ev.target.closest("[data-merge-toggle]");
    if (mergeBtn) {
      ev.stopPropagation();
      _toggleMergePanel($("drawerFillsList"), mergeBtn);
      return;
    }
    const formulaBtn = ev.target.closest("[data-formula-toggle]");
    if (formulaBtn) {
      ev.stopPropagation();
      _toggleFormulaPanel($("drawerFillsList"), formulaBtn);
    }
  });
}
if ($("fillsCoinTabs")) {
  $("fillsCoinTabs").addEventListener("click", (ev) => {
    const pill = ev.target.closest("[data-fill-coin]");
    if (!pill) return;
    state.fillsFilter.coin = pill.dataset.fillCoin || "";
    state.fillsFilter.podId = "";
    state.fillsFilter.page = 1;
    refreshDeskFills().catch(() => {});
  });
}
if ($("fillsOutcomeTabs")) {
  $("fillsOutcomeTabs").addEventListener("click", (ev) => {
    const pill = ev.target.closest("[data-fill-outcome]");
    if (!pill) return;
    state.fillsFilter.outcome = pill.dataset.fillOutcome || "";
    state.fillsFilter.page = 1;
    document.querySelectorAll("#fillsOutcomeTabs .filter-pill").forEach((b) => {
      b.classList.toggle("active", b === pill);
    });
    refreshDeskFills().catch(() => {});
  });
}
if ($("deskCurveModeSeg")) {
  $("deskCurveModeSeg").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-curve-mode]");
    if (!btn) return;
    positionCheck.plot=btn.dataset.curveMode;
    if (state.lastOverview) {
      renderDeskCurvePane(state.lastOverview);
    }
  });
}
if ($("fillsProfileSelect")) {
  $("fillsProfileSelect").addEventListener("change", (ev) => {
    const pid = ev.target.value || "";
    state.fillsFilter.podId = pid;
    if (pid) {
      const m = (state.fillsPodsMeta || []).find((x) => x.pod_id === pid);
      if (m && m.coin) state.fillsFilter.coin = String(m.coin).toUpperCase();
    }
    state.fillsFilter.page = 1;
    refreshDeskFills().catch(() => {});
  });
}
if ($("fillsCatSelect")) {
  $("fillsCatSelect").addEventListener("change", (ev) => {
    state.fillsFilter.category = ev.target.value || "all";
    state.fillsFilter.page = 1;
    refreshDeskFills().catch(() => {});
  });
}
if ($("fillsDaysSelect")) {
  $("fillsDaysSelect").addEventListener("change", (ev) => {
    state.fillsFilter.days = ev.target.value || "";
    state.fillsFilter.page = 1;
    refreshDeskFills().catch(() => {});
  });
}
if ($("eventsCoinTabs")) {
  $("eventsCoinTabs").addEventListener("click", (ev) => {
    const pill = ev.target.closest("[data-ev-coin]");
    if (!pill) return;
    state.eventsFilter.coin = pill.dataset.evCoin || "";
    state.eventsFilter.podId = "";
    state.eventsFilter.page = 1;
    _syncEventsPodTabs((state.lastOverview && state.lastOverview.pods) || []);
    renderDeskEvents();
  });
}
if ($("eventsProfileSelect")) {
  $("eventsProfileSelect").addEventListener("change", (ev) => {
    const pid = ev.target.value || "";
    state.eventsFilter.podId = pid;
    if (pid) {
      const m = ((state.lastOverview && state.lastOverview.pods) || []).find((x) => x.pod_id === pid);
      if (m && m.coin) state.eventsFilter.coin = String(m.coin).toUpperCase();
    }
    state.eventsFilter.page = 1;
    _syncEventsPodTabs((state.lastOverview && state.lastOverview.pods) || []);
    renderDeskEvents();
  });
}
if ($("eventsLevelTabs")) {
  $("eventsLevelTabs").addEventListener("click", (ev) => {
    const pill = ev.target.closest("[data-ev-level]");
    if (!pill) return;
    state.eventsFilter.level = pill.dataset.evLevel || "all";
    state.eventsFilter.page = 1;
    document.querySelectorAll("#eventsLevelTabs .filter-pill").forEach((b) => {
      b.classList.toggle("active", b === pill);
    });
    renderDeskEvents();
  });
}
if ($("btnRefreshFills")) {
  $("btnRefreshFills").addEventListener("click", () => {
    refreshDeskFills().catch(() => {});
  });
}
if ($("btnSyncFunding")) {
  $("btnSyncFunding").addEventListener("click", async () => {
    const btn = $("btnSyncFunding");
    btn.disabled = true;
    btn.textContent = "同步中...";
    try {
      const res = await apiFetch("/api/desk/fills/sync-funding", { method: "POST" });
      await Promise.all([refreshDeskFills(), refreshDeskOverview()]);
      if (typeof showToast === "function") {
        const pnl = fmtNum(res.inserted_pnl_usdt || 0, 2, true);
        showToast(`资金费率同步完成：新增 ${res.inserted || 0} 笔（${pnl} U），跳过 ${res.skipped || 0} 笔`, "ok");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(`同步资金费率失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "同步资金费率";
    }
  });
}
if ($("btnBackfillFills")) {
  $("btnBackfillFills").addEventListener("click", async () => {
    const btn = $("btnBackfillFills");
    btn.disabled = true;
    btn.textContent = "补录中...";
    try {
      const res = await apiFetch("/api/desk/fills/backfill", { method: "POST" });
      await Promise.all([refreshDeskFills(), refreshDeskOverview()]);
      if (typeof showToast === "function") showToast(`历史成交补录完成：新增 ${res.inserted || 0} 笔，跳过 ${res.skipped || 0} 笔`, "ok");
    } catch (err) {
      if (typeof showToast === "function") showToast(`补录失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "补录日志";
    }
  });
}
if ($("podFillsBackdrop")) $("podFillsBackdrop").addEventListener("click", closePodFillsDrawer);
if ($("btnClosePodDrawer")) $("btnClosePodDrawer").addEventListener("click", closePodFillsDrawer);
if ($("btnDrawerFilterTable")) {
  $("btnDrawerFilterTable").addEventListener("click", () => {
    const pid = state.drawerPodId;
    const meta = (state.fillsPodsMeta || []).find((m) => m.pod_id === pid);
    closePodFillsDrawer();
    if (pid) {
      state.fillsFilter.coin = (meta && meta.coin) ? String(meta.coin).toUpperCase() : "";
      state.fillsFilter.podId = pid;
      state.fillsFilter.page = 1;
      if (typeof switchDeskTab === "function") switchDeskTab("fills");
      refreshDeskFills().catch(() => {});
      const panel = $("deskFillsPanel");
      if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });
}

$("btnStartDemo").addEventListener("click", async () => {
  try {
    const res = await apiFetch("/api/pods/start-all", { method: "POST" });
    const skipped = (res && Array.isArray(res.skipped_conflicts) && res.skipped_conflicts) || [];
    if (typeof showToast === "function") {
      if (skipped.length) {
        showToast(`已启动非冲突仓位；以下同币种冲突仓已跳过：${skipped.join("；")}`, "warn");
      } else {
        showToast("已启动全部启用币种策略，正在恢复账本与预热...", "ok");
      }
    }
    await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods()]);
  } catch (err) {
    if (typeof showToast === "function") showToast(`全部启动失败: ${err.message}`, "err");
  }
});

$("btnStopDemo").addEventListener("click", async () => {
  try {
    await apiFetch("/api/pods/stop-all", { method: "POST" });
    if (typeof showToast === "function") showToast("已停止全部运行中的币种策略", "info");
    await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods()]);
  } catch (err) {
    if (typeof showToast === "function") showToast(`全部停止失败: ${err.message}`, "err");
  }
});

if ($("btnCloseAllDemo")) {
  $("btnCloseAllDemo").addEventListener("click", async () => {
    const ok = typeof openConfirmModal === "function"
      ? await openConfirmModal({
          title: "一键全平并停止",
          badge: "市价全平 + 全部停止",
          badgeTone: "danger",
          message: "确认市价平掉普通策略持仓并停止普通策略？",
          detail: "系统将逐个撤销未成交网格挂单、市价平仓结算账本，并停止普通策略进程。AI 交易员独立运行，不受此操作控制。",
          confirmText: "确认全平并停止",
          tone: "danger",
        })
      : window.confirm("确认平掉普通策略持仓并停止普通策略？不控制 AI 交易员。");
    if (!ok) return;
    const btn = $("btnCloseAllDemo");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/pods/close-all", { method: "POST" });
      if (res && res.snapshot) state.podsData = res.snapshot;
      if (typeof showToast === "function") showToast((res && res.message) || "已完成全平并停止", "ok");
      await Promise.all([refreshDemoStatus(), refreshDeskOverview(), refreshDeskFills(), loadPods()]);
    } catch (err) {
      if (typeof showToast === "function") showToast(`全平并停止失败: ${err.message}`, "err");
    } finally {
      refreshPositionCheck(true);
    }
  });
}

if ($("btnRefreshLogs")) $("btnRefreshLogs").addEventListener("click", refreshLogs);
if ($("btnClearLogBox")) {
  $("btnClearLogBox").addEventListener("click", () => {
    if ($("logTerminal")) $("logTerminal").textContent = "";
  });
}
