// Credentials
async function loadCredentials() {
  const creds = await apiFetch("/api/credentials");
  const badge = $("credBadge");
  const mask = $("credMaskLabel");
  if (creds.all_configured) {
    badge.className = "badge badge-ok";
    badge.textContent = `密钥已就绪 (${creds.api_key_masked})`;
    mask.textContent = `已保存: ${creds.api_key_masked}`;
  } else {
    badge.className = "badge badge-miss";
    badge.textContent = "密钥未配置";
    mask.textContent = "未配置个人密钥";
  }
  $("inProxy").value = creds.proxy_url || "";
  if ($("inAllowedCoins")) $("inAllowedCoins").value = creds.allowed_coins_text || "";
}

$("btnSaveCreds").addEventListener("click", async () => {
  const banner = $("credBanner");
  try {
    const res = await apiFetch("/api/credentials", {
      method: "POST",
      body: JSON.stringify({
        api_key: $("inApiKey").value || null,
        api_secret: $("inApiSecret").value || null,
        api_passphrase: $("inPassphrase").value || null,
        proxy_url: $("inProxy").value,
        allowed_coins: $("inAllowedCoins") ? $("inAllowedCoins").value : null,
      }),
    });
    $("inApiKey").value = "";
    $("inApiSecret").value = "";
    $("inPassphrase").value = "";
    banner.className = "status-banner show ok";
    banner.textContent = res.all_configured
      ? `个人 OKX 密钥已保存 (${res.api_key_masked})，仅对当前账号生效。`
      : "已更新部分配置；仍需补齐 API Key / Secret / Passphrase 才能启动模拟盘。";
    await loadCredentials();
    if (typeof loadOkxCapabilities === "function") await loadOkxCapabilities(true);
  } catch (err) {
    banner.className = "status-banner show err";
    banner.textContent = `保存失败: ${err.message}`;
  }
});

