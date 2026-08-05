/* 测活台：从数据清洗页 localStorage 读标准表 → 拉模型 → 对话测活 */
/* 依赖 /shared/utils.js + /shared/clean_core.js */
let results = [];
let running = false;
let stopRequested = false;
let activeJobIds = new Set();

function loadTargetsFromStorage() {
  const list = (typeof loadCleanTargets === "function" ? loadCleanTargets() : []).map((x) => ({
    name: x.name || (typeof shortHost === "function" ? shortHost(x.base_url) : x.base_url),
    base_url: x.base_url || "",
    api_key: x.api_key || "",
    protocol: x.protocol || "auto",
    _id: (x.base_url || "") + "||" + (x.api_key || "") + "||" + (x.protocol || "auto"),
  })).filter((x) => x.base_url && x.api_key);
  parsed = list;
  const cnt = $("parsedCount");
  if (cnt) cnt.textContent = "目标 " + list.length + " 个";
  return list;
}

// ========================= 展示 / 测活 =========================

function setStats() {
  const total = results.length;
  const ok = results.filter((r) => r.status === "pass").length;
  const noq = results.filter((r) => r.status === "no_quota").length;
  const fail = results.filter((r) => r.status === "fail" || r.status === "half").length;
  const run = results.filter((r) => r.status === "running" || r.status === "pending").length;
  $("statTotal").textContent = total;
  $("statOk").textContent = ok;
  $("statHalf").textContent = noq; // UI 标签为「无额度」
  $("statFail").textContent = fail;
  $("statRun").textContent = run;
  const done = ok + noq + fail;
  $("progressBar").style.width = (total ? Math.round((done / total) * 100) : 0) + "%";
}

function statusOf(data) {
  // 用户终止
  if (data.cancelled || data.fail_reason === "cancelled") return "cancelled";
  // 只有真正对话成功才算 pass
  if (data.chat_ok) return "pass";
  // 仅测列表且成功
  if (data.ok && data.models_ok && !data.chat_ok && String(data.chat_message || "").includes("跳过")) {
    return "pass";
  }
  // 无额度：列表可能通，但对话因余额失败 —— 不算成功/半可用
  if (data.fail_reason === "no_quota") return "no_quota";
  const blob = `${data.message || ""} ${data.chat_message || ""}`;
  if (/额度不足|剩余额度|余额不足|insufficient.?quota|no_quota|无额度/i.test(blob)) {
    return "no_quota";
  }
  // 鉴权失败
  if (data.fail_reason === "auth") return "fail";
  // 列表通对话失败（非额度）也不再标 half —— 用户要的是「能对话」
  if (data.models_ok && !data.chat_ok) return "fail";
  if (data.ok) return "pass";
  return "fail";
}

