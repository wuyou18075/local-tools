#!/usr/bin/env python3
"""
工具箱本地记忆库（SQLite）
类似本机 DB1：key-value + 分类，供静态 HTML 通过启动桥读写。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "toolbox_memory.db"
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(db_path or DEFAULT_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> Path:
    p = Path(db_path or DEFAULT_DB)
    with _lock:
        conn = connect(p)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_cat ON memory(category, updated_at DESC)"
            )
            conn.commit()
        finally:
            conn.close()
    return p


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    # 尝试解析 JSON 值
    raw = d.get("value") or ""
    parsed = None
    if isinstance(raw, str) and raw[:1] in "[{":
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
    d["json"] = parsed
    return d


def get_one(key: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    key = str(key or "").strip()
    if not key:
        return {"ok": False, "message": "缺少 key"}
    with _lock:
        conn = connect(db_path)
        try:
            r = conn.execute("SELECT * FROM memory WHERE key=?", (key,)).fetchone()
            if not r:
                return {"ok": True, "found": False, "key": key, "item": None}
            return {"ok": True, "found": True, "key": key, "item": _row(r)}
        finally:
            conn.close()


def get_many(keys: list[str], db_path: Optional[Path] = None) -> dict[str, Any]:
    keys = [str(k).strip() for k in (keys or []) if str(k).strip()]
    if not keys:
        return {"ok": True, "items": {}}
    with _lock:
        conn = connect(db_path)
        try:
            q = ",".join("?" * len(keys))
            rows = conn.execute(
                f"SELECT * FROM memory WHERE key IN ({q})", keys
            ).fetchall()
            items = {r["key"]: _row(r) for r in rows}
            return {"ok": True, "items": items}
        finally:
            conn.close()


def set_one(
    key: str,
    value: Any = "",
    category: str = "general",
    note: str = "",
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    key = str(key or "").strip()
    if not key:
        return {"ok": False, "message": "缺少 key"}
    if isinstance(value, (dict, list)):
        value_s = json.dumps(value, ensure_ascii=False)
    else:
        value_s = "" if value is None else str(value)
    cat = str(category or "general").strip() or "general"
    note = str(note or "")
    now = _now()
    with _lock:
        conn = connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO memory(key, value, category, note, updated_at)
                VALUES(?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET
                  value=excluded.value,
                  category=excluded.category,
                  note=CASE WHEN excluded.note!='' THEN excluded.note ELSE memory.note END,
                  updated_at=excluded.updated_at
                """,
                (key, value_s, cat, note, now),
            )
            conn.commit()
            r = conn.execute("SELECT * FROM memory WHERE key=?", (key,)).fetchone()
            return {"ok": True, "message": "已保存", "item": _row(r) if r else None}
        finally:
            conn.close()


def set_many(items: list[dict[str, Any]], db_path: Optional[Path] = None) -> dict[str, Any]:
    n = 0
    for it in items or []:
        if not isinstance(it, dict):
            continue
        k = it.get("key")
        if not k:
            continue
        set_one(
            str(k),
            it.get("value", ""),
            str(it.get("category") or "general"),
            str(it.get("note") or ""),
            db_path=db_path,
        )
        n += 1
    return {"ok": True, "message": f"已保存 {n} 条", "count": n}


def list_all(
    category: str = "",
    q: str = "",
    limit: int = 500,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit or 500), 5000))
    where = ["1=1"]
    params: list[Any] = []
    if category:
        where.append("category=?")
        params.append(category)
    if q:
        where.append("(key LIKE ? OR value LIKE ? OR note LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like])
    wh = " AND ".join(where)
    with _lock:
        conn = connect(db_path)
        try:
            total = conn.execute(
                f"SELECT COUNT(*) c FROM memory WHERE {wh}", params
            ).fetchone()["c"]
            rows = conn.execute(
                f"""
                SELECT * FROM memory
                WHERE {wh}
                ORDER BY updated_at DESC, key ASC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            cats = {
                r["category"]: r["c"]
                for r in conn.execute(
                    "SELECT category, COUNT(*) c FROM memory GROUP BY category"
                ).fetchall()
            }
            return {
                "ok": True,
                "total": total,
                "categories": cats,
                "items": [_row(r) for r in rows],
                "db_path": str(Path(db_path or DEFAULT_DB)),
            }
        finally:
            conn.close()


def delete_one(key: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    key = str(key or "").strip()
    if not key:
        return {"ok": False, "message": "缺少 key"}
    with _lock:
        conn = connect(db_path)
        try:
            cur = conn.execute("DELETE FROM memory WHERE key=?", (key,))
            conn.commit()
            return {
                "ok": True,
                "message": "已删除" if cur.rowcount else "记录不存在",
                "deleted": cur.rowcount,
            }
        finally:
            conn.close()


def delete_category(category: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    category = str(category or "").strip()
    if not category:
        return {"ok": False, "message": "缺少 category"}
    with _lock:
        conn = connect(db_path)
        try:
            cur = conn.execute("DELETE FROM memory WHERE category=?", (category,))
            conn.commit()
            return {"ok": True, "message": f"已删除 {cur.rowcount} 条", "deleted": cur.rowcount}
        finally:
            conn.close()


def clear_all(db_path: Optional[Path] = None) -> dict[str, Any]:
    with _lock:
        conn = connect(db_path)
        try:
            cur = conn.execute("DELETE FROM memory")
            conn.commit()
            return {"ok": True, "message": f"已清空 {cur.rowcount} 条", "deleted": cur.rowcount}
        finally:
            conn.close()


def export_all(db_path: Optional[Path] = None) -> dict[str, Any]:
    data = list_all(limit=5000, db_path=db_path)
    return {
        "ok": True,
        "db_path": data.get("db_path"),
        "exported_at": _now(),
        "items": data.get("items") or [],
    }


def import_all(items: list[dict[str, Any]], db_path: Optional[Path] = None) -> dict[str, Any]:
    return set_many(items, db_path=db_path)


def stats(db_path: Optional[Path] = None) -> dict[str, Any]:
    p = Path(db_path or DEFAULT_DB)
    with _lock:
        conn = connect(p)
        try:
            total = conn.execute("SELECT COUNT(*) c FROM memory").fetchone()["c"]
            cats = {
                r["category"]: r["c"]
                for r in conn.execute(
                    "SELECT category, COUNT(*) c FROM memory GROUP BY category"
                ).fetchall()
            }
            return {
                "ok": True,
                "db_path": str(p),
                "total": total,
                "categories": cats,
            }
        finally:
            conn.close()
