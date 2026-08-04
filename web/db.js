/* 库管理：活跃库 / 离线库 */
/* 公共工具来自 /shared/utils.js */
const PAGE_SIZE = 20;

const MODE_LABELS = {
  openai_chat: "OpenAI Chat Completions",
  openai_responses: "OpenAI Responses API",
  xai_chat: "xAI/Grok Chat",
  anthropic_messages: "Anthropic Messages",
};

let pool = "active"; // active | offline
let page = 1;
let pages = 1;
let total = 0;
let activeTotal = 0;
let offlineTotal = 0;
let items = [];
let liveMap = {};
let selected = new Set();
let running = false;
let viewMode = localStorage.getItem("db_view") || "list";
let activeStat = "";
let chatItemId = null;
let chatSending = false;
const chatSessions = {};
let fetchingModels = {};
let probingModes = {};

function modeLabel(m) {
  return MODE_LABELS[m] || m || "-";
}

async function checkServer() {
  try {
    const j = await apiJson("/api/ping");
    if (!j.ok) throw new Error("bad");
    $("serverDot").className = "dot";
    $("serverText").textContent = `后端 ${j.version || ""} · 活跃 ${j.active_total ?? j.db_total ?? "-"} / 离线 ${j.offline_total ?? "-"}`;
    return true;
  } catch {
    $("serverDot").className = "dot off";
    $("serverText").textContent = "未连接 · 请先启动测活台服务";
    return false;
  }
}

function statusOfLive(data, it) {
  if (data?._running) return "running";
  if (data?.chat_ok) return "pass";
  if (data?.fail_reason === "no_quota") return "no_quota";
  if (data && data.ok === false) return "fail";
  if (it?.pool === "offline") return "offline";
  return "idle";
}

function modelsForItem(it) {
  let list = Array.isArray(it.models_list) ? it.models_list.slice() : [];
  if (!list.length && it.models_sample) {
    list = String(it.models_sample)
      .split(",")
      .map((s) => s.replace(/…\(\+\d+\)$/, "").trim())
      .filter(Boolean);
  }
  if (Array.isArray(it.working_models)) {
    for (const w of it.working_models) {
      const m = typeof w === "string" ? w : w && w.model;
      if (m && !list.includes(m)) list.push(m);
    }
  }
  if (it.model_used && !list.includes(it.model_used)) list = [it.model_used, ...list];
  return list;
}

function modesForItem(it) {
  let list = Array.isArray(it.modes_list) ? it.modes_list.slice() : [];
  if (it.mode && !list.includes(it.mode)) list = [it.mode, ...list];
  // 若完全没有，给常见四协议供选择（用户可测后刷新）
  if (!list.length) {
    list = ["openai_chat", "openai_responses", "xai_chat", "anthropic_messages"];
  }
  return list;
}

function selectsHtml(it) {
  const models = modelsForItem(it);
  const modes = modesForItem(it);
  const curModel = it.model_used || "";
  const curMode = it.mode || "";
  const loadingM = !!fetchingModels[it.id];
  const loadingP = !!probingModes[it.id];

  const modeOpts = modes
    .map((m) => {
      const sel = m === curMode ? " selected" : "";
      return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(modeLabel(m))}</option>`;
    })
    .join("");

  const modelOpts = models.length
    ? models
        .map((m) => {
          const sel = m === curModel ? " selected" : "";
          return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(m)}</option>`;
        })
        .join("")
    : `<option value="">（先获取模型）</option>`;

  return `<div class="selects">
    <select data-mode-select="${it.id}" title="默认协议" ${running ? "disabled" : ""}>
      <option value="">（默认协议）</option>
      ${modeOpts}
    </select>
    <select data-model-select="${it.id}" title="默认模型" ${running ? "disabled" : ""}>
      <option value="">（默认模型）</option>
      ${modelOpts}
    </select>
    <button class="btn btn-ghost btn-sm" data-fetch-models="${it.id}" ${loadingM || running ? "disabled" : ""}>
      ${loadingM ? "获取中…" : "获取模型"}
    </button>
    <button class="btn btn-ghost btn-sm" data-probe-modes="${it.id}" ${loadingP || running ? "disabled" : ""}>
      ${loadingP ? "探测中…" : "探测协议"}
    </button>
    <span class="hint">协议 ${modes.length} · 模型 ${models.length || 0} · 延迟 ${formatLatency(it.latency_ms)}</span>
  </div>`;
}

