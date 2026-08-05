#!/usr/bin/env python3
"""SQLite：活跃库 + 离线库。"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


DB_PATH = Path(__file__).resolve().parent.parent / "data" / "api_live.db"
_lock = threading.Lock()

POOL_ACTIVE = "active"
POOL_OFFLINE = "offline"

MODE_LABELS = {
    "openai_chat": "OpenAI Chat Completions",
    "openai_responses": "OpenAI Responses API",
    "xai_chat": "xAI/Grok Chat",
    "anthropic_messages": "Anthropic Messages",
}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, decl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if name not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db() -> None:
    with _lock:
        conn = connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_proxies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    base_url TEXT NOT NULL,
                    api_key TEXT NOT NULL,
                    pool TEXT NOT NULL DEFAULT 'active',
                    mode TEXT DEFAULT '',
                    mode_label TEXT DEFAULT '',
                    model_used TEXT DEFAULT '',
                    modes_list TEXT DEFAULT '[]',
                    models_count INTEGER DEFAULT 0,
                    models_sample TEXT DEFAULT '',
                    models_list TEXT DEFAULT '[]',
                    working_models TEXT DEFAULT '[]',
                    reply TEXT DEFAULT '',
                    latency_ms REAL DEFAULT 0,
                    last_status TEXT DEFAULT '',
                    last_message TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(base_url, api_key)
                )
                """
            )
            for name, decl in (
                ("pool", "TEXT NOT NULL DEFAULT 'active'"),
                ("modes_list", "TEXT DEFAULT '[]'"),
                ("models_list", "TEXT DEFAULT '[]'"),
                ("working_models", "TEXT DEFAULT '[]'"),
                ("last_status", "TEXT DEFAULT ''"),
                ("last_message", "TEXT DEFAULT ''"),
                ("latency_ms", "REAL DEFAULT 0"),
                ("mode", "TEXT DEFAULT ''"),
                ("mode_label", "TEXT DEFAULT ''"),
                ("model_used", "TEXT DEFAULT ''"),
                ("models_count", "INTEGER DEFAULT 0"),
                ("models_sample", "TEXT DEFAULT ''"),
                ("reply", "TEXT DEFAULT ''"),
                ("note", "TEXT DEFAULT ''"),
                ("name", "TEXT DEFAULT ''"),
                ("gateway_enabled", "INTEGER NOT NULL DEFAULT 1"),
            ):
                _ensure_column(conn, "live_proxies", name, decl)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_live_pool_updated "
                "ON live_proxies(pool, updated_at DESC, id DESC)"
            )
            _ensure_gateway_table(conn)
            conn.commit()
        finally:
            conn.close()


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return k[:2] + "***"
    return k[:4] + "…" + k[-4:]


def _loads_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _row_to_dict(row: sqlite3.Row, hide_key: bool = False) -> dict[str, Any]:
    d = dict(row)
    d["working_models"] = _loads_list(d.get("working_models"))
    d["models_list"] = _loads_list(d.get("models_list"))
    d["modes_list"] = _loads_list(d.get("modes_list"))
    d["api_key_preview"] = _mask_key(d.get("api_key") or "")
    d["pool"] = d.get("pool") or POOL_ACTIVE
    d["default_mode"] = d.get("mode") or ""
    d["default_mode_label"] = d.get("mode_label") or MODE_LABELS.get(d["default_mode"], "")
    d["default_model"] = d.get("model_used") or ""
    d["name"] = (d.get("name") or "").strip()
    if not d["name"]:
        # 兼容：note 里 pool#xx email 或 host 作为显示名
        note = (d.get("note") or "").strip()
        host = ""
        try:
            from urllib.parse import urlparse
            host = urlparse(d.get("base_url") or "").netloc or ""
        except Exception:
            host = ""
        d["name"] = note or host or f"#{d.get('id')}"
    d["display_name"] = d["name"]
    if hide_key:
        d.pop("api_key", None)
    return d


