#!/usr/bin/env python3
"""
代理 API 测活台 v3

流程（每条代理）：
  1) 前端先清洗配对（地址 + Key + 协议）
  2) GET 模型列表
  3) POST 对话（用列表里的模型，或默认模型）

协议仅两种：
  - openai  : OpenAI 标准  /v1/models  +  /v1/chat/completions
  - claude  : Claude Code/Anthropic 标准  /v1/models 或 /v1/messages

启动：
  python api_live_server.py
  → http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import ssl
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

import api_db
import api_gateway
import api_ccswitch
import api_pool
import api_upstream
import api_claude_desktop
import api_grok_login


LogFn = Optional[Callable[[dict[str, Any]], None]]


# 测活任务（轮询进度，兼容浏览器缓冲）
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_JOB_TTL_SEC = 600


def _jobs_cleanup() -> None:
    now = time.time()
    with _JOBS_LOCK:
        dead = [
            jid
            for jid, j in _JOBS.items()
            if now - float(j.get("created_at") or now) > _JOB_TTL_SEC
        ]
        for jid in dead:
            _JOBS.pop(jid, None)


class JobCancelled(Exception):
    """测活任务被用户终止。"""


def _job_create(params: dict[str, Any]) -> str:
    _jobs_cleanup()
    jid = uuid.uuid4().hex[:16]
    with _JOBS_LOCK:
        _JOBS[jid] = {
            "id": jid,
            "status": "running",  # running|done|error|cancelled
            "created_at": time.time(),
            "updated_at": time.time(),
            "logs": [],
            "result": None,
            "error": "",
            "params": params,
            "last_message": "",
            "cancel": False,
        }
    return jid


def _job_is_cancelled(jid: str) -> bool:
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        return bool(job and job.get("cancel"))


def _job_cancel(jid: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        if not job:
            return {"ok": False, "message": "任务不存在或已过期"}
        if job.get("status") in {"done", "error", "cancelled"}:
            return {
                "ok": True,
                "id": jid,
                "status": job.get("status"),
                "message": f"任务已结束（{job.get('status')}）",
            }
        job["cancel"] = True
        job["updated_at"] = time.time()
        logs = job.setdefault("logs", [])
        logs.append(
            {
                "ts": round(time.time(), 3),
                "level": "warn",
                "stage": "cancel",
                "message": "收到终止请求，正在停止…",
            }
        )
        job["last_message"] = "收到终止请求，正在停止…"
        return {"ok": True, "id": jid, "status": "running", "message": "已请求终止"}


def _job_cancel_all() -> dict[str, Any]:
    n = 0
    with _JOBS_LOCK:
        for jid, job in _JOBS.items():
            if job.get("status") == "running":
                job["cancel"] = True
                job["updated_at"] = time.time()
                logs = job.setdefault("logs", [])
                logs.append(
                    {
                        "ts": round(time.time(), 3),
                        "level": "warn",
                        "stage": "cancel",
                        "message": "收到批量终止请求，正在停止…",
                    }
                )
                job["last_message"] = "收到批量终止请求，正在停止…"
                n += 1
    return {"ok": True, "cancelled": n, "message": f"已请求终止 {n} 个进行中任务"}


def _job_append_log(jid: str, ev: dict[str, Any]) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        if not job:
            return
        logs = job.setdefault("logs", [])
        logs.append(ev)
        if len(logs) > 300:
            job["logs"] = logs[-200:]
        job["updated_at"] = time.time()
        job["last_message"] = ev.get("message") or ""


def _job_finish(
    jid: str,
    result: Optional[dict[str, Any]] = None,
    error: str = "",
    cancelled: bool = False,
) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        if not job:
            return
        # 已结束的不覆盖
        if job.get("status") in {"done", "error", "cancelled"}:
            return
        if cancelled or job.get("cancel"):
            job["status"] = "cancelled"
            job["error"] = error or "用户终止"
            if result is not None:
                job["result"] = result
        elif error:
            job["status"] = "error"
            job["error"] = error
        else:
            job["status"] = "done"
            job["result"] = result
        job["updated_at"] = time.time()


def _job_get(jid: str, after: int = 0) -> Optional[dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        if not job:
            return None
        logs = job.get("logs") or []
        after = max(0, int(after or 0))
        return {
            "ok": True,
            "id": jid,
            "status": job.get("status"),
            "error": job.get("error") or "",
            "last_message": job.get("last_message") or "",
            "log_total": len(logs),
            "logs": logs[after:],
            "next_after": len(logs),
            "result": job.get("result"),
            "cancel": bool(job.get("cancel")),
        }


def _job_run(jid: str, params: dict[str, Any]) -> None:
    def on_log(ev: dict[str, Any]) -> None:
        _job_append_log(jid, ev)

    def cancel_check() -> bool:
        return _job_is_cancelled(jid)

    try:
        result = check_proxy(
            base_url=str(params.get("base_url") or params.get("url") or ""),
            api_key=str(params.get("api_key") or params.get("key") or ""),
            model=str(params.get("model") or ""),
            timeout=float(params.get("timeout") or 15),
            protocol=str(params.get("protocol") or params.get("style") or ""),
            allow_private=bool(params.get("allow_private", False)),
            prompt=str(params.get("prompt") or "只回复一个字：好"),
            name=str(params.get("name") or ""),
            skip_chat=bool(params.get("skip_chat", False)),
            skip_models=bool(params.get("skip_models", False)),
            probe_all_modes=bool(params.get("probe_all_modes", False)),
            max_models=int(params.get("max_models") or 5),
            on_log=on_log,
            cancel_check=cancel_check,
        )
        # 若已成功拿到对话结果，优先算成功（停止点太晚不影响结果）
        if result.get("chat_ok") and not result.get("cancelled"):
            _job_finish(jid, result=result)
            return
        if _job_is_cancelled(jid) or result.get("cancelled"):
            result = dict(result or {})
            result["ok"] = False
            result["chat_ok"] = False
            result["cancelled"] = True
            result["fail_reason"] = "cancelled"
            result["message"] = "用户终止"
            result["chat_message"] = "用户终止"
            _job_append_log(
                jid,
                {"level": "warn", "stage": "cancel", "message": "任务已终止"},
            )
            _job_finish(jid, result=result, cancelled=True)
        else:
            _job_finish(jid, result=result)
    except JobCancelled:
        _job_append_log(
            jid,
            {"level": "warn", "stage": "cancel", "message": "任务已终止"},
        )
        _job_finish(
            jid,
            result={
                "ok": False,
                "cancelled": True,
                "fail_reason": "cancelled",
                "message": "用户终止",
                "chat_ok": False,
                "logs": [],
            },
            cancelled=True,
            error="用户终止",
        )
    except Exception as e:
        if _job_is_cancelled(jid):
            _job_append_log(
                jid,
                {"level": "warn", "stage": "cancel", "message": "任务已终止"},
            )
            _job_finish(
                jid,
                result={
                    "ok": False,
                    "cancelled": True,
                    "fail_reason": "cancelled",
                    "message": "用户终止",
                    "chat_ok": False,
                    "logs": [],
                },
                cancelled=True,
                error="用户终止",
            )
            return
        _job_append_log(
            jid,
            {"level": "error", "stage": "done", "message": f"测活异常: {e}"},
        )
        _job_finish(jid, error=str(e))


def _emit(on_log: LogFn, logs: list[dict[str, Any]], **event: Any) -> None:
    """记录并可选推送进度日志。"""
    item = {
        "ts": round(time.time(), 3),
        "level": event.get("level") or "info",
        "stage": event.get("stage") or "",
        "message": event.get("message") or "",
    }
    for k, v in event.items():
        if k not in item:
            item[k] = v
    logs.append(item)
    if on_log:
        try:
            on_log(item)
        except Exception:
            pass



# -------- 代理池自动监测（后台）--------
MONITOR_STATE = {
    "running": False,
    "stop": False,
    "thread": None,
    "interval_sec": 120,
    "workers": 12,
    "timeout": 10,
    "last_run_at": "",
    "last_message": "",
    "last_result": None,
    "round": 0,
}
MONITOR_LOCK = threading.Lock()


def _monitor_loop() -> None:
    import api_db
    while True:
        with MONITOR_LOCK:
            if MONITOR_STATE.get("stop"):
                MONITOR_STATE["running"] = False
                MONITOR_STATE["thread"] = None
                MONITOR_STATE["last_message"] = "监测已停止"
                return
            interval = max(30, int(MONITOR_STATE.get("interval_sec") or 120))
            workers = max(1, min(int(MONITOR_STATE.get("workers") or 12), 50))
            timeout = max(3.0, min(float(MONITOR_STATE.get("timeout") or 10), 30.0))
        try:
            ups = api_db.list_gateway_upstreams(prefer_mode="", only_enabled=True)
            if not ups:
                with MONITOR_LOCK:
                    MONITOR_STATE["last_message"] = "无启用线路，跳过本轮"
                    MONITOR_STATE["last_run_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    MONITOR_STATE["round"] = int(MONITOR_STATE.get("round") or 0) + 1
            else:
                key_map = {int(u.get("id") or 0): str(u.get("api_key") or "") for u in ups}

                def one(u):
                    return {
                        "id": u.get("id"),
                        "base_url": u.get("base_url"),
                        "check": check_proxy(
                            base_url=str(u.get("base_url") or ""),
                            api_key=str(u.get("api_key") or ""),
                            model=str(u.get("model_used") or ""),
                            timeout=timeout,
                            protocol=str(u.get("mode") or ""),
                            allow_private=False,
                            prompt="ping",
                            skip_models=True,
                            skip_chat=False,
                            probe_all_modes=False,
                            max_models=1,
                        ),
                    }

                with ThreadPoolExecutor(max_workers=min(workers, len(ups))) as ex:
                    futs = list(ex.map(one, ups))
                alive = []
                dead_ids = []
                for item in futs:
                    cid = item["id"]
                    chk = item["check"] or {}
                    ok = bool(chk.get("chat_ok"))
                    try:
                        api_db.upsert_proxy(
                            {
                                "base_url": item["base_url"],
                                "api_key": key_map.get(int(cid or 0), ""),
                                "pool": "active" if ok else "offline",
                                "mode": chk.get("mode") or "",
                                "mode_label": chk.get("mode_label") or "",
                                "model_used": chk.get("model_used") or "",
                                "latency_ms": chk.get("chat_latency_ms")
                                or chk.get("latency_ms")
                                or 0,
                                "last_status": "pass"
                                if ok
                                else (chk.get("fail_reason") or "fail"),
                                "last_message": (chk.get("message") or "")[:300],
                                "gateway_enabled": 1 if ok else 0,
                            },
                            pool=("active" if ok else "offline"),
                        )
                    except Exception:
                        pass
                    if ok:
                        alive.append(
                            {
                                "id": cid,
                                "latency_ms": chk.get("chat_latency_ms")
                                or chk.get("latency_ms")
                                or 0,
                                "model_used": chk.get("model_used") or "",
                                "base_url": item["base_url"],
                            }
                        )
                    else:
                        dead_ids.append(cid)
                switched = None
                if alive:
                    alive.sort(
                        key=lambda x: x.get("latency_ms")
                        if x.get("latency_ms") and x["latency_ms"] > 0
                        else 999999
                    )
                    best = alive[0]
                    try:
                        switched = api_ccswitch.switch_current_by_live_id(int(best["id"]))
                    except Exception as e:
                        switched = {"ok": False, "message": str(e)}
                    try:
                        api_ccswitch.set_failover_queue([int(x["id"]) for x in alive])
                    except Exception:
                        pass
                msg = f"监测完成：可用 {len(alive)} / 总数 {len(ups)}，不可用 {len(dead_ids)}"
                if switched and switched.get("ok"):
                    msg += f"；已快切 {switched.get('provider_id')}"
                with MONITOR_LOCK:
                    MONITOR_STATE["last_message"] = msg
                    MONITOR_STATE["last_run_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    MONITOR_STATE["round"] = int(MONITOR_STATE.get("round") or 0) + 1
                    MONITOR_STATE["last_result"] = {
                        "alive": alive[:20],
                        "dead_ids": dead_ids[:50],
                        "switched": switched,
                    }
        except Exception as e:
            with MONITOR_LOCK:
                MONITOR_STATE["last_message"] = f"监测异常: {e}"
                MONITOR_STATE["last_run_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        for _ in range(int(interval)):
            with MONITOR_LOCK:
                if MONITOR_STATE.get("stop"):
                    break
            time.sleep(1)


def monitor_status() -> dict:
    with MONITOR_LOCK:
        return {
            "ok": True,
            "running": bool(MONITOR_STATE.get("running")),
            "interval_sec": MONITOR_STATE.get("interval_sec"),
            "workers": MONITOR_STATE.get("workers"),
            "timeout": MONITOR_STATE.get("timeout"),
            "last_run_at": MONITOR_STATE.get("last_run_at") or "",
            "last_message": MONITOR_STATE.get("last_message") or "",
            "round": MONITOR_STATE.get("round") or 0,
            "last_result": MONITOR_STATE.get("last_result"),
        }


def monitor_start(interval_sec: int = 120, workers: int = 12, timeout: float = 10) -> dict:
    with MONITOR_LOCK:
        if (
            MONITOR_STATE.get("running")
            and MONITOR_STATE.get("thread")
            and MONITOR_STATE["thread"].is_alive()
        ):
            MONITOR_STATE["interval_sec"] = max(30, int(interval_sec or 120))
            MONITOR_STATE["workers"] = max(1, min(int(workers or 12), 50))
            MONITOR_STATE["timeout"] = max(3.0, min(float(timeout or 10), 30))
            return {
                "ok": True,
                "message": "监测已在运行（已更新参数）",
                "interval_sec": MONITOR_STATE["interval_sec"],
                "workers": MONITOR_STATE["workers"],
                "timeout": MONITOR_STATE["timeout"],
                "round": MONITOR_STATE.get("round") or 0,
                "last_message": MONITOR_STATE.get("last_message") or "",
            }
        MONITOR_STATE["stop"] = False
        MONITOR_STATE["running"] = True
        MONITOR_STATE["interval_sec"] = max(30, int(interval_sec or 120))
        MONITOR_STATE["workers"] = max(1, min(int(workers or 12), 50))
        MONITOR_STATE["timeout"] = max(3.0, min(float(timeout or 10), 30))
        t = threading.Thread(target=_monitor_loop, daemon=True)
        MONITOR_STATE["thread"] = t
        t.start()
        MONITOR_STATE["last_message"] = "监测已启动"
        return {
            "ok": True,
            "message": "监测已启动",
            "interval_sec": MONITOR_STATE["interval_sec"],
            "workers": MONITOR_STATE["workers"],
            "timeout": MONITOR_STATE["timeout"],
        }


def monitor_stop() -> dict:
    with MONITOR_LOCK:
        if not MONITOR_STATE.get("running"):
            return {"ok": True, "message": "监测未在运行"}
        MONITOR_STATE["stop"] = True
        MONITOR_STATE["last_message"] = "正在停止监测…"
        return {"ok": True, "message": "已请求停止监测"}


PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
HTML_FILE = WEB_DIR / "api_live.html"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# NodeLoc 代理允许的域名（防开放代理滥用）
_NODELOC_PROXY_HOSTS = {
    "www.nodeloc.com",
    "nodeloc.com",
    "nodeloc.cc",
    "www.nodeloc.cc",
}


def _nodeloc_cookie() -> str:
    """读取 NodeLoc Cookie：环境变量 NODELOC_COOKIE 或 data/nodeloc_cookie.txt。"""
    import os

    env = (os.environ.get("NODELOC_COOKIE") or "").strip()
    if env:
        return env
    fp = PROJECT_ROOT / "data" / "nodeloc_cookie.txt"
    try:
        if fp.is_file():
            return fp.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        pass
    return ""


def _nodeloc_proxy_fetch(url: str, timeout: float = 15.0) -> tuple[int, bytes, str]:
    """代理拉取 NodeLoc JSON。返回 (status, body_bytes, content_type)。"""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        raise ValueError("Invalid URL")
    host = (urlparse(u).hostname or "").lower()
    if host not in _NODELOC_PROXY_HOSTS:
        raise ValueError(f"仅允许代理 nodeloc 域名，当前: {host or '?'}")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    ck = _nodeloc_cookie()
    if ck:
        headers["Cookie"] = ck
    req = urllib.request.Request(u, headers=headers, method="GET")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read(8 * 1024 * 1024)
            ct = resp.headers.get("Content-Type") or "application/json; charset=utf-8"
            status = getattr(resp, "status", None) or resp.getcode() or 200
            return int(status), raw, ct
    except urllib.error.HTTPError as e:
        detail = b""
        try:
            detail = e.read(512 * 1024)
        except Exception:
            pass
        return int(e.code), detail, "application/json; charset=utf-8"


def _wg_read_zip(body: bytes) -> dict[str, Any]:
    """从 zip 压缩包读取 .conf 文件。"""
    import io
    import zipfile

    if not body:
        return {"ok": False, "message": "空数据", "files": [], "count": 0}

    try:
        zf = zipfile.ZipFile(io.BytesIO(body))
    except zipfile.BadZipFile:
        return {"ok": False, "message": "不是有效的 zip 文件", "files": [], "count": 0}

    files_out: list[dict[str, str]] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = Path(info.filename).name
        if not name.lower().endswith(".conf"):
            continue
        stem = Path(info.filename).stem
        try:
            text = zf.read(info).decode("utf-8", errors="replace").strip()
            files_out.append({"name": stem, "text": text})
        except Exception as e:
            files_out.append({"name": stem, "text": "", "error": str(e)})

    if not files_out:
        names = [Path(i.filename).name for i in zf.infolist() if not i.is_dir()][:20]
        return {
            "ok": False,
            "message": "zip 中未找到 .conf 文件",
            "zip_files": names,
            "files": [],
            "count": 0,
        }

    return {
        "ok": True,
        "files": files_out,
        "count": len(files_out),
        "message": f"从压缩包读取 {len(files_out)} 个 .conf",
    }


def is_probably_private(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return True
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    if host.startswith(("10.", "192.168.", "169.254.")):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    return False


def normalize_base_url(raw: str) -> str:
    u = (raw or "").strip().rstrip("/")
    if not u:
        return u
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    lower = u.lower()
    for suffix in (
        "/chat/completions",
        "/v1/chat/completions",
        "/v1/messages",
        "/messages",
        "/completions",
        "/v1/completions",
        "/models",
        "/v1/models",
    ):
        if lower.endswith(suffix):
            u = u[: -len(suffix)]
            lower = u.lower()
            break
    return u.rstrip("/")


def detect_protocol(base_url: str, explicit: str = "") -> str:
    """openai / claude / xai。"""
    e = (explicit or "").lower().strip()
    if e in {"openai", "oai"}:
        return "openai"
    if e in {"claude", "anthropic", "claude-code", "cc"}:
        return "claude"
    if e in {"xai", "grok", "xai_chat"}:
        return "xai"
    low = (base_url or "").lower()
    if "anthropic" in low or "/claude" in low or low.rstrip("/").endswith("/anthropic"):
        return "claude"
    if "grok.com" in low or "x.ai" in low or "/xai" in low:
        return "xai"
    return "openai"


def build_models_url(base: str, protocol: str) -> str:
    base = normalize_base_url(base)
    low = base.lower()
    if protocol == "claude":
        if low.endswith("/v1"):
            return base + "/models"
        # .../anthropic → .../anthropic/v1/models
        return base + "/v1/models"
    if re.search(r"/v\d+$", base, re.I):
        return base + "/models"
    return base + "/v1/models"


def build_chat_url(base: str, protocol: str) -> str:
    base = normalize_base_url(base)
    if protocol == "claude":
        if base.lower().endswith("/v1"):
            return base + "/messages"
        return base + "/v1/messages"
    if re.search(r"/v\d+$", base, re.I):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return k[:2] + "***"
    return k[:4] + "…" + k[-4:]


def _preview(text: str, n: int = 240) -> str:
    return (text or "").replace("\n", " ").strip()[:n]


def _error_detail(payload: Any, raw: str) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("msg") or err.get("code")
            if msg:
                return str(msg)[:320]
        if isinstance(err, str) and err:
            return err[:320]
        for k in ("message", "msg", "detail", "error_msg"):
            if payload.get(k):
                return str(payload[k])[:320]
    # HTML 404 等
    if raw and "<html" in raw.lower():
        if "404" in raw:
            return "HTTP 404（接口不存在）"
        return "返回了 HTML 页面（非 API JSON）"
    return _preview(raw, 200)


def _http_json(
    url: str,
    method: str,
    headers: dict[str, str],
    body: Optional[dict[str, Any]],
    timeout: float,
) -> tuple[Optional[int], Any, str, str]:
    data = None
    h = dict(headers)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=h, method=method.upper())
    ctx = ssl.create_default_context()
    raw = ""
    status: Optional[int] = None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read(512 * 1024).decode("utf-8", errors="replace")
        except Exception:
            raw = ""
    except urllib.error.URLError as e:
        return None, None, "", str(getattr(e, "reason", e))
    except TimeoutError:
        return None, None, "", f"超时（{timeout}s）"
    except Exception as e:
        return None, None, "", f"{type(e).__name__}: {e}"

    payload = None
    if raw:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
    return status, payload, raw, ""


def extract_model_ids(payload: Any) -> list[str]:
    ids: list[str] = []
    if not isinstance(payload, dict):
        return ids
    data = payload.get("data")
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if mid:
                    ids.append(str(mid))
            elif isinstance(item, str):
                ids.append(item)
        return ids
    models = payload.get("models")
    if isinstance(models, list):
        for item in models:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if mid:
                    ids.append(str(mid))
            elif isinstance(item, str):
                ids.append(item)
    return ids


def extract_reply_text(payload: Any, mode: str = "openai_chat") -> str:
    if not isinstance(payload, dict):
        return ""
    try:
        # Anthropic Messages
        if mode in {"anthropic", "claude", "anthropic_messages"}:
            content = payload.get("content") or []
            if isinstance(content, list):
                parts = []
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "text":
                        parts.append(str(c.get("text") or ""))
                return "".join(parts).strip()
            return ""

        # OpenAI Responses API
        if mode in {"openai_responses", "responses"}:
            if isinstance(payload.get("output_text"), str) and payload["output_text"].strip():
                return payload["output_text"].strip()
            output = payload.get("output") or []
            if isinstance(output, list):
                parts = []
                for item in output:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "message":
                        for c in item.get("content") or []:
                            if isinstance(c, dict) and c.get("type") in {
                                "output_text",
                                "text",
                            }:
                                parts.append(str(c.get("text") or ""))
                    elif item.get("type") in {"output_text", "text"}:
                        parts.append(str(item.get("text") or ""))
                if parts:
                    return "".join(parts).strip()
            # 部分中转把 responses 包成 choices
            # fallthrough

        # OpenAI Chat Completions / xAI
        choices = payload.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()
                if isinstance(content, list):
                    parts = []
                    for p in content:
                        if isinstance(p, dict) and p.get("type") == "text":
                            parts.append(str(p.get("text") or ""))
                        elif isinstance(p, str):
                            parts.append(p)
                    if parts:
                        return "".join(parts).strip()
            if choices[0].get("text"):
                return str(choices[0]["text"]).strip()
    except Exception:
        return ""
    return ""


BAD_MODEL_RE = re.compile(
    r"tts|embed|whisper|dall|image|voice|moderation|rerank|asr|stt|speech|clone",
    re.I,
)
GROK_RE = re.compile(r"grok|xai", re.I)
CLAUDE_RE = re.compile(r"claude|anthropic|sonnet|haiku|opus", re.I)


def filter_chat_models(models: list[str]) -> list[str]:
    out = []
    for m in models:
        if m and not BAD_MODEL_RE.search(m):
            out.append(m)
    return out or list(models)


def pick_models_for_mode(
    mode: str, models: list[str], preferred: str = ""
) -> list[str]:
    """按模式挑候选模型（有列表用列表，没有用常见默认）。"""
    preferred = (preferred or "").strip()
    chats = filter_chat_models(models)
    cands: list[str] = []

    def add(m: str) -> None:
        if m and m not in cands:
            cands.append(m)

    if preferred:
        add(preferred)

    if mode in {"openai_chat", "openai_responses"}:
        for m in chats:
            if not GROK_RE.search(m) and not CLAUDE_RE.search(m):
                add(m)
        for m in chats:
            add(m)
        # 拉不到列表时的常用模型（含你指定的 gpt-5.5 / 5.6 / grok）
        for d in (
            "gpt-5.6",
            "gpt-5.5",
            "gpt-5.4",
            "gpt-5.2",
            "gpt-4o",
            "gpt-4o-mini",
            "gpt-4.1",
            "gpt-4.1-mini",
            "gpt-3.5-turbo",
            "deepseek-chat",
            "deepseek-v3",
            "qwen-plus",
            "qwen2.5-72b-instruct",
        ):
            add(d)
    elif mode == "xai_chat":
        for m in chats:
            if GROK_RE.search(m):
                add(m)
        for m in chats:
            add(m)
        for d in (
            "grok-4.5",
            "grok-4",
            "grok-3",
            "grok-3-mini",
            "grok-2",
            "grok-2-latest",
            "grok-beta",
            "grok-search",
        ):
            add(d)
    elif mode == "anthropic_messages":
        for m in chats:
            if CLAUDE_RE.search(m):
                add(m)
        for m in chats:
            add(m)
        for d in (
            "claude-sonnet-4-20250514",
            "claude-opus-4-20250514",
            "claude-haiku-4-5-20251001",
            "claude-3-5-sonnet-latest",
            "claude-3-5-haiku-latest",
            "claude-3-haiku-20240307",
        ):
            add(d)
    else:
        for m in chats:
            add(m)

    return cands[:8]


# 列表失败时的全局兜底模型（不依赖 /models）
FALLBACK_CHAT_MODELS = [
    "gpt-5.6",
    "gpt-5.5",
    "gpt-5.4",
    "gpt-4o",
    "gpt-4o-mini",
    "grok-4.5",
    "grok-4",
    "grok-3",
    "claude-sonnet-4-20250514",
    "claude-haiku-4-5-20251001",
    "deepseek-chat",
]


def _is_grok_endpoint(base_url: str = "", mode: str = "") -> bool:
    low = (base_url or "").lower()
    m = (mode or "").lower()
    return (
        m in {"xai", "xai_chat", "grok"}
        or "grok.com" in low
        or "x.ai" in low
        or "/xai" in low
    )


def auth_headers_for_mode(mode: str, api_key: str, base_url: str = "") -> dict[str, str]:
    h = {
        "User-Agent": "api-proxy-live/5.1",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if mode == "anthropic_messages":
        h["x-api-key"] = api_key
        h["anthropic-version"] = "2023-06-01"
        h["Authorization"] = f"Bearer {api_key}"
    else:
        h["Authorization"] = f"Bearer {api_key}"
        h["api-key"] = api_key
    # Grok CLI 代理：chat 必须带版本头，否则 426 version(none) outdated
    if _is_grok_endpoint(base_url, mode):
        h["User-Agent"] = "grok-cli/0.1.202"
        h["x-grok-client-version"] = "0.1.202"
        h["X-Grok-Client-Version"] = "0.1.202"
        h["X-Client-Name"] = "grok-cli"
    return h


def v1_join(base: str, suffix: str) -> str:
    """把 base 拼到带 /v1 的路径上。"""
    base = normalize_base_url(base)
    low = base.lower()
    suffix = suffix if suffix.startswith("/") else "/" + suffix
    # base 已是 .../v1 或 .../anthropic/v1
    if re.search(r"/v\d+$", base, re.I):
        return base + suffix
    # base 是 .../anthropic → .../anthropic/v1/xxx
    if low.rstrip("/").endswith("/anthropic"):
        return base + "/v1" + suffix
    return base + "/v1" + suffix


def build_mode_request(
    mode: str,
    base: str,
    model: str,
    prompt: str,
    messages: Optional[list[dict[str, Any]]] = None,
    max_tokens: int = 64,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """返回 (url, headers占位不用, body)。headers 由调用方按 mode 生成。

    messages: 可选多轮历史 [{role, content}, ...]；有则优先于单句 prompt。
    """
    msgs = _normalize_chat_messages(messages, prompt)
    max_tokens = max(16, min(int(max_tokens or 64), 4096))

    if mode == "openai_chat":
        url = v1_join(base, "/chat/completions")
        body = {
            "model": model,
            "messages": msgs,
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": False,
        }
        return url, {}, body

    if mode == "openai_responses":
        url = v1_join(base, "/responses")
        # Responses API：多轮时拼成 input 文本；单轮用 prompt
        if len(msgs) == 1 and msgs[0].get("role") == "user":
            input_text = str(msgs[0].get("content") or prompt or "")
        else:
            parts = []
            for m in msgs:
                role = str(m.get("role") or "user")
                content = str(m.get("content") or "")
                parts.append(f"{role}: {content}")
            input_text = "\n".join(parts) if parts else (prompt or "")
        body = {
            "model": model,
            "input": input_text,
            "max_output_tokens": max_tokens,
        }
        return url, {}, body

    if mode == "xai_chat":
        # 马斯克 xAI：OpenAI 兼容 chat，优先 grok 模型
        url = v1_join(base, "/chat/completions")
        body = {
            "model": model,
            "messages": msgs,
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": False,
        }
        return url, {}, body

    if mode == "anthropic_messages":
        # 图片里「Anthropic Messages(原生)」
        # 兼容 base 已是 .../anthropic 或根域名
        base_n = normalize_base_url(base)
        low = base_n.lower()
        if low.rstrip("/").endswith("/anthropic"):
            url = base_n + "/v1/messages"
        elif re.search(r"/v\d+$", base_n, re.I):
            url = base_n + "/messages"
        else:
            # 根域名：先试 /v1/messages（OpenAI 网关的 anthropic 路由常见）
            url = base_n + "/v1/messages"
        # Anthropic: 只保留 user/assistant；system 单独字段
        system_parts: list[str] = []
        anth_msgs: list[dict[str, str]] = []
        for m in msgs:
            role = str(m.get("role") or "user").lower()
            content = str(m.get("content") or "")
            if role == "system":
                if content:
                    system_parts.append(content)
                continue
            if role not in {"user", "assistant"}:
                role = "user"
            anth_msgs.append({"role": role, "content": content})
        if not anth_msgs:
            anth_msgs = [{"role": "user", "content": prompt or "ping"}]
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": anth_msgs,
        }
        if system_parts:
            body["system"] = "\n".join(system_parts)
        return url, {}, body

    raise ValueError(f"unknown mode: {mode}")


def _normalize_chat_messages(
    messages: Optional[list[dict[str, Any]]],
    prompt: str = "",
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if isinstance(messages, list):
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "user").strip().lower() or "user"
            content = m.get("content")
            if content is None:
                continue
            if not isinstance(content, str):
                content = str(content)
            content = content.strip()
            if not content and role != "assistant":
                continue
            if role not in {"user", "assistant", "system"}:
                role = "user"
            out.append({"role": role, "content": content})
    if not out:
        p = (prompt or "").strip() or "ping"
        out = [{"role": "user", "content": p}]
    return out


def chat_once(
    base_url: str,
    api_key: str,
    mode: str = "openai_chat",
    model: str = "",
    messages: Optional[list[dict[str, Any]]] = None,
    prompt: str = "",
    timeout: float = 30.0,
    max_tokens: int = 512,
    allow_private: bool = False,
) -> dict[str, Any]:
    """定义测试：固定协议+模型，支持多轮 messages。"""
    base_url = (base_url or "").strip()
    api_key = (api_key or "").strip()
    mode = (mode or "openai_chat").strip()
    model = (model or "").strip() or "gpt-4o-mini"
    timeout = max(3.0, min(float(timeout or 30), 120.0))
    max_tokens = max(16, min(int(max_tokens or 512), 4096))

    if not base_url:
        return {"ok": False, "message": "缺少 base_url"}
    if not api_key:
        return {"ok": False, "message": "缺少 api_key"}
    if not allow_private and is_probably_private(base_url):
        return {"ok": False, "message": "默认拒绝内网地址"}

    # 兼容别名
    mode_map = {
        "openai": "openai_chat",
        "chat": "openai_chat",
        "responses": "openai_responses",
        "xai": "xai_chat",
        "grok": "xai_chat",
        "anthropic": "anthropic_messages",
        "claude": "anthropic_messages",
    }
    mode = mode_map.get(mode, mode)
    known = {m for m, _ in MODE_PROBE_ORDER}
    if mode not in known:
        mode = "openai_chat"

    try:
        url, _, body = build_mode_request(
            mode, base_url, model, prompt or "", messages=messages, max_tokens=max_tokens
        )
    except Exception as e:
        return {"ok": False, "message": f"构造请求失败: {e}", "mode": mode, "model": model}

    headers = auth_headers_for_mode(mode, api_key, base_url)
    t0 = time.perf_counter()
    st, payload, raw, net_err = _http_json(url, "POST", headers, body, timeout)
    latency_ms = round((time.perf_counter() - t0) * 1000, 1)

    if net_err:
        return {
            "ok": False,
            "message": net_err,
            "mode": mode,
            "model": model,
            "url": url,
            "latency_ms": latency_ms,
            "status_code": st,
        }
    if st is not None and st >= 400:
        msg = _error_detail(payload, raw) or f"HTTP {st}"
        fail_reason = ""
        if _is_client_error(st, msg):
            fail_reason = "client"
        elif _is_quota_error(st, msg):
            fail_reason = "no_quota"
        elif st in {401, 403} or _is_auth_error(st, msg):
            fail_reason = "auth"
        return {
            "ok": False,
            "message": msg,
            "mode": mode,
            "model": model,
            "url": url,
            "latency_ms": latency_ms,
            "status_code": st,
            "fail_reason": fail_reason,
            "raw_preview": _preview(raw),
        }

    reply = extract_reply_text(payload, mode)
    if not reply:
        return {
            "ok": False,
            "message": "HTTP 成功但未解析到回复",
            "mode": mode,
            "model": model,
            "url": url,
            "latency_ms": latency_ms,
            "status_code": st,
            "raw_preview": _preview(raw),
        }

    return {
        "ok": True,
        "reply": reply,
        "assistant_message": {"role": "assistant", "content": reply},
        "mode": mode,
        "mode_label": dict(MODE_PROBE_ORDER).get(mode, mode),
        "model": model,
        "url": url,
        "latency_ms": latency_ms,
        "status_code": st,
        "message": f"对话成功 · {dict(MODE_PROBE_ORDER).get(mode, mode)} · {model} · {latency_ms}ms",
    }


# 探测优先级（用户指定）：
# 1) OpenAI Chat Completions（图2）
# 2) OpenAI Responses API（图3）
# 3) 马斯克 xAI / Grok 兼容 chat
# 4) Anthropic Messages 原生（图1）
MODE_PROBE_ORDER = [
    ("openai_chat", "OpenAI Chat Completions"),
    ("openai_responses", "OpenAI Responses API"),
    ("xai_chat", "xAI/Grok Chat"),
    ("anthropic_messages", "Anthropic Messages"),
]


def _is_quota_error(status: Optional[int], msg: str) -> bool:
    """额度/余额不足：接口通、Key 有效，但没钱了。"""
    low = (msg or "").lower()
    keys = (
        "额度不足",
        "剩余额度",
        "余额不足",
        "quota",
        "insufficient",
        "insufficient_quota",
        "exceeded your current quota",
        "billing",
        "pre-consumed",
        "预扣费",
        "credit",
        "balance",
        "no energy",
        "out of credit",
        "payment required",
        "请充值",
        "充值",
        "欠费",
        "余额为",
        "剩余额度:",
        "＄-",
        "$-",
    )
    if any(k.lower() in low for k in keys):
        return True
    # 部分站用 402 / 429 表示额度
    if status == 402:
        return True
    return False


def _is_auth_error(status: Optional[int], msg: str) -> bool:
    if status in {401, 403}:
        # 403 也可能是额度，先排除额度
        if _is_quota_error(status, msg):
            return False
        return True
    low = (msg or "").lower()
    auth_keys = (
        "invalid api key",
        "invalid token",
        "incorrect api key",
        "unauthorized",
        "authentication",
        "鉴权",
        "密钥无效",
        "api key not found",
        "invalid_api_key",
        "authentication_error",
    )
    return any(k in low for k in auth_keys)


def _is_model_error(msg: str) -> bool:
    low = (msg or "").lower()
    return any(
        k in low
        for k in (
            "no available channel",
            "model_not_found",
            "model not found",
            "does not exist",
            "invalid model",
            "unknown model",
            "not available",
            "无可用",
            "不存在",
            "not supported",
            "unsupported",
        )
    )


def _is_client_error(status: Optional[int], msg: str) -> bool:
    """Grok CLI 版本头/客户端问题，不是账号本身坏了。"""
    low = (msg or "").lower()
    if status == 426:
        return True
    return any(
        k in low
        for k in (
            "outdated",
            "cli version",
            "grok cli version",
            "update to version",
            "version (none)",
            "via `grok update`",
            "installation documentation",
            "客户端版本",
            "客户端头",
        )
    )


def probe_models_list(
    base_norm: str, api_key: str, timeout: float
) -> tuple[list[str], dict[str, Any]]:
    """尽量拉模型列表（OpenAI Bearer 优先，失败再试 Anthropic header）。"""
    info: dict[str, Any] = {
        "models_ok": False,
        "models_status": None,
        "models_url": None,
        "models_message": "",
        "models_sample": "",
        "models_count": 0,
        "raw_preview": "",
    }
    candidates_urls = [
        v1_join(base_norm, "/models"),
    ]
    # 若 base 不是 anthropic 路径，也试 /anthropic/v1/models
    low = base_norm.lower()
    if "anthropic" not in low:
        candidates_urls.append(base_norm.rstrip("/") + "/anthropic/v1/models")

    header_sets = [
        auth_headers_for_mode("openai_chat", api_key, base_norm),
        auth_headers_for_mode("anthropic_messages", api_key, base_norm),
    ]
    # Grok 端点也试 grok 头
    if _is_grok_endpoint(base_norm, "xai_chat"):
        header_sets.insert(0, auth_headers_for_mode("xai_chat", api_key, base_norm))

    last_msg = ""
    last_st: Optional[int] = None
    for url in candidates_urls:
        for headers in header_sets:
            st, payload, raw, net_err = _http_json(url, "GET", headers, None, timeout)
            last_st = st
            if net_err:
                last_msg = net_err
                continue
            if st is not None and st >= 400:
                last_msg = _error_detail(payload, raw) or f"HTTP {st}"
                info["raw_preview"] = _preview(raw)
                continue
            models = extract_model_ids(payload)
            if models:
                info["models_ok"] = True
                info["models_status"] = st
                info["models_url"] = url
                info["models_count"] = len(models)
                sample = models[:12]
                more = len(models) - len(sample)
                info["models_sample"] = ", ".join(sample) + (
                    f" …(+{more})" if more > 0 else ""
                )
                info["models_message"] = f"获取到 {len(models)} 个模型"
                info["raw_preview"] = _preview(raw)
                return models, info
            last_msg = "有响应但未解析到模型 id"
            info["raw_preview"] = _preview(raw)

    info["models_status"] = last_st
    info["models_url"] = candidates_urls[0]
    info["models_message"] = last_msg or "拉取模型列表失败"
    return [], info


def probe_upstream_quick(
    base_url: str,
    api_key: str = "",
    timeout: float = 8.0,
    protocol: str = "auto",
) -> dict[str, Any]:
    """两阶段快速探测（贴近测活台，但比完整对话轻）：
    1) 地址可达（TCP 或任意 HTTP 响应）
    2) 验 Key：多路径 GET /models；拿不到列表时再试 1 枪轻量对话
       - models 成功 → pass
       - 明确 401/403 → key_fail/auth
       - 可达但 models 404/空、对话也未明确鉴权失败 → unknown
       - 对话成功 → pass（即使无 models）
    """
    import time as _time

    t0 = _time.time()
    base = normalize_base_url(str(base_url or "").strip())
    key = str(api_key or "").strip()
    if not base:
        return {
            "ok": False,
            "reach_ok": False,
            "key_ok": False,
            "status": "fail",
            "message": "缺少 base_url",
            "latency_ms": 0,
        }

    # ---- stage 1: reachability ----
    reach_ok = False
    reach_msg = ""
    try:
        u = urlparse(base)
        host = u.hostname or ""
        port = u.port or (443 if (u.scheme or "https") == "https" else 80)
        if host:
            import socket

            sock = socket.create_connection((host, int(port)), timeout=min(timeout, 5.0))
            sock.close()
            reach_ok = True
            reach_msg = f"TCP {host}:{port} 可达"
        else:
            reach_msg = "无法解析主机名"
    except Exception as e:
        try:
            st, _payload, _raw, net_err = _http_json(
                base + "/",
                "GET",
                {"User-Agent": "upstream-quick-probe/1.1"},
                None,
                min(timeout, 5.0),
            )
            if net_err and st is None:
                reach_msg = f"不可达: {net_err}"
            else:
                reach_ok = True
                reach_msg = f"HTTP 有响应{(' ' + str(st)) if st else ''}"
        except Exception:
            reach_msg = f"不可达: {e}"

    if not reach_ok:
        ms = round((_time.time() - t0) * 1000, 1)
        return {
            "ok": False,
            "reach_ok": False,
            "key_ok": False,
            "status": "unreachable",
            "message": reach_msg or "地址不可达",
            "latency_ms": ms,
            "reach_message": reach_msg,
            "base_url": base,
        }

    if not key:
        ms = round((_time.time() - t0) * 1000, 1)
        return {
            "ok": True,
            "reach_ok": True,
            "key_ok": False,
            "status": "reach_only",
            "message": reach_msg + " · 无 Key 跳过鉴权",
            "latency_ms": ms,
            "reach_message": reach_msg,
            "base_url": base,
        }

    # ---- stage 2a: multi-path models ----
    models, info = probe_models_list(base, key, timeout=timeout)
    # 再补几条常见 models 路径（probe_models_list 可能漏）
    if not (info.get("models_ok") and models):
        extra_urls = []
        low = base.lower().rstrip("/")
        if low.endswith("/v1"):
            extra_urls.append(base + "/models")
            extra_urls.append(base[: -len("/v1")] + "/models")
        else:
            extra_urls.append(base + "/models")
            extra_urls.append(base + "/v1/models")
        header_sets = [
            auth_headers_for_mode("openai_chat", key, base),
            auth_headers_for_mode("anthropic_messages", key, base),
        ]
        for url in extra_urls:
            for headers in header_sets:
                st, payload, raw, net_err = _http_json(url, "GET", headers, None, timeout)
                if net_err:
                    continue
                if st is not None and st >= 400:
                    info["models_status"] = st
                    info["models_message"] = _error_detail(payload, raw) or f"HTTP {st}"
                    continue
                ids = extract_model_ids(payload)
                if ids:
                    models = ids
                    info["models_ok"] = True
                    info["models_status"] = st
                    info["models_url"] = url
                    info["models_count"] = len(ids)
                    info["models_sample"] = ", ".join(ids[:8])
                    info["models_message"] = f"获取到 {len(ids)} 个模型"
                    break
            if info.get("models_ok"):
                break

    ms = round((_time.time() - t0) * 1000, 1)
    if info.get("models_ok") and models:
        return {
            "ok": True,
            "reach_ok": True,
            "key_ok": True,
            "status": "pass",
            "message": f"{reach_msg} · Key 有效 · {info.get('models_count') or len(models)} models",
            "latency_ms": ms,
            "reach_message": reach_msg,
            "models_count": info.get("models_count") or len(models),
            "models_sample": info.get("models_sample") or "",
            "models_status": info.get("models_status"),
            "base_url": base,
        }

    st = info.get("models_status")
    detail = str(info.get("models_message") or "未能获取模型列表")
    blob = detail.lower()
    auth_hit = st in {401, 403} or any(
        x in blob
        for x in (
            "unauthorized",
            "forbidden",
            "invalid api key",
            "invalid_api_key",
            "incorrect api key",
            "authentication failed",
            "鉴权失败",
            "未授权",
            "密钥无效",
            "api key is invalid",
            "invalid token",
            "authentication error",
        )
    )
    if auth_hit:
        return {
            "ok": False,
            "reach_ok": True,
            "key_ok": False,
            "status": "auth" if st in {401, 403} else "key_fail",
            "message": f"{reach_msg} · {detail}",
            "latency_ms": ms,
            "reach_message": reach_msg,
            "models_status": st,
            "base_url": base,
        }

    # ---- stage 2b: light chat fallback（无 models 时仍可能可用）----
    # 与测活台一致：列表失败 ≠ 死号
    chat_models = list(FALLBACK_CHAT_MODELS[:6])
    proto = (protocol or "auto").lower()
    mode_order = ["openai_chat", "openai_responses", "anthropic_messages"]
    if proto in {"claude", "anthropic"}:
        mode_order = ["anthropic_messages", "openai_chat", "openai_responses"]

    last_chat_msg = detail
    last_chat_st: Optional[int] = None
    for mode_id in mode_order:
        for model_id in chat_models:
            try:
                url, _, body = build_mode_request(
                    mode_id, base, model_id, "ping", messages=None, max_tokens=8
                )
            except Exception as e:
                last_chat_msg = f"构造请求失败: {e}"
                continue
            headers = auth_headers_for_mode(mode_id, key, base)
            st2, payload, raw, net_err = _http_json(url, "POST", headers, body, timeout)
            last_chat_st = st2
            if net_err:
                last_chat_msg = net_err
                continue
            if st2 is not None and st2 >= 400:
                last_chat_msg = _error_detail(payload, raw) or f"HTTP {st2}"
                b2 = last_chat_msg.lower()
                if st2 in {401, 403} or any(
                    x in b2
                    for x in (
                        "unauthorized",
                        "forbidden",
                        "invalid api key",
                        "invalid_api_key",
                        "incorrect api key",
                        "authentication",
                        "鉴权",
                        "未授权",
                        "密钥无效",
                    )
                ):
                    ms = round((_time.time() - t0) * 1000, 1)
                    return {
                        "ok": False,
                        "reach_ok": True,
                        "key_ok": False,
                        "status": "auth" if st2 in {401, 403} else "key_fail",
                        "message": f"{reach_msg} · 对话鉴权失败: {last_chat_msg}",
                        "latency_ms": ms,
                        "reach_message": reach_msg,
                        "models_status": st,
                        "chat_status": st2,
                        "base_url": base,
                    }
                continue
            # HTTP 2xx：粗判有回复即可
            reply = ""
            try:
                if isinstance(payload, dict):
                    # openai
                    ch = payload.get("choices")
                    if isinstance(ch, list) and ch:
                        msg = ch[0].get("message") if isinstance(ch[0], dict) else None
                        if isinstance(msg, dict):
                            reply = str(msg.get("content") or "")
                        if not reply and isinstance(ch[0], dict):
                            reply = str(ch[0].get("text") or ch[0].get("content") or "")
                    # anthropic
                    if not reply and isinstance(payload.get("content"), list):
                        for c in payload["content"]:
                            if isinstance(c, dict) and c.get("text"):
                                reply = str(c.get("text"))
                                break
                    if not reply and payload.get("output_text"):
                        reply = str(payload.get("output_text"))
            except Exception:
                reply = ""
            ms = round((_time.time() - t0) * 1000, 1)
            return {
                "ok": True,
                "reach_ok": True,
                "key_ok": True,
                "status": "pass",
                "message": f"{reach_msg} · 无模型列表但对话可用（{mode_id}/{model_id}）",
                "latency_ms": ms,
                "reach_message": reach_msg,
                "models_status": st,
                "chat_status": st2,
                "chat_model": model_id,
                "chat_mode": mode_id,
                "reply_preview": (reply or "")[:80],
                "base_url": base,
            }

    ms = round((_time.time() - t0) * 1000, 1)
    # models 常见 404 not found + 对话也没打通 → 未知（不判死）
    return {
        "ok": None,
        "reach_ok": True,
        "key_ok": None,
        "status": "unknown",
        "message": f"{reach_msg} · 未知：可达但 models/对话均未确认（models: {detail}; chat: {last_chat_msg}）",
        "latency_ms": ms,
        "reach_message": reach_msg,
        "models_status": st,
        "chat_status": last_chat_st,
        "base_url": base,
    }



def check_proxy(
    base_url: str,
    api_key: str,
    model: str = "",
    timeout: float = 15.0,
    protocol: str = "",
    allow_private: bool = False,
    prompt: str = "只回复一个字：好",
    name: str = "",
    skip_chat: bool = False,
    skip_models: bool = False,
    probe_all_modes: bool = False,
    max_models: int = 5,
    on_log: LogFn = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """
    自动模式探测测活（不选手动协议）：
      1) 拉模型列表
      2) 按优先级试对话模式，任一成功即 PASS：
         OpenAI Chat Completions → OpenAI Responses → xAI/Grok → Anthropic Messages

    拉不到模型列表 ≠ 不可用：会用 gpt-5.5 / 5.6 / grok-4.5 等兜底继续试。
    on_log: 进度回调（用于流式日志）。
    cancel_check: 返回 True 时尽快终止。
    """
    logs: list[dict[str, Any]] = []

    def _cancelled() -> bool:
        try:
            return bool(cancel_check and cancel_check())
        except Exception:
            return False

    def _raise_if_cancelled() -> None:
        if _cancelled():
            _emit(on_log, logs, level="warn", stage="cancel", message="用户终止，停止后续探测")
            raise JobCancelled("用户终止")

    api_key = (api_key or "").strip()
    base_url = (base_url or "").strip()
    # 单次 HTTP 超时（用户可调，但默认别太大）
    timeout = max(3.0, min(float(timeout or 15), 60.0))
    # 整次 check 的总预算：避免页面一直转圈
    deadline = time.perf_counter() + max(20.0, min(timeout * 3.0, 75.0))
    req_timeout = min(timeout, 12.0)
    max_models = max(1, min(int(max_models or 5), 12))
    prompt = (prompt or "只回复一个字：好").strip() or "只回复一个字：好"

    if base_url and not base_url.lower().startswith(("http://", "https://")):
        base_url = "https://" + base_url
    base_norm = normalize_base_url(base_url)

    result: dict[str, Any] = {
        "ok": False,
        "name": name or base_norm or base_url,
        "base_url": base_norm or base_url,
        "protocol": "auto",
        "mode": "",
        "mode_label": "",
        "api_key_preview": _mask_key(api_key),
        "models_url": None,
        "chat_url": None,
        "model_used": "",
        "latency_ms": 0,  # 总耗时
        "models_latency_ms": 0,  # 拉模型列表耗时
        "chat_latency_ms": 0,  # 成功对话单次耗时（消息响应速度）
        "message": "",
        "models_ok": False,
        "models_status": None,
        "models_count": 0,
        "models": [],
        "models_sample": "",
        "models_message": "",
        "chat_ok": False,
        "chat_status": None,
        "chat_message": "",
        "reply": "",
        "raw_preview": "",
        "modes_tried": [],
        "modes_detail": [],
        "fail_reason": "",  # no_quota | auth | network | all_modes | empty | ...
        "logs": logs,
        "cancelled": False,
    }

    if not base_url:
        result["message"] = "缺少代理地址"
        _emit(on_log, logs, level="error", stage="init", message="缺少代理地址")
        return result
    if not api_key:
        result["message"] = "缺少 API Key"
        _emit(on_log, logs, level="error", stage="init", message="缺少 API Key")
        return result
    if not allow_private and is_probably_private(base_norm or base_url):
        result["message"] = "默认拒绝内网地址（--allow-private 可放开）"
        _emit(on_log, logs, level="error", stage="init", message=result["message"])
        return result

    # 路径暗示可调整优先级，但不跳过其它模式
    path_hint = detect_protocol(base_norm, protocol)
    mode_order = list(MODE_PROBE_ORDER)
    if path_hint == "claude":
        # anthropic 路径优先试 Anthropic，再试其余
        mode_order = [
            ("anthropic_messages", "Anthropic Messages"),
            ("openai_chat", "OpenAI Chat Completions"),
            ("openai_responses", "OpenAI Responses API"),
            ("xai_chat", "xAI/Grok Chat"),
        ]
    elif path_hint == "xai" or _is_grok_endpoint(base_norm, protocol):
        # Grok/xAI 端点优先 xai_chat 头，再试 openai 兼容
        mode_order = [
            ("xai_chat", "xAI/Grok Chat"),
            ("openai_chat", "OpenAI Chat Completions"),
            ("openai_responses", "OpenAI Responses API"),
            ("anthropic_messages", "Anthropic Messages"),
        ]

    _emit(
        on_log,
        logs,
        stage="init",
        message=f"开始测活 {_mask_key(api_key)} @ {base_norm}",
    )
    t0 = time.perf_counter()

    # ---------- 1) 模型列表 ----------
    models: list[str] = []
    if not skip_models:
        _emit(on_log, logs, stage="models", message="正在拉取模型列表 GET /models …")
        t_models = time.perf_counter()
        models, minfo = probe_models_list(base_norm, api_key, req_timeout)
        result["models_latency_ms"] = round((time.perf_counter() - t_models) * 1000, 1)
        result.update(
            {
                "models_ok": minfo["models_ok"],
                "models_status": minfo["models_status"],
                "models_url": minfo["models_url"],
                "models_message": minfo["models_message"],
                "models_sample": minfo["models_sample"],
                "models_count": minfo["models_count"],
                "models": models,
                "raw_preview": minfo.get("raw_preview") or "",
            }
        )
        if models:
            _emit(
                on_log,
                logs,
                level="ok",
                stage="models",
                message=f"模型列表成功：{len(models)} 个（{result['models_latency_ms']}ms）",
            )
            _emit(
                on_log,
                logs,
                stage="models",
                message=f"样例: {', '.join(models[:8])}"
                + (f" …(+{len(models)-8})" if len(models) > 8 else ""),
            )
        else:
            _emit(
                on_log,
                logs,
                level="warn",
                stage="models",
                message=(
                    f"模型列表失败/为空：{minfo.get('models_message') or 'unknown'}"
                    "（不代表不可用，将用 gpt-5.5/5.6/grok-4.5 等默认模型继续试）"
                ),
            )
        # 列表明确鉴权失败 → 后面大概率也废，仍会试一轮对话（有些站 models 关了但 chat 开）
        auth_dead = result["models_status"] in {401, 403} and not result["models_ok"]
    else:
        auth_dead = False
        result["models_message"] = "已跳过模型列表"
        _emit(on_log, logs, stage="models", message="已跳过模型列表")

    # ---------- 2) 自动模式探测对话 ----------
    # 策略：有模型列表时，按「模型优先」逐个试；任一 模式×模型 成功立刻停止
    # 没有列表时，按模式优先级 + 默认模型名探测
    if skip_chat:
        result["chat_message"] = "已跳过对话"
        _emit(on_log, logs, stage="chat", message="已跳过对话测试")
    else:
        modes_detail: list[dict[str, Any]] = []
        models_tried: list[str] = []
        success = False

        # 合并候选模型：用户指定 > 列表聊天模型 > 兜底模型
        # 注意：拉不到 /models 不代表不可用，必须用默认模型继续试
        preferred = (model or "").strip()
        chat_models = filter_chat_models(models) if models else []
        model_pool: list[str] = []
        if preferred:
            model_pool.append(preferred)
        for m in chat_models:
            if m not in model_pool:
                model_pool.append(m)
        no_list = not bool(chat_models)
        # 无论列表有没有，都补兜底；列表失败时这些是主力
        for m in FALLBACK_CHAT_MODELS:
            if m not in model_pool:
                model_pool.append(m)
        for mode_id, _ in mode_order:
            for m in pick_models_for_mode(mode_id, models or [], preferred)[:3]:
                if m not in model_pool:
                    model_pool.append(m)
        if no_list:
            # 列表失败时把兜底模型提前
            head = [m for m in FALLBACK_CHAT_MODELS if m in model_pool]
            tail = [m for m in model_pool if m not in head]
            if preferred and preferred not in head:
                head = [preferred] + [m for m in head if m != preferred]
            model_pool = head + tail
            _emit(
                on_log,
                logs,
                level="warn",
                stage="chat",
                message=f"无模型列表，启用兜底模型：{', '.join(model_pool[:8])}",
            )
        else:
            _emit(
                on_log,
                logs,
                stage="chat",
                message=f"候选模型 {len(model_pool)} 个，最多试 {min(max_models, len(model_pool))} 个",
            )

        # 每个模式一条汇总（便于 UI 展示）
        mode_summary: dict[str, dict[str, Any]] = {
            mid: {
                "mode": mid,
                "label": lab,
                "ok": False,
                "status": None,
                "model": "",
                "message": "",
                "url": "",
                "tried_models": [],
                "latency_ms": None,
            }
            for mid, lab in mode_order
        }

        max_model_attempts = min(max_models, max(1, len(model_pool)))
        abort_all = False  # 网络级失败可提前结束
        last_chat_latency = 0.0

        for chat_model in model_pool[:max_model_attempts]:
            if success or abort_all:
                break
            try:
                _raise_if_cancelled()
            except JobCancelled:
                result["cancelled"] = True
                result["fail_reason"] = "cancelled"
                result["message"] = "用户终止"
                result["chat_message"] = "用户终止"
                break
            if time.perf_counter() >= deadline:
                msg = f"已达总时限，停止探测；已试 {len(models_tried)} 个模型"
                result["chat_message"] = (result.get("chat_message") or "") + f"（{msg}）"
                _emit(on_log, logs, level="warn", stage="chat", message=msg)
                break
            models_tried.append(chat_model)
            _emit(
                on_log,
                logs,
                stage="chat",
                message=f"[{len(models_tried)}/{max_model_attempts}] 试模型 {chat_model}",
                model=chat_model,
            )

            for mode_id, mode_label in mode_order:
                if success:
                    break
                try:
                    _raise_if_cancelled()
                except JobCancelled:
                    result["cancelled"] = True
                    result["fail_reason"] = "cancelled"
                    result["message"] = "用户终止"
                    result["chat_message"] = "用户终止"
                    abort_all = True
                    break
                if time.perf_counter() >= deadline:
                    abort_all = True
                    break
                headers = auth_headers_for_mode(mode_id, api_key, base_norm)
                entry = mode_summary[mode_id]
                try:
                    url, _, body = build_mode_request(
                        mode_id, base_norm, chat_model, prompt
                    )
                except Exception as e:
                    entry["message"] = str(e)
                    _emit(
                        on_log,
                        logs,
                        level="warn",
                        stage="chat",
                        message=f"  · {mode_label}: 构造请求失败 {e}",
                    )
                    continue

                _emit(
                    on_log,
                    logs,
                    stage="chat",
                    message=f"  · 请求 {mode_label} …",
                    mode=mode_id,
                    model=chat_model,
                )
                # 请求前再查一次取消，避免刚发出长请求
                try:
                    _raise_if_cancelled()
                except JobCancelled:
                    result["cancelled"] = True
                    result["fail_reason"] = "cancelled"
                    result["message"] = "用户终止"
                    result["chat_message"] = "用户终止"
                    abort_all = True
                    break
                t_chat = time.perf_counter()
                st, payload, raw, net_err = _http_json(
                    url, "POST", headers, body, req_timeout
                )
                req_ms = round((time.perf_counter() - t_chat) * 1000, 1)
                last_chat_latency = req_ms
                entry["tried_models"].append(chat_model)
                entry["status"] = st
                entry["url"] = url
                entry["latency_ms"] = req_ms

                if net_err:
                    entry["message"] = f"{net_err}（{req_ms}ms）"
                    _emit(
                        on_log,
                        logs,
                        level="error",
                        stage="chat",
                        message=f"  · {mode_label} 网络失败: {net_err}（{req_ms}ms）",
                    )
                    abort_all = True
                    break

                if st is not None and st >= 400:
                    msg = _error_detail(payload, raw) or f"HTTP {st}"
                    entry["message"] = f"{msg}（{req_ms}ms）"
                    if not result["raw_preview"]:
                        result["raw_preview"] = _preview(raw)
                    _emit(
                        on_log,
                        logs,
                        level="warn",
                        stage="chat",
                        message=f"  · {mode_label} 失败 HTTP{st}: {msg[:120]}（{req_ms}ms）",
                        status=st,
                    )
                    # CLI 版本/客户端头问题：不算号死，标记后继续/汇总
                    if _is_client_error(st, msg):
                        entry["client_error"] = True
                        entry["message"] = f"客户端问题（非号死）: {msg[:180]}（{req_ms}ms）"
                        _emit(
                            on_log,
                            logs,
                            level="warn",
                            stage="chat",
                            message="  · 识别为客户端版本/请求头问题（非账号失败）",
                        )
                        # 对 Grok 端点，后续模式多半同样缺头；可提前结束
                        if _is_grok_endpoint(base_norm, mode_id):
                            abort_all = True
                            break
                        continue
                    if _is_quota_error(st, msg):
                        _emit(
                            on_log,
                            logs,
                            level="error",
                            stage="chat",
                            message="检测到额度不足，停止继续试模型",
                        )
                        abort_all = True
                        break
                    if st in {401, 403} and _is_auth_error(st, msg):
                        continue
                    if st in {404, 405, 501, 426}:
                        continue
                    if _is_model_error(msg):
                        break
                    continue

                reply = extract_reply_text(payload, mode_id)
                if reply:
                    # 首个成功：记为整体可用；默认立刻停止（快速测活）
                    entry.update(
                        {
                            "ok": True,
                            "status": st,
                            "model": chat_model,
                            "message": f"对话成功（{req_ms}ms）",
                            "url": url,
                            "latency_ms": req_ms,
                        }
                    )
                    result["chat_ok"] = True
                    result["chat_status"] = st
                    result["chat_url"] = url
                    result["chat_latency_ms"] = req_ms
                    result["chat_message"] = (
                        f"{mode_label} 对话成功 · 响应 {req_ms}ms"
                        f"（已试模型 {len(models_tried)} 个，命中即停）"
                    )
                    result["reply"] = reply
                    result["model_used"] = chat_model
                    result["mode"] = mode_id
                    result["mode_label"] = mode_label
                    result["protocol"] = mode_id
                    if not result["raw_preview"]:
                        result["raw_preview"] = _preview(raw)
                    success = True
                    _emit(
                        on_log,
                        logs,
                        level="ok",
                        stage="chat",
                        message=f"  · {mode_label} 成功 · 模型 {chat_model} · {req_ms}ms · 回复: {str(reply)[:40]}",
                        mode=mode_id,
                        model=chat_model,
                        latency_ms=req_ms,
                    )

                    # 可选：继续扫其它协议（仅数据库管理页的“探测协议”用）
                    if probe_all_modes and time.perf_counter() < deadline:
                        winning_model = chat_model
                        for mid2, lab2 in mode_order:
                            if mid2 == mode_id:
                                continue
                            if time.perf_counter() >= deadline:
                                break
                            e2 = mode_summary[mid2]
                            if e2.get("ok"):
                                continue
                            try:
                                url2, _, body2 = build_mode_request(
                                    mid2, base_norm, winning_model, prompt
                                )
                            except Exception as ex:
                                e2["message"] = str(ex)
                                continue
                            t2 = time.perf_counter()
                            st2, payload2, raw2, err2 = _http_json(
                                url2,
                                "POST",
                                auth_headers_for_mode(mid2, api_key, base_norm),
                                body2,
                                min(req_timeout, 8.0),
                            )
                            ms2 = round((time.perf_counter() - t2) * 1000, 1)
                            e2["tried_models"].append(winning_model)
                            e2["status"] = st2
                            e2["url"] = url2
                            e2["latency_ms"] = ms2
                            if err2:
                                e2["message"] = f"{err2}（{ms2}ms）"
                                continue
                            if st2 is not None and st2 >= 400:
                                e2["message"] = (
                                    f"{_error_detail(payload2, raw2) or f'HTTP {st2}'}（{ms2}ms）"
                                )
                                continue
                            reply2 = extract_reply_text(payload2, mid2)
                            if reply2:
                                e2.update(
                                    {
                                        "ok": True,
                                        "model": winning_model,
                                        "message": f"对话成功（{ms2}ms）",
                                    }
                                )
                            else:
                                e2["message"] = f"无有效回复（{ms2}ms）"
                    break

                if isinstance(payload, dict) and payload.get("error"):
                    entry["message"] = f"{_error_detail(payload, raw)}（{req_ms}ms）"
                    continue
                entry["message"] = f"HTTP 成功但未解析到回复（{req_ms}ms）"
                if not result["raw_preview"]:
                    result["raw_preview"] = _preview(raw)

            if success:
                break

        if not result["chat_ok"] and last_chat_latency:
            result["chat_latency_ms"] = last_chat_latency

        modes_detail = list(mode_summary.values())
        modes_detail = [m for m in modes_detail if m.get("tried_models") or m.get("ok")]
        result["modes_detail"] = modes_detail
        result["modes_tried"] = [m["label"] for m in modes_detail]
        result["models_tried"] = models_tried
        result["models_tried_count"] = len(models_tried)
        # 支持的协议列表（真正对话成功的）
        supported = [m["mode"] for m in modes_detail if m.get("ok")]
        result["modes_list"] = supported
        result["supported_modes"] = [
            {"mode": m["mode"], "label": m["label"], "latency_ms": m.get("latency_ms")}
            for m in modes_detail
            if m.get("ok")
        ]

        if not result["chat_ok"]:
            bits = []
            for d in modes_detail:
                bits.append(f"{d['label']}: {d.get('message') or 'fail'}")
            result["chat_message"] = (
                f"已试 {len(models_tried)} 个模型，全部失败 → " + " | ".join(bits[:4])
            )
            if modes_detail:
                result["chat_status"] = modes_detail[-1].get("status")
            _emit(
                on_log,
                logs,
                level="error",
                stage="chat",
                message=(result.get("chat_message") or "对话失败")[:220],
            )

    result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    # ---------- 总判定 ----------
    # 成功：至少有一种对话模式真正返回了模型回复
    # 列表能拉但对话全是额度不足 → 无额度（不算成功、也不算半可用）
    if result.get("cancelled"):
        result["ok"] = False
        result["fail_reason"] = "cancelled"
        result["message"] = result.get("message") or "用户终止"
        result["chat_message"] = result.get("chat_message") or "用户终止"
        _emit(on_log, logs, level="warn", stage="done", message="用户终止")
    elif result["chat_ok"]:
        result["ok"] = True
        result["fail_reason"] = ""
        speed = (
            f" · 响应 {result['chat_latency_ms']}ms"
            if result.get("chat_latency_ms")
            else ""
        )
        extra = f"，列表{result['models_count']}模型" if result["models_ok"] else ""
        if not result["models_ok"]:
            extra += "（无列表，兜底模型成功）"
        result["message"] = (
            f"可用 · {result['mode_label']} · {result['model_used']}{speed}{extra}"
        )
        _emit(on_log, logs, level="ok", stage="done", message=result["message"])
    elif result["models_ok"] and skip_chat:
        result["ok"] = True
        result["fail_reason"] = ""
        result["message"] = f"模型列表✓（{result['models_count']}）"
        _emit(on_log, logs, level="ok", stage="done", message=result["message"])
    else:
        result["ok"] = False
        # 从各模式失败信息判断主因
        detail_msgs = []
        for d in result.get("modes_detail") or []:
            detail_msgs.append(str(d.get("message") or ""))
        joined = " | ".join(detail_msgs) + " " + str(result.get("chat_message") or "")

        quota_hits = sum(
            1
            for d in (result.get("modes_detail") or [])
            if _is_quota_error(d.get("status"), str(d.get("message") or ""))
        )
        auth_hits = sum(
            1
            for d in (result.get("modes_detail") or [])
            if _is_auth_error(d.get("status"), str(d.get("message") or ""))
        )
        client_hits = sum(
            1
            for d in (result.get("modes_detail") or [])
            if d.get("client_error")
            or _is_client_error(d.get("status"), str(d.get("message") or ""))
        )
        tried_n = len(result.get("modes_detail") or [])

        # 客户端版本/请求头问题优先识别（Grok CLI version none 等）
        if client_hits > 0 and not result["chat_ok"]:
            sample = ""
            for d in result.get("modes_detail") or []:
                if d.get("client_error") or _is_client_error(
                    d.get("status"), str(d.get("message") or "")
                ):
                    sample = str(d.get("message") or "")
                    break
            if not sample and _is_client_error(result.get("chat_status"), joined):
                sample = joined
            result["fail_reason"] = "client"
            result["message"] = "客户端问题（非号死/非对话能力失败）" + (
                f"：{sample[:160]}" if sample else ""
            )
        elif tried_n and quota_hits >= max(1, tried_n - 0) and quota_hits > 0:
            # 全部或绝大多数是额度问题
            if quota_hits == tried_n or (quota_hits >= 1 and auth_hits == 0 and not result["chat_ok"]):
                # 只要对话失败原因主要是额度，就标无额度
                result["fail_reason"] = "no_quota"
                # 抽出一条额度原文
                sample = ""
                for d in result.get("modes_detail") or []:
                    if _is_quota_error(d.get("status"), str(d.get("message") or "")):
                        sample = str(d.get("message") or "")
                        break
                result["message"] = f"无额度（Key/接口有效，但余额不足）" + (
                    f"：{sample[:120]}" if sample else ""
                )
            else:
                result["fail_reason"] = "all_modes"
                result["message"] = f"对话全模式失败：{(result.get('chat_message') or '')[:180]}"
        elif tried_n and auth_hits == tried_n:
            result["fail_reason"] = "auth"
            result["message"] = f"鉴权失败（Key 无效）" + (
                f"：{(result.get('chat_message') or '')[:120]}"
            )
        elif result["models_ok"] and not result["chat_ok"]:
            # 列表通、对话失败：再细分
            if _is_client_error(result.get("chat_status"), joined):
                result["fail_reason"] = "client"
                result["message"] = "客户端问题（非号死）" + (
                    f"：{(result.get('chat_message') or '')[:140]}"
                )
            elif _is_quota_error(result.get("chat_status"), joined):
                result["fail_reason"] = "no_quota"
                result["message"] = f"无额度（模型列表可拉，对话拒绝）" + (
                    f"：{(result.get('chat_message') or '')[:120]}"
                )
            else:
                result["fail_reason"] = "chat_fail"
                result["message"] = f"模型列表✓，对话失败：{(result.get('chat_message') or '')[:160]}"
        else:
            parts = []
            if result.get("models_message"):
                parts.append(f"列表: {result['models_message']}")
            if result.get("chat_message"):
                parts.append(f"对话: {result['chat_message'][:160]}")
            if _is_client_error(result.get("chat_status"), joined):
                result["fail_reason"] = "client"
                result["message"] = "客户端问题（非号死）" + (
                    f"：{(result.get('chat_message') or '')[:140]}"
                )
            else:
                result["fail_reason"] = "fail"
                result["message"] = "；".join(parts) or "测活失败"
        _emit(
            on_log,
            logs,
            level="error",
            stage="done",
            message=(result.get("message") or "测活失败")[:220],
            fail_reason=result.get("fail_reason"),
        )

    return result


def filter_working_models(
    base_url: str,
    api_key: str,
    timeout: float = 25.0,
    prompt: str = "只回复一个字：好",
    max_models: int = 40,
    workers: int = 4,
    allow_private: bool = False,
    preferred_mode: str = "",
) -> dict[str, Any]:
    """
    从模型列表里筛出「真正能对话」的模型。
    用户点按钮时用；找到的可用模型全部返回（可设 max_models 上限）。
    对每个模型按模式优先级试，命中一种模式即算该模型可用。
    """
    api_key = (api_key or "").strip()
    base_url = (base_url or "").strip()
    timeout = max(3.0, min(float(timeout or 25), 90.0))
    max_models = max(1, min(int(max_models or 40), 80))
    workers = max(1, min(int(workers or 4), 12))
    prompt = (prompt or "只回复一个字：好").strip() or "只回复一个字：好"

    if base_url and not base_url.lower().startswith(("http://", "https://")):
        base_url = "https://" + base_url
    base_norm = normalize_base_url(base_url)

    out: dict[str, Any] = {
        "ok": False,
        "base_url": base_norm,
        "api_key_preview": _mask_key(api_key),
        "models_total": 0,
        "models_tested": 0,
        "working": [],  # [{model, mode, mode_label, reply, latency_ms}]
        "failed": [],   # [{model, message}]
        "message": "",
        "fail_reason": "",
    }

    if not base_url or not api_key:
        out["message"] = "缺少地址或 Key"
        return out
    if not allow_private and is_probably_private(base_norm):
        out["message"] = "默认拒绝内网地址"
        return out

    models, minfo = probe_models_list(base_norm, api_key, timeout)
    if not models:
        out["message"] = minfo.get("models_message") or "无法获取模型列表"
        out["fail_reason"] = "no_models"
        return out

    chats = filter_chat_models(models)
    # 保留列表顺序，优先非 tts
    pool = chats[:max_models]
    out["models_total"] = len(models)

    path_hint = detect_protocol(base_norm, preferred_mode)
    mode_order = list(MODE_PROBE_ORDER)
    if path_hint == "claude":
        mode_order = [
            ("anthropic_messages", "Anthropic Messages"),
            ("openai_chat", "OpenAI Chat Completions"),
            ("openai_responses", "OpenAI Responses API"),
            ("xai_chat", "xAI/Grok Chat"),
        ]

    def test_one(model_id: str) -> dict[str, Any]:
        t1 = time.perf_counter()
        last_msg = ""
        for mode_id, mode_label in mode_order:
            headers = auth_headers_for_mode(mode_id, api_key, base_norm)
            try:
                url, _, body = build_mode_request(mode_id, base_norm, model_id, prompt)
            except Exception as e:
                last_msg = str(e)
                continue
            st, payload, raw, net_err = _http_json(url, "POST", headers, body, timeout)
            if net_err:
                return {
                    "model": model_id,
                    "ok": False,
                    "message": net_err,
                    "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
                    "fatal": True,  # 网络挂了
                }
            if st is not None and st >= 400:
                msg = _error_detail(payload, raw) or f"HTTP {st}"
                last_msg = msg
                if _is_quota_error(st, msg):
                    return {
                        "model": model_id,
                        "ok": False,
                        "message": msg,
                        "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
                        "fail_reason": "no_quota",
                        "fatal": True,  # 额度问题，后面模型多半一样
                    }
                if st in {401, 403} and _is_auth_error(st, msg):
                    return {
                        "model": model_id,
                        "ok": False,
                        "message": msg,
                        "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
                        "fail_reason": "auth",
                        "fatal": True,
                    }
                if st in {404, 405, 501}:
                    continue  # 换模式
                if _is_model_error(msg):
                    break  # 该模型不行，换下一个模型（由外层处理）
                continue
            reply = extract_reply_text(payload, mode_id)
            if reply:
                return {
                    "model": model_id,
                    "ok": True,
                    "mode": mode_id,
                    "mode_label": mode_label,
                    "reply": reply[:80],
                    "status": st,
                    "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
                }
            last_msg = "无有效回复"
        return {
            "model": model_id,
            "ok": False,
            "message": last_msg or "失败",
            "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
        }

    working: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    tested = 0
    stop_reason = ""

    # 分批并发；额度/鉴权 fatal 后不再提交新批
    with ThreadPoolExecutor(max_workers=workers) as executor:
        batch_size = workers
        i = 0
        while i < len(pool):
            if stop_reason:
                break
            batch = pool[i : i + batch_size]
            i += batch_size
            futs = {executor.submit(test_one, m): m for m in batch}
            for fut in as_completed(futs):
                tested += 1
                try:
                    r = fut.result()
                except Exception as e:
                    failed.append({"model": futs[fut], "message": str(e)})
                    continue
                if r.get("ok"):
                    working.append(
                        {
                            "model": r["model"],
                            "mode": r.get("mode"),
                            "mode_label": r.get("mode_label"),
                            "reply": r.get("reply") or "",
                            "latency_ms": r.get("latency_ms"),
                        }
                    )
                else:
                    failed.append(
                        {
                            "model": r.get("model"),
                            "message": r.get("message") or "失败",
                            "fail_reason": r.get("fail_reason") or "",
                        }
                    )
                    if r.get("fatal"):
                        stop_reason = r.get("fail_reason") or "fatal"
                        break

    out["models_tested"] = tested
    out["working"] = working
    out["failed"] = failed[:50]
    out["ok"] = len(working) > 0
    if working:
        out["message"] = f"筛出 {len(working)} 个可用模型（共测 {tested}/{len(pool)}）"
    elif stop_reason == "no_quota":
        out["fail_reason"] = "no_quota"
        out["message"] = "无额度，无法继续筛选模型"
    elif stop_reason == "auth":
        out["fail_reason"] = "auth"
        out["message"] = "鉴权失败，无法筛选模型"
    else:
        out["message"] = f"未筛到可用模型（已测 {tested} 个）"
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "ProxyLiveServer/5.0"
    allow_private = False

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, x-api-key, api-key, anthropic-version, anthropic-beta",
        )
        self.send_header(
            "Access-Control-Expose-Headers",
            "X-Local-Upstream-Id, X-Local-Upstream, X-Local-Latency-Ms",
        )

    def _json(self, code: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def _raw(self, code: int, body: bytes, headers: Optional[dict[str, str]] = None) -> None:
        self.send_response(code)
        headers = headers or {"Content-Type": "application/json; charset=utf-8"}
        for k, v in headers.items():
            if k.lower() in {"content-length", "transfer-encoding"}:
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body or b"")))
        self._cors()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _req_headers(self) -> dict[str, str]:
        return {k: v for k, v in self.headers.items()}

    def _read_json(self, max_bytes: int = 16 * 1024 * 1024) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > max_bytes:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _gateway_auth_or_reject(self) -> bool:
        ok, msg = api_gateway.check_local_auth(self._req_headers())
        if ok:
            return True
        self._json(
            401,
            {
                "type": "error",
                "error": {
                    "type": "authentication_error",
                    "message": msg or "unauthorized",
                },
            },
        )
        return False

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query or "")

        # -------- 本地网关：Claude Code / OpenAI 兼容 --------
        if path in {"/v1/models", "/models"}:
            if not self._gateway_auth_or_reject():
                return
            self._json(200, api_gateway.aggregate_models())
            return

        if path in {"/api/check_job", "/api/job"}:
            jid = str((qs.get("id") or qs.get("job_id") or [""])[0] or "")
            after = int((qs.get("after") or ["0"])[0] or 0)
            if not jid:
                self._json(400, {"ok": False, "message": "缺少 id"})
                return
            info = _job_get(jid, after=after)
            if not info:
                self._json(404, {"ok": False, "message": "任务不存在或已过期"})
                return
            self._json(200, info)
            return

        if path in {"/api/ping", "/api/health"}:
            stats = api_db.get_stats()
            gcfg = api_db.gateway_get_config()
            ups = api_db.list_gateway_upstreams(only_enabled=True)
            self._json(
                200,
                {
                    "ok": True,
                    "service": "proxy-live-v5",
                    "version": "5.0",
                    "allow_private": self.allow_private,
                    "protocols": ["auto"],
                    "modes": [
                        "openai_chat",
                        "openai_responses",
                        "xai_chat",
                        "anthropic_messages",
                    ],
                    "pipeline": ["clean", "models", "auto-mode-chat", "gateway"],
                    "db_total": stats.get("total", 0),
                    "active_total": stats.get("active_total", 0),
                    "offline_total": stats.get("offline_total", 0),
                    "db_path": stats.get("db_path"),
                    "gateway": {
                        "local_key": gcfg.get("local_key"),
                        "strategy": gcfg.get("strategy"),
                        "timeout": gcfg.get("timeout"),
                        "enabled_ids": gcfg.get("enabled_ids") or [],
                        "upstream_count": len(ups),
                        "anthropic_base": "http://127.0.0.1:8765",
                        "openai_base": "http://127.0.0.1:8765/v1",
                    },
                },
            )
            return

        if path == "/api/gateway/config":
            cfg = api_db.gateway_get_config()
            ups = api_db.list_gateway_upstreams(only_enabled=False)
            slim = [
                {
                    "id": u.get("id"),
                    "base_url": u.get("base_url"),
                    "mode": u.get("mode"),
                    "model_used": u.get("model_used"),
                    "latency_ms": u.get("latency_ms"),
                    "modes_list": u.get("modes_list") or [],
                    "gateway_enabled": int(u.get("gateway_enabled") or 1),
                    "api_key_preview": u.get("api_key_preview"),
                }
                for u in ups
            ]
            cfg["upstreams"] = slim
            cfg["upstream_count_enabled"] = len(
                api_db.list_gateway_upstreams(only_enabled=True)
            )
            # CC Switch 状态
            cfg["ccswitch"] = api_ccswitch.status()
            self._json(200, cfg)
            return

        if path == "/api/ccswitch/status":
            self._json(200, api_ccswitch.status(str((qs.get("db_path") or [""])[0] or "")))
            return

        if path == "/api/grok/list":
            self._json(
                200,
                api_grok_login.list_known_accounts(
                    include_pool=str((qs.get("pool") or ["1"])[0]) not in {"0", "false"},
                    include_live=str((qs.get("live") or ["1"])[0]) not in {"0", "false"},
                    pool_dir=str((qs.get("dir") or [""])[0] or ""),
                ),
            )
            return

        if path == "/api/grok/scan_dir":
            self._json(
                200,
                api_grok_login.load_accounts_from_dir(
                    str((qs.get("dir") or [""])[0] or ""),
                    limit=int((qs.get("limit") or ["500"])[0] or 500),
                ),
            )
            return

        if path == "/api/ccswitch/app_types":
            self._json(200, api_ccswitch.list_app_types(str((qs.get("db_path") or [""])[0] or "")))
            return

        if path == "/api/ccswitch/list":
            self._json(
                200,
                api_ccswitch.list_claude_providers(
                    str((qs.get("db_path") or [""])[0] or ""),
                    app_type=str((qs.get("app_type") or ["claude"])[0] or "claude"),
                    only_api_live=str((qs.get("only_api_live") or ["0"])[0])
                    in {"1", "true", "yes"},
                    hide_key=str((qs.get("hide_key") or ["0"])[0]) in {"1", "true", "yes"},
                ),
            )
            return

        if path == "/api/claude_desktop/discover":
            self._json(200, api_claude_desktop.discover(str((qs.get("path") or [""])[0] or "")))
            return

        if path == "/api/claude_desktop/get":
            self._json(
                200,
                api_claude_desktop.get_config(
                    str((qs.get("path") or [""])[0] or ""),
                    hide_secrets=str((qs.get("hide") or ["0"])[0]) in {"1", "true", "yes"},
                ),
            )
            return

        if path == "/api/claude_desktop/backups":
            self._json(200, api_claude_desktop.list_backups(str((qs.get("path") or [""])[0] or "")))
            return

        if path == "/api/db/list":
            hide_key = str((qs.get("hide_key") or ["0"])[0]) in {"1", "true", "yes"}
            pool = str((qs.get("pool") or ["active"])[0] or "active")
            if "page" in qs or "page_size" in qs:
                page = int((qs.get("page") or ["1"])[0] or 1)
                page_size = int((qs.get("page_size") or ["20"])[0] or 20)
                self._json(
                    200,
                    api_db.list_live_proxies(
                        page=page, page_size=page_size, hide_key=hide_key, pool=pool
                    ),
                )
            else:
                limit = int((qs.get("limit") or ["200"])[0] or 200)
                self._json(
                    200,
                    api_db.list_live_proxies(
                        limit=limit, hide_key=hide_key, pool=pool
                    ),
                )
            return

        if path == "/api/db/ids":
            pool = str((qs.get("pool") or ["active"])[0] or "active")
            usable_only = str((qs.get("usable_only") or ["0"])[0]) in {"1", "true", "yes"}
            statuses_raw = str((qs.get("statuses") or [""])[0] or "")
            statuses = [s for s in statuses_raw.split(",") if s.strip()] if statuses_raw else None
            limit = int((qs.get("limit") or ["20000"])[0] or 20000)
            self._json(
                200,
                api_db.list_live_ids(
                    pool=pool,
                    usable_only=usable_only,
                    statuses=statuses,
                    limit=limit,
                ),
            )
            return

        if path == "/api/db/get":
            try:
                item_id = int((qs.get("id") or ["0"])[0])
            except Exception:
                self._json(400, {"ok": False, "message": "缺少 id"})
                return
            hide_key = str((qs.get("hide_key") or ["0"])[0]) in {"1", "true", "yes"}
            self._json(200, api_db.get_live_proxy(item_id, hide_key=hide_key))
            return

        if path == "/api/db/stats":
            self._json(200, api_db.get_stats())
            return

        if path in {"/", "/index.html", "/api_live.html"}:
            self._serve_file(HTML_FILE, "text/html; charset=utf-8")
            return

        if path in {"/clean", "/clean.html", "/清洗", "/data-clean"}:
            self._serve_file(WEB_DIR / "clean.html", "text/html; charset=utf-8")
            return

        if path in {"/db", "/db.html", "/manage", "/manage.html"}:
            self._serve_file(WEB_DIR / "db.html", "text/html; charset=utf-8")
            return

        if path in {"/gateway", "/gateway.html"}:
            self._serve_file(WEB_DIR / "gateway.html", "text/html; charset=utf-8")
            return

        if path in {
            "/claude-desktop",
            "/claude_desktop",
            "/claude-desktop.html",
            "/claude_desktop.html",
            "/cd-config",
        }:
            self._serve_file(WEB_DIR / "claude_desktop.html", "text/html; charset=utf-8")
            return

        if path in {
            "/claude-code",
            "/claude_code",
            "/claude-code.html",
            "/claude_code.html",
            "/cc-config",
        }:
            self._serve_file(WEB_DIR / "claude_code.html", "text/html; charset=utf-8")
            return

        if path in {
            "/grok-login",
            "/grok_login",
            "/grok-login.html",
            "/grok_relogin",
            "/xai-login",
        }:
            self._serve_file(WEB_DIR / "grok_login.html", "text/html; charset=utf-8")
            return

        if path in {
            "/l-download",
            "/l_download",
            "/linuxdo",
            "/linux-do",
            "/l站免登录下载",
            "/L站免登录下载",
            "/discourse-cdn",
            "/discourse_cdn",
            "/discourse-cdn.html",
            "/short-url",
            "/cdn-resolve",
            "/短链还原",
        }:
            self._serve_file(WEB_DIR / "discourse_cdn.html", "text/html; charset=utf-8")
            return

        if path in {
            "/nodeloc",
            "/nodeloc.html",
            "/nodeloc-parser",
            "/nodeloc免登录",
            "/nl",
        }:
            self._serve_file(WEB_DIR / "nodeloc.html", "text/html; charset=utf-8")
            return

        if path in {
            "/wg2sub",
            "/wg-2-sub",
            "/wg2sub.html",
            "/wireguard",
            "/wireguard-sub",
            "/wg",
        }:
            self._serve_file(WEB_DIR / "wg2sub.html", "text/html; charset=utf-8")
            return

        if path == "/api/wg/upload_zip":
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                self._json(400, {"ok": False, "message": "空请求"})
                return
            raw = self.rfile.read(min(length, 32 * 1024 * 1024))
            self._json(200, _wg_read_zip(raw))
            return

        if path == "/api/proxy":
            # NodeLoc 同源代理（原 8080 server.py）
            target = str((qs.get("url") or [""])[0] or "").strip()
            if not target:
                self._json(400, {"error": "Missing ?url="})
                return
            try:
                st, body, ct = _nodeloc_proxy_fetch(target)
            except ValueError as e:
                self._json(400, {"error": str(e)})
                return
            except Exception as e:
                self._json(502, {"error": f"连接失败: {e}"})
                return
            if st >= 400:
                detail = ""
                try:
                    detail = body.decode("utf-8", errors="replace")[:200]
                except Exception:
                    pass
                self._json(st, {"error": f"HTTP {st}", "detail": detail})
                return
            self._raw(st, body, {"Content-Type": ct})
            return

        if path in {"/pool", "/pool.html", "/accounts", "/accounts.html"}:
            self._serve_file(WEB_DIR / "pool.html", "text/html; charset=utf-8")
            return

        if path in {"/store", "/store.html", "/inventory", "/inventory.html", "/入库"}:
            self._serve_file(WEB_DIR / "store.html", "text/html; charset=utf-8")
            return

        if path in {"/upstream-cache", "/upstream_cache", "/cache", "/缓存", "/上游缓存"}:
            self._serve_file(WEB_DIR / "upstream_cache.html", "text/html; charset=utf-8")
            return

        if path in {"/upstream-route", "/upstream_route", "/route", "/路由", "/上游路由"}:
            self._serve_file(WEB_DIR / "upstream_route.html", "text/html; charset=utf-8")
            return

        if path == "/api/upstream/stats":
            table = str((qs.get("table") or ["cache"])[0] or "cache")
            try:
                api_upstream.init_upstream_db()
                self._json(200, api_upstream.stats(table))
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/list":
            table = str((qs.get("table") or ["cache"])[0] or "cache")
            try:
                api_upstream.init_upstream_db()
                self._json(
                    200,
                    api_upstream.list_items(
                        table,
                        page=int((qs.get("page") or ["1"])[0] or 1),
                        page_size=int((qs.get("page_size") or ["20"])[0] or 20),
                        q=str((qs.get("q") or [""])[0] or ""),
                        group=str((qs.get("group") or [""])[0] or ""),
                        protocol=str((qs.get("protocol") or [""])[0] or ""),
                        sort=str((qs.get("sort") or ["updated_at"])[0] or "updated_at"),
                        order=str((qs.get("order") or ["desc"])[0] or "desc"),
                        hide_key=str((qs.get("hide_key") or ["0"])[0]) in {"1", "true", "yes"},
                    ),
                )
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/groups":
            table = str((qs.get("table") or ["cache"])[0] or "cache")
            try:
                self._json(200, api_upstream.groups(table))
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/pool/list":
            page = int((qs.get("page") or ["1"])[0] or 1)
            page_size = int((qs.get("page_size") or ["50"])[0] or 50)
            status = str((qs.get("status") or [""])[0] or "")
            batch_id = str((qs.get("batch_id") or [""])[0] or "")
            platform = str((qs.get("platform") or [""])[0] or "")
            q = str((qs.get("q") or [""])[0] or "")
            statuses_raw = str((qs.get("statuses") or [""])[0] or "")
            statuses = [s for s in statuses_raw.split(",") if s.strip()] if statuses_raw else None
            self._json(
                200,
                api_pool.list_accounts(
                    page=page,
                    page_size=page_size,
                    status=status,
                    batch_id=batch_id,
                    platform=platform,
                    q=q,
                    hide_secret=True,
                    statuses=statuses,
                ),
            )
            return

        if path == "/api/pool/ids":
            status = str((qs.get("status") or [""])[0] or "")
            batch_id = str((qs.get("batch_id") or [""])[0] or "")
            platform = str((qs.get("platform") or [""])[0] or "")
            q = str((qs.get("q") or [""])[0] or "")
            statuses_raw = str((qs.get("statuses") or [""])[0] or "")
            statuses = [s for s in statuses_raw.split(",") if s.strip()] if statuses_raw else None
            limit = int((qs.get("limit") or ["20000"])[0] or 20000)
            self._json(
                200,
                api_pool.list_account_ids(
                    status=status,
                    batch_id=batch_id,
                    platform=platform,
                    q=q,
                    statuses=statuses,
                    limit=limit,
                ),
            )
            return

        if path == "/api/pool/stats":
            self._json(200, api_pool.pool_stats())
            return

        if path == "/api/monitor/status":
            self._json(200, monitor_status())
            return

        rel = path.lstrip("/")
        if rel and ".." not in rel:
            fp = WEB_DIR / rel
            if fp.is_file() and fp.resolve().is_relative_to(WEB_DIR):
                mime = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                self._serve_file(fp, mime)
                return
        self._json(404, {"ok": False, "message": "not found"})

    def _serve_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self._json(404, {"ok": False, "message": f"缺少页面: {path.name}"})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        # 强制不缓存，避免前端看起来“没变化”
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path

        # -------- 本地网关转发（Claude Code / OpenAI）--------
        if path in {
            "/v1/messages",
            "/messages",
            "/v1/chat/completions",
            "/chat/completions",
        }:
            if not self._gateway_auth_or_reject():
                return
            try:
                body = self._read_json(max_bytes=16 * 1024 * 1024)
            except Exception as e:
                self._json(400, {"error": {"type": "invalid_request_error", "message": f"JSON 无效: {e}"}})
                return
            if path in {"/v1/messages", "/messages"}:
                style = "anthropic"
                suffix = "/messages"
            else:
                style = "openai"
                suffix = "/chat/completions"
            result = api_gateway.forward_request(
                client_style=style,
                path_suffix=suffix,
                method="POST",
                body=body if isinstance(body, dict) else {},
                client_headers=self._req_headers(),
            )
            self._raw(
                int(result.get("status") or 502),
                result.get("body_bytes") or b"{}",
                result.get("headers") or {"Content-Type": "application/json"},
            )
            return

        try:
            body = self._read_json()
        except Exception as e:
            self._json(400, {"ok": False, "message": f"JSON 无效: {e}"})
            return

        if path == "/api/gateway/config":
            cfg = api_db.gateway_set_config(body if isinstance(body, dict) else {})
            self._json(200, cfg)
            return

        if path == "/api/gateway/enable":
            ids = body.get("ids") or []
            if body.get("id") is not None:
                ids = list(ids) + [body.get("id")]
            enabled = bool(body.get("enabled", True))
            self._json(200, api_db.set_gateway_enabled(ids, enabled=enabled))
            return

        if path == "/api/ccswitch/status":
            self._json(200, api_ccswitch.status(str(body.get("db_path") or "")))
            return

        if path == "/api/ccswitch/sync":
            # 把选中的活跃库线路写入 CC Switch providers
            # body: { ids?: number[], all_enabled?: bool, set_current_id?: number, remove_missing?: bool }
            ids = body.get("ids")
            all_enabled = bool(body.get("all_enabled", False))
            set_current_id = body.get("set_current_id", None)
            remove_missing = bool(body.get("remove_missing", False))
            db_path = str(body.get("db_path") or "")

            if all_enabled or not ids:
                ups = api_db.list_gateway_upstreams(only_enabled=True)
            else:
                idset = {int(x) for x in ids if str(x).isdigit() or isinstance(x, int)}
                ups = [
                    u
                    for u in api_db.list_gateway_upstreams(only_enabled=False)
                    if int(u.get("id") or 0) in idset
                ]
            # 只要活跃库
            ups = [u for u in ups if (u.get("pool") or "active") == "active"]
            result = api_ccswitch.sync_active_to_ccswitch(
                ups,
                db_path=db_path,
                set_current_id=int(set_current_id) if set_current_id is not None else None,
                remove_missing=remove_missing,
            )
            self._json(200, result)
            return

        if path == "/api/ccswitch/list":
            self._json(
                200,
                api_ccswitch.list_claude_providers(
                    str(body.get("db_path") or ""),
                    app_type=str(body.get("app_type") or "claude"),
                    only_api_live=bool(body.get("only_api_live", False)),
                    hide_key=bool(body.get("hide_key", False)),
                ),
            )
            return

        if path == "/api/grok/refresh":
            acc = body.get("account") if isinstance(body.get("account"), dict) else body
            self._json(
                200,
                api_grok_login.re_login_one(
                    acc if isinstance(acc, dict) else {},
                    timeout=float(body.get("timeout") or 20),
                    pool_dir=str(body.get("dir") or body.get("pool_dir") or ""),
                ),
            )
            return

        if path == "/api/grok/refresh_many":
            accounts = body.get("accounts") if isinstance(body.get("accounts"), list) else []
            self._json(
                200,
                api_grok_login.re_login_many(
                    accounts,
                    timeout=float(body.get("timeout") or 20),
                    pool_dir=str(body.get("dir") or body.get("pool_dir") or ""),
                ),
            )
            return

        if path == "/api/grok/import_text":
            # 粘贴单个/多个 json
            text = str(body.get("text") or body.get("json") or "")
            items = []
            err = ""
            try:
                obj = json.loads(text) if text.strip() else None
                if isinstance(obj, list):
                    for a in obj:
                        it = api_grok_login.parse_account_obj(a, source_file="paste")
                        if it:
                            items.append(it)
                elif isinstance(obj, dict):
                    if isinstance(obj.get("accounts"), list):
                        for a in obj["accounts"]:
                            it = api_grok_login.parse_account_obj(a, source_file="paste")
                            if it:
                                items.append(it)
                    else:
                        it = api_grok_login.parse_account_obj(obj, source_file="paste")
                        if it:
                            items.append(it)
                else:
                    err = "JSON 无效"
            except Exception as e:
                err = str(e)
            self._json(
                200,
                {
                    "ok": not err and bool(items),
                    "items": items,
                    "count": len(items),
                    "message": err or f"解析到 {len(items)} 个账号",
                },
            )
            return

        if path == "/api/ccswitch/switch":
            pid = str(body.get("provider_id") or body.get("id") or "")
            live_id = body.get("live_id")
            if live_id is not None and str(live_id).strip() != "" and not pid:
                self._json(
                    200,
                    api_ccswitch.switch_current_by_live_id(
                        int(live_id), str(body.get("db_path") or "")
                    ),
                )
            else:
                self._json(
                    200,
                    api_ccswitch.switch_current_by_provider_id(
                        pid, str(body.get("db_path") or "")
                    ),
                )
            return

        if path == "/api/ccswitch/update":
            self._json(
                200,
                api_ccswitch.update_provider(
                    str(body.get("provider_id") or body.get("id") or ""),
                    name=str(body.get("name") or ""),
                    base_url=str(body.get("base_url") or body.get("url") or ""),
                    api_key=str(body.get("api_key") or body.get("key") or ""),
                    model=str(body.get("model") or body.get("model_used") or ""),
                    notes=str(body.get("notes") or body.get("note") or ""),
                    db_path=str(body.get("db_path") or ""),
                ),
            )
            return

        if path == "/api/ccswitch/remove":
            if not bool(body.get("confirm")):
                self._json(400, {"ok": False, "message": "需要 confirm=true"})
                return
            self._json(
                200,
                api_ccswitch.remove_api_live_providers(str(body.get("db_path") or "")),
            )
            return

        if path == "/api/ccswitch/delete":
            ids = body.get("ids") or body.get("provider_ids") or []
            if not isinstance(ids, list) or not ids:
                self._json(400, {"ok": False, "message": "缺少 ids 列表"})
                return
            self._json(
                200,
                api_ccswitch.delete_providers(ids, str(body.get("db_path") or "")),
            )
            return

        if path == "/api/claude_desktop/save":
            self._json(
                200,
                api_claude_desktop.save_config(
                    str(body.get("path") or ""),
                    body.get("config") if isinstance(body.get("config"), dict) else {},
                    make_backup=bool(body.get("backup", True)),
                ),
            )
            return

        if path == "/api/claude_desktop/restore":
            self._json(
                200,
                api_claude_desktop.restore_backup(
                    str(body.get("backup_path") or body.get("backup") or ""),
                    str(body.get("path") or body.get("target") or ""),
                ),
            )
            return

        if path == "/api/claude_desktop/sync_gateway":
            try:
                gcfg = api_db.gateway_get_config()
            except Exception:
                gcfg = {}
            self._json(
                200,
                api_claude_desktop.sync_local_gateway(
                    str(body.get("path") or ""),
                    base_url=str(body.get("base_url") or "http://127.0.0.1:8765"),
                    local_key=str(body.get("local_key") or gcfg.get("local_key") or "sk-local-proxy"),
                    model=str(body.get("model") or ""),
                    kind_hint=str(body.get("kind") or ""),
                ),
            )
            return

        if path == "/api/claude_desktop/sync_upstreams":
            items = body.get("items") if isinstance(body.get("items"), list) else []
            if not items:
                # auto pull from source
                src = str(body.get("source") or "active")
                if src in {"route", "upstream_route"}:
                    try:
                        items = (api_upstream.list_items("route", page=1, page_size=200).get("items") or [])
                    except Exception:
                        items = []
                elif src in {"cache", "upstream_cache"}:
                    try:
                        items = (api_upstream.list_items("cache", page=1, page_size=200).get("items") or [])
                    except Exception:
                        items = []
                else:
                    try:
                        items = (
                            api_db.list_live_proxies(page=1, page_size=200, pool="active").get("items")
                            or []
                        )
                    except Exception:
                        items = []
            self._json(
                200,
                api_claude_desktop.sync_upstreams_as_mcp(
                    str(body.get("path") or ""),
                    items,
                    clear_old=bool(body.get("clear_old", True)),
                ),
            )
            return

        if path == "/api/claude_desktop/remove":
            self._json(200, api_claude_desktop.remove_api_live(str(body.get("path") or "")))
            return

            self._json(
                200,
                api_ccswitch.remove_api_live_providers(str(body.get("db_path") or "")),
            )
            return

        if path == "/api/check":
            # protocol 兼容旧 style 字段
            protocol = str(body.get("protocol") or body.get("style") or body.get("mode") or "")
            result = check_proxy(
                base_url=str(body.get("base_url") or body.get("url") or ""),
                api_key=str(body.get("api_key") or body.get("key") or ""),
                model=str(body.get("model") or ""),
                timeout=float(body.get("timeout") or 15),
                protocol=protocol,
                allow_private=self.allow_private,
                prompt=str(body.get("prompt") or "只回复一个字：好"),
                name=str(body.get("name") or ""),
                skip_chat=bool(body.get("skip_chat", False)),
                skip_models=bool(body.get("skip_models", False)),
                probe_all_modes=bool(body.get("probe_all_modes", False)),
                max_models=int(body.get("max_models") or 5),
            )
            self._json(200, result)
            return

        if path == "/api/check_reach":
            # 仅测 URL 可达（TCP/HTTP），不验 Key、不对话
            base = str(body.get("base_url") or body.get("url") or "")
            timeout = float(body.get("timeout") or 5)
            r = probe_upstream_quick(base, api_key="", timeout=timeout, protocol="auto")
            self._json(
                200,
                {
                    "ok": bool(r.get("reach_ok")),
                    "reach_ok": bool(r.get("reach_ok")),
                    "status": "pass" if r.get("reach_ok") else "fail",
                    "message": r.get("reach_message") or r.get("message") or "",
                    "latency_ms": r.get("latency_ms") or 0,
                    "base_url": r.get("base_url") or base,
                },
            )
            return

        if path == "/api/check_key":
            # 测配置内 URL+Key（多路径 models + 轻量对话兜底），成功一个即 pass
            base = str(body.get("base_url") or body.get("url") or "")
            key = str(body.get("api_key") or body.get("key") or "")
            timeout = float(body.get("timeout") or 8)
            r = probe_upstream_quick(
                base,
                api_key=key,
                timeout=timeout,
                protocol=str(body.get("protocol") or body.get("mode") or "auto"),
            )
            # 归一化：pass/unknown/auth/unreachable
            st = r.get("status") or "fail"
            ok = st == "pass"
            self._json(
                200,
                {
                    "ok": ok,
                    "status": st if st in {"pass", "unknown", "auth", "key_fail", "unreachable", "reach_only"} else ("pass" if ok else "fail"),
                    "reach_ok": bool(r.get("reach_ok")),
                    "key_ok": r.get("key_ok"),
                    "message": r.get("message") or "",
                    "latency_ms": r.get("latency_ms") or 0,
                    "models_status": r.get("models_status"),
                    "chat_status": r.get("chat_status"),
                    "base_url": r.get("base_url") or base,
                },
            )
            return

        if path in {"/api/chat", "/api/db/chat"}:
            # 定义测试：固定协议+模型，支持多轮 messages
            base_url = str(body.get("base_url") or body.get("url") or "")
            api_key = str(body.get("api_key") or body.get("key") or "")
            # 支持按入库 id 取密钥
            if body.get("id") is not None and (not base_url or not api_key):
                try:
                    got = api_db.get_live_proxy(int(body.get("id")), hide_key=False)
                    if got.get("ok") and got.get("item"):
                        it = got["item"]
                        base_url = base_url or str(it.get("base_url") or "")
                        api_key = api_key or str(it.get("api_key") or "")
                        if not body.get("mode") and not body.get("protocol"):
                            body["mode"] = it.get("mode") or ""
                        if not body.get("model"):
                            body["model"] = it.get("model_used") or ""
                except Exception:
                    pass
            # 账户池 id
            if body.get("pool_id") is not None and (not base_url or not api_key):
                try:
                    rows = api_pool.get_accounts_by_ids([int(body.get("pool_id"))], hide_secret=False)
                    if rows:
                        it = rows[0]
                        base_url = base_url or str(it.get("base_url") or "")
                        api_key = api_key or str(it.get("access_token") or it.get("api_key") or "")
                        if not body.get("model"):
                            body["model"] = it.get("model_used") or ""
                except Exception:
                    pass
            result = chat_once(
                base_url=base_url,
                api_key=api_key,
                mode=str(body.get("mode") or body.get("protocol") or "openai_chat"),
                model=str(body.get("model") or ""),
                messages=body.get("messages") if isinstance(body.get("messages"), list) else None,
                prompt=str(body.get("prompt") or body.get("message") or body.get("content") or ""),
                timeout=float(body.get("timeout") or 30),
                max_tokens=int(body.get("max_tokens") or 512),
                allow_private=self.allow_private,
            )
            self._json(200, result)
            return

        if path in {"/api/check_job", "/api/job/start"}:
            # 异步任务：立即返回 job_id，前端轮询 /api/check_job?id=
            protocol = str(body.get("protocol") or body.get("style") or "")
            params = {
                "base_url": str(body.get("base_url") or body.get("url") or ""),
                "api_key": str(body.get("api_key") or body.get("key") or ""),
                "model": str(body.get("model") or ""),
                "timeout": float(body.get("timeout") or 15),
                "protocol": protocol,
                "allow_private": self.allow_private,
                "prompt": str(body.get("prompt") or "只回复一个字：好"),
                "name": str(body.get("name") or ""),
                "skip_chat": bool(body.get("skip_chat", False)),
                "skip_models": bool(body.get("skip_models", False)),
                "probe_all_modes": bool(body.get("probe_all_modes", False)),
                "max_models": int(body.get("max_models") or 5),
            }
            jid = _job_create(params)
            th = threading.Thread(target=_job_run, args=(jid, params), daemon=True)
            th.start()
            self._json(200, {"ok": True, "job_id": jid, "id": jid})
            return

        if path in {"/api/check_job/cancel", "/api/job/cancel", "/api/cancel_job"}:
            jid = str(body.get("id") or body.get("job_id") or "")
            if not jid:
                # 无 id 时终止全部进行中任务
                self._json(200, _job_cancel_all())
                return
            self._json(200, _job_cancel(jid))
            return

        if path in {"/api/check_stream", "/api/check/stream"}:
            # NDJSON 流式进度：每行一个 log 事件，最后一行 type=result
            protocol = str(body.get("protocol") or body.get("style") or "")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self._cors()
            self.end_headers()

            def write_event(obj: dict[str, Any]) -> None:
                try:
                    line = json.dumps(obj, ensure_ascii=False) + "\n"
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
                except Exception:
                    pass

            def on_log(ev: dict[str, Any]) -> None:
                write_event({"type": "log", **ev})

            try:
                result = check_proxy(
                    base_url=str(body.get("base_url") or body.get("url") or ""),
                    api_key=str(body.get("api_key") or body.get("key") or ""),
                    model=str(body.get("model") or ""),
                    timeout=float(body.get("timeout") or 15),
                    protocol=protocol,
                    allow_private=self.allow_private,
                    prompt=str(body.get("prompt") or "只回复一个字：好"),
                    name=str(body.get("name") or ""),
                    skip_chat=bool(body.get("skip_chat", False)),
                    skip_models=bool(body.get("skip_models", False)),
                    probe_all_modes=bool(body.get("probe_all_modes", False)),
                    max_models=int(body.get("max_models") or 5),
                    on_log=on_log,
                )
                write_event({"type": "result", "result": result})
            except Exception as e:
                write_event(
                    {
                        "type": "result",
                        "result": {
                            "ok": False,
                            "message": f"测活异常: {e}",
                            "logs": [],
                        },
                    }
                )
            return

        if path == "/api/check_batch":
            items = body.get("items") or []
            if not isinstance(items, list) or not items:
                self._json(400, {"ok": False, "message": "items 不能为空"})
                return
            if len(items) > 300:
                self._json(400, {"ok": False, "message": "单次最多 300 个"})
                return

            timeout = float(body.get("timeout") or 15)
            prompt = str(body.get("prompt") or "只回复一个字：好")
            workers = max(1, min(int(body.get("workers") or 6), 20))
            skip_chat = bool(body.get("skip_chat", False))
            skip_models = bool(body.get("skip_models", False))
            default_model = str(body.get("model") or "")
            max_models = int(body.get("max_models") or 5)

            def one(it: Any) -> dict[str, Any]:
                if not isinstance(it, dict):
                    return {
                        "ok": False,
                        "message": "条目格式错误",
                        "name": str(it),
                    }
                return check_proxy(
                    base_url=str(it.get("base_url") or it.get("url") or ""),
                    api_key=str(it.get("api_key") or it.get("key") or ""),
                    model=str(it.get("model") or default_model),
                    timeout=timeout,
                    protocol=str(it.get("protocol") or it.get("style") or body.get("protocol") or ""),
                    allow_private=self.allow_private,
                    prompt=prompt,
                    name=str(it.get("name") or ""),
                    skip_chat=skip_chat,
                    skip_models=skip_models,
                    probe_all_modes=bool(it.get("probe_all_modes") or body.get("probe_all_modes") or False),
                    max_models=int(it.get("max_models") or max_models),
                )

            results: list[Optional[dict[str, Any]]] = [None] * len(items)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(one, it): i for i, it in enumerate(items)}
                for fut in as_completed(futs):
                    results[futs[fut]] = fut.result()
            self._json(200, {"ok": True, "results": results})
            return

        if path == "/api/filter_models":
            result = filter_working_models(
                base_url=str(body.get("base_url") or body.get("url") or ""),
                api_key=str(body.get("api_key") or body.get("key") or ""),
                timeout=float(body.get("timeout") or 25),
                prompt=str(body.get("prompt") or "只回复一个字：好"),
                max_models=int(body.get("max_models") or 40),
                workers=int(body.get("workers") or 4),
                allow_private=self.allow_private,
                preferred_mode=str(body.get("protocol") or body.get("style") or ""),
            )
            self._json(200, result)
            return

        if path == "/api/db/add":
            # pool: active(默认) / offline；也可 body.pool
            pool = str(body.get("pool") or "active")
            payload = dict(body) if isinstance(body, dict) else {}
            payload["pool"] = pool
            # 从测活结果自动带上 modes_list / models_list / latency
            if payload.get("chat_latency_ms") and not payload.get("latency_ms"):
                payload["latency_ms"] = payload.get("chat_latency_ms")
            if payload.get("modes_detail") and not payload.get("modes_list"):
                payload["modes_list"] = [
                    m.get("mode")
                    for m in (payload.get("modes_detail") or [])
                    if isinstance(m, dict) and m.get("ok")
                ]
            if payload.get("models") and not payload.get("models_list"):
                payload["models_list"] = payload.get("models")
            self._json(200, api_db.upsert_proxy(payload, pool=pool))
            return

        if path == "/api/db/delete":
            # 支持单条 {id} 或批量 {ids:[...]}
            if isinstance(body.get("ids"), list):
                self._json(200, api_db.delete_live_proxies(list(body.get("ids") or [])))
                return
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少有效 id / ids"})
                return
            self._json(200, api_db.delete_live_proxy(item_id))
            return

        if path == "/api/db/clear":
            if not bool(body.get("confirm")):
                self._json(400, {"ok": False, "message": "需要 confirm=true"})
                return
            pool = body.get("pool")
            self._json(200, api_db.clear_live_proxies(pool=pool))
            return

        if path == "/api/db/migrate":
            # {id} 或 {ids:[...]} + pool=active|offline
            pool = str(body.get("pool") or "")
            if body.get("ids"):
                self._json(200, api_db.migrate_many(list(body.get("ids") or []), pool))
                return
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少 id / ids"})
                return
            self._json(200, api_db.set_pool(item_id, pool))
            return

        if path == "/api/db/set_model":
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少有效 id"})
                return
            model = str(body.get("model") or body.get("model_used") or "")
            self._json(200, api_db.update_default_model(item_id, model))
            return

        if path == "/api/db/set_mode":
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少有效 id"})
                return
            mode = str(body.get("mode") or body.get("protocol") or "")
            self._json(200, api_db.update_default_mode(item_id, mode))
            return

        if path == "/api/db/fetch_models":
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少有效 id"})
                return
            got = api_db.get_live_proxy(item_id, hide_key=False)
            if not got.get("ok"):
                self._json(200, got)
                return
            it = got["item"]
            timeout = float(body.get("timeout") or 25)
            models, minfo = probe_models_list(
                normalize_base_url(it.get("base_url") or ""),
                str(it.get("api_key") or ""),
                timeout,
            )
            if not models:
                self._json(
                    200,
                    {
                        "ok": False,
                        "message": minfo.get("models_message") or "未获取到模型列表",
                        "models_status": minfo.get("models_status"),
                    },
                )
                return
            default_model = str(body.get("model") or body.get("default_model") or "")
            saved = api_db.update_models_list(item_id, models, default_model=default_model)
            saved["models_message"] = minfo.get("models_message") or ""
            saved["models_status"] = minfo.get("models_status")
            self._json(200, saved)
            return

        if path == "/api/db/probe_modes":
            # 对库中一条重新探测支持的协议，并写回 modes_list
            try:
                item_id = int(body.get("id"))
            except Exception:
                self._json(400, {"ok": False, "message": "缺少有效 id"})
                return
            got = api_db.get_live_proxy(item_id, hide_key=False)
            if not got.get("ok"):
                self._json(200, got)
                return
            it = got["item"]
            timeout = float(body.get("timeout") or 30)
            prompt = str(body.get("prompt") or "只回复一个字：好")
            model = str(body.get("model") or it.get("model_used") or "")
            result = check_proxy(
                base_url=str(it.get("base_url") or ""),
                api_key=str(it.get("api_key") or ""),
                model=model,
                timeout=timeout,
                allow_private=self.allow_private,
                prompt=prompt,
                skip_chat=False,
                skip_models=bool(body.get("skip_models", False)),
                probe_all_modes=True,
                max_models=int(body.get("max_models") or 3),
            )
            modes = result.get("modes_list") or []
            default_mode = result.get("mode") or it.get("mode") or ""
            if modes:
                api_db.update_modes_list(item_id, modes, default_mode=default_mode)
            if result.get("models"):
                api_db.update_models_list(
                    item_id,
                    result.get("models") or [],
                    default_model=result.get("model_used") or model,
                )
            # 回写延迟/状态
            pool = it.get("pool") or ("active" if result.get("chat_ok") else "offline")
            api_db.upsert_proxy(
                {
                    "base_url": it.get("base_url"),
                    "api_key": it.get("api_key"),
                    "pool": pool,
                    "mode": result.get("mode") or it.get("mode") or "",
                    "mode_label": result.get("mode_label") or "",
                    "model_used": result.get("model_used") or model,
                    "modes_list": modes,
                    "models_list": result.get("models") or None,
                    "latency_ms": result.get("chat_latency_ms") or result.get("latency_ms") or 0,
                    "reply": result.get("reply") or "",
                    "last_status": "pass" if result.get("chat_ok") else (result.get("fail_reason") or "fail"),
                    "last_message": result.get("message") or "",
                },
                pool=pool,
            )
            fresh = api_db.get_live_proxy(item_id)
            self._json(
                200,
                {
                    "ok": True,
                    "check": result,
                    "item": fresh.get("item"),
                    "modes_list": modes,
                    "message": f"探测完成，支持协议 {len(modes)} 种",
                },
            )
            return

        # -------- 高性能账户池（CPA / sub2api）--------
        if path == "/api/pool/import":
            # body: {json: object|array|string, source_file, default_base_url, dedupe}
            # 或 {files:[{name, content|json}, ...]} 多文件/目录批量
            default_base = str(body.get("default_base_url") or body.get("base_url") or "")
            source_hint = str(body.get("source") or "")
            batch_id = str(body.get("batch_id") or "")
            dedupe = bool(body.get("dedupe", True))

            rows: list = []
            files = body.get("files") if isinstance(body, dict) else None
            if isinstance(files, list) and files:
                parse_errors = 0
                for f in files[:5000]:
                    if not isinstance(f, dict):
                        parse_errors += 1
                        continue
                    name = str(f.get("name") or f.get("source_file") or "")
                    raw = f.get("json")
                    if raw is None and f.get("content") is not None:
                        try:
                            raw = json.loads(str(f.get("content")))
                        except Exception:
                            parse_errors += 1
                            continue
                    if isinstance(raw, str):
                        try:
                            raw = json.loads(raw)
                        except Exception:
                            parse_errors += 1
                            continue
                    if raw is None:
                        parse_errors += 1
                        continue
                    part = api_pool.parse_import_payload(
                        raw,
                        source_hint=source_hint or "cpa",
                        source_file=name,
                        default_base_url=default_base,
                    )
                    rows.extend(part)
                if not rows:
                    self._json(
                        400,
                        {
                            "ok": False,
                            "message": f"多文件导入未识别到账户（解析失败 {parse_errors} 个文件）",
                            "parsed": 0,
                        },
                    )
                    return
                res = api_pool.import_accounts(rows, batch_id=batch_id, dedupe=dedupe)
                res["parsed"] = len(rows)
                res["files"] = len(files)
                res["parse_errors"] = parse_errors
                self._json(200, res)
                return

            raw = body.get("json") if isinstance(body, dict) else None
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except Exception as e:
                    self._json(400, {"ok": False, "message": f"JSON 解析失败: {e}"})
                    return
            if raw is None:
                raw = body
            source_file = str(body.get("source_file") or "")
            rows = api_pool.parse_import_payload(
                raw,
                source_hint=source_hint,
                source_file=source_file,
                default_base_url=default_base,
            )
            if not rows:
                self._json(
                    400,
                    {
                        "ok": False,
                        "message": "未识别到账户。支持 CPA 单号文件 / sub2api({accounts:[]}) / 通用[{base_url,api_key}]",
                        "parsed": 0,
                    },
                )
                return
            res = api_pool.import_accounts(
                rows,
                batch_id=batch_id,
                dedupe=dedupe,
            )
            res["parsed"] = len(rows)
            self._json(200, res)
            return

        if path == "/api/pool/import_dir":
            # 服务端读本地目录（仅限项目内相对路径，防任意读盘）
            rel = str(body.get("path") or body.get("dir") or "").strip()
            if not rel:
                self._json(400, {"ok": False, "message": "缺少 path"})
                return
            # 禁止绝对路径越界
            base_root = PROJECT_ROOT.resolve()
            target = (PROJECT_ROOT / rel).resolve()
            try:
                target.relative_to(base_root)
            except Exception:
                self._json(400, {"ok": False, "message": "只允许导入项目目录内路径"})
                return
            if not target.exists():
                self._json(404, {"ok": False, "message": f"路径不存在: {rel}"})
                return
            files = []
            if target.is_file() and target.suffix.lower() == ".json":
                files = [target]
            else:
                files = sorted(target.rglob("*.json"))
            if not files:
                self._json(400, {"ok": False, "message": "目录下没有 .json 文件"})
                return
            if len(files) > 5000:
                files = files[:5000]
            default_base = str(body.get("default_base_url") or body.get("base_url") or "")
            source_hint = str(body.get("source") or "cpa-dir")
            rows = []
            parse_errors = 0
            for fp in files:
                try:
                    raw = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    parse_errors += 1
                    continue
                try:
                    rel_name = str(fp.relative_to(PROJECT_ROOT)).replace("\\", "/")
                except Exception:
                    rel_name = fp.name
                part = api_pool.parse_import_payload(
                    raw,
                    source_hint=source_hint,
                    source_file=rel_name,
                    default_base_url=default_base,
                )
                rows.extend(part)
            if not rows:
                self._json(
                    400,
                    {
                        "ok": False,
                        "message": f"未解析到账户（文件 {len(files)}，失败 {parse_errors}）",
                        "parsed": 0,
                    },
                )
                return
            res = api_pool.import_accounts(
                rows,
                batch_id=str(body.get("batch_id") or ""),
                dedupe=bool(body.get("dedupe", True)),
            )
            res["parsed"] = len(rows)
            res["files"] = len(files)
            res["parse_errors"] = parse_errors
            res["path"] = rel
            self._json(200, res)
            return

        if path == "/api/pool/delete":
            ids = body.get("ids") if isinstance(body, dict) else None
            self._json(
                200,
                api_pool.delete_accounts(
                    ids=list(ids) if isinstance(ids, list) else None,
                    status=str(body.get("status") or ""),
                    batch_id=str(body.get("batch_id") or ""),
                    dead_only=bool(body.get("dead_only", False)),
                ),
            )
            return

        if path == "/api/pool/clear":
            if not bool(body.get("confirm")):
                self._json(400, {"ok": False, "message": "需要 confirm=true"})
                return
            self._json(200, api_pool.clear_pool())
            return

        if path == "/api/pool/promote":
            limit = int(body.get("limit") or 500)
            ids = body.get("ids") if isinstance(body.get("ids"), list) else None
            enable_gateway = bool(body.get("enable_gateway", True))
            self._json(
                200,
                api_pool.promote_alive_to_active(
                    limit=limit, ids=ids, enable_gateway=enable_gateway
                ),
            )
            return

        if path == "/api/pool/check":
            # 高性能批量测活
            workers = max(1, min(int(body.get("workers") or 32), 100))
            timeout = max(3.0, min(float(body.get("timeout") or 10), 30.0))
            limit = max(1, min(int(body.get("limit") or 200), 2000))
            status = str(body.get("status") or "pending")
            batch_id = str(body.get("batch_id") or "")
            platform = str(body.get("platform") or "")
            model = str(body.get("model") or "gpt-4o-mini")
            prompt = str(body.get("prompt") or "ping")
            ids = body.get("ids") if isinstance(body.get("ids"), list) else None
            rows = api_pool.fetch_for_check(
                status=status,
                limit=limit,
                batch_id=batch_id,
                platform=platform,
                ids=ids,
            )
            if not rows:
                self._json(200, {"ok": True, "message": "没有待测账户", "total": 0, "results": []})
                return

            def one(acc: dict[str, Any]) -> dict[str, Any]:
                return _fast_pool_check(
                    acc,
                    timeout=timeout,
                    model=model,
                    prompt=prompt,
                    allow_private=self.allow_private,
                )

            out: list[Optional[dict[str, Any]]] = [None] * len(rows)
            with ThreadPoolExecutor(max_workers=min(workers, len(rows))) as pool:
                futs = {pool.submit(one, acc): i for i, acc in enumerate(rows)}
                for fut in as_completed(futs):
                    i = futs[fut]
                    try:
                        out[i] = fut.result()
                    except Exception as e:
                        acc = rows[i]
                        out[i] = {
                            "id": acc.get("id"),
                            "status": "dead",
                            "last_message": f"测活异常: {e}",
                            "latency_ms": 0,
                            "model_used": "",
                            "mode": "",
                            "ok": False,
                        }
            results = [x for x in out if x]
            api_pool.bulk_update_results(results)
            alive = sum(1 for r in results if r.get("status") == "alive")
            dead = sum(1 for r in results if r.get("status") in {"dead", "auth"})
            quota = sum(1 for r in results if r.get("status") == "no_quota")
            client_n = sum(1 for r in results if r.get("status") == "client")
            promo = None
            sync = None
            if bool(body.get("auto_promote")) and alive:
                alive_ids = [
                    int(r["id"])
                    for r in results
                    if r.get("status") == "alive" and r.get("id") is not None
                ]
                promo = api_pool.promote_alive_to_active(
                    ids=alive_ids, enable_gateway=True
                )
                if bool(body.get("auto_sync_ccswitch")) and promo.get("live_ids"):
                    ups = api_db.list_gateway_upstreams(only_enabled=True)
                    items = [
                        u
                        for u in ups
                        if int(u.get("id") or 0) in set(promo.get("live_ids") or [])
                    ] or ups
                    if items:
                        sync = api_ccswitch.sync_active_to_ccswitch(
                            items,
                            set_current_id=int(items[0]["id"]),
                            put_in_failover_queue=True,
                            enable_auto_failover=True,
                        )
            msg = (
                f"测完 {len(results)} 条：alive {alive} / quota {quota} / dead {dead} / client {client_n}"
            )
            if promo and promo.get("message"):
                msg += "；" + promo["message"]
            if sync and sync.get("message"):
                msg += "；" + sync["message"]
            self._json(
                200,
                {
                    "ok": True,
                    "message": msg,
                    "total": len(results),
                    "alive": alive,
                    "dead": dead,
                    "no_quota": quota,
                    "client": client_n,
                    "results": results,
                    "promote": promo,
                    "sync": sync,
                },
            )
            return


        if path == "/api/pool/enable_proxy":
            ids = body.get("ids") if isinstance(body.get("ids"), list) else None
            limit = int(body.get("limit") or 500)
            sync_cc = bool(body.get("sync_ccswitch", True))
            enable_failover = bool(body.get("enable_failover", True))
            set_current = body.get("set_current", True)
            promo = api_pool.promote_alive_to_active(
                limit=limit, ids=ids, enable_gateway=True
            )
            if not promo.get("ok") and not promo.get("promoted"):
                self._json(200, promo)
                return
            live_ids = promo.get("live_ids") or []
            if not live_ids:
                ups = api_db.list_gateway_upstreams(only_enabled=True)
                live_ids = [int(u["id"]) for u in ups if u.get("id") is not None]
            if live_ids:
                api_db.set_gateway_enabled(live_ids, enabled=True)
                api_db.gateway_set_config({"enabled_ids": live_ids, "strategy": "latency"})
            sync_res = None
            if sync_cc and live_ids:
                ups = api_db.list_gateway_upstreams(only_enabled=True)
                items = [u for u in ups if int(u.get("id") or 0) in set(live_ids)] or ups
                sync_res = api_ccswitch.sync_active_to_ccswitch(
                    items,
                    set_current_id=(int(items[0]["id"]) if set_current and items else None),
                    remove_missing=bool(body.get("remove_missing", False)),
                    put_in_failover_queue=enable_failover,
                    enable_auto_failover=enable_failover,
                )
            self._json(
                200,
                {
                    "ok": True,
                    "message": (promo.get("message") or "已启用")
                    + (("；" + sync_res.get("message")) if sync_res else ""),
                    "promote": promo,
                    "sync": sync_res,
                    "enabled_ids": live_ids,
                },
            )
            return

        if path == "/api/pool/sync_ccswitch":
            ups = api_db.list_gateway_upstreams(only_enabled=True)
            if not ups:
                self._json(200, {"ok": False, "message": "没有启用中的活跃库线路"})
                return
            ids = body.get("ids") if isinstance(body.get("ids"), list) else None
            if ids:
                idset = set(int(x) for x in ids)
                ups = [u for u in ups if int(u.get("id") or 0) in idset]
            if not ups:
                self._json(200, {"ok": False, "message": "过滤后无线路"})
                return
            set_current_id = body.get("set_current_id")
            if set_current_id is None and body.get("set_current", True):
                set_current_id = int(ups[0]["id"])
            res = api_ccswitch.sync_active_to_ccswitch(
                ups,
                set_current_id=set_current_id,
                remove_missing=bool(body.get("remove_missing", False)),
                put_in_failover_queue=bool(body.get("enable_failover", True)),
                enable_auto_failover=bool(body.get("enable_failover", True)),
            )
            self._json(200, res)
            return

        if path == "/api/monitor/start":
            self._json(
                200,
                monitor_start(
                    interval_sec=int(body.get("interval_sec") or 120),
                    workers=int(body.get("workers") or 12),
                    timeout=float(body.get("timeout") or 10),
                ),
            )
            return

        if path == "/api/monitor/stop":
            self._json(200, monitor_stop())
            return

        if path == "/api/monitor/status":
            self._json(200, monitor_status())
            return

        if path == "/api/upstream/add":
            table = str(body.get("table") or "cache")
            items = body.get("items") if isinstance(body.get("items"), list) else []
            try:
                self._json(
                    200,
                    api_upstream.add_many(
                        table,
                        items,
                        source=str(body.get("source") or ""),
                        group_name=str(body.get("group_name") or body.get("group") or ""),
                        note=str(body.get("note") or ""),
                    ),
                )
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/delete":
            table = str(body.get("table") or "cache")
            ids = body.get("ids") if isinstance(body.get("ids"), list) else []
            try:
                self._json(200, api_upstream.delete_many(table, ids))
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/set_note":
            table = str(body.get("table") or "cache")
            ids = body.get("ids") if isinstance(body.get("ids"), list) else []
            try:
                self._json(200, api_upstream.set_note(table, ids, str(body.get("note") or "")))
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/set_group":
            table = str(body.get("table") or "cache")
            ids = body.get("ids") if isinstance(body.get("ids"), list) else []
            try:
                self._json(
                    200,
                    api_upstream.set_group(
                        table,
                        ids,
                        str(body.get("group_name") or body.get("group") or ""),
                    ),
                )
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/migrate":
            try:
                self._json(
                    200,
                    api_upstream.migrate(
                        str(body.get("from") or body.get("from_table") or "cache"),
                        str(body.get("to") or body.get("to_table") or "route"),
                        body.get("ids") if isinstance(body.get("ids"), list) else [],
                        delete_source=bool(body.get("delete_source", True)),
                    ),
                )
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        if path == "/api/upstream/quick_test":
            table = str(body.get("table") or "cache")
            ids = body.get("ids") if isinstance(body.get("ids"), list) else []
            timeout = float(body.get("timeout") or 8)
            workers = max(1, min(int(body.get("workers") or 8), 30))
            try:
                api_upstream.init_upstream_db()
                got = api_upstream.get_by_ids(table, ids, hide_key=False)
                rows = got.get("items") or []
                if not rows:
                    self._json(200, {"ok": False, "message": "未找到勾选数据", "items": []})
                    return

                results: list[dict] = []
                from concurrent.futures import ThreadPoolExecutor, as_completed

                def _one(it: dict) -> dict:
                    r = probe_upstream_quick(
                        str(it.get("base_url") or ""),
                        str(it.get("api_key") or ""),
                        timeout=timeout,
                        protocol=str(it.get("protocol") or "auto"),
                    )
                    rid = int(it.get("id") or 0)
                    try:
                        api_upstream.update_probe_result(
                            table,
                            rid,
                            last_status=str(r.get("status") or ""),
                            last_message=str(r.get("message") or ""),
                            last_latency_ms=float(r.get("latency_ms") or 0),
                            reach_ok=1 if r.get("reach_ok") else 0,
                            key_ok=1 if r.get("key_ok") else 0,
                        )
                    except Exception:
                        pass
                    r["id"] = rid
                    r["base_url"] = it.get("base_url")
                    r["api_key_preview"] = (it.get("api_key_preview") or "")
                    return r

                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = {ex.submit(_one, it): it for it in rows}
                    for fut in as_completed(futs):
                        try:
                            results.append(fut.result())
                        except Exception as e:
                            it = futs[fut]
                            results.append(
                                {
                                    "id": it.get("id"),
                                    "ok": False,
                                    "reach_ok": False,
                                    "key_ok": False,
                                    "status": "error",
                                    "message": str(e),
                                    "base_url": it.get("base_url"),
                                }
                            )

                pass_n = sum(1 for x in results if x.get("status") == "pass")
                unknown_n = sum(1 for x in results if x.get("status") == "unknown")
                fail_n = sum(1 for x in results if x.get("status") in {"auth", "key_fail", "unreachable", "fail", "error"})
                reach_n = sum(1 for x in results if x.get("reach_ok"))
                self._json(
                    200,
                    {
                        "ok": True,
                        "total": len(results),
                        "pass": pass_n,
                        "unknown": unknown_n,
                        "fail": fail_n,
                        "reach_ok": reach_n,
                        "items": results,
                        "message": (
                            f"快速测试完成：可达 {reach_n}/{len(results)}"
                            f" · 通过 {pass_n}"
                            f" · 未知 {unknown_n}"
                            f" · 失败 {fail_n}"
                        ),
                    },
                )
            except Exception as e:
                self._json(400, {"ok": False, "message": str(e)})
            return

        self._json(404, {"ok": False, "message": "not found"})


def _fast_pool_check(
    acc: dict[str, Any],
    timeout: float = 10.0,
    model: str = "gpt-4o-mini",
    prompt: str = "ping",
    allow_private: bool = False,
) -> dict[str, Any]:
    """
    账户池快速测活（只打一枪）：
    - OAuth(OpenAI): Bearer access_token + ChatGPT-Account-Id
    - 普通 key: 复用 check_proxy 轻量路径（skip_models, max_models=1）
    """
    acc_id = acc.get("id")
    base = str(acc.get("base_url") or "").strip()
    token = str(acc.get("access_token") or "").strip()
    key = str(acc.get("api_key") or "").strip()
    platform = str(acc.get("platform") or "").lower()
    account_type = str(acc.get("account_type") or "").lower()
    chatgpt_account_id = str(
        acc.get("chatgpt_account_id") or acc.get("account_id") or ""
    ).strip()

    if not base:
        return {
            "id": acc_id,
            "status": "dead",
            "last_message": "缺少 base_url",
            "latency_ms": 0,
            "model_used": "",
            "mode": "",
            "ok": False,
        }

    # OAuth / 有 access_token：按平台快测（openai / xai 等）
    if token or account_type in {"oauth", "xai"} or platform in {
        "openai",
        "chatgpt",
        "xai",
        "grok",
    }:
        secret = token or key
        if not secret:
            return {
                "id": acc_id,
                "status": "dead",
                "last_message": "缺少 token/key",
                "latency_ms": 0,
                "model_used": "",
                "mode": "",
                "ok": False,
            }
        chat_url = base.rstrip("/")
        if not chat_url.lower().endswith("/chat/completions"):
            if re.search(r"/v\d+$", chat_url, re.I):
                chat_url = chat_url + "/chat/completions"
            else:
                chat_url = chat_url + "/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "api-pool-fast/1.0",
        }
        # xAI/Grok CPA：必须带 x-grok-client-version，否则 chat 返回 426（这是客户端头问题，不是号死）
        is_grok = platform in {"xai", "grok"} or "grok.com" in base.lower() or "x.ai" in base.lower()
        if is_grok:
            platform = platform if platform in {"xai", "grok"} else "xai"
            headers["User-Agent"] = "grok-cli/0.1.202"
            headers["x-grok-client-version"] = "0.1.202"
            headers["X-Grok-Client-Version"] = "0.1.202"
            headers["X-Client-Name"] = "grok-cli"
        if chatgpt_account_id and platform in {"openai", "chatgpt"}:
            headers["ChatGPT-Account-Id"] = chatgpt_account_id
            headers["chatgpt-account-id"] = chatgpt_account_id
        # 模型候选：xai 优先 grok-4.5（cli-chat-proxy 当前可见模型）
        model_candidates: list[str] = []
        if model:
            model_candidates.append(model)
        if platform in {"xai", "grok"}:
            for m in ("grok-4.5", "grok-4", "grok-3", "grok-3-mini", "grok-2", "grok-2-latest"):
                if m not in model_candidates:
                    model_candidates.append(m)
        else:
            for m in ("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-5.5"):
                if m not in model_candidates:
                    model_candidates.append(m)
        last_msg = ""
        last_ms = 0.0
        last_model = model_candidates[0] if model_candidates else (model or "gpt-4o-mini")
        for chat_model in model_candidates[:4]:
            body = {
                "model": chat_model,
                "messages": [{"role": "user", "content": prompt or "ping"}],
                "max_tokens": 16,
                "temperature": 0,
                "stream": False,
            }
            t0 = time.perf_counter()
            st, payload, raw, net_err = _http_json(
                chat_url, "POST", headers, body, max(3.0, min(timeout, 20.0))
            )
            ms = round((time.perf_counter() - t0) * 1000, 1)
            last_ms = ms
            last_model = chat_model
            if net_err:
                return {
                    "id": acc_id,
                    "status": "dead",
                    "last_message": net_err,
                    "latency_ms": ms,
                    "model_used": chat_model,
                    "mode": "openai_chat",
                    "ok": False,
                }
            if st is not None and st >= 400:
                msg = _error_detail(payload, raw) or f"HTTP {st}"
                last_msg = msg
                low = msg.lower()
                # CLI 版本提示：不算账号错误（客户端头/版本问题）
                if (
                    st == 426
                    or "outdated" in low
                    or "cli version" in low
                    or "grok cli version" in low
                    or ("update to version" in low and "grok" in low)
                ):
                    return {
                        "id": acc_id,
                        "status": "client",
                        "last_message": "客户端版本头问题（非号死）: " + msg[:220],
                        "latency_ms": ms,
                        "model_used": chat_model,
                        "mode": "openai_chat",
                        "ok": False,
                    }
                if st in {401, 403} or (
                    "unauthorized" in low or ("invalid" in low and "token" in low)
                ):
                    return {
                        "id": acc_id,
                        "status": "auth",
                        "last_message": msg[:300],
                        "latency_ms": ms,
                        "model_used": chat_model,
                        "mode": "openai_chat",
                        "ok": False,
                    }
                # Grok 免费额度耗尽 / 订阅额度
                if (
                    _is_quota_error(st, msg)
                    or "free-usage-exhausted" in low
                    or "free usage" in low
                    or "usage-exhausted" in low
                    or st == 429
                ):
                    return {
                        "id": acc_id,
                        "status": "no_quota",
                        "last_message": msg[:300],
                        "latency_ms": ms,
                        "model_used": chat_model,
                        "mode": "openai_chat",
                        "ok": False,
                    }
                if _is_model_error(msg) or st in {404, 503}:
                    continue
                continue
            reply = extract_reply_text(payload, "openai_chat")
            if reply:
                return {
                    "id": acc_id,
                    "status": "alive",
                    "last_message": f"对话成功: {reply[:60]}",
                    "latency_ms": ms,
                    "model_used": chat_model,
                    "mode": "openai_chat",
                    "ok": True,
                    "reply": reply[:120],
                }
            last_msg = "HTTP 成功但无有效回复"
        # 若最后错误是版本/426，不要标 dead
        low_last = (last_msg or "").lower()
        if (
            "outdated" in low_last
            or "cli version" in low_last
            or "update to version" in low_last
            or "426" in low_last
        ):
            return {
                "id": acc_id,
                "status": "client",
                "last_message": "客户端版本头问题（非号死）: " + (last_msg or "")[:220],
                "latency_ms": last_ms,
                "model_used": last_model,
                "mode": "openai_chat",
                "ok": False,
            }
        return {
            "id": acc_id,
            "status": "dead",
            "last_message": (last_msg or "全部候选模型失败")[:300],
            "latency_ms": last_ms,
            "model_used": last_model,
            "mode": "openai_chat",
            "ok": False,
        }

    # 普通 base_url + api_key：只打一枪 OpenAI chat（高性能）
    secret = key or token
    if not secret:
        return {
            "id": acc_id,
            "status": "dead",
            "last_message": "缺少 key",
            "latency_ms": 0,
            "model_used": "",
            "mode": "",
            "ok": False,
        }
    base_n = normalize_base_url(base)
    chat_url = base_n
    if not chat_url.lower().endswith("/chat/completions"):
        if re.search(r"/v\d+$", chat_url, re.I):
            chat_url = chat_url + "/chat/completions"
        else:
            chat_url = chat_url + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {secret}",
        "api-key": secret,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "api-pool-fast/1.0",
    }
    # 先快拉模型列表（失败不致命），优先用列表里的聊天模型
    candidates: list[str] = []
    if model:
        candidates.append(model)
    try:
        models_url = build_models_url(base_n, "openai")
        st_m, payload_m, raw_m, err_m = _http_json(
            models_url, "GET", headers, None, max(3.0, min(timeout, 10.0))
        )
        if not err_m and st_m is not None and st_m < 400:
            ids = extract_model_ids(payload_m)
            for m in filter_chat_models(ids)[:8]:
                if m not in candidates:
                    candidates.append(m)
    except Exception:
        pass
    for m in ("gpt-4o-mini", "gpt-4o", "gpt-5.5", "gpt-5.6", "grok-4.5", "deepseek-chat", "lingshu-32b"):
        if m not in candidates:
            candidates.append(m)
    last_msg = ""
    last_ms = 0.0
    last_model = model or "gpt-4o-mini"
    for chat_model in candidates[:4]:
        body = {
            "model": chat_model,
            "messages": [{"role": "user", "content": prompt or "ping"}],
            "max_tokens": 16,
            "temperature": 0,
            "stream": False,
        }
        t0 = time.perf_counter()
        st, payload, raw, net_err = _http_json(
            chat_url, "POST", headers, body, max(3.0, min(timeout, 20.0))
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        last_ms = ms
        last_model = chat_model
        if net_err:
            return {
                "id": acc_id,
                "status": "dead",
                "last_message": net_err,
                "latency_ms": ms,
                "model_used": chat_model,
                "mode": "openai_chat",
                "ok": False,
            }
        if st is not None and st >= 400:
            msg = _error_detail(payload, raw) or f"HTTP {st}"
            last_msg = msg
            low = msg.lower()
            if st in {401, 403}:
                return {
                    "id": acc_id,
                    "status": "auth",
                    "last_message": msg[:300],
                    "latency_ms": ms,
                    "model_used": chat_model,
                    "mode": "openai_chat",
                    "ok": False,
                }
            if _is_quota_error(st, msg):
                return {
                    "id": acc_id,
                    "status": "no_quota",
                    "last_message": msg[:300],
                    "latency_ms": ms,
                    "model_used": chat_model,
                    "mode": "openai_chat",
                    "ok": False,
                }
            # 模型不可用则换下一个
            if _is_model_error(msg) or st in {404, 503}:
                continue
            continue
        reply = extract_reply_text(payload, "openai_chat")
        if reply:
            return {
                "id": acc_id,
                "status": "alive",
                "last_message": f"对话成功: {reply[:60]}",
                "latency_ms": ms,
                "model_used": chat_model,
                "mode": "openai_chat",
                "ok": True,
                "reply": reply[:120],
            }
        last_msg = "HTTP 成功但无有效回复"
    return {
        "id": acc_id,
        "status": "dead",
        "last_message": (last_msg or "全部候选模型失败")[:300],
        "latency_ms": last_ms,
        "model_used": last_model,
        "mode": "openai_chat",
        "ok": False,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="代理 API 测活台 + 本地网关 v5")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--allow-private", action="store_true")
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="不自动打开浏览器（由控制台桥统一打开时使用）",
    )
    args = parser.parse_args(argv)

    if not HTML_FILE.is_file():
        print(f"[!] 找不到 {HTML_FILE}", file=sys.stderr)
        return 2

    api_db.init_db()
    api_pool.init_pool_db()
    api_upstream.init_upstream_db()
    Handler.allow_private = bool(args.allow_private)

    try:
        httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        # Windows 常见：WinError 10048 端口被占用
        print("=" * 62, file=sys.stderr)
        print(f"[错误] 无法监听 {args.host}:{args.port}", file=sys.stderr)
        print(f"原因: {e}", file=sys.stderr)
        print("处理建议:", file=sys.stderr)
        print("  1) 先运行 停止测活台.bat", file=sys.stderr)
        print("  2) 或关闭占用 8765 的旧窗口/进程后再启动", file=sys.stderr)
        print("  3) 也可换端口: python api_live_server.py --port 8766", file=sys.stderr)
        print("=" * 62, file=sys.stderr)
        return 1

    gcfg = api_db.gateway_get_config()
    ups = api_db.list_gateway_upstreams(only_enabled=True)

    print("=" * 62)
    print("  代理 API 测活台 + 本地网关 v5")
    print(f"  打开: http://{args.host}:{args.port}/")
    print(f"  账户池: http://{args.host}:{args.port}/pool")
    print(f"  入库库: http://{args.host}:{args.port}/store")
    print(f"  库管理: http://{args.host}:{args.port}/db")
    print(f"  网关设置: http://{args.host}:{args.port}/gateway")
    print("  ---- Claude Code / CC Switch ----")
    print(f"  推荐: 入库库勾选可用 → 同步到 CC Switch")
    print(f"  本地网关(可选): ANTHROPIC_BASE_URL=http://{args.host}:{args.port}")
    print(f"  本地 Key: {gcfg.get('local_key')}")
    print(f"  当前启用上游: {len(ups)} 条（活跃库）")
    print(f"  策略: {gcfg.get('strategy')}  超时: {gcfg.get('timeout')}s")
    print(f"  SQLite: {api_db.DB_PATH}")
    print("  Ctrl+C / 关闭窗口 = 停止服务")
    print("=" * 62)

    try:
        if not args.no_open:
            try:
                import webbrowser

                # 独立启动时默认打开入库库；经 bridge 启动时用 --no-open 避免双开页面
                webbrowser.open(f"http://{args.host}:{args.port}/store")
            except Exception:
                pass
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    except Exception as e:
        print(f"\n[错误] 服务异常退出: {e}", file=sys.stderr)
        return 1
    finally:
        try:
            httpd.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        # 兜底：保证双击启动时能看到错误
        print(f"[致命错误] {e}", file=sys.stderr)
        try:
            input("按回车退出...")
        except Exception:
            pass
        sys.exit(1)
