"""``chat`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import StreamingResponse

from super_ai.api.deps import (
    AppendChatMessageRequest,
    CreateChatPromptRequest,
    CreateChatSessionRequest,
    StreamChatMessageRequest,
    UpdateChatAssemblyConfigurationRequest,
    UpdateChatMemoryRequest,
    UpdateChatPromptRequest,
    _accessible_knowledge_base_ids,
    _agent_tool_call_audit_payload,
    _chat_agent_runner,
    _chat_configuration_payload,
    _chat_configuration_repository,
    _chat_memory_context,
    _chat_memory_service,
    _chat_message_payload,
    _chat_prompt_payload,
    _chat_prompt_repository,
    _chat_session_payload,
    _chat_skill_payload,
    _chat_skill_repository,
    _context_window_tokens,
    _current_user,
    _maybe_generate_chat_title,
    _memory_repositories,
    _normalize_chat_title,
    _read_chat_configuration,
)
from super_ai.api.sse import sse_response
from super_ai.auth.repositories import UserRecord
from super_ai.chat import (
    ChatStreamingService,
    encode_sse,
)
from super_ai.chat.configuration import (
    DEFAULT_CHAT_PROMPT_CONTENT,
    DEFAULT_CHAT_PROMPT_LABEL,
    validate_chat_prompt_content,
    validate_skill_upload,
)
from super_ai.chat.memory import (
    SUPPORTED_CHAT_MEMORY_MODES,
    ChatContextLimitReached,
)

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.post("/chat/sessions")
async def create_chat_session(
    request: Request,
    body: CreateChatSessionRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    title = _normalize_chat_title(body.title)
    repositories = _memory_repositories(request)
    session = await repositories.chat.create_session(
        owner_user_id=user.id,
        session_id=f"chat_{uuid4().hex}",
        title=title,
    )
    return success_response(
        request,
        _chat_session_payload(session, _context_window_tokens(request)),
        status_code=201,
    )


@router.get("/chat/configuration")
async def get_chat_configuration(
    request: Request, user: Annotated[UserRecord, Depends(_current_user)]
) -> object:
    prompts, skills, record = await _read_chat_configuration(request, owner_user_id=user.id)
    return success_response(request, _chat_configuration_payload(prompts, skills, record))


@router.put("/chat/configuration")
async def update_chat_configuration(
    request: Request,
    body: UpdateChatAssemblyConfigurationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    prompt_repository = _chat_prompt_repository(request)
    skill_repository = _chat_skill_repository(request)
    configuration_repository = _chat_configuration_repository(request)
    prompt = await prompt_repository.get(
        owner_user_id=user.id,
        prompt_id=body.system_prompt_id,
    )
    if prompt is None:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT")
    skill_ids = list(dict.fromkeys(body.skill_ids))
    for skill_id in skill_ids:
        skill = await skill_repository.get(owner_user_id=user.id, skill_id=skill_id)
        if skill is None:
            raise ApiErrorException("VALIDATION_INVALID_ARGUMENT")
    await configuration_repository.update(
        owner_user_id=user.id,
        system_prompt_id=prompt.id,
        skill_ids=skill_ids,
    )
    prompts, skills, record = await _read_chat_configuration(request, owner_user_id=user.id)
    return success_response(request, _chat_configuration_payload(prompts, skills, record))


@router.post("/chat/prompts")
async def create_chat_prompt(
    request: Request,
    body: CreateChatPromptRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        label, content = validate_chat_prompt_content(body.label, body.content)
    except ValueError as exc:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT", str(exc)) from exc
    prompt = await _chat_prompt_repository(request).create(
        owner_user_id=user.id,
        prompt_id=f"prompt_{uuid4().hex}",
        label=label,
        content=content,
    )
    return success_response(request, _chat_prompt_payload(prompt), status_code=201)


@router.put("/chat/prompts/{prompt_id}")
async def update_chat_prompt(
    request: Request,
    prompt_id: str,
    body: UpdateChatPromptRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        label, content = validate_chat_prompt_content(body.label, body.content)
    except ValueError as exc:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT", str(exc)) from exc
    prompt = await _chat_prompt_repository(request).update(
        owner_user_id=user.id,
        prompt_id=prompt_id,
        label=label,
        content=content,
    )
    if prompt is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, _chat_prompt_payload(prompt))


@router.delete("/chat/prompts/{prompt_id}")
async def delete_chat_prompt(
    request: Request,
    prompt_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    prompt_repository = _chat_prompt_repository(request)
    configuration_repository = _chat_configuration_repository(request)
    target = await prompt_repository.get(owner_user_id=user.id, prompt_id=prompt_id)
    if target is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    deleted = await prompt_repository.delete(owner_user_id=user.id, prompt_id=prompt_id)
    default_prompt = await prompt_repository.ensure_default(
        owner_user_id=user.id,
        label=DEFAULT_CHAT_PROMPT_LABEL,
        content=DEFAULT_CHAT_PROMPT_CONTENT,
    )
    configuration = await configuration_repository.get_or_create(
        owner_user_id=user.id,
        system_prompt_id=default_prompt.id,
        skill_ids=[],
    )
    if configuration.system_prompt_id == prompt_id:
        await configuration_repository.update(
            owner_user_id=user.id,
            system_prompt_id=default_prompt.id,
            skill_ids=configuration.skill_ids,
        )
    return success_response(request, {"promptId": prompt_id, "deleted": deleted})


@router.post("/chat/skills")
async def upload_chat_skill(
    request: Request,
    file: Annotated[UploadFile, File()],
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    content = await file.read()
    try:
        validated = validate_skill_upload(file.filename, content)
        skill = await _chat_skill_repository(request).create(
            owner_user_id=user.id,
            skill_id=f"skill_{uuid4().hex}",
            filename=validated.filename,
            name=validated.name,
            description=validated.description,
            content=validated.content,
            size_bytes=len(content),
        )
    except ValueError as exc:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT", str(exc)) from exc
    return success_response(request, _chat_skill_payload(skill), status_code=201)


@router.delete("/chat/skills/{skill_id}")
async def delete_chat_skill(
    request: Request,
    skill_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    deleted = await _chat_skill_repository(request).delete(
        owner_user_id=user.id,
        skill_id=skill_id,
    )
    if not deleted:
        raise ApiErrorException("AUTH_FORBIDDEN")
    configuration_repository = _chat_configuration_repository(request)
    default_prompt = await _chat_prompt_repository(request).ensure_default(
        owner_user_id=user.id,
        label=DEFAULT_CHAT_PROMPT_LABEL,
        content=DEFAULT_CHAT_PROMPT_CONTENT,
    )
    configuration = await configuration_repository.get_or_create(
        owner_user_id=user.id,
        system_prompt_id=default_prompt.id,
        skill_ids=[],
    )
    skill_ids = [item for item in configuration.skill_ids if item != skill_id]
    if skill_ids != configuration.skill_ids:
        await configuration_repository.update(
            owner_user_id=user.id,
            system_prompt_id=configuration.system_prompt_id,
            skill_ids=skill_ids,
        )
    return success_response(request, {"skillId": skill_id, "deleted": True})


@router.get("/chat/sessions")
async def list_chat_sessions(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    sessions = await _memory_repositories(request).chat.list_sessions(owner_user_id=user.id)
    return success_response(
        request,
        {
            "items": [
                _chat_session_payload(session, _context_window_tokens(request))
                for session in sessions
            ]
        },
    )


@router.get("/chat/sessions/{session_id}")
async def get_chat_session(
    request: Request,
    session_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    messages = await repositories.chat.list_messages(
        owner_user_id=user.id,
        session_id=session.id,
    )
    return success_response(
        request,
        {
            "session": _chat_session_payload(session, _context_window_tokens(request)),
            "messages": [_chat_message_payload(message) for message in messages],
        },
    )


@router.get("/chat/sessions/{session_id}/tool-call-audits")
async def list_chat_tool_call_audits(
    request: Request,
    session_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if session is None or repositories.tool_call_audits is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    audits = await repositories.tool_call_audits.list_for_chat_session(
        owner_user_id=user.id,
        chat_session_id=session.id,
    )
    return success_response(
        request,
        {"items": [_agent_tool_call_audit_payload(audit) for audit in audits]},
    )


@router.put("/chat/sessions/{session_id}/memory")
async def update_chat_memory(
    request: Request,
    session_id: str,
    body: UpdateChatMemoryRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    if body.mode not in SUPPORTED_CHAT_MEMORY_MODES:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT")
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(owner_user_id=user.id, session_id=session_id)
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    history = await repositories.chat.list_messages(
        owner_user_id=user.id, session_id=session_id
    )
    service, prompt = await _chat_memory_context(request, owner_user_id=user.id)
    updated = await service.set_mode(
        owner_user_id=user.id,
        session=session,
        mode=body.mode,
        history=history,
        system_prompt=prompt,
    )
    return success_response(
        request, _chat_session_payload(updated, service.context_window_tokens)
    )


@router.post("/chat/sessions/{session_id}/memory:compact")
async def compact_chat_memory(
    request: Request,
    session_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(owner_user_id=user.id, session_id=session_id)
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    history = await repositories.chat.list_messages(
        owner_user_id=user.id, session_id=session_id
    )
    service, prompt = await _chat_memory_context(request, owner_user_id=user.id)
    updated = await service.compact(
        owner_user_id=user.id,
        session=session,
        history=history,
        system_prompt=prompt,
    )
    return success_response(
        request, _chat_session_payload(updated, service.context_window_tokens)
    )


@router.post("/chat/sessions/{session_id}/messages")
async def append_chat_message(
    request: Request,
    session_id: str,
    body: AppendChatMessageRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    if body.role == "user":
        history = await repositories.chat.list_messages(
            owner_user_id=user.id, session_id=session.id
        )
        service, prompt = await _chat_memory_context(request, owner_user_id=user.id)
        try:
            await service.prepare_message(
                owner_user_id=user.id,
                session=session,
                history=history,
                system_prompt=prompt,
                content=body.content,
            )
        except ChatContextLimitReached as exc:
            raise ApiErrorException("CHAT_CONTEXT_LIMIT_REACHED") from exc
    message = await repositories.chat.append_message(
        owner_user_id=user.id,
        message_id=f"message_{uuid4().hex}",
        session_id=session.id,
        role=body.role,
        content=body.content,
        metadata=body.metadata,
    )
    updated_session = await _maybe_generate_chat_title(
        repositories,
        user_id=user.id,
        session=session,
        message_role=body.role,
        message_content=body.content,
    )
    return success_response(
        request,
        {
            "session": _chat_session_payload(updated_session, _context_window_tokens(request)),
            "message": _chat_message_payload(message),
        },
        status_code=201,
    )


@router.post("/chat/sessions/{session_id}/messages:stream")
async def stream_chat_message(
    request: Request,
    session_id: str,
    body: StreamChatMessageRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> StreamingResponse:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    service = ChatStreamingService(
        repositories=repositories,
        agent_runner=_chat_agent_runner(request),
        memory_service=_chat_memory_service(request),
    )

    async def event_stream() -> AsyncIterator[str]:
        async for event in service.stream_message(
            owner_user_id=user.id,
            session=session,
            content=body.content,
            metadata=body.metadata,
            accessible_knowledge_base_ids=_accessible_knowledge_base_ids(user),
        ):
            yield encode_sse(event)

    return sse_response(event_stream())


@router.post("/chat/sessions/{session_id}/messages:clear")
async def clear_chat_messages(
    request: Request,
    session_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    session = await repositories.chat.get_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if session is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    deleted_messages = await repositories.chat.clear_messages(
        owner_user_id=user.id,
        session_id=session.id,
    )
    return success_response(
        request,
        {
            "sessionId": session.id,
            "cleared": True,
            "deletedMessages": deleted_messages,
        },
    )


@router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(
    request: Request,
    session_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    deleted = await _memory_repositories(request).chat.delete_session(
        owner_user_id=user.id,
        session_id=session_id,
    )
    if not deleted:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, {"sessionId": session_id, "deleted": True})
