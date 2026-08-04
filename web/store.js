/* 入库库页面：小条目 / 卡片双视图 */
/* 公共工具来自 /shared/utils.js：$ escapeHtml formatLatency latencyClass maskKey copyText checkServer */
const PAGE_SIZE = 24;

const MODE_LABELS = {
  openai_chat: "OpenAI Chat",
  openai_responses: "Responses",
  xai_chat: "xAI/Grok",
  anthropic_messages: "Anthropic",
};

let pool = "active";
let viewMode = localStorage.getItem("store_view") || "list"; // list | card
let page = 1;
let pages = 1;
let total = 0;
let activeTotal = 0;
let offlineTotal = 0;
let items = [];
let liveMap = {};
let selected = new Set();
let running = false;
let activeStat = ""; // total|page|ok|fail|sel
let chatItemId = null;
let chatSending = false;
const chatSessions = {}; // id -> {messages:[]}

function modeLabel(m) {
  return MODE_LABELS[m] || m || "-";
}

async function checkServer() {
  try {
    const j = await apiJson("/api/ping");
    if (!j.ok) throw new Error("bad");
    $("serverDot").className = "dot";
    $("serverText").textContent = `后端 ${j.version || ""} · 活跃 ${j.active_total ?? "-"} / 离线 ${j.offline_total ?? "-"}`;
    return true;
  } catch {
    $("serverDot").className = "dot off";
    $("serverText").textContent = "未连接 · 请启动服务";
    return false;
  }
}

function statusOfLive(data, it) {
  if (data?._running) return "running";
  if (data?.chat_ok) return "pass";
  if (data?.fail_reason === "no_quota") return "no_quota";
  if (data && data.ok === false) return "fail";
  if (it?.pool === "offline") return "offline";
  if (it?.last_status === "pass") return "pass";
  return "idle";
}

function setView(mode) {
  viewMode = mode === "card" ? "card" : "list";
  localStorage.setItem("store_view", viewMode);
  $("btnViewList").classList.toggle("active", viewMode === "list");
  $("btnViewCard").classList.toggle("active", viewMode === "card");
  $("list").className = viewMode === "card" ? "card-view" : "list-view";
  render();
}

function renderItemList(it) {
  const live = liveMap[it.id];
  const st = statusOfLive(live, it);
  const pill =
    st === "pass" ? "可用" :
    st === "no_quota" ? "无额度" :
    st === "fail" ? "失败" :
    st === "running" ? "测活中" :
    st === "offline" ? "离线" : "库存";
  const mode = (live && live.mode_label) || it.mode_label || modeLabel(it.mode) || "-";
  const model = (live && live.model_used) || it.model_used || "-";
  const ms = live?.chat_latency_ms ?? live?.latency_ms ?? it.latency_ms;
  const checked = selected.has(it.id) ? "checked" : "";
  const disabled = running || live?._running ? "disabled" : "";
  const speed = ms != null && ms !== ""
    ? `<span class="speed ${latencyClass(ms)}">${formatLatency(ms)}</span>`
    : "";
  const msg = live?.message
    ? `<div class="msg ${live.chat_ok ? "ok" : ""}">${escapeHtml(live.message)}</div>`
    : it.last_message
      ? `<div class="msg">${escapeHtml(it.last_message)}</div>`
      : "";

  return `<div class="item ${st}" data-id="${it.id}">
    <input type="checkbox" class="chk" data-sel="${it.id}" ${checked} ${running ? "disabled" : ""} />
    <div class="item-main">
      <div class="item-title">${escapeHtml(it.base_url || "-")}</div>
      <div class="item-meta">
        <span>#${it.id}</span>
        <span>${escapeHtml(it.api_key_preview || maskKey(it.api_key))}</span>
        <span>${escapeHtml(mode)}</span>
        <span>${escapeHtml(model)}</span>
        ${speed}
        <span>${escapeHtml(it.updated_at || "")}</span>
      </div>
      ${msg}
    </div>
    <div class="item-side">
      <span class="pill ${st}">${pill}</span>
      <div class="item-acts">
        <button class="btn btn-ok btn-sm" data-retest="${it.id}" ${disabled}>快测</button>
        <button class="btn btn-primary btn-sm" data-chat="${it.id}" ${disabled}>定义测试</button>
        <button class="btn btn-ghost btn-sm" data-migrate="${it.id}" ${disabled}>${pool === "active" ? "→离线" : "→活跃"}</button>
        <button class="btn btn-ghost btn-sm" data-copy="${it.id}">复制</button>
        <button class="btn btn-ghost btn-sm" data-del="${it.id}" ${disabled}>删</button>
      </div>
    </div>
  </div>`;
}

