"""Process-local sliding-window limiter for failed login attempts.

状态只保存在当前进程内：重启即清零。本地优先部署可以接受这一限制，
文档中已明确说明；多进程部署时每个进程独立计数。

除了「邮箱 + 客户端 IP」维度，还单独维护 IP 维度窗口，缓解同一 IP
跨账号密码喷洒。两个维度都使用同一窗口长度；字典有容量上限，超限时
先清理过期 key，再按最久未失败淘汰，避免被大量随机邮箱撑爆内存。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

DEFAULT_MAX_FAILURES = 5
DEFAULT_MAX_IP_FAILURES = 20
DEFAULT_MAX_KEYS = 10_000


def _empty_buckets() -> dict[str, deque[float]]:
    return {}


@dataclass(slots=True)
class LoginRateLimiter:
    """按 key（邮箱哈希 + 客户端 IP）和 IP 两个维度统计失败次数。"""

    max_failures: int = DEFAULT_MAX_FAILURES
    window_seconds: float = 900.0
    clock: Callable[[], float] = monotonic
    max_ip_failures: int = DEFAULT_MAX_IP_FAILURES
    max_keys: int = DEFAULT_MAX_KEYS
    _failures: dict[str, deque[float]] = field(default_factory=_empty_buckets)
    _ip_failures: dict[str, deque[float]] = field(default_factory=_empty_buckets)

    def is_limited(self, key: str, *, ip: str | None = None) -> bool:
        """任一维度窗口内失败次数达到阈值时返回 True。"""
        now = self.clock()
        if len(self._prune(self._failures, key, now)) >= self.max_failures:
            return True
        return ip is not None and len(self._prune(self._ip_failures, ip, now)) >= (
            self.max_ip_failures
        )

    def record_failure(self, key: str, *, ip: str | None = None) -> None:
        """记录一次失败，并顺带清理窗口外的旧记录。"""
        now = self.clock()
        self._record(self._failures, key, now)
        if ip is not None:
            self._record(self._ip_failures, ip, now)

    def clear(self, key: str) -> None:
        """登录成功后清零该 key 的失败记录（不清 IP 维度）。"""
        self._failures.pop(key, None)

    def _record(
        self,
        store: dict[str, deque[float]],
        key: str,
        now: float,
    ) -> None:
        bucket = self._prune(store, key, now)
        if not bucket:
            self._make_room(store, now)
            bucket = deque[float]()
            store[key] = bucket
        bucket.append(now)

    def _prune(
        self,
        store: dict[str, deque[float]],
        key: str,
        now: float,
    ) -> deque[float]:
        bucket = store.get(key)
        if bucket is None:
            return deque[float]()
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            store.pop(key, None)
        return bucket

    def _make_room(self, store: dict[str, deque[float]], now: float) -> None:
        """容量满时先清理过期 key，再淘汰最久未失败的 key。"""
        if len(store) < self.max_keys:
            return
        cutoff = now - self.window_seconds
        for key in list(store.keys()):
            bucket = store[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                store.pop(key, None)
        while len(store) >= self.max_keys and store:
            oldest_key = min(store, key=lambda item: store[item][-1])
            store.pop(oldest_key, None)
