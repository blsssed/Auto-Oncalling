"""``prometheus`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from super_ai.api.deps import (
    PrometheusInstantQueryRequest,
    PrometheusRangeQueryRequestModel,
    PrometheusSourceMutationRequest,
    _current_user,
    _prometheus_query_payload,
    _prometheus_source_payload,
    _prometheus_source_service,
)
from super_ai.auth.repositories import UserRecord
from super_ai.prometheus_sources import PrometheusSourceError

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/prometheus/sources")
async def list_prometheus_sources(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    records = await _prometheus_source_service(request).list(owner_user_id=user.id)
    return success_response(
        request,
        {"items": [_prometheus_source_payload(record) for record in records]},
    )


@router.post("/prometheus/sources")
async def create_prometheus_source(
    request: Request,
    body: PrometheusSourceMutationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record = await _prometheus_source_service(request).create(
            owner_user_id=user.id,
            **body.model_dump(),
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _prometheus_source_payload(record), status_code=201)


@router.put("/prometheus/sources/{source_id}")
async def update_prometheus_source(
    request: Request,
    source_id: str,
    body: PrometheusSourceMutationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record = await _prometheus_source_service(request).update(
            owner_user_id=user.id,
            source_id=source_id,
            **body.model_dump(),
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _prometheus_source_payload(record))


@router.delete("/prometheus/sources/{source_id}")
async def delete_prometheus_source(
    request: Request,
    source_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    deleted = await _prometheus_source_service(request).delete(
        owner_user_id=user.id,
        source_id=source_id,
    )
    if not deleted:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, {"deleted": True, "sourceId": source_id})


@router.post("/prometheus/sources/{source_id}:check")
async def check_prometheus_source(
    request: Request,
    source_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        record = await _prometheus_source_service(request).check(
            owner_user_id=user.id,
            source_id=source_id,
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(
        request,
        {
            "source": _prometheus_source_payload(record),
            "check": {
                "ok": record.last_check_ok,
                "error": record.last_error,
                "checkedAt": (
                    record.last_checked_at.isoformat() if record.last_checked_at else None
                ),
            },
        },
    )


@router.get("/prometheus/labels/{label}/values")
async def list_prometheus_label_values(
    request: Request,
    label: str,
    user: Annotated[UserRecord, Depends(_current_user)],
    source_id: Annotated[str, Query(alias="sourceId", min_length=1, max_length=80)],
) -> object:
    try:
        _record, values = await _prometheus_source_service(request).label_values(
            owner_user_id=user.id,
            source_id=source_id,
            label=label,
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, {"label": label, "values": values})


@router.post("/prometheus/query")
async def run_prometheus_instant_query(
    request: Request,
    body: PrometheusInstantQueryRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    at_seconds = body.time_ms / 1000 if body.time_ms is not None else None
    try:
        _record, series = await _prometheus_source_service(request).query_instant(
            owner_user_id=user.id,
            source_id=body.source_id,
            query=body.query,
            at_seconds=at_seconds,
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _prometheus_query_payload(body.query, series))


@router.post("/prometheus/query-range")
async def run_prometheus_range_query(
    request: Request,
    body: PrometheusRangeQueryRequestModel,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        _record, series = await _prometheus_source_service(request).query_range(
            owner_user_id=user.id,
            source_id=body.source_id,
            query=body.query,
            start_seconds=body.start_ms / 1000,
            end_seconds=body.end_ms / 1000,
            step_seconds=body.step_seconds,
        )
    except PrometheusSourceError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    payload = _prometheus_query_payload(body.query, series)
    payload["startMs"] = body.start_ms
    payload["endMs"] = body.end_ms
    payload["stepSeconds"] = body.step_seconds
    return success_response(request, payload)
