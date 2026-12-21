"""Authentication, personal OKX credentials, and admin user management endpoints."""

from __future__ import annotations

import time
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from pydantic import BaseModel

from pods_store import load_pods_config
from users_store import UserRecord
from users_store import resolve_tenant_workspace
from web import state as st

router = APIRouter()


class AuthLoginPayload(BaseModel):
    username: str
    password: str


class AuthRegisterPayload(BaseModel):
    username: str
    password: str
    display_name: str = ""


class ChangePasswordPayload(BaseModel):
    current_password: str
    new_password: str


class AdminCreateUserPayload(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: Literal["user", "admin"] = "user"


class AdminUpdateUserPayload(BaseModel):
    display_name: str | None = None
    role: Literal["user", "admin"] | None = None
    is_active: bool | None = None
    password: str | None = None


class CredentialsPayload(BaseModel):
    api_key: str | None = None
    api_secret: str | None = None
    api_passphrase: str | None = None
    proxy_url: str | None = None
    allowed_coins: str | None = None


@router.get("/api/auth/status")
def api_auth_status(request: Request) -> dict[str, Any]:
    user = st.resolve_request_user(request)
    return {
        "auth_enabled": True,
        "authenticated": user is not None,
        "has_users": st.users_db.has_any_users(),
        "allow_register": True,
        "username": user.username if user is not None else None,
        "user": user.to_public_dict() if user is not None else None,
    }


@router.post("/api/auth/register")
def api_auth_register(payload: AuthRegisterPayload, request: Request, response: Response) -> dict[str, Any]:
    ip = st.client_ip(request)
    now = time.time()
    with st.REG_RATE_LOCK:
        recent = [t for t in st.REGISTER_ATTEMPTS.get(ip, []) if now - t < st.REG_RATE_WINDOW]
        if len(recent) >= st.REG_RATE_MAX_ATTEMPTS:
            st.REGISTER_ATTEMPTS[ip] = recent
            raise HTTPException(status_code=429, detail="该 IP 注册请求过于频繁，请稍后再试")
        recent.append(now)
        st.REGISTER_ATTEMPTS[ip] = recent

    try:
        user = st.users_db.register_user(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
            env_data=st.read_env_fn(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    st.set_session_cookie(response, request, user)
    return {"ok": True, "username": user.username, "user": user.to_public_dict()}


@router.post("/api/auth/login")
def api_auth_login(payload: AuthLoginPayload, request: Request, response: Response) -> dict[str, Any]:
    ip = st.client_ip(request)
    now = time.time()
    with st.AUTH_FAIL_LOCK:
        recent = [t for t in st.AUTH_FAILURES.get(ip, []) if now - t < st.AUTH_RATE_WINDOW]
        st.AUTH_FAILURES[ip] = recent
        if len(recent) >= st.AUTH_RATE_MAX_FAILS:
            raise HTTPException(status_code=429, detail="登录失败次数过多，请 5 分钟后再试")

    user, err_reason = st.users_db.authenticate(payload.username, payload.password)
    if user is None:
        if err_reason == "disabled":
            raise HTTPException(status_code=403, detail="该账号已被管理员禁用，请联系管理员")
        with st.AUTH_FAIL_LOCK:
            recent = [t for t in st.AUTH_FAILURES.get(ip, []) if now - t < st.AUTH_RATE_WINDOW]
            recent.append(now)
            st.AUTH_FAILURES[ip] = recent
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    with st.AUTH_FAIL_LOCK:
        st.AUTH_FAILURES.pop(ip, None)

    st.set_session_cookie(response, request, user)
    return {"ok": True, "username": user.username, "user": user.to_public_dict()}


@router.post("/api/auth/logout")
def api_auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(key=st.AUTH_COOKIE_NAME, path="/")
    return {"ok": True}


@router.post("/api/auth/change-password")
def api_auth_change_password(
    payload: ChangePasswordPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    try:
        st.users_db.change_password(user.id, payload.current_password, payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "message": "登录密码已更新"}


@router.get("/api/admin/users")
def api_admin_list_users(_admin: UserRecord = Depends(st.require_admin)) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for u in st.users_db.list_users():
        ws = resolve_tenant_workspace(st.ROOT_DIR, u)
        creds = st.users_db.get_masked_credentials(u.id)
        pod_count = 0
        enabled_pod_count = 0
        if ws.pods_path.exists():
            try:
                cfg = load_pods_config(ws.pods_path, create_if_missing=False)
                pod_count = len(cfg.pods)
                enabled_pod_count = len(cfg.enabled_pods())
            except Exception:
                pass
        proc_st = st.get_proc_mgr(ws).status()
        items.append(
            {
                **u.to_public_dict(),
                "all_configured": bool(creds["all_configured"]),
                "api_key_masked": creds["api_key_masked"],
                "pod_count": pod_count,
                "enabled_pod_count": enabled_pod_count,
                "running_pod_count": int(proc_st.get("running_count", 0)),
            }
        )
    return {"users": items}


@router.post("/api/admin/users")
def api_admin_create_user(
    payload: AdminCreateUserPayload,
    _admin: UserRecord = Depends(st.require_admin),
) -> dict[str, Any]:
    try:
        created = st.users_db.create_user(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
            role=payload.role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "user": created.to_public_dict()}


@router.patch("/api/admin/users/{user_id}")
def api_admin_update_user(
    user_id: int,
    payload: AdminUpdateUserPayload,
    admin_user: UserRecord = Depends(st.require_admin),
) -> dict[str, Any]:
    target = st.users_db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"未找到用户 ID: {user_id}")
    if user_id == admin_user.id:
        if payload.is_active is False:
            raise HTTPException(status_code=400, detail="不能禁用当前登录的管理员账号")
        if payload.role == "user":
            raise HTTPException(status_code=400, detail="不能降级当前登录的管理员账号")

    try:
        updated = st.users_db.update_user(
            user_id,
            display_name=payload.display_name,
            role=payload.role,
            is_active=payload.is_active,
            new_password=payload.password,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    warning = ""
    if not updated.is_active:
        ws = resolve_tenant_workspace(st.ROOT_DIR, updated)
        running_cnt = int(st.get_proc_mgr(ws).status().get("running_count", 0))
        if running_cnt > 0:
            warning = f"账号已禁用（无法继续登录），但该用户仍有 {running_cnt} 个运行中的独立仓尚未自动强停。"
    return {"ok": True, "user": updated.to_public_dict(), "warning": warning}


@router.delete("/api/admin/users/{user_id}")
def api_admin_delete_user(
    user_id: int,
    admin_user: UserRecord = Depends(st.require_admin),
) -> dict[str, Any]:
    if user_id == admin_user.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    target = st.users_db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"未找到用户 ID: {user_id}")
    if target.is_legacy_owner:
        raise HTTPException(status_code=400, detail="初始管理员账号不可删除")

    ws = resolve_tenant_workspace(st.ROOT_DIR, target)
    running_cnt = int(st.get_proc_mgr(ws).status().get("running_count", 0))
    if running_cnt > 0:
        raise HTTPException(status_code=400, detail=f"该用户仍有 {running_cnt} 个运行中的独立仓，请先停止后再删除")

    with st.PROC_MGRS_LOCK:
        st.PROC_MGRS.pop(user_id, None)
    try:
        st.users_db.delete_user(user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/api/credentials")
def api_get_credentials(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.users_db.get_masked_credentials(user.id)


@router.post("/api/credentials")
def api_save_credentials(
    payload: CredentialsPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    with st.gate(user.is_legacy_owner):
        st.ensure_free(user.is_legacy_owner)
        res = st.users_db.save_credentials(
            user.id,
            api_key=payload.api_key,
            api_secret=payload.api_secret,
            api_passphrase=payload.api_passphrase,
            proxy_url=payload.proxy_url,
            allowed_coins=payload.allowed_coins,
        )
    st.invalidate_okx_capabilities_cache(user.id)
    return res
