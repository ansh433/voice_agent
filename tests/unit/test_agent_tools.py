"""Unit coverage for read-only MotorMitra voice tools."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from livekit.agents import ToolError

from agent.tools import ANDHERI_BRANCH_ID, create_read_tools
from domain import (
    Availability,
    AvailableSlot,
    ServiceType,
)

pytestmark = pytest.mark.unit
INDIA = ZoneInfo("Asia/Kolkata")


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


class FakeBusinessService:
    def __init__(self) -> None:
        self.service_branch_id: str | None = None
        self.availability_request: tuple[str, str, date] | None = None

    async def list_services(self, branch_id: str | None = None) -> tuple[ServiceType, ...]:
        self.service_branch_id = branch_id
        return (
            ServiceType(
                service_id="svc_001",
                name="General Inspection",
                duration_minutes=60,
                description="Multi-point visual and diagnostic inspection.",
                base_price=Decimal("999.00"),
            ),
        )

    async def check_available_slots(
        self,
        branch_id: str,
        service_id: str,
        on_date: date,
    ) -> Availability:
        self.availability_request = (branch_id, service_id, on_date)
        return Availability(
            branch_id=branch_id,
            service_id=service_id,
            on_date=on_date,
            timezone="Asia/Kolkata",
            slots=(
                AvailableSlot(
                    start_at=datetime(2030, 1, 7, 10, 0, tzinfo=INDIA),
                    end_at=datetime(2030, 1, 7, 11, 0, tzinfo=INDIA),
                ),
            ),
        )


def _tools(
    service: FakeBusinessService,
    logger: RecordingLogger,
    *,
    timeout_seconds: float = 2.0,
):
    tools = create_read_tools(service, logger, timeout_seconds=timeout_seconds)  # type: ignore[arg-type]
    return {tool.id: tool for tool in tools}


async def test_list_services_is_fixed_to_the_single_andheri_shop() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["list_services"]

    result = await tool()

    assert service.service_branch_id == ANDHERI_BRANCH_ID
    assert result == {
        "shop": "MotorMitra Andheri East",
        "services": [
            {
                "service_id": "svc_001",
                "name": "General Inspection",
                "duration_minutes": 60,
                "description": "Multi-point visual and diagnostic inspection.",
                "base_price_inr": "999.00",
            }
        ],
    }


async def test_check_available_slots_parses_date_and_returns_local_times() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["check_available_slots"]

    result = await tool(service_id="svc_001", appointment_date="2030-01-07")

    assert service.availability_request == (
        ANDHERI_BRANCH_ID,
        "svc_001",
        date(2030, 1, 7),
    )
    assert result == {
        "service_id": "svc_001",
        "date": "2030-01-07",
        "timezone": "Asia/Kolkata",
        "available_slots": [
            {
                "start_at": "2030-01-07T10:00:00+05:30",
                "end_at": "2030-01-07T11:00:00+05:30",
            }
        ],
    }


async def test_invalid_date_is_returned_as_a_tool_error() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["check_available_slots"]

    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        await tool(service_id="svc_001", appointment_date="next Monday")

    assert logger.events[-1][0] == "tool_failed"


