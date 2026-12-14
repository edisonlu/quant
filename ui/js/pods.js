// Multi-Pod View
async function loadPods(opts = {}) {
  const [stratRes, podsRes] = await Promise.all([
    apiFetch("/api/strategies"),
    apiFetch("/api/pods"),
  ]);
  state.strategies = stratRes.strategies || [];
  state.podsData = podsRes;
  renderPodsView(opts);
}

function setPodsBanner(kind, text) {
  const el = $("podsBanner");
  if (!text) {
    el.className = "status-banner";
    el.textContent = "";
    return;
  }
  el.className = `status-banner show ${kind}`;
  el.textContent = text;
}

function findStrategySpec(strategyId) {
  return (state.strategies || []).find((s) => s.strategy_id === strategyId) || null;
}

function isCustomStrategyId(strategyId) {
  const spec = findStrategySpec(strategyId);
  return Boolean((spec && spec.is_custom) || String(strategyId || "").startsWith("cust_"));
}

function defaultParamsForStrategy(strategyId, timeframe, leverage) {
  const lev = Number(leverage) || 3;
  const spec = findStrategySpec(strategyId);
  if (spec && spec.is_custom) {
    const dp = spec.default_params || {};
    const defLev = Number(dp.max_leverage ?? 1.5);
    return {
      ...dp,
      max_leverage: Number(Math.min(defLev, lev).toFixed(2)),
    };
  }
  if (strategyId === "perp_candle_flip") {
    return {
      tp_roi_pct: 0.10,
      sl_roi_pct: 0.15,
      margin_fraction: 0.35,
      ema_period: 200,
      atr_period: 14,
      min_body_atr: 0.5,
      min_streak: 1,
      require_engulfing: true,
      min_vol_ratio: 0.0,
      ...(spec && spec.default_params ? spec.default_params : {}),
    };
  }
  if (strategyId === "perp_trend_grid") {
    const maxLevGrid = Number(Math.min(1.5, lev).toFixed(2));
    return {
      levels: 5,
      atr_mult: 1.2,
      step_min_pct: 0.012,
      step_max_pct: 0.035,
      ema_period: 200,
      atr_period: 24,
      er_period: 24,
      er_pause_threshold: 0.35,
      cooldown_bars: 4,
      ...(spec && spec.default_params ? spec.default_params : {}),
      max_leverage: maxLevGrid,
    };
  }
  const maxLev = Number(Math.min(1.5, lev).toFixed(2));
  return ["5M", "15M", "1H"].includes(String(timeframe || "").toUpperCase())
    ? { donchian_period: 40, er_threshold: 0.30, trail_atr_mult: 3.5, risk_per_trade: 0.012, max_leverage: maxLev }
    : { donchian_period: 25, er_threshold: 0.28, trail_atr_mult: 3.0, risk_per_trade: 0.012, max_leverage: maxLev };
}

function _customDefaultMaxLev(strategyId) {
  const spec = findStrategySpec(strategyId);
  return Number(spec && spec.default_params ? (spec.default_params.max_leverage ?? 1.5) : 1.5);
}

function renderStrategyParamFields(strategyId, params = {}, dll = 0, lockTradingAttr = "") {
  if (isCustomStrategyId(strategyId)) {
    const spec = findStrategySpec(strategyId);
    const summary = spec ? (spec.summary || spec.description || "") : "自定义策略";
    const defaultLev = _customDefaultMaxLev(strategyId);
    return `
      <div class="custom-strat-note">
        <div style="font-weight:600; color:var(--text-main); margin-bottom:2px;">自定义策略规则摘要</div>
        <div>${escHtml(summary)}</div>
      </div>
      <div class="field">
        <label>名义杠杆上限 (x)</label>
        <input type="number" class="pod-maxlev" step="0.1" min="0.1" max="100" value="${params.max_leverage ?? defaultLev}" ${lockTradingAttr} />
      </div>
      <div class="field">
        <label>日亏损熔断 (0=关)</label>
        <input type="number" class="pod-dll" step="0.01" min="0" max="0.5" placeholder="0" value="${dll ?? 0}" ${lockTradingAttr} />
      </div>
    `;
  }
  if (strategyId === "perp_trend_grid") {
    return `
      <div class="field">
        <label>网格层数 / 名义杠杆</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-levels" step="1" min="2" max="20" value="${params.levels ?? 5}" ${lockTradingAttr} />
          <input type="number" class="pod-maxlev" step="0.1" min="0.2" max="100" value="${params.max_leverage ?? 1.5}" ${lockTradingAttr} />
        </div>
      </div>
      <div class="field">
        <label>ATR倍数 / 顺势EMA</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-atrmult" step="0.1" min="0.2" max="5" value="${params.atr_mult ?? 1.2}" ${lockTradingAttr} />
          <input type="number" class="pod-ema" step="10" min="10" max="1000" value="${params.ema_period ?? 200}" ${lockTradingAttr} />
        </div>
      </div>
      <div class="field">
        <label>最小格距 / 最大格距</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-stepmin" step="0.002" min="0.002" max="0.2" value="${params.step_min_pct ?? 0.012}" ${lockTradingAttr} />
          <input type="number" class="pod-stepmax" step="0.005" min="0.005" max="0.5" value="${params.step_max_pct ?? 0.035}" ${lockTradingAttr} />
        </div>
      </div>
      <div class="field">
        <label>ER暂停阈值 / 日熔断(0=关)</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-erpause" step="0.01" min="0.05" max="1" value="${params.er_pause_threshold ?? 0.35}" ${lockTradingAttr} />
          <input type="number" class="pod-dll" step="0.01" min="0" max="0.2" placeholder="0" value="${dll ?? 0}" ${lockTradingAttr} />
        </div>
      </div>
    `;
  }
  if (strategyId === "perp_candle_flip") {
    const engulf = params.require_engulfing !== false;
    return `
      <div class="field">
        <label>止盈 ROI / 止损 ROI</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-tp" step="0.01" min="0.01" max="2" value="${params.tp_roi_pct ?? 0.10}" ${lockTradingAttr} title="如 0.10 表示 +10% 保证金止盈" />
          <input type="number" class="pod-sl" step="0.01" min="0.01" max="0.95" value="${params.sl_roi_pct ?? 0.15}" ${lockTradingAttr} title="如 0.15 表示 -15% 保证金止损" />
        </div>
      </div>
      <div class="field">
        <label>保证金占比 / EMA</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-mfrac" step="0.05" min="0.05" max="1" value="${params.margin_fraction ?? 0.35}" ${lockTradingAttr} title="每笔占用本金比例 (0.35 = 35%)" />
          <input type="number" class="pod-ema" step="10" min="0" max="1000" value="${params.ema_period ?? 200}" ${lockTradingAttr} title="0 表示关闭顺势均线过滤" />
        </div>
      </div>
      <div class="field">
        <label>实体 ATR 倍数 / 连根</label>
        <div style="display:flex;gap:6px;">
          <input type="number" class="pod-bodyatr" step="0.1" min="0" max="5" value="${params.min_body_atr ?? 0.5}" ${lockTradingAttr} />
          <input type="number" class="pod-streak" step="1" min="1" max="10" value="${params.min_streak ?? 1}" ${lockTradingAttr} />
        </div>
      </div>
      <div class="field">
        <label>吞没形态 / 日熔断(0=关)</label>
        <div style="display:flex;gap:6px;">
          <select class="pod-engulf" ${lockTradingAttr}>
            <option value="1" ${engulf ? "selected" : ""}>吞没: 是</option>
            <option value="0" ${!engulf ? "selected" : ""}>吞没: 否</option>
          </select>
          <input type="number" class="pod-dll" step="0.01" min="0" max="0.2" placeholder="0" value="${dll ?? 0}" ${lockTradingAttr} />
        </div>
      </div>
    `;
  }
  return `
    <div class="field">
      <label>单笔止损风险</label>
      <input type="number" class="pod-risk" step="0.001" min="0.002" max="0.05" value="${params.risk_per_trade ?? 0.012}" ${lockTradingAttr} />
    </div>
    <div class="field">
      <label>名义杠杆上限</label>
      <input type="number" class="pod-maxlev" step="0.1" min="0.2" max="100" value="${params.max_leverage ?? 1.5}" ${lockTradingAttr} />
    </div>
    <div class="field">
      <label>Donchian / ER</label>
      <div style="display:flex;gap:6px;">
        <input type="number" class="pod-dc" min="5" max="100" value="${params.donchian_period ?? 25}" ${lockTradingAttr} />
        <input type="number" class="pod-er" step="0.01" min="0" max="1" value="${params.er_threshold ?? 0.28}" ${lockTradingAttr} />
      </div>
    </div>
    <div class="field">
      <label>移动止损 / 日熔断(0=关)</label>
      <div style="display:flex;gap:6px;">
        <input type="number" class="pod-trail" step="0.5" min="1" max="10" value="${params.trail_atr_mult ?? 3.0}" ${lockTradingAttr} />
        <input type="number" class="pod-dll" step="0.01" min="0" max="0.2" placeholder="0" value="${dll ?? 0}" ${lockTradingAttr} />
      </div>
    </div>
  `;
}

function collectPodFromCard(card, base = {}) {
  const coins = card.querySelector(".pod-coins").value
    .split(",")
    .map((s) => s.trim().toUpperCase())
    .filter(Boolean);
  const uniqCoins = [...new Set(coins)];
  const strategyId = card.querySelector(".pod-strategy").value || "perp_atr_trend";
  const dllEl = card.querySelector(".pod-dll");
  const dllVal = dllEl ? Number(dllEl.value) : Number(base.daily_loss_limit_pct ?? 0);

  let params;
  if (isCustomStrategyId(strategyId)) {
    const spec = findStrategySpec(strategyId);
    const baseParams = base.strategy_id === strategyId ? (base.params || {}) : ((spec && spec.default_params) || {});
    const maxLevEl = card.querySelector(".pod-maxlev");
    const specDefLev = _customDefaultMaxLev(strategyId);
    params = {
      ...baseParams,
      max_leverage: maxLevEl ? Number(maxLevEl.value) : Number(baseParams.max_leverage ?? specDefLev),
    };
  } else if (strategyId === "perp_trend_grid") {
    params = {
      ...(base.strategy_id === strategyId ? (base.params || {}) : {}),
      levels: Number(card.querySelector(".pod-levels").value),
      max_leverage: Number(card.querySelector(".pod-maxlev").value),
      atr_mult: Number(card.querySelector(".pod-atrmult").value),
      ema_period: Number(card.querySelector(".pod-ema").value),
      step_min_pct: Number(card.querySelector(".pod-stepmin").value),
      step_max_pct: Number(card.querySelector(".pod-stepmax").value),
      er_pause_threshold: Number(card.querySelector(".pod-erpause").value),
      atr_period: Number((base.params && base.params.atr_period) ?? 24),
      er_period: Number((base.params && base.params.er_period) ?? 24),
      cooldown_bars: Number((base.params && base.params.cooldown_bars) ?? 4),
    };
  } else if (strategyId === "perp_candle_flip") {
    params = {
      ...(base.strategy_id === strategyId ? (base.params || {}) : {}),
      tp_roi_pct: Number(card.querySelector(".pod-tp").value),
      sl_roi_pct: Number(card.querySelector(".pod-sl").value),
      margin_fraction: Number(card.querySelector(".pod-mfrac").value),
      ema_period: Number(card.querySelector(".pod-ema").value),
      atr_period: Number((base.params && base.params.atr_period) ?? 14),
      min_body_atr: Number(card.querySelector(".pod-bodyatr").value),
      min_streak: Number(card.querySelector(".pod-streak").value),
      require_engulfing: card.querySelector(".pod-engulf").value === "1",
      min_vol_ratio: Number((base.params && base.params.min_vol_ratio) ?? 0.0),
    };
  } else {
    params = {
      ...(base.strategy_id === strategyId ? (base.params || {}) : {}),
      donchian_period: Number(card.querySelector(".pod-dc").value),
      er_threshold: Number(card.querySelector(".pod-er").value),
      trail_atr_mult: Number(card.querySelector(".pod-trail").value),
      risk_per_trade: Number(card.querySelector(".pod-risk").value),
      max_leverage: Number(card.querySelector(".pod-maxlev").value),
    };
  }

  return {
    pod_id: card.dataset.podId || base.pod_id,
    name: card.querySelector(".pod-name").value.trim(),
    enabled: card.querySelector(".pod-enabled").checked,
    account: base.account || "default",
    initial_capital_usdt: Number(card.querySelector(".pod-capital").value),
    margin_mode: card.querySelector(".pod-margin-mode")?.value || base.margin_mode || "isolated",
    leverage: Number(card.querySelector(".pod-lev").value),
    strategy_id: strategyId,
    timeframe: card.querySelector(".pod-tf").value || "4H",
    coins: uniqCoins,
    daily_loss_limit_pct: dllVal,
    params,
  };
}

