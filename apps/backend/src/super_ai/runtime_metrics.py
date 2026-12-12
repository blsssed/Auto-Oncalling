"""进程内运行指标：后台任务、MCP 工具调用与 LLM token。

这些计数在单进程内累计，重启清零；``/metrics`` 读取快照并渲染成
Prometheus 文本格式。增量更新只做一次字典加法，避免在热路径做重活。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from threading import Lock


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class RuntimeMetrics:
    """线程安全的进程内计数器集合。"""

    def __init__(self) -> None:
        self._background_job_runs: Counter[tuple[str, str]] = Counter()
        self._llm_tokens: Counter[tuple[str, str]] = Counter()
        self._lock = Lock()
        self._mcp_tool_calls: Counter[str] = Counter()

    def record_background_job_run(self, *, kind: str, outcome: str) -> None:
        with self._lock:
            self._background_job_runs[(kind, outcome)] += 1

    def record_mcp_tool_call(self, *, status: str) -> None:
        with self._lock:
            self._mcp_tool_calls[status] += 1

    def record_llm_tokens(self, *, model: str, kind: str, tokens: int) -> None:
        if tokens <= 0:
            return
        with self._lock:
            self._llm_tokens[(model, kind)] += tokens

    def reset(self) -> None:
        """清空所有计数；供测试隔离使用。"""
        with self._lock:
            self._background_job_runs.clear()
            self._mcp_tool_calls.clear()
            self._llm_tokens.clear()

    def render_prometheus(
        self,
        *,
        background_jobs: Mapping[tuple[str, str], int] | None = None,
    ) -> str:
        """渲染本模块负责的指标；gauge 由调用方从持久化状态提供。"""
        lines: list[str] = []
        lines.append("# HELP background_jobs Current background jobs by kind and state.")
        lines.append("# TYPE background_jobs gauge")
        for (kind, state), count in sorted((background_jobs or {}).items()):
            lines.append(
                f'background_jobs{{kind="{_escape_label(kind)}",'
                f'state="{_escape_label(state)}"}} {count}'
            )

        lines.append("# HELP background_job_runs_total Background job runs by kind and outcome.")
        lines.append("# TYPE background_job_runs_total counter")
        with self._lock:
            background_runs = sorted(self._background_job_runs.items())
            mcp_calls = sorted(self._mcp_tool_calls.items())
            llm_tokens = sorted(self._llm_tokens.items())
        for (kind, outcome), count in background_runs:
            lines.append(
                f'background_job_runs_total{{kind="{_escape_label(kind)}",'
                f'outcome="{_escape_label(outcome)}"}} {count}'
            )

        lines.append("# HELP mcp_tool_calls_total MCP tool calls by final status.")
        lines.append("# TYPE mcp_tool_calls_total counter")
        for status, count in mcp_calls:
            lines.append(
                f'mcp_tool_calls_total{{status="{_escape_label(status)}"}} {count}'
            )

        lines.append("# HELP llm_tokens_total LLM tokens by model and direction.")
        lines.append("# TYPE llm_tokens_total counter")
        for (model, kind), count in llm_tokens:
            lines.append(
                f'llm_tokens_total{{model="{_escape_label(model)}",'
                f'kind="{_escape_label(kind)}"}} {count}'
            )
        return "\n".join(lines) + "\n"


PROCESS_METRICS = RuntimeMetrics()