function fmtIsoTimeShort(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function setAdmBanner(kind, msg) {
  const b = $("admUserBanner");
  if (!b) return;
  b.className = msg ? `status-banner show ${kind}` : "status-banner";
  b.textContent = msg || "";
}

async function loadReviewProvider(save = false) {
  const select = $("reviewProvider");
  const button = $("reviewProviderForm").querySelector("button");
  const status = $("reviewConfigStatus");
  select.disabled = button.disabled = true;
  try {
    const data = await apiFetch("/api/admin/d5-provider", save ?
      {method:"PUT",body:JSON.stringify({provider:select.value})} : {cache:"no-store"});
    select.value = data.provider;
    select.disabled = button.disabled = false;
    status.textContent = save ? "已保存。分析进程下次刷新时读取，状态见交易总台。" : "";
  } catch (err) {
    status.textContent = err.message;
  }
}
$("reviewSettings").addEventListener("toggle", e => {
  if (e.target.open) loadReviewProvider();
});
$("reviewProviderForm").addEventListener("submit", e => {
  e.preventDefault();
  loadReviewProvider(true);
});

async function loadAdminUsers() {
  if (!state.currentUser || state.currentUser.role !== "admin") return;
  const body = $("adminUsersBody");
  if (!body) return;
  const data = await apiFetch("/api/admin/users");
  const users = data.users || [];
  if ($("adminUsersCount")) $("adminUsersCount").textContent = `${users.length} 位用户`;
  const myId = state.currentUser.id;
  body.innerHTML = users
    .map((u) => {
      const isSelf = u.id === myId;
      const isLegacy = Boolean(u.is_legacy_owner);
      const rolePill = `<span class="user-pill ${u.role === "admin" ? "admin" : ""}">${u.role === "admin" ? "管理员" : "普通用户"}${isLegacy ? " · 主" : ""}</span>`;
      const activePill = `<span class="user-pill ${u.is_active ? "active" : "disabled"}">${u.is_active ? "正常" : "已禁用"}</span>`;
      const credTxt = u.all_configured ? `<span class="pos tabular">${escHtml(u.api_key_masked || "已配置")}</span>` : `<span class="muted">未配置</span>`;
      const podsTxt = `<span class="tabular">${u.running_pod_count || 0} / ${u.pod_count || 0}</span>`;
      const nextRole = u.role === "admin" ? "user" : "admin";
      const roleBtnTxt = u.role === "admin" ? "设为普通" : "设为管理";
      const toggleActiveTxt = u.is_active ? "禁用" : "启用";
      return `
        <tr data-uid="${u.id}">
          <td>
            <div style="font-weight:600;">${escHtml(u.display_name || u.username)}${isSelf ? ' <span class="muted" style="font-size:11px;">(当前)</span>' : ""}</div>
            <div class="muted tabular" style="font-size:11px;">@${escHtml(u.username)} · #${u.id}</div>
          </td>
          <td>${rolePill}</td>
          <td>${activePill}</td>
          <td>${credTxt}</td>
          <td>${podsTxt}</td>
          <td class="muted tabular" style="font-size:11.5px;">${fmtIsoTimeShort(u.last_login_at)}</td>
          <td>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button class="btn btn-sm adm-reset-pw" data-uid="${u.id}" data-uname="${escHtml(u.username)}">改密</button>
              <button class="btn btn-sm adm-toggle-active" data-uid="${u.id}" data-active="${u.is_active ? 1 : 0}" data-running="${u.running_pod_count || 0}" ${isSelf ? "disabled" : ""}>${toggleActiveTxt}</button>
              <button class="btn btn-sm adm-toggle-role" data-uid="${u.id}" data-next-role="${nextRole}" ${(isSelf || isLegacy) ? "disabled" : ""}>${roleBtnTxt}</button>
              <button class="btn btn-danger btn-sm adm-del-user" data-uid="${u.id}" data-uname="${escHtml(u.username)}" ${(isSelf || isLegacy || (u.running_pod_count || 0) > 0) ? "disabled" : ""}>删除</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

if ($("changePassForm")) {
  $("changePassForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const banner = $("cpBanner");
    const curPw = $("cpCurrentPass").value;
    const newPw = $("cpNewPass").value;
    const cfmPw = $("cpConfirmPass").value;
    if (newPw !== cfmPw) {
      banner.className = "status-banner show err";
      banner.textContent = "两次输入的新密码不一致";
      return;
    }
    const btn = $("btnChangePass");
    btn.disabled = true;
    try {
      const res = await apiFetch("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password: curPw, new_password: newPw }),
      });
      $("cpCurrentPass").value = "";
      $("cpNewPass").value = "";
      $("cpConfirmPass").value = "";
      banner.className = "status-banner show ok";
      banner.textContent = res.message || "登录密码已更新";
    } catch (err) {
      banner.className = "status-banner show err";
      banner.textContent = `修改失败: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
}

if ($("btnRefreshUsers")) {
  $("btnRefreshUsers").addEventListener("click", () => {
    loadAdminUsers().catch((err) => setAdmBanner("err", err.message));
  });
}

if ($("adminCreateUserForm")) {
  $("adminCreateUserForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("btnAdmCreateUser");
    btn.disabled = true;
    setAdmBanner("", "");
    try {
      await apiFetch("/api/admin/users", {
        method: "POST",
        body: JSON.stringify({
          username: $("admNewUser").value.trim(),
          display_name: $("admNewDisplay").value.trim(),
          role: $("admNewRole").value,
          password: $("admNewPass").value,
        }),
      });
      $("admNewUser").value = "";
      $("admNewDisplay").value = "";
      $("admNewPass").value = "";
      $("admNewRole").value = "user";
      setAdmBanner("ok", "新用户已创建");
      await loadAdminUsers();
    } catch (err) {
      setAdmBanner("err", `创建失败: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });
}

if ($("adminUsersBody")) {
  $("adminUsersBody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button");
    if (!btn) return;
    const uid = Number(btn.dataset.uid);
    if (!uid) return;
    try {
      if (btn.classList.contains("adm-reset-pw")) {
        const npw = await openPromptModal({
          title: "重置用户密码",
          subtitle: `@${btn.dataset.uname}`,
          label: "新密码（至少 6 位）",
          placeholder: "请输入新密码",
          inputType: "password",
          minLength: 6,
          minLengthMsg: "密码长度至少需要 6 位",
          confirmText: "确认重置",
          tone: "primary",
        });
        if (npw === null) return;
        const res = await apiFetch(`/api/admin/users/${uid}`, {
          method: "PATCH",
          body: JSON.stringify({ password: npw }),
        });
        setAdmBanner("ok", res.warning || `已重置 @${btn.dataset.uname} 的密码`);
      } else if (btn.classList.contains("adm-toggle-active")) {
        const curActive = btn.dataset.active === "1";
        const running = Number(btn.dataset.running || 0);
        if (curActive && running > 0) {
          const ok = await openConfirmModal({
            title: "禁用带仓账号",
            subtitle: `@${btn.dataset.uname || uid}`,
            badge: `${running} 个运行中`,
            badgeTone: "warn",
            message: `该用户当前有 ${running} 个运行中的独立仓，确定禁用账号吗？`,
            detail: "禁用后将阻止其登录工作台，但不会强停后台正在运行的独立仓进程。",
            confirmText: "确认禁用",
            tone: "warn",
          });
          if (!ok) return;
        }
        const res = await apiFetch(`/api/admin/users/${uid}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: !curActive }),
        });
        setAdmBanner(res.warning ? "err" : "ok", res.warning || `已${curActive ? "禁用" : "启用"}该账号`);
      } else if (btn.classList.contains("adm-toggle-role")) {
        const nextRole = btn.dataset.nextRole;
        await apiFetch(`/api/admin/users/${uid}`, {
          method: "PATCH",
          body: JSON.stringify({ role: nextRole }),
        });
        setAdmBanner("ok", `已更新用户角色为 ${nextRole === "admin" ? "管理员" : "普通用户"}`);
      } else if (btn.classList.contains("adm-del-user")) {
        const ok = await openConfirmModal({
          title: "删除用户账号",
          subtitle: `@${btn.dataset.uname}`,
          message: `确定永久删除用户 @${btn.dataset.uname}？`,
          detail: "该操作不可恢复，将移除该用户的账号记录与登录权限。",
          confirmText: "确认删除",
          tone: "danger",
        });
        if (!ok) return;
        await apiFetch(`/api/admin/users/${uid}`, { method: "DELETE" });
        setAdmBanner("ok", `已删除用户 @${btn.dataset.uname}`);
      }
      await loadAdminUsers();
    } catch (err) {
      setAdmBanner("err", err.message);
    }
  });
}
