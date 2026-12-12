"""``knowledge`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from super_ai.api.deps import (
    _current_user,
    _decode_indexable_document,
    _delete_document_vectors,
    _document_chunking_payload,
    _document_index_task_payload,
    _ensure_knowledge_base_access,
    _knowledge_document_payload,
    _memory_repositories,
    _parse_chunking_configuration,
    _runtime_chunk_overlap,
    _runtime_chunk_size,
    _schedule_index_task,
    _validate_upload,
)
from super_ai.auth.repositories import UserRecord
from super_ai.documents import (
    chunk_document_text,
    extract_indexable_text,
)

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/knowledge-bases")
async def list_knowledge_bases(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    return success_response(
        request,
        {
            "items": [
                {
                    "id": f"kb_{user.id}",
                    "name": "Personal knowledge base",
                    "ownerUserId": user.id,
                }
            ]
        },
    )


@router.get("/knowledge-bases/{knowledge_base_id}/documents")
async def list_knowledge_documents(
    request: Request,
    knowledge_base_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    documents = await _memory_repositories(request).documents.list_documents(
        owner_user_id=user.id,
        knowledge_base_id=knowledge_base_id,
    )
    return success_response(
        request,
        {"items": [_knowledge_document_payload(document) for document in documents]},
    )


@router.post("/knowledge-bases/{knowledge_base_id}/documents")
async def upload_knowledge_document(
    request: Request,
    knowledge_base_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
    file: Annotated[UploadFile, File()],
    overwrite: Annotated[bool, Form()] = False,
    chunking: Annotated[str, Form()] = "",
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    content = await file.read()
    try:
        _validate_upload(file, content)
        try:
            indexable_text = extract_indexable_text(file.filename or "document", content)
        except ValueError as exc:
            raise ApiErrorException("VALIDATION_INVALID_ARGUMENT", str(exc)) from exc
        chunking_configuration = _parse_chunking_configuration(chunking)
        content_hash = f"sha256:{sha256(content).hexdigest()}"
        repositories = _memory_repositories(request)
        duplicate = await repositories.documents.find_active_by_hash(
            owner_user_id=user.id,
            knowledge_base_id=knowledge_base_id,
            content_hash=content_hash,
        )
        if duplicate is not None and not overwrite:
            raise ApiErrorException("BUSINESS_CONFLICT")
        if duplicate is not None:
            _delete_document_vectors(
                request,
                tenant_id=user.id,
                knowledge_base_id=knowledge_base_id,
                document_id=duplicate.id,
            )
            await repositories.documents.mark_document_deleted(
                owner_user_id=user.id,
                knowledge_base_id=knowledge_base_id,
                document_id=duplicate.id,
            )
        document = await repositories.documents.create_document(
            owner_user_id=user.id,
            document_id=f"doc_{uuid4().hex}",
            knowledge_base_id=knowledge_base_id,
            filename=file.filename or "document",
            size_bytes=len(content),
            mime_type=file.content_type or "application/octet-stream",
            content_hash=content_hash,
            metadata={
                "upload": "user-selected",
                "indexableText": indexable_text,
                "chunking": chunking_configuration,
            },
        )
    finally:
        await file.close()
    return success_response(
        request,
        {
            "document": _knowledge_document_payload(document),
            "duplicateOfDocumentId": duplicate.id if duplicate is not None else None,
            "overwrite": overwrite,
        },
        status_code=201,
    )


@router.get("/knowledge-bases/{knowledge_base_id}/documents/{document_id}")
async def get_knowledge_document(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    document = await _memory_repositories(request).documents.get_document(
        owner_user_id=user.id,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
    )
    if document is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, _knowledge_document_payload(document))


@router.get("/knowledge-bases/{knowledge_base_id}/documents/{document_id}/chunk-preview")
async def get_document_chunk_preview(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    document = await _memory_repositories(request).documents.get_document(
        owner_user_id=user.id, knowledge_base_id=knowledge_base_id, document_id=document_id
    )
    if document is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    configuration = _document_chunking_payload(document)
    chunks = chunk_document_text(
        _decode_indexable_document(document),
        strategy=cast(str, configuration["strategy"]),
        chunk_size=_runtime_chunk_size(configuration),
        chunk_overlap=_runtime_chunk_overlap(configuration),
    )
    return success_response(
        request,
        {
            "preview": {
                "configuration": configuration,
                "totalChunks": len(chunks),
                "truncated": len(chunks) > 12,
                "items": [
                    {
                        "index": item.index,
                        "characterCount": len(item.content),
                        "excerpt": item.content[:400],
                        **({"headingPath": item.heading_path} if item.heading_path else {}),
                    }
                    for item in chunks[:12]
                ],
            }
        },
    )


@router.delete("/knowledge-bases/{knowledge_base_id}/documents/{document_id}")
async def delete_knowledge_document(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    repositories = _memory_repositories(request)
    document = await repositories.documents.get_document(
        owner_user_id=user.id,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
    )
    if document is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    _delete_document_vectors(
        request,
        tenant_id=user.id,
        knowledge_base_id=knowledge_base_id,
        document_id=document.id,
    )
    deleted = await repositories.documents.mark_document_deleted(
        owner_user_id=user.id,
        knowledge_base_id=knowledge_base_id,
        document_id=document.id,
    )
    if deleted is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, {"deleted": True, "documentId": document.id})


@router.post("/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks")
async def create_document_index_task(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    document = await _memory_repositories(request).documents.get_document(
        owner_user_id=user.id,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
    )
    if document is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    task = await _memory_repositories(request).document_index_tasks.create_task(
        owner_user_id=user.id,
        task_id=f"index_task_{uuid4().hex}",
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        status="pending",
    )
    await _schedule_index_task(request, owner_user_id=user.id, task_id=task.id)
    return success_response(
        request,
        {"task": _document_index_task_payload(task), "scheduled": True},
        status_code=202,
    )


@router.get("/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks/{task_id}")
async def get_document_index_task(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    task_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    task = await _memory_repositories(request).document_index_tasks.get_task(
        owner_user_id=user.id,
        task_id=task_id,
    )
    if (
        task is None
        or task.knowledge_base_id != knowledge_base_id
        or task.document_id != document_id
    ):
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, _document_index_task_payload(task))


@router.post(
    "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks/{task_id}:retry"
)
async def retry_document_index_task(
    request: Request,
    knowledge_base_id: str,
    document_id: str,
    task_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    _ensure_knowledge_base_access(user, knowledge_base_id)
    previous = await _memory_repositories(request).document_index_tasks.get_task(
        owner_user_id=user.id,
        task_id=task_id,
    )
    if (
        previous is None
        or previous.knowledge_base_id != knowledge_base_id
        or previous.document_id != document_id
    ):
        raise ApiErrorException("AUTH_FORBIDDEN")
    if previous.status != "failed":
        raise ApiErrorException("BUSINESS_CONFLICT")
    task = await _memory_repositories(request).document_index_tasks.create_retry(
        owner_user_id=user.id,
        task_id=f"index_task_{uuid4().hex}",
        retry_of_task_id=previous.id,
    )
    await _schedule_index_task(request, owner_user_id=user.id, task_id=task.id)
    return success_response(
        request,
        {
            "task": _document_index_task_payload(task),
            "retriedFromTaskId": previous.id,
            "scheduled": True,
        },
        status_code=202,
    )