function render() {
  // tabs
  $("tabActive").classList.toggle("active", pool === "active");
  $("tabOffline").classList.toggle("active", pool === "offline");
  $("tabActive").textContent = `活跃库 (${activeTotal})`;
  $("tabOffline").textContent = `离线库 (${offlineTotal})`;
  $("listTitle").textContent = pool === "active" ? "活跃库列表" : "离线库列表";
  $("btnMigrateSelected").textContent =
    pool === "active" ? "勾选 → 迁到离线库" : "勾选 → 迁到活跃库";

  const list = $("list");
  if (!items.length) {
    list.innerHTML = `<div class="empty">${
      pool === "active"
        ? "活跃库为空。测活 PASS 后点「加入活跃库」。"
        : "离线库为空。失败/无额度可点「加入离线库」。"
    }</div>`;
  } else {
    list.innerHTML = items
      .map((it) => {
        const live = liveMap[it.id];
        const st = statusOfLive(live, it);
        const pill =
          st === "pass"
            ? "PASS"
            : st === "no_quota"
              ? "无额度"
              : st === "fail"
                ? "FAIL"
                : st === "running"
                  ? "测活中"
                  : st === "offline"
                    ? "离线"
                    : "库存";
        const rowClass = st === "idle" || st === "offline" ? "" : st;
        const mode = (live && live.mode_label) || it.mode_label || modeLabel(it.mode) || "-";
        const model = (live && live.model_used) || it.model_used || "-";
        const chatMs =
          live && (live.chat_latency_ms != null ? live.chat_latency_ms : live.latency_ms);
        const savedMs = it.latency_ms;
        const speedText =
          chatMs != null
            ? `响应 ${formatLatency(chatMs)}`
            : savedMs
              ? `延迟 ${formatLatency(savedMs)}`
              : "";
        const meta = [
          `id=${it.id}`,
          `key=${it.api_key_preview || maskKey(it.api_key)}`,
          `协议=${mode}`,
          `模型=${model}`,
          speedText,
          it.updated_at || "",
        ]
          .filter(Boolean)
          .join(" · ");

        let msg = "";
        if (live?.message) msg = `<div class="row-msg">${escapeHtml(live.message)}</div>`;
        else if (it.last_message && pool === "offline")
          msg = `<div class="row-msg">${escapeHtml(it.last_message)}</div>`;
        let reply = "";
        const rp = live?.reply || it.reply;
        if (rp) reply = `<div class="row-reply"><span class="tag">reply</span>${escapeHtml(rp)}</div>`;

        const speedChip =
          chatMs != null
            ? `<span class="speed ${latencyClass(chatMs)}">响应 ${formatLatency(chatMs)}</span>`
            : savedMs
              ? `<span class="speed ${latencyClass(savedMs)}">延迟 ${formatLatency(savedMs)}</span>`
              : "";

        const disabled = running || live?._running ? "disabled" : "";
        const checked = selected.has(it.id) ? "checked" : "";
        return `<div class="row ${rowClass}" data-id="${it.id}">
          <div class="row-top">
            <div class="row-title">
              <input type="checkbox" class="chk" data-sel="${it.id}" ${checked} ${running ? "disabled" : ""} />
              ${escapeHtml(it.base_url)}
            </div>
            <span class="pill ${st === "idle" ? "idle" : st}">${pill}</span>
          </div>
          <div class="row-meta"><span>${escapeHtml(meta)}</span>${speedChip}</div>
          ${selectsHtml(it)}
          ${msg}${reply}
          <div class="acts">
            <button class="btn btn-ok btn-sm" data-retest="${it.id}" ${disabled}>快测</button>
            <button class="btn btn-primary btn-sm" data-chat="${it.id}" ${disabled}>定义测试</button>
            <button class="btn btn-ghost btn-sm" data-migrate="${it.id}" ${disabled}>${
              pool === "active" ? "迁到离线" : "迁到活跃"
            }</button>
            <button class="btn btn-ghost btn-sm" data-copy="${it.id}">复制</button>
            <button class="btn btn-ghost btn-sm" data-del="${it.id}" ${disabled}>删除</button>
          </div>
        </div>`;
      })
      .join("");
  }

  $("statTotal").textContent = total;
  $("statPage").textContent = items.length;
  let ok = 0,
    fail = 0;
  for (const it of items) {
    const st = statusOfLive(liveMap[it.id], it);
    if (st === "pass") ok++;
    if (st === "fail" || st === "no_quota") fail++;
  }
  $("statOk").textContent = ok;
  $("statFail").textContent = fail;
  $("statSel").textContent = selected.size;
  $("pageInfo").textContent = `第 ${page} / ${pages} 页 · 每页 ${PAGE_SIZE} · 共 ${total} 条`;

  $("btnPrev").disabled = page <= 1 || running;
  $("btnFirst").disabled = page <= 1 || running;
  $("btnNext").disabled = page >= pages || running;
  $("btnLast").disabled = page >= pages || running;
  $("btnRetestPage").disabled = running || !items.length;
  $("btnRefresh").disabled = running;
  $("btnMigrateSelected").disabled = running || !selected.size;
  if ($("btnDeleteSelected")) $("btnDeleteSelected").disabled = running || !selected.size;
  $("chkAll").checked = items.length > 0 && items.every((it) => selected.has(it.id));

  list.querySelectorAll("[data-sel]").forEach((chk) => {
    chk.addEventListener("change", () => {
      const id = Number(chk.getAttribute("data-sel"));
      if (chk.checked) selected.add(id);
      else selected.delete(id);
      $("statSel").textContent = selected.size;
      $("btnMigrateSelected").disabled = running || !selected.size;
      if ($("btnDeleteSelected")) $("btnDeleteSelected").disabled = running || !selected.size;
      $("chkAll").checked = items.length > 0 && items.every((it) => selected.has(it.id));
    });
  });
  list.querySelectorAll("[data-retest]").forEach((btn) => {
    btn.addEventListener("click", () => retestOne(Number(btn.getAttribute("data-retest"))));
  });
  list.querySelectorAll("[data-chat]").forEach((btn) => {
    btn.addEventListener("click", () => openChat(Number(btn.getAttribute("data-chat"))));
  });
  list.querySelectorAll("[data-migrate]").forEach((btn) => {
    btn.addEventListener("click", () =>
      migrateOne(Number(btn.getAttribute("data-migrate")))
    );
  });
  list.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-copy"));
      const it = items.find((x) => x.id === id);
      if (!it) return;
      copyText(
        `${it.base_url}\t${it.api_key}\t${it.mode || ""}\t${it.model_used || ""}\t${it.latency_ms || ""}`
      );
      alert("已复制");
    });
  });
  list.querySelectorAll("[data-del]").forEach((btn) => {
    btn.addEventListener("click", () => deleteOne(Number(btn.getAttribute("data-del"))));
  });
  list.querySelectorAll("[data-fetch-models]").forEach((btn) => {
    btn.addEventListener("click", () => fetchModels(Number(btn.getAttribute("data-fetch-models"))));
  });
  list.querySelectorAll("[data-probe-modes]").forEach((btn) => {
    btn.addEventListener("click", () => probeModes(Number(btn.getAttribute("data-probe-modes"))));
  });
  list.querySelectorAll("[data-model-select]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const id = Number(sel.getAttribute("data-model-select"));
      if (!sel.value) return;
      setDefaultModel(id, sel.value);
    });
  });
  list.querySelectorAll("[data-mode-select]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const id = Number(sel.getAttribute("data-mode-select"));
      if (!sel.value) return;
      setDefaultMode(id, sel.value);
    });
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
    // 清掉不在本页的勾选
    const ids = new Set(items.map((x) => x.id));
    for (const id of [...selected]) {
      if (!ids.has(id)) selected.delete(id);
    }
    for (const k of Object.keys(liveMap)) {
      if (!ids.has(Number(k))) delete liveMap[k];
    }
    render();
  } catch (e) {
    $("list").innerHTML = `<div class="empty">加载失败: ${escapeHtml(e.message || e)}</div>`;
  }
}

