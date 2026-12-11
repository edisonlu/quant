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
  fillsFilter: { coin: "", podId: "", category: "all", days: "", page: 1, pageSize: 20 },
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
    showToast(`界面主题已切换为「${_THEME_LABELS[next]}」`, "info", 1800);
  });
}

document.querySelectorAll("[data-theme-pref]").forEach((btn) => {
  btn.addEventListener("click", (ev) => {
    ev.preventDefault();
    const pref = btn.dataset.themePref || "system";
    applyTheme(pref, true);
    const msg = pref === "system"
      ? `界面主题已设为「跟随系统（当前${_THEME_LABELS[resolveEffectiveTheme("system")]}）」`
      : `界面主题已切换为「${_THEME_LABELS[pref]}」`;
    showToast(msg, "info", 1800);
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
  pods: "币种管理",
  strategies: "策略工坊",
  research: "历史研究归档",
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

function showToast(message, type = "info", duration = 3200) {
  const stack = $("toastStack");
  if (!stack || !message) return;
  const item = document.createElement("div");
  item.className = `toast-item ${type}`;
  item.textContent = String(message);
  stack.appendChild(item);
  while (stack.children.length > 4) {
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
  const box = $("sidebarUserBox");
  const lbl = $("sidebarUserLabel");
  const av = $("sidebarUserAvatar");
  const badge = $("sidebarRoleBadge");
  const secMeta = $("accountSecurityMeta");
  const admPanel = $("adminUsersPanel");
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
  state.fillsFilter = { podId: "", category: "all", page: 1, pageSize: 20 };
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

const _MORE_DRAWER_VIEWS = new Set(["research", "settings"]);
const _VALID_VIEWS = new Set(["desk", "pods", "strategies", "research", "settings"]);
const _VALID_RESEARCH_TABS = new Set(["portfolio", "sensitivity", "compare", "pods_bt"]);
const _VALID_DESK_TABS = new Set(["fills", "events", "tickers"]);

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
  if (seg === "portfolio" || seg === "sensitivity" || seg === "compare") {
    return { view: "research", researchTab: seg };
  }
  if (seg === "research") {
    return { view: "research", researchTab: _VALID_RESEARCH_TABS.has(sub) ? sub : "portfolio" };
  }
  if (_VALID_VIEWS.has(seg)) return { view: seg, researchTab: null };
  return { view: "desk", researchTab: null };
}

function syncRouteUrl(view, researchTab) {
  const routePath = view === "research" ? `/research/${researchTab || state.researchTab || "portfolio"}` : `/${view}`;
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
}

function switchResearchTab(tab, opts = {}) {
  const clean = _VALID_RESEARCH_TABS.has(tab) ? tab : "portfolio";
  state.researchTab = clean;
  document.querySelectorAll("[data-research-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.researchTab === clean);
  });
  _VALID_RESEARCH_TABS.forEach((t) => {
    const pane = $(`research-pane-${t}`);
    if (pane) pane.classList.toggle("active", t === clean);
  });
  if (state.activeView === "research" && !opts.fromHash) {
    syncRouteUrl("research", clean);
  }
  if (clean === "pods_bt" && typeof renderPodsBacktestChartAndTable === "function") {
    setTimeout(() => renderPodsBacktestChartAndTable(), 30);
  }
  setTimeout(() => {
    Object.values(state.charts).forEach((ch) => ch && ch.resize());
  }, 40);
}

function switchView(view, opts = {}) {
  if (!view) return;
  let targetView = view;
  let resTab = opts.researchTab || null;
  if (_VALID_RESEARCH_TABS.has(view)) {
    targetView = "research";
    resTab = view;
  }
  if (targetView === "demo") targetView = "desk";
  if (!_VALID_VIEWS.has(targetView)) targetView = "desk";

  state.activeView = targetView;
  document.documentElement.classList.add("app-hydrated");
  document.documentElement.dataset.bootView = targetView;

  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === targetView));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${targetView}`));
  document.querySelectorAll(".mobile-tab-btn").forEach((b) => {
    if (b.dataset.view) {
      b.classList.toggle("active", b.dataset.view === targetView);
    } else if (b.dataset.drawerTrigger) {
      b.classList.toggle("active", _MORE_DRAWER_VIEWS.has(targetView));
    }
  });
  if ($("topbarTitle")) $("topbarTitle").textContent = VIEW_TITLES[targetView] || targetView;
  closeDrawer();
  if (window.innerWidth <= 1024) {
    window.scrollTo({ top: 0, behavior: "auto" });
  }
  if (targetView === "research") {
    switchResearchTab(resTab || state.researchTab || "portfolio", { fromHash: true });
  }
  if (!opts.fromHash) {
    syncRouteUrl(targetView, resTab || state.researchTab);
  }
  if (targetView === "pods") {
    if (state.podsData) renderPodsView();
  }
  if (targetView === "strategies") {
    if (typeof switchWorkshopTab === "function") switchWorkshopTab(state.workshopTab || "library");
    if (state.workbenchStarted) {
      loadCustomStrategies().catch(() => {});
      if (state.workshopTab === "editor") {
        setTimeout(() => renderPreviewBacktestChart(), 50);
      }
    }
  }
  if (targetView === "settings" && state.workbenchStarted && state.currentUser && state.currentUser.role === "admin") {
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
document.querySelectorAll("[data-desk-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchDeskTab(btn.dataset.deskTab));
});
document.querySelectorAll("[data-research-tab]").forEach((btn) => {
  btn.addEventListener("click", () => switchResearchTab(btn.dataset.researchTab));
});
window.addEventListener("hashchange", () => {
  const r = parseRouteFromHash();
  switchView(r.view, { researchTab: r.researchTab, fromHash: true });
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

function _translateCustomCondition(c) {
  const ct = String(c.type || "");
  if (ct === "ema_cross") {
    return `<b>双均线交叉</b>：当 ${_sgChip(c.fast_period + "期")} 快线由下往上穿过 ${_sgChip(c.slow_period + "期")} 慢线时做多，反之下穿时做空。`;
  }
  if (ct === "price_ema") {
    return `<b>均线顺势过滤</b>：收盘价位于 ${_sgChip("EMA(" + c.period + ")")} 上方时只允许做多，下方时只允许做空。`;
  }
  if (ct === "rsi") {
    return `<b>RSI 超买超卖</b>：${_sgChip(c.period + "期 RSI")} 跌到 ${_sgChip("≤ " + c.oversold)}（超卖）时抄底做多；涨到 ${_sgChip("≥ " + c.overbought)}（超买）时做空。`;
  }
  if (ct === "bollinger") {
    if (c.mode === "breakout") {
      return `<b>布林带突破</b>：价格向上突破 ${_sgChip(c.period + "期 / " + c.std_mult + "倍标准差")} 上轨追多，跌破下轨追空。`;
    }
    return `<b>布林带均值回归</b>：价格触及 ${_sgChip(c.period + "期 / " + c.std_mult + "倍标准差")} 下轨接多，触及上轨接空。`;
  }
  if (ct === "donchian") {
    return `<b>唐奇安通道突破</b>：收盘价创近 ${_sgChip(c.period + "根")} K线新高时追多，创近 ${_sgChip(c.period + "根")} 新低时追空。`;
  }
  if (ct === "er_filter") {
    if (c.mode === "range") {
      return `<b>震荡效率过滤</b>：近 ${_sgChip(c.period + "根")} K线效率比 ${_sgChip("ER ≤ " + c.threshold)}（确认横盘震荡）才允许入场，避开单边暴走。`;
    }
    return `<b>趋势效率过滤</b>：近 ${_sgChip(c.period + "根")} K线效率比 ${_sgChip("ER ≥ " + c.threshold)}（确认趋势流畅、不是乱震荡）才允许开仓。`;
  }
  if (ct === "htf_ema_regime") {
    return `<b>大周期宏观趋势过滤</b>：只看已收盘的 ${_sgChip(c.htf_tf || "1D")} K线 ${_sgChip("EMA(" + c.fast_period + "/" + c.slow_period + ")")}——大周期多头时只准做多，空头时只准做空，绝不逆大势。`;
  }
  if (ct === "neural_momentum") {
    const modeTxt = c.entry_mode === "pullback_resume"
      ? `并支持<b>顺大势回调再上车</b>（止损后大方向没变，小周期回调拐头可二次进场）`
      : `在综合得分跨过 ${_sgChip("±" + (c.deadband ?? 1))} 阈值时触发`;
    const mtfTxt = c.use_mtf !== false ? `并融合 ${_sgChip(c.htf_tf || "1D")} 高周期得分（严格无重绘）` : "仅看当前周期";
    return `<b>神经动量综合评分</b>：把均线交叉（权重 ${_sgChip(c.w_cross)}）、趋势强弱（权重 ${_sgChip(c.w_trend)}）、价格加速（权重 ${_sgChip(c.w_accel)}）按 ${_sgChip(c.short_len + "/" + c.long_len)} EMA 加权平滑，${mtfTxt}，${modeTxt}。`;
  }
  if (ct === "fractal_alligator") {
    const strictMap = {
      high: "碎形顶点必须同时突破鳄鱼唇线、齿线和颚线三线之上/之下",
      medium: "碎形顶点须位于鳄鱼齿线之外",
      no: "不限制鳄鱼线位置",
    };
    const sDesc = strictMap[c.strict_fractal || "high"] || strictMap.high;
    const trigDesc = c.fractal_trigger === "high_low" ? "盘中高低点穿透即触发" : "K线收盘确认突破后触发";
    const mouthDesc = c.require_mouth_open ? "、且要求鳄鱼三线同向开口" : "";
    const mvl = Number(c.min_vol_level ?? 40);
    const volDesc = mvl > 0 ? `、并搭配近 ${_sgChip((c.vol_lookback ?? 141) + "根")} 均量 ${_sgChip("放量阈值 ≥ " + mvl)}` : "";
    return `<b>鳄鱼碎形突破</b>：先等 5 根 K 线确认高/低碎形（${sDesc}），每个有效碎形<b>只消费一次</b>避免反复假突破，在${trigDesc}${mouthDesc}${volDesc}时入场。`;
  }
  return `条件：${escHtml(ct)}`;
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
  const lev = (cfgPod && cfgPod.leverage) || (ovPod && ovPod.leverage) || null;
  const dllPct = cfgPod && cfgPod.daily_loss_limit_pct !== undefined
    ? cfgPod.daily_loss_limit_pct
    : null;
  const userNote = spec && spec.description ? String(spec.description).trim() : "";

  if (strategyId === "perp_atr_trend") {
    const dc = params.donchian_period ?? 25;
    const er = params.er_threshold ?? 0.28;
    const emaP = params.regime_ema_period ?? 100;
    const sl = params.stop_atr_mult ?? 2.5;
    const tr = params.trail_atr_mult ?? 3.0;
    const risk = Number(params.risk_per_trade ?? 0.012) * 100;
    const maxLev = params.max_leverage ?? 1.5;
    return {
      title: "Strategy A — ATR 趋势突破",
      badge: `${tf} · 趋势跟踪`,
      overview: "经典的「海龟突破 + 震荡过滤」趋势策略。专抓大涨大跌的单边行情，横盘期尽量空仓观望。",
      userNote,
      entries: [
        `<b>创新高/新低突破</b>：收盘价突破过去 ${_sgChip(dc + "根")} K线高点做多，跌破低点做空。`,
        `<b>顺大势过滤</b>：必须在 ${_sgChip("EMA(" + emaP + ")")} 上方才做多、下方才做空，避免逆势接飞刀。`,
        `<b>防震荡过滤</b>：市场效率比需达到 ${_sgChip("ER ≥ " + er)} 才开仓，过滤掉上下扫盘的垃圾行情。`,
      ],
      exits: [
        `<b>初始保护止损</b>：开仓即按反方向 ${_sgChip(sl + "倍 ATR")} 设硬止损，控制单笔最大亏损。`,
        `<b>吊灯移动止盈</b>：不设固定止盈上限，价格顺方向走时，止损线贴着最高/最低价 ${_sgChip(tr + "倍 ATR")} 向上/下移动，直到趋势结束才平仓。`,
        dllPct !== null ? `<b>日亏损熔断</b>：本仓单日亏损达到 ${_sgChip((dllPct * 100).toFixed(0) + "%")} 自动平仓并暂停当日交易。` : null,
      ].filter(Boolean),
      sizing: `按止损距离反推下单量：若被打止损，最多亏本仓本金的 ${_sgChip(risk.toFixed(1) + "%")}；同时开仓名义价值不超过本金的 ${_sgChip(maxLev + "倍")}。`,
      tips: "趋势策略胜率通常在 30%~40% 左右，靠「小亏大赚」取胜。横盘期可能连续出现 2~4 次小止损，属于正常磨损，建议耐心拿住突破单。",
    };
  }

  if (strategyId === "perp_candle_flip") {
    const tp = Number(params.tp_roi_pct ?? 0.10) * 100;
    const sl = Number(params.sl_roi_pct ?? 0.15) * 100;
    const mf = Number(params.margin_fraction ?? 0.35) * 100;
    const emaP = Number(params.ema_period ?? 200);
    const bodyAtr = params.min_body_atr ?? 0.5;
    const engulf = params.require_engulfing !== false;
    return {
      title: "Strategy B — 顺势首根翻转",
      badge: `${tf} · 短线反转`,
      overview: "抓短线「连跌/连涨后突然出现大实体反向 K线」的爆发起点，快进快出。",
      userNote,
      entries: [
        emaP > 0 ? `<b>顺大均线方向</b>：只在 ${_sgChip("EMA(" + emaP + ")")} 上方做多、下方做空。` : `<b>无均线限制</b>：多空双向捕捉翻转信号。`,
        `<b>首根强势翻转</b>：连续 ${_sgChip((params.min_streak ?? 1) + "根")} 反向 K线后，出现实体大于 ${_sgChip(bodyAtr + "倍 ATR")} 的反向大 K线${engulf ? "且吞没前一根实体" : ""}时立即入场。`,
      ],
      exits: [
        `<b>固定 ROI 止盈</b>：保证金盈利达到 ${_sgChip("+" + tp.toFixed(0) + "%")} 立即全部止盈落袋。`,
        `<b>固定 ROI 止损</b>：保证金亏损达到 ${_sgChip("-" + sl.toFixed(0) + "%")} 立即砍仓离场。`,
        dllPct !== null ? `<b>日亏损熔断</b>：本仓单日亏损达到 ${_sgChip((dllPct * 100).toFixed(0) + "%")} 自动熔断停机。` : null,
      ].filter(Boolean),
      sizing: `每次开仓固定动用本仓权益的 ${_sgChip(mf.toFixed(0) + "%")} 作为保证金${lev ? `（当前逐仓 ${_sgChip(lev + "x")}）` : ""}。`,
      tips: "短线高频翻转策略对交易手续费比较敏感，建议只跑流动性好的主流币，并配合日亏损熔断防止极端插针连续止损。",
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
    const dirDesc = dirMode === "long_only"
      ? "固定仅做多网格（低买高卖）"
      : (dirMode === "short_only" ? "固定仅做空网格（高卖低买）" : `顺 ${_sgChip("EMA(" + emaP + ")")} 自动决定做多网或做空网`);
    const erP = params.er_pause_threshold ?? d.er_pause_threshold ?? 0.35;
    const maxLev = params.max_leverage ?? d.max_leverage ?? 1.5;
    const stopExtra = params.stop_extra_levels ?? d.stop_extra_levels ?? 1.5;
    return {
      title: (spec && spec.name) || "顺势动态 ATR 网格",
      badge: `${tf} · 震荡网格`,
      overview: `在震荡区间里分 ${_sgChip(lv + "层")} 自动低吸高抛赚取差价，且全程使用 Post-Only Maker 挂单吃低手续费。`,
      userNote,
      entries: [
        `<b>方向机制</b>：${dirDesc}。`,
        `<b>网格密度</b>：共铺设 ${_sgChip(lv + "层")} 等比网格，${stepDesc}。`,
        erP < 0.999 ? `<b>单边行情暂停保护</b>：当趋势过强（${_sgChip("ER ≥ " + erP)}）时自动暂停补单，防止单边暴跌/暴涨越套越深。` : `<b>未启用 ER 暂停</b>：全天候按网格间距挂单。`,
      ],
      exits: [
        `<b>每格自动止盈</b>：任意一层挂单成交后，自动在相邻下一格挂出反向止盈单，每来回波动一格收割一次利润。`,
        `<b>破位止损</b>：价格跌破/冲破最后一层网格再外延 ${_sgChip(stopExtra + "格")} 时触发全网止损并重置。`,
        dllPct !== null ? `<b>日亏损熔断</b>：单日亏损达到 ${_sgChip((dllPct * 100).toFixed(0) + "%")} 自动平仓停网。` : null,
      ].filter(Boolean),
      sizing: `把总资金均分到 ${_sgChip(lv + "层")} 网格中，全部格位打满时名义杠杆最高不超过 ${_sgChip(maxLev + "倍")}。`,
      tips: "网格策略最怕遇到「无回调的极端单边行情」。建议保持较宽的 ATR 格距和适中的杠杆上限（1.0~1.5x），给网格留足抗插针空间。",
    };
  }

  // Custom TPSL (including Neural Momentum V2d/V2c and user-created block strategies)
  if (spec && spec.engine_type === "custom_tpsl") {
    const d = spec.definition || {};
    const dirMap = { both: "多空双向（上涨能做多、下跌能做空）", long_only: "仅做多（只买涨）", short_only: "仅做空（只买跌）" };
    const conds = Array.isArray(d.conditions) ? d.conditions : [];
    const entries = conds.length
      ? conds.map(_translateCustomCondition)
      : ["按当前预设技术条件信号触发开仓。"];
    if (conds.length > 1) {
      entries.unshift(`需<b>同时满足以下 ${conds.length} 个条件</b>才会开仓（方向：${dirMap[d.direction] || "多空双向"}）：`);
    } else {
      entries.unshift(`交易方向为<b>${dirMap[d.direction] || "多空双向"}</b>：`);
    }

    const exits = [];
    if (d.sl_mode === "atr") exits.push(`<b>初始止损</b>：开仓后向反方向波动 ${_sgChip(d.sl_value + "倍 ATR")} 立即止损保护。`);
    else if (d.sl_mode === "price_pct") exits.push(`<b>初始止损</b>：价格反向波动 ${_sgChip(d.sl_value + "%")} 立即止损。`);
    else exits.push(`<b>初始止损</b>：保证金亏损达到 ${_sgChip(d.sl_value + "%")} 立即止损。`);

    if (d.tp_mode === "atr_trail") {
      exits.push(`<b>吊灯移动止盈</b>：不设死上限，让盈利尽量奔跑；止损线贴着持仓期间最有利价格 ${_sgChip((d.trail_atr_mult ?? 2.5) + "倍 ATR")} 跟随移动，回吐超过该距离就止盈离场。`);
    } else if (d.tp_mode === "bb_mid") {
      exits.push(`<b>布林中轨止盈</b>：价格回归到布林带中轨附近时全部平仓落袋。`);
    } else {
      const unit = d.tp_mode === "rr" ? "倍盈亏比(R)" : (d.tp_mode === "price_pct" ? "%价差" : "%ROI");
      const tiers = Array.isArray(d.tp_tiers) ? d.tp_tiers : [];
      const tierTxt = tiers.map((t, i) => `第${i + 1}档达到 ${_sgChip(t.target + unit)} 平掉 ${_sgChip(t.close_pct + "%")}`).join("；");
      exits.push(`<b>分批止盈</b>：${tierTxt || "按目标分批止盈"}。`);
      if (d.breakeven_after_tp1 && tiers.length > 1) exits.push(`<b>保本保护</b>：第 1 档止盈落袋后，剩余仓位止损自动移至开仓保本价。`);
      if (d.trail_after_tp1) exits.push(`<b>余仓跟踪</b>：第 1 档止盈后剩余仓位开启 ${_sgChip((d.trail_atr_mult ?? 2.5) + "倍 ATR")} 移动止盈。`);
    }
    if (d.exit_on_regime_flip) exits.push(`<b>大周期反转平仓</b>：一旦高周期宏观趋势方向反转，不等打到止损直接先平仓避险。`);
    if (d.reverse_on_signal) exits.push(`<b>反向信号平仓</b>：出现相反开仓信号时直接平掉当前方向持仓。`);
    if (Number(d.max_hold_bars) > 0) exits.push(`<b>时间止损</b>：持仓超过 ${_sgChip(d.max_hold_bars + "根")} K线自动平仓。`);
    if (dllPct !== null) exits.push(`<b>日亏损熔断</b>：本仓单日亏损达 ${_sgChip((dllPct * 100).toFixed(0) + "%")} 自动平仓并暂停当日开新单。`);

    const maxLev = params.max_leverage ?? d.max_leverage ?? 1.5;
    const sizing = d.sizing_mode === "margin_pct"
      ? `每次开仓固定动用本仓权益的 ${_sgChip((Number(d.margin_fraction ?? 0.3) * 100).toFixed(0) + "%")} 作为保证金（名义杠杆上限 ${_sgChip(maxLev + "倍")}）。`
      : `按止损距离自动算仓位：每笔交易若被打止损，最多亏掉本仓本金的 ${_sgChip((Number(d.risk_per_trade ?? 0.012) * 100).toFixed(1) + "%")}；同时实际开仓名义价值最高不超过本金的 ${_sgChip(maxLev + "倍")}（即便逐仓杠杆设得更高，也受此上限保护）。`;

    const isNeural = conds.some((c) => c.type === "neural_momentum");
    const isFractal = conds.some((c) => c.type === "fractal_alligator");
    const isReversion = conds.some((c) => c.type === "rsi" || (c.type === "bollinger" && c.mode !== "breakout"));
    const tips = isFractal
      ? "这是基于「比尔·威廉姆斯鳄鱼线 + 高过滤碎形」的波段突破策略：牛熊双向捕捉趋势启动，每个碎形只突破进场一次、并用放量阈值过滤横盘毛刺；正常胜率在 35%~45%，靠 3.5~4×ATR 移动止盈吃住大波段，建议配合 5% 日亏损熔断。"
      : (isNeural
        ? "这是顺大势的波段趋势策略：正常胜率在 30%~45%，靠吃住大单边波段盈利。建议搭配 5% 日亏损熔断（0.05），遇到几笔小止损不要轻易手动关停。"
        : (isReversion
            ? "这是偏抄底摸顶的回归型策略：震荡市胜率高，但遇到单边暴走容易连续扛单/止损，务必保留硬止损并控制名义杠杆上限。"
            : "实盘前建议先在策略工坊用「试跑历史回测」分别测试牛市（2024）和熊市（2026），确认两个周期都能扛住回撤后再开启实盘/模拟盘。"));

    return {
      title: spec.name.replace(/^\[[^\]]+\]\s*/, ""),
      badge: `${tf} · 自定义策略`,
      overview: userNote || "你在策略工坊自定义的规则化交易策略，回测与实盘使用同一套执行引擎。",
      userNote: "",
      entries,
      exits,
      sizing,
      tips,
    };
  }

  return {
    title: (spec && spec.name) || strategyId,
    badge: tf,
    overview: userNote || (spec && spec.summary) || "量化交易策略。",
    userNote: "",
    entries: ["按已配置策略规则触发入场。"],
    exits: ["按止损/止盈与仓位风控规则平仓。"],
    sizing: "按仓位资金与杠杆上限控制下单数量。",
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
  const podTitleSub = podCtx && (podCtx.cfg || podCtx.ov)
    ? `当前仓位：${(podCtx.cfg || podCtx.ov).name} (${podId})`
    : "策略原理与实操建议";

  const bodyHtml = `
    <div class="strat-guide">
      <div class="sg-hero">
        <div class="sg-hero-text">${escHtml(g.overview)}</div>
        ${g.userNote ? `<div class="sg-note">备注：${escHtml(g.userNote)}</div>` : ""}
      </div>
      <div class="sg-section">
        <div class="sg-section-title">1. 什么时候开仓？</div>
        <ul class="sg-list">${g.entries.map((li) => `<li>${li}</li>`).join("")}</ul>
      </div>
      <div class="sg-section">
        <div class="sg-section-title">2. 什么时候平仓 / 怎么止损止盈？</div>
        <ul class="sg-list">${g.exits.map((li) => `<li>${li}</li>`).join("")}</ul>
      </div>
      <div class="sg-section">
        <div class="sg-section-title">3. 每次下多大仓位？</div>
        <div class="sg-para">${g.sizing}</div>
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
