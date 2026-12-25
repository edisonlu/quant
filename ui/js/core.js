function _safeStorageGet(storage, key, fallback = "") {
  try { return storage.getItem(key) || fallback; } catch (_) { return fallback; }
}

const state = {
  activeView: "desk",
  deskTab: _safeStorageGet(sessionStorage, "quant_lab_desk_tab", "fills"),
  researchTab: "portfolio",
  themePref: _safeStorageGet(localStorage, "quant_lab_theme", "system"),
  btPeriod: "2024",
  podsPeriod: "2024",
  sensTrail: 2.5,
  backtestData: null,
  podsData: null,
  lastOverview: null,
  strategies: [],
  customStrategies: [],
  sbEditingId: null,
  sbEditingLocked: false,
  sbEngine: "custom_tpsl",
  sbConditions: [{ type: "ema_cross", fast_period: 12, slow_period: 26 }],
  sbTpTiers: [
    { target: 1.5, close_pct: 50 },
    { target: 3.0, close_pct: 50 },
  ],
  sbPreviewData: null,
  customRun: null,
  activeTimeframes: ["4H"],
  prevPrices: {},
  deskRefreshing: false,
  deskTickCount: 0,
  deskCurveMode: "pnl",
  deskSelectedPodId: "",
  expandedFormulaKeys: new Set(),
  expandedMergeKeys: new Set(),
  lastFillsSignature: "",
  latestOverviewFillTotal: null,
  lastSyncedFillsTotal: null,
  visibilityBound: false,
  fillsFilter: { coin: "", podId: "", category: "all", outcome: "", days: "", page: 1, pageSize: 20 },
  eventsFilter: { coin: "", podId: "", level: "all", page: 1, pageSize: 20 },
  podsFilter: { page: 1, pageSize: 6 },
  workshopTab: "library",
  lastEvents: [],
  fillsPodsMeta: [],
  drawerPodId: "",
  logTimer: null,
  countdownTimer: null,
  resizeBound: false,
  authEnabled: false,
  hasUsers: true,
  authMode: "login",
  currentUser: null,
  okxCaps: null,
  selectedCoinPod: {},
  workbenchStarted: false,
  charts: {},
  lastIsMobile: window.innerWidth <= 768,
};

function isMobileViewport() {
  return window.innerWidth <= 768;
}

const _sysDarkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function resolveEffectiveTheme(pref) {
  if (pref === "light" || pref === "dark") return pref;
  return (_sysDarkQuery && !_sysDarkQuery.matches) ? "light" : "dark";
}

function getChartTheme() {
  const isLight = document.documentElement.dataset.theme === "light";
  return isLight
    ? {
        tooltipBg: "#FFFFFF",
        tooltipBorder: "#CFD6E0",
        tooltipText: "#111827",
        axisLabel: "#667085",
        axisLine: "#CFD6E0",
        splitLine: "#E4E7EC",
        totalLine: "#111827",
      }
    : {
        tooltipBg: "#171A20",
        tooltipBorder: "#353C4A",
        tooltipText: "#ECEFF4",
        axisLabel: "#8A94A6",
        axisLine: "#262B35",
        splitLine: "#1E232D",
        totalLine: "#ECEFF4",
      };
}

const _THEME_ICONS = {
  system: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>',
  light: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>',
  dark: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
};
const _THEME_LABELS = { system: "跟随系统", light: "亮色", dark: "暗色" };

function applyTheme(pref, rerenderCharts = false) {
  const cleanPref = (pref === "light" || pref === "dark" || pref === "system") ? pref : "system";
  state.themePref = cleanPref;
  try { localStorage.setItem("quant_lab_theme", cleanPref); } catch (_) {}
  const eff = resolveEffectiveTheme(cleanPref);
  const root = document.documentElement;
  root.setAttribute("data-theme", eff);
  root.classList.toggle("theme-light", eff === "light");
  root.classList.toggle("theme-dark", eff !== "light");
  root.style.colorScheme = eff;
  if (document.body) document.body.setAttribute("data-theme", eff);
  const metaTheme = $("metaThemeColor");
  if (metaTheme) metaTheme.setAttribute("content", eff === "light" ? "#EDF0F5" : "#0C0F14");
  void root.offsetHeight;

  document.querySelectorAll("[data-theme-pref]").forEach((b) => {
    b.classList.toggle("active", b.dataset.themePref === cleanPref);
  });
  const toggleBtn = $("themeToggleBtn");
  if (toggleBtn) {
    toggleBtn.innerHTML = eff === "light" ? _THEME_ICONS.light : _THEME_ICONS.dark;
    toggleBtn.title = eff === "light" ? "当前亮色模式，点击切换暗色" : "当前暗色模式，点击切换亮色";
  }
  if (rerenderCharts) {
    [
      typeof renderDeskCurvePane === "function" ? () => { if (state.lastOverview) renderDeskCurvePane(state.lastOverview); } : null,
      typeof renderPortfolioView === "function" ? renderPortfolioView : null,
      typeof renderSensitivityView === "function" ? renderSensitivityView : null,
      typeof renderPodsBacktestChartAndTable === "function" ? renderPodsBacktestChartAndTable : null,
      typeof renderPreviewBacktestChart === "function" ? renderPreviewBacktestChart : null,
    ].forEach((fn) => {
      if (fn) {
        try { fn(); } catch (_) {}
      }
    });
  }
}

if ($("themeToggleBtn")) {
  $("themeToggleBtn").addEventListener("click", (ev) => {
    ev.preventDefault();
    const curEff = resolveEffectiveTheme(state.themePref);
    const next = curEff === "light" ? "dark" : "light";
    applyTheme(next, true);
    const btn = $("themeToggleBtn");
    btn.classList.remove("is-spinning");
    void btn.offsetWidth;
    btn.classList.add("is-spinning");
    if (ev.detail > 0) btn.blur();
  });
}

document.querySelectorAll("[data-theme-pref]").forEach((btn) => {
  btn.addEventListener("click", (ev) => {
    ev.preventDefault();
    const pref = btn.dataset.themePref || "system";
    applyTheme(pref, true);
  });
});
if (_sysDarkQuery) {
  const _onSysTheme = () => {
    if (state.themePref === "system") applyTheme("system", true);
  };
  if (_sysDarkQuery.addEventListener) _sysDarkQuery.addEventListener("change", _onSysTheme);
  else if (_sysDarkQuery.addListener) _sysDarkQuery.addListener(_onSysTheme);
}
applyTheme(state.themePref, false);

const VIEW_TITLES = {
  desk: "交易总台",
  strategy_hub: "策略中心",
  ai: "AI 交易中心",
  settings: "系统设置",
};

function $(id) { return document.getElementById(id); }

function fmtNum(v, digits = 2, signed = false) {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  const n = Number(v);
  const s = n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return signed && n > 0 ? `+${s}` : s;
}

function clsSigned(v) {
  if (v === null || v === undefined) return "";
  return Number(v) > 0 ? "pos" : (Number(v) < 0 ? "neg" : "");
}

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setAuthMode(mode) {
  const m = mode === "register" ? "register" : "login";
  state.authMode = m;
  document.querySelectorAll("#authModeSeg [data-auth-mode]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.authMode === m);
  });
  if ($("authLoginForm")) $("authLoginForm").style.display = m === "login" ? "flex" : "none";
  if ($("authRegisterForm")) $("authRegisterForm").style.display = m === "register" ? "flex" : "none";
  if ($("authError")) {
    $("authError").className = "status-banner err";
    $("authError").textContent = "";
  }
  if ($("regError")) {
    $("regError").className = "status-banner err";
    $("regError").textContent = "";
  }
  setTimeout(() => {
    if (m === "register" && $("regUser")) $("regUser").focus();
    else if ($("authUser")) $("authUser").focus();
  }, 40);
}

const _TOAST_ICONS = {
  ok: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3.5 8.5 6.5 11.5 12.5 5"/></svg>',
  err: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="4.5" y1="4.5" x2="11.5" y2="11.5"/><line x1="11.5" y1="4.5" x2="4.5" y2="11.5"/></svg>',
  warn: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="8" y1="4.5" x2="8" y2="8.5"/><circle cx="8" cy="11.2" r="0.6" fill="currentColor"/></svg>',
  info: '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="5.2" r="0.6" fill="currentColor"/><line x1="8" y1="8" x2="8" y2="11.5"/></svg>',
};

function showToast(message, type = "info", duration = 2600) {
  const stack = $("toastStack");
  const msg = String(message || "").trim();
  if (!stack || !msg) return;
  const cleanType = ["ok", "err", "warn", "info"].includes(type) ? type : "info";
  Array.from(stack.children).forEach((el) => {
    if (el.dataset && el.dataset.toastMsg === msg && el.parentNode) {
      el.parentNode.removeChild(el);
    }
  });
  const item = document.createElement("div");
  item.className = `toast-item ${cleanType}`;
  item.dataset.toastMsg = msg;
  const icon = document.createElement("span");
  icon.className = "toast-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.innerHTML = _TOAST_ICONS[cleanType];
  const text = document.createElement("span");
  text.className = "toast-msg";
  text.textContent = msg;
  item.appendChild(icon);
  item.appendChild(text);
  stack.appendChild(item);
  while (stack.children.length > 2) {
    stack.removeChild(stack.firstChild);
  }
  setTimeout(() => {
    item.classList.add("leaving");
    setTimeout(() => {
      if (item.parentNode) item.parentNode.removeChild(item);
    }, 180);
  }, Math.max(1200, duration));
}

function updateCurrentUserUI(user) {
  state.currentUser = user || null;
  if ($("activePaper")) {
    $("activePaper").hidden = user?.role !== "admin" || !user?.is_legacy_owner;
    $("traderDiagnostics").hidden=$("activePaper").hidden;
    $("aiDecisionQuality").replaceChildren();
    $("riskCompare").textContent="正在加载对照数据…";
    for (const id of ["aiKindStats","aiPathStats","aiActivity","aiToday","aiKpis","aiPositions","aiMonitor","aiPending","aiCoinBody","aiTradeTable","aiExecStats","activeCards","activeLog","activeStatus","poolMetrics","funnelBody","reviewStats","reviewRows","priorRows"]) $(id)?.replaceChildren();
    if ($("reviewScope")) $("reviewScope").onclick=null;
    if ($("priorReview")) $("priorReview").hidden=true;
    $("activeSwitch").disabled = true;
  }
  if ($("marketReview")) {
    $("marketReview").hidden = user?.role !== "admin";
    $("marketReview").dataset.owner = user?.id || "";
    $("marketResult").replaceChildren();
    $("marketStatus").textContent = "";
  }
  const box = $("sidebarUserBox");
  const lbl = $("sidebarUserLabel");
  const av = $("sidebarUserAvatar");
  const badge = $("sidebarRoleBadge");
  const secMeta = $("accountSecurityMeta");
  const admPanel = $("adminUsersPanel");
  if ($("reviewSettings")) {
    $("reviewSettings").style.display = user?.role === "admin" ? "block" : "none";
    if (user?.role !== "admin") $("reviewKey").value = "";
  }
  if (user) {
    if (box) box.style.display = "flex";
    const disp = user.display_name && user.display_name !== user.username
      ? `${user.display_name} (${user.username})`
      : user.username;
    if (lbl) lbl.textContent = disp;
    if (av) av.textContent = String((user.display_name || user.username || "Q").trim()[0] || "Q").toUpperCase();
    const isAdmin = user.role === "admin";
    if (badge) {
      badge.className = `user-pill ${isAdmin ? "admin" : ""}`;
      badge.textContent = isAdmin ? "管理员" : "用户";
    }
    if (secMeta) {
      secMeta.textContent = `当前账号: ${user.username}${user.is_legacy_owner ? " · 初始管理员" : ""}`;
    }
    if (admPanel) admPanel.style.display = isAdmin ? "block" : "none";
  } else {
    if (box) box.style.display = "none";
    if (secMeta) secMeta.textContent = "-";
    if (admPanel) admPanel.style.display = "none";
  }
}

