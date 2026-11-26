"""Integration coverage for branch-local availability over PostgreSQL state."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from domain.clock import FixedClock
from domain.services import DefaultBusinessService
from storage.repositories import PostgresBusinessRepository

pytestmark = pytest.mark.integration


async def test_availability_uses_branch_local_hours_and_aware_instants(
    repository: PostgresBusinessRepository,
) -> None:
    india = ZoneInfo("Asia/Kolkata")
    service = DefaultBusinessService(
        repository,
        clock=FixedClock(datetime(2026, 1, 15, 10, 0, tzinfo=india)),
    )

    availability = await service.check_available_slots(
        "bra_001",
        "svc_001",
        date(2030, 1, 7),
    )

    assert availability.timezone == "Asia/Kolkata"
    assert len(availability.slots) == 21
    assert availability.slots[0].start_at.timetz().replace(tzinfo=None) == time(8, 0)
    assert availability.slots[-1].start_at.timetz().replace(tzinfo=None) == time(18, 0)
    assert all(slot.start_at.utcoffset() is not None for slot in availability.slots)
