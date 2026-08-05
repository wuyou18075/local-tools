/**
 * 上游缓存 / 路由看板公共逻辑
 * 页面需设置 window.UPSTREAM_TABLE = "cache" | "route"
 */
(function () {
  "use strict";

  const TABLE = window.UPSTREAM_TABLE === "route" ? "route" : "cache";
  const IS_CACHE = TABLE === "cache";
  const OTHER = IS_CACHE ? "route" : "cache";
  const MIGRATE_LABEL = IS_CACHE ? "迁移到路由表" : "退回缓存表";

  let page = 1;
  let pageSize = Number(localStorage.getItem("up_page_size_" + TABLE) || 20) || 20;
  let pages = 1;
  let total = 0;
  let items = [];
  let selected = new Set();
  /** @type {Map<number, any>} 勾选项完整数据（跨页保留） */
  let selectedMap = new Map();
  let sort = "updated_at";
  let order = "desc";
  let q = "";
  let group = "";
  let protocol = "";

  function idsSelected() {
    return Array.from(selected);
  }

  function rememberItem(it) {
    if (!it || it.id == null) return;
    selectedMap.set(Number(it.id), it);
  }

  function forgetItem(id) {
    selectedMap.delete(Number(id));
  }

  function renderPager() {
    if ($("pageInfo")) $("pageInfo").textContent = `第 ${page}/${pages} 页 · 共 ${total}`;
    if ($("pageSize")) $("pageSize").value = String(pageSize);
    if ($("btnPrev")) $("btnPrev").disabled = page <= 1;
    if ($("btnNext")) $("btnNext").disabled = page >= pages;
  }

  function renderList() {
    const box = $("list");
    if (!box) return;
    if (!items.length) {
      box.innerHTML = `<div class="empty">暂无数据</div>`;
      return;
    }
    box.innerHTML = items
      .map((it) => {
        const checked = selected.has(it.id) ? "checked" : "";
        const st = String(it.last_status || "");
        let stCls = "st";
        let stText = "";
        if (st === "pass") { stCls += " pass"; stText = "Key通过"; }
        else if (st === "unknown") { stCls += " unknown"; stText = "未知"; }
        else if (st === "reach_only") { stCls += " reach"; stText = "仅可达"; }
        else if (st === "unreachable") { stCls += " unreachable"; stText = "不可达"; }
        else if (st === "auth" || st === "key_fail") { stCls += " auth"; stText = "Key失败"; }
        else if (st === "error" || st === "fail") { stCls += " fail"; stText = "失败"; }
        else if (st === "running") { stCls += " run"; stText = "测中"; }
        const stHtml = stText ? `<span class="${stCls}">${stText}</span>` : "";
        const msg = it.last_message
          ? `<div class="note">${escapeHtml(it.last_message)}${it.last_latency_ms ? " · " + Math.round(it.last_latency_ms) + "ms" : ""}</div>`
          : (it.note ? `<div class="note">${escapeHtml(it.note)}</div>` : "");
        return `<div class="row" data-id="${it.id}">
          <label class="chk"><input type="checkbox" data-sel="${it.id}" ${checked} /></label>
          <div class="main">
            <div class="url">${escapeHtml(it.base_url || "")}${stHtml}</div>
            <div class="meta">
              <span>#${it.id}</span>
              <span>${escapeHtml(it.api_key_preview || maskKey(it.api_key))}</span>
              <span>${escapeHtml(it.protocol || "auto")}</span>
              <span class="g">${escapeHtml(it.group_name || it.group || "未分组")}</span>
              <span>${escapeHtml(it.updated_at || "")}</span>
            </div>
            ${msg}
          </div>
        </div>`;
      })
      .join("");

    box.querySelectorAll("input[data-sel]").forEach((el) => {
      el.addEventListener("change", () => {
        const id = Number(el.getAttribute("data-sel"));
        if (el.checked) {
          selected.add(id);
          const it = items.find((x) => Number(x.id) === id);
          if (it) rememberItem(it);
        } else {
          selected.delete(id);
          forgetItem(id);
        }
        updateSelCount();
      });
    });
    updateSelCount();
  }

  function updateSelCount() {
    if ($("selCount")) $("selCount").textContent = `已选 ${selected.size}`;
  }

  async function loadGroups() {
    try {
      const j = await apiJson(`/api/upstream/groups?table=${encodeURIComponent(TABLE)}`);
      const sel = $("groupFilter");
      if (!sel) return;
      const cur = group;
      const opts = ['<option value="">全部分组</option>', '<option value="(未分组)">未分组</option>'];
      for (const g of j.groups || []) {
        opts.push(`<option value="${escapeHtml(g)}">${escapeHtml(g)}</option>`);
      }
      sel.innerHTML = opts.join("");
      sel.value = cur;
    } catch (_) {}
  }

  async function load() {
    const params = new URLSearchParams({
      table: TABLE,
      page: String(page),
      page_size: String(pageSize),
      q: q,
      group: group,
      protocol: protocol,
      sort: sort,
      order: order,
    });
    try {
      const j = await apiJson("/api/upstream/list?" + params.toString());
      items = j.items || [];
      total = j.total || 0;
      pages = j.pages || 1;
      page = j.page || page;
      pageSize = j.page_size || pageSize;
      // 本页数据刷新时，补全已选条目的最新字段；跨页已选仍保留在 selectedMap
      for (const it of items) {
        if (selected.has(Number(it.id))) rememberItem(it);
      }
      renderList();
      renderPager();
      if ($("statTotal")) $("statTotal").textContent = String(total);
      try {
        const st = await apiJson(`/api/upstream/stats?table=${encodeURIComponent(TABLE)}`);
        if ($("statGroups")) $("statGroups").textContent = String((st.groups || []).length);
      } catch (_) {}
    } catch (e) {
      if (typeof toast === "function") toast(e.message || "加载失败", "fail");
      else alert(e.message || "加载失败");
    }
  }

  /**
   * 勾选 → 写入测活目标 → 跳转测活台并自动按当前设置开测
   */
    /**
   * 快速测试：先测地址可达，可达再验 Key（拉 models）
   */
  async function quickTest() {
    const ids = idsSelected();
    if (!ids.length) {
      alert("请先勾选要快速测试的数据");
      return;
    }
    // 本页条目先标 running
    const idset = new Set(ids.map(Number));
    items = items.map((it) => {
      if (idset.has(Number(it.id))) {
        return Object.assign({}, it, {
          last_status: "running",
          last_message: "快速测试中…",
        });
      }
      return it;
    });
    renderList();
    try {
      const j = await apiJson("/api/upstream/quick_test", {
        method: "POST",
        body: {
          table: TABLE,
          ids,
          timeout: 6,
          workers: 8,
        },
      });
      const map = new Map((j.items || []).map((x) => [Number(x.id), x]));
      items = items.map((it) => {
        const r = map.get(Number(it.id));
        if (!r) return it;
        return Object.assign({}, it, {
          last_status: r.status || "",
          last_message: r.message || "",
          last_latency_ms: r.latency_ms || 0,
          reach_ok: r.reach_ok ? 1 : 0,
          key_ok: r.key_ok ? 1 : 0,
        });
      });
      // 同步 selectedMap
      for (const [id, r] of map) {
        const prev = selectedMap.get(id);
        if (prev) {
          selectedMap.set(
            id,
            Object.assign({}, prev, {
              last_status: r.status || "",
              last_message: r.message || "",
              last_latency_ms: r.latency_ms || 0,
              reach_ok: r.reach_ok ? 1 : 0,
              key_ok: r.key_ok ? 1 : 0,
            }),
          );
        }
      }
      renderList();
      const msg = j.message || "快速测试完成";
      const tone = j.pass > 0 ? "ok" : (j.unknown > 0 ? "warn" : "fail");
      if (typeof toast === "function") toast(msg, tone);
      else alert(msg);
      // 后台状态已落库，静默刷新保证分页数据一致
      await load();
    } catch (e) {
      items = items.map((it) => {
        if (idset.has(Number(it.id)) && it.last_status === "running") {
          return Object.assign({}, it, { last_status: "error", last_message: e.message || "失败" });
        }
        return it;
      });
      renderList();
      alert(e.message || "快速测试失败");
    }
  }

function testSelected() {
    const ids = idsSelected();
    if (!ids.length) {
      alert("请先勾选要测试的数据");
      return;
    }
    const list = [];
    const missing = [];
    for (const id of ids) {
      const it = selectedMap.get(Number(id)) || items.find((x) => Number(x.id) === Number(id));
      if (!it) {
        missing.push(id);
        continue;
      }
      const base_url = String(it.base_url || "").trim();
      const api_key = String(it.api_key || "").trim();
      if (!base_url || !api_key) {
        missing.push(id);
        continue;
      }
      list.push({
        base_url,
        api_key,
        protocol: String(it.protocol || "auto"),
        name: base_url,
      });
    }
    if (!list.length) {
      alert("勾选项缺少完整地址/Key（可能在其它页且未缓存）。请本页重新勾选后再试。");
      return;
    }
    if (missing.length) {
      if (!confirm(`有 ${missing.length} 条缺少完整数据，将用其余 ${list.length} 条去测活，继续？`)) {
        return;
      }
    }
    try {
      localStorage.setItem("live_clean_targets", JSON.stringify(list));
      sessionStorage.setItem("live_auto_test", "1");
      sessionStorage.setItem("live_auto_test_count", String(list.length));
    } catch (e) {
      alert("无法写入本地目标：" + (e.message || e));
      return;
    }
    if (typeof toast === "function") {
      toast("跳转测活台 · " + list.length + " 条", "ok");
    }
    location.href = "/?autotest=1";
  }

  async function batch(action) {
    const ids = idsSelected();
    if (!ids.length) {
      alert("请先勾选数据");
      return;
    }
    try {
      if (action === "delete") {
        if (!confirm(`确定删除 ${ids.length} 条？`)) return;
        const j = await apiJson("/api/upstream/delete", {
          method: "POST",
          body: { table: TABLE, ids },
        });
        if (typeof toast === "function") toast(j.message || "已删除", "ok");
        selected.clear();
        selectedMap.clear();
      } else if (action === "note") {
        const note = prompt("备注内容（将覆盖所选）：", "");
        if (note == null) return;
        const j = await apiJson("/api/upstream/set_note", {
          method: "POST",
          body: { table: TABLE, ids, note },
        });
        if (typeof toast === "function") toast(j.message || "已更新", "ok");
      } else if (action === "group") {
        const g = prompt("分组名称（空=取消分组）：", "");
        if (g == null) return;
        const j = await apiJson("/api/upstream/set_group", {
          method: "POST",
          body: { table: TABLE, ids, group_name: g },
        });
        if (typeof toast === "function") toast(j.message || "已更新", "ok");
        await loadGroups();
      } else if (action === "migrate") {
        if (!confirm(`${MIGRATE_LABEL} ${ids.length} 条？`)) return;
        const j = await apiJson("/api/upstream/migrate", {
          method: "POST",
          body: {
            from: TABLE,
            to: OTHER,
            ids,
            delete_source: true,
          },
        });
        if (typeof toast === "function") toast(j.message || "已迁移", "ok");
        selected.clear();
        selectedMap.clear();
      }
      await load();
    } catch (e) {
      alert(e.message || "操作失败");
    }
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

  function bind() {
    if ($("q")) {
      $("q").addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          q = $("q").value.trim();
          page = 1;
          load();
        }
      });
    }
    if ($("btnSearch")) {
      $("btnSearch").onclick = () => {
        q = ($("q") && $("q").value.trim()) || "";
        page = 1;
        load();
      };
    }
    if ($("groupFilter")) {
      $("groupFilter").onchange = () => {
        group = $("groupFilter").value || "";
        page = 1;
        load();
      };
    }
    if ($("protocolFilter")) {
      $("protocolFilter").onchange = () => {
        protocol = $("protocolFilter").value || "";
        page = 1;
        load();
      };
    }
    if ($("sortSel")) {
      $("sortSel").onchange = () => {
        const v = $("sortSel").value || "updated_at:desc";
        const [s, o] = v.split(":");
        sort = s || "updated_at";
        order = o || "desc";
        page = 1;
        load();
      };
    }
    if ($("pageSize")) {
      $("pageSize").onchange = () => {
        pageSize = Math.max(1, Math.min(200, Number($("pageSize").value) || 20));
        localStorage.setItem("up_page_size_" + TABLE, String(pageSize));
        page = 1;
        load();
      };
    }
    if ($("btnPrev")) $("btnPrev").onclick = () => { if (page > 1) { page--; load(); } };
    if ($("btnNext")) $("btnNext").onclick = () => { if (page < pages) { page++; load(); } };
    if ($("btnPageGo") && $("pageJump")) {
      $("btnPageGo").onclick = () => {
        const n = Math.max(1, Number($("pageJump").value) || 1);
        page = n;
        load();
      };
    }
    if ($("chkAll")) {
      $("chkAll").onchange = () => {
        if ($("chkAll").checked) {
          items.forEach((it) => {
            selected.add(Number(it.id));
            rememberItem(it);
          });
        } else {
          // 只清本页
          items.forEach((it) => {
            selected.delete(Number(it.id));
            forgetItem(it.id);
          });
        }
        renderList();
      };
    }
    if ($("btnDelete")) $("btnDelete").onclick = () => batch("delete");
    if ($("btnNote")) $("btnNote").onclick = () => batch("note");
    if ($("btnGroup")) $("btnGroup").onclick = () => batch("group");
    if ($("btnMigrate")) $("btnMigrate").onclick = () => batch("migrate");
    if ($("btnRefresh")) $("btnRefresh").onclick = () => load();
    if ($("btnTest")) $("btnTest").onclick = () => testSelected();
    if ($("btnQuick")) $("btnQuick").onclick = () => quickTest();

    if ($("btnMigrate")) $("btnMigrate").textContent = MIGRATE_LABEL;

    loadGroups();
    load();
    ping();
    setInterval(ping, 12000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
