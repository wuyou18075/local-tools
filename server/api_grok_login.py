#!/usr/bin/env python3
"""Grok / xAI CLI OAuth 重新登录（refresh_token 刷新 access_token）。"""

from __future__ import annotations

import base64
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# grok-cli OAuth 客户端（从 access_token.aud / client_id 可见）
DEFAULT_CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
DEFAULT_TOKEN_URL = "https://auth.x.ai/oauth2/token"
DEFAULT_BASE_URL = "https://cli-chat-proxy.grok.com/v1"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _jwt_payload(token: str) -> dict[str, Any]:
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return {}
        pad = "=" * ((4 - len(parts[1]) % 4) % 4)
        raw = base64.urlsafe_b64decode(parts[1] + pad)
        obj = json.loads(raw.decode("utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def token_meta(access_token: str = "", expired_hint: str = "") -> dict[str, Any]:
    pl = _jwt_payload(access_token)
    exp = pl.get("exp")
    exp_iso = ""
    expired = None
    remain = None
    if isinstance(exp, (int, float)):
        exp_iso = datetime.fromtimestamp(float(exp), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        remain = int(float(exp) - time.time())
        expired = remain <= 0
    elif expired_hint:
        exp_iso = str(expired_hint)
        try:
            # 2026-07-17T15:21:21Z
            dt = datetime.fromisoformat(str(expired_hint).replace("Z", "+00:00"))
            remain = int(dt.timestamp() - time.time())
            expired = remain <= 0
            exp_iso = dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        except Exception:
            pass
    return {
        "sub": pl.get("sub") or "",
        "email": pl.get("email") or "",
        "client_id": pl.get("client_id") or pl.get("aud") or "",
        "scope": pl.get("scope") or "",
        "exp": exp,
        "exp_iso": exp_iso,
        "expired": expired,
        "remain_sec": remain,
    }


def _http_form(url: str, data: dict[str, str], timeout: float = 20.0) -> tuple[Optional[int], Any, str, str]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "grok-cli/0.1.202",
            "X-Client-Name": "grok-cli",
        },
        method="POST",
    )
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
    except Exception as e:
        return None, None, "", f"{type(e).__name__}: {e}"
    payload = None
    if raw:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
    return status, payload, raw, ""


def refresh_access_token(
    refresh_token: str,
    *,
    token_endpoint: str = "",
    client_id: str = "",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """用 refresh_token 换新的 access_token。"""
    rt = str(refresh_token or "").strip()
    if not rt:
        return {"ok": False, "message": "缺少 refresh_token"}
    url = (token_endpoint or DEFAULT_TOKEN_URL).strip() or DEFAULT_TOKEN_URL
    cid = (client_id or DEFAULT_CLIENT_ID).strip() or DEFAULT_CLIENT_ID
    form = {
        "grant_type": "refresh_token",
        "refresh_token": rt,
        "client_id": cid,
    }
    st, payload, raw, err = _http_form(url, form, timeout=timeout)
    if err:
        return {"ok": False, "message": f"刷新请求失败: {err}", "status": st}
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "message": f"刷新返回非 JSON (HTTP {st}): {(raw or '')[:200]}",
            "status": st,
            "raw": (raw or "")[:500],
        }
    if st is not None and st >= 400:
        msg = (
            payload.get("error_description")
            or payload.get("error")
            or payload.get("message")
            or f"HTTP {st}"
        )
        err_code = str(payload.get("error") or "").lower()
        msg_l = str(msg or "").lower()
        # invalid_grant / revoked / expired refresh → 必须完整重新登录
        revoked = (
            "revok" in msg_l
            or "revoked" in err_code
            or err_code in {"invalid_grant", "invalid_token"}
            or "invalid_grant" in msg_l
            or "expired" in msg_l and "refresh" in msg_l
        )
        return {
            "ok": False,
            "message": f"刷新失败: {msg}",
            "status": st,
            "error": payload.get("error"),
            "payload": payload,
            "revoked": revoked,
            "need_full_login": revoked,
            "hint": (
                "refresh_token 已被 xAI 吊销/失效，静默续期不可用。"
                "请对该邮箱用 grok-cli（或注册机）完整重新登录，"
                "拿到含新 refresh_token 的 JSON 再导入。"
                if revoked
                else ""
            ),
        }
    access = str(payload.get("access_token") or "").strip()
    if not access:
        return {"ok": False, "message": "响应无 access_token", "payload": payload, "status": st}
    new_refresh = str(payload.get("refresh_token") or rt).strip()
    meta = token_meta(access)
    return {
        "ok": True,
        "message": "已刷新 access_token",
        "access_token": access,
        "refresh_token": new_refresh,
        "id_token": str(payload.get("id_token") or ""),
        "token_type": str(payload.get("token_type") or "Bearer"),
        "expires_in": payload.get("expires_in"),
        "token_endpoint": url,
        "client_id": cid,
        "meta": meta,
        "status": st,
    }


def parse_account_obj(raw: Any, *, source_file: str = "") -> Optional[dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    cred = raw.get("credentials") if isinstance(raw.get("credentials"), dict) else {}
    access = str(
        raw.get("access_token")
        or cred.get("access_token")
        or raw.get("token")
        or ""
    ).strip()
    refresh = str(raw.get("refresh_token") or cred.get("refresh_token") or "").strip()
    if not access and not refresh:
        return None
    typ = str(raw.get("type") or raw.get("platform") or "").lower()
    base = str(raw.get("base_url") or cred.get("base_url") or "").strip()
    is_grok = (
        typ in {"xai", "grok", "oauth"}
        or "grok" in base.lower()
        or "x.ai" in base.lower()
        or bool(refresh)
    )
    if not is_grok and not base:
        return None
    if "grok" not in base.lower() and "x.ai" not in base.lower() and typ not in {"xai", "grok"}:
        # 非 grok 也可刷新，但本页主打 grok
        if not refresh:
            return None
    email = str(raw.get("email") or cred.get("email") or "").strip()
    name = str(raw.get("name") or email or raw.get("sub") or "").strip()
    token_endpoint = str(raw.get("token_endpoint") or cred.get("token_endpoint") or DEFAULT_TOKEN_URL)
    meta = token_meta(access, str(raw.get("expired") or raw.get("expires_at") or ""))
    client_id = str(
        raw.get("client_id")
        or cred.get("client_id")
        or meta.get("client_id")
        or DEFAULT_CLIENT_ID
    )
    pl = _jwt_payload(access)
    if not email:
        email = str(pl.get("email") or "")
    return {
        "name": name or email or "grok-account",
        "email": email,
        "sub": str(raw.get("sub") or pl.get("sub") or ""),
        "base_url": base or DEFAULT_BASE_URL,
        "access_token": access,
        "refresh_token": refresh,
        "id_token": str(raw.get("id_token") or ""),
        "token_endpoint": token_endpoint or DEFAULT_TOKEN_URL,
        "client_id": client_id or DEFAULT_CLIENT_ID,
        "expired": raw.get("expired") or raw.get("expires_at") or meta.get("exp_iso") or "",
        "last_refresh": raw.get("last_refresh") or "",
        "auth_kind": str(raw.get("auth_kind") or "oauth"),
        "type": "xai",
        "platform": "xai",
        "source_file": source_file,
        "meta": meta,
        "headers": raw.get("headers") if isinstance(raw.get("headers"), dict) else {},
        "raw_keys": list(raw.keys()),
    }


def load_accounts_from_dir(dir_path: str, limit: int = 500) -> dict[str, Any]:
    root = Path(str(dir_path or "").strip()).expanduser()
    if not root.exists():
        return {"ok": False, "message": f"目录不存在: {root}", "items": []}
    files = []
    if root.is_file() and root.suffix.lower() == ".json":
        files = [root]
    else:
        files = sorted(root.rglob("*.json"))[: max(1, min(int(limit or 500), 2000))]
    items = []
    errors = []
    for f in files:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            # container
            if isinstance(obj, dict) and isinstance(obj.get("accounts"), list):
                for a in obj["accounts"]:
                    it = parse_account_obj(a, source_file=str(f))
                    if it:
                        items.append(it)
                continue
            if isinstance(obj, list):
                for a in obj:
                    it = parse_account_obj(a, source_file=str(f))
                    if it:
                        items.append(it)
                continue
            it = parse_account_obj(obj, source_file=str(f))
            if it:
                items.append(it)
        except Exception as e:
            errors.append(f"{f.name}: {e}")
    return {
        "ok": True,
        "dir": str(root),
        "files": len(files),
        "items": items,
        "count": len(items),
        "errors": errors[:20],
        "message": f"从 {len(files)} 个文件解析出 {len(items)} 个账号",
    }


def list_known_accounts(
    *,
    include_pool: bool = True,
    include_live: bool = True,
    pool_dir: str = "",
) -> dict[str, Any]:
    """汇总：号池目录 + account_pool + live_proxies 中的 Grok 账号。"""
    items: list[dict[str, Any]] = []
    seen = set()

    def add(it: dict[str, Any], origin: str) -> None:
        key = (it.get("email") or "") + "|" + (it.get("access_token") or "")[:24] + "|" + (it.get("sub") or "")
        if key in seen:
            return
        if not it.get("refresh_token") and not it.get("access_token"):
            return
        seen.add(key)
        row = dict(it)
        row["origin"] = origin
        items.append(row)

    # 1) 号池目录
    roots = []
    if pool_dir.strip():
        roots.append(Path(pool_dir).expanduser())
    else:
        # 项目根/号池
        proj = Path(__file__).resolve().parent.parent
        roots.append(proj / "号池")
        roots.append(proj / "data" / "号池")
    for r in roots:
        if r.exists():
            got = load_accounts_from_dir(str(r))
            for it in got.get("items") or []:
                add(it, f"file:{it.get('source_file') or r}")

    # 2) account_pool
    if include_pool:
        try:
            import api_pool

            api_pool.init_pool_db()
            # dump via list API shape
            from api_pool import connect  # type: ignore

            conn = connect()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM account_pool
                    WHERE lower(platform) IN ('xai','grok')
                       OR lower(account_type) IN ('oauth','xai')
                       OR base_url LIKE '%grok%'
                       OR base_url LIKE '%x.ai%'
                    ORDER BY id DESC
                    LIMIT 1000
                    """
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    extra = {}
                    try:
                        extra = json.loads(d.get("extra") or "{}")
                    except Exception:
                        extra = {}
                    # extra may only have boolean refresh_token flag
                    rt = extra.get("refresh_token")
                    if isinstance(rt, bool):
                        rt_val = str(extra.get("refresh_token_value") or "")
                        has_rt_flag = rt
                    else:
                        rt_val = str(rt or extra.get("refresh_token_value") or "").strip()
                        has_rt_flag = bool(rt_val)
                    it = {
                        "name": d.get("name") or d.get("email") or f"pool#{d.get('id')}",
                        "email": d.get("email") or "",
                        "sub": d.get("account_id") or "",
                        "base_url": d.get("base_url") or DEFAULT_BASE_URL,
                        "access_token": d.get("access_token") or d.get("api_key") or "",
                        "refresh_token": rt_val,
                        "has_refresh_flag": has_rt_flag or bool(extra.get("has_refresh_token")),
                        "token_endpoint": str(extra.get("token_endpoint") or DEFAULT_TOKEN_URL),
                        "client_id": str(extra.get("client_id") or DEFAULT_CLIENT_ID),
                        "expired": d.get("expires_at") or extra.get("expired") or "",
                        "last_refresh": extra.get("last_refresh") or "",
                        "source_file": str(extra.get("source_file") or ""),
                        "pool_id": d.get("id"),
                        "platform": d.get("platform") or "xai",
                        "account_type": d.get("account_type") or "oauth",
                        "status": d.get("status") or "",
                        "last_message": d.get("last_message") or "",
                    }
                    meta = token_meta(it["access_token"], it["expired"])
                    it["meta"] = meta
                    # 无真 refresh 时给出明确原因，方便前端提示
                    if not it["refresh_token"] and it.get("has_refresh_flag"):
                        it["refresh_missing_reason"] = (
                            "账户池导入时只保存了 has_refresh=true，未保存 refresh_token 明文。"
                            "请重新导入原始 xai JSON，或粘贴含 refresh_token 的完整账号。"
                        )
                    elif not it["refresh_token"]:
                        it["refresh_missing_reason"] = "记录中无 refresh_token"
                    add(it, f"pool:{d.get('id')}")
            finally:
                conn.close()
        except Exception as e:
            pass

    # 3) live_proxies grok
    if include_live:
        try:
            import api_db

            api_db.init_db()
            got = api_db.list_live_proxies(page=1, page_size=500, pool="active", hide_key=False)
            for it0 in got.get("items") or []:
                base = str(it0.get("base_url") or "")
                if "grok" not in base.lower() and "x.ai" not in base.lower() and (it0.get("mode") or "") != "xai_chat":
                    continue
                tok = str(it0.get("api_key") or "")
                it = {
                    "name": it0.get("name") or it0.get("note") or f"live#{it0.get('id')}",
                    "email": "",
                    "base_url": base or DEFAULT_BASE_URL,
                    "access_token": tok,
                    "refresh_token": "",  # live 表通常不存 refresh
                    "token_endpoint": DEFAULT_TOKEN_URL,
                    "client_id": DEFAULT_CLIENT_ID,
                    "live_id": it0.get("id"),
                    "mode": it0.get("mode") or "xai_chat",
                    "model_used": it0.get("model_used") or "",
                    "note": it0.get("note") or "",
                }
                it["meta"] = token_meta(tok)
                add(it, f"live:{it0.get('id')}")
        except Exception:
            pass

    # sort: expired first
    def sort_key(x: dict[str, Any]):
        m = x.get("meta") or {}
        exp = m.get("expired")
        if exp is True:
            return (0, x.get("name") or "")
        if exp is False:
            return (2, x.get("name") or "")
        return (1, x.get("name") or "")

    items.sort(key=sort_key)
    return {
        "ok": True,
        "count": len(items),
        "items": items,
        "message": f"共 {len(items)} 个 Grok 相关账号",
        "token_endpoint": DEFAULT_TOKEN_URL,
        "client_id": DEFAULT_CLIENT_ID,
        "default_base_url": DEFAULT_BASE_URL,
    }


def apply_refreshed_token(
    *,
    access_token: str,
    refresh_token: str = "",
    email: str = "",
    sub: str = "",
    base_url: str = "",
    pool_id: Any = None,
    live_id: Any = None,
    source_file: str = "",
    name: str = "",
) -> dict[str, Any]:
    """把新 token 写回 pool / live / 源 json（若有）。"""
    updated = {"pool": 0, "live": 0, "file": 0}
    messages = []
    access = str(access_token or "").strip()
    if not access:
        return {"ok": False, "message": "无 access_token 可写入"}

    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    # update pool by id or token/email
    try:
        import api_pool
        from api_pool import connect  # type: ignore

        api_pool.init_pool_db()
        conn = connect()
        try:
            if pool_id is not None and str(pool_id).isdigit():
                conn.execute(
                    """
                    UPDATE account_pool SET
                      access_token=?,
                      api_key=?,
                      base_url=COALESCE(NULLIF(base_url,''), ?),
                      status='pending',
                      last_message=?,
                      updated_at=datetime('now','localtime')
                    WHERE id=?
                    """,
                    (access, access, base, f"token refreshed @ {_now()}", int(pool_id)),
                )
                updated["pool"] += conn.total_changes
            else:
                # match old patterns
                if email:
                    conn.execute(
                        """
                        UPDATE account_pool SET access_token=?, api_key=?, last_message=?,
                          updated_at=datetime('now','localtime')
                        WHERE email=? AND (lower(platform) IN ('xai','grok') OR base_url LIKE '%grok%')
                        """,
                        (access, access, f"token refreshed @ {_now()}", email),
                    )
                    updated["pool"] += conn.total_changes
            conn.commit()
        finally:
            conn.close()
        if updated["pool"]:
            messages.append(f"账户池更新 {updated['pool']}")
    except Exception as e:
        messages.append(f"账户池写回跳过: {e}")

    # update live_proxies: by live_id or by base_url+old key unknown → insert/upsert new
    try:
        import api_db

        api_db.init_db()
        item = {
            "base_url": base,
            "api_key": access,
            "mode": "xai_chat",
            "mode_label": "xAI/Grok Chat",
            "model_used": "grok-4.5",
            "name": name or email or "grok-oauth",
            "note": f"grok re-login {_now()}" + (f" {email}" if email else ""),
            "last_status": "refreshed",
            "last_message": "access_token refreshed",
            "pool": "active",
            "gateway_enabled": 1,
        }
        r = api_db.upsert_proxy(item, pool="active")
        if r.get("ok"):
            updated["live"] = 1
            messages.append("活跃库已写入/更新")
            if live_id is not None:
                # 可选：旧 live 记录保留（不同 key 会是新行）
                pass
    except Exception as e:
        messages.append(f"活跃库写回跳过: {e}")

    # update source file if present and looks like xai account json
    if source_file:
        try:
            fp = Path(source_file)
            if fp.is_file():
                obj = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(obj, dict) and (obj.get("refresh_token") or obj.get("access_token")):
                    obj["access_token"] = access
                    if refresh_token:
                        obj["refresh_token"] = refresh_token
                    meta = token_meta(access)
                    if meta.get("exp_iso"):
                        # store Z style
                        obj["expired"] = meta["exp_iso"].replace(" UTC", "").strip().replace(" ", "T")
                        if not obj["expired"].endswith("Z"):
                            obj["expired"] = obj["expired"].replace(" ", "T")
                            if "+" not in obj["expired"]:
                                obj["expired"] = obj["expired"] + "Z" if "T" in obj["expired"] else obj["expired"]
                    obj["last_refresh"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    fp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    updated["file"] = 1
                    messages.append(f"已写回文件 {fp.name}")
        except Exception as e:
            messages.append(f"文件写回跳过: {e}")

    return {
        "ok": True,
        "updated": updated,
        "message": "；".join(messages) if messages else "已处理",
        "access_token_preview": access[:12] + "…",
        "meta": token_meta(access),
    }


def re_login_one(account: dict[str, Any], *, timeout: float = 20.0, pool_dir: str = "") -> dict[str, Any]:
    """刷新单个账号。"""
    if not isinstance(account, dict):
        return {"ok": False, "message": "account 无效"}
    # 若无 refresh，尝试按 email 从号池目录找回
    if not str(account.get("refresh_token") or "").strip():
        account = attach_refresh_from_pool_dir(account, pool_dir=pool_dir)
    refresh = str(account.get("refresh_token") or "").strip()
    if not refresh:
        reason = str(account.get("refresh_missing_reason") or "").strip()
        msg = reason or "该账号没有 refresh_token，无法静默续期。请用 grok-cli 重新登录后导入含 refresh_token 的 JSON。"
        return {
            "ok": False,
            "message": msg,
            "need_full_login": True,
            "email": account.get("email") or "",
            "name": account.get("name") or "",
            "hint": "可在左侧粘贴完整 xai JSON（含 refresh_token）→ 导入到列表 → 勾选后点登录",
        }
    client_id = str(account.get("client_id") or DEFAULT_CLIENT_ID)
    # 尝试从旧 access_token 解析 client_id
    if account.get("access_token"):
        m = token_meta(str(account.get("access_token")))
        if m.get("client_id"):
            client_id = str(m["client_id"])
    rr = refresh_access_token(
        refresh,
        token_endpoint=str(account.get("token_endpoint") or DEFAULT_TOKEN_URL),
        client_id=client_id,
        timeout=timeout,
    )
    if not rr.get("ok"):
        rr["email"] = account.get("email") or ""
        rr["name"] = account.get("name") or ""
        # revoked / invalid_grant 等必须完整重登；网络错误则不一定
        if rr.get("revoked") or rr.get("need_full_login"):
            rr["need_full_login"] = True
            if not rr.get("hint"):
                rr["hint"] = (
                    "refresh_token 已失效/被吊销。请用 grok-cli 对该邮箱完整重新登录，"
                    "再导入含新 refresh_token 的 JSON。"
                )
            # 同步账户池状态，避免反复点登录
            try:
                import api_pool

                pid = account.get("pool_id")
                if pid:
                    api_pool.update_check_result(
                        int(pid),
                        {
                            "status": "dead",
                            "last_message": str(rr.get("message") or "refresh revoked")[:300],
                            "latency_ms": 0,
                            "model_used": "",
                            "mode": "oauth_refresh",
                        },
                    )
            except Exception:
                pass
        else:
            rr["need_full_login"] = bool(rr.get("need_full_login"))
        return rr
    applied = apply_refreshed_token(
        access_token=str(rr.get("access_token") or ""),
        refresh_token=str(rr.get("refresh_token") or refresh),
        email=str(account.get("email") or ""),
        sub=str(account.get("sub") or ""),
        base_url=str(account.get("base_url") or DEFAULT_BASE_URL),
        pool_id=account.get("pool_id"),
        live_id=account.get("live_id"),
        source_file=str(account.get("source_file") or ""),
        name=str(account.get("name") or ""),
    )
    return {
        "ok": True,
        "message": f"重新登录成功 · {applied.get('message')}",
        "email": account.get("email") or "",
        "name": account.get("name") or "",
        "access_token": rr.get("access_token"),
        "refresh_token": rr.get("refresh_token"),
        "meta": rr.get("meta") or {},
        "applied": applied,
        "base_url": account.get("base_url") or DEFAULT_BASE_URL,
    }


def re_login_many(accounts: list[dict[str, Any]], *, timeout: float = 20.0, pool_dir: str = "") -> dict[str, Any]:
    results = []
    ok_n = 0
    for acc in accounts or []:
        r = re_login_one(acc, timeout=timeout, pool_dir=pool_dir)
        results.append(r)
        if r.get("ok"):
            ok_n += 1
    return {
        "ok": True,
        "total": len(results),
        "success": ok_n,
        "fail": len(results) - ok_n,
        "items": results,
        "message": f"完成 {len(results)} 个：成功 {ok_n} · 失败 {len(results) - ok_n}",
    }


def attach_refresh_from_pool_dir(account: dict[str, Any], pool_dir: str = "") -> dict[str, Any]:
    """按 email 在号池目录找原始 JSON，补上 refresh_token。"""
    if not isinstance(account, dict):
        return account
    if str(account.get("refresh_token") or "").strip():
        return account
    email = str(account.get("email") or "").strip().lower()
    if not email:
        return account
    roots = []
    if pool_dir.strip():
        roots.append(Path(pool_dir).expanduser())
    proj = Path(__file__).resolve().parent.parent
    roots.append(proj / "号池")
    for r in roots:
        if not r.exists():
            continue
        for f in r.rglob("*.json"):
            try:
                if email not in f.name.lower() and email not in f.read_text(encoding="utf-8", errors="ignore").lower():
                    # cheap filter by name first
                    if email.split("@")[0] not in f.name.lower():
                        continue
                obj = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(obj, dict):
                    continue
                fe = str(obj.get("email") or "").strip().lower()
                if fe != email and email.split("@")[0] not in f.name.lower():
                    continue
                rt = str(obj.get("refresh_token") or "").strip()
                if not rt:
                    continue
                account = dict(account)
                account["refresh_token"] = rt
                account["source_file"] = str(f)
                account["token_endpoint"] = str(obj.get("token_endpoint") or account.get("token_endpoint") or DEFAULT_TOKEN_URL)
                if obj.get("access_token"):
                    account["access_token"] = obj.get("access_token")
                if obj.get("base_url"):
                    account["base_url"] = obj.get("base_url")
                account["refresh_missing_reason"] = ""
                account["has_refresh_flag"] = True
                return account
            except Exception:
                continue
    return account

