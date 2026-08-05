#!/usr/bin/env python3
"""
本地 API 网关：把 Claude Code / OpenAI 客户端请求转发到活跃库上游。

对外：
  Anthropic: POST /v1/messages , GET /v1/models
  OpenAI:    POST /v1/chat/completions , GET /v1/models

鉴权：客户端用本地 Key（默认 sk-local-proxy），网关再换成上游真实 Key。
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlparse

import api_db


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


def v1_join(base: str, suffix: str) -> str:
    base = normalize_base_url(base)
    low = base.lower()
    suffix = suffix if suffix.startswith("/") else "/" + suffix
    if re.search(r"/v\d+$", base, re.I):
        return base + suffix
    if low.rstrip("/").endswith("/anthropic"):
        return base + "/v1" + suffix
    return base + "/v1" + suffix


def anthropic_messages_url(base: str) -> str:
    base_n = normalize_base_url(base)
    low = base_n.lower()
    if low.rstrip("/").endswith("/anthropic"):
        return base_n + "/v1/messages"
    if re.search(r"/v\d+$", base_n, re.I):
        return base_n + "/messages"
    return base_n + "/v1/messages"


def openai_chat_url(base: str) -> str:
    return v1_join(base, "/chat/completions")


def models_url(base: str, style: str = "openai") -> str:
    base_n = normalize_base_url(base)
    low = base_n.lower()
    if style == "anthropic":
        if low.rstrip("/").endswith("/anthropic"):
            return base_n + "/v1/models"
        if re.search(r"/v\d+$", base_n, re.I):
            return base_n + "/models"
        return base_n + "/v1/models"
    return v1_join(base_n, "/models")


def pick_mode_for_upstream(up: dict[str, Any], client_style: str) -> str:
    """根据上游配置与客户端协议选 mode。"""
    modes = up.get("modes_list") or []
    if not isinstance(modes, list):
        modes = []
    default = (up.get("mode") or "").strip()

    if client_style == "anthropic":
        for m in ("anthropic_messages", "claude"):
            if m in modes or default == m:
                return "anthropic_messages"
        # 上游没标 anthropic，仍可试 anthropic 路径
        return "anthropic_messages"

    # openai client
    for m in ("openai_chat", "xai_chat", "openai_responses"):
        if m == default or m in modes:
            return m if m != "openai_responses" else "openai_chat"
    if default in {"openai_chat", "xai_chat"}:
        return default
    return "openai_chat"


def auth_headers(mode: str, api_key: str, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    h = {
        "User-Agent": "local-api-gateway/1.0",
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
    if extra:
        # 不覆盖鉴权相关关键头
        for k, v in extra.items():
            lk = k.lower()
            if lk in {
                "authorization",
                "x-api-key",
                "api-key",
                "host",
                "content-length",
                "connection",
            }:
                continue
            h[k] = v
    return h


def order_upstreams(
    upstreams: list[dict[str, Any]],
    strategy: str = "latency",
) -> list[dict[str, Any]]:
    if not upstreams:
        return []
    if strategy == "round_robin":
        idx = api_db.gateway_next_rr_index(len(upstreams))
        return upstreams[idx:] + upstreams[:idx]
    # latency 默认：list_gateway_upstreams 已按延迟排
    return list(upstreams)


def rewrite_model(body: dict[str, Any], up: dict[str, Any]) -> dict[str, Any]:
    """若上游有默认模型且客户端模型为空/占位，则替换。"""
    out = dict(body)
    default_model = (up.get("model_used") or "").strip()
    models = up.get("models_list") or []
    req_model = str(out.get("model") or "").strip()
    if not req_model and default_model:
        out["model"] = default_model
        return out
    # 客户端指定了模型：若上游 models_list 非空且不含该模型，尽量用默认
    if (
        req_model
        and default_model
        and isinstance(models, list)
        and models
        and req_model not in models
        and default_model in models
    ):
        # 仍优先尊重客户端；仅当明显是占位名时替换
        if req_model in {"default", "auto", "claude", "gpt", "gpt-4", "gpt-3.5-turbo"}:
            out["model"] = default_model
    return out


def _http_raw(
    url: str,
    method: str,
    headers: dict[str, str],
    body_bytes: Optional[bytes],
    timeout: float,
) -> tuple[Optional[int], dict[str, str], bytes, str]:
    """返回 (status, response_headers, raw_bytes, network_error)."""
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            rh = {k: v for k, v in resp.headers.items()}
            raw = resp.read()
            return status, rh, raw, ""
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read()
        except Exception:
            raw = b""
        rh = {k: v for k, v in (e.headers.items() if e.headers else [])}
        return status, rh, raw, ""
    except urllib.error.URLError as e:
        return None, {}, b"", str(getattr(e, "reason", e))
    except TimeoutError:
        return None, {}, b"", f"timeout ({timeout}s)"
    except Exception as e:
        return None, {}, b"", f"{type(e).__name__}: {e}"


def _is_retryable(status: Optional[int], err: str, body_text: str) -> bool:
    if err:
        return True
    if status is None:
        return True
    if status in {408, 409, 425, 429, 500, 502, 503, 504}:
        return True
    if status in {401, 403}:
        low = (body_text or "").lower()
        # 额度也换线
        if any(k in low for k in ("quota", "额度", "余额", "insufficient", "billing", "credit")):
            return True
        # 鉴权失败也可能这条 key 废了，换下一条
        return True
    return False


def forward_request(
    client_style: str,  # anthropic | openai
    path_suffix: str,  # /messages | /chat/completions | /models
    method: str,
    body: Optional[dict[str, Any]],
    client_headers: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """
    从活跃库选线转发。
    返回:
      {
        ok, status, headers, body_bytes, body_json, upstream_id, upstream_url,
        mode, latency_ms, tried, message
      }
    """
    cfg = api_db.gateway_get_config()
    timeout = float(cfg.get("timeout") or 120)
    strategy = cfg.get("strategy") or "latency"

    prefer = "anthropic_messages" if client_style == "anthropic" else "openai_chat"
    upstreams = api_db.list_gateway_upstreams(prefer_mode=prefer, only_enabled=True)
    upstreams = order_upstreams(upstreams, strategy=strategy)

    if not upstreams:
        return {
            "ok": False,
            "status": 503,
            "headers": {"Content-Type": "application/json"},
            "body_bytes": json.dumps(
                {
                    "error": {
                        "type": "api_error",
                        "message": "活跃库没有可用代理线路。请先测活并加入活跃库，或在库管理勾选启用。",
                    }
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            "body_json": None,
            "upstream_id": None,
            "upstream_url": None,
            "mode": None,
            "latency_ms": 0,
            "tried": [],
            "message": "no upstream",
        }

    tried: list[dict[str, Any]] = []
    last_status: Optional[int] = None
    last_body = b""
    last_headers: dict[str, str] = {"Content-Type": "application/json"}
    last_msg = ""

    for up in upstreams:
        mode = pick_mode_for_upstream(up, client_style)
        base = up.get("base_url") or ""
        api_key = up.get("api_key") or ""
        if not base or not api_key:
            continue

        # 目标 URL
        if path_suffix.rstrip("/").endswith("models"):
            url = models_url(base, "anthropic" if mode == "anthropic_messages" else "openai")
            req_body = None
            body_bytes = None
        elif client_style == "anthropic" or mode == "anthropic_messages":
            url = anthropic_messages_url(base)
            req_body = rewrite_model(dict(body or {}), up)
            body_bytes = json.dumps(req_body, ensure_ascii=False).encode("utf-8")
        else:
            url = openai_chat_url(base)
            req_body = rewrite_model(dict(body or {}), up)
            body_bytes = json.dumps(req_body, ensure_ascii=False).encode("utf-8")

        headers = auth_headers(mode, api_key, client_headers)
        t0 = time.perf_counter()
        status, rh, raw, err = _http_raw(url, method, headers, body_bytes, timeout)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        text = ""
        try:
            text = raw.decode("utf-8", errors="replace") if raw else ""
        except Exception:
            text = ""

        tried.append(
            {
                "id": up.get("id"),
                "base_url": base,
                "mode": mode,
                "status": status,
                "latency_ms": ms,
                "error": err or "",
                "url": url,
            }
        )
        last_status = status
        last_body = raw or b""
        last_headers = rh or {"Content-Type": "application/json"}
        last_msg = err or text[:200]

        if not err and status is not None and 200 <= int(status) < 300:
            # 成功：顺便回写延迟
            try:
                api_db.upsert_proxy(
                    {
                        "base_url": base,
                        "api_key": api_key,
                        "pool": "active",
                        "mode": mode if mode != "xai_chat" else (up.get("mode") or mode),
                        "mode_label": api_db.MODE_LABELS.get(mode, mode),
                        "model_used": up.get("model_used") or "",
                        "latency_ms": ms,
                        "last_status": "pass",
                        "last_message": f"gateway ok {ms}ms",
                    },
                    pool="active",
                )
            except Exception:
                pass

            # 清理不宜透传的响应头
            out_headers = {
                k: v
                for k, v in last_headers.items()
                if k.lower()
                not in {
                    "transfer-encoding",
                    "content-encoding",
                    "content-length",
                    "connection",
                    "keep-alive",
                }
            }
            if "Content-Type" not in out_headers and "content-type" not in {
                k.lower() for k in out_headers
            }:
                out_headers["Content-Type"] = "application/json"
            out_headers["X-Local-Upstream-Id"] = str(up.get("id") or "")
            out_headers["X-Local-Upstream"] = str(base)
            out_headers["X-Local-Latency-Ms"] = str(ms)

            body_json = None
            try:
                body_json = json.loads(text) if text else None
            except Exception:
                body_json = None

            return {
                "ok": True,
                "status": int(status),
                "headers": out_headers,
                "body_bytes": raw,
                "body_json": body_json,
                "upstream_id": up.get("id"),
                "upstream_url": url,
                "mode": mode,
                "latency_ms": ms,
                "tried": tried,
                "message": "ok",
            }

        # 失败是否换线
        if not _is_retryable(status, err, text):
            break

    # 全失败
    err_payload = {
        "error": {
            "type": "api_error",
            "message": f"全部上游失败（试了 {len(tried)} 条）。最后: {last_msg[:300]}",
            "tried": [
                {
                    "id": t.get("id"),
                    "base_url": t.get("base_url"),
                    "status": t.get("status"),
                    "latency_ms": t.get("latency_ms"),
                    "error": t.get("error"),
                }
                for t in tried
            ],
        }
    }
    return {
        "ok": False,
        "status": int(last_status or 502),
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body_bytes": json.dumps(err_payload, ensure_ascii=False).encode("utf-8"),
        "body_json": err_payload,
        "upstream_id": None,
        "upstream_url": None,
        "mode": None,
        "latency_ms": 0,
        "tried": tried,
        "message": last_msg,
    }


def extract_client_key(headers: dict[str, str]) -> str:
    # Authorization: Bearer xxx / x-api-key / api-key
    for k, v in headers.items():
        lk = k.lower()
        if lk == "authorization":
            m = re.match(r"^\s*Bearer\s+(.+)$", v or "", re.I)
            if m:
                return m.group(1).strip()
            return (v or "").strip()
        if lk in {"x-api-key", "api-key"}:
            return (v or "").strip()
    return ""


def check_local_auth(headers: dict[str, str]) -> tuple[bool, str]:
    cfg = api_db.gateway_get_config()
    local_key = (cfg.get("local_key") or "sk-local-proxy").strip()
    got = extract_client_key(headers)
    if not got:
        return False, "缺少 Authorization / x-api-key"
    if got != local_key:
        # 兼容：允许客户端误把上游 key 传来时，若它正好是某条活跃库 key，也放行
        ups = api_db.list_gateway_upstreams(only_enabled=False)
        if any((u.get("api_key") or "") == got for u in ups):
            return True, ""
        return False, "本地 Key 不正确（默认 sk-local-proxy，可在网关设置修改）"
    return True, ""


def aggregate_models() -> dict[str, Any]:
    """合并活跃库模型列表，供 /v1/models。"""
    ups = api_db.list_gateway_upstreams(only_enabled=True)
    seen = set()
    data = []
    for up in ups:
        models = up.get("models_list") or []
        if not models and up.get("model_used"):
            models = [up.get("model_used")]
        for m in models:
            mid = str(m or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            data.append(
                {
                    "id": mid,
                    "object": "model",
                    "owned_by": f"upstream-{up.get('id')}",
                }
            )
    # 至少给几个常见名
    if not data:
        for mid in (
            "claude-sonnet-4-20250514",
            "claude-haiku-4-5-20251001",
            "gpt-4o-mini",
            "gpt-4o",
        ):
            data.append({"id": mid, "object": "model", "owned_by": "local-gateway"})
    return {"object": "list", "data": data}