function captureDirtyPodDrafts() {
  const drafts = {};
  document.querySelectorAll("#podsCardGrid .pod-card.dirty").forEach((card) => {
    const pid = card.dataset.podId;
    if (!pid) return;
    drafts[pid] = collectPodFromCard(card);
  });
  return drafts;
}

function getDirtyPodIds() {
  return Array.from(document.querySelectorAll("#podsCardGrid .pod-card.dirty"))
    .map((c) => c.dataset.podId)
    .filter(Boolean);
}

function diffPodCard(card, origPod) {
  const cur = collectPodFromCard(card, origPod);
  const op = origPod.params || {};
  const cp = cur.params || {};
  const nameChanged = cur.name !== String(origPod.name || "").trim();
  const enabledChanged = cur.enabled !== Boolean(origPod.enabled);

  let paramsChanged = cur.strategy_id !== (origPod.strategy_id || "perp_atr_trend");
  if (!paramsChanged) {
    if (isCustomStrategyId(cur.strategy_id)) {
      const defLev = Number(op.max_leverage ?? _customDefaultMaxLev(origPod.strategy_id || cur.strategy_id));
      paramsChanged = Math.abs((Number.isFinite(cp.max_leverage) ? cp.max_leverage : -1) - defLev) > 1e-6;
    } else if (cur.strategy_id === "perp_candle_flip") {
      paramsChanged = (
        Math.abs((Number.isFinite(cp.tp_roi_pct) ? cp.tp_roi_pct : -1) - Number(op.tp_roi_pct ?? 0.10)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.sl_roi_pct) ? cp.sl_roi_pct : -1) - Number(op.sl_roi_pct ?? 0.15)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.margin_fraction) ? cp.margin_fraction : -1) - Number(op.margin_fraction ?? 0.35)) > 1e-6 ||
        cp.ema_period !== Number(op.ema_period ?? 200) ||
        Math.abs((Number.isFinite(cp.min_body_atr) ? cp.min_body_atr : -1) - Number(op.min_body_atr ?? 0.5)) > 1e-6 ||
        cp.min_streak !== Number(op.min_streak ?? 1) ||
        Boolean(cp.require_engulfing) !== Boolean(op.require_engulfing !== false)
      );
    } else if (cur.strategy_id === "perp_trend_grid") {
      paramsChanged = (
        cp.levels !== Number(op.levels ?? 5) ||
        Math.abs((Number.isFinite(cp.max_leverage) ? cp.max_leverage : -1) - Number(op.max_leverage ?? 1.5)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.atr_mult) ? cp.atr_mult : -1) - Number(op.atr_mult ?? 1.2)) > 1e-6 ||
        cp.ema_period !== Number(op.ema_period ?? 200) ||
        Math.abs((Number.isFinite(cp.step_min_pct) ? cp.step_min_pct : -1) - Number(op.step_min_pct ?? 0.012)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.step_max_pct) ? cp.step_max_pct : -1) - Number(op.step_max_pct ?? 0.035)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.er_pause_threshold) ? cp.er_pause_threshold : -1) - Number(op.er_pause_threshold ?? 0.35)) > 1e-6
      );
    } else {
      paramsChanged = (
        cp.donchian_period !== Number(op.donchian_period ?? 25) ||
        Math.abs((Number.isFinite(cp.er_threshold) ? cp.er_threshold : -1) - Number(op.er_threshold ?? 0.28)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.trail_atr_mult) ? cp.trail_atr_mult : -1) - Number(op.trail_atr_mult ?? 3.0)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.risk_per_trade) ? cp.risk_per_trade : -1) - Number(op.risk_per_trade ?? 0.012)) > 1e-6 ||
        Math.abs((Number.isFinite(cp.max_leverage) ? cp.max_leverage : -1) - Number(op.max_leverage ?? 1.5)) > 1e-6
      );
    }
  }

  const tradingChanged = (
    paramsChanged ||
    Math.abs((Number.isFinite(cur.initial_capital_usdt) ? cur.initial_capital_usdt : -1) - Number(origPod.initial_capital_usdt || 0)) > 1e-6 ||
    cur.margin_mode !== (origPod.margin_mode || "isolated") ||
    cur.coins.join(",") !== (origPod.coins || []).join(",") ||
    cur.timeframe !== (origPod.timeframe || "4H") ||
    cur.leverage !== Number(origPod.leverage) ||
    Math.abs((Number.isFinite(cur.daily_loss_limit_pct) ? cur.daily_loss_limit_pct : -1) - Number(origPod.daily_loss_limit_pct ?? 0)) > 1e-6
  );
  return {
    cur,
    nameChanged,
    enabledChanged,
    tradingChanged,
    isDirty: nameChanged || enabledChanged || tradingChanged,
  };
}

function validatePodCardData(cur, origPod, allSavedPods, savedBudget) {
  const p = cur.params || {};
  if (!cur.name) return "方案名称不能为空";
  if (!Number.isFinite(cur.initial_capital_usdt) || cur.initial_capital_usdt <= 0) return "原始本金必须大于 0";
  if (!cur.coins.length) return "请选择交易币种";
  if (!Number.isInteger(cur.leverage) || cur.leverage < 1 || cur.leverage > 100) return "杠杆倍数需为 1–100 的整数";
  const capInst = (typeof _getCapInstruments === "function" ? _getCapInstruments() : []).find((x) => x.coin === cur.coins[0]);
  if (capInst && capInst.max_lever && cur.leverage > Number(capInst.max_lever)) {
    return `${cur.coins[0]} 在 OKX 合约最大支持 ${capInst.max_lever}x 杠杆`;
  }

  if (isCustomStrategyId(cur.strategy_id)) {
    if (!Number.isFinite(p.max_leverage) || p.max_leverage <= 0 || p.max_leverage > cur.leverage) {
      return `名义杠杆上限 (${p.max_leverage}x) 需 > 0 且不能大于杠杆倍数 (${cur.leverage}x)`;
    }
  } else if (cur.strategy_id === "perp_candle_flip") {
    if (!Number.isFinite(p.tp_roi_pct) || p.tp_roi_pct <= 0 || p.tp_roi_pct > 5.0) return "止盈 ROI 需在 0.01–5.0 之间";
    if (!Number.isFinite(p.sl_roi_pct) || p.sl_roi_pct <= 0 || p.sl_roi_pct > 0.95) return "止损 ROI 需在 0.01–0.95 之间";
    if (!Number.isFinite(p.margin_fraction) || p.margin_fraction <= 0 || p.margin_fraction > 1.0) return "单笔保证金占比需在 0.05–1.0 之间";
    if (!Number.isInteger(p.ema_period) || p.ema_period < 0) return "EMA 周期需为 >= 0 的整数";
    if (!Number.isFinite(p.min_body_atr) || p.min_body_atr < 0) return "实体 ATR 倍数需 >= 0";
    if (!Number.isInteger(p.min_streak) || p.min_streak < 1) return "连根数需为 >= 1 的整数";
  } else if (cur.strategy_id === "perp_trend_grid") {
    if (!Number.isInteger(p.levels) || p.levels < 2 || p.levels > 20) return "网格层数需为 2–20 的整数";
    if (!Number.isFinite(p.max_leverage) || p.max_leverage <= 0 || p.max_leverage > cur.leverage) {
      return `满网名义杠杆上限 (${p.max_leverage}x) 需 > 0 且不能大于杠杆倍数 (${cur.leverage}x)`;
    }
    if (!Number.isFinite(p.atr_mult) || p.atr_mult <= 0) return "ATR 倍数必须大于 0";
    if (!Number.isInteger(p.ema_period) || p.ema_period < 10) return "EMA 周期需为 >= 10 的整数";
    if (!Number.isFinite(p.step_min_pct) || p.step_min_pct < 0.002 || p.step_min_pct > 0.2) return "最小格距需在 0.002–0.20 之间";
    if (!Number.isFinite(p.step_max_pct) || p.step_max_pct < p.step_min_pct || p.step_max_pct > 0.5) return "最大格距需 >= 最小格距 且 <= 0.50";
    if (!Number.isFinite(p.er_pause_threshold) || p.er_pause_threshold <= 0 || p.er_pause_threshold > 1.0) return "ER 暂停阈值需在 (0, 1] 之间";
  } else {
    if (!Number.isFinite(p.max_leverage) || p.max_leverage <= 0 || p.max_leverage > cur.leverage) {
      return `名义杠杆上限 (${p.max_leverage}x) 需 > 0 且不能大于杠杆倍数 (${cur.leverage}x)`;
    }
    if (!Number.isFinite(p.risk_per_trade) || p.risk_per_trade < 0.001 || p.risk_per_trade > 0.2) {
      return "单笔止损风险需在 0.001–0.20 之间";
    }
    if (!Number.isInteger(p.donchian_period) || p.donchian_period < 2) return "Donchian 周期需为 >= 2 的整数";
    if (!Number.isFinite(p.er_threshold) || p.er_threshold < 0 || p.er_threshold > 1) return "ER 阈值需在 0–1 之间";
    if (!Number.isFinite(p.trail_atr_mult) || p.trail_atr_mult <= 0) return "移动止损 ATR 倍数必须大于 0";
  }

  if (!Number.isFinite(cur.daily_loss_limit_pct) || cur.daily_loss_limit_pct < 0 || cur.daily_loss_limit_pct > 0.5) {
    return "日熔断比例需在 0–0.5 之间";
  }
  if (cur.enabled) {
    const otherSavedEnabledSum = allSavedPods
      .filter((x) => x.pod_id !== origPod.pod_id && x.enabled)
      .reduce((acc, x) => acc + Number(x.initial_capital_usdt || 0), 0);
    if (otherSavedEnabledSum + cur.initial_capital_usdt > savedBudget + 1e-6) {
      const left = Math.max(0, savedBudget - otherSavedEnabledSum);
      return `已启用本金累计超出总上限（本仓当前最多可分配 ${fmtNum(left)} U）`;
    }
  }
  return "";
}

function resetPodCardToSaved(card, origPod) {
  const isRunning = card.dataset.running === "1";
  const hasOpenPos = card.dataset.openPos === "1";
  const lockAttr = (isRunning && hasOpenPos) ? 'disabled title="持仓中不可修改交易参数，避免影响移动止损与保证金"' : "";
  card.querySelector(".pod-enabled").checked = Boolean(origPod.enabled);
  card.querySelector(".pod-name").value = origPod.name || "";
  card.querySelector(".pod-capital").value = origPod.initial_capital_usdt;
  card.querySelector(".pod-coins").value = (origPod.coins || []).join(",");
  card.querySelector(".pod-strategy").value = origPod.strategy_id || "perp_atr_trend";
  card.querySelector(".pod-tf").value = origPod.timeframe || "4H";
  const mmSel = card.querySelector(".pod-margin-mode");
  if (mmSel) mmSel.value = origPod.margin_mode || "isolated";
  card.querySelector(".pod-lev").value = origPod.leverage;
  const paramBox = card.querySelector(".pod-params-grid");
  if (paramBox) {
    paramBox.innerHTML = renderStrategyParamFields(
      origPod.strategy_id || "perp_atr_trend",
      origPod.params || {},
      origPod.daily_loss_limit_pct ?? 0,
      lockAttr
    );
  }
}

