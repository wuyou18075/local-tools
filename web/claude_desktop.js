/* Claude Desktop 配置管理：读取 CC Switch 的 Claude providers 列表 */
(function () {
  "use strict";

  let items = [];
  let filtered = [];
  let selected = new Set();
  let dbPath = "";
  const APP_TYPE = (window.CCS_APP_TYPE || "claude-desktop");

  function setStatus(msg, ok) {
    const el = $("actionStatus");
    if (!el) return;
    el.textContent = msg || "";
    el.style.color = ok === false ? "var(--fail)" : ok === true ? "var(--ok)" : "var(--muted)";
  }

  function selIds() {
    return Array.from(selected);
  }

  async function ping() {
    try {
      const j = await apiJson("/api/ping");
      $("serverDot").className = "dot";
      $("serverText").textContent = "已连接 " + (j.version || "");
    } catch {
      $("serverDot").className = "dot off";
      $("serverText").textContent = "未连接";
    }
  }

  function displayName(it) {
    return String((it && (it.name || it.notes)) || "").trim() || (it && it.id) || "";
  }

  function configJson(it) {
    const settings = it.settings_config || {};
    const env = (settings && settings.env) || {};
    return {
      id: it.id,
      name: displayName(it),
      app_type: it.app_type || "claude",
      is_current: !!it.is_current,
      in_failover_queue: !!it.in_failover_queue,
      base_url: it.base_url || env.ANTHROPIC_BASE_URL || "",
      api_key: it.api_key || env.ANTHROPIC_AUTH_TOKEN || env.ANTHROPIC_API_KEY || "",
      api_key_preview: it.api_key_preview || maskKey(it.api_key),
      model: it.model || it.model_used || env.ANTHROPIC_MODEL || env.ANTHROPIC_DEFAULT_SONNET_MODEL || "",
      notes: it.notes || "",
      website_url: it.website_url || "",
      category: it.category || "",
      created_at: it.created_at || "",
      sort_index: it.sort_index,
      source: it.source || (it.meta && it.meta.source) || "",
      liveProxyId: it.liveProxyId || it.live_id || (it.meta && it.meta.liveProxyId) || null,
      modes_list: it.modes_list || (it.meta && it.meta.modes_list) || [],
      latency_ms: it.latency_ms || (it.meta && it.meta.latency_ms) || 0,
      settings_config: settings,
      meta: it.meta || {},
      env: {
        ANTHROPIC_BASE_URL: env.ANTHROPIC_BASE_URL || it.base_url || "",
        ANTHROPIC_API_KEY: env.ANTHROPIC_API_KEY || env.ANTHROPIC_AUTH_TOKEN || it.api_key || "",
        ANTHROPIC_AUTH_TOKEN: env.ANTHROPIC_AUTH_TOKEN || env.ANTHROPIC_API_KEY || it.api_key || "",
        ANTHROPIC_MODEL: env.ANTHROPIC_MODEL || env.ANTHROPIC_DEFAULT_SONNET_MODEL || it.model || "",
        ANTHROPIC_DEFAULT_SONNET_MODEL: env.ANTHROPIC_DEFAULT_SONNET_MODEL || it.model || "",
      },
    };
  }

  function applyFilter() {
    const q = (($("q") && $("q").value) || "").trim().toLowerCase();
    const fe = ($("filterEn") && $("filterEn").value) || "";
    filtered = items.filter((it) => {
      const cur = Number(it.is_current || 0) === 1;
      if (fe === "1" && !cur) return false;
      if (fe === "0" && cur) return false;
      if (!q) return true;
      const blob = [
        it.name,
        it.notes,
        it.base_url,
        it.api_key,
        it.api_key_preview,
        it.model,
        it.id,
        it.source,
      ]
        .join(" ")
        .toLowerCase();
      return blob.includes(q);
    });
  }

  function findItem(id) {
    return items.find((x) => String(x.id) === String(id));
  }

  function renderList() {
    applyFilter();
    const box = $("list");
    if (!box) return;
    if ($("totalPill")) $("totalPill").textContent = String(items.length);
    if ($("enPill")) {
      $("enPill").textContent = String(items.filter((x) => Number(x.is_current || 0) === 1).length);
    }
    if (!filtered.length) {
      box.innerHTML =
        '<div class="empty">未读到该类型配置（' + APP_TYPE + '）。<br/>请确认 CC Switch 中已添加，且 app_type 匹配。名称如「g4f.space大善人」会出现在这里。</div>';
      return;
    }
    box.innerHTML = filtered
      .map((it) => {
        const id = String(it.id);
        const checked = selected.has(id) ? "checked" : "";
        const cur = Number(it.is_current || 0) === 1;
        function badge(st, label) {
          if (!st) return "";
          let cls = "st";
          if (st === "pass") cls += " pass";
          else if (st === "unknown") cls += " unknown";
          else if (st === "running") cls += " run";
          else cls += " fail";
          return `<span class="${cls}">${label}</span>`;
        }
        const stHtml =
          badge(it._reach_status, "可达") +
          badge(it._key_status, "Key") +
          badge(it._chat_status, "通话") +
          (it._probe_status === "running" ? badge("running", "测中") : "");
        const bits = [];
        if (it._reach_message) bits.push("可达: " + it._reach_message + (it._reach_ms ? " " + Math.round(it._reach_ms) + "ms" : ""));
        if (it._key_message) bits.push("Key: " + it._key_message + (it._key_ms ? " " + Math.round(it._key_ms) + "ms" : ""));
        if (it._chat_message) bits.push("通话: " + it._chat_message + (it._chat_ms ? " " + Math.round(it._chat_ms) + "ms" : ""));
        if (!bits.length && it._probe_message) bits.push(it._probe_message + (it._probe_ms ? " · " + Math.round(it._probe_ms) + "ms" : ""));
        const probeMsg = bits.length
          ? `<div class="note">${bits.map((x) => escapeHtml(x)).join("<br/>")}</div>`
          : "";
        const nm = displayName(it);
        const confText = JSON.stringify(configJson(it), null, 2);
        const src = it.source ? `<span>source=${escapeHtml(it.source)}</span>` : "";
        return `<div class="row${cur ? " cur" : ""}" data-id="${escapeHtml(id)}">
          <label class="chk"><input type="checkbox" data-sel="${escapeHtml(id)}" ${checked} /></label>
          <div class="main-col">
            <div class="name">${escapeHtml(nm)} ${stHtml}${
              cur ? ' <span class="st pass">当前</span>' : ""
            }</div>
            <div class="url">${escapeHtml(it.base_url || "")}</div>
            <div class="meta">
              <span>${escapeHtml(id)}</span>
              <span>${escapeHtml(it.api_key_preview || maskKey(it.api_key))}</span>
              <span>model=${escapeHtml(it.model || "-")}</span>
              ${src}
              ${it.latency_ms ? `<span>${Math.round(it.latency_ms)}ms</span>` : ""}
              ${Number(it.in_failover_queue || 0) === 1 ? "<span>failover</span>" : ""}
            </div>
            ${probeMsg}
            <div class="json-box" id="json-${escapeHtml(id)}">
              <div class="jh"><span>CC Switch 配置 JSON 细节</span>
                <button class="btn sm g" type="button" data-copy-json="${escapeHtml(id)}">复制 JSON</button>
              </div>
              <pre id="json-pre-${escapeHtml(id)}">${escapeHtml(confText)}</pre>
            </div>
            <div class="edit-box" id="edit-${escapeHtml(id)}">
              <div class="erow">
                <div><label style="font-size:11px;color:var(--muted)">名称</label>
                  <input data-e-name="${escapeHtml(id)}" value="${escapeHtml(nm)}" /></div>
                <div><label style="font-size:11px;color:var(--muted)">模型</label>
                  <input data-e-model="${escapeHtml(id)}" value="${escapeHtml(it.model || "")}" /></div>
              </div>
              <div class="erow" style="margin-top:6px">
                <div><label style="font-size:11px;color:var(--muted)">Base URL</label>
                  <input data-e-url="${escapeHtml(id)}" value="${escapeHtml(it.base_url || "")}" /></div>
                <div><label style="font-size:11px;color:var(--muted)">API Key</label>
                  <input data-e-key="${escapeHtml(id)}" value="${escapeHtml(it.api_key || "")}" /></div>
              </div>
              <div class="erow" style="margin-top:6px">
                <div><label style="font-size:11px;color:var(--muted)">备注</label>
                  <input data-e-note="${escapeHtml(id)}" value="${escapeHtml(it.notes || "")}" /></div>
                <div style="display:flex;align-items:end;gap:6px">
                  <button class="btn sm ok" type="button" data-save="${escapeHtml(id)}">保存修改</button>
                  <button class="btn sm g" type="button" data-cancel="${escapeHtml(id)}">取消</button>
                </div>
              </div>
            </div>
          </div>
          <div class="acts">
            <button class="btn sm ${cur ? "g" : "ok"}" type="button" data-switch="${escapeHtml(id)}">${
              cur ? "当前" : "设为当前"
            }</button>
            <button class="btn sm g" type="button" data-reach="${escapeHtml(id)}" title="只测 URL 是否可达">测可达</button>
            <button class="btn sm g" type="button" data-key="${escapeHtml(id)}" title="用配置内 URL+Key 探测">测 Key</button>
            <button class="btn sm" type="button" data-chat="${escapeHtml(id)}" title="用 JSON 里模型名+类型测通话，通一个即成功">测通话</button>
            <button class="btn sm g" type="button" data-json="${escapeHtml(id)}">JSON</button>
            <button class="btn sm g" type="button" data-edit="${escapeHtml(id)}">改</button>
            <button class="btn sm g" type="button" data-copy="${escapeHtml(id)}">复制</button>
          </div>
        </div>`;
      })
      .join("");

    box.querySelectorAll("input[data-sel]").forEach((el) => {
      el.addEventListener("change", () => {
        const id = el.getAttribute("data-sel");
        if (el.checked) selected.add(id);
        else selected.delete(id);
      });
    });
    box.querySelectorAll("[data-switch]").forEach((el) => {
      el.addEventListener("click", () => switchTo(el.getAttribute("data-switch")));
    });
    box.querySelectorAll("[data-reach]").forEach((el) => {
      el.addEventListener("click", () => testReach(el.getAttribute("data-reach")));
    });
    box.querySelectorAll("[data-key]").forEach((el) => {
      el.addEventListener("click", () => testKey(el.getAttribute("data-key")));
    });
    box.querySelectorAll("[data-chat]").forEach((el) => {
      el.addEventListener("click", () => testChat(el.getAttribute("data-chat")));
    });
    box.querySelectorAll("[data-json]").forEach((el) => {
      el.addEventListener("click", () => {
        const id = el.getAttribute("data-json");
        const boxEl = document.getElementById("json-" + id);
        if (boxEl) boxEl.classList.toggle("show");
      });
    });
    box.querySelectorAll("[data-copy-json]").forEach((el) => {
      el.addEventListener("click", () => {
        const id = el.getAttribute("data-copy-json");
        const it = findItem(id);
        if (!it) return;
        copyText(JSON.stringify(configJson(it), null, 2));
        setStatus("已复制 JSON · " + displayName(it), true);
      });
    });
    box.querySelectorAll("[data-edit]").forEach((el) => {
      el.addEventListener("click", () => {
        const id = el.getAttribute("data-edit");
        const boxEl = document.getElementById("edit-" + id);
        if (boxEl) boxEl.classList.toggle("show");
      });
    });
    box.querySelectorAll("[data-cancel]").forEach((el) => {
      el.addEventListener("click", () => {
        const id = el.getAttribute("data-cancel");
        const boxEl = document.getElementById("edit-" + id);
        if (boxEl) boxEl.classList.remove("show");
      });
    });
    box.querySelectorAll("[data-save]").forEach((el) => {
      el.addEventListener("click", () => saveEdit(el.getAttribute("data-save")));
    });
    box.querySelectorAll("[data-copy]").forEach((el) => {
      el.addEventListener("click", () => copyOne(el.getAttribute("data-copy")));
    });
  }

  async function loadList() {
    setStatus("读取 CC Switch · " + APP_TYPE + " …");
    try {
      const params = new URLSearchParams();
      params.set("app_type", APP_TYPE);
      if (dbPath) params.set("db_path", dbPath);
      const j = await apiJson("/api/ccswitch/list?" + params.toString());
      if (!j.ok && !j.found) {
        items = [];
        renderList();
        setStatus(j.message || "未找到 CC Switch 数据库", false);
        if ($("gwPill")) $("gwPill").textContent = "未找到库";
        if ($("pathSummary")) {
          $("pathSummary").textContent = (j.candidates || []).join(" | ") || "—";
        }
        return;
      }
      if (j.present_app_types && j.present_app_types.length && (!j.items || !j.items.length)) {
        setStatus(
          (j.message || "无数据") + " · 库内 app_type: " + j.present_app_types.join(", "),
          false,
        );
      }
      dbPath = j.db_path || dbPath;
      items = j.items || [];
      selected = new Set([...selected].filter((id) => items.some((x) => String(x.id) === String(id))));
      if ($("gwPill")) $("gwPill").textContent = dbPath ? dbPath.split(/[/\\]/).slice(-2).join("/") : "—";
      if ($("dbPath") && dbPath) $("dbPath").value = dbPath;
      if ($("pathSummary")) $("pathSummary").textContent = dbPath || "—";
      renderList();
      const cur = items.find((x) => Number(x.is_current || 0) === 1);
      setStatus(
        `${j.message || "已加载"} · 当前: ${cur ? displayName(cur) : "无"} · 切换后一般立即生效`,
        true,
      );
    } catch (e) {
      setStatus(e.message || "加载失败", false);
      if ($("list")) {
        $("list").innerHTML = `<div class="empty">${escapeHtml(e.message || "加载失败")}</div>`;
      }
    }
  }

  async function switchTo(id) {
    try {
      const j = await apiJson("/api/ccswitch/switch", {
        method: "POST",
        body: { provider_id: id, db_path: dbPath },
      });
      setStatus(j.message || "已切换", !!j.ok);
      if (j.ok) await loadList();
    } catch (e) {
      setStatus(e.message || "切换失败", false);
    }
  }

  async function saveEdit(id) {
    const it = findItem(id);
    if (!it) return;
    const nameEl = document.querySelector(`[data-e-name="${id}"]`);
    const modelEl = document.querySelector(`[data-e-model="${id}"]`);
    const urlEl = document.querySelector(`[data-e-url="${id}"]`);
    const keyEl = document.querySelector(`[data-e-key="${id}"]`);
    const noteEl = document.querySelector(`[data-e-note="${id}"]`);
    const name = nameEl ? nameEl.value : "";
    const model = modelEl ? modelEl.value : "";
    const url = urlEl ? urlEl.value : "";
    const key = keyEl ? keyEl.value : "";
    const note = noteEl ? noteEl.value : "";
    try {
      const j = await apiJson("/api/ccswitch/update", {
        method: "POST",
        body: {
          provider_id: id,
          db_path: dbPath,
          name: (name || "").trim(),
          base_url: (url || "").trim(),
          api_key: (key || "").trim(),
          model: (model || "").trim(),
          notes: (note || "").trim(),
        },
      });
      setStatus(j.message || "已保存", !!j.ok);
      if (j.ok) await loadList();
    } catch (e) {
      setStatus(e.message || "保存失败", false);
    }
  }

  function copyOne(id) {
    const it = findItem(id);
    if (!it) return;
    copyText(
      `${displayName(it)}\t${it.base_url || ""}\t${it.api_key || ""}\t${it.model || ""}`,
    );
    setStatus("已复制 " + displayName(it), true);
  }

  function pickCreds(it) {
    const conf = configJson(it);
    const env = conf.env || {};
    return {
      base_url: conf.base_url || env.ANTHROPIC_BASE_URL || "",
      api_key: conf.api_key || env.ANTHROPIC_API_KEY || env.ANTHROPIC_AUTH_TOKEN || "",
      model:
        conf.model ||
        env.ANTHROPIC_MODEL ||
        env.ANTHROPIC_DEFAULT_SONNET_MODEL ||
        env.ANTHROPIC_DEFAULT_SONNET_MODEL_NAME ||
        "",
      // 模型类型/协议：优先 meta/settings，否则按 desktop 默认 anthropic
      protocol:
        (it.meta && (it.meta.apiFormat || it.meta.protocol || it.meta.mode)) ||
        (conf.settings_config && conf.settings_config.apiFormat) ||
        "anthropic",
      modes: Array.isArray(conf.modes_list) ? conf.modes_list : [],
    };
  }

  async function testReach(id) {
    const it = findItem(id);
    if (!it) return;
    const c = pickCreds(it);
    if (!c.base_url) return alert("配置缺少 URL");
    it._probe_status = "running";
    it._reach_status = "running";
    it._reach_message = "检测中…";
    renderList();
    try {
      const P = readParams();
      const j = await apiJson("/api/check_reach", {
        method: "POST",
        body: { base_url: c.base_url, timeout: P.timeout },
      });
      const ok = !!(j.ok || j.reach_ok || j.status === "pass");
      it._reach_status = ok ? "pass" : "fail";
      it._reach_message = j.message || (ok ? "可达" : "不可达");
      it._reach_ms = j.latency_ms || 0;
      it._probe_status = "";
      setStatus(displayName(it) + " · 可达: " + it._reach_message, ok);
      renderList();
      const ms = it._reach_ms ? " · " + Math.round(it._reach_ms) + "ms" : "";
      logMsg("可达", (ok ? "✓ " : "✗ ") + displayName(it) + " · " + it._reach_message + ms, ok ? "pass" : "fail");
    } catch (e) {
      it._reach_status = "fail";
      it._reach_message = e.message || "失败";
      it._probe_status = "";
      setStatus(it._reach_message, false);
      renderList();
      logMsg("可达", "✗ " + displayName(it) + " · " + (e.message || "失败"), "fail");
    }
  }

  async function testKey(id) {
    const it = findItem(id);
    if (!it) return;
    const c = pickCreds(it);
    if (!c.base_url || !c.api_key) return alert("配置缺少 URL 或 Key");
    it._probe_status = "running";
    it._key_status = "running";
    it._key_message = "用配置 URL+Key 探测中…";
    renderList();
    try {
      const P = readParams();
      const j = await apiJson("/api/check_key", {
        method: "POST",
        body: {
          base_url: c.base_url,
          api_key: c.api_key,
          protocol: c.protocol || "auto",
          timeout: P.timeout,
        },
      });
      // pass / unknown / auth / fail
      let st = j.status || (j.ok ? "pass" : "fail");
      if (st === "key_fail" || st === "auth") st = "fail";
      if (st === "reach_only") st = "unknown";
      it._key_status = st === "pass" ? "pass" : st === "unknown" ? "unknown" : "fail";
      it._key_message = j.message || st;
      it._key_ms = j.latency_ms || 0;
      it._probe_status = "";
      setStatus(displayName(it) + " · Key: " + it._key_message, st === "pass");
      renderList();
      const ms = it._key_ms ? " · " + Math.round(it._key_ms) + "ms" : "";
      const ic = it._key_status === "pass" ? "✓ " : it._key_status === "unknown" ? "· " : "✗ ";
      logMsg("Key", ic + displayName(it) + " · " + it._key_message + ms, it._key_status === "pass" ? "pass" : (it._key_status === "unknown" ? "info" : "fail"));
    } catch (e) {
      it._key_status = "fail";
      it._key_message = e.message || "失败";
      it._probe_status = "";
      setStatus(it._key_message, false);
      renderList();
      logMsg("Key", "✗ " + displayName(it) + " · " + (e.message || "失败"), "fail");
    }
  }

  function chatModesFor(c) {
    const p = String(c.protocol || "").toLowerCase();
    const modes = [];
    const push = (m) => {
      if (m && !modes.includes(m)) modes.push(m);
    };
    // 配置里的 modes
    for (const m of c.modes || []) push(String(m));
    // 按类型
    if (p.includes("anthropic") || p.includes("claude") || p === "auto" || !p) {
      push("anthropic_messages");
      push("openai_chat");
      push("openai_responses");
    } else if (p.includes("response")) {
      push("openai_responses");
      push("openai_chat");
    } else if (p.includes("xai") || p.includes("grok")) {
      push("xai_chat");
      push("openai_chat");
    } else {
      push("openai_chat");
      push("openai_responses");
      push("anthropic_messages");
    }
    return modes;
  }

  async function testChat(id) {
    const it = findItem(id);
    if (!it) return;
    const c = pickCreds(it);
    if (!c.base_url || !c.api_key) return alert("配置缺少 URL 或 Key");
    const P = readParams();
    const model = P.model || c.model;
    if (!model) {
      // 仍允许测：不指定模型时走自动探测
    }
    it._probe_status = "running";
    it._chat_status = "running";
    it._chat_message = model
      ? `用模型 ${model} 测通话…`
      : "配置无模型名，自动探测通话…";
    renderList();

    const modes = chatModesFor(c);
    let lastMsg = "";
    let lastMs = 0;
    let ok = false;
    let unknown = false;

    try {
      // 优先：固定模型 + 各协议，通一个即成功
      if (model) {
        for (const mode of modes) {
          try {
            const j = await apiJson("/api/check", {
              method: "POST",
              body: {
                base_url: c.base_url,
                api_key: c.api_key,
                model: model,
                protocol: mode,
                mode: mode,
                timeout: P.timeout,
                max_models: 1,
                prompt: P.prompt,
                skip_models: !P.doModels,
                skip_chat: !P.doChat,
                probe_all_modes: false,
                name: displayName(it),
              },
            });
            lastMsg = j.message || j.chat_message || j.models_message || "";
            lastMs = j.chat_latency_ms || j.latency_ms || 0;
            if (j.chat_ok || (j.ok === true && j.fail_reason !== "auth")) {
              ok = true;
              lastMsg = `通话成功 · ${mode} · ${model}` + (lastMsg ? " · " + lastMsg : "");
              break;
            }
            if (j.fail_reason === "auth") {
              lastMsg = "鉴权失败: " + (lastMsg || "auth");
              // 鉴权失败换协议通常无意义，但仍试下一个
            }
          } catch (e) {
            lastMsg = e.message || String(e);
          }
        }
      }

      // 无模型名或固定模型全失败：再跑一轮自动探测（可拉模型）
      if (!ok) {
        try {
          const j = await apiJson("/api/check", {
            method: "POST",
            body: {
              base_url: c.base_url,
              api_key: c.api_key,
              model: model || "",
              protocol: c.protocol || "auto",
              timeout: P.timeout,
              max_models: P.maxModels,
              prompt: P.prompt,
              skip_models: !P.doModels,
              skip_chat: !P.doChat,
              probe_all_modes: true,
              name: displayName(it),
            },
          });
          lastMsg = j.message || j.chat_message || lastMsg;
          lastMs = j.chat_latency_ms || j.latency_ms || lastMs;
          if (j.chat_ok || j.ok === true) {
            ok = true;
            const used = j.model_used || j.model || model || "";
            const mode = j.mode || j.mode_label || "";
            lastMsg = `通话成功` + (mode ? " · " + mode : "") + (used ? " · " + used : "");
          } else if (j.models_ok && !j.chat_ok) {
            unknown = true;
            lastMsg = j.chat_message || j.message || "列表通但通话未确认";
          } else if (j.fail_reason === "auth") {
            lastMsg = "鉴权失败: " + (j.message || "auth");
          }
        } catch (e) {
          lastMsg = e.message || String(e);
        }
      }

      it._chat_status = ok ? "pass" : unknown ? "unknown" : "fail";
      it._chat_message = lastMsg || (ok ? "成功" : "失败");
      it._chat_ms = lastMs;
      it._probe_status = "";
      setStatus(displayName(it) + " · 通话: " + it._chat_message, ok);
      renderList();
      const ms = it._chat_ms ? " · " + Math.round(it._chat_ms) + "ms" : "";
      const ic = ok ? "✓ " : unknown ? "· " : "✗ ";
      logMsg("通话", ic + displayName(it) + " · " + it._chat_message + ms, ok ? "pass" : (unknown ? "info" : "fail"));
    } catch (e) {
      it._chat_status = "fail";
      it._chat_message = e.message || "失败";
      it._probe_status = "";
      setStatus(it._chat_message, false);
      renderList();
      logMsg("通话", "✗ " + displayName(it) + " · " + (e.message || "失败"), "fail");
    }
  }

  async function batchRun(fn, label) {
    const ids = selIds();
    if (!ids.length) return alert("请先勾选");
    if (label) logMsg("批量", "→ " + label + " · 共 " + ids.length + " 条", "info");
    const t0 = Date.now();
    let ok = 0, bad = 0;
    for (const id of ids) {
      const it = findItem(id);
      // eslint-disable-next-line no-await-in-loop
      await fn(id);
      const after = it ? (it._chat_status || it._key_status || it._reach_status || "") : "";
      if (after === "pass") ok++;
      else if (after === "fail") bad++;
    }
    if (label) {
      const sec = Math.round((Date.now() - t0) / 100) / 10;
      logMsg("完成", "✓ " + label + " · " + ok + "通过 " + bad + "失败 · " + sec + "s", ok > 0 ? "pass" : "fail");
    }
  }

  async function testSelectedToLive() {
    const ids = selIds();
    if (!ids.length) return alert("请先勾选");
    const list = [];
    for (const id of ids) {
      const it = findItem(id);
      if (!it || !it.base_url || !it.api_key) continue;
      list.push({
        base_url: it.base_url,
        api_key: it.api_key,
        protocol: "auto",
        name: displayName(it),
      });
    }
    if (!list.length) return alert("勾选项缺少完整地址/Key");
    try {
      localStorage.setItem("live_clean_targets", JSON.stringify(list));
      sessionStorage.setItem("live_auto_test", "1");
      sessionStorage.setItem("live_auto_test_count", String(list.length));
    } catch (e) {
      return alert("写入目标失败: " + (e.message || e));
    }
    location.href = "/?autotest=1";
  }

  async function switchSelectedCurrent() {
    const ids = selIds();
    if (ids.length !== 1) return alert("请只勾选 1 条设为当前");
    await switchTo(ids[0]);
  }

  async function deleteSelected() {
    const ids = selIds();
    if (!ids.length) return alert("请先勾选要删除的项");
    if (!confirm("确认删除勾选的 " + ids.length + " 条 provider？\n（已自动备份 CC Switch 数据库，可在 backups 目录回滚）"))
      return;
    logMsg("删除", "→ 删除 " + ids.length + " 条（已备份）", "info");
    try {
      const j = await apiJson("/api/ccswitch/delete", {
        method: "POST",
        body: { ids: ids, db_path: dbPath || "" },
      });
      if (j && j.ok) {
        selected.clear();
        if (typeof toast === "function") toast(j.message || "已删除", "ok");
        const sum = (j.deleted != null ? j.deleted : ids.length) + " 条已删" + (j.skipped ? " · " + j.skipped + " 条跳过" : "");
        logMsg("删除", "✓ " + sum + (j.backup ? " · 备份 " + j.backup : ""), "pass");
        await loadList();
      } else {
        logMsg("删除", "✗ " + ((j && j.message) || "删除失败"), "fail");
        alert((j && j.message) || "删除失败");
      }
    } catch (e) {
      logMsg("删除", "✗ " + (e && e.message ? e.message : e), "fail");
      alert("删除失败: " + (e && e.message ? e.message : e));
    }
  }

  function readParams() {
    const g = (id) => document.getElementById(id);
    const num = (id, d) => {
      const v = parseInt((g(id) || {}).value, 10);
      return isNaN(v) || v < 1 ? d : v;
    };
    const txt = (id) => ((g(id) || {}).value || "").trim();
    return {
      timeout: num("pTimeout", 12),
      maxModels: num("pMaxModels", 4),
      prompt: txt("pPrompt") || "ping",
      model: txt("pModel"),
      doModels: !!(g("pDoModels") || {}).checked,
      doChat: !!(g("pDoChat") || {}).checked,
    };
  }

  function logMsg(tag, text, level) {
    const box = document.getElementById("logBody");
    if (!box) return;
    const empty = box.querySelector(".log-empty");
    if (empty) empty.remove();
    const now = new Date();
    const ts =
      String(now.getHours()).padStart(2, "0") + ":" +
      String(now.getMinutes()).padStart(2, "0") + ":" +
      String(now.getSeconds()).padStart(2, "0");
    // 解析前缀结果符号 ✓ ✗ · →
    let icon = "";
    let rest = String(text || "");
    const m = /^([✓✗→·])\s?(.*)$/.exec(rest);
    if (m) { icon = m[1]; rest = m[2]; }
    const line = document.createElement("div");
    line.className = "log-line l-" + (level || "info");
    line.setAttribute("data-tag", String(tag || "").toLowerCase());
    line.innerHTML =
      '<span class="ts">' + ts + "</span>" +
      '<span class="tag">' + escapeHtml(tag || "") + "</span>" +
      (icon ? '<span class="ic">' + icon + "</span>" : "") +
      '<span class="txt">' + escapeHtml(rest) + "</span>";
    box.appendChild(line);
    while (box.children.length > 500) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
  }

  function clearLog() {
    const box = document.getElementById("logBody");
    if (box) box.innerHTML = '<div class="log-empty">已清空</div>';
  }

  function bind() {
    const clr = $("btnClearLog");
    if (clr) clr.onclick = () => clearLog();
    $("btnRefresh").onclick = () => loadList();
    $("btnReachSel").onclick = () => batchRun(testReach, "测可达");
    $("btnKeySel").onclick = () => batchRun(testKey, "测 Key");
    $("btnChatSel").onclick = () => batchRun(testChat, "测通话");
    $("btnDeleteSel").onclick = () => deleteSelected();
    if ($("q")) $("q").addEventListener("input", () => renderList());
    if ($("filterEn")) $("filterEn").onchange = () => renderList();
    if ($("chkAll")) {
      $("chkAll").onchange = () => {
        if ($("chkAll").checked) filtered.forEach((it) => selected.add(String(it.id)));
        else selected.clear();
        renderList();
      };
    }
    if ($("btnLoadDb")) {
      $("btnLoadDb").onclick = () => {
        dbPath = ($("dbPath") && $("dbPath").value.trim()) || "";
        loadList();
      };
    }

    loadList();
    ping();
    setInterval(ping, 12000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
