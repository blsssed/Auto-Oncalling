from __future__ import annotations

# pyright: reportPrivateUsage=false
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from alembic import command
from alembic.config import Config

from super_ai.aiops.usage import usage_from_response
from super_ai.api.app import create_app
from super_ai.jobs import BackgroundJobRuntime
from super_ai.mcp_client import LocalMcpClient
from super_ai.memory.repositories import (
    BackgroundJobRecord,
    BackgroundJobRepository,
    MemoryRepositories,
)
from super_ai.runtime_metrics import PROCESS_METRICS
from super_ai.vector_store import MilvusHealthCheckResult


class FakeVectorStore:
    def health_check(self) -> MilvusHealthCheckResult:
        return MilvusHealthCheckResult(True, "http://milvus.test", "chunks", 1.0)


@pytest.fixture(autouse=True)
def reset_process_metrics() -> Iterator[None]:
    PROCESS_METRICS.reset()
    yield
    PROCESS_METRICS.reset()


@pytest.fixture
def migrated_database_url(tmp_path: Path) -> str:
    database_path = tmp_path / "runtime-metrics.sqlite3"
    config = Config("alembic.ini")
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{database_path}")
    command.upgrade(config, "head")
    return f"sqlite+aiosqlite:///{database_path}"


def test_render_prometheus_exposes_new_counters() -> None:
    PROCESS_METRICS.record_background_job_run(kind="document_index", outcome="succeeded")
    PROCESS_METRICS.record_mcp_tool_call(status="completed")
    PROCESS_METRICS.record_llm_tokens(model="qwen-test", kind="input", tokens=12)

    rendered = PROCESS_METRICS.render_prometheus(
        background_jobs={("document_index", "queued"): 2}
    )

    assert 'background_jobs{kind="document_index",state="queued"} 2' in rendered
    assert (
        'background_job_runs_total{kind="document_index",outcome="succeeded"} 1'
        in rendered
    )
    assert 'mcp_tool_calls_total{status="completed"} 1' in rendered
    assert 'llm_tokens_total{model="qwen-test",kind="input"} 12' in rendered
    assert "# TYPE background_jobs gauge" in rendered


def test_usage_from_response_records_input_and_output_tokens() -> None:
    response = SimpleNamespace(
        usage_metadata={
            "input_tokens": 3,
            "output_tokens": 5,
            "total_tokens": 8,
        }
    )

    usage = usage_from_response(response, latency_ms=10, model="qwen-test")

    rendered = PROCESS_METRICS.render_prometheus()
    assert usage.total_tokens == 8
    assert 'llm_tokens_total{model="qwen-test",kind="input"} 3' in rendered
    assert 'llm_tokens_total{model="qwen-test",kind="output"} 5' in rendered


@pytest.mark.asyncio
async def test_metrics_endpoint_renders_prometheus_text_and_job_gauges(
    migrated_database_url: str,
) -> None:
    app = create_app(
        database_url=migrated_database_url,
        vector_store=FakeVectorStore(),
    )
    repositories = cast(MemoryRepositories, app.state.memory_repositories)
    assert repositories.background_jobs is not None
    await repositories.background_jobs.enqueue(
        owner_user_id="user_metrics",
        job_id="job_metrics",
        kind="document_index",
        resource_type="document_index_task",
        resource_id="task_metrics",
    )
    PROCESS_METRICS.record_mcp_tool_call(status="failed")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert 'background_jobs{kind="document_index",state="queued"} 1' in response.text
    assert 'mcp_tool_calls_total{status="failed"} 1' in response.text
    assert "http_requests_total" in response.text


@pytest.mark.asyncio
async def test_background_job_runtime_records_run_outcome() -> None:
    now = datetime.now(timezone.utc)
    job = BackgroundJobRecord(
        id="job_metric_runtime",
        owner_user_id="user_metrics",
        kind="document_index",
        resource_type="document_index_task",
        resource_id="task_metrics",
        status="running",
        payload={},
        attempt=0,
        max_attempts=1,
        timeout_seconds=5,
        available_at=now,
        lease_owner="worker",
        lease_expires_at=now,
        cancel_requested_at=None,
        retry_of_job_id=None,
        error_message=None,
        created_at=now,
        updated_at=now,
        started_at=now,
        completed_at=None,
    )

    class FakeRepository:
        async def get(self, **_kwargs: object) -> BackgroundJobRecord:
            return job

        async def renew_lease(self, **_kwargs: object) -> bool:
            return True

        async def mark_succeeded(self, **_kwargs: object) -> BackgroundJobRecord:
            return job

    runtime = BackgroundJobRuntime(cast(BackgroundJobRepository, FakeRepository()))

    async def handler(_context: object) -> None:
        return None

    runtime.register("document_index", handler)
    await runtime._execute(job, "worker")

    rendered = PROCESS_METRICS.render_prometheus()
    assert (
        'background_job_runs_total{kind="document_index",outcome="succeeded"} 1'
        in rendered
    )


@pytest.mark.asyncio
async def test_mcp_tool_call_records_completed_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = SimpleNamespace(isError=False, content=[])
    client = LocalMcpClient("http://mcp.test/sse")

    async def fake_run(_operation: object) -> object:
        return result

    monkeypatch.setattr(client, "_run", fake_run)
    await client.call_tool("SearchLog", {})

    rendered = PROCESS_METRICS.render_prometheus()
    assert 'mcp_tool_calls_total{status="completed"} 1' in rendered
