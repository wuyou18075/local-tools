#!/usr/bin/env python3
"""
API 可用性 / 活跃度自动检测脚本

功能：
- 并发探测多个 API 是否可用
- 支持 GET / POST / HEAD 等 HTTP 方法
- 支持自定义 Headers、Query、Body
- 支持期望状态码、响应关键字、JSON 字段断言
- 支持 Bearer / API Key 等鉴权（从环境变量读取密钥）
- 输出彩色终端报告 + JSON / Markdown 结果文件
- 失败可返回非 0 退出码，便于 CI 接入

依赖：仅 Python 3.9+ 标准库
用法：
  python api_health_check.py
  python api_health_check.py -c apis.yaml -w 20 --timeout 8
  python api_health_check.py --json report.json --md report.md
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# ---------------------------------------------------------------------------
# 终端颜色
# ---------------------------------------------------------------------------

class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    CYAN = "\033[36m"
    GRAY = "\033[90m"

    @classmethod
    def disable(cls) -> None:
        for k in list(vars(cls)):
            if k.isupper():
                setattr(cls, k, "")


def color_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty()


def _safe_print(text: str = "", **kwargs: Any) -> None:
    """Windows GBK 控制台下避免 UnicodeEncodeError。"""
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, **kwargs)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class ApiEndpoint:
    name: str
    url: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body: Any = None
    timeout: Optional[float] = None
    expect_status: list[int] = field(default_factory=lambda: [200])
    expect_contains: list[str] = field(default_factory=list)
    expect_json_path: dict[str, Any] = field(default_factory=dict)
    # 鉴权：{"type":"bearer","env":"OPENAI_API_KEY"} 或 {"type":"header","name":"X-API-Key","env":"MY_KEY"}
    auth: Optional[dict[str, str]] = None
    # 标记为可选：失败不计入 exit code
    optional: bool = False
    tags: list[str] = field(default_factory=list)
    insecure: bool = False  # 跳过 TLS 校验（仅调试）


@dataclass
class CheckResult:
    name: str
    url: str
    method: str
    ok: bool
    status_code: Optional[int]
    latency_ms: float
    error: Optional[str]
    message: str
    optional: bool
    tags: list[str]
    response_preview: str = ""
    checked_at: str = ""


# ---------------------------------------------------------------------------
# 配置加载（JSON / 简易 YAML / 内置默认）
# ---------------------------------------------------------------------------

DEFAULT_APIS: list[dict[str, Any]] = [
    {
        "name": "GitHub API",
        "url": "https://api.github.com",
        "method": "GET",
        "headers": {"Accept": "application/vnd.github+json", "User-Agent": "api-health-check"},
        "expect_status": [200],
        "expect_json_path": {"current_user_url": "https://api.github.com/user"},
        "tags": ["public", "scm"],
    },
    {
        "name": "httpbin GET",
        "url": "https://httpbin.org/get",
        "method": "GET",
        "params": {"ping": "1"},
        "expect_status": [200],
        "expect_contains": ["httpbin.org"],
        "tags": ["public", "demo"],
    },
    {
        "name": "httpbin POST",
        "url": "https://httpbin.org/post",
        "method": "POST",
        "headers": {"Content-Type": "application/json"},
        "body": {"hello": "world"},
        "expect_status": [200],
        "expect_json_path": {"json.hello": "world"},
        "tags": ["public", "demo"],
    },
    {
        "name": "Cloudflare Trace",
        "url": "https://www.cloudflare.com/cdn-cgi/trace",
        "method": "GET",
        "expect_status": [200],
        "expect_contains": ["fl="],
        "tags": ["public", "cdn"],
    },
    {
        "name": "OpenAI Models (需 KEY)",
        "url": "https://api.openai.com/v1/models",
        "method": "GET",
        "auth": {"type": "bearer", "env": "OPENAI_API_KEY"},
        "expect_status": [200],
        "optional": True,
        "tags": ["llm", "openai"],
    },
    {
        "name": "Anthropic Messages (需 KEY)",
        "url": "https://api.anthropic.com/v1/messages",
        "method": "POST",
        "headers": {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        },
        "auth": {"type": "header", "name": "x-api-key", "env": "ANTHROPIC_API_KEY"},
        "body": {
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "ping"}],
        },
        "expect_status": [200],
        "optional": True,
        "tags": ["llm", "anthropic"],
    },
]


def _strip_comments(text: str) -> str:
    """去掉 # 行注释（不在字符串内的简单处理，够用即可）。"""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*#", line):
            continue
        out.append(line)
    return "\n".join(out)


