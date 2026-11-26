"""Unit coverage for read-only MotorMitra voice tools."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from livekit.agents import ToolError

from agent.state import SessionData
from agent.tools import ANDHERI_BRANCH_ID, create_read_tools
from domain import (
    AppointmentStatus,
    Availability,
    AvailableSlot,
    PreferredLanguage,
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
        self.appointments: tuple[object, ...] = ()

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

    async def list_customer_appointments(self, customer_id: str) -> tuple[object, ...]:
        return self.appointments


def _tools(
    service: FakeBusinessService,
    logger: RecordingLogger,
    *,
    timeout_seconds: float = 2.0,
):
    tools = create_read_tools(service, logger, timeout_seconds=timeout_seconds)  # type: ignore[arg-type]
    return {tool.id: tool for tool in tools}


def _context(service: FakeBusinessService) -> object:
    return SimpleNamespace(
        userdata=SessionData(
            customer_id="cus_001",
            first_name="Aarav",
            preferred_language=PreferredLanguage.HINGLISH,
            vehicles=(),
            services=(
                ServiceType(
                    service_id="svc_001",
                    name="General Inspection",
                    duration_minutes=60,
                    description="Inspection",
                    base_price=Decimal("999.00"),
                ),
            ),
        )
    )


async def test_list_services_is_fixed_to_the_single_andheri_shop() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["list_services"]

    result = await tool(ctx=_context(service))

    assert result == {
        "services": [
            {"name": "General Inspection", "duration": 60, "price": "999.00"}
        ],
    }


async def test_check_available_slots_parses_date_and_returns_local_times() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["check_slot"]

    result = await tool(
        ctx=_context(service),
        service_name="General Inspection",
        appointment_date="2030-01-07",
        appointment_time="10:00",
    )

    assert service.availability_request == (
        ANDHERI_BRANCH_ID,
        "svc_001",
        date(2030, 1, 7),
    )
    assert result == {"available": True}


async def test_invalid_date_is_returned_as_a_tool_error() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["check_slot"]

    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        await tool(
            ctx=_context(service),
            service_name="General Inspection",
            appointment_date="next Monday",
            appointment_time="10:00",
        )



async def test_unknown_service_returns_options_without_calling_availability() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["check_slot"]

    result = await tool(
        ctx=_context(service),
        service_name="oil",
        appointment_date="2030-01-07",
        appointment_time="10:00",
    )

    assert result == {"status": "unknown_service", "options": ["General Inspection"]}
    assert service.availability_request is None


async def test_get_my_appointments_uses_the_caller_context() -> None:
    service = FakeBusinessService()
    service.appointments = (
        SimpleNamespace(
            service_id="svc_001",
            start_at=datetime.now(INDIA) + timedelta(days=1),
            status=AppointmentStatus.CONFIRMED,
        ),
    )
    logger = RecordingLogger()
    tool = _tools(service, logger)["get_my_appointments"]

    result = await tool(ctx=_context(service), which="upcoming")

    assert result["appointments"][0]["service"] == "General Inspection"
    assert result["appointments"][0]["status"] == "confirmed"


