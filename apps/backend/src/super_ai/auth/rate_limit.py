"""Process-local sliding-window limiter for failed login attempts.

状态只保存在当前进程内：重启即清零。本地优先部署可以接受这一限制，
文档中已明确说明；多进程部署时每个进程独立计数。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic


def _empty_failures() -> dict[str, deque[float]]:
    return {}


@dataclass(slots=True)
class LoginRateLimiter:
    """按 key（邮箱哈希 + 客户端 IP）统计窗口内失败次数。"""

    max_failures: int
    window_seconds: float
    clock: Callable[[], float] = monotonic
    _failures: dict[str, deque[float]] = field(default_factory=_empty_failures)

    def is_limited(self, key: str) -> bool:
        """窗口内失败次数达到阈值时返回 True。"""
        return len(self._prune(key, self.clock())) >= self.max_failures

    def record_failure(self, key: str) -> None:
        """记录一次失败，并顺带清理窗口外的旧记录。"""
        now = self.clock()
        bucket = self._prune(key, now)
        if not bucket:
            bucket = deque[float]()
            self._failures[key] = bucket
        bucket.append(now)

    def clear(self, key: str) -> None:
        """登录成功后清零该 key 的失败记录。"""
        self._failures.pop(key, None)

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures.get(key)
        if bucket is None:
            return deque[float]()
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(key, None)
        return bucket
