from __future__ import annotations

from pathlib import Path

from super_ai.api.app import create_app
from super_ai.vector_store import MilvusHealthCheckResult

# 拆分 app.py 前从 create_app 内冻结的 (method, path) 集合；拆分后必须完全一致。
EXPECTED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
    ("GET", "/health"),
    ("GET", "/metrics"),
    ("GET", "/health/mcp"),
    ("GET", "/ready"),
    ("GET", "/config/check"),
    ("GET", "/config/llm"),
    ("PUT", "/config/llm"),
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
    ("GET", "/auth/me"),
    ("PUT", "/auth/profile"),
    ("PUT", "/auth/password"),
    ("GET", "/background-jobs"),
    ("GET", "/background-jobs/{job_id}"),
    ("POST", "/background-jobs/{job_id}:cancel"),
    ("POST", "/background-jobs/{job_id}:retry"),
    ("GET", "/feedback"),
    ("POST", "/feedback"),
    ("DELETE", "/feedback/{feedback_id}"),
    ("GET", "/mcp/connections"),
    ("POST", "/mcp/connections"),
    ("PUT", "/mcp/connections/{connection_id}"),
    ("DELETE", "/mcp/connections/{connection_id}"),
    ("POST", "/mcp/connections/{connection_id}:check"),
    ("GET", "/prometheus/sources"),
    ("POST", "/prometheus/sources"),
    ("PUT", "/prometheus/sources/{source_id}"),
    ("DELETE", "/prometheus/sources/{source_id}"),
    ("POST", "/prometheus/sources/{source_id}:check"),
    ("GET", "/prometheus/labels/{label}/values"),
    ("POST", "/prometheus/query"),
    ("POST", "/prometheus/query-range"),
    ("GET", "/knowledge-bases"),
    ("GET", "/knowledge-bases/{knowledge_base_id}/documents"),
    ("POST", "/knowledge-bases/{knowledge_base_id}/documents"),
    ("GET", "/knowledge-bases/{knowledge_base_id}/documents/{document_id}"),
    ("GET", "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/chunk-preview"),
    ("DELETE", "/knowledge-bases/{knowledge_base_id}/documents/{document_id}"),
    ("POST", "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks"),
    ("GET", "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks/{task_id}"),
    (
        "POST",
        "/knowledge-bases/{knowledge_base_id}/documents/{document_id}/index-tasks/{task_id}:retry",
    ),
    ("POST", "/chat/sessions"),
    ("GET", "/chat/configuration"),
    ("PUT", "/chat/configuration"),
    ("POST", "/chat/prompts"),
    ("PUT", "/chat/prompts/{prompt_id}"),
    ("DELETE", "/chat/prompts/{prompt_id}"),
    ("POST", "/chat/skills"),
    ("DELETE", "/chat/skills/{skill_id}"),
    ("GET", "/chat/sessions"),
    ("GET", "/chat/sessions/{session_id}"),
    ("GET", "/chat/sessions/{session_id}/tool-call-audits"),
    ("PUT", "/chat/sessions/{session_id}/memory"),
    ("POST", "/chat/sessions/{session_id}/memory:compact"),
    ("POST", "/chat/sessions/{session_id}/messages"),
    ("POST", "/chat/sessions/{session_id}/messages:stream"),
    ("POST", "/chat/sessions/{session_id}/messages:clear"),
    ("DELETE", "/chat/sessions/{session_id}"),
    ("POST", "/aiops/diagnostics"),
    ("GET", "/aiops/alerts/active"),
    ("GET", "/aiops/alerts/stream"),
    ("GET", "/aiops/diagnostics"),
    ("GET", "/aiops/diagnostic-cases"),
    ("GET", "/aiops/diagnostic-cases/{case_id}"),
    ("GET", "/aiops/diagnostics/{diagnostic_id}"),
    ("GET", "/aiops/diagnostics/{diagnostic_id}/evidence-chain"),
    ("POST", "/aiops/diagnostics/{diagnostic_id}:stream"),
    ("POST", "/aiops/diagnostics/{diagnostic_id}:save-to-knowledge"),
    }
)


class FakeVectorStore:
    def health_check(self) -> MilvusHealthCheckResult:
        return MilvusHealthCheckResult(True, "http://milvus.test", "chunks", 1.0)


def test_route_set_is_unchanged_after_app_split(tmp_path: Path) -> None:
    config_path = tmp_path / "project.json"
    config_path.write_text("{}", encoding="utf-8")
    app = create_app(
        database_url="sqlite+aiosqlite:///:memory:",
        project_config_path=config_path,
        vector_store=FakeVectorStore(),
    )

    actual = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }

    assert len(EXPECTED_ROUTES) == 69
    assert actual == EXPECTED_ROUTES
