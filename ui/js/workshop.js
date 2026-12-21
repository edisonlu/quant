// Strategy Workshop (Custom Strategies + Partial TP / Custom Grid)
function setSbBanner(kind, text) {
  const b = $("sbBanner");
  if (!b) return;
  b.className = text ? `status-banner show ${kind}` : "status-banner";
  b.textContent = text || "";
}

function defaultCondParams(ctype) {
  if (ctype === "ema_cross") return { type: "ema_cross", fast_period: 12, slow_period: 26 };
  if (ctype === "price_ema") return { type: "price_ema", period: 200 };
  if (ctype === "rsi") return { type: "rsi", period: 14, oversold: 30, overbought: 70 };
  if (ctype === "bollinger") return { type: "bollinger", period: 20, std_mult: 2.0, mode: "reversion" };
  if (ctype === "donchian") return { type: "donchian", period: 20 };
  if (ctype === "htf_ema_regime") return { type: "htf_ema_regime", htf_tf: "1D", fast_period: 10, slow_period: 30 };
  if (ctype === "neural_momentum") {
    return {
      type: "neural_momentum",
      short_len: 10,
      long_len: 25,
      signal_len: 9,
      w_cross: 12,
      w_trend: 10,
      w_accel: 4,
      deadband: 1.0,
      use_mtf: true,
      htf_tf: "1D",
      entry_mode: "pullback_resume",
    };
  }
  if (ctype === "fractal_alligator") {
    return {
      type: "fractal_alligator",
      strict_fractal: "high",
      fractal_trigger: "close",
      require_mouth_open: false,
      min_vol_level: 40,
      vol_lookback: 50,
    };
  }
  return { type: "er_filter", period: 14, threshold: 0.28, mode: "trend" };
}

function numVal(el, fallback) {
  if (!el || el.value === "") return fallback;
  const n = Number(el.value);
  return Number.isFinite(n) ? n : fallback;
}

function renderConditionRows() {
  const box = $("sbCondList");
  if (!box) return;
  const conds = state.sbConditions || [];
  box.innerHTML = conds
    .map((c, idx) => {
      let paramsHtml = "";
      if (c.type === "ema_cross") {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">快线</span>
          <input type="number" class="sb-c-p1" min="2" max="100" value="${c.fast_period ?? 12}" style="width:72px;" />
          <span class="muted" style="font-size:11.5px;">慢线</span>
          <input type="number" class="sb-c-p2" min="5" max="300" value="${c.slow_period ?? 26}" style="width:72px;" />
        `;
      } else if (c.type === "price_ema") {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">EMA周期</span>
          <input type="number" class="sb-c-p1" min="5" max="400" value="${c.period ?? 200}" style="width:80px;" />
        `;
      } else if (c.type === "rsi") {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">周期</span>
          <input type="number" class="sb-c-p1" min="2" max="100" value="${c.period ?? 14}" style="width:66px;" />
          <span class="muted" style="font-size:11.5px;">超卖≤</span>
          <input type="number" class="sb-c-p2" min="5" max="49" value="${c.oversold ?? 30}" style="width:66px;" />
          <span class="muted" style="font-size:11.5px;">超买≥</span>
          <input type="number" class="sb-c-p3" min="51" max="95" value="${c.overbought ?? 70}" style="width:66px;" />
        `;
      } else if (c.type === "bollinger") {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">周期</span>
          <input type="number" class="sb-c-p1" min="5" max="200" value="${c.period ?? 20}" style="width:68px;" />
          <span class="muted" style="font-size:11.5px;">标准差</span>
          <input type="number" class="sb-c-p2" step="0.1" min="0.5" max="5" value="${c.std_mult ?? 2.0}" style="width:68px;" />
          <select class="sb-c-mode">
            <option value="reversion" ${(c.mode || "reversion") === "reversion" ? "selected" : ""}>触轨回归</option>
            <option value="breakout" ${c.mode === "breakout" ? "selected" : ""}>破轨突破</option>
          </select>
        `;
      } else if (c.type === "donchian") {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">突破周期</span>
          <input type="number" class="sb-c-p1" min="5" max="200" value="${c.period ?? 20}" style="width:80px;" />
        `;
      } else if (c.type === "htf_ema_regime") {
        const htf = c.htf_tf || "1D";
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">高周期</span>
          <select class="sb-c-htf">
            <option value="1H" ${htf === "1H" ? "selected" : ""}>1H</option>
            <option value="4H" ${htf === "4H" ? "selected" : ""}>4H</option>
            <option value="1D" ${htf === "1D" ? "selected" : ""}>1D</option>
          </select>
          <span class="muted" style="font-size:11.5px;">快线</span>
          <input type="number" class="sb-c-p1" min="2" max="100" value="${c.fast_period ?? 10}" style="width:68px;" />
          <span class="muted" style="font-size:11.5px;">慢线</span>
          <input type="number" class="sb-c-p2" min="5" max="300" value="${c.slow_period ?? 30}" style="width:68px;" />
        `;
      } else if (c.type === "neural_momentum") {
        const htf = c.htf_tf || "1D";
        const mode = c.entry_mode || "pullback_resume";
        const useMtf = c.use_mtf !== false;
        paramsHtml = `
          <div class="nm-param-grid">
            <label class="nm-mini-field"><span>快线 EMA</span><input type="number" class="sb-c-p1" min="2" max="100" value="${c.short_len ?? 10}" /></label>
            <label class="nm-mini-field"><span>慢线 EMA</span><input type="number" class="sb-c-p2" min="5" max="300" value="${c.long_len ?? 25}" /></label>
            <label class="nm-mini-field"><span>得分平滑</span><input type="number" class="sb-c-p3" min="2" max="100" value="${c.signal_len ?? 9}" /></label>
            <label class="nm-mini-field"><span>死区阈值</span><input type="number" class="sb-c-p4" step="0.5" min="0" max="50" value="${c.deadband ?? 1.0}" /></label>
            <label class="nm-mini-field"><span>跨界权重</span><input type="number" class="sb-c-w1" step="1" min="0" max="100" value="${c.w_cross ?? 12}" /></label>
            <label class="nm-mini-field"><span>趋势权重</span><input type="number" class="sb-c-w2" step="1" min="0" max="100" value="${c.w_trend ?? 10}" /></label>
            <label class="nm-mini-field"><span>加速权重</span><input type="number" class="sb-c-w3" step="1" min="0" max="100" value="${c.w_accel ?? 4}" /></label>
            <label class="nm-mini-field nm-mini-wide"><span>入场模式</span><select class="sb-c-mode">
              <option value="pullback_resume" ${mode === "pullback_resume" ? "selected" : ""}>顺势回调再入</option>
              <option value="cross" ${mode === "cross" ? "selected" : ""}>过0轴交叉</option>
            </select></label>
            <label class="nm-mini-field"><span>MTF 周期</span><select class="sb-c-htf">
              <option value="1H" ${htf === "1H" ? "selected" : ""}>1H</option>
              <option value="4H" ${htf === "4H" ? "selected" : ""}>4H</option>
              <option value="1D" ${htf === "1D" ? "selected" : ""}>1D</option>
            </select></label>
            <label class="check-item nm-mini-check"><input type="checkbox" class="sb-c-mtf" ${useMtf ? "checked" : ""} /> 启用 MTF</label>
          </div>
        `;
      } else if (c.type === "fractal_alligator") {
        const strict = c.strict_fractal || "high";
        const trig = c.fractal_trigger || "close";
        const reqMouth = Boolean(c.require_mouth_open);
        paramsHtml = `
          <div class="nm-param-grid fa-param-grid">
            <label class="nm-mini-field"><span>碎形严格度</span><select class="sb-c-fa-strict">
              <option value="high" ${strict === "high" ? "selected" : ""}>高过滤 (突破三线)</option>
              <option value="medium" ${strict === "medium" ? "selected" : ""}>中过滤 (过齿线)</option>
              <option value="no" ${strict === "no" ? "selected" : ""}>无过滤 (全分型)</option>
            </select></label>
            <label class="nm-mini-field"><span>突破触发方式</span><select class="sb-c-fa-trig">
              <option value="close" ${trig === "close" ? "selected" : ""}>收盘突破</option>
              <option value="high_low" ${trig === "high_low" ? "selected" : ""}>影线穿透</option>
            </select></label>
            <label class="nm-mini-field"><span>放量阈值 (0=关)</span><input type="number" class="sb-c-p1" step="5" min="0" max="99" value="${c.min_vol_level ?? 40}" /></label>
            <label class="nm-mini-field"><span>均量窗口</span><input type="number" class="sb-c-p2" min="20" max="500" value="${c.vol_lookback ?? 50}" /></label>
            <label class="check-item nm-mini-check"><input type="checkbox" class="sb-c-fa-mouth" ${reqMouth ? "checked" : ""} /> 要求鳄鱼张口</label>
          </div>
        `;
      } else {
        paramsHtml = `
          <span class="muted" style="font-size:11.5px;">周期</span>
          <input type="number" class="sb-c-p1" min="5" max="100" value="${c.period ?? 14}" style="width:68px;" />
          <span class="muted" style="font-size:11.5px;">阈值</span>
          <input type="number" class="sb-c-p2" step="0.02" min="0.05" max="0.95" value="${c.threshold ?? 0.28}" style="width:74px;" />
          <select class="sb-c-mode">
            <option value="trend" ${(c.mode || "trend") === "trend" ? "selected" : ""}>趋势 (≥阈值)</option>
            <option value="range" ${c.mode === "range" ? "selected" : ""}>震荡 (≤阈值)</option>
          </select>
        `;
      }
      return `
        <div class="rule-row" data-cond-idx="${idx}">
          <span class="badge" style="padding:2px 6px;">${idx === 0 ? "主条件" : "且 / AND"}</span>
          <select class="sb-c-type">
            <option value="ema_cross" ${c.type === "ema_cross" ? "selected" : ""}>双均线交叉 (EMA)</option>
            <option value="fractal_alligator" ${c.type === "fractal_alligator" ? "selected" : ""}>鳄鱼碎形突破 + 放量</option>
            <option value="neural_momentum" ${c.type === "neural_momentum" ? "selected" : ""}>神经动量评分 (MTF)</option>
            <option value="htf_ema_regime" ${c.type === "htf_ema_regime" ? "selected" : ""}>高周期宏观均线过滤</option>
            <option value="price_ema" ${c.type === "price_ema" ? "selected" : ""}>均线趋势过滤 (收盘vsEMA)</option>
            <option value="rsi" ${c.type === "rsi" ? "selected" : ""}>RSI 超买超卖</option>
            <option value="bollinger" ${c.type === "bollinger" ? "selected" : ""}>布林带</option>
            <option value="donchian" ${c.type === "donchian" ? "selected" : ""}>唐奇安通道突破</option>
            <option value="er_filter" ${c.type === "er_filter" ? "selected" : ""}>ER 效率比过滤</option>
          </select>
          ${paramsHtml}
          <button class="btn btn-danger btn-sm sb-c-del" type="button" ${conds.length <= 1 ? "disabled" : ""} style="margin-left:auto;">删除</button>
        </div>
      `;
    })
    .join("");

  if ($("btnSbAddCond")) $("btnSbAddCond").disabled = conds.length >= 3;
}

