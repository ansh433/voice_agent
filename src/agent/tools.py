"""LiveKit tools for the MotorMitra agent: service and slot lookups, plus booking,
rescheduling and cancelling. A propose tool checks the request in code and, when the slot is
free, hands the offer to the confirmation step, which alone can save it."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, time, timedelta
from time import perf_counter
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from livekit.agents import RunContext, ToolError, function_tool, llm

from domain import (
    Appointment,
    AppointmentWriteOutcome,
    Branch,
    BusinessService,
    CancelAppointmentCommand,
    Clock,
    CreateAppointmentCommand,
    DomainError,
    ErrorCode,
    RescheduleAppointmentCommand,
    ServiceType,
    SystemClock,
)

from .confirmation import ask_caller_to_confirm
from .prompts import WEEKDAYS
from .state import Offer, SaveOffer, SessionData, WriteCommand

ANDHERI_BRANCH_ID = "bra_001"
ANDHERI_SHOP_NAME = "MotorMitra Andheri East"
INDIA = ZoneInfo("Asia/Kolkata")
# "15:00", "9:30", "3 PM", "3:30 pm", "9 a.m.": a bare hour like "3" is refused, since it
# could be morning or afternoon and the prompt tells the model to pick within business hours.
SPOKEN_OR_24H_TIME = re.compile(r"^\s*(\d{1,2})(?:[:.](\d{2}))?\s*(?:([ap])\.?\s*m\.?)?\s*$", re.I)
TIME_FORMAT_HINT = "Use date YYYY-MM-DD and a time like 15:00 or 3 PM."
SYSTEM_UNAVAILABLE = (
    "The booking system is not responding. Apologise and suggest trying again shortly "
    "or phoning the shop."
)
DEFAULT_TOOL_TIMEOUT_SECONDS = 2.0


class ToolEventLogger(Protocol):
    """Minimal structured-event logger used by tool adapters."""

    def emit(self, event: str, **fields: object) -> None: ...


class AskCaller(Protocol):
    """Puts an offer to the caller and returns their decision; it may save through save."""

    async def __call__(
        self,
        ctx: RunContext[SessionData],
        offer: Offer,
        save: SaveOffer,
    ) -> dict[str, object]: ...


async def _execute_tool[T](
    operation: str,
    call: Callable[[], Awaitable[T]],
    event_logger: ToolEventLogger,
    *,
    timeout_seconds: float,
) -> T:
    """Run one bounded business call and translate expected failures safely."""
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
        raise ToolError(SYSTEM_UNAVAILABLE) from error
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
        return "The caller's account could not be loaded. Ask them to phone the shop."
    if error.code is ErrorCode.SERVICE_NOT_FOUND:
        return "That service could not be found. Offer to list the available services."
    if error.code in {ErrorCode.INVALID_DATE, ErrorCode.START_TIME_NOT_FUTURE}:
        return "That date or time has already passed. Ask for a future date and time."
    if error.code is ErrorCode.STORAGE_UNAVAILABLE:
        return SYSTEM_UNAVAILABLE
    return "That could not be completed. Ask the caller to check the details or phone the shop."


def find_service(services: Sequence[ServiceType], name: str) -> ServiceType | None:
    """Find a service by its exact name, ignoring case and surrounding spaces."""
    normalized_name = name.casefold().strip()
    return next(
        (service for service in services if service.name.casefold() == normalized_name),
        None,
    )


def create_tools(
    service: BusinessService,
    event_logger: ToolEventLogger,
    *,
    timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
    clock: Clock | None = None,
    ask_caller: AskCaller = ask_caller_to_confirm,
) -> list[llm.Tool | llm.Toolset]:
    """Create the tools available to the MotorMitra voice agent.

    None of them writes: a free slot goes to ask_caller, and only its confirmation saves."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    resolved_clock = clock or SystemClock()

    @function_tool()
    async def list_services(ctx: RunContext[SessionData]) -> dict[str, object]:
        """List service names and prices when the caller needs them."""
        services = await _caller_services(
            ctx.userdata,
            service,
            event_logger,
            timeout_seconds,
        )
        return _service_summary(services)

    async def unavailable_reason(
        userdata: SessionData,
        selected: ServiceType,
        requested_date: date,
        requested_time: time,
        moving_appointment_id: str | None = None,
    ) -> dict[str, object] | None:
        """Return None when the slot is free, otherwise what to tell the model.

        When rescheduling, the caller's own appointment does not block its new time."""
        branch = await _caller_branch(userdata, service, event_logger, timeout_seconds)
        hours = next(
            (item for item in branch.opening_hours if item.weekday == requested_date.weekday()),
            None,
        )
        requested_end = datetime.combine(requested_date, requested_time) + timedelta(
            minutes=selected.duration_minutes
        )
        if (
            hours is None
            or requested_time < hours.opens_at
            or requested_end.date() != requested_date
            or requested_end.time() > hours.closes_at
        ):
            return {"available": False, "reason": "closed"}
        availability = await _execute_tool(
            "check_slot",
            lambda: service.check_available_slots(
                ANDHERI_BRANCH_ID,
                selected.service_id,
                requested_date,
                moving_appointment_id,
            ),
            event_logger,
            timeout_seconds=timeout_seconds,
        )
        timezone = ZoneInfo(availability.timezone)
        requested_at = datetime.combine(requested_date, requested_time, tzinfo=timezone)
        if any(slot.start_at.astimezone(timezone) == requested_at for slot in availability.slots):
            return None
        # Past, off-grid and taken times all answer "not available" with real alternatives.
        nearby = sorted(
            availability.slots,
            key=lambda slot: abs((slot.start_at - requested_at).total_seconds()),
        )
        return {
            "available": False,
            "nearby_times": [
                slot.start_at.astimezone(timezone).strftime("%H:%M") for slot in nearby[:3]
            ],
        }

    async def save_offer(offer: Offer, caller_said: str) -> dict[str, object]:
        """The one write path: runs only after the caller agreed to this exact offer."""
        event_logger.emit("offer_confirmed", action=offer.action, caller_said=caller_said)
        command = offer.command.model_copy(update={"confirmed": True})
        await _execute_tool(
            "confirm",
            lambda: _execute_write(service, command),
            event_logger,
            timeout_seconds=timeout_seconds,
        )
        return {
            "status": "done",
            "action": offer.action,
            "service_name": offer.service_name,
            "weekday": weekday_of(offer.date),
            "date": offer.date,
            "time": offer.time,
        }

    async def offer_to_caller(ctx: RunContext[SessionData], offer: Offer) -> dict[str, object]:
        event_logger.emit("offer_made", action=offer.action)
        outcome = await ask_caller(ctx, offer, save_offer)
        event_logger.emit("offer_decided", action=offer.action, status=outcome.get("status"))
        return outcome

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
        services = await _caller_services(
            ctx.userdata,
            service,
            event_logger,
            timeout_seconds,
        )
        now = resolved_clock.now()
        filtered = [
            appointment
            for appointment in appointments
            if (appointment.start_at >= now) is (which == "upcoming")
        ]
        filtered.sort(key=lambda appointment: appointment.start_at, reverse=which == "past")
        names = {item.service_id: item.name for item in services}
        return {
            "appointments": [
                {
                    "service": names.get(item.service_id, "Service"),
                    "weekday": WEEKDAYS[item.start_at.astimezone(INDIA).weekday()],
                    "date": item.start_at.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat(),
                    "time": item.start_at.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%H:%M"),
                    "status": item.status.value,
                }
                for item in filtered[:5]
            ]
        }

    @function_tool()
    async def propose_booking(
        ctx: RunContext[SessionData],
        service_name: str,
        date: str,
        time: str,
        weekday: str | None = None,
    ) -> dict[str, object]:
        """Check a slot for a new booking and, if it is free, ask the caller to confirm it.
        Use this whenever the caller asks about or wants a time. Returns the caller's answer.
        weekday is the day the caller named, in English (Monday), if they named one."""
        services = await _caller_services(ctx.userdata, service, event_logger, timeout_seconds)
        selected = find_service(services, service_name)
        if selected is None:
            return {"status": "unknown_service", "options": [item.name for item in services]}
        requested_date, requested_time = _parse_slot(date, time)
        mismatch = weekday_mismatch(requested_date, weekday)
        if mismatch is not None:
            return mismatch
        unavailable = await unavailable_reason(
            ctx.userdata, selected, requested_date, requested_time
        )
        if unavailable is not None:
            return unavailable
        command = CreateAppointmentCommand(
            confirmed=False,
            idempotency_key=uuid4().hex,
            customer_id=ctx.userdata.customer_id,
            vehicle_id=None,
            branch_id=ANDHERI_BRANCH_ID,
            service_id=selected.service_id,
            start_at=datetime.combine(requested_date, requested_time, tzinfo=INDIA),
        )
        return await offer_to_caller(
            ctx,
            Offer(
                "book",
                selected.name,
                requested_date.isoformat(),
                requested_time.strftime("%H:%M"),
                command,
                ctx.userdata.turn,
            ),
        )

    @function_tool()
    async def propose_reschedule(
        ctx: RunContext[SessionData],
        new_date: str,
        new_time: str,
        new_weekday: str | None = None,
        current_date: str | None = None,
        current_time: str | None = None,
    ) -> dict[str, object]:
        """Move one of the caller's upcoming appointments to new_date and new_time, after
        asking the caller to confirm. Returns the caller's answer.
        new_weekday is the day the caller named for the new date, in English, if any.
        The tool finds the caller's appointment itself: set current_date and current_time to
        null unless it reported several, and never ask the caller for them first."""
        match = await find_caller_appointment(ctx.userdata, current_date, current_time)
        if not isinstance(match, Appointment):
            return match
        services = await _caller_services(ctx.userdata, service, event_logger, timeout_seconds)
        selected = next((item for item in services if item.service_id == match.service_id), None)
        if selected is None:
            return {"status": "unknown_service", "options": []}
        requested_date, requested_time = _parse_slot(new_date, new_time)
        mismatch = weekday_mismatch(requested_date, new_weekday)
        if mismatch is not None:
            return mismatch
        unavailable = await unavailable_reason(
            ctx.userdata, selected, requested_date, requested_time, match.appointment_id
        )
        if unavailable is not None:
            return unavailable
        command = RescheduleAppointmentCommand(
            confirmed=False,
            idempotency_key=uuid4().hex,
            appointment_id=match.appointment_id,
            new_start_at=datetime.combine(requested_date, requested_time, tzinfo=INDIA),
            expected_version=match.version,
        )
        return await offer_to_caller(
            ctx,
            Offer(
                "reschedule",
                selected.name,
                requested_date.isoformat(),
                requested_time.strftime("%H:%M"),
                command,
                ctx.userdata.turn,
            ),
        )

    @function_tool()
    async def propose_cancel(
        ctx: RunContext[SessionData],
        current_date: str | None = None,
        current_time: str | None = None,
    ) -> dict[str, object]:
        """Cancel one of the caller's upcoming appointments, after asking the caller to
        confirm. Returns the caller's answer. The tool finds the appointment itself: leave
        current_date and current_time null unless it reported several."""
        match = await find_caller_appointment(ctx.userdata, current_date, current_time)
        if not isinstance(match, Appointment):
            return match
        services = await _caller_services(ctx.userdata, service, event_logger, timeout_seconds)
        selected = next((item for item in services if item.service_id == match.service_id), None)
        start_at = match.start_at.astimezone(INDIA)
        command = CancelAppointmentCommand(
            confirmed=False,
            idempotency_key=uuid4().hex,
            appointment_id=match.appointment_id,
            expected_version=match.version,
        )
        return await offer_to_caller(
            ctx,
            Offer(
                "cancel",
                selected.name if selected is not None else "Service",
                start_at.date().isoformat(),
                start_at.strftime("%H:%M"),
                command,
                ctx.userdata.turn,
            ),
        )

    async def find_caller_appointment(
        userdata: SessionData,
        date: str | None,
        time: str | None,
    ) -> Appointment | dict[str, object]:
        appointments = await _caller_appointments(
            userdata.customer_id,
            service,
            event_logger,
            timeout_seconds,
        )
        return find_my_appointment(
            appointments,
            userdata.customer_id,
            date=date,
            time=time,
            now=resolved_clock.now(),
        )

    return [
        list_services,
        get_my_appointments,
        propose_booking,
        propose_reschedule,
        propose_cancel,
    ]