function renderItemCard(it) {
  const live = liveMap[it.id];
  const st = statusOfLive(live, it);
  const pill =
    st === "pass" ? "可用" :
    st === "no_quota" ? "无额度" :
    st === "fail" ? "失败" :
    st === "running" ? "测活中" :
    st === "offline" ? "离线" : "库存";
  const mode = (live && live.mode_label) || it.mode_label || modeLabel(it.mode) || "-";
  const model = (live && live.model_used) || it.model_used || "-";
  const ms = live?.chat_latency_ms ?? live?.latency_ms ?? it.latency_ms;
  const checked = selected.has(it.id) ? "checked" : "";
  const disabled = running || live?._running ? "disabled" : "";
  const modes = Array.isArray(it.modes_list) ? it.modes_list : [];
  const msg = live?.message
    ? `<div class="msg ${live.chat_ok ? "ok" : ""}">${escapeHtml(live.message)}</div>`
    : it.last_message
      ? `<div class="msg">${escapeHtml(it.last_message)}</div>`
      : "";

  return `<div class="tile ${st}" data-id="${it.id}">
    <div class="tile-top">
      <div class="tile-check">
        <input type="checkbox" class="chk" data-sel="${it.id}" ${checked} ${running ? "disabled" : ""} />
        <span class="pill ${st}">${pill}</span>
      </div>
      ${ms != null && ms !== "" ? `<span class="speed ${latencyClass(ms)}">${formatLatency(ms)}</span>` : ""}
    </div>
    <div class="tile-title">${escapeHtml(it.base_url || "-")}</div>
    <div class="tile-body">
      <div class="line">#${it.id} · ${escapeHtml(it.api_key_preview || maskKey(it.api_key))}</div>
      <div class="line"><span class="tag">${escapeHtml(mode)}</span>${escapeHtml(model)}</div>
      <div class="line">更新 ${escapeHtml(it.updated_at || "-")}</div>
      ${modes.length ? `<div class="line">协议: ${escapeHtml(modes.map(modeLabel).join(", "))}</div>` : ""}
      ${msg}
    </div>
    <div class="tile-acts">
      <button class="btn btn-ok btn-sm" data-retest="${it.id}" ${disabled}>快测</button>
      <button class="btn btn-primary btn-sm" data-chat="${it.id}" ${disabled}>定义测试</button>
      <button class="btn btn-ghost btn-sm" data-migrate="${it.id}" ${disabled}>${pool === "active" ? "迁离线" : "迁活跃"}</button>
      <button class="btn btn-ghost btn-sm" data-copy="${it.id}">复制</button>
      <button class="btn btn-ghost btn-sm" data-del="${it.id}" ${disabled}>删除</button>
    </div>
  </div>`;
}