function syncConditionsFromDom() {
  const rows = Array.from(document.querySelectorAll("#sbCondList .rule-row"));
  state.sbConditions = rows.map((row) => {
    const type = row.querySelector(".sb-c-type").value;
    const p1 = numVal(row.querySelector(".sb-c-p1"), NaN);
    const p2 = numVal(row.querySelector(".sb-c-p2"), NaN);
    const p3 = numVal(row.querySelector(".sb-c-p3"), NaN);
    const mode = row.querySelector(".sb-c-mode")?.value;
    if (type === "ema_cross") return { type, fast_period: Number.isFinite(p1) ? p1 : 12, slow_period: Number.isFinite(p2) ? p2 : 26 };
    if (type === "price_ema") return { type, period: Number.isFinite(p1) ? p1 : 200 };
    if (type === "rsi") return { type, period: Number.isFinite(p1) ? p1 : 14, oversold: Number.isFinite(p2) ? p2 : 30, overbought: Number.isFinite(p3) ? p3 : 70 };
    if (type === "bollinger") return { type, period: Number.isFinite(p1) ? p1 : 20, std_mult: Number.isFinite(p2) ? p2 : 2.0, mode: mode || "reversion" };
    if (type === "donchian") return { type, period: Number.isFinite(p1) ? p1 : 20 };
    if (type === "htf_ema_regime") {
      return {
        type,
        htf_tf: row.querySelector(".sb-c-htf")?.value || "1D",
        fast_period: Number.isFinite(p1) ? p1 : 10,
        slow_period: Number.isFinite(p2) ? p2 : 30,
      };
    }
    if (type === "neural_momentum") {
      return {
        type,
        short_len: Number.isFinite(p1) ? p1 : 10,
        long_len: Number.isFinite(p2) ? p2 : 25,
        signal_len: Number.isFinite(p3) ? p3 : 9,
        deadband: numVal(row.querySelector(".sb-c-p4"), 1.0),
        w_cross: numVal(row.querySelector(".sb-c-w1"), 12.0),
        w_trend: numVal(row.querySelector(".sb-c-w2"), 10.0),
        w_accel: numVal(row.querySelector(".sb-c-w3"), 4.0),
        use_mtf: row.querySelector(".sb-c-mtf") ? Boolean(row.querySelector(".sb-c-mtf").checked) : true,
        htf_tf: row.querySelector(".sb-c-htf")?.value || "1D",
        entry_mode: mode || "pullback_resume",
      };
    }
    if (type === "fractal_alligator") {
      return {
        type,
        strict_fractal: row.querySelector(".sb-c-fa-strict")?.value || "high",
        fractal_trigger: row.querySelector(".sb-c-fa-trig")?.value || "close",
        require_mouth_open: row.querySelector(".sb-c-fa-mouth") ? Boolean(row.querySelector(".sb-c-fa-mouth").checked) : false,
        min_vol_level: Number.isFinite(p1) ? p1 : 40,
        vol_lookback: Number.isFinite(p2) ? p2 : 141,
      };
    }
    return { type: "er_filter", period: Number.isFinite(p1) ? p1 : 14, threshold: Number.isFinite(p2) ? p2 : 0.28, mode: mode || "trend" };
  });
}

function renderTpTierRows() {
  const box = $("sbTpTierList");
  if (!box) return;
  const tiers = state.sbTpTiers || [];
  const tpMode = $("sbTpMode") ? $("sbTpMode").value : "rr";
  const unitTxt = tpMode === "rr" ? "倍盈亏比 (R)" : (tpMode === "price_pct" ? "% 价格涨跌" : "% 保证金ROI");
  box.innerHTML = tiers
    .map((t, idx) => `
      <div class="rule-row tp-tier-row" data-tier-idx="${idx}">
        <span class="badge" style="padding:2px 6px;">第 ${idx + 1} 档 (T${idx + 1})</span>
        <span class="muted" style="font-size:11.5px;">目标</span>
        <input type="number" class="sb-t-target" step="0.1" min="0.1" value="${t.target ?? 1.5}" style="width:76px;" />
        <span class="muted" style="font-size:11.5px;">${unitTxt} → 平初始仓位</span>
        <input type="number" class="sb-t-pct" step="5" min="10" max="100" value="${t.close_pct ?? 50}" style="width:72px;" />
        <span class="muted" style="font-size:11.5px;">%</span>
        <button class="btn btn-danger btn-sm sb-t-del" type="button" ${tiers.length <= 1 ? "disabled" : ""} style="margin-left:auto;">删除</button>
      </div>
    `)
    .join("");

  const totalPct = tiers.reduce((acc, t) => acc + Number(t.close_pct || 0), 0);
  const remPct = Math.max(0, 100 - totalPct);
  if ($("sbTierSummary")) {
    $("sbTierSummary").textContent = totalPct > 100.01
      ? `警告：累计平仓比例 (${totalPct.toFixed(0)}%) 超过 100%，请调低各档比例。`
      : `累计分批平仓: ${totalPct.toFixed(0)}%（剩余仓位 ${remPct.toFixed(0)}% 由保本/移动止损保护）`;
    $("sbTierSummary").style.color = totalPct > 100.01 ? "var(--neg)" : "";
  }
  if ($("btnSbAddTier")) $("btnSbAddTier").disabled = tiers.length >= 3;
}

function syncTpTiersFromDom() {
  const rows = Array.from(document.querySelectorAll("#sbTpTierList .tp-tier-row"));
  state.sbTpTiers = rows.map((row) => ({
    target: Number(row.querySelector(".sb-t-target")?.value || 1.5),
    close_pct: Number(row.querySelector(".sb-t-pct")?.value || 50),
  }));
}