function resetUserSessionState() {
  window.resetAiReplay?.();
  if (state.logTimer) {
    clearInterval(state.logTimer);
    state.logTimer = null;
  }
  closePodFillsDrawer();
  state.podsData = null;
  state.lastOverview = null;
  resetPositionCheck();
  if (window.QLMotion) QLMotion.resetSeen();
  state.customRun = null;
  state.strategies = [];
  state.customStrategies = [];
  state.sbPreviewData = null;
  if ($("customStratList")) $("customStratList").innerHTML = "";
  if ($("sbBtResultBox")) $("sbBtResultBox").style.display = "none";
  if (typeof resetStrategyBuilder === "function") resetStrategyBuilder();
  state.prevPrices = {};
  state.deskSelectedPodId = "";
  if (state.expandedFormulaKeys) state.expandedFormulaKeys.clear();
  if (state.expandedMergeKeys) state.expandedMergeKeys.clear();
  state.lastFillsSignature = "";
  state.latestOverviewFillTotal = null;
  state.lastSyncedFillsTotal = null;
  if ($("deskScopeSelect")) $("deskScopeSelect").value = "";
  state.fillsFilter = { podId: "", category: "all", outcome: "", page: 1, pageSize: 20 };
  document.querySelectorAll("#fillsOutcomeTabs .filter-pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.fillOutcome === "");
  });
  state.eventsFilter = { podId: "", level: "all", page: 1, pageSize: 20 };
  state.podsFilter = { page: 1, pageSize: 6 };
  state.workshopTab = "library";
  state.lastEvents = [];
  state.fillsPodsMeta = [];
  state.selectedCoinPod = {};
  state.drawerPodId = "";
  updateCurrentUserUI(null);
  ["inApiKey", "inApiSecret", "inPassphrase", "inProxy", "cpCurrentPass", "cpNewPass", "cpConfirmPass"].forEach((id) => {
    if ($(id)) $(id).value = "";
  });
  ["credBanner", "cpBanner", "admUserBanner", "podsBanner"].forEach((id) => {
    if ($(id)) {
      $(id).className = "status-banner";
      $(id).textContent = "";
    }
  });
  if ($("adminUsersBody")) $("adminUsersBody").innerHTML = "";
  if ($("logTerminal")) $("logTerminal").textContent = "等待操作...";
}

function showAuthGate(errMsg = "", mode = "login", infoMsg = "") {
  resetUserSessionState();
  setAuthMode(mode);
  const infoEl = $("authInfoBanner");
  if (infoEl) {
    if (infoMsg) {
      infoEl.className = "status-banner show ok";
      infoEl.textContent = infoMsg;
    } else {
      infoEl.className = "status-banner";
      infoEl.textContent = "";
    }
  }
  const errEl = $("authError");
  if (errEl) {
    if (errMsg) {
      errEl.className = "status-banner show err";
      errEl.textContent = errMsg;
    } else {
      errEl.className = "status-banner err";
      errEl.textContent = "";
    }
  }
  const overlay = $("authOverlay");
  if (overlay) {
    overlay.classList.add("show");
  }
}

function hideAuthGate() {
  const overlay = $("authOverlay");
  if (overlay) overlay.classList.remove("show");
  ["authError", "regError", "authInfoBanner"].forEach((id) => {
    const el = $(id);
    if (el) {
      el.className = id === "authInfoBanner" ? "status-banner" : "status-banner err";
      el.textContent = "";
    }
  });
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = {};
  try {
    data = await resp.json();
  } catch (_) {}
  if (resp.status === 401 && !url.startsWith("/api/auth/")) {
    showAuthGate("登录会话已过期，请重新登录");
    throw new Error(data.detail || "未登录或会话已过期");
  }
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

// Navigation, Hash Routing, Unified Scroll Lock & Mobile Drawer
let _scrollLockCount = 0;

function lockPageScroll() {
  if (_scrollLockCount === 0) {
    const sbw = Math.max(0, window.innerWidth - document.documentElement.clientWidth);
    document.documentElement.style.setProperty("--scrollbar-comp", `${sbw}px`);
    document.documentElement.classList.add("page-scroll-locked");
  }
  _scrollLockCount += 1;
}

function unlockPageScroll() {
  if (_scrollLockCount <= 0) {
    _scrollLockCount = 0;
    return;
  }
  _scrollLockCount -= 1;
  if (_scrollLockCount === 0) {
    document.documentElement.classList.remove("page-scroll-locked");
    document.documentElement.style.removeProperty("--scrollbar-comp");
  }
}

const _MORE_DRAWER_VIEWS = new Set([]);
const _VALID_VIEWS = new Set(["desk", "strategy_hub", "ai", "settings"]);
const _VALID_RESEARCH_TABS = new Set(["diagnostics", "experiments", "archive"]);
const _VALID_ARCHIVE_TABS = new Set(["portfolio", "sensitivity", "compare", "pods_bt", "audit"]);
const _VALID_STRAT_TABS = new Set(["run", "library", "diagnostics", "editor", "archive"]);
const _VALID_AI_TABS = new Set(["trader", "researcher"]);
const _VALID_DESK_TABS = new Set(["fills", "curve", "flow", "events", "tickers"]);

function syncDeskCurveSlot() {
  const widget = $("deskCurveWidget");
  const deskSlot = $("deskDesktopCurveSlot");
  const mobSlot = $("deskMobileCurveSlot");
  if (!widget || !deskSlot || !mobSlot) return;
  const target = isMobileViewport() ? mobSlot : deskSlot;
  if (widget.parentElement !== target) {
    target.appendChild(widget);
  }
  if (!isMobileViewport() && state.deskTab === "curve") {
    switchDeskTab("fills");
    return;
  }
  if (typeof renderDeskCurvePane === "function" && state.lastOverview) {
    setTimeout(() => {
      renderDeskCurvePane(state.lastOverview);
      if (state.charts && state.charts.deskHero) state.charts.deskHero.resize();
    }, 30);
  }
}

function openDrawer() {
  if (!document.body.classList.contains("drawer-open")) {
    document.body.classList.add("drawer-open");
    lockPageScroll();
  }
}

function closeDrawer() {
  if (document.body.classList.contains("drawer-open")) {
    document.body.classList.remove("drawer-open");
    unlockPageScroll();
  }
}

function parseRouteFromHash() {
  let raw = (window.location.hash || "").replace(/^#\/?/, "").trim().toLowerCase();
  if (!raw) {
    try {
      raw = (sessionStorage.getItem("quant_lab_last_view") || "desk").replace(/^\/?/, "").toLowerCase();
    } catch (_) {
      raw = "desk";
    }
  }
  const parts = raw.split("/").filter(Boolean);
  const seg = parts[0] || "desk";
  const sub = parts[1] || "";
  if (seg === "desk" || seg === "demo") return { view: "desk", researchTab: null };
  if (seg === "pods") return { view: "strategy_hub", stratTab: "run" };
  if (seg === "strategies") return { view: "strategy_hub", stratTab: "library" };
  if (seg === "strategy_hub") {
    return { view: "strategy_hub", stratTab: _VALID_STRAT_TABS.has(sub) ? sub : "run" };
  }
  if (seg === "portfolio" || seg === "sensitivity" || seg === "compare" || seg === "pods_bt") {
    return { view: "strategy_hub", stratTab: "archive", archiveTab: seg };
  }
  if (seg === "research") {
    if (_VALID_ARCHIVE_TABS.has(sub)) return { view: "strategy_hub", stratTab: "archive", archiveTab: sub };
    if (sub === "archive") return { view: "strategy_hub", stratTab: "archive" };
    return { view: "strategy_hub", stratTab: "diagnostics" };
  }
  if (seg === "ai" && sub === "audit") return {view:"strategy_hub", stratTab:"archive", archiveTab:"audit"};
  if (seg === "ai") return { view: "ai", aiTab: _VALID_AI_TABS.has(sub) ? sub : "trader" };
  if (_VALID_VIEWS.has(seg)) return { view: seg, researchTab: null };
  return { view: "desk", researchTab: null };
}

function syncRouteUrl(view, subTab) {
  let routePath = `/${view}`;
  if (view === "strategy_hub") routePath = `/strategy_hub/${subTab || state.stratTab || "run"}`;
  if (view === "ai") routePath = `/ai/${subTab || state.aiTab || "trader"}`;
  if (view==="strategy_hub" && state.stratTab==="archive" && state.archiveTab) routePath="/research/"+state.archiveTab;
  try { sessionStorage.setItem("quant_lab_last_view", routePath); } catch (_) {}
  const targetHash = `#${routePath}`;
  if (window.location.hash !== targetHash) {
    try { history.replaceState(null, "", targetHash); } catch (_) { window.location.hash = targetHash; }
  }
}

function switchDeskTab(tab) {
  const clean = _VALID_DESK_TABS.has(tab) ? tab : "fills";
  state.deskTab = clean;
  try { sessionStorage.setItem("quant_lab_desk_tab", clean); } catch (_) {}
  document.querySelectorAll("[data-desk-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.deskTab === clean);
  });
  _VALID_DESK_TABS.forEach((t) => {
    const pane = $(`desk-pane-${t}`);
    if (pane) pane.classList.toggle("active", t === clean);
  });
  if (window.QLMotion) QLMotion.enterTabPane($(`desk-pane-${clean}`));
  if (clean === "curve") {
    syncDeskCurveSlot();
    setTimeout(() => {
      if (typeof renderDeskCurvePane === "function" && state.lastOverview) {
        renderDeskCurvePane(state.lastOverview);
      }
      if (state.charts && state.charts.deskHero) state.charts.deskHero.resize();
    }, 30);
  }
}

function switchStrategyTab(tab, opts = {}) {
  const clean = _VALID_STRAT_TABS.has(tab) ? tab : "run";
  state.stratTab = clean;
  document.querySelectorAll("[data-strat-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.stratTab === clean);
  });
  const runPane = $("strat-pane-run");
  const wsPane = $("strat-pane-workshop");
  const diagPane = $("strat-pane-diagnostics");
  const archPane = $("strat-pane-archive");
  if (runPane) runPane.classList.toggle("active", clean === "run");
  if (wsPane) wsPane.classList.toggle("active", clean === "library" || clean === "editor");
  if (diagPane) diagPane.classList.toggle("active", clean === "diagnostics");
  if (archPane) archPane.classList.toggle("active", clean === "archive");

  if (clean === "run" && state.podsData && typeof renderPodsView === "function") {
    renderPodsView();
  }
  if (clean === "library" || clean === "editor") {
    if (typeof switchWorkshopTab === "function") switchWorkshopTab(clean);
    if (clean === "library" && state.workbenchStarted) {
      if (typeof loadCustomStrategies === "function") loadCustomStrategies().catch(() => {});
      if (typeof refreshStrategyLifecycle === "function") refreshStrategyLifecycle().catch(() => {});
    }
    if (clean === "editor" && typeof renderPreviewBacktestChart === "function") {
      setTimeout(() => renderPreviewBacktestChart(), 50);
    }
  }
  if (clean === "diagnostics") {
    if (state.workbenchStarted && typeof refreshPlatformDiagnostics === "function") {
      refreshPlatformDiagnostics().catch(() => {});
    }
    if ($("refreshD5")) $("refreshD5").click();
  }
  if (clean === "archive") {
    switchArchiveTab(opts.archiveTab || state.archiveTab || "portfolio",true);
  }
  if (state.activeView === "strategy_hub" && !opts.fromHash) {
    syncRouteUrl("strategy_hub", clean);
  }
}

function switchArchiveTab(tab, nested=false) {
  const clean = _VALID_ARCHIVE_TABS.has(tab) ? tab : "portfolio";
  state.archiveTab = clean;
  if (!nested && state.activeView==="strategy_hub") syncRouteUrl("strategy_hub","archive");
  if (clean==="audit" && state.workbenchStarted) window.refreshAiAudit?.().catch(()=>{});
  document.querySelectorAll("[data-archive-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.archiveTab === clean);
  });
  _VALID_ARCHIVE_TABS.forEach((t) => {
    const pane = $(`research-pane-${t}`);
    if (pane) pane.classList.toggle("active", t === clean);
  });
  if (window.QLMotion) QLMotion.enterTabPane($(`research-pane-${clean}`));
  if (clean === "pods_bt" && typeof renderPodsBacktestChartAndTable === "function") {
    setTimeout(() => renderPodsBacktestChartAndTable(), 30);
  }
  setTimeout(() => {
    Object.values(state.charts).forEach((ch) => ch && ch.resize());
  }, 40);
}

function switchResearchTab(tab, opts = {}) {
  if (_VALID_ARCHIVE_TABS.has(tab) || tab === "archive") {
    switchStrategyTab("archive", { archiveTab: _VALID_ARCHIVE_TABS.has(tab) ? tab : opts.archiveTab, fromHash: opts.fromHash });
    return;
  }
  switchStrategyTab("diagnostics", { fromHash: opts.fromHash });
}

