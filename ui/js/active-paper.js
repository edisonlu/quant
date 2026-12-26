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
  const riskForm=$("riskForm");
  let riskDirty=false;
  if(riskForm){
    riskForm.oninput=()=>{riskDirty=true;riskForm.querySelector("button").disabled=false;$("riskNote").textContent="待保存";};
    riskForm.onsubmit=async e=>{
      e.preventDefault();
      const cfg=Object.fromEntries([...new FormData(riskForm)].map(([k,v])=>[k,Number(v)]));
      const save=riskForm.querySelector("button");
      save.disabled=true;
      try {
        await apiFetch("/api/admin/active-paper/risk",{method:"PUT",body:JSON.stringify(cfg)});
        riskDirty=false;$("riskNote").textContent="已保存，仅新仓使用";load();
      } catch(err){save.disabled=false;$("riskNote").textContent=err.message;}
    };
  }
  function riskView(data){
    if(!riskForm || !data.risk_config) return;
    if(!riskDirty) for(const [k,v] of Object.entries(data.risk_config)) riskForm.elements.namedItem(k).value=v;
    const f=data.funds||{};
    $("riskLive").textContent=f.at?"USDT 权益 "+money0(f.equity)+" · AI 预算 "+money0(f.budget)+" U · 已预留风险 "+money0(f.used)+" / "+money0(f.limit)+" U · "+clock(f.at)+" 更新":"等待模拟账户同步";
  }
  function exitComparison(data) {
    const root=$("exitCompare");
    if(!root) return;
    root.replaceChildren();
    if(!data){add(root,"p","退出对照正在同步，原成交不受影响。");return;}
    const pairs=data.pairs||[], closed=pairs.filter(p=>p.sim!=null);
    add(root,"h3","V4 模拟成交 / V3 影子对照");
    add(root,"p","已配对 "+closed.length+" 笔 · 等待 "+pairs.filter(p=>!p.excluded&&p.sim==null).length+" 笔 · 排除 "+pairs.filter(p=>p.excluded).length+" 笔");
    if(closed.length){
      const totals=k=>closed.reduce((a,p)=>a+p[k],0);
      add(root,"b","V4 "+money(totals("actual_ex"))+" · V3 "+money(totals("sim"))+" · 差额 "+money(totals("actual_ex")-totals("sim")));
      add(root,"p","V4 含资金费实收 "+money(totals("actual")));
    }
    add(root,"small","只比较新 V4 仓。无干预沿用实际成交，有干预按分钟线估算 V3。两组比较均扣手续费、不计资金费。","muted");
    const records=add(root,"details");
    add(records,"summary","V4 配对明细");
    for(const r of pairs.slice(-30).reverse()) add(records,"p",r.coin+" · "+date(r.signal)+" · "+(r.excluded||
      (r.sim!=null?"V4 "+money(r.actual_ex)+" / V3 "+money(r.sim):r.error?"行情待补":r.closed?"V3 跟踪中":"持仓中")));
    add(root,"h4","旧仓对照 · A 实际 / B 保本 / C 动态");
    const stale=Date.now()/1000-data.asof>360;
    add(root,"small",(stale?"更新延迟 · ":"")+"更新 "+date(data.asof)+" · 旧仓对照仅做模拟",stale?"warn-txt":"muted");
    const names={A:"A 实际",B:"B 保本",C:"C 动态"};
    for(const [key,title] of [["forward","旧版验证"],["history","历史回放（不计入新样本）"]]){
      const group=data.groups[key];
      add(root,"h4",title+" · 已配对 "+group.n+" 笔");
      if(!group.n) continue;
      const grid=add(root,"div","","diag-grid");
      for(const h of ["退出方案","净收益","平仓最大回撤"]) add(grid,"strong",h);
      for(const k of ["A","B","C"]){
        const v=group.stats[k];
        add(grid,"span",names[k]);
        add(grid,"b",money(v.net),tone(v.net));
        add(grid,"span",money0(v.dd)+" U");
      }
      const info=add(root,"details");
      add(info,"summary","平均盈亏与提前退出影响");
      for(const k of ["A","B","C"]){
        const v=group.stats[k];
        add(info,"p",names[k]+" · 平均盈利 "+money(v.win)+" / 平均亏损 "+money(v.loss)+
          (k==="A"?"":" · 比 A "+money(v.net-group.stats.A.net)+" · 避免 1R 转亏 "+v.saved+" 笔 · 少赚 "+v.missed+" 笔"));
      }
    }
    if(data.pending) add(root,"p",data.pending+" 笔路径或账单待补，不参与统计。","warn-txt");
    const list=add(root,"details");
    add(list,"summary","逐笔触发记录 · 最近 "+data.rows.length+" 笔");
    for(const r of data.rows){
      add(list,"h4",r.coin+" · "+date(r.signal)+(r.signal<data.since?" · 历史":" · 新样本"));
      if(r.error){add(list,"p","等待数据补齐");continue;}
      add(list,"p","最高 "+r.peak+"R · "+(r.closed?"A "+money(r.A)+" / B "+money(r.B)+" / C "+money(r.C):"持仓中，等待 A 平仓"));
      for(const k of ["B","C"]) for(const [at,part,px,why] of r.actions[k])
        add(list,"div",k+" · "+date(at)+" · "+why+" · "+(part===1?"退出剩余":"减半")+" @ "+fmt(px));
      if(r.gaps) add(list,"small",r.checks+" 次检查中 "+r.gaps+" 次数据不全，缺失条件未投票。","muted");
    }
    add(root,"p","以成交均价到初始止损的距离为 1R。达到 1R 后 B 从下一分钟保护成本。C 每 5 分钟检查资金、结构和大盘，两项触发减半并保护成本，三项退出。","muted");
    add(root,"p","B/C 按模拟盘完整分钟线估算，跳过入场和最终平仓所在分钟。提前退出计手续费及 0.03% 滑点，剩余部分按比例沿用实际成交和资金费。","muted");
  }

  function diagnostics(data){
    exitComparison(data.exit_compare);
    const c=data.compare||{}, root=$("riskCompare"), quality=$("aiDecisionQuality");
    root.replaceChildren();
    add(root,"div","已配对 "+(c.n||0)+" 笔 · 等待结算 "+(c.pending||0)+" · 路径不明排除 "+(c.invalid||0),"muted");
    function grid(parent,headers){
      const g=add(parent,"div","","diag-grid");
      for(const h of headers) add(g,"strong",h);
      return g;
    }
    if(c.n){
      const g=grid(root,["退出规则","净收益 U","平仓回撤 U"]);
      for(const [name,net,dd] of [["V2 回放",c.v2,c.v2_dd],["V3 模拟",c.v3,c.v3_dd]]){
        add(g,"span",name);
        add(g,"b",money(net),tone(net));
        add(g,"span",money0(dd));
      }
      add(root,"div","V3 净收益增量 "+money(c.v3-c.v2)+" U · V3 含资金费实收 "+money(c.actual)+" U");
      add(root,"div","V2 止损后 12 小时回到入场价 "+c.stop.join("/")+" · 止盈后达到 4R "+c.tp.join("/"),"muted");
    }else add(root,"p","还没有配对完成的交易。V3 新仓与对应的 V2 回放都结束后，才会显示收益和回撤差异。");
    add(root,"small","同一入场、相同数量，比较时不含资金费。V2 按模拟盘分钟线估算，计入双边手续费和一次滑点。","muted");
    quality.replaceChildren();
    add(quality,"h3","AI 决策质量 · 近 30 天");
    const groups=data.review?.groups?.all;
    if(!groups){add(quality,"span","候选信号复盘暂不可用。","muted");return;}
    const g=grid(quality,["判断","4 小时","12 小时"]);
    for(const [key,label] of Object.entries({pass:"通过",wait:"等待",skip:"放弃",filter:"程序过滤"})){
      const item=groups[key];
      add(g,"span",label);
      for(const h of [4,12]){
        const v=item[h];
        add(g,"span",v.n?pct(v.mean)+" · "+v.n+" 笔":"—",v.n?tone(v.mean):"");
      }
    }
    add(quality,"small","按信号方向统计平均涨跌幅和到期样本数，未扣成本。逐笔原因见独立交易员的信号分析。","muted");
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
    riskView(data);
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

    $("poolMetrics").textContent="已选 "+data.selected.length+" 币 · AI 占用 "+used+" 仓 · 今日审核 "+calls+"/36";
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
  const money=x=>x==null||Number.isNaN(Number(x))?"—":(x>0?"+":"")+Number(x).toFixed(2)+" U";
  const money0=x=>x==null||Number.isNaN(Number(x))?"—":Number(x).toFixed(2);
  // 资金费与手续费常小于 0.01 U，两位小数会全部显示为 0.00
  const moneyFine=x=>{
    if(x==null||Number.isNaN(Number(x))) return "—";
    const n=Number(x), digits=Math.abs(n)>=1?2:(Math.abs(n)>0?4:2);
    return (n>0?"+":"")+n.toFixed(digits)+" U";
  };
  const usd=x=>x==null||Number.isNaN(Number(x))?"—":Number(x).toFixed(5);
  const tone=x=>x>0?"gain":x<0?"loss":"";
  const signedPct=x=>x==null||Number.isNaN(Number(x))?"—":(x>0?"+":"")+Number(x).toFixed(2)+"%";
  const holdText=sec=>{
    if(sec==null||sec<0) return "—";
    const h=Math.floor(sec/3600), m=Math.floor((sec%3600)/60);
    return h?h+"小时"+m+"分钟":m+"分钟";
  };
  const clock=x=>{
    if(x==null) return "—";
    const at=new Date(x*1000), now=new Date();
    const hm=at.toLocaleTimeString("zh-CN",{hour12:false});
    return at.toDateString()===now.toDateString()?hm:(at.getMonth()+1)+"/"+at.getDate()+" "+hm.slice(0,5);
  };
  const since=x=>{
    if(x==null) return "";
    const s=Math.max(0,Math.round(Date.now()/1000-x));
    return s<90?"刚刚":s<3600?Math.round(s/60)+" 分钟前":s<86400?Math.round(s/3600)+" 小时前":Math.round(s/86400)+" 天前";
  };
  // Breakpoint drives a distinct mobile information architecture, not a squeezed desktop one.
  const layoutMode=()=>window.innerWidth<768?"mobile":window.innerWidth<1180?"tablet":"wide";
  let layoutNow=layoutMode();
  let feedExpanded=false;
  let monitorFilter="all", openCoin=null, lastData=null;
  let traderPane="overview";
  let tradeFilter={coin:"", side:"", pnl:"", kind:""};
  function coinState(coin,r,data){
    if(/警告|待核对|失败/.test(r.status||"")) return ["异常",0];
    if(r.pos) return [r.pos.side===1?"持多":"持空",1];
    if(r.reserved) return ["委托确认中",2];
    if(r.plan) return ["待入场",3];
    if(r.watch) return ["等待复测",4];
    if(/普通策略|已有/.test(r.status||"")) return ["互斥",6];
    if(data.selected && !data.selected.includes(coin)) return ["停用",7];
    if(/价差|成交额|受限|停用/.test(r.status||"")) return ["受限",7];
    return ["观察中",5];
  }
  // Price source + age come from the reader (web/active_overview.price_view): a stale quote is
  // never presented as the latest price.
  function displayPrice(r){
    const view=r.price_view||{};
    const q=r.quote||{};
    if(view.source==="quote") return {px:r.pos?r.price:(q.px??q.last??q.ask??q.bid), kind:view.label||"盘口价", view};
    if(view.source==="mark"&&r.price!=null) return {px:r.price, kind:view.label||"标记价", view};
    if(r.price!=null) return {px:r.price, kind:view.label||"最近价", view};
    if(r.snapshot?.close!=null) return {px:r.snapshot.close, kind:"扫描收盘价", view};
    return {px:null, kind:view.label||"暂无价格", view};
  }
  function priceMeta(r){
    const view=(r.price_view||{});
    const stamp=view.at?clock(view.at):"";
    return (view.source===null?view.note||"等待首份行情":[view.note,stamp].filter(Boolean).join(" · "));
  }
  function entryGap(r){
    const q=r.quote, p=r.plan;
    if(!q||!p) return null;
    const px=p.side===1?q.ask:q.bid;
    if(px==null) return null;
    if(px>=p.low && px<=p.high) return 0;
    const edge=px<p.low?p.low:p.high;
    return (edge-px)/px*100;
  }
  function openDrawer(kind){
    const drawer=$(kind==="settings"?"aiSettingsDrawer":"aiCoinDrawer");
    const back=$(kind==="settings"?"aiSettingsBackdrop":"aiCoinBackdrop");
    drawer?.classList.add("open");
    back?.classList.add("show");
  }
  function closeDrawer(kind){
    const drawer=$(kind==="settings"?"aiSettingsDrawer":"aiCoinDrawer");
    const back=$(kind==="settings"?"aiSettingsBackdrop":"aiCoinBackdrop");
    drawer?.classList.remove("open");
    back?.classList.remove("show");
    if(kind!=="settings") openCoin=null;
  }
  function fact(parent,label,value,cls=""){
    const cell=add(parent,"div","","ai-fact");
    add(cell,"dt",label);
    add(cell,"dd",value,cls);
    return cell;
  }
  const distPct=(value,base)=>base==null||value==null||!base?"":((value/base-1)*100);
  // Ticks and labels share one price order, so a short's stop/targets line up with their marks.
  function priceRail(parent,p,price,reduced){
    const points=[
      {label:"止损", value:p.stop, cls:"stop"},
      {label:"入场", value:p.entry, cls:"entry"},
      {label:"现价", value:price, cls:"mark"},
      {label:"第一止盈", value:p.t1, cls:"tp"},
      {label:"第二止盈", value:p.t2, cls:"tp"},
    ].filter(x=>x.value!=null);
    if(points.length<2) return;
    const sorted=[...points].sort((a,b)=>a.value-b.value);
    const lo=sorted[0].value, hi=sorted[sorted.length-1].value, span=hi-lo||1;
    const root=add(parent,"section","","ai-rail");
    add(root,"div","关键价位 · 蓝点为标记价","ai-rail-head");
    const bar=add(root,"div","","ai-bar");
    if(p.entry!=null && price!=null){
      const fill=add(bar,"b","",(p.side===1)===((price>=p.entry))?"gain":"loss");
      const a=(Math.min(p.entry,price)-lo)/span*100, b=(Math.max(p.entry,price)-lo)/span*100;
      fill.style.left=a+"%";
      fill.style.width=Math.max(0,b-a)+"%";
    }
    const legend=add(root,"dl","","ai-levels");
    for(const point of sorted){
      const mark=add(bar,"i","",point.cls);
      mark.style.left=((point.value-lo)/span*100)+"%";
      mark.title=point.label+" "+fmt(point.value);
      // Current price is already shown above. Keep four ordered, non-overlapping labels.
      if(point.cls!=="mark"){
        const label=fact(legend,point.label,fmt(point.value),point.cls);
        label.style.setProperty("--level",mark.style.left);
      }
    }
  }
  // One asset strip: dividers and whitespace instead of five separate grey cards.
  function renderAssets(data){
    const box=$("aiKpis"), o=data.overview||{};
    box.replaceChildren();
    const parts=o.realized_today_parts||{};
    const used=o.occupied??o.positions??0;
    const equity=(o.equity==null?"—":money0(o.equity))+" U";
    if(layoutNow==="mobile"){
      const main=add(box,"div","","ai-assets-main");
      const hero=add(main,"div","","ai-asset-hero");
      add(hero,"span",o.dynamic?"AI 分配权益":"策略权益");
      add(hero,"b",equity);
      add(hero,"small",o.dynamic?"累计净盈亏 "+money(o.cumulative)+" U":"初始 "+money0(o.budget)+" U");
      const line=add(main,"div","","ai-asset-inline");
      for(const [label,value,cls] of [
        ["今日已实现", money(o.realized_today), tone(o.realized_today)],
        ["持仓浮盈", money(o.floating), tone(o.floating)],
        ["持仓", o.dynamic?used+" 仓":used+"/"+(o.slots||3), ""],
      ]){
        const cell=add(line,"div","","ai-asset-cell");
        add(cell,"span",label);
        add(cell,"b",value,cls);
      }
      add(main,"small","已平仓 "+(parts.n_closed||0)+" · 平仓成交 "+(parts.n_exits||0)+" · 资金费 "+(parts.n_funding||0)+" · 待入场 "+(o.pending||0),"ai-assets-note");
    } else {
      const items=[
        [o.dynamic?"AI 分配权益":"策略权益", equity, o.dynamic?"累计净盈亏 "+money(o.cumulative)+" U":"初始 "+money0(o.budget)+" U", "", "hero"],
        ["持仓浮盈", money(o.floating), (o.positions||0)+" 个持仓 · 待入场 "+(o.pending||0), tone(o.floating), ""],
        ["今日已实现", money(o.realized_today), "已平仓 "+(parts.n_closed||0)+" · 平仓成交 "+(parts.n_exits||0)+" · 资金费 "+(parts.n_funding||0), tone(o.realized_today), ""],
        ["累计净盈亏", money(o.cumulative), "含手续费与资金费", tone(o.cumulative), ""],
        ["仓位占用", o.dynamic?used+" 仓":used+" / "+(o.slots||3), "待入场 "+(o.pending||0), "", ""],
      ];
      for(const [label,value,sub,cls,extra] of items){
        const cell=add(box,"section","","ai-asset "+extra);
        add(cell,"span",label);
        add(cell,"b",value,cls);
        add(cell,"small",sub);
      }
    }
    const notes=[];
    if(o.realized_today_note) box.title=o.realized_today_note;

    if(o.history_partial) notes.push("事件窗口已满，今日盈亏与费用只覆盖仍保留的记录。");
    if(notes.length) add(box,"p",notes.join(" "),"ai-assets-note");
  }
  function protection(r){
    const st=r.status||"";
    if(/未确认交易所止损/.test(st)) return ["止损单未确认","loss"];
    if(/未确认止盈/.test(st)) return ["止盈单未确认","warn"];
    if(/已挂保护/.test(st)) return ["保护单已挂","ok"];
    if(/待核对/.test(st)) return ["订单待核对","warn"];
    if(/查询失败/.test(st)) return ["账户查询异常","loss"];
    if(!st) return null;
    if(/等待平仓对账|等待 OKX 确认|等待入场|持仓管理|等待下轮扫描/.test(st)) return null;
    return [st,""];
  }
  function renderPositions(data){
    const root=$("aiPositions");
    if(root.contains(document.activeElement)) root.dataset.focusCoin=document.activeElement.dataset.coin||"";
    root.replaceChildren();
    const rows=Object.entries(data.coins).filter(([,r])=>r.pos);
    const title=add(root,"h3","当前持仓");
    add(title,"small",rows.length+" 笔");
    if(rows.length){
      const alerts=rows.filter(([,r])=>r.alert).length;
      if(alerts) add(title,"span",alerts+" 笔需要核对","ai-chip loss");
      add(title,"small","点选持仓查看详情","hold-hint");
    }
    if(!rows.length){
      add(root,"div",data.paused?"当前空仓，已暂停新开仓。":"当前空仓，暂无持仓盈亏。","ai-empty");
      return;
    }
    rows.sort((a,b)=>Number(!!b[1].alert)-Number(!!a[1].alert));
    const list=add(root,"div","","hold-list");
    const labels=["合约 / 持仓时长","本笔盈亏","浮动盈亏","标记价 / 均价","剩余数量","止损 / 两档止盈","保护状态","开仓依据",""];
    const head=add(list,"div","","hold-line hold-labels");
    head.setAttribute("aria-hidden","true");
    labels.forEach(label=>add(head,"span",label));
    const focused=root.dataset.focusCoin;
    for(const [coin,r] of rows){
      const p=r.pos,t=r.trade||{},pnl=r.trade_pnl||{};
      const row=add(list,"button","","hold-line hold-row"+(r.alert?" warning":""));
      row.type="button";
      row.dataset.coin=coin;
      row.setAttribute("aria-label",[coin,p.side===1?"多单":"空单","本笔盈亏 "+money(pnl.combined),"浮盈 "+money(pnl.floating),r.status,"查看持仓详情"].join("，"));
      row.setAttribute("aria-haspopup","dialog");
      row.onclick=()=>showCoin(coin,data);
      const cell=(key,main,sub,style="")=>{
        const wrap=add(row,"span","","hold-"+key);
        const b=add(wrap,"b",main,style);
        if(sub) add(wrap,"small",sub);
        return b;
      };
      const name=cell("name",coin,t.opened_at?holdText(data.heartbeat-t.opened_at):"—");
      add(name,"span",p.side===1?"多":"空","ai-side "+(p.side===1?"long":"short"));
      cell("net",money(pnl.combined),signedPct(pnl.pct),tone(pnl.combined));
      cell("float",money(pnl.floating),"已实现 "+money(pnl.realized),tone(pnl.floating));
      cell("price",fmt(r.price),fmt(p.entry));
      const reduced=t.reduced_pct>0;
      cell("size",fmt(p.qty)+" "+coin,reduced?"已减仓 "+Number(t.reduced_pct.toFixed(1))+"%":t.tier==="trial"?"轻仓":"标准仓");
      cell("levels",fmt(p.stop),fmt(p.t1)+" / "+fmt(p.t2));
      const prot=protection(r)||["待确认","warn"];
      cell("protect",prot[0],"","ai-chip "+(prot[1]||""));
      const why=t.entry_reason||"暂无开仓说明";
      cell("why",kinds[r.setup?.kind]||"开仓理由",why).parentNode.title=why;
      add(row,"span","›","hold-next");
      if(focused===coin) row.focus({preventScroll:true});
    }
    delete root.dataset.focusCoin;
  }
  function positionDetails(grid,coin,r,data){
      const p=r.pos, t=r.trade||{}, pnl=r.trade_pnl||{}, cost=t.cost||{};
      const side=p.side===1?"多":"空";
      const reduced=t.reduced_pct ?? 0;
      const card=add(grid,"article","", "ai-pos "+(p.side===1?"long":"short"));
      const head=add(card,"header","","ai-pos-head");
      const id=add(head,"div","","ai-pos-id");
      add(id,"strong",coin+" / USDT");
      add(id,"span", side, "ai-side "+(p.side===1?"long":"short"));
      add(id,"span", t.tier==="trial"?"轻仓":"标准仓", "ai-chip");
      if(reduced>0) add(id,"span","已减仓 "+Number(reduced.toFixed(1))+"%","ai-chip reduce");
      const prot=protection(r);
      if(prot) add(id,"span", prot[0], "ai-chip "+(prot[1]||""));
      const body=add(card,"div","","ai-pos-body");
      const summary=add(body,"section","","ai-pos-summary");
      const main=add(summary,"div","","ai-pos-pnl");
      add(main,"span","本笔盈亏","ai-label");
      add(main,"b", money(pnl.combined), tone(pnl.combined));
      add(main,"i", signedPct(pnl.pct), tone(pnl.pct));
      const split=add(summary,"dl","","ai-pnl-split");
      fact(split,"已实现",money(pnl.realized),tone(pnl.realized));
      fact(split,"未实现",money(pnl.floating),tone(pnl.floating));
      fact(split,"本笔费用",moneyFine(cost.total),tone(cost.total));
      const facts=add(body,"dl","","ai-facts");
      fact(facts,"开仓均价",fmt(p.entry));
      fact(facts,"标记价",fmt(r.price));
      fact(facts,"剩余数量",fmt(p.qty)+" "+coin,"neutral");
      fact(facts,"持仓时长",t.opened_at?holdText(data.heartbeat-t.opened_at):"—");
      fact(facts,"入场依据",r.setup?describe(r.setup).split(" · ")[0]:"—");
      fact(facts,"持仓市值",r.price==null?"—":money0(p.qty*r.price)+" U");
      priceRail(body,p,r.price,reduced>0);
      const notes=add(body,"section","","ai-pos-notes");
      const reason=add(notes,"div","","ai-note");
      add(reason,"span","AI 开仓理由"+(t.entry_reason_at?" · 判断于 "+clock(t.entry_reason_at):""));
      add(reason,"p",t.entry_reason||"开仓理由未保留在当前事件窗口");
      const riskText=t.entry_risk||r.risk;
      if(riskText){
        const risk=add(notes,"div","","ai-note risk");
        add(risk,"span","风险提示");
        add(risk,"p",riskText);
      }
      const foot=add(body,"footer","","ai-pos-foot");
      const fee=t.cost==null?"本笔费用未保留在当前事件窗口":
        "本笔手续费 "+moneyFine(cost.fees||0)+" · 资金费 "+moneyFine(cost.funding||0)
        +(cost.window_partial?"（事件窗口内）":"");
      add(foot,"span",fee,"muted");
  }
  function renderPending(data){
    const root=$("aiPending");
    root.replaceChildren();
    const rows=Object.entries(data.coins).filter(([,r])=>r.plan && !r.pos);
    root.hidden=!rows.length;
    if(!rows.length) return;
    const title=add(root,"h3","待入场计划");
    add(title,"small", rows.length+" 个 · 计划期内每 30 秒复查报价");
    const list=add(root,"div","","ai-pending");
    for(const [coin,r] of rows){
      const q=r.plan, quote=r.quote||{}, view=r.price_view||{};
      const card=add(list,"article");
      const head=add(card,"header","","ai-plan-head");
      const id=add(head,"div","","ai-pos-id");
      add(id,"strong",coin+" / USDT");
      add(id,"span", q.side===1?"多":"空", "ai-side "+(q.side===1?"long":"short"));
      add(id,"span", q.tier==="trial"?"轻仓":"标准仓", "ai-chip");
      add(head,"span","剩余 "+holdText(q.expiry-data.heartbeat),"ai-plan-eta");
      const facts=add(card,"dl","","ai-facts");
      fact(facts,q.side===1?"当前卖一":"当前买一",fmt(q.side===1?quote.ask:quote.bid));
      fact(facts,"入场区间",fmt(q.low)+" – "+fmt(q.high));
      const gap=entryGap(r);
      fact(facts,"距离入场",gap==null?"—":(gap===0?"已在区间":gap.toFixed(2)+"%"),gap===0?"gain":"");
      fact(facts,"报价复查",view.note?view.note+" · "+(since(r.quote_at)||""):"每 30 秒");
      if(r.reason) add(card,"p",r.reason,"ai-plan-reason");
      const foot=add(card,"footer","","ai-plan-foot");
      add(foot,"span",(r.status||"等待入场")+(r.quote_at?" · 最近报价 "+clock(r.quote_at):""),"muted");
      const more=add(foot,"button","查看计划详情","btn btn-sm ai-btn-ghost");
      more.type="button";
      more.onclick=()=>showCoin(coin,data);
    }
  }
  // 最近判断优先取币种当前形态，其次取该币种最新一条 AI 决策/成交
  function lastDecision(data,coin){
    const fallback={approve:"AI 批准入场",wait:"AI 等待复测",skip:"AI 放弃信号",order:"提交委托",
      fill:"开仓成交",close:"平仓成交",closed:"平仓结算",cancel:"撤单",reject:"下单被拒",
      expire:"计划撤销",alert:"保护单告警",funding:"资金费结算"};
    for(const entry of data.activity?.entries||[]){
      if(entry.coin!==coin||!fallback[entry.kind]) continue;
      return [entry.label||fallback[entry.kind],entry.setup].filter(Boolean).join(" · ");
    }
    return null;
  }
  function detailRow(tr,open){
    tr.tabIndex=0;
    tr.onclick=open;
    tr.onkeydown=e=>{
      if(e.key==="Enter"||e.key===" "){e.preventDefault();open();}
    };
  }
  function renderMonitor(data){
    const root=$("aiMonitor");
    const compact=layoutNow==="wide";
    const target=compact?document.querySelector("#aiPaneOverview .ai-col-main"):$("aiPaneOverview");
    if(root.parentElement!==target) target.append(root);
    root.replaceChildren();
    const title=add(root,"h3","币种监控");
    add(title,"small","累计盈亏含持仓浮盈");
    const bar=add(root,"div","","ai-seg");
    add(bar,"span","筛选","ai-seg-label");
    for(const [key,label] of [["all","全部"],["pos","持仓"],["plan","待入场"],["watch","观察中"],["block","受限"]]){
      const btn=add(bar,"button",label);
      btn.type="button";
      btn.setAttribute("aria-pressed", String(monitorFilter===key));
      btn.onclick=()=>{monitorFilter=key; renderMonitor(data);};
    }
    const wrap=add(root,"div","","ai-table-wrap");
    const table=add(wrap,"table","","ai-table");
    const head=table.createTHead().insertRow();
    for(const [label,num] of [["币种"],["价格 / 来源",1],["交易状态"],["最近判断"],["今日调用",1],["累计盈亏",1],["当前原因"]]){
      const th=add(head,"th",label);
      if(num) th.className="num";
    }
    const body=table.createTBody();
    const rows=Object.entries(data.coins).map(([coin,row])=>({coin,row,state:coinState(coin,row,data)}))
      .filter(x=>{
        if(monitorFilter==="pos") return !!x.row.pos;
        if(monitorFilter==="plan") return !!x.row.plan && !x.row.pos;
        if(monitorFilter==="watch") return x.state[1]>=4 && x.state[1]<=5;
        if(monitorFilter==="block") return x.state[1]>=6;
        return true;
      })
      .sort((a,b)=>a.state[1]-b.state[1] || a.coin.localeCompare(b.coin));
    const cell=(tr,label,value,cls)=>{
      const td=add(tr,"td",value,cls);
      td.dataset.label=label;
      return td;
    };
    for(const {coin,row,state} of rows){
      const tr=body.insertRow();
      const px=displayPrice(row);
      cell(tr,"币种",coin,"ai-cell-coin");
      const pxCell=cell(tr,"价格",fmt(px.px),"num");
      add(pxCell,"small",(px.view.source===null?px.kind:[px.view.label||px.kind,px.view.at?clock(px.view.at)+" 更新":""].filter(Boolean).join(" · ")),"ai-cell-sub");
      const st=cell(tr,"状态","");
      add(st,"span", state[0], "ai-chip"+(row.pos?(row.pos.side===1?" long":" short"):""));
      cell(tr,"最近判断",row.setup?describe(row.setup):(lastDecision(data,coin)||"—"));
      cell(tr,"今日调用",String(row.day===Math.floor(data.heartbeat/86400)?row.calls:0),"num");
      cell(tr,"累计盈亏",money(row.coin_pnl),"num "+tone(row.coin_pnl));
      cell(tr,"当前原因",row.status||"—","ai-cell-reason");
      detailRow(tr,()=>showCoin(coin,data));
    }
    if(!rows.length) add(root,"div","当前筛选下没有币种。","ai-empty");
  }
  function showCoin(coin,data=lastData){
    if(!data) return;
    const sameCoin=openCoin===coin;
    openCoin=coin;
    const r=data.coins[coin]||{}, view=r.price_view||{}, px=displayPrice(r);
    $("aiCoinTitle").textContent=coin+" / USDT";
    $("aiCoinSub").textContent=[r.status,px.kind].filter(Boolean).join(" · ");
    const body=$("aiCoinBody");
    const scroll=sameCoin?body.scrollTop:0;
    body.replaceChildren();
    if(r.pos) positionDetails(body,coin,r,data);
    else {
      const line=add(body,"div","","ai-drawer-price");
      add(line,"b",fmt(px.px));
      add(line,"span",priceMeta(r),"muted");
    }
    if(r.trade?.leverage) add(body,"p",(r.trade.version||"V3")+" · 逐仓 "+r.trade.leverage+"× · 初始计划风险 "+money0(r.trade.risk)+" U · "+["等待第一档","已减第一档","趋势跟踪"][r.trade.stage]);
    if(r.alert) add(body,"div",r.alert.label+" · "+r.alert.detail,"ai-alert-note");
    if(r.setup) add(body,"div",describe(r.setup));
    if(r.snapshot) context(body,r.snapshot);
    if(!r.pos && r.trade?.entry_reason){
      add(body,"strong","开仓理由"+(r.trade.entry_reason_at?" · "+date(r.trade.entry_reason_at):""));
      add(body,"p",r.trade.entry_reason);
    }
    if(!r.pos && r.trade?.cost){
      add(body,"div","本笔手续费 "+moneyFine(r.trade.cost.fees)+" · 资金费 "+moneyFine(r.trade.cost.funding)+" · 合计 "+moneyFine(r.trade.cost.total)+(r.trade.cost.window_partial?"（事件窗口内）":""));
    }
    if(r.reason && !r.pos){
      add(body,"strong","最近判断");
      add(body,"p",r.reason);
      if(r.risk) add(body,"div","风险 · "+r.risk,"muted");
    }
    if(r.plan) add(body,"div","计划 "+fmt(r.plan.low)+" – "+fmt(r.plan.high)+" · 到期 "+date(r.plan.expiry));
    if(r.quote) add(body,"div","盘口 买 "+fmt(r.quote.bid)+" / 卖 "+fmt(r.quote.ask)+(r.quote.in_range?" · 已在区间":" · 未到区间")+(r.quote_at?" · 抓取于 "+clock(r.quote_at):""));
    if(r.fill_diag) add(body,"div","委托 "+fmt(r.fill_diag.submit)+" · 成交 "+fmt(r.fill_diag.avg)+" · 滑点 "+fmt(r.fill_diag.slippage));
    if(r.path) add(body,"div","上笔 MFE "+fmt(r.path.mfe_pct)+"% · MAE "+fmt(r.path.mae_pct)+"% · 价格收益 "+fmt(r.path.realized_pct)+"% · 净收益 "+fmt(r.path.net_pct)+"%");
    add(body,"div","该币种累计手续费 "+fmt(r.fees??0)+" U · 资金费 "+fmt(r.funding??0)+" U · 累计盈亏 "+money(r.coin_pnl),"muted");
    const recent=(data.activity?.entries||[]).filter(e=>e.coin===coin).slice(0,12);
    add(body,"strong","最近记录");
    if(!recent.length) add(body,"div","事件窗口内暂无该币种记录","muted");
    for(const e of recent) add(body,"div",clock(e.at)+" · "+(e.label||"")+" · "+(e.title||""),"muted");
    openDrawer("coin");
    body.scrollTop=scroll;
  }
  function showPane(name){
    traderPane=name;
    for(const btn of $("aiTraderTabs")?.querySelectorAll("button")||[]){
      const on=btn.dataset.aiPane===name;
      btn.setAttribute("aria-pressed", String(on));
      btn.classList.toggle("active", on);
    }
    $("aiPaneOverview").hidden = name!=="overview";
    $("aiPaneRecords").hidden = name!=="records";
    $("aiPaneAnalysis").hidden = name!=="analysis";
  }
  function renderRecords(data){
    const root=$("aiTradeTable"), filters=$("aiTradeFilters");
    if(!root||!filters) return;
    filters.replaceChildren();
    filters.className="ai-filters";
    const coins=["", ...(data.universe||[])];
    const makeSelect=(key, options, label)=>{
      const sel=document.createElement("select");
      sel.setAttribute("aria-label", label);
      for(const [value,text] of options) sel.add(new Option(text, value));
      sel.value=tradeFilter[key];
      sel.onchange=()=>{tradeFilter[key]=sel.value; renderRecords(data);};
      filters.append(sel);
    };
    makeSelect("coin", coins.map(c=>[c, c||"全部币种"]), "币种");
    makeSelect("side", [["","全部方向"],["1","多"],["-1","空"]], "方向");
    makeSelect("pnl", [["","全部盈亏"],["win","盈利"],["loss","亏损"],["open","持仓中"]], "盈亏");
    makeSelect("kind", [["","全部形态"],["breakout","放量突破"],["pullback","趋势回调"],["sweep","扫高低点反转"],["retest","关键位复测"]], "形态");
    const rows=(data.trades||[]).filter(t=>{
      if(tradeFilter.coin && t.coin!==tradeFilter.coin) return false;
      if(tradeFilter.side && String(t.side)!==tradeFilter.side) return false;
      if(tradeFilter.kind && t.kind!==tradeFilter.kind) return false;
      if(tradeFilter.pnl==="win" && !(t.pnl>0)) return false;
      if(tradeFilter.pnl==="loss" && !(t.pnl<0)) return false;
      if(tradeFilter.pnl==="open" && t.status!=="持仓中") return false;
      return true;
    });
    root.replaceChildren();
    if(data.overview?.history_partial) add(root,"div","历史事件已达保留上限，下列交易只覆盖仍保留的记录。","muted");
    if(!rows.length){
      add(root,"div","当前筛选下没有交易记录。","ai-empty");
      return;
    }
    const wrap=add(root,"div","","ai-table-wrap");
    const table=add(wrap,"table","","ai-table");
    const head=table.createTHead().insertRow();
    for(const [label,num] of [["开仓时间"],["币种"],["方向"],["形态"],["开仓均价",1],["平仓均价",1],["持仓时长"],["净盈亏",1],["退出原因"]]){
      const th=add(head,"th",label);
      if(num) th.className="num";
    }
    const body=table.createTBody();
    for(const t of rows){
      const tr=body.insertRow();
      add(tr,"td", t.opened_at?date(t.opened_at):"—");
      add(tr,"td", t.coin);
      const side=add(tr,"td");
      add(side,"span", t.side===1?"多":"空", "ai-chip "+(t.side===1?"long":"short"));
      add(tr,"td", t.kind_label||"—");
      add(tr,"td", fmt(t.entry), "num");
      add(tr,"td", t.status==="持仓中"?(t.exit_label||"持仓中"):fmt(t.exit), "num");
      add(tr,"td", holdText(t.hold_sec));
      add(tr,"td", money(t.pnl), "num "+tone(t.pnl));
      add(tr,"td", t.exit_reason||"待核实");
      detailRow(tr,()=>showTrade(t));
    }
  }
  function showTrade(trade){
    openCoin=null;
    $("aiCoinTitle").textContent=trade.coin+" / USDT · "+(trade.side===1?"做多":"做空");
    $("aiCoinSub").textContent=(trade.tier==="trial"?"轻仓":"标准仓")+" · "+(trade.kind_label||"")+" · "+trade.status;
    const body=$("aiCoinBody");
    body.replaceChildren();
    add(body,"div","净盈亏 "+money(trade.pnl)+" · 退出 "+(trade.exit_reason||"待核实"));
    if(trade.entry_reason) add(body,"p",trade.entry_reason);
    if(trade.mfe_pct!=null) add(body,"div","MFE "+fmt(trade.mfe_pct)+"% · MAE "+fmt(trade.mae_pct)+"% · 价格收益 "+fmt(trade.realized_pct)+"% · 净收益 "+fmt(trade.net_pct)+"%"+(trade.path_complete?"":" · 行情不完整，不计入效率汇总"),"muted");
    const line=add(body,"div","","ai-timeline");
    for(const e of trade.timeline||[]){
      const item=add(line,"article");
      add(item,"b", date(e.at)+" · "+e.action);
      add(item,"div", e.reason||"");
      if(e.fill) add(item,"small", (e.contracts||"")+" @ "+e.fill+(e.delta!=null?" · "+money(e.delta):""),"muted");
      if(e.cancel_reason||e.cancel_source) add(item,"small","撤单 "+(e.cancel_source||"")+" "+(e.cancel_reason||"")+(e.cancel_ms!=null?" · "+e.cancel_ms+" ms":""),"muted");
    }
    openDrawer("coin");
  }
  function renderAnalysis(data){
    refreshFunnel(data.universe);
    const stats=$("aiExecStats"), kinds=$("aiKindStats"), paths=$("aiPathStats");
    if(!stats) return;
    const x=data.execution||{};
    stats.replaceChildren();
    const items=[
      ["委托成交率", x.fill_rate==null?"—":x.fill_rate.toFixed(1)+"%", "提交 "+(x.orders||0)+" · 开仓 "+(x.fills||0)],
      ["FOK 撤单率", x.cancel_rate==null?"—":x.cancel_rate.toFixed(1)+"%", "撤单 "+(x.cancels||0)+" · 拒单 "+(x.rejects||0)],
      ["平均撤单耗时", x.avg_cancel_ms==null?"—":Math.round(x.avg_cancel_ms)+" ms", "有耗时记录的撤单"],
      ["完整路径样本", String(x.complete_paths||0), "已平仓 "+(x.closed||0)+" 笔"],
    ];
    for(const [label,value,sub] of items){
      const card=add(stats,"section");
      add(card,"span",label);
      add(card,"b",value);
      add(card,"small",sub);
    }
    kinds.replaceChildren();
    add(kinds,"h3","分形态收益");
    if(!(x.kinds||[]).length) add(kinds,"div","还没有已平仓样本。","ai-empty");
    else {
      const wrap=add(kinds,"div","","ai-table-wrap");
      const table=add(wrap,"table","","ai-table");
      const head=table.createTHead().insertRow();
      for(const [label,num] of [["形态"],["次数",1],["胜率",1],["净收益",1],["平均盈利",1],["平均亏损",1],["盈亏比",1]]){
        const th=add(head,"th",label);
        if(num) th.className="num";
      }
      const body=table.createTBody();
      for(const row of x.kinds){
        const tr=body.insertRow();
        add(tr,"td", row.label);
        add(tr,"td", String(row.n), "num");
        add(tr,"td", row.win_pct==null?"—":row.win_pct.toFixed(0)+"%", "num");
        add(tr,"td", money(row.net), "num "+tone(row.net));
        add(tr,"td", money(row.avg_win), "num");
        add(tr,"td", money(row.avg_loss), "num");
        add(tr,"td", row.payoff==null?"—":row.payoff.toFixed(2), "num");
      }
    }
    paths.replaceChildren();
    add(paths,"h3","持仓效率");
    const p=data.path_summary||{};
    if(!p.n) add(paths,"div","完整行情样本为 0。不完整样本不计入效率汇总。","ai-empty");
    else add(paths,"div","完整样本 "+p.n+" 笔 · MFE 中位 "+fmt(p.mfe_pct)+"% · MAE 中位 "+fmt(p.mae_pct)+"% · 捕获中位 "+(p.capture_pct==null?"—":fmt(p.capture_pct)+"%")+" · 价格收益中位 "+fmt(p.realized_pct)+"% · 净收益中位 "+fmt(p.net_pct)+"%");
    if(x.history_partial) add(paths,"div","事件窗口已满，执行统计只覆盖仍保留的记录。","muted");
  }
  const CHIP_TONE={profit:"ok",loss:"loss",warn:"warn",info:"info",muted:""};
  const MONEY_LABELS={"净盈亏":1,"结算":1};
  function renderActivity(data){
    const root=$("aiActivity");
    const scroll=root.querySelector(".ai-feed")?.scrollTop||0;
    root.replaceChildren();
    const feed=data.activity||{}, rows=feed.entries||[];
    const title=add(root,"h3","AI 动态");
    add(title,"small","最近事件");
    if(!rows.length){
      add(root,"div","暂无决策记录。最近更新 "+clock(data.heartbeat)+"。","ai-empty");
      return;
    }
    const list=add(root,"div","",feedExpanded?"ai-feed expanded":"ai-feed");
    const denseCap=layoutNow==="mobile"?3:4;
    const limit=feedExpanded?rows.length:Math.min(rows.length,denseCap);
    for(const entry of rows.slice(0,limit)){
      const item=add(list,"article","","ai-feed-item tone-"+(entry.tone||"info"));
      add(item,"time",clock(entry.at),"ai-feed-time");
      const main=add(item,"div","","ai-feed-main");
      const top=add(main,"div","","ai-feed-top");
      add(top,"span",entry.coin||"—","ai-feed-coin");
      add(top,"span",entry.label||"", "ai-chip "+(CHIP_TONE[entry.tone]||""));
      if(entry.side) add(top,"span",entry.side===1?"多":"空","ai-side "+(entry.side===1?"long":"short"));
      if(entry.setup) add(top,"span",entry.setup,"ai-feed-setup");
      if(entry.value!=null){
        const text=MONEY_LABELS[entry.value_label]?moneyFine(entry.value):fmt(entry.value);
        const cell=add(top,"b","","ai-feed-value "+(entry.tone==="profit"?"gain":entry.tone==="loss"?"loss":""));
        add(cell,"span",entry.value_label||"","ai-feed-value-label");
        add(cell,"i",text,"");
      }
      add(main,"div",entry.title||"","ai-feed-title");
      if(entry.detail) add(main,"div",entry.detail,"ai-feed-detail");
    }
    list.scrollTop=scroll;
    if(rows.length>limit||feedExpanded||rows.some(e=>(e.title||"").length>24)){
      const more=add(root,"button", feedExpanded?"收起":"展开全部 "+rows.length+" 条","btn btn-sm ai-btn-ghost ai-feed-more");
      more.type="button";
      more.onclick=()=>{feedExpanded=!feedExpanded; renderActivity(data);};
    }
    const notes=[];
    if(feed.history_partial) notes.push("事件窗口已满（保留 500 条），更早的决策不再显示。");

    if(notes.length) add(root,"p",notes.join(" "),"ai-block-note");
  }
  function renderToday(data){
    const root=$("aiToday");
    root.replaceChildren();
    const t=data.today||{}, o=data.overview||{};
    const alerts=Object.values(data.coins||{}).filter(r=>r.alert).length;
    const title=add(root,"h3","今日运行");
    add(title,"small","北京时间 · 额度按 UTC 日");
    const list=add(root,"dl","","ai-stat-list");
    const row=(label,value,cls,sub)=>{
      const cell=add(list,"div","","ai-stat");
      add(cell,"dt",label);
      add(cell,"dd",value,cls||"");
      if(sub) add(cell,"small",sub,"ai-cell-sub");
    };
    if(alerts) row("异常币种",alerts+" 个","loss","保护单或对账需要人工确认");
    row("审核调用",(t.calls||0)+" / "+(t.calls_limit||36),"", "批准 "+(t.approved||0)+" · 等待 "+(t.wait||0)+" · 放弃 "+(t.skip||0));
    row("委托 / 成交",(t.orders||0)+" / "+(t.fills||0),"", "撤单 "+(t.cancels||0)+" · 拒单 "+(t.rejects||0)+" · 计划撤销 "+(t.expiries||0));
    row("平仓成交明细 / 平仓笔数",(t.partials||0)+" / "+(t.closes||0),"", "资金费结算 "+(t.funding_n||0)+" 次");

    row("今日手续费",moneyFine(t.fees||0),tone(t.fees), "含开仓与平仓双边费用");
    const foot=add(root,"p","","ai-block-note");
    add(foot,"span",o.realized_today_note||"统计按北京时间自然日计算。");
    if(o.history_partial) add(foot,"span","窗口已满，更早的统计不可用","muted");
  }
  let lastUser=null;
  function render(data) {
    if(lastUser!==state.currentUser){
      openCoin=null;
      feedExpanded=false;
    }
    lastUser=state.currentUser;
    lastData=data;
    renderPool(data);
    diagnostics(data);
    flows(data.flow);
    paused=data.paused;
    button.textContent=paused?"恢复新开仓":"暂停新开仓";
    button.disabled=false;
    button.setAttribute("aria-pressed",String(paused));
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
    const label=paused?"已暂停新开仓":data.mode!=="ready"?"模型未启用或不可用":"自动扫描";
    const age=Math.max(0, Math.round(Date.now()/1000-data.heartbeat));
    status.textContent=(stale?"后台更新延迟 · ":"")+label+" · "+data.provider+" · "+age+" 秒前更新";
    showPane(traderPane);
    renderAssets(data);
    renderPositions(data);
    renderPending(data);
    renderActivity(data);
    renderToday(data);
    renderMonitor(data);
    renderRecords(data);
    renderAnalysis(data);
    if(openCoin) showCoin(openCoin,data);
  }
  // Phone and desktop use different information architectures, so a breakpoint change re-renders.
  addEventListener("resize",()=>{
    const mode=layoutMode();
    if(mode===layoutNow) return;
    layoutNow=mode;
    feedExpanded=false;
    if(lastData&&!document.hidden && lastUser===state.currentUser) render(lastData);
  });
  async function load(change=false) {
    const user=state.currentUser;
    if(user?.role!=="admin" || !user.is_legacy_owner || busy) return;
    busy=true;
    try {
      const data=await apiFetch("/api/admin/active-paper",change?
        {method:"POST",body:JSON.stringify({paused:!paused})}:{cache:"no-store"});
      if(state.currentUser===user) render(data);
    } catch(err) {
      if(state.currentUser===user){
        status.textContent="更新失败 · "+err.message;
        $("riskCompare").textContent="更新失败 · "+err.message;
      }
    } finally { busy=false; }
  }
  button.onclick=()=>load(true);
  $("activeRefresh").onclick=()=>load();
  $("diagnosticsReload").onclick=()=>load();
  $("refreshD5").addEventListener("click",()=>load());
  document.addEventListener("keydown",e=>{if(e.key==="Escape"){closeDrawer("coin");closeDrawer("settings");}});
  $("activeSettings")?.addEventListener("click",()=>openDrawer("settings"));
  $("aiSettingsClose")?.addEventListener("click",()=>closeDrawer("settings"));
  $("aiSettingsBackdrop")?.addEventListener("click",()=>closeDrawer("settings"));
  $("aiCoinClose")?.addEventListener("click",()=>closeDrawer("coin"));
  $("aiCoinBackdrop")?.addEventListener("click",()=>closeDrawer("coin"));
  $("aiTraderTabs")?.addEventListener("click",e=>{
    const btn=e.target.closest("button[data-ai-pane]");
    if(!btn) return;
    showPane(btn.dataset.aiPane);
  });
  setInterval(()=>{if(state.activeView==="ai"&&!document.hidden) load();},45000);
})();