function syncStrategyBuilderVisibility() {
  const eng = state.sbEngine || "custom_tpsl";
  document.querySelectorAll("#sbEngineSeg [data-sb-engine]").forEach((b) => {
    b.classList.toggle("active", b.dataset.sbEngine === eng);
    b.disabled = Boolean(state.sbEditingId);
  });
  if ($("sbTpslFields")) $("sbTpslFields").style.display = eng === "custom_tpsl" ? "block" : "none";
  if ($("sbGridFields")) $("sbGridFields").style.display = eng === "custom_grid" ? "block" : "none";

  const slMode = $("sbSlMode")?.value || "atr";
  if ($("sbSlValueLabel")) {
    $("sbSlValueLabel").textContent = slMode === "atr"
      ? "止损倍数 (×ATR)"
      : (slMode === "price_pct" ? "价格止损跌幅 (%)" : "保证金 ROI 止损 (%)");
  }

  const tpMode = $("sbTpMode")?.value || "rr";
  const isTierTp = tpMode === "rr" || tpMode === "price_pct" || tpMode === "roi_pct";
  if ($("sbTpTiersBox")) $("sbTpTiersBox").style.display = isTierTp ? "block" : "none";
  const showTrailMult = tpMode === "atr_trail" || (isTierTp && $("sbTrailAfterTp1")?.checked);
  if ($("sbTrailMultWrap")) $("sbTrailMultWrap").style.display = showTrailMult ? "grid" : "none";

  const sizingMode = $("sbSizingMode")?.value || "risk_pct";
  if ($("sbRiskWrap")) $("sbRiskWrap").style.display = sizingMode === "risk_pct" ? "flex" : "none";
  if ($("sbMarginWrap")) $("sbMarginWrap").style.display = sizingMode === "margin_pct" ? "flex" : "none";

  const stepMode = $("sbGridStepMode")?.value || "atr";
  document.querySelectorAll(".sb-grid-atr-only").forEach((el) => {
    el.style.display = stepMode === "atr" ? "flex" : "none";
  });
  if ($("sbGridFixedWrap")) $("sbGridFixedWrap").style.display = stepMode === "fixed" ? "flex" : "none";

  const btLevEl = $("sbBtLev");
  const btLevHint = $("sbBtLevHint");
  const isRoiMode = eng === "custom_tpsl" && (slMode === "roi_pct" || tpMode === "roi_pct");
  const isMarginSizing = eng === "custom_tpsl" && sizingMode === "margin_pct";
  if (btLevEl && btLevHint) {
    if (isMarginSizing) {
      btLevHint.textContent = "参与算量：名义开仓额 = 投入保证金 × 此杠杆";
      btLevHint.style.color = "var(--accent)";
    } else if (isRoiMode) {
      btLevHint.textContent = "参与计算：ROI 止盈/止损按此杠杆折算价差";
      btLevHint.style.color = "var(--accent)";
    } else if (eng === "custom_grid") {
      const ceilLev = Math.max(1, Math.min(100, Math.ceil(Number($("sbGridMaxLev")?.value || 3))));
      btLevEl.value = String(ceilLev);
      btLevHint.textContent = "仅用于保证金测算，单格下单量由左侧网格上限控制（已自动同步）";
      btLevHint.style.color = "";
    } else {
      const ceilLev = Math.max(1, Math.min(100, Math.ceil(Number($("sbMaxLev")?.value || 3))));
      btLevEl.value = String(ceilLev);
      btLevHint.textContent = "风险定仓模式：仅用于保证金测算，不改变下单量（已随左侧上限同步）";
      btLevHint.style.color = "";
    }
  }

  if ($("btnSbSave")) {
    $("btnSbSave").disabled = Boolean(state.sbEditingLocked);
    $("btnSbSave").textContent = state.sbEditingId ? (state.sbEditingLocked ? "使用中不可覆写" : "保存修改") : "保存策略";
  }
}

function resetStrategyBuilder() {
  state.sbEditingId = null;
  state.sbEditingLocked = false;
  state.sbEngine = "custom_tpsl";
  if ($("sbHeaderTitle")) $("sbHeaderTitle").textContent = "新建自定义策略";
  if ($("sbName")) $("sbName").value = "";
  if ($("sbDesc")) $("sbDesc").value = "";
  if ($("sbTimeframe")) $("sbTimeframe").value = "1H";
  if ($("sbDirection")) $("sbDirection").value = "both";
  if ($("sbAtrPeriod")) $("sbAtrPeriod").value = "14";
  if ($("sbSlMode")) $("sbSlMode").value = "atr";
  if ($("sbSlValue")) $("sbSlValue").value = "2.0";
  if ($("sbTpMode")) $("sbTpMode").value = "rr";
  if ($("sbBreakevenTp1")) $("sbBreakevenTp1").checked = true;
  if ($("sbTrailAfterTp1")) $("sbTrailAfterTp1").checked = false;
  if ($("sbTrailMult")) $("sbTrailMult").value = "2.5";
  if ($("sbSizingMode")) $("sbSizingMode").value = "risk_pct";
  if ($("sbRiskPct")) $("sbRiskPct").value = "0.012";
  if ($("sbMarginFrac")) $("sbMarginFrac").value = "0.30";
  if ($("sbMaxLev")) $("sbMaxLev").value = "1.5";
  if ($("sbCooldown")) $("sbCooldown").value = "1";
  if ($("sbMaxHold")) $("sbMaxHold").value = "0";
  if ($("sbReverseSig")) $("sbReverseSig").checked = false;
  if ($("sbExitRegimeFlip")) $("sbExitRegimeFlip").checked = false;

  if ($("sbGridDir")) $("sbGridDir").value = "ema_auto";
  if ($("sbGridStepMode")) $("sbGridStepMode").value = "atr";
  if ($("sbGridLevels")) $("sbGridLevels").value = "5";
  if ($("sbGridMaxLev")) $("sbGridMaxLev").value = "1.5";
  if ($("sbGridAtrMult")) $("sbGridAtrMult").value = "1.2";
  if ($("sbGridStepMin")) $("sbGridStepMin").value = "0.012";
  if ($("sbGridStepMax")) $("sbGridStepMax").value = "0.035";
  if ($("sbGridFixedStep")) $("sbGridFixedStep").value = "0.015";
  if ($("sbGridEmaPeriod")) $("sbGridEmaPeriod").value = "200";
  if ($("sbGridAtrPeriod")) $("sbGridAtrPeriod").value = "24";
  if ($("sbGridErPeriod")) $("sbGridErPeriod").value = "24";
  if ($("sbGridErPause")) $("sbGridErPause").value = "0.35";
  if ($("sbGridStopExtra")) $("sbGridStopExtra").value = "1.5";
  if ($("sbGridCooldown")) $("sbGridCooldown").value = "4";

  state.sbConditions = [defaultCondParams("ema_cross")];
  state.sbTpTiers = [
    { target: 1.5, close_pct: 50 },
    { target: 3.0, close_pct: 50 },
  ];
  state.sbPreviewData = null;
  if ($("sbPresetSelect")) $("sbPresetSelect").value = "";
  if ($("sbBtResultBox")) $("sbBtResultBox").style.display = "none";
  if ($("sbBtPlaceholder")) $("sbBtPlaceholder").style.display = "block";
  setSbBanner("", "");
  renderConditionRows();
  renderTpTierRows();
  syncStrategyBuilderVisibility();
}

