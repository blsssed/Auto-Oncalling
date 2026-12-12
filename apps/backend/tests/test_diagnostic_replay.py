from __future__ import annotations

# pyright: reportPrivateUsage=false
from datetime import datetime, timezone
from typing import cast

import pytest

from super_ai.api.app import _diagnostic_replay_sequence
from super_ai.memory.repositories import (
    BackgroundJobEventRecord,
    BackgroundJobRepository,
)


class FakeEventRepository:
    def __init__(self, events: list[BackgroundJobEventRecord]) -> None:
        self._events = events

    async def list_events(
        self,
        *,
        owner_user_id: str,
        job_id: str,
        after_sequence: int = 0,
    ) -> list[BackgroundJobEventRecord]:
        return [
            event
            for event in self._events
            if event.owner_user_id == owner_user_id
            and event.job_id == job_id
            and event.sequence > after_sequence
        ]


def _event(sequence: int, event_id: str) -> BackgroundJobEventRecord:
    return BackgroundJobEventRecord(
        id=f"job_event_{sequence}",
        job_id="job_1",
        owner_user_id="user_1",
        sequence=sequence,
        payload={"id": event_id, "type": "task.status"},
        created_at=datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_replay_resumes_after_last_event_id() -> None:
    repository = cast(
        BackgroundJobRepository,
        FakeEventRepository([_event(1, "evt_1"), _event(2, "evt_2")]),
    )

    sequence = await _diagnostic_replay_sequence(
        repository,
        owner_user_id="user_1",
        job_id="job_1",
        last_event_id="evt_2",
    )

    assert sequence == 2


@pytest.mark.asyncio
async def test_replay_starts_from_zero_without_a_known_event_id() -> None:
    repository = cast(
        BackgroundJobRepository,
        FakeEventRepository([_event(1, "evt_1")]),
    )

    assert (
        await _diagnostic_replay_sequence(
            repository,
            owner_user_id="user_1",
            job_id="job_1",
            last_event_id=None,
        )
        == 0
    )
    assert (
        await _diagnostic_replay_sequence(
            repository,
            owner_user_id="user_1",
            job_id="job_1",
            last_event_id="evt_missing",
        )
        == 0
    )