function switchAiTab(tab, opts = {}) {
  const isOwner = Boolean(state.currentUser && state.currentUser.role === "admin" && state.currentUser.is_legacy_owner);
  const clean = !isOwner ? "researcher" : _VALID_AI_TABS.has(tab) ? tab : "trader";
  state.aiTab = clean;
  document.querySelectorAll("[data-ai-tab]").forEach((b) => {
    if(b.dataset.aiTab==="trader") b.style.display=isOwner?"":"none";
    b.classList.toggle("active", b.dataset.aiTab === clean);
  });
  _VALID_AI_TABS.forEach((t) => {
    const pane = $(`ai-pane-${t}`);
    if (pane) pane.classList.toggle("active", t === clean);
  });
  if (window.QLMotion) QLMotion.enterTabPane($(`ai-pane-${clean}`));
  if ($("activeRefresh") && isOwner) {
    $("activeRefresh").click();
  }
  if (state.activeView === "ai" && !opts.fromHash) {
    syncRouteUrl("ai", clean);
  }
}

function switchView(view, opts = {}) {
  if (!view) return;
  let targetView = view;
  let resTab = opts.researchTab || null;
  let stratTab = opts.stratTab || null;
  let aiTab = opts.aiTab || null;
  if (_VALID_ARCHIVE_TABS.has(view)) {
    targetView = "strategy_hub";
    stratTab = "archive";
    opts.archiveTab = view;
  } else if (view === "research" || _VALID_RESEARCH_TABS.has(view)) {
    targetView = "strategy_hub";
    if (opts.researchTab && (_VALID_ARCHIVE_TABS.has(opts.researchTab) || opts.researchTab === "archive")) {
      stratTab = "archive";
      if (_VALID_ARCHIVE_TABS.has(opts.researchTab)) opts.archiveTab = opts.researchTab;
    } else {
      stratTab = "diagnostics";
    }
  } else if (view === "pods") {
    targetView = "strategy_hub";
    stratTab = "run";
  } else if (view === "strategies") {
    targetView = "strategy_hub";
    stratTab = "library";
  }
  if (targetView === "demo") targetView = "desk";
  if (!_VALID_VIEWS.has(targetView)) targetView = "desk";

  state.activeView = targetView;
  if (targetView === "desk") {
    refreshPositionCheck();
    syncDeskCurveSlot();
  }
  document.documentElement.classList.add("app-hydrated");
  document.documentElement.dataset.bootView = targetView;

  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === targetView));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${targetView}`));
  if (window.QLMotion) QLMotion.enterView($(`view-${targetView}`));
  document.querySelectorAll(".mobile-tab-btn").forEach((b) => {
    if (b.dataset.view) {
      b.classList.toggle("active", b.dataset.view === targetView);
    }
  });
  if ($("topbarTitle")) $("topbarTitle").textContent = VIEW_TITLES[targetView] || targetView;
  closeDrawer();
  if (window.innerWidth <= 1024) {
    window.scrollTo({ top: 0, behavior: "auto" });
  }
  if (targetView === "strategy_hub") {
    switchStrategyTab(stratTab || state.stratTab || "run", { archiveTab: opts.archiveTab, fromHash: true });
  }
  if (targetView === "ai") {
    switchAiTab(aiTab || "trader", { fromHash: true });
  }
  if (!opts.fromHash) {
    const sub = targetView === "strategy_hub" ? state.stratTab : (targetView === "ai" ? state.aiTab : null);
    syncRouteUrl(targetView, sub);
  }
  if (targetView === "settings" && state.currentUser?.role === "admin") {
    loadAdminUsers().catch(() => {});
    loadReviewProvider();
  }
  setTimeout(() => {
    Object.values(state.charts).forEach((ch) => ch && ch.resize());
  }, 40);
}

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});
document.querySelectorAll(".mobile-tab-btn[data-view]").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});
document.querySelectorAll("[data-desk-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchDeskTab(btn.dataset.deskTab));
});
document.querySelectorAll("[data-strat-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchStrategyTab(btn.dataset.stratTab));
});
document.querySelectorAll("[data-research-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchResearchTab(btn.dataset.researchTab));
});
document.querySelectorAll("[data-archive-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchArchiveTab(btn.dataset.archiveTab));
});
document.querySelectorAll("[data-ai-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchAiTab(btn.dataset.aiTab));
});
window.addEventListener("hashchange", () => {
  const r = parseRouteFromHash();
  switchView(r.view, { researchTab: r.researchTab, archiveTab: r.archiveTab, stratTab: r.stratTab, aiTab: r.aiTab, fromHash: true });
});
if ($("btnSidebarCollapse")) {
  $("btnSidebarCollapse").addEventListener("click", () => {
    const collapsed = document.documentElement.dataset.sidebar === "collapsed";
    if (collapsed) {
      delete document.documentElement.dataset.sidebar;
      try { localStorage.setItem("quant_lab_sidebar_collapsed", "0"); } catch (_) {}
    } else {
      document.documentElement.dataset.sidebar = "collapsed";
      try { localStorage.setItem("quant_lab_sidebar_collapsed", "1"); } catch (_) {}
    }
    setTimeout(() => {
      Object.values(state.charts).forEach((ch) => ch && ch.resize());
    }, 220);
  });
}
if ($("btnMobileMore")) {
  $("btnMobileMore").addEventListener("click", () => {
    if (document.body.classList.contains("drawer-open")) closeDrawer();
    else openDrawer();
  });
}
if ($("btnMenuToggle")) {
  $("btnMenuToggle").addEventListener("click", () => {
    if (document.body.classList.contains("drawer-open")) closeDrawer();
    else openDrawer();
  });
}
if ($("btnMenuClose")) {
  $("btnMenuClose").addEventListener("click", closeDrawer);
}
if ($("sidebarBackdrop")) {
  $("sidebarBackdrop").addEventListener("click", closeDrawer);
}
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && document.body.classList.contains("drawer-open")) {
    closeDrawer();
  }
});
if ($("sidebarHostLabel")) {
  $("sidebarHostLabel").textContent = window.location.host || "127.0.0.1:8001";
}

function ensureChart(key, elId) {
  if (!window.echarts) return null;
  if (!state.charts[key]) {
    state.charts[key] = echarts.init(document.getElementById(elId));
  }
  return state.charts[key];
}

let _activeModalFinish = null;

function openAppModal(opts = {}) {
  if (typeof _activeModalFinish === "function") {
    _activeModalFinish({ confirmed: false, value: null }, true);
  }
  const backdrop = $("qlModalBackdrop");
  const titleEl = $("qlModalTitle");
  const badgeEl = $("qlModalBadge");
  const modalEl = $("qlModal");
  if (modalEl) modalEl.className = opts.modalClass ? `ql-modal ${opts.modalClass}` : "ql-modal";
  const subEl = $("qlModalSub");
  const bodyEl = $("qlModalBody");
  const errEl = $("qlModalError");
  const closeBtn = $("qlModalClose");
  const cancelBtn = $("qlModalCancel");
  const confirmBtn = $("qlModalConfirm");
  if (!backdrop || !titleEl || !bodyEl || !cancelBtn || !confirmBtn) {
    return Promise.resolve({ confirmed: false, value: null });
  }

  const confirmLabel = opts.confirmText || "确认";
  const cancelLabel = opts.cancelText || "取消";
  const toneCls = opts.tone === "danger"
    ? "tone-danger"
    : (opts.tone === "warn" ? "tone-warn" : "tone-primary");

  titleEl.textContent = opts.title || "确认操作";
  if (opts.badge) {
    const bTone = opts.badgeTone || "accent";
    badgeEl.textContent = opts.badge;
    badgeEl.className = `ql-modal-badge tone-${bTone}`;
    badgeEl.style.display = "inline-flex";
  } else {
    badgeEl.textContent = "";
    badgeEl.style.display = "none";
  }
  if (opts.subtitle) {
    subEl.textContent = opts.subtitle;
    subEl.style.display = "block";
  } else {
    subEl.textContent = "";
    subEl.style.display = "none";
  }

  if (opts.prompt) {
    const p = opts.prompt;
    const isPwd = p.inputType === "password";
    bodyEl.innerHTML = `
      <div class="ql-prompt-field">
        ${p.label ? `<label for="qlPromptInput">${escHtml(p.label)}</label>` : ""}
        <div class="ql-prompt-input-row">
          <input id="qlPromptInput" type="${isPwd ? "password" : (p.inputType || "text")}" placeholder="${escHtml(p.placeholder || "")}" value="${escHtml(p.defaultValue || "")}" autocomplete="new-password" />
          ${isPwd ? `<button class="btn btn-sm" id="qlPromptTogglePwd" type="button">显示</button>` : ""}
        </div>
      </div>
    `;
  } else {
    bodyEl.innerHTML = opts.bodyHtml || "";
  }

  errEl.textContent = "";
  errEl.style.display = "none";
  cancelBtn.textContent = cancelLabel;
  cancelBtn.style.display = opts.showCancel === false ? "none" : "";
  confirmBtn.textContent = confirmLabel;
  confirmBtn.className = `btn ql-modal-confirm ${toneCls}`;
  closeBtn.disabled = false;
  cancelBtn.disabled = false;
  confirmBtn.disabled = false;

  const inputEl = $("qlPromptInput");
  const togglePwdBtn = $("qlPromptTogglePwd");
  if (togglePwdBtn && inputEl) {
    togglePwdBtn.addEventListener("click", () => {
      const hidden = inputEl.type === "password";
      inputEl.type = hidden ? "text" : "password";
      togglePwdBtn.textContent = hidden ? "隐藏" : "显示";
      inputEl.focus();
    });
  }

  let busy = false;
  let closed = false;

  return new Promise((resolve) => {
    const setModalError = (msg) => {
      if (msg) {
        errEl.textContent = msg;
        errEl.style.display = "block";
      } else {
        errEl.textContent = "";
        errEl.style.display = "none";
      }
    };

    const setBusy = (nextBusy) => {
      busy = nextBusy;
      closeBtn.disabled = nextBusy;
      cancelBtn.disabled = nextBusy;
      confirmBtn.disabled = nextBusy;
      if (inputEl) inputEl.disabled = nextBusy;
      if (togglePwdBtn) togglePwdBtn.disabled = nextBusy;
      if (nextBusy) {
        confirmBtn.innerHTML = `<span class="ql-spinner"></span><span>${escHtml(opts.loadingText || "处理中...")}</span>`;
      } else {
        confirmBtn.textContent = confirmLabel;
      }
    };

    const cleanup = () => {
      closeBtn.removeEventListener("click", onCancel);
      cancelBtn.removeEventListener("click", onCancel);
      confirmBtn.removeEventListener("click", onConfirmClick);
      backdrop.removeEventListener("click", onBackdropClick);
      document.removeEventListener("keydown", onKeyDown, true);
      if (inputEl) inputEl.removeEventListener("keydown", onInputKeyDown);
      if (_activeModalFinish === finish) _activeModalFinish = null;
    };

    const finish = (payload, immediate = false) => {
      if (closed) return;
      closed = true;
      cleanup();
      backdrop.classList.remove("show");
      backdrop.setAttribute("aria-hidden", "true");
      unlockPageScroll();
      if (immediate) {
        bodyEl.innerHTML = "";
        setModalError("");
      } else {
        setTimeout(() => {
          if (!backdrop.classList.contains("show")) {
            bodyEl.innerHTML = "";
            setModalError("");
          }
        }, 180);
      }
      resolve(payload);
    };
    _activeModalFinish = finish;

    const onCancel = () => {
      if (busy) return;
      finish({ confirmed: false, value: null });
    };

    const onBackdropClick = (ev) => {
      if (ev.target === backdrop && !busy) {
        finish({ confirmed: false, value: null });
      }
    };

    const onKeyDown = (ev) => {
      if (!backdrop.classList.contains("show")) return;
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        if (!busy) onCancel();
      }
    };

    const onInputKeyDown = (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        onConfirmClick();
      }
    };

    const onConfirmClick = async () => {
      if (busy || closed) return;
      setModalError("");
      let val = true;
      if (opts.prompt && inputEl) {
        val = inputEl.value;
        const minLen = Number(opts.prompt.minLength || 0);
        if (minLen > 0 && val.length < minLen) {
          setModalError(opts.prompt.minLengthMsg || `输入长度至少需要 ${minLen} 个字符`);
          inputEl.focus();
          return;
        }
      }
      if (typeof opts.onConfirm === "function") {
        setBusy(true);
        try {
          const out = await opts.onConfirm(opts.prompt ? val : undefined);
          finish({ confirmed: true, value: out });
        } catch (err) {
          setBusy(false);
          setModalError((err && err.message) || "操作失败，请重试");
        }
        return;
      }
      finish({ confirmed: true, value: val });
    };

    closeBtn.addEventListener("click", onCancel);
    cancelBtn.addEventListener("click", onCancel);
    confirmBtn.addEventListener("click", onConfirmClick);
    backdrop.addEventListener("click", onBackdropClick);
    document.addEventListener("keydown", onKeyDown, true);
    if (inputEl) inputEl.addEventListener("keydown", onInputKeyDown);

    backdrop.setAttribute("aria-hidden", "false");
    lockPageScroll();
    requestAnimationFrame(() => {
      backdrop.classList.add("show");
      if (window.QLMotion && modalEl) QLMotion.popModal(modalEl);
      if (inputEl) {
        inputEl.focus();
        inputEl.select();
      } else {
        confirmBtn.focus();
      }
    });
  });
}

async function openConfirmModal({
  title = "确认操作",
  subtitle = "",
  badge = "",
  badgeTone = "accent",
  message = "",
  detail = "",
  confirmText = "确认",
  cancelText = "取消",
  tone = "primary",
  loadingText = "处理中...",
  onConfirm = null,
} = {}) {
  const bodyHtml = `
    ${message ? `<div class="ql-confirm-msg">${escHtml(message)}</div>` : ""}
    ${detail ? `<div class="ql-confirm-detail">${escHtml(detail)}</div>` : ""}
  `;
  const res = await openAppModal({
    title,
    subtitle,
    badge,
    badgeTone,
    bodyHtml,
    confirmText,
    cancelText,
    tone,
    loadingText,
    onConfirm,
  });
  if (typeof onConfirm === "function") return res;
  return Boolean(res && res.confirmed);
}

async function openPromptModal({
  title = "请输入",
  subtitle = "",
  label = "",
  placeholder = "",
  inputType = "text",
  defaultValue = "",
  minLength = 0,
  minLengthMsg = "",
  confirmText = "确认",
  cancelText = "取消",
  tone = "primary",
  loadingText = "提交中...",
  onConfirm = null,
} = {}) {
  const res = await openAppModal({
    title,
    subtitle,
    prompt: { label, placeholder, inputType, defaultValue, minLength, minLengthMsg },
    confirmText,
    cancelText,
    tone,
    loadingText,
    onConfirm,
  });
  if (!res || !res.confirmed) return null;
  return res.value;
}

function openClosePodModal(podInfo = {}, onConfirm) {
  const rawQty = podInfo.virtual_qty;
  const numQty = Number(rawQty);
  const sideUpper = String(podInfo.side || "").toUpperCase();
  const isLong = sideUpper === "LONG" || (!sideUpper && Number.isFinite(numQty) && numQty > 0);
  const isShort = sideUpper === "SHORT" || (!sideUpper && Number.isFinite(numQty) && numQty < 0);
  const sideLabel = isLong ? "多 LONG" : (isShort ? "空 SHORT" : (podInfo.sideLabel || "持仓"));
  const badge = `${sideLabel}${podInfo.leverage ? ` · ${podInfo.leverage}x` : ""}`;
  const badgeTone = isLong ? "long" : "short";
  const coin = String(podInfo.coin || "").toUpperCase();
  const subtitle = `${podInfo.name || podInfo.pod_id || "币种方案"}${coin ? ` · ${coin}-USDT-SWAP` : ""}`;
  const digits = coin === "BTC" ? 1 : 2;

  let qtyStr = "-";
  if (rawQty !== null && rawQty !== undefined && rawQty !== "") {
    qtyStr = Number.isFinite(numQty) ? String(Math.abs(numQty)) : String(rawQty).replace(/^-/, "");
  }
  const hasUnrealized = podInfo.unrealized_usdt !== null && podInfo.unrealized_usdt !== undefined;
  const pnlStr = hasUnrealized ? `${fmtNum(podInfo.unrealized_usdt, 2, true)} U` : "-";
  const pnlCls = hasUnrealized ? clsSigned(podInfo.unrealized_usdt) : "";

  const hasEq = podInfo.equity_usdt !== null && podInfo.equity_usdt !== undefined;
  const hasRet = podInfo.return_pct !== null && podInfo.return_pct !== undefined;
  const eqHtml = hasEq
    ? `${fmtNum(podInfo.equity_usdt, 2)} U${hasRet ? ` <span class="${clsSigned(podInfo.return_pct)}" style="font-size:12px;">(${fmtNum(podInfo.return_pct, 2, true)}%)</span>` : ""}`
    : "-";

  const entryStr = fmtNum(podInfo.entry_price, digits);
  const markStr = fmtNum(podInfo.mark_price, digits);
  const isGrid = String(podInfo.strategy_id || "").includes("grid") || String(podInfo.name || "").includes("网格");
  const scopeNote = `将按当前方案持仓数量向 OKX 市价平仓并停止该币种运行进程。${isGrid ? "将同步撤销未成交挂单。" : ""}`;

  const bodyHtml = `
    <div class="ql-close-hero">
      <div>
        <div class="ql-close-hero-label">预估本次盈亏</div>
        <div class="ql-close-pnl tabular ${pnlCls}">${pnlStr}</div>
      </div>
      <div style="text-align:right;">
        <div class="ql-close-hero-label">结算后预计权益</div>
        <div class="ql-close-eq tabular">${eqHtml}</div>
      </div>
    </div>
    <div class="ql-close-grid">
      <div class="ql-close-kv">
        <span class="ql-close-k">平仓数量</span>
        <span class="ql-close-v tabular">${escHtml(qtyStr)}${coin ? ` ${escHtml(coin)}` : ""}</span>
      </div>
      <div class="ql-close-kv">
        <span class="ql-close-k">执行方式</span>
        <span class="ql-close-v">市价全平</span>
      </div>
      <div class="ql-close-kv">
        <span class="ql-close-k">开仓均价</span>
        <span class="ql-close-v tabular">${escHtml(entryStr)}</span>
      </div>
      <div class="ql-close-kv">
        <span class="ql-close-k">最新标记价</span>
        <span class="ql-close-v tabular">${escHtml(markStr)}</span>
      </div>
    </div>
    <div class="ql-close-note">${escHtml(scopeNote)}</div>
  `;

  return openAppModal({
    title: "市价平仓",
    subtitle,
    badge,
    badgeTone,
    bodyHtml,
    confirmText: "确认市价平仓",
    cancelText: "取消",
    tone: "danger",
    loadingText: "平仓执行中...",
    onConfirm,
  });
}

const STRAT_HELP_SVG = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>';

function stratHelpBtnHtml(strategyId, podId = "", extraCls = "") {
  if (!strategyId) return "";
  return `<button type="button" class="strat-help-btn ${extraCls}" data-strat-guide="${escHtml(strategyId)}" data-guide-pod="${escHtml(podId || "")}" title="查看策略白话说明与建议" aria-label="查看策略白话说明">${STRAT_HELP_SVG}</button>`;
}

function _sgChip(txt) {
  return `<span class="sg-chip tabular">${escHtml(txt)}</span>`;
}

const _SG_FACE_VALUES = {
  BTC: 0.01, ETH: 0.1, SOL: 1, XAU: 0.001,
  DOGE: 1000, XRP: 100, ADA: 100, SUI: 1, BNB: 0.01, LINK: 1, AVAX: 1,
};

function _sgContractFaceValue(coin) {
  return _SG_FACE_VALUES[String(coin || "").toUpperCase()] || 1;
}

function _sgFmtPx(px) {
  const n = Number(px || 0);
  if (!Number.isFinite(n)) return "-";
  const a = Math.abs(n);
  if (a >= 1000) return fmtNum(n, 1);
  if (a >= 10) return fmtNum(n, 2);
  return fmtNum(n, 4);
}

function _buildConditionLongShortRules(c, tf) {
  const ct = String(c.type || "");
  if (ct === "ema_cross") {
    const f = c.fast_period ?? 12;
    const s = c.slow_period ?? 26;
    return {
      longRules: [`<b>双均线金叉</b>：${_sgChip(f + "期 EMA")} 由下向上穿过 ${_sgChip(s + "期 EMA")}`],
      shortRules: [`<b>双均线死叉</b>：${_sgChip(f + "期 EMA")} 由上向下跌破 ${_sgChip(s + "期 EMA")}`],
      techNote: `双均线交叉参数：快线 EMA(${f}) / 慢线 EMA(${s})。`,
    };
  }
  if (ct === "price_ema") {
    const p = c.period ?? 200;
    return {
      longRules: [`<b>价格站上均线</b>：收盘价位于 ${_sgChip("EMA(" + p + ")")} 上方`],
      shortRules: [`<b>价格跌破均线</b>：收盘价位于 ${_sgChip("EMA(" + p + ")")} 下方`],
      techNote: `价格过滤均线：收盘价对比 EMA(${p})。`,
    };
  }
  if (ct === "rsi") {
    const p = c.period ?? 14;
    const os = c.oversold ?? 30;
    const ob = c.overbought ?? 70;
    return {
      longRules: [`<b>RSI 超卖抄底</b>：${_sgChip(p + "期 RSI ≤ " + os)}`],
      shortRules: [`<b>RSI 超买做空</b>：${_sgChip(p + "期 RSI ≥ " + ob)}`],
      techNote: `动量超买超卖指标：${p} 周期 Wilder RSI（超卖线 ${os} / 超买线 ${ob}）。`,
    };
  }
  if (ct === "bollinger") {
    const p = c.period ?? 20;
    const sm = c.std_mult ?? 2.0;
    if (c.mode === "breakout") {
      return {
        longRules: [`<b>布林突破上轨</b>：收盘价向上突破 ${_sgChip(p + "期 " + sm + "σ")} 上轨`],
        shortRules: [`<b>布林跌破下轨</b>：收盘价向下跌破 ${_sgChip(p + "期 " + sm + "σ")} 下轨`],
        techNote: `布林带突破：周期 ${p}，标准差倍数 ${sm}。`,
      };
    }
    return {
      longRules: [`<b>布林触及下轨回买</b>：收盘价跌至或低于 ${_sgChip(p + "期 " + sm + "σ")} 下轨`],
      shortRules: [`<b>布林触及上轨沽空</b>：收盘价涨至或高于 ${_sgChip(p + "期 " + sm + "σ")} 上轨`],
      techNote: `布林带回归：周期 ${p}，标准差倍数 ${sm}。`,
    };
  }
  if (ct === "donchian") {
    const p = c.period ?? 20;
    return {
      longRules: [`<b>唐奇安突破新高</b>：收盘价高于前 ${_sgChip(p + "根")} K线最高价`],
      shortRules: [`<b>唐奇安跌破新低</b>：收盘价低于前 ${_sgChip(p + "根")} K线最低价`],
      techNote: `唐奇安通道：回看过去 ${p} 根 K 线高低点（不含当根）。`,
    };
  }
  if (ct === "er_filter") {
    const p = c.period ?? 14;
    const th = c.threshold ?? 0.28;
    const rule = c.mode === "range"
      ? `<b>震荡效率过滤</b>：近 ${_sgChip(p + "根")} 效率比 ${_sgChip("ER ≤ " + th)}（横盘区间）`
      : `<b>趋势效率过滤</b>：近 ${_sgChip(p + "根")} 效率比 ${_sgChip("ER ≥ " + th)}（趋势流畅）`;
    return {
      longRules: [rule],
      shortRules: [rule],
      techNote: `考夫曼效率比 ER(${p}) 阈值 ${th}（${c.mode === "range" ? "越低越震荡" : "越高趋势越强"}）。`,
    };
  }
  if (ct === "htf_ema_regime") {
    const htf = String(c.htf_tf || "1D").toUpperCase();
    const fp = c.fast_period ?? 10;
    const sp = c.slow_period ?? 30;
    return {
      longRules: [`<b>大周期顺多</b>：已收盘 ${_sgChip(htf)} K线 ${_sgChip("EMA(" + fp + ") > EMA(" + sp + ")")}（仅多）`],
      shortRules: [`<b>大周期顺空</b>：已收盘 ${_sgChip(htf)} K线 ${_sgChip("EMA(" + fp + ") < EMA(" + sp + ")")}（仅空）`],
      techNote: `宏观方向锁：只读已收盘 ${htf} EMA(${fp}) 与 EMA(${sp})，严格不重绘。`,
    };
  }
  if (ct === "neural_momentum") {
    const db = Number(c.deadband ?? 1.0);
    const htf = String(c.htf_tf || "1D").toUpperCase();
    const useMtf = c.use_mtf !== false;
    const isPb = c.entry_mode === "pullback_resume";
    const scoreLbl = useMtf ? `综合得分（40%×${tf} + 60%×已收盘${htf}）` : `${tf} 神经得分`;
    const longRules = [
      `<b>① 大势翻多</b>：${scoreLbl}由 ≤ ${_sgChip("+" + db)} 上穿至 ${_sgChip("> +" + db)}`,
    ];
    const shortRules = [
      `<b>① 大势翻空</b>：${scoreLbl}由 ≥ ${_sgChip("-" + db)} 下穿至 ${_sgChip("< -" + db)}`,
    ];
    if (isPb) {
      longRules.push(`<b>② 顺多回调再上车</b>：综合得分仍 ${_sgChip("> 0")}（大势偏多），且 ${_sgChip(tf + " 单周期得分")} 由回调重新上穿 ${_sgChip("> +" + db)}`);
      shortRules.push(`<b>② 顺空反弹再上车</b>：综合得分仍 ${_sgChip("< 0")}（大势偏空），且 ${_sgChip(tf + " 单周期得分")} 由反弹重新下穿 ${_sgChip("< -" + db)}`);
    }
    const techNote = `神经动量计算公式：均线交叉(权重 ${c.w_cross ?? 12}) + 趋势强弱(权重 ${c.w_trend ?? 10}) + 价格加速(权重 ${c.w_accel ?? 4})，经 ${c.short_len ?? 10}/${c.long_len ?? 25} EMA 平滑（信号线 ${c.signal_len ?? 9}），死区阈值 ±${db}，仅单向跨过阈值瞬间触发，避免连续重开。`;
    return { longRules, shortRules, techNote };
  }
  if (ct === "fractal_alligator") {
    const trigDesc = c.fractal_trigger === "high_low" ? "盘中高低点穿透即算" : "K线收盘价有效突破";
    const mouthDesc = c.require_mouth_open ? "且鳄鱼唇/齿/颚三线同向张口" : "";
    const mvl = Number(c.min_vol_level ?? 40);
    const volDesc = mvl > 0 ? `并满足放量 ${_sgChip("量能指数 ≥ " + mvl)}` : "";
    const strictMap = {
      high: "高过滤（须位于鳄鱼唇、齿、颚三线外侧）",
      medium: "中过滤（须位于鳄鱼齿线外侧）",
      no: "无过滤（不限鳄鱼线位置）",
    };
    const joinExtra = [mouthDesc, volDesc].filter(Boolean).join("、");
    return {
      longRules: [`<b>突破上碎形</b>：${trigDesc}最近确认的向上碎形高点${joinExtra ? `，${joinExtra}` : ""}（每个碎形仅触发 1 次）`],
      shortRules: [`<b>跌破下碎形</b>：${trigDesc}最近确认的向下碎形低点${joinExtra ? `，${joinExtra}` : ""}（每个碎形仅触发 1 次）`],
      techNote: `鳄鱼三线 SMMA(13/8/5)，5 根 K 线无重绘确认碎形（${strictMap[c.strict_fractal || "high"] || strictMap.high}），量能指数对比近 ${c.vol_lookback ?? 141} 根均量计算。`,
    };
  }
  return {
    longRules: [`满足条件 ${escHtml(ct)} 多头信号`],
    shortRules: [`满足条件 ${escHtml(ct)} 空头信号`],
    techNote: "",
  };
}

function _buildSizingCalcHtml(opts) {
  const eq = Number(opts.equity || 1000);
  const isExample = !opts.isLive;
  const eqTag = isExample ? `示例本金 ${fmtNum(eq, 0)} U` : `本仓权益 ${fmtNum(eq, 1)} U`;
  const marginModeLbl = opts.marginMode === "isolated" ? "逐仓" : "全仓";
  const lev = Math.max(1, Number(opts.lev || 3));
  const maxLev = Math.max(0.1, Number(opts.maxLev || 1.5));
  const maxNotional = eq * maxLev;
  const coin = String(opts.coin || "").toUpperCase();
  const markPx = Number(opts.markPx || 0);
  const ctVal = _sgContractFaceValue(coin);

  const qtySuffix = (notionalVal) => {
    if (!(markPx > 0) || !coin) return "";
    const rawContracts = notionalVal / (markPx * ctVal);
    const coinEq = rawContracts * ctVal;
    const effLev = eq > 0 ? notionalVal / eq : 0;
    const qtyStr = rawContracts >= 10 ? fmtNum(rawContracts, 1) : fmtNum(rawContracts, 2);
    const coinStr = coinEq >= 1 ? Number(coinEq.toFixed(3)) : Number(coinEq.toFixed(4));
    return `<div class="sg-calc-sub tabular">折合合约：${fmtNum(notionalVal, 1)} ÷ (现价 ${_sgFmtPx(markPx)} × 面值 ${ctVal}) ≈ <b>${qtyStr} 张</b>（${coinStr} ${escHtml(coin)}，实效杠杆 <b>${effLev.toFixed(2)}x</b>）</div>`;
  };

  if (opts.mode === "grid") {
    const lv = Math.max(1, Number(opts.levels || 5));
    const perGrid = maxNotional / lv;
    return `
      <div class="sg-sizing-calc">
        <div class="sg-calc-meta tabular">试算基准：${eqTag} · 最高名义杠杆 ${_sgChip(maxLev + "x")} · 网格 ${_sgChip(lv + "层")}</div>
        <div class="sg-calc-steps tabular">
          <div class="sg-calc-step"><span class="sg-calc-num">①</span><div><b>全网打满名义上限</b>：${fmtNum(eq, 1)} U × ${maxLev}x = <b>${fmtNum(maxNotional, 1)} U</b></div></div>
          <div class="sg-calc-step"><span class="sg-calc-num">②</span><div><b>每格预估下单额</b>：${fmtNum(maxNotional, 1)} U ÷ ${lv} 格 = <b>${fmtNum(perGrid, 1)} U / 格</b>${qtySuffix(perGrid)}</div></div>
        </div>
      </div>`;
  }

  if (opts.mode === "margin_pct") {
    const mf = Number(opts.marginFraction || 0.3);
    const mfPct = mf * 100;
    const marginUsed = eq * mf;
    const rawNotional = marginUsed * lev;
    const capped = rawNotional > maxNotional + 1e-6;
    const actualNotional = Math.min(rawNotional, maxNotional);
    const capNote = capped
      ? ` <span style="color:var(--warn);">（超上限 ${fmtNum(maxNotional, 1)} U → 截断为 <b>${fmtNum(actualNotional, 1)} U</b>）</span>`
      : `（未超上限 ${fmtNum(maxNotional, 1)} U）`;
    let slLossRow = "";
    if (opts.slMode === "price_pct" && Number(opts.slValue) > 0) {
      const slPct = Number(opts.slValue);
      const estLoss = actualNotional * (slPct / 100);
      const eqLossPct = eq > 0 ? (estLoss / eq * 100) : 0;
      slLossRow = `<div class="sg-calc-step"><span class="sg-calc-num">③</span><div><b>若触及 -${slPct}% 止损预计亏损</b>：${fmtNum(actualNotional, 1)} U × ${slPct}% = <b>${fmtNum(estLoss, 1)} U</b>（占本仓 ${eqLossPct.toFixed(1)}%）</div></div>`;
    } else if (opts.slMode === "roi_pct" && Number(opts.slValue) > 0) {
      const roiPct = Number(opts.slValue);
      const estLoss = marginUsed * (roiPct / 100);
      slLossRow = `<div class="sg-calc-step"><span class="sg-calc-num">③</span><div><b>若触及 -${roiPct}% ROI 止损预计亏损</b>：保证金 ${fmtNum(marginUsed, 1)} U × ${roiPct}% = <b>${fmtNum(estLoss, 1)} U</b></div></div>`;
    }
    return `
      <div class="sg-sizing-calc">
        <div class="sg-calc-meta tabular">试算基准：${eqTag} · ${marginModeLbl} ${_sgChip(lev + "x")} · 保证金占比 ${_sgChip(mfPct.toFixed(0) + "%")} · 名义上限 ${_sgChip(maxLev + "x (" + fmtNum(maxNotional, 0) + " U)")}</div>
        <div class="sg-calc-steps tabular">
          <div class="sg-calc-step"><span class="sg-calc-num">①</span><div><b>每次投入保证金</b>：${fmtNum(eq, 1)} U × ${mfPct.toFixed(0)}% = <b>${fmtNum(marginUsed, 1)} U</b></div></div>
          <div class="sg-calc-step"><span class="sg-calc-num">②</span><div><b>预估名义开仓额</b>：${fmtNum(marginUsed, 1)} U × ${lev}x = <b>${fmtNum(rawNotional, 1)} U</b>${capNote}${qtySuffix(actualNotional)}</div></div>
          ${slLossRow}
        </div>
      </div>`;
  }

  // Default: risk_pct mode
  const riskFrac = Number(opts.riskPerTrade || 0.02);
  const riskPct = riskFrac * 100;
  const riskUsdt = eq * riskFrac;
  let slPctDec = 0.02;
  let step2Html = "";
  if (opts.slMode === "price_pct" && Number(opts.slValue) > 0) {
    slPctDec = Number(opts.slValue) / 100;
    step2Html = `固定价差止损 = <b>${Number(opts.slValue)}%</b>`;
  } else if (opts.slMode === "roi_pct" && Number(opts.slValue) > 0) {
    slPctDec = (Number(opts.slValue) / 100) / lev;
    step2Html = `ROI ${Number(opts.slValue)}% ÷ ${lev}x = <b>${(slPctDec * 100).toFixed(2)}%</b> 价差幅度`;
  } else {
    const multAtr = Number(opts.slValue || 2.0);
    const atrVal = Number(opts.atrVal || 0);
    if (atrVal > 0 && markPx > 0) {
      const dist = multAtr * Math.max(atrVal, markPx * 0.002);
      slPctDec = dist / markPx;
      step2Html = `${multAtr} × ATR(${_sgFmtPx(atrVal)}) ÷ 现价 ${_sgFmtPx(markPx)} = <b>${(slPctDec * 100).toFixed(2)}%</b>（止损距离约 ${_sgFmtPx(dist)} U）`;
    } else {
      slPctDec = 0.02;
      step2Html = `按开仓时 <b>${multAtr}×ATR ÷ 现价</b> 动态决定（示例按 2.00% 止损幅度测算）`;
    }
  }
  const rawNotional = riskUsdt / Math.max(slPctDec, 0.001);
  const capped = rawNotional > maxNotional + 1e-6;
  const actualNotional = Math.min(rawNotional, maxNotional);
  const capNote = capped
    ? ` <span style="color:var(--warn);">（超上限 ${fmtNum(maxNotional, 0)} U → 按上限截断为 <b>${fmtNum(actualNotional, 1)} U</b>）</span>`
    : `（未超上限 ${fmtNum(maxNotional, 0)} U）`;
  const estMargin = actualNotional / lev;
  const step2Note = markPx > 0 && opts.atrVal > 0 ? "" : `<div class="sg-calc-sub">实际开仓时，系统会用收线瞬间的最新 ATR 自动计算。</div>`;

  return `
    <div class="sg-sizing-calc">
      <div class="sg-calc-meta tabular">试算基准：${eqTag} · ${marginModeLbl} ${_sgChip(lev + "x")} · 单笔风险 ${_sgChip(riskPct.toFixed(1) + "%")} · 名义上限 ${_sgChip(maxLev + "x (" + fmtNum(maxNotional, 0) + " U)")}</div>
      <div class="sg-calc-steps tabular">
        <div class="sg-calc-step"><span class="sg-calc-num">①</span><div><b>单笔最多亏</b>：${fmtNum(eq, 1)} U × ${riskPct.toFixed(1)}% = <b>${fmtNum(riskUsdt, 2)} U</b></div></div>
        <div class="sg-calc-step"><span class="sg-calc-num">②</span><div><b>当前止损幅度</b>：${step2Html}${step2Note}</div></div>
        <div class="sg-calc-step"><span class="sg-calc-num">③</span><div><b>预估名义开仓额</b>：${fmtNum(riskUsdt, 2)} U ÷ ${(slPctDec * 100).toFixed(2)}% = <b>${fmtNum(rawNotional, 1)} U</b>${capNote}${qtySuffix(actualNotional)}</div></div>
        <div class="sg-calc-step"><span class="sg-calc-num">④</span><div><b>预估占用保证金</b>：${fmtNum(actualNotional, 1)} U ÷ ${lev}x ≈ <b>${fmtNum(estMargin, 1)} U</b></div></div>
      </div>
    </div>`;
}

function buildStrategyGuideData(strategyId, podCtx = null) {
  const spec = (state.strategies || []).find((s) => s.strategy_id === strategyId)
    || (state.customStrategies || []).find((s) => s.strategy_id === strategyId)
    || null;
  const cfgPod = podCtx && podCtx.cfg ? podCtx.cfg : null;
  const ovPod = podCtx && podCtx.ov ? podCtx.ov : null;
  const params = Object.assign(
    {},
    (spec && spec.default_params) || {},
    (cfgPod && cfgPod.params) || {}
  );
  const tf = (cfgPod && cfgPod.timeframe) || (ovPod && ovPod.timeframe) || (spec && spec.default_timeframe) || "4H";
  const coin = (ovPod && ovPod.coin) || (cfgPod && Array.isArray(cfgPod.coins) && cfgPod.coins[0]) || "";
  const lev = Number((cfgPod && cfgPod.leverage) || (ovPod && ovPod.leverage) || 3);
  const marginMode = (cfgPod && cfgPod.margin_mode) || (ovPod && ovPod.margin_mode) || "cross";
  const equity = Number((ovPod && ovPod.equity_usdt) || (cfgPod && cfgPod.initial_capital_usdt) || 1000);
  const markPx = Number((ovPod && ovPod.mark_price) || 0);
  const latestEv = (ovPod && ovPod.latest_eval) || null;
  const atrVal = Number((latestEv && latestEv.atr) || 0);
  const dllPct = cfgPod && cfgPod.daily_loss_limit_pct !== undefined
    ? Number(cfgPod.daily_loss_limit_pct)
    : null;
  const userNote = spec && spec.description ? String(spec.description).trim() : "";

  const formatDllExit = () => {
    if (dllPct === null) return null;
    if (dllPct <= 1e-9) return `<b>日亏损熔断</b>：已关闭（不限制本仓单日亏损）。`;
    return `<b>日亏损熔断</b>：本仓单日亏损达到 ${_sgChip((dllPct * 100).toFixed(1).replace(/\.0$/, "") + "%")} 自动平仓并暂停当日开新单。`;
  };
  const liveAtrSuffix = (mult) => {
    if (!(atrVal > 0 && markPx > 0)) return "";
    const dist = Number(mult) * Math.max(atrVal, markPx * 0.002);
    const pct = (dist / markPx) * 100;
    return ` <span class="muted tabular">（当前波动约 ±${_sgFmtPx(dist)} U，占现价 ${pct.toFixed(2)}%）</span>`;
  };
  const liveCard = latestEv
    ? {
        ts: latestEv.ts_bj || "",
        close: latestEv.close !== undefined ? _sgFmtPx(latestEv.close) : "-",
        action: latestEv.action_cn || latestEv.action || "收线观望",
        detail: latestEv.detail || latestEv.summary || "",
      }
    : null;

  if (strategyId === "perp_atr_trend") {
    const dc = params.donchian_period ?? 25;
    const er = params.er_threshold ?? 0.28;
    const emaP = params.regime_ema_period ?? 100;
    const sl = params.stop_atr_mult ?? 2.5;
    const tr = params.trail_atr_mult ?? 3.0;
    const risk = Number(params.risk_per_trade ?? 0.012);
    const maxLev = params.max_leverage ?? 1.5;
    return {
      title: "Strategy A — ATR 趋势突破",
      badge: `${tf} · 趋势跟踪`,
      overview: "经典的「海龟突破 + 震荡过滤」趋势策略。专抓大涨大跌的单边行情，横盘期尽量空仓观望。",
      userNote,
      liveCard,
      entryGuide: {
        cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定；空仓且不在冷却期时才会开新单。`,
        combineNote: "需同时满足以下 3 个条件才会触发开仓：",
        direction: "both",
        longRules: [
          `<b>突破新高</b>：收盘价高于过去 ${_sgChip(dc + "根")} K线最高价`,
          `<b>顺大势过滤</b>：收盘价在 ${_sgChip("EMA(" + emaP + ")")} 上方`,
          `<b>趋势效率过滤</b>：效率比 ${_sgChip("ER ≥ " + er)}`,
        ],
        shortRules: [
          `<b>跌破新低</b>：收盘价低于过去 ${_sgChip(dc + "根")} K线最低价`,
          `<b>顺大势过滤</b>：收盘价在 ${_sgChip("EMA(" + emaP + ")")} 下方`,
          `<b>趋势效率过滤</b>：效率比 ${_sgChip("ER ≥ " + er)}`,
        ],
        techNotes: [`趋势突破参数：Donchian(${dc})、EMA(${emaP})、ER ≥ ${er}。`],
      },
      exits: [
        `<b>初始保护止损</b>：开仓即按反方向 ${_sgChip(sl + "倍 ATR")} 设硬止损${liveAtrSuffix(sl)}。`,
        `<b>吊灯移动止盈</b>：不设固定止盈上限，价格顺方向走时，止损线贴着极值 ${_sgChip(tr + "倍 ATR")} 移动追踪${liveAtrSuffix(tr)}。`,
        formatDllExit(),
      ].filter(Boolean),
      sizingIntro: `按止损距离反推下单量：若被打止损，最多亏掉本仓本金的 ${_sgChip((risk * 100).toFixed(1) + "%")}；实际开仓名义价值最高不超过本金的 ${_sgChip(maxLev + "x")}。`,
      sizingHtml: _buildSizingCalcHtml({
        mode: "risk_pct",
        isLive: Boolean(ovPod || cfgPod),
        equity, coin, markPx, lev, marginMode, maxLev, atrVal,
        riskPerTrade: risk, slMode: "atr", slValue: sl,
      }),
      tips: "趋势策略胜率通常在 30%~40% 左右，靠「小亏大赚」取胜。横盘期可能连续出现 2~4 次小止损，属于正常磨损，建议耐心拿住突破单。",
    };
  }

  if (strategyId === "perp_candle_flip") {
    const tp = Number(params.tp_roi_pct ?? 0.10) * 100;
    const sl = Number(params.sl_roi_pct ?? 0.15) * 100;
    const mf = Number(params.margin_fraction ?? 0.35);
    const emaP = Number(params.ema_period ?? 200);
    const bodyAtr = params.min_body_atr ?? 0.5;
    const engulf = params.require_engulfing !== false;
    return {
      title: "Strategy B — 顺势首根翻转",
      badge: `${tf} · 短线反转`,
      overview: "抓短线「连跌/连涨后突然出现大实体反向 K线」的爆发起点，快进快出。",
      userNote,
      liveCard,
      entryGuide: {
        cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定。`,
        combineNote: "多空双向触发条件：",
        direction: "both",
        longRules: [
          emaP > 0 ? `收盘价位于 ${_sgChip("EMA(" + emaP + ")")} 上方` : `不限均线位置`,
          `连续 ${_sgChip((params.min_streak ?? 1) + "根")} 阴线后出现实体 > ${_sgChip(bodyAtr + "×ATR")} 的大阳线${engulf ? "（吞没前根）" : ""}`,
        ],
        shortRules: [
          emaP > 0 ? `收盘价位于 ${_sgChip("EMA(" + emaP + ")")} 下方` : `不限均线位置`,
          `连续 ${_sgChip((params.min_streak ?? 1) + "根")} 阳线后出现实体 > ${_sgChip(bodyAtr + "×ATR")} 的大阴线${engulf ? "（吞没前根）" : ""}`,
        ],
        techNotes: [],
      },
      exits: [
        `<b>固定 ROI 止盈</b>：保证金盈利达到 ${_sgChip("+" + tp.toFixed(0) + "%")} 立即全部止盈落袋。`,
        `<b>固定 ROI 止损</b>：保证金亏损达到 ${_sgChip("-" + sl.toFixed(0) + "%")} 立即砍仓离场。`,
        formatDllExit(),
      ].filter(Boolean),
      sizingIntro: `每次开仓固定动用本仓权益的 ${_sgChip((mf * 100).toFixed(0) + "%")} 作为保证金。`,
      sizingHtml: _buildSizingCalcHtml({
        mode: "margin_pct",
        isLive: Boolean(ovPod || cfgPod),
        equity, coin, markPx, lev, marginMode, maxLev: lev,
        marginFraction: mf, slMode: "roi_pct", slValue: sl,
      }),
      tips: "短线高频翻转策略对交易手续费比较敏感，建议只跑流动性好的主流币，并注意控制仓位倍数。",
    };
  }

  if (strategyId === "perp_trend_grid" || (spec && spec.engine_type === "custom_grid")) {
    const d = (spec && spec.definition) || {};
    const lv = params.levels ?? d.levels ?? 5;
    const stepMode = d.step_mode || "atr";
    const stepDesc = stepMode === "fixed"
      ? `每格固定间距 ${_sgChip((Number(d.fixed_step_pct ?? 0.015) * 100).toFixed(2) + "%")}`
      : `按波动率动态算格距（${_sgChip((params.atr_mult ?? d.atr_mult ?? 1.2) + "倍 ATR")}，限制在 ${_sgChip(((params.step_min_pct ?? d.step_min_pct ?? 0.012) * 100).toFixed(1) + "% ~ " + ((params.step_max_pct ?? d.step_max_pct ?? 0.035) * 100).toFixed(1) + "%")} 之间）`;
    const dirMode = d.direction_mode || "ema_auto";
    const emaP = params.ema_period ?? d.ema_period ?? 200;
    const erP = params.er_pause_threshold ?? d.er_pause_threshold ?? 0.35;
    const maxLev = params.max_leverage ?? d.max_leverage ?? 1.5;
    const stopExtra = params.stop_extra_levels ?? d.stop_extra_levels ?? 1.5;
    return {
      title: (spec && spec.name) || "顺势动态 ATR 网格",
      badge: `${tf} · 震荡网格`,
      overview: `在震荡区间里分 ${_sgChip(lv + "层")} 自动低吸高抛赚取差价，且全程使用 Post-Only Maker 挂单吃低手续费。`,
      userNote,
      liveCard,
      entryGuide: {
        cadenceText: `每根 ${_sgChip(tf)} 收线评估一次方向与暂停状态，网格档位由交易所限价挂单自动成交。`,
        combineNote: dirMode === "long_only"
          ? "仅做多网格（低吸高抛）："
          : (dirMode === "short_only" ? "仅做空网格（高抛低吸）：" : `顺 ${_sgChip("EMA(" + emaP + ")")} 自动切换多/空网格方向：`),
        direction: dirMode === "long_only" ? "long_only" : (dirMode === "short_only" ? "short_only" : "both"),
        longRules: [
          dirMode === "ema_auto" ? `收盘价高于 ${_sgChip("EMA(" + emaP + ")")} 时开启做多网` : `在现价下方分 ${_sgChip(lv + "层")} 梯度挂买单（${stepDesc}）`,
          erP < 0.999 ? `要求效率比 ${_sgChip("ER < " + erP)}（单边暴走时暂停补网）` : `全天候按格距挂单`,
        ],
        shortRules: [
          dirMode === "ema_auto" ? `收盘价低于 ${_sgChip("EMA(" + emaP + ")")} 时开启做空网` : `在现价上方分 ${_sgChip(lv + "层")} 梯度挂卖单（${stepDesc}）`,
          erP < 0.999 ? `要求效率比 ${_sgChip("ER < " + erP)}（单边暴走时暂停补网）` : `全天候按格距挂单`,
        ],
        techNotes: [],
      },
      exits: [
        `<b>每格自动止盈</b>：任意一层挂单成交后，自动在相邻下一格挂出反向止盈单，每来回波动一格收割一次利润。`,
        `<b>破位止损</b>：价格跌破/冲破最后一层网格再外延 ${_sgChip(stopExtra + "格")} 时触发全网止损并重置。`,
        formatDllExit(),
      ].filter(Boolean),
      sizingIntro: `将本仓全部名义资金上限均分到 ${_sgChip(lv + "层")} 网格中，打满全部格位时最高名义杠杆不超过 ${_sgChip(maxLev + "x")}。`,
      sizingHtml: _buildSizingCalcHtml({
        mode: "grid",
        isLive: Boolean(ovPod || cfgPod),
        equity, coin, markPx, lev, marginMode, maxLev, levels: lv,
      }),
      tips: "网格策略最怕遇到「无回调的极端单边行情」。建议保持较宽的 ATR 格距和适中的杠杆上限，给网格留足抗插针空间。",
    };
  }

  if (strategyId === "perp_tsmom") {
    const lb1 = params.lookback_1 ?? 10;
    const lb2 = params.lookback_2 ?? 20;
    const lb3 = params.lookback_3 ?? 60;
    const lb4 = params.lookback_4 ?? 120;
    const atrP = params.atr_period ?? 20;
    const sl = params.stop_atr_mult ?? 2.0;
    const risk = Number(params.risk_per_trade ?? 0.03);
    const maxLev = params.max_leverage ?? 1.0;
    return {
      title: "Strategy D — 1D 多周期动量 (D5)",
      badge: `${tf} · 时间序列动量`,
      overview: `用 ${_sgChip(`${lb1}/${lb2}/${lb3}/${lb4} 日`)} 四个周期涨跌方向投票，低频顺势跟踪大波段，大幅降低震荡磨损与手续费。`,
      userNote,
      liveCard,
      entryGuide: {
        cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定（UTC 00:00 = 北京时间每日 08:00）；按四周期投票结果自动分配满仓/半仓/空仓。`,
        combineNote: "按 4 个回看周期收盘涨跌方向投票（每周期 +1 / -1，取均值）：",
        direction: "both",
        longRules: [
          `<b>4 票全涨（+1.00）</b>：开满仓做多（100% 基础仓位）`,
          `<b>3 票上涨（+0.50）</b>：开半仓做多（50% 基础仓位）`,
          `持仓中由半仓升至满仓自动补仓，由满仓降至半仓自动减半`,
        ],
        shortRules: [
          `<b>4 票全跌（-1.00）</b>：开满仓做空（100% 基础仓位）`,
          `<b>3 票下跌（-0.50）</b>：开半仓做空（50% 基础仓位）`,
          `<b>2 涨 2 跌（0.00）</b>：多空分歧，保持空仓或平仓观望`,
        ],
        techNotes: [`投票周期：${lb1} / ${lb2} / ${lb3} / ${lb4} 日；波动率基线：${atrP} 日简单均值 ATR。`],
      },
      exits: [
        `<b>信号转平/反转离场</b>：日线收盘投票归零（0.00）或转向反方向时，立即全平当前仓位，下一根日线再按新方向决定是否开仓。`,
        `<b>日线收盘保护止损</b>：开仓即按反方向 ${_sgChip(sl + "倍 ATR")} 设定初始止损线${liveAtrSuffix(sl)}，日线收盘击穿即全平。`,
        formatDllExit(),
      ].filter(Boolean),
      sizingIntro: `按止损距离反推「满仓基础量」：若被打止损最多亏本仓本金的 ${_sgChip((risk * 100).toFixed(1) + "%")}，同时基础仓位名义上限不超过 ${_sgChip(maxLev + "x")}（半仓即取基础量的 50%）。`,
      sizingHtml: _buildSizingCalcHtml({
        mode: "risk_pct",
        isLive: Boolean(ovPod || cfgPod),
        equity, coin, markPx, lev, marginMode, maxLev, atrVal,
        riskPerTrade: risk, slMode: "atr", slValue: sl,
      }),
      tips: "这是低频趋势跟踪策略，最吃高波动主流币的大单边趋势（如 BTC/ETH/SOL/BNB）；日线级别信号少、手续费极低，开仓后需要耐心持有。",
    };
  }

  if (strategyId === "perp_macd_ema") {
    const fastP = params.fast_period ?? 12;
    const slowP = params.slow_period ?? 26;
    const emaP = params.ema_period ?? 21;
    const retests = Number(params.retests ?? 1);
    const hold144 = Boolean(params.hold_144);
    const exp = Number(params.exposure ?? 0.25);
    const expNom = equity > 0 ? `${_sgFmtU(equity * exp)} U` : `本仓权益 × ${exp}`;
    return {
      title: "Strategy E — 4H MACD EMA Trend V1",
      badge: `${tf} · 趋势回踩`,
      overview: `等待 MACD DIF(${fastP}/${slowP}) 穿越零轴后，用「K线实体 > 2/3 站上/跌破 EMA${emaP}」确认趋势，${retests > 0 ? `并等回踩 EMA${emaP} 确认 ${retests} 次后再入场` : "确认即入场"}，以 DIF 过零作为趋势结束离场信号。`,
      userNote,
      liveCard,
      entryGuide: {
        cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定；严格要求实体长度（十字星不计数）。`,
        combineNote: "按顺序满足以下条件后触发开仓（多空双向）：",
        direction: "both",
        longRules: [
          `<b>DIF 上穿零轴</b>：${_sgChip(`EMA(${fastP}) - EMA(${slowP})`)} 由 ≤ 0 上穿至 > 0，激活做多观察`,
          `<b>实体站稳 EMA${emaP}</b>：K线实体超过 ${_sgChip("2/3")} 位于 EMA${emaP} 上方`,
          ...(retests > 0 ? [`<b>回踩确认</b>：价格至少回踩触及 EMA${emaP} ${_sgChip(retests + " 次")} 且收盘重新以 >2/3 实体站回上方（期间 DIF 保持 > 0）`] : []),
        ],
        shortRules: [
          `<b>DIF 下穿零轴</b>：${_sgChip(`EMA(${fastP}) - EMA(${slowP})`)} 由 ≥ 0 下穿至 < 0，激活做空观察`,
          `<b>实体跌破 EMA${emaP}</b>：K线实体超过 ${_sgChip("2/3")} 位于 EMA${emaP} 下方`,
          ...(retests > 0 ? [`<b>反抽确认</b>：价格至少反抽触及 EMA${emaP} ${_sgChip(retests + " 次")} 且收盘重新以 >2/3 实体压回下方（期间 DIF 保持 < 0）`] : []),
        ],
        techNotes: [`MACD 参数：(${fastP}, ${slowP}, 9)；确认均线：EMA(${emaP})；回踩次数：${retests}；EMA144 结构延长持仓：${hold144 ? "开启" : "关闭"}。`],
      },
      exits: [
        `<b>DIF 过零轴离场</b>：多单在 DIF ≤ 0、空单在 DIF ≥ 0 时收线全平${hold144 ? "（若开启 EMA144 结构保护且结构未破则延后离场）" : ""}。`,
        formatDllExit(),
      ].filter(Boolean),
      sizingIntro: `按固定名义敞口占比下单：每笔开仓名义额 = 本仓权益 × ${_sgChip(exp.toFixed(2) + "x")}（当前约 ${_sgChip(expNom)}），轻仓平滑回撤。`,
      sizingHtml: "",
      tips: "这是中低频顺势策略（默认 4H / 0.25x 轻敞口），靠抓住大趋势波段盈利，震荡市会通过「实体 > 2/3 + 回踩确认」过滤掉大部分假突破。",
    };
  }

  // Custom TPSL (including Neural Momentum, Fractal Alligator, TrendDip RSI, etc.)
  if (spec && spec.engine_type === "custom_tpsl") {
    const d = spec.definition || {};
    const dir = String(d.direction || "both");
    const dirMap = { both: "多空双向（上涨能做多、下跌能做空）", long_only: "仅做多（只买涨）", short_only: "仅做空（只买跌）" };
    const conds = Array.isArray(d.conditions) ? d.conditions : [];
    const built = conds.map((c) => _buildConditionLongShortRules(c, tf));
    const longRules = [];
    const shortRules = [];
    const techNotes = [];
    built.forEach((b) => {
      longRules.push(...b.longRules);
      shortRules.push(...b.shortRules);
      if (b.techNote) techNotes.push(b.techNote);
    });
    const onlyPullback = conds.length === 1 && conds[0].type === "neural_momentum" && conds[0].entry_mode === "pullback_resume";
    const combineNote = conds.length > 1
      ? `需同时满足以下 ${conds.length} 个条件才会触发（方向：${dirMap[dir] || "多空双向"}）：`
      : (onlyPullback
          ? `同方向内满足以下任一情况即可触发（方向：${dirMap[dir] || "多空双向"}）：`
          : `满足以下门槛即触发（方向：${dirMap[dir] || "多空双向"}）：`);

    const exits = [];
    if (d.sl_mode === "atr") exits.push(`<b>初始止损</b>：开仓后向反方向波动 ${_sgChip(d.sl_value + "倍 ATR")} 立即止损保护${liveAtrSuffix(d.sl_value)}。`);
    else if (d.sl_mode === "price_pct") exits.push(`<b>初始止损</b>：价格反向波动 ${_sgChip(d.sl_value + "%")} 立即止损。`);
    else exits.push(`<b>初始止损</b>：保证金亏损达到 ${_sgChip(d.sl_value + "%")} 立即止损。`);

    if (d.tp_mode === "atr_trail") {
      const tMult = d.trail_atr_mult ?? 2.5;
      exits.push(`<b>吊灯移动止盈</b>：不设死上限，让盈利尽量奔跑；止损线贴着持仓期间最有利价格 ${_sgChip(tMult + "倍 ATR")} 跟随移动，回吐超过该距离就止盈离场${liveAtrSuffix(tMult)}。`);
    } else if (d.tp_mode === "bb_mid") {
      exits.push(`<b>布林中轨止盈</b>：价格回归到布林带中轨附近时全部平仓落袋。`);
    } else {
      const unit = d.tp_mode === "rr" ? "倍盈亏比(R)" : (d.tp_mode === "price_pct" ? "%价差" : "%ROI");
      const tiers = Array.isArray(d.tp_tiers) ? d.tp_tiers : [];
      const tierTxt = tiers.map((t, i) => `第${i + 1}档达到 ${_sgChip(t.target + unit)} 平掉 ${_sgChip(t.close_pct + "%")}`).join("；");
      exits.push(`<b>分批止盈</b>：${tierTxt || "按目标分批止盈"}。`);
      if (d.breakeven_after_tp1 && tiers.length > 1) exits.push(`<b>保本保护</b>：第 1 档止盈落袋后，剩余仓位止损自动移至开仓保本价。`);
      if (d.trail_after_tp1) {
        const tMult = d.trail_atr_mult ?? 2.5;
        exits.push(`<b>余仓跟踪</b>：第 1 档止盈后剩余仓位开启 ${_sgChip(tMult + "倍 ATR")} 移动止盈${liveAtrSuffix(tMult)}。`);
      }
    }
    if (d.exit_on_regime_flip) exits.push(`<b>大周期反转平仓</b>：一旦高周期宏观趋势方向反转，不等打到止损直接先平仓避险。`);
    if (d.reverse_on_signal) exits.push(`<b>反向信号平仓</b>：出现相反开仓信号时直接平掉当前方向持仓。`);
    if (Number(d.max_hold_bars) > 0) exits.push(`<b>时间止损</b>：持仓超过 ${_sgChip(d.max_hold_bars + "根")} K线自动平仓。`);
    const dllRow = formatDllExit();
    if (dllRow) exits.push(dllRow);

    const maxLev = Number(params.max_leverage ?? d.max_leverage ?? 1.5);
    const isMarginMode = d.sizing_mode === "margin_pct";
    const mf = Number(d.margin_fraction ?? 0.3);
    const risk = Number(d.risk_per_trade ?? 0.012);
    const sizingIntro = isMarginMode
      ? `每次开仓固定动用本仓权益的 ${_sgChip((mf * 100).toFixed(0) + "%")} 作为保证金（受名义上限 ${_sgChip(maxLev + "x")} 约束）。`
      : `按止损距离反推下单量：若被打止损，最多亏掉本仓本金的 ${_sgChip((risk * 100).toFixed(1) + "%")}；同时实际开仓名义价值最高不超过本金的 ${_sgChip(maxLev + "x")}（并非每单固定开满 ${maxLev} 倍）。`;
    const sizingHtml = _buildSizingCalcHtml({
      mode: isMarginMode ? "margin_pct" : "risk_pct",
      isLive: Boolean(ovPod || cfgPod),
      equity, coin, markPx, lev, marginMode, maxLev, atrVal,
      riskPerTrade: risk,
      marginFraction: mf,
      slMode: d.sl_mode || "atr",
      slValue: Number(d.sl_value || 2.0),
    });

    const isNeural = conds.some((c) => c.type === "neural_momentum");
    const isFractal = conds.some((c) => c.type === "fractal_alligator");
    const isReversion = conds.some((c) => c.type === "rsi" || (c.type === "bollinger" && c.mode !== "breakout"));
    const dllClosed = dllPct !== null && dllPct <= 1e-9;
    const tips = isFractal
      ? `这是基于「鳄鱼线 + 高过滤碎形」的波段突破策略：牛熊双向捕捉趋势启动，每个碎形只突破进场一次、并用放量阈值过滤横盘毛刺；正常胜率约 35%~45%，靠移动止盈吃住大波段${dllClosed ? "" : "，可按需配置日亏损熔断"}。`
      : (isNeural
        ? `这是顺大势的波段趋势策略：正常胜率在 30%~45%，靠「小亏大赚」拿住单边波段盈利，遇到几笔小止损属于正常磨损，不要因为连亏一两单轻易手动关停。`
        : (isReversion
            ? "这是顺大势的震荡回调回归策略：胜率通常较高（65%~85%），但单笔止损偏宽，遇极端单边逆势可能会扛单，务必保留硬止损并控制杠杆上限。"
            : "实盘前建议先在策略工坊用「试跑历史回测」分别测试不同行情阶段，确认回撤可承受后再上线运行。"));

    return {
      title: spec.name.replace(/^\[[^\]]+\]\s*/, ""),
      badge: `${tf} · 自定义策略`,
      overview: userNote || "你在策略工坊自定义的规则化交易策略，回测与实盘使用同一套执行引擎。",
      userNote: "",
      liveCard,
      entryGuide: {
        cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定；空仓且不在冷却期时才开新单。`,
        combineNote,
        direction: dir,
        longRules: longRules.length ? longRules : ["按预设规则触发多头信号"],
        shortRules: shortRules.length ? shortRules : ["按预设规则触发空头信号"],
        techNotes,
      },
      exits,
      sizingIntro,
      sizingHtml,
      tips,
    };
  }

  return {
    title: (spec && spec.name) || strategyId,
    badge: tf,
    overview: userNote || (spec && spec.summary) || "量化交易策略。",
    userNote: "",
    liveCard,
    entryGuide: {
      cadenceText: `仅在每根 ${_sgChip(tf)} K线收盘瞬间判定。`,
      combineNote: "按已配置策略规则触发入场。",
      direction: "both",
      longRules: ["满足多头条件开多"],
      shortRules: ["满足空头条件开空"],
      techNotes: [],
    },
    exits: ["按止损/止盈与仓位风控规则平仓。"],
    sizingIntro: "按仓位资金与杠杆上限控制下单数量。",
    sizingHtml: "",
    tips: "运行前建议在多周期历史数据上做过回测验证。",
  };
}