function loadStrategyIntoBuilder(rec) {
  if (!rec) return;
  state.sbEditingId = rec.strategy_id;
  state.sbEditingLocked = Boolean(rec.locked);
  state.sbEngine = rec.engine_type || "custom_tpsl";
  if ($("sbHeaderTitle")) {
    $("sbHeaderTitle").textContent = rec.locked ? `只读查看（运行中）: ${rec.name}` : `编辑策略: ${rec.name}`;
  }
  if ($("sbName")) $("sbName").value = rec.name || "";
  if ($("sbDesc")) $("sbDesc").value = rec.description || "";
  if ($("sbTimeframe")) $("sbTimeframe").value = rec.default_timeframe || "1H";

  const d = rec.definition || {};
  if (state.sbEngine === "custom_tpsl") {
    $("sbDirection").value = d.direction || "both";
    $("sbAtrPeriod").value = d.atr_period ?? 14;
    $("sbSlMode").value = d.sl_mode || "atr";
    $("sbSlValue").value = d.sl_value ?? 2.0;
    $("sbTpMode").value = d.tp_mode || "rr";
    $("sbBreakevenTp1").checked = d.breakeven_after_tp1 !== false;
    $("sbTrailAfterTp1").checked = Boolean(d.trail_after_tp1);
    $("sbTrailMult").value = d.trail_atr_mult ?? 2.5;
    $("sbSizingMode").value = d.sizing_mode || "risk_pct";
    $("sbRiskPct").value = d.risk_per_trade ?? 0.012;
    $("sbMarginFrac").value = d.margin_fraction ?? 0.30;
    $("sbMaxLev").value = d.max_leverage ?? 1.5;
    $("sbCooldown").value = d.cooldown_bars ?? 1;
    $("sbMaxHold").value = d.max_hold_bars ?? 0;
    $("sbReverseSig").checked = Boolean(d.reverse_on_signal);
    if ($("sbExitRegimeFlip")) $("sbExitRegimeFlip").checked = Boolean(d.exit_on_regime_flip);
    state.sbConditions = (d.conditions && d.conditions.length) ? JSON.parse(JSON.stringify(d.conditions)) : [defaultCondParams("ema_cross")];
    state.sbTpTiers = (d.tp_tiers && d.tp_tiers.length) ? JSON.parse(JSON.stringify(d.tp_tiers)) : [{ target: 2.0, close_pct: 100 }];
    renderConditionRows();
    renderTpTierRows();
  } else {
    $("sbGridDir").value = d.direction_mode || "ema_auto";
    $("sbGridStepMode").value = d.step_mode || "atr";
    $("sbGridLevels").value = d.levels ?? 5;
    $("sbGridMaxLev").value = d.max_leverage ?? 1.5;
    $("sbGridAtrMult").value = d.atr_mult ?? 1.2;
    $("sbGridStepMin").value = d.step_min_pct ?? 0.012;
    $("sbGridStepMax").value = d.step_max_pct ?? 0.035;
    $("sbGridFixedStep").value = d.fixed_step_pct ?? 0.015;
    $("sbGridEmaPeriod").value = d.ema_period ?? 200;
    $("sbGridAtrPeriod").value = d.atr_period ?? 24;
    $("sbGridErPeriod").value = d.er_period ?? 24;
    $("sbGridErPause").value = d.er_pause_threshold ?? 0.35;
    $("sbGridStopExtra").value = d.stop_extra_levels ?? 1.5;
    $("sbGridCooldown").value = d.cooldown_bars ?? 4;
  }
  if ($("sbPresetSelect")) $("sbPresetSelect").value = "";
  setSbBanner(rec.locked ? "err" : "", rec.locked ? "该策略正被运行中/持仓中的独立仓使用，不可直接覆写，可返回策略库点击「复制」迭代新版本。" : "");
  syncStrategyBuilderVisibility();
  switchWorkshopTab("editor");
  if ($("view-strategies")) $("view-strategies").scrollIntoView({ behavior: "smooth", block: "start" });
}

function collectStrategyBuilderPayload() {
  const eng = state.sbEngine || "custom_tpsl";
  let definition;
  if (eng === "custom_tpsl") {
    syncConditionsFromDom();
    syncTpTiersFromDom();
    definition = {
      direction: $("sbDirection").value,
      conditions: state.sbConditions,
      sl_mode: $("sbSlMode").value,
      sl_value: Number($("sbSlValue").value),
      tp_mode: $("sbTpMode").value,
      tp_tiers: state.sbTpTiers,
      breakeven_after_tp1: $("sbBreakevenTp1").checked,
      trail_after_tp1: $("sbTrailAfterTp1").checked,
      trail_atr_mult: Number($("sbTrailMult").value),
      atr_period: Number($("sbAtrPeriod").value),
      reverse_on_signal: $("sbReverseSig").checked,
      exit_on_regime_flip: Boolean($("sbExitRegimeFlip")?.checked),
      cooldown_bars: Number($("sbCooldown").value),
      max_hold_bars: Number($("sbMaxHold").value),
      sizing_mode: $("sbSizingMode").value,
      risk_per_trade: Number($("sbRiskPct").value),
      margin_fraction: Number($("sbMarginFrac").value),
      max_leverage: Number($("sbMaxLev").value),
    };
  } else {
    definition = {
      direction_mode: $("sbGridDir").value,
      step_mode: $("sbGridStepMode").value,
      levels: Number($("sbGridLevels").value),
      max_leverage: Number($("sbGridMaxLev").value),
      atr_mult: Number($("sbGridAtrMult").value),
      step_min_pct: Number($("sbGridStepMin").value),
      step_max_pct: Number($("sbGridStepMax").value),
      fixed_step_pct: Number($("sbGridFixedStep").value),
      ema_period: Number($("sbGridEmaPeriod").value),
      atr_period: Number($("sbGridAtrPeriod").value),
      er_period: Number($("sbGridErPeriod").value),
      er_pause_threshold: Number($("sbGridErPause").value),
      stop_extra_levels: Number($("sbGridStopExtra").value),
      cooldown_bars: Number($("sbGridCooldown").value),
    };
  }
  return {
    name: $("sbName").value.trim(),
    description: $("sbDesc").value.trim(),
    engine_type: eng,
    default_timeframe: $("sbTimeframe").value || "1H",
    definition,
  };
}

function renderCustomStratList() {
  const listEl = $("customStratList");
  const cntEl = $("customStratCount");
  if (!listEl) return;
  const items = state.customStrategies || [];
  if (cntEl) cntEl.textContent = String(items.length);
  if (!items.length) {
    listEl.innerHTML = `
      <div class="strat-library-empty">
        <div style="font-size:15px; font-weight:700; color:var(--ink-primary); margin-bottom:6px;">还没有自定义策略</div>
        <div class="muted" style="font-size:13px; margin-bottom:14px;">点击右上角「+ 新建策略」进入编辑器，可从模板快速载入或自由组合入场/止盈止损规则。</div>
        <button class="btn btn-primary btn-sm" id="btnEmptyCreateStrat" type="button">+ 新建我的第一个策略</button>
      </div>
    `;
    if ($("btnEmptyCreateStrat")) {
      $("btnEmptyCreateStrat").addEventListener("click", () => {
        resetStrategyBuilder();
        switchWorkshopTab("editor");
      });
    }
    return;
  }
  listEl.innerHTML = items
    .map((s) => {
      const engBadge = s.engine_type === "custom_grid"
        ? `<span class="user-pill admin">自定义网格</span>`
        : `<span class="user-pill active">止盈止损</span>`;
      const useBadge = s.locked
        ? `<span class="user-pill disabled">运行/持仓中</span>`
        : (s.in_use ? `<span class="badge">已关联独立仓</span>` : "");
      return `
        <div class="strat-saved-card" data-sid="${s.strategy_id}">
          <div class="strat-saved-head">
            <div style="min-width:0;">
              <div style="display:flex; align-items:center; gap:6px; font-weight:700; font-size:14px;">
                <span style="word-break:break-word;">${escHtml(s.name)}</span>
                ${typeof stratHelpBtnHtml === "function" ? stratHelpBtnHtml(s.strategy_id) : ""}
              </div>
              <div class="muted tabular" style="font-size:11.5px; margin-top:3px;">周期 ${escHtml(s.default_timeframe)} · ${escHtml(s.strategy_id)}</div>
            </div>
            <div style="display:flex; gap:4px; flex-wrap:wrap; justify-content:flex-end; flex-shrink:0;">
              ${engBadge}
              ${useBadge}
            </div>
          </div>
          <div class="strat-saved-summary">${escHtml(s.summary || s.description || "暂无规则摘要")}</div>
          <div class="strat-saved-actions">
            <button class="btn btn-sm sb-item-edit" data-sid="${s.strategy_id}" type="button">${s.locked ? "查看" : "编辑"}</button>
            <button class="btn btn-sm sb-item-clone" data-sid="${s.strategy_id}" type="button">复制</button>
            <button class="btn btn-primary btn-sm sb-item-use" data-sid="${s.strategy_id}" type="button">去建仓</button>
            <button class="btn btn-danger btn-sm sb-item-del" data-sid="${s.strategy_id}" type="button" ${s.in_use ? "disabled title='仍被独立仓引用'" : ""}>删除</button>
          </div>
        </div>
      `;
    })
    .join("");
}

async function loadCustomStrategies() {
  const [custRes, allRes] = await Promise.all([
    apiFetch("/api/strategies/custom"),
    apiFetch("/api/strategies"),
  ]);
  state.customStrategies = custRes.strategies || [];
  state.strategies = allRes.strategies || [];
  renderCustomStratList();
}