async function fetchModels(id) {
  const it = items.find((x) => x.id === id);
  if (!it || fetchingModels[id] || running) return;
  fetchingModels[id] = true;
  render();
  try {
    const timeout = Math.max(5, Math.min(120, Number($("timeout").value) || 30));
    const resp = await fetch("/api/db/fetch_models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, timeout }),
    });
    const data = await resp.json();
    if (!data.ok) alert(data.message || "获取模型失败");
    else if (data.item) {
      const idx = items.findIndex((x) => x.id === id);
      if (idx >= 0) items[idx] = data.item;
    }
  } catch (e) {
    alert("获取模型失败: " + (e.message || e));
  }
  fetchingModels[id] = false;
  render();
}

async function probeModes(id) {
  const it = items.find((x) => x.id === id);
  if (!it || probingModes[id] || running) return;
  probingModes[id] = true;
  render();
  try {
    const timeout = Math.max(5, Math.min(120, Number($("timeout").value) || 30));
    const prompt = $("prompt").value.trim() || "只回复一个字：好";
    const resp = await fetch("/api/db/probe_modes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id,
        timeout,
        prompt,
        model: it.model_used || "",
        skip_models: !$("doModels").checked,
      }),
    });
    const data = await resp.json();
    if (data.check) liveMap[id] = { ...data.check, _running: false };
    if (data.item) {
      const idx = items.findIndex((x) => x.id === id);
      if (idx >= 0) items[idx] = data.item;
    }
    $("serverText").textContent = data.message || "协议探测完成";
  } catch (e) {
    alert("探测协议失败: " + (e.message || e));
  }
  probingModes[id] = false;
  render();
}

