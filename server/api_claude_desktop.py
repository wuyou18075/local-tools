#!/usr/bin/env python3
"""Claude Desktop / Claude Code 本机配置探测与读写。"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

SOURCE_TAG = "api-live-toolbox"


def _home() -> Path:
    return Path.home()


def _appdata() -> Path:
    raw = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or ""
    return Path(raw) if raw else _home() / "AppData" / "Roaming"


def _localappdata() -> Path:
    raw = os.environ.get("LOCALAPPDATA") or ""
    return Path(raw) if raw else _home() / "AppData" / "Local"


def candidate_paths() -> list[dict[str, str]]:
    """常见 Claude Desktop / Claude Code 配置路径。"""
    home = _home()
    appdata = _appdata()
    local = _localappdata()
    items: list[dict[str, str]] = [
        {
            "id": "claude_desktop",
            "name": "Claude Desktop (Windows)",
            "kind": "desktop",
            "path": str(appdata / "Claude" / "claude_desktop_config.json"),
        },
        {
            "id": "claude_desktop_local",
            "name": "Claude Desktop LocalAppData",
            "kind": "desktop",
            "path": str(local / "Claude" / "claude_desktop_config.json"),
        },
        {
            "id": "claude_desktop_macos",
            "name": "Claude Desktop (macOS)",
            "kind": "desktop",
            "path": str(
                home
                / "Library"
                / "Application Support"
                / "Claude"
                / "claude_desktop_config.json"
            ),
        },
        {
            "id": "claude_code_settings",
            "name": "Claude Code settings.json",
            "kind": "code",
            "path": str(home / ".claude" / "settings.json"),
        },
        {
            "id": "claude_code_settings_local",
            "name": "Claude Code settings.local.json",
            "kind": "code",
            "path": str(home / ".claude" / "settings.local.json"),
        },
        {
            "id": "claude_code_config",
            "name": "Claude Code config.json",
            "kind": "code",
            "path": str(home / ".claude" / "config.json"),
        },
    ]
    return items


def _read_json(path: Path) -> tuple[Optional[dict[str, Any]], str]:
    if not path.is_file():
        return None, "文件不存在"
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return {}, ""
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return None, "JSON 根节点不是对象"
        return obj, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _mask_secrets(obj: Any, depth: int = 0) -> Any:
    if depth > 8:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if any(x in lk for x in ("key", "token", "secret", "password", "authorization")):
                if isinstance(v, str) and v:
                    s = v
                    out[k] = (s[:4] + "…" + s[-4:]) if len(s) > 8 else (s[:2] + "***")
                else:
                    out[k] = v
            else:
                out[k] = _mask_secrets(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [_mask_secrets(x, depth + 1) for x in obj[:200]]
    return obj


def discover(extra_path: str = "") -> dict[str, Any]:
    found: list[dict[str, Any]] = []
    for it in candidate_paths():
        p = Path(it["path"])
        exists = p.is_file()
        size = p.stat().st_size if exists else 0
        mtime = ""
        if exists:
            try:
                mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                mtime = ""
        found.append(
            {
                **it,
                "exists": exists,
                "size": size,
                "mtime": mtime,
                "readable": exists and os.access(p, os.R_OK),
                "writable": exists and os.access(p, os.W_OK) or (not exists and os.access(p.parent, os.W_OK) if p.parent.exists() else False),
            }
        )
    custom = (extra_path or "").strip()
    if custom:
        p = Path(custom).expanduser()
        exists = p.is_file()
        found.insert(
            0,
            {
                "id": "custom",
                "name": "自定义路径",
                "kind": "custom",
                "path": str(p),
                "exists": exists,
                "size": p.stat().st_size if exists else 0,
                "mtime": "",
                "readable": exists and os.access(p, os.R_OK),
                "writable": exists and os.access(p, os.W_OK),
            },
        )
    primary = next((x for x in found if x.get("exists")), None)
    return {
        "ok": True,
        "candidates": found,
        "primary": primary,
        "message": "已探测常见配置路径" if primary else "未找到已有配置文件（可新建 Claude Desktop 配置）",
    }


def get_config(path: str = "", hide_secrets: bool = False) -> dict[str, Any]:
    p = Path((path or "").strip()).expanduser() if (path or "").strip() else None
    if not p:
        disc = discover()
        prim = disc.get("primary")
        if not prim:
            # 默认落点：Windows Claude Desktop
            p = Path(candidate_paths()[0]["path"])
            return {
                "ok": True,
                "exists": False,
                "path": str(p),
                "kind": "desktop",
                "config": {"mcpServers": {}},
                "message": "文件不存在，将创建新配置",
            }
        p = Path(prim["path"])
        kind = prim.get("kind") or "desktop"
    else:
        kind = "custom"
        for it in candidate_paths():
            if Path(it["path"]) == p:
                kind = it["kind"]
                break

    data, err = _read_json(p)
    if err and not p.is_file():
        return {
            "ok": True,
            "exists": False,
            "path": str(p),
            "kind": kind,
            "config": {"mcpServers": {}},
            "message": err,
        }
    if data is None:
        return {"ok": False, "path": str(p), "message": err or "读取失败"}
    view = _mask_secrets(data) if hide_secrets else data
    return {
        "ok": True,
        "exists": True,
        "path": str(p),
        "kind": kind,
        "config": view,
        "raw_config": data if not hide_secrets else None,
        "size": p.stat().st_size,
        "mtime": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "message": "ok",
    }


def backup_file(path: Path) -> Path:
    bak_dir = path.parent / "backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = bak_dir / f"{path.stem}.api-live.{stamp}{path.suffix or '.json'}"
    if path.is_file():
        shutil.copy2(path, dest)
    else:
        dest.write_text("{}", encoding="utf-8")
    # keep last 20
    ours = sorted(
        bak_dir.glob(f"{path.stem}.api-live.*"),
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    for old in ours[20:]:
        try:
            old.unlink()
        except Exception:
            pass
    return dest


def save_config(path: str, config: Any, *, make_backup: bool = True) -> dict[str, Any]:
    if not isinstance(config, dict):
        return {"ok": False, "message": "config 必须是 JSON 对象"}
    p = Path((path or "").strip()).expanduser()
    if not str(p):
        return {"ok": False, "message": "缺少 path"}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        bak = None
        if make_backup and p.is_file():
            bak = backup_file(p)
        text = json.dumps(config, ensure_ascii=False, indent=2)
        # atomic write
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text + "\n", encoding="utf-8")
        tmp.replace(p)
        return {
            "ok": True,
            "path": str(p),
            "backup": str(bak) if bak else "",
            "message": "已保存" + (f" · 备份 {bak.name}" if bak else ""),
            "size": p.stat().st_size,
        }
    except Exception as e:
        return {"ok": False, "message": f"保存失败: {type(e).__name__}: {e}"}


def list_backups(path: str) -> dict[str, Any]:
    p = Path((path or "").strip()).expanduser()
    bak_dir = p.parent / "backups"
    if not bak_dir.is_dir():
        return {"ok": True, "items": []}
    items = []
    for f in sorted(bak_dir.glob(f"{p.stem}.api-live.*"), key=lambda x: x.stat().st_mtime, reverse=True)[:30]:
        items.append(
            {
                "path": str(f),
                "name": f.name,
                "size": f.stat().st_size,
                "mtime": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return {"ok": True, "items": items}


def restore_backup(backup_path: str, target_path: str) -> dict[str, Any]:
    src = Path((backup_path or "").strip()).expanduser()
    dst = Path((target_path or "").strip()).expanduser()
    if not src.is_file():
        return {"ok": False, "message": "备份文件不存在"}
    if not str(dst):
        return {"ok": False, "message": "缺少目标路径"}
    try:
        if dst.is_file():
            backup_file(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"ok": True, "path": str(dst), "message": f"已从备份恢复: {src.name}"}
    except Exception as e:
        return {"ok": False, "message": f"恢复失败: {e}"}


def _ensure_mcp(cfg: dict[str, Any]) -> dict[str, Any]:
    if "mcpServers" not in cfg or not isinstance(cfg.get("mcpServers"), dict):
        cfg["mcpServers"] = {}
    return cfg


def sync_local_gateway(
    path: str,
    *,
    base_url: str = "http://127.0.0.1:8765",
    local_key: str = "sk-local-proxy",
    model: str = "",
    kind_hint: str = "",
) -> dict[str, Any]:
    """把本地网关写入 Claude Desktop/Code 配置。"""
    p = Path((path or "").strip()).expanduser()
    kind = kind_hint
    if not kind:
        for it in candidate_paths():
            if Path(it["path"]) == p:
                kind = it["kind"]
                break
        kind = kind or ("code" if ".claude" in str(p).replace("\\", "/") else "desktop")

    data, err = _read_json(p)
    if data is None:
        data = {}
    base = (base_url or "http://127.0.0.1:8765").rstrip("/")
    key = local_key or "sk-local-proxy"

    if kind == "code":
        # Claude Code settings: env 段
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        env = dict(env)
        env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_API_KEY"] = key
        env["ANTHROPIC_AUTH_TOKEN"] = key
        if model:
            env["ANTHROPIC_MODEL"] = model
        data["env"] = env
        # 标记
        meta = data.get("apiLive") if isinstance(data.get("apiLive"), dict) else {}
        meta = dict(meta)
        meta["source"] = SOURCE_TAG
        meta["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta["mode"] = "local_gateway"
        data["apiLive"] = meta
    else:
        # Claude Desktop: 写入 mcpServers 可选工具 + 顶层自定义 env 注释块（兼容扩展）
        data = _ensure_mcp(data)
        # 部分 fork/封装会读 env；官方 Desktop 主要用 mcpServers
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        env = dict(env)
        env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_API_KEY"] = key
        if model:
            env["ANTHROPIC_MODEL"] = model
        data["env"] = env
        data["apiLive"] = {
            "source": SOURCE_TAG,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "local_gateway",
            "base_url": base,
            "note": "由工具箱写入：优先配合本地网关 8765 使用",
        }

    result = save_config(str(p), data, make_backup=True)
    if result.get("ok"):
        result["message"] = f"已同步本地网关 → {p.name} · BASE={base}"
        result["config"] = _mask_secrets(data)
    return result


def sync_upstreams_as_mcp(
    path: str,
    items: list[dict[str, Any]],
    *,
    clear_old: bool = True,
) -> dict[str, Any]:
    """把上游列表写入 mcpServers（以 env 形式挂到通用 http 代理不适用时，写为命名配置备注）。

    Claude Desktop 原生 MCP 是 command 型；这里把每条上游写成可识别的 env 配置块，
    并在 apiLive.upstreams 保存完整列表，便于页面回读。
    """
    p = Path((path or "").strip()).expanduser()
    data, _ = _read_json(p)
    if data is None:
        data = {}
    data = _ensure_mcp(data)
    servers = dict(data.get("mcpServers") or {})

    if clear_old:
        # 只清我们打标的
        drop = []
        for name, conf in servers.items():
            if isinstance(conf, dict) and conf.get("_source") == SOURCE_TAG:
                drop.append(name)
            elif str(name).startswith("api-live-"):
                drop.append(name)
        for name in drop:
            servers.pop(name, None)

    saved = []
    for i, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        base = str(it.get("base_url") or it.get("url") or "").strip().rstrip("/")
        key = str(it.get("api_key") or it.get("key") or "").strip()
        if not base or not key:
            continue
        host = base.replace("https://", "").replace("http://", "").split("/")[0]
        name = f"api-live-{i+1}-{host}"[:48]
        # 占位 MCP：使用 node -e 空服务不合适；改为仅 env 描述块（Desktop 会忽略非法 command）
        # 更稳妥：存在 apiLive.upstreams，mcpServers 写一个「文档型」可选
        servers[name] = {
            "command": "npx",
            "args": ["-y", "mcp-remote", base],
            "env": {
                "API_BASE_URL": base,
                "API_KEY": key,
                "PROTOCOL": str(it.get("protocol") or "auto"),
            },
            "_source": SOURCE_TAG,
            "_note": "由工具箱同步的上游（可按需启用/删除）",
        }
        saved.append({"name": name, "base_url": base})

    data["mcpServers"] = servers
    data["apiLive"] = {
        "source": SOURCE_TAG,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "upstreams_mcp",
        "upstreams": [
            {
                "base_url": str(x.get("base_url") or ""),
                "api_key": str(x.get("api_key") or x.get("key") or ""),
                "protocol": str(x.get("protocol") or "auto"),
                "model": str(x.get("model") or x.get("model_used") or ""),
                "name": str(x.get("name") or ""),
            }
            for x in (items or [])
            if isinstance(x, dict) and (x.get("base_url") or x.get("url")) and (x.get("api_key") or x.get("key"))
        ],
        "count": len(saved),
    }
    result = save_config(str(p), data, make_backup=True)
    if result.get("ok"):
        result["message"] = f"已同步 {len(saved)} 条上游到配置"
        result["synced"] = len(saved)
        result["config"] = _mask_secrets(data)
    return result


def remove_api_live(path: str) -> dict[str, Any]:
    p = Path((path or "").strip()).expanduser()
    data, err = _read_json(p)
    if data is None:
        return {"ok": False, "message": err or "读取失败"}
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
    servers = dict(servers)
    drop = [
        n
        for n, c in servers.items()
        if str(n).startswith("api-live-")
        or (isinstance(c, dict) and c.get("_source") == SOURCE_TAG)
    ]
    for n in drop:
        servers.pop(n, None)
    data["mcpServers"] = servers
    data.pop("apiLive", None)
    # 不强制删 env，避免误伤用户手写
    result = save_config(str(p), data, make_backup=True)
    if result.get("ok"):
        result["message"] = f"已移除工具箱写入的 {len(drop)} 个条目"
        result["removed"] = len(drop)
    return result