function renderResults() {
  $("resultList").innerHTML = results
    .map((r) => {
      const st = r.status;
      const pill =
        st === "pass"
          ? "PASS"
          : st === "half"
            ? "HALF"
            : st === "no_quota"
              ? "无额度"
              : st === "cancelled"
                ? "已停止"
              : st === "fail"
                ? "FAIL"
                : st === "running"
                  ? "RUN"
                  : "WAIT";

      const rowClass =
        st === "no_quota"
          ? "fail no-quota"
          : st === "cancelled"
            ? "fail"
            : st;
      const modeLabel = r.mode_label || r.mode || "auto";
      const modeClass =
        String(r.mode || "").includes("anthropic") || String(r.mode || "").includes("claude")
          ? "tag claude"
          : "tag";

      const mChip =
        r.models_step === "ok"
          ? "chip ok"
          : r.models_step === "fail"
            ? "chip fail"
            : r.models_step === "skip"
              ? "chip skip"
              : "chip";
      const cChip =
        r.chat_step === "ok"
          ? "chip ok"
          : r.chat_step === "fail"
            ? "chip fail"
            : r.chat_step === "skip"
              ? "chip skip"
              : "chip";

      const modelsHtml = r.models_sample
        ? `<div class="row-models"><span class="tag">${r.models_count || "?"} models</span>${escapeHtml(r.models_sample)}${
            r.models_tried_count
              ? ` <span class="tag">试了${r.models_tried_count}个</span>`
              : ""
          }${
            r.working_models && r.working_models.length
              ? ` <span class="tag" style="background:rgba(34,197,94,.2);color:#86efac">可用${r.working_models.length}个</span>`
              : ""
          }</div>`
        : "";
      const workingHtml =
        Array.isArray(r.working_models) && r.working_models.length
          ? `<div class="row-reply"><span class="tag">可用模型</span>${escapeHtml(
              r.working_models
                .map((w) => (typeof w === "string" ? w : `${w.model}(${w.mode_label || w.mode || ""})`))
                .join(", ")
            )}</div>`
          : "";
      const replyHtml = r.reply
        ? `<div class="row-reply"><span class="tag">reply</span>${escapeHtml(r.reply)}</div>`
        : "";

      let modesHtml = "";
      if (Array.isArray(r.modes_detail) && r.modes_detail.length) {
        modesHtml =
          `<div class="steps-mini">` +
          r.modes_detail
            .map((d) => {
              const cls = d.ok ? "chip ok" : "chip fail";
              const stt = d.status != null ? " HTTP" + d.status : "";
              const n = (d.tried_models && d.tried_models.length) || 0;
              return `<span class="${cls}">${escapeHtml(d.label || d.mode)}${d.ok ? " ✓" : " ✗"}${stt}${
                n ? " ·" + n + "m" : ""
              }</span>`;
            })
            .join("") +
          `</div>`;
      }

      // 筛选可用模型按钮
      const filterBtn =
        r.base_url && r.api_key
          ? `<button type="button" class="btn-filter" data-filter-idx="${r._idx}" ${
              r._filtering ? "disabled" : ""
            }>${r._filtering ? "筛选中…" : "筛选可用模型"}</button>`
          : "";

      // 入库：PASS → 活跃库；失败/无额度 → 离线库
      const canSaveActive = st === "pass" && r.chat_ok && r.base_url && r.api_key;
      const canSaveOffline =
        (st === "fail" || st === "no_quota") && r.base_url && r.api_key && !r._saved;
      const saveActiveBtn = canSaveActive
        ? `<button type="button" class="btn-save${r._saved && r._saved_pool === "active" ? " saved" : ""}" data-save-idx="${r._idx}" data-pool="active" ${
            r._saving || (r._saved && r._saved_pool === "active") ? "disabled" : ""
          }>${r._saving ? "入库中…" : r._saved && r._saved_pool === "active" ? "已入活跃库" : "加入活跃库"}</button>`
        : "";
      const saveOfflineBtn = canSaveOffline
        ? `<button type="button" class="btn-filter" data-save-idx="${r._idx}" data-pool="offline" ${
            r._saving ? "disabled" : ""
          }>${r._saving ? "入库中…" : r._saved && r._saved_pool === "offline" ? "已入离线库" : "加入离线库"}</button>`
        : "";

      // 协议下拉：测活探测到的支持协议
      const modes = Array.isArray(r.modes_list)
        ? r.modes_list
        : (r.modes_detail || []).filter((d) => d && d.ok).map((d) => d.mode);
      const modeOpts = (modes || [])
        .map((m) => {
          const label =
            (r.modes_detail || []).find((d) => d.mode === m)?.label ||
            ({
              openai_chat: "OpenAI Chat",
              openai_responses: "OpenAI Responses",
              xai_chat: "xAI/Grok",
              anthropic_messages: "Anthropic",
            }[m] || m);
          const sel = m === (r.mode || "") ? " selected" : "";
          return `<option value="${escapeHtml(m)}"${sel}>${escapeHtml(label)}</option>`;
        })
        .join("");
      const modeSelect =
        modeOpts
          ? `<select data-mode-idx="${r._idx}" title="默认协议" style="max-width:160px;border:1px solid var(--border);border-radius:8px;background:#0f1730;color:var(--text);padding:4px 6px;font-size:11px">
              ${modeOpts}
            </select>`
          : "";

      const msg = r.message ? `<div class="row-msg">${escapeHtml(r.message)}</div>` : "";
      const logs = Array.isArray(r.logs) ? r.logs : [];
      const logHtml = logs.length
        ? `<div class="row-log">${logs
            .slice(-40)
            .map((lg) => {
              const lv = lg.level || "info";
              return `<div class="lg ${escapeHtml(lv)}">[${escapeHtml(lg.stage || "-")}] ${escapeHtml(lg.message || "")}</div>`;
            })
            .join("")}</div>`
        : r.status === "running"
          ? `<div class="row-log"><div class="lg info">等待进度…</div></div>`
          : "";
      const chatMs = r.chat_latency_ms != null ? r.chat_latency_ms : r.latency_ms;
      const totalMs = r.latency_ms;
      const speedChip =
        chatMs != null
          ? `<span class="chip speed ${latencyClass(chatMs)}">响应 ${formatLatency(chatMs)}</span>`
          : "";
      const totalChip =
        totalMs != null && r.chat_latency_ms != null
          ? `<span class="chip">总耗时 ${formatLatency(totalMs)}</span>`
          : totalMs != null && r.chat_latency_ms == null
            ? `<span class="chip speed ${latencyClass(totalMs)}">耗时 ${formatLatency(totalMs)}</span>`
            : "";
      const meta = [
        r.model_used || "-",
        r.api_key_preview || maskKey(r.api_key),
      ].join(" · ");

      return `<div class="row ${rowClass}">
      <div class="row-top">
        <div class="row-title"><span class="${modeClass}">${escapeHtml(modeLabel)}</span>${escapeHtml(r.base_url)}</div>
        <span class="pill ${st === "no_quota" ? "no-quota" : st}">${pill}</span>
      </div>
      <div class="row-meta"><span>${escapeHtml(meta)}</span>${modeSelect}${filterBtn}${saveActiveBtn}${saveOfflineBtn}</div>
      <div class="steps-mini">
        <span class="${mChip}">列表 ${r.models_step || "-"} ${r.models_status != null ? "HTTP" + r.models_status : ""}${
          r.models_latency_ms != null ? " · " + formatLatency(r.models_latency_ms) : ""
        }</span>
        <span class="${cChip}">对话 ${r.chat_step || "-"} ${r.chat_status != null ? "HTTP" + r.chat_status : ""}</span>
        ${speedChip}${totalChip}
      </div>
      ${modesHtml}
      ${msg}${logHtml}${modelsHtml}${workingHtml}${replyHtml}
    </div>`;
    })
    .join("");

  document.querySelectorAll("[data-filter-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-filter-idx"));
      filterModelsForRow(idx);
    });
  });
  document.querySelectorAll("[data-save-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-save-idx"));
      const pool = btn.getAttribute("data-pool") || "active";
      saveRowToDb(idx, pool);
    });
  });
  document.querySelectorAll("[data-mode-idx]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const idx = Number(sel.getAttribute("data-mode-idx"));
      if (results[idx]) {
        results[idx].mode = sel.value;
        const d = (results[idx].modes_detail || []).find((x) => x.mode === sel.value);
        results[idx].mode_label = d?.label || sel.value;
      }
    });
  });
  setStats();
}

