"""``jobs`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request

from super_ai.api.deps import (
    _background_job_payload,
    _background_job_repository,
    _background_job_runtime,
    _cancel_background_resource,
    _current_user,
)
from super_ai.auth.repositories import UserRecord

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/background-jobs")
async def list_background_jobs(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    jobs = await _background_job_repository(request).list(owner_user_id=user.id)
    return success_response(request, {"items": [_background_job_payload(job) for job in jobs]})


@router.get("/background-jobs/{job_id}")
async def get_background_job(
    request: Request,
    job_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    job = await _background_job_repository(request).get(
        owner_user_id=user.id,
        job_id=job_id,
    )
    if job is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, _background_job_payload(job))


@router.post("/background-jobs/{job_id}:cancel")
async def cancel_background_job(
    request: Request,
    job_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    job = await _background_job_repository(request).request_cancel(
        owner_user_id=user.id,
        job_id=job_id,
    )
    if job is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    await _cancel_background_resource(request, job)
    return success_response(request, _background_job_payload(job))


@router.post("/background-jobs/{job_id}:retry")
async def retry_background_job(
    request: Request,
    job_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    job = await _background_job_repository(request).retry(
        owner_user_id=user.id,
        source_job_id=job_id,
        new_job_id=f"job_{uuid4().hex}",
    )
    if job is None:
        raise ApiErrorException("BUSINESS_CONFLICT")
    await _background_job_runtime(request).start()
    return success_response(request, _background_job_payload(job), status_code=202)