async function setDefaultModel(id, model) {
  const it = items.find((x) => x.id === id);
  if (!it || !model) return;
  const prev = it.model_used;
  it.model_used = model;
  render();
  try {
    const resp = await fetch("/api/db/set_model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, model }),
    });
    const data = await resp.json();
    if (!data.ok) {
      it.model_used = prev;
      alert(data.message || "保存默认模型失败");
    } else if (data.item) {
      const idx = items.findIndex((x) => x.id === id);
      if (idx >= 0) items[idx] = data.item;
      $("serverText").textContent = `已记住默认模型: ${model}`;
    }
  } catch (e) {
    it.model_used = prev;
    alert("保存失败: " + (e.message || e));
  }
  render();
}

async function setDefaultMode(id, mode) {
  const it = items.find((x) => x.id === id);
  if (!it || !mode) return;
  const prevM = it.mode;
  const prevL = it.mode_label;
  it.mode = mode;
  it.mode_label = modeLabel(mode);
  render();
  try {
    const resp = await fetch("/api/db/set_mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, mode }),
    });
    const data = await resp.json();
    if (!data.ok) {
      it.mode = prevM;
      it.mode_label = prevL;
      alert(data.message || "保存默认协议失败");
    } else if (data.item) {
      const idx = items.findIndex((x) => x.id === id);
      if (idx >= 0) items[idx] = data.item;
      $("serverText").textContent = `已记住默认协议: ${modeLabel(mode)}`;
    }
  } catch (e) {
    it.mode = prevM;
    it.mode_label = prevL;
    alert("保存失败: " + (e.message || e));
  }
  render();
}

