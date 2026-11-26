"""Read-only LiveKit tool adapters over the deterministic business service."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, time
from time import perf_counter
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from livekit.agents import RunContext, ToolError, function_tool, llm

from domain import (
    Appointment,
    AppointmentWriteOutcome,
    BusinessService,
    CancelAppointmentCommand,
    CreateAppointmentCommand,
    DomainError,
    ErrorCode,
    RescheduleAppointmentCommand,
    ServiceType,
    Vehicle,
)

from .speech import is_affirmative, is_negative
from .state import PendingAction, SessionData

ANDHERI_BRANCH_ID = "bra_001"
ANDHERI_SHOP_NAME = "MotorMitra Andheri East"
DEFAULT_TOOL_TIMEOUT_SECONDS = 2.0


class ToolEventLogger(Protocol):
    """Minimal structured-event logger used by tool adapters."""

    def emit(self, event: str, **fields: object) -> None: ...


async def _execute_tool[T](
    operation: str,
    call: Callable[[], Awaitable[T]],
    event_logger: ToolEventLogger,
    *,
    timeout_seconds: float,
) -> T:
    """Execute one bounded read and translate expected failures safely."""
    started_at = perf_counter()
    event_logger.emit("tool_started", operation=operation)
    try:
        async with asyncio.timeout(timeout_seconds):
            result = await call()
    except TimeoutError as error:
        event_logger.emit(
            "tool_failed",
            operation=operation,
            error_code="timeout",
            duration_ms=round((perf_counter() - started_at) * 1_000, 2),
        )
        raise ToolError(
            "The service desk information is temporarily unavailable. Please try again."
        ) from error
    except DomainError as error:
        event_logger.emit(
            "tool_failed",
            operation=operation,
            error_code=error.code.value,
            duration_ms=round((perf_counter() - started_at) * 1_000, 2),
        )
        raise ToolError(_safe_domain_message(error)) from error
    except Exception as error:
        event_logger.emit(
            "tool_failed",
            operation=operation,
            error_code="unexpected_error",
            error_type=type(error).__name__,
            duration_ms=round((perf_counter() - started_at) * 1_000, 2),
        )
        raise

    event_logger.emit(
        "tool_completed",
        operation=operation,
        duration_ms=round((perf_counter() - started_at) * 1_000, 2),
    )
    return result


def _safe_domain_message(error: DomainError) -> str:
    if error.code is ErrorCode.CUSTOMER_NOT_FOUND:
        return "No customer was found for that phone number. Ask the user to check the number."
    if error.code is ErrorCode.SERVICE_NOT_FOUND:
        return "That service could not be found. Offer to list the available services."
    if error.code in {ErrorCode.INVALID_DATE, ErrorCode.START_TIME_NOT_FUTURE}:
        return "That date cannot be checked. Ask for a current or future date."
    if error.code is ErrorCode.STORAGE_UNAVAILABLE:
        return "The service desk information is temporarily unavailable. Please try again."
    return "The service desk could not complete that lookup. Ask the user to verify the details."


def find_service(services: Sequence[ServiceType], name: str) -> ServiceType | None:
    """Find a service by exact name or one unique substring."""
    normalized_name = name.casefold().strip()
    exact = [service for service in services if service.name.casefold() == normalized_name]
    if exact:
        return exact[0]
    matches = [service for service in services if normalized_name in service.name.casefold()]
    return matches[0] if len(matches) == 1 else None


def create_read_tools(
    service: BusinessService,
    event_logger: ToolEventLogger,
    *,
    timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> list[llm.Tool | llm.Toolset]:
    """Create the read-only tools available to the MotorMitra voice agent."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    @function_tool()
    async def list_services(ctx: RunContext[SessionData]) -> dict[str, object]:
        """List service names, durations, and prices when the caller needs them."""
        return await _execute_tool(
            "list_services",
            lambda: _service_summary(ctx.userdata),
            event_logger,
            timeout_seconds=timeout_seconds,
        )

    @function_tool()
    async def check_slot(
        ctx: RunContext[SessionData],
        service_name: str,
        date: str,
        time: str,
    ) -> dict[str, object]:
        """Check whether one named service slot is available."""
        selected = find_service(ctx.userdata.services, service_name)
        if selected is None:
            return {
                "status": "unknown_service",
                "options": [item.name for item in ctx.userdata.services],
            }
        requested_date, requested_time = _parse_slot(date, time)
        availability = await _execute_tool(
            "check_slot",
            lambda: service.check_available_slots(
                ANDHERI_BRANCH_ID,
                selected.service_id,
                requested_date,
            ),
            event_logger,
            timeout_seconds=timeout_seconds,
        )
        timezone = ZoneInfo(availability.timezone)
        available = any(
            slot.start_at.astimezone(timezone).date() == requested_date
            and slot.start_at.astimezone(timezone).time().replace(second=0, microsecond=0)
            == requested_time
            for slot in availability.slots
        )
        return {"available": available}

    @function_tool()
    async def get_my_appointments(
        ctx: RunContext[SessionData],
        which: str = "upcoming",
    ) -> dict[str, object]:
        """List the caller's upcoming or past appointments without IDs."""
        if which not in {"upcoming", "past"}:
            raise ToolError("Choose upcoming or past appointments.")
        appointments = await _execute_tool(
            "get_my_appointments",
            lambda: service.list_customer_appointments(ctx.userdata.customer_id),
            event_logger,
            timeout_seconds=timeout_seconds,
        )
        ctx.userdata.appointments = tuple(appointments)
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        filtered = [
            appointment
            for appointment in appointments
            if (appointment.start_at >= now) is (which == "upcoming")
        ]
        filtered.sort(key=lambda appointment: appointment.start_at, reverse=which == "past")
        names = {item.service_id: item.name for item in ctx.userdata.services}
        return {
            "appointments": [
                {
                    "service": names.get(item.service_id, "Service"),
                    "date": item.start_at.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat(),
                    "time": item.start_at.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%H:%M"),
                    "status": item.status.value,
                }
                for item in filtered[:5]
            ]
        }

    @function_tool()
    async def book_appointment(
        ctx: RunContext[SessionData],
        service_name: str,
        date: str,
        time: str,
        vehicle: str | None = None,
    ) -> dict[str, object]:
        """Prepare a booking read-back without writing an appointment."""
        selected_service = find_service(ctx.userdata.services, service_name)
        if selected_service is None:
            return {
                "status": "unknown_service",
                "options": [item.name for item in ctx.userdata.services],
            }
        selected_date, selected_time = _parse_slot(date, time)
        selected_vehicle = _resolve_vehicle(ctx.userdata.vehicles, vehicle)
        if selected_vehicle is None:
            options = [_vehicle_label(item) for item in ctx.userdata.vehicles]
            return {"status": "needs_vehicle", "options": options}
        available = await _slot_available(
            service,
            event_logger,
            selected_service,
            selected_date,
            selected_time,
            timeout_seconds,
        )
        if not available:
            return {"status": "slot_unavailable"}

        idempotency_key = uuid4().hex
        command = CreateAppointmentCommand(
            confirmed=False,
            idempotency_key=idempotency_key,
            customer_id=ctx.userdata.customer_id,
            vehicle_id=selected_vehicle.vehicle_id,
            branch_id=ANDHERI_BRANCH_ID,
            service_id=selected_service.service_id,
            start_at=datetime.combine(
                selected_date,
                selected_time,
                tzinfo=ZoneInfo("Asia/Kolkata"),
            ),
        )
        summary = _booking_read_back(
            selected_service.name,
            selected_date,
            selected_time,
            _vehicle_label(selected_vehicle),
        )
        ctx.userdata.pending = PendingAction(
            kind="book",
            params={"command": command, "service_name": selected_service.name},
            summary=summary,
            created_turn=ctx.userdata.turn,
            idempotency_key=idempotency_key,
        )
        return {"status": "needs_confirmation", "read_back": summary}

    @function_tool()
    async def reschedule_appointment(
        ctx: RunContext[SessionData],
        new_date: str,
        new_time: str,
        date: str | None = None,
        time: str | None = None,
    ) -> dict[str, object]:
        """Prepare a reschedule read-back without changing an appointment."""
        await _caller_appointments(
            ctx.userdata,
            service,
            event_logger,
            timeout_seconds,
        )
        match = find_my_appointment(ctx.userdata, date=date, time=time)
        if not isinstance(match, Appointment):
            return match
        selected_date, selected_time = _parse_slot(new_date, new_time)
        selected_service = next(
            (item for item in ctx.userdata.services if item.service_id == match.service_id),
            None,
        )
        if selected_service is None:
            return {"status": "unknown_service", "options": []}
        if not await _slot_available(
            service,
            event_logger,
            selected_service,
            selected_date,
            selected_time,
            timeout_seconds,
        ):
            return {"status": "slot_unavailable"}
        command = RescheduleAppointmentCommand(
            confirmed=False,
            idempotency_key=uuid4().hex,
            appointment_id=match.appointment_id,
            new_start_at=datetime.combine(
                selected_date,
                selected_time,
                tzinfo=ZoneInfo("Asia/Kolkata"),
            ),
            expected_version=match.version,
        )
        summary = (
            f"I can move your {selected_service.name} appointment to "
            f"{selected_date.strftime('%-d %B %Y')} at {selected_time.strftime('%-I:%M %p')}. "
            "Shall I confirm?"
        )
        ctx.userdata.pending = PendingAction(
            kind="reschedule",
            params={"command": command, "service_name": selected_service.name},
            summary=summary,
            created_turn=ctx.userdata.turn,
            idempotency_key=command.idempotency_key,
        )
        return {"status": "needs_confirmation", "read_back": summary}

    @function_tool()
    async def cancel_appointment(
        ctx: RunContext[SessionData],
        date: str | None = None,
        time: str | None = None,
    ) -> dict[str, object]:
        """Prepare a cancellation read-back without changing an appointment."""
        await _caller_appointments(ctx.userdata, service, event_logger, timeout_seconds)
        match = find_my_appointment(ctx.userdata, date=date, time=time)
        if not isinstance(match, Appointment):
            return match
        selected_service = next(
            (item for item in ctx.userdata.services if item.service_id == match.service_id),
            "your service",
        )
        service_name = (
            selected_service.name if isinstance(selected_service, ServiceType) else selected_service
        )
        start_at = match.start_at.astimezone(ZoneInfo("Asia/Kolkata"))
        summary = (
            f"I can cancel your {service_name} appointment on "
            f"{start_at.strftime('%-d %B %Y')} at {start_at.strftime('%-I:%M %p')}. "
            "Shall I confirm?"
        )
        command = CancelAppointmentCommand(
            confirmed=False,
            idempotency_key=uuid4().hex,
            appointment_id=match.appointment_id,
            expected_version=match.version,
        )
        ctx.userdata.pending = PendingAction(
            kind="cancel",
            params={"command": command, "service_name": service_name},
            summary=summary,
            created_turn=ctx.userdata.turn,
            idempotency_key=command.idempotency_key,
        )
        return {"status": "needs_confirmation", "read_back": summary}

    @function_tool()
    async def confirm_pending_action(ctx: RunContext[SessionData]) -> dict[str, object]:
        """Apply a pending booking after a later affirmative caller turn."""
        pending = ctx.userdata.pending
        if pending is None:
            return {"status": "no_pending_action"}
        if ctx.userdata.turn <= pending.created_turn:
            return {"status": "needs_confirmation"}
        if is_negative(ctx.userdata.last_user_text):
            ctx.userdata.pending = None
            return {"status": "declined"}
        if not is_affirmative(ctx.userdata.last_user_text):
            return {"status": "needs_confirmation"}

        command = pending.params["command"]
        if pending.kind == "book" and not isinstance(command, CreateAppointmentCommand):
            return {"status": "unsupported_action"}
        if pending.kind == "reschedule" and not isinstance(command, RescheduleAppointmentCommand):
            return {"status": "unsupported_action"}
        if pending.kind == "cancel" and not isinstance(command, CancelAppointmentCommand):
            return {"status": "unsupported_action"}
        if not isinstance(
            command,
            (CreateAppointmentCommand, RescheduleAppointmentCommand, CancelAppointmentCommand),
        ):
            return {"status": "unsupported_action"}
        confirmed_command = command.model_copy(update={"confirmed": True})
        outcome = await _execute_tool(
            "confirm_pending_action",
            lambda: _execute_pending_write(service, pending.kind, confirmed_command),
            event_logger,
            timeout_seconds=timeout_seconds,
        )
        ctx.userdata.pending = None
        return {
            "status": "confirmed",
            "message": _outcome_message(outcome, str(pending.params["service_name"])),
        }

    return [
        list_services,
        check_slot,
        get_my_appointments,
        book_appointment,
        reschedule_appointment,
        cancel_appointment,
        confirm_pending_action,
    ]


