"""``mcp`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from super_ai.api.deps import (
    McpConnectionMutationRequest,
    _current_user,
    _mcp_connection_payload,
    _mcp_connection_service,
)
from super_ai.auth.repositories import UserRecord
from super_ai.mcp_connections import McpConnectionError

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/mcp/connections")
async def list_mcp_connections(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    records = await _mcp_connection_service(request).list(owner_user_id=user.id)
    return success_response(
        request,
        {"items": [_mcp_connection_payload(record) for record in records]},
    )


@router.post("/mcp/connections")
async def create_mcp_connection(
    request: Request,
    body: McpConnectionMutationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record = await _mcp_connection_service(request).create(
            owner_user_id=user.id,
            **body.model_dump(),
        )
    except McpConnectionError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _mcp_connection_payload(record), status_code=201)


@router.put("/mcp/connections/{connection_id}")
async def update_mcp_connection(
    request: Request,
    connection_id: str,
    body: McpConnectionMutationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record = await _mcp_connection_service(request).update(
            owner_user_id=user.id,
            connection_id=connection_id,
            **body.model_dump(),
        )
    except McpConnectionError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _mcp_connection_payload(record))


@router.delete("/mcp/connections/{connection_id}")
async def delete_mcp_connection(
    request: Request,
    connection_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    deleted = await _mcp_connection_service(request).delete(
        owner_user_id=user.id,
        connection_id=connection_id,
    )
    if not deleted:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, {"deleted": True, "connectionId": connection_id})


@router.post("/mcp/connections/{connection_id}:check")
async def check_mcp_connection(
    request: Request,
    connection_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record, tools = await _mcp_connection_service(request).check(
            owner_user_id=user.id,
            connection_id=connection_id,
        )
    except McpConnectionError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(
        request,
        {
            "connection": _mcp_connection_payload(record),
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                    "serverName": tool.server_name,
                }
                for tool in tools
            ],
        },
    )