def load_config(path: Optional[str]) -> list[ApiEndpoint]:
    if not path:
        raw_list = DEFAULT_APIS
    else:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"配置文件不存在: {path}")
        text = p.read_text(encoding="utf-8")
        suffix = p.suffix.lower()
        if suffix in {".json"}:
            data = json.loads(text)
        elif suffix in {".yaml", ".yml"}:
            data = _load_simple_yaml(text)
        else:
            # 尝试 JSON，再尝试简易 YAML
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = _load_simple_yaml(text)

        if isinstance(data, dict):
            raw_list = data.get("apis") or data.get("endpoints") or []
        elif isinstance(data, list):
            raw_list = data
        else:
            raise ValueError("配置文件格式错误：应为 list 或 {apis: [...]}")

    endpoints: list[ApiEndpoint] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        endpoints.append(
            ApiEndpoint(
                name=str(item.get("name") or item.get("url")),
                url=str(item["url"]),
                method=str(item.get("method", "GET")).upper(),
                headers={str(k): str(v) for k, v in (item.get("headers") or {}).items()},
                params=dict(item.get("params") or {}),
                body=item.get("body"),
                timeout=item.get("timeout"),
                expect_status=list(item.get("expect_status") or [200]),
                expect_contains=list(item.get("expect_contains") or []),
                expect_json_path=dict(item.get("expect_json_path") or {}),
                auth=item.get("auth"),
                optional=bool(item.get("optional", False)),
                tags=list(item.get("tags") or []),
                insecure=bool(item.get("insecure", False)),
            )
        )
    return endpoints


def _load_simple_yaml(text: str) -> Any:
    """
    极简 YAML 子集解析：仅支持本脚本配置所需结构。
    若环境有 PyYAML 则优先使用。
    """
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except Exception:
        pass

    # fallback：把 YAML 当 JSON 不现实；提示用户用 JSON 或装 PyYAML
    # 这里做一个非常有限的 fallback：要求顶层是 apis: 且内容可被我们用正则转 JSON 太脆
    # 改为：尝试去掉注释后用 json.loads（用户可写 JSON 兼容 YAML）
    cleaned = _strip_comments(text).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(
            "无法解析 YAML。请安装 PyYAML (`pip install pyyaml`)，"
            "或改用 JSON 配置文件（.json）。\n"
            f"原始错误: {e}"
        ) from e


# ---------------------------------------------------------------------------
# HTTP 探测
# ---------------------------------------------------------------------------

def _apply_auth(headers: dict[str, str], auth: Optional[dict[str, str]]) -> tuple[dict[str, str], Optional[str]]:
    if not auth:
        return headers, None
    env_name = auth.get("env", "")
    token = os.environ.get(env_name, "").strip() if env_name else auth.get("value", "").strip()
    if not token:
        return headers, f"缺少鉴权凭证（环境变量 {env_name or 'value'} 未设置）"

    auth_type = (auth.get("type") or "bearer").lower()
    h = dict(headers)
    if auth_type == "bearer":
        h["Authorization"] = f"Bearer {token}"
    elif auth_type == "header":
        name = auth.get("name") or "X-API-Key"
        h[name] = token
    elif auth_type == "basic":
        # token 期望为 base64 或 "user:pass" 已编码后的值；这里按原样塞 Basic
        h["Authorization"] = f"Basic {token}"
    else:
        return headers, f"不支持的 auth.type: {auth_type}"
    return h, None


