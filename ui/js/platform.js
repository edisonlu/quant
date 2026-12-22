/* Platform V2 Controller: 5-state Lifecycle, Strategy Detail Drawer, Diagnostics & AI Bypass Audit */
(() => {
  const LC_ORDER = ["draft", "sim", "candidate", "paused", "retired"];
  const LC_LABELS = {
    draft: "草稿/回测",
    sim: "模拟验证中",
    candidate: "实盘候选",
    paused: "已暂停",
    retired: "已淘汰",
  };
  let _lcCache = [];
  let _lcFilter = "";
  let _diagScope = "active";

  function _signedCls(v) {
    const n = Number(v || 0);
    return n > 0.0001 ? "pos" : (n < -0.0001 ? "neg" : "");
  }

  // ===== 1. Strategy Center: 5-State Lifecycle & Detail Drawer =====
  function renderStrategyLifecycle() {
    const grid = $("strategyLifecycleGrid");
    if (!grid) return;
    const rows = _lcFilter ? _lcCache.filter((s) => s.status === _lcFilter) : _lcCache;
    if (!rows.length) {
      grid.innerHTML = `<div class="muted" style="padding:12px 4px;">该状态下暂无策略。</div>`;
      return;
    }
    grid.innerHTML = rows.map((s) => {
      const badgeCls = `lc-badge lc-${escHtml(s.status)}`;
      const pnlStr = `${fmtNum(s.net_pnl_usdt || 0, 2, true)} U`;
      const wrStr = s.win_rate_pct !== null && s.win_rate_pct !== undefined ? `${fmtNum(s.win_rate_pct, 0)}%` : "-";
      const runTag = s.running_pods > 0
        ? `<span class="pos" style="font-size:11px;">● ${s.running_pods} 仓运行中</span>`
        : `<span class="muted" style="font-size:11px;">${s.pod_count ? `${s.pod_count} 个挂载` : "未挂载"}</span>`;
      const noteLine = s.note ? `<div class="lc-note muted">${escHtml(s.note)}</div>` : "";
      return `
        <article class="lc-card" data-lc-open="${escHtml(s.strategy_id)}">
          <div class="lc-card-head">
            <div style="min-width:0;">
              <div class="lc-title">${escHtml(s.name)}</div>
              <div class="muted tabular" style="font-size:11px;">${escHtml(s.default_timeframe)} · ${s.source === "custom" ? "自定义" : "内置"} · ${runTag}</div>
            </div>
            <span class="${badgeCls}">${escHtml(s.status_label || LC_LABELS[s.status] || s.status)}</span>
          </div>
          <div class="lc-metrics tabular">
            <div><span class="muted">闭环</span><b>${s.closed_trades || 0} 笔</b></div>
            <div><span class="muted">胜率</span><b>${wrStr}</b></div>
            <div><span class="muted">净盈亏</span><b class="${_signedCls(s.net_pnl_usdt)}">${pnlStr}</b></div>
            <div><span class="muted">已分配</span><b>${fmtNum(s.allocated_usdt || 0, 0)} U</b></div>
          </div>
          ${noteLine}
        </article>
      `;
    }).join("");
  }

  async function refreshStrategyLifecycle() {
    try {
      const data = await apiFetch("/api/strategies/lifecycle", { cache: "no-store" });
      _lcCache = data.strategies || [];
      renderStrategyLifecycle();
    } catch (_) {}
  }

  function openStratDetailDrawer(strategyId) {
    const s = _lcCache.find((x) => x.strategy_id === strategyId);
    if (!s) return;
    const bd = $("stratDetailBackdrop");
    const dr = $("stratDetailDrawer");
    $("stratDetailTitle").textContent = s.name;
    $("stratDetailSub").textContent = `${s.strategy_id} · ${s.default_timeframe} · ${s.source === "custom" ? "自定义策略" : "内置策略"}`;
    const body = $("stratDetailBody");
    const opts = LC_ORDER.map(
      (k) => `<option value="${k}" ${s.status === k ? "selected" : ""}>${LC_LABELS[k]}</option>`
    ).join("");
    const podsHtml = (s.pods && s.pods.length)
      ? s.pods.map((p) => `<div class="drawer-fill-item" style="display:flex;justify-content:space-between;align-items:center;"><span><b>${escHtml(p.coins.join("/"))}</b> · ${escHtml(p.timeframe)} · ${fmtNum(p.capital_usdt, 0)} U</span><span class="${p.running ? "pos" : "muted"}">${p.running ? "运行中" : (p.enabled ? "已停止" : "待命")}</span></div>`).join("")
      : `<div class="muted" style="font-size:12px;">暂未挂载到任何运行仓位。</div>`;

    const offD = s.offline_diag || null;
    const offHtml = offD ? `
      <div class="panel" style="margin:0;padding:12px;">
        <div style="font-weight:600;font-size:12.5px;margin-bottom:8px;">冻结配置回测 · ${offD.rows.map(r => escHtml(r.coin)).join("/")}（MFE / MAE · 样本 ${offD.samples} 笔）</div>
        <div class="drawer-kpis">
          <div class="drawer-kpi"><div class="drawer-kpi-label">回测净盈亏</div><div class="drawer-kpi-val tabular ${_signedCls(offD.net)}">${fmtNum(offD.net, 2, true)} U</div></div>
          <div class="drawer-kpi"><div class="drawer-kpi-label">MFE 中位数</div><div class="drawer-kpi-val tabular pos">${offD.mfe !== null ? `${fmtNum(offD.mfe, 2)}%` : "-"}</div></div>
          <div class="drawer-kpi"><div class="drawer-kpi-label">MAE 中位数</div><div class="drawer-kpi-val tabular neg">${offD.mae !== null ? `${fmtNum(offD.mae, 2)}%` : "-"}</div></div>
          <div class="drawer-kpi"><div class="drawer-kpi-label">盈利捕获率</div><div class="drawer-kpi-val tabular">${offD.capture !== null ? `${fmtNum(offD.capture, 1)}%` : "-"}</div></div>
        </div>
        ${offD.rows.length > 1 ? offD.rows.map(r => `<div class="muted">${escHtml(r.coin)} · MFE ${r.mfe ?? "—"}% · MAE ${r.mae ?? "—"}% · 捕获率 ${r.capture ?? "—"}%</div>`).join("") : ""}
        ${(offD.regimes && offD.regimes.length) ? `<div style="margin-top:8px;font-size:11.5px;" class="muted">状态适配：${offD.regimes.slice(0, 4).map((r) => `${escHtml(r.coin)}·${escHtml(r.trend)}/${escHtml(r.volatility)} <b class="${_signedCls(r.net)}">${fmtNum(r.net, 1, true)}U</b>`).join(" · ")}</div>` : ""}
      </div>
    ` : "";

    body.innerHTML = `
      <div class="drawer-kpis">
        <div class="drawer-kpi"><div class="drawer-kpi-label">生命周期</div><div class="drawer-kpi-val">${escHtml(s.status_label)}</div></div>
        <div class="drawer-kpi"><div class="drawer-kpi-label">闭环交易</div><div class="drawer-kpi-val tabular">${s.closed_trades || 0} 笔</div></div>
        <div class="drawer-kpi"><div class="drawer-kpi-label">胜率</div><div class="drawer-kpi-val tabular">${s.win_rate_pct !== null && s.win_rate_pct !== undefined ? `${fmtNum(s.win_rate_pct, 0)}%` : "-"}</div></div>
        <div class="drawer-kpi"><div class="drawer-kpi-label">累计净盈亏</div><div class="drawer-kpi-val tabular ${_signedCls(s.net_pnl_usdt)}">${fmtNum(s.net_pnl_usdt || 0, 2, true)} U</div></div>
      </div>
      ${offHtml}
      <div class="panel" style="margin:0;padding:12px;">
        <div style="font-weight:600;font-size:12.5px;margin-bottom:6px;">策略说明</div>
        <div class="muted" style="font-size:12.5px;line-height:1.55;">${escHtml(s.description || "暂无备注说明。")}</div>
      </div>
      <div class="panel" style="margin:0;padding:12px;">
        <div style="font-weight:600;font-size:12.5px;margin-bottom:8px;">更新生命周期状态（5 状态）</div>
        <div class="form-grid" style="grid-template-columns:1fr;">
          <div class="field"><label for="lcStatusSel">目标状态</label><select id="lcStatusSel">${opts}</select></div>
          <div class="field"><label for="lcNoteInput">备注 / 淘汰原因（标记已淘汰时必填）</label><input type="text" id="lcNoteInput" value="${escHtml(s.note || "")}" placeholder="如：样本不足观察中 / 震荡磨损已淘汰" maxlength="200" /></div>
        </div>
        <div class="btn-row" style="margin-top:10px;">
          <button class="btn btn-primary btn-sm" id="btnSaveLifecycle" type="button">保存状态</button>
        </div>
        <div id="lcSaveStatus" class="muted" style="font-size:12px;margin-top:6px;"></div>
      </div>
      <div>
        <div style="font-size:12.5px;font-weight:600;margin-bottom:8px;">关联运行仓位</div>
        <div class="drawer-fill-list">${podsHtml}</div>
      </div>
    `;
    if (bd) bd.classList.add("show");
    if (dr) {
      dr.classList.add("open");
      if (typeof lockPageScroll === "function") lockPageScroll();
    }
    const saveBtn = $("btnSaveLifecycle");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        const stVal = $("lcStatusSel").value;
        const noteVal = $("lcNoteInput").value.trim();
        const stEl = $("lcSaveStatus");
        saveBtn.disabled = true;
        try {
          await apiFetch(`/api/strategies/lifecycle/${encodeURIComponent(s.strategy_id)}`, {
            method: "PUT",
            body: JSON.stringify({ status: stVal, note: noteVal }),
          });
          if (typeof showToast === "function") showToast(`已更新为「${LC_LABELS[stVal]}」`, "ok");
          stEl.textContent = "已保存";
          await refreshStrategyLifecycle();
        } catch (err) {
          stEl.textContent = err.message || "保存失败";
          stEl.className = "neg";
        } finally {
          saveBtn.disabled = false;
        }
      };
    }
  }

  function closeStratDetailDrawer() {
    const bd = $("stratDetailBackdrop");
    const dr = $("stratDetailDrawer");
    if (bd) bd.classList.remove("show");
    if (dr && dr.classList.contains("open")) {
      dr.classList.remove("open");
      if (typeof unlockPageScroll === "function") unlockPageScroll();
    }
  }

  // ===== 2. Strategy Diagnostics (Active vs All + Offline MFE/MAE & Factors) =====
  async function refreshPlatformDiagnostics(scopeOverride) {
    if (scopeOverride === "active" || scopeOverride === "all") _diagScope = scopeOverride;
    const strip = $("diagSummaryStrip");
    if (!strip) return;
    document.querySelectorAll("#diagScopeSeg [data-diag-scope]").forEach((b) => {
      b.classList.toggle("active", b.dataset.diagScope === _diagScope);
    });
    try {
      const data = await apiFetch(`/api/research/diagnostics?scope=${encodeURIComponent(_diagScope)}`, { cache: "no-store" });
      const live = data.live || {};
      strip.innerHTML = `
        <div class="diag-kpi"><span class="muted">闭环交易</span><b class="tabular">${live.closing_trades || 0} 笔</b></div>
        <div class="diag-kpi"><span class="muted">胜率</span><b class="tabular">${live.win_rate_pct !== null && live.win_rate_pct !== undefined ? `${fmtNum(live.win_rate_pct, 1)}%` : "-"}</b></div>
        <div class="diag-kpi"><span class="muted">已实现毛利</span><b class="tabular ${_signedCls(live.gross_pnl_usdt)}">${fmtNum(live.gross_pnl_usdt || 0, 2, true)} U</b></div>
        <div class="diag-kpi"><span class="muted">累计手续费</span><b class="tabular neg">-${fmtNum(live.fees_usdt || 0, 4)} U</b></div>
        <div class="diag-kpi"><span class="muted">资金费损益</span><b class="tabular ${_signedCls(live.funding_usdt)}">${fmtNum(live.funding_usdt || 0, 4, true)} U</b></div>
        <div class="diag-kpi"><span class="muted">总净盈亏</span><b class="tabular ${_signedCls(live.net_pnl_usdt)}">${fmtNum(live.net_pnl_usdt || 0, 2, true)} U</b></div>
      `;
      const insights = data.insights || [];
      insights.push({level:"info",title:"闭环净盈亏 " + fmtNum(live.closed_net_usdt,4,true) + " U",
        detail:"胜率和盈利因子只计完整交易。总净盈亏另含未平仓的已实现损益和费用。" +
          (live.unassigned_funding_usdt ? "未归属资金费 " + fmtNum(live.unassigned_funding_usdt,4,true) + " U，仅计入账户总额。" : "")});
      const inBox = $("diagInsightsList");
      if (inBox) {
        inBox.innerHTML = insights.map((it) => `
          <div class="diag-insight tone-${escHtml(it.level || "info")}">
            <b>${escHtml(it.title)}</b>
            <span>${escHtml(it.detail)}</span>
          </div>
        `).join("");
      }
      const stratBody = $("diagStrategyBody");
      if (stratBody) {
        const sRows = live.by_strategy || [];
        stratBody.innerHTML = sRows.length
          ? sRows.map((x) => `
              <tr>
                <td><b>${escHtml(x.label)}</b></td>
                <td class="num tabular">${x.fills} / ${x.closes}</td>
                <td class="num tabular">${x.win_rate_pct !== null && x.win_rate_pct !== undefined ? `${fmtNum(x.win_rate_pct, 0)}%` : "-"}</td>
                <td class="num tabular ${_signedCls(x.gross)}">${fmtNum(x.gross, 2, true)}</td>
                <td class="num tabular neg">-${fmtNum(x.fees, 4)}</td>
                <td class="num tabular ${_signedCls(x.net)}"><b>${fmtNum(x.net, 2, true)} U</b></td>
                <td class="num tabular">${x.profit_factor !== null && x.profit_factor !== undefined ? fmtNum(x.profit_factor, 2) : "-"}</td>
                <td class="num tabular ${_signedCls(x.without_best_pnl)}">${fmtNum(x.without_best_pnl, 2, true)}</td>
              </tr>
            `).join("")
          : `<tr><td colspan="8" class="muted" style="text-align:center;padding:16px;">暂无成交归因数据。</td></tr>`;
      }

      const off = data.offline || {};
      const offSec = $("diagOfflineSection");
      if (offSec) {
        offSec.style.display = off.has_offline ? "block" : "none";
        if (off.has_offline) {
          const sumBody = $("diagOfflineSummaryBody");
          if (sumBody) {
            sumBody.innerHTML = (off.summary || []).map((r) => `
              <tr>
                <td class="muted">${escHtml(r.source)}</td>
                <td><b>${escHtml(r.strategy)}</b></td>
                <td>${escHtml(r.coin)}</td>
                <td class="num tabular">${r.n}</td>
                <td class="num tabular ${_signedCls(r.net)}">${fmtNum(r.net, 2, true)}</td>
                <td class="num tabular neg">-${fmtNum(r.fees, 2)}</td>
                <td class="num tabular">${r.win !== null ? `${fmtNum(r.win, 0)}%` : "-"}</td>
                <td class="num tabular pos">${r.mfe !== null ? `${fmtNum(r.mfe, 2)}%` : "-"}</td>
                <td class="num tabular neg">${r.mae !== null ? `${fmtNum(r.mae, 2)}%` : "-"}</td>
                <td class="num tabular">${r.capture !== null ? `${fmtNum(r.capture, 0)}%` : "-"}</td>
                <td class="num tabular ${_signedCls(r.no_top5)}">${r.no_top5 !== null ? fmtNum(r.no_top5, 2, true) : "-"}</td>
              </tr>
            `).join("");
          }
          const regBody = $("diagOfflineRegimeBody");
          if (regBody) {
            regBody.innerHTML = (off.regime || []).map((r) => `
              <tr>
                <td>${escHtml(r.strategy)}</td>
                <td>${escHtml(r.coin)}</td>
                <td>${escHtml(r.trend)}</td>
                <td>${escHtml(r.volatility)}</td>
                <td class="num tabular">${r.n}</td>
                <td class="num tabular ${_signedCls(r.net)}">${fmtNum(r.net, 2, true)}</td>
                <td class="num tabular">${r.win !== null ? `${fmtNum(r.win, 0)}%` : "-"}</td>
                <td class="num tabular pos">${r.mfe !== null ? `${fmtNum(r.mfe, 2)}%` : "-"}</td>
                <td class="num tabular neg">${r.mae !== null ? `${fmtNum(r.mae, 2)}%` : "-"}</td>
              </tr>
            `).join("");
          }
          const facBody = $("diagOfflineFactorsBody");
          if (facBody) {
            facBody.innerHTML = (off.factors || []).map((r) => `
              <tr>
                <td class="muted">${escHtml(r.key)}</td>
                <td><b>${escHtml(r.factor)}</b></td>
                <td class="num tabular">${r.n} / ${r.other_n}</td>
                <td class="num tabular ${_signedCls(r.mean)}">${fmtNum(r.mean, 2, true)}</td>
                <td class="num tabular ${_signedCls(r.diff)}"><b>${fmtNum(r.diff, 2, true)}</b></td>
                <td class="num tabular ${_signedCls(r.net)}">${fmtNum(r.net, 2, true)}</td>
              </tr>
            `).join("");
          }
        }
      }
    } catch (err) {
      strip.innerHTML = `<div class="neg" style="font-size:12.5px;">读取体检失败: ${escHtml(err.message)}</div>`;
    }
  }

  // ===== 3. AI Center: Bypass Audit Scorecard & Researcher Diagnosis =====
  function _syncAuditPodSelect() {
    const sel = $("aiAuditPodSelect");
    if (!sel) return;
    const config = state.podsData?.config?.pods;
    const statuses = state.podsData?.proc_status?.pods || {};
    const overview = state.lastOverview?.pods || [];
    const active = Array.isArray(config)
      ? config.filter(p => p.enabled || statuses[p.pod_id]?.running)
      : overview.filter(p => p.enabled || p.running);
    sel.disabled = !active.length;
    $("btnRunBypassAudit").disabled = !active.length;
    const prev = sel.value;
    sel.innerHTML = active.length
      ? active.map((p) => `<option value="${escHtml(p.pod_id)}">${escHtml(p.coins?.[0] || p.coin || p.pod_id)} · ${escHtml(p.timeframe)} · ${escHtml(p.name || p.pod_id)}</option>`).join("")
      : `<option value="">暂无运行仓位</option>`;
    if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
  }

  function _renderAuditCompare(summary) {
    const box = $("aiAuditCompareBox");
    if (!box) return;
    const n = summary.settled_records || 0;
    const groups = [["A 原始", summary.raw], ["B 规则", summary.rule], ["C DeepSeek", summary.filtered]];
    const value = (x) => x == null ? "—" : fmtNum(x, 4, true);
    box.innerHTML = `
      <div class="muted">已配对 ${n} / ${summary.total_records || 0} 笔 · 仅含两组审核均成功且在平仓前完成的闭环交易</div>
      ${n ? `<div class="table-wrap"><table class="ai-compare-table">
        <thead><tr><th>组别</th><th class="num">保留</th><th class="num">胜率</th><th class="num">净收益 U</th><th class="num">较 A 增量 U</th></tr></thead>
        <tbody>${groups.map(([label,g],i) => `<tr><td>${label}</td><td class="num">${g.trades}</td>
          <td class="num">${g.win_rate_pct == null ? "—" : fmtNum(g.win_rate_pct,1)+"%"}</td>
          <td class="num ${_signedCls(g.net_pnl_usdt)}">${value(g.net_pnl_usdt)}</td>
          <td class="num">${i ? value(g.net_pnl_usdt-summary.raw.net_pnl_usdt) : "—"}</td></tr>`).join("")}</tbody>
      </table></div>
      <div class="muted">未通过或等待按跳过计，含手续费和已归属资金费。仅模拟筛选效果，不模拟释放仓位后的再交易。</div>
      <details style="margin-top:10px"><summary>按策略、币种、4H 行情和模型查看</summary>
        ${(summary.segments || []).map(g => `<div style="margin:10px 0;overflow-wrap:anywhere">
          <b>${escHtml(g.label)}</b> · ${g.n} 笔
          <div class="muted tabular">原始 ${value(g.raw)} U　规则增量 ${value(g.rule-g.raw)} U　AI 增量 ${value(g.ai-g.raw)} U</div>
        </div>`).join("")}
      </details>` : ""}
    `;
  }

  const toggle = $("shadowToggle");
  if (toggle) toggle.addEventListener("click", async () => {
    const enabled = toggle.dataset.enabled !== "true";
    if (enabled && !window.confirm("将自动向 DeepSeek 发送新开仓的币种、方向、价格与公开行情，每日最多 12 次，可能计费。确认开启？")) return;
    toggle.disabled = true;
    try {
      await apiFetch("/api/ai/audit/settings", {method:"PUT", body:JSON.stringify({enabled})});
      await refreshAiAudit();
    } catch (err) {
      showToast(err.message, "err");
    } finally { toggle.disabled = false; }
  });

  async function refreshAiAudit() {
    try {
      _syncAuditPodSelect();
      const data = await apiFetch("/api/ai/audit", { cache: "no-store" });
      $("shadowControls").hidden = !data.can_enable;
      if ($("replayPanel")) {
        $("replayPanel").hidden = !data.can_enable;
        if (data.can_enable) window.loadReplayResults?.();
      }
      toggle.dataset.enabled = String(data.enabled);
      toggle.textContent = data.enabled ? "关闭自动审核" : "开启自动审核";
      _renderAuditCompare(data.summary || {});
      const list = $("aiAuditRows");
      if (!list) return;
      const rows = data.records || [];
      const decMap = { APPROVE: ["同意", "pos"], REJECT: ["反对", "neg"], WAIT: ["等待", "warn-txt"] };
      list.innerHTML = rows.length
        ? rows.map((r) => {
            const [dTxt, dCls] = decMap[r.ai_decision] || ["无结果", "muted"];
            const labels = {pending:"审核中", open:"待完整平仓", late:"平仓后返回 · 排除", limit:"达到每日上限",
              timeout:"审核中断", market_error:"行情不足", model_error:"模型不可用"};
            const stTxt = r.status === "settled"
              ? `已结算 <b class="${_signedCls(r.realized_pnl_usdt)}">${fmtNum(r.realized_pnl_usdt, 2, true)} U</b>`
              : `<span class="muted">${labels[r.status] || "未配对"}</span>`;
            const ts = (r.created_at || "").slice(5, 16).replace("T", " ");
            return `
              <div class="ai-audit-row">
                <div class="ai-audit-row-head">
                  <span><b>${escHtml(r.coin)}</b> · ${escHtml(r.timeframe)} · ${escHtml(r.signal_side)} · <span class="${dCls}" style="font-weight:700;">规则 ${decMap[r.rule]?.[0] || "—"} · AI ${dTxt}</span></span>
                  <span class="muted tabular" style="font-size:11.5px;">${escHtml(ts)} UTC · ${escHtml(r.strategy_id)} · ${escHtml(r.model_label || "")}</span>
                </div>
                <div style="font-size:12.5px;margin-top:4px;">${escHtml(r.ai_reason)}</div>
                <div class="muted" style="font-size:11.5px;margin-top:3px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <span>风险：${escHtml(r.ai_risk)}</span>
                  <span class="tabular">${stTxt}</span>
                </div>
              </div>
            `;
          }).join("")
        : `<div class="muted" style="padding:12px 4px;font-size:12.5px;">${data.can_enable ? (data.enabled ? "等待新的普通策略开仓。" : "自动审核已关闭。") : "自动审核仅对主管理员开放。"}规则预览不写入记分卡。</div>`;
    } catch (err) {
      $("aiAuditCompareBox").textContent = "审核数据加载失败，请刷新重试";
      $("aiAuditRows").textContent = "";
      $("shadowControls").hidden = true;
    }
  }

  // Event wiring
  if ($("lifecycleFilterBar")) {
    $("lifecycleFilterBar").addEventListener("click", (ev) => {
      const pill = ev.target.closest("[data-lc-filter]");
      if (!pill) return;
      _lcFilter = pill.dataset.lcFilter || "";
      document.querySelectorAll("#lifecycleFilterBar .filter-pill").forEach((b) => {
        b.classList.toggle("active", b === pill);
      });
      renderStrategyLifecycle();
    });
  }
  if ($("strategyLifecycleGrid")) {
    $("strategyLifecycleGrid").addEventListener("click", (ev) => {
      const card = ev.target.closest("[data-lc-open]");
      if (card) openStratDetailDrawer(card.dataset.lcOpen);
    });
  }
  if ($("btnCloseStratDetail")) $("btnCloseStratDetail").addEventListener("click", closeStratDetailDrawer);
  if ($("stratDetailBackdrop")) $("stratDetailBackdrop").addEventListener("click", closeStratDetailDrawer);
  if ($("btnRefreshDiagnostics")) $("btnRefreshDiagnostics").addEventListener("click", () => refreshPlatformDiagnostics());
  if ($("diagScopeSeg")) {
    $("diagScopeSeg").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-diag-scope]");
      if (btn) refreshPlatformDiagnostics(btn.dataset.diagScope);
    });
  }
  if ($("btnRefreshAiAudit")) $("btnRefreshAiAudit").addEventListener("click", refreshAiAudit);

  if ($("btnRunBypassAudit")) {
    $("btnRunBypassAudit").addEventListener("click", async () => {
      const sel = $("aiAuditPodSelect");
      const pid = sel ? sel.value : "";
      if (!pid) {
        if (typeof showToast === "function") showToast("请先选择一个运行中的策略仓", "warn");
        return;
      }
      const btn = $("btnRunBypassAudit");
      btn.disabled = true;
      try {
        const result = await apiFetch("/api/ai/audit/evaluate", {
          method: "POST",
          body: JSON.stringify({ pod_id: pid }),
        });
        $("auditPreview").textContent = "规则预览（不计分） · " + result.preview.reason;
        await refreshAiAudit();
      } catch (err) {
        if (typeof showToast === "function") showToast(`评估失败: ${err.message}`, "err");
      } finally {
        btn.disabled = false;
      }
    });
  }

  if ($("btnRunAiDiagnose")) {
    $("btnRunAiDiagnose").addEventListener("click", async () => {
      const btn = $("btnRunAiDiagnose");
      const box = $("aiDiagnoseResult");
      btn.disabled = true;
      btn.textContent = "诊断中...";
      try {
        const res = await apiFetch("/api/ai/diagnose", { method: "POST" });
        const rp = res.report || {};
        box.innerHTML = `
          <div style="margin-bottom:8px;">
            <b style="color:var(--ink-primary);font-size:14px;">${escHtml(rp.headline || "")}</b>
            <span class="muted" style="font-size:11.5px;margin-left:8px;">${escHtml(rp.model_label || "")}</span>
          </div>
          <ul style="margin:0 0 10px;padding-left:18px;color:var(--ink-body);">
            ${(rp.findings || []).map((x) => `<li style="margin-bottom:4px;">${escHtml(x)}</li>`).join("")}
          </ul>
          <div style="padding:10px 12px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);color:var(--ink-body);">
            <b style="display:block;margin-bottom:4px;font-size:12.5px;">可执行建议</b>
            ${(rp.recommendations || []).map((x) => `<div style="font-size:12.5px;margin-bottom:3px;">• ${escHtml(x)}</div>`).join("")}
          </div>
        `;
      } catch (err) {
        box.innerHTML = `<span class="neg">诊断失败：${escHtml(err.message)}</span>`;
      } finally {
        btn.disabled = false;
        btn.textContent = "生成诊断报告";
      }
    });
  }

  window.refreshStrategyLifecycle = refreshStrategyLifecycle;
  window.refreshPlatformDiagnostics = refreshPlatformDiagnostics;
  window.refreshAiAudit = refreshAiAudit;
})();
