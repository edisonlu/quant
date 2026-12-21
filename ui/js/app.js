async function _runPollingTick(forceFills = false) {
  if (document.hidden || state.deskRefreshing) return;
  state.deskRefreshing = true;
  try {
    if (state.activeView === "desk" && !document.hidden) refreshPositionCheck();
    const st = await refreshDemoStatus();
    if (state.activeView === "desk") {
      await refreshDeskOverview();
      state.deskTickCount = (state.deskTickCount || 0) + 1;
      const onFirstPage = Number(state.fillsFilter.page || 1) === 1;
      const fillTotalChanged = state.latestOverviewFillTotal !== null
        && state.latestOverviewFillTotal !== state.lastSyncedFillsTotal;
      if (onFirstPage && (forceFills || fillTotalChanged || state.deskTickCount % 10 === 0)) {
        await refreshDeskFills();
      }
    }
    const diag = $("settingsDiagPanel");
    if (state.activeView === "settings" && diag && diag.open && st && st.running) {
      await refreshLogs();
    }
  } catch (_) {
  } finally {
    state.deskRefreshing = false;
  }
}

function startPollingLoop() {
  if (!state.visibilityBound) {
    state.visibilityBound = true;
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.workbenchStarted) {
        _runPollingTick(true);
      }
    });
  }
  if (state.logTimer) return;
  state.logTimer = setInterval(() => {
    _runPollingTick(false);
  }, 3000);
}

async function startWorkbench() {
  if (!state.countdownTimer) {
    updateFourHourCountdown();
    state.countdownTimer = setInterval(updateFourHourCountdown, 1000);
  }
  await Promise.all([loadCredentials(), loadOkxCapabilities(), refreshDemoStatus(), loadPods(), refreshDeskOverview(), refreshDeskFills()]);
  state.backtestData = await apiFetch("/api/backtest/data");
  renderPortfolioView();
  renderSensitivityView();
  renderCompareView();
  const initialRoute = parseRouteFromHash();
  if (typeof syncDeskCurveSlot === "function") syncDeskCurveSlot();
  switchDeskTab(state.deskTab);
  switchView(initialRoute.view, { researchTab: initialRoute.researchTab, archiveTab: initialRoute.archiveTab, stratTab: initialRoute.stratTab, aiTab: initialRoute.aiTab });
  state.workbenchStarted = true;
  startPollingLoop();

  if (!state.resizeBound) {
    state.resizeBound = true;
    let _resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(_resizeTimer);
      _resizeTimer = setTimeout(() => {
        if (typeof syncDeskCurveSlot === "function") syncDeskCurveSlot();
        Object.values(state.charts).forEach((ch) => ch && ch.resize());
        const nowMob = isMobileViewport();
        if (nowMob !== state.lastIsMobile) {
          state.lastIsMobile = nowMob;
          renderPortfolioView();
          renderSensitivityView();
          renderPodsBacktestChartAndTable();
        }
      }, 120);
    });
  }
}

document.querySelectorAll("#authModeSeg [data-auth-mode]").forEach((btn) => {
  btn.addEventListener("click", () => setAuthMode(btn.dataset.authMode));
});

async function completeAuthEntry(user) {
  resetUserSessionState();
  updateCurrentUserUI(user);
  hideAuthGate();
  if ($("btnLogout")) $("btnLogout").style.display = "inline-block";
  if (!state.workbenchStarted) {
    await startWorkbench();
  } else {
    await Promise.all([
      loadCredentials(),
      refreshDemoStatus(),
      loadPods(),
      refreshDeskOverview(),
      refreshDeskFills(),
    ]);
    const r = parseRouteFromHash();
    switchDeskTab(state.deskTab);
    switchView(r.view, { researchTab: r.researchTab });
    startPollingLoop();
  }
}

if ($("authLoginForm")) {
  $("authLoginForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("btnAuthLogin");
    const errEl = $("authError");
    btn.disabled = true;
    btn.textContent = "登录中...";
    if (errEl) {
      errEl.className = "status-banner err";
      errEl.textContent = "";
    }
    try {
      const res = await apiFetch("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          username: $("authUser").value.trim(),
          password: $("authPass").value,
        }),
      });
      $("authPass").value = "";
      await completeAuthEntry(res.user || { username: res.username, role: "user" });
    } catch (err) {
      if (errEl) {
        errEl.className = "status-banner show err";
        errEl.textContent = err.message;
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "登录工作台";
    }
  });
}

if ($("authRegisterForm")) {
  $("authRegisterForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("btnAuthRegister");
    const errEl = $("regError");
    const pw = $("regPass").value;
    const pwc = $("regPassConfirm").value;
    if (pw !== pwc) {
      if (errEl) {
        errEl.className = "status-banner show err";
        errEl.textContent = "两次输入的密码不一致";
      }
      return;
    }
    btn.disabled = true;
    btn.textContent = "注册中...";
    if (errEl) {
      errEl.className = "status-banner err";
      errEl.textContent = "";
    }
    try {
      const res = await apiFetch("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          username: $("regUser").value.trim(),
          display_name: $("regDisplayName").value.trim(),
          password: pw,
        }),
      });
      $("regPass").value = "";
      $("regPassConfirm").value = "";
      $("regDisplayName").value = "";
      await completeAuthEntry(res.user || { username: res.username, role: "user" });
    } catch (err) {
      if (errEl) {
        errEl.className = "status-banner show err";
        errEl.textContent = err.message;
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "注册并登录";
    }
  });
}

if ($("btnLogout")) {
  $("btnLogout").addEventListener("click", async () => {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch (_) {}
    closeDrawer();
    showAuthGate("", "login", "");
  });
}

async function init() {
  const auth = await apiFetch("/api/auth/status");
  state.authEnabled = Boolean(auth.auth_enabled);
  state.hasUsers = auth.has_users !== false;
  if ($("btnLogout")) {
    $("btnLogout").style.display = state.authEnabled ? "inline-block" : "none";
  }
  if (state.authEnabled && !auth.authenticated) {
    if (!state.hasUsers) {
      showAuthGate("", "register", "首次使用：注册的第一个账号将自动成为管理员并接管本地配置。");
    } else {
      showAuthGate("", "login", "");
    }
    return;
  }
  updateCurrentUserUI(auth.user || (auth.username ? { username: auth.username, role: "user" } : null));
  hideAuthGate();
  await startWorkbench();
}

init().catch((err) => {
  if ($("logTerminal")) $("logTerminal").textContent = `初始化异常: ${err.message}`;
});
