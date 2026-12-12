"""``auth`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from super_ai.api.deps import (
    BearerCredentials,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
    _api_error,
    _auth_result_payload,
    _auth_service,
    _bearer_token,
    _current_user,
    _user_payload,
)
from super_ai.auth.repositories import UserRecord
from super_ai.auth.service import AuthError

from ..responses import success_response

router = APIRouter()


@router.post("/auth/register")
async def register(request: Request, body: RegisterRequest) -> object:
    service = _auth_service(request)
    try:
        result = await service.register(
            email=body.email,
            display_name=body.display_name,
            password=body.password,
        )
    except AuthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, _auth_result_payload(result), status_code=201)


@router.post("/auth/login")
async def login(request: Request, body: LoginRequest) -> object:
    service = _auth_service(request)
    client_ip = request.client.host if request.client is not None else None
    try:
        result = await service.login(
            email=body.email,
            password=body.password,
            client_ip=client_ip,
        )
    except AuthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, _auth_result_payload(result))


@router.post("/auth/logout")
async def logout(
    request: Request,
    credentials: BearerCredentials,
) -> object:
    token = _bearer_token(credentials)
    try:
        await _auth_service(request).logout(token)
    except AuthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, {"revoked": True})


@router.get("/auth/me")
async def current_user(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    return success_response(request, _user_payload(user))


@router.put("/auth/profile")
async def update_profile(
    request: Request,
    body: UpdateProfileRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        updated = await _auth_service(request).update_profile(
            user_id=user.id,
            display_name=body.display_name,
        )
    except AuthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, _user_payload(updated))


@router.put("/auth/password")
async def change_password(
    request: Request,
    body: ChangePasswordRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    # 改密码成功会吊销该用户全部会话（含当前），前端需引导重新登录。
    try:
        await _auth_service(request).change_password(
            user_id=user.id,
            current_password=body.current_password,
            new_password=body.new_password,
        )
    except AuthError as exc:
        raise _api_error(exc) from exc
    return success_response(request, {"changed": True})
