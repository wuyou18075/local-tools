#!/usr/bin/env python3
"""
本机工具箱控制台桥：
- 提供页面 http://127.0.0.1:8760/
- 启停业务服务 8765
- 本地 SQLite 记忆库
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import toolbox_memory as memory

HOST = "127.0.0.1"
PORT = 8760
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVER_DIR = PROJECT_ROOT / "server"
WEB_DIR = PROJECT_ROOT / "web"
MEMORY_DB = PROJECT_ROOT / "data" / "toolbox_memory.db"

STATE_LOCK = threading.Lock()
PROC: Optional[subprocess.Popen] = None
PROC_LOG: Optional[Path] = None
LAST_DIR = ""
LAST_MSG = ""


def _json(handler: BaseHTTPRequestHandler, code: int, payload: Any) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    n = int(handler.headers.get("Content-Length") or 0)
    if n <= 0:
        return {}
    raw = handler.rfile.read(min(n, 1024 * 1024))
    try:
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _alive() -> bool:
    global PROC
    with STATE_LOCK:
        if PROC is None:
            return False
        code = PROC.poll()
        if code is not None:
            PROC = None
            return False
        return True


def _status() -> dict[str, Any]:
    running = _alive()
    pid = None
    with STATE_LOCK:
        if PROC is not None:
            pid = PROC.pid
        msg = LAST_MSG
        workdir = LAST_DIR
        log = str(PROC_LOG) if PROC_LOG else ""
    mem: dict[str, Any] = {}
    try:
        mem = memory.stats(MEMORY_DB)
    except Exception:
        mem = {"ok": False, "total": 0}
    return {
        "ok": True,
        "running": running,
        "pid": pid,
        "workdir": workdir,
        "message": msg,
        "log": log,
        "service_url": "http://127.0.0.1:8765",
        "memory_db": str(MEMORY_DB),
        "memory_total": mem.get("total", 0),
        "pages": {
            "数据清洗": "http://127.0.0.1:8765/clean",
            "上游缓存": "http://127.0.0.1:8765/upstream-cache",
            "上游路由": "http://127.0.0.1:8765/upstream-route",
            "测活台": "http://127.0.0.1:8765/",
            "账户池": "http://127.0.0.1:8765/pool",
            "入库库": "http://127.0.0.1:8765/store",
            "库管理": "http://127.0.0.1:8765/db",
            "网关": "http://127.0.0.1:8765/gateway",
            "Claude Desktop": "http://127.0.0.1:8765/claude-desktop",
            "Claude Code": "http://127.0.0.1:8765/claude-code",
            "Grok 登录": "http://127.0.0.1:8765/grok-login",
            "L站免登录下载": "http://127.0.0.1:8765/l-download",
            "nodeloc免登录": "http://127.0.0.1:8765/nodeloc",
            "WireGuard转订阅": "http://127.0.0.1:8765/wg2sub",
        },
    }


def _resolve_workdir(path: str) -> Path:
    p = Path(path or "").expanduser()
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    if p.is_file():
        p = p.parent
    return p


def _find_python() -> list[str]:
    candidates = [
        Path(os.environ.get("LocalAppData", "")) / "Python" / "pythoncore-3.14-64" / "python.exe",
        Path(os.environ.get("LocalAppData", "")) / "Python" / "bin" / "python.exe",
        Path(os.environ.get("LocalAppData", "")) / "Programs" / "Python" / "Python314" / "python.exe",
        Path(os.environ.get("LocalAppData", "")) / "Programs" / "Python" / "Python312" / "python.exe",
        Path(r"C:\Python314\python.exe"),
        Path(r"C:\Python312\python.exe"),
    ]
    for c in candidates:
        try:
            if c and c.is_file() and "WindowsApps" not in str(c):
                return [str(c)]
        except Exception:
            pass
    return [sys.executable]


def _stop_port_8765(workdir: Path) -> None:
    # 优先 server/ 下脚本，兼容旧路径 workdir 根目录
    candidates = [
        SERVER_DIR / "stop8765.ps1",
        workdir / "stop8765.ps1",
        workdir / "server" / "stop8765.ps1",
    ]
    for ps1 in candidates:
        if not ps1.is_file():
            continue
        try:
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                ],
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=20,
            )
            return
        except Exception:
            pass
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except Exception:
        pass


def start_server(workdir_raw: str) -> dict[str, Any]:
    global PROC, PROC_LOG, LAST_DIR, LAST_MSG
    workdir = _resolve_workdir(workdir_raw or str(PROJECT_ROOT))
    if not workdir.is_dir():
        return {"ok": False, "message": f"路径不存在: {workdir}"}
    script = SERVER_DIR / "api_live_server.py"
    if not script.is_file():
        return {"ok": False, "message": f"未找到 server/api_live_server.py: {script}"}

    if _alive():
        return {"ok": True, "message": "服务已在运行", **_status()}

    _stop_port_8765(workdir)
    time.sleep(0.6)

    py = _find_python()
    log_dir = PROJECT_ROOT / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "server_run.log"
    try:
        logf = open(log_path, "a", encoding="utf-8", errors="replace")
        logf.write(f"\n==== start {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        logf.flush()
    except Exception as e:
        return {"ok": False, "message": f"无法写日志: {e}"}

    creationflags = 0
    if os.name == "nt":
        # 不另开黑窗；stdout/stderr 已写入 server_run.log
        # CREATE_NO_WINDOW 在部分环境不可用时退化为 0
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)

    try:
        # --no-open：浏览器只由控制台桥打开一页，避免再弹 8765/store
        proc = subprocess.Popen(
            [
                *py,
                "-u",
                str(script),
                "--host",
                "127.0.0.1",
                "--port",
                "8765",
                "--no-open",
            ],
            cwd=str(workdir),
            stdout=logf,
            stderr=logf,
            creationflags=creationflags,
        )
    except Exception as e:
        try:
            logf.close()
        except Exception:
            pass
        return {"ok": False, "message": f"启动失败: {e}"}

    with STATE_LOCK:
        PROC = proc
        PROC_LOG = log_path
        LAST_DIR = str(workdir)
        LAST_MSG = f"已启动 PID={proc.pid}"

    # wait ready
    ready = False
    for _ in range(30):
        time.sleep(0.3)
        if not _alive():
            with STATE_LOCK:
                LAST_MSG = "进程已退出，请查看 server_run.log"
            return {"ok": False, "message": LAST_MSG, **_status()}
        try:
            import urllib.request

            with urllib.request.urlopen("http://127.0.0.1:8765/api/ping", timeout=1) as r:
                if r.status == 200:
                    ready = True
                    break
        except Exception:
            pass

    with STATE_LOCK:
        LAST_MSG = "服务已就绪" if ready else "进程已启动（等待就绪中）"
    return {"ok": True, "ready": ready, "message": LAST_MSG, **_status()}


def stop_server(workdir_raw: str = "") -> dict[str, Any]:
    global PROC, LAST_MSG
    workdir = _resolve_workdir(workdir_raw or LAST_DIR or str(PROJECT_ROOT))
    with STATE_LOCK:
        proc = PROC
        PROC = None
    if proc is not None:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
    _stop_port_8765(workdir)
    with STATE_LOCK:
        LAST_MSG = "已停止业务服务"
        LAST_DIR = str(workdir)
    return {"ok": True, "message": LAST_MSG, **_status()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _serve_file(self, file_path: Path, content_type: str = "text/html; charset=utf-8") -> None:
        if not file_path.is_file():
            _json(self, 404, {"ok": False, "message": f"缺少文件: {file_path.name}"})
            return
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query or "")

        # 控制台首页
        if path in {"/", "/index.html", "/toolbox.html", "/console"}:
            self._serve_file(WEB_DIR / "toolbox.html", "text/html; charset=utf-8")
            return

        if path in {"/api/ping", "/api/status"}:
            _json(
                self,
                200,
                {
                    "ok": True,
                    "service": "toolbox-launcher",
                    "version": "1.2",
                    **_status(),
                },
            )
            return

        # 记忆库
        if path == "/api/memory/stats":
            _json(self, 200, memory.stats(MEMORY_DB))
            return
        if path == "/api/memory/get":
            key = str((qs.get("key") or [""])[0] or "")
            _json(self, 200, memory.get_one(key, MEMORY_DB))
            return
        if path == "/api/memory/list":
            category = str((qs.get("category") or [""])[0] or "")
            q = str((qs.get("q") or [""])[0] or "")
            limit = int((qs.get("limit") or ["500"])[0] or 500)
            _json(
                self,
                200,
                memory.list_all(category=category, q=q, limit=limit, db_path=MEMORY_DB),
            )
            return
        if path == "/api/memory/export":
            _json(self, 200, memory.export_all(MEMORY_DB))
            return

        # 静态资源
        if path.startswith("/") and ".." not in path:
            rel = path.lstrip("/")
            if rel:
                fp = WEB_DIR / rel
                if fp.is_file() and fp.suffix.lower() in {
                    ".js",
                    ".css",
                    ".png",
                    ".svg",
                    ".ico",
                    ".json",
                    ".html",
                }:
                    mime = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                    self._serve_file(fp, mime)
                    return

        _json(self, 404, {"ok": False, "message": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        body = _read_json(self)

        if path == "/api/start":
            path_arg = str(
                body.get("path") or body.get("workdir") or body.get("script_path") or str(PROJECT_ROOT)
            )
            if path_arg:
                try:
                    memory.set_one(
                        "script_path",
                        path_arg,
                        category="settings",
                        note="工具箱本地脚本路径",
                        db_path=MEMORY_DB,
                    )
                except Exception:
                    pass
            _json(self, 200, start_server(path_arg))
            return

        if path == "/api/stop":
            path_arg = str(
                body.get("path") or body.get("workdir") or body.get("script_path") or ""
            )
            _json(self, 200, stop_server(path_arg))
            return

        if path == "/api/memory/set":
            _json(
                self,
                200,
                memory.set_one(
                    str(body.get("key") or ""),
                    body.get("value", ""),
                    str(body.get("category") or "general"),
                    str(body.get("note") or ""),
                    db_path=MEMORY_DB,
                ),
            )
            return
        if path == "/api/memory/set_many":
            items = body.get("items") if isinstance(body.get("items"), list) else []
            _json(self, 200, memory.set_many(items, db_path=MEMORY_DB))
            return
        if path == "/api/memory/delete":
            _json(
                self,
                200,
                memory.delete_one(str(body.get("key") or ""), db_path=MEMORY_DB),
            )
            return
        if path == "/api/memory/import":
            items = body.get("items") if isinstance(body.get("items"), list) else []
            _json(self, 200, memory.import_all(items, db_path=MEMORY_DB))
            return

        _json(self, 404, {"ok": False, "message": "not found"})


def main() -> int:
    parser = argparse.ArgumentParser(description="Toolbox local console bridge")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="启动控制台后自动启动业务服务 8765",
    )
    args = parser.parse_args()

    host = args.host if args.host in {"127.0.0.1", "localhost"} else "127.0.0.1"
    memory.init_db(MEMORY_DB)

    try:
        httpd = ThreadingHTTPServer((host, args.port), Handler)
    except OSError as e:
        print("=" * 56)
        print(f"[错误] 无法监听 {host}:{args.port}")
        print(f"原因: {e}")
        print("请先关闭占用 8760 的旧窗口，或运行 停止.bat")
        print("=" * 56)
        return 1

    page_url = f"http://{host}:{args.port}/"
    print("=" * 56)
    print("  工具箱控制台（本机页面）")
    print(f"  页面: {page_url}")
    print("  在页面点「启动本地服务」")
    print("  启停API: /api/start /api/stop /api/status")
    print("  记忆API: /api/memory/*")
    print(f"  记忆库: {MEMORY_DB}")
    print("  关闭本窗口 = 停止控制台桥")
    print("=" * 56)

    # 默认路径写入记忆
    try:
        memory.set_one(
            "script_path",
            str(PROJECT_ROOT),
            category="settings",
            note="默认项目目录",
            db_path=MEMORY_DB,
        )
    except Exception:
        pass

    if args.auto_start:
        try:
            st = start_server(str(PROJECT_ROOT))
            print("[auto-start]", st.get("message") or st)
        except Exception as e:
            print("[auto-start] failed:", e)

    if not args.no_open:
        try:
            import webbrowser

            webbrowser.open(page_url)
        except Exception:
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
