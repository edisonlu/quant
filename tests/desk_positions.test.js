// Run with node --test tests/desk_positions.test.js. No network or external packages.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const ui = path.resolve(__dirname, "../ui");
const page = fs.readFileSync(path.join(ui, "index.html"), "utf8");
const script = fs.readFileSync(path.join(ui, "js/desk.js"), "utf8");
const core = fs.readFileSync(path.join(ui, "js/core.js"), "utf8");

function setup(apiFetch) {
  const elements = {};
  for (const [, id] of page.matchAll(/id="([^"]+)"/g)) {
    elements[id] = { dataset: {}, addEventListener() {}, replaceChildren() { this.innerHTML = ""; } };
  }
  const context = vm.createContext({ window: {}, $: (id) => elements[id], apiFetch });
  vm.runInContext(core.slice(core.indexOf("function escHtml("), core.indexOf("function setAuthMode(")), context);
  vm.runInContext(script, context);
  return { context, elements };
}

const mismatch = {
  status: "attention", issue_count: 1,
  rows: [{ instrument: "BTC-USDT-SWAP", issues: ["仅本地有仓"], okx: [],
    local: [{ pod_id: "<test>", qty: "-2", mode: "cross" }] }],
};

test("show discrepancies safely and clear stale results after failure", async () => {
  let calls = 0;
  const { context, elements } = setup(async () => {
    if (++calls === 1) return mismatch;
    throw Error("offline");
  });
  await context.refreshPositionCheck();
  await context.refreshPositionCheck();
  assert.equal(calls, 1);
  assert.ok(!elements.positionCheckDetails.open);
  assert.equal(elements.positionCheckStatus.textContent, "1 项异常");
  assert.match(elements.positionCheckRows.innerHTML, /&lt;test&gt;.*空2 张/);
  await context.refreshPositionCheck(true);
  assert.equal(elements.positionCheckRows.innerHTML, "");
  assert.equal(elements.positionCheckStatus.dataset.status, "unknown");
  assert.equal(elements.btnPositionCheck.disabled, false);
});

test("old response cannot overwrite new tenant", async () => {
  let finish;
  const { context, elements } = setup(() => new Promise(resolve => { finish = resolve; }));
  const stale = context.refreshPositionCheck();
  context.resetPositionCheck();
  context.apiFetch = async () => ({ status: "unconfigured", rows: [] });
  await context.refreshPositionCheck();
  finish(mismatch);
  await stale;
  assert.equal(elements.positionCheckStatus.dataset.status, "unconfigured");
  assert.equal(elements.positionCheckRows.innerHTML, "");
});

test("desk timeline merges repeated seconds and carries prior balances into range", () => {
  const { context } = setup();
  const result = context.deskTimeline([{at:1,pnl:3},{at:1,pnl:4},{at:6,pnl:8}],
    [{at:3,pnl:-1},{at:6,pnl:2}], 8, 2);
  assert.deepEqual(JSON.parse(JSON.stringify(result)), [[2000,4,0],[3000,4,-1],[6000,8,2]]);
});

test("desk stats use Beijing midnight and completed trades only",()=>{
  const {context}=setup();
  const at=Date.UTC(2026,11,25,16)/1000;
  const rows=[{at:at-1,delta:-50,closed:-50},{at,delta:4},{at:at+1,delta:3,closed:7},{at:at+2,delta:-2,closed:-2}];
  const s=context.deskStats(rows,1,at+10);
  assert.equal(s.value,5);
  assert.equal(s.n,2);
  assert.equal(s.rate,50);
  assert.equal(s.ratio,3.5);
  assert.equal(s.dd,2);
  assert.equal(s.dates.get("2026-12-26").rows.length,3);
});