function render() {
  $("tabActive").classList.toggle("active", pool === "active");
  $("tabOffline").classList.toggle("active", pool === "offline");
  $("tabActive").textContent = `活跃库 (${activeTotal})`;
  $("tabOffline").textContent = `离线库 (${offlineTotal})`;
  $("listTitle").textContent = pool === "active" ? "活跃库" : "离线库";
  $("btnMigrateSelected").textContent =
    pool === "active" ? "勾选 → 迁到离线库" : "勾选 → 迁到活跃库";
  $("btnViewList").classList.toggle("active", viewMode === "list");
  $("btnViewCard").classList.toggle("active", viewMode === "card");
  $("list").className = viewMode === "card" ? "card-view" : "list-view";

  const list = $("list");
  if (!items.length) {
    list.innerHTML = `<div class="empty">${
      pool === "active"
        ? "活跃库为空。请在测活台/账户池把可用结果入库。"
        : "离线库为空。"
    }</div>`;
  } else {
    list.innerHTML = items
      .map((it) => (viewMode === "card" ? renderItemCard(it) : renderItemList(it)))
      .join("");
  }

  $("statTotal").textContent = total;
  $("statPage").textContent = items.length;
  let ok = 0, fail = 0;
  for (const it of items) {
    const st = statusOfLive(liveMap[it.id], it);
    if (st === "pass") ok++;
    if (st === "fail" || st === "no_quota") fail++;
  }
  $("statOk").textContent = ok;
  $("statFail").textContent = fail;
  $("statSel").textContent = selected.size;
  $("pageInfo").textContent = `第 ${page} / ${pages} 页 · 每页 ${PAGE_SIZE} · 共 ${total} 条 · ${viewMode === "card" ? "卡片" : "小条目"}`;

  $("btnPrev").disabled = page <= 1 || running;
  $("btnFirst").disabled = page <= 1 || running;
  $("btnNext").disabled = page >= pages || running;
  $("btnLast").disabled = page >= pages || running;
  $("btnRetestPage").disabled = running || !items.length;
  $("btnRefresh").disabled = running;
  $("btnMigrateSelected").disabled = running || !selected.size;
  if ($("btnDeleteSelected")) $("btnDeleteSelected").disabled = running || !selected.size;
  $("btnEnableProxy").disabled = running || (pool !== "active");
  $("chkAll").checked = items.length > 0 && items.every((it) => selected.has(it.id));

  list.querySelectorAll("[data-sel]").forEach((chk) => {
    chk.addEventListener("change", () => {
      const id = Number(chk.getAttribute("data-sel"));
      if (chk.checked) selected.add(id);
      else selected.delete(id);
      $("statSel").textContent = selected.size;
      $("btnMigrateSelected").disabled = running || !selected.size;
      $("chkAll").checked = items.length > 0 && items.every((it) => selected.has(it.id));
    });
  });
  list.querySelectorAll("[data-retest]").forEach((btn) => {
    btn.addEventListener("click", () => retestOne(Number(btn.getAttribute("data-retest"))));
  });
  list.querySelectorAll("[data-migrate]").forEach((btn) => {
    btn.addEventListener("click", () => migrateOne(Number(btn.getAttribute("data-migrate"))));
  });
  list.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-copy"));
      const it = items.find((x) => x.id === id);
      if (!it) return;
      copyText(`${it.base_url}\t${it.api_key}\t${it.mode || ""}\t${it.model_used || ""}\t${it.latency_ms || ""}`);
      alert("已复制");
    });
  });
  list.querySelectorAll("[data-del]").forEach((btn) => {
    btn.addEventListener("click", () => deleteOne(Number(btn.getAttribute("data-del"))));
  });
  list.querySelectorAll("[data-chat]").forEach((btn) => {
    btn.addEventListener("click", () => openChat(Number(btn.getAttribute("data-chat"))));
  });
}

async function loadPage(p) {
  page = Math.max(1, p || 1);
  $("list").innerHTML = `<div class="empty">加载中…</div>`;
  try {
    const r = await fetch(
      `/api/db/list?page=${page}&page_size=${PAGE_SIZE}&pool=${encodeURIComponent(pool)}`,
      { cache: "no-store" }
    );
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "加载失败");
    items = j.items || [];
    total = j.total || 0;
    pages = j.pages || 1;
    page = j.page || page;
    activeTotal = j.active_total ?? activeTotal;
    offlineTotal = j.offline_total ?? offlineTotal;
    const ids = new Set(items.map((x) => x.id));
    for (const id of [...selected]) if (!ids.has(id)) selected.delete(id);
    for (const k of Object.keys(liveMap)) if (!ids.has(Number(k))) delete liveMap[k];
    render();
  } catch (e) {
    $("list").innerHTML = `<div class="empty">加载失败: ${escapeHtml(e.message || e)}</div>`;
  }
}

