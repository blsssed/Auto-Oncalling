"""FastAPI 共享依赖、请求模型、响应载荷与后台任务工厂。

本模块从原 app.py 抽出，路由模块从这里导入共享符号；不得导入
``super_ai.api.app`` 或 ``super_ai.api.routers``，避免循环导入。
"""
# pyright: reportUnusedFunction=false

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Annotated, Literal, Protocol, cast
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from super_ai.aiops import AiopsDiagnosticService, DiagnosisCasePersistor
from super_ai.aiops.auto_diagnosis import (
    AutoDiagnosisSettings,
    auto_diagnosis_input_payload,
    auto_diagnosis_query,
    load_auto_diagnosis_settings,
)
from super_ai.aiops.investigation import DiagnosticScope, redact
from super_ai.alerts import (
    ActiveAlert,
    ActiveAlertProvider,
    AlertProviderError,
    build_alertmanager_alert_provider,
)
from super_ai.auth.repositories import AuthRepository, UserRecord
from super_ai.auth.service import AuthError, AuthResult, AuthService
from super_ai.chat import (
    ChatAgentRunner,
    ChatStreamingService,
    LangChainChatAgentRunner,
    encode_sse,
)
from super_ai.chat.configuration import (
    DEFAULT_CHAT_PROMPT_CONTENT,
    DEFAULT_CHAT_PROMPT_LABEL,
)
from super_ai.chat.memory import (
    ChatMemoryService,
    memory_payload,
)
from super_ai.documents import (
    ALLOWED_DOCUMENT_EXTENSIONS,
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DOCUMENT_MAX_SIZE_BYTES,
    MARKDOWN_DOCUMENT_MIME_TYPES,
    PDF_DOCUMENT_MIME_TYPES,
    TEXT_DOCUMENT_EXTENSIONS,
    ChunkingSettings,
    DocumentIndexingService,
    load_chunking_settings,
)
from super_ai.error_catalog import ERROR_DEFINITIONS
from super_ai.feedback import UserFeedbackService
from super_ai.jobs import BackgroundJobContext, BackgroundJobRuntime, JobCancelled
from super_ai.llm import (
    EmbeddingModel,
    LlmProvider,
    RerankModel,
    build_default_llm_provider,
    load_llm_provider_config,
)
from super_ai.llm.config_writer import (
    LlmConfigView,
)
from super_ai.log_store import build_log_store
from super_ai.mcp_client import LocalMcpClient
from super_ai.mcp_connections import McpConnectionService
from super_ai.memory.database import (
    load_memory_database_settings,
)
from super_ai.memory.repositories import (
    ActiveAlertRecord,
    ActiveAlertRepository,
    AgentToolCallAuditRecord,
    BackgroundJobRecord,
    BackgroundJobRepository,
    ChatMessageRecord,
    ChatSessionRecord,
    DiagnosticCaseRecord,
    DiagnosticEvidenceRecord,
    DiagnosticReportRecord,
    DiagnosticStepRecord,
    DiagnosticTaskRecord,
    DocumentIndexTaskRecord,
    GraphCheckpointRecord,
    KnowledgeDocumentRecord,
    McpConnectionRecord,
    MemoryRepositories,
    PrometheusSourceRecord,
    ReportEvidenceLinkRecord,
    UserChatConfigurationRecord,
    UserChatConfigurationRepository,
    UserChatPromptRecord,
    UserChatPromptRepository,
    UserChatSkillRecord,
    UserChatSkillRepository,
    UserFeedbackRecord,
)
from super_ai.metrics import MetricQueryError, MetricSeries, PromqlProvider, build_promql_provider
from super_ai.observability import (
    emit_event,
)
from super_ai.project_config import (
    ProjectConfigurationError,
    inspect_config_file_permissions,
    project_config_section,
    required_int,
    required_str,
)
from super_ai.prometheus_sources import PrometheusSourceService
from super_ai.retrieval import (
    KnowledgeRetrievalTool,
    RetrievalCache,
    RetrievalVectorStore,
    build_retrieval_cache,
)
from super_ai.tracing import (
    TracingCallbackProvider,
    build_tracing_provider,
    load_tracing_settings,
)
from super_ai.vector_store import (
    MilvusHealthCheckResult,
    VectorChunkRecord,
    load_milvus_vector_store_settings,
)

from .responses import ApiErrorException

bearer_scheme = HTTPBearer(auto_error=False)

logger = logging.getLogger("super_ai.api.app")

BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]

class RegisterRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    email: str
    display_name: str = Field(alias="displayName")
    password: str

class LoginRequest(BaseModel):
    email: str
    password: str

class UpdateProfileRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    display_name: str = Field(alias="displayName", min_length=1, max_length=160)

class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    current_password: str = Field(alias="currentPassword", min_length=1, max_length=512)
    new_password: str = Field(alias="newPassword", min_length=8, max_length=512)

class UpdateLlmConfigurationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    api_key: str | None = Field(default=None, alias="apiKey", max_length=512)
    base_url: str = Field(alias="baseUrl", min_length=1, max_length=512)
    chat_model: str = Field(alias="chatModel", min_length=1, max_length=128)
    context_window_tokens: int = Field(alias="contextWindowTokens", ge=1)
    embedding_model: str = Field(alias="embeddingModel", min_length=1, max_length=128)
    embedding_dimensions: int = Field(alias="embeddingDimensions", ge=1)
    rerank_model: str = Field(alias="rerankModel", min_length=1, max_length=128)
    rerank_url: str = Field(alias="rerankUrl", min_length=1, max_length=512)
    temperature: float = Field(ge=0, le=2)
    timeout_seconds: float = Field(alias="timeoutSeconds", ge=1, le=600)
    max_retries: int = Field(alias="maxRetries", ge=1)
    langfuse_enabled: bool | None = Field(default=None, alias="langfuseEnabled")
    langfuse_host: str | None = Field(default=None, alias="langfuseHost", max_length=512)
    langfuse_public_key: str | None = Field(default=None, alias="langfusePublicKey", max_length=512)
    langfuse_secret_key: str | None = Field(default=None, alias="langfuseSecretKey", max_length=512)

class CreateChatSessionRequest(BaseModel):
    title: str | None = None

class AppendChatMessageRequest(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    metadata: dict[str, object] = Field(default_factory=dict)

class StreamChatMessageRequest(BaseModel):
    content: str
    metadata: dict[str, object] = Field(default_factory=dict)

class UpdateChatMemoryRequest(BaseModel):
    mode: Literal["every_30_turns", "context_70_percent", "manual"]

class UpdateChatAssemblyConfigurationRequest(BaseModel):
    system_prompt_id: str = Field(alias="systemPromptId")
    skill_ids: list[str] = Field(alias="skillIds")

class CreateChatPromptRequest(BaseModel):
    label: str
    content: str

class UpdateChatPromptRequest(BaseModel):
    label: str
    content: str

class CreateAiopsDiagnosticRequest(BaseModel):
    query: str = Field(min_length=1, max_length=8000)
    alert: dict[str, object] = Field(default_factory=dict)
    scope: DiagnosticScope | None = None

class ConfirmDiagnosticCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    confirmed: Literal[True]
    root_cause: str = Field(alias="rootCause", min_length=1, max_length=4000)
    remediation: str = Field(min_length=1, max_length=4000)

class UpsertFeedbackRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    target_type: Literal["chat_message", "citation", "diagnostic_step", "diagnostic_report"] = (
        Field(alias="targetType")
    )
    target_id: str = Field(alias="targetId", min_length=1, max_length=160)
    subject_id: str | None = Field(default=None, alias="subjectId", max_length=160)
    rating: Literal["positive", "negative"]
    reason: str | None = Field(default=None, max_length=80)
    comment: str | None = Field(default=None, max_length=2000)
    correction: str | None = Field(default=None, max_length=4000)

class McpConnectionMutationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=120)
    transport: Literal["sse", "streamable_http"]
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = True
    timeout_seconds: int = Field(default=15, alias="timeoutSeconds", ge=1, le=300)
    retries: int = Field(default=1, ge=0, le=5)

class PrometheusSourceMutationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=2048, alias="baseUrl")
    username: str | None = Field(default=None, max_length=240)
    password: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    timeout_seconds: int = Field(default=10, alias="timeoutSeconds", ge=1, le=300)
    max_series: int = Field(default=20, alias="maxSeries", ge=1, le=100)

class PrometheusInstantQueryRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source_id: str = Field(min_length=1, max_length=80, alias="sourceId")
    query: str = Field(min_length=1, max_length=4000)
    time_ms: int | None = Field(default=None, alias="timeMs")

class PrometheusRangeQueryRequestModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source_id: str = Field(min_length=1, max_length=80, alias="sourceId")
    query: str = Field(min_length=1, max_length=4000)
    start_ms: int = Field(alias="startMs")
    end_ms: int = Field(alias="endMs")
    step_seconds: int = Field(alias="stepSeconds", ge=5, le=300)

class AiopsDiagnosticRunner(Protocol):
    def stream(
        self,
        *,
        task: DiagnosticTaskRecord,
        accessible_knowledge_base_ids: Sequence[str],
    ) -> AsyncIterator[dict[str, object]]:
        """Stream one persisted AIOps diagnostic execution."""
        ...

class MilvusHealthCheckProvider(Protocol):
    def health_check(self) -> MilvusHealthCheckResult:
        """Return Milvus readiness/config status."""
        ...

class DocumentVectorStoreProvider(MilvusHealthCheckProvider, Protocol):
    def initialize(self) -> None:
        """Ensure vector collection/indexes exist before document writes."""
        ...

    def delete_document_chunks(
        self,
        *,
        tenant_id: str,
        knowledge_base_id: str,
        document_id: str,
    ) -> None:
        """Delete Milvus chunks for a scoped document."""
        ...

    def insert_chunks(self, chunks: Sequence[VectorChunkRecord]) -> None:
        """Insert Milvus chunks for document indexing."""
        ...

class DocumentIndexTaskScheduler(Protocol):
    def schedule(self, *, owner_user_id: str, task_id: str) -> Awaitable[None] | None:
        """Schedule a persisted index task without blocking the request."""
        ...

