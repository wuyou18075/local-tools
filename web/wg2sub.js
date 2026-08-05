/* WireGuard .conf → subconverter ini · 纯前端 */
(function () {
  "use strict";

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
   * 从单段 conf 文本提取字段
   * @param {string} text
   * @returns {{name?:string,privateKey:string,publicKey:string,address:string,dns:string,endpoint:string,server:string,port:string,ok:boolean,reason?:string}}
   */
  function parseBlock(text) {
    const get = (key) => {
      const m = String(text || "").match(new RegExp("^\\s*" + key + "\\s*=\\s*(.+)$", "mi"));
      return m ? m[1].trim() : "";
    };
    const getall = (key) => {
      const v = get(key);
      if (!v) return [];
      return v.split(",").map((s) => s.trim()).filter(Boolean);
    };

    const privateKey = get("PrivateKey");
    const publicKey = get("PublicKey");
    const endpoint = get("Endpoint");
    const addresses = getall("Address");
    const dnsList = getall("DNS");
    const allowedIpsRaw = getall("AllowedIPs");
    const allowedIps = allowedIpsRaw.length ? allowedIpsRaw : ["0.0.0.0/0", "::/0"];
    const mtu = get("MTU") || "";
    const keepalive = get("PersistentKeepalive") || "";
    const preshared = get("PreSharedKey") || "";
    const name = get("Name") || "";

    if (!endpoint || !privateKey || !publicKey) {
      return {
        privateKey, publicKey, endpoint, addresses, dnsList, allowedIps, mtu, keepalive, preshared, name,
        server: "", port: "", ok: false,
        reason: "缺少 Endpoint / PrivateKey / PublicKey",
      };
    }

    const epParts = endpoint.split(":");
    const server = epParts.slice(0, -1).join(":") || endpoint;
    const port = epParts[epParts.length - 1] || "51820";

    return {
      name,
      privateKey,
      publicKey,
      addresses,
      dnsList,
      allowedIps,
      mtu,
      keepalive,
      preshared,
      endpoint,
      server,
      port,
      ok: true,
    };
  }

  /**
   * 把输入拆成多个 [Interface]...[Peer]... 块
   * @param {string} raw
   * @returns {{text:string,name?:string}[]}
   */
  function splitBlocks(raw) {
    const text = String(raw || "").trim();
    if (!text) return [];
    // 按 [Interface] 分割
    const parts = text.split(/\n(?=\[Interface\])/i);
    const blocks = [];
    for (let i = 0; i < parts.length; i++) {
      const t = parts[i].trim();
      if (!t) continue;
      // 尝试从前面的注释取名字（# 节点名 / ; 节点名）
      let name = "";
      const nm = t.match(/^#\s*(.+)$/m) || t.match(/^;\s*(.+)$/m);
      if (nm) name = nm[1].trim();
      blocks.push({ text: t, name });
    }
    return blocks;
  }

  let lastResult = "";

  /** YAML 字符串转义：含特殊字符的值加引号 */
  function yamlStr(s) {
    s = String(s || "");
    if (!s) return '""';
    // 含 # : { } [ ] , & * ! | > ' " % @ ` 或首尾空格 → 双引号包裹
    if (/[#:{}\[\],&*!|>'"%@`]/.test(s) || /^\s|\s$/.test(s)) {
      return '"' + s.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
    }
    return s;
  }

  /** sing-box JSON 格式（Karing 原生） */
  function genSingbox(nodes) {
    const out = { outbounds: [] };
    for (const n of nodes) {
      const obj = {
        tag: n.name,
        type: "wireguard",
        server: n.server,
        server_port: parseInt(n.port, 10) || 51820,
        local_address: n.addresses.length ? n.addresses : ["10.0.0.2/32"],
        private_key: n.privateKey,
        peer_public_key: n.publicKey,
      };
      const mtuVal = parseInt(n.mtu, 10);
      if (mtuVal && mtuVal > 0) obj.mtu = mtuVal;
      const kaVal = parseInt(n.keepalive, 10);
      if (kaVal && kaVal > 0) obj.persistent_keepalive_interval = kaVal;
      if (n.preshared) obj.pre_shared_key = n.preshared;
      if (n.dnsList.length) obj.dns = n.dnsList;
      out.outbounds.push(obj);
    }
    return JSON.stringify(out, null, 2) + "\n";
  }

  function genClashYaml(nodes) {
    const lines = ["proxies:"];
    for (const n of nodes) {
      const ipV4 = (n.addresses.find((a) => !a.includes(":")) || "10.0.0.2").replace(/\/\d+$/, "");
      const ipV6 = n.addresses.find((a) => a.includes(":"));
      lines.push("  - name: " + yamlStr(n.name));
      lines.push("    type: wireguard");
      lines.push("    ip: " + yamlStr(ipV4));
      if (ipV6) lines.push("    ipv6: " + yamlStr(ipV6.replace(/\/\d+$/, "")));
      lines.push("    private-key: " + yamlStr(n.privateKey));
      lines.push("    peers:");
      lines.push("      - server: " + yamlStr(n.server));
      lines.push("        port: " + n.port);
      lines.push("        public-key: " + yamlStr(n.publicKey));
      lines.push("        allowed-ips: [" + n.allowedIps.map((i) => "'" + i + "'").join(", ") + "]");
      if (n.preshared) lines.push("        pre-shared-key: " + yamlStr(n.preshared));
      const kaVal = parseInt(n.keepalive, 10);
      if (kaVal && kaVal > 0) lines.push("        persistent-keepalive: " + kaVal);
      if (n.mtu) lines.push("    mtu: " + n.mtu);
      if (n.dnsList.length) {
        lines.push("    remote-dns-resolve: true");
        lines.push("    dns: " + yamlStr(n.dnsList[0]));
      }
      lines.push("    udp: true");
    }
    return lines.join("\n") + "\n";
  }

  function genIni(nodes) {
    const lines = [];
    for (const n of nodes) {
      lines.push("[WireGuard " + n.name + "]");
      lines.push("type=wireguard");
      lines.push("server=" + n.server);
      lines.push("port=" + n.port);
      lines.push("private-key=" + n.privateKey);
      lines.push("public-key=" + n.publicKey);
      lines.push("ip=" + (n.addresses[0] || "10.0.0.2/32"));
      if (n.addresses.length > 1) lines.push("ipv6=" + n.addresses.slice(1).join(","));
      lines.push("allowed-ips=" + n.allowedIps.join(","));
      if (n.dnsList.length) lines.push("dns=" + n.dnsList.join(","));
      if (n.preshared) lines.push("pre-shared-key=" + n.preshared);
      const kaVal = parseInt(n.keepalive, 10);
      if (kaVal && kaVal > 0) lines.push("persistent-keepalive=" + kaVal);
      lines.push("udp=true");
      lines.push("");
    }
    return lines.join("\n");
  }

  /** 直接合并原始 .conf 内容，Karing 可直接导入 */
  function genRawConf(blocks) {
    const out = [];
    for (const b of blocks) {
      const p = parseBlock(b.text);
      if (!p.ok) continue;
      out.push("[Interface]");
      out.push("PrivateKey = " + p.privateKey);
      out.push("Address = " + (p.addresses.length ? p.addresses.join(", ") : "10.0.0.2/32"));
      if (p.dnsList.length) out.push("DNS = " + p.dnsList.join(", "));
      if (p.mtu) out.push("MTU = " + p.mtu);
      out.push("");
      out.push("[Peer]");
      out.push("PublicKey = " + p.publicKey);
      out.push("AllowedIPs = " + (p.allowedIps.length ? p.allowedIps.join(", ") : "0.0.0.0/0, ::/0"));
      out.push("Endpoint = " + p.endpoint);
      const kaVal = parseInt(p.keepalive, 10);
      if (kaVal && kaVal > 0) out.push("PersistentKeepalive = " + kaVal);
      if (p.preshared) out.push("PreSharedKey = " + p.preshared);
      out.push("");
    }
    return out.join("\n");
  }

  function getFmt() {
    const sel = $("fmtSel");
    return sel ? sel.value : "singbox";
  }

  function updateDownloadLabel() {
    const fmt = getFmt();
    const ext = fmt === "ini" ? "ini" : fmt === "conf" ? "conf" : fmt === "singbox" ? "json" : "yaml";
    const btn = $("btnDownload");
    if (btn) btn.textContent = "下载 wg-sub." + ext;
  }

  function doConvert() {
    const raw = ($("input") && $("input").value) || "";
    if (!raw.trim()) {
      setStatus("请先粘贴 .conf 内容", false);
      return;
    }

    const blocks = splitBlocks(raw);
    const nodes = [];
    let fail = 0;

    for (let i = 0; i < blocks.length; i++) {
      const b = blocks[i];
      const parsed = parseBlock(b.text);
      if (!parsed.ok) {
        fail++;
        continue;
      }
      const name = b.name || parsed.name || ("node_" + (i + 1));
      nodes.push({ ...parsed, name });
    }

    const fmt = getFmt();
    if (fmt === "conf") {
      lastResult = genRawConf(blocks);
    } else if (fmt === "ini") {
      lastResult = genIni(nodes);
    } else if (fmt === "singbox") {
      lastResult = genSingbox(nodes);
    } else {
      lastResult = genClashYaml(nodes);
    }

    const out = $("output");
    if (out) out.value = lastResult;

    $("cntTotal").textContent = String(blocks.length);
    $("cntOk").textContent = String(nodes.length);
    $("cntFail").textContent = String(fail);
    $("outStatus").textContent = nodes.length + " 节点";
    $("btnCopy").disabled = !nodes.length;
    $("btnDownload").disabled = !nodes.length;

    if (!nodes.length) {
      setStatus("未解析到有效节点（需 Endpoint + PrivateKey + PublicKey）", false);
    } else {
      setStatus("转换完成：成功 " + nodes.length + " / " + blocks.length, true);
    }
  }

  function doClear() {
    if ($("input")) $("input").value = "";
    if ($("output")) $("output").value = "";
    lastResult = "";
    $("cntTotal").textContent = "0";
    $("cntOk").textContent = "0";
    $("cntFail").textContent = "0";
    $("outStatus").textContent = "0 节点";
    $("btnCopy").disabled = true;
    $("btnDownload").disabled = true;
    setStatus("已清空");
  }

  function fillSample() {
    const sample = [
      "# 日本",
      "[Interface]",
      "PrivateKey = ANzituuQRVO+zXyrv5BTsSEbfUKomxXBpwFAZMYULXA=",
      "Address = 10.2.0.2/32",
      "DNS = 10.2.0.1",
      "",
      "[Peer]",
      "PublicKey = S4m34Hfczv02IBQV4tmTpd+mHkq3sDrabHv58J1Ikz0=",
      "Endpoint = 45.14.71.7:51820",
      "",
      "# 新加坡",
      "[Interface]",
      "PrivateKey = bBpituuQRVO+zXyrv5BTsSEbfUKomxXBpwFAZMYULXB=",
      "Address = 10.3.0.2/32",
      "DNS = 1.1.1.1",
      "",
      "[Peer]",
      "PublicKey = T4m34Hfczv02IBQV4tmTpd+mHkq3sDrabHv58J1Ikz1=",
      "Endpoint = 1.2.3.4:51820",
    ].join("\n");
    if ($("input")) $("input").value = sample;
    doConvert();
  }

  function getCurrentOutput() {
    const el = $("output");
    return el ? el.value : "";
  }

  async function copyResult() {
    const text = getCurrentOutput();
    if (!text.trim()) return;
    await copyText(text);
    const cnt = $("cntOk").textContent || "?";
    setStatus("已复制 " + cnt + " 节点", true);
  }

  function downloadResult() {
    const text = getCurrentOutput();
    if (!text.trim()) return;
    const fmt = getFmt();
    const ext = fmt === "ini" ? "ini" : fmt === "conf" ? "conf" : fmt === "singbox" ? "json" : "yaml";
    const filename = "wg-sub." + ext;
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    setStatus("已下载 " + filename, true);
  }

  /** 上传 zip 压缩包，后端解压读 .conf，自动转换 */
  function uploadZip() {
    const zipInput = $("zipInput");
    if (!zipInput) return;
    zipInput.value = "";
    zipInput.click();
  }

  async function onZipPicked(e) {
    const file = (e.target && e.target.files && e.target.files[0]) || null;
    if (!file) return;
    setStatus("正在上传并解压 " + file.name + " …");
    try {
      const buf = await file.arrayBuffer();
      const resp = await fetch("/api/wg/upload_zip", {
        method: "POST",
        body: buf,
      });
      const j = await resp.json();
      if (!j.ok) {
        setStatus(j.message || "解压失败", false);
        const extra = j.zip_files ? "\n\n压缩包内文件：\n" + j.zip_files.join("\n") : "";
        alert((j.message || "解压失败") + extra);
        return;
      }

      const files = j.files || [];
      const contents = files.map((f) => "# " + f.name + "\n" + (f.text || "").trim());
      const merged = contents.join("\n\n");

      const input = $("input");
      if (input) input.value = merged;

      setStatus(j.message || ("已读取 " + files.length + " 个 .conf"), true);
      doConvert();
    } catch (e) {
      setStatus(e.message || "上传失败", false);
    }
  }

  function bind() {
    $("btnConvert") && $("btnConvert").addEventListener("click", doConvert);
    $("btnClear") && $("btnClear").addEventListener("click", doClear);
    $("btnSample") && $("btnSample").addEventListener("click", fillSample);
    $("btnCopy") && $("btnCopy").addEventListener("click", copyResult);
    $("btnDownload") && $("btnDownload").addEventListener("click", downloadResult);
    $("btnUploadZip") && $("btnUploadZip").addEventListener("click", uploadZip);
    $("zipInput") && $("zipInput").addEventListener("change", onZipPicked);
    $("fmtSel") && $("fmtSel").addEventListener("change", () => {
      updateDownloadLabel();
      if (($("input") && $("input").value || "").trim()) doConvert();
    });

    // 输入停顿自动转换
    let timer = null;
    const input = $("input");
    if (input) {
      input.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          if ((input.value || "").trim()) doConvert();
        }, 400);
      });
    }
    updateDownloadLabel();
    ping();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
