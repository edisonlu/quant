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
  $("positionCheckRows").replaceChildren();
  $("positionCheckDetails").hidden = true;
  $("positionCheckDetails").open = false;
  $("positionCheckStatus").textContent = "尚未核对";
  $("positionCheckStatus").dataset.status = "";
  $("btnPositionCheck").disabled = false;
  $("btnPositionCheck").textContent = "立即核对";
}

function positionCheckText(item) {
  const mode = { cross: "全仓", isolated: "逐仓" }[item.mode] || "模式未知";
  const side = item.side === "short" ? "空" : item.side === "long" ? "多" :
    Number(item.qty) < 0 ? "空" : Number(item.qty) > 0 ? "多" : "平";
  return [item.pod_id, mode, side + String(item.qty).replace(/^-/, "") + " 张"].filter(Boolean).join(" · ");
}

function renderPositionCheck(data) {
  const status = $("positionCheckStatus");
  const details = $("positionCheckDetails");
  const rows = data.rows || [];
  const at = data.checked_at ? new Date(data.checked_at).toLocaleTimeString("zh-CN", { hour12: false }) : "";
  const messages = {
    matched: rows.length ? `${rows.length} 个合约持仓一致 · ${at}` : `未发现持仓 · ${at}`,
    attention: `${data.issue_count} 个合约需复核 · ${at}`,
    unconfigured: "请先配置 OKX 模拟盘密钥",
    unknown: "未核实 · " + (data.message || "查询失败"),
  };
  const prevStatus = positionCheck.previous;
  status.dataset.status = data.status;
  status.textContent = messages[data.status] || "未核实";
  if (window.QLMotion && prevStatus && prevStatus !== data.status) QLMotion.pulseElement(status);
  details.hidden = !rows.length;
  if (data.status === "attention" && prevStatus !== "attention") details.open = true;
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
  button.textContent = "核对中…";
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
      button.textContent = "立即核对";
      if (check.queued) {
        check.queued = false;
        refreshPositionCheck(true);
      }
    }
  }
}

$("btnPositionCheck").addEventListener("click", () => refreshPositionCheck(true));

function renderDeskLiveTicker(tickers, pods) {
  const box = $("deskLiveTicker");
  if (!box) return;
  const activeCoins = [...new Set((pods || []).map((p) => String(p.coin || "").toUpperCase()).filter(Boolean))];
  const order = activeCoins.length ? activeCoins : Object.keys(tickers || {});
  const chips = [];
  order.forEach((c) => {
    const t = tickers && tickers[c];
    if (!t || t.last === undefined || t.last === null) return;
    const d = c === "BTC" ? 1 : (c === "DOGE" || c === "XRP" || c === "ADA" ? 4 : 2);
    const chg = Number(t.change_24h_pct || 0);
    chips.push(`
      <span class="live-tk-chip tabular">
        <span class="live-tk-coin">${escHtml(c)}</span>
        <span class="live-tk-px">${fmtNum(t.last, d)}</span>
        <span class="live-tk-chg ${clsSigned(chg)}">${fmtNum(chg, 2, true)}%</span>
      </span>
    `);
  });
  box.innerHTML = chips.join("");
}