class DurableDocumentIndexTaskScheduler:
    """Enqueue document indexing in the durable background runtime."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def schedule(self, *, owner_user_id: str, task_id: str) -> None:
        repository = _background_job_repository_from_app(self._app)
        existing = await repository.find_for_resource(
            owner_user_id=owner_user_id,
            resource_type="document_index_task",
            resource_id=task_id,
        )
        if existing is None:
            await repository.enqueue(
                owner_user_id=owner_user_id,
                job_id=f"job_{uuid4().hex}",
                kind="document_index",
                resource_type="document_index_task",
                resource_id=task_id,
                payload={"taskId": task_id},
                max_attempts=3,
                timeout_seconds=900,
            )
        await _background_job_runtime_from_app(self._app).start()

async def _current_user(
    request: Request,
    credentials: BearerCredentials,
) -> UserRecord:
    token = _bearer_token(credentials)
    try:
        return await _auth_service(request).authenticate_token(token)
    except AuthError as exc:
        raise _api_error(exc) from exc

def _auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service

def _auth_repository_from_app(app: FastAPI) -> AuthRepository:
    return cast(AuthRepository, app.state.auth_repository)

def _memory_repositories(request: Request) -> MemoryRepositories:
    return request.app.state.memory_repositories

def _background_job_repository(request: Request) -> BackgroundJobRepository:
    return _background_job_repository_from_app(request.app)

def _background_job_repository_from_app(app: FastAPI) -> BackgroundJobRepository:
    repository = cast(MemoryRepositories, app.state.memory_repositories).background_jobs
    if repository is None:
        raise RuntimeError("Background job repository is unavailable.")
    return repository

def _background_job_runtime(request: Request) -> BackgroundJobRuntime:
    return _background_job_runtime_from_app(request.app)

def _background_job_runtime_from_app(app: FastAPI) -> BackgroundJobRuntime:
    return cast(BackgroundJobRuntime, app.state.background_job_runtime)

def _feedback_service(request: Request) -> UserFeedbackService:
    return UserFeedbackService(_memory_repositories(request))

def _mcp_connection_service(request: Request) -> McpConnectionService:
    config = project_config_section("mcp", config_path=request.app.state.project_config_path)
    return McpConnectionService(
        _memory_repositories(request),
        default_url=required_str(config, "clsSseUrl"),
        default_timeout_seconds=required_int(config, "timeoutSeconds"),
        default_retries=required_int(config, "retries"),
        outbound_policy=request.app.state.outbound_policy,
    )

def _prometheus_source_service(request: Request) -> PrometheusSourceService:
    """构造数据源服务；文件配置的 prometheus.baseUrl 仅用于首次播种。"""
    seed_base_url: str | None = None
    try:
        config = project_config_section(
            "prometheus", config_path=request.app.state.project_config_path
        )
        seed_base_url = required_str(config, "baseUrl")
    except ProjectConfigurationError:
        seed_base_url = None
    return PrometheusSourceService(
        _memory_repositories(request),
        seed_base_url=seed_base_url,
        outbound_policy=request.app.state.outbound_policy,
    )

async def _schedule_index_task(request: Request, *, owner_user_id: str, task_id: str) -> None:
    result = _index_task_scheduler(request).schedule(
        owner_user_id=owner_user_id,
        task_id=task_id,
    )
    if inspect.isawaitable(result):
        await result

def _document_index_job_handler(
    app: FastAPI,
) -> Callable[[BackgroundJobContext], Awaitable[None]]:
    async def handle(context: BackgroundJobContext) -> None:
        await context.raise_if_cancelled()
        result = await _document_indexing_service_from_app(app).run_task(
            owner_user_id=context.job.owner_user_id,
            task_id=context.job.resource_id,
        )
        if result.status != "succeeded":
            raise RuntimeError(result.failure_reason or "Document indexing failed.")

    return handle

async def _record_diagnostic_failure(
    repositories: MemoryRepositories,
    task: DiagnosticTaskRecord,
    exc: Exception,
    *,
    failure: str,
) -> None:
    """把从未进入终态的任务补写为 failed，供 SSE 正确关闭。"""
    current = await repositories.diagnostics.get_task(
        owner_user_id=task.owner_user_id,
        task_id=task.id,
    )
    # 已经是终态的任务不覆盖，避免把 cancelled / succeeded 改成 failed。
    if current is None or current.status in {"succeeded", "cancelled", "failed"}:
        return
    await repositories.diagnostics.update_task(
        owner_user_id=task.owner_user_id,
        task_id=task.id,
        status="failed",
        result_payload={
            "failure": failure,
            "error": str(redact(str(exc)))[:500],
        },
        completed_at=datetime.now(timezone.utc),
    )

def aiops_job_handler(
    app: FastAPI,
) -> Callable[[BackgroundJobContext], Awaitable[None]]:
    """构造 aiops_diagnosis 后台任务处理器：执行诊断并逐条持久化事件。"""

    async def handle(context: BackgroundJobContext) -> None:
        repositories = cast(MemoryRepositories, app.state.memory_repositories)
        task = await repositories.diagnostics.get_task(
            owner_user_id=context.job.owner_user_id,
            task_id=context.job.resource_id,
        )
        if task is None:
            # 任务已被删除或 job 过期，直接让 runtime 记录失败。
            raise RuntimeError("Diagnostic task is unavailable.")
        try:
            runner = _aiops_diagnostic_runner(_request_for_app(app))
        except Exception as exc:
            # runner 初始化失败也要写失败终态，否则前端会一直等待 SSE。
            await _record_diagnostic_failure(
                repositories,
                task,
                exc,
                failure="Diagnostic runner could not be initialized.",
            )
            raise
        try:
            async for event in runner.stream(
                task=task,
                accessible_knowledge_base_ids=(f"kb_{context.job.owner_user_id}",),
            ):
                # 每个事件出站前都检查取消，并立即持久化供 SSE 回放。
                await context.raise_if_cancelled()
                await context.append_event(event)
        except JobCancelled:
            # 取消是协作式的：先写 cancelled 终态，再把取消异常交回 runtime。
            await repositories.diagnostics.update_task(
                owner_user_id=task.owner_user_id,
                task_id=task.id,
                status="cancelled",
                completed_at=datetime.now(timezone.utc),
            )
            raise
        updated = await repositories.diagnostics.get_task(
            owner_user_id=task.owner_user_id,
            task_id=task.id,
        )
        # runner 内部可能已把任务写成 failed；这里转成 job 失败以触发终态事件。
        if updated is None or updated.status == "failed":
            raise RuntimeError("Diagnostic execution failed.")

    return handle

_ALERT_POLL_OWNER = "system"

_ALERT_POLL_RESOURCE_TYPE = "aiops_alert_poll"

_ALERT_POLL_RESOURCE_ID = "global"

_DEFAULT_ALERT_POLL_INTERVAL_SECONDS = 10

def _active_alert_repository_from_app(app: FastAPI) -> ActiveAlertRepository:
    repository = cast(MemoryRepositories, app.state.memory_repositories).active_alerts
    if repository is None:
        raise RuntimeError("Active alert repository is unavailable.")
    return repository

def _alert_poll_interval_seconds(app: FastAPI) -> int:
    """读取告警轮询间隔；配置缺失或非法时回退到 10 秒。"""
    try:
        config = project_config_section(
            "prometheusAlerts", config_path=app.state.project_config_path
        )
    except ProjectConfigurationError:
        return _DEFAULT_ALERT_POLL_INTERVAL_SECONDS
    value = config.get("pollIntervalSeconds")
    if isinstance(value, int) and value >= 1:
        return value
    return _DEFAULT_ALERT_POLL_INTERVAL_SECONDS

async def _ensure_alert_poll(app: FastAPI) -> BackgroundJobRecord | None:
    """确保全局告警轮询链存在；已有 queued/running 周期时不重复入队。"""
    # 轮询是 system owner 的全局单例，不能按用户重复创建。
    repository = _background_job_repository_from_app(app)
    existing = await repository.find_for_resource(
        owner_user_id=_ALERT_POLL_OWNER,
        resource_type=_ALERT_POLL_RESOURCE_TYPE,
        resource_id=_ALERT_POLL_RESOURCE_ID,
    )
    if existing is not None and existing.status in {"queued", "running"}:
        return existing
    job = await repository.enqueue(
        owner_user_id=_ALERT_POLL_OWNER,
        job_id=f"job_{uuid4().hex}",
        kind="alert_poll",
        resource_type=_ALERT_POLL_RESOURCE_TYPE,
        resource_id=_ALERT_POLL_RESOURCE_ID,
        payload={},
        max_attempts=3,
        timeout_seconds=120,
        available_at=datetime.now(timezone.utc),
    )
    await _background_job_runtime_from_app(app).start()
    return job

@dataclass(frozen=True, slots=True)
class AlertDiagnosisEntry:
    """某条告警最近一次诊断的摘要，用于在告警 payload 上附加诊断状态。"""

    diagnostic_id: str
    status: str
    created_at: datetime

def _auto_diagnosis_settings(app: FastAPI) -> AutoDiagnosisSettings | None:
    """读取自动诊断配置；返回 None 表示功能关闭。"""
    return load_auto_diagnosis_settings(config_path=app.state.project_config_path)

def _alert_diagnosis_id(input_payload: Mapping[str, object]) -> str | None:
    value = input_payload.get("alertId")
    return value if isinstance(value, str) and value != "" else None

def _alert_diagnosis_entries(
    tasks: Sequence[DiagnosticTaskRecord],
) -> dict[str, AlertDiagnosisEntry]:
    """按 alertId 索引诊断，同一告警只保留最新任务。"""
    entries: dict[str, AlertDiagnosisEntry] = {}
    # 任务按创建时间升序遍历，后写入的较新任务覆盖旧值。
    for task in tasks:
        alert_id = _alert_diagnosis_id(task.input_payload)
        if alert_id is None:
            continue
        entries[alert_id] = AlertDiagnosisEntry(
            diagnostic_id=task.id,
            status=task.status,
            created_at=task.created_at,
        )
    return entries

async def _alert_diagnosis_entries_for_user(
    app: FastAPI, *, owner_user_id: str
) -> dict[str, AlertDiagnosisEntry]:
    repositories = cast(MemoryRepositories, app.state.memory_repositories)
    # 只读取当前用户的诊断任务，即使 alertId 相同也不会串用户。
    tasks = await repositories.diagnostics.list_tasks(owner_user_id=owner_user_id)
    return _alert_diagnosis_entries(tasks)

def _alert_diagnosis_age_seconds(created_at: datetime, now: datetime) -> float:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return (now - created_at).total_seconds()

async def _start_auto_diagnoses(
    app: FastAPI,
    *,
    alerts: Sequence[ActiveAlert],
    previous_alert_ids: set[str],
    settings: AutoDiagnosisSettings,
    now: datetime | None = None,
) -> int:
    """为满足策略的新告警各创建一个持久诊断任务；返回本轮启动数量。"""
    # 只处理本轮新出现且级别匹配的告警，避免对存量告警重复触发。
    candidates = [
        alert
        for alert in alerts
        if alert.id not in previous_alert_ids and settings.matches(alert)
    ]
    if not candidates:
        return 0
    owner = await _auth_repository_from_app(app).find_user_by_email(settings.owner_email)
    if owner is None:
        # 找不到 ownerEmail 对应用户时只记录事件，绝不把诊断归到任意用户。
        emit_event(logger, "alerts.auto_diagnosis.owner_missing")
        return 0
    repositories = cast(MemoryRepositories, app.state.memory_repositories)
    current = now or datetime.now(timezone.utc)
    last_by_alert = _alert_diagnosis_entries(
        await repositories.diagnostics.list_tasks(owner_user_id=owner.id)
    )
    started = 0
    for alert in candidates:
        # 每轮触发上限，防止告警风暴瞬间打满任务队列与 LLM 配额。
        if started >= settings.max_per_poll:
            break
        previous = last_by_alert.get(alert.id)
        # 去重窗口内同一告警已有诊断则跳过，避免反复诊断同一事件。
        if (
            previous is not None
            and _alert_diagnosis_age_seconds(previous.created_at, current)
            < settings.dedupe_window_seconds
        ):
            continue
        query = auto_diagnosis_query(alert)
        task = await repositories.diagnostics.create_task(
            owner_user_id=owner.id,
            task_id=f"diagnostic_{uuid4().hex}",
            status="accepted",
            query=query,
            input_payload=auto_diagnosis_input_payload(alert),
            result_payload={},
        )
        await _background_job_repository_from_app(app).enqueue(
            owner_user_id=owner.id,
            job_id=f"job_{uuid4().hex}",
            kind="aiops_diagnosis",
            resource_type="aiops_diagnostic",
            resource_id=task.id,
            payload={"diagnosticId": task.id, "alertId": alert.id},
            max_attempts=1,
            timeout_seconds=1800,
        )
        started += 1
    if started > 0:
        # 只有真正入队后才启动 runtime，并记录本轮数量。
        await _background_job_runtime_from_app(app).start()
        emit_event(logger, "alerts.auto_diagnosis.started", count=started)
    return started

def _alert_poll_job_handler(
    app: FastAPI,
) -> Callable[[BackgroundJobContext], Awaitable[None]]:
    """全局告警轮询：失败保留旧快照，成功原子替换，并在末尾自我续排。"""

    async def handle(context: BackgroundJobContext) -> None:
        await context.raise_if_cancelled()
        provider = _active_alert_provider(_request_for_app(app))
        interval = _alert_poll_interval_seconds(app)
        try:
            alerts = await provider.list_active_alerts()
        except AlertProviderError as exc:
            # 抓取失败时保留上一版快照，绝不能把界面清空成“当前无告警”。
            logger.warning("Alert poll failed; keeping previous snapshot: %s", exc)
        else:
            repository = _active_alert_repository_from_app(app)
            # 先记录上一轮告警 id，用于判断哪些是本轮新出现的告警。
            previous_alert_ids = {
                alert.id for alert in await repository.list_active_alerts()
            }
            revision = await repository.replace_snapshot(
                alerts=[_active_alert_record(alert) for alert in alerts],
            )
            emit_event(logger, "alerts.poll.completed", revision=revision, count=len(alerts))
            try:
                settings = _auto_diagnosis_settings(app)
                if settings is not None:
                    await _start_auto_diagnoses(
                        app,
                        alerts=alerts,
                        previous_alert_ids=previous_alert_ids,
                        settings=settings,
                    )
            except Exception:
                # 自动诊断只是轮询的副作用：失败不能中断自我续排的轮询链。
                logger.exception("Automatic alert diagnosis failed.")
        # 成功或失败都续排下一轮；间隔取配置值，默认 10 秒。
        await context.repository.enqueue(
            owner_user_id=context.job.owner_user_id,
            job_id=f"job_{uuid4().hex}",
            kind="alert_poll",
            resource_type=_ALERT_POLL_RESOURCE_TYPE,
            resource_id=_ALERT_POLL_RESOURCE_ID,
            payload={},
            max_attempts=3,
            timeout_seconds=120,
            available_at=datetime.now(timezone.utc) + timedelta(seconds=interval),
        )

    return handle

def _request_for_app(app: FastAPI) -> Request:
    return Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "method": "GET",
            "path": "/_background",
            "query_string": b"",
            "scheme": "http",
            "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 0),
            "root_path": "",
        }
    )

async def _cancel_background_resource(request: Request, job: BackgroundJobRecord) -> None:
    repositories = _memory_repositories(request)
    if job.resource_type == "document_index_task":
        await repositories.document_index_tasks.mark_cancelled(
            owner_user_id=job.owner_user_id,
            task_id=job.resource_id,
        )
    if job.resource_type == "aiops_diagnostic":
        await repositories.diagnostics.update_task(
            owner_user_id=job.owner_user_id,
            task_id=job.resource_id,
            status="cancelled",
            completed_at=datetime.now(timezone.utc),
        )

def _background_job_payload(job: BackgroundJobRecord) -> dict[str, object]:
    return {
        "id": job.id,
        "ownerUserId": job.owner_user_id,
        "kind": job.kind,
        "resourceType": job.resource_type,
        "resourceId": job.resource_id,
        "status": job.status,
        "attempt": job.attempt,
        "maxAttempts": job.max_attempts,
        "timeoutSeconds": job.timeout_seconds,
        "availableAt": job.available_at.isoformat(),
        "cancelRequestedAt": (
            job.cancel_requested_at.isoformat() if job.cancel_requested_at else None
        ),
        "retryOfJobId": job.retry_of_job_id,
        "errorMessage": job.error_message,
        "createdAt": job.created_at.isoformat(),
        "updatedAt": job.updated_at.isoformat(),
        "startedAt": job.started_at.isoformat() if job.started_at else None,
        "completedAt": job.completed_at.isoformat() if job.completed_at else None,
    }

def _background_job_error_event() -> dict[str, object]:
    category, http_status, message = ERROR_DEFINITIONS["SYSTEM_INTERNAL_ERROR"]
    return {
        "id": f"evt_{uuid4().hex}",
        "type": "error",
        "channel": "aiops",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "error": {
            "code": "SYSTEM_INTERNAL_ERROR",
            "category": category,
            "httpStatus": http_status,
            "message": message,
        },
    }

async def _diagnostic_replay_sequence(
    repository: BackgroundJobRepository,
    *,
    owner_user_id: str,
    job_id: str,
    last_event_id: str | None,
) -> int:
    """把 Last-Event-ID（共享事件 id）映射为持久化事件的 sequence。

    事件 id 与 sequence 不是同一个值；找不到时从头回放，宁可重复也不漏事件。
    """
    if not last_event_id:
        return 0
    events = await repository.list_events(
        owner_user_id=owner_user_id,
        job_id=job_id,
        after_sequence=0,
    )
    for event in events:
        if event.payload.get("id") == last_event_id:
            return event.sequence
    return 0

def _user_feedback_payload(record: UserFeedbackRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "targetType": record.target_type,
        "targetId": record.target_id,
        "subjectId": record.subject_id,
        "rating": record.rating,
        "reason": record.reason,
        "comment": record.comment,
        "correction": record.correction,
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
    }

def _mcp_connection_payload(record: McpConnectionRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "name": record.name,
        "transport": record.transport,
        "url": record.url,
        "enabled": record.enabled,
        "timeoutSeconds": record.timeout_seconds,
        "retries": record.retries,
        "lastCheck": (
            {
                "ok": record.last_check_ok,
                "toolCount": record.last_tool_count or 0,
                "tools": record.last_tools,
                "error": record.last_error,
                "checkedAt": (
                    record.last_checked_at.isoformat() if record.last_checked_at else None
                ),
            }
            if record.last_check_ok is not None
            else None
        ),
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
    }

def _prometheus_source_payload(record: PrometheusSourceRecord) -> dict[str, object]:
    """序列化数据源；password 永不出现在 payload 中。"""
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "name": record.name,
        "baseUrl": record.base_url,
        "username": record.username,
        "enabled": record.enabled,
        "timeoutSeconds": record.timeout_seconds,
        "maxSeries": record.max_series,
        "lastCheck": (
            {
                "ok": record.last_check_ok,
                "error": record.last_error,
                "checkedAt": (
                    record.last_checked_at.isoformat() if record.last_checked_at else None
                ),
            }
            if record.last_check_ok is not None
            else None
        ),
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
    }

def _prometheus_query_payload(query: str, series: list[MetricSeries]) -> dict[str, object]:
    """把 MetricSeries 转成契约的 series 形状；时间戳统一为毫秒。"""
    return {
        "query": query,
        "series": [
            {
                "metric": item.metric,
                "points": [
                    {"timestamp": int(timestamp * 1000), "value": value}
                    for timestamp, value in item.values
                ],
            }
            for item in series
        ],
    }

def _memory_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return cast(async_sessionmaker[AsyncSession], request.app.state.memory_session_factory)

async def _runtime_dependency_payload(request: Request) -> dict[str, dict[str, object]]:
    """并行探测四类运行时依赖；任一失败只影响自己的条目。"""
    sqlite_result, milvus_result, llm_result, mcp_result = await asyncio.gather(
        _sqlite_readiness_payload(request),
        _milvus_readiness_payload(request),
        _llm_readiness_payload(request),
        _mcp_readiness_payload(request),
    )
    return {
        "sqlite": sqlite_result,
        "milvus": milvus_result,
        "llm": llm_result,
        "mcp": mcp_result,
    }

async def _sqlite_readiness_payload(request: Request) -> dict[str, object]:
    """用 SELECT 1 探测数据库；异常只返回安全错误文案。"""
    # 不返回连接串或异常原文，避免就绪端点泄露内部拓扑。
    started_at = monotonic()
    try:
        async with _memory_session_factory(request)() as session:
            await session.execute(sql_text("SELECT 1"))
    except Exception:
        return {
            "ok": False,
            "engine": "sqlite",
            "latencyMs": _elapsed_ms(started_at),
            "error": "SQLite is unavailable.",
        }
    return {
        "ok": True,
        "engine": "sqlite",
        "latencyMs": _elapsed_ms(started_at),
        "error": None,
    }

async def _milvus_readiness_payload(request: Request) -> dict[str, object]:
    """在线程池中执行 Milvus health_check，避免同步客户端阻塞事件循环。"""
    try:
        result = await run_in_threadpool(_vector_store(request).health_check)
    except Exception:
        return {
            "ok": False,
            "uri": None,
            "collectionName": None,
            "latencyMs": 0.0,
            "error": "Milvus is unavailable.",
        }
    payload = _milvus_health_payload(result)
    payload["error"] = None if result.ok else "Milvus is unavailable."
    return payload

async def _llm_readiness_payload(request: Request) -> dict[str, object]:
    """探测 LLM provider 就绪；只暴露 provider/model/baseUrl 等非敏感元数据。"""
    try:
        result = await _llm_provider(request).check_readiness()
    except Exception:
        return {
            "ok": False,
            "provider": None,
            "model": None,
            "baseUrl": None,
            "latencyMs": 0.0,
            "error": "LLM provider is unavailable.",
        }
    return {
        "ok": result.ok,
        "provider": result.provider,
        "model": result.model,
        "baseUrl": result.base_url,
        "latencyMs": result.latency_ms,
        "error": None if result.ok else "LLM provider is unavailable.",
    }

async def _mcp_readiness_payload(request: Request) -> dict[str, object]:
    """探测 MCP 就绪；字段类型显式校验，异常一律降级为不可用。"""
    try:
        result = await _mcp_client(request).readiness()
    except Exception:
        return {
            "ok": False,
            "endpoint": None,
            "toolCount": 0,
            "error": "MCP server is unavailable.",
        }
    is_ready = result.get("ok") is True
    endpoint = result.get("endpoint")
    tool_count = result.get("toolCount")
    return {
        "ok": is_ready,
        "endpoint": endpoint if isinstance(endpoint, str) else None,
        "toolCount": tool_count if isinstance(tool_count, int) else 0,
        "error": None if is_ready else "MCP server is unavailable.",
    }

def _configuration_check_payload(request: Request) -> dict[str, dict[str, object]]:
    """逐段加载配置并独立捕获异常，便于一次报告多个配置问题。"""
    # 只返回配置项名称与安全文案，绝不序列化密钥、token 或云凭据。
    config_path = request.app.state.project_config_path
    configuration: dict[str, dict[str, object]] = {}
    try:
        load_memory_database_settings(config_path=config_path)
    except Exception:
        configuration["sqlite"] = {
            "valid": False,
            "engine": "sqlite",
            "error": "SQLite configuration is invalid.",
        }
    else:
        configuration["sqlite"] = {"valid": True, "engine": "sqlite", "error": None}
    try:
        llm_config = load_llm_provider_config(config_path=config_path)
    except Exception:
        configuration["llm"] = {"valid": False, "error": "LLM configuration is invalid."}
    else:
        configuration["llm"] = {
            "valid": True,
            "provider": llm_config.provider,
            "model": llm_config.chat_model,
            "baseUrl": llm_config.base_url,
            "error": None,
        }
    try:
        vector_config = load_milvus_vector_store_settings(config_path=config_path)
    except Exception:
        configuration["milvus"] = {"valid": False, "error": "Milvus configuration is invalid."}
    else:
        configuration["milvus"] = {
            "valid": True,
            "uri": vector_config.uri,
            "collectionName": vector_config.collection_name,
            "error": None,
        }
    try:
        mcp_config = project_config_section("mcp", config_path=config_path)
        mcp_endpoint = required_str(mcp_config, "clsSseUrl")
        required_int(mcp_config, "timeoutSeconds")
        required_int(mcp_config, "retries")
    except Exception:
        configuration["mcp"] = {"valid": False, "error": "MCP configuration is invalid."}
    else:
        configuration["mcp"] = {"valid": True, "endpoint": mcp_endpoint, "error": None}
    try:
        tracing_settings = load_tracing_settings(config_path=config_path)
    except Exception:
        configuration["langfuse"] = {
            "valid": False,
            "enabled": None,
            "error": "Langfuse configuration is invalid.",
        }
    else:
        configuration["langfuse"] = (
            {"valid": True, "enabled": False, "error": None}
            if tracing_settings is None
            else {
                "valid": True,
                "enabled": True,
                "host": tracing_settings.host,
                "error": None,
            }
        )
    return configuration

def _config_permission_warnings(
    config_path: str | Path | None,
) -> list[dict[str, object]]:
    """返回过宽的配置文件权限；文件缺失或读取失败时静默跳过。"""
    return [
        {
            "file": finding.file,
            "groupReadable": finding.group_readable,
            "worldReadable": finding.world_readable,
        }
        for finding in inspect_config_file_permissions(config_path)
        if not finding.ok
    ]

def _warn_insecure_config_permissions(config_path: str | Path | None) -> None:
    # 日志只记录文件名与权限位，不读取、不输出任何配置内容或密钥。
    for warning in _config_permission_warnings(config_path):
        logger.warning(
            "config.permissions.too_open file=%s groupReadable=%s worldReadable=%s",
            warning["file"],
            warning["groupReadable"],
            warning["worldReadable"],
        )

def _elapsed_ms(started_at: float) -> float:
    return round((monotonic() - started_at) * 1000, 3)

def _vector_store(request: Request) -> MilvusHealthCheckProvider:
    return cast(MilvusHealthCheckProvider, request.app.state.vector_store)

def _document_vector_store(request: Request) -> DocumentVectorStoreProvider:
    return cast(DocumentVectorStoreProvider, request.app.state.vector_store)

def _embedding_model(request: Request) -> EmbeddingModel:
    model = request.app.state.embedding_model
    if model is None:
        model = build_default_llm_provider(
            config_path=request.app.state.project_config_path
        ).create_embedding_model()
        request.app.state.embedding_model = model
    return cast(EmbeddingModel, model)

def _rerank_model(request: Request) -> RerankModel:
    model = request.app.state.rerank_model
    if model is None:
        model = _llm_provider(request).create_rerank_model()
        request.app.state.rerank_model = model
    return cast(RerankModel, model)

def _llm_provider(request: Request) -> LlmProvider:
    provider = request.app.state.llm_provider
    if provider is None:
        provider = build_default_llm_provider(config_path=request.app.state.project_config_path)
        request.app.state.llm_provider = provider
    return cast(LlmProvider, provider)

_RETRIEVAL_CACHE_UNSET = object()

def _retrieval_cache(request: Request) -> RetrievalCache | None:
    cached = getattr(request.app.state, "retrieval_cache", _RETRIEVAL_CACHE_UNSET)
    if cached is _RETRIEVAL_CACHE_UNSET:
        cached = build_retrieval_cache(config_path=request.app.state.project_config_path)
        request.app.state.retrieval_cache = cached
    return cast(RetrievalCache | None, cached)

_TRACING_PROVIDER_UNSET = object()

def _tracing_provider(request: Request) -> TracingCallbackProvider | None:
    """Lazily build the optional Langfuse tracing provider; None when disabled.

    Mirrors ``_promql_provider``: tracing is a bypass capability, so a missing
    ``langfuse`` section keeps every runner exactly as before. Configuration
    errors surface via /config/check and on first use, matching other
    misconfigurations.
    """
    cached = getattr(request.app.state, "tracing_provider", _TRACING_PROVIDER_UNSET)
    if cached is _TRACING_PROVIDER_UNSET:
        cached = build_tracing_provider(config_path=request.app.state.project_config_path)
        request.app.state.tracing_provider = cached
    return cast(TracingCallbackProvider | None, cached)

def _context_window_tokens(request: Request) -> int:
    cached = getattr(request.app.state, "llm_context_window_tokens", None)
    if isinstance(cached, int):
        return cached
    resolved = load_llm_provider_config(
        config_path=request.app.state.project_config_path
    ).context_window_tokens
    request.app.state.llm_context_window_tokens = resolved
    return resolved

def _invalidate_llm_runtime_cache(app: FastAPI) -> None:
    """Reset cached LLM runtime objects so the next request rebuilds them from config.

    Test-injected providers are never clobbered. The retrieval cache must be
    rebuilt as well: the chat/AIOps runners capture it together with the
    embedding model, so an embedding change would otherwise keep serving
    vectors cached for the previous model.
    """
    injected = cast(dict[str, bool], getattr(app.state, "injected_providers", {}))
    for key in (
        "embedding_model",
        "rerank_model",
        "llm_provider",
        "chat_agent_runner",
        "aiops_diagnostic_runner",
    ):
        if not injected.get(key, False):
            setattr(app.state, key, None)
    app.state.llm_context_window_tokens = None
    app.state.retrieval_cache = _RETRIEVAL_CACHE_UNSET
    # tracing_provider 不能通过 create_app 注入，无条件复位到 sentinel 即可。
    app.state.tracing_provider = _TRACING_PROVIDER_UNSET

def _chat_memory_service(request: Request) -> ChatMemoryService:
    return ChatMemoryService(
        repositories=_memory_repositories(request),
        llm_provider=_llm_provider(request),
        context_window_tokens=_context_window_tokens(request),
        tracing_provider=_tracing_provider(request),
    )

async def _chat_memory_context(
    request: Request, *, owner_user_id: str
) -> tuple[ChatMemoryService, str]:
    service = _chat_memory_service(request)
    prompt_builder = ChatStreamingService(
        repositories=_memory_repositories(request),
        agent_runner=_chat_agent_runner(request),
        memory_service=service,
    )
    return service, await prompt_builder.build_system_prompt(owner_user_id=owner_user_id)

def _chat_agent_runner(request: Request) -> ChatAgentRunner:
    runner = request.app.state.chat_agent_runner
    if runner is None:
        retrieval_tool = KnowledgeRetrievalTool(
            embedding_model=_embedding_model(request),
            vector_store=cast(RetrievalVectorStore, _vector_store(request)),
            rerank_model=_rerank_model(request),
            cache=_retrieval_cache(request),
        )
        runner = LangChainChatAgentRunner(
            llm_provider=_llm_provider(request),
            retrieval_tool=retrieval_tool,
            mcp_client_provider=_mcp_connection_service(request),
            tracing_provider=_tracing_provider(request),
        )
        request.app.state.chat_agent_runner = runner
    return cast(ChatAgentRunner, runner)

def _mcp_client(request: Request) -> LocalMcpClient:
    config = project_config_section("mcp", config_path=request.app.state.project_config_path)
    return LocalMcpClient(
        required_str(config, "clsSseUrl"),
        timeout_seconds=required_int(config, "timeoutSeconds"),
        retries=required_int(config, "retries"),
    )

def _active_alert_provider(request: Request) -> ActiveAlertProvider:
    provider = cast(ActiveAlertProvider | None, request.app.state.alert_provider)
    if provider is None:
        provider = build_alertmanager_alert_provider(
            config_path=request.app.state.project_config_path
        )
        request.app.state.alert_provider = provider
    return provider

_PROMQL_PROVIDER_UNSET = object()

def _promql_provider(request: Request) -> PromqlProvider | None:
    """Lazily build the configured Prometheus provider; tolerate it being unconfigured.

    Metric evidence is optional: when the ``prometheus`` config section is absent or
    invalid (for example the empty placeholder in a fresh checkout) the diagnostic graph
    simply runs log-only instead of failing the whole AIOps feature.
    """
    cached = getattr(request.app.state, "promql_provider", _PROMQL_PROVIDER_UNSET)
    if cached is _PROMQL_PROVIDER_UNSET:
        try:
            cached = build_promql_provider(config_path=request.app.state.project_config_path)
        except MetricQueryError:
            cached = None
        request.app.state.promql_provider = cached
    return cast(PromqlProvider | None, cached)

def _aiops_diagnostic_runner(request: Request) -> AiopsDiagnosticRunner:
    runner = cast(AiopsDiagnosticRunner | None, request.app.state.aiops_diagnostic_runner)
    if runner is None:
        mcp_client_provider = _mcp_connection_service(request)
        runner = AiopsDiagnosticService(
            repositories=_memory_repositories(request),
            llm_provider=_llm_provider(request),
            retrieval_tool=KnowledgeRetrievalTool(
                embedding_model=_embedding_model(request),
                vector_store=cast(RetrievalVectorStore, _vector_store(request)),
                rerank_model=_rerank_model(request),
                cache=_retrieval_cache(request),
            ),
            mcp_client_provider=mcp_client_provider,
            promql_provider=_promql_provider(request),
            log_store=build_log_store(
                config_path=request.app.state.project_config_path,
                mcp_client_provider=mcp_client_provider,
            ),
            case_persistor=DiagnosisCasePersistor(
                repositories=_memory_repositories(request),
                index_task_scheduler=_index_task_scheduler(request),
            ),
            tracing_provider=_tracing_provider(request),
        )
        request.app.state.aiops_diagnostic_runner = runner
    return runner

_CHUNKING_SETTINGS_UNSET = object()

def _chunking_settings(app: FastAPI) -> ChunkingSettings:
    cached = getattr(app.state, "chunking_settings", _CHUNKING_SETTINGS_UNSET)
    if cached is _CHUNKING_SETTINGS_UNSET:
        cached = load_chunking_settings(config_path=app.state.project_config_path)
        app.state.chunking_settings = cached
    return cast(ChunkingSettings, cached)

def _document_indexing_service(request: Request) -> DocumentIndexingService:
    settings = _chunking_settings(request.app)
    return DocumentIndexingService(
        repositories=_memory_repositories(request),
        embedding_model=_embedding_model(request),
        vector_store=_document_vector_store(request),
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )

def _document_indexing_service_from_app(app: FastAPI) -> DocumentIndexingService:
    settings = _chunking_settings(app)
    return DocumentIndexingService(
        repositories=cast(MemoryRepositories, app.state.memory_repositories),
        embedding_model=cast(EmbeddingModel, app.state.embedding_model)
        if app.state.embedding_model is not None
        else build_default_llm_provider(
            config_path=app.state.project_config_path
        ).create_embedding_model(),
        vector_store=cast(DocumentVectorStoreProvider, app.state.vector_store),
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )

def _index_task_scheduler(request: Request) -> DocumentIndexTaskScheduler:
    return cast(DocumentIndexTaskScheduler, request.app.state.index_task_scheduler)

def _bearer_token(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ApiErrorException("AUTH_UNAUTHENTICATED")
    return credentials.credentials

def _api_error(exc: AuthError) -> ApiErrorException:
    return ApiErrorException(exc.code, str(exc))

def _llm_config_view_payload(view: LlmConfigView) -> dict[str, object]:
    return {
        "provider": view.provider,
        "apiKeyConfigured": view.api_key_configured,
        "apiKeyLast4": view.api_key_last4,
        "baseUrl": view.base_url,
        "chatModel": view.chat_model,
        "contextWindowTokens": view.context_window_tokens,
        "embeddingModel": view.embedding_model,
        "embeddingDimensions": view.embedding_dimensions,
        "rerankModel": view.rerank_model,
        "rerankUrl": view.rerank_url,
        "temperature": view.temperature,
        "timeoutSeconds": view.timeout_seconds,
        "maxRetries": view.max_retries,
        "langfuseEnabled": view.langfuse_enabled,
        "langfuseHost": view.langfuse_host,
        "langfusePublicKeyConfigured": view.langfuse_public_key_configured,
        "langfusePublicKeyLast4": view.langfuse_public_key_last4,
        "langfuseSecretKeyConfigured": view.langfuse_secret_key_configured,
        "langfuseSecretKeyLast4": view.langfuse_secret_key_last4,
    }

def _user_payload(user: UserRecord) -> dict[str, str]:
    return {
        "id": user.id,
        "email": user.email,
        "displayName": user.display_name,
        "createdAt": user.created_at.isoformat(),
    }

def _auth_result_payload(result: AuthResult) -> dict[str, object]:
    return {
        "user": _user_payload(result.user),
        "accessToken": result.access_token,
        "tokenType": result.token_type,
    }

def _chat_session_payload(
    record: ChatSessionRecord, context_window_tokens: int
) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "title": record.title or "New chat",
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
        "memory": memory_payload(record, context_window_tokens),
    }

def _chat_message_payload(message: ChatMessageRecord) -> dict[str, object]:
    return {
        "id": message.id,
        "ownerUserId": message.owner_user_id,
        "sessionId": message.session_id,
        "role": message.role,
        "content": message.content,
        "metadata": message.metadata,
        "createdAt": message.created_at.isoformat(),
    }

def _agent_tool_call_audit_payload(record: AgentToolCallAuditRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "sessionId": record.chat_session_id,
        "diagnosticTaskId": record.diagnostic_task_id,
        "toolName": record.tool_name,
        "status": record.status,
        "arguments": record.arguments,
        "resultSummary": record.result_summary,
        "errorMessage": record.error_message,
        "startedAt": record.started_at.isoformat(),
        "completedAt": record.completed_at.isoformat() if record.completed_at is not None else None,
        "durationMs": record.duration_ms,
        "createdAt": record.created_at.isoformat(),
    }

def _normalize_chat_title(title: str | None) -> str:
    if title is None:
        return "New chat"
    normalized = " ".join(title.split())
    if normalized == "":
        return "New chat"
    return normalized[:80]

async def _maybe_generate_chat_title(
    repositories: MemoryRepositories,
    *,
    user_id: str,
    session: ChatSessionRecord,
    message_role: str,
    message_content: str,
) -> ChatSessionRecord:
    if message_role != "user" or session.title not in {None, "New chat"}:
        refreshed = await repositories.chat.get_session(
            owner_user_id=user_id,
            session_id=session.id,
        )
        return refreshed or session
    generated_title = _normalize_chat_title(message_content)
    updated = await repositories.chat.update_session_title(
        owner_user_id=user_id,
        session_id=session.id,
        title=generated_title,
    )
    return updated or session

def _diagnostic_task_payload(
    record: DiagnosticTaskRecord,
    *,
    reports: Sequence[DiagnosticReportRecord] = (),
) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "status": record.status,
        "query": record.query,
        "inputPayload": record.input_payload,
        "resultPayload": record.result_payload,
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
        "completedAt": record.completed_at.isoformat() if record.completed_at is not None else None,
        "reports": [_diagnostic_report_payload(report) for report in reports],
    }

def _alert_diagnosis_payload(
    payload: dict[str, object], diagnosis: AlertDiagnosisEntry | None
) -> dict[str, object]:
    if diagnosis is not None:
        payload["diagnosticId"] = diagnosis.diagnostic_id
        payload["diagnosisStatus"] = diagnosis.status
    return payload

def _active_alert_payload(
    alert: ActiveAlert, diagnosis: AlertDiagnosisEntry | None = None
) -> dict[str, object]:
    return _alert_diagnosis_payload(
        {
            "id": alert.id,
            "source": alert.source,
            "alertName": alert.alert_name,
            "service": alert.service,
            "severity": alert.severity,
            "status": alert.status,
            "startsAt": alert.starts_at,
            "summary": alert.summary,
            "labels": alert.labels,
            "annotations": alert.annotations,
            "context": alert.context,
        },
        diagnosis,
    )

def _active_alert_record(alert: ActiveAlert) -> ActiveAlertRecord:
    return ActiveAlertRecord(
        id=alert.id,
        source=alert.source,
        alert_name=alert.alert_name,
        service=alert.service,
        severity=alert.severity,
        status=alert.status,
        starts_at=alert.starts_at,
        summary=alert.summary,
        labels=dict(alert.labels),
        annotations=dict(alert.annotations),
        context=dict(alert.context),
    )

def _active_alert_record_payload(
    record: ActiveAlertRecord, diagnosis: AlertDiagnosisEntry | None = None
) -> dict[str, object]:
    return _alert_diagnosis_payload(
        {
            "id": record.id,
            "source": record.source,
            "alertName": record.alert_name,
            "service": record.service,
            "severity": record.severity,
            "status": record.status,
            "startsAt": record.starts_at,
            "summary": record.summary,
            "labels": record.labels,
            "annotations": record.annotations,
            "context": record.context,
        },
        diagnosis,
    )

def alert_snapshot_event(
    records: Sequence[ActiveAlertRecord],
    diagnosis: Mapping[str, AlertDiagnosisEntry] | None = None,
) -> dict[str, object]:
    """构造 alerts.snapshot 事件：每次推送全量快照，避免前端做增量合并。"""
    return {
        "id": f"evt_{uuid4().hex}",
        "type": "alerts.snapshot",
        "channel": "aiops",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "items": [
            _active_alert_record_payload(
                record, None if diagnosis is None else diagnosis.get(record.id)
            )
            for record in records
        ],
    }

async def alert_snapshot_stream(
    repository: ActiveAlertRepository,
    *,
    poll_seconds: float = 0.25,
    diagnosis_loader: Callable[
        [], Awaitable[Mapping[str, AlertDiagnosisEntry]]
    ] | None = None,
) -> AsyncIterator[str]:
    """按 revision 变化推送全量快照；revision 不变时不推送，避免无效流量。"""
    last_revision = 0
    while True:
        revision = await repository.latest_revision()
        # revision 单调递增且空快照也会 +1，因此前端能感知“告警被清空”。
        if revision > last_revision:
            last_revision = revision
            snapshot = await repository.list_active_alerts()
            # 每次推送都重新加载诊断进度，保证附加状态与任务表一致。
            diagnosis = await diagnosis_loader() if diagnosis_loader is not None else None
            yield encode_sse(alert_snapshot_event(snapshot, diagnosis))
        await asyncio.sleep(poll_seconds)

def _diagnostic_report_payload(
    record: DiagnosticReportRecord,
    *,
    evidence_ids: Sequence[str] = (),
) -> dict[str, object]:
    return {
        "id": record.id,
        "title": record.title,
        "content": record.content,
        "payload": record.payload,
        **({"diagnosis": record.payload["diagnosis"]} if "diagnosis" in record.payload else {}),
        "evidenceIds": list(evidence_ids),
        "createdAt": record.created_at.isoformat(),
    }

def _diagnostic_case_payload(record: DiagnosticCaseRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "taskId": record.task_id,
        "reportId": record.report_id,
        "documentId": record.document_id,
        "indexTaskId": record.index_task_id,
        "alertName": record.alert_name,
        "service": record.service,
        "keywords": record.keywords,
        "rootCause": record.root_cause,
        "remediation": record.remediation,
        "summary": record.summary,
        "evidenceIds": record.evidence_ids,
        "reviewStatus": record.review_status,
        "confirmedBy": record.confirmed_by,
        "confirmedAt": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "createdAt": record.created_at.isoformat(),
    }

def _diagnostic_step_payload(record: DiagnosticStepRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "taskId": record.task_id,
        "sequence": record.sequence,
        "phase": record.phase,
        "status": record.status,
        "payload": record.payload,
        "createdAt": record.created_at.isoformat(),
    }

def _diagnostic_evidence_payload(record: DiagnosticEvidenceRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "taskId": record.task_id,
        "stepId": record.step_id,
        "toolCallId": record.tool_call_id,
        "kind": record.kind,
        "source": record.source,
        "summary": record.summary,
        "payload": record.payload,
        "createdAt": record.created_at.isoformat(),
    }

def _diagnostic_case_content(
    task: DiagnosticTaskRecord,
    report: DiagnosticReportRecord,
    evidence: Sequence[DiagnosticEvidenceRecord],
) -> str:
    lines = [
        "# AIOps Diagnostic Case",
        "",
        f"Diagnostic task: {task.id}",
        f"Report: {report.id}",
        "",
        "## Incident query",
        task.query,
        "",
        "## Evidence-backed report",
        report.content,
        "",
        "## Evidence summaries",
    ]
    lines.extend(f"- [{item.kind}] {item.source}: {item.summary[:500]}" for item in evidence)
    return "\n".join(lines)

def _report_evidence_link_payload(record: ReportEvidenceLinkRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "taskId": record.task_id,
        "reportId": record.report_id,
        "evidenceId": record.evidence_id,
        "createdAt": record.created_at.isoformat(),
    }

def _graph_checkpoint_payload(record: GraphCheckpointRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "taskId": record.task_id,
        "threadId": record.thread_id,
        "checkpointNamespace": record.checkpoint_ns,
        "checkpointId": record.checkpoint_id,
        "payload": record.checkpoint_payload,
        "metadata": record.metadata,
        "createdAt": record.created_at.isoformat(),
    }

def _report_evidence_ids(
    links: Sequence[ReportEvidenceLinkRecord],
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for link in links:
        result.setdefault(link.report_id, []).append(link.evidence_id)
    return result

def _knowledge_document_payload(record: KnowledgeDocumentRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "knowledgeBaseId": record.knowledge_base_id,
        "ownerUserId": record.owner_user_id,
        "filename": record.filename,
        "sizeBytes": record.size_bytes,
        "mimeType": record.mime_type,
        "contentHash": record.content_hash,
        "status": record.status,
        "indexStatus": record.index_status,
        "chunking": _document_chunking_payload(record),
        "uploadedAt": record.uploaded_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
        "source": record.source,
    }

def _document_chunking_payload(record: KnowledgeDocumentRecord) -> dict[str, object]:
    chunking = record.metadata.get("chunking")
    if isinstance(chunking, dict):
        return cast(dict[str, object], chunking)
    return {
        "strategy": "fixed-character",
        "maxCharacters": DEFAULT_CHUNK_SIZE,
        "overlapCharacters": DEFAULT_CHUNK_OVERLAP,
    }

def _parse_chunking_configuration(raw: str) -> dict[str, object]:
    default: dict[str, object] = {
        "strategy": "fixed-character",
        "maxCharacters": DEFAULT_CHUNK_SIZE,
        "overlapCharacters": DEFAULT_CHUNK_OVERLAP,
    }
    if not raw.strip():
        return default
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT") from exc
    if not isinstance(value, dict):
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT")
    mapping = cast(dict[str, object], value)
    strategy = mapping.get("strategy")
    if strategy not in {"fixed-character", "markdown-heading", "paragraph"}:
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            "分片策略只能是 fixed-character、markdown-heading 或 paragraph。",
        )
    if strategy != "fixed-character":
        return {"strategy": strategy}
    size = mapping.get("maxCharacters")
    overlap = mapping.get("overlapCharacters")
    if (
        not isinstance(size, int)
        or not isinstance(overlap, int)
        or size < 100
        or size > 5000
        or overlap < 0
        or overlap >= size
    ):
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            "固定字符分片需要 100-5000 的最大字符数，且 overlap 必须大于等于 0 并小于最大字符数。",
        )
    return {"strategy": strategy, "maxCharacters": size, "overlapCharacters": overlap}

def _runtime_chunk_size(configuration: dict[str, object]) -> int:
    if configuration.get("strategy") == "fixed-character":
        return cast(int, configuration["maxCharacters"])
    return DEFAULT_CHUNK_SIZE

def _runtime_chunk_overlap(configuration: dict[str, object]) -> int:
    if configuration.get("strategy") == "fixed-character":
        return cast(int, configuration["overlapCharacters"])
    return 0

def _decode_indexable_document(record: KnowledgeDocumentRecord) -> str:
    value = record.metadata.get("indexableText")
    return value if isinstance(value, str) else ""

def _chat_configuration_repository(request: Request) -> UserChatConfigurationRepository:
    repository = _memory_repositories(request).chat_configurations
    if repository is None:
        raise ApiErrorException("SYSTEM_INTERNAL_ERROR")
    return repository

def _chat_prompt_repository(request: Request) -> UserChatPromptRepository:
    repository = _memory_repositories(request).chat_prompts
    if repository is None:
        raise ApiErrorException("SYSTEM_INTERNAL_ERROR")
    return repository

def _chat_skill_repository(request: Request) -> UserChatSkillRepository:
    repository = _memory_repositories(request).chat_skills
    if repository is None:
        raise ApiErrorException("SYSTEM_INTERNAL_ERROR")
    return repository

async def _read_chat_configuration(
    request: Request,
    *,
    owner_user_id: str,
) -> tuple[list[UserChatPromptRecord], list[UserChatSkillRecord], UserChatConfigurationRecord]:
    prompt_repository = _chat_prompt_repository(request)
    skill_repository = _chat_skill_repository(request)
    configuration_repository = _chat_configuration_repository(request)
    default_prompt = await prompt_repository.ensure_default(
        owner_user_id=owner_user_id,
        label=DEFAULT_CHAT_PROMPT_LABEL,
        content=DEFAULT_CHAT_PROMPT_CONTENT,
    )
    configuration = await configuration_repository.get_or_create(
        owner_user_id=owner_user_id,
        system_prompt_id=default_prompt.id,
        skill_ids=[],
    )
    prompts = await prompt_repository.list(owner_user_id=owner_user_id)
    prompt_ids = {item.id for item in prompts}
    if configuration.system_prompt_id not in prompt_ids:
        configuration = await configuration_repository.update(
            owner_user_id=owner_user_id,
            system_prompt_id=default_prompt.id,
            skill_ids=configuration.skill_ids,
        )
    skills = await skill_repository.list(owner_user_id=owner_user_id)
    available_skill_ids = {item.id for item in skills}
    selected_skill_ids = [
        item for item in dict.fromkeys(configuration.skill_ids) if item in available_skill_ids
    ]
    if selected_skill_ids != configuration.skill_ids:
        configuration = await configuration_repository.update(
            owner_user_id=owner_user_id,
            system_prompt_id=configuration.system_prompt_id,
            skill_ids=selected_skill_ids,
        )
    return prompts, skills, configuration

def _chat_configuration_payload(
    prompts: list[UserChatPromptRecord],
    skills: list[UserChatSkillRecord],
    configuration: UserChatConfigurationRecord,
) -> dict[str, object]:
    return {
        "prompts": [_chat_prompt_payload(item) for item in prompts],
        "skills": [_chat_skill_payload(item) for item in skills],
        "selection": {
            "systemPromptId": configuration.system_prompt_id,
            "skillIds": configuration.skill_ids,
            "updatedAt": configuration.updated_at.isoformat(),
        },
    }

def _chat_prompt_payload(prompt: UserChatPromptRecord) -> dict[str, object]:
    return {
        "id": prompt.id,
        "label": prompt.label,
        "content": prompt.content,
        "isDefault": prompt.is_default,
        "createdAt": prompt.created_at.isoformat(),
        "updatedAt": prompt.updated_at.isoformat(),
    }

def _chat_skill_payload(skill: UserChatSkillRecord) -> dict[str, object]:
    return {
        "id": skill.id,
        "filename": skill.filename,
        "name": skill.name,
        "description": skill.description,
        "label": skill.name,
        "contentPreview": skill.description,
        "sizeBytes": skill.size_bytes,
        "createdAt": skill.created_at.isoformat(),
        "updatedAt": skill.updated_at.isoformat(),
    }

def _document_index_task_payload(record: DocumentIndexTaskRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "ownerUserId": record.owner_user_id,
        "knowledgeBaseId": record.knowledge_base_id,
        "documentId": record.document_id,
        "status": record.status,
        "failureReason": record.failure_reason,
        "retryOfTaskId": record.retry_of_task_id,
        "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
        "startedAt": record.started_at.isoformat() if record.started_at is not None else None,
        "completedAt": record.completed_at.isoformat() if record.completed_at is not None else None,
    }

def _milvus_health_payload(result: MilvusHealthCheckResult) -> dict[str, object]:
    return {
        "ok": result.ok,
        "uri": result.uri,
        "collectionName": result.collection_name,
        "latencyMs": result.latency_ms,
        "error": result.error,
    }

def _ensure_knowledge_base_access(user: UserRecord, knowledge_base_id: str) -> None:
    if knowledge_base_id != f"kb_{user.id}":
        raise ApiErrorException("AUTH_FORBIDDEN")

def _accessible_knowledge_base_ids(user: UserRecord) -> tuple[str, ...]:
    return (f"kb_{user.id}",)

def _validate_upload(file: UploadFile, content: bytes) -> None:
    filename = file.filename or ""
    suffix = PurePosixPath(filename).suffix.lower()
    mime_type = file.content_type or ""
    display_mime_type = mime_type or "empty"
    if not content:
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            "文件不能为空，请上传包含正文的 Markdown、TXT 或 PDF。",
        )
    if len(content) > DOCUMENT_MAX_SIZE_BYTES:
        raise ApiErrorException("VALIDATION_INVALID_ARGUMENT", "文件大小不能超过 10 MB。")
    if suffix not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            "仅支持 Markdown(.md)、TXT(.txt) 与 PDF(.pdf) 文件。",
        )
    if suffix in TEXT_DOCUMENT_EXTENSIONS and mime_type not in MARKDOWN_DOCUMENT_MIME_TYPES:
        label = "TXT" if suffix == ".txt" else "Markdown"
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            f"{label} 文件的 MIME 类型不符合要求：{display_mime_type}。请上传 {suffix} 文件。",
        )
    if suffix == ".pdf" and mime_type not in PDF_DOCUMENT_MIME_TYPES:
        raise ApiErrorException(
            "VALIDATION_INVALID_ARGUMENT",
            f"PDF 文件的 MIME 类型不符合要求：{display_mime_type}。请上传有效的 .pdf 文件。",
        )

def _delete_document_vectors(
    request: Request,
    *,
    tenant_id: str,
    knowledge_base_id: str,
    document_id: str,
) -> None:
    try:
        _document_vector_store(request).delete_document_chunks(
            tenant_id=tenant_id,
            knowledge_base_id=knowledge_base_id,
            document_id=document_id,
        )
    except ApiErrorException:
        raise
    except Exception as exc:
        raise ApiErrorException("SYSTEM_INTERNAL_ERROR") from exc

