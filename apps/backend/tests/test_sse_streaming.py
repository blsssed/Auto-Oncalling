from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from super_ai.api.sse import HEARTBEAT_FRAME, heartbeat_stream, sse_response


@pytest.mark.asyncio
async def test_heartbeat_stream_emits_comment_frame_while_idle() -> None:
    release = asyncio.Event()

    async def source() -> AsyncIterator[str]:
        await release.wait()
        yield "data: one\n\n"

    stream = heartbeat_stream(source(), interval_seconds=0.01)
    assert await stream.__anext__() == HEARTBEAT_FRAME
    release.set()
    assert await stream.__anext__() == "data: one\n\n"
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


@pytest.mark.asyncio
async def test_sse_response_sets_anti_buffering_headers() -> None:
    async def source() -> AsyncIterator[str]:
        yield "data: one\n\n"

    response = sse_response(source())

    assert response.media_type == "text/event-stream"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["cache-control"] == "no-cache"