async function retestOne(id) {
  const it = items.find((x) => x.id === id);
  if (!it || running) return;
  liveMap[id] = { _running: true };
  render();

  const doModels = $("doModels").checked;
  const doChat = $("doChat").checked;
  const timeout = Math.max(5, Math.min(120, Number($("timeout").value) || 30));
  const prompt = $("prompt").value.trim() || "只回复一个字：好";
  const model = (it.model_used || "").trim();
  // 若选了默认协议，优先只测该协议：通过 protocol 提示路径；服务端仍 auto，但 model 固定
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
      }),
    });
    const data = await resp.json();
    data._running = false;
    liveMap[id] = data;

    // 回写：成功则活跃倾向字段更新；失败也更新 last_status/latency
    try {
      await fetch("/api/db/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: it.base_url,
          api_key: it.api_key,
          pool: it.pool || pool,
          mode: it.mode || data.mode || "",
          mode_label: it.mode_label || data.mode_label || "",
          model_used: it.model_used || data.model_used || "",
          modes_list: data.modes_list || undefined,
          models_list: data.models || undefined,
          models_count: data.models_count || it.models_count || 0,
          models_sample: data.models_sample || it.models_sample || "",
          reply: data.reply || "",
          latency_ms: data.chat_latency_ms || data.latency_ms || 0,
          last_status: data.chat_ok ? "pass" : data.fail_reason || "fail",
          last_message: data.message || "",
        }),
      });
      if (data.chat_ok) {
        if (!it.model_used && data.model_used) it.model_used = data.model_used;
        if (!it.mode && data.mode) {
          it.mode = data.mode;
          it.mode_label = data.mode_label;
        }
        it.latency_ms = data.chat_latency_ms || data.latency_ms || it.latency_ms;
        if (Array.isArray(data.models) && data.models.length) {
          it.models_list = data.models;
          it.models_count = data.models.length;
        }
        if (Array.isArray(data.modes_list) && data.modes_list.length) {
          it.modes_list = data.modes_list;
        }
      } else {
        it.last_message = data.message || "";
        it.latency_ms = data.chat_latency_ms || data.latency_ms || it.latency_ms;
      }
    } catch {
      /* ignore */
    }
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
  if (!(await checkServer())) {
    alert("后端未连接，请先启动测活台服务");
    return;
  }
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = "正在测活本页…";
  $("btnRetestPage").textContent = "测活中…";
  render();

  const workers = Math.max(1, Math.min(20, Number($("workers").value) || 4));
  let cursor = 0;
  const ids = items.map((x) => x.id);

  async function worker() {
    while (cursor < ids.length) {
      const id = ids[cursor++];
      // 临时允许 retestOne：绕过 running 检查
      const it = items.find((x) => x.id === id);
      if (!it) continue;
      liveMap[id] = { _running: true };
      render();
      const doModels = $("doModels").checked;
      const doChat = $("doChat").checked;
      const timeout = Math.max(5, Math.min(120, Number($("timeout").value) || 30));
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
              pool: it.pool || pool,
              mode: it.mode || data.mode || "",
              mode_label: it.mode_label || data.mode_label || "",
              model_used: it.model_used || data.model_used || "",
              modes_list: data.modes_list || undefined,
              models_list: data.models || undefined,
              reply: data.reply || "",
              latency_ms: data.chat_latency_ms || data.latency_ms || 0,
              last_status: data.chat_ok ? "pass" : data.fail_reason || "fail",
              last_message: data.message || "",
            }),
          });
          if (data.chat_ok) {
            if (!it.model_used && data.model_used) it.model_used = data.model_used;
            it.latency_ms = data.chat_latency_ms || data.latency_ms || it.latency_ms;
            if (Array.isArray(data.modes_list)) it.modes_list = data.modes_list;
            if (Array.isArray(data.models)) {
              it.models_list = data.models;
              it.models_count = data.models.length;
            }
          }
        } catch {
          /* ignore */
        }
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
  }

  await Promise.all(Array.from({ length: Math.min(workers, ids.length) }, () => worker()));

  running = false;
  $("btnRetestPage").textContent = "一键测活本页";
  let ok = 0,
    fail = 0;
  for (const id of ids) {
    const st = statusOfLive(liveMap[id], items.find((x) => x.id === id));
    if (st === "pass") ok++;
    if (st === "fail" || st === "no_quota") fail++;
  }
  $("serverDot").className = "dot";
  $("serverText").textContent = `本页完成 · 可用 ${ok} · 失败/无额度 ${fail}`;
  await loadPage(page);
}

async function migrateOne(id) {
  if (running) return;
  const target = pool === "active" ? "offline" : "active";
  const label = target === "active" ? "活跃库" : "离线库";
  if (!confirm(`确定迁移到${label}？`)) return;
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
  const label = target === "active" ? "活跃库" : "离线库";
  if (!confirm(`将勾选的 ${selected.size} 条迁移到${label}？`)) return;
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
    alert(data.message || "迁移完成");
  } catch (e) {
    alert("迁移失败: " + (e.message || e));
  }
}

