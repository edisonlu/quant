(() => {
  const panel = $("replayPanel"), body = $("replayBody"), status = $("replayStatus");
  const scope = $("replayScope"), batch = $("replayBatch"), run = $("replayRun");
  const load = $("replayLoad"), stop = $("replayStop");
  const meter = $("replayProgress"), loadStatus = $("replayLoadStatus");
  let ticker;
  function duration(seconds) {
    const t=Math.ceil(seconds);
    return t<60 ? t+" 秒" : Math.floor(t/60)+" 分 "+t%60+" 秒";
  }
  function progress(n, message, failed=false) {
    meter.max=report.count;
    meter.value=n;
    status.className=failed?"neg":"";
    status.textContent="已保存 "+n+" / "+report.count+" 笔 · "+message;
  }
  function ready() {
    if (!report) return;
    const left=report.count-report.completed;
    const n=Math.min(left,Number(batch.value)||left);
    run.textContent=!left?"回放已完成":(report.completed?"继续回放":"运行 DeepSeek 回放")+" · "+n+" 笔";
    progress(report.completed,left ? "待审 "+left+" 笔，本批预计 "+duration(n*2.15)+"（按历史速度估算）" : "全部完成");
  }
  batch.onchange=ready;
  let report = null, epoch = 0;
  const amount = n => fmtNum(n, 2, true);
  const labels = {raw:"A 原始策略", rule:"B 规则过滤", ai:"C DeepSeek"};
  const table = (headers, rows) => `<div class="table-wrap" style="overflow-x:auto;margin:8px 0">
    <table style="white-space:nowrap"><thead><tr>${headers.map(x=>`<th>${x}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row=>`<tr>${row.map(x=>`<td>${x}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  const compare = stats => table(["组别","保留","胜率","净收益 U","较 A 增量","避免亏损","错过盈利","最大回撤 U","盈利因子"],
    Object.entries(stats).map(([key,g])=>[labels[key],g.n,g.win == null ? "—" : g.win+"%",amount(g.net),
      ...(key==="raw" ? ["—","—","—"] : [amount(g.delta),fmtNum(g.avoided,2),fmtNum(g.missed,2)]),
      fmtNum(g.drawdown,2),g.pf ?? "—"]));

  function busy(value, running=false) {
    load.disabled=scope.disabled=batch.disabled=value;
    run.disabled=value || !report || report.completed>=report.count;
    stop.hidden=!running;
    stop.disabled=false;
  }

  function render(r) {
    const grouped=$("replayGroups")?.open;
    const filters={open:$("tradeDetails")?.open};
    for(const k of ["tradeCoin","tradeVote","tradeSort"]) filters[k]=$(k)?.value;
    report=r;
    body.hidden=false;
    $("replayBase").innerHTML=`<b>免费对照 · ${r.count} / ${r.total} 笔</b>${compare(r.baseline)}
      <p class="muted">按币种和年份固定抽样。收益含原回测交易成本，未扣模型费用。回撤按平仓净收益累计，不含持仓浮亏。</p>`;
    const rows=r.records.filter(x=>x.ai!=null);
    $("replayResults").innerHTML=`
      <b>${escHtml(r.model)} · 已配对 ${r.completed} / ${r.count} 笔</b> · 已记录 ${r.tokens} tokens
      ${rows.length ? compare(r.paired)+
        '<p class="muted">三组仅比较同一批已审核交易。跳过后不再分配资金，历史结果不能替代线上验证。</p>'+
        '<details id="replayGroups"><summary>按样本批次、币种、4H 行情和模型查看增量</summary>'+
        table(["分组","样本","规则增量 U","AI 增量 U","AI 较规则 U"],r.groups.map(({label,stats:s})=>
          [escHtml(label),s.raw.n,amount(s.rule.delta),amount(s.ai.delta),amount(s.ai.net-s.rule.net)]))+'</details>'
        : '<p class="muted">暂无已配对交易。选择试跑 1 笔可检查模型回复。</p>'}
      <details id="tradeDetails" style="margin-top:10px"><summary>交易明细与判断依据</summary>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0">
        <select id="tradeCoin" class="filter-select" aria-label="币种"><option value="">全部币种</option><option>BTC</option><option>ETH</option><option>SOL</option></select>
        <select id="tradeVote" class="filter-select" aria-label="审核状态"><option value="">全部状态</option><option>通过</option><option>跳过</option><option>待审</option><option>失败</option></select>
        <select id="tradeSort" class="filter-select" aria-label="明细排序"><option value="desc">入场时间从新到旧</option><option value="asc">入场时间从旧到新</option><option value="profit">盈利优先</option><option value="loss">亏损优先</option><option value="sample">原抽样顺序</option></select>
        <span class="muted" id="tradeCount"></span>
      </div><div id="tradeRows"></div></details>`;
    const vote=x=>x.error?"失败":x.ai==null?"待审":x.ai?"通过":"跳过";
    function draw(){
      const coin=$("tradeCoin").value, filter=$("tradeVote").value, sort=$("tradeSort").value;
      const list=r.records.filter(x=>(!coin||coin===x.coin)&&(!filter||filter===vote(x)));
      if(sort!=="sample") list.sort((a,b)=>sort==="profit"?b.net-a.net:sort==="loss"?a.net-b.net:
        (sort==="desc"?-1:1)*a.entry.localeCompare(b.entry));
      $("tradeCount").textContent=list.length+" / "+r.count+" 笔 · 仅筛选明细";
      $("tradeRows").innerHTML=list.length?table(["入场 UTC","币种","方向","行情","净收益 U","规则","AI","模型依据","风险提示"],list.map(x=>
        [escHtml(x.entry.slice(0,16).replace("T"," ")),escHtml(x.coin),x.side==="LONG"?"多":"空",escHtml(x.regime),
         amount(x.net),x.rule?"通过":x.rule_vote==="WAIT"?"等待":"跳过",vote(x),
         escHtml(x.error || (x.ai==null?"—":x.reason)),escHtml(x.risk || "—")])):"没有符合条件的交易";
    }
    for(const k of ["tradeCoin","tradeVote","tradeSort"]){
      if(filters[k]) $(k).value=filters[k];
      $(k).onchange=draw;
    }
    if($("replayGroups")) $("replayGroups").open=!!grouped;
    $("tradeDetails").open=!!filters.open;
    const details=$("tradeDetails");
    details.ontoggle=()=>{ if(details.isConnected && details.open) draw(); };
    if(filters.open) draw();
  }

  function showJob(j,id){
    if(id!==epoch) return;
    clearTimeout(ticker);
    if(j.running && j.version!==report.version){
      scope.value=j.size===100?"sample":"all";
      if(scope.value===report.scope){busy(false);status.textContent="后台任务模型已变化，请稍后刷新";return;}
      return refresh();
    }
    busy(!!j.running,!!j.running);
    ready();
    if(j.version!==report.version) return;
    const finished=j.success+j.failed;
    const eta=finished?duration(Math.max(1,j.elapsed/finished)*(j.target-finished)):"估算中";
    if(j.running) run.textContent="后台运行中";
    stop.disabled=j.stop;
    progress(j.running?j.base+j.success:report.completed,(j.running&&j.stop?"暂停中":j.message)+" · 本批 "+finished+"/"+j.target+
      " · 重试 "+j.retries+" 次 · 失败 "+j.failed+" 笔 · 耗时 "+duration(j.elapsed)+
      (j.running?" · 预计剩余 "+eta:(j.failed?" · 失败记录可在明细中查看并续跑":"")),!j.running&&!!j.failed);
    if(j.running) ticker=setTimeout(()=>poll(id),2000);
  }
  async function poll(id){
    try {
      const j=await apiFetch("/api/ai/replay/job",{cache:"no-store"});
      if(id!==epoch) return;
      if(!j.running || j.base+j.success-report.completed>=15) return refresh();
      showJob(j,id);
    } catch(e){
      if(id!==epoch) return;
      status.textContent="暂时无法读取后台进度，正在重新连接…";
      ticker=setTimeout(()=>poll(id),5000);
    }
  }
  async function refresh(){
    const id=++epoch;
    clearTimeout(ticker);
    busy(true);
    loadStatus.textContent="正在读取历史交易…";
    try {
      const r=await apiFetch("/api/ai/replay?scope="+scope.value,{cache:"no-store"});
      if(id!==epoch) return;
      r.scope=scope.value;
      render(r);
      loadStatus.textContent="";
      showJob(r.job||{},id);
    } catch(err){
      if(id!==epoch) return;
      report=null;
      body.hidden=true;
      busy(false);
      loadStatus.textContent=err.message+" 请刷新查看后台状态。";
    }
  }
  window.loadReplayResults=()=>{ if(!load.disabled) refresh(); };
  load.onclick=scope.onchange=refresh;
  stop.onclick=async()=>{
    stop.disabled=true;
    try { await apiFetch("/api/ai/replay/pause",{method:"POST"}); }
    catch(e){status.textContent="暂停请求失败，请重试";stop.disabled=false;}
  };
  run.onclick=async()=>{
    if(!report || run.disabled) return;
    const n=Math.min(Number(batch.value)||report.count,report.count-report.completed);
    if(!window.confirm(`后台审核 ${n} 笔，向 DeepSeek 发送历史方向、价格和行情。每笔最多重试 3 次，最多 ${4*n} 次请求，可能计费。关闭页面仍会运行。确认启动？`)) return;
    const id=++epoch;
    busy(true);
    status.textContent="正在启动后台任务…";
    try {
      const j=await apiFetch("/api/ai/replay/start",{method:"POST",
        body:JSON.stringify({size:scope.value==="sample"?100:0,version:report.version,limit:Number(batch.value)})});
      if(id!==epoch) return;
      if(j.running) showJob(j,id); else refresh();
    } catch(e){
      if(id!==epoch) return;
      busy(false);
      status.textContent=e.message+" 请刷新确认任务状态。";
    }
  };
  window.resetAiReplay=()=>{
    clearTimeout(ticker);
    epoch++;
    report=null;
    scope.value="all";
    batch.value="1";
    panel.hidden=body.hidden=true;
    $("replayBase").textContent=$("replayResults").textContent=status.textContent=loadStatus.textContent="";
    busy(false);
  };
})();
