const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

test("AI is a standalone route in the sidebar and mobile tab bar", () => {
  const html = fs.readFileSync(__dirname+"/../ui/index.html","utf8");
  const core = fs.readFileSync(__dirname+"/../ui/js/core.js","utf8");
  assert.match(html, /class="nav-btn" data-view="ai"/);
  assert.match(html, /id="view-ai"[^]*?id="d5Report"/);
  assert.equal(html.match(/id="d5Report"/g).length,1);
  const routes = core.slice(core.indexOf("const _MORE_DRAWER_VIEWS"),core.indexOf("function syncRouteUrl"));
  const result = vm.runInNewContext(routes+'\nparseRouteFromHash().view',
    {window:{location:{hash:"#/ai"}}});
  assert.equal(result,"ai");
  assert.match(html, /class="mobile-tab-btn"[^>]+data-view="ai"/);
});

test("existing paper position stays ungraded when AI disabled", async () => {
  const nodes = [];
  const element = () => ({append(child) { nodes.push(child); }, replaceChildren() {}});
  let refresh;
  const button = {addEventListener(_,fn) { refresh = fn; }};
  const report = element();
  const document = {getElementById:id=>id==="refreshD5"?button:report,createElement:element,addEventListener() {}};
  const coin = {symbol:"BTC",qty:-1,equity:400,stop:110,fees:0,funding:0,close:100,atr_pct:2,
    vote:-1,returns_pct:{1:2,10:-1,20:-3,60:-9,120:-15},fills:[]};
  const apiFetch = async () => ({enabled:false,coins:{BTC:coin},recent:[],
    totals:{n:0,rule:{n:0},ai:{n:0}}});
  vm.runInNewContext(fs.readFileSync(__dirname+"/../ui/js/d5-review.js","utf8"),
                     {document,apiFetch,state:{activeView:"ai"},setInterval() {}});
  await refresh();
  const text = nodes.map(n=>n.textContent).join(" ");
  assert.match(text,/模型未启用/);
  assert.match(text,/已有仓位 · 未补评/);
  assert.match(text,/暂无可比样本/);
});