async function deleteOne(id) {
  if (running) return;
  if (!confirm("确定删除这条记录？")) return;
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
  if (!confirm(`确定删除勾选的 ${ids.length} 条记录？此操作不可恢复。`)) return;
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
    const r = await fetch(`/api/db/ids?pool=${encodeURIComponent(pool)}&limit=50000`, { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取ID失败");
    selected = new Set(j.ids || []);
    render();
    alert(`已勾选所有分页：${selected.size} 条`);
  } catch (e) {
    alert("勾选所有分页失败: " + (e.message || e));
  }
}
async function selectUsable() {
  try {
    const r = await fetch(`/api/db/ids?pool=${encodeURIComponent(pool)}&statuses=pass,no_quota&limit=50000`, { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取可用ID失败");
    selected = new Set(j.ids || []);
    if (!selected.size && pool === "active") {
      const r2 = await fetch(`/api/db/ids?pool=active&usable_only=1&limit=50000`, { cache: "no-store" });
      const j2 = await r2.json();
      if (j2.ok) selected = new Set(j2.ids || []);
    }
    render();
    alert(`已勾选可用账号（活跃+无额度）：${selected.size} 条`);
  } catch (e) {
    alert("勾选可用失败: " + (e.message || e));
  }
}


function setView(mode) {
  viewMode = mode === "card" ? "card" : "list";
  localStorage.setItem("db_view", viewMode);
  if ($("btnViewList")) $("btnViewList").classList.toggle("active", viewMode === "list");
  if ($("btnViewCard")) $("btnViewCard").classList.toggle("active", viewMode === "card");
  if ($("list")) $("list").className = viewMode === "card" ? "card-view" : "list-view";
  render();
}
function pinSelectedToFront() {
  if (!selected.size || !items.length) return;
  const sel = [], rest = [];
  for (const it of items) (selected.has(it.id) ? sel : rest).push(it);
  items = sel.concat(rest);
}
function setActiveStat(kind) {
  activeStat = kind || "";
  document.querySelectorAll(".stat.clickable").forEach((el) => {
    el.classList.toggle("active", el.getAttribute("data-stat") === activeStat);
  });
}
function pageStatusOf(it) {
  return statusOfLive(liveMap[it.id], it);
}
async function onStatClick(kind) {
  if (running) return;
  if (activeStat === kind) { clearSelection(); setActiveStat(""); return; }
  setActiveStat(kind);
  if (kind === "page") { selectPage(); return; }
  if (kind === "ok") {
    selected.clear();
    for (const it of items) {
      const st = pageStatusOf(it);
      if (st === "pass" || st === "alive") selected.add(it.id);
    }
    pinSelectedToFront(); render(); return;
  }
  if (kind === "fail") {
    selected.clear();
    for (const it of items) {
      const st = pageStatusOf(it);
      if (["fail","no_quota","auth","dead","offline"].includes(st)) selected.add(it.id);
    }
    pinSelectedToFront(); render(); return;
  }
  if (kind === "sel") { pinSelectedToFront(); render(); return; }
  if (kind === "total") { await selectAllPages(); pinSelectedToFront(); render(); }
}
function openChat(id) {
  const it = items.find((x) => x.id === id);
  if (!it) return;
  chatItemId = id;
  if (!chatSessions[id]) chatSessions[id] = { messages: [] };
  const modes = modesForItem(it);
  const models = modelsForItem(it);
  $("chatMode").innerHTML = modes.map((m) => {
    const sel = m === (it.mode || modes[0]) ? " selected" : "";
    return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(modeLabel(m))}</option>`;
  }).join("");
  $("chatModel").innerHTML = models.map((m) => {
    const sel = m === (it.model_used || models[0]) ? " selected" : "";
    return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(m)}</option>`;
  }).join("");
  $("chatModelCustom").value = "";
  $("chatTarget").textContent = `#${it.id} · ${it.base_url || ""} · ${maskKey(it.api_key || "")}`;
  $("chatStatus").textContent = "就绪";
  $("chatInput").value = "";
  renderChatLog(id);
  $("chatMask").classList.add("show");
  $("chatDrawer").classList.add("show");
}
function closeChat() {
  $("chatMask").classList.remove("show");
  $("chatDrawer").classList.remove("show");
  chatItemId = null; chatSending = false;
}
function renderChatLog(id) {
  const box = $("chatLog");
  const sess = chatSessions[id] || { messages: [] };
  if (!sess.messages.length) {
    box.innerHTML = `<div class="empty" style="padding:16px">发送消息开始测试</div>`;
    return;
  }
  box.innerHTML = sess.messages.map((m) => {
    const role = m.role === "assistant" ? "assistant" : "user";
    const meta = m.meta ? `<span class="meta">${escapeHtml(m.meta)}</span>` : `<span class="meta">${role === "assistant" ? "助手" : "我"}</span>`;
    return `<div class="bubble ${role}">${meta}${escapeHtml(m.content || "")}</div>`;
  }).join("");
  box.scrollTop = box.scrollHeight;
}
async function sendChat() {
  if (chatSending || chatItemId == null) return;
  const it = items.find((x) => x.id === chatItemId);
  if (!it) return;
  const text = ($("chatInput").value || "").trim();
  if (!text) return;
  const mode = ($("chatMode").value || it.mode || "openai_chat").trim();
  const model = (($("chatModelCustom").value || "").trim() || ($("chatModel").value || it.model_used || "").trim());
  if (!model) return alert("请选择或填写模型");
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
        mode, model,
        messages: sess.messages.map((m) => ({ role: m.role, content: m.content })),
        timeout: Math.max(5, Math.min(120, Number(($("timeout") && $("timeout").value) || 30))),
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
    sess.messages.push({ role: "assistant", content: "【失败】" + (e.message || e), meta: "错误" });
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
  const model = (($("chatModelCustom").value || "").trim() || ($("chatModel").value || "").trim());
  try {
    if (mode) {
      await fetch("/api/db/set_mode", { method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({ id: it.id, mode }) });
      it.mode = mode; it.mode_label = modeLabel(mode);
    }
    if (model) {
      await fetch("/api/db/set_model", { method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({ id: it.id, model }) });
      it.model_used = model;
    }
    $("chatStatus").textContent = "已记住默认：" + modeLabel(mode || it.mode) + " / " + (model || it.model_used || "-");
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

  $("btnRefresh").onclick = () => loadPage(page);
  $("btnRetestPage").onclick = () => retestPage();
  $("btnMigrateSelected").onclick = () => migrateSelected();
  if ($("btnDeleteSelected")) $("btnDeleteSelected").onclick = () => deleteSelected();
  $("btnFirst").onclick = () => loadPage(1);
  $("btnPrev").onclick = () => loadPage(page - 1);
  $("btnNext").onclick = () => loadPage(page + 1);
  $("btnLast").onclick = () => loadPage(pages);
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


  if ($("btnViewList")) $("btnViewList").onclick = () => setView("list");
  if ($("btnViewCard")) $("btnViewCard").onclick = () => setView("card");
  document.querySelectorAll(".stat.clickable").forEach((el) => {
    el.addEventListener("click", () => onStatClick(el.getAttribute("data-stat")));
  });
  if ($("btnChatClose")) $("btnChatClose").onclick = () => closeChat();
  if ($("chatMask")) $("chatMask").onclick = () => closeChat();
  if ($("btnChatSend")) $("btnChatSend").onclick = () => sendChat();
  if ($("btnChatClear")) $("btnChatClear").onclick = () => {
    if (chatItemId == null) return;
    chatSessions[chatItemId] = { messages: [] };
    renderChatLog(chatItemId);
    $("chatStatus").textContent = "已清空对话";
  };
  if ($("btnChatSaveDefaults")) $("btnChatSaveDefaults").onclick = () => saveChatDefaults();
  if ($("chatInput")) $("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendChat(); }
  });
  if (typeof setView === "function") setView(viewMode || "list");

  checkServer();
  loadPage(1);
}


if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", bind);
} else {
  bind();
}
