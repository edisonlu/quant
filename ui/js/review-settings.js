// No keys in browser storage. Keep only server-supplied masked profiles in memory.
const loadReviewProvider = (() => {
  const provider = $("reviewProvider"), key = $("reviewKey"), model = $("reviewModel");
  const fields = $("reviewFields"), status = $("reviewConfigStatus");
  const enabled = $("reviewEnable"), reload = $("reviewReload");
  let config, seq = 0;
  const picker = $("reviewPicker"), list = $("reviewModelList");
  const choice = $("modelChoice");
  let models = [];
  function expand(open) {
    picker.hidden = !open;
    choice.setAttribute("aria-expanded",String(open));
  }
  function caption(node, item) {
    const raw = item.label || item.id;
    const match = provider.value === "deepseek" && raw.match(/^(DeepSeek-.+)-(\d{4})$/);
    node.textContent = match ? match[1] : raw || "选择模型";
    if (match) {
      const badge = document.createElement("span");
      badge.className = "model-build";
      badge.textContent = match[2];
      node.append(badge);
    }
    node.title = item.id;
  }
  function draw() {
    const current = model.value.trim();
    const fallback = provider.value === "deepseek" ?
      ({"deepseek-flash":"DeepSeek Flash","deepseek-v4-pro":"DeepSeek-V4-Pro"})[current] : "";
    const items = models.slice();
    if (current && !items.some(m => m.id === current))
      items.unshift({id:current,label:typeof fallback==="string"?fallback:""});
    caption(choice,items.find(m=>m.id===current) || {id:""});
    $("modelSource").textContent = provider.value==="deepseek" ? "DeepSeek API" : provider.selectedOptions[0].textContent;
    list.replaceChildren();
    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      caption(btn,item);
      btn.setAttribute("aria-pressed",String(item.id===current));
      btn.addEventListener("click",()=>{
        model.value = item.id;
        model.hidden = true;
        expand(false);
        draw();
        choice.focus();
        status.textContent = "已选择，保存后生效。";
      });
      list.append(btn);
    }
  }
  function resetList() {
    models = [];
    expand(false);
    draw();
    status.textContent = "";
  }
  function showModels(data) {
    models = data.models;
    draw();
    expand(models.length>0);
    status.textContent = (data.partial ? "部分结果 · " : "")+"获取到 "+models.length+" 个模型，当前配置未变。";
    if (models.length && !models.some(m=>m.id===model.value.trim()))
      status.textContent += "当前输入未在列表中，请核对后保存。";
  }
  function showProfile(preserve = false) {
    const id = provider.value, p = config.profiles[id];
    key.value = "";
    key.placeholder = p.mask ? p.mask + " · 留空保留" :
      p.source === "environment" ? "服务器已配置 · 留空保留" : "输入 API Key";
    model.value = p.model;
    model.hidden = true;
    if (!preserve) models = [];
    expand(false);
    draw();
    enabled.checked = config.enabled && config.provider === id;
    $("reviewRemove").hidden = !p.mask;
    $("reviewQwen").hidden = id !== "qwen";
    $("reviewWorkspace").value = p.workspace || "";
    $("reviewRegion").value = p.region || "ap-southeast-1";
    $("reviewHint").textContent = id === "deepseek"
      ? "刷新可查看官方版本。Flash 会跟随官方更新。"
      : id === "compatible"
      ? "兼容服务地址由服务器预设。请使用该服务专属密钥。"
      : "密钥分服务加密保存。保存当前服务会切换全局选择，未勾选启用时将暂停审核。";
    status.textContent = "";
  }
  async function send(action) {
    const user = state.currentUser;
    if (user?.role !== "admin") return;
    const id = ++seq, test = action === "test", clear = action === "clear", discover = action === "list";
    if (discover) expand(false);
    const options = { cache:"no-store" };
    if (action) {
      options.method = test || discover ? "POST" : "PUT";
      options.body = JSON.stringify({provider:provider.value,model:model.value.trim(),
        key:clear?"":key.value.trim(),enabled:!clear && enabled.checked,clear,
        workspace:$("reviewWorkspace").value.trim(),region:$("reviewRegion").value,
        revision:config.revision});
    } else key.value = "";
    fields.disabled = true;
    reload.hidden = true;
    status.textContent = discover ? "正在获取模型列表…" : test ? "正在验证模型响应…" : action ? "保存中…" : "读取中…";
    try {
      const data = await apiFetch("/api/admin/d5-models"+(discover?"/list":test?"/test":""),options);
      if (seq!==id || state.currentUser?.id!==user.id) return;
      if (discover) {
        showModels(data);
      } else if (test) {
        status.textContent = "连接和响应格式验证成功。测试未保存配置。";
      } else {
        config = data;
        provider.value = config.profiles[config.provider] ? config.provider : "openai";
        $("reviewCurrent").textContent = config.enabled ? "已启用 · "+provider.selectedOptions[0].textContent : "审核已关闭";
        showProfile(action==="save");
        status.textContent = clear ? "已删除网页保存的密钥。" : action ? "已保存，等待分析进程刷新。" : "";
      }
      fields.disabled = false;
    } catch (err) {
      if (seq!==id || state.currentUser?.id!==user.id) return;
      fields.disabled = !action;
      status.textContent = err.message;
      reload.hidden = false;
    }
  }
  provider.addEventListener("change",()=>showProfile());
  for (const el of [key,$("reviewWorkspace"),$("reviewRegion")]) el.addEventListener("input",resetList);
  $("reviewRefreshModels").addEventListener("click",()=>send("list"));
  choice.addEventListener("click",()=>expand(picker.hidden));
  $("manualModel").addEventListener("click",()=>{
    expand(false);
    model.hidden = false;
    model.focus();
    model.select();
  });
  model.addEventListener("input",()=>{draw();status.textContent="";});
  $("reviewSettings").addEventListener("keydown",e=>{
    if (e.key==="Escape" && !picker.hidden) { expand(false); choice.focus(); }
  });
  document.addEventListener("click",e=>{
    if (!picker.hidden && !picker.contains(e.target) && !choice.contains(e.target) && !$("reviewRefreshModels").contains(e.target)) expand(false);
  });
  $("reviewProviderForm").addEventListener("submit", e => { e.preventDefault(); send("save"); });
  $("reviewTest").addEventListener("click",()=>send("test"));
  $("reviewRemove").addEventListener("click",()=> {
    if (confirm("删除当前服务的网页密钥？如果正在使用，将同时关闭审核。")) send("clear");
  });
  reload.addEventListener("click",()=>send());
  return () => send();
})();
