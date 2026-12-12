"""FastAPI 应用工厂；监控链路的入口和返回口都在这里。

路由按能力拆分在 ``super_ai.api.routers``；共享依赖、请求模型和
响应载荷在 ``super_ai.api.deps``。本文件只保留 lifespan、中间件、
异常处理、应用状态初始化与 router 注册。
"""
# pyright: reportUnusedFunction=false
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic
from typing import cast
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from super_ai.alerts import (
    ActiveAlertProvider,
)
from super_ai.api.deps import (  # noqa: F401
    _RETRIEVAL_CACHE_UNSET,
    _TRACING_PROVIDER_UNSET,
    AiopsDiagnosticRunner,
    AlertDiagnosisEntry,
    DocumentIndexTaskScheduler,
    DurableDocumentIndexTaskScheduler,
    MilvusHealthCheckProvider,
    _alert_poll_job_handler,
    _diagnostic_replay_sequence,
    _document_index_job_handler,
    _ensure_alert_poll,
    _warn_insecure_config_permissions,
    aiops_job_handler,
    alert_snapshot_event,
    alert_snapshot_stream,
    logger,
)
from super_ai.api.routers import (
    aiops,
    auth,
    chat,
    feedback,
    jobs,
    knowledge,
    mcp,
    prometheus,
    system,
)
from super_ai.auth.service import AuthService
from super_ai.auth.settings import load_auth_settings
from super_ai.auth.sqlite import SQLiteAuthRepository
from super_ai.chat import (
    ChatAgentRunner,
)
from super_ai.jobs import BackgroundJobRuntime
from super_ai.llm import (
    EmbeddingModel,
    LlmProvider,
    RerankModel,
)
from super_ai.memory.database import (
    create_memory_engine,
    create_memory_session_factory,
)
from super_ai.memory.sqlite import create_sqlite_memory_repositories
from super_ai.observability import (
    configure_structured_logging,
    elapsed_ms,
    emit_event,
    reset_request_id,
    set_request_id,
)
from super_ai.outbound_url import load_outbound_policy
from super_ai.vector_store import (
    build_default_milvus_vector_store,
)

from .observability import RequestMetrics
from .responses import ApiErrorException, error_response

# 兼容既有测试的导入路径；这些符号在拆分后由 deps 定义。
__all__ = [
    "AiopsDiagnosticRunner",
    "AlertDiagnosisEntry",
    "_RETRIEVAL_CACHE_UNSET",
    "_TRACING_PROVIDER_UNSET",
    "_diagnostic_replay_sequence",
    "alert_snapshot_event",
    "alert_snapshot_stream",
]