def _normalize_modes(modes: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(modes, list):
        return out
    for m in modes:
        if isinstance(m, dict):
            mid = str(m.get("mode") or m.get("id") or "").strip()
        else:
            mid = str(m or "").strip()
        if mid and mid not in out:
            out.append(mid)
    return out


def _normalize_models(models: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(models, list):
        return out
    for m in models:
        if isinstance(m, dict):
            mid = str(m.get("model") or m.get("id") or m.get("name") or "").strip()
        else:
            mid = str(m or "").strip()
        if mid and mid not in out:
            out.append(mid)
    return out


def upsert_proxy(item: dict[str, Any], pool: str = POOL_ACTIVE) -> dict[str, Any]:
    """加入/更新代理。pool=active|offline。同一 base_url+api_key 唯一。"""
    base_url = str(item.get("base_url") or item.get("url") or "").strip().rstrip("/")
    api_key = str(item.get("api_key") or item.get("key") or "").strip()
    if not base_url or not api_key:
        return {"ok": False, "message": "缺少 base_url 或 api_key"}

    pool = (pool or item.get("pool") or POOL_ACTIVE).strip().lower()
    if pool not in {POOL_ACTIVE, POOL_OFFLINE}:
        pool = POOL_ACTIVE

    mode = str(item.get("mode") or item.get("default_mode") or "")
    mode_label = str(
        item.get("mode_label")
        or item.get("default_mode_label")
        or MODE_LABELS.get(mode, "")
    )
    model_used = str(item.get("model_used") or item.get("default_model") or item.get("model") or "")

    modes_list = _normalize_modes(item.get("modes_list") or item.get("supported_modes"))
    if mode and mode not in modes_list and pool == POOL_ACTIVE:
        modes_list = [mode] + modes_list

    models_list = _normalize_models(item.get("models_list"))
    if not models_list:
        models_list = _normalize_models(item.get("working_models"))
    models_count = int(item.get("models_count") or 0) or len(models_list)
    models_sample = str(item.get("models_sample") or "")
    if models_list and not models_sample:
        models_sample = ", ".join(models_list[:12]) + (
            f" …(+{len(models_list)-12})" if len(models_list) > 12 else ""
        )

    working = item.get("working_models") or []
    if not isinstance(working, list):
        working = []

    reply = str(item.get("reply") or "")[:500]
    latency_ms = float(
        item.get("chat_latency_ms")
        if item.get("chat_latency_ms") is not None
        else (item.get("latency_ms") or 0)
    )
    last_status = str(item.get("last_status") or item.get("status") or pool)
    last_message = str(item.get("last_message") or item.get("message") or "")[:500]
    note = str(item.get("note") or "")
    name = str(item.get("name") or item.get("title") or item.get("label") or "").strip()
    now = _now()

    # 是否显式传入列表（避免空列表覆盖）
    has_modes = "modes_list" in item or "supported_modes" in item
    has_models = "models_list" in item
    has_working = "working_models" in item

    with _lock:
        conn = connect()
        try:
            conn.execute(
                """
                INSERT INTO live_proxies (
                    base_url, api_key, pool, mode, mode_label, model_used,
                    modes_list, models_count, models_sample, models_list, working_models,
                    reply, latency_ms, last_status, last_message, note, name, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(base_url, api_key) DO UPDATE SET
                    pool=excluded.pool,
                    mode=CASE WHEN excluded.mode != '' THEN excluded.mode ELSE live_proxies.mode END,
                    mode_label=CASE WHEN excluded.mode_label != '' THEN excluded.mode_label ELSE live_proxies.mode_label END,
                    model_used=CASE WHEN excluded.model_used != '' THEN excluded.model_used ELSE live_proxies.model_used END,
                    modes_list=CASE
                        WHEN excluded.modes_list != '[]' AND excluded.modes_list != '' THEN excluded.modes_list
                        ELSE live_proxies.modes_list
                    END,
                    models_count=CASE WHEN excluded.models_count > 0 THEN excluded.models_count ELSE live_proxies.models_count END,
                    models_sample=CASE WHEN excluded.models_sample != '' THEN excluded.models_sample ELSE live_proxies.models_sample END,
                    models_list=CASE
                        WHEN excluded.models_list != '[]' AND excluded.models_list != '' THEN excluded.models_list
                        ELSE live_proxies.models_list
                    END,
                    working_models=CASE
                        WHEN excluded.working_models != '[]' AND excluded.working_models != '' THEN excluded.working_models
                        ELSE live_proxies.working_models
                    END,
                    reply=CASE WHEN excluded.reply != '' THEN excluded.reply ELSE live_proxies.reply END,
                    latency_ms=CASE WHEN excluded.latency_ms > 0 THEN excluded.latency_ms ELSE live_proxies.latency_ms END,
                    last_status=excluded.last_status,
                    last_message=excluded.last_message,
                    note=CASE WHEN excluded.note != '' THEN excluded.note ELSE live_proxies.note END,
                    name=CASE WHEN excluded.name != '' THEN excluded.name ELSE live_proxies.name END,
                    updated_at=excluded.updated_at
                """,
                (
                    base_url,
                    api_key,
                    pool,
                    mode,
                    mode_label,
                    model_used,
                    json.dumps(modes_list if has_modes or modes_list else [], ensure_ascii=False),
                    models_count,
                    models_sample,
                    json.dumps(models_list if has_models or models_list else [], ensure_ascii=False),
                    json.dumps(working if has_working or working else [], ensure_ascii=False),
                    reply,
                    latency_ms,
                    last_status,
                    last_message,
                    note,
                    name,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM live_proxies WHERE base_url=? AND api_key=?",
                (base_url, api_key),
            ).fetchone()
            label = "活跃库" if pool == POOL_ACTIVE else "离线库"
            return {
                "ok": True,
                "message": f"已加入{label}",
                "item": _row_to_dict(row) if row else None,
            }
        finally:
            conn.close()


# 兼容旧名
def add_live_proxy(item: dict[str, Any]) -> dict[str, Any]:
    pool = str(item.get("pool") or POOL_ACTIVE)
    return upsert_proxy(item, pool=pool)


def list_live_proxies(
    limit: int = 200,
    hide_key: bool = False,
    page: Optional[int] = None,
    page_size: Optional[int] = None,
    pool: Optional[str] = None,
) -> dict[str, Any]:
    pool_f = (pool or "").strip().lower() or None
    if pool_f and pool_f not in {POOL_ACTIVE, POOL_OFFLINE, "all"}:
        pool_f = POOL_ACTIVE
    if pool_f == "all":
        pool_f = None

    with _lock:
        conn = connect()
        try:
            if pool_f:
                total = conn.execute(
                    "SELECT COUNT(*) AS c FROM live_proxies WHERE pool=?", (pool_f,)
                ).fetchone()["c"]
            else:
                total = conn.execute("SELECT COUNT(*) AS c FROM live_proxies").fetchone()["c"]

            active_n = conn.execute(
                "SELECT COUNT(*) AS c FROM live_proxies WHERE pool=?", (POOL_ACTIVE,)
            ).fetchone()["c"]
            offline_n = conn.execute(
                "SELECT COUNT(*) AS c FROM live_proxies WHERE pool=?", (POOL_OFFLINE,)
            ).fetchone()["c"]

            where = "WHERE pool=?" if pool_f else ""
            params_base: list[Any] = [pool_f] if pool_f else []

            if page is not None or page_size is not None:
                ps = max(1, min(int(page_size or 20), 100))
                pg = max(1, int(page or 1))
                pages = max(1, (total + ps - 1) // ps) if total else 1
                if pg > pages:
                    pg = pages
                offset = (pg - 1) * ps
                sql = f"""
                    SELECT * FROM live_proxies
                    {where}
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ? OFFSET ?
                """
                rows = conn.execute(sql, (*params_base, ps, offset)).fetchall()
                items = [_row_to_dict(r, hide_key=hide_key) for r in rows]
                return {
                    "ok": True,
                    "total": total,
                    "active_total": active_n,
                    "offline_total": offline_n,
                    "pool": pool_f or "all",
                    "page": pg,
                    "page_size": ps,
                    "pages": pages,
                    "items": items,
                }

            lim = max(1, min(int(limit or 200), 1000))
            sql = f"""
                SELECT * FROM live_proxies
                {where}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
            """
            rows = conn.execute(sql, (*params_base, lim)).fetchall()
            items = [_row_to_dict(r, hide_key=hide_key) for r in rows]
            return {
                "ok": True,
                "total": total,
                "active_total": active_n,
                "offline_total": offline_n,
                "pool": pool_f or "all",
                "items": items,
            }
        finally:
            conn.close()


def list_live_ids(
    pool: Optional[str] = None,
    usable_only: bool = False,
    statuses: Optional[list[str]] = None,
    limit: int = 20000,
) -> dict[str, Any]:
    """
    返回 live_proxies id 列表。
    usable_only=True 时：活跃(pass/空) + 无额度(no_quota)
    statuses: 显式状态列表（优先于 usable_only）
    """
    limit = max(1, min(int(limit or 20000), 50000))
    pool_f = (pool or "").strip().lower() or None
    if pool_f and pool_f not in {POOL_ACTIVE, POOL_OFFLINE, "all"}:
        pool_f = POOL_ACTIVE
    if pool_f == "all":
        pool_f = None

    where = ["1=1"]
    params: list[Any] = []
    if pool_f:
        where.append("pool=?")
        params.append(pool_f)
    cleaned_statuses = [str(s).strip() for s in (statuses or []) if str(s).strip()]
    if cleaned_statuses:
        where.append(f"last_status IN ({','.join('?' * len(cleaned_statuses))})")
        params.extend(cleaned_statuses)
    elif usable_only:
        # 活跃 + 无额度都算可用候选
        where.append(
            "(last_status='pass' OR last_status='no_quota' OR last_status='' OR last_status IS NULL)"
        )
    wh = " AND ".join(where)
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                f"""
                SELECT id FROM live_proxies
                WHERE {wh}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            return {"ok": True, "ids": ids, "count": len(ids), "pool": pool_f or "all"}
        finally:
            conn.close()


def get_live_proxy(item_id: int, hide_key: bool = False) -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            return {"ok": True, "item": _row_to_dict(row, hide_key=hide_key)}
        finally:
            conn.close()


def set_pool(item_id: int, pool: str) -> dict[str, Any]:
    pool = (pool or "").strip().lower()
    if pool not in {POOL_ACTIVE, POOL_OFFLINE}:
        return {"ok": False, "message": "pool 必须是 active 或 offline"}
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT id FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            now = _now()
            conn.execute(
                "UPDATE live_proxies SET pool=?, updated_at=? WHERE id=?",
                (pool, now, int(item_id)),
            )
            conn.commit()
            full = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            label = "活跃库" if pool == POOL_ACTIVE else "离线库"
            return {
                "ok": True,
                "message": f"已迁移到{label}",
                "item": _row_to_dict(full) if full else None,
            }
        finally:
            conn.close()


def migrate_many(ids: list[int], pool: str) -> dict[str, Any]:
    pool = (pool or "").strip().lower()
    if pool not in {POOL_ACTIVE, POOL_OFFLINE}:
        return {"ok": False, "message": "pool 必须是 active 或 offline"}
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择记录"}
    now = _now()
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE live_proxies SET pool=?, updated_at=? WHERE id IN ({q})",
                (pool, now, *ids),
            )
            conn.commit()
            label = "活跃库" if pool == POOL_ACTIVE else "离线库"
            return {"ok": True, "message": f"已迁移 {cur.rowcount} 条到{label}", "count": cur.rowcount}
        finally:
            conn.close()


def update_default_model(item_id: int, model: str) -> dict[str, Any]:
    model = str(model or "").strip()
    if not model:
        return {"ok": False, "message": "模型名不能为空"}
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT id FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            now = _now()
            conn.execute(
                "UPDATE live_proxies SET model_used=?, updated_at=? WHERE id=?",
                (model, now, int(item_id)),
            )
            conn.commit()
            full = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            return {
                "ok": True,
                "message": f"已设默认模型: {model}",
                "item": _row_to_dict(full) if full else None,
            }
        finally:
            conn.close()


def update_default_mode(item_id: int, mode: str) -> dict[str, Any]:
    mode = str(mode or "").strip()
    if not mode:
        return {"ok": False, "message": "协议不能为空"}
    label = MODE_LABELS.get(mode, mode)
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            modes = _loads_list(row["modes_list"] if "modes_list" in row.keys() else "[]")
            if mode not in modes:
                modes = [mode] + [m for m in modes if m != mode]
            now = _now()
            conn.execute(
                """
                UPDATE live_proxies
                SET mode=?, mode_label=?, modes_list=?, updated_at=?
                WHERE id=?
                """,
                (mode, label, json.dumps(modes, ensure_ascii=False), now, int(item_id)),
            )
            conn.commit()
            full = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            return {
                "ok": True,
                "message": f"已设默认协议: {label}",
                "item": _row_to_dict(full) if full else None,
            }
        finally:
            conn.close()


def update_models_list(
    item_id: int,
    models: list[str],
    default_model: str = "",
) -> dict[str, Any]:
    models = _normalize_models(models)
    sample = ", ".join(models[:12]) + (
        f" …(+{len(models)-12})" if len(models) > 12 else ""
    )
    default_model = str(default_model or "").strip()
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            now = _now()
            cur_default = (row["model_used"] or "").strip()
            new_default = default_model or cur_default
            if new_default and models and new_default not in models and not default_model:
                new_default = cur_default
            conn.execute(
                """
                UPDATE live_proxies
                SET models_list=?, models_count=?, models_sample=?,
                    model_used=CASE WHEN ? != '' THEN ? ELSE model_used END,
                    updated_at=?
                WHERE id=?
                """,
                (
                    json.dumps(models, ensure_ascii=False),
                    len(models),
                    sample,
                    new_default,
                    new_default,
                    now,
                    int(item_id),
                ),
            )
            conn.commit()
            full = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            return {
                "ok": True,
                "message": f"已保存 {len(models)} 个模型",
                "item": _row_to_dict(full) if full else None,
                "models": models,
            }
        finally:
            conn.close()


def update_modes_list(
    item_id: int,
    modes: list[str],
    default_mode: str = "",
) -> dict[str, Any]:
    modes = _normalize_modes(modes)
    default_mode = str(default_mode or "").strip()
    with _lock:
        conn = connect()
        try:
            row = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            if not row:
                return {"ok": False, "message": "记录不存在"}
            now = _now()
            cur = (row["mode"] or "").strip()
            new_mode = default_mode or cur
            if new_mode and modes and new_mode not in modes and not default_mode:
                new_mode = cur if cur in modes or not modes else modes[0]
            if not new_mode and modes:
                new_mode = modes[0]
            label = MODE_LABELS.get(new_mode, new_mode)
            conn.execute(
                """
                UPDATE live_proxies
                SET modes_list=?, mode=?, mode_label=?, updated_at=?
                WHERE id=?
                """,
                (
                    json.dumps(modes, ensure_ascii=False),
                    new_mode,
                    label,
                    now,
                    int(item_id),
                ),
            )
            conn.commit()
            full = conn.execute(
                "SELECT * FROM live_proxies WHERE id=?", (int(item_id),)
            ).fetchone()
            return {
                "ok": True,
                "message": f"已保存 {len(modes)} 种协议",
                "item": _row_to_dict(full) if full else None,
                "modes": modes,
            }
        finally:
            conn.close()


def delete_live_proxy(item_id: int) -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            cur = conn.execute("DELETE FROM live_proxies WHERE id=?", (int(item_id),))
            conn.commit()
            if cur.rowcount <= 0:
                return {"ok": False, "message": "记录不存在"}
            return {"ok": True, "message": "已删除", "deleted": cur.rowcount}
        finally:
            conn.close()


def delete_live_proxies(ids: list[int]) -> dict[str, Any]:
    """批量删除入库记录。"""
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择记录", "deleted": 0}
    # 去重
    ids = list(dict.fromkeys(ids))
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(f"DELETE FROM live_proxies WHERE id IN ({q})", ids)
            conn.commit()
            return {
                "ok": True,
                "message": f"已删除 {cur.rowcount} 条",
                "deleted": cur.rowcount,
            }
        finally:
            conn.close()


def clear_live_proxies(pool: Optional[str] = None) -> dict[str, Any]:
    pool_f = (pool or "").strip().lower() or None
    with _lock:
        conn = connect()
        try:
            if pool_f in {POOL_ACTIVE, POOL_OFFLINE}:
                cur = conn.execute("DELETE FROM live_proxies WHERE pool=?", (pool_f,))
            else:
                cur = conn.execute("DELETE FROM live_proxies")
            conn.commit()
            return {"ok": True, "message": f"已清空 {cur.rowcount} 条"}
        finally:
            conn.close()


def get_stats() -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            total = conn.execute("SELECT COUNT(*) AS c FROM live_proxies").fetchone()["c"]
            active_n = conn.execute(
                "SELECT COUNT(*) AS c FROM live_proxies WHERE pool=?", (POOL_ACTIVE,)
            ).fetchone()["c"]
            offline_n = conn.execute(
                "SELECT COUNT(*) AS c FROM live_proxies WHERE pool=?", (POOL_OFFLINE,)
            ).fetchone()["c"]
            return {
                "ok": True,
                "total": total,
                "active_total": active_n,
                "offline_total": offline_n,
                "db_path": str(DB_PATH),
            }
        finally:
            conn.close()


def _ensure_gateway_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gateway_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    # 默认配置
    defaults = {
        "local_key": "sk-local-proxy",
        "enabled_ids": "[]",  # 空=全部活跃库
        "strategy": "latency",  # latency | round_robin
        "rr_index": "0",
        "timeout": "120",
    }
    for k, v in defaults.items():
        row = conn.execute(
            "SELECT value FROM gateway_config WHERE key=?", (k,)
        ).fetchone()
        if not row:
            conn.execute(
                "INSERT INTO gateway_config(key, value) VALUES (?, ?)", (k, v)
            )


def gateway_get_config() -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            _ensure_gateway_table(conn)
            rows = conn.execute("SELECT key, value FROM gateway_config").fetchall()
            cfg = {r["key"]: r["value"] for r in rows}
            try:
                enabled_ids = json.loads(cfg.get("enabled_ids") or "[]")
            except Exception:
                enabled_ids = []
            if not isinstance(enabled_ids, list):
                enabled_ids = []
            enabled_ids = [int(x) for x in enabled_ids if str(x).isdigit() or isinstance(x, int)]
            return {
                "ok": True,
                "local_key": cfg.get("local_key") or "sk-local-proxy",
                "enabled_ids": enabled_ids,
                "strategy": cfg.get("strategy") or "latency",
                "timeout": float(cfg.get("timeout") or 120),
            }
        finally:
            conn.close()


def gateway_set_config(patch: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        conn = connect()
        try:
            _ensure_gateway_table(conn)
            if "local_key" in patch and patch["local_key"] is not None:
                key = str(patch["local_key"]).strip() or "sk-local-proxy"
                conn.execute(
                    "INSERT INTO gateway_config(key,value) VALUES('local_key',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key,),
                )
            if "enabled_ids" in patch:
                ids = patch.get("enabled_ids") or []
                if not isinstance(ids, list):
                    ids = []
                ids = [int(x) for x in ids if str(x).isdigit() or isinstance(x, int)]
                conn.execute(
                    "INSERT INTO gateway_config(key,value) VALUES('enabled_ids',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps(ids),),
                )
            if "strategy" in patch and patch["strategy"] in {"latency", "round_robin"}:
                conn.execute(
                    "INSERT INTO gateway_config(key,value) VALUES('strategy',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(patch["strategy"]),),
                )
            if "timeout" in patch and patch["timeout"] is not None:
                t = max(10, min(float(patch["timeout"]), 300))
                conn.execute(
                    "INSERT INTO gateway_config(key,value) VALUES('timeout',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(t),),
                )
            conn.commit()
        finally:
            conn.close()
    return gateway_get_config()


def gateway_next_rr_index(n: int) -> int:
    if n <= 0:
        return 0
    with _lock:
        conn = connect()
        try:
            _ensure_gateway_table(conn)
            row = conn.execute(
                "SELECT value FROM gateway_config WHERE key='rr_index'"
            ).fetchone()
            cur = int(row["value"]) if row and str(row["value"]).isdigit() else 0
            nxt = (cur + 1) % n
            conn.execute(
                "INSERT INTO gateway_config(key,value) VALUES('rr_index',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(nxt),),
            )
            conn.commit()
            return cur % n
        finally:
            conn.close()


def set_gateway_enabled(ids: list[int], enabled: bool = True) -> dict[str, Any]:
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择记录"}
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE live_proxies SET gateway_enabled=? WHERE id IN ({q})",
                (1 if enabled else 0, *ids),
            )
            conn.commit()
            return {
                "ok": True,
                "message": f"已{'启用' if enabled else '取消'} {cur.rowcount} 条代理线路",
                "count": cur.rowcount,
            }
        finally:
            conn.close()


def list_gateway_upstreams(
    prefer_mode: str = "",
    only_enabled: bool = True,
) -> list[dict[str, Any]]:
    """返回可用于网关转发的活跃库线路（含完整 key）。"""
    cfg = gateway_get_config()
    enabled_ids = set(cfg.get("enabled_ids") or [])
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM live_proxies
                WHERE pool=?
                ORDER BY
                  CASE WHEN latency_ms IS NULL OR latency_ms <= 0 THEN 999999 ELSE latency_ms END ASC,
                  id ASC
                """,
                (POOL_ACTIVE,),
            ).fetchall()
            items = [_row_to_dict(r, hide_key=False) for r in rows]
        finally:
            conn.close()

    out: list[dict[str, Any]] = []
    for it in items:
        if only_enabled:
            # enabled_ids 非空时：只走列表里的；为空时：走 gateway_enabled=1 的
            if enabled_ids:
                if int(it.get("id") or 0) not in enabled_ids:
                    continue
            else:
                if int(it.get("gateway_enabled") or 1) != 1:
                    continue
        # 协议匹配加权：prefer_mode 在 modes_list 或 mode 中优先
        modes = it.get("modes_list") or []
        mode = it.get("mode") or ""
        if prefer_mode:
            if prefer_mode in modes or mode == prefer_mode:
                it["_match"] = 0
            elif not modes and not mode:
                it["_match"] = 1  # 未知协议，仍可试
            else:
                it["_match"] = 2  # 不匹配，放后面
        else:
            it["_match"] = 0
        out.append(it)

    out.sort(
        key=lambda x: (
            x.get("_match", 0),
            x.get("latency_ms") if x.get("latency_ms") and x.get("latency_ms") > 0 else 999999,
            x.get("id") or 0,
        )
    )
    return out