function syncGlobalPodButtons() {
  const pd = state.podsData;
  const pods = (pd && pd.config && pd.config.pods) || [];
  const podsProc = (pd && pd.proc_status && pd.proc_status.pods) || {};
  const startableCnt = pods.filter((p) => p.enabled && !(podsProc[p.pod_id] && podsProc[p.pod_id].running)).length;
  const runningCnt = pods.filter((p) => podsProc[p.pod_id] && podsProc[p.pod_id].running).length;

  for (const btn of [$("btnPodsStart"), $("btnStartDemo")]) {
    if (!btn) continue;
    btn.disabled = startableCnt === 0;
    btn.title = startableCnt === 0 ? "没有待启动的已启用独立仓" : "";
  }
  for (const btn of [$("btnPodsStop"), $("btnStopDemo")]) {
    if (!btn) continue;
    btn.disabled = runningCnt === 0;
    btn.title = runningCnt === 0 ? "当前没有运行中的独立仓" : "";
  }

  const btnBudget = $("btnSaveBudget");
  const inBudget = $("inTotalBudget");
  if (btnBudget && inBudget && pd && pd.config) {
    const savedBudget = Number(pd.config.total_budget_usdt || 1000);
    const curBudget = Number(inBudget.value);
    const savedEnabledSum = pods
      .filter((p) => p.enabled)
      .reduce((acc, p) => acc + Number(p.initial_capital_usdt || 0), 0);
    const changed = Number.isFinite(curBudget) && Math.abs(curBudget - savedBudget) > 1e-6;
    const valid = Number.isFinite(curBudget) && curBudget > 0 && curBudget + 1e-6 >= savedEnabledSum;
    btnBudget.disabled = !changed || !valid;
    if (Number.isFinite(curBudget) && curBudget + 1e-6 < savedEnabledSum) {
      btnBudget.title = `总上限不能低于当前已启用仓位之和 (${fmtNum(savedEnabledSum)} U)`;
    } else {
      btnBudget.title = changed ? "保存总仓位资金上限" : "上限未修改";
    }
  }
}

function syncPodCardState(card) {
  const pd = state.podsData;
  if (!pd || !pd.config) return;
  const pods = pd.config.pods || [];
  const savedBudget = Number(pd.config.total_budget_usdt || 1000);
  const pid = card.dataset.podId;
  const origPod = pods.find((x) => x.pod_id === pid);
  if (!origPod) return;

  const isRunning = card.dataset.running === "1";
  const hasOpenPos = card.dataset.openPos === "1";
  const { cur, nameChanged, tradingChanged, isDirty } = diffPodCard(card, origPod);
  const errMsg = isDirty ? validatePodCardData(cur, origPod, pods, savedBudget) : "";

  card.classList.toggle("dirty", isDirty);
  card.classList.toggle("disabled", !cur.enabled);

  const dirtyBadge = card.querySelector(".pod-dirty-badge");
  if (dirtyBadge) dirtyBadge.style.display = isDirty ? "inline-block" : "none";

  const saveBtn = card.querySelector(".pod-save-btn");
  const resetBtn = card.querySelector(".pod-reset-btn");
  const hintEl = card.querySelector(".pod-card-hint");
  const ctlBtn = card.querySelector(".pod-card-ctl");
  const actBtns = card.querySelectorAll(".pod-activate-btn");
  const delBtn = card.querySelector(".pod-del-btn");

  if (saveBtn) {
    saveBtn.disabled = !isDirty || Boolean(errMsg);
    if (isRunning && tradingChanged) {
      saveBtn.textContent = "保存并重启生效";
    } else if (isRunning && nameChanged && !tradingChanged) {
      saveBtn.textContent = "保存名称";
    } else {
      saveBtn.textContent = "保存配置";
    }
  }
  if (resetBtn) {
    resetBtn.disabled = !isDirty;
  }
  if (hintEl) {
    if (errMsg) {
      hintEl.className = "pod-card-hint err";
      hintEl.textContent = `⚠ ${errMsg}`;
    } else if (isRunning && hasOpenPos) {
      hintEl.className = "pod-card-hint";
      hintEl.textContent = "持仓中 · 交易参数已锁定（仅可改备注）";
    } else if (isRunning && tradingChanged) {
      hintEl.className = "pod-card-hint";
      hintEl.textContent = "空仓运行中 · 保存后自动重启切换";
    } else if (isRunning) {
      hintEl.className = "pod-card-hint";
      hintEl.textContent = "空仓运行中 · 可调整参数后一键保存并重启";
    } else if (isDirty) {
      hintEl.className = "pod-card-hint";
      hintEl.textContent = "方案有未保存修改";
    } else {
      hintEl.className = "pod-card-hint";
      hintEl.textContent = origPod.enabled ? "当前激活方案 · 就绪" : "待命备选方案（不占资金上限）";
    }
  }

  if (ctlBtn && !isRunning) {
    const blockStart = !origPod.enabled || isDirty;
    ctlBtn.disabled = blockStart;
    if (!origPod.enabled) {
      ctlBtn.title = "未勾选启用，请先启用并保存后再启动";
    } else if (isDirty) {
      ctlBtn.title = "方案有未保存修改，请先保存或还原后再启动";
    } else {
      ctlBtn.title = "";
    }
  }
  actBtns.forEach((b) => {
    b.disabled = isDirty;
    b.title = isDirty ? "请先保存或还原当前修改后再切换方案" : "";
  });
  if (delBtn) {
    const blockDel = isRunning || hasOpenPos || isDirty;
    delBtn.disabled = blockDel;
    if (isRunning) {
      delBtn.title = "运行中不可删除，请先停止";
    } else if (hasOpenPos) {
      delBtn.title = "账本仍有未平持仓，请先平仓后再删除";
    } else if (isDirty) {
      delBtn.title = "请先保存或还原修改后再删除";
    } else {
      delBtn.title = "";
    }
  }

  updateBudgetMeter();
  syncGlobalPodButtons();
}

function _getCapInstruments() {
  const list = state.okxCaps && Array.isArray(state.okxCaps.instruments) ? state.okxCaps.instruments : null;
  if (list && list.length) return list;
  return [
    { coin: "BTC", ct_val: 0.01, max_lever: 100 },
    { coin: "ETH", ct_val: 0.1, max_lever: 100 },
    { coin: "SOL", ct_val: 1, max_lever: 50 },
  ];
}

function getExistingCoinSet() {
  const pods = (state.podsData && state.podsData.config && state.podsData.config.pods) || [];
  const s = new Set();
  pods.forEach((p) => (p.coins || []).forEach((c) => { if (c) s.add(String(c).toUpperCase()); }));
  return s;
}

function buildCoinSelectOptionsHtml(selectedVal = "BTC", excludeSet = null) {
  const cleanSel = String(selectedVal || "").trim().toUpperCase();
  let instruments = _getCapInstruments();
  if (excludeSet && excludeSet.size) {
    instruments = instruments.filter((x) => !excludeSet.has(x.coin));
  }
  if (!instruments.length) return "";
  const knownSet = new Set(instruments.map((x) => x.coin));
  const fmtOpt = (item) => {
    const c = item.coin;
    const ct = item.ct_val !== undefined ? item.ct_val : "";
    const ml = item.max_lever ? `最大${item.max_lever}x` : "";
    const meta = [ct !== "" ? `面值${ct}` : "", ml].filter(Boolean).join("·");
    const label = meta ? `${c} (${meta})` : c;
    return `<option value="${escHtml(c)}" ${c === cleanSel ? "selected" : ""}>${escHtml(label)}</option>`;
  };
  let html = "";
  if (cleanSel && !knownSet.has(cleanSel) && !(excludeSet && excludeSet.has(cleanSel))) {
    html += `<option value="${escHtml(cleanSel)}" selected>${escHtml(cleanSel)} (当前已选)</option>`;
  }
  if (instruments.length <= 15) {
    html += instruments.map(fmtOpt).join("");
    return html;
  }
  const top15 = instruments.slice(0, 15);
  const rest = [...instruments.slice(15)].sort((a, b) => a.coin.localeCompare(b.coin));
  html += `<optgroup label="热门高流动性 (Top 15)">${top15.map(fmtOpt).join("")}</optgroup>`;
  html += `<optgroup label="全部可用 USDT 永续 (${rest.length})">${rest.map(fmtOpt).join("")}</optgroup>`;
  return html;
}

function getUnaddedInstruments() {
  const existing = getExistingCoinSet();
  return _getCapInstruments().filter((x) => !existing.has(x.coin));
}

function _normalizeCoinInput(raw) {
  return String(raw || "")
    .trim()
    .toUpperCase()
    .replace(/-USDT(-SWAP)?$/i, "")
    .trim();
}

let _coinComboIdx = -1;

function _formatCoinMeta(item) {
  const ct = item.ct_val !== undefined ? `面值${item.ct_val}` : "";
  const ml = item.max_lever ? `最大${item.max_lever}x` : "";
  return [ct, ml].filter(Boolean).join("·");
}

function renderCoinComboMenu(query = "", showAll = false) {
  const menu = $("npCoinsDropdown");
  if (!menu) return;
  const q = _normalizeCoinInput(query);
  const existing = getExistingCoinSet();
  const unadded = getUnaddedInstruments();
  const currentVal = _normalizeCoinInput($("npCoins") ? $("npCoins").value : "");
  _coinComboIdx = -1;

  const renderItem = (item, customLabel = "") => {
    const c = item.coin;
    const isSel = c === currentVal;
    const meta = customLabel || _formatCoinMeta(item);
    return `
      <button type="button" class="coin-combo-item ${isSel ? "is-selected" : ""}" role="option" aria-selected="${isSel ? "true" : "false"}" data-combo-coin="${escHtml(c)}">
        <span class="coin-combo-sym">${escHtml(c)}</span>
        <span class="coin-combo-meta">${escHtml(meta)}</span>
      </button>
    `;
  };

  let html = "";
  if (q && !showAll) {
    const exactInUnadded = unadded.some((x) => x.coin === q);
    if (!exactInUnadded) {
      if (existing.has(q)) {
        html += `<div class="coin-combo-empty">「${escHtml(q)}」已有卡片（请在对应卡片内点「+ 方案」）</div>`;
      } else if (/^[A-Z0-9]{1,20}$/.test(q)) {
        html += renderItem({ coin: q }, "手动使用此币种");
      }
    }
    const matches = unadded
      .filter((x) => x.coin.includes(q))
      .sort((a, b) => {
        const ae = a.coin === q ? 0 : (a.coin.startsWith(q) ? 1 : 2);
        const be = b.coin === q ? 0 : (b.coin.startsWith(q) ? 1 : 2);
        if (ae !== be) return ae - be;
        return a.coin.localeCompare(b.coin);
      });
    if (matches.length) {
      html += `<div class="coin-combo-group">匹配可用合约 (${matches.length})</div>`;
      html += matches.slice(0, 60).map((item) => renderItem(item)).join("");
    } else if (!html) {
      html = `<div class="coin-combo-empty">未找到匹配币种，可直接输入币种代码（如 DOGE）</div>`;
    }
  } else {
    if (!unadded.length) {
      html = `<div class="coin-combo-empty">列表内币种均已添加，可直接手动输入其他币种代码</div>`;
    } else if (unadded.length <= 15) {
      html += `<div class="coin-combo-group">可用 USDT 永续 (${unadded.length})</div>`;
      html += unadded.map((item) => renderItem(item)).join("");
    } else {
      const top15 = unadded.slice(0, 15);
      const rest = [...unadded.slice(15)].sort((a, b) => a.coin.localeCompare(b.coin));
      html += `<div class="coin-combo-group">热门高流动性 (Top 15)</div>`;
      html += top15.map((item) => renderItem(item)).join("");
      html += `<div class="coin-combo-group">全部可用 USDT 永续 (${rest.length})</div>`;
      html += rest.map((item) => renderItem(item)).join("");
    }
  }
  menu.innerHTML = html;
}

