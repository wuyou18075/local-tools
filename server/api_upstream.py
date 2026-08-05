#!/usr/bin/env python3
"""上游缓存表 / 上游路由表（解析后的 base_url+key 看板）。"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "api_live.db"
_lock = threading.Lock()

TABLE_CACHE = "upstream_cache"
TABLE_ROUTE = "upstream_route"
VALID_TABLES = {TABLE_CACHE, TABLE_ROUTE}

SORT_FIELDS = {
    "updated_at": "updated_at",
    "created_at": "created_at",
    "base_url": "base_url",
    "id": "id",
    "group": "group_name",
    "group_name": "group_name",
    "protocol": "protocol",
}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return k[:2] + "***"
    return k[:4] + "…" + k[-4:]


def _table(name: str) -> str:
    t = (name or "").strip()
    if t in {"cache", "upstream_cache"}:
        return TABLE_CACHE
    if t in {"route", "upstream_route", "router"}:
        return TABLE_ROUTE
    if t in VALID_TABLES:
        return t
    raise ValueError(f"unknown table: {name}")


def init_upstream_db() -> None:
    with _lock:
        conn = connect()
        try:
            for table in (TABLE_CACHE, TABLE_ROUTE):
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {table} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        base_url TEXT NOT NULL,
                        api_key TEXT NOT NULL,
                        protocol TEXT DEFAULT 'auto',
                        group_name TEXT DEFAULT '',
                        note TEXT DEFAULT '',
                        source TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(base_url, api_key)
                    )
                    """
                )
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{table}_updated "
                    f"ON {table}(updated_at DESC, id DESC)"
                )
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{table}_group "
                    f"ON {table}(group_name)"
                )
                # probe status fields
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for name, decl in (
                    ("last_status", "TEXT DEFAULT ''"),
                    ("last_message", "TEXT DEFAULT ''"),
                    ("last_latency_ms", "REAL DEFAULT 0"),
                    ("reach_ok", "INTEGER DEFAULT 0"),
                    ("key_ok", "INTEGER DEFAULT 0"),
                ):
                    if name not in cols:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            conn.commit()
        finally:
            conn.close()


def _row(row: sqlite3.Row, hide_key: bool = False) -> dict[str, Any]:
    d = dict(row)
    d["api_key_preview"] = _mask_key(d.get("api_key") or "")
    d["group"] = d.get("group_name") or ""
    if hide_key:
        d.pop("api_key", None)
    return d


def stats(table: str) -> dict[str, Any]:
    t = _table(table)
    with _lock:
        conn = connect()
        try:
            total = conn.execute(f"SELECT COUNT(*) AS c FROM {t}").fetchone()["c"]
            groups = conn.execute(
                f"""
                SELECT COALESCE(NULLIF(group_name,''),'(未分组)') AS g, COUNT(*) AS c
                FROM {t}
                GROUP BY COALESCE(NULLIF(group_name,''),'(未分组)')
                ORDER BY c DESC, g ASC
                LIMIT 50
                """
            ).fetchall()
            return {
                "ok": True,
                "table": t,
                "total": total,
                "groups": [{"name": r["g"], "count": r["c"]} for r in groups],
            }
        finally:
            conn.close()


