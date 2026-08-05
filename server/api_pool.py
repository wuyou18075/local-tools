#!/usr/bin/env python3
"""
高性能账户池（CPA / sub2api / 通用 JSON）

特点：
- 专表存海量账户，和活跃/离线库分离
- 批量导入、并发测活、批量删除、一键晋升到活跃库
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse


DB_PATH = Path(__file__).resolve().parent.parent / "data" / "api_live.db"
_lock = threading.Lock()

STATUS_PENDING = "pending"
STATUS_ALIVE = "alive"
STATUS_DEAD = "dead"
STATUS_QUOTA = "no_quota"
STATUS_AUTH = "auth"
STATUS_CLIENT = "client"  # 客户端头/版本问题，不算号死
STATUS_UNKNOWN = "unknown"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_pool_db() -> None:
    with _lock:
        conn = connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS account_pool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT DEFAULT '',
                    source_file TEXT DEFAULT '',
                    batch_id TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    platform TEXT DEFAULT '',
                    account_type TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    base_url TEXT DEFAULT '',
                    api_key TEXT DEFAULT '',
                    access_token TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    chatgpt_account_id TEXT DEFAULT '',
                    plan_type TEXT DEFAULT '',
                    expires_at TEXT DEFAULT '',
                    status TEXT DEFAULT 'pending',
                    last_message TEXT DEFAULT '',
                    latency_ms REAL DEFAULT 0,
                    model_used TEXT DEFAULT '',
                    mode TEXT DEFAULT '',
                    checked_at TEXT DEFAULT '',
                    extra_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pool_status ON account_pool(status, updated_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pool_batch ON account_pool(batch_id, status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pool_platform ON account_pool(platform, status)"
            )
            # 去重辅助索引
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pool_token ON account_pool(access_token)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pool_key ON account_pool(api_key)"
            )
            conn.commit()
        finally:
            conn.close()


def _mask(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    if len(s) <= 10:
        return s[:2] + "***"
    return s[:6] + "…" + s[-4:]


def _row_to_dict(row: sqlite3.Row, hide_secret: bool = True) -> dict[str, Any]:
    d = dict(row)
    try:
        d["extra"] = json.loads(d.get("extra_json") or "{}")
    except Exception:
        d["extra"] = {}
    d.pop("extra_json", None)
    token = d.get("access_token") or ""
    key = d.get("api_key") or ""
    d["secret_preview"] = _mask(token or key)
    d["has_token"] = bool(token)
    d["has_key"] = bool(key)
    if hide_secret:
        if token:
            d["access_token"] = _mask(token)
        if key:
            d["api_key"] = _mask(key)
    return d


def _normalize_base(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    return u.rstrip("/")


def _looks_like_url(s: str) -> bool:
    s = (s or "").strip()
    return bool(re.match(r"^https?://", s, re.I) or re.match(r"^[a-z0-9.-]+\.[a-z]{2,}", s, re.I))


def _looks_like_key(s: str) -> bool:
    s = (s or "").strip()
    if not s or "://" in s:
        return False
    if re.match(r"^(sk-|sk-ant-|gsk_|tp-|ck-|rk-)", s, re.I):
        return True
    if re.match(r"^[A-Za-z0-9_\-.]{20,}$", s):
        return True
    return False


def parse_import_payload(
    data: Any,
    source_hint: str = "",
    source_file: str = "",
    default_base_url: str = "",
) -> list[dict[str, Any]]:
    """
    解析 CPA / sub2api / 通用 JSON 为统一账户结构。
    支持：
    - sub2api: {accounts:[{type,platform,credentials{access_token,...}}], proxies:[]}
    - 通用: [{base_url, api_key}] / [{url,key}] / {data:[...]} / {items:[...]}
    - CPA 宽松: 字段名含 token/key/base/endpoint 的对象列表
    """
    default_base_url = _normalize_base(default_base_url)
    items: list[dict[str, Any]] = []

    def push(raw: dict[str, Any], src: str = "") -> None:
        if not isinstance(raw, dict):
            return
        # credentials 嵌套
        cred = raw.get("credentials") if isinstance(raw.get("credentials"), dict) else {}
        extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}

        access_token = (
            raw.get("access_token")
            or cred.get("access_token")
            or raw.get("token")
            or raw.get("oauth_token")
            or ""
        )
        api_key = (
            raw.get("api_key")
            or raw.get("key")
            or raw.get("secret")
            or cred.get("api_key")
            or ""
        )
        base_url = (
            raw.get("base_url")
            or raw.get("url")
            or raw.get("endpoint")
            or raw.get("base")
            or raw.get("api_base")
            or default_base_url
            or ""
        )
        # 平台推断：CPA 单号文件 type=xai / openai / anthropic
        raw_type = str(raw.get("type") or raw.get("account_type") or "").lower()
        auth_kind = str(raw.get("auth_kind") or "").lower()
        platform = str(
            raw.get("platform")
            or raw.get("provider")
            or extra.get("provider")
            or cred.get("provider")
            or ""
        ).lower()
        account_type = raw_type or auth_kind or ""
        # type 本身就是平台名的情况（cpa: type=xai）
        if not platform and raw_type in {
            "xai",
            "grok",
            "openai",
            "chatgpt",
            "anthropic",
            "claude",
            "gemini",
            "google",
        }:
            platform = raw_type
        if access_token and not api_key and not platform:
            platform = "openai"
            account_type = account_type or "oauth"
        if not platform and base_url:
            low = base_url.lower()
            if "anthropic" in low:
                platform = "anthropic"
            elif "x.ai" in low or "grok" in low:
                platform = "xai"
            elif "openai" in low or "chatgpt" in low:
                platform = "openai"
            else:
                platform = "proxy"

        # 默认上游
        if account_type in {"oauth", "xai"} or (access_token and not base_url):
            if platform in {"xai", "grok"}:
                platform = "xai"
                base_url = base_url or "https://cli-chat-proxy.grok.com/v1"
                account_type = account_type or "oauth"
            elif platform in {"", "openai", "chatgpt"}:
                platform = platform or "openai"
                base_url = base_url or "https://api.openai.com/v1"
                account_type = account_type or "oauth"
            elif platform in {"anthropic", "claude"}:
                base_url = base_url or "https://api.anthropic.com"
                account_type = account_type or "oauth"

        base_url = _normalize_base(str(base_url or ""))
        access_token = str(access_token or "").strip()
        api_key = str(api_key or "").strip()
        if not access_token and not api_key:
            # 尝试把疑似 key 字段捞出来
            for k, v in raw.items():
                if isinstance(v, str) and _looks_like_key(v) and not _looks_like_url(v):
                    api_key = v.strip()
                    break
        if not access_token and not api_key:
            return
        if not base_url and api_key:
            # 纯 key 无法测，跳过
            return

        name = str(
            raw.get("name")
            or extra.get("name")
            or cred.get("name")
            or cred.get("email")
            or raw.get("email")
            or ""
        )
        email = str(
            raw.get("email")
            or cred.get("email")
            or extra.get("email")
            or ""
        )
        account_id = str(
            raw.get("account_id")
            or raw.get("sub")
            or cred.get("account_id")
            or cred.get("chatgpt_account_id")
            or cred.get("sub")
            or extra.get("account_id")
            or ""
        )
        chatgpt_account_id = str(
            raw.get("chatgpt_account_id")
            or cred.get("chatgpt_account_id")
            or extra.get("chatgpt_account_id")
            or account_id
            or ""
        )
        plan_type = str(raw.get("plan_type") or cred.get("plan_type") or "")
        expires_at = str(
            raw.get("expires_at")
            or raw.get("expired")
            or cred.get("expires_at")
            or ""
        )

        items.append(
            {
                "source": src or source_hint or "import",
                "source_file": source_file,
                "name": name,
                "platform": platform or "unknown",
                "account_type": account_type or ("oauth" if access_token else "key"),
                "email": email,
                "base_url": base_url,
                "api_key": api_key,
                "access_token": access_token,
                "account_id": account_id,
                "chatgpt_account_id": chatgpt_account_id,
                "plan_type": plan_type,
                "expires_at": str(expires_at),
                "extra": {
                    k: v
                    for k, v in {
                        "priority": raw.get("priority"),
                        "concurrency": raw.get("concurrency"),
                        "rate_multiplier": raw.get("rate_multiplier"),
                        "source": extra.get("source"),
                        "source_file": source_file or extra.get("source_file"),
                        # 必须保留真实 refresh_token 字符串，不能写成 bool
                        "refresh_token": str(
                            raw.get("refresh_token")
                            or cred.get("refresh_token")
                            or extra.get("refresh_token")
                            or ""
                        ).strip()
                        or None,
                        "has_refresh_token": bool(
                            raw.get("refresh_token") or cred.get("refresh_token")
                        ),
                        "id_token": str(raw.get("id_token") or cred.get("id_token") or "")[:20]
                        and str(raw.get("id_token") or cred.get("id_token") or ""),
                        "token_endpoint": str(
                            raw.get("token_endpoint")
                            or cred.get("token_endpoint")
                            or "https://auth.x.ai/oauth2/token"
                        ),
                        "auth_kind": raw.get("auth_kind") or cred.get("auth_kind") or "",
                        "client_id": str(
                            raw.get("client_id")
                            or cred.get("client_id")
                            or ""
                        ),
                        "expired": raw.get("expired") or raw.get("expires_at") or "",
                        "last_refresh": raw.get("last_refresh") or "",
                    }.items()
                    if v is not None and v != ""
                },
            }
        )

    # 解开容器
    if isinstance(data, list):
        for x in data:
            if isinstance(x, dict):
                push(x, source_hint or "list")
        return items

    if not isinstance(data, dict):
        return items

    # sub2api
    if isinstance(data.get("accounts"), list):
        for x in data["accounts"]:
            push(x, "sub2api")
        # proxies 若是线路列表也导入
        if isinstance(data.get("proxies"), list):
            for x in data["proxies"]:
                push(x, "sub2api-proxy")
        return items

    for key in ("data", "items", "list", "accounts", "keys", "tokens", "proxies", "pool"):
        if isinstance(data.get(key), list):
            for x in data[key]:
                if isinstance(x, dict):
                    push(x, source_hint or key)
            if items:
                return items

    # 单对象
    push(data, source_hint or "object")
    return items


def import_accounts(
    rows: list[dict[str, Any]],
    batch_id: str = "",
    dedupe: bool = True,
) -> dict[str, Any]:
    if not rows:
        return {"ok": False, "message": "没有可导入的账户", "imported": 0, "skipped": 0}
    batch_id = batch_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    now = _now()
    imported = 0
    skipped = 0
    with _lock:
        conn = connect()
        try:
            for r in rows:
                token = (r.get("access_token") or "").strip()
                key = (r.get("api_key") or "").strip()
                base = (r.get("base_url") or "").strip()
                if not (token or key):
                    skipped += 1
                    continue
                if dedupe:
                    if token:
                        exists = conn.execute(
                            "SELECT id FROM account_pool WHERE access_token=? LIMIT 1",
                            (token,),
                        ).fetchone()
                    else:
                        exists = conn.execute(
                            "SELECT id FROM account_pool WHERE api_key=? AND base_url=? LIMIT 1",
                            (key, base),
                        ).fetchone()
                    if exists:
                        skipped += 1
                        continue
                conn.execute(
                    """
                    INSERT INTO account_pool (
                        source, source_file, batch_id, name, platform, account_type,
                        email, base_url, api_key, access_token, account_id, chatgpt_account_id,
                        plan_type, expires_at, status, last_message, latency_ms,
                        model_used, mode, checked_at, extra_json, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        r.get("source") or "import",
                        r.get("source_file") or "",
                        batch_id,
                        r.get("name") or "",
                        r.get("platform") or "",
                        r.get("account_type") or "",
                        r.get("email") or "",
                        base,
                        key,
                        token,
                        r.get("account_id") or "",
                        r.get("chatgpt_account_id") or "",
                        r.get("plan_type") or "",
                        str(r.get("expires_at") or ""),
                        STATUS_PENDING,
                        "",
                        0,
                        "",
                        "",
                        "",
                        json.dumps(r.get("extra") or {}, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                imported += 1
            conn.commit()
        finally:
            conn.close()
    return {
        "ok": True,
        "message": f"导入完成：新增 {imported}，跳过 {skipped}",
        "imported": imported,
        "skipped": skipped,
        "batch_id": batch_id,
    }


def _account_where(
    status: str = "",
    batch_id: str = "",
    platform: str = "",
    q: str = "",
    statuses: Optional[list[str]] = None,
) -> tuple[str, list[Any]]:
    where = ["1=1"]
    params: list[Any] = []
    if statuses:
        cleaned = [str(s).strip() for s in statuses if str(s).strip()]
        if cleaned:
            where.append(f"status IN ({','.join('?' * len(cleaned))})")
            params.extend(cleaned)
    elif status:
        where.append("status=?")
        params.append(status)
    if batch_id:
        where.append("batch_id=?")
        params.append(batch_id)
    if platform:
        where.append("platform=?")
        params.append(platform)
    if q:
        where.append("(name LIKE ? OR email LIKE ? OR base_url LIKE ? OR source_file LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like, like])
    return " AND ".join(where), params


def list_accounts(
    page: int = 1,
    page_size: int = 50,
    status: str = "",
    batch_id: str = "",
    platform: str = "",
    q: str = "",
    hide_secret: bool = True,
    statuses: Optional[list[str]] = None,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 200))
    wh, params = _account_where(status, batch_id, platform, q, statuses)
    with _lock:
        conn = connect()
        try:
            total = conn.execute(
                f"SELECT COUNT(*) c FROM account_pool WHERE {wh}", params
            ).fetchone()["c"]
            pages = max(1, (total + page_size - 1) // page_size) if total else 1
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = conn.execute(
                f"""
                SELECT * FROM account_pool
                WHERE {wh}
                ORDER BY updated_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
            stats = {
                r["status"]: r["c"]
                for r in conn.execute(
                    "SELECT status, COUNT(*) c FROM account_pool GROUP BY status"
                ).fetchall()
            }
            return {
                "ok": True,
                "total": total,
                "page": page,
                "page_size": page_size,
                "pages": pages,
                "stats": stats,
                "items": [_row_to_dict(r, hide_secret=hide_secret) for r in rows],
            }
        finally:
            conn.close()


def list_account_ids(
    status: str = "",
    batch_id: str = "",
    platform: str = "",
    q: str = "",
    statuses: Optional[list[str]] = None,
    limit: int = 20000,
) -> dict[str, Any]:
    """只返回 id 列表，供跨页全选/勾选可用。"""
    limit = max(1, min(int(limit or 20000), 50000))
    wh, params = _account_where(status, batch_id, platform, q, statuses)
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                f"""
                SELECT id FROM account_pool
                WHERE {wh}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            return {"ok": True, "ids": ids, "count": len(ids)}
        finally:
            conn.close()


def get_accounts_by_ids(ids: list[int], hide_secret: bool = False) -> list[dict[str, Any]]:
    ids = [int(x) for x in ids if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM account_pool WHERE id IN ({q})", ids
            ).fetchall()
            return [_row_to_dict(r, hide_secret=hide_secret) for r in rows]
        finally:
            conn.close()


def fetch_for_check(
    status: str = "pending",
    limit: int = 200,
    batch_id: str = "",
    platform: str = "",
    ids: Optional[list[int]] = None,
) -> list[dict[str, Any]]:
    """取完整密钥用于测活。"""
    limit = max(1, min(int(limit or 200), 2000))
    if ids:
        return get_accounts_by_ids(ids, hide_secret=False)[:limit]
    where = ["1=1"]
    params: list[Any] = []
    if status and status != "all":
        where.append("status=?")
        params.append(status)
    if batch_id:
        where.append("batch_id=?")
        params.append(batch_id)
    if platform:
        where.append("platform=?")
        params.append(platform)
    wh = " AND ".join(where)
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                f"""
                SELECT * FROM account_pool
                WHERE {wh}
                ORDER BY id ASC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            return [_row_to_dict(r, hide_secret=False) for r in rows]
        finally:
            conn.close()


def update_check_result(item_id: int, patch: dict[str, Any]) -> None:
    now = _now()
    with _lock:
        conn = connect()
        try:
            conn.execute(
                """
                UPDATE account_pool SET
                    status=?,
                    last_message=?,
                    latency_ms=?,
                    model_used=?,
                    mode=?,
                    checked_at=?,
                    updated_at=?
                WHERE id=?
                """,
                (
                    str(patch.get("status") or STATUS_UNKNOWN),
                    str(patch.get("last_message") or "")[:500],
                    float(patch.get("latency_ms") or 0),
                    str(patch.get("model_used") or ""),
                    str(patch.get("mode") or ""),
                    now,
                    now,
                    int(item_id),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def bulk_update_results(results: list[dict[str, Any]]) -> int:
    """results: [{id, status, last_message, latency_ms, model_used, mode}]"""
    if not results:
        return 0
    now = _now()
    with _lock:
        conn = connect()
        try:
            conn.executemany(
                """
                UPDATE account_pool SET
                    status=?,
                    last_message=?,
                    latency_ms=?,
                    model_used=?,
                    mode=?,
                    checked_at=?,
                    updated_at=?
                WHERE id=?
                """,
                [
                    (
                        str(r.get("status") or STATUS_UNKNOWN),
                        str(r.get("last_message") or "")[:500],
                        float(r.get("latency_ms") or 0),
                        str(r.get("model_used") or ""),
                        str(r.get("mode") or ""),
                        now,
                        now,
                        int(r["id"]),
                    )
                    for r in results
                    if r.get("id") is not None
                ],
            )
            conn.commit()
            return len(results)
        finally:
            conn.close()


def delete_accounts(
    ids: Optional[list[int]] = None,
    status: str = "",
    batch_id: str = "",
    dead_only: bool = False,
) -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            if ids:
                ids = [int(x) for x in ids if str(x).isdigit() or isinstance(x, int)]
                if not ids:
                    return {"ok": False, "message": "未选择记录", "deleted": 0}
                q = ",".join("?" * len(ids))
                cur = conn.execute(f"DELETE FROM account_pool WHERE id IN ({q})", ids)
            else:
                where = ["1=1"]
                params: list[Any] = []
                if dead_only:
                    # client（CLI 版本头问题）不算死号，不删
                    where.append("status IN ('dead','auth')")
                elif status:
                    where.append("status=?")
                    params.append(status)
                if batch_id:
                    where.append("batch_id=?")
                    params.append(batch_id)
                cur = conn.execute(
                    f"DELETE FROM account_pool WHERE {' AND '.join(where)}", params
                )
            conn.commit()
            return {"ok": True, "message": f"已删除 {cur.rowcount} 条", "deleted": cur.rowcount}
        finally:
            conn.close()


def clear_pool() -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            cur = conn.execute("DELETE FROM account_pool")
            conn.commit()
            return {"ok": True, "message": f"已清空账户池 {cur.rowcount} 条", "deleted": cur.rowcount}
        finally:
            conn.close()


def pool_stats() -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            total = conn.execute("SELECT COUNT(*) c FROM account_pool").fetchone()["c"]
            by_status = {
                r["status"]: r["c"]
                for r in conn.execute(
                    "SELECT status, COUNT(*) c FROM account_pool GROUP BY status"
                ).fetchall()
            }
            by_platform = {
                r["platform"]: r["c"]
                for r in conn.execute(
                    "SELECT platform, COUNT(*) c FROM account_pool GROUP BY platform"
                ).fetchall()
            }
            batches = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT batch_id, COUNT(*) c,
                           SUM(CASE WHEN status='alive' THEN 1 ELSE 0 END) alive
                    FROM account_pool
                    GROUP BY batch_id
                    ORDER BY MAX(id) DESC
                    LIMIT 20
                    """
                ).fetchall()
            ]
            return {
                "ok": True,
                "total": total,
                "by_status": by_status,
                "by_platform": by_platform,
                "batches": batches,
            }
        finally:
            conn.close()


def promote_alive_to_active(
    limit: int = 500,
    ids: Optional[list[int]] = None,
    enable_gateway: bool = True,
) -> dict[str, Any]:
    """把 alive 账户写入活跃库（api_db），可选直接启用 gateway。"""
    import api_db

    if ids:
        rows = get_accounts_by_ids(ids, hide_secret=False)
        rows = [r for r in rows if (r.get("status") == STATUS_ALIVE)]
    else:
        rows = fetch_for_check(status=STATUS_ALIVE, limit=limit)
    if not rows:
        return {"ok": False, "message": "没有 alive 账户可晋升", "promoted": 0}
    promoted = 0
    failed = 0
    live_ids: list[int] = []
    for r in rows:
        base = r.get("base_url") or ""
        # OAuth 用 access_token 当 key
        key = (r.get("access_token") or r.get("api_key") or "").strip()
        if not base or not key:
            failed += 1
            continue
        mode = "openai_chat"
        if (r.get("platform") or "").lower() in {"anthropic", "claude"}:
            mode = "anthropic_messages"
        elif (r.get("platform") or "").lower() in {"xai", "grok"}:
            mode = "xai_chat"
        res = api_db.upsert_proxy(
            {
                "base_url": base,
                "api_key": key,
                "pool": "active",
                "mode": mode,
                "mode_label": {
                    "openai_chat": "OpenAI Chat Completions",
                    "anthropic_messages": "Anthropic Messages",
                    "xai_chat": "xAI/Grok Chat",
                }.get(mode, mode),
                "model_used": r.get("model_used") or "",
                "latency_ms": r.get("latency_ms") or 0,
                "last_status": "pass",
                "last_message": r.get("last_message") or "from account pool",
                "note": f"pool#{r.get('id')} {r.get('email') or r.get('name') or ''}".strip(),
                "gateway_enabled": 1 if enable_gateway else 0,
            },
            pool="active",
        )
        if res.get("ok"):
            promoted += 1
            try:
                if res.get("item") and res["item"].get("id"):
                    live_ids.append(int(res["item"]["id"]))
            except Exception:
                pass
        else:
            failed += 1
    # 确保 gateway_enabled
    if enable_gateway and live_ids:
        try:
            api_db.set_gateway_enabled(live_ids, enabled=True)
        except Exception:
            pass
    return {
        "ok": True,
        "message": f"已晋升 {promoted} 条到活跃库"
        + ("并启用代理池" if enable_gateway else "")
        + (f"，失败 {failed}" if failed else ""),
        "promoted": promoted,
        "failed": failed,
        "live_ids": live_ids,
    }