async def _service_summary(data: SessionData) -> dict[str, object]:
    return {
        "services": [
            {
                "name": item.name,
                "duration": item.duration_minutes,
                "price": format(item.base_price, ".2f"),
            }
            for item in data.services
        ]
    }


def _parse_slot(appointment_date: str, appointment_time: str) -> tuple[date, time]:
    try:
        requested_date = date.fromisoformat(appointment_date)
        requested_time = time.fromisoformat(appointment_time)
    except ValueError as error:
        raise ToolError("Use date YYYY-MM-DD and time HH:MM.") from error
    if len(appointment_time) != 5 or requested_time.second or requested_time.microsecond:
        raise ToolError("Use date YYYY-MM-DD and time HH:MM.")
    return requested_date, requested_time


def _resolve_vehicle(vehicles: tuple[Vehicle, ...], requested: str | None) -> Vehicle | None:
    if requested is None and len(vehicles) == 1:
        return vehicles[0]
    if requested is None:
        return None
    normalized = requested.casefold().strip()
    matches = [
        vehicle
        for vehicle in vehicles
        if normalized in _vehicle_label(vehicle).casefold()
        or normalized == vehicle.registration_number.casefold()
    ]
    return matches[0] if len(matches) == 1 else None


def find_my_appointment(
    userdata: SessionData,
    date: str | None = None,
    time: str | None = None,
) -> Appointment | dict[str, object]:
    """Resolve one upcoming caller appointment without exposing its ID."""
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    upcoming = [
        appointment
        for appointment in userdata.appointments
        if appointment.customer_id == userdata.customer_id
        and appointment.start_at >= now
        and appointment.status.value in {"scheduled", "confirmed"}
    ]
    if date is not None:
        try:
            requested_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            return {"status": "not_found"}
        upcoming = [
            item
            for item in upcoming
            if item.start_at.astimezone(ZoneInfo("Asia/Kolkata")).date() == requested_date
        ]
    if time is not None:
        try:
            requested_time = datetime.strptime(time, "%H:%M").time()
        except ValueError:
            return {"status": "not_found"}
        upcoming = [
            item
            for item in upcoming
            if item.start_at.astimezone(ZoneInfo("Asia/Kolkata"))
            .time()
            .replace(second=0, microsecond=0)
            == requested_time
        ]
    if len(upcoming) == 1:
        return upcoming[0]
    if not upcoming:
        return {"status": "not_found"}
    return {"status": "ambiguous", "options": [_appointment_label(item) for item in upcoming]}