function openCoinCombo(showAll = false) {
  const wrap = $("npCoinsCombo");
  const inp = $("npCoins");
  if (!wrap || !inp || inp.disabled) return;
  renderCoinComboMenu(inp.value, showAll);
  wrap.classList.add("open");
  inp.setAttribute("aria-expanded", "true");
}

function closeCoinCombo() {
  const wrap = $("npCoinsCombo");
  const inp = $("npCoins");
  _coinComboIdx = -1;
  if (wrap) wrap.classList.remove("open");
  if (inp) inp.setAttribute("aria-expanded", "false");
}

function selectCoinComboValue(coin) {
  const inp = $("npCoins");
  if (!inp) return;
  inp.value = _normalizeCoinInput(coin);
  closeCoinCombo();
  syncAutoNewPodName(false);
}

function refreshPodCoinSelects() {
  const caps = state.okxCaps;
  const badge = $("okxAccountCapBadge");
  if (badge) {
    if (!caps || !caps.configured) {
      badge.className = "badge badge-demo";
      badge.textContent = "未配置密钥 · 默认币种";
      badge.title = (caps && caps.warning) || "请先配置 OKX 模拟盘 API Key";
    } else if (caps.acct_lv === "1" || caps.pos_mode === "long_short_mode" || !caps.can_trade_swap) {
      badge.className = "badge badge-miss";
      badge.textContent = `OKX ${caps.pos_mode_label || ""} · ${caps.acct_lv_label || ""}`;
      badge.title = caps.warning || "";
    } else {
      badge.className = "badge badge-ok";
      const cnt = Array.isArray(caps.instruments) ? caps.instruments.length : 0;
      const wl = Array.isArray(caps.allowed_coins) ? caps.allowed_coins : [];
      if (wl.length) {
        badge.textContent = `OKX ${caps.pos_mode_label || "单向持仓"} · 白名单 ${cnt} 币种 (${wl.join("/")})`;
        badge.title = `已按系统设置中配置的 API Key 币种白名单过滤（账户全部可用永续共 ${caps.total_okx_instruments || cnt} 个）`;
      } else {
        badge.textContent = `OKX ${caps.pos_mode_label || "单向持仓"} · ${caps.acct_lv_label || ""} · 账户可用 ${cnt} 永续`;
        badge.title = caps.warning || "OKX API 不返回 Key 级币种白名单，当前展示账户可用 USDT 永续；可在「系统设置」配置白名单过滤";
      }
    }
  }
  const npInp = $("npCoins");
  if (npInp && !npInp.disabled) {
    const unadded = getUnaddedInstruments();
    if (!npInp.value.trim() && unadded.length) {
      npInp.value = unadded[0].coin;
    }
    const wrap = $("npCoinsCombo");
    if (wrap && wrap.classList.contains("open")) {
      renderCoinComboMenu(npInp.value, true);
    }
  }
}

