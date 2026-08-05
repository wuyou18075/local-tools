/**
 * 清洗核心：Base64 还原 + 解析 + 标准表渲染
 * 供 数据清洗页 / 测活台 共用
 */
(function (global) {
  "use strict";

  let parsed = global.parsed || [];
  let cleanDirty = !!global.cleanDirty;
  let lastSourceText = global.lastSourceText || "";

  function getParsed() { return parsed; }
  function setParsed(v) { parsed = v; global.parsed = v; }
  function getCleanDirty() { return cleanDirty; }
  function setCleanDirty(v) { cleanDirty = !!v; global.cleanDirty = cleanDirty; }

const DEMO = `[https://newapi.opctoai.com/v1](https://newapi.opctoai.com/v1)
KEY=sk-jf0w8ej7nj3qk2ytfzsujejkuwegtqe


b8b5593a43d64916e34a6b46aaa5c2c2


apikey:sk-ZuXcFZXbj4dKoUCpzmjkhGUwn4HPz5dCavaUgYcWxRNVR7VLLGWVbmlczSMQlTFS
baseurl: [https://opencode.ai/zen/go/v1](https://opencode.ai/zen/go/v1)

API key：tp-sqf6hvwp61qgr6mgtzmx16ekp1x993w2swm91ea1ll8uxt6x
OpenAI 端点：https://token-plan-sgp.xiaomimimo.com/v1
Anthropic
端点：https://token-plan-sgp.xiaomimimo.com/anthropic

BaseURL: https://platform.ai.hixinghai.top
Key: sk-MLX4lYbUS4QYVyfVPYzqiFqLtw9AfS4MwNaj1JdsqBCLfmbM`;

function updateRawCount() {
  const n = $("input").value.split(/\r?\n/).filter((l) => l.trim()).length;
  $("rawCount").textContent = n + " 行";
}

function setStep(n) {
  for (let i = 1; i <= 3; i++) {
    const el = $("step" + i);
    if (!el) continue;
    el.classList.remove("active", "done");
    if (i < n) el.classList.add("done");
    if (i === n) el.classList.add("active");
  }
}

function shortHost(url) {
  try {
    const u = new URL(url);
    return u.host + (u.pathname === "/" ? "" : u.pathname);
  } catch {
    return String(url).slice(0, 48);
  }
}

// ========================= 清洗核心 =========================

/**
 * 尝试把 Base64 还原成可读文本。
 * 支持：整段、单行、带 base64:/b64: 标签；解码后若像 URL/Key/配置则替换。
 * @param {string} text
 * @returns {{text:string, decoded:number}}
 */
function expandBase64InText(text) {
  const raw = String(text || "");
  if (!raw.trim()) return { text: raw, decoded: 0 };

  let decoded = 0;

  /** @param {string} s */
  function stripB64Noise(s) {
    return String(s || "")
      .trim()
      .replace(/^["'`]+|["'`]+$/g, "")
      .replace(/\s+/g, "")
      .replace(/-/g, "+")
      .replace(/_/g, "/"); // url-safe → std
  }

  /** @param {string} s */
  function looksLikeB64Token(s) {
    const t = stripB64Noise(s);
    if (t.length < 16 || t.length > 20000) return false;
    // 已是明文 key/url 不碰
    if (/^https?:\/\//i.test(s.trim())) return false;
    if (/^(sk-ant-|sk-|gsk_|key-|api-|tp-|ck-|rk-)/i.test(s.trim())) return false;
    if (!/^[A-Za-z0-9+/]+=*$/.test(t)) return false;
    // 全 hex 且长度常见密钥长度时，留给 looksLikeKey，不当 base64 拆
    if (/^[a-f0-9]+$/i.test(t) && [32, 40, 64].includes(t.length)) return false;
    return true;
  }

  /** @param {string} s */
  function tryDecodeB64(s) {
    try {
      let t = stripB64Noise(s);
      const pad = t.length % 4;
      if (pad === 1) return "";
      if (pad) t += "=".repeat(4 - pad);
      // atob → binary string → UTF-8
      const bin = atob(t);
      // 拒绝明显二进制（大量不可打印）
      let bad = 0;
      for (let i = 0; i < bin.length; i++) {
        const c = bin.charCodeAt(i);
        if (c === 9 || c === 10 || c === 13) continue;
        if (c < 32 || c === 127) bad++;
      }
      if (bin.length && bad / bin.length > 0.08) return "";
      // 尝试 UTF-8
      let out = bin;
      try {
        if (typeof TextDecoder !== "undefined") {
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          out = new TextDecoder("utf-8", { fatal: false }).decode(bytes);
        }
      } catch (_) {
        /* keep latin1 */
      }
      return out;
    } catch (_) {
      return "";
    }
  }

  /** 解码结果是否「有用」（像配置 / key / url） */
  function isUsefulDecoded(s) {
    const t = String(s || "").trim();
    if (!t || t.length < 4) return false;
    if (/https?:\/\//i.test(t)) return true;
    if (/(?:api[\s_-]*key|apikey|base\s*url|baseurl|endpoint|密钥|令牌)/i.test(t)) return true;
    if (/^(sk-ant-|sk-|gsk_|key-|api-|tp-|ck-|rk-)/i.test(t)) return true;
    if (looksLikeKey(t)) return true;
    if (looksLikeUrl(t)) return true;
    // 多行配置
    if (t.includes("\n") && /[:=]/.test(t)) return true;
    return false;
  }

  // 1) 整段几乎是纯 base64
  const compact = raw.replace(/\s+/g, "");
  if (looksLikeB64Token(compact) && compact.length >= 24) {
    const d = tryDecodeB64(compact);
    if (isUsefulDecoded(d)) {
      return { text: d, decoded: 1 };
    }
  }

  // 2) 逐行：标签行 / 纯 base64 行
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      out.push(line);
      continue;
    }

    // base64: xxx / b64=xxx / Base64：xxx
    const labeled = trimmed.match(
      /^(?:base\s*64|b64)\s*[=:：]\s*(.+)$/i,
    );
    if (labeled) {
      const d = tryDecodeB64(labeled[1]);
      if (isUsefulDecoded(d)) {
        out.push(d);
        decoded++;
        continue;
      }
    }

    // 行内：xxx base64 或 仅一行 token
    let candidate = trimmed;
    // 去掉行尾/行首的 base64 字样
    candidate = candidate
      .replace(/^(?:base\s*64|b64)\s*[=:：]?\s*/i, "")
      .replace(/\s*(?:base\s*64|b64)\s*$/i, "")
      .trim();

    if (looksLikeB64Token(candidate)) {
      const d = tryDecodeB64(candidate);
      if (isUsefulDecoded(d)) {
        // 若原行前后有非 b64 注释，尽量保留结构
        out.push(d);
        decoded++;
        continue;
      }
    }

    // 行内混排：提取长 base64 片段（≥24）
    const fragRe = /(?:^|[\s"'`=:])([A-Za-z0-9+/_-]{24,}={0,2})(?=$|[\s"'`,;])/g;
    let m;
    let rebuilt = line;
    let hit = false;
    const frags = [];
    while ((m = fragRe.exec(line)) !== null) {
      frags.push(m[1]);
    }
    for (const frag of frags) {
      if (!looksLikeB64Token(frag)) continue;
      const d = tryDecodeB64(frag);
      if (!isUsefulDecoded(d)) continue;
      // 用解码结果替换该片段（若解码多行，整行替换为解码内容）
      if (d.includes("\n") || d.includes("://") || looksLikeKey(d.trim())) {
        rebuilt = rebuilt.replace(frag, d.trim());
        hit = true;
        decoded++;
      }
    }
    out.push(hit ? rebuilt : line);
  }

  return { text: out.join("\n"), decoded };
}

function normalizeUrl(u) {
  let s = String(u || "").trim();
  s = s.replace(/^[\[<"'\`【]+/, "");
  s = s.replace(/[\]>"'\`】]+$/, "");
  s = s.replace(/[)\]】>.,;，。；]+$/g, "");
  s = s.replace(/\/+$/, "");
  if (!s) return "";
  if (!/^https?:\/\//i.test(s)) s = "https://" + s;
  s = s.replace(/\/(v1\/)?chat\/completions\/?$/i, "");
  s = s.replace(/\/(v1\/)?messages\/?$/i, "");
  s = s.replace(/\/(v1\/)?models\/?$/i, "");
  return s.replace(/\/+$/, "");
}

function looksLikeKey(s) {
  if (!s) return false;
  s = String(s).trim().replace(/^["'`]+|["'`]+$/g, "");
  if (!s || s.includes("://") || s.includes("/")) return false;
  if (/^(sk-ant-|sk-|gsk_|key-|api-|tp-|ck-|rk-)/i.test(s)) return true;
  if (/^[a-f0-9]{32}$/i.test(s)) return true;
  if (/^[a-f0-9]{40}$/i.test(s)) return true;
  if (/^[a-f0-9]{64}$/i.test(s)) return true;
  if (/^[A-Za-z0-9_\-.]{20,}$/.test(s) && !/\./.test(s)) return true;
  if (/^[A-Za-z0-9_\-.]{32,}$/.test(s) && !/^[a-z0-9.-]+\.[a-z]{2,}/i.test(s)) return true;
  return false;
}

function looksLikeUrl(s) {
  if (!s) return false;
  s = String(s).trim();
  if (/^https?:\/\//i.test(s)) return true;
  if (/^[a-z0-9.-]+\.[a-z]{2,}(\/|\?|$)/i.test(s) && !looksLikeKey(s)) return true;
  return false;
}

function detectProtocol(url, hint) {
  const h = (hint || "").toLowerCase();
  if (h === "claude" || h === "anthropic") return "claude";
  if (h === "openai" || h === "oai") return "openai";
  const low = (url || "").toLowerCase();
  if (low.includes("anthropic") || /\/anthropic(\/|$)/.test(low) || low.includes("claude")) return "claude";
  return "openai";
}

function extractHint(line) {
  const l = (line || "").toLowerCase();
  if (/anthropic|claude\s*code|\bclaude\b/.test(l)) return "claude";
  if (/openai|gpt|chat\/?completions/.test(l)) return "openai";
  return "";
}

function extractUrlsFromText(text) {
  const out = [];
  const seen = new Set();
  const push = (u) => {
    const n = normalizeUrl(u);
    if (!n || seen.has(n)) return;
    seen.add(n);
    out.push(n);
  };

  const mdRe = /\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)/gi;
  let m;
  while ((m = mdRe.exec(text)) !== null) push(m[2]);

  const urlRe = /https?:\/\/[^\s<>"'`，,;；）)\]】>]+/gi;
  while ((m = urlRe.exec(text)) !== null) {
    let u = m[0].replace(/\)+$/g, "");
    push(u);
  }
  return out;
}

function extractKeysFromText(text) {
  const keys = [];
  const seen = new Set();
  const push = (k) => {
    k = String(k || "").trim().replace(/^["'`]+|["'`]+$/g, "");
    k = k.replace(/[.,;，。；]+$/g, "");
    if (!looksLikeKey(k) || seen.has(k)) return;
    seen.add(k);
    keys.push(k);
  };

  const labeled =
    /(?:api[\s_-]*keys?|apikey|api_key|密钥|令牌|token|secret|key)\s*[=:：]\s*([A-Za-z0-9_\-.]{8,})/gi;
  let m;
  while ((m = labeled.exec(text)) !== null) push(m[1]);

  let rest = text
    .replace(/\[[^\]]*\]\(https?:\/\/[^)]+\)/gi, " ")
    .replace(/https?:\/\/\S+/gi, " ")
    .replace(
      /(?:api[\s_-]*keys?|apikey|api_key|base\s*url|baseurl|endpoint|端点|地址|密钥|令牌|token|secret|key|openai|anthropic|claude)\s*[=:：]?/gi,
      " "
    )
    .replace(/[|｜,，]/g, " ");

  for (const p of rest.split(/\s+/).filter(Boolean)) push(p);
  return keys;
}

function stripNoiseLine(line) {
  return String(line || "")
    .replace(/^\s*[-*•·>]+\s*/, "")
    .replace(/^#+\s*/, "")
    .trim();
}

/**
 * 智能清洗（块级配对，避免 sticky key 串台）：
 *
 * 例：同一地址 + 两个 Key 应出 2 条
 *   https://oneapi.hk
 *   sk-AAA
 *   https://oneapi.hk
 *   sk-BBB
 *
 * 例：一个 Key + OpenAI/Anthropic 双端点应出 2 条
 *   key
 *   .../v1
 *   .../anthropic
 */
function parseAll(text, defaultProto) {
  let lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
  const merged = [];
  for (let i = 0; i < lines.length; i++) {
    let line = stripNoiseLine(lines[i]);
    if (!line) {
      merged.push("");
      continue;
    }
    if (/^(anthropic|openai|claude(\s*code)?)\s*$/i.test(line) && i + 1 < lines.length) {
      const nxt = stripNoiseLine(lines[i + 1]);
      if (/端点|endpoint|base|url|https?:|\[/i.test(nxt)) {
        merged.push(line + " " + nxt);
        i++;
        continue;
      }
    }
    merged.push(line);
  }

  // 按空行分块；块内再按「url/key 交替」切成子组
  // 先整篇抽成有序 token，再用交替边界切段
  const tokens = [];
  for (const raw of merged) {
    if (!raw) {
      tokens.push({ type: "break" });
      continue;
    }
    if (raw.startsWith("#") || raw.startsWith("//") || raw.startsWith(";")) continue;

    const hint = extractHint(raw);
    // 「兼容 openai / anthropic」→ 双协议提示
    let dual = false;
    if (/兼容/.test(raw) && /openai/i.test(raw) && /anthropic|claude/i.test(raw)) dual = true;
    if (/openai\s*\/\s*anthropic/i.test(raw) || /anthropic\s*\/\s*openai/i.test(raw)) dual = true;

    const urls = extractUrlsFromText(raw);
    const keys = extractKeysFromText(raw);

    const keyFirst = /^(?:api[\s_-]*keys?|apikey|api_key|密钥|令牌|token|secret|key)\s*[=:：]/i.test(
      raw.trim()
    );
    const urlFirst = /^(?:base\s*url|baseurl|endpoint|端点|地址|openai|anthropic|claude|\[|https?:)/i.test(
      raw.trim()
    );

    if (dual) tokens.push({ type: "dual" });

    const emitUrls = () => {
      for (const u of urls) {
        tokens.push({
          type: "url",
          value: u,
          protocol: detectProtocol(u, hint || defaultProto),
          hint,
        });
      }
    };
    const emitKeys = () => {
      for (const k of keys) tokens.push({ type: "key", value: k, hint });
    };

    if (keyFirst && !urlFirst) {
      emitKeys();
      emitUrls();
    } else {
      emitUrls();
      emitKeys();
    }
  }

  // 切成 segments：空行 break 切开；同时「key 后紧跟 url」视为新一对的开始边界
  // 更稳妥：整段收集 urls/keys 后按规则配对，但「url key url key」要 zip 而不是 1key×Nurl
  const segments = [];
  let cur = { urls: [], keys: [], dual: false };

  function pushSeg() {
    if (cur.urls.length || cur.keys.length) {
      segments.push(cur);
      cur = { urls: [], keys: [], dual: false };
    } else {
      cur = { urls: [], keys: [], dual: false };
    }
  }

  // 用状态机：记录上一个实质 token 类型，url→key 完成一对后若再来 url 则新开段
  let lastSolid = ""; // 'url' | 'key' | ''
  for (const t of tokens) {
    if (t.type === "break") {
      pushSeg();
      lastSolid = "";
      continue;
    }
    if (t.type === "dual") {
      cur.dual = true;
      continue;
    }
    if (t.type === "url") {
      // 已经有 key 且再来 url → 新的一对开始（oneapi + keyA, oneapi + keyB）
      if (cur.keys.length > 0 && lastSolid === "key") {
        pushSeg();
      }
      cur.urls.push(t);
      lastSolid = "url";
    } else if (t.type === "key") {
      // 已经完成 url+key 又来 key，且只有 1 个 url → 多 key 同地址，留在同段
      // 若 urls 与 keys 已经等长，再来 key 且后面可能还有 url——先放同段，最后 zip
      cur.keys.push(t.value);
      lastSolid = "key";
    }
  }
  pushSeg();

  const targets = [];
  // sticky 只保存「不完整段」：仅有 url 或仅有 key，供下一段补全
  // 完整配对成功后清空，避免孤立 hex 误绑到上一个地址
  let stickyUrls = [];
  let stickyKeys = [];

  function emitPair(urlItem, key, forceProto) {
    if (!urlItem || !key) return;
    const base_url = normalizeUrl(typeof urlItem === "string" ? urlItem : urlItem.value);
    const hint = typeof urlItem === "object" ? urlItem.protocol || urlItem.hint : "";
    const protocol = forceProto || detectProtocol(base_url, hint || defaultProto);
    const id = base_url + "||" + key + "||" + protocol;
    targets.push({
      name: shortHost(base_url),
      base_url,
      api_key: key,
      protocol,
      _id: id,
    });
  }

  function pairSegment(urls, keys, dual) {
    if (!urls.length && !keys.length) return { usedUrls: [], usedKeys: [] };

    let u = urls.slice();
    let k = keys.slice();

    // 仅从不完整 sticky 补全：本段缺什么才借什么
    if (!u.length && k.length && stickyUrls.length) u = stickyUrls.slice();
    if (!k.length && u.length && stickyKeys.length) k = stickyKeys.slice();

    if (!u.length || !k.length) {
      // 仍不完整：写入 sticky，等待后续段
      if (urls.length && !keys.length) {
        stickyUrls = urls.slice();
        stickyKeys = [];
      } else if (keys.length && !urls.length) {
        // 孤立 key：不继承旧 url 时记为 sticky key；清空 sticky url 防串台
        stickyKeys = keys.slice();
        stickyUrls = [];
      }
      return { usedUrls: [], usedKeys: [] };
    }

    const usedUrls = [];
    const usedKeys = [];

    const pairOnce = (urlItem, key) => {
      emitPair(urlItem, key);
      usedUrls.push(normalizeUrl(urlItem.value || urlItem));
      usedKeys.push(key);
    };

    if (k.length === 1 && u.length >= 1) {
      for (const urlItem of u) pairOnce(urlItem, k[0]);
    } else if (u.length === 1 && k.length >= 1) {
      for (const key of k) pairOnce(u[0], key);
    } else if (u.length === k.length) {
      for (let i = 0; i < u.length; i++) pairOnce(u[i], k[i]);
    } else if (u.length > k.length) {
      for (let i = 0; i < u.length; i++) pairOnce(u[i], k[Math.min(i, k.length - 1)]);
    } else {
      for (let i = 0; i < k.length; i++) pairOnce(u[Math.min(i, u.length - 1)], k[i]);
    }

    // 配对成功，清空 sticky
    stickyUrls = [];
    stickyKeys = [];
    return { usedUrls, usedKeys };
  }

  // 若状态机把「url key url key」切成两段，每段 1url1key → 两对，正确
  // 若没切开而落在同段 2url2key → zip，也正确
  const allKeys = tokens.filter((t) => t.type === "key").map((t) => t.value);
  const allUrls = tokens.filter((t) => t.type === "url").map((t) => normalizeUrl(t.value));
  const pairedKeys = new Set();
  const pairedUrls = new Set();

  for (const seg of segments) {
    const r = pairSegment(seg.urls, seg.keys, seg.dual);
    for (const x of r.usedKeys || []) pairedKeys.add(x);
    for (const x of r.usedUrls || []) pairedUrls.add(x);
  }

  const out = [];
  const seen = new Set();
  for (const t of targets) {
    if (seen.has(t._id)) continue;
    seen.add(t._id);
    out.push(t);
    pairedKeys.add(t.api_key);
    pairedUrls.add(t.base_url);
  }

  out._orphans = {
    keys: [...new Set(allKeys.filter((k) => !pairedKeys.has(k)))],
    urls: [...new Set(allUrls.filter((u) => !pairedUrls.has(u)))],
  };
  return out;
}

/** 从可编辑清洗表读取当前行（用户可能已手动改过） */
function readCleanTable() {
  const rows = document.querySelectorAll("#cleanBody tr[data-row]");
  const out = [];
  rows.forEach((tr) => {
    const url = (tr.querySelector(".inp-url")?.value || "").trim();
    const key = (tr.querySelector(".inp-key")?.value || "").trim();
    if (!url && !key) return;
    const base_url = normalizeUrl(url);
    out.push({
      name: shortHost(base_url || url),
      base_url: base_url || url,
      api_key: key,
      protocol: "auto",
      _id: (base_url || url) + "||" + key + "||auto",
    });
  });
  return out;
}

function markCleanDirty() {
  cleanDirty = true;
  const flag = $("dirtyFlag");
  if (flag) flag.classList.add("show");
  try {
    if (typeof syncParsedFromTable === "function") syncParsedFromTable();
    const arr = (parsed || []).map((x) => ({
      base_url: x.base_url || "",
      api_key: x.api_key || "",
      protocol: x.protocol || "auto",
      name: x.name || "",
    })).filter((x) => x.base_url && x.api_key);
    localStorage.setItem("live_clean_targets", JSON.stringify(arr));
  } catch (_) {}
}

function clearCleanDirty() {
  cleanDirty = false;
  const flag = $("dirtyFlag");
  if (flag) flag.classList.remove("show");
}

/** 用 parsed 数组整表渲染可编辑清洗表（每次清洗都完整刷新） */
function renderCleanTable(list, orphans) {
  const wrap = $("cleanTableWrap");
  if (!wrap) return;

  if (!list.length) {
    let msg = "没有清洗出「地址 + Key」。\n请确保同时有 URL 和 Key（支持 markdown 链接、KEY=、裸 hex）。";
    if (orphans?.keys?.length) {
      msg += "\n\n未配对 Key:\n" + orphans.keys.map((k) => "  " + maskKey(k)).join("\n");
    }
    if (orphans?.urls?.length) {
      msg += "\n\n未配对 URL:\n" + orphans.urls.map((u) => "  " + u).join("\n");
    }
    wrap.innerHTML = `<div class="preview-box empty" id="preview">${escapeHtml(msg)}</div>`;
    $("parsedCount").textContent = "0 个目标";
    return;
  }

  const rows = list
    .map((x, i) => {
      return `<tr data-row="${i}">
        <td class="col-idx">${i + 1}</td>
        <td class="col-url"><input class="inp-url" type="text" value="${escapeHtml(x.base_url)}" spellcheck="false" /></td>
        <td class="col-key"><input class="inp-key" type="text" value="${escapeHtml(x.api_key)}" spellcheck="false" /></td>
        <td class="col-act"><button type="button" class="del-btn" data-del="${i}" title="删除">×</button></td>
      </tr>`;
    })
    .join("");

  let orphanHtml = "";
  if (orphans?.keys?.length || orphans?.urls?.length) {
    const bits = [];
    if (orphans.keys?.length) bits.push("未配对 Key: " + orphans.keys.map(maskKey).join(", "));
    if (orphans.urls?.length) bits.push("未配对 URL: " + orphans.urls.join(", "));
    orphanHtml = `<div class="orphan-note">${escapeHtml(bits.join("\n"))}</div>`;
  }

  wrap.innerHTML = `
    <div class="dirty-flag" id="dirtyFlag">标准表已手动改过。再点「从粘贴区重洗」会用左侧原文覆盖本表。</div>
    <div class="clean-scroll">
      <table class="clean-table">
        <thead>
          <tr>
            <th class="col-idx">#</th>
            <th class="col-url">地址 BaseURL</th>
            <th class="col-key">API Key</th>
            <th class="col-act"></th>
          </tr>
        </thead>
        <tbody id="cleanBody">${rows}</tbody>
      </table>
    </div>
    ${orphanHtml}`;

  // 绑定编辑 / 删除 → 标记 dirty，并同步 parsed
  const body = $("cleanBody");
  body?.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("input", () => {
      markCleanDirty();
      syncParsedFromTable();
    });
  });
  body?.querySelectorAll(".del-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      btn.closest("tr")?.remove();
      renumberCleanTable();
      markCleanDirty();
      syncParsedFromTable();
    });
  });

  $("parsedCount").textContent = list.length + " 个目标";
}

function renumberCleanTable() {
  document.querySelectorAll("#cleanBody tr[data-row]").forEach((tr, i) => {
    tr.dataset.row = String(i);
    const idx = tr.querySelector(".col-idx");
    if (idx) idx.textContent = String(i + 1);
  });
}

function syncParsedFromTable() {
  parsed = readCleanTable();
  $("parsedCount").textContent = parsed.length + " 个目标";
}

function addCleanRow(url = "", key = "") {
  let body = $("cleanBody");
  if (!body) {
    // 表还不存在时先渲染空表
    renderCleanTable([{ base_url: url || "https://", api_key: key || "", protocol: "auto", name: "", _id: "new" }], {});
    body = $("cleanBody");
    if (url || key) return;
  }
  const i = body.querySelectorAll("tr").length;
  const tr = document.createElement("tr");
  tr.dataset.row = String(i);
  tr.innerHTML = `
    <td class="col-idx">${i + 1}</td>
    <td class="col-url"><input class="inp-url" type="text" value="${escapeHtml(url)}" spellcheck="false" /></td>
    <td class="col-key"><input class="inp-key" type="text" value="${escapeHtml(key)}" spellcheck="false" /></td>
    <td class="col-act"><button type="button" class="del-btn" title="删除">×</button></td>`;
  body.appendChild(tr);
  tr.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("input", () => {
      markCleanDirty();
      syncParsedFromTable();
    });
  });
  tr.querySelector(".del-btn")?.addEventListener("click", () => {
    tr.remove();
    renumberCleanTable();
    markCleanDirty();
    syncParsedFromTable();
  });
  markCleanDirty();
  syncParsedFromTable();
  tr.querySelector(".inp-url")?.focus();
}

/**
 * 重新清洗：永远从左侧当前原文完整重算，并整表刷新覆盖旧表。
 * force=true 时即使 running 也只刷新展示（runChecks 内用）。
 */
function doParse(opts = {}) {
  const { keepResults = false, silent = false } = opts;
  setStep(1);

  const inputEl = $("input");
  if (!inputEl) return [];
  const sourceRaw = inputEl.value;

  // 自动转 Base64：默认开；可用 opts.decodeBase64 或 #optAutoB64 关闭
  let decodeB64 = opts.decodeBase64;
  if (decodeB64 === undefined) {
    const cb = $("optAutoB64");
    decodeB64 = cb ? !!cb.checked : true;
  }
  let expanded = { text: sourceRaw, decoded: 0 };
  if (decodeB64) {
    expanded = expandBase64InText(sourceRaw);
  }
  const source = expanded.text;
  // 仅当勾选自动转 Base64 且确实解码成功时，写回输入框便于核对
  if (decodeB64 && expanded.decoded > 0 && source !== sourceRaw) {
    inputEl.value = source;
    updateRawCount();
  }
  lastSourceText = source;
  const protoEl = $("defaultProto");
  const defaultProto = (protoEl && protoEl.value) || "openai";

  const fresh = parseAll(source, defaultProto);
  const orphans = fresh._orphans || { keys: [], urls: [] };
  parsed = fresh.slice ? fresh.slice() : [...fresh];
  parsed._orphans = orphans;

  clearCleanDirty();
  renderCleanTable(parsed, orphans);
  try {
    const arr = (parsed || []).map((x) => ({
      base_url: x.base_url || "",
      api_key: x.api_key || "",
      protocol: x.protocol || "auto",
      name: x.name || "",
    })).filter((x) => x.base_url && x.api_key);
    localStorage.setItem("live_clean_targets", JSON.stringify(arr));
  } catch (_) {}
  try {
    localStorage.setItem("live_raw_input", inputEl.value || "");
  } catch (_) {}

  if (!keepResults) {
    if ($("resultList")) $("resultList").innerHTML = "";
    if ($("progressBar")) $("progressBar").style.width = "0%";
    if (typeof setStats === "function") setStats();
  }

  if (parsed.length) {
    if (!silent) {
      const b64hint = expanded.decoded > 0 ? ` · Base64还原 ${expanded.decoded} 处` : "";
      if ($("serverText")) $("serverText").textContent = `已清洗 · ${parsed.length} 个${b64hint}`;
      if (expanded.decoded > 0 && typeof toast === "function") {
        toast(`已还原 Base64 ${expanded.decoded} 处`, "ok");
      }
    }
  }
  return parsed;
}


  // keep window-level aliases in sync
  Object.defineProperty(global, "parsed", {
    get() { return parsed; },
    set(v) { parsed = v; },
    configurable: true,
  });
  Object.defineProperty(global, "cleanDirty", {
    get() { return cleanDirty; },
    set(v) { cleanDirty = !!v; },
    configurable: true,
  });
  Object.defineProperty(global, "lastSourceText", {
    get() { return lastSourceText; },
    set(v) { lastSourceText = v || ""; },
    configurable: true,
  });

  Object.assign(global, {
    DEMO,
    updateRawCount,
    setStep,
    shortHost,
    expandBase64InText,
    normalizeUrl,
    looksLikeKey,
    looksLikeUrl,
    detectProtocol,
    extractHint,
    extractUrlsFromText,
    extractKeysFromText,
    stripNoiseLine,
    parseAll,
    readCleanTable,
    markCleanDirty,
    clearCleanDirty,
    renderCleanTable,
    renumberCleanTable,
    syncParsedFromTable,
    addCleanRow,
    doParse,
    CLEAN_LS_KEY: "live_clean_targets",
    CLEAN_RAW_KEY: "live_raw_input",
    saveCleanTargets(list) {
      try {
        const arr = (list || []).map((x) => ({
          base_url: x.base_url || "",
          api_key: x.api_key || "",
          protocol: x.protocol || "auto",
          name: x.name || "",
        })).filter((x) => x.base_url && x.api_key);
        localStorage.setItem("live_clean_targets", JSON.stringify(arr));
        return arr.length;
      } catch (e) { return 0; }
    },
    loadCleanTargets() {
      try {
        const raw = localStorage.getItem("live_clean_targets");
        if (!raw) return [];
        const arr = JSON.parse(raw);
        return Array.isArray(arr) ? arr : [];
      } catch (e) { return []; }
    },
  });
})(typeof window !== "undefined" ? window : globalThis);