function renderPreviewBacktestChart() {
  const res = state.sbPreviewData;
  const box = $("sbBtResultBox");
  const placeholder = $("sbBtPlaceholder");
  if (!res || !box) {
    if (placeholder) placeholder.style.display = "block";
    if (box) box.style.display = "none";
    return;
  }
  if (placeholder) placeholder.style.display = "none";
  box.style.display = "block";
  const m = res.metrics || {};
  const kpis = [
    { lbl: "期末净值", val: `${fmtNum(m.end_usdt)} U`, cls: Number(m.end_usdt) >= Number(m.initial_usdt) ? "pos" : "neg" },
    { lbl: "区间收益率", val: `${fmtNum(m.ret_pct, 2, true)}%`, cls: clsSigned(m.ret_pct) },
    { lbl: "数据截至 (UTC)", val: String(m.end_utc || "").slice(0, 16).replace("T", " "), cls: "" },
    { lbl: "预热 K 线数", val: Object.values(m.warmup_bars || {}).join(" / "), cls: "" },
    { lbl: "日级最大回撤", val: `${fmtNum(m.dd_pct, 2)}%`, cls: "neg" },
    { lbl: "K线收盘最大回撤", val: `${fmtNum(m.bar_dd_pct, 2)}%`, cls: "neg" },
    { lbl: "夏普 / 交易数", val: `${fmtNum(m.sharpe, 2)} / ${m.trades ?? 0} 笔`, cls: "" },
    { lbl: "胜率 / 手续费", val: `${fmtNum(m.win_rate_pct, 1)}% / ${fmtNum(m.fees, 2)} U`, cls: "" },
  ];
  $("sbBtKpis").innerHTML = kpis
    .map((k) => `<div class="kpi"><div class="kpi-lbl">${k.lbl}</div><div class="kpi-val ${k.cls}">${k.val}</div></div>`)
    .join("");
  if (typeof window.anime === "function" && !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) {
    const cards = $("sbBtKpis").querySelectorAll(".kpi");
    window.anime.remove(cards);
    window.anime({
      targets: cards,
      opacity: [0, 1],
      translateY: [6, 0],
      duration: 240,
      delay: window.anime.stagger(28),
      easing: "easeOutCubic",
      complete: () => cards.forEach((c) => { c.style.transform = ""; c.style.opacity = ""; }),
    });
  }

  const chartEl = $("sbBtChart");
  if (!chartEl || chartEl.offsetParent === null) return;
  const chart = ensureChart("sbPreview", "sbBtChart");
  const ct = getChartTheme();
  chart.setOption({
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: ct.tooltipBg,
      borderColor: ct.tooltipBorder,
      textStyle: { color: ct.tooltipText, fontSize: 12 },
    },
    grid: { top: 20, right: 16, bottom: 26, left: 52 },
    xAxis: {
      type: "category",
      data: res.dates || [],
      axisLine: { lineStyle: { color: ct.axisLine } },
      axisLabel: { color: ct.axisLabel, fontSize: 11 },
    },
    yAxis: {
      type: "value",
      scale: true,
      axisLabel: { color: ct.axisLabel, fontSize: 11 },
      splitLine: { lineStyle: { color: ct.splitLine, type: "dashed" } },
    },
    series: [
      {
        name: "净值 (USDT)",
        type: "line",
        showSymbol: false,
        smooth: true,
        lineStyle: { width: 2.2, color: "#38BDF8" },
        areaStyle: { color: "rgba(56, 189, 248, 0.14)" },
        data: res.equity || [],
      },
    ],
  }, true);
}

document.querySelectorAll("#sbEngineSeg [data-sb-engine]").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (state.sbEditingId) return;
    state.sbEngine = btn.dataset.sbEngine;
    syncStrategyBuilderVisibility();
  });
});

if ($("btnSbAddCond")) {
  $("btnSbAddCond").addEventListener("click", () => {
    syncConditionsFromDom();
    if (state.sbConditions.length >= 3) return;
    const nextType = state.sbConditions.some((c) => c.type === "price_ema") ? "er_filter" : "price_ema";
    state.sbConditions.push(defaultCondParams(nextType));
    renderConditionRows();
  });
}

if ($("sbCondList")) {
  $("sbCondList").addEventListener("change", (ev) => {
    const typeSel = ev.target.closest(".sb-c-type");
    if (!typeSel) return;
    const row = typeSel.closest(".rule-row");
    const idx = Number(row.dataset.condIdx);
    state.sbConditions[idx] = defaultCondParams(typeSel.value);
    renderConditionRows();
  });
  $("sbCondList").addEventListener("click", (ev) => {
    const delBtn = ev.target.closest(".sb-c-del");
    if (!delBtn) return;
    syncConditionsFromDom();
    const idx = Number(delBtn.closest(".rule-row").dataset.condIdx);
    if (state.sbConditions.length <= 1) return;
    state.sbConditions.splice(idx, 1);
    renderConditionRows();
  });
}

if ($("btnSbAddTier")) {
  $("btnSbAddTier").addEventListener("click", () => {
    syncTpTiersFromDom();
    if (state.sbTpTiers.length >= 3) return;
    const last = state.sbTpTiers[state.sbTpTiers.length - 1] || { target: 1.5, close_pct: 50 };
    const used = state.sbTpTiers.reduce((a, t) => a + Number(t.close_pct || 0), 0);
    const rem = Math.max(10, Math.min(50, 100 - used));
    state.sbTpTiers.push({ target: Number((Number(last.target || 1.5) * 1.5).toFixed(1)), close_pct: rem });
    renderTpTierRows();
  });
}

if ($("sbTpTierList")) {
  $("sbTpTierList").addEventListener("input", () => {
    syncTpTiersFromDom();
    const totalPct = state.sbTpTiers.reduce((acc, t) => acc + Number(t.close_pct || 0), 0);
    const remPct = Math.max(0, 100 - totalPct);
    if ($("sbTierSummary")) {
      $("sbTierSummary").textContent = totalPct > 100.01
        ? `警告：累计平仓比例 (${totalPct.toFixed(0)}%) 超过 100%，请调低各档比例。`
        : `累计分批平仓: ${totalPct.toFixed(0)}%（剩余仓位 ${remPct.toFixed(0)}% 由保本/移动止损保护）`;
      $("sbTierSummary").style.color = totalPct > 100.01 ? "var(--neg)" : "";
    }
  });
  $("sbTpTierList").addEventListener("click", (ev) => {
    const delBtn = ev.target.closest(".sb-t-del");
    if (!delBtn) return;
    syncTpTiersFromDom();
    const idx = Number(delBtn.closest(".tp-tier-row").dataset.tierIdx);
    if (state.sbTpTiers.length <= 1) return;
    state.sbTpTiers.splice(idx, 1);
    renderTpTierRows();
  });
}

["sbSlMode", "sbTpMode", "sbSizingMode", "sbTrailAfterTp1", "sbGridStepMode"].forEach((id) => {
  if ($(id)) {
    $(id).addEventListener("change", () => {
      if (id === "sbTpMode") {
        syncTpTiersFromDom();
        renderTpTierRows();
      }
      syncStrategyBuilderVisibility();
    });
  }
});
["sbMaxLev", "sbGridMaxLev"].forEach((id) => {
  if ($(id)) {
    $(id).addEventListener("input", () => syncStrategyBuilderVisibility());
    $(id).addEventListener("change", () => syncStrategyBuilderVisibility());
  }
});

const WORKSHOP_PRESETS = [
  { id: "nm_1h_4h_be", label: "神经动量 4H协同+保本分批（1H · 震荡波段）" },
  { id: "fa_1h_4h_be", label: "鳄鱼碎形 4H过滤+保本分批（1H · 顺势突破）" },
  { id: "dip_4h_1d_hwr", label: "顺日线回调快收 高胜率（4H · 回调快收）" },
  { id: "grid_15m_wide", label: "宽距防爆动态网格（15M · 震荡网格）" },
  { id: "afdsa_p2_bal", label: "鳄鱼碎形 P2 旗舰（BTC/ETH · 均量50 4H）" },
  { id: "afdsa_p2_agg", label: "鳄鱼碎形 P2 全币稳健（6/6全正 · 均量100 4H）" },
  { id: "v2d", label: "神经动量 V2d 进取（4H · 回调再入 + 1D 过滤）" },
  { id: "v2c", label: "神经动量 V2c 稳健（4H · 过轴交叉 + 1D 过滤）" },
];