def list_items(
    table: str,
    *,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    group: str = "",
    protocol: str = "",
    sort: str = "updated_at",
    order: str = "desc",
    hide_key: bool = False,
) -> dict[str, Any]:
    t = _table(table)
    ps = max(1, min(int(page_size or 20), 200))
    pg = max(1, int(page or 1))
    sort_col = SORT_FIELDS.get((sort or "updated_at").strip().lower(), "updated_at")
    ord_sql = "ASC" if str(order or "").lower() in {"asc", "1", "up"} else "DESC"

    where = ["1=1"]
    params: list[Any] = []
    g = (group or "").strip()
    if g:
        if g in {"(未分组)", "未分组", "__empty__"}:
            where.append("(group_name IS NULL OR group_name='')")
        else:
            where.append("group_name=?")
            params.append(g)
    p = (protocol or "").strip().lower()
    if p and p not in {"all", "*"}:
        where.append("LOWER(protocol)=?")
        params.append(p)
    qq = (q or "").strip()
    if qq:
        where.append(
            "(base_url LIKE ? OR api_key LIKE ? OR note LIKE ? OR group_name LIKE ? OR protocol LIKE ?)"
        )
        like = f"%{qq}%"
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(where)
    with _lock:
        conn = connect()
        try:
            total = conn.execute(
                f"SELECT COUNT(*) AS c FROM {t} WHERE {where_sql}", params
            ).fetchone()["c"]
            pages = max(1, (total + ps - 1) // ps) if total else 1
            if pg > pages:
                pg = pages
            offset = (pg - 1) * ps
            rows = conn.execute(
                f"""
                SELECT * FROM {t}
                WHERE {where_sql}
                ORDER BY {sort_col} {ord_sql}, id {ord_sql}
                LIMIT ? OFFSET ?
                """,
                (*params, ps, offset),
            ).fetchall()
            items = [_row(r, hide_key=hide_key) for r in rows]
            return {
                "ok": True,
                "table": t,
                "total": total,
                "page": pg,
                "page_size": ps,
                "pages": pages,
                "sort": sort_col,
                "order": ord_sql.lower(),
                "items": items,
            }
        finally:
            conn.close()


def add_many(
    table: str,
    items: list[dict[str, Any]],
    *,
    source: str = "",
    group_name: str = "",
    note: str = "",
) -> dict[str, Any]:
    t = _table(table)
    if not isinstance(items, list) or not items:
        return {"ok": False, "message": "items 为空", "added": 0, "updated": 0}
    now = _now()
    added = 0
    updated = 0
    skipped = 0
    with _lock:
        conn = connect()
        try:
            for it in items:
                if not isinstance(it, dict):
                    skipped += 1
                    continue
                base_url = str(it.get("base_url") or it.get("url") or "").strip().rstrip("/")
                api_key = str(it.get("api_key") or it.get("key") or "").strip()
                if not base_url or not api_key:
                    skipped += 1
                    continue
                protocol = str(it.get("protocol") or it.get("proto") or "auto").strip() or "auto"
                g = str(it.get("group_name") or it.get("group") or group_name or "").strip()
                n = str(it.get("note") or note or "").strip()
                src = str(it.get("source") or source or "").strip()
                cur = conn.execute(
                    f"SELECT id FROM {t} WHERE base_url=? AND api_key=?",
                    (base_url, api_key),
                ).fetchone()
                if cur:
                    conn.execute(
                        f"""
                        UPDATE {t}
                        SET protocol=?, group_name=COALESCE(NULLIF(?,''), group_name),
                            note=COALESCE(NULLIF(?,''), note),
                            source=COALESCE(NULLIF(?,''), source),
                            updated_at=?
                        WHERE id=?
                        """,
                        (protocol, g, n, src, now, cur["id"]),
                    )
                    updated += 1
                else:
                    conn.execute(
                        f"""
                        INSERT INTO {t}
                        (base_url, api_key, protocol, group_name, note, source, created_at, updated_at)
                        VALUES (?,?,?,?,?,?,?,?)
                        """,
                        (base_url, api_key, protocol, g, n, src, now, now),
                    )
                    added += 1
            conn.commit()
            return {
                "ok": True,
                "table": t,
                "added": added,
                "updated": updated,
                "skipped": skipped,
                "message": f"新增 {added} · 更新 {updated} · 跳过 {skipped}",
            }
        finally:
            conn.close()


def delete_many(table: str, ids: list[int]) -> dict[str, Any]:
    t = _table(table)
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择 id", "deleted": 0}
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(f"DELETE FROM {t} WHERE id IN ({q})", ids)
            conn.commit()
            return {"ok": True, "table": t, "deleted": cur.rowcount, "message": f"已删除 {cur.rowcount}"}
        finally:
            conn.close()


def set_note(table: str, ids: list[int], note: str) -> dict[str, Any]:
    t = _table(table)
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择 id", "updated": 0}
    now = _now()
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE {t} SET note=?, updated_at=? WHERE id IN ({q})",
                (str(note or ""), now, *ids),
            )
            conn.commit()
            return {"ok": True, "updated": cur.rowcount, "message": f"已更新备注 {cur.rowcount}"}
        finally:
            conn.close()