async function retestOne(id) {
  const it = items.find((x) => x.id === id);
  if (!it || running) return;
  liveMap[id] = { _running: true };
  render();
  const doModels = $("doModels").checked;
  const doChat = $("doChat").checked;
  const timeout = Math.max(5, Math.min(60, Number($("timeout").value) || 15));
  const prompt = $("prompt").value.trim() || "只回复一个字：好";
  const model = (it.model_used || "").trim();
  try {
    const resp = await fetch("/api/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_url: it.base_url,
        api_key: it.api_key,
        model,
        timeout,
        prompt,
        protocol: it.mode || "",
        skip_models: !doModels,
        skip_chat: !doChat,
        max_models: 3,
      }),
    });
    const data = await resp.json();
    data._running = false;
    liveMap[id] = data;
    try {
      await fetch("/api/db/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: it.base_url,
          api_key: it.api_key,
          pool: data.chat_ok ? "active" : (it.pool || pool),
          mode: it.mode || data.mode || "",
          mode_label: it.mode_label || data.mode_label || "",
          model_used: it.model_used || data.model_used || "",
          modes_list: data.modes_list || undefined,
          models_list: data.models || undefined,
          latency_ms: data.chat_latency_ms || data.latency_ms || 0,
          reply: data.reply || "",
          last_status: data.chat_ok ? "pass" : data.fail_reason || "fail",
          last_message: data.message || "",
        }),
      });
      if (data.chat_ok) {
        it.latency_ms = data.chat_latency_ms || data.latency_ms || it.latency_ms;
        if (!it.model_used && data.model_used) it.model_used = data.model_used;
        if (Array.isArray(data.modes_list)) it.modes_list = data.modes_list;
      }
    } catch { /* ignore */ }
  } catch (e) {
    liveMap[id] = {
      ok: false,
      chat_ok: false,
      message: "请求失败: " + (e.message || e),
      _running: false,
    };
  }
  render();
}

async function retestPage() {
  if (running || !items.length) return;
  if (!(await checkServer())) return alert("后端未连接");
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = "正在测活本页…";
  $("btnRetestPage").textContent = "测活中…";
  render();
  const workers = Math.max(1, Math.min(20, Number($("workers").value) || 6));
  let cursor = 0;
  const ids = items.map((x) => x.id);
  async function worker() {
    while (cursor < ids.length) {
      const id = ids[cursor++];
      await retestOne(id);
    }
  }
  // temporarily allow retestOne during running
  const oldRunning = running;
  // retestOne checks running; bypass by local loop
  async function worker2() {
    while (cursor < ids.length) {
      const id = ids[cursor++];
      const it = items.find((x) => x.id === id);
      if (!it) continue;
      liveMap[id] = { _running: true };
      render();
      try {
        const resp = await fetch("/api/check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            base_url: it.base_url,
            api_key: it.api_key,
            model: (it.model_used || "").trim(),
            timeout: Math.max(5, Math.min(60, Number($("timeout").value) || 15)),
            prompt: $("prompt").value.trim() || "只回复一个字：好",
            protocol: it.mode || "",
            skip_models: !$("doModels").checked,
            skip_chat: !$("doChat").checked,
            max_models: 3,
          }),
        });
        const data = await resp.json();
        data._running = false;
        liveMap[id] = data;
        try {
          await fetch("/api/db/add", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              base_url: it.base_url,
              api_key: it.api_key,
              pool: data.chat_ok ? "active" : (it.pool || pool),
              mode: it.mode || data.mode || "",
              mode_label: it.mode_label || data.mode_label || "",
              model_used: it.model_used || data.model_used || "",
              latency_ms: data.chat_latency_ms || data.latency_ms || 0,
              last_status: data.chat_ok ? "pass" : data.fail_reason || "fail",
              last_message: data.message || "",
              reply: data.reply || "",
            }),
          });
          if (data.chat_ok) {
            it.latency_ms = data.chat_latency_ms || data.latency_ms || it.latency_ms;
          }
        } catch { /* ignore */ }
      } catch (e) {
        liveMap[id] = { ok: false, chat_ok: false, message: String(e.message || e), _running: false };
      }
      render();
    }
  }
  await Promise.all(Array.from({ length: Math.min(workers, ids.length) }, () => worker2()));
  running = false;
  $("btnRetestPage").textContent = "一键测活本页";
  $("serverDot").className = "dot";
  let ok = 0, fail = 0;
  for (const id of ids) {
    const st = statusOfLive(liveMap[id], items.find((x) => x.id === id));
    if (st === "pass") ok++;
    if (st === "fail" || st === "no_quota") fail++;
  }
  $("serverText").textContent = `本页完成 · 可用 ${ok} · 失败 ${fail}`;
  await loadPage(page);
}

