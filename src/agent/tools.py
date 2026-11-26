"""Read-only LiveKit tool adapters over the deterministic business service."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, time
from time import perf_counter
from typing import Protocol
from zoneinfo import ZoneInfo

from livekit.agents import RunContext, ToolError, function_tool, llm

from domain import BusinessService, DomainError, ErrorCode, ServiceType

from .state import SessionData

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
        appointment_date: str,
        appointment_time: str,
    ) -> dict[str, object]:
        """Check whether one named service slot is available."""
        selected = find_service(ctx.userdata.services, service_name)
        if selected is None:
            return {
                "status": "unknown_service",
                "options": [item.name for item in ctx.userdata.services],
            }
        requested_date, requested_time = _parse_slot(appointment_date, appointment_time)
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

    return [list_services, check_slot, get_my_appointments]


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
