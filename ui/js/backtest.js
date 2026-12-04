// Portfolio Backtest View
document.querySelectorAll("[data-period]").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.btPeriod = btn.dataset.period;
    document.querySelectorAll("[data-period]").forEach((b) => b.classList.toggle("active", b === btn));
    renderPortfolioView();
  });
});

$("btnRunBacktest").addEventListener("click", async () => {
  const btn = $("btnRunBacktest");
  const banner = $("btRunBanner");
  const coins = Array.from(document.querySelectorAll(".bt-coin:checked")).map((el) => el.value);
  if (coins.length === 0) {
    if (banner) {
      banner.className = "status-banner show err";
      banner.textContent = "请至少选择一个币种。";
    }
    return;
  }
  btn.disabled = true;
  btn.textContent = "检测数据 / 回测中...";
  if (banner) {
    banner.className = "status-banner show ok";
    banner.textContent = "正在检测所需历史行情并运行回测（首次缺少数据时会自动下载，请稍候）...";
  }
  try {
    const res = await apiFetch("/api/backtest/run", {
      method: "POST",
      body: JSON.stringify({
        coins,
        exchange: $("btExchange").value,
        period: state.btPeriod,
        donchian: Number($("btDonchian").value),
        er: Number($("btEr").value),
        trail: Number($("btTrail").value),
        risk: Number($("btRisk").value) / 100.0,
        max_leverage: Number($("btLev").value),
      }),
    });
    state.customRun = res;
    renderPortfolioView();
    if (banner) {
      const dlCnt = (res.downloaded_files && res.downloaded_files.length) || 0;
      const dlHint = dlCnt > 0 ? `（已自动下载 ${dlCnt} 份缺失历史行情）` : "";
      banner.className = "status-banner show ok";
      banner.textContent = `自定义回测完成${dlHint}。`;
    }
  } catch (err) {
    if (banner) {
      banner.className = "status-banner show err";
      banner.textContent = `回测运行失败: ${err.message}`;
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自定义回测";
  }
});

function renderPortfolioView() {
  const d = state.backtestData;
  if (!d) return;

  const periodLabel = state.btPeriod === "2024" ? "2024" : "2026-YTD";
  const rows = (d.portfolio_comparison || []).filter((r) => r.period === periodLabel);
  const eqData = state.btPeriod === "2024" ? d.equity_2024 : d.equity_2026;

  // Determine KPI source: customRun (if matches period) or OKX 3-coin preset
  const useCustom = state.customRun && state.customRun.metrics.period === periodLabel;
  const presetOkx = rows.find((r) => r.strategy.includes("Portfolio BTC+ETH+SOL (OKX)")) || rows[0];
  const kpiSrc = useCustom ? state.customRun.metrics : presetOkx;

  if (kpiSrc) {
    const kpis = [
      { label: `${useCustom ? "自定义" : "预设 OKX 3币"}期末净值`, val: `${fmtNum(kpiSrc.end_usdt)} U`, cls: "" },
      { label: "净收益率", val: `${fmtNum(kpiSrc.total_ret_pct, 2, true)}%`, cls: clsSigned(kpiSrc.total_ret_pct) },
      { label: "最大回撤", val: `${fmtNum(kpiSrc.max_dd_pct)}%`, cls: "neg" },
      { label: "年化夏普", val: fmtNum(kpiSrc.sharpe), cls: "" },
      { label: "完整交易次数", val: `${kpiSrc.trades}`, cls: "" },
      { label: "手续费磨损", val: `${fmtNum(kpiSrc.fees_usdt)} U`, cls: "" },
      { label: "资金费率净收支", val: `${fmtNum(kpiSrc.funding_usdt, 2, true)} U`, cls: clsSigned(kpiSrc.funding_usdt) },
    ];
    $("btKpiStrip").innerHTML = kpis.map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-val ${k.cls}">${k.val}</div>
      </div>
    `).join("");
  }

  // Custom breakdown table
  if (useCustom && state.customRun.coin_breakdown) {
    $("customBreakdownPanel").style.display = "block";
    $("customBreakdownBody").innerHTML = Object.entries(state.customRun.coin_breakdown).map(([c, st]) => `
      <tr>
        <td><strong>${c}</strong></td>
        <td class="num">${st.trades}</td>
        <td class="num">${st.wins}</td>
        <td class="num">${fmtNum(st.fees)}</td>
        <td class="num ${clsSigned(st.funding)}">${fmtNum(st.funding, 2, true)}</td>
        <td class="num ${clsSigned(st.net_pnl)}">${fmtNum(st.net_pnl, 2, true)}</td>
      </tr>
    `).join("");
  } else {
    $("customBreakdownPanel").style.display = "none";
  }

  // Portfolio comparison table
  $("portfolioTableBody").innerHTML = rows.map((r) => `
    <tr>
      <td>${r.strategy}</td>
      <td class="num">${r.days}</td>
      <td class="num">${fmtNum(r.end_usdt)}</td>
      <td class="num ${clsSigned(r.net_pnl)}">${fmtNum(r.net_pnl, 2, true)}</td>
      <td class="num ${clsSigned(r.total_ret_pct)}">${fmtNum(r.total_ret_pct, 2, true)}%</td>
      <td class="num neg">${fmtNum(r.max_dd_pct)}%</td>
      <td class="num">${fmtNum(r.sharpe)}</td>
      <td class="num">${r.trades}${r.win_rate_pct !== null ? ` (${fmtNum(r.win_rate_pct, 1)}%)` : ""}</td>
      <td class="num">${fmtNum(r.fees_usdt)}</td>
      <td class="num ${clsSigned(r.funding_usdt)}">${fmtNum(r.funding_usdt, 2, true)}</td>
    </tr>
  `).join("");

  // Charts
  const hasPresetDates = Boolean(eqData && eqData.dates && eqData.dates.length > 0);
  const baseDates = hasPresetDates ? eqData.dates : (useCustom ? (state.customRun.dates || []) : []);
  if (baseDates.length > 0) {
    const seriesLabels = {
      equal_weight_hold: "等权现货持有 (1x)",
      portfolio_btc_eth_sol_okx: "3币组合 (OKX)",
      portfolio_btc_eth_sol_binance: "3币组合 (Binance)",
      btc_only_okx: "BTC 单币",
      eth_only_okx: "ETH 单币",
      sol_only_okx: "SOL 单币",
    };
    const palette = {
      equal_weight_hold: "#64748B",
      portfolio_btc_eth_sol_okx: "#3B82F6",
      portfolio_btc_eth_sol_binance: "#10B981",
      btc_only_okx: "#F59E0B",
      eth_only_okx: "#A855F7",
      sol_only_okx: "#EC4899",
    };

    const eqSeries = [];
    const ddSeries = [];
    if (hasPresetDates) {
      for (const [k, label] of Object.entries(seriesLabels)) {
        const vals = eqData.series[k];
        if (!vals) continue;
        const isMain = k.startsWith("portfolio_");
        eqSeries.push({
          name: label,
          type: "line",
          showSymbol: false,
          lineStyle: { width: isMain ? 2.4 : 1.5, type: k === "equal_weight_hold" ? "dashed" : "solid" },
          itemStyle: { color: palette[k] },
          data: vals,
        });
        if (isMain || k === "equal_weight_hold") {
          let peak = -Infinity;
          const dds = vals.map((v) => {
            if (v === null) return null;
            if (v > peak) peak = v;
            return Number((((v / peak) - 1) * 100).toFixed(2));
          });
          ddSeries.push({
            name: label,
            type: "line",
            showSymbol: false,
            lineStyle: { width: 1.6 },
            itemStyle: { color: palette[k] },
            data: dds,
          });
        }
      }
    }

    if (useCustom) {
      const customMap = {};
      state.customRun.dates.forEach((dt, i) => { customMap[dt] = state.customRun.equity[i]; });
      const customVals = baseDates.map((dt) => customMap[dt] ?? null);
      const customDdMap = {};
      state.customRun.dates.forEach((dt, i) => { customDdMap[dt] = state.customRun.drawdown[i]; });
      const customDds = baseDates.map((dt) => customDdMap[dt] ?? null);

      eqSeries.unshift({
        name: `★ ${state.customRun.metrics.strategy}`,
        type: "line",
        showSymbol: false,
        lineStyle: { width: 3 },
        itemStyle: { color: "#FBBF24" },
        data: customVals,
      });
      ddSeries.unshift({
        name: `★ ${state.customRun.metrics.strategy}`,
        type: "line",
        showSymbol: false,
        lineStyle: { width: 2.2 },
        itemStyle: { color: "#FBBF24" },
        data: customDds,
      });
    }

    const ct = getChartTheme();
    const mobile = isMobileViewport();
    const chEq = ensureChart("eq", "chartEquity");
    if (chEq) {
      chEq.setOption({
        backgroundColor: "transparent",
        tooltip: { trigger: "axis", confine: true, backgroundColor: ct.tooltipBg, borderColor: ct.tooltipBorder, textStyle: { color: ct.tooltipText, fontSize: 12 } },
        legend: { type: mobile ? "scroll" : "plain", top: 0, textStyle: { color: ct.axisLabel, fontSize: mobile ? 11 : 12 } },
        grid: { left: mobile ? 46 : 56, right: mobile ? 12 : 20, top: mobile ? 36 : 40, bottom: mobile ? 54 : 52 },
        xAxis: { type: "category", data: baseDates, axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12 }, axisLine: { lineStyle: { color: ct.axisLine } } },
        yAxis: { type: "value", scale: true, axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12 }, splitLine: { lineStyle: { color: ct.splitLine } } },
        dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 8 }],
        series: eqSeries,
      }, true);
    }

    const chDd = ensureChart("dd", "chartDrawdown");
    if (chDd) {
      chDd.setOption({
        backgroundColor: "transparent",
        tooltip: { trigger: "axis", confine: true, backgroundColor: ct.tooltipBg, borderColor: ct.tooltipBorder, textStyle: { color: ct.tooltipText, fontSize: 12 } },
        legend: { type: mobile ? "scroll" : "plain", top: 0, textStyle: { color: ct.axisLabel, fontSize: mobile ? 11 : 12 } },
        grid: { left: mobile ? 46 : 56, right: mobile ? 12 : 20, top: mobile ? 34 : 36, bottom: 28 },
        xAxis: { type: "category", data: baseDates, axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12 }, axisLine: { lineStyle: { color: ct.axisLine } } },
        yAxis: { type: "value", axisLabel: { color: ct.axisLabel, fontSize: mobile ? 10 : 12, formatter: "{value}%" }, splitLine: { lineStyle: { color: ct.splitLine } } },
        series: ddSeries,
      }, true);
    }
  }
}

// Sensitivity View
document.querySelectorAll("[data-trail]").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.sensTrail = Number(btn.dataset.trail);
    document.querySelectorAll("[data-trail]").forEach((b) => b.classList.toggle("active", b === btn));
    renderSensitivityView();
  });
});

function renderSensitivityView() {
  const grid = (state.backtestData && state.backtestData.sensitivity_grid) || [];
  if (grid.length === 0) return;

  const prof24 = grid.filter((r) => r.ret_2024_pct > 0).length;
  const prof26 = grid.filter((r) => r.ret_2026_pct > 0).length;
  const profBoth = grid.filter((r) => r.both_profitable).length;
  const sortedComp = grid.map((r) => r.compounded_usdt).sort((a, b) => a - b);
  const medianComp = sortedComp[Math.floor(sortedComp.length / 2)];
  const worstDd = Math.min(...grid.map((r) => r.worst_dd_pct));

  $("sensKpiStrip").innerHTML = [
    { label: "2024 盈利组合", val: `${prof24} / ${grid.length} (${((prof24 / grid.length) * 100).toFixed(0)}%)`, cls: "pos" },
    { label: "2026 盈利组合", val: `${prof26} / ${grid.length} (${((prof26 / grid.length) * 100).toFixed(0)}%)`, cls: "pos" },
    { label: "双期同时盈利", val: `${profBoth} / ${grid.length}`, cls: "pos" },
    { label: "两期复利净值中位数", val: `${fmtNum(medianComp)} U`, cls: "" },
    { label: "27 组最差回撤", val: `${fmtNum(worstDd)}%`, cls: "neg" },
  ].map((k) => `
    <div class="kpi-card">
      <div class="kpi-label">${k.label}</div>
      <div class="kpi-val ${k.cls}">${k.val}</div>
    </div>
  `).join("");

  $("sensTableBody").innerHTML = grid.map((r) => `
    <tr>
      <td class="num">${r.donchian}</td>
      <td class="num">${fmtNum(r.er_threshold)}</td>
      <td class="num">${fmtNum(r.trail_atr_mult, 1)}</td>
      <td class="num ${clsSigned(r.ret_2024_pct)}">${fmtNum(r.ret_2024_pct, 2, true)}%</td>
      <td class="num neg">${fmtNum(r.dd_2024_pct)}%</td>
      <td class="num">${fmtNum(r.sharpe_2024)}</td>
      <td class="num ${clsSigned(r.ret_2026_pct)}">${fmtNum(r.ret_2026_pct, 2, true)}%</td>
      <td class="num neg">${fmtNum(r.dd_2026_pct)}%</td>
      <td class="num">${fmtNum(r.sharpe_2026)}</td>
      <td class="num"><strong>${fmtNum(r.compounded_usdt)}</strong></td>
      <td class="num neg">${fmtNum(r.worst_dd_pct)}%</td>
      <td class="pos">${r.both_profitable ? "是" : "否"}</td>
    </tr>
  `).join("");

  const dcs = [15, 20, 25];
  const ers = [0.22, 0.28, 0.34];
  const slice = grid.filter((r) => Math.abs(r.trail_atr_mult - state.sensTrail) < 1e-6);
  const heatData = [];
  for (let xi = 0; xi < dcs.length; xi++) {
    for (let yi = 0; yi < ers.length; yi++) {
      const match = slice.find((r) => r.donchian === dcs[xi] && Math.abs(r.er_threshold - ers[yi]) < 1e-6);
      heatData.push([xi, yi, match ? match.compounded_usdt : 0, match]);
    }
  }

  const ct = getChartTheme();
  const mobile = isMobileViewport();
  const chHm = ensureChart("hm", "chartHeatmap");
  if (chHm) {
    chHm.setOption({
      backgroundColor: "transparent",
      tooltip: {
        confine: true,
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        textStyle: { color: ct.tooltipText, fontSize: 12 },
        formatter: (p) => {
          const r = p.data[3];
          if (!r) return "";
          return `Donchian=${r.donchian}, ER=${r.er_threshold}, Trail=${r.trail_atr_mult}<br/>` +
            `两期复利净值: <b>${r.compounded_usdt} USDT</b><br/>` +
            `2024: +${r.ret_2024_pct}% (回撤 ${r.dd_2024_pct}%)<br/>` +
            `2026: +${r.ret_2026_pct}% (回撤 ${r.dd_2026_pct}%)`;
        },
      },
      grid: { left: mobile ? 54 : 90, right: mobile ? 14 : 40, top: 20, bottom: mobile ? 66 : 70 },
      xAxis: { type: "category", data: dcs.map((x) => `DC ${x}`), axisLabel: { color: ct.tooltipText, fontSize: mobile ? 11 : 12 } },
      yAxis: { type: "category", data: ers.map((y) => `ER ${y}`), axisLabel: { color: ct.tooltipText, fontSize: mobile ? 11 : 12 } },
      visualMap: {
        dimension: 2,
        min: 1450,
        max: 2100,
        calculable: true,
        orient: "horizontal",
        left: "center",
        bottom: 8,
        itemWidth: mobile ? 14 : 20,
        itemHeight: mobile ? 110 : 140,
        inRange: { color: ["#1E3A5F", "#2563EB", "#10B981"] },
        textStyle: { color: ct.axisLabel, fontSize: mobile ? 11 : 12 },
      },
      series: [{
        type: "heatmap",
        data: heatData,
        label: {
          show: true,
          color: "#FFFFFF",
          fontWeight: "bold",
          fontSize: mobile ? 11 : 12,
          formatter: (p) => `${p.data[2].toFixed(0)} U`,
        },
        emphasis: { itemStyle: { shadowBlur: 10, shadowColor: "rgba(0,0,0,0.5)" } },
      }],
    }, true);
  }
}

// Strategy A vs B View
function renderCompareView() {
  const rows = (state.backtestData && state.backtestData.comparison_summary) || [];
  $("compareTableBody").innerHTML = rows.map((r) => `
    <tr>
      <td class="num">${r.period}</td>
      <td>${r.strategy}</td>
      <td class="num">${r.days}</td>
      <td class="num">${fmtNum(r.end_usdt)}</td>
      <td class="num ${clsSigned(r.net_pnl)}">${fmtNum(r.net_pnl, 2, true)}</td>
      <td class="num ${clsSigned(r.total_ret_pct)}">${fmtNum(r.total_ret_pct, 2, true)}%</td>
      <td class="num ${clsSigned(r.ann_ret_pct)}">${fmtNum(r.ann_ret_pct, 2, true)}%</td>
      <td class="num neg">${fmtNum(r.max_dd_pct)}%</td>
      <td class="num">${fmtNum(r.sharpe)}</td>
      <td class="num">${r.trades}</td>
      <td class="num">${fmtNum(r.fees_usdt)}</td>
      <td class="num ${clsSigned(r.funding_usdt)}">${fmtNum(r.funding_usdt, 2, true)}</td>
    </tr>
  `).join("");
}