function renderDeskSwitcher(pods, ov) {
  const stripEl = $("deskPnlStrip");
  if (!stripEl) return;
  const sum = (ov && ov.summary) || {};
  const list = pods || [];
  if (state.deskSelectedPodId && !list.some((p) => p.pod_id === state.deskSelectedPodId)) {
    state.deskSelectedPodId = "";
  }
  if (!list.length) {
    stripEl.style.display = "none";
    return;
  }
  stripEl.style.display = "grid";
  const allPnl = Number(sum.total_pnl_usdt || 0);
  const allRet = Number(sum.total_return_pct || 0);
  const allSelected = state.deskSelectedPodId === "";
  const cards = [`
    <button type="button" class="strat-sw-card accent-all ${allSelected ? "is-selected" : ""}" data-select-pod="" title="查看全部启用策略汇总">
      <div class="sw-top-line">
        <span class="sw-badge">ALL</span>
        <span class="sw-meta-tag tabular">${sum.running_pods || 0}/${list.length} 运行</span>
      </div>
      <div class="sw-title">全部策略汇总</div>
      <div class="sw-eq tabular">${fmtNum(sum.total_equity_usdt)} <span class="sw-unit">U</span></div>
      <div class="sw-foot tabular">
        <span class="${clsSigned(allRet)} sw-ret">${fmtNum(allRet, 2, true)}%</span>
        <span class="${clsSigned(allPnl)} sw-pnl">${fmtNum(allPnl, 2, true)} U</span>
      </div>
    </button>
  `];

  list.forEach((p, idx) => {
    const ret = Number(p.return_pct || 0);
    const pnl = Number(p.equity_usdt || 0) - Number(p.initial_usdt || 0);
    const selected = state.deskSelectedPodId === p.pod_id;
    const posBadge = p.side === "LONG"
      ? `<span class="sw-pos-tag is-long">多</span>`
      : (p.side === "SHORT" ? `<span class="sw-pos-tag is-short">空</span>` : `<span class="sw-pos-tag">空仓</span>`);
    const accentCls = `accent-${idx % 4}`;
    const shortStrat = typeof formatProfileShort === "function" ? formatProfileShort(p) : (p.name || p.pod_id);
    cards.push(`
      <button type="button" class="strat-sw-card ${accentCls} ${selected ? "is-selected" : ""}" data-select-pod="${escHtml(p.pod_id)}" title="点击切换总台视图至 ${escHtml(formatCoinProfileTitle(p))}">
        <div class="sw-top-line">
          <span class="sw-coin-tf"><span class="dot ${p.running ? "running" : ""}"></span>${escHtml(p.coin)} · ${escHtml(p.timeframe || "")}</span>
          ${posBadge}
        </div>
        <div class="sw-title">${escHtml(shortStrat)}</div>
        <div class="sw-eq tabular">${fmtNum(p.equity_usdt)} <span class="sw-unit">U</span></div>
        <div class="sw-foot tabular">
          <span class="${clsSigned(ret)} sw-ret">${fmtNum(ret, 2, true)}%</span>
          <span class="${clsSigned(pnl)} sw-pnl">${fmtNum(pnl, 2, true)} U</span>
        </div>
      </button>
    `);
  });
  stripEl.innerHTML = cards.join("");
}

