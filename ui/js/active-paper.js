(() => {
  const button = $("activeSwitch"), status = $("activeStatus"), cards = $("activeCards"), log = $("activeLog");
  const fmt = x => x==null||Number.isNaN(Number(x))?"—":Number(x).toLocaleString("zh-CN",{maximumFractionDigits:5});
  const date = x => new Date(x*1000).toLocaleString("zh-CN",{hour12:false});
  const kinds={breakout:"放量突破",pullback:"趋势回调",sweep:"扫高低点反转",retest:"关键位复测"};
  const describe=s=>(kinds[s.kind]||"候选")+" · "+(s.side===1?"多":"空")+" · 关键位 "+fmt(s.level)+(s.conflict_4h?" · 4H 反向":"");
  function context(box,s) {
    add(box,"div","15 分钟 · "+s.structure+" · 量比 "+(s.volume_ratio==null?"—":fmt(s.volume_ratio)+"×"));
    add(box,"div","支撑 "+fmt(s.support)+" · 阻力 "+fmt(s.resistance));
    const oi=s.oi;
    add(box,"div",oi?"持仓量变化 · 15m "+fmt(oi.pct15m)+"% / 1h "+fmt(oi.pct1h)+"% / 4h "+fmt(oi.pct4h)+"%":"持仓量暂无数据","muted");
    add(box,"small","形态数据 "+new Date(s.asof).toLocaleString("zh-CN",{hour12:false}),"muted");
  }
  let paused, busy=false;
  function add(parent,tag,value="",cls="") {
    const el=document.createElement(tag);
    el.className=cls;
    el.textContent=value;
    parent.append(el);
    return el;
  }
  const pct=x=>x==null?"待结算":(x>0?"+":"")+x.toFixed(2)+"%";
  const horizons=r=>[1,4,12].map(h=>h+"h "+pct(r["r"+h])).join(" · ");
  function prior(records=[]) {
    const history=$("priorReview"),content=$("priorRows");
    history.hidden=!records.length;
    content.replaceChildren();
    history.querySelector("summary").textContent="升级前 AI 决策 · "+records.length+" 条（单独复盘）";
    if(!records.length) return;
    add(content,"div","按原始决策与已收盘行情计算，不计入新版 4H 验证。","muted");
    for(const r of records) {
      const line=add(content,"article");
      add(line,"b",date(r.at)+" · "+r.coin+" · "+r.action+(r.setup?" · "+describe(r.setup):""));
      add(line,"div",r.reason);
      add(line,"div",r.setup?"基准 "+fmt(r.price)+" · "+horizons(r):"未记录结构化方向，跳过方向收益计算。","muted");
    }
  }
  function review(data) {
    const box=$("reviewStats"),rows=$("reviewRows"),scope=$("reviewScope").querySelector('[aria-pressed="true"]').dataset.group;
    box.replaceChildren();
    rows.replaceChildren();
    if(!data) {
      add(box,"div","暂无可用复盘快照，请检查最近扫描时间或稍后刷新。","muted");
      return;
    }
    const groups=data.groups[scope];
    const n=Object.values(groups).reduce((total,g)=>total+g.n,0);
    const meta=add(box,"div","","reviewMeta");
    if(data.first) add(meta,"span",date(data.first)+" 起 · 近 30 天内累计扫描 "+data.total+" 币次");
    add(meta,"b","当前筛选 "+n+" 条候选");
    add(box,"div","最近扫描 · "+Object.entries(data.scans).map(([c,t])=>c+" "+date(t)).join(" · "),"muted");
    if(data.asof && Date.now()/1000-data.asof>1200) add(box,"div","扫描更新延迟，以下为上次记录。","loss");
    if(scope==="conflict") add(box,"div","4H 偏多时出现做空候选，或 4H 偏空时出现做多候选。AI 通过后才可进入交易计划。");
    if(!n) {
      const message=scope==="all"?"已扫描的 K 线尚未触发候选形态。每 15 分钟检查一次，未触发的扫描不计入信号。":
        scope==="conflict"?"尚未出现与 4H 方向相反的候选，暂时无法评估反转表现。":"暂无与 4H 同向或 4H 趋势分歧的候选。";
      add(box,"div",message,"reviewEmpty");
      add(rows,"div",message);
      return;
    }
    const labels={pass:"AI 通过",wait:"AI 等待",skip:"AI 放弃",filter:"程序过滤"};
    const grid=add(box,"div","","reviewGrid");
    for(const title of ["判断 / 次数","1 小时","4 小时","12 小时","4h、12h 均有利"]) add(grid,"b",title);
    for(const [key,label] of Object.entries(labels)) {
      const g=groups[key];
      add(grid,"div",label+" · "+g.n);
      for(const h of [1,4,12]) {
        const v=g[h];
        const cell=add(grid,"div",v.n?pct(v.mean):g.n?"待结算":"—",v.mean>0?"gain":v.mean<0?"loss":"");
        if(v.n) add(cell,"small",v.positive+" / "+v.n,"muted");
      }
      const s=g.sustained;
      add(grid,"div",s.n?s.positive+" / "+s.n:g.n?"待结算":"—");
    }
    add(box,"div","从信号收盘价计算平均方向涨跌幅，做空按跌幅计正。分数为有利次数 / 已到期样本，未到期不计。AI 通过不代表成交，数据不含交易成本。","muted");
    const actions={LONG:"通过",SHORT:"通过",WAIT:"等待",SKIP:"放弃",FILTER:"过滤"};
    for(const r of data.recent.filter(r=>scope==="all"||Boolean(r.conflict)===(scope==="conflict")).slice(0,120)) {
      const line=add(rows,"article");
      add(line,"b",date(r.at)+" · "+r.coin+" · "+describe({...r,conflict_4h:r.conflict}));
      add(line,"div",actions[r.decision]+" · "+r.reason);
      add(line,"div","基准 "+fmt(r.price)+" · "+horizons(r),"muted");
      if(r.delayed4!=null) add(line,"div","同一 4h 终点 · 信号收盘 "+fmt(r.r4)+"% · 晚 15 分钟 "+fmt(r.delayed4)+"%（未计成本）","muted");
    }
    if(!rows.childElementCount) add(rows,"div","最近 120 条候选中暂无匹配记录");
  }
  let interval="1h", scope="ai", expanded=false;
  function flows(data) {
    const root=$("flowPanel");
    if(!root) return;
    root.replaceChildren();
    const head=add(root,"div","","flowBar");
    add(head,"strong","市场资金与持仓");
    if(!data) return add(root,"div","暂未取得资金快照，原有交易规则继续运行。","muted");
    function tabs(parent,options,current,select) {
      const buttons=add(parent,"div","","flowTabs");
      for(const [value,label] of Object.entries(options)) {
        const b=add(buttons,"button",label,"btn btn-sm");
        b.type="button";
        b.setAttribute("aria-pressed",String(current===value));
        b.onclick=()=>{select(value);flows(data);};
      }
    }
    tabs(head,{"15m":"15 分钟","1h":"1 小时","4h":"4 小时"},interval,v=>interval=v);
    const grid=add(root,"div","","flowGrid");
    const show=(n,s="")=>n==null?"—":n+s;
    for(const coin of Object.keys(data.coins)) {
      const item=add(grid,"section"),f=data.coins[coin];
      const title=add(item,"div","","flowBar");
      add(title,"strong",coin+" / USDT");
      if(!f||data.now-f.end>600) {
        add(item,"div",f?"快照已过期 · "+date(f.end):"等待首份快照","muted");
        continue;
      }
      add(title,"small",date(f.end),"muted");
      for(const [k,label] of [["spot","现货"],["swap","永续"]]) {
        const a=f[k]?.[interval],line=add(item,"div","","flowBar");
        add(line,"span",label+"净主动买入");
        add(line,"b",show(a?.net,"%"));
        const track=add(item,"div","","flowTrack");
        if(a) {
          const fill=add(track,"i");
          fill.style.width=Math.abs(a.net)/2+"%";
          fill.style.left=50+Math.min(0,a.net/2)+"%";
          fill.style.background=a.net>=0?"var(--profit)":"var(--loss)";
        }
        add(item,"small","窗口 CVD "+show(a?.cvd),"muted");
      }
      add(item,"div","持仓变化 · "+date(f.oiEnd??f.end),"muted");
      add(item,"div",["OKX","Binance","Bybit"].map(k=>k+" "+show(f.oi[k]?.[interval],"%")).join(" / "));
      add(item,"div","8h 费率 "+show(f.fund?.rate8h,"%")+" · 30日 P"+show(f.fund?.p30)+" / 90日 P"+show(f.fund?.p90));
      const gap=data.feedGap?.[coin];
      add(item,"div",gap?"4H 行情对比 · "+date(gap.end):"4H 行情对比 · 等待同周期数据","muted");
      if(gap){
        add(item,"div","公开 / 模拟收盘 "+gap.public+" / "+gap.demo+" · "+gap.closeBps+" bp");
        add(item,"div","ATR14 简单均值 "+gap.atr+" / "+gap.demoAtr+" · "+gap.atrPct+"%");
      }
      add(item,"div","账户 "+show(f.accounts)+" · 大户账户 "+show(f.topAccounts)+" · 大户持仓 "+show(f.topPositions));
    }
    add(root,"small","净主动买入为主动买卖差占总量的比例。CVD 为各自原始单位，不能直接相加。费率按最近结算折算，P 为历史分位。多空比及买卖量来自 OKX。","muted");
    add(root,"small","偏差以公开行情为基准，1 bp 为 0.01%。ATR 仅用于对比行情源，各策略按自己的规则计算。","muted");
    const detail=add(root,"details");
    detail.open=expanded;
    detail.ontoggle=()=>{if(detail.isConnected) expanded=detail.open;};
    add(detail,"summary","资金条件复盘 · 近 30 天");
    tabs(detail,{ai:"AI 候选",regular:"普通策略开仓"},scope,v=>scope=v);
    const r=data[scope];
    if(!r) return add(detail,"div","记录暂不可用","muted");
    add(detail,"div",(scope==="ai"?"含过滤与放弃的候选，按信号收盘价":"仅统计从空仓首次成交，按成交价至到期后首个 5 分钟收盘价")+"计算方向收益。按信号前 1 小时资金特征分组，可重叠。未计交易成本及实际退出。历史无匹配快照 "+r.missing+" 条。","muted");
    if(!r.rows.length) return add(detail,"div","等待采集开始后的新样本，1、4、12 小时到期后分别统计。");
    for(const row of r.rows) {
      const strip=add(detail,"div","","flowStrip");
      add(strip,"strong",row.tag+" · "+row.count);
      row.stats.forEach((s,i)=>add(strip,"span",[1,4,12][i]+"h "+(s?s.n+" 条 · 正收益 "+s.win+"% · 均值 "+pct(s.mean):"待结算")));
    }
    for(const x of r.recent) add(detail,"div",date(x.at)+" · "+x.coin+(x.side>0?" 多 ":" 空 ")+x.source+" · "+x.tags.join(" / "),"muted");
  }
  let poolDirty=false, poolUser=null;
  function renderPool(data){
    const box=$("poolOptions"), save=$("poolSave");
    if(!box || !data.universe) return;
    if(poolUser!==state.currentUser){
      poolUser=state.currentUser;
      poolDirty=false;
      $("poolNote").textContent="";
    }
    if(!poolDirty){
      box.replaceChildren();
      for(const coin of data.universe){
        const label=add(box,"label","");
        const check=document.createElement("input");
        check.type="checkbox";
        check.value=coin;
        check.checked=data.selected.includes(coin);
        check.onchange=()=>{poolDirty=true;save.disabled=false;$("poolNote").textContent="尚未保存";};
        label.append(check," "+coin);
      }
      save.disabled=true;
    }
    const all=Object.values(data.coins||{});
    const used=all.filter(r=>r.reserved||r.pos).length;
    const calls=all.reduce((n,r)=>n+(r.day===Math.floor(data.heartbeat/86400)?r.calls:0),0);
    const pnl=all.reduce((n,r)=>n+r.cash-400+(r.pos?r.pos.side*r.pos.qty*(r.price-r.pos.entry):0),0);
    $("poolMetrics").textContent="已选 "+data.selected.length+" 币 · AI 占用 "+used+"/3 仓 · 共享权益 "+
      (1200+pnl).toFixed(2)+" U · 今日审核 "+calls+"/36";
  }
  if($("poolSave")) $("poolSave").onclick=async()=>{
    const coins=Array.from($("poolOptions").querySelectorAll("input:checked"),c=>c.value);
    if(!coins.length){$("poolNote").textContent="至少选择一个币种，全部暂停请使用暂停新开仓";return;}
    const save=$("poolSave");
    save.disabled=true;
    try{
      await apiFetch("/api/admin/active-paper/pool",{method:"PUT",body:JSON.stringify({coins})});
      poolDirty=false;
      $("poolNote").textContent="已保存，下次扫描生效";
      await load();
    }catch(err){save.disabled=false;$("poolNote").textContent=err.message;}
  };
  let funnelRequest=0;
  function drawFunnel(root,data){
    const opened=root.querySelector("details")?.open;
    root.replaceChildren();
    if(!data.first){
      add(root,"p","此范围暂无新开仓扫描记录。完整漏斗从功能上线后开始采集，按 15 分钟收盘更新。","muted");
      return;
    }
    const c=data.counts;
    add(root,"div","本期首根 "+date(data.first)+" · 按币种和 15 分钟收盘去重，已有计划或持仓的复查不重复计入。","muted");
    const grid=add(root,"div","","funnelStages");
    for(const [key,label] of Object.entries({scans:"入场扫描",shapes:"原始形态",reviews:"请求 AI",approved:"批准",fills:"开仓成交"})){
      const box=add(grid,"section");
      add(box,"span",label,"muted");
      add(box,"b",String(c[key]||0));
      const bar=add(box,"progress");
      bar.max=c.scans;
      bar.value=c[key]||0;
      bar.setAttribute("aria-label",label+"占扫描次数");
    }
    const parts=(obj,labels)=>Object.entries(labels).map(([k,v])=>v+" "+(obj[k]||0)).join(" · ");
    if(c.missing) add(root,"div","另有 "+c.missing+" 条形态记录缺失或待同步，尚未计入方向复盘。","muted");
    add(root,"div","形态　"+parts(data.shapes,kinds));
    add(root,"div","审核　"+parts(data.decisions,{"标准仓":"标准仓","轻仓":"轻仓","等待":"等待","放弃":"放弃","审核异常":"异常"}));
    const rate=c.orders?((c.fills||0)/c.orders*100).toFixed(1)+"%":"—";
    add(root,"div","执行　提交 "+(c.orders||0)+" · 待入场或确认 "+(c.pending||0)+" · 委托成交率 "+rate+" · 已平仓 "+(c.closed||0));
    add(root,"div","账单　平仓净收益 "+(c.closed?fmt(data.net)+" U":"—")+" · 手续费 "+fmt(data.fees)+" U · 资金费 "+fmt(data.funding)+" U");
    add(root,"div","按原信号时间归集。费用含未平仓账单，平仓净收益已包含该笔已结费用。","muted");
    add(root,"div","未入场及受阻原因　"+(data.blocks.map(([label,n])=>label+" "+n).join(" · ")||"暂无"));
    add(root,"div","同一计划每种受阻原因只记一次，后续仍可能成交。","muted");
    if(!data.recent.length){
      add(root,"div","暂无可按方向复盘的未成交形态。","muted");
      return;
    }
    add(root,"strong","未成交形态的后续表现");
    const wrap=add(root,"div");
    wrap.style.overflowX="auto";
    const table=add(wrap,"table"),head=table.createTHead().insertRow(),body=table.createTBody();
    for(const label of ["原因","样本","1 小时","4 小时","12 小时"]) add(head,"th",label);
    for(const [label,g] of Object.entries(data.groups)){
      const tr=body.insertRow();
      add(tr,"td",label);
      add(tr,"td",String(g.n));
      for(const h of [1,4,12]){
        const a=g[h];
        add(tr,"td",a.n?pct(a.mean)+" · "+a.positive+"/"+a.n:"待结算");
      }
    }
    add(root,"div","从信号收盘价计算方向平均涨跌，做空取反。分数为有利数 / 已结算数。仅统计有方向的信号，等待与复测分开计算，未扣成本，不等同可实现利润。","muted");
    const detail=add(root,"details");
    detail.open=!!opened;
    add(detail,"summary","查看最近 "+data.recent.length+" 条未成交形态");
    for(const r of data.recent){
      const line=add(detail,"article");
      add(line,"b",date(r.at)+" · "+r.coin+" "+(r.side===1?"多":"空")+" · "+(kinds[r.kind]||r.kind)+" · "+r.reason);
      add(line,"div",horizons(r),"muted");
    }
  }
  async function refreshFunnel(universe){
    const root=$("funnelBody"),coin=$("funnelCoin"),days=$("funnelDays");
    if(!root || !universe) return;
    if(coin.options.length===1){
      for(const c of universe) coin.add(new Option(c,c));
      coin.onchange=days.onchange=()=>{root.textContent="正在更新…";refreshFunnel(universe);};
    }
    const req=++funnelRequest,user=state.currentUser;
    try{
      const data=await apiFetch("/api/admin/active-paper/funnel?"+new URLSearchParams({coin:coin.value,days:days.value}),{cache:"no-store"});
      if(req===funnelRequest && user===state.currentUser) drawFunnel(root,data);
    }catch(err){
      if(req===funnelRequest && user===state.currentUser) root.textContent="漏斗读取失败 · "+err.message;
    }
  }
  function render(data) {
    refreshFunnel(data.universe);
    renderPool(data);
    flows(data.flow);
    paused=data.paused;
    button.textContent=paused?"恢复新开仓":"暂停新开仓";
    button.disabled=false;
    cards.replaceChildren();
    log.replaceChildren();
    $("reviewScope").onclick=e=>{
      const active=e.target.closest("button[data-group]");
      if(!active) return;
      for(const choice of $("reviewScope").children) choice.setAttribute("aria-pressed",String(choice===active));
      review(data.review);
    };
    prior(data.review?.archive);
    review(data.review);
    if (!data.heartbeat) {
      status.textContent="等待后台首次扫描";
      return;
    }
    const stale=Date.now()/1000-data.heartbeat>180;
    const label=paused?"已暂停新开仓":data.mode!=="ready"?"模型未启用或不可用":"OKX 模拟盘 · 自动扫描";
    status.textContent=(stale?"后台更新延迟 · ":"")+label+" · "+data.provider+" · 心跳 "+date(data.heartbeat);
    const summary=data.path_summary;
    if(summary&&summary.n) add(cards,"div","完整行情样本 "+summary.n+" 笔 · MFE 中位 "+fmt(summary.mfe_pct)+"% · MAE 中位 "+fmt(summary.mae_pct)+"% · 捕获中位 "+(summary.capture_pct==null?"—":fmt(summary.capture_pct)+"%")+" · 价格收益中位 "+fmt(summary.realized_pct)+"% · 净收益中位 "+fmt(summary.net_pct)+"%","muted");
    for (const [coin,r] of Object.entries(data.coins)) {
      if(data.selected && !data.selected.includes(coin) && !r.reserved && !r.pos) continue;
      const box=add(cards,"section");
      const p=r.pos, q=r.plan;
      const equity=r.cash+(p?p.side*p.qty*(r.price-p.entry):0);
      const title=add(box,"strong",coin+" / USDT");
      add(title,"span",p?(p.side===1?"持多":"持空"):r.reserved?"委托锁定":q?"待入场":/普通策略|已有/.test(r.status)?"互斥":"观察池");
      const closed=data.events.filter(e=>e.coin===coin&&e.action==="已平仓"&&e.delta!=null);
      const wins=closed.filter(e=>e.delta>0).length;
      add(box,"div","累计盈亏 "+(equity-400).toFixed(2)+" U · 近期平仓 "+closed.length+" 笔"+
        (closed.length?" · 胜率 "+(100*wins/closed.length).toFixed(0)+"%":""),equity>=400?"gain":"loss");
      add(box,"div","累计手续费 "+fmt(r.fees??0)+" U · 资金费 "+fmt(r.funding??0)+" U","muted");
      add(box,"div",r.status+" · 今日调用 "+(r.day===Math.floor(data.heartbeat/86400)?r.calls:0)+"/"+(data.daily_limit||4));
      if(r.setup) add(box,"b",describe(r.setup));
      if(r.snapshot) context(box,r.snapshot);
      if(r.watch) add(box,"div","等待触及 "+fmt(r.watch.level)+(r.watch.side===1?" 后收回上方":" 后收回下方")+" · "+date(r.watch.expiry)+" 到期");
      if(p) {
        add(box,"div","入场 "+fmt(p.entry)+" · 余量 "+fmt(p.qty));
        add(box,"div","止损 "+fmt(p.stop)+" · "+(p.partial?"已减半":"T1 "+fmt(p.t1))+" · T2 "+fmt(p.t2));
        if(r.fill_diag) add(box,"div","委托 "+fmt(r.fill_diag.submit)+" · 成交 "+fmt(r.fill_diag.avg)+" · 滑点 "+fmt(r.fill_diag.slippage),"muted");
      } else if(q) {
        add(box,"div",paused||q.version!==data.version?"等待撤销":(q.side===1?"做多 ":"做空 ")+fmt(q.low)+" – "+fmt(q.high));
        add(box,"div",(q.entry==="LEVEL"?"关键位附近":"收盘价附近")+" · 止损距离 "+fmt(q.distance)+" · 到期 "+date(q.expiry));
        if(r.quote) add(box,"div","最近报价 买 "+fmt(r.quote.bid)+" / 卖 "+fmt(r.quote.ask)+(r.quote.in_range?" · 已在区间":" · 未到区间"),"muted");
      }
      if(r.path) add(box,"div","上笔 MFE "+fmt(r.path.mfe_pct)+"% · MAE "+fmt(r.path.mae_pct)+"% · 价格收益 "+fmt(r.path.realized_pct)+"% · 净收益 "+fmt(r.path.net_pct)+"%"+(r.path.path_complete?(" · 回吐 "+fmt(r.path.giveback_pct)+"%"):" · 行情补算中，不计入效率汇总"),"muted");
      if(r.reason && (p||q||r.watch||r.asked===r.last)) {
        add(box,"p",r.reason);
        add(box,"div","风险 · "+r.risk,"muted");
      }
      if(r.last) add(box,"small","检查至 "+date(r.last),"muted");
    }
    if(!data.events.length) add(log,"div","暂无模型信号或模拟成交");
    for (const e of data.events) {
      const line=add(log,"article");
      add(line,"b",date(e.at)+" · "+e.coin+" · "+e.action);
      if(e.tier) add(line,"small",(e.tier==="trial"?"轻仓":"标准仓")+(e.immediate?" · 即时委托":" · 延后委托"));
      if(e.setup) add(line,"div",describe(e.setup));
      add(line,"div",e.reason+(e.risk?" · "+e.risk:""));
      if(e.snapshot) {
        const detail=add(line,"details");
        add(detail,"summary","查看信号时的量价与持仓量");
        context(detail,e.snapshot);
      }
      if(e.plan) add(line,"small",(e.plan.tier==="trial"?"轻仓 · ":"")+e.model+" · "+fmt(e.plan.low)+" – "+fmt(e.plan.high));
      if(e.px) add(line,"small","委托价 "+fmt(Number(e.px))+(e.bid!=null?" · 买 "+fmt(e.bid)+" / 卖 "+fmt(e.ask):"")+(e.spread_bps!=null?" · 价差 "+fmt(e.spread_bps)+" bp":""));
      if(e.cancel_source||e.cancel_reason) add(line,"small","撤单代码 "+(e.cancel_source||"—")+(e.cancel_reason?" · "+e.cancel_reason:"")+(e.px!=null?" · 委托价 "+fmt(Number(e.px)):"")+(e.bid!=null?" · 买 "+fmt(e.bid)+" / 卖 "+fmt(e.ask):"")+(e.cancel_ms!=null?" · 耗时 "+e.cancel_ms+" ms":"")+(e.fill_sz!=null?" · 成交量 "+e.fill_sz:""));
      if(e.entry) add(line,"small","入场 "+fmt(e.entry)+" · 数量 "+fmt(e.qty));
      if(e.price) add(line,"small","退出 "+fmt(e.price)+" · 净盈亏 "+e.pnl.toFixed(3)+" U");
      if(e.delta!=null) add(line,"small",(e.fill&&Number(e.contracts)?e.contracts+" 张 @ "+e.fill+" · ":"")+fmt(e.delta)+" U");
      if(e.mfe_pct!=null) add(line,"small","MFE "+fmt(e.mfe_pct)+"% · MAE "+fmt(e.mae_pct)+"% · 价格收益 "+fmt(e.realized_pct)+"% · 净收益 "+fmt(e.net_pct)+"%"+(e.path_complete?(" · 捕获 "+(e.capture_pct==null?"—":fmt(e.capture_pct)+"%")+" · 回吐 "+fmt(e.giveback_pct)+"%"):" · 行情不完整，不计入效率汇总")+(e.slippage!=null?" · 开仓滑点 "+fmt(e.slippage):""));
    }
  }
  async function load(change=false) {
    const user=state.currentUser;
    if(user?.role!=="admin" || !user.is_legacy_owner || busy) return;
    busy=true;
    try {
      const data=await apiFetch("/api/admin/active-paper",change?
        {method:"POST",body:JSON.stringify({paused:!paused})}:{cache:"no-store"});
      if(state.currentUser===user) render(data);
    } catch(err) {
      if(state.currentUser===user) status.textContent="更新失败 · "+err.message;
    } finally { busy=false; }
  }
  button.onclick=()=>load(true);
  $("activeRefresh").onclick=()=>load();
  $("refreshD5").addEventListener("click",()=>load());
  setInterval(()=>{if(state.activeView==="ai"&&!document.hidden) load();},45000);
})();
