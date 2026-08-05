#!/usr/bin/env python3
"""
把本系统「活跃库」线路同步为 CC Switch 的 Claude provider。

CC Switch 库路径（本机实测）:
  %USERPROFILE%\\.cc-switch\\cc-switch.db

写入策略：
- 只增改我们自己打标的 provider（meta.source = api-live）
- 默认不切换 is_current（避免抢当前配置）
- 写入前自动备份 cc-switch.db
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse


SOURCE_TAG = "api-live"


def _db_candidates() -> list[Path]:
    home = Path.home()
    userprofile = Path(os.environ.get("USERPROFILE") or str(home))
    appdata = Path(os.environ.get("APPDATA") or (userprofile / "AppData" / "Roaming"))
    local = Path(os.environ.get("LOCALAPPDATA") or (userprofile / "AppData" / "Local"))
    return [
        userprofile / ".cc-switch" / "cc-switch.db",
        home / ".cc-switch" / "cc-switch.db",
        appdata / "com.ccswitch.desktop" / "cc-switch.db",
        local / "com.ccswitch.desktop" / "cc-switch.db",
        appdata / "cc-switch" / "cc-switch.db",
        local / "cc-switch" / "cc-switch.db",
    ]


def find_ccswitch_db(explicit: str = "") -> Optional[Path]:
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file() and p.stat().st_size > 0:
            return p
    for p in _db_candidates():
        try:
            if p.is_file() and p.stat().st_size > 0:
                return p
        except Exception:
            continue
    return None


def _now_ms() -> int:
    return int(time.time() * 1000)


def _mask(s: str) -> str:
    s = (s or "").strip()
    if len(s) <= 8:
        return (s[:2] + "***") if s else ""
    return s[:4] + "…" + s[-4:]


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc or url[:40]
    except Exception:
        return (url or "")[:40]


def backup_db(db_path: Path) -> Path:
    bak_dir = db_path.parent / "backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = bak_dir / f"cc-switch.api-live.{stamp}.db"
    shutil.copy2(db_path, dest)
    # 只保留最近 20 个我们打的备份
    ours = sorted(bak_dir.glob("cc-switch.api-live.*.db"), key=lambda x: x.stat().st_mtime, reverse=True)
    for old in ours[20:]:
        try:
            old.unlink()
        except Exception:
            pass
    return dest


def status(db_path: str = "") -> dict[str, Any]:
    p = find_ccswitch_db(db_path)
    if not p:
        return {
            "ok": False,
            "found": False,
            "message": "未找到 CC Switch 数据库（~/.cc-switch/cc-switch.db）",
            "candidates": [str(x) for x in _db_candidates()],
        }
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        # 检查表
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "providers" not in tables:
            conn.close()
            return {
                "ok": False,
                "found": True,
                "db_path": str(p),
                "message": "找到库文件但缺少 providers 表（可能不是有效 CC Switch 库）",
            }
        total = conn.execute(
            "SELECT COUNT(*) c FROM providers WHERE app_type='claude'"
        ).fetchone()["c"]
        ours = conn.execute(
            "SELECT COUNT(*) c FROM providers WHERE app_type='claude' AND meta LIKE ?",
            (f'%"{SOURCE_TAG}"%',),
        ).fetchone()["c"]
        current = conn.execute(
            "SELECT id, name FROM providers WHERE app_type='claude' AND is_current=1 LIMIT 1"
        ).fetchone()
        conn.close()
        return {
            "ok": True,
            "found": True,
            "db_path": str(p),
            "claude_providers": total,
            "api_live_providers": ours,
            "current": dict(current) if current else None,
            "message": "已检测到 CC Switch",
        }
    except Exception as e:
        return {
            "ok": False,
            "found": True,
            "db_path": str(p),
            "message": f"读取 CC Switch 库失败: {e}",
        }


def _provider_id_for_live(live_id: int) -> str:
    # 稳定 ID，重复同步可更新
    return f"api-live-{int(live_id)}"


def _settings_config(base_url: str, api_key: str, model: str = "") -> str:
    env: dict[str, Any] = {
        "ANTHROPIC_BASE_URL": base_url.rstrip("/"),
        # CC Switch 样例里两种字段都见过，都写上更兼容
        "ANTHROPIC_AUTH_TOKEN": api_key,
        "ANTHROPIC_API_KEY": api_key,
    }
    if model:
        env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
        env["ANTHROPIC_DEFAULT_SONNET_MODEL_NAME"] = model
    cfg = {
        "env": env,
        "includeCoAuthoredBy": False,
    }
    return json.dumps(cfg, ensure_ascii=False)


def _meta(live_id: int, modes: list[str], latency_ms: float = 0) -> str:
    return json.dumps(
        {
            "source": SOURCE_TAG,
            "liveProxyId": int(live_id),
            "apiFormat": "anthropic",
            "apiKeyField": "ANTHROPIC_AUTH_TOKEN",
            "commonConfigEnabled": False,
            "endpointAutoSelect": True,
            "modes_list": modes or [],
            "latency_ms": latency_ms or 0,
        },
        ensure_ascii=False,
    )


def enable_claude_auto_failover(
    db_path: str = "",
    enabled: bool = True,
    max_retries: int = 6,
) -> dict[str, Any]:
    """开启/关闭 CC Switch Claude 代理自动故障切换。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    try:
        bak = backup_db(p)
    except Exception as e:
        return {"ok": False, "message": f"备份失败: {e}"}
    conn = sqlite3.connect(str(p))
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = conn.execute(
            "SELECT app_type FROM proxy_config WHERE app_type='claude'"
        ).fetchone()
        if not row:
            return {"ok": False, "message": "proxy_config 无 claude 行", "backup": str(bak)}
        conn.execute(
            """
            UPDATE proxy_config SET
              proxy_enabled=1,
              enabled=1,
              auto_failover_enabled=?,
              max_retries=?,
              updated_at=?
            WHERE app_type='claude'
            """,
            (1 if enabled else 0, int(max_retries or 6), now),
        )
        conn.commit()
        return {
            "ok": True,
            "message": f"Claude 自动故障切换已{'开启' if enabled else '关闭'}",
            "auto_failover_enabled": bool(enabled),
            "backup": str(bak),
            "db_path": str(p),
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"更新失败: {e}", "backup": str(bak)}
    finally:
        conn.close()