function openStrategyGuideModal(strategyId, podId = "") {
  if (!strategyId) return;
  let podCtx = null;
  if (podId) {
    const cfgPod = ((state.podsData && state.podsData.config && state.podsData.config.pods) || []).find((x) => x.pod_id === podId) || null;
    const ovPod = ((state.lastOverview && state.lastOverview.pods) || []).find((x) => x.pod_id === podId) || null;
    if (cfgPod || ovPod) podCtx = { cfg: cfgPod, ov: ovPod };
  }
  const g = buildStrategyGuideData(strategyId, podCtx);
  const refPod = podCtx && (podCtx.ov || podCtx.cfg);
  const podTitleSub = refPod
    ? `当前仓位：${formatCoinProfileTitle(refPod)}`
    : "策略原理与实操建议";

  const liveCardHtml = g.liveCard
    ? `<div class="sg-live-card">
         <div class="sg-live-head">
           <span>📡 当前实盘最新判定${g.liveCard.ts ? ` (${escHtml(g.liveCard.ts)})` : ""} · 收盘 ${escHtml(g.liveCard.close)}</span>
           <span class="sg-chip">${escHtml(g.liveCard.action)}</span>
         </div>
         ${g.liveCard.detail ? `<div class="sg-live-body tabular">${escHtml(g.liveCard.detail)}</div>` : ""}
       </div>`
    : "";

  const eg = g.entryGuide || {};
  const showLong = eg.direction !== "short_only";
  const showShort = eg.direction !== "long_only";
  const trigGridHtml = `
    <div class="sg-trig-grid" ${(!showLong || !showShort) ? 'style="grid-template-columns:1fr;"' : ""}>
      ${showLong ? `
        <div class="sg-trig-card sg-trig-long">
          <div class="sg-trig-title">🟢 何时开多</div>
          <ul class="sg-trig-list">${(eg.longRules || []).map((r) => `<li>${r}</li>`).join("")}</ul>
        </div>` : ""}
      ${showShort ? `
        <div class="sg-trig-card sg-trig-short">
          <div class="sg-trig-title">🔴 何时开空</div>
          <ul class="sg-trig-list">${(eg.shortRules || []).map((r) => `<li>${r}</li>`).join("")}</ul>
        </div>` : ""}
    </div>
  `;
  const techHtml = Array.isArray(eg.techNotes) && eg.techNotes.length
    ? `<details class="sg-tech-details"><summary>查看底层指标原理与权重参数 ▾</summary><div>${eg.techNotes.map((t) => escHtml(t)).join("<br/>")}</div></details>`
    : "";

  const bodyHtml = `
    <div class="strat-guide">
      <div class="sg-hero">
        <div class="sg-hero-text">${escHtml(g.overview)}</div>
        ${g.userNote ? `<div class="sg-note">备注：${escHtml(g.userNote)}</div>` : ""}
      </div>
      ${liveCardHtml}
      <div class="sg-section">
        <div class="sg-section-title">1. 什么时候开仓？</div>
        ${eg.cadenceText ? `<div class="sg-cadence">${eg.cadenceText}</div>` : ""}
        ${eg.combineNote ? `<div class="sg-combine-note">${eg.combineNote}</div>` : ""}
        ${trigGridHtml}
        ${techHtml}
      </div>
      <div class="sg-section">
        <div class="sg-section-title">2. 什么时候平仓 / 怎么止损止盈？</div>
        <ul class="sg-list">${g.exits.map((li) => `<li>${li}</li>`).join("")}</ul>
      </div>
      <div class="sg-section">
        <div class="sg-section-title">3. 每次下多大仓位？</div>
        <div class="sg-para">${g.sizingIntro || g.sizing || ""}</div>
        ${g.sizingHtml || ""}
      </div>
      <div class="sg-tip">
        <div class="sg-tip-title">实操建议与风险提示</div>
        <div>${escHtml(g.tips)}</div>
      </div>
    </div>
  `;

  openAppModal({
    title: g.title,
    subtitle: podTitleSub,
    badge: g.badge,
    badgeTone: "accent",
    modalClass: "ql-modal-wide",
    bodyHtml,
    showCancel: false,
    confirmText: "看懂了",
  });
}

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-strat-guide]");
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  openStrategyGuideModal(btn.dataset.stratGuide, btn.dataset.guidePod || "");
});