def _json_path_get(data: Any, path: str) -> Any:
    """简易路径：a.b.0.c"""
    cur = data
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def check_one(ep: ApiEndpoint, default_timeout: float) -> CheckResult:
    now = datetime.now(timezone.utc).isoformat()
    headers = dict(ep.headers)
    if "User-Agent" not in {k.title(): v for k, v in headers.items()} and "User-Agent" not in headers:
        headers.setdefault("User-Agent", "api-health-check/1.0")

    headers, auth_err = _apply_auth(headers, ep.auth)
    if auth_err:
        return CheckResult(
            name=ep.name,
            url=ep.url,
            method=ep.method,
            ok=False,
            status_code=None,
            latency_ms=0.0,
            error="AUTH",
            message=auth_err,
            optional=ep.optional,
            tags=ep.tags,
            checked_at=now,
        )

    url = ep.url
    if ep.params:
        q = urllib.parse.urlencode({k: str(v) for k, v in ep.params.items()})
        url = f"{url}{'&' if '?' in url else '?'}{q}"

    data_bytes: Optional[bytes] = None
    if ep.body is not None:
        if isinstance(ep.body, (dict, list)):
            data_bytes = json.dumps(ep.body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(ep.body, str):
            data_bytes = ep.body.encode("utf-8")
        elif isinstance(ep.body, bytes):
            data_bytes = ep.body
        else:
            data_bytes = str(ep.body).encode("utf-8")

    timeout = ep.timeout if ep.timeout is not None else default_timeout
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=ep.method)

    ctx = None
    if ep.insecure:
        ctx = ssl._create_unverified_context()

    t0 = time.perf_counter()
    status: Optional[int] = None
    body_text = ""
    err_code: Optional[str] = None
    err_msg = ""

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read(64 * 1024)  # 最多读 64KB
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                body_text = raw.decode(charset, errors="replace")
            except Exception:
                body_text = raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            body_text = e.read(64 * 1024).decode("utf-8", errors="replace")
        except Exception:
            body_text = ""
        # HTTPError 不一定是失败：可能期望 401/404 等
        err_code = None
        err_msg = ""
    except urllib.error.URLError as e:
        err_code = "NETWORK"
        err_msg = str(e.reason if hasattr(e, "reason") else e)
    except TimeoutError:
        err_code = "TIMEOUT"
        err_msg = f"超时（{timeout}s）"
    except Exception as e:
        err_code = "ERROR"
        err_msg = f"{type(e).__name__}: {e}"

    latency_ms = (time.perf_counter() - t0) * 1000.0

    # 断言
    ok = True
    messages: list[str] = []

    if err_code:
        ok = False
        messages.append(err_msg or err_code)
    else:
        if status not in ep.expect_status:
            ok = False
            messages.append(f"状态码 {status} 不在期望 {ep.expect_status}")

        for needle in ep.expect_contains:
            if needle not in body_text:
                ok = False
                messages.append(f"响应缺少关键字: {needle!r}")

        if ep.expect_json_path:
            try:
                payload = json.loads(body_text) if body_text else None
            except json.JSONDecodeError:
                payload = None
                ok = False
                messages.append("响应不是合法 JSON，无法做 json_path 断言")
            if payload is not None:
                for path, expected in ep.expect_json_path.items():
                    actual = _json_path_get(payload, path)
                    if actual != expected:
                        ok = False
                        messages.append(f"JSON {path}={actual!r} 期望 {expected!r}")

    preview = body_text[:200].replace("\n", " ").strip()
    return CheckResult(
        name=ep.name,
        url=url,
        method=ep.method,
        ok=ok,
        status_code=status,
        latency_ms=round(latency_ms, 1),
        error=None if ok else (err_code or "ASSERT"),
        message="; ".join(messages) if messages else ("OK" if ok else "失败"),
        optional=ep.optional,
        tags=ep.tags,
        response_preview=preview,
        checked_at=now,
    )