def set_failover_queue(
    live_ids: list[int],
    db_path: str = "",
    only_api_live: bool = True,
) -> dict[str, Any]:
    """把指定 live_id 对应的 api-live provider 放进故障切换队列，其它 api-live 移出。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    ids = [int(x) for x in (live_ids or []) if str(x).isdigit() or isinstance(x, int)]
    provider_ids = [_provider_id_for_live(i) for i in ids]
    conn = sqlite3.connect(str(p))
    try:
        if only_api_live:
            conn.execute(
                "UPDATE providers SET in_failover_queue=0 WHERE app_type='claude' AND meta LIKE ?",
                (f'%"{SOURCE_TAG}"%',),
            )
        on = 0
        for pid in provider_ids:
            cur = conn.execute(
                "UPDATE providers SET in_failover_queue=1 WHERE id=? AND app_type='claude'",
                (pid,),
            )
            on += cur.rowcount
        conn.commit()
        return {
            "ok": True,
            "message": f"故障切换队列已更新：入队 {on} 条",
            "queued": on,
            "provider_ids": provider_ids,
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"更新故障切换队列失败: {e}"}
    finally:
        conn.close()


def switch_current_by_live_id(live_id: int, db_path: str = "") -> dict[str, Any]:
    """把某个 api-live 线路设为 Claude 当前 provider（快切）。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    target = _provider_id_for_live(int(live_id))
    conn = sqlite3.connect(str(p))
    try:
        exists = conn.execute(
            "SELECT id, name FROM providers WHERE id=? AND app_type='claude'",
            (target,),
        ).fetchone()
        if not exists:
            return {"ok": False, "message": f"CC Switch 中不存在 {target}，请先同步"}
        conn.execute(
            "UPDATE providers SET is_current=0 WHERE app_type='claude' AND is_current=1"
        )
        conn.execute(
            "UPDATE providers SET is_current=1, in_failover_queue=1 WHERE id=?",
            (target,),
        )
        conn.commit()
        # settings.json
        settings_path = p.parent / "settings.json"
        if settings_path.is_file():
            try:
                sj = json.loads(settings_path.read_text(encoding="utf-8"))
                sj["currentProviderClaude"] = target
                settings_path.write_text(
                    json.dumps(sj, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
        return {
            "ok": True,
            "message": f"已快切到 {exists[1]}",
            "provider_id": target,
            "live_id": int(live_id),
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"快切失败: {e}"}
    finally:
        conn.close()


def sync_active_to_ccswitch(
    items: list[dict[str, Any]],
    db_path: str = "",
    set_current_id: Optional[int] = None,
    remove_missing: bool = False,
    put_in_failover_queue: bool = True,
    enable_auto_failover: bool = True,
) -> dict[str, Any]:
    """
    把 items（活跃库线路，需含 id/base_url/api_key）同步进 CC Switch。
    set_current_id: 若指定我们的 live id，则设为当前 claude provider。
    remove_missing: 删除 CC Switch 里来自 api-live 但不在本次 items 中的项。
    put_in_failover_queue: 同步项写入故障切换队列。
    enable_auto_failover: 同步时开启 Claude 自动故障切换。
    """
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}

    # 过滤有效项，按延迟优先
    clean: list[dict[str, Any]] = []
    for it in items or []:
        base = str(it.get("base_url") or "").strip()
        key = str(it.get("api_key") or "").strip()
        lid = it.get("id")
        if not base or not key or lid is None:
            continue
        clean.append(it)
    if not clean:
        return {"ok": False, "message": "没有可同步的线路（需要 id/base_url/api_key）"}
    clean.sort(
        key=lambda x: (
            x.get("latency_ms") if x.get("latency_ms") and float(x.get("latency_ms") or 0) > 0 else 999999,
            int(x.get("id") or 0),
        )
    )

    try:
        bak = backup_db(p)
    except Exception as e:
        return {"ok": False, "message": f"备份 CC Switch 库失败: {e}"}

    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    created = 0
    updated = 0
    endpoints = 0
    removed = 0
    errors: list[str] = []
    synced_ids: list[str] = []
    live_ids: list[int] = []

    try:
        # 确认表结构
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(providers)").fetchall()}
        need = {"id", "app_type", "name", "settings_config", "created_at", "meta", "is_current"}
        if not need.issubset(cols):
            return {
                "ok": False,
                "message": f"providers 表字段不完整: missing={sorted(need - cols)}",
                "backup": str(bak),
            }

        has_endpoints = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_endpoints'"
            ).fetchone()
            is not None
        )

        max_sort = conn.execute("SELECT MAX(sort_index) m FROM providers").fetchone()["m"]
        sort_base = int(max_sort or 0) + 1
        failover_flag = 1 if put_in_failover_queue else 0

        for i, it in enumerate(clean):
            live_id = int(it["id"])
            live_ids.append(live_id)
            pid = _provider_id_for_live(live_id)
            synced_ids.append(pid)
            base = str(it.get("base_url") or "").strip().rstrip("/")
            key = str(it.get("api_key") or "").strip()
            model = str(it.get("model_used") or it.get("default_model") or "").strip()
            modes = it.get("modes_list") or []
            if not isinstance(modes, list):
                modes = []
            latency = float(it.get("latency_ms") or 0)
            name = str(it.get("name") or "").strip() or f"测活-{_host(base)}"
            # 避免重名难辨：拼上 id 与 key 预览
            name = f"{name} #{live_id}"
            notes = f"from api-live active #{live_id} key={_mask(key)} latency={latency}ms"
            settings = _settings_config(base, key, model)
            meta = _meta(live_id, [str(m) for m in modes], latency)
            now = _now_ms()

            exists = conn.execute(
                "SELECT id, is_current, sort_index FROM providers WHERE id=?", (pid,)
            ).fetchone()
            if exists:
                conn.execute(
                    """
                    UPDATE providers SET
                      app_type='claude',
                      name=?,
                      settings_config=?,
                      website_url=?,
                      category=COALESCE(category, 'custom'),
                      notes=?,
                      meta=?,
                      in_failover_queue=?,
                      cost_multiplier=COALESCE(cost_multiplier, '1.0'),
                      provider_type=COALESCE(provider_type, 'custom')
                    WHERE id=?
                    """,
                    (name, settings, base, notes, meta, failover_flag, pid),
                )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO providers (
                      id, app_type, name, settings_config, website_url, category,
                      created_at, sort_index, notes, icon, icon_color, meta,
                      is_current, in_failover_queue, cost_multiplier,
                      limit_daily_usd, limit_monthly_usd, provider_type
                    ) VALUES (?, 'claude', ?, ?, ?, 'custom', ?, ?, ?, NULL, NULL, ?, 0, ?, '1.0', NULL, NULL, 'custom')
                    """,
                    (pid, name, settings, base, now, sort_base + i, notes, meta, failover_flag),
                )
                created += 1

            if has_endpoints:
                # 更新/插入 endpoint
                erow = conn.execute(
                    "SELECT id FROM provider_endpoints WHERE provider_id=? AND app_type='claude' LIMIT 1",
                    (pid,),
                ).fetchone()
                if erow:
                    conn.execute(
                        "UPDATE provider_endpoints SET url=?, added_at=? WHERE id=?",
                        (base, now, erow["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO provider_endpoints (provider_id, app_type, url, added_at)
                        VALUES (?, 'claude', ?, ?)
                        """,
                        (pid, base, now),
                    )
                endpoints += 1

        # 未包含的 api-live 移出故障切换队列
        if put_in_failover_queue:
            rows = conn.execute(
                "SELECT id FROM providers WHERE app_type='claude' AND meta LIKE ?",
                (f'%"{SOURCE_TAG}"%',),
            ).fetchall()
            for r in rows:
                if r["id"] not in synced_ids:
                    conn.execute(
                        "UPDATE providers SET in_failover_queue=0 WHERE id=?",
                        (r["id"],),
                    )

        # 可选：删除本次未包含的旧 api-live 项
        if remove_missing:
            rows = conn.execute(
                "SELECT id FROM providers WHERE app_type='claude' AND meta LIKE ?",
                (f'%"{SOURCE_TAG}"%',),
            ).fetchall()
            for r in rows:
                if r["id"] not in synced_ids:
                    if has_endpoints:
                        conn.execute(
                            "DELETE FROM provider_endpoints WHERE provider_id=?",
                            (r["id"],),
                        )
                    conn.execute("DELETE FROM providers WHERE id=?", (r["id"],))
                    try:
                        conn.execute(
                            "DELETE FROM provider_health WHERE provider_id=?", (r["id"],)
                        )
                    except Exception:
                        pass
                    removed += 1

        # 可选设当前（默认选延迟最低）
        current_set = None
        if set_current_id is None and clean:
            set_current_id = int(clean[0]["id"])
        if set_current_id is not None:
            target = _provider_id_for_live(int(set_current_id))
            conn.execute(
                "UPDATE providers SET is_current=0 WHERE app_type='claude' AND is_current=1"
            )
            cur = conn.execute(
                "UPDATE providers SET is_current=1 WHERE id=? AND app_type='claude'",
                (target,),
            )
            if cur.rowcount:
                current_set = target
                settings_path = p.parent / "settings.json"
                if settings_path.is_file():
                    try:
                        sj = json.loads(settings_path.read_text(encoding="utf-8"))
                        sj["currentProviderClaude"] = target
                        shutil.copy2(
                            settings_path,
                            p.parent
                            / "backups"
                            / f"settings.api-live.{datetime.now().strftime('%Y%m%d-%H%M%S')}.json",
                        )
                        settings_path.write_text(
                            json.dumps(sj, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    except Exception as e:
                        errors.append(f"更新 settings.json 失败: {e}")
            else:
                errors.append(f"要设为当前的线路不存在: live_id={set_current_id}")

        # 开启自动故障切换
        if enable_auto_failover:
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                conn.execute(
                    """
                    UPDATE proxy_config SET
                      proxy_enabled=1,
                      enabled=1,
                      auto_failover_enabled=1,
                      updated_at=?
                    WHERE app_type='claude'
                    """,
                    (now_s,),
                )
            except Exception as e:
                errors.append(f"开启 auto_failover 失败: {e}")

        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        return {
            "ok": False,
            "message": f"写入 CC Switch 失败: {e}",
            "backup": str(bak),
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return {
        "ok": True,
        "message": f"已同步到 CC Switch：新建 {created}，更新 {updated}"
        + (f"，删除旧项 {removed}" if removed else "")
        + ("，已入故障切换队列" if put_in_failover_queue else "")
        + ("，已开自动切换" if enable_auto_failover else ""),
        "db_path": str(p),
        "backup": str(bak),
        "created": created,
        "updated": updated,
        "endpoints": endpoints,
        "removed": removed,
        "synced": len(synced_ids),
        "provider_ids": synced_ids,
        "live_ids": live_ids,
        "current_set": current_set,
        "failover_queue": put_in_failover_queue,
        "auto_failover": enable_auto_failover,
        "errors": errors,
    }


def remove_api_live_providers(db_path: str = "") -> dict[str, Any]:
    """删除所有由本工具写入的 CC Switch provider。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    try:
        bak = backup_db(p)
    except Exception as e:
        return {"ok": False, "message": f"备份失败: {e}"}
    conn = sqlite3.connect(str(p))
    try:
        rows = conn.execute(
            "SELECT id FROM providers WHERE app_type='claude' AND meta LIKE ?",
            (f'%"{SOURCE_TAG}"%',),
        ).fetchall()
        ids = [r[0] for r in rows]
        for pid in ids:
            conn.execute("DELETE FROM provider_endpoints WHERE provider_id=?", (pid,))
            try:
                conn.execute("DELETE FROM provider_health WHERE provider_id=?", (pid,))
            except Exception:
                pass
            conn.execute("DELETE FROM providers WHERE id=?", (pid,))
        conn.commit()
        return {
            "ok": True,
            "message": f"已删除 {len(ids)} 条 api-live 同步项",
            "removed": len(ids),
            "backup": str(bak),
            "db_path": str(p),
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"删除失败: {e}", "backup": str(bak)}
    finally:
        conn.close()


def delete_providers(
    provider_ids: list[str], db_path: str = ""
) -> dict[str, Any]:
    """按 provider id 列表批量删除 CC Switch providers（含关联表）。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    ids = [str(x).strip() for x in (provider_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": False, "message": "未选择要删除的 provider"}
    try:
        bak = backup_db(p)
    except Exception as e:
        return {"ok": False, "message": f"备份失败: {e}"}
    conn = sqlite3.connect(str(p))
    conn.execute("PRAGMA busy_timeout=5000")
    deleted = 0
    skipped = 0
    try:
        for pid in ids:
            cur = conn.execute("SELECT 1 FROM providers WHERE id=?", (pid,))
            if not cur.fetchone():
                skipped += 1
                continue
            conn.execute("DELETE FROM provider_endpoints WHERE provider_id=?", (pid,))
            try:
                conn.execute("DELETE FROM provider_health WHERE provider_id=?", (pid,))
            except Exception:
                pass
            conn.execute("DELETE FROM providers WHERE id=?", (pid,))
            deleted += 1
        conn.commit()
        return {
            "ok": True,
            "message": f"已删除 {deleted} 条" + (f"，跳过不存在 {skipped}" if skipped else ""),
            "deleted": deleted,
            "skipped": skipped,
            "backup": str(bak),
            "db_path": str(p),
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"删除失败: {e}", "backup": str(bak)}
    finally:
        conn.close()


def _parse_settings(settings_config: Any) -> dict[str, Any]:
    if isinstance(settings_config, dict):
        return settings_config
    try:
        obj = json.loads(settings_config or "{}")
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _parse_meta(meta: Any) -> dict[str, Any]:
    if isinstance(meta, dict):
        return meta
    try:
        obj = json.loads(meta or "{}")
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def list_app_types(db_path: str = "") -> dict[str, Any]:
    """列出 CC Switch providers 里出现的 app_type。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {
            "ok": False,
            "found": False,
            "message": "未找到 CC Switch 数据库",
            "candidates": [str(x) for x in _db_candidates()],
            "app_types": [],
        }
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT app_type, COUNT(*) c FROM providers GROUP BY app_type ORDER BY c DESC"
        ).fetchall()
        conn.close()
        app_types = [{"app_type": r[0], "count": r[1]} for r in rows]
        return {
            "ok": True,
            "found": True,
            "db_path": str(p),
            "app_types": app_types,
            "message": f"发现 {len(app_types)} 种 app_type",
        }
    except Exception as e:
        return {"ok": False, "found": True, "db_path": str(p), "message": str(e), "app_types": []}


def _normalize_app_type(app_type: str) -> str:
    a = (app_type or "").strip().lower().replace("_", "-")
    aliases = {
        "claude": "claude",
        "claude-code": "claude",
        "claudecode": "claude",
        "code": "claude",
        "claude-desktop": "claude-desktop",
        "claudedesktop": "claude-desktop",
        "desktop": "claude-desktop",
        "codex": "codex",
        "gemini": "gemini",
        "gemini-cli": "gemini",
    }
    return aliases.get(a, a or "claude")


def list_claude_providers(
    db_path: str = "",
    *,
    app_type: str = "claude",
    only_api_live: bool = False,
    hide_key: bool = False,
) -> dict[str, Any]:
    """读取 CC Switch providers（按 app_type）。

    Claude Code 通常是 app_type=claude
    Claude Desktop 通常是 app_type=claude-desktop（以库内实际值为准）
    """
    want = _normalize_app_type(app_type)
    p = find_ccswitch_db(db_path)
    if not p:
        return {
            "ok": False,
            "found": False,
            "message": "未找到 CC Switch 数据库（~/.cc-switch/cc-switch.db）",
            "candidates": [str(x) for x in _db_candidates()],
            "items": [],
            "app_type": want,
        }
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "providers" not in tables:
            conn.close()
            return {
                "ok": False,
                "found": True,
                "db_path": str(p),
                "message": "库中无 providers 表",
                "items": [],
                "app_type": want,
            }
        # 实际库里的 app_type 集合
        present = {
            str(r[0] or "")
            for r in conn.execute("SELECT DISTINCT app_type FROM providers").fetchall()
        }
        # 匹配 want：精确优先（避免子串误匹配，如 "claude" in "claude-desktop"）
        matched = []
        for at in present:
            low = at.lower().replace("_", "-")
            if low == want:
                matched.append(at)
        # 常见别名再扫一遍
        if not matched and want == "claude-desktop":
            for at in present:
                low = at.lower()
                if "desktop" in low and "claude" in low:
                    matched.append(at)
        if not matched and want == "claude":
            # 优先精确 claude，而不是 claude-desktop
            for at in present:
                low = at.lower().replace("_", "-")
                if low == "claude" or low == "claude-code":
                    matched.append(at)
            if not matched:
                for at in present:
                    low = at.lower()
                    if "claude" in low and "desktop" not in low:
                        matched.append(at)

        if not matched:
            conn.close()
            return {
                "ok": True,
                "found": True,
                "db_path": str(p),
                "app_type": want,
                "present_app_types": sorted(present),
                "items": [],
                "total": 0,
                "message": f"库中没有匹配 {want} 的 providers（现有: {', '.join(sorted(present)) or '无'}）",
            }

        # 取第一个匹配类型（通常唯一）
        real_type = matched[0]
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(providers)").fetchall()}
        rows = conn.execute(
            """
            SELECT * FROM providers
            WHERE app_type=?
            ORDER BY
              CASE WHEN is_current=1 THEN 0 ELSE 1 END,
              COALESCE(sort_index, 999999) ASC,
              created_at DESC
            """,
            (real_type,),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            settings = _parse_settings(d.get("settings_config"))
            meta = _parse_meta(d.get("meta"))
            if only_api_live and meta.get("source") != SOURCE_TAG:
                continue
            env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
            base = (
                env.get("ANTHROPIC_BASE_URL")
                or env.get("ANTHROPIC_BASE")
                or env.get("OPENAI_BASE_URL")
                or d.get("website_url")
                or ""
            )
            key = (
                env.get("ANTHROPIC_AUTH_TOKEN")
                or env.get("ANTHROPIC_API_KEY")
                or env.get("OPENAI_API_KEY")
                or env.get("API_KEY")
                or ""
            )
            model = (
                env.get("ANTHROPIC_MODEL")
                or env.get("ANTHROPIC_DEFAULT_SONNET_MODEL")
                or env.get("ANTHROPIC_DEFAULT_SONNET_MODEL_NAME")
                or env.get("OPENAI_MODEL")
                or ""
            )
            live_id = meta.get("liveProxyId")
            item = {
                "id": d.get("id"),
                "name": d.get("name") or "",
                "app_type": d.get("app_type") or real_type,
                "is_current": int(d.get("is_current") or 0),
                "in_failover_queue": int(d.get("in_failover_queue") or 0),
                "sort_index": d.get("sort_index"),
                "notes": d.get("notes") or "",
                "website_url": d.get("website_url") or "",
                "category": d.get("category") or "",
                "created_at": d.get("created_at") or "",
                "base_url": str(base or "").strip(),
                "api_key": "" if hide_key else str(key or ""),
                "api_key_preview": _mask(str(key or "")),
                "model": str(model or ""),
                "model_used": str(model or ""),
                "settings_config": settings,
                "meta": meta,
                "source": meta.get("source") or "",
                "live_id": live_id,
                "liveProxyId": live_id,
                "modes_list": meta.get("modes_list") or [],
                "latency_ms": meta.get("latency_ms") or 0,
                "gateway_enabled": 1 if int(d.get("is_current") or 0) == 1 else 0,
            }
            items.append(item)
        current = next((x for x in items if int(x.get("is_current") or 0) == 1), None)
        conn.close()
        return {
            "ok": True,
            "found": True,
            "db_path": str(p),
            "app_type": real_type,
            "requested_app_type": want,
            "present_app_types": sorted(present),
            "total": len(items),
            "current": current,
            "items": items,
            "columns": sorted(cols),
            "message": f"已读取 {real_type} providers {len(items)} 条",
        }
    except Exception as e:
        return {
            "ok": False,
            "found": True,
            "db_path": str(p),
            "app_type": want,
            "message": f"读取失败: {e}",
            "items": [],
        }



def update_provider(
    provider_id: str,
    *,
    name: str = "",
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    notes: str = "",
    db_path: str = "",
) -> dict[str, Any]:
    """更新 CC Switch 某条 Claude provider 的名称/URL/Key/模型。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    pid = str(provider_id or "").strip()
    if not pid:
        return {"ok": False, "message": "缺少 provider id"}
    try:
        bak = backup_db(p)
    except Exception as e:
        return {"ok": False, "message": f"备份失败: {e}"}
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM providers WHERE id=?", (pid,)
        ).fetchone()
        if not row:
            return {"ok": False, "message": f"不存在 provider: {pid}", "backup": str(bak)}
        d = dict(row)
        settings = _parse_settings(d.get("settings_config"))
        env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
        env = dict(env)
        if base_url.strip():
            env["ANTHROPIC_BASE_URL"] = base_url.strip().rstrip("/")
        if api_key.strip():
            env["ANTHROPIC_AUTH_TOKEN"] = api_key.strip()
            env["ANTHROPIC_API_KEY"] = api_key.strip()
        if model.strip():
            env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model.strip()
            env["ANTHROPIC_DEFAULT_SONNET_MODEL_NAME"] = model.strip()
            env["ANTHROPIC_MODEL"] = model.strip()
        settings["env"] = env
        settings_json = json.dumps(settings, ensure_ascii=False)
        new_name = name.strip() if name.strip() else (d.get("name") or pid)
        new_notes = notes if notes is not None and notes != "" else (d.get("notes") or "")
        website = env.get("ANTHROPIC_BASE_URL") or d.get("website_url") or ""
        conn.execute(
            """
            UPDATE providers SET
              name=?,
              settings_config=?,
              website_url=?,
              notes=?
            WHERE id=?
            """,
            (new_name, settings_json, website, new_notes, pid),
        )
        conn.commit()
        return {
            "ok": True,
            "message": f"已更新 {new_name}",
            "provider_id": pid,
            "backup": str(bak),
            "db_path": str(p),
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"更新失败: {e}", "backup": str(bak)}
    finally:
        conn.close()


def switch_current_by_provider_id(provider_id: str, db_path: str = "") -> dict[str, Any]:
    """把任意 provider 设为同 app_type 下的当前（快切）。"""
    p = find_ccswitch_db(db_path)
    if not p:
        return {"ok": False, "message": "未找到 CC Switch 数据库"}
    pid = str(provider_id or "").strip()
    if not pid:
        return {"ok": False, "message": "缺少 provider id"}
    conn = sqlite3.connect(str(p))
    try:
        exists = conn.execute(
            "SELECT id, name, app_type FROM providers WHERE id=?",
            (pid,),
        ).fetchone()
        if not exists:
            return {"ok": False, "message": f"不存在 provider: {pid}"}
        app_type = exists[2] or "claude"
        conn.execute(
            "UPDATE providers SET is_current=0 WHERE app_type=? AND is_current=1",
            (app_type,),
        )
        conn.execute(
            "UPDATE providers SET is_current=1, in_failover_queue=1 WHERE id=?",
            (pid,),
        )
        conn.commit()
        settings_path = p.parent / "settings.json"
        if settings_path.is_file():
            try:
                sj = json.loads(settings_path.read_text(encoding="utf-8"))
                # Claude Code / Desktop 可能用不同 current 字段
                if "desktop" in str(app_type).lower():
                    sj["currentProviderClaudeDesktop"] = pid
                    sj["currentProviderClaude"] = sj.get("currentProviderClaude")  # keep
                else:
                    sj["currentProviderClaude"] = pid
                settings_path.write_text(
                    json.dumps(sj, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
        return {
            "ok": True,
            "message": f"已切换当前配置为 {exists[1]}",
            "provider_id": pid,
            "name": exists[1],
            "app_type": app_type,
        }
    except Exception as e:
        conn.rollback()
        return {"ok": False, "message": f"切换失败: {e}"}
    finally:
        conn.close()
