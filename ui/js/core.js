const state = {
  activeView: "demo",
  deskTab: sessionStorage.getItem("quant_lab_desk_tab") || "fills",
  researchTab: "portfolio",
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
  state.themePref = pref;
  try { localStorage.setItem("quant_lab_theme", pref); } catch (_) {}
  const eff = resolveEffectiveTheme(pref);
  document.documentElement.dataset.theme = eff;
  document.documentElement.style.colorScheme = eff;
  document.querySelectorAll("[data-theme-pref]").forEach((b) => {
    b.classList.toggle("active", b.dataset.themePref === pref);
  });
  const toggleBtn = $("themeToggleBtn");
  if (toggleBtn) {
    toggleBtn.innerHTML = _THEME_ICONS[pref] || _THEME_ICONS.system;
    toggleBtn.title = `切换主题（当前：${_THEME_LABELS[pref] || "跟随系统"}）`;
  }
  if (rerenderCharts) {
    renderPortfolioView();
    renderSensitivityView();
    renderPodsBacktestChartAndTable();
    renderPreviewBacktestChart();
  }
}

if ($("themeToggleBtn")) {
  $("themeToggleBtn").addEventListener("click", () => {
    const order = ["system", "light", "dark"];
    const next = order[(order.indexOf(state.themePref) + 1) % order.length];
    applyTheme(next, true);
    showToast(`界面主题已切换为「${_THEME_LABELS[next]}」`, "info", 1800);
  });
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
  demo: "交易总台",
  pods: "独立仓管理",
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

// Navigation, Hash Routing & Mobile Drawer
const _MORE_DRAWER_VIEWS = new Set(["research", "settings"]);
const _VALID_VIEWS = new Set(["demo", "pods", "strategies", "research", "settings"]);
const _VALID_RESEARCH_TABS = new Set(["portfolio", "sensitivity", "compare"]);
const _VALID_DESK_TABS = new Set(["fills", "events", "tickers", "logs"]);

function openDrawer() {
  document.body.classList.add("drawer-open");
}

function closeDrawer() {
  document.body.classList.remove("drawer-open");
}

function parseRouteFromHash() {
  let raw = (window.location.hash || "").replace(/^#\/?/, "").trim().toLowerCase();
  if (!raw) {
    try {
      raw = (sessionStorage.getItem("quant_lab_last_view") || "demo").replace(/^\/?/, "").toLowerCase();
    } catch (_) {
      raw = "demo";
    }
  }
  const parts = raw.split("/").filter(Boolean);
  const seg = parts[0] || "demo";
  const sub = parts[1] || "";
  if (seg === "desk" || seg === "demo") return { view: "demo", researchTab: null };
  if (seg === "portfolio" || seg === "sensitivity" || seg === "compare") {
    return { view: "research", researchTab: seg };
  }
  if (seg === "research") {
    return { view: "research", researchTab: _VALID_RESEARCH_TABS.has(sub) ? sub : "portfolio" };
  }
  if (_VALID_VIEWS.has(seg)) return { view: seg, researchTab: null };
  return { view: "demo", researchTab: null };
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
  if (clean === "logs" && typeof refreshLogs === "function") {
    refreshLogs().catch(() => {});
  }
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
  if (!_VALID_VIEWS.has(targetView)) targetView = "demo";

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
    else renderPodsBacktestChartAndTable();
  }
  if (targetView === "strategies" && state.workbenchStarted) {
    loadCustomStrategies().catch(() => {});
    setTimeout(() => renderPreviewBacktestChart(), 50);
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
  const subEl = $("qlModalSub");
  const bodyEl = $("qlModalBody");
  const errEl = $("qlModalError");
  const closeBtn = $("qlModalClose");
  const cancelBtn = $("qlModalCancel");
  const confirmBtn = $("qlModalConfirm");
  if (!backdrop || !titleEl || !bodyEl || !cancelBtn || !confirmBtn) {
    return Promise.resolve({ confirmed: false, value: null });
  }

  const prevOverflow = document.body.style.overflow;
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
      document.body.style.overflow = prevOverflow;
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
    document.body.style.overflow = "hidden";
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
  const subtitle = `${podInfo.name || podInfo.pod_id || "独立仓"}${coin ? ` · ${coin}-USDT-SWAP` : ""}`;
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
  const scopeNote = `仅按本仓账本数量向 OKX 市价平仓并停止该仓进程，不影响同币种其他独立仓。${isGrid ? "将同步撤销本仓未成交挂单。" : ""}`;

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
