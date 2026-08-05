/* 本地网关设置页 */
/* 公共工具来自 /shared/utils.js：$ escapeHtml copyText */

let cfg = null;
let upstreams = [];

function renderConfigBox() {
  const key = ($("localKey").value || "sk-local-proxy").trim();
  const base = "http://127.0.0.1:8765";
  const n = (cfg && cfg.upstream_count_enabled) || 0;
  const text = `# Claude Code / 终端环境变量（PowerShell）
$env:ANTHROPIC_BASE_URL = "${base}"
$env:ANTHROPIC_API_KEY = "${key}"
# 可选：指定模型（需活跃库线路支持）
# $env:ANTHROPIC_MODEL = "claude-sonnet-4-20250514"

# bash
# export ANTHROPIC_BASE_URL="${base}"
# export ANTHROPIC_API_KEY="${key}"

# 当前启用上游: ${n} 条
# OpenAI 兼容（若需要）:
# OPENAI_BASE_URL=${base}/v1
# OPENAI_API_KEY=${key}`;
  $("ccConfig").textContent = text;
}

function renderList() {
  const enabledIds = new Set((cfg && cfg.enabled_ids) || []);
  const box = $("list");
  if (!upstreams.length) {
    box.innerHTML = `<div class="tip">活跃库为空。请先在测活台把可用 Key 加入活跃库。</div>`;
    return;
  }
  box.innerHTML = upstreams
    .map((u) => {
      const checked =
        enabledIds.size === 0
          ? Number(u.gateway_enabled || 1) === 1
          : enabledIds.has(Number(u.id));
      const on = checked;
      return `<div class="item">
        <input type="checkbox" data-id="${u.id}" ${checked ? "checked" : ""} />
        <div class="meta">
          <div class="t">${escapeHtml(u.base_url)}</div>
          <div class="m">id=${u.id} · ${escapeHtml(u.mode || "-")} · model=${escapeHtml(
            u.model_used || "-"
          )} · ${u.latency_ms || "-"}ms · key=${escapeHtml(u.api_key_preview || "")}</div>
          <div class="m">modes=${escapeHtml((u.modes_list || []).join(",") || "-")}</div>
        </div>
        <span class="pill ${on ? "on" : ""}">${on ? "启用中" : "未启用"}</span>
      </div>`;
    })
    .join("");
}

function fillCurrentOptions() {
  const sel = $("ccSetCurrent");
  if (!sel) return;
  const cur = sel.value;
  const opts = ['<option value="">不切换当前（安全）</option>'];
  for (const u of upstreams) {
    opts.push(
      `<option value="${u.id}">#${u.id} ${escapeHtml((u.base_url || "").replace(/^https?:\/\//, "").slice(0, 40))} / ${escapeHtml(
        u.model_used || "-"
      )}</option>`
    );
  }
  sel.innerHTML = opts.join("");
  if (cur) sel.value = cur;
}

async function load() {
  $("status").textContent = "加载中…";
  try {
    const r = await fetch("/api/gateway/config", { cache: "no-store" });
    const j = await r.json();
    cfg = j;
    upstreams = j.upstreams || [];
    $("localKey").value = j.local_key || "sk-local-proxy";
    $("strategy").value = j.strategy || "latency";
    $("timeout").value = j.timeout || 120;
    $("status").textContent = `已启用上游 ${j.upstream_count_enabled || 0} 条 · 策略 ${j.strategy} · Key ${j.local_key}`;
    renderConfigBox();
    renderList();
    fillCurrentOptions();

    const cc = j.ccswitch || {};
    const el = $("ccStatus");
    if (el) {
      if (cc.found) {
        el.textContent = `CC Switch: 已检测到 · ${cc.db_path} · Claude providers ${cc.claude_providers ?? "-"} · 其中 api-live ${cc.api_live_providers ?? 0}`;
      } else {
        el.textContent = cc.message || "未检测到 CC Switch";
      }
    }
  } catch (e) {
    $("status").textContent = "加载失败: " + (e.message || e);
  }
}

function selectedIds() {
  return [...document.querySelectorAll("#list input[type=checkbox][data-id]:checked")].map((el) =>
    Number(el.getAttribute("data-id"))
  );
}

