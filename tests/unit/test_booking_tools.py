"""Tests for code-checked booking confirmation."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agent.speech import is_affirmative, is_negative
from agent.state import SessionData
from agent.tools import create_read_tools
from domain import (
    Appointment,
    AppointmentStatus,
    AppointmentWriteOutcome,
    Availability,
    AvailableSlot,
    PreferredLanguage,
    ServiceType,
    Vehicle,
    WriteDisposition,
)

pytestmark = pytest.mark.unit
INDIA = ZoneInfo("Asia/Kolkata")


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


class BookingService:
    def __init__(self) -> None:
        self.confirmed_commands: list[object] = []

    async def list_services(self, branch_id: str | None = None) -> tuple[ServiceType, ...]:
        return (_service(),)

    async def check_available_slots(
        self,
        branch_id: str,
        service_id: str,
        on_date: date,
    ) -> Availability:
        return Availability(
            branch_id=branch_id,
            service_id=service_id,
            on_date=on_date,
            timezone="Asia/Kolkata",
            slots=(
                AvailableSlot(
                    start_at=datetime.combine(on_date, time(10), tzinfo=INDIA),
                    end_at=datetime.combine(on_date, time(11), tzinfo=INDIA),
                ),
            ),
        )

    async def list_customer_appointments(self, customer_id: str) -> tuple[object, ...]:
        return ()

    async def create_appointment(self, command: object) -> AppointmentWriteOutcome:
        self.confirmed_commands.append(command)
        appointment_command = command
        appointment = Appointment(
            appointment_id="apt_new",
            customer_id=appointment_command.customer_id,
            vehicle_id=appointment_command.vehicle_id,
            branch_id=appointment_command.branch_id,
            service_id=appointment_command.service_id,
            start_at=appointment_command.start_at,
            end_at=appointment_command.start_at.replace(hour=11),
            status=AppointmentStatus.CONFIRMED,
            idempotency_key=appointment_command.idempotency_key,
            version=1,
            created_at=datetime(2026, 1, 1, tzinfo=INDIA),
            updated_at=datetime(2026, 1, 1, tzinfo=INDIA),
        )
        return AppointmentWriteOutcome(
            disposition=WriteDisposition.CREATED,
            appointment=appointment,
            request_fingerprint="a" * 64,
        )


def _service() -> ServiceType:
    return ServiceType(
        service_id="svc_001",
        name="General Inspection",
        duration_minutes=60,
        description="Inspection",
        base_price=Decimal("999.00"),
    )


def _vehicle(vehicle_id: str, model: str) -> Vehicle:
    return Vehicle(
        vehicle_id=vehicle_id,
        customer_id="cus_001",
        registration_number=f"MH01AA{vehicle_id[-1]}",
        make="Maruti Suzuki",
        model=model,
        year=2021,
    )


def _context(*, vehicles: tuple[Vehicle, ...] = (_vehicle("veh_1", "Baleno"),)) -> object:
    return SimpleNamespace(
        userdata=SessionData(
            customer_id="cus_001",
            first_name="Aarav",
            preferred_language=PreferredLanguage.HINGLISH,
            vehicles=vehicles,
            services=(_service(),),
        )
    )


def _tools(service: BookingService) -> dict[str, object]:
    logger = RecordingLogger()
    return {tool.id: tool for tool in create_read_tools(service, logger)}


async def _prepare_booking(ctx: object, tools: dict[str, object]) -> dict[str, object]:
    return await tools["book_appointment"](
        ctx=ctx,
        service_name="inspection",
        appointment_date="2030-01-07",
        appointment_time="10:00",
    )


def test_confirmation_words_use_whole_word_matching() -> None:
    assert is_affirmative("haan, kar do")
    assert is_negative("nahi, cancel")
    assert not is_affirmative("yesterday")
    assert not is_negative("notice")


async def test_confirm_with_nothing_pending_is_refused() -> None:
    tools = _tools(BookingService())
    result = await tools["confirm_pending_action"](ctx=_context())

    assert result == {"status": "no_pending_action"}


async def test_same_turn_confirmation_is_refused() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.last_user_text = "haan"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "needs_confirmation"}
    assert service.confirmed_commands == []


async def test_non_affirmative_reply_does_not_write() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "maybe"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "needs_confirmation"}
    assert service.confirmed_commands == []


async def test_haan_confirms_once_with_confirmed_command() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "haan"

    result = await tools["confirm_pending_action"](ctx=ctx)
    second = await tools["confirm_pending_action"](ctx=ctx)

    assert result["status"] == "confirmed"
    assert second == {"status": "no_pending_action"}
    assert len(service.confirmed_commands) == 1
    assert service.confirmed_commands[0].confirmed is True


async def test_negative_reply_clears_pending_action() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context()
    await _prepare_booking(ctx, tools)
    ctx.userdata.turn = 1
    ctx.userdata.last_user_text = "nahi"

    result = await tools["confirm_pending_action"](ctx=ctx)

    assert result == {"status": "declined"}
    assert ctx.userdata.pending is None


async def test_multiple_vehicles_require_a_vehicle_choice() -> None:
    service = BookingService()
    tools = _tools(service)
    ctx = _context(vehicles=(_vehicle("veh_1", "Baleno"), _vehicle("veh_2", "Creta")))

    result = await _prepare_booking(ctx, tools)

    assert result["status"] == "needs_vehicle"
    assert result["options"] == ["Maruti Suzuki Baleno (MH01AA1)", "Maruti Suzuki Creta (MH01AA2)"]
