const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

test("paired review card, owner controls and stale result clearing", async () => {
  const nodes = {};
  const $ = id => nodes[id] ||= {dataset:{}, addEventListener() {}};
  const ctx = {window:{}, $, state:{podsData:{config:{pods:[
      {enabled:true,pod_id:"p",coins:["BTC"],timeframe:"4H",name:"测试仓"}
    ]}}}, fmtNum: String, escHtml: String,
    apiFetch: async () => ({enabled:true,can_enable:true,records:[],summary:{
      total_records:3,settled_records:1,
      raw:{trades:1,net_pnl_usdt:-2},rule:{trades:0,net_pnl_usdt:0},
      filtered:{trades:1,net_pnl_usdt:-2},
      segments:[{label:"SOL",n:1,raw:-2,rule:0,ai:-2}]
    }})};
  vm.runInNewContext(fs.readFileSync(__dirname+"/../ui/js/platform.js","utf8"),ctx);
  await ctx.window.refreshAiAudit();
  assert.match(nodes.aiAuditCompareBox.innerHTML,/已配对 1 \/ 3/);
  assert.match(nodes.aiAuditCompareBox.innerHTML,/SOL/);
  assert.match(nodes.aiAuditPodSelect.innerHTML,/BTC · 4H/);
  assert.equal(nodes.shadowControls.hidden,false);
  ctx.apiFetch = async () => { throw Error("offline"); };
  await ctx.window.refreshAiAudit();
  assert.equal(nodes.shadowControls.hidden,true);
  assert.match(nodes.aiAuditCompareBox.textContent,/失败/);
});

test("direct AI route starts the workbench before the first audit tab refresh", async () => {
  const source = fs.readFileSync(__dirname+"/../ui/js/app.js","utf8");
  const ctx = {state:{countdownTimer:1,resizeBound:true},parseRouteFromHash:()=>({view:"ai",aiTab:"audit"})};
  for (const name of ["loadCredentials","loadOkxCapabilities","refreshDemoStatus","loadPods",
    "refreshDeskOverview","refreshDeskFills","apiFetch","renderPortfolioView","renderSensitivityView",
    "renderCompareView","switchDeskTab","startPollingLoop"]) ctx[name]=()=>{};
  let loaded = false;
  ctx.switchView=(view,opts)=>{ loaded = ctx.state.workbenchStarted && view==="ai" && opts.aiTab==="audit"; };
  vm.runInNewContext(source.slice(source.indexOf("async function startWorkbench"),source.indexOf('document.querySelectorAll("#authModeSeg')),ctx);
  await ctx.startWorkbench();
  assert.equal(loaded,true);
});
