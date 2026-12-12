"""``feedback`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from super_ai.api.deps import (
    UpsertFeedbackRequest,
    _current_user,
    _feedback_service,
    _user_feedback_payload,
)
from super_ai.auth.repositories import UserRecord
from super_ai.feedback import FeedbackError

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/feedback")
async def list_feedback(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
    target_type: Annotated[str, Query(alias="targetType")],
    target_id: Annotated[str, Query(alias="targetId")],
) -> object:
    try:
        feedback = await _feedback_service(request).list_for_target(
            owner_user_id=user.id,
            target_type=target_type,
            target_id=target_id,
        )
    except FeedbackError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(
        request,
        {"items": [_user_feedback_payload(item) for item in feedback]},
    )


@router.post("/feedback")
async def upsert_feedback(
    request: Request,
    body: UpsertFeedbackRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        feedback = await _feedback_service(request).upsert(
            owner_user_id=user.id,
            target_type=body.target_type,
            target_id=body.target_id,
            subject_id=body.subject_id,
            rating=body.rating,
            reason=body.reason,
            comment=body.comment,
            correction=body.correction,
        )
    except FeedbackError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    return success_response(request, _user_feedback_payload(feedback))


@router.delete("/feedback/{feedback_id}")
async def delete_feedback(
    request: Request,
    feedback_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        deleted = await _feedback_service(request).delete(
            owner_user_id=user.id,
            feedback_id=feedback_id,
        )
    except FeedbackError as exc:
        raise ApiErrorException(exc.code, exc.message) from exc
    if not deleted:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, {"deleted": True, "feedbackId": feedback_id})