function payloadFromResult(r, pool = "active") {
  const modes =
    Array.isArray(r.modes_list) && r.modes_list.length
      ? r.modes_list
      : (r.modes_detail || []).filter((d) => d && d.ok).map((d) => d.mode);
  return {
    base_url: r.base_url,
    api_key: r.api_key,
    pool,
    mode: r.mode || "",
    mode_label: r.mode_label || "",
    model_used: r.model_used || "",
    modes_list: modes,
    models_count: r.models_count || 0,
    models_sample: r.models_sample || "",
    models_list: r.models || r.models_list || [],
    working_models: r.working_models || [],
    reply: r.reply || "",
    latency_ms: r.chat_latency_ms || r.latency_ms || 0,
    chat_latency_ms: r.chat_latency_ms || r.latency_ms || 0,
    last_status: r.status || pool,
    last_message: r.message || "",
    note: "",
  };
}

async function saveRowToDb(idx, pool = "active") {
  const r = results[idx];
  if (!r || r._saving) return;
  if (pool === "active" && (r.status !== "pass" || !r.chat_ok)) {
    alert("只有测活通过（能对话）的才能进活跃库；失败的请点「加入离线库」");
    return;
  }
  r._saving = true;
  renderResults();
  try {
    const resp = await fetch("/api/db/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payloadFromResult(r, pool)),
    });
    const data = await resp.json();
    if (data.ok) {
      r._saved = true;
      r._saved_pool = pool;
      r._db_id = data.item && data.item.id;
      refreshDbBadge();
    } else {
      alert(data.message || "入库失败");
    }
  } catch (e) {
    alert("入库失败: " + (e.message || e));
  }
  r._saving = false;
  renderResults();
}