def _service_summary(services: Sequence[ServiceType]) -> dict[str, object]:
    return {
        "services": [
            {
                "name": item.name,
                "price": format(item.base_price, ".2f"),
            }
            for item in services
        ]
    }


async def _caller_services(
    userdata: SessionData,
    service: BusinessService,
    event_logger: ToolEventLogger,
    timeout_seconds: float,
) -> tuple[ServiceType, ...]:
    if userdata.services:
        return userdata.services
    services = await _execute_tool(
        "list_services",
        lambda: service.list_services(ANDHERI_BRANCH_ID),
        event_logger,
        timeout_seconds=timeout_seconds,
    )
    userdata.services = tuple(services)
    return userdata.services


async def _caller_branch(
    userdata: SessionData,
    service: BusinessService,
    event_logger: ToolEventLogger,
    timeout_seconds: float,
) -> Branch:
    if userdata.branch is not None:
        return userdata.branch
    branches = await _execute_tool(
        "list_branches",
        lambda: service.list_branches("Mumbai"),
        event_logger,
        timeout_seconds=timeout_seconds,
    )
    branch = next((item for item in branches if item.branch_id == ANDHERI_BRANCH_ID), None)
    if branch is None:
        raise ToolError("The Andheri shop is unavailable.")
    userdata.branch = branch
    return branch