function _buildPageRange(cur, totalPages) {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const pages = new Set([1, totalPages, cur - 1, cur, cur + 1]);
  if (cur <= 3) { pages.add(2); pages.add(3); pages.add(4); }
  if (cur >= totalPages - 2) {
    pages.add(totalPages - 1);
    pages.add(totalPages - 2);
    pages.add(totalPages - 3);
  }
  const sorted = Array.from(pages).filter((n) => n >= 1 && n <= totalPages).sort((a, b) => a - b);
  const out = [];
  for (let i = 0; i < sorted.length; i += 1) {
    if (i > 0 && sorted[i] - sorted[i - 1] > 1) out.push("...");
    out.push(sorted[i]);
  }
  return out;
}

function renderPaginationBar(containerEl, opts = {}) {
  if (!containerEl) return;
  const total = Math.max(0, Number(opts.total || 0));
  const pageSize = Math.max(1, Number(opts.pageSize || 20));
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.min(totalPages, Math.max(1, Number(opts.page || 1)));
  const unit = opts.unit || "条";
  const pageSizes = Array.isArray(opts.pageSizes) && opts.pageSizes.length ? opts.pageSizes : null;

  if (total === 0) {
    containerEl.style.display = "none";
    containerEl.innerHTML = "";
    return;
  }

  containerEl.style.display = "flex";
  const tokens = _buildPageRange(page, totalPages);
  const pageBtnsHtml = tokens.map((t) => {
    if (t === "...") return `<span class="pager-ellipsis">…</span>`;
    return `<button class="pager-btn ${t === page ? "active" : ""}" type="button" data-pager-page="${t}" ${t === page ? 'aria-current="page"' : ""}>${t}</button>`;
  }).join("");

  const sizeSelHtml = pageSizes
    ? `<select class="pager-select" data-pager-size aria-label="每页显示数量">${pageSizes.map((sz) => `<option value="${sz}" ${sz === pageSize ? "selected" : ""}>${sz} ${escHtml(unit)}/页</option>`).join("")}</select>`
    : "";

  containerEl.innerHTML = `
    <span class="pager-total muted tabular">共 ${total} ${escHtml(unit)}</span>
    <div class="pager-controls">
      ${sizeSelHtml}
      <div class="pager-pages">
        <button class="pager-btn" type="button" data-pager-page="${page - 1}" ${page <= 1 ? "disabled" : ""} aria-label="上一页">‹</button>
        ${pageBtnsHtml}
        <button class="pager-btn" type="button" data-pager-page="${page + 1}" ${page >= totalPages ? "disabled" : ""} aria-label="下一页">›</button>
      </div>
    </div>
  `;

  containerEl.onclick = (ev) => {
    const btn = ev.target.closest("[data-pager-page]");
    if (!btn || btn.disabled) return;
    const nextPage = Number(btn.dataset.pagerPage);
    if (!Number.isFinite(nextPage) || nextPage < 1 || nextPage > totalPages || nextPage === page) return;
    if (typeof opts.onPageChange === "function") opts.onPageChange(nextPage);
  };
  const sel = containerEl.querySelector("[data-pager-size]");
  if (sel) {
    sel.onchange = () => {
      const nextSize = Math.max(1, Number(sel.value) || pageSize);
      if (typeof opts.onPageSizeChange === "function") opts.onPageSizeChange(nextSize);
    };
  }
}