async function saveAllOkToDb() {
  const list = results.filter((r) => r.status === "pass" && r.chat_ok && !(r._saved && r._saved_pool === "active"));
  if (!list.length) {
    alert("没有可入活跃库的可用结果（PASS 且未入库）");
    return;
  }
  let ok = 0;
  let fail = 0;
  for (const r of list) r._saving = true;
  renderResults();
  for (const r of list) {
    try {
      const resp = await fetch("/api/db/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payloadFromResult(r, "active")),
      });
      const data = await resp.json();
      if (data.ok) {
        r._saved = true;
        r._saved_pool = "active";
        r._db_id = data.item && data.item.id;
        ok++;
      } else fail++;
    } catch {
      fail++;
    }
    r._saving = false;
  }
  renderResults();
  refreshDbBadge();
  alert(`活跃库入库：成功 ${ok}，失败 ${fail}`);
}

async function refreshDbBadge() {
  try {
    const r = await fetch("/api/db/stats", { cache: "no-store" });
    const j = await r.json();
    if ($("dbCount")) $("dbCount").textContent = (j.total || 0) + " 条";
    const btn = $("btnShowDb");
    if (btn && j.total != null) btn.textContent = `本地库(${j.total})`;
  } catch {
    /* ignore */
  }
}

async function loadDbList() {
  const box = $("dbList");
  if (!box) return;
  box.innerHTML = `<div class="db-empty">加载中…</div>`;
  try {
    const r = await fetch("/api/db/list?limit=300", { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) {
      box.innerHTML = `<div class="db-empty">${escapeHtml(j.message || "加载失败")}</div>`;
      return;
    }
    if ($("dbCount")) $("dbCount").textContent = (j.total || 0) + " 条";
    const btn = $("btnShowDb");
    if (btn) btn.textContent = `本地库(${j.total || 0})`;
    if (!j.items || !j.items.length) {
      box.innerHTML = `<div class="db-empty">暂无入库记录</div>`;
      return;
    }
    box.innerHTML = j.items
      .map((it) => {
        const wm = Array.isArray(it.working_models)
          ? it.working_models
              .map((w) => (typeof w === "string" ? w : w.model || ""))
              .filter(Boolean)
              .slice(0, 8)
              .join(", ")
          : "";
        return `<div class="db-row" data-db-id="${it.id}">
          <div class="t">${escapeHtml(it.base_url)}</div>
          <div class="m">key=${escapeHtml(it.api_key_preview || maskKey(it.api_key))} · ${escapeHtml(
            it.mode_label || it.mode || "-"
          )} · ${escapeHtml(it.model_used || "-")} · ${escapeHtml(it.updated_at || "")}</div>
          ${wm ? `<div class="m">可用模型: ${escapeHtml(wm)}</div>` : ""}
          <div class="acts">
            <button type="button" class="btn-filter" data-db-copy="${it.id}">复制</button>
            <button type="button" class="btn-filter" data-db-del="${it.id}">删除</button>
          </div>
        </div>`;
      })
      .join("");

    // 缓存完整 key 供复制（list 默认带 key）
    window.__dbItems = {};
    for (const it of j.items) window.__dbItems[it.id] = it;

    box.querySelectorAll("[data-db-copy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number(btn.getAttribute("data-db-copy"));
        const it = (window.__dbItems || {})[id];
        if (!it) return;
        copyText(`${it.base_url}\t${it.api_key}\t${it.mode_label || it.mode || ""}\t${it.model_used || ""}`);
        alert("已复制 1 条");
      });
    });
    box.querySelectorAll("[data-db-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.getAttribute("data-db-del"));
        if (!confirm("确定从本地库删除这条？")) return;
        try {
          const resp = await fetch("/api/db/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id }),
          });
          const data = await resp.json();
          if (!data.ok) alert(data.message || "删除失败");
          loadDbList();
        } catch (e) {
          alert("删除失败: " + (e.message || e));
        }
      });
    });
  } catch (e) {
    box.innerHTML = `<div class="db-empty">加载失败: ${escapeHtml(e.message || e)}</div>`;
  }
}