async def _caller_appointments(
    userdata: SessionData,
    service: BusinessService,
    event_logger: ToolEventLogger,
    timeout_seconds: float,
) -> tuple[Appointment, ...]:
    if userdata.appointments:
        return userdata.appointments
    appointments = await _execute_tool(
        "get_my_appointments",
        lambda: service.list_customer_appointments(userdata.customer_id),
        event_logger,
        timeout_seconds=timeout_seconds,
    )
    userdata.appointments = tuple(appointments)
    return userdata.appointments


async def _slot_available(
    service: BusinessService,
    event_logger: ToolEventLogger,
    selected_service: ServiceType,
    requested_date: date,
    requested_time: time,
    timeout_seconds: float,
) -> bool:
    availability = await _execute_tool(
        "check_slot",
        lambda: service.check_available_slots(
            ANDHERI_BRANCH_ID,
            selected_service.service_id,
            requested_date,
        ),
        event_logger,
        timeout_seconds=timeout_seconds,
    )
    timezone = ZoneInfo(availability.timezone)
    return any(
        slot.start_at.astimezone(timezone).date() == requested_date
        and slot.start_at.astimezone(timezone).time().replace(second=0, microsecond=0)
        == requested_time
        for slot in availability.slots
    )


async def _execute_pending_write(
    service: BusinessService,
    kind: str,
    command: object,
) -> AppointmentWriteOutcome:
    if kind == "book" and isinstance(command, CreateAppointmentCommand):
        return await service.create_appointment(command)
    if kind == "reschedule" and isinstance(command, RescheduleAppointmentCommand):
        return await service.reschedule_appointment(command)
    if kind == "cancel" and isinstance(command, CancelAppointmentCommand):
        return await service.cancel_appointment(command)
    raise ValueError("unsupported pending action")


def _vehicle_label(vehicle: Vehicle) -> str:
    return f"{vehicle.make} {vehicle.model} ({vehicle.registration_number})"


def _appointment_label(appointment: Appointment) -> str:
    start_at = appointment.start_at.astimezone(ZoneInfo("Asia/Kolkata"))
    return start_at.strftime("%a %-I %p")


def _booking_read_back(
    service_name: str,
    requested_date: date,
    requested_time: time,
    vehicle_label: str,
) -> str:
    return (
        f"I can book {service_name} for {requested_date.strftime('%-d %B %Y')} at "
        f"{requested_time.strftime('%-I:%M %p')} for your {vehicle_label}. Shall I confirm?"
    )


def _outcome_message(outcome: AppointmentWriteOutcome, service_name: str) -> str:
    start_at = outcome.appointment.start_at.astimezone(ZoneInfo("Asia/Kolkata"))
    return (
        f"Your {service_name} appointment is booked for {start_at.strftime('%-d %B %Y')} "
        f"at {start_at.strftime('%-I:%M %p')}."
    )
