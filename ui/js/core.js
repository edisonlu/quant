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