async function filterModelsForRow(idx) {
  const r = results[idx];
  if (!r || !r.base_url || !r.api_key || r._filtering) return;
  r._filtering = true;
  renderResults();
  try {
    const timeout = Math.max(5, Math.min(90, Number($("timeout").value) || 25));
    const workers = Math.max(1, Math.min(8, Number($("workers").value) || 4));
    const prompt = $("prompt").value.trim() || "只回复一个字：好";
    const resp = await fetch("/api/filter_models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_url: r.base_url,
        api_key: r.api_key,
        timeout,
        workers,
        prompt,
        max_models: 40,
      }),
    });
    const data = await resp.json();
    r.working_models = data.working || [];
    r.models_tested_filter = data.models_tested || 0;
    if (data.ok && r.working_models.length) {
      r.message =
        (r.message ? r.message + " · " : "") +
        `筛选：${r.working_models.length} 个可用 / 测了 ${data.models_tested}`;
      // 若主测活没找到能聊的，但筛选到了，可把首个可用模型记上
      if (!r.chat_ok && r.working_models[0]) {
        r.model_used = r.working_models[0].model;
        r.mode_label = r.working_models[0].mode_label || r.mode_label;
      }
    } else if (data.fail_reason === "no_quota") {
      r.status = "no_quota";
      r.fail_reason = "no_quota";
      r.message = data.message || "无额度";
    } else {
      r.message = (r.message ? r.message + " · " : "") + (data.message || "未筛到可用模型");
    }
  } catch (e) {
    r.message = "筛选失败: " + (e.message || e);
  }
  r._filtering = false;
  renderResults();
}

async function checkServer() {
  try {
    const j = await apiJson("/api/ping");
    if (!j.ok) throw new Error("bad");
    $("serverDot").className = "dot";
    $("serverText").textContent = `后端 ${j.version || ""} · 清洗→模型→对话`;
    return true;
  } catch {
    $("serverDot").className = "dot off";
    $("serverText").textContent = "未连接 · python api_live_server.py";
    return false;
  }
}

/**
 * @param {"reparse"|"table"} source
 *  reparse: 先按左侧原文完整重洗再测（默认，按钮「开始测活」）
 *  table:   用当前可编辑表（含手动改动）直接测（按钮「用当前表测活」）
 */