const WORKSHOP_PRESET_DEFS = {
  nm_1h_4h_be: {
    name: "神经动量 4H协同+保本分批",
    desc: "1H执行+4H多周期协同，1.4R/2.8R分批止盈+TP1保本追踪，适合震荡波段",
    engineType: "custom_tpsl",
    timeframe: "1H",
    conditions: [
      {
        type: "neural_momentum",
        short_len: 10,
        long_len: 25,
        signal_len: 9,
        w_cross: 12,
        w_trend: 10,
        w_accel: 4,
        deadband: 1.0,
        use_mtf: true,
        htf_tf: "4H",
        entry_mode: "pullback_resume",
      },
    ],
    slMode: "atr",
    slValue: "2.0",
    tpMode: "rr",
    tpTiers: [
      { target: 1.4, close_pct: 50 },
      { target: 2.8, close_pct: 50 },
    ],
    breakevenAfterTp1: true,
    trailAfterTp1: true,
    trailMult: "2.0",
    sizingMode: "risk_pct",
    riskPct: "0.02",
    maxLev: "5.0",
    cooldown: "2",
    exitRegimeFlip: false,
  },
  fa_1h_4h_be: {
    name: "鳄鱼碎形 4H过滤+保本分批",
    desc: "1H鳄鱼碎形+4H EMA(8/21)方向锁，1.5R/3R分批止盈+保本移动",
    engineType: "custom_tpsl",
    timeframe: "1H",
    conditions: [
      {
        type: "fractal_alligator",
        strict_fractal: "high",
        fractal_trigger: "close",
        require_mouth_open: false,
        min_vol_level: 40,
        vol_lookback: 141,
      },
      { type: "htf_ema_regime", htf_tf: "4H", fast_period: 8, slow_period: 21 },
    ],
    slMode: "atr",
    slValue: "2.2",
    tpMode: "rr",
    tpTiers: [
      { target: 1.5, close_pct: 50 },
      { target: 3.0, close_pct: 50 },
    ],
    breakevenAfterTp1: true,
    trailAfterTp1: true,
    trailMult: "2.0",
    sizingMode: "risk_pct",
    riskPct: "0.02",
    maxLev: "5.0",
    cooldown: "2",
    exitRegimeFlip: true,
  },
  dip_4h_1d_hwr: {
    name: "顺日线回调快收 (高胜率)",
    desc: "顺1D EMA(8/21)大势 + 4H RSI(14)回调入场，2.5%快收止盈 / 10%宽止损（BTC/ETH/SOL 30d/90d/2026全正，胜率76%~100%）",
    engineType: "custom_tpsl",
    timeframe: "4H",
    conditions: [
      { type: "htf_ema_regime", htf_tf: "1D", fast_period: 8, slow_period: 21 },
      { type: "rsi", period: 14, oversold: 42, overbought: 58 },
    ],
    slMode: "price_pct",
    slValue: "10.0",
    tpMode: "price_pct",
    tpTiers: [
      { target: 2.5, close_pct: 100 },
    ],
    breakevenAfterTp1: false,
    trailAfterTp1: false,
    trailMult: "2.5",
    sizingMode: "margin_pct",
    marginFrac: "0.50",
    maxLev: "5.0",
    cooldown: "1",
    exitRegimeFlip: false,
  },
  grid_15m_wide: {
    name: "宽距防爆动态网格",
    desc: "15M宽间距(1%~3.2%) Maker网格，ER>0.30趋势自动暂停补网，2.5x上限低回撤",
    engineType: "custom_grid",
    timeframe: "15M",
    grid: {
      direction_mode: "ema_auto",
      step_mode: "atr",
      levels: 5,
      max_leverage: 2.5,
      atr_mult: 1.4,
      step_min_pct: 0.010,
      step_max_pct: 0.032,
      ema_period: 200,
      atr_period: 24,
      er_period: 24,
      er_pause_threshold: 0.30,
      stop_extra_levels: 2.0,
      cooldown_bars: 4,
    },
  },
  afdsa_p2_bal: {
    name: "鳄鱼碎形 P2 旗舰",
    desc: "4H 高过滤鳄鱼碎形突破 + 放量阈值40(均量50) + 2.5×ATR初始止损 + 3.5×ATR移动止盈 (BTC/ETH 旗舰 1.5% 风险)",
    timeframe: "4H",
    conditions: [
      {
        type: "fractal_alligator",
        strict_fractal: "high",
        fractal_trigger: "close",
        require_mouth_open: false,
        min_vol_level: 40,
        vol_lookback: 50,
      },
    ],
    trailMult: "3.5",
    riskPct: "0.015",
    maxLev: "1.0",
    exitRegimeFlip: false,
  },
  afdsa_p2_agg: {
    name: "鳄鱼碎形 P2 全币稳健",
    desc: "4H 高过滤鳄鱼碎形突破 + 放量阈值40(均量100) + 2.5×ATR初始止损 + 3.5×ATR移动止盈 (BTC/ETH/SOL全正 1.5% 风险)",
    timeframe: "4H",
    conditions: [
      {
        type: "fractal_alligator",
        strict_fractal: "high",
        fractal_trigger: "close",
        require_mouth_open: false,
        min_vol_level: 40,
        vol_lookback: 100,
      },
    ],
    trailMult: "3.5",
    riskPct: "0.015",
    maxLev: "1.0",
    exitRegimeFlip: false,
  },
  v2d: {
    name: "神经动量 V2d 进取",
    desc: "4H 神经动量(MTF 1D) + 1D 宏观均线过滤 + 顺势回调再入 + 4×ATR 吊灯移动止损 (2% 风险)",
    timeframe: "4H",
    conditions: [
      {
        type: "neural_momentum",
        short_len: 10,
        long_len: 25,
        signal_len: 9,
        w_cross: 12,
        w_trend: 10,
        w_accel: 4,
        deadband: 1.0,
        use_mtf: true,
        htf_tf: "1D",
        entry_mode: "pullback_resume",
      },
      { type: "htf_ema_regime", htf_tf: "1D", fast_period: 10, slow_period: 30 },
    ],
    trailMult: "4.0",
    riskPct: "0.02",
    maxLev: "1.0",
    exitRegimeFlip: true,
  },
  v2c: {
    name: "神经动量 V2c 稳健",
    desc: "4H 神经动量(MTF 1D) + 1D 宏观均线过滤 + 过0轴交叉 + 3.5×ATR 吊灯移动止损 (1.5% 风险)",
    timeframe: "4H",
    conditions: [
      {
        type: "neural_momentum",
        short_len: 10,
        long_len: 25,
        signal_len: 9,
        w_cross: 12,
        w_trend: 10,
        w_accel: 4,
        deadband: 1.0,
        use_mtf: true,
        htf_tf: "1D",
        entry_mode: "cross",
      },
      { type: "htf_ema_regime", htf_tf: "1D", fast_period: 10, slow_period: 30 },
    ],
    trailMult: "3.5",
    riskPct: "0.015",
    maxLev: "0.8",
    exitRegimeFlip: true,
  },
};

function switchWorkshopTab(tab) {
  const clean = tab === "editor" ? "editor" : "library";
  state.workshopTab = clean;
  document.querySelectorAll("[data-workshop-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.workshopTab === clean);
  });
  document.querySelectorAll("[data-strat-tab]").forEach((b) => {
    if (b.dataset.stratTab === "library" || b.dataset.stratTab === "editor") {
      b.classList.toggle("active", b.dataset.stratTab === clean);
    } else if (state.activeView === "strategy_hub") {
      b.classList.remove("active");
    }
  });
  const runPane = $("strat-pane-run");
  const wsPane = $("strat-pane-workshop");
  if (runPane && wsPane && state.activeView === "strategy_hub") {
    runPane.classList.remove("active");
    wsPane.classList.add("active");
  }
  ["library", "editor"].forEach((t) => {
    const pane = $(`workshop-pane-${t}`);
    if (pane) pane.classList.toggle("active", t === clean);
  });
  if (clean === "editor") {
    setTimeout(() => {
      if (state.sbPreviewData) renderPreviewBacktestChart();
      else if (state.charts && state.charts.sbPreview) state.charts.sbPreview.resize();
    }, 35);
  }
}

document.querySelectorAll("[data-workshop-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchWorkshopTab(btn.dataset.workshopTab));
});

if ($("btnWorkshopNew")) {
  $("btnWorkshopNew").addEventListener("click", () => {
    resetStrategyBuilder();
    switchWorkshopTab("editor");
  });
}
if ($("btnSbBackToLib")) {
  $("btnSbBackToLib").addEventListener("click", () => switchWorkshopTab("library"));
}
if ($("btnSbNew")) $("btnSbNew").addEventListener("click", resetStrategyBuilder);

