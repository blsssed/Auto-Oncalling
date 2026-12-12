"""SSE 响应统一封装：反缓冲响应头与空闲心跳。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from typing import cast

from fastapi.responses import StreamingResponse

SSE_HEARTBEAT_SECONDS = 15.0
HEARTBEAT_FRAME = ": ping\n\n"


def sse_response(
    source: AsyncIterator[str],
    *,
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
) -> StreamingResponse:
    """把所有 SSE 流包装成统一的响应。

    ``X-Accel-Buffering: no`` 关闭 nginx 等反向代理的缓冲，``Cache-Control:
    no-cache`` 避免中间层缓存。心跳是 SSE 注释帧，客户端解析器会自动忽略。
    """
    return StreamingResponse(
        heartbeat_stream(source, interval_seconds=heartbeat_seconds),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def heartbeat_stream(
    source: AsyncIterator[str],
    *,
    interval_seconds: float = SSE_HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    """在源流空闲超过 ``interval_seconds`` 时插入注释帧。"""
    iterator = source.__aiter__()
    pending: asyncio.Task[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(_next_chunk(iterator))
            done, _ = await asyncio.wait({pending}, timeout=interval_seconds)
            if not done:
                # 源流仍在等待，先发心跳，保持连接与中间代理活跃。
                yield HEARTBEAT_FRAME
                continue
            task = pending
            pending = None
            try:
                chunk = task.result()
            except StopAsyncIteration:
                return
            yield chunk
    finally:
        if pending is not None:
            pending.cancel()
            # pending 可能已以 StopAsyncIteration 或业务异常结束；
            # 清理阶段必须吞掉它们，确保下面一定执行 aclose()。
            with suppress(BaseException):
                await pending
        aclose = cast(
            Callable[[], Awaitable[object]] | None,
            getattr(iterator, "aclose", None),
        )
        if aclose is not None:
            await aclose()


async def _next_chunk(iterator: AsyncIterator[str]) -> str:
    return await iterator.__anext__()
