/* 账户池：CPA / sub2api 导入 + 高性能测活 */
/* 公共工具来自 /shared/utils.js */
const PAGE_SIZE = 50;

let page = 1;
let pages = 1;
let total = 0;
let items = [];
let selected = new Set();
let running = false;
let viewMode = localStorage.getItem("pool_view") || "list";
let activeStat = "";
let stats = {};

async function checkServer() {
  try {
    const j = await apiJson("/api/ping");
    if (!j.ok) throw new Error("bad");
    $("serverDot").className = "dot";
    $("serverText").textContent = `后端 ${j.version || ""} 已连接`;
    return true;
  } catch {
    $("serverDot").className = "dot off";
    $("serverText").textContent = "未连接 · 请启动测活台服务";
    return false;
  }
}

function setStatsFrom(by) {
  stats = by || {};
  $("stTotal").textContent = Object.values(stats).reduce((a, b) => a + Number(b || 0), 0);
  $("stPending").textContent = stats.pending || 0;
  $("stAlive").textContent = stats.alive || 0;
  $("stQuota").textContent = stats.no_quota || 0;
  $("stDead").textContent = (stats.dead || 0) + (stats.auth || 0);
  // client 不算死号，仅提示
  if (stats.client) {
    $("poolStatus").textContent = `总数 ${Object.values(stats).reduce((a,b)=>a+Number(b||0),0)} · client(非号死) ${stats.client}`;
  }
}