async function loadOkxCapabilities(forceRefresh = false) {
  try {
    const res = await apiFetch(`/api/okx/instruments${forceRefresh ? "?refresh=1" : ""}`);
    state.okxCaps = res;
    if (typeof refreshPodCoinSelects === "function") refreshPodCoinSelects();
    return res;
  } catch (_) {
    return null;
  }
}

function stripLegacyPodPrefix(raw) {
  return String(raw || "").replace(/^\s*\d+号仓\s*[-—·:：]?\s*/, "").trim();
}

function getShortStrategyLabel(strategyId) {
  const sid = String(strategyId || "").trim();
  if (!sid) return "";
  const found = (state.strategies || []).find((s) => s.strategy_id === sid);
  if (!found || !found.name) return "";
  return String(found.name)
    .replace(/\s*\(.*?\)\s*/g, "")
    .replace(/^\[[^\]]+\]\s*/, "")
    .replace(/^Strategy\s+[A-Z]\s*[—-]\s*/i, "")
    .trim();
}

function formatProfileShort(meta) {
  if (!meta) return "-";
  const strat = getShortStrategyLabel(meta.strategy_id);
  const tf = String(meta.timeframe || "").trim();
  if (strat) return [tf, strat].filter(Boolean).join(" ");
  let cleaned = stripLegacyPodPrefix(meta.name || meta.pod_name || "");
  const coin = String(meta.coin || "").trim().toUpperCase();
  if (coin && cleaned) {
    cleaned = cleaned.replace(new RegExp(`^${coin}\\s*[-—·:：]?\\s*`, "i"), "").trim();
  }
  return cleaned || [tf, meta.strategy_id].filter(Boolean).join(" ") || meta.pod_id || "-";
}

function formatCoinProfileTitle(meta) {
  if (!meta) return "-";
  const coin = String(meta.coin || "").trim().toUpperCase();
  const prof = formatProfileShort(meta);
  if (coin && prof && prof !== "-") return `${coin} · ${prof}`;
  return stripLegacyPodPrefix(meta.name || meta.pod_name || "") || coin || meta.pod_id || "-";
}