def weekday_of(iso_date: str) -> str:
    """The weekday of a YYYY-MM-DD date, computed here so the model never has to."""
    return WEEKDAYS[date.fromisoformat(iso_date).weekday()]


def weekday_mismatch(requested_date: date, weekday: str | None) -> dict[str, object] | None:
    """Return None when the caller's weekday fits the date, otherwise what to tell the model."""
    if weekday is None or not weekday.strip():
        return None
    said = next(
        (name for name in WEEKDAYS if name.casefold().startswith(weekday.strip().casefold()[:3])),
        None,
    )
    if said is None:
        raise ToolError("Pass the weekday in English, like Monday.")
    actual = WEEKDAYS[requested_date.weekday()]
    if said == actual:
        return None
    return {
        "available": False,
        "reason": "weekday_mismatch",
        "date": requested_date.isoformat(),
        "weekday_of_date": actual,
        "caller_said": said,
        "next": f"Find {said} in the calendar and try again, or ask the caller which they meant.",
    }


def parse_time(text: str) -> time:
    """Read a time written either way the model writes it: "15:00" or "3 PM"."""
    match = SPOKEN_OR_24H_TIME.match(text)
    if match is None:
        raise ValueError(f"not a time: {text!r}")
    hour, minute, half = int(match[1]), match[2], (match[3] or "").casefold()
    if half:
        if not 1 <= hour <= 12:
            raise ValueError(f"not a 12-hour time: {text!r}")
        hour = hour % 12 + (12 if half == "p" else 0)
    elif minute is None:
        raise ValueError(f"hour without minutes or AM/PM: {text!r}")
    return time(hour, int(minute or 0))