function setView(mode) {
  viewMode = mode === "card" ? "card" : "list";
  localStorage.setItem("pool_view", viewMode);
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
async function onStatClick(kind) {
  if (running) return;
  if (activeStat === kind) { clearSelection(); setActiveStat(""); return; }
  setActiveStat(kind);
  if (kind === "total") {
    await selectAllPages();
    pinSelectedToFront();
    render();
    return;
  }
  selected.clear();
  for (const it of items) {
    const st = it.status || "pending";
    if (kind === "pending" && st === "pending") selected.add(it.id);
    if (kind === "alive" && st === "alive") selected.add(it.id);
    if (kind === "no_quota" && st === "no_quota") selected.add(it.id);
    if (kind === "dead" && (st === "dead" || st === "auth")) selected.add(it.id);
  }
  pinSelectedToFront();
  render();
}
function renderCard(it) {
  const st = it.status || "pending";
  const checked = selected.has(it.id) ? "checked" : "";
  const title = it.email || it.name || it.base_url || ("#" + it.id);
  const meta = [
    "#" + it.id,
    it.platform || "-",
    it.secret_preview || "-",
    it.model_used ? ("model=" + it.model_used) : "",
    it.latency_ms ? formatLatency(it.latency_ms) : "",
  ].filter(Boolean).join(" · ");
  const msg = it.last_message ? `<div class="row-msg">${escapeHtml(it.last_message)}</div>` : "";
  return `<div class="tile ${st}">
    <div class="tile-top">
      <label><input type="checkbox" class="chk" data-sel="${it.id}" ${checked} ${running ? "disabled" : ""}/> <span class="pill ${st}">${escapeHtml(st)}</span></label>
    </div>
    <div class="tile-title">${escapeHtml(title)}</div>
    <div class="tile-meta">${escapeHtml(meta)}</div>
    ${msg}
  </div>`;
}

function render() {
  const list = $("list");
  if (!items.length) {
    list.innerHTML = `<div class="empty">池为空。左侧粘贴/导入 JSON 后开始测活。</div>`;
  } else {
    list.innerHTML = items
      .map((it) => {
        const st = it.status || "pending";
        const checked = selected.has(it.id) ? "checked" : "";
        const title = it.email || it.name || it.base_url || `#${it.id}`;
        const meta = [
          `#${it.id}`,
          it.platform || "-",
          it.account_type || "-",
          it.secret_preview || "-",
          it.base_url || "-",
          it.model_used ? `model=${it.model_used}` : "",
          it.latency_ms ? formatLatency(it.latency_ms) : "",
          it.batch_id || "",
        ]
          .filter(Boolean)
          .join(" · ");
        const msg = it.last_message
          ? `<div class="row-msg">${escapeHtml(it.last_message)}</div>`
          : "";
        return `<div class="row ${st}">
          <div class="row-top">
            <div class="row-title">
              <input type="checkbox" class="chk" data-sel="${it.id}" ${checked} ${running ? "disabled" : ""}/>
              ${escapeHtml(title)}
            </div>
            <span class="pill ${st}">${escapeHtml(st)}</span>
          </div>
          <div class="row-meta"><span>${escapeHtml(meta)}</span></div>
          ${msg}
        </div>`;
      })
      .join("");
  }

  $("pageInfo").textContent = `本页 ${items.length} · 已勾选 ${selected.size}`;
  $("pagerText").textContent = `第 ${page} / ${pages} 页 · 共 ${total} 条`;
  $("btnPrev").disabled = page <= 1 || running;
  $("btnFirst").disabled = page <= 1 || running;
  $("btnNext").disabled = page >= pages || running;
  $("btnLast").disabled = page >= pages || running;
  $("chkAll").checked = items.length > 0 && items.every((x) => selected.has(x.id));

  list.querySelectorAll("[data-sel]").forEach((chk) => {
    chk.addEventListener("change", () => {
      const id = Number(chk.getAttribute("data-sel"));
      if (chk.checked) selected.add(id);
      else selected.delete(id);
      $("pageInfo").textContent = `本页 ${items.length} · 已勾选 ${selected.size}`;
    });
  });
}

async function loadStats() {
  try {
    const r = await fetch("/api/pool/stats", { cache: "no-store" });
    const j = await r.json();
    if (j.ok) {
      setStatsFrom(j.by_status || {});
      // platforms filter
      const sel = $("filterPlatform");
      const cur = sel.value;
      const plats = Object.keys(j.by_platform || {});
      sel.innerHTML =
        `<option value="">全部平台</option>` +
        plats.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)} (${j.by_platform[p]})</option>`).join("");
      if (cur) sel.value = cur;
      $("poolStatus").textContent = `总数 ${j.total || 0}`;
    }
  } catch {
    /* ignore */
  }
}

async function loadPage(p) {
  page = Math.max(1, p || 1);
  $("list").innerHTML = `<div class="empty">加载中…</div>`;
  const status = $("filterStatus").value || "";
  const platform = $("filterPlatform").value || "";
  const q = ($("filterQ").value || "").trim();
  try {
    const url = new URL("/api/pool/list", location.origin);
    url.searchParams.set("page", String(page));
    url.searchParams.set("page_size", String(PAGE_SIZE));
    if (status) url.searchParams.set("status", status);
    if (platform) url.searchParams.set("platform", platform);
    if (q) url.searchParams.set("q", q);
    const r = await fetch(url.toString(), { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "加载失败");
    items = j.items || [];
    total = j.total || 0;
    pages = j.pages || 1;
    page = j.page || page;
    if (j.stats) setStatsFrom(j.stats);
    // keep selection only for visible? keep global selected across pages
    render();
  } catch (e) {
    $("list").innerHTML = `<div class="empty">加载失败: ${escapeHtml(e.message || e)}</div>`;
  }
}

async function doImport() {
  if (running) return;
  let text = ($("importText").value || "").trim();
  if (!text) return alert("请先粘贴 JSON 或选择文件");
  let data;
  try {
    data = JSON.parse(text);
  } catch (e) {
    return alert("JSON 解析失败: " + (e.message || e));
  }
  $("btnImport").disabled = true;
  $("btnImport").textContent = "导入中…";
  try {
    const resp = await fetch("/api/pool/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        json: data,
        source: ($("sourceTag").value || "import").trim(),
        source_file: ($("sourceFile").value || "").trim(),
        default_base_url: ($("defaultBase").value || "").trim(),
        dedupe: true,
      }),
    });
    const j = await resp.json();
    if (!j.ok) {
      alert(j.message || "导入失败");
    } else {
      alert(j.message || "导入完成");
      await loadStats();
      await loadPage(1);
    }
  } catch (e) {
    alert("导入失败: " + (e.message || e));
  }
  $("btnImport").disabled = false;
  $("btnImport").textContent = "解析并导入";
}

async function runCheck({ selectedOnly = false } = {}) {
  if (running) return;
  if (!(await checkServer())) return alert("后端未连接");
  const body = {
    workers: Number($("workers").value) || 32,
    timeout: Number($("timeout").value) || 10,
    limit: Number($("limit").value) || 200,
    model: ($("model").value || "gpt-4o-mini").trim(),
    prompt: "ping",
    status: selectedOnly ? "all" : "pending",
    // 测速结果持久化到账户池；可选自动晋升+同步
    auto_promote: !!$("autoPromote")?.checked || true,
    auto_sync_ccswitch: !!$("autoSync")?.checked || false,
  };
  if (selectedOnly) {
    const ids = [...selected];
    if (!ids.length) return alert("请先勾选账户");
    body.ids = ids;
  }
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = "高并发测活中…";
  $("runHint").textContent = "测活进行中，请稍候…";
  $("progressBar").style.width = "15%";
  ["btnCheckPending", "btnCheckSelected", "btnImport", "btnPromote", "btnDelDead", "btnDelSelected"].forEach(
    (id) => {
      if ($(id)) $(id).disabled = true;
    }
  );
  try {
    const resp = await fetch("/api/pool/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await resp.json();
    $("progressBar").style.width = "100%";
    if (!j.ok) {
      alert(j.message || "测活失败");
    } else {
      $("runHint").textContent = j.message || "完成";
      $("serverText").textContent = j.message || "完成";
      await loadStats();
      await loadPage(page);
    }
  } catch (e) {
    alert("测活失败: " + (e.message || e));
  }
  running = false;
  $("serverDot").className = "dot";
  ["btnCheckPending", "btnCheckSelected", "btnImport", "btnPromote", "btnDelDead", "btnDelSelected"].forEach(
    (id) => {
      if ($(id)) $(id).disabled = false;
    }
  );
  setTimeout(() => {
    $("progressBar").style.width = "0%";
  }, 800);
}

async function promote() {
  if (running) return;
  if (!confirm("把全部 alive 账户写入活跃库并启用代理？")) return;
  try {
    const resp = await fetch("/api/pool/promote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ limit: 1000, enable_gateway: true }),
    });
    const j = await resp.json();
    alert(j.message || (j.ok ? "完成" : "失败"));
  } catch (e) {
    alert("晋升失败: " + (e.message || e));
  }
}

async function enableProxySelected() {
  if (running) return;
  const ids = [...selected];
  // 没勾选则启用全部 alive
  if (!confirm(ids.length
    ? `把勾选 ${ids.length} 条中的 alive 晋升+启用代理池，并同步到 CC Switch 故障切换？`
    : "未勾选：将全部 alive 晋升+启用代理池，并同步到 CC Switch 故障切换？")) return;
  running = true;
  $("serverDot").className = "dot busy";
  $("serverText").textContent = "启用代理池并同步 CC Switch…";
  try {
    const resp = await fetch("/api/pool/enable_proxy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ids: ids.length ? ids : null,
        limit: 1000,
        sync_ccswitch: true,
        enable_failover: true,
        set_current: true,
        remove_missing: false,
      }),
    });
    const j = await resp.json();
    alert(j.message || (j.ok ? "完成" : "失败"));
    $("runHint").textContent = j.message || "";
    await loadStats();
    await loadPage(page);
    await refreshMonitor();
  } catch (e) {
    alert("启用失败: " + (e.message || e));
  }
  running = false;
  $("serverDot").className = "dot";
  $("serverText").textContent = "后端已连接";
}

async function syncCc() {
  if (running) return;
  if (!confirm("把当前启用中的活跃库线路同步到 CC Switch（故障切换队列）？")) return;
  try {
    const resp = await fetch("/api/pool/sync_ccswitch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        set_current: true,
        enable_failover: true,
        remove_missing: false,
      }),
    });
    const j = await resp.json();
    alert(j.message || (j.ok ? "完成" : "失败"));
  } catch (e) {
    alert("同步失败: " + (e.message || e));
  }
}

async function refreshMonitor() {
  try {
    const r = await fetch("/api/monitor/status", { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) return;
    const state = j.running ? "运行中" : "未启动";
    $("monHint").textContent =
      `监测：${state} · 间隔 ${j.interval_sec || "-"}s · 轮次 ${j.round || 0}` +
      (j.last_run_at ? ` · 上次 ${j.last_run_at}` : "") +
      (j.last_message ? ` · ${j.last_message}` : "");
    if (j.running) {
      $("serverDot").className = "dot busy";
      $("serverText").textContent = "自动监测运行中";
    }
  } catch {
    /* ignore */
  }
}

async function startMonitor() {
  try {
    const resp = await fetch("/api/monitor/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        interval_sec: Number($("monInterval").value) || 120,
        workers: Number($("monWorkers").value) || 12,
        timeout: Number($("timeout").value) || 10,
      }),
    });
    const j = await resp.json();
    alert(j.message || "已启动");
    await refreshMonitor();
  } catch (e) {
    alert("启动监测失败: " + (e.message || e));
  }
}

async function stopMonitor() {
  try {
    const resp = await fetch("/api/monitor/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const j = await resp.json();
    alert(j.message || "已停止");
    setTimeout(refreshMonitor, 800);
  } catch (e) {
    alert("停止监测失败: " + (e.message || e));
  }
}

async function delDead() {
  if (running) return;
  if (!confirm("删除所有 dead / auth 账户？\n（no_quota 与 client 会保留）")) return;
  try {
    const resp = await fetch("/api/pool/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dead_only: true }),
    });
    const j = await resp.json();
    alert(j.message || "完成");
    selected.clear();
    await loadStats();
    await loadPage(1);
  } catch (e) {
    alert("删除失败: " + (e.message || e));
  }
}

async function delSelected() {
  if (running) return;
  const ids = [...selected];
  if (!ids.length) return alert("请先勾选");
  if (!confirm(`删除勾选的 ${ids.length} 条？`)) return;
  try {
    const resp = await fetch("/api/pool/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    const j = await resp.json();
    alert(j.message || "完成");
    selected.clear();
    await loadStats();
    await loadPage(page);
  } catch (e) {
    alert("删除失败: " + (e.message || e));
  }
}

async function importFiles(fileList) {
  const files = [...(fileList || [])].filter((f) => f && f.name);
  if (!files.length) return alert("未选择文件");
  if (files.length === 1) {
    // 单文件：放进文本框，走原导入
    const f = files[0];
    $("sourceFile").value = f.name;
    $("importText").value = await f.text();
    $("importHint").textContent = `已载入 ${f.name} (${Math.round(f.size / 1024)} KB)`;
    return doImport();
  }
  // 多文件：files[] 批量
  $("btnPickFile").disabled = true;
  $("btnImport").disabled = true;
  $("importHint").textContent = `正在读取 ${files.length} 个文件…`;
  try {
    const payloadFiles = [];
    for (const f of files) {
      const text = await f.text();
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        continue;
      }
      payloadFiles.push({ name: f.name, json: data });
    }
    if (!payloadFiles.length) {
      alert("没有可解析的 JSON 文件");
      return;
    }
    const resp = await fetch("/api/pool/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        files: payloadFiles,
        source: ($("sourceTag").value || "cpa").trim() || "cpa",
        default_base_url: ($("defaultBase").value || "").trim(),
        dedupe: true,
      }),
    });
    const j = await resp.json();
    alert(j.message || (j.ok ? "导入完成" : "导入失败") + (j.files ? `（文件 ${j.files}）` : ""));
    if (j.ok) {
      await loadStats();
      await loadPage(1);
    }
  } catch (e) {
    alert("批量导入失败: " + (e.message || e));
  } finally {
    $("btnPickFile").disabled = false;
    $("btnImport").disabled = false;
  }
}

async function importProjectDir() {
  const path = prompt(
    "输入项目内目录（相对 G:\\\\test）\n例如：json号池文件/register-lite-cpa-20260717-172157",
    "json号池文件/register-lite-cpa-20260717-172157"
  );
  if (!path) return;
  $("btnImportDir").disabled = true;
  $("btnImportDir").textContent = "导入中…";
  try {
    const resp = await fetch("/api/pool/import_dir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: path.trim(),
        source: ($("sourceTag").value || "cpa-dir").trim() || "cpa-dir",
        default_base_url: ($("defaultBase").value || "").trim(),
        dedupe: true,
      }),
    });
    const j = await resp.json();
    alert(
      (j.message || (j.ok ? "完成" : "失败")) +
        (j.parsed != null ? `\n解析 ${j.parsed}，文件 ${j.files || 0}` : "")
    );
    if (j.ok) {
      await loadStats();
      await loadPage(1);
    }
  } catch (e) {
    alert("目录导入失败: " + (e.message || e));
  }
  $("btnImportDir").disabled = false;
  $("btnImportDir").textContent = "导入项目目录号池";
}

function currentFilters() {
  return {
    status: $("filterStatus").value || "",
    platform: $("filterPlatform").value || "",
    q: ($("filterQ").value || "").trim(),
  };
}

function selectPage() {
  items.forEach((x) => selected.add(x.id));
  render();
}

function clearSelection() {
  selected.clear();
  render();
}

async function selectAllPages() {
  const f = currentFilters();
  const url = new URL("/api/pool/ids", location.origin);
  if (f.status) url.searchParams.set("status", f.status);
  if (f.platform) url.searchParams.set("platform", f.platform);
  if (f.q) url.searchParams.set("q", f.q);
  url.searchParams.set("limit", "50000");
  try {
    const r = await fetch(url.toString(), { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取ID失败");
    selected = new Set(j.ids || []);
    render();
    alert(`已勾选所有分页：${selected.size} 条` + (f.status || f.platform || f.q ? "（按当前筛选）" : ""));
  } catch (e) {
    alert("勾选所有分页失败: " + (e.message || e));
  }
}

async function selectUsable() {
  // 可用 = alive + no_quota
  const f = currentFilters();
  const url = new URL("/api/pool/ids", location.origin);
  url.searchParams.set("statuses", "alive,no_quota");
  if (f.platform) url.searchParams.set("platform", f.platform);
  if (f.q) url.searchParams.set("q", f.q);
  url.searchParams.set("limit", "50000");
  try {
    const r = await fetch(url.toString(), { cache: "no-store" });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || "获取可用ID失败");
    selected = new Set(j.ids || []);
    render();
    alert(`已勾选可用账号（活跃+无额度）：${selected.size} 条`);
  } catch (e) {
    alert("勾选可用失败: " + (e.message || e));
  }
}

function bind() {
  $("btnPickFile").onclick = () => $("fileInput").click();
  $("fileInput").onchange = async () => {
    const list = $("fileInput").files;
    if (!list || !list.length) return;
    await importFiles(list);
    $("fileInput").value = "";
  };
  if ($("btnImportDir")) $("btnImportDir").onclick = () => importProjectDir();
  $("btnImport").onclick = () => doImport();
  $("btnClearImport").onclick = () => {
    $("importText").value = "";
    $("sourceFile").value = "";
  };
  $("btnCheckPending").onclick = () => runCheck({ selectedOnly: false });
  $("btnCheckSelected").onclick = () => runCheck({ selectedOnly: true });
  $("btnPromote").onclick = () => promote();
  if ($("btnEnableProxy")) $("btnEnableProxy").onclick = () => enableProxySelected();
  if ($("btnSyncCc")) $("btnSyncCc").onclick = () => syncCc();
  if ($("btnMonStart")) $("btnMonStart").onclick = () => startMonitor();
  if ($("btnMonStop")) $("btnMonStop").onclick = () => stopMonitor();
  if ($("btnMonStatus")) $("btnMonStatus").onclick = () => refreshMonitor();
  $("btnDelDead").onclick = () => delDead();
  $("btnDelSelected").onclick = () => delSelected();
  $("btnRefresh").onclick = async () => {
    await loadStats();
    await loadPage(page);
    await refreshMonitor();
  };
  $("btnFilter").onclick = () => loadPage(1);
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
        items.forEach((x) => selected.delete(x.id));
        render();
      }
    };
  }
  $("filterQ").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadPage(1);
  });


  if ($("btnViewList")) $("btnViewList").onclick = () => setView("list");
  if ($("btnViewCard")) $("btnViewCard").onclick = () => setView("card");
  document.querySelectorAll(".stat.clickable").forEach((el) => {
    el.addEventListener("click", () => onStatClick(el.getAttribute("data-stat")));
  });
  if (typeof setView === "function") setView(viewMode || "list");

  checkServer();
  loadStats().then(() => loadPage(1));
  refreshMonitor();
  setInterval(() => {
    if (!running) refreshMonitor();
  }, 15000);
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
else bind();