function renderDeskHeroSection(ov) {
  if (!ov) return;
  const sum = ov.summary || {};
  const allPods = ov.pods || [];
  const selectedPid = state.deskSelectedPodId || "";
  const selPod = selectedPid ? allPods.find((p) => p.pod_id === selectedPid) : null;

  let scopeTitle = "全部运行策略 · 累计净盈亏";
  let netPnl = Number(sum.total_pnl_usdt || 0);
  let retPct = Number(sum.total_return_pct || 0);
  let eqNow = Number(sum.total_equity_usdt || 0);
  let initCap = Number(sum.total_initial_usdt || 0);
  let budgetCap = sum.total_budget_usdt !== undefined ? Number(sum.total_budget_usdt) : initCap;
  let unrealized = Number(sum.total_unrealized_usdt || 0);
  let posText = `${sum.active_positions || 0} 持仓 / ${sum.running_pods || 0} 币运行`;
  let curve = ov.portfolio_curve;

  if (selPod) {
    scopeTitle = `${formatCoinProfileTitle(selPod)} · 累计净盈亏`;
    initCap = Number(selPod.initial_usdt || 0);
    eqNow = Number(selPod.equity_usdt || 0);
    netPnl = eqNow - initCap;
    retPct = Number(selPod.return_pct || 0);
    budgetCap = Number(sum.total_initial_usdt || initCap || 1);
    unrealized = Number(selPod.unrealized_usdt || 0);
    const sideCn = selPod.side === "LONG" ? "持多" : (selPod.side === "SHORT" ? "持空" : "空仓");
    posText = `${sideCn} · ${selPod.running ? "运行中" : "已停止"}`;
    curve = (ov.pod_curves && ov.pod_curves[selPod.pod_id]) || ov.portfolio_curve;
  }

  const scopeEl = $("deskHeroScopeLabel");
  if (scopeEl) scopeEl.textContent = scopeTitle;

  const pnlEl = $("deskKpiPnl");
  if (pnlEl) {
    pnlEl.className = `hero-pnl-giant tabular ${clsSigned(netPnl)}`;
    if (window.QLMotion) {
      QLMotion.tweenNumber(pnlEl, netPnl, (v) => `${fmtNum(v, 2, true)} U`);
    } else {
      pnlEl.textContent = `${fmtNum(netPnl, 2, true)} U`;
    }
  }

  const retEl = $("deskKpiRetPill");
  if (retEl) {
    retEl.className = `hero-pnl-pill tabular ${clsSigned(retPct)}`;
    retEl.textContent = `${fmtNum(retPct, 2, true)}%`;
  }

  const eqEl = $("deskKpiEquity");
  if (eqEl) {
    if (window.QLMotion) {
      QLMotion.tweenNumber(eqEl, eqNow, (v) => `${fmtNum(v)} U`);
    } else {
      eqEl.textContent = `${fmtNum(eqNow)} U`;
    }
  }

  const initEl = $("deskKpiInitial");
  if (initEl) {
    initEl.textContent = selPod
      ? `${fmtNum(initCap)} U (${selPod.leverage}x)`
      : `${fmtNum(initCap)} / ${fmtNum(budgetCap)} U`;
  }

  const meterFill = $("deskBudgetMeterFill");
  if (meterFill) {
    const pct = budgetCap > 0 ? Math.max(0, Math.min(100, (initCap / budgetCap) * 100)) : 0;
    meterFill.style.width = `${pct.toFixed(1)}%`;
  }

  const uplEl = $("deskKpiUnrealized");
  if (uplEl) {
    uplEl.className = `kpi-val tabular ${clsSigned(unrealized)}`;
    if (window.QLMotion) {
      QLMotion.tweenNumber(uplEl, unrealized, (v) => `${fmtNum(v, 2, true)} U`);
    } else {
      uplEl.textContent = `${fmtNum(unrealized, 2, true)} U`;
    }
  }

  const posEl = $("deskKpiPos");
  if (posEl) posEl.textContent = posText;

  const peakVal = Number((curve && curve.peak_pnl_usdt) || 0);
  const peakHeroEl = $("deskHeroPeakVal");
  if (peakHeroEl) {
    peakHeroEl.className = `kpi-val tabular ${clsSigned(peakVal)}`;
    peakHeroEl.textContent = `${fmtNum(peakVal, 2, true)} U`;
  }

  const okxEq = sum.okx_usdt_equity !== null && sum.okx_usdt_equity !== undefined
    ? sum.okx_usdt_equity
    : sum.okx_usdt_free;
  const okxEqEl = $("deskKpiOkxUsdt");
  if (okxEqEl) {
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
      okxSubEl.textContent = `可用 ${fmtNum(sum.okx_usdt_free)} · 冻结 ${fmtNum(sum.okx_usdt_frozen)} U`;
      const ordFrozen = Number(sum.okx_usdt_ord_frozen || 0);
      const accUpl = Number(sum.okx_usdt_upl || 0);
      okxSubEl.title = `挂单冻结 ${fmtNum(ordFrozen)} U · 持仓浮盈 ${fmtNum(accUpl, 2, true)} U（各策略按分配本金下单）`;
    } else {
      okxSubEl.textContent = "按分配本金下单";
      okxSubEl.title = "";
    }
  }

  renderDeskHeroCurve(curve);
}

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
  const pods = allPods.filter((p) => p.enabled || p.running || Math.abs(Number(p.virtual_qty || 0)) > 1e-9);

  renderDeskLiveTicker(ov.tickers || {}, pods);
  renderDeskSwitcher(pods, ov);
  renderDeskHeroSection(ov);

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

  const nextPrices = {};
  const tickMap = {};
  pods.forEach((p) => {
    if (p.mark_price !== null && p.mark_price !== undefined) {
      const prev = state.prevPrices[p.coin];
      if (prev !== undefined && prev !== p.mark_price) {
        tickMap[p.coin] = p.mark_price > prev ? "up" : "down";
      }
      nextPrices[p.coin] = p.mark_price;
    }
  });

  const tbody = $("deskPositionsBody");
  const mobileBox = $("deskPositionsMobile");
  if (!pods.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="muted" style="text-align:center; padding:18px;">暂无独立仓配置，请点击「编辑 / 增删独立仓」新增。</td></tr>`;
    if (mobileBox) {
      mobileBox.innerHTML = `<div class="muted" style="text-align:center; padding:16px;">暂无独立仓配置，请点击「编辑 / 增删独立仓」新增。</div>`;
    }
  } else {
    const mobileCardsHtml = [];
    tbody.innerHTML = pods.map((p) => {
      const sideCls = p.side === "LONG" ? "side-long" : (p.side === "SHORT" ? "side-short" : "side-flat");
      const sideTxt = p.side === "LONG" ? "多 LONG" : (p.side === "SHORT" ? "空 SHORT" : "空仓 FLAT");
      const qtyTxt = p.side === "FLAT" ? "-" : p.virtual_qty;
      const chgStr = p.change_24h_pct !== null && p.change_24h_pct !== undefined
        ? ` <span class="${clsSigned(p.change_24h_pct)}" style="font-size:11px;">(${fmtNum(p.change_24h_pct, 2, true)}%)</span>`
        : "";
      const tkDir = tickMap[p.coin];
      const pxCls = tkDir === "up" ? "pos tick-up" : (tkDir === "down" ? "neg tick-down" : "");
      const tickArrow = tkDir === "up" ? "▲ " : (tkDir === "down" ? "▼ " : "");
      const markStr = p.mark_price !== null ? fmtNum(p.mark_price, p.coin === "BTC" ? 1 : 2) : "-";
      const entryStr = p.entry_price !== null ? fmtNum(p.entry_price, p.coin === "BTC" ? 1 : 2) : "-";
      const ev = p.latest_eval;
      const evActTxt = ev ? (ev.action_cn || ev.action || "收线观望") : "";
      const evDetailTxt = ev ? (ev.detail || ev.summary || (ev.er !== undefined ? `ER=${ev.er.toFixed(2)}` : "")) : "";
      const evIsActive = ev && ev.action && !String(ev.action).startsWith("HOLD") && !String(ev.action).startsWith("WARMUP") && !String(ev.action).startsWith("COOLDOWN");
      const evalHtml = ev
        ? `<div class="desk-eval-cell">
             <span class="ev-action-pill ${evIsActive ? "SIGNAL" : "INFO"}">${escHtml(evActTxt)}</span>
             ${evDetailTxt ? `<span class="tabular muted" style="font-size:11.5px; line-height:1.4;">${_formatEventDetailHtml(evDetailTxt)}</span>` : ""}
           </div>`
        : `<span class="muted" style="font-size:11.5px;">等待 ${p.timeframe} 收线</span>`;
      const fillCnt = (p.fill_count !== null && p.fill_count !== undefined) ? p.fill_count : p.trades;
      const wrPart = p.win_rate_pct !== null && p.win_rate_pct !== undefined ? ` · 胜率 ${fmtNum(p.win_rate_pct, 0)}%` : "";
      const wrStr = `<button class="pod-drill-btn" data-pod-drill="${p.pod_id}" title="点击查看该仓逐笔成交明细与权益曲线"><span>${fillCnt} 笔${wrPart}</span><span style="color:var(--accent);font-size:11px;">明细 ›</span></button>`;
      const disabledTag = p.enabled ? "" : ` <span class="muted" style="font-size:10.5px;">(已停用)</span>`;
      const startDisabledAttr = !p.enabled
        ? `disabled title="该方案当前为待命状态，请到币种管理页设为当前后再启动"`
        : "";
      const closeBtnDesk = p.side !== "FLAT"
        ? `<button class="btn btn-sm pod-ctl-btn" data-pod-action="close" data-pod-id="${p.pod_id}" data-pod-name="${p.name}" data-pod-side="${sideTxt}" data-pod-qty="${p.virtual_qty}" style="background:rgba(245,158,11,.16);color:#fbbf24;border:1px solid rgba(245,158,11,.4);">平仓</button>`
        : "";
      const ctrlHtml = p.running
        ? `<div style="display:inline-flex; align-items:center; gap:8px;">
             <span class="dot running"></span>
             <span class="pos" style="font-size:12px; font-weight:600;">运行中</span>
             <button class="btn btn-danger btn-sm pod-ctl-btn" data-pod-action="stop" data-pod-id="${p.pod_id}">停止</button>
             ${closeBtnDesk}
           </div>`
        : `<div style="display:inline-flex; align-items:center; gap:8px;">
             <span class="dot"></span>
             <span class="muted" style="font-size:12px;">已停止</span>
             <button class="btn btn-profit btn-sm pod-ctl-btn" data-pod-action="start" data-pod-id="${p.pod_id}" ${startDisabledAttr}>启动</button>
             ${closeBtnDesk}
           </div>`;

      const mobileActionBtn = p.running
        ? `<button class="btn btn-danger btn-sm pod-ctl-btn" data-pod-action="stop" data-pod-id="${p.pod_id}">停止</button>`
        : `<button class="btn btn-profit btn-sm pod-ctl-btn" data-pod-action="start" data-pod-id="${p.pod_id}" ${startDisabledAttr}>启动</button>`;

      const rowDirCls = p.side === "LONG" ? "row-long" : (p.side === "SHORT" ? "row-short" : "");
      const helpBtn = typeof stratHelpBtnHtml === "function" ? stratHelpBtnHtml(p.strategy_id, p.pod_id) : "";
      const slTpBarHtml = _renderSlTpBar(p);

      mobileCardsHtml.push(`
        <div class="desk-pod-card ${rowDirCls}">
          <div class="desk-pod-head">
            <div>
              <div class="desk-pod-title" style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;"><span>${escHtml(formatCoinProfileTitle(p))}${disabledTag}</span>${helpBtn}</div>
              <div class="desk-pod-sub tabular">${p.coin}-SWAP · ${p.timeframe} · ${p.margin_mode === "isolated" ? "逐仓" : "全仓"} ${p.leverage}x · 本金 ${fmtNum(p.initial_usdt, 0)}U</div>
            </div>
            <div class="desk-pod-status-col">
              <div style="display:inline-flex; align-items:center; gap:5px; font-size:11.5px;">
                <span class="dot ${p.running ? "running" : ""}"></span>
                <span class="${p.running ? "pos" : "muted"}" style="font-weight:600;">${p.running ? "运行中" : "已停止"}</span>
              </div>
              <span class="side-pill ${sideCls}">${sideTxt}</span>
            </div>
          </div>
          <div class="desk-pod-metrics">
            <div class="desk-metric">
              <span class="desk-metric-label">本仓权益 (收益率)</span>
              <span class="desk-metric-val tabular">${fmtNum(p.equity_usdt)} U <span class="${clsSigned(p.return_pct)}" style="font-size:11px;">(${fmtNum(p.return_pct, 2, true)}%)</span></span>
            </div>
            <div class="desk-metric">
              <span class="desk-metric-label">未实现盈亏</span>
              <span class="desk-metric-val tabular ${clsSigned(p.unrealized_usdt)}">${fmtNum(p.unrealized_usdt, 2, true)} U</span>
            </div>
            <div class="desk-metric">
              <span class="desk-metric-label">最新价 / 均价 (持仓 ${qtyTxt})</span>
              <span class="desk-metric-val tabular"><span class="${pxCls}">${tickArrow}${markStr}</span>${chgStr} <span class="muted" style="font-weight:400;">/ ${entryStr}</span></span>
            </div>
            <div class="desk-metric">
              <span class="desk-metric-label">成交 / 胜率</span>
              <span class="desk-metric-val tabular">${wrStr}</span>
            </div>
          </div>
          ${slTpBarHtml}
          <div class="desk-pod-signal">
            <span class="muted">最近收线判定</span>
            <div>${evalHtml}</div>
          </div>
          <div class="desk-pod-actions">
            ${mobileActionBtn}
            ${closeBtnDesk}
            <button class="btn btn-sm" data-pod-drill="${p.pod_id}">成交流水</button>
          </div>
        </div>
      `);

      return `
        <tr class="${rowDirCls}">
          <td>
            <div style="display:flex; align-items:center; gap:6px; font-weight:600;"><span>${escHtml(formatCoinProfileTitle(p))}${disabledTag}</span>${helpBtn}</div>
            <div class="muted tabular" style="font-size:11px;">${p.margin_mode === "isolated" ? "逐仓" : "全仓"} ${p.leverage}x · 本金 ${fmtNum(p.initial_usdt, 0)}U</div>
          </td>
          <td class="num">${p.coin}-SWAP · ${p.timeframe}</td>
          <td><span class="side-pill ${sideCls}">${sideTxt}</span> <span class="tabular" style="margin-left:4px;">${qtyTxt}</span></td>
          <td class="num"><span class="${pxCls}">${tickArrow}${markStr}</span>${chgStr}</td>
          <td class="num">${entryStr}</td>
          <td class="num"><span class="${clsSigned(p.unrealized_usdt)}" style="font-weight:600;">${fmtNum(p.unrealized_usdt, 2, true)} U</span></td>
          <td class="sltp-col">${slTpBarHtml || '<span class="muted">-</span>'}</td>
          <td class="num">
            <b>${fmtNum(p.equity_usdt)} U</b>
            <span class="${clsSigned(p.return_pct)}" style="font-size:11px; margin-left:4px;">(${fmtNum(p.return_pct, 2, true)}%)</span>
          </td>
          <td>${evalHtml}</td>
          <td class="num">${wrStr}</td>
          <td>${ctrlHtml}</td>
        </tr>
      `;
    }).join("");
    if (mobileBox) {
      mobileBox.innerHTML = mobileCardsHtml.join("");
    }
  }
  state.prevPrices = nextPrices;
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

function _renderSlTpBar(p) {
  if (!p || p.side === "FLAT") return "";
  const entry = Number(p.entry_price || 0);
  const mark = Number(p.mark_price || 0);
  const sl = Number(p.sl_price || 0);
  if (!(entry > 0 && mark > 0 && sl > 0)) return "";
  const risk = Math.abs(entry - sl);
  if (risk <= 1e-12) return "";
  const isLong = p.side === "LONG";
  let tp = Number(p.tp1_price || 0);
  let tpLbl = "T1";
  if (!(tp > 0 && ((isLong && tp > entry) || (!isLong && tp < entry)))) {
    tp = isLong ? entry + 1.5 * risk : Math.max(0.0001, entry - 1.5 * risk);
    tpLbl = "1.5R";
  }
  const span = Math.abs(tp - sl);
  if (span <= 1e-12) return "";
  const rawPct = isLong ? ((mark - sl) / span) * 100 : ((sl - mark) / span) * 100;
  const pct = Math.max(0, Math.min(100, rawPct));
  const entryPct = Math.max(5, Math.min(95, (risk / span) * 100));
  const isProfit = isLong ? mark >= entry : mark <= entry;
  const fillLeft = Math.min(entryPct, pct);
  const fillWidth = Math.max(2, Math.abs(pct - entryPct));
  const digits = _fillPriceDigits(p.coin);
  return `
    <div class="sltp-wrap" title="开仓均价 ${fmtNum(entry, digits)} · 止损 ${fmtNum(sl, digits)} · ${tpLbl} ${fmtNum(tp, digits)}">
      <div class="sltp-track">
        <div class="sltp-fill ${isProfit ? "is-profit" : "is-loss"}" style="left:${fillLeft.toFixed(1)}%; width:${fillWidth.toFixed(1)}%;"></div>
        <span class="sltp-entry-tick" style="left:${entryPct.toFixed(1)}%;"></span>
        <span class="sltp-dot ${isProfit ? "is-profit" : "is-loss"}" style="left:${pct.toFixed(1)}%;"></span>
      </div>
      <div class="sltp-labels tabular">
        <span class="neg">止损 ${fmtNum(sl, digits)}</span>
        <span class="pos">${tpLbl} ${fmtNum(tp, digits)}</span>
      </div>
    </div>
  `;
}

function renderDeskHeroCurve(curve) {
  const chartEl = $("deskHeroChart");
  if (!chartEl || typeof ensureChart !== "function") return;
  const pts = (curve && Array.isArray(curve.points) && curve.points.length)
    ? curve.points
    : [{ ts: "起始", pnl: 0, eq: Number((curve && curve.initial_usdt) || 0) }];
  const mode = state.deskCurveMode === "eq" ? "eq" : "pnl";
  const values = pts.map((p) => Number(mode === "eq" ? p.eq : p.pnl));
  const dates = pts.map((p) => p.ts);
  const initUsdt = Number((curve && curve.initial_usdt) || 0);
  const baseline = mode === "eq" ? initUsdt : 0;
  const latestVal = values.length ? values[values.length - 1] : baseline;
  const isUp = latestVal >= baseline - 1e-6;
  const strokeColor = isUp ? "#10b981" : "#f05252";
  const areaTop = isUp ? "rgba(16, 185, 129, 0.32)" : "rgba(240, 82, 82, 0.28)";
  const areaMid = isUp ? "rgba(16, 185, 129, 0.10)" : "rgba(240, 82, 82, 0.08)";
  const areaBot = isUp ? "rgba(16, 185, 129, 0.00)" : "rgba(240, 82, 82, 0.00)";
  const glowColor = isUp ? "rgba(16, 185, 129, 0.45)" : "rgba(240, 82, 82, 0.45)";

  const peakEl = $("deskCurvePeak");
  if (peakEl) {
    const pk = Number((curve && curve.peak_pnl_usdt) || 0);
    peakEl.textContent = `峰值 ${fmtNum(pk, 2, true)} U`;
  }

  const ct = typeof getChartTheme === "function"
    ? getChartTheme()
    : { tooltipBg: "#171A20", tooltipBorder: "#353C4A", tooltipText: "#ECEFF4", axisLabel: "#8A94A6", axisLine: "#262B35", splitLine: "#1E232D" };
  const chart = ensureChart("deskHero", "deskHeroChart");
  if (!chart) return;
  const endTag = mode === "eq" ? `${fmtNum(latestVal, 2)} U` : `${fmtNum(latestVal, 2, true)} U`;
  const lastIdx = Math.max(0, values.length - 1);
  chart.setOption({
    backgroundColor: "transparent",
    animationDuration: 320,
    grid: { top: 22, right: 18, bottom: 22, left: 54 },
    tooltip: {
      trigger: "axis",
      confine: true,
      axisPointer: { type: "line", lineStyle: { color: strokeColor, width: 1, type: "dashed", opacity: 0.7 } },
      backgroundColor: ct.tooltipBg,
      borderColor: ct.tooltipBorder,
      textStyle: { color: ct.tooltipText, fontSize: 12 },
      formatter: (params) => {
        const item = Array.isArray(params) ? params[0] : params;
        const p = pts[item.dataIndex];
        if (!p) return "";
        const pnlColor = p.pnl >= 0 ? "#10b981" : "#f05252";
        return `<div style="font-variant-numeric:tabular-nums;">`
          + `<div style="opacity:0.75;margin-bottom:3px;">${escHtml(p.ts)}</div>`
          + `<div>净盈亏：<b style="color:${pnlColor}">${fmtNum(p.pnl, 2, true)} U</b></div>`
          + `<div>策略权益：<b>${fmtNum(p.eq, 2)} U</b></div>`
          + `</div>`;
      },
    },
    xAxis: {
      type: "category",
      boundaryGap: false,
      data: dates,
      axisLine: { lineStyle: { color: ct.axisLine } },
      axisLabel: { color: ct.axisLabel, fontSize: 10.5, hideOverlap: true },
      axisTick: { show: false },
    },
    yAxis: {
      type: "value",
      scale: true,
      splitNumber: 4,
      axisLabel: {
        color: ct.axisLabel,
        fontSize: 10.5,
        formatter: (v) => (mode === "eq" ? `${Number(v).toFixed(0)}` : `${v >= 0 ? "+" : ""}${Number(v).toFixed(0)}`),
      },
      splitLine: { lineStyle: { color: ct.splitLine, type: "dashed" } },
    },
    series: [{
      type: "line",
      data: values,
      smooth: 0.25,
      showSymbol: pts.length <= 2,
      symbolSize: 5,
      lineStyle: { width: 2.5, color: strokeColor, shadowColor: glowColor, shadowBlur: 10 },
      itemStyle: { color: strokeColor },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: areaTop },
          { offset: 0.55, color: areaMid },
          { offset: 1, color: areaBot },
        ]),
      },
      markLine: {
        silent: true,
        symbol: "none",
        lineStyle: { color: ct.axisLabel, type: "dashed", width: 1, opacity: 0.5 },
        label: { show: false },
        data: [{ yAxis: baseline }],
      },
      markPoint: {
        symbol: "circle",
        symbolSize: 7,
        itemStyle: { color: strokeColor, borderColor: ct.tooltipBg, borderWidth: 2 },
        label: {
          show: true,
          position: "top",
          distance: 6,
          formatter: endTag,
          backgroundColor: strokeColor,
          color: "#ffffff",
          fontWeight: 700,
          fontSize: 10.5,
          padding: [2, 6],
          borderRadius: 999,
        },
        data: [{ coord: [lastIdx, latestVal] }],
      },
    }],
  }, false);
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
  return `<button type="button" class="fill-merge-toggle" data-merge-toggle="${escHtml(mergeKey)}" data-count="${n}" aria-expanded="false" title="同一订单被交易所拆分为 ${n} 笔部分成交，点击展开/收起明细">含 ${n} 笔撮合 ▾</button>`;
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
  return {
    btnHtml: `<button type="button" class="fill-formula-toggle" data-formula-toggle="${escHtml(key)}" aria-expanded="false" title="查看本次下单数量的具体计算公式">算量 ▾</button>`,
    panelHtml: `<div class="fill-sizing-note tabular" data-formula-panel="${escHtml(key)}" style="display:none;">${escHtml(formula)}</div>`,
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

function renderFillsTable(data) {
  _syncFillsFilters(data.pods_meta, data.available_coins);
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
  const tbody = $("deskFillsBody");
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
    const mergeKey = `f_${f.id || idx}_${idx}`;
    const hasSub = !isNonTrade && Number(f.fill_count || 1) > 1 && Array.isArray(f.sub_fills) && f.sub_fills.length > 1;
    const mergeBtn = hasSub ? _renderMergeToggleBtn(f, mergeKey) : "";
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

    const fillKey = String(f.id || `${f.ts_bj}_${f.pod_id}_${f.action}_${idx}`);
    mobHtml.push(`
      <div class="fill-mobile-card" data-fill-key="${escHtml(fillKey)}">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div style="display:flex; align-items:center; gap:6px; min-width:0; flex-wrap:wrap;">
            ${_renderActionBadge(f.action)}
            ${holdPillHtml}
            ${mergeBtn}
            ${coinCellHtml}
          </div>
          <span class="muted tabular" style="font-size:11.5px; flex-shrink:0;">${escHtml(f.ts_bj)}</span>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; font-size:12.5px;">
          <div class="tabular">${qtyDetail.primaryHtml}${qtyDetail.subHtml}</div>
          <span style="flex-shrink:0;">净盈亏: ${pnlStr}</span>
        </div>
        ${triggerHtml}
        ${fMob.panelHtml}
        <div style="display:flex; justify-content:space-between; align-items:center; font-size:11.5px; gap:6px; flex-wrap:wrap;" class="muted">
          <span style="display:inline-flex; align-items:center; gap:5px; flex-wrap:wrap;">${reasonMain ? escHtml(reasonMain) + (isNonTrade ? "" : " · ") : ""}${isNonTrade ? "" : `持仓 ${posChange}`}${fMob.btnHtml}</span>
          <span>${isNonTrade ? `权益 ${eqStr}` : `费 ${feeStr} · 权益 ${eqStr}`}</span>
        </div>
        ${hasSub ? `<div class="fill-mobile-sub" data-merge-panel="${escHtml(mergeKey)}" style="display:none;">${_buildSubFillsListHtml(f.sub_fills, d, coinTag)}</div>` : ""}
      </div>
    `);

    const subRowHtml = hasSub
      ? `<tr class="fill-sub-row" data-merge-panel="${escHtml(mergeKey)}" style="display:none;"><td colspan="8">${_buildSubFillsTableHtml(f.sub_fills, d, coinTag)}</td></tr>`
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

const _onDeskPodCtlClick = (ev) => {
  const drillBtn = ev.target.closest("[data-pod-drill]");
  if (drillBtn) {
    openPodFillsDrawer(drillBtn.dataset.podDrill).catch(() => {});
    return;
  }
  const btn = ev.target.closest(".pod-ctl-btn");
  if (!btn) return;
  handleSinglePodAction(btn.dataset.podId, btn.dataset.podAction, btn).catch(() => {});
};
if ($("deskPnlStrip")) {
  $("deskPnlStrip").addEventListener("click", (ev) => {
    const card = ev.target.closest("[data-select-pod]");
    if (!card) return;
    const pid = card.dataset.selectPod || "";
    state.deskSelectedPodId = pid;
    if (state.lastOverview) {
      const allPods = state.lastOverview.pods || [];
      const pods = allPods.filter((p) => p.enabled || p.running || Math.abs(Number(p.virtual_qty || 0)) > 1e-9);
      renderDeskSwitcher(pods, state.lastOverview);
      renderDeskHeroSection(state.lastOverview);
      if (state.eventsFilter) {
        const matched = pid ? allPods.find((x) => x.pod_id === pid) : null;
        state.eventsFilter.podId = pid;
        state.eventsFilter.coin = matched && matched.coin ? String(matched.coin).toUpperCase() : "";
        state.eventsFilter.page = 1;
        _syncEventsPodTabs(pods);
        renderDeskEvents();
      }
    }
  });
}
$("deskPositionsBody").addEventListener("click", _onDeskPodCtlClick);
if ($("deskPositionsMobile")) {
  $("deskPositionsMobile").addEventListener("click", _onDeskPodCtlClick);
}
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
    state.deskCurveMode = btn.dataset.curveMode === "eq" ? "eq" : "pnl";
    document.querySelectorAll("#deskCurveModeSeg .curve-mode-btn").forEach((b) => {
      b.classList.toggle("active", b === btn);
    });
    if (state.lastOverview) {
      renderDeskHeroSection(state.lastOverview);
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
          message: "确认向 OKX 市价平掉所有未平持仓并停止全部运行中的币种策略？",
          detail: "系统将逐个撤销未成交网格挂单、市价平仓结算账本，并停止所有正在运行的交易进程。",
          confirmText: "确认全平并停止",
          tone: "danger",
        })
      : window.confirm("确认向 OKX 市价平掉所有未平持仓并停止全部运行中的策略？");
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