def create_app(
    *,
    database_url: str | None = None,
    project_config_path: str | Path | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    vector_store: MilvusHealthCheckProvider | None = None,
    embedding_model: EmbeddingModel | None = None,
    rerank_model: RerankModel | None = None,
    llm_provider: LlmProvider | None = None,
    chat_agent_runner: ChatAgentRunner | None = None,
    aiops_diagnostic_runner: AiopsDiagnosticRunner | None = None,
    alert_provider: ActiveAlertProvider | None = None,
    index_task_scheduler: DocumentIndexTaskScheduler | None = None,
) -> FastAPI:
    """Create the backend API application."""
    resolved_project_config_path = (
        str(project_config_path) if project_config_path is not None else None
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        # 先启动任务 runtime，再确保全局告警轮询存在；顺序不能颠倒。
        runtime = cast(BackgroundJobRuntime, application.state.background_job_runtime)
        await runtime.start()
        await _ensure_alert_poll(application)
        try:
            yield
        finally:
            # 先停 worker 再释放连接池，避免后台任务继续使用已关闭的连接。
            await runtime.stop()
            owned_engine = cast(AsyncEngine | None, application.state.memory_engine)
            if owned_engine is not None:
                await owned_engine.dispose()

    configure_structured_logging()
    app = FastAPI(title="Super AI API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    engine: AsyncEngine | None = None
    if session_factory is None:
        engine = create_memory_engine(database_url, config_path=resolved_project_config_path)
        session_factory = create_memory_session_factory(engine)
    app.state.project_config_path = resolved_project_config_path
    app.state.outbound_policy = load_outbound_policy(resolved_project_config_path)
    # 权限问题只告警不阻断：本地首次运行可能还没有配置文件。
    _warn_insecure_config_permissions(resolved_project_config_path)
    app.state.memory_engine = engine
    app.state.memory_session_factory = session_factory
    auth_repository = SQLiteAuthRepository(session_factory)
    app.state.auth_repository = auth_repository
    app.state.auth_settings = load_auth_settings(resolved_project_config_path)
    app.state.auth_service = AuthService(
        auth_repository,
        settings=app.state.auth_settings,
    )
    repositories = create_sqlite_memory_repositories(session_factory)
    app.state.memory_repositories = repositories
    app.state.vector_store = vector_store or build_default_milvus_vector_store(
        config_path=resolved_project_config_path
    )
    app.state.embedding_model = embedding_model
    app.state.rerank_model = rerank_model
    app.state.llm_provider = llm_provider
    app.state.chat_agent_runner = chat_agent_runner
    app.state.aiops_diagnostic_runner = aiops_diagnostic_runner
    app.state.alert_provider = alert_provider
    # 记录哪些 provider 是测试注入的：配置热生效时绝不能覆盖注入的 fake。
    app.state.injected_providers = {
        "embedding_model": embedding_model is not None,
        "rerank_model": rerank_model is not None,
        "llm_provider": llm_provider is not None,
        "chat_agent_runner": chat_agent_runner is not None,
        "aiops_diagnostic_runner": aiops_diagnostic_runner is not None,
    }
    if repositories.background_jobs is None:
        raise RuntimeError("Background job repository is required.")
    background_runtime = BackgroundJobRuntime(repositories.background_jobs)
    background_runtime.register("document_index", _document_index_job_handler(app))
    background_runtime.register("aiops_diagnosis", aiops_job_handler(app))
    background_runtime.register("alert_poll", _alert_poll_job_handler(app))
    app.state.background_job_runtime = background_runtime
    app.state.index_task_scheduler = index_task_scheduler or DurableDocumentIndexTaskScheduler(app)
    app.state.request_metrics = RequestMetrics()

    @app.middleware("http")
    async def observe_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # request id 优先复用上游传入值，便于跨服务串联；缺失时本地生成。
        request_id = request.headers.get("x-request-id") or f"req_{uuid4().hex}"
        request.state.request_id = request_id
        # ContextVar 让后续日志/事件自动带上 requestId，必须在 finally 中重置。
        correlation_token = set_request_id(request_id)
        started_at = monotonic()
        response: Response | None = None
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            return response
        except Exception as exc:
            # 只记录异常类型，避免把可能含敏感数据的原始异常消息写入日志。
            emit_event(logger, "request.error", errorCategory=exc.__class__.__name__)
            raise
        finally:
            # 未产生响应时按 500 计失败；指标与完成事件在 finally 中始终记录。
            status_code = response.status_code if response is not None else 500
            latency_ms = elapsed_ms(started_at)
            app.state.request_metrics.record(latency_ms=latency_ms, status_code=status_code)
            emit_event(
                logger,
                "request.complete",
                method=request.method,
                path=request.url.path,
                status=status_code,
                latencyMs=latency_ms,
            )
            reset_request_id(correlation_token)

    @app.exception_handler(ApiErrorException)
    async def handle_api_error(request: Request, exc: ApiErrorException) -> object:
        # 业务错误只记录错误码；响应沿用统一 envelope 与错误目录文案。
        emit_event(logger, "request.error", errorCode=exc.code)
        return error_response(request, exc.code, message=exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, _exc: RequestValidationError) -> object:
        # 校验失败不记录请求体，统一返回 VALIDATION_INVALID_ARGUMENT。
        emit_event(logger, "request.error", errorCode="VALIDATION_INVALID_ARGUMENT")
        return error_response(request, "VALIDATION_INVALID_ARGUMENT")

    app.include_router(system.router)
    app.include_router(auth.router)
    app.include_router(jobs.router)
    app.include_router(feedback.router)
    app.include_router(mcp.router)
    app.include_router(prometheus.router)
    app.include_router(knowledge.router)
    app.include_router(chat.router)
    app.include_router(aiops.router)
    return app