async function saveConfig(extra = {}) {
  const body = {
    local_key: ($("localKey").value || "sk-local-proxy").trim(),
    strategy: $("strategy").value || "latency",
    timeout: Number($("timeout").value) || 120,
    ...extra,
  };
  const r = await fetch("/api/gateway/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const j = await r.json();
  cfg = { ...(cfg || {}), ...j };
  renderConfigBox();
  $("status").textContent = `已保存 · 启用ID ${((j.enabled_ids || []).length || "全部(按开关)")} · ${j.local_key}`;
  return j;
}

async function syncToCcSwitch() {
  const scope = ($("ccScope") && $("ccScope").value) || "enabled";
  const setCurrent = ($("ccSetCurrent") && $("ccSetCurrent").value) || "";
  const removeMissing = !!($("ccRemoveMissing") && $("ccRemoveMissing").checked);
  let body = {
    remove_missing: removeMissing,
    set_current_id: setCurrent ? Number(setCurrent) : null,
  };
  if (scope === "selected") {
    const ids = selectedIds();
    if (!ids.length) return alert("请先勾选要同步的线路");
    body.ids = ids;
  } else if (scope === "enabled") {
    body.all_enabled = true;
  } else {
    // all active: pass all upstream ids currently listed (active pool)
    body.ids = upstreams.map((u) => u.id);
    body.all_enabled = false;
  }

  const box = $("ccResult");
  if (box) {
    box.style.display = "block";
    box.textContent = "同步中…";
  }
  try {
    const r = await fetch("/api/ccswitch/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await r.json();
    if (box) box.textContent = JSON.stringify(j, null, 2);
    if (j.ok) {
      alert(j.message || "同步成功");
      await load();
    } else {
      alert(j.message || "同步失败");
    }
  } catch (e) {
    if (box) box.textContent = String(e.message || e);
    alert("同步失败: " + (e.message || e));
  }
}

async function removeCcSynced() {
  if (!confirm("确定删除 CC Switch 里所有由本工具同步的 api-live 供应商？会先备份数据库。")) return;
  try {
    const r = await fetch("/api/ccswitch/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: true }),
    });
    const j = await r.json();
    const box = $("ccResult");
    if (box) {
      box.style.display = "block";
      box.textContent = JSON.stringify(j, null, 2);
    }
    alert(j.message || (j.ok ? "已清理" : "失败"));
    await load();
  } catch (e) {
    alert("清理失败: " + (e.message || e));
  }
}

function bind() {
  $("btnRefresh").onclick = () => load();
  $("localKey").addEventListener("input", renderConfigBox);
  $("btnSave").onclick = async () => {
    try {
      await saveConfig();
      await load();
      alert("设置已保存");
    } catch (e) {
      alert("保存失败: " + (e.message || e));
    }
  };
  $("btnEnableSelected").onclick = async () => {
    const ids = selectedIds();
    if (!ids.length) return alert("请先勾选线路");
    try {
      await saveConfig({ enabled_ids: ids });
      await fetch("/api/gateway/enable", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids, enabled: true }),
      });
      await load();
      alert("已启用勾选的 " + ids.length + " 条线路");
    } catch (e) {
      alert("失败: " + (e.message || e));
    }
  };
  $("btnEnableAll").onclick = async () => {
    try {
      await saveConfig({ enabled_ids: [] });
      const ids = upstreams.map((u) => u.id);
      if (ids.length) {
        await fetch("/api/gateway/enable", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ids, enabled: true }),
        });
      }
      await load();
      alert("已启用全部活跃库线路");
    } catch (e) {
      alert("失败: " + (e.message || e));
    }
  };
  $("btnCopyEnv").onclick = () => {
    copyText($("ccConfig").textContent);
    alert("已复制");
  };
  $("btnCopySettings").onclick = () => {
    const key = ($("localKey").value || "sk-local-proxy").trim();
    const snippet = `{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8765",
    "ANTHROPIC_API_KEY": "${key}"
  }
}`;
    copyText(snippet);
    alert("已复制 settings 片段");
  };
  if ($("btnSyncCc")) $("btnSyncCc").onclick = () => syncToCcSwitch();
  if ($("btnRemoveCc")) $("btnRemoveCc").onclick = () => removeCcSynced();
  load();
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
else bind();