def set_group(table: str, ids: list[int], group_name: str) -> dict[str, Any]:
    t = _table(table)
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择 id", "updated": 0}
    now = _now()
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE {t} SET group_name=?, updated_at=? WHERE id IN ({q})",
                (str(group_name or "").strip(), now, *ids),
            )
            conn.commit()
            return {
                "ok": True,
                "updated": cur.rowcount,
                "message": f"已设置分组 {cur.rowcount}",
            }
        finally:
            conn.close()


def migrate(
    from_table: str,
    to_table: str,
    ids: list[int],
    *,
    delete_source: bool = True,
) -> dict[str, Any]:
    """缓存 ↔ 路由 迁移。"""
    src = _table(from_table)
    dst = _table(to_table)
    if src == dst:
        return {"ok": False, "message": "源表与目标表相同"}
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": False, "message": "未选择 id", "moved": 0}
    now = _now()
    moved = 0
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            rows = conn.execute(f"SELECT * FROM {src} WHERE id IN ({q})", ids).fetchall()
            for r in rows:
                d = dict(r)
                cur = conn.execute(
                    f"SELECT id FROM {dst} WHERE base_url=? AND api_key=?",
                    (d["base_url"], d["api_key"]),
                ).fetchone()
                if cur:
                    conn.execute(
                        f"""
                        UPDATE {dst}
                        SET protocol=?, group_name=?, note=?, source=?, updated_at=?
                        WHERE id=?
                        """,
                        (
                            d.get("protocol") or "auto",
                            d.get("group_name") or "",
                            d.get("note") or "",
                            d.get("source") or src,
                            now,
                            cur["id"],
                        ),
                    )
                else:
                    conn.execute(
                        f"""
                        INSERT INTO {dst}
                        (base_url, api_key, protocol, group_name, note, source, created_at, updated_at)
                        VALUES (?,?,?,?,?,?,?,?)
                        """,
                        (
                            d["base_url"],
                            d["api_key"],
                            d.get("protocol") or "auto",
                            d.get("group_name") or "",
                            d.get("note") or "",
                            d.get("source") or src,
                            d.get("created_at") or now,
                            now,
                        ),
                    )
                moved += 1
                if delete_source:
                    conn.execute(f"DELETE FROM {src} WHERE id=?", (d["id"],))
            conn.commit()
            label = "迁移到路由表" if dst == TABLE_ROUTE else "退回缓存表"
            return {
                "ok": True,
                "from": src,
                "to": dst,
                "moved": moved,
                "message": f"{label} {moved} 条",
            }
        finally:
            conn.close()


def groups(table: str) -> dict[str, Any]:
    t = _table(table)
    with _lock:
        conn = connect()
        try:
            rows = conn.execute(
                f"""
                SELECT DISTINCT group_name AS g FROM {t}
                WHERE group_name IS NOT NULL AND group_name!=''
                ORDER BY group_name ASC
                LIMIT 200
                """
            ).fetchall()
            return {"ok": True, "groups": [r["g"] for r in rows]}
        finally:
            conn.close()


def get_by_ids(table: str, ids: list[int], hide_key: bool = False) -> dict[str, Any]:
    t = _table(table)
    ids = [int(x) for x in (ids or []) if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return {"ok": True, "items": []}
    with _lock:
        conn = connect()
        try:
            q = ",".join("?" * len(ids))
            rows = conn.execute(
                f"SELECT * FROM {t} WHERE id IN ({q})", ids
            ).fetchall()
            return {"ok": True, "items": [_row(r, hide_key=hide_key) for r in rows]}
        finally:
            conn.close()


def update_probe_result(
    table: str,
    item_id: int,
    *,
    last_status: str = "",
    last_message: str = "",
    last_latency_ms: float = 0,
    reach_ok: int = 0,
    key_ok: int = 0,
) -> None:
    t = _table(table)
    now = _now()
    with _lock:
        conn = connect()
        try:
            conn.execute(
                f"""
                UPDATE {t}
                SET last_status=?, last_message=?, last_latency_ms=?,
                    reach_ok=?, key_ok=?, updated_at=?
                WHERE id=?
                """,
                (
                    str(last_status or "")[:64],
                    str(last_message or "")[:500],
                    float(last_latency_ms or 0),
                    int(reach_ok),
                    int(key_ok),
                    now,
                    int(item_id),
                ),
            )
            conn.commit()
        finally:
            conn.close()