async function runChecks(source = "table") {
  if (running) return;

  let list = loadTargetsFromStorage();
  setStep(2);

  if (!list.length) {
    results = [];
    renderResults();
    alert("暂无测活目标。请先到「数据清洗」页生成标准表。");
    return;
  }
  if (!(await checkServer())) {
    alert("请先启动：python api_live_server.py\n打开 http://127.0.0.1:8765");
    return;
  }

  const doModels = $("doModels").checked;
  const doChat = $("doChat").checked;
  if (!doModels && !doChat) {
    alert("请至少勾选：拉模型列表 或 对话测试");
    return;
  }

  running = true;
  stopRequested = false;
  activeJobIds = new Set();
  $("btnRun").disabled = true;
  $("btnRun").textContent = "测活中…";
  if ($("btnStop")) $("btnStop").disabled = false;
  if ($("btnApplyClean")) $("btnApplyClean").disabled = true;
  if ($("btnParse")) $("btnParse").disabled = true;
  if ($("btnReparse")) $("btnReparse").disabled = true;
  $("serverDot").className = "dot busy";
  setStep(doModels ? 2 : 3);

  const timeout = Math.max(5, Math.min(60, Number($("timeout").value) || 12));
  const workers = Math.max(1, Math.min(20, Number($("workers").value) || 6));
  const maxModels = Math.max(1, Math.min(12, Number($("maxModels")?.value) || 5));
  const model = $("model").value.trim();
  const prompt = $("prompt").value.trim() || "只回复一个字：好";
  // 前端总超时：避免一直 RUN 无结果
  const clientTimeoutMs = Math.min(90000, Math.max(25000, timeout * 1000 * 4 + 10000));

  results = list.map((x, idx) => ({
    ...x,
    _idx: idx,
    status: "pending",
    models_step: doModels ? "pending" : "skip",
    chat_step: doChat ? "pending" : "skip",
    models_status: null,
    chat_status: null,
    models_count: 0,
    models_sample: "",
    models_tried_count: 0,
    model_used: "",
    mode: "",
    mode_label: "",
    modes_detail: [],
    working_models: [],
    latency_ms: null,
    message: "",
    reply: "",
    api_key_preview: maskKey(x.api_key),
  }));
  renderResults();

  let cursor = 0;
  async function worker() {
    while (cursor < results.length) {
      if (stopRequested) break;
      const i = cursor++;
      if (stopRequested) {
        results[i].status = "fail";
        results[i].message = "用户终止（未开始）";
        results[i].fail_reason = "cancelled";
        results[i].logs = [{ level: "warn", stage: "cancel", message: "用户终止（未开始）" }];
        renderResults();
        continue;
      }
      results[i].status = "running";
      if (doModels) results[i].models_step = "run";
      results[i].logs = [{ level: "info", stage: "init", message: "提交测活任务…" }];
      results[i].message = "测活中：拉模型列表 → 试对话…";
      results[i].job_id = "";
      renderResults();
      $("serverText").textContent = `测活中 ${i + 1}/${results.length}…`;

      const payload = {
        base_url: results[i].base_url,
        api_key: results[i].api_key,
        protocol: results[i].protocol,
        model,
        timeout,
        prompt,
        name: results[i].name,
        skip_models: !doModels,
        skip_chat: !doChat,
        max_models: maxModels,
        probe_all_modes: false,
      };

      let jobId = "";
      try {
        // 1) 启动异步任务
        const startResp = await fetch("/api/check_job", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!startResp.ok) throw new Error("启动任务失败 HTTP " + startResp.status);
        const startData = await startResp.json();
        jobId = startData.job_id || startData.id;
        if (!jobId) throw new Error("未返回 job_id");
        results[i].job_id = jobId;
        activeJobIds.add(jobId);

        // 若在启动后立刻点了停止，马上取消
        if (stopRequested) {
          await fetch("/api/check_job/cancel", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: jobId }),
          }).catch(() => {});
        }

        results[i].logs.push({ level: "info", stage: "init", message: `任务已创建 ${jobId}` });
        renderResults();

        // 2) 轮询进度
        let after = 0;
        const startedAt = Date.now();
        let finalData = null;
        while (Date.now() - startedAt < clientTimeoutMs) {
          if (stopRequested) {
            // 请求后端终止，并继续轮询一小会儿拿 cancelled 状态
            await fetch("/api/check_job/cancel", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: jobId }),
            }).catch(() => {});
          }
          await new Promise((r) => setTimeout(r, 300));
          const pr = await fetch(`/api/check_job?id=${encodeURIComponent(jobId)}&after=${after}`, {
            cache: "no-store",
          });
          if (!pr.ok) throw new Error("轮询失败 HTTP " + pr.status);
          const pj = await pr.json();
          if (!pj.ok) throw new Error(pj.message || "任务不存在");

          const newLogs = Array.isArray(pj.logs) ? pj.logs : [];
          if (newLogs.length) {
            if (!Array.isArray(results[i].logs)) results[i].logs = [];
            results[i].logs.push(...newLogs);
            const last = newLogs[newLogs.length - 1];
            if (last && last.message) results[i].message = last.message;
            if (last && last.stage === "models" && last.level === "ok") {
              results[i].models_step = "ok";
            }
            if (last && last.stage === "chat" && last.level === "ok") {
              results[i].chat_step = "ok";
            }
            renderResults();
          }
          after = pj.next_after || after;

          if (pj.status === "done") {
            finalData = pj.result;
            break;
          }
          if (pj.status === "cancelled") {
            finalData = pj.result || {
              ok: false,
              cancelled: true,
              fail_reason: "cancelled",
              message: "用户终止",
              logs: results[i].logs || [],
            };
            break;
          }
          if (pj.status === "error") {
            throw new Error(pj.error || "任务失败");
          }
          // 停止后给后端一点时间收尾，最多再等 2 秒
          if (stopRequested && Date.now() - startedAt > 2000 && !finalData) {
            finalData = {
              ok: false,
              cancelled: true,
              fail_reason: "cancelled",
              message: "用户终止",
              logs: results[i].logs || [],
            };
            break;
          }
        }

        if (!finalData) {
          // 超时也尝试取消后端任务
          await fetch("/api/check_job/cancel", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: jobId }),
          }).catch(() => {});
          throw new Error(`前端超时（>${Math.round(clientTimeoutMs / 1000)}s）`);
        }
        applyCheckResult(i, finalData, doModels, doChat);
        if (finalData.cancelled || finalData.fail_reason === "cancelled") {
          results[i].status = "cancelled";
          results[i].fail_reason = "cancelled";
          results[i].message = "用户终止";
          results[i].chat_ok = false;
        }
      } catch (e) {
        results[i].status = stopRequested ? "cancelled" : "fail";
        results[i].models_step = results[i].models_step === "run" ? "fail" : results[i].models_step;
        results[i].chat_step = "fail";
        results[i].message = stopRequested
          ? "用户终止"
          : "请求失败: " + (e.message || e);
        results[i].fail_reason = stopRequested ? "cancelled" : "fail";
        if (!Array.isArray(results[i].logs)) results[i].logs = [];
        results[i].logs.push({
          level: stopRequested ? "warn" : "error",
          stage: stopRequested ? "cancel" : "done",
          message: results[i].message,
        });
      } finally {
        if (jobId) activeJobIds.delete(jobId);
      }
      renderResults();
    }
  }

  function applyCheckResult(i, data, doModels, doChat) {
    results[i].status = statusOf(data);
    results[i].models_ok = !!data.models_ok;
    results[i].chat_ok = !!data.chat_ok;
    results[i].models_step = !doModels ? "skip" : data.models_ok ? "ok" : "fail";
    results[i].chat_step = !doChat
      ? "skip"
      : data.chat_ok
        ? "ok"
        : String(data.chat_message || "").includes("跳过")
          ? "skip"
          : "fail";
    results[i].models_status = data.models_status;
    results[i].chat_status = data.chat_status;
    results[i].models_count = data.models_count || 0;
    results[i].models_sample = data.models_sample || "";
    results[i].models_tried_count =
      data.models_tried_count || (data.models_tried || []).length || 0;
    results[i].model_used = data.model_used || "";
    results[i].latency_ms = data.latency_ms;
    results[i].chat_latency_ms = data.chat_latency_ms;
    results[i].models_latency_ms = data.models_latency_ms;
    results[i].message = data.message || "";
    results[i].reply = data.reply || "";
    results[i].api_key_preview = data.api_key_preview || maskKey(results[i].api_key);
    results[i].protocol = data.protocol || results[i].protocol;
    results[i].mode = data.mode || "";
    results[i].mode_label = data.mode_label || "";
    results[i].modes_detail = data.modes_detail || [];
    results[i].modes_tried = data.modes_tried || [];
    results[i].modes_list = data.modes_list || [];
    results[i].supported_modes = data.supported_modes || [];
    results[i].fail_reason = data.fail_reason || "";
    results[i].logs = Array.isArray(data.logs) ? data.logs : results[i].logs || [];
    results[i]._idx = i;
  }

  if (doModels) setStep(2);
  await Promise.all(Array.from({ length: Math.min(workers, results.length) }, () => worker()));
  // 停止后：把还没跑的 pending 标记为已终止
  if (stopRequested) {
    for (const r of results) {
      if (r.status === "pending" || r.status === "running") {
        r.status = "cancelled";
        r.fail_reason = "cancelled";
        r.message = r.message || "用户终止";
        if (!Array.isArray(r.logs)) r.logs = [];
        r.logs.push({ level: "warn", stage: "cancel", message: "用户终止" });
      }
    }
    renderResults();
  }
  if (doChat) setStep(3);
  for (let i = 1; i <= 3; i++) $("step" + i).classList.add("done");

  running = false;
  stopRequested = false;
  activeJobIds = new Set();
  $("btnRun").disabled = false;
  $("btnRun").textContent = "开始测活";
  if ($("btnStop")) {
    $("btnStop").disabled = true;
    $("btnStop").textContent = "停止";
  }
  if ($("btnApplyClean")) $("btnApplyClean").disabled = false;
  if ($("btnParse")) $("btnParse").disabled = false;
  if ($("btnReparse")) $("btnReparse").disabled = false;
  const ok = results.filter((r) => r.status === "pass").length;
  const half = results.filter((r) => r.status === "half").length;
  const noq = results.filter((r) => r.status === "no_quota").length;
  const cancelled = results.filter((r) => r.fail_reason === "cancelled").length;
  $("serverDot").className = "dot";
  $("serverText").textContent = cancelled
    ? `已停止 · 可用 ${ok} · 终止 ${cancelled} · 共 ${results.length}`
    : `完成 · 可用 ${ok} · 无额度 ${noq} · 半可用 ${half} · 共 ${results.length}`;
}

