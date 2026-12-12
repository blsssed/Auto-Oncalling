"""``system`` API routes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from super_ai.api.deps import (
    UpdateLlmConfigurationRequest,
    _config_permission_warnings,
    _configuration_check_payload,
    _current_user,
    _invalidate_llm_runtime_cache,
    _llm_config_view_payload,
    _mcp_client,
    _memory_repositories,
    _runtime_dependency_payload,
)
from super_ai.auth.repositories import UserRecord
from super_ai.foundation import get_foundation_info
from super_ai.llm.config_writer import (
    ApiKeyRequiredError,
    LlmConfigApplyError,
    LlmConfigUpdate,
    UserConfigInvalidError,
    apply_llm_config_update,
    load_llm_config_view,
)
from super_ai.project_config import (
    ProjectConfigurationError,
)
from super_ai.runtime_metrics import PROCESS_METRICS

from ..responses import ApiErrorException, success_response

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> object:
    # 只反映进程自身信息，不探测数据库/Milvus/LLM，保证探针不被外部依赖拖垮。
    foundation = get_foundation_info()
    return success_response(
        request,
        {
            "service": foundation.service,
            "status": foundation.status,
            "version": foundation.version,
        },
    )


@router.get("/metrics")
async def metrics(request: Request) -> object:
    # Prometheus 文本格式：进程内计数重启清零、多进程各自独立。
    background_jobs: dict[tuple[str, str], int] = {}
    job_repository = _memory_repositories(request).background_jobs
    if job_repository is not None:
        try:
            background_jobs = await job_repository.count_by_kind_state()
        except Exception:
            # 指标端点不能因数据库故障整体失败；保留其他进程内指标。
            background_jobs = {}
    request_metrics = request.app.state.request_metrics.render_prometheus()
    body = request_metrics + PROCESS_METRICS.render_prometheus(
        background_jobs=background_jobs
    )
    return Response(
        content=body,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@router.get("/health/mcp")
async def mcp_health(request: Request) -> object:
    # MCP 未就绪返回 503，便于负载均衡与运维直接判断依赖状态。
    result = await _mcp_client(request).readiness()
    return success_response(request, result, status_code=200 if result["ok"] else 503)


@router.get("/ready")
async def ready(request: Request) -> object:
    # 四项依赖全部 ok 才返回 200；任一失败返回 503，但 body 仍给出明细。
    dependencies = await _runtime_dependency_payload(request)
    is_ready = all(bool(component["ok"]) for component in dependencies.values())
    return success_response(
        request,
        {"status": "ready" if is_ready else "degraded", "dependencies": dependencies},
        status_code=200 if is_ready else 503,
    )


@router.get("/config/check")
async def config_check(request: Request) -> object:
    # 配置合法性（valid）与运行时依赖（ok）分开判断，便于区分配置问题与依赖问题。
    configuration = _configuration_check_payload(request)
    dependencies = await _runtime_dependency_payload(request)
    is_valid = all(bool(component["valid"]) for component in configuration.values())
    is_ready = all(bool(component["ok"]) for component in dependencies.values())
    return success_response(
        request,
        {
            "status": "ready" if is_valid and is_ready else "degraded",
            "configuration": configuration,
            "dependencies": dependencies,
            "permissionWarnings": _config_permission_warnings(
                request.app.state.project_config_path
            ),
        },
        status_code=200 if is_valid and is_ready else 503,
    )


@router.get("/config/llm")
async def get_llm_configuration(
    request: Request,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    # 掩码视图：只返回 apiKeyConfigured/apiKeyLast4，绝不回传密钥本体。
    try:
        view = load_llm_config_view(request.app.state.project_config_path)
    except ProjectConfigurationError as exc:
        raise ApiErrorException("BUSINESS_CONFLICT") from exc
    return success_response(request, _llm_config_view_payload(view))


@router.put("/config/llm")
async def update_llm_configuration(
    request: Request,
    body: UpdateLlmConfigurationRequest,
    user: Annotated[UserRecord, Depends(_current_user)],
) -> object:
    update = LlmConfigUpdate(
        api_key=body.api_key,
        base_url=body.base_url.strip(),
        chat_model=body.chat_model.strip(),
        context_window_tokens=body.context_window_tokens,
        embedding_model=body.embedding_model.strip(),
        embedding_dimensions=body.embedding_dimensions,
        rerank_model=body.rerank_model.strip(),
        rerank_url=body.rerank_url.strip(),
        temperature=body.temperature,
        timeout_seconds=body.timeout_seconds,
        max_retries=body.max_retries,
        langfuse_enabled=body.langfuse_enabled,
        langfuse_host=body.langfuse_host,
        langfuse_public_key=body.langfuse_public_key,
        langfuse_secret_key=body.langfuse_secret_key,
    )
    try:
        view = apply_llm_config_update(request.app.state.project_config_path, update)
    except ApiKeyRequiredError as exc:
        raise ApiErrorException("VALIDATION_MISSING_FIELD", str(exc)) from exc
    except UserConfigInvalidError as exc:
        raise ApiErrorException("BUSINESS_CONFLICT") from exc
    except ProjectConfigurationError as exc:
        raise ApiErrorException("BUSINESS_CONFLICT") from exc
    except LlmConfigApplyError as exc:
        raise ApiErrorException("MODEL_CONFIGURATION_INVALID") from exc
    # 写盘成功后让运行时缓存失效，下一个请求即用新配置重建 provider。
    _invalidate_llm_runtime_cache(request.app)
    return success_response(request, _llm_config_view_payload(view))