# ---------------------------------------------------------------------------
# 运行与报告
# ---------------------------------------------------------------------------

def filter_endpoints(
    endpoints: list[ApiEndpoint],
    tags: Optional[list[str]],
    names: Optional[list[str]],
) -> list[ApiEndpoint]:
    out = endpoints
    if tags:
        tagset = {t.lower() for t in tags}
        out = [e for e in out if tagset.intersection({t.lower() for t in e.tags})]
    if names:
        nameset = {n.lower() for n in names}
        out = [e for e in out if e.name.lower() in nameset]
    return out


def run_checks(
    endpoints: list[ApiEndpoint],
    workers: int,
    timeout: float,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(check_one, ep, timeout): ep for ep in endpoints}
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    # 按原始顺序
    order = {ep.name: i for i, ep in enumerate(endpoints)}
    results.sort(key=lambda r: order.get(r.name, 10**9))
    return results


def print_report(results: list[CheckResult], started: float) -> None:
    total = len(results)
    ok_n = sum(1 for r in results if r.ok)
    fail_n = sum(1 for r in results if not r.ok and not r.optional)
    skip_n = sum(1 for r in results if not r.ok and r.optional)
    elapsed = time.perf_counter() - started

    _safe_print()
    _safe_print(f"{C.BOLD}{'-' * 72}{C.RESET}")
    _safe_print(
        f"{C.BOLD} API Health Check Report{C.RESET}  "
        f"{C.GRAY}{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}{C.RESET}"
    )
    _safe_print(f"{C.BOLD}{'-' * 72}{C.RESET}")

    name_w = max((len(r.name) for r in results), default=10)
    name_w = min(max(name_w, 12), 36)

    for r in results:
        if r.ok:
            badge = f"{C.GREEN}[PASS]{C.RESET}"
        elif r.optional:
            badge = f"{C.YELLOW}[SKIP]{C.RESET}"
        else:
            badge = f"{C.RED}[FAIL]{C.RESET}"

        status = f"{r.status_code}" if r.status_code is not None else "-"
        latency = f"{r.latency_ms:>7.1f}ms"
        opt = f"{C.DIM}[optional]{C.RESET}" if r.optional else ""
        line = f" {badge}  {r.name:<{name_w}}  {C.CYAN}{r.method:<6}{C.RESET} {status:>3}  {latency}  {opt}"
        _safe_print(line)
        if not r.ok:
            _safe_print(f"         {C.RED}{r.message}{C.RESET}")
            _safe_print(f"         {C.GRAY}{r.url}{C.RESET}")

    _safe_print(f"{C.BOLD}{'-' * 72}{C.RESET}")
    summary = (
        f" total={total}  "
        f"{C.GREEN}pass={ok_n}{C.RESET}  "
        f"{C.RED}fail={fail_n}{C.RESET}  "
        f"{C.YELLOW}optional_fail={skip_n}{C.RESET}  "
        f"elapsed={elapsed:.2f}s"
    )
    _safe_print(summary)
    _safe_print(f"{C.BOLD}{'-' * 72}{C.RESET}")
    _safe_print("")


def write_json(path: str, results: list[CheckResult], meta: dict[str, Any]) -> None:
    payload = {
        "meta": meta,
        "results": [asdict(r) for r in results],
        "summary": {
            "total": len(results),
            "passed": sum(1 for r in results if r.ok),
            "failed": sum(1 for r in results if not r.ok and not r.optional),
            "optional_failed": sum(1 for r in results if not r.ok and r.optional),
        },
    }
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{C.DIM}JSON 报告已写入: {path}{C.RESET}")


