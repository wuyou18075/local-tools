/**
 * 工具箱前端公共工具（无构建、全局挂载）
 * 各业务页在自身 script 之前引入本文件即可。
 */
(function (global) {
  "use strict";

  /**
   * @param {string} id
   * @returns {HTMLElement|null}
   */
  function $(id) {
    return document.getElementById(id);
  }

  /**
   * @param {unknown} s
   * @returns {string}
   */
  function escapeHtml(s) {
    return String(s ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  /**
   * @param {unknown} ms
   * @returns {string}
   */
  function formatLatency(ms) {
    if (ms == null || ms === "" || Number.isNaN(Number(ms))) return "-";
    const n = Number(ms);
    if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 1 : 2) + "s";
    return Math.round(n) + "ms";
  }

  /**
   * @param {unknown} ms
   * @returns {string}
   */
  function latencyClass(ms) {
    const n = Number(ms);
    if (!n || Number.isNaN(n)) return "";
    if (n <= 800) return "fast";
    if (n <= 2000) return "mid";
    return "slow";
  }

  /**
   * @param {unknown} k
   * @returns {string}
   */
  function maskKey(k) {
    if (!k) return "";
    const s = String(k);
    if (s.length <= 8) return s.slice(0, 2) + "***";
    return s.slice(0, 4) + "…" + s.slice(-4);
  }

  /**
   * @param {string} t
   * @returns {Promise<void>}
   */
  async function copyText(t) {
    const text = String(t ?? "");
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return;
      }
    } catch (_) {
      /* fallback below */
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
    } finally {
      document.body.removeChild(ta);
    }
  }

  /**
   * @param {string} msg
   * @param {"ok"|"fail"|"warn"|""} [type]
   * @param {number} [ms]
   */
  function toast(msg, type, ms) {
    let host = document.querySelector(".tb-toast-host");
    if (!host) {
      host = document.createElement("div");
      host.className = "tb-toast-host";
      document.body.appendChild(host);
    }
    const el = document.createElement("div");
    el.className = "tb-toast" + (type ? " " + type : "");
    el.textContent = String(msg ?? "");
    host.appendChild(el);
    requestAnimationFrame(function () {
      el.classList.add("show");
    });
    const ttl = typeof ms === "number" ? ms : 2200;
    setTimeout(function () {
      el.classList.remove("show");
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, 200);
    }, ttl);
  }

  /**
   * @param {string} url
   * @param {RequestInit} [opts]
   * @returns {Promise<any>}
   */
  async function apiJson(url, opts) {
    const init = Object.assign({ cache: "no-store" }, opts || {});
    if (init.body && typeof init.body === "object" && !(init.body instanceof FormData)) {
      init.headers = Object.assign(
        { "Content-Type": "application/json" },
        init.headers || {},
      );
      init.body = JSON.stringify(init.body);
    }
    const r = await fetch(url, init);
    let data = null;
    try {
      data = await r.json();
    } catch (_) {
      data = null;
    }
    if (!r.ok) {
      const msg =
        (data && (data.message || data.error)) ||
        "HTTP " + r.status;
      const err = new Error(String(msg));
      err.status = r.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  /**
   * 探测本机业务服务 /api/ping，并更新 #serverDot / #serverText（若存在）
   * @param {{dotId?:string,textId?:string,onOk?:function,onFail?:function}} [opt]
   * @returns {Promise<boolean>}
   */
  async function checkServer(opt) {
    const o = opt || {};
    const dot = $(o.dotId || "serverDot");
    const text = $(o.textId || "serverText");
    try {
      const j = await apiJson("/api/ping");
      if (!j || !j.ok) throw new Error("bad");
      if (dot) dot.className = "dot";
      if (text) {
        const extra =
          j.active_total != null
            ? " · 活跃 " + j.active_total + " / 离线 " + (j.offline_total ?? "-")
            : "";
        text.textContent = "后端 " + (j.version || "") + " 已连接" + extra;
      }
      if (typeof o.onOk === "function") o.onOk(j);
      return true;
    } catch (_) {
      if (dot) dot.className = "dot off";
      if (text) text.textContent = "未连接 · 请启动测活台服务";
      if (typeof o.onFail === "function") o.onFail();
      return false;
    }
  }

  /** 与工具箱壳同步主题（localStorage）；默认少女粉 forest */
  function applyStoredTheme() {
    try {
      const name = localStorage.getItem("toolbox_theme") || "forest";
      document.documentElement.setAttribute("data-theme", name);
    } catch (_) {
      document.documentElement.setAttribute("data-theme", "forest");
    }
  }

  applyStoredTheme();

  Object.assign(global, {
    $,
    escapeHtml,
    formatLatency,
    latencyClass,
    maskKey,
    copyText,
    toast,
    apiJson,
    checkServer,
    applyStoredTheme,
  });
})(typeof window !== "undefined" ? window : globalThis);
