const state = {
  activeView: "demo",
  themePref: localStorage.getItem("quant_lab_theme") || "system",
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
  fillsFilter: { podId: "", category: "all", limit: 80 },
  fillsPodsMeta: [],
  drawerPodId: "",
  logTimer: null,
  countdownTimer: null,
  resizeBound: false,
  authEnabled: false,
  hasUsers: true,
  authMode: "login",
  currentUser: null,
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
        tooltipBorder: "#DCE4EE",
        tooltipText: "#0F172A",
        axisLabel: "#52637A",
        axisLine: "#CBD5E1",
        splitLine: "#E2E8F0",
        totalLine: "#0F172A",
      }
    : {
        tooltipBg: "#11171E",
        tooltipBorder: "#243040",
        tooltipText: "#E6EDF3",
        axisLabel: "#8B9BB0",
        axisLine: "#243040",
        splitLine: "#1E2937",
        totalLine: "#E6EDF3",
      };
}

function applyTheme(pref, rerenderCharts = false) {
  state.themePref = pref;
  try { localStorage.setItem("quant_lab_theme", pref); } catch (_) {}
  const eff = resolveEffectiveTheme(pref);
  document.documentElement.dataset.theme = eff;
  document.querySelectorAll("[data-theme-pref]").forEach((b) => {
    b.classList.toggle("active", b.dataset.themePref === pref);
  });
  if (rerenderCharts) {
    renderPortfolioView();
    renderSensitivityView();
    renderPodsBacktestChartAndTable();
    renderPreviewBacktestChart();
  }
}

document.querySelectorAll("[data-theme-pref]").forEach((btn) => {
  btn.addEventListener("click", () => applyTheme(btn.dataset.themePref, true));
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
  demo: "模拟盘控制台",
  pods: "独立仓管理 (Multi-Pod)",
  strategies: "策略工坊 (新增策略)",
  portfolio: "多币种组合回测",
  sensitivity: "参数敏感性检验",
  compare: "策略 A vs B 对比",
  settings: "系统与密钥设置",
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

function updateCurrentUserUI(user) {
  state.currentUser = user || null;
  const box = $("sidebarUserBox");
  const lbl = $("sidebarUserLabel");
  const badge = $("sidebarRoleBadge");
  const secMeta = $("accountSecurityMeta");
  const admPanel = $("adminUsersPanel");
  if (user) {
    if (box) box.style.display = "block";
    if (lbl) lbl.textContent = user.display_name && user.display_name !== user.username
      ? `${user.display_name} (${user.username})`
      : user.username;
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
  if (state.logTimer) {
    clearInterval(state.logTimer);
    state.logTimer = null;
  }
  closePodFillsDrawer();
  state.podsData = null;
  state.lastOverview = null;
  state.customRun = null;
  state.strategies = [];
  state.customStrategies = [];
  state.sbPreviewData = null;
  if ($("customStratList")) $("customStratList").innerHTML = "";
  if ($("sbBtResultBox")) $("sbBtResultBox").style.display = "none";
  if (typeof resetStrategyBuilder === "function") resetStrategyBuilder();
  state.prevPrices = {};
  state.fillsFilter = { podId: "", category: "all", limit: 80 };
  state.fillsPodsMeta = [];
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

// Navigation & Mobile Drawer
const _MORE_DRAWER_VIEWS = new Set(["strategies", "sensitivity", "compare", "settings"]);

function openDrawer() {
  document.body.classList.add("drawer-open");
}

function closeDrawer() {
  document.body.classList.remove("drawer-open");
}

function switchView(view) {
  if (!view) return;
  state.activeView = view;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
  document.querySelectorAll(".mobile-tab-btn").forEach((b) => {
    if (b.dataset.view) {
      b.classList.toggle("active", b.dataset.view === view);
    } else if (b.dataset.drawerTrigger) {
      b.classList.toggle("active", _MORE_DRAWER_VIEWS.has(view));
    }
  });
  $("topbarTitle").textContent = VIEW_TITLES[view] || view;
  closeDrawer();
  if (window.innerWidth <= 1024) {
    window.scrollTo({ top: 0, behavior: "auto" });
  }
  if (view === "pods") {
    if (state.podsData) renderPodsView();
    else renderPodsBacktestChartAndTable();
  }
  if (view === "strategies") {
    loadCustomStrategies().catch(() => {});
    setTimeout(() => renderPreviewBacktestChart(), 50);
  }
  if (view === "settings" && state.currentUser && state.currentUser.role === "admin") {
    loadAdminUsers().catch(() => {});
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