function renderPodsView(opts = {}) {
  const pd = state.podsData;
  if (!pd || !pd.config) return;
  const dirtyDrafts = opts.discardDrafts ? {} : captureDirtyPodDrafts();
  const pods = pd.config.pods || [];
  const enabledPods = pods.filter((p) => p.enabled);
  const ledger = pd.ledger || {};
  const fillCountsMap = pd.fill_counts || {};
  const ovPodsMap = {};
  ((state.lastOverview && state.lastOverview.pods) || []).forEach((row) => {
    if (row && row.pod_id) ovPodsMap[row.pod_id] = row;
  });

  const totalBudget = Number((pd.config && pd.config.total_budget_usdt) || 1000);
  if ($("inTotalBudget") && !opts.preserveBudgetDraft) {
    $("inTotalBudget").value = totalBudget;
  }

  const podsProc = (pd.proc_status && pd.proc_status.pods) || {};
  const runningCnt = pods.filter((p) => Boolean(podsProc[p.pod_id] && podsProc[p.pod_id].running)).length;
  const totalCap = enabledPods.reduce((acc, p) => acc + Number(p.initial_capital_usdt || 0), 0);
  let totalLiveEq = 0;
  enabledPods.forEach((p) => {
    const liveRow = ovPodsMap[p.pod_id];
    if (liveRow && liveRow.equity_usdt !== undefined && liveRow.equity_usdt !== null) {
      totalLiveEq += Number(liveRow.equity_usdt);
      return;
    }
    const activeEntries = (p.coins || [])
      .map((c) => ledger[`${p.pod_id}::${c}-USDT-SWAP.OKX`])
      .filter(Boolean);
    const podEq = activeEntries.reduce(
      (acc, st) => acc + Number(st.initial_capital_usdt || 0) + Number(st.realized_pnl_usdt || 0) - Number(st.total_fees_usdt || 0),
      0
    );
    totalLiveEq += activeEntries.length ? podEq : Number(p.initial_capital_usdt || 0);
  });
  const totalNetPnl = totalLiveEq - totalCap;
  const totalRetPct = totalCap > 0 ? (totalNetPnl / totalCap) * 100 : 0;

  if ($("podsKpiCapital")) $("podsKpiCapital").textContent = `${fmtNum(totalCap)} U`;
  if ($("podsKpiLedger")) $("podsKpiLedger").textContent = `${fmtNum(totalLiveEq)} U`;
  const pnlKpiEl = $("podsKpiMode");
  if (pnlKpiEl) {
    pnlKpiEl.className = `kpi-val ${clsSigned(totalNetPnl)}`;
    pnlKpiEl.textContent = `${fmtNum(totalNetPnl, 2, true)} U (${fmtNum(totalRetPct, 2, true)}%)`;
  }

  const warnBox = $("podsWarnBox");
  const warnSum = $("podsWarnSummary");
  const warnBody = $("podsWarnBody");
  const warns = pd.warnings || [];
  if (warnBox && warnSum && warnBody) {
    if (warns.length) {
      warnBox.style.display = "block";
      const wKey = warns.join("\n");
      if (warnBox.dataset.warnKey !== wKey) {
        warnBox.dataset.warnKey = wKey;
        warnSum.textContent = `运行提示（${warns.length} 条，点击展开说明）`;
        warnBody.innerHTML = warns.map((w) => `<div>⚠ ${escHtml(w)}</div>`).join("");
      }
    } else {
      warnBox.style.display = "none";
      warnBox.dataset.warnKey = "";
      warnBody.innerHTML = "";
    }
  }

  const stratOpts = (selectedId) =>
    (state.strategies || [])
      .map((s) => `<option value="${s.strategy_id}" ${s.strategy_id === selectedId ? "selected" : ""}>${s.name}</option>`)
      .join("");
  const stratShortName = (sid) => {
    const found = (state.strategies || []).find((s) => s.strategy_id === sid);
    if (!found) return sid || "-";
    return String(found.name || sid)
      .replace(/\s*\(.*?\)\s*/g, "")
      .replace(/^\[[^\]]+\]\s*/, "")
      .replace(/^Strategy\s+[A-Z]\s*[—-]\s*/i, "")
      .trim();
  };

  const coinOrder = [];
  const coinGroups = {};
  pods.forEach((pod) => {
    const primary = ((pod.coins && pod.coins[0]) || "UNKNOWN").toUpperCase();
    if (!coinGroups[primary]) {
      coinGroups[primary] = [];
      coinOrder.push(primary);
    }
    coinGroups[primary].push(pod);
  });
  const tickersMap = (state.lastOverview && state.lastOverview.tickers) || {};
  if ($("podsKpiCount")) $("podsKpiCount").textContent = `${runningCnt} 运行 / ${coinOrder.length} 币 (${pods.length} 方案)`;

  $("podsCardGrid").innerHTML = !pods.length
    ? `<div class="pods-empty-card">
        <div style="font-size:14px; font-weight:600; color:var(--text-main); margin-bottom:6px;">当前账号还没有添加交易币种</div>
        <div style="font-size:12.5px; margin-bottom:12px;">每个币种对应一张策略卡片，可在卡内保存多套备选方案并一键切换。请先前往「系统设置」配置 OKX API 密钥，再点击右上角「+ 添加币种」。</div>
      </div>`
    : coinOrder
    .map((coinKey, idx) => {
      const group = coinGroups[coinKey];
      const preferredPid = (state.selectedCoinPod && state.selectedCoinPod[coinKey]) || "";
      const p = group.find((x) => x.pod_id === preferredPid)
        || group.find((x) => Boolean(podsProc[x.pod_id] && podsProc[x.pod_id].running))
        || group.find((x) => Boolean(x.enabled))
        || group[0];
      const params = p.params || {};
      const coinStr = (p.coins || []).join(",") || coinKey;
      const activeEntries = (p.coins || [])
        .map((c) => ledger[`${p.pod_id}::${c}-USDT-SWAP.OKX`])
        .filter(Boolean);
      const openEntry = activeEntries.find((st) => Math.abs(Number(st.virtual_qty || 0)) > 1e-9);
      const liveRow = ovPodsMap[p.pod_id];

      const vQty = liveRow ? Number(liveRow.virtual_qty || 0) : (openEntry ? Number(openEntry.virtual_qty || 0) : 0);
      const hasOpenPos = Math.abs(vQty) > 1e-9;
      const entryPx = liveRow && liveRow.entry_price !== undefined ? liveRow.entry_price : (openEntry ? openEntry.entry_price : null);
      const eqNow = liveRow && liveRow.equity_usdt !== undefined
        ? Number(liveRow.equity_usdt)
        : (Number(p.initial_capital_usdt || 0) + activeEntries.reduce((acc, st) => acc + Number(st.realized_pnl_usdt || 0) - Number(st.total_fees_usdt || 0), 0));
      const retPct = liveRow && liveRow.return_pct !== undefined
        ? Number(liveRow.return_pct)
        : (p.initial_capital_usdt > 0 ? ((eqNow / Number(p.initial_capital_usdt) - 1) * 100) : 0);
      const fcObj = fillCountsMap[p.pod_id];
      const fillCnt = liveRow && liveRow.fill_count !== undefined
        ? Number(liveRow.fill_count)
        : (fcObj ? Number(fcObj.fill_count || 0) : activeEntries.reduce((acc, st) => acc + Number(st.trades_count || 0), 0));

      const isRunning = Boolean(podsProc[p.pod_id] && podsProc[p.pod_id].running);
      const lockTrading = isRunning && hasOpenPos;
      const lockTradingAttr = lockTrading ? `disabled title="持仓中不可修改交易参数，避免影响移动止损与保证金"` : "";
      const statePillHtml = isRunning
        ? (hasOpenPos
            ? `<span class="pod-state-pill running-pos">持仓中</span>`
            : `<span class="pod-state-pill running-flat">空仓运行</span>`)
        : (!p.enabled ? `<span class="pod-state-pill">待命中</span>` : `<span class="pod-state-pill">已激活·待启</span>`);

      const sideTag = vQty > 1e-9
        ? `<span class="side-pill side-long">多 +${Number(vQty.toFixed(4))}</span>`
        : (vQty < -1e-9
            ? `<span class="side-pill side-short">空 ${Number(vQty.toFixed(4))}</span>`
            : `<span class="side-pill side-flat">空仓 FLAT</span>`);
      const pxDigits = coinKey === "BTC" ? 1 : 2;
      const entryHint = hasOpenPos && entryPx !== null && entryPx !== undefined
        ? ` <span class="muted tabular" style="font-size:11px;">@${fmtNum(entryPx, pxDigits)}</span>`
        : "";
      const tk = tickersMap[coinKey] || (liveRow && liveRow.mark_price ? { last: liveRow.mark_price, change_24h_pct: liveRow.change_24h_pct } : null);
      const priceHtml = tk && tk.last
        ? `<span class="coin-price-meta tabular muted">${fmtNum(tk.last, pxDigits)}${tk.change_24h_pct !== undefined && tk.change_24h_pct !== null ? ` <span class="${clsSigned(tk.change_24h_pct)}">(${fmtNum(tk.change_24h_pct, 2, true)}%)</span>` : ""}</span>`
        : "";

      const activeCount = group.filter((gp) => gp.enabled || Boolean(podsProc[gp.pod_id] && podsProc[gp.pod_id].running)).length;
      const multiActive = activeCount > 1;
      const runBtnHtml = isRunning
        ? `<button class="btn btn-danger btn-sm pod-card-ctl" data-pod-id="${p.pod_id}" data-pod-action="stop">停止</button>`
        : (multiActive
            ? `<button class="btn btn-sm pod-activate-btn" type="button" data-pod-id="${p.pod_id}" data-activate-start="0">仅保留此方案</button>
               <button class="btn btn-profit btn-sm pod-activate-btn" type="button" data-pod-id="${p.pod_id}" data-activate-start="1">仅启动此方案</button>`
            : (p.enabled
                ? `<button class="btn btn-profit btn-sm pod-card-ctl" data-pod-id="${p.pod_id}" data-pod-action="start">启动</button>`
                : `<button class="btn btn-sm pod-activate-btn" type="button" data-pod-id="${p.pod_id}" data-activate-start="0">设为当前</button>
                   <button class="btn btn-profit btn-sm pod-activate-btn" type="button" data-pod-id="${p.pod_id}" data-activate-start="1">切换并启动</button>`));
      const closeCardBtnHtml = hasOpenPos
        ? `<button class="btn btn-sm pod-card-ctl" data-pod-id="${p.pod_id}" data-pod-name="${escHtml(typeof formatCoinProfileTitle === "function" ? formatCoinProfileTitle(p) : p.name)}" data-pod-qty="${vQty.toFixed(4)}" data-pod-action="close" style="background:rgba(245,158,11,.16);color:#fbbf24;border:1px solid rgba(245,158,11,.4);">平仓</button>`
        : "";

      const dllVal = Number(p.daily_loss_limit_pct ?? 0);
      const dllTag = dllVal > 0 ? `熔断 ${(dllVal * 100).toFixed(0)}%` : "熔断关";
      const profilesBarHtml = `
        <div class="coin-profiles-bar ${multiActive ? "has-warn" : ""}">
          ${multiActive ? `<div class="coin-profile-warn">⚠ 当前存在 ${activeCount} 个同时激活的方案（历史多方案并存）；选中目标方案后点击下方「仅保留此方案」或「仅启动此方案」即可归并为单活</div>` : ""}
          <div class="coin-profile-tabs">
            ${group.map((gp) => {
              const gRun = Boolean(podsProc[gp.pod_id] && podsProc[gp.pod_id].running);
              const tagTxt = gRun ? "运行" : (gp.enabled ? "当前" : "待命");
              const tagCls = gRun ? "is-run" : (gp.enabled ? "is-cur" : "is-idle");
              return `
                <button type="button" class="coin-profile-tab ${gp.pod_id === p.pod_id ? "active" : ""}" data-coin-tab="${escHtml(coinKey)}" data-pod-id="${escHtml(gp.pod_id)}" title="${escHtml(typeof stripLegacyPodPrefix === "function" ? (stripLegacyPodPrefix(gp.name) || gp.pod_id) : gp.name)}">
                  <span class="profile-micro-tag ${tagCls}">${tagTxt}</span>
                  <span>${escHtml(gp.timeframe)} ${escHtml(stratShortName(gp.strategy_id))}</span>
                </button>
              `;
            }).join("")}
            <button type="button" class="coin-profile-add-btn" data-add-profile-coin="${escHtml(coinKey)}" title="为 ${escHtml(coinKey)} 新增一套备选策略方案">+ 方案</button>
          </div>
        </div>
      `;
      const lockEnableCheckbox = (!p.enabled && group.some((x) => x.pod_id !== p.pod_id && x.enabled))
        ? 'disabled title="请点击下方「设为当前」或「切换并启动」切换激活方案"'
        : (isRunning ? 'disabled title="运行中不可取消启用，请先停止"' : "");

      const drawerOpenAttr = dirtyDrafts[p.pod_id] ? "open" : "";
      const paramHintRight = lockTrading ? "持仓中仅可改备注" : (isRunning ? "保存后自动重启" : "切换策略 / 调参");

      return `
        <div class="pod-card coin-card ${p.enabled ? "" : "standby"}" data-pod-idx="${idx}" data-pod-id="${p.pod_id}" data-coin="${escHtml(coinKey)}" data-running="${isRunning ? "1" : "0"}" data-open-pos="${hasOpenPos ? "1" : "0"}">
          <div class="pod-card-top">
            <div class="pod-card-title-row">
              <label class="pod-card-title-left" ${isRunning ? 'title="运行中不可取消启用，请先停止"' : ""}>
                <input type="checkbox" class="pod-enabled" ${p.enabled ? "checked" : ""} ${lockEnableCheckbox} />
                <span class="dot ${isRunning ? "running" : ""}"></span>
                <span class="coin-symbol-badge">${escHtml(coinKey)}</span>
                <span class="muted tabular" style="font-size:11.5px;">USDT永续</span>
                ${priceHtml}
              </label>
              <div style="display:flex; align-items:center; gap:5px; flex-shrink:0;">
                ${statePillHtml}
                <span class="pod-state-pill dirty pod-dirty-badge" style="display:none;">未保存</span>
              </div>
            </div>
            <div class="pod-card-sub tabular">
              <span style="display:inline-flex; align-items:center; gap:5px; color:var(--ink-body); font-weight:600;">
                <span>${escHtml(stratShortName(p.strategy_id))}</span>
                ${typeof stratHelpBtnHtml === "function" ? stratHelpBtnHtml(p.strategy_id, p.pod_id) : ""}
              </span>
              <span>${escHtml(p.timeframe)} · ${p.margin_mode === "isolated" ? "逐仓" : "全仓"} ${p.leverage}x · 资金 ${fmtNum(p.initial_capital_usdt, 0)}U · ${dllTag}</span>
            </div>
          </div>

          ${profilesBarHtml}

          <div class="pod-mini-strip">
            <div class="pod-mini-item">${sideTag}${entryHint}</div>
            <div class="pod-mini-item tabular">
              <span class="muted">权益</span>
              <b>${fmtNum(eqNow)}U</b>
              <span class="${clsSigned(retPct)}" style="font-size:11px;">(${fmtNum(retPct, 2, true)}%)</span>
            </div>
            <button type="button" class="pod-drill-btn" data-pod-drill="${p.pod_id}" title="查看该方案逐笔成交明细与权益曲线">
              <span>${fillCnt} 笔</span><span style="color:var(--accent);font-size:11px;">明细 ›</span>
            </button>
          </div>

          <div class="pod-card-toolbar">
            <span class="pod-card-hint"></span>
            <div class="pod-card-toolbar-btns">
              ${runBtnHtml}
              ${closeCardBtnHtml}
              <button class="btn btn-danger btn-sm pod-del-btn" data-pod-id="${p.pod_id}" ${(isRunning || hasOpenPos) ? "disabled" : ""}>删除</button>
            </div>
          </div>

          <details class="pod-params-drawer" ${drawerOpenAttr}>
            <summary>
              <span>⚙ 切换策略与交易参数</span>
              <span class="muted" style="font-size:11px; font-weight:400;">${paramHintRight}</span>
            </summary>
            <div class="pod-params-drawer-body">
              <div class="form-grid">
                <input type="hidden" class="pod-coins" value="${escHtml(coinStr)}" />
                <div class="field full">
                  <label class="label-with-help">
                    <span>运行策略</span>
                    ${typeof stratHelpBtnHtml === "function" ? stratHelpBtnHtml(p.strategy_id, p.pod_id, "pod-strat-help") : ""}
                  </label>
                  <select class="pod-strategy" ${lockTradingAttr}>${stratOpts(p.strategy_id)}</select>
                </div>
                <div class="field">
                  <label>周期</label>
                  <select class="pod-tf" ${lockTradingAttr}>
                    <option value="5M" ${p.timeframe === "5M" ? "selected" : ""}>5min</option>
                    <option value="15M" ${p.timeframe === "15M" ? "selected" : ""}>15min</option>
                    <option value="1H" ${p.timeframe === "1H" ? "selected" : ""}>1H</option>
                    <option value="4H" ${p.timeframe === "4H" ? "selected" : ""}>4H</option>
                    <option value="1D" ${p.timeframe === "1D" ? "selected" : ""}>1D</option>
                  </select>
                </div>
                <div class="field">
                  <label>分配资金 (USDT)</label>
                  <input type="number" class="pod-capital" step="10" min="10" value="${p.initial_capital_usdt}" ${lockTradingAttr} />
                </div>
                <div class="field">
                  <label>保证金模式</label>
                  <select class="pod-margin-mode" ${lockTradingAttr}>
                    <option value="isolated" ${(p.margin_mode || "isolated") === "isolated" ? "selected" : ""}>逐仓 (Isolated)</option>
                    <option value="cross" ${p.margin_mode === "cross" ? "selected" : ""}>全仓 (Cross)</option>
                  </select>
                </div>
                <div class="field">
                  <label>杠杆倍数 (x)</label>
                  <input type="number" class="pod-lev" min="1" max="100" step="1" value="${p.leverage}" ${lockTradingAttr} />
                </div>
                <div class="pod-params-grid">
                  ${renderStrategyParamFields(p.strategy_id || "perp_atr_trend", params, p.daily_loss_limit_pct ?? 0, lockTradingAttr)}
                </div>
                <div class="field full">
                  <label>备注名称</label>
                  <input type="text" class="pod-name" value="${escHtml(p.name)}" />
                </div>
              </div>
              <div class="pod-card-footer">
                <span class="muted" style="font-size:11.5px;">修改后点击保存即可生效</span>
                <div class="pod-card-footer-btns">
                  <button class="btn btn-sm pod-reset-btn" disabled>还原</button>
                  <button class="btn btn-primary btn-sm pod-save-btn" disabled>保存配置</button>
                </div>
              </div>
            </div>
          </details>
        </div>
      `;
    })
    .join("");

  document.querySelectorAll("#podsCardGrid .pod-card").forEach((card) => {
    const pid = card.dataset.podId;
    const origPod = pods.find((x) => x.pod_id === pid);
    const draft = dirtyDrafts[pid];
    if (draft && origPod) {
      const isRun = card.dataset.running === "1";
      const hasPos = card.dataset.openPos === "1";
      card.querySelector(".pod-name").value = draft.name || "";
      if (!isRun) card.querySelector(".pod-enabled").checked = Boolean(draft.enabled);
      if (!(isRun && hasPos)) {
        card.querySelector(".pod-capital").value = draft.initial_capital_usdt;
        const coinSel = card.querySelector(".pod-coins");
        const coinDraftVal = (draft.coins || [])[0] || "BTC";
        if (coinSel) coinSel.value = coinDraftVal;
        const mmSel = card.querySelector(".pod-margin-mode");
        if (mmSel) mmSel.value = draft.margin_mode || "isolated";
        card.querySelector(".pod-strategy").value = draft.strategy_id;
        card.querySelector(".pod-tf").value = draft.timeframe;
        card.querySelector(".pod-lev").value = draft.leverage;
        const helpBtn = card.querySelector(".pod-strat-help");
        if (helpBtn) helpBtn.dataset.stratGuide = draft.strategy_id;
        const paramBox = card.querySelector(".pod-params-grid");
        if (paramBox) {
          paramBox.innerHTML = renderStrategyParamFields(
            draft.strategy_id || "perp_atr_trend",
            draft.params || {},
            draft.daily_loss_limit_pct ?? 0,
            ""
          );
        }
      }
    }
    syncPodCardState(card);
  });

  document.querySelectorAll(".pod-save-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = card.dataset.podId;
      const origPod = (state.podsData.config.pods || []).find((x) => x.pod_id === pid);
      if (!origPod) return;
      const { cur } = diffPodCard(card, origPod);
      const budgetNow = Number((state.podsData.config && state.podsData.config.total_budget_usdt) || 1000);
      const errMsg = validatePodCardData(cur, origPod, state.podsData.config.pods || [], budgetNow);
      if (errMsg) {
        setPodsBanner("err", `${pid} 参数校验失败: ${errMsg}`);
        return;
      }
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/pods/${encodeURIComponent(pid)}`, {
          method: "PUT",
          body: JSON.stringify(cur),
        });
        card.classList.remove("dirty"); // Exclude this saved card from preserved drafts
        state.podsData = res;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
        await Promise.all([refreshDemoStatus(), refreshDeskOverview()]);
        setPodsBanner(
          "ok",
          (res && res.leverage_notice)
            ? res.leverage_notice
            : (res.restarted ? "已保存修改并自动重启生效！" : "配置已保存。")
        );
        if (res && res.leverage_notice && typeof showToast === "function") {
          showToast(res.leverage_notice, "warn", 6500);
        }
      } catch (err) {
        setPodsBanner("err", `${pid} 保存失败: ${err.message}`);
        syncPodCardState(card);
      }
    });
  });

  document.querySelectorAll(".pod-reset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const card = btn.closest(".pod-card");
      const pid = card.dataset.podId;
      const origPod = (state.podsData.config.pods || []).find((x) => x.pod_id === pid);
      if (!origPod) return;
      resetPodCardToSaved(card, origPod);
      syncPodCardState(card);
      setPodsBanner("ok", `已还原 ${pid} 的未保存修改。`);
    });
  });

  document.querySelectorAll(".pod-del-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = btn.dataset.podId;
      const cfgPod = ((state.podsData && state.podsData.config && state.podsData.config.pods) || []).find((x) => x.pod_id === pid);
      const podName = (cfgPod && cfgPod.name) || pid;
      const ok = await openConfirmModal({
        title: "删除币种配置",
        badge: pid,
        badgeTone: "danger",
        message: `确认永久删除「${podName}」？`,
        detail: "删除后该配置将从本地配置移除且不可恢复。请确认已停止且无残留持仓。",
        confirmText: "确认删除",
        tone: "danger",
      });
      if (!ok) return;
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/pods/${encodeURIComponent(pid)}`, { method: "DELETE" });
        card.classList.remove("dirty");
        state.podsData = res;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
        await Promise.all([refreshDemoStatus(), refreshDeskOverview()]);
        setPodsBanner("ok", `配置 ${pid} 已删除。`);
      } catch (err) {
        setPodsBanner("err", `删除 ${pid} 失败: ${err.message}`);
        syncPodCardState(card);
      }
    });
  });

  document.querySelectorAll(".pod-card-ctl").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = btn.dataset.podId;
      const act = btn.dataset.podAction;
      if (act === "start" && card.classList.contains("dirty")) {
        setPodsBanner("err", `${pid} 有未保存修改，请先点击「保存本仓」或「还原」后再启动。`);
        return;
      }
      btn.disabled = true;
      try {
        const res = await handleSinglePodAction(pid, act, btn);
        if (!res) return;
        if (act === "close") {
          const warnText = res && Array.isArray(res.warnings) && res.warnings.length ? ` ${res.warnings.join(" ")}` : "";
          setPodsBanner("ok", (res.message || "已平仓结算。") + warnText);
        } else if (res && res.leverage_notice) {
          setPodsBanner("ok", res.leverage_notice);
        } else {
          setPodsBanner("ok", act === "start" ? "已启动运行。" : "已停止运行。");
        }
      } catch (err) {
        setPodsBanner("err", `${pid} 操作失败: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });
  });

  document.querySelectorAll(".pod-activate-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = btn.dataset.podId;
      const coinKey = (card && card.dataset.coin) || "";
      const wantStart = btn.dataset.activateStart === "1";
      if (card && card.classList.contains("dirty")) {
        setPodsBanner("err", `${pid} 有未保存修改，请先点击「保存配置」或「还原」后再切换。`);
        return;
      }
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/pods/${encodeURIComponent(pid)}/activate`, {
          method: "POST",
          body: JSON.stringify({ start: wantStart }),
        });
        if (!state.selectedCoinPod) state.selectedCoinPod = {};
        if (coinKey) state.selectedCoinPod[coinKey] = pid;
        state.podsData = res;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
        await Promise.all([refreshDemoStatus(), refreshDeskOverview()]);
        setPodsBanner(
          "ok",
          (res && res.leverage_notice)
            ? res.leverage_notice
            : (wantStart ? `已将 ${coinKey || pid} 切换为当前方案并启动运行！` : `已将 ${coinKey || pid} 设为当前激活方案。`)
        );
        if (res && res.leverage_notice && typeof showToast === "function") {
          showToast(res.leverage_notice, "warn", 6500);
        }
      } catch (err) {
        setPodsBanner("err", `切换方案失败: ${err.message}`);
        syncPodCardState(card);
      }
    });
  });

  applyPodsPagination();
  renderPodsBacktestChartAndTable();
  renderDemoPodsSummary();
  updateBudgetMeter();
  syncGlobalPodButtons();
  refreshPodCoinSelects();
}