def write_markdown(path: str, results: list[CheckResult], meta: dict[str, Any]) -> None:
    lines = [
        "# API 可用性检测报告",
        "",
        f"- 时间: {meta.get('checked_at')}",
        f"- 并发: {meta.get('workers')}",
        f"- 超时: {meta.get('timeout')}s",
        "",
        "| 状态 | 名称 | 方法 | 状态码 | 延迟(ms) | 说明 |",
        "|------|------|------|--------|----------|------|",
    ]
    for r in results:
        if r.ok:
            st = "PASS"
        elif r.optional:
            st = "SKIP"
        else:
            st = "FAIL"
        msg = r.message.replace("|", "\\|")
        lines.append(
            f"| {st} | {r.name} | {r.method} | {r.status_code or '—'} | {r.latency_ms} | {msg} |"
        )
    lines.append("")
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    print(f"{C.DIM}Markdown 报告已写入: {path}{C.RESET}")


def write_sample_config(path: str) -> None:
    sample = {
        "apis": DEFAULT_APIS,
    }
    p = Path(path)
    if p.suffix.lower() in {".yaml", ".yml"}:
        # 写 JSON 兼容内容并提示；若有 pyyaml 可 dump
        try:
            import yaml  # type: ignore

            p.write_text(
                yaml.safe_dump(sample, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except Exception:
            p.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        p.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"示例配置已写入: {path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="自动检测多个 API 是否可用 / 活跃",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python api_health_check.py
  python api_health_check.py -c apis.json -w 16 --timeout 10
  python api_health_check.py --tags public,llm --json out.json
  python api_health_check.py --init apis.json
  OPENAI_API_KEY=sk-... python api_health_check.py --names "OpenAI Models (需 KEY)"
        """,
    )
    p.add_argument("-c", "--config", help="配置文件路径（JSON 或 YAML）")
    p.add_argument("-w", "--workers", type=int, default=12, help="并发数（默认 12）")
    p.add_argument("--timeout", type=float, default=10.0, help="默认超时秒数（默认 10）")
    p.add_argument("--tags", help="按标签过滤，逗号分隔，如 public,llm")
    p.add_argument("--names", help="按名称过滤，逗号分隔")
    p.add_argument("--json", dest="json_out", help="输出 JSON 报告路径")
    p.add_argument("--md", dest="md_out", help="输出 Markdown 报告路径")
    p.add_argument("--init", metavar="PATH", help="生成示例配置文件后退出")
    p.add_argument("--no-color", action="store_true", help="禁用彩色输出")
    p.add_argument(
        "--strict",
        action="store_true",
        help="可选接口失败也计入失败退出码",
    )
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.no_color or not color_enabled():
        C.disable()

    if args.init:
        write_sample_config(args.init)
        return 0

    try:
        endpoints = load_config(args.config)
    except Exception as e:
        print(f"{C.RED}加载配置失败: {e}{C.RESET}", file=sys.stderr)
        return 2

    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
    names = [n.strip() for n in args.names.split(",") if n.strip()] if args.names else None
    endpoints = filter_endpoints(endpoints, tags, names)

    if not endpoints:
        print(f"{C.YELLOW}没有匹配到任何 API 端点。{C.RESET}")
        return 2

    _safe_print(
        f"{C.BOLD}Checking {len(endpoints)} API(s)...{C.RESET} "
        f"workers={args.workers} timeout={args.timeout}s"
    )
    started = time.perf_counter()
    results = run_checks(endpoints, workers=args.workers, timeout=args.timeout)
    print_report(results, started)

    meta = {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "workers": args.workers,
        "timeout": args.timeout,
        "config": args.config or "(builtin defaults)",
    }
    if args.json_out:
        write_json(args.json_out, results, meta)
    if args.md_out:
        write_markdown(args.md_out, results, meta)

    hard_fails = [r for r in results if not r.ok and (args.strict or not r.optional)]
    return 1 if hard_fails else 0


if __name__ == "__main__":
    sys.exit(main())
