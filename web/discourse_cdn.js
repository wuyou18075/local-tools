/* L站（linux.do）short-url → CDN original 直链 · 免登录下载 */
(function () {
  "use strict";

  const ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ";
  /** @type {{input:string,token:string,ext:string,sha1:string,url:string,ok:boolean,message:string}[]} */
  let results = [];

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
      $("serverText").textContent = "离线（本工具纯前端可用）";
    }
  }

  /**
   * Base62 short token → 40 位 hex SHA1
   * @param {string} shortToken
   * @returns {{ok:boolean,sha1?:string,message?:string}}
   */
  function base62ToSha1(shortToken) {
    const token = String(shortToken || "").trim();
    if (!token) return { ok: false, message: "空 token" };
    let num = 0n;
    for (let i = 0; i < token.length; i++) {
      const ch = token[i];
      const idx = ALPHABET.indexOf(ch);
      if (idx < 0) {
        return { ok: false, message: "非法字符: " + ch };
      }
      num = num * 62n + BigInt(idx);
    }
    let hex = num.toString(16);
    if (hex.length > 40) {
      return { ok: false, message: "解码结果超过 40 位 hex，token 可能无效" };
    }
    hex = hex.padStart(40, "0");
    return { ok: true, sha1: hex };
  }

  /**
   * 从一行输入提取 token + 扩展名
   * @param {string} line
   * @param {string} defaultExt
   * @returns {{token:string,ext:string,raw:string}|null}
   */
  function extractToken(line, defaultExt) {
    let s = String(line || "").trim();
    if (!s) return null;
    // 去引号
    s = s.replace(/^['"]+|['"]+$/g, "");

    let ext = defaultExt;
    let token = s;

    // 完整 URL 或 path：.../short-url/TOKEN.ext 或 .../TOKEN.ext
    const mShort = s.match(/short-url\/([0-9A-Za-z]+)(?:\.([A-Za-z0-9]+))?/i);
    if (mShort) {
      token = mShort[1];
      if (mShort[2]) ext = mShort[2].toLowerCase();
      return { token, ext, raw: s };
    }

    // 纯文件名 token.ext
    const mFile = s.match(/^([0-9A-Za-z]+)\.([A-Za-z0-9]+)$/);
    if (mFile) {
      return { token: mFile[1], ext: mFile[2].toLowerCase(), raw: s };
    }

    // 纯 token（可能带多余路径末段）
    const mTail = s.match(/([0-9A-Za-z]{8,})(?:\.([A-Za-z0-9]+))?\/?$/);
    if (mTail) {
      token = mTail[1];
      if (mTail[2]) ext = mTail[2].toLowerCase();
      return { token, ext, raw: s };
    }

    return { token: s, ext, raw: s };
  }

  /**
   * @param {string} sha1
   * @param {string} ext
   * @param {string} domain
   */
  function buildCdnUrl(sha1, ext, domain) {
    const h1 = sha1[0];
    const h2 = sha1[1];
    const h3 = sha1[2];
    const d = (domain || "cdn3.ldstatic.com").replace(/^https?:\/\//, "").replace(/\/+$/, "");
    const e = (ext || "zip").replace(/^\./, "").toLowerCase() || "zip";
    return "https://" + d + "/original/4X/" + h1 + "/" + h2 + "/" + h3 + "/" + sha1 + "." + e;
  }

  function doParse() {
    const text = ($("input") && $("input").value) || "";
    const defaultExt = (($("ext") && $("ext").value) || "zip").toLowerCase();
    const domain = (($("domain") && $("domain").value) || "cdn3.ldstatic.com").trim();
    const lines = text.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);

    results = [];
    if (!lines.length) {
      setStatus("请先粘贴 short-url 或 token", false);
      render();
      return;
    }

    for (const line of lines) {
      const parsed = extractToken(line, defaultExt);
      if (!parsed) continue;
      const decoded = base62ToSha1(parsed.token);
      if (!decoded.ok) {
        results.push({
          input: line,
          token: parsed.token,
          ext: parsed.ext,
          sha1: "",
          url: "",
          ok: false,
          message: decoded.message || "解码失败",
        });
        continue;
      }
      const url = buildCdnUrl(decoded.sha1, parsed.ext, domain);
      results.push({
        input: line,
        token: parsed.token,
        ext: parsed.ext,
        sha1: decoded.sha1,
        url,
        ok: true,
        message: "OK",
      });
    }

    const okN = results.filter((r) => r.ok).length;
    setStatus("解析完成：成功 " + okN + " / " + results.length, okN > 0);
    render();
  }

  function render() {
    const box = $("list");
    const cnt = $("resultCnt");
    const btnAll = $("btnCopyAll");
    if (cnt) cnt.textContent = results.length + " 条";
    if (btnAll) btnAll.disabled = !results.some((r) => r.ok);
    if (!box) return;

    if (!results.length) {
      box.innerHTML = '<div class="empty">解析结果会显示在这里，可点击下载或复制直链。</div>';
      return;
    }

    box.innerHTML = results
      .map((r, i) => {
        if (!r.ok) {
          return (
            '<div class="result err">' +
            '<div class="k">输入</div><div class="v">' + escapeHtml(r.input) + "</div>" +
            '<div class="k" style="margin-top:6px">错误</div><div class="v">' + escapeHtml(r.message) + "</div>" +
            "</div>"
          );
        }
        return (
          '<div class="result ok" data-i="' + i + '">' +
          '<div class="k">输入</div><div class="v">' + escapeHtml(r.input) + "</div>" +
          '<div class="k" style="margin-top:6px">Token</div><div class="v">' + escapeHtml(r.token) + " · ." + escapeHtml(r.ext) + "</div>" +
          '<div class="k" style="margin-top:6px">SHA1</div><div class="v">' + escapeHtml(r.sha1) + "</div>" +
          '<div class="k" style="margin-top:6px">CDN 直链</div>' +
          '<div class="v"><a href="' + escapeHtml(r.url) + '" target="_blank" rel="noopener noreferrer" download>' +
          escapeHtml(r.url) +
          "</a></div>" +
          '<div class="acts" style="margin-top:8px">' +
          '<a class="btn ok" href="' + escapeHtml(r.url) + '" target="_blank" rel="noopener noreferrer" download style="text-decoration:none;display:inline-block">下载 / 打开</a>' +
          '<button class="btn g" type="button" data-copy="' + i + '">复制直链</button>' +
          '<button class="btn g" type="button" data-copy-sha1="' + i + '">复制 SHA1</button>' +
          "</div></div>"
        );
      })
      .join("");

    box.querySelectorAll("[data-copy]").forEach((el) => {
      el.addEventListener("click", async () => {
        const i = Number(el.getAttribute("data-copy"));
        const r = results[i];
        if (!r || !r.url) return;
        await copyText(r.url);
        setStatus("已复制直链", true);
      });
    });
    box.querySelectorAll("[data-copy-sha1]").forEach((el) => {
      el.addEventListener("click", async () => {
        const i = Number(el.getAttribute("data-copy-sha1"));
        const r = results[i];
        if (!r || !r.sha1) return;
        await copyText(r.sha1);
        setStatus("已复制 SHA1", true);
      });
    });
  }

  async function copyAll() {
    const urls = results.filter((r) => r.ok).map((r) => r.url);
    if (!urls.length) return;
    await copyText(urls.join("\n"));
    setStatus("已复制 " + urls.length + " 条直链", true);
  }

  function bind() {
    $("btnParse") && $("btnParse").addEventListener("click", doParse);
    $("btnClear") &&
      $("btnClear").addEventListener("click", () => {
        if ($("input")) $("input").value = "";
        results = [];
        setStatus("已清空");
        render();
      });
    $("btnCopyAll") && $("btnCopyAll").addEventListener("click", copyAll);

    // 回车（Ctrl+Enter）解析；输入停顿自动解析
    let timer = null;
    const input = $("input");
    if (input) {
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          doParse();
        }
      });
      input.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          if ((input.value || "").trim()) doParse();
        }, 400);
      });
    }
    $("ext") && $("ext").addEventListener("change", () => {
      if (($("input").value || "").trim()) doParse();
    });
    $("domain") && $("domain").addEventListener("change", () => {
      if (($("input").value || "").trim()) doParse();
    });

    // 示例预填（可选）：不自动填，避免误操作
    ping();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