function applyWorkshopPreset(presetKey) {
  const p = WORKSHOP_PRESET_DEFS[presetKey];
  if (!p) return;
  resetStrategyBuilder();
  const eng = p.engineType || "custom_tpsl";
  state.sbEngine = eng;
  if ($("sbName")) $("sbName").value = p.name;
  if ($("sbDesc")) $("sbDesc").value = p.desc;
  if ($("sbTimeframe")) $("sbTimeframe").value = p.timeframe;
  if (eng === "custom_grid") {
    const g = p.grid || {};
    if ($("sbGridDir")) $("sbGridDir").value = g.direction_mode || "ema_auto";
    if ($("sbGridStepMode")) $("sbGridStepMode").value = g.step_mode || "atr";
    if ($("sbGridLevels")) $("sbGridLevels").value = String(g.levels ?? 5);
    if ($("sbGridMaxLev")) $("sbGridMaxLev").value = String(g.max_leverage ?? 2.5);
    if ($("sbGridAtrMult")) $("sbGridAtrMult").value = String(g.atr_mult ?? 1.4);
    if ($("sbGridStepMin")) $("sbGridStepMin").value = String(g.step_min_pct ?? 0.010);
    if ($("sbGridStepMax")) $("sbGridStepMax").value = String(g.step_max_pct ?? 0.032);
    if ($("sbGridFixedStep")) $("sbGridFixedStep").value = String(g.fixed_step_pct ?? 0.015);
    if ($("sbGridEmaPeriod")) $("sbGridEmaPeriod").value = String(g.ema_period ?? 200);
    if ($("sbGridAtrPeriod")) $("sbGridAtrPeriod").value = String(g.atr_period ?? 24);
    if ($("sbGridErPeriod")) $("sbGridErPeriod").value = String(g.er_period ?? 24);
    if ($("sbGridErPause")) $("sbGridErPause").value = String(g.er_pause_threshold ?? 0.30);
    if ($("sbGridStopExtra")) $("sbGridStopExtra").value = String(g.stop_extra_levels ?? 2.0);
    if ($("sbGridCooldown")) $("sbGridCooldown").value = String(g.cooldown_bars ?? 4);
  } else {
    if ($("sbDirection")) $("sbDirection").value = p.direction || "both";
    if ($("sbAtrPeriod")) $("sbAtrPeriod").value = p.atrPeriod || "14";
    state.sbConditions = (p.conditions || []).map((c) => Object.assign({}, c));
    if ($("sbSlMode")) $("sbSlMode").value = p.slMode || "atr";
    if ($("sbSlValue")) $("sbSlValue").value = p.slValue || "2.5";
    if ($("sbTpMode")) $("sbTpMode").value = p.tpMode || "atr_trail";
    if (Array.isArray(p.tpTiers) && p.tpTiers.length) {
      state.sbTpTiers = p.tpTiers.map((t) => Object.assign({}, t));
    }
    if ($("sbTrailMult")) $("sbTrailMult").value = p.trailMult || "2.5";
    if ($("sbBreakevenTp1")) $("sbBreakevenTp1").checked = Boolean(p.breakevenAfterTp1);
    if ($("sbTrailAfterTp1")) $("sbTrailAfterTp1").checked = Boolean(p.trailAfterTp1);
    if ($("sbSizingMode")) $("sbSizingMode").value = p.sizingMode || "risk_pct";
    if ($("sbRiskPct")) $("sbRiskPct").value = p.riskPct || "0.015";
    if ($("sbMarginFrac")) $("sbMarginFrac").value = p.marginFrac || "0.30";
    if ($("sbMaxLev")) $("sbMaxLev").value = p.maxLev || "1.5";
    if ($("sbCooldown")) $("sbCooldown").value = p.cooldown ?? "0";
    if ($("sbMaxHold")) $("sbMaxHold").value = p.maxHold ?? "0";
    if ($("sbReverseSig")) $("sbReverseSig").checked = Boolean(p.reverseSig);
    if ($("sbExitRegimeFlip")) $("sbExitRegimeFlip").checked = Boolean(p.exitRegimeFlip);
    renderConditionRows();
    renderTpTierRows();
  }
  syncStrategyBuilderVisibility();
  if ($("sbPresetSelect")) $("sbPresetSelect").value = presetKey;
  setSbBanner("ok", `已载入「${p.name}」模板，可直接试跑回测或保存。`);
  if (typeof showToast === "function") showToast(`已载入「${p.name}」模板`, "info");
}

if ($("sbPresetSelect")) {
  $("sbPresetSelect").innerHTML = `<option value="">从模板载入…</option>` + WORKSHOP_PRESETS
    .map((p) => `<option value="${escHtml(p.id)}">${escHtml(p.label)}</option>`)
    .join("");
  $("sbPresetSelect").addEventListener("change", (ev) => {
    const val = ev.target.value;
    if (val) applyWorkshopPreset(val);
  });
}
if ($("btnRefreshCustomStrats")) {
  $("btnRefreshCustomStrats").addEventListener("click", () => {
    loadCustomStrategies().catch((err) => setSbBanner("err", err.message));
  });
}

if ($("customStratList")) {
  $("customStratList").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button");
    if (!btn) return;
    const sid = btn.dataset.sid;
    if (!sid) return;
    const rec = (state.customStrategies || []).find((x) => x.strategy_id === sid);
    try {
      if (btn.classList.contains("sb-item-edit")) {
        loadStrategyIntoBuilder(rec);
      } else if (btn.classList.contains("sb-item-clone")) {
        const res = await apiFetch(`/api/strategies/custom/${sid}/clone`, { method: "POST" });
        await loadCustomStrategies();
        if (res.strategy) loadStrategyIntoBuilder(res.strategy);
        setSbBanner("ok", `已复制生成新策略「${res.strategy?.name || ""}」`);
      } else if (btn.classList.contains("sb-item-use")) {
        await loadPods();
        switchView("pods");
        const panel = $("newPodPanel");
        if (panel) {
          const { remaining } = updateBudgetMeter();
          $("npName").value = "";
          $("npCapital").value = remaining > 0 ? Math.min(100, Math.floor(remaining)) : "";
          $("npCoins").value = "BTC";
          $("npLev").value = "3";
          $("npStrategy").innerHTML = (state.strategies || [])
            .map((s) => `<option value="${s.strategy_id}" ${s.strategy_id === sid ? "selected" : ""}>${s.name}</option>`)
            .join("");
          $("npStrategy").value = sid;
          $("npTf").value = (rec && rec.default_timeframe) || "1H";
          if (typeof syncAutoNewPodName === "function") syncAutoNewPodName(true);
          panel.style.display = "block";
          panel.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      } else if (btn.classList.contains("sb-item-del")) {
        const ok = await openConfirmModal({
          title: "删除自定义策略",
          message: `确认删除自定义策略「${(rec && rec.name) || sid}」？`,
          detail: "删除后不可恢复；如仍有独立仓绑定该策略，需先更换或删除对应仓位。",
          confirmText: "确认删除",
          tone: "danger",
        });
        if (!ok) return;
        await apiFetch(`/api/strategies/custom/${sid}`, { method: "DELETE" });
        if (state.sbEditingId === sid) resetStrategyBuilder();
        await Promise.all([loadCustomStrategies(), loadPods()]);
        setSbBanner("ok", "策略已删除");
      }
    } catch (err) {
      setSbBanner("err", err.message);
    }
  });
}