async function migrateOne(id) {
  if (running) return;
  const target = pool === "active" ? "offline" : "active";
  if (!confirm(`迁移到${target === "active" ? "活跃库" : "离线库"}？`)) return;
  try {
    const resp = await fetch("/api/db/migrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, pool: target }),
    });
    const data = await resp.json();
    if (!data.ok) return alert(data.message || "迁移失败");
    selected.delete(id);
    delete liveMap[id];
    await loadPage(page);
    checkServer();
  } catch (e) {
    alert("迁移失败: " + (e.message || e));
  }
}

async function migrateSelected() {
  if (running || !selected.size) return;
  const target = pool === "active" ? "offline" : "active";
  if (!confirm(`将勾选 ${selected.size} 条迁移到${target === "active" ? "活跃库" : "离线库"}？`)) return;
  try {
    const resp = await fetch("/api/db/migrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: [...selected], pool: target }),
    });
    const data = await resp.json();
    if (!data.ok) return alert(data.message || "迁移失败");
    selected.clear();
    await loadPage(page);
    checkServer();
    alert(data.message || "完成");
  } catch (e) {
    alert("迁移失败: " + (e.message || e));
  }
}

async function enableProxySelected() {
  if (running) return;
  const ids = [...selected];
  if (!confirm(ids.length
    ? `把勾选 ${ids.length} 条启用为代理池并同步 CC Switch？`
    : "未勾选：将启用当前活跃库可用线路并同步 CC Switch？")) return;
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = "启用代理池…";
  try {
    // 若勾选了具体 id，先确保它们 gateway_enabled
    if (ids.length) {
      await fetch("/api/gateway/enable", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids, enabled: true }),
      });
      await fetch("/api/gateway/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled_ids: ids, strategy: "latency" }),
      });
    }
    const resp = await fetch("/api/pool/sync_ccswitch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ids: ids.length ? ids : null,
        set_current: true,
        enable_failover: true,
        remove_missing: false,
      }),
    });
    const j = await resp.json();
    alert(j.message || (j.ok ? "完成" : "失败"));
  } catch (e) {
    alert("启用失败: " + (e.message || e));
  }
  running = false;
  $("serverDot").className = "dot";
  checkServer();
  render();
}

