"""``aiops`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from super_ai.aiops import DiagnosisCasePersistor
from super_ai.alerts import (
    AlertProviderError,
)
from super_ai.api.deps import (
    AlertDiagnosisEntry,
    ConfirmDiagnosticCaseRequest,
    CreateAiopsDiagnosticRequest,
    _active_alert_payload,
    _active_alert_provider,
    _active_alert_repository_from_app,
    _agent_tool_call_audit_payload,
    _alert_diagnosis_entries_for_user,
    _background_job_error_event,
    _background_job_payload,
    _background_job_repository,
    _background_job_runtime,
    _current_user,
    _diagnostic_case_payload,
    _diagnostic_evidence_payload,
    _diagnostic_replay_sequence,
    _diagnostic_report_payload,
    _diagnostic_step_payload,
    _diagnostic_task_payload,
    _document_index_task_payload,
    _ensure_alert_poll,
    _graph_checkpoint_payload,
    _index_task_scheduler,
    _knowledge_document_payload,
    _memory_repositories,
    _report_evidence_ids,
    _report_evidence_link_payload,
    alert_snapshot_stream,
    logger,
)
from super_ai.api.sse import sse_response
from super_ai.auth.repositories import UserRecord
from super_ai.chat import (
    encode_sse,
)
from super_ai.memory.repositories import (
    TimeRangeFilter,
)
from super_ai.observability import (
    emit_event,
)

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.post("/aiops/diagnostics")
async def create_aiops_diagnostic(
    request: Request,
    body: CreateAiopsDiagnosticRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    # 先落库 accepted 任务再入队；job payload 只带 diagnosticId，owner 来自认证上下文。
    task = await _memory_repositories(request).diagnostics.create_task(
        owner_user_id=user.id,
        task_id=f"diagnostic_{uuid4().hex}",
        status="accepted",
        query=body.query,
        input_payload={
            "query": body.query,
            "alert": body.alert,
            "scope": body.scope.model_dump(mode="json", by_alias=True) if body.scope else {},
        },
        result_payload={},
    )
    # 诊断任务超时 30 分钟、只尝试一次：重试会重复消耗外部查询与 LLM 成本。
    job = await _background_job_repository(request).enqueue(
        owner_user_id=user.id,
        job_id=f"job_{uuid4().hex}",
        kind="aiops_diagnosis",
        resource_type="aiops_diagnostic",
        resource_id=task.id,
        payload={"diagnosticId": task.id},
        max_attempts=1,
        timeout_seconds=1800,
    )
    await _background_job_runtime(request).start()
    payload = _diagnostic_task_payload(task)
    payload["backgroundJob"] = _background_job_payload(job)
    return success_response(
        request,
        payload,
        status_code=202,
    )


@router.get("/aiops/alerts/active")
async def list_active_alerts(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    try:
        # 告警源失败直接 503，不能返回空列表冒充“当前无告警”。
        alerts = await _active_alert_provider(request).list_active_alerts()
    except AlertProviderError as exc:
        # 只记录失败事件，不输出 provider 响应体、URL 或凭据。
        emit_event(logger, "alerts.fetch.failed")
        raise ApiErrorException(
            "SYSTEM_UNAVAILABLE",
            "Unable to retrieve active alerts from the configured alert provider.",
        ) from exc
    # 告警本身是全局快照；诊断进度按当前用户过滤后再附加，避免泄露他人任务。
    diagnosis_entries = await _alert_diagnosis_entries_for_user(
        request.app, owner_user_id=user.id
    )
    return success_response(
        request,
        {
            "items": [
                _active_alert_payload(alert, diagnosis_entries.get(alert.id))
                for alert in alerts
            ]
        },
    )


@router.get("/aiops/alerts/stream")
async def stream_active_alerts(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> StreamingResponse:
    # 惰性确保轮询任务存在，避免首次打开页面时还没有任何快照可推。
    await _ensure_alert_poll(request.app)
    repository = _active_alert_repository_from_app(request.app)

    # 闭包捕获当前用户 id，订阅期间只读取该用户的诊断进度。
    async def load_diagnosis_entries() -> dict[str, AlertDiagnosisEntry]:
        return await _alert_diagnosis_entries_for_user(
            request.app, owner_user_id=user.id
        )

    return sse_response(
        alert_snapshot_stream(repository, diagnosis_loader=load_diagnosis_entries)
    )


@router.get("/aiops/diagnostics")
async def list_aiops_diagnostics(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
    start_at: Annotated[datetime | None, Query(alias="startAt")] = None,
    end_at: Annotated[datetime | None, Query(alias="endAt")] = None,
) -> object:
    tasks = await _memory_repositories(request).diagnostics.list_tasks(
        owner_user_id=user.id,
        time_range=TimeRangeFilter(start_at=start_at, end_at=end_at),
    )
    return success_response(
        request,
        {"items": [_diagnostic_task_payload(task) for task in reversed(tasks)]},
    )


@router.get("/aiops/diagnostic-cases")
async def list_aiops_diagnostic_cases(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    cases = await _memory_repositories(request).diagnostics.list_cases(owner_user_id=user.id)
    return success_response(
        request,
        {"items": [_diagnostic_case_payload(case) for case in cases]},
    )


@router.get("/aiops/diagnostic-cases/{case_id}")
async def get_aiops_diagnostic_case(
    request: Request,
    case_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    case = await _memory_repositories(request).diagnostics.get_case(
        owner_user_id=user.id,
        case_id=case_id,
    )
    if case is None:
        raise ApiErrorException("AUTH_FORBIDDEN")
    return success_response(request, _diagnostic_case_payload(case))


@router.get("/aiops/diagnostics/{diagnostic_id}")
async def get_aiops_diagnostic(
    request: Request,
    diagnostic_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    task = await _memory_repositories(request).diagnostics.get_task(
        owner_user_id=user.id,
        task_id=diagnostic_id,
    )
    if task is None:
        # 不存在与不属于当前用户统一返回 AUTH_FORBIDDEN，避免泄露资源是否存在。
        raise ApiErrorException("AUTH_FORBIDDEN")
    reports = await _memory_repositories(request).diagnostics.list_reports(
        owner_user_id=user.id,
        task_id=task.id,
    )
    return success_response(request, _diagnostic_task_payload(task, reports=reports))


@router.get("/aiops/diagnostics/{diagnostic_id}/evidence-chain")
async def get_aiops_evidence_chain(
    request: Request,
    diagnostic_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    task = await repositories.diagnostics.get_task(
        owner_user_id=user.id,
        task_id=diagnostic_id,
    )
    if task is None:
        # 先确认任务归属，再读取步骤/证据/审计，所有查询都带 owner_user_id。
        raise ApiErrorException("AUTH_FORBIDDEN")
    # 五类数据互不依赖，并行读取以降低证据链页面的延迟。
    steps, evidence, report_links, reports, checkpoints = await asyncio.gather(
        repositories.diagnostics.list_steps(owner_user_id=user.id, task_id=task.id),
        repositories.diagnostics.list_evidence(owner_user_id=user.id, task_id=task.id),
        repositories.diagnostics.list_report_evidence_links(
            owner_user_id=user.id,
            task_id=task.id,
        ),
        repositories.diagnostics.list_reports(owner_user_id=user.id, task_id=task.id),
        repositories.diagnostics.list_checkpoints(owner_user_id=user.id, task_id=task.id),
    )
    tool_audits = []
    if repositories.tool_call_audits is not None:
        tool_audits = await repositories.tool_call_audits.list_for_diagnostic_task(
            owner_user_id=user.id,
            diagnostic_task_id=task.id,
        )
    report_evidence_ids = _report_evidence_ids(report_links)
    return success_response(
        request,
        {
            "task": _diagnostic_task_payload(task, reports=reports),
            "steps": [_diagnostic_step_payload(step) for step in steps],
            "toolCalls": [_agent_tool_call_audit_payload(audit) for audit in tool_audits],
            "evidence": [_diagnostic_evidence_payload(item) for item in evidence],
            "reports": [
                _diagnostic_report_payload(
                    report,
                    evidence_ids=report_evidence_ids.get(report.id, []),
                )
                for report in reports
            ],
            "reportEvidenceLinks": [
                _report_evidence_link_payload(link) for link in report_links
            ],
            "checkpoints": [
                _graph_checkpoint_payload(checkpoint) for checkpoint in checkpoints
            ],
        },
    )


@router.post("/aiops/diagnostics/{diagnostic_id}:stream")
async def stream_aiops_diagnostic(
    request: Request,
    diagnostic_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> StreamingResponse:
    task = await _memory_repositories(request).diagnostics.get_task(
        owner_user_id=user.id,
        task_id=diagnostic_id,
    )
    if task is None:
        # 先校验任务归属，再用任务 id 定位唯一的后台 job。
        raise ApiErrorException("AUTH_FORBIDDEN")
    repository = _background_job_repository(request)
    job = await repository.find_for_resource(
        owner_user_id=user.id,
        resource_type="aiops_diagnostic",
        resource_id=task.id,
    )
    if job is None:
        raise ApiErrorException("BUSINESS_NOT_FOUND")
    # 确保 worker 已在运行，客户端才开始等待事件。
    await _background_job_runtime(request).start()

    last_event_id = request.headers.get("last-event-id")

    async def event_stream() -> AsyncIterator[str]:
        # 优先从 Last-Event-ID 对应的 sequence 之后回放；缺失时从头开始。
        sequence = await _diagnostic_replay_sequence(
            repository,
            owner_user_id=user.id,
            job_id=job.id,
            last_event_id=last_event_id,
        )
        error_emitted = False
        while True:
            events = await repository.list_events(
                owner_user_id=user.id,
                job_id=job.id,
                after_sequence=sequence,
            )
            for stored in events:
                sequence = stored.sequence
                error_emitted = error_emitted or stored.payload.get("type") == "error"
                yield encode_sse(stored.payload)
            current = await repository.get(owner_user_id=user.id, job_id=job.id)
            if current is None:
                return
            # 终态且本轮无新事件时关闭流；failed 未发过 error 时补一条统一错误。
            if current.status in {"succeeded", "failed", "cancelled"} and not events:
                if current.status == "failed" and not error_emitted:
                    yield encode_sse(_background_job_error_event())
                return
            await asyncio.sleep(0.1)

    return sse_response(event_stream())


@router.post("/aiops/diagnostics/{diagnostic_id}:save-to-knowledge")
async def save_aiops_diagnostic_case(
    request: Request,
    body: ConfirmDiagnosticCaseRequest,
    diagnostic_id: str,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    repositories = _memory_repositories(request)
    task = await repositories.diagnostics.get_task(owner_user_id=user.id, task_id=diagnostic_id)
    if task is None or task.status not in {"succeeded", "failed"}:
        raise ApiErrorException("AUTH_FORBIDDEN")
    reports = await repositories.diagnostics.list_reports(
        owner_user_id=user.id,
        task_id=task.id,
    )
    report = reports[-1] if reports else None
    if report is None:
        raise ApiErrorException("BUSINESS_NOT_FOUND")
    if not body.root_cause.strip() or not body.remediation.strip():
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT")
    case = await DiagnosisCasePersistor(
        repositories=repositories,
        index_task_scheduler=_index_task_scheduler(request),
    ).persist(
        task=task, report=report, root_cause=body.root_cause, remediation=body.remediation
    )
    document = await repositories.documents.get_document(
        owner_user_id=user.id, knowledge_base_id=f"kb_{user.id}", document_id=case.document_id
    )
    index_task = await repositories.document_index_tasks.get_task(
        owner_user_id=user.id, task_id=case.index_task_id
    )
    if document is None or index_task is None:
        raise ApiErrorException("BUSINESS_NOT_FOUND")
    return success_response(
        request,
        {
            "document": _knowledge_document_payload(document),
            "task": _document_index_task_payload(index_task),
            "scheduled": True,
        },
        status_code=202,
    )