if ($("btnSbSave")) {
  $("btnSbSave").addEventListener("click", async () => {
    const btn = $("btnSbSave");
    let payload;
    try {
      payload = collectStrategyBuilderPayload();
    } catch (err) {
      setSbBanner("err", err.message);
      return;
    }
    if (!payload.name) {
      setSbBanner("err", "请先填写策略名称");
      $("sbName").focus();
      return;
    }
    btn.disabled = true;
    setSbBanner("", "");
    try {
      let res;
      if (state.sbEditingId) {
        res = await apiFetch(`/api/strategies/custom/${state.sbEditingId}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
      } else {
        res = await apiFetch("/api/strategies/custom", {
          method: "POST",
          body: JSON.stringify(payload),
        });
      }
      await Promise.all([loadCustomStrategies(), loadPods()]);
      if (res.strategy) {
        state.sbEditingId = res.strategy.strategy_id;
        if ($("sbHeaderTitle")) $("sbHeaderTitle").textContent = `编辑策略: ${res.strategy.name}`;
        syncStrategyBuilderVisibility();
      }
      setSbBanner("ok", `策略「${payload.name}」已保存！现在可在「独立仓管理」中选用它开仓。`);
      if (typeof showToast === "function") showToast(`策略「${payload.name}」已保存`, "ok");
    } catch (err) {
      setSbBanner("err", `保存失败: ${err.message}`);
      if (typeof showToast === "function") showToast(`保存失败: ${err.message}`, "err");
    } finally {
      btn.disabled = Boolean(state.sbEditingLocked);
    }
  });
}

let _sbCoinComboIdx = -1;

function _sbNormalizeCoin(raw) {
  if (typeof _normalizeCoinInput === "function") return _normalizeCoinInput(raw);
  return String(raw || "")
    .trim()
    .toUpperCase()
    .replace(/-USDT(-SWAP)?$/i, "")
    .trim();
}

function _getSbBacktestCoins() {
  const capsList = typeof _getCapInstruments === "function" ? _getCapInstruments() : null;
  if (Array.isArray(capsList) && capsList.length) return capsList;
  return [
    { coin: "BTC", ct_val: 0.01, max_lever: 100 },
    { coin: "ETH", ct_val: 0.1, max_lever: 100 },
    { coin: "SOL", ct_val: 1, max_lever: 50 },
    { coin: "XRP" },
    { coin: "DOGE" },
    { coin: "SUI" },
    { coin: "LINK" },
    { coin: "AAVE" },
    { coin: "LTC" },
    { coin: "BNB" },
  ];
}

function renderSbCoinComboMenu(query = "", showAll = false) {
  const menu = $("sbBtCoinDropdown");
  if (!menu) return;
  const q = _sbNormalizeCoin(query);
  const all = _getSbBacktestCoins();
  const currentVal = _sbNormalizeCoin($("sbBtCoin") ? $("sbBtCoin").value : "");
  _sbCoinComboIdx = -1;

  const renderItem = (item, customLabel = "") => {
    const c = item.coin;
    const isSel = c === currentVal;
    const ct = item.ct_val !== undefined ? `面值${item.ct_val}` : "";
    const ml = item.max_lever ? `最大${item.max_lever}x` : "";
    const meta = customLabel || [ct, ml].filter(Boolean).join("·");
    return `
      <button type="button" class="coin-combo-item ${isSel ? "is-selected" : ""}" role="option" aria-selected="${isSel ? "true" : "false"}" data-sb-coin="${escHtml(c)}">
        <span class="coin-combo-sym">${escHtml(c)}</span>
        <span class="coin-combo-meta">${escHtml(meta)}</span>
      </button>
    `;
  };

  let html = "";
  if (q && !showAll) {
    const exactMatch = all.some((x) => x.coin === q);
    if (!exactMatch && /^[A-Z0-9]{1,20}$/.test(q)) {
      html += renderItem({ coin: q }, "手动使用此币种");
    }
    const matches = all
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
      html = `<div class="coin-combo-empty">请输入有效币种代码（如 BTC / DOGE / XRP）</div>`;
    }
  } else if (all.length <= 15) {
    html += `<div class="coin-combo-group">可用 USDT 永续 (${all.length})</div>`;
    html += all.map((item) => renderItem(item)).join("");
  } else {
    const top15 = all.slice(0, 15);
    const rest = [...all.slice(15)].sort((a, b) => a.coin.localeCompare(b.coin));
    html += `<div class="coin-combo-group">热门高流动性 (Top 15)</div>`;
    html += top15.map((item) => renderItem(item)).join("");
    html += `<div class="coin-combo-group">全部可用 USDT 永续 (${rest.length})</div>`;
    html += rest.map((item) => renderItem(item)).join("");
  }
  menu.innerHTML = html;
}

function openSbCoinCombo(showAll = false) {
  const wrap = $("sbBtCoinCombo");
  const inp = $("sbBtCoin");
  if (!wrap || !inp || inp.disabled) return;
  renderSbCoinComboMenu(inp.value, showAll);
  wrap.classList.add("open");
  inp.setAttribute("aria-expanded", "true");
}

function closeSbCoinCombo() {
  const wrap = $("sbBtCoinCombo");
  const inp = $("sbBtCoin");
  _sbCoinComboIdx = -1;
  if (wrap) wrap.classList.remove("open");
  if (inp) inp.setAttribute("aria-expanded", "false");
}

function selectSbCoinComboValue(coin) {
  const inp = $("sbBtCoin");
  if (!inp) return;
  inp.value = _sbNormalizeCoin(coin) || "BTC";
  closeSbCoinCombo();
}

if ($("sbBtCoin")) {
  const sbInp = $("sbBtCoin");
  sbInp.addEventListener("focus", () => openSbCoinCombo(true));
  sbInp.addEventListener("input", () => {
    const raw = sbInp.value.toUpperCase();
    if (sbInp.value !== raw) sbInp.value = raw;
    openSbCoinCombo(false);
  });
  sbInp.addEventListener("change", () => {
    sbInp.value = _sbNormalizeCoin(sbInp.value);
  });
  sbInp.addEventListener("keydown", (ev) => {
    const wrap = $("sbBtCoinCombo");
    const menu = $("sbBtCoinDropdown");
    const isOpen = Boolean(wrap && wrap.classList.contains("open"));
    const items = menu ? [...menu.querySelectorAll("[data-sb-coin]")] : [];
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      if (!isOpen) {
        openSbCoinCombo(true);
        return;
      }
      if (items.length) {
        _sbCoinComboIdx = (_sbCoinComboIdx + 1) % items.length;
        items.forEach((el, idx) => el.classList.toggle("is-focused", idx === _sbCoinComboIdx));
        items[_sbCoinComboIdx].scrollIntoView({ block: "nearest" });
      }
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      if (isOpen && items.length) {
        _sbCoinComboIdx = (_sbCoinComboIdx - 1 + items.length) % items.length;
        items.forEach((el, idx) => el.classList.toggle("is-focused", idx === _sbCoinComboIdx));
        items[_sbCoinComboIdx].scrollIntoView({ block: "nearest" });
      }
    } else if (ev.key === "Enter") {
      if (isOpen && _sbCoinComboIdx >= 0 && items[_sbCoinComboIdx]) {
        ev.preventDefault();
        selectSbCoinComboValue(items[_sbCoinComboIdx].dataset.sbCoin);
      } else {
        closeSbCoinCombo();
      }
    } else if (ev.key === "Escape") {
      closeSbCoinCombo();
    }
  });
}
if ($("btnSbBtCoinToggle")) {
  $("btnSbBtCoinToggle").addEventListener("mousedown", (ev) => ev.preventDefault());
  $("btnSbBtCoinToggle").addEventListener("click", () => {
    const wrap = $("sbBtCoinCombo");
    if (wrap && wrap.classList.contains("open")) {
      closeSbCoinCombo();
    } else {
      if ($("sbBtCoin")) $("sbBtCoin").focus();
      openSbCoinCombo(true);
    }
  });
}
if ($("sbBtCoinDropdown")) {
  $("sbBtCoinDropdown").addEventListener("mousedown", (ev) => ev.preventDefault());
  $("sbBtCoinDropdown").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-sb-coin]");
    if (!btn) return;
    selectSbCoinComboValue(btn.dataset.sbCoin);
  });
}
document.addEventListener("click", (ev) => {
  const wrap = $("sbBtCoinCombo");
  if (wrap && wrap.classList.contains("open") && !wrap.contains(ev.target)) {
    closeSbCoinCombo();
  }
});

if ($("btnSbBacktest")) {
  $("btnSbBacktest").addEventListener("click", async () => {
    const btn = $("btnSbBacktest");
    let base;
    try {
      base = collectStrategyBuilderPayload();
    } catch (err) {
      setSbBanner("err", err.message);
      return;
    }
    const sbCoin = _sbNormalizeCoin($("sbBtCoin") ? $("sbBtCoin").value : "") || "BTC";
    if (!/^[A-Z0-9]{1,20}$/.test(sbCoin)) {
      setSbBanner("err", "请输入有效的试跑币种代码（如 BTC / ETH / SOL / DOGE）");
      return;
    }
    if ($("sbBtCoin")) $("sbBtCoin").value = sbCoin;
    closeSbCoinCombo();
    btn.disabled = true;
    const isShortTf = base.default_timeframe === "5M" || base.default_timeframe === "15M";
    btn.textContent = isShortTf ? "准备短周期数据 / 回测中..." : "检测数据 / 回测中...";
    setSbBanner(
      "ok",
      isShortTf
        ? "正在自动检测/下载短周期历史 K 线并运行回测预览（首次拉取 5M/15M 约需数秒）..."
        : "正在自动检测历史行情并运行策略回测预览..."
    );
    try {
      const res = await apiFetch("/api/strategies/custom/backtest", {
        method: "POST",
        body: JSON.stringify({
          name: base.name || "预览策略",
          engine_type: base.engine_type,
          timeframe: base.default_timeframe,
          definition: base.definition,
          coin: sbCoin,
          exchange: "okx",
          period: $("sbBtPeriod").value || "2026",
          initial_capital_usdt: Number($("sbBtCap").value || 100),
          leverage: Number($("sbBtLev").value || 3),
        }),
      });
      state.sbPreviewData = res;
      renderPreviewBacktestChart();
      const dlCnt = (res.downloaded_files && res.downloaded_files.length) || 0;
      const dlHint = dlCnt > 0 ? `（已自动下载 ${dlCnt} 份行情数据）` : "";
      setSbBanner("ok", `回测完成${dlHint} · ${res.summary || ""}`);
      if (typeof showToast === "function") showToast("策略回测预览完成", "ok");
    } catch (err) {
      setSbBanner("err", `试跑失败: ${err.message}`);
      if (typeof showToast === "function") showToast(`试跑失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "试跑历史回测";
    }
  });
}

resetStrategyBuilder();