async function deleteOne(id) {
  if (running) return;
  if (!confirm("确定删除这条入库记录？")) return;
  try {
    const resp = await fetch("/api/db/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    const data = await resp.json();
    if (!data.ok) return alert(data.message || "删除失败");
    selected.delete(id);
    delete liveMap[id];
    await loadPage(page);
    checkServer();
  } catch (e) {
    alert("删除失败: " + (e.message || e));
  }
}

async function deleteSelected() {
  if (running) return;
  const ids = [...selected];
  if (!ids.length) return alert("请先勾选要删除的记录");
  if (!confirm(`确定删除勾选的 ${ids.length} 条入库记录？此操作不可恢复。`)) return;
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = `正在删除 ${ids.length} 条…`;
  render();
  try {
    const resp = await fetch("/api/db/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    const data = await resp.json();
    if (!data.ok) {
      alert(data.message || "删除失败");
    } else {
      for (const id of ids) {
        selected.delete(id);
        delete liveMap[id];
      }
      alert(data.message || `已删除 ${ids.length} 条`);
      await loadPage(page);
      checkServer();
    }
  } catch (e) {
    alert("删除失败: " + (e.message || e));
  }
  running = false;
  $("serverDot").className = "dot";
  render();
}

function selectPage() {
  items.forEach((it) => selected.add(it.id));
  render();
}

function clearSelection() {
  selected.clear();
  render();
}

async function selectAllPages() {
  try {
    const r = await fetch(
      `/api/db/ids?pool=${encodeURIComponent(pool)}&limit=50000`,
      { cache: "no-store" }
    );
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取ID失败");
    selected = new Set(j.ids || []);
    render();
    alert(`已勾选所有分页：${selected.size} 条（${pool === "active" ? "活跃库" : "离线库"}）`);
  } catch (e) {
    alert("勾选所有分页失败: " + (e.message || e));
  }
}

async function selectUsable() {
  // 可用 = 活跃(pass) + 无额度(no_quota)
  try {
    const r = await fetch(
      `/api/db/ids?pool=${encodeURIComponent(pool)}&statuses=pass,no_quota&limit=50000`,
      { cache: "no-store" }
    );
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取可用ID失败");
    selected = new Set(j.ids || []);
    // 兼容：有些历史数据 last_status 为空但在 active
    if (!selected.size && pool === "active") {
      const r2 = await fetch(`/api/db/ids?pool=active&usable_only=1&limit=50000`, {
        cache: "no-store",
      });
      const j2 = await r2.json();
      if (j2.ok) selected = new Set(j2.ids || []);
    }
    render();
    alert(`已勾选可用账号（活跃+无额度）：${selected.size} 条`);
  } catch (e) {
    alert("勾选可用失败: " + (e.message || e));
  }
}


function pinSelectedToFront() {
  if (!selected.size || !items.length) return;
  const sel = [];
  const rest = [];
  for (const it of items) {
    if (selected.has(it.id)) sel.push(it);
    else rest.push(it);
  }
  items = sel.concat(rest);
}

function setActiveStat(kind) {
  activeStat = kind || "";
  for (const el of document.querySelectorAll(".stat.clickable")) {
    el.classList.toggle("active", el.getAttribute("data-stat") === activeStat);
  }
}

function pageStatusOf(it) {
  return statusOfLive(liveMap[it.id], it);
}

async function onStatClick(kind) {
  if (running) return;
  if (activeStat === kind) {
    clearSelection();
    setActiveStat("");
    return;
  }
  setActiveStat(kind);
  if (kind === "page") {
    selectPage();
    return;
  }
  if (kind === "ok") {
    selected.clear();
    for (const it of items) {
      const st = pageStatusOf(it);
      if (st === "pass" || st === "alive") selected.add(it.id);
    }
    pinSelectedToFront();
    render();
    return;
  }
  if (kind === "fail") {
    selected.clear();
    for (const it of items) {
      const st = pageStatusOf(it);
      if (["fail", "no_quota", "auth", "dead", "offline"].includes(st)) selected.add(it.id);
    }
    pinSelectedToFront();
    render();
    return;
  }
  if (kind === "sel") {
    pinSelectedToFront();
    render();
    return;
  }
  if (kind === "total") {
    await selectAllPages();
    pinSelectedToFront();
    render();
  }
}

function modelsForItem(it) {
  let list = Array.isArray(it.models_list) ? it.models_list.slice() : [];
  if (!list.length && it.models_sample) {
    list = String(it.models_sample)
      .split(",")
      .map((s) => s.replace(/…\(\+\d+\)$/, "").trim())
      .filter(Boolean);
  }
  if (it.model_used && !list.includes(it.model_used)) list = [it.model_used, ...list];
  if (!list.length) list = ["gpt-4o-mini", "gpt-4o", "claude-sonnet-4-20250514", "grok-4.5"];
  return list;
}

function modesForItem(it) {
  let list = Array.isArray(it.modes_list) ? it.modes_list.slice() : [];
  if (it.mode && !list.includes(it.mode)) list = [it.mode, ...list];
  if (!list.length) {
    list = ["openai_chat", "openai_responses", "xai_chat", "anthropic_messages"];
  }
  return list;
}

function openChat(id) {
  const it = items.find((x) => x.id === id);
  if (!it) return;
  chatItemId = id;
  if (!chatSessions[id]) chatSessions[id] = { messages: [] };
  const modes = modesForItem(it);
  const models = modelsForItem(it);
  const modeSel = $("chatMode");
  const modelSel = $("chatModel");
  modeSel.innerHTML = modes
    .map((m) => {
      const sel = m === (it.mode || modes[0]) ? " selected" : "";
      return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(modeLabel(m))}</option>`;
    })
    .join("");
  modelSel.innerHTML = models
    .map((m) => {
      const sel = m === (it.model_used || models[0]) ? " selected" : "";
      return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(m)}</option>`;
    })
    .join("");
  $("chatModelCustom").value = "";
  $("chatTarget").textContent = `#${it.id} · ${it.base_url || ""} · ${maskKey(it.api_key || "")}`;
  $("chatStatus").textContent = "就绪";
  $("chatInput").value = "";
  renderChatLog(id);
  $("chatMask").classList.add("show");
  $("chatDrawer").classList.add("show");
  setTimeout(() => $("chatInput").focus(), 50);
}

function closeChat() {
  $("chatMask").classList.remove("show");
  $("chatDrawer").classList.remove("show");
  chatItemId = null;
  chatSending = false;
}

function renderChatLog(id) {
  const box = $("chatLog");
  const sess = chatSessions[id] || { messages: [] };
  if (!sess.messages.length) {
    box.innerHTML = `<div class="empty" style="padding:16px">发送消息开始测试</div>`;
    return;
  }
  box.innerHTML = sess.messages
    .map((m) => {
      const role = m.role === "assistant" ? "assistant" : "user";
      const label = m.role === "assistant" ? "助手" : "我";
      const meta = m.meta
        ? `<span class="meta">${escapeHtml(m.meta)}</span>`
        : `<span class="meta">${label}</span>`;
      return `<div class="bubble ${role}">${meta}${escapeHtml(m.content || "")}</div>`;
    })
    .join("");
  box.scrollTop = box.scrollHeight;
}

async function sendChat() {
  if (chatSending || chatItemId == null) return;
  const it = items.find((x) => x.id === chatItemId);
  if (!it) return;
  const text = ($("chatInput").value || "").trim();
  if (!text) return;
  const mode = ($("chatMode").value || it.mode || "openai_chat").trim();
  const customModel = ($("chatModelCustom").value || "").trim();
  const model = customModel || ($("chatModel").value || it.model_used || "").trim();
  if (!model) {
    alert("请选择或填写模型");
    return;
  }
  if (!chatSessions[chatItemId]) chatSessions[chatItemId] = { messages: [] };
  const sess = chatSessions[chatItemId];
  sess.messages.push({ role: "user", content: text });
  $("chatInput").value = "";
  renderChatLog(chatItemId);
  chatSending = true;
  $("btnChatSend").disabled = true;
  $("chatStatus").textContent = "发送中…";
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: it.id,
        base_url: it.base_url,
        api_key: it.api_key,
        mode,
        model,
        messages: sess.messages.map((m) => ({ role: m.role, content: m.content })),
        timeout: Math.max(5, Math.min(120, Number($("timeout").value) || 30)),
        max_tokens: 512,
      }),
    });
    const data = await resp.json();
    if (data.ok && data.reply) {
      const meta = `${data.mode_label || data.mode || mode} · ${data.model || model} · ${formatLatency(data.latency_ms)}`;
      sess.messages.push({ role: "assistant", content: data.reply, meta });
      $("chatStatus").textContent = data.message || "成功";
    } else {
      const err = data.message || "对话失败";
      sess.messages.push({ role: "assistant", content: "【失败】" + err, meta: "错误" });
      $("chatStatus").textContent = err;
    }
  } catch (e) {
    sess.messages.push({
      role: "assistant",
      content: "【失败】" + (e.message || e),
      meta: "错误",
    });
    $("chatStatus").textContent = String(e.message || e);
  }
  chatSending = false;
  $("btnChatSend").disabled = false;
  renderChatLog(chatItemId);
}