def _parse_slot(appointment_date: str, appointment_time: str) -> tuple[date, time]:
    try:
        return date.fromisoformat(appointment_date), parse_time(appointment_time)
    except ValueError as error:
        raise ToolError(TIME_FORMAT_HINT) from error


def find_my_appointment(
    appointments: Sequence[Appointment],
    customer_id: str,
    date: str | None = None,
    time: str | None = None,
    now: datetime | None = None,
) -> Appointment | dict[str, object]:
    """Resolve one upcoming caller appointment without exposing its ID.

    A blank date or time means not given: models fill "leave it empty" with ""."""
    now = now or SystemClock().now()
    date = date.strip() or None if date is not None else None
    time = time.strip() or None if time is not None else None
    upcoming = [
        appointment
        for appointment in appointments
        if appointment.customer_id == customer_id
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
            requested_time = parse_time(time)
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
    customer_id: str,
    service: BusinessService,
    event_logger: ToolEventLogger,
    timeout_seconds: float,
) -> tuple[Appointment, ...]:
    appointments = await _execute_tool(
        "get_my_appointments",
        lambda: service.list_customer_appointments(customer_id),
        event_logger,
        timeout_seconds=timeout_seconds,
    )
    return tuple(appointments)


async def _execute_write(
    service: BusinessService, command: WriteCommand
) -> AppointmentWriteOutcome:
    if isinstance(command, CreateAppointmentCommand):
        return await service.create_appointment(command)
    if isinstance(command, RescheduleAppointmentCommand):
        return await service.reschedule_appointment(command)
    return await service.cancel_appointment(command)


def _appointment_label(appointment: Appointment) -> str:
    start_at = appointment.start_at.astimezone(INDIA)
    return f"{WEEKDAYS[start_at.weekday()]} {start_at.date().isoformat()} {start_at:%H:%M}"
