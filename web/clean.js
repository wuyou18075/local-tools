/* 数据清洗页：粘贴 → 标准表，结果写入 localStorage 供测活台使用 */
(function () {
  "use strict";

  const OPT_KEY_B64 = "clean_opt_auto_b64";
  const OPT_KEY_LIVE = "clean_opt_live_refresh";

  function isChecked(id, defaultOn) {
    const el = $(id);
    if (!el) return !!defaultOn;
    return !!el.checked;
  }

  function loadOpts() {
    try {
      const b64 = localStorage.getItem(OPT_KEY_B64);
      const live = localStorage.getItem(OPT_KEY_LIVE);
      // 默认勾选：未存过 / 空 → true
      if ($("optAutoB64")) $("optAutoB64").checked = b64 === null ? true : b64 === "1";
      if ($("optLiveRefresh")) $("optLiveRefresh").checked = live === null ? true : live === "1";
    } catch (_) {
      if ($("optAutoB64")) $("optAutoB64").checked = true;
      if ($("optLiveRefresh")) $("optLiveRefresh").checked = true;
    }
  }

  function saveOpts() {
    try {
      localStorage.setItem(OPT_KEY_B64, isChecked("optAutoB64", true) ? "1" : "0");
      localStorage.setItem(OPT_KEY_LIVE, isChecked("optLiveRefresh", true) ? "1" : "0");
    } catch (_) {}
  }

  async function ping() {
    try {
      const j = await apiJson("/api/ping");
      if (!j.ok) throw new Error("bad");
      $("serverDot").className = "dot";
      $("serverText").textContent = "已连接 " + (j.version || "");
    } catch {
      $("serverDot").className = "dot off";
      $("serverText").textContent = "未连接";
    }
  }

  function restore() {
    try {
      const raw = localStorage.getItem("live_raw_input");
      if (raw && $("input")) $("input").value = raw;
    } catch (_) {}
    updateRawCount();
    const saved = loadCleanTargets();
    if (saved.length) {
      parsed = saved.map((x) => ({
        base_url: x.base_url,
        api_key: x.api_key,
        protocol: x.protocol || "auto",
        name: x.name || shortHost(x.base_url),
        _id: (x.base_url || "") + "||" + (x.api_key || "") + "||" + (x.protocol || "auto"),
      }));
      renderCleanTable(parsed, {});
      clearCleanDirty();
    } else if (($("input").value || "").trim()) {
      doParse({
        keepResults: true,
        silent: true,
        decodeBase64: isChecked("optAutoB64", true),
      });
    }
  }

  async function saveToUpstreamCache() {
    syncParsedFromTable();
    const list = readCleanTable();
    if (!list.length) {
      alert("标准表为空，请先清洗或加行");
      return;
    }
    const items = list.map((x) => ({
      base_url: x.base_url,
      api_key: x.api_key,
      protocol: x.protocol || "auto",
    }));
    try {
      const j = await apiJson("/api/upstream/add", {
        method: "POST",
        body: {
          table: "cache",
          source: "data-clean",
          items,
        },
      });
      saveCleanTargets(list);
      const msg = j.message || `已写入缓存 ${j.added || 0}`;
      if (typeof toast === "function") toast(msg, "ok");
      else alert(msg);
      if (confirm(msg + "\n是否打开上游缓存表？")) {
        location.href = "/upstream-cache";
      }
    } catch (e) {
      alert(e.message || "写入失败");
    }
  }

  function runParse(opts) {
    return doParse(
      Object.assign(
        {
          decodeBase64: isChecked("optAutoB64", true),
        },
        opts || {},
      ),
    );
  }

  function bind() {
    loadOpts();
    $("input").addEventListener("input", updateRawCount);

    const reparse = () => runParse({ keepResults: false });
    if ($("btnParse")) $("btnParse").onclick = reparse;
    if ($("btnReparse")) $("btnReparse").onclick = reparse;
    if ($("btnAddRow")) $("btnAddRow").onclick = () => addCleanRow();
    if ($("btnToCache")) $("btnToCache").onclick = () => saveToUpstreamCache();

    if ($("optAutoB64")) {
      $("optAutoB64").addEventListener("change", () => {
        saveOpts();
        // 勾选状态变化后，若左侧有内容则按新规则重洗
        if (($("input").value || "").trim() && !cleanDirty) {
          runParse({ keepResults: true, silent: true });
        }
      });
    }
    if ($("optLiveRefresh")) {
      $("optLiveRefresh").addEventListener("change", () => {
        saveOpts();
        if (isChecked("optLiveRefresh", true) && ($("input").value || "").trim() && !cleanDirty) {
          runParse({ keepResults: true, silent: true });
        }
      });
    }

    $("btnFillDemo").onclick = () => {
      $("input").value = DEMO;
      updateRawCount();
      runParse({ keepResults: false });
    };

    $("btnClear").onclick = () => {
      $("input").value = "";
      parsed = [];
      cleanDirty = false;
      lastSourceText = "";
      updateRawCount();
      const wrap = $("cleanTableWrap");
      if (wrap) {
        wrap.innerHTML = `<div class="preview-box empty" id="preview">清洗后显示地址 + Key</div>`;
      }
      $("parsedCount").textContent = "0 个";
      try {
        localStorage.removeItem("live_clean_targets");
        localStorage.removeItem("live_raw_input");
      } catch (_) {}
    };

    $("btnCopyClean").onclick = () => {
      const list = readCleanTable();
      if (!list.length) {
        runParse({ keepResults: true });
      }
      const finalList = readCleanTable();
      if (!finalList.length) return alert("无清洗结果");
      copyText(finalList.map((x) => `${x.base_url}\t${x.api_key}`).join("\n"));
      if (typeof toast === "function") toast("已复制 " + finalList.length + " 条", "ok");
      else alert("已复制 " + finalList.length + " 条");
    };

    // 实时刷新：左侧输入一变 → 右侧标准表自动刷新（默认开）
    let parseTimer = null;
    $("input").addEventListener("input", () => {
      clearTimeout(parseTimer);
      if (!isChecked("optLiveRefresh", true)) return;
      parseTimer = setTimeout(() => {
        if (!isChecked("optLiveRefresh", true)) return;
        if (cleanDirty) {
          const flag = $("dirtyFlag");
          if (flag) {
            flag.classList.add("show");
            flag.textContent = "标准表已手改。点「从粘贴重洗」覆盖表。";
          }
          return;
        }
        runParse({ keepResults: true, silent: true });
      }, 280);
    });

    restore();
    ping();
    setInterval(ping, 10000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