async function stopChecks() {
  if (!running) return;
  stopRequested = true;
  if ($("btnStop")) {
    $("btnStop").disabled = true;
    $("btnStop").textContent = "停止中…";
  }
  $("serverText").textContent = "正在终止测活…";
  // 通知后端取消所有进行中任务
  const ids = [...activeJobIds];
  try {
    if (ids.length) {
      await Promise.all(
        ids.map((id) =>
          fetch("/api/check_job/cancel", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id }),
          }).catch(() => {})
        )
      );
    } else {
      await fetch("/api/check_job/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }).catch(() => {});
    }
  } catch (_) {}
  // 结果行即时提示
  for (const r of results) {
    if (r.status === "running" || r.status === "pending") {
      if (!Array.isArray(r.logs)) r.logs = [];
      r.logs.push({ level: "warn", stage: "cancel", message: "收到终止请求…" });
      r.message = "正在终止…";
    }
  }
  renderResults();
}


function bind() {
  loadTargetsFromStorage();

  $("btnRun").onclick = () => runChecks("table");
  if ($("btnStop")) $("btnStop").onclick = () => stopChecks();
  if ($("btnReload")) $("btnReload").onclick = () => {
    loadTargetsFromStorage();
    if (typeof toast === "function") toast("已刷新目标 " + parsed.length + " 个", "ok");
  };

  $("btnCopyOk").onclick = () => {
    const lines = results
      .filter((r) => r.status === "pass")
      .map(
        (r) =>
          `${r.base_url}\t${r.api_key}\t${r.mode_label || r.protocol || "auto"}\t${r.status}\tmodels=${r.models_count || 0}`,
      );
    if (!lines.length) return alert("暂无可用（无额度/失败的不复制）");
    copyText(lines.join("\n"));
    alert("已复制 " + lines.length + " 条可用");
  };

  if ($("btnSaveAllOk")) $("btnSaveAllOk").onclick = () => saveAllOkToDb();

  setStep(2);
  checkServer();
  refreshDbBadge();
  // 回到本页时再读一次
  window.addEventListener("focus", () => {
    if (!running) loadTargetsFromStorage();
  });

  // 上游缓存「选中数据测试」：带入目标后按当前参数自动开测
  try {
    const auto =
      sessionStorage.getItem("live_auto_test") === "1" ||
      /(?:\?|&)autotest=1(?:&|$)/.test(location.search || "");
    if (auto) {
      sessionStorage.removeItem("live_auto_test");
      const n = Number(sessionStorage.getItem("live_auto_test_count") || "0") || parsed.length;
      sessionStorage.removeItem("live_auto_test_count");
      try {
        history.replaceState(null, "", location.pathname || "/");
      } catch (_) {}
      if ($("serverText")) {
        $("serverText").textContent = `已载入 ${parsed.length || n} 条 · 自动测活…`;
      }
      setTimeout(() => {
        if (running) return;
        if (!parsed.length) loadTargetsFromStorage();
        if (parsed.length) runChecks("table");
        else if (typeof toast === "function") toast("未找到测活目标", "warn");
      }, 350);
    }
  } catch (_) {}
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { loadTargetsFromStorage };
}
