"""Unit coverage for the MotorMitra lookup tools."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from livekit.agents import ToolError

from agent.state import Offer, SessionData
from agent.tools import ANDHERI_BRANCH_ID, create_tools, find_service, parse_time
from domain import (
    AppointmentStatus,
    Availability,
    AvailableSlot,
    Branch,
    OpeningHours,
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
                name="Cleaning Service",
                duration_minutes=60,
                description="Exterior wash and interior cleaning.",
                base_price=Decimal("999.00"),
            ),
        )

    async def list_branches(self, city: str | None = None) -> tuple[Branch, ...]:
        return (_branch(),)

    async def check_available_slots(
        self,
        branch_id: str,
        service_id: str,
        on_date: date,
        ignore_appointment_id: str | None = None,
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
    tools = create_tools(
        service,  # type: ignore[arg-type]
        logger,
        timeout_seconds=timeout_seconds,
        ask_caller=_asked,
    )
    return {tool.id: tool for tool in tools}


async def _asked(ctx: object, offer: Offer, save: object) -> dict[str, object]:
    """Stands in for the confirmation step: reports the offer the caller would hear."""
    del ctx, save
    return {
        "asked": offer.action,
        "service_name": offer.service_name,
        "date": offer.date,
        "time": offer.time,
    }


def _context(service: FakeBusinessService) -> object:
    return SimpleNamespace(
        userdata=SessionData(
            customer_id="cus_001",
            first_name="Aarav",
            preferred_language=PreferredLanguage.HINGLISH,
            services=(
                ServiceType(
                    service_id="svc_001",
                    name="Cleaning Service",
                    duration_minutes=60,
                    description="Inspection",
                    base_price=Decimal("999.00"),
                ),
            ),
            branch=_branch(),
        )
    )


def _branch() -> Branch:
    return Branch(
        branch_id=ANDHERI_BRANCH_ID,
        name="MotorMitra Andheri East",
        locality="Andheri East",
        city="Mumbai",
        opening_hours=tuple(
            OpeningHours(weekday=weekday, opens_at="08:00", closes_at="20:00")
            for weekday in range(7)
        ),
        supported_service_ids=("svc_001",),
    )


async def test_list_services_is_fixed_to_the_single_andheri_shop() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["list_services"]

    result = await tool(ctx=_context(service))

    assert result == {
        "services": [{"name": "Cleaning Service", "price": "999.00"}],
    }


async def test_find_service_matches_exact_names_only() -> None:
    services = await FakeBusinessService().list_services()

    assert find_service(services, "  cleaning SERVICE ") is services[0]
    assert find_service(services, "Cleaning") is None
    assert find_service(services, "oil change") is None


async def test_propose_booking_checks_the_slot_then_asks_the_caller() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["propose_booking"]

    context = _context(service)
    result = await tool(
        ctx=context,
        service_name="Cleaning Service",
        date="2030-01-07",
        time="10:00",
    )

    assert service.availability_request == (
        ANDHERI_BRANCH_ID,
        "svc_001",
        date(2030, 1, 7),
    )
    assert result == {
        "asked": "book",
        "service_name": "Cleaning Service",
        "date": "2030-01-07",
        "time": "10:00",
    }

    closed = await tool(
        ctx=_context(service),
        service_name="Cleaning Service",
        date="2030-01-07",
        time="07:00",
    )
    miss = await tool(
        ctx=_context(service),
        service_name="Cleaning Service",
        date="2030-01-07",
        time="11:00",
    )

    assert closed == {"available": False, "reason": "closed"}
    assert miss == {"available": False, "nearby_times": ["10:00"]}


async def test_weekday_that_does_not_fit_the_date_is_refused_before_any_check() -> None:
    service = FakeBusinessService()
    tool = _tools(service, RecordingLogger())["propose_booking"]

    result = await tool(
        ctx=_context(service),
        service_name="Cleaning Service",
        date="2030-01-09",
        time="10:00",
        weekday="Monday",
    )

    assert result["reason"] == "weekday_mismatch"
    assert (result["weekday_of_date"], result["caller_said"]) == ("Wednesday", "Monday")
    assert service.availability_request is None


async def test_matching_weekday_goes_on_to_ask_the_caller() -> None:
    service = FakeBusinessService()
    tool = _tools(service, RecordingLogger())["propose_booking"]

    result = await tool(
        ctx=_context(service),
        service_name="Cleaning Service",
        date="2030-01-07",
        time="10:00",
        weekday=" monday ",
    )

    assert (result["asked"], result["date"]) == ("book", "2030-01-07")


async def test_weekday_that_is_not_english_is_a_tool_error() -> None:
    service = FakeBusinessService()
    tool = _tools(service, RecordingLogger())["propose_booking"]

    with pytest.raises(ToolError, match="English"):
        await tool(
            ctx=_context(service),
            service_name="Cleaning Service",
            date="2030-01-07",
            time="10:00",
            weekday="Somvaar",
        )


async def test_invalid_date_is_returned_as_a_tool_error() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["propose_booking"]

    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        await tool(
            ctx=_context(service),
            service_name="Cleaning Service",
            date="next Monday",
            time="10:00",
        )


async def test_unknown_service_returns_options_without_calling_availability() -> None:
    service = FakeBusinessService()
    logger = RecordingLogger()
    tool = _tools(service, logger)["propose_booking"]

    result = await tool(
        ctx=_context(service),
        service_name="oil",
        date="2030-01-07",
        time="10:00",
    )

    assert result == {"status": "unknown_service", "options": ["Cleaning Service"]}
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

    assert result["appointments"][0]["service"] == "Cleaning Service"
    assert result["appointments"][0]["status"] == "confirmed"


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("15:00", time(15, 0)),
        ("09:30", time(9, 30)),
        ("9:30", time(9, 30)),
        ("3 PM", time(15, 0)),
        ("3pm", time(15, 0)),
        ("3:30 pm", time(15, 30)),
        ("9 a.m.", time(9, 0)),
        ("12 PM", time(12, 0)),
        ("12 AM", time(0, 0)),
    ],
)
def test_times_are_read_in_24_hour_or_spoken_form(written: str, expected: time) -> None:
    assert parse_time(written) == expected


@pytest.mark.parametrize("written", ["3", "13 PM", "25:00", "15:00:00", "noon", "3 baje"])
def test_unclear_or_impossible_times_are_refused(written: str) -> None:
    with pytest.raises(ValueError):
        parse_time(written)
