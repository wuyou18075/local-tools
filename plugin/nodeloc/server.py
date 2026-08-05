#!/usr/bin/env python3
"""
NodeLoc Parser Server
用法: python server.py
访问 http://127.0.0.1:8080
"""

import http.server
import urllib.request
import urllib.error
import json
import os
import gzip
from urllib.parse import urlparse, parse_qs

PORT = 8080
HOST = "127.0.0.1"
DIR = os.path.dirname(os.path.abspath(__file__))

# ─── NodeLoc Cookie ───
# 用于访问需要登录/信任等级的帖子。
# 获取方式：浏览器 F12 → 应用(Application) → Cookie → www.nodeloc.com → 复制 _t 的值
# 格式示例: COOKIE = "_t=abc123; _forum_session=def456"
COOKIE = ""  # ← 填在这里


class Handler(http.server.BaseHTTPRequestHandler):

    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path in ("/", "/index.html"):
            return self.serve_file("nodeloc-parser.html", "text/html; charset=utf-8")

        if parsed.path == "/api/proxy":
            return self.handle_proxy()

        local = os.path.join(DIR, parsed.path.lstrip("/"))
        if os.path.isfile(local):
            ext_map = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".svg": "image/svg+xml",
            }
            ct = ext_map.get(os.path.splitext(local)[1], "application/octet-stream")
            return self.serve_file(local, ct)

        self.send_error(404)

    def do_OPTIONS(self):
        self.send_cors()

    def send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def serve_file(self, path, content_type):
        full = os.path.join(DIR, path) if not os.path.isabs(path) else path
        if not os.path.isfile(full):
            self.send_error(404)
            return
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", len(data))
        self.end_headers()
        self.wfile.write(data)

    def handle_proxy(self):
        params = parse_qs(urlparse(self.path).query)
        targets = params.get("url", [])
        if not targets:
            self.send_json({"error": "Missing ?url="}, 400)
            return

        url = targets[0]
        if not url.startswith(("http://", "https://")):
            self.send_json({"error": "Invalid URL"}, 400)
            return

        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
            if COOKIE:
                headers["Cookie"] = COOKIE
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "") == "gzip":
                    raw = gzip.decompress(raw)
                body = raw.decode("utf-8", errors="replace")
                ct = resp.headers.get("Content-Type", "application/json; charset=utf-8")

                self.send_response(200)
                self.send_cors()
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", len(body.encode("utf-8")))
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:200]
            except:
                pass
            self.send_json({"error": f"HTTP {e.code}", "detail": detail}, e.code)
        except urllib.error.URLError as e:
            self.send_json({"error": f"连接失败: {e.reason}"}, 502)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        msg = fmt % args
        s = int(args[1]) if len(args) > 1 else 0
        icon = "\033[32m✓\033[0m" if s < 400 else "\033[31m✗\033[0m"
        print(f"{icon} {msg}")


if __name__ == "__main__":
    html_path = os.path.join(DIR, "nodeloc-parser.html")
    if not os.path.isfile(html_path):
        print(f"\033[33mWARNING: 未找到 {html_path}\033[0m")
    else:
        server = http.server.HTTPServer((HOST, PORT), Handler)
        print(f"\033[36m================================")
        print(f"  NodeLoc Parser")
        print(f"  http://{HOST}:{PORT}")
        if COOKIE:
            print(f"  Cookie: 已配置 ✓")
        else:
            print(f"  Cookie: 未配置（受限帖子无法访问）")
        print(f"  Ctrl+C 停止")
        print(f"================================\033[0m")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止")
            server.server_close()