async function saveChatDefaults() {
  if (chatItemId == null) return;
  const it = items.find((x) => x.id === chatItemId);
  if (!it) return;
  const mode = ($("chatMode").value || "").trim();
  const customModel = ($("chatModelCustom").value || "").trim();
  const model = customModel || ($("chatModel").value || "").trim();
  try {
    if (mode) {
      await fetch("/api/db/set_mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: it.id, mode }),
      });
      it.mode = mode;
      it.mode_label = modeLabel(mode);
    }
    if (model) {
      await fetch("/api/db/set_model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: it.id, model }),
      });
      it.model_used = model;
    }
    $("chatStatus").textContent =
      "已记住默认：" + modeLabel(mode || it.mode) + " / " + (model || it.model_used || "-");
    render();
  } catch (e) {
    alert("保存默认失败: " + (e.message || e));
  }
}


function bind() {
  $("tabActive").onclick = () => {
    if (pool === "active" || running) return;
    pool = "active";
    selected.clear();
    page = 1;
    loadPage(1);
  };
  $("tabOffline").onclick = () => {
    if (pool === "offline" || running) return;
    pool = "offline";
    selected.clear();
    page = 1;
    loadPage(1);
  };
  $("btnViewList").onclick = () => setView("list");
  $("btnViewCard").onclick = () => setView("card");
  $("btnRefresh").onclick = () => loadPage(page);
  $("btnRetestPage").onclick = () => retestPage();
  $("btnMigrateSelected").onclick = () => migrateSelected();
  if ($("btnDeleteSelected")) $("btnDeleteSelected").onclick = () => deleteSelected();
  $("btnEnableProxy").onclick = () => enableProxySelected();
  $("btnFirst").onclick = () => loadPage(1);
  $("btnPrev").onclick = () => loadPage(page - 1);
  $("btnNext").onclick = () => loadPage(page + 1);
  $("btnLast").onclick = () => loadPage(pages);

  // 勾选：本页 / 所有分页 / 可用 / 清空
  if ($("btnSelPage")) $("btnSelPage").onclick = () => selectPage();
  if ($("btnSelAllPages")) $("btnSelAllPages").onclick = () => selectAllPages();
  if ($("btnSelUsable")) $("btnSelUsable").onclick = () => selectUsable();
  if ($("btnSelClear")) $("btnSelClear").onclick = () => clearSelection();
  if ($("chkAll")) {
    $("chkAll").onchange = () => {
      if ($("chkAll").checked) selectPage();
      else {
        items.forEach((it) => selected.delete(it.id));
        render();
      }
    };
  }
  $("btnCopyPage").onclick = () => {
    if (!items.length) return alert("本页为空");
    copyText(
      items
        .map(
          (it) =>
            `${it.base_url}\t${it.api_key}\t${it.mode || ""}\t${it.model_used || ""}\t${it.latency_ms || ""}\t${it.pool || pool}`
        )
        .join("\n")
    );
    alert("已复制本页 " + items.length + " 条");
  };

  // 统计点击：选中 + 置顶
  document.querySelectorAll(".stat.clickable").forEach((el) => {
    el.addEventListener("click", () => onStatClick(el.getAttribute("data-stat")));
  });
  // 定义测试抽屉
  if ($("btnChatClose")) $("btnChatClose").onclick = () => closeChat();
  if ($("chatMask")) $("chatMask").onclick = () => closeChat();
  if ($("btnChatSend")) $("btnChatSend").onclick = () => sendChat();
  if ($("btnChatClear")) {
    $("btnChatClear").onclick = () => {
      if (chatItemId == null) return;
      chatSessions[chatItemId] = { messages: [] };
      renderChatLog(chatItemId);
      $("chatStatus").textContent = "已清空对话";
    };
  }
  if ($("btnChatSaveDefaults")) $("btnChatSaveDefaults").onclick = () => saveChatDefaults();
  if ($("chatInput")) {
    $("chatInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        sendChat();
      }
    });
  }

  setView(viewMode);
  checkServer();
  loadPage(1);
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
else bind();
