/* Grok / xAI OAuth 重新登录页 */
(function () {
  "use strict";

  let items = [];
  let selected = new Set();

  function setStatus(msg, ok) {
    const el = $("actionStatus");
    if (!el) return;
    el.textContent = msg || "";
    el.style.color = ok === false ? "var(--fail)" : ok === true ? "var(--ok)" : "var(--muted)";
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

  function maskTok(t) {
    t = String(t || "");
    if (t.length <= 16) return t ? t.slice(0, 4) + "***" : "";
    return t.slice(0, 10) + "…" + t.slice(-6);
  }

  function render() {
    const box = $("list");
    if ($("cnt")) $("cnt").textContent = String(items.length);
    if (!box) return;
    if (!items.length) {
      box.innerHTML = `<div class="tip">暂无账号。可扫描号池目录，或粘贴 xai JSON。</div>`;
      return;
    }
    box.innerHTML = items
      .map((it, idx) => {
        const id = String(idx);
        const meta = it.meta || {};
        const exp = meta.expired;
        let st = "";
        let cls = "row";
        if (it.revoked || (it._result && (it._result.revoked || it._result.need_full_login))) {
          st = `<span class="st fail">已吊销</span>`;
          cls += " exp";
        } else if (it._result) {
          if (it._result.ok) {
            st = `<span class="st pass">已刷新</span>`;
            cls += " ok";
          } else {
            st = `<span class="st fail">失败</span>`;
            cls += " exp";
          }
        } else if (exp === true) {
          st = `<span class="st fail">已过期</span>`;
          cls += " exp";
        } else if (exp === false) {
          st = `<span class="st pass">未过期</span>`;
        } else {
          st = `<span class="st warn">未知</span>`;
        }
        const remain =
          typeof meta.remain_sec === "number"
            ? meta.remain_sec > 0
              ? `剩余 ${Math.round(meta.remain_sec / 3600)}h`
              : "已过期"
            : "";
        const hasRt = !!(it.refresh_token && String(it.refresh_token).length > 10);
        const missingRt = !hasRt && (it.has_refresh_flag || it.refresh_missing_reason);
        const checked = selected.has(id) ? "checked" : "";
        return `<div class="${cls}">
          <div class="name">
            <label><input type="checkbox" data-sel="${id}" ${checked} /> ${escapeHtml(
              it.name || it.email || "account",
            )}</label>
            ${st}
          </div>
          <div class="meta">
            <span>${escapeHtml(it.email || "")}</span>
            <span>${escapeHtml(it.base_url || "")}</span>
            <span>atk ${escapeHtml(maskTok(it.access_token))}</span>
            <span>${hasRt ? "有 refresh" : missingRt ? "refresh丢失" : "无 refresh"}</span>
            <span>${escapeHtml(meta.exp_iso || it.expired || "")}</span>
            <span>${escapeHtml(remain)}</span>
            <span>${escapeHtml(it.origin || "")}</span>
          </div>
          ${
            !hasRt
              ? `<div class="msg">${escapeHtml(
                  it.refresh_missing_reason ||
                    "无 refresh_token：请导入含 refresh_token 的完整 xai JSON 后再登录",
                )}</div>`
              : it.revoked || (it._result && it._result.revoked)
                ? `<div class="msg">refresh 已被 xAI 吊销，再点登录也无效。请完整重新登录该邮箱后导入新 JSON。</div>`
                : ""
          }
          ${
            it._result
              ? `<div class="msg">${escapeHtml(it._result.message || "")}${
                  it._result.hint ? " · " + escapeHtml(it._result.hint) : ""
                }</div>`
              : ""
          }
          <div class="acts">
            <button class="btn sm ok" type="button" data-re="${id}">登录</button>
            <button class="btn sm g" type="button" data-parse="${id}">解析</button>
            <button class="btn sm g" type="button" data-copy="${id}">复制 token</button>
            <button class="btn sm d" type="button" data-del="${id}">删除</button>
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
    box.querySelectorAll("[data-re]").forEach((el) => {
      el.addEventListener("click", () => reOne(Number(el.getAttribute("data-re"))));
    });
    box.querySelectorAll("[data-parse]").forEach((el) => {
      el.addEventListener("click", () => parseOne(Number(el.getAttribute("data-parse"))));
    });
    box.querySelectorAll("[data-copy]").forEach((el) => {
      el.addEventListener("click", () => {
        const it = items[Number(el.getAttribute("data-copy"))];
        if (!it) return;
        copyText(it.access_token || "");
        setStatus("已复制 access_token", true);
      });
    });
    box.querySelectorAll("[data-del]").forEach((el) => {
      el.addEventListener("click", () => deleteOne(Number(el.getAttribute("data-del"))));
    });
  }

  function selectedIndexes() {
    return [...selected].map(Number).filter((n) => !Number.isNaN(n) && n >= 0 && n < items.length);
  }

  /** 解析列表项：根据 access_token 刷新过期信息/预览，不调登录接口 */
  function parseOne(idx) {
    const it = items[idx];
    if (!it) return;
    const tok = String(it.access_token || "");
    if (!tok) {
      it._result = { ok: false, message: "无 access_token 可解析" };
      setStatus((it.name || it.email || "#" + idx) + " 无 token", false);
      render();
      return;
    }
    try {
      const parts = tok.split(".");
      let payload = {};
      if (parts.length >= 2) {
        let b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
        const pad = "=".repeat((4 - (b64.length % 4)) % 4);
        const json = atob(b64 + pad);
        payload = JSON.parse(json);
      }
      const exp = payload.exp;
      let expired = null;
      let remain_sec = null;
      let exp_iso = it.expired || "";
      if (typeof exp === "number") {
        remain_sec = Math.floor(exp - Date.now() / 1000);
        expired = remain_sec <= 0;
        exp_iso = new Date(exp * 1000).toISOString().replace(".000", "");
      }
      it.meta = Object.assign({}, it.meta || {}, {
        sub: payload.sub || (it.meta && it.meta.sub) || it.sub || "",
        email: payload.email || it.email || "",
        client_id: payload.client_id || payload.aud || (it.meta && it.meta.client_id) || "",
        scope: payload.scope || "",
        exp: exp,
        exp_iso: exp_iso,
        expired: expired,
        remain_sec: remain_sec,
      });
      if (payload.email && !it.email) it.email = payload.email;
      if (payload.sub && !it.sub) it.sub = payload.sub;
      it._result = {
        ok: true,
        message:
          expired === true
            ? "解析完成：token 已过期"
            : expired === false
              ? "解析完成：token 未过期" + (remain_sec != null ? " · 剩余约 " + Math.round(remain_sec / 3600) + "h" : "")
              : "解析完成：已更新 token 信息",
      };
      setStatus((it.name || it.email || "#" + idx) + " · " + it._result.message, expired !== true);
      render();
    } catch (e) {
      it._result = { ok: false, message: "解析失败: " + (e.message || e) };
      setStatus(it._result.message, false);
      render();
    }
  }

  function parseSelected() {
    const idxs = selectedIndexes();
    if (!idxs.length) return alert("请先勾选列表中的账号");
    for (const i of idxs) parseOne(i);
    setStatus("已解析勾选 " + idxs.length + " 条", true);
  }

  function removeAtIndexes(idxs) {
    const drop = new Set(idxs.map(Number));
    items = items.filter((_, i) => !drop.has(i));
    selected.clear();
    if ($("chkAll")) $("chkAll").checked = false;
    render();
  }

  function deleteOne(idx) {
    const it = items[idx];
    if (!it) return;
    const label = it.name || it.email || "#" + idx;
    if (!confirm("从列表删除：\n" + label + "\n\n仅移出本页列表，不删除号池文件。")) return;
    removeAtIndexes([idx]);
    setStatus("已删除 " + label, true);
  }

  function deleteSelected() {
    const idxs = selectedIndexes();
    if (!idxs.length) return alert("请先勾选要删除的账号");
    if (!confirm("从列表删除勾选的 " + idxs.length + " 个账号？\n仅移出本页列表，不删除号池文件。")) return;
    removeAtIndexes(idxs);
    setStatus("已删除 " + idxs.length + " 个", true);
  }

  async function loadList() {
    setStatus("加载 Grok 账号…");
    try {
      const dir = ($("dir") && $("dir").value.trim()) || "";
      const q = dir ? "?dir=" + encodeURIComponent(dir) : "";
      const j = await apiJson("/api/grok/list" + q);
      items = (j.items || []).map((x) => Object.assign({}, x));
      selected.clear();
      render();
      setStatus(j.message || `已加载 ${items.length}`, true);
    } catch (e) {
      setStatus(e.message || "加载失败", false);
      items = [];
      render();
    }
  }

  async function scanDir() {
    const dir = ($("dir") && $("dir").value.trim()) || "";
    if (!dir) return alert("请填写号池目录");
    try {
      const j = await apiJson("/api/grok/scan_dir?dir=" + encodeURIComponent(dir));
      const got = j.items || [];
      // merge by email+token
      const map = new Map(items.map((x, i) => [ (x.email||"")+"|"+String(x.access_token||"").slice(0,20), i ]));
      for (const it of got) {
        const k = (it.email||"")+"|"+String(it.access_token||"").slice(0,20);
        if (map.has(k)) items[map.get(k)] = Object.assign({}, items[map.get(k)], it);
        else items.push(it);
      }
      render();
      setStatus(j.message || "扫描完成", true);
    } catch (e) {
      setStatus(e.message || "扫描失败", false);
    }
  }

  async function parsePaste() {
    const text = ($("paste") && $("paste").value) || "";
    if (!text.trim()) return alert("请粘贴 JSON");
    try {
      const j = await apiJson("/api/grok/import_text", {
        method: "POST",
        body: { text },
      });
      if (!j.ok) throw new Error(j.message || "导入失败");
      const got = j.items || [];
      for (const it of got) items.unshift(Object.assign({}, it));
      selected.clear();
      render();
      setStatus((j.message || "已导入") + " · 请在列表勾选后点「解析/登录」", true);
    } catch (e) {
      setStatus(e.message || "导入失败", false);
    }
  }

  async function reOne(idx) {
    const it = items[idx];
    if (!it) return;
    if (!it.refresh_token) {
      setStatus((it.name || it.email || "#"+idx) + " 无 refresh_token，无法静默续期", false);
      it._result = { ok: false, message: "无 refresh_token，请完整重新登录后导入" };
      render();
      return;
    }
    setStatus("正在登录 " + (it.email || it.name || idx) + " …");
    try {
      const dir = ($("dir") && $("dir").value.trim()) || "";
      const j = await apiJson("/api/grok/refresh", {
        method: "POST",
        body: { account: it, timeout: 20, dir },
      });
      it._result = j;
      if (j.ok && j.access_token) {
        it.access_token = j.access_token;
        if (j.refresh_token) it.refresh_token = j.refresh_token;
        if (j.meta) it.meta = j.meta;
        it.refresh_missing_reason = "";
        it.revoked = false;
      } else if (j) {
        // refresh_token 被吊销/失效：标记，提示完整重登
        if (j.revoked || j.need_full_login) {
          it.revoked = !!j.revoked;
          it.need_full_login = true;
          const hint = j.hint || "请完整重新登录该邮箱并导入新的 refresh_token";
          it._result.message = (j.message || "刷新失败") + " · " + hint;
        }
      }
      setStatus((it._result && it._result.message) || j.message || (j.ok ? "成功" : "失败"), !!j.ok);
      render();
    } catch (e) {
      it._result = { ok: false, message: e.message || "失败" };
      setStatus(e.message || "失败", false);
      render();
    }
  }

  async function reSelected(onlyExpired) {
    let idxs = selectedIndexes();
    if (onlyExpired) {
      if (!idxs.length) {
        items.forEach((it, i) => {
          if (it.meta && it.meta.expired === true) idxs.push(i);
        });
      } else {
        idxs = idxs.filter((i) => items[i] && items[i].meta && items[i].meta.expired === true);
      }
      if (!idxs.length) return alert("勾选中没有已过期账号（或列表无已过期项）");
    } else {
      if (!idxs.length) return alert("请先勾选列表中的账号");
    }
    for (const i of idxs) {
      // eslint-disable-next-line no-await-in-loop
      await reOne(i);
    }
  }

  function bind() {
    if ($("dir") && !$("dir").value) {
      $("dir").placeholder = "留空=项目/号池";
    }
    $("btnRefresh").onclick = () => loadList();
    $("btnScan").onclick = () => scanDir();
    $("btnParse").onclick = () => parsePaste();
    if ($("btnParseSel")) $("btnParseSel").onclick = () => parseSelected();
    $("btnReloginSel").onclick = () => reSelected(false);
    $("btnReloginExpired").onclick = () => reSelected(true);
    if ($("btnDeleteSel")) $("btnDeleteSel").onclick = () => deleteSelected();
    if ($("chkAll")) {
      $("chkAll").onchange = () => {
        if ($("chkAll").checked) items.forEach((_, i) => selected.add(String(i)));
        else selected.clear();
        render();
      };
    }
    loadList();
    ping();
    setInterval(ping, 12000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