function applyPodsPagination() {
  const grid = $("podsCardGrid");
  const pagerBar = $("podsPaginationBar");
  if (!grid || !pagerBar) return;
  const cards = Array.from(grid.querySelectorAll(".pod-card"));
  const filter = state.podsFilter || { page: 1, pageSize: 6 };
  const total = cards.length;
  if (!total) {
    pagerBar.style.display = "none";
    pagerBar.innerHTML = "";
    return;
  }
  const pageSize = Math.max(1, Number(filter.pageSize || 6));
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.min(totalPages, Math.max(1, Number(filter.page || 1)));
  filter.page = page;
  const start = (page - 1) * pageSize;
  const end = start + pageSize;
  cards.forEach((card, idx) => {
    card.classList.toggle("pod-card-hidden", idx < start || idx >= end);
  });
  renderPaginationBar(pagerBar, {
    total,
    page,
    pageSize,
    unit: "个币种",
    pageSizes: [6, 12, 24],
    onPageChange: (nextPage) => {
      filter.page = nextPage;
      document.querySelectorAll(".pod-activate-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = btn.dataset.podId;
      const coinKey = (card && card.dataset.coin) || "";
      const wantStart = btn.dataset.activateStart === "1";
      if (card && card.classList.contains("dirty")) {
        setPodsBanner("err", `${pid} 有未保存修改，请先点击「保存配置」或「还原」后再切换。`);
        return;
      }
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/pods/${encodeURIComponent(pid)}/activate`, {
          method: "POST",
          body: JSON.stringify({ start: wantStart }),
        });
        if (!state.selectedCoinPod) state.selectedCoinPod = {};
        if (coinKey) state.selectedCoinPod[coinKey] = pid;
        state.podsData = res;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
        await Promise.all([refreshDemoStatus(), refreshDeskOverview()]);
        setPodsBanner(
          "ok",
          (res && res.leverage_notice)
            ? res.leverage_notice
            : (wantStart ? `已将 ${coinKey || pid} 切换为当前方案并启动运行！` : `已将 ${coinKey || pid} 设为当前激活方案。`)
        );
        if (res && res.leverage_notice && typeof showToast === "function") {
          showToast(res.leverage_notice, "warn", 6500);
        }
      } catch (err) {
        setPodsBanner("err", `切换方案失败: ${err.message}`);
        syncPodCardState(card);
      }
    });
  });

  applyPodsPagination();
      if ($("view-pods")) $("view-pods").scrollIntoView({ behavior: "smooth", block: "start" });
    },
    onPageSizeChange: (nextSize) => {
      filter.pageSize = nextSize;
      filter.page = 1;
      document.querySelectorAll(".pod-activate-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".pod-card");
      const pid = btn.dataset.podId;
      const coinKey = (card && card.dataset.coin) || "";
      const wantStart = btn.dataset.activateStart === "1";
      if (card && card.classList.contains("dirty")) {
        setPodsBanner("err", `${pid} 有未保存修改，请先点击「保存配置」或「还原」后再切换。`);
        return;
      }
      btn.disabled = true;
      try {
        const res = await apiFetch(`/api/pods/${encodeURIComponent(pid)}/activate`, {
          method: "POST",
          body: JSON.stringify({ start: wantStart }),
        });
        if (!state.selectedCoinPod) state.selectedCoinPod = {};
        if (coinKey) state.selectedCoinPod[coinKey] = pid;
        state.podsData = res;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
        await Promise.all([refreshDemoStatus(), refreshDeskOverview()]);
        setPodsBanner(
          "ok",
          (res && res.leverage_notice)
            ? res.leverage_notice
            : (wantStart ? `已将 ${coinKey || pid} 切换为当前方案并启动运行！` : `已将 ${coinKey || pid} 设为当前激活方案。`)
        );
        if (res && res.leverage_notice && typeof showToast === "function") {
          showToast(res.leverage_notice, "warn", 6500);
        }
      } catch (err) {
        setPodsBanner("err", `切换方案失败: ${err.message}`);
        syncPodCardState(card);
      }
    });
  });

  applyPodsPagination();
    },
  });
}

function updateBudgetMeter() {
  const budgetEl = $("inTotalBudget");
  const statusEl = $("podsBudgetStatus");
  const fillEl = $("podsBudgetFill");
  if (!budgetEl || !statusEl || !fillEl) return;

  const budget = Math.max(0, Number(budgetEl.value) || 0);
  let allocated = 0;
  const overrideMap = {};
  document.querySelectorAll("#podsCardGrid .pod-card").forEach((c) => {
    const pid = c.dataset.podId;
    if (!pid) return;
    overrideMap[pid] = {
      enabled: c.querySelector(".pod-enabled").checked,
      capital: Number(c.querySelector(".pod-capital").value) || 0,
    };
  });
  if (state.podsData && state.podsData.config) {
    (state.podsData.config.pods || []).forEach((p) => {
      const ov = overrideMap[p.pod_id];
      const isEn = ov ? ov.enabled : Boolean(p.enabled);
      const cap = ov ? ov.capital : (Number(p.initial_capital_usdt) || 0);
      if (isEn) allocated += cap;
    });
  }

  const remaining = budget - allocated;
  const pct = budget > 0 ? Math.min(100, (allocated / budget) * 100) : 100;
  fillEl.style.width = `${pct.toFixed(1)}%`;
  fillEl.style.background = remaining < -1e-6 ? "var(--loss)" : (pct >= 90 ? "var(--warn)" : "var(--accent)");

  if (remaining < -1e-6) {
    statusEl.className = "tabular neg";
    statusEl.textContent = `已分配 ${fmtNum(allocated)} U / 总仓位 ${fmtNum(budget)} U · 超出上限 ${fmtNum(-remaining)} U`;
  } else {
    statusEl.className = "tabular";
    statusEl.textContent = `已分配 ${fmtNum(allocated)} U / 总仓位 ${fmtNum(budget)} U · 剩余可分配 ${fmtNum(remaining)} U`;
  }

  const hint = $("npRemainingHint");
  if (hint) {
    hint.textContent = remaining >= 0
      ? `当前剩余可分配 ${fmtNum(remaining)} U`
      : `已超出上限 ${fmtNum(-remaining)} U`;
  }
  return { budget, allocated, remaining };
}

if ($("inTotalBudget")) {
  $("inTotalBudget").addEventListener("input", () => {
    updateBudgetMeter();
    syncGlobalPodButtons();
  });
}
if ($("podsCardGrid")) {
  const _onCardEdit = (ev) => {
    const card = ev.target.closest(".pod-card");
    if (!card) return;
    if (ev.target.classList.contains("pod-strategy")) {
      const newStrat = ev.target.value || "perp_atr_trend";
      const tf = card.querySelector(".pod-tf").value || "4H";
      const lev = Number(card.querySelector(".pod-lev").value) || 3;
      const dllEl = card.querySelector(".pod-dll");
      const dll = dllEl ? Number(dllEl.value) : 0;
      const helpBtn = card.querySelector(".pod-strat-help");
      if (helpBtn) helpBtn.dataset.stratGuide = newStrat;
      const paramBox = card.querySelector(".pod-params-grid");
      if (paramBox) {
        paramBox.innerHTML = renderStrategyParamFields(
          newStrat,
          defaultParamsForStrategy(newStrat, tf, lev),
          dll,
          ""
        );
      }
    }
    syncPodCardState(card);
  };
  $("podsCardGrid").addEventListener("input", _onCardEdit);
  $("podsCardGrid").addEventListener("change", _onCardEdit);
  $("podsCardGrid").addEventListener("click", (ev) => {
    const addProfBtn = ev.target.closest("[data-add-profile-coin]");
    if (addProfBtn) {
      openAddProfilePanel(addProfBtn.dataset.addProfileCoin || "");
      return;
    }
    const legacyTab = ev.target.closest("[data-coin-tab]");
    if (legacyTab) {
      const coinKey = legacyTab.dataset.coinTab;
      const pid = legacyTab.dataset.podId;
      if (coinKey && pid) {
        if (!state.selectedCoinPod) state.selectedCoinPod = {};
        state.selectedCoinPod[coinKey] = pid;
        renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
      }
      return;
    }
    const drillBtn = ev.target.closest("[data-pod-drill]");
    if (drillBtn) openPodFillsDrawer(drillBtn.dataset.podDrill).catch(() => {});
  });
}

function collectPodsFromDom() {
  const origPods = (state.podsData && state.podsData.config && state.podsData.config.pods) || [];
  const cards = Array.from(document.querySelectorAll("#podsCardGrid .pod-card"));
  const pods = cards.map((card, i) => collectPodFromCard(card, origPods[i] || {}));
  return {
    version: 1,
    region: (state.podsData && state.podsData.config && state.podsData.config.region) || "global",
    close_on_stop: Boolean(state.podsData && state.podsData.config && state.podsData.config.close_on_stop),
    total_budget_usdt: $("inTotalBudget") ? (Number($("inTotalBudget").value) || 1000) : 1000,
    pods,
  };
}

function renderPodsBacktestChartAndTable() {
  const pd = state.podsData;
  const emptyEl = $("podsBtEmptyState");
  const contentEl = $("podsBtContent");
  const rows = (pd && pd.backtest_summary) || [];
  const eqObj = pd ? (state.podsPeriod === "2024" ? pd.equity_2024 : pd.equity_2026) : null;
  const hasData = rows.length > 0 || Boolean(eqObj && eqObj.dates && eqObj.dates.length);
  if (emptyEl) emptyEl.style.display = hasData ? "none" : "block";
  if (contentEl) contentEl.style.display = hasData ? "block" : "none";
  if (!pd || !hasData) return;

  if ($("podsSummaryBody")) {
    $("podsSummaryBody").innerHTML = rows
      .map((r) => `
        <tr style="${r.pod_id === "TOTAL_PORTFOLIO" ? "font-weight:700;background:rgba(59,130,246,0.08);" : ""}">
          <td class="num">${r.period}</td>
          <td>${r.name}</td>
          <td class="num">${fmtNum(r.initial_usdt)}</td>
          <td class="num">${fmtNum(r.end_usdt)}</td>
          <td class="num ${clsSigned(r.ret_pct)}">${fmtNum(r.ret_pct, 2, true)}%</td>
          <td class="num neg">${fmtNum(r.dd_pct)}%</td>
          <td class="num">${fmtNum(r.sharpe)}</td>
          <td class="num">${r.trades}</td>
          <td class="num">${r.win_rate_pct === null || r.win_rate_pct === undefined ? "-" : fmtNum(r.win_rate_pct, 1) + "%"}</td>
          <td class="num">${fmtNum(r.fees)}</td>
          <td class="num ${clsSigned(r.funding)}">${fmtNum(r.funding, 2, true)}</td>
        </tr>
      `)
      .join("");
  }

  const chartEl = $("chartPodsEquity");
  if (!chartEl || chartEl.offsetParent === null) return;
  const ct = getChartTheme();
  const mobile = isMobileViewport();
  const ch = ensureChart("podsEq", "chartPodsEquity");
  if (!ch || !eqObj || !eqObj.dates || !eqObj.dates.length) return;
  const palette = ["#3B82F6", "#10B981", "#F59E0B", "#EC4899", "#8B5CF6", "#06B6D4"];
  const keys = Object.keys(eqObj.series || {});
  const series = keys.map((k, idx) => {
    const raw = eqObj.series[k] || [];
    const base = raw.find((v) => v !== null && v > 0) || 100;
    const pctVals = raw.map((v) => (v === null ? null : Number((((v / base) - 1) * 100).toFixed(2))));
    const isTotal = k === "TOTAL";
    return {
      name: isTotal ? "合并总账户 (%)" : `${k} (%)`,
      type: "line",
      showSymbol: false,
      smooth: false,
      lineStyle: { width: isTotal ? 3 : 1.8, type: "solid" },
      itemStyle: { color: isTotal ? ct.totalLine : palette[idx % palette.length] },
      data: pctVals,
    };
  });
  ch.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      confine: true,
      backgroundColor: ct.tooltipBg,
      borderColor: ct.tooltipBorder,
      textStyle: { color: ct.tooltipText, fontSize: 12 },
      valueFormatter: (v) => (v === null || v === undefined ? "-" : `${Number(v).toFixed(2)}%`),
    },
    legend: { type: mobile ? "scroll" : "plain", top: 4, textStyle: { color: ct.axisLabel, fontSize: mobile ? 11 : 12 } },
    grid: { left: mobile ? 46 : 56, right: mobile ? 12 : 24, top: mobile ? 38 : 42, bottom: 30 },
    xAxis: { type: "category", data: eqObj.dates, axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12 } },
    yAxis: {
      type: "value",
      axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12, formatter: "{value}%" },
      splitLine: { lineStyle: { color: ct.splitLine } },
    },
    series,
  }, true);
}

$("podsPeriodSeg").querySelectorAll(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.podsPeriod = btn.dataset.period;
    $("podsPeriodSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderPodsBacktestChartAndTable();
  });
});

let _npNameManuallyEdited = false;
let _npTargetCoin = "";

function _cleanStrategyShortName(spec) {
  if (!spec || !spec.name) return "新策略";
  return String(spec.name)
    .replace(/^\[[^\]]+\]\s*/, "")
    .replace(/^Strategy\s+[A-Z]\s*[—-]\s*/i, "")
    .trim() || "新策略";
}

function buildAutoNewPodName() {
  const coinRaw = _npTargetCoin || (($("npCoins") ? $("npCoins").value : "") || "");
  const primaryCoin = coinRaw.split(",").map((s) => s.trim().toUpperCase()).filter(Boolean)[0] || "";
  const tf = ($("npTf") ? $("npTf").value : "") || "";
  const stratId = ($("npStrategy") ? $("npStrategy").value : "") || "";
  const spec = findStrategySpec(stratId);
  const shortStrat = _cleanStrategyShortName(spec);
  return [primaryCoin, tf, shortStrat].filter(Boolean).join(" · ") || "新币种策略";
}

function syncAutoNewPodName(force = false) {
  const nameEl = $("npName");
  if (!nameEl) return;
  if (force) _npNameManuallyEdited = false;
  if (_npNameManuallyEdited && !force) return;
  nameEl.value = buildAutoNewPodName();
}

function openAddProfilePanel(targetCoin = "") {
  if (!state.podsData) return;
  const cleanTarget = String(targetCoin || "").trim().toUpperCase();
  const panel = $("newPodPanel");
  const isOpen = panel.style.display !== "none";
  if (isOpen && _npTargetCoin === cleanTarget) {
    panel.style.display = "none";
    return;
  }

  _npTargetCoin = cleanTarget;
  const titleEl = $("npPanelTitle");
  const confirmBtn = $("btnConfirmNewPod");
  const coinInp = $("npCoins");
  const toggleBtn = $("btnNpCoinsToggle");
  closeCoinCombo();

  if (cleanTarget) {
    if (titleEl) titleEl.textContent = `为 ${cleanTarget} 新增备选策略方案（待命状态，不占用总资金上限）`;
    if (confirmBtn) confirmBtn.textContent = "保存为备选方案";
    if (coinInp) {
      coinInp.value = cleanTarget;
      coinInp.disabled = true;
    }
    if (toggleBtn) toggleBtn.style.display = "none";
    $("npCapital").value = "100";
  } else {
    const unadded = getUnaddedInstruments();
    if (titleEl) titleEl.textContent = "添加交易币种（可手动输入或下拉搜索 · 累计资金不超过上限）";
    if (confirmBtn) confirmBtn.textContent = "确认添加";
    const { remaining } = updateBudgetMeter();
    $("npCapital").value = remaining > 0 ? Math.min(100, Math.floor(remaining)) : "";
    if (coinInp) {
      const defCoin = unadded.some((x) => x.coin === "SOL") ? "SOL" : (unadded[0] ? unadded[0].coin : "");
      coinInp.value = defCoin;
      coinInp.disabled = false;
    }
    if (toggleBtn) toggleBtn.style.display = "inline-flex";
  }

  if ($("npMarginMode")) $("npMarginMode").value = "isolated";
  $("npTf").value = "4H";
  $("npLev").value = "3";
  $("npStrategy").innerHTML = (state.strategies || [])
    .map((s) => `<option value="${s.strategy_id}">${s.name}</option>`)
    .join("");
  const initSpec = findStrategySpec($("npStrategy").value);
  if (initSpec && initSpec.is_custom && initSpec.default_timeframe && $("npTf")) {
    $("npTf").value = initSpec.default_timeframe;
  }
  syncAutoNewPodName(true);

  panel.style.display = "block";
  $("npCapital").focus();
}

$("btnAddPod").addEventListener("click", () => openAddProfilePanel(""));

if ($("npName")) {
  $("npName").addEventListener("input", () => {
    _npNameManuallyEdited = Boolean($("npName").value.trim());
  });
}

if ($("btnNpStratHelp")) {
  if (typeof STRAT_HELP_SVG === "string") $("btnNpStratHelp").innerHTML = STRAT_HELP_SVG;
  $("btnNpStratHelp").addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (typeof openStrategyGuideModal === "function") {
      openStrategyGuideModal(($("npStrategy") && $("npStrategy").value) || "perp_atr_trend");
    }
  });
}

if ($("npStrategy")) {
  $("npStrategy").addEventListener("change", () => {
    const spec = findStrategySpec($("npStrategy").value);
    if (spec && spec.is_custom && spec.default_timeframe && $("npTf")) {
      $("npTf").value = spec.default_timeframe;
    }
    syncAutoNewPodName(false);
  });
}

if ($("npCoins")) {
  const npInp = $("npCoins");
  npInp.addEventListener("focus", () => openCoinCombo(true));
  npInp.addEventListener("input", () => {
    const raw = npInp.value.toUpperCase();
    if (npInp.value !== raw) npInp.value = raw;
    openCoinCombo(false);
    syncAutoNewPodName(false);
  });
  npInp.addEventListener("change", () => {
    npInp.value = _normalizeCoinInput(npInp.value);
    syncAutoNewPodName(false);
  });
  npInp.addEventListener("keydown", (ev) => {
    const wrap = $("npCoinsCombo");
    const menu = $("npCoinsDropdown");
    const isOpen = Boolean(wrap && wrap.classList.contains("open"));
    const items = menu ? [...menu.querySelectorAll("[data-combo-coin]")] : [];
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      if (!isOpen) {
        openCoinCombo(true);
        return;
      }
      if (items.length) {
        _coinComboIdx = (_coinComboIdx + 1) % items.length;
        items.forEach((el, idx) => el.classList.toggle("is-focused", idx === _coinComboIdx));
        items[_coinComboIdx].scrollIntoView({ block: "nearest" });
      }
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      if (isOpen && items.length) {
        _coinComboIdx = (_coinComboIdx - 1 + items.length) % items.length;
        items.forEach((el, idx) => el.classList.toggle("is-focused", idx === _coinComboIdx));
        items[_coinComboIdx].scrollIntoView({ block: "nearest" });
      }
    } else if (ev.key === "Enter") {
      if (isOpen && _coinComboIdx >= 0 && items[_coinComboIdx]) {
        ev.preventDefault();
        selectCoinComboValue(items[_coinComboIdx].dataset.comboCoin);
      } else {
        closeCoinCombo();
      }
    } else if (ev.key === "Escape") {
      closeCoinCombo();
    }
  });
}
if ($("btnNpCoinsToggle")) {
  $("btnNpCoinsToggle").addEventListener("mousedown", (ev) => ev.preventDefault());
  $("btnNpCoinsToggle").addEventListener("click", () => {
    const wrap = $("npCoinsCombo");
    if (wrap && wrap.classList.contains("open")) {
      closeCoinCombo();
    } else {
      if ($("npCoins")) $("npCoins").focus();
      openCoinCombo(true);
    }
  });
}
if ($("npCoinsDropdown")) {
  $("npCoinsDropdown").addEventListener("mousedown", (ev) => ev.preventDefault());
  $("npCoinsDropdown").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-combo-coin]");
    if (!btn) return;
    selectCoinComboValue(btn.dataset.comboCoin);
  });
}
document.addEventListener("click", (ev) => {
  const wrap = $("npCoinsCombo");
  if (wrap && wrap.classList.contains("open") && !wrap.contains(ev.target)) {
    closeCoinCombo();
  }
});

if ($("btnRefreshOkxCoins")) {
  $("btnRefreshOkxCoins").addEventListener("click", async () => {
    const btn = $("btnRefreshOkxCoins");
    btn.disabled = true;
    btn.textContent = "刷新中…";
    try {
      const caps = await loadOkxCapabilities(true);
      if (caps && caps.configured) {
        const cnt = (caps.instruments || []).length;
        if (typeof showToast === "function") {
          showToast(
            caps.warning ? `已同步 OKX 账户 (${caps.warning})` : `已同步 ${(caps.allowed_coins && caps.allowed_coins.length) ? `白名单 ${cnt} 个币种` : `账户可用 ${cnt} 个永续合约`} (${caps.pos_mode_label || "单向持仓"})`,
            caps.warning ? "warn" : "ok"
          );
        }
      } else if (typeof showToast === "function") {
        showToast("尚未配置 OKX API 密钥，暂显示默认币种", "info");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "刷新币种";
    }
  });
}

if ($("npTf")) {
  $("npTf").addEventListener("change", () => syncAutoNewPodName(false));
}

$("btnCancelNewPod").addEventListener("click", () => {
  $("newPodPanel").style.display = "none";
});

$("btnConfirmNewPod").addEventListener("click", async () => {
  try {
    const cfg = (state.podsData && state.podsData.config) || {};
    const savedPods = cfg.pods || [];
    const savedBudget = Number(cfg.total_budget_usdt || 1000);
    const isStandby = Boolean(_npTargetCoin);
    const name = $("npName").value.trim() || buildAutoNewPodName();
    const capital = Number($("npCapital").value);
    const coinRaw = _npTargetCoin || $("npCoins").value;
    const coins = [...new Set(
      String(coinRaw || "").split(",").map((s) => _normalizeCoinInput(s)).filter(Boolean)
    )];
    if (!capital || capital <= 0) {
      setPodsBanner("err", "请输入大于 0 的分配资金金额 (USDT)。");
      return;
    }
    if (!coins.length || coins.some((c) => !/^[A-Z0-9]{1,20}$/.test(c))) {
      setPodsBanner("err", "请输入有效的交易币种代码（如 BTC / ETH / SOL / DOGE）。");
      return;
    }
    if (!isStandby && getExistingCoinSet().has(coins[0])) {
      setPodsBanner("err", `币种 ${coins[0]} 已有卡片，请在 ${coins[0]} 卡片内点击「+ 方案」新增备选策略。`);
      return;
    }
    if (!isStandby) {
      const allocated = savedPods.filter((p) => p.enabled).reduce((a, p) => a + Number(p.initial_capital_usdt || 0), 0);
      if (allocated + capital > savedBudget + 1e-6) {
        const left = Math.max(0, savedBudget - allocated);
        setPodsBanner("err", `当前仅剩可分配资金 ${fmtNum(left)} U，无法新增 ${fmtNum(capital)} U 激活配置（累计不能超过总资金 ${fmtNum(savedBudget)} U）。`);
        return;
      }
    }
    const tf = $("npTf").value || "4H";
    const mgnMode = ($("npMarginMode") && $("npMarginMode").value) || "isolated";
    const lev = Math.max(1, Math.min(100, Math.round(Number($("npLev").value) || 3)));
    const stratId = $("npStrategy").value || "perp_atr_trend";
    const nextNum = savedPods.length + 1;
    const newPodId = `pod_${nextNum}_${Date.now().toString().slice(-3)}`;
    const newPod = {
      pod_id: newPodId,
      name,
      enabled: !isStandby,
      account: "default",
      initial_capital_usdt: capital,
      margin_mode: mgnMode,
      leverage: lev,
      strategy_id: stratId,
      timeframe: tf,
      coins,
      daily_loss_limit_pct: 0,
      params: defaultParamsForStrategy(stratId, tf, lev),
    };
    state.podsData = await apiFetch("/api/pods/create", { method: "POST", body: JSON.stringify(newPod) });
    $("newPodPanel").style.display = "none";
    _npTargetCoin = "";
    if (!state.selectedCoinPod) state.selectedCoinPod = {};
    if (coins[0]) state.selectedCoinPod[coins[0]] = newPodId;
    renderPodsView({ preserveBudgetDraft: !$("btnSaveBudget").disabled });
    await refreshDeskOverview();
    setPodsBanner("ok", isStandby
      ? `已为「${coins[0]}」新增待命备选方案：${name}（不占资金上限，可随时点「切换并启动」）。`
      : `已添加并激活币种「${coins.join(",")}」(${name} · 资金 ${fmtNum(capital)} U)。`);
  } catch (err) {
    setPodsBanner("err", `添加失败: ${err.message}`);
  }
});

$("btnSaveBudget").addEventListener("click", async () => {
  const btn = $("btnSaveBudget");
  const val = Number($("inTotalBudget").value);
  if (!Number.isFinite(val) || val <= 0) {
    setPodsBanner("err", "总仓位资金上限必须大于 0。");
    return;
  }
  btn.disabled = true;
  try {
    state.podsData = await apiFetch("/api/pods/budget", {
      method: "PATCH",
      body: JSON.stringify({ total_budget_usdt: val }),
    });
    renderPodsView();
    await refreshDeskOverview();
    setPodsBanner("ok", `已更新总仓位资金上限为 ${fmtNum(val)} U。`);
  } catch (err) {
    setPodsBanner("err", `保存上限失败: ${err.message}`);
    syncGlobalPodButtons();
  }
});

async function runMultiPodBacktest(triggerBtn) {
  const dirtyIds = getDirtyPodIds();
  if (dirtyIds.length) {
    const msg = `存在未保存的仓位修改 (${dirtyIds.join(", ")})，请先逐仓保存或还原后再运行回测。`;
    setPodsBanner("err", msg);
    if (typeof showToast === "function") showToast(msg, "err", 3600);
    return;
  }
  const origText = triggerBtn ? triggerBtn.textContent : "运行多仓逐仓回测";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "检测数据 / 回测中...";
  }
  setPodsBanner("ok", "正在检测缺失历史数据并运行 2024 + 2026 多仓逐仓回测（首次缺少数据时会自动下载，请稍候）...");
  if (typeof showToast === "function") showToast("正在运行多仓逐仓历史回测，请稍候...", "info", 2600);
  try {
    const res = await apiFetch("/api/pods/backtest", { method: "POST", body: JSON.stringify({ exchange: "okx" }) });
    state.podsData = res;
    renderPodsView({ preserveBudgetDraft: $("btnSaveBudget") ? !$("btnSaveBudget").disabled : false });
    const dlCnt = (res.downloaded_files && res.downloaded_files.length) || 0;
    const dlHint = dlCnt > 0 ? `，已自动下载 ${dlCnt} 份历史行情` : "";
    const skippedNote = (res.skipped_pods && res.skipped_pods.length)
      ? `（已跳过分钟级仓位 ${res.skipped_pods.join("、")}，本地历史数据为 1H 粒度）`
      : "";
    const doneMsg = `多仓逐仓回测完成${dlHint}${skippedNote}`;
    setPodsBanner("ok", `${doneMsg}，已跳转至「历史研究归档 → 多仓组合回测」。`);
    if (typeof showToast === "function") showToast(doneMsg, "ok", 3600);
    if (state.activeView !== "research" || state.researchTab !== "pods_bt") {
      switchView("research", { researchTab: "pods_bt" });
    } else {
      renderPodsBacktestChartAndTable();
    }
  } catch (err) {
    setPodsBanner("err", `多仓回测失败: ${err.message}`);
    if (typeof showToast === "function") showToast(`多仓回测失败: ${err.message}`, "err", 3600);
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origText;
    }
  }
}

if ($("btnPodsBacktest")) {
  $("btnPodsBacktest").addEventListener("click", () => runMultiPodBacktest($("btnPodsBacktest")));
}
if ($("btnResearchRunPodsBt")) {
  $("btnResearchRunPodsBt").addEventListener("click", () => runMultiPodBacktest($("btnResearchRunPodsBt")));
}
if ($("btnResearchRerunPodsBt")) {
  $("btnResearchRerunPodsBt").addEventListener("click", () => runMultiPodBacktest($("btnResearchRerunPodsBt")));
}
if ($("btnResearchGotoPods")) {
  $("btnResearchGotoPods").addEventListener("click", () => switchView("pods"));
}

if ($("btnPodsCheck")) {
  $("btnPodsCheck").addEventListener("click", async () => {
    const dirtyIds = getDirtyPodIds();
    if (dirtyIds.length) {
      setPodsBanner("err", `存在未保存的仓位修改 (${dirtyIds.join(", ")})，请先逐仓保存或还原后再执行预检。`);
      return;
    }
    const btn = $("btnPodsCheck");
    btn.disabled = true;
    btn.textContent = "预检中...";
    try {
      const res = await apiFetch("/api/pods/demo/check", { method: "POST" });
      if ($("logTerminal")) $("logTerminal").textContent = res.output || "(无输出)";
      if (res.exit_code === 0) {
        setPodsBanner("ok", "多仓逐仓连通性预检通过！完整输出可在「系统设置 → 引擎诊断」查看。");
      } else {
        const lines = (res.output || "").trim().split(/\r?\n/).filter(Boolean);
        setPodsBanner("err", `预检异常 (exit_code=${res.exit_code}): ${lines[lines.length - 1] || ""}`);
        if (typeof openPrecheckResultModal === "function") {
          openPrecheckResultModal(res, "多仓连通性预检异常");
        }
      }
    } catch (err) {
      setPodsBanner("err", `预检请求失败: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "多仓连通性预检";
    }
  });
}

if ($("btnPodsStart")) {
  $("btnPodsStart").addEventListener("click", async () => {
    const dirtyIds = getDirtyPodIds();
    if (dirtyIds.length) {
      setPodsBanner("err", `存在未保存的仓位修改 (${dirtyIds.join(", ")})，请先逐仓保存或还原后再全部启动。`);
      return;
    }
    try {
      const res = await apiFetch("/api/pods/start-all", { method: "POST" });
      await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods({ preserveBudgetDraft: !$("btnSaveBudget").disabled })]);
      const skipped = (res && Array.isArray(res.skipped_conflicts) && res.skipped_conflicts) || [];
      if (skipped.length) {
        setPodsBanner("ok", `已启动非冲突独立仓！以下同币种冲突仓位已自动跳过：${skipped.join("；")}`);
      } else {
        setPodsBanner("ok", "已启动全部已启用的独立仓！可在「交易总台」实时查看持仓与事件。");
      }
    } catch (err) {
      setPodsBanner("err", `全部启动失败: ${err.message}`);
    }
  });
}

if ($("btnPodsStop")) {
  $("btnPodsStop").addEventListener("click", async () => {
    try {
      await apiFetch("/api/pods/stop-all", { method: "POST" });
      await Promise.all([refreshDemoStatus(), refreshDeskOverview(), loadPods()]);
      setPodsBanner("ok", "已停止全部运行中的独立仓。");
    } catch (err) {
      setPodsBanner("err", `全部停止失败: ${err.message}`);
    }
  });
}
