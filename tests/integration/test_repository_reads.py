"""Integration coverage for deterministic business-data reads."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from domain import CreateAppointmentCommand, DefaultBusinessService, FixedClock
from storage.repositories import PostgresBusinessRepository

pytestmark = pytest.mark.integration


async def test_customer_id_reads_return_only_owned_vehicles_and_appointments(
    repository: PostgresBusinessRepository,
) -> None:
    vehicles = await repository.list_customer_vehicles("cus_001")
    appointments = await repository.list_customer_appointments("cus_001")

    assert [vehicle.vehicle_id for vehicle in vehicles] == ["veh_001", "veh_036"]
    assert appointments
    assert all(appointment.customer_id == "cus_001" for appointment in appointments)


async def test_branch_listing_is_case_insensitive_and_hydrates_configuration(
    repository: PostgresBusinessRepository,
) -> None:
    branches = await repository.list_branches("mUmBaI")

    assert [branch.branch_id for branch in branches] == ["bra_001"]
    andheri = branches[0]
    monday = next(hours for hours in andheri.opening_hours if hours.weekday == 0)
    assert monday.opens_at == time(8, 0)
    assert monday.closes_at == time(19, 0)
    assert andheri.supported_service_ids == tuple(f"svc_00{n}" for n in range(1, 7))


async def test_branch_service_filter_returns_only_active_supported_services(
    repository: PostgresBusinessRepository,
) -> None:
    services = await repository.list_services("bra_001")

    assert [(service.service_id, service.name) for service in services] == [
        ("svc_006", "AC Service"),
        ("svc_005", "Battery Service"),
        ("svc_004", "Brake Service"),
        ("svc_001", "Cleaning Service"),
        ("svc_003", "Engine Service"),
        ("svc_002", "Tyre Service"),
    ]
    assert {service.duration_minutes for service in services} == {60}


async def test_rescheduling_ignores_only_the_appointment_being_moved(
    repository: PostgresBusinessRepository,
) -> None:
    india = ZoneInfo("Asia/Kolkata")
    service = DefaultBusinessService(
        repository, clock=FixedClock(datetime(2026, 12, 7, 10, 0, tzinfo=india))
    )

    async def book(customer_id: str, hour: int) -> str:
        outcome = await service.create_appointment(
            CreateAppointmentCommand(
                confirmed=True,
                idempotency_key=f"overlap-{customer_id}-{hour}",
                customer_id=customer_id,
                vehicle_id=None,
                branch_id="bra_001",
                service_id="svc_004",
                start_at=datetime(2026, 12, 8, hour, 0, tzinfo=india),
            )
        )
        return outcome.appointment.appointment_id

    own = await book("cus_002", 8)
    await book("cus_003", 10)

    def free(availability: object) -> set[str]:
        return {slot.start_at.astimezone(india).strftime("%H:%M") for slot in availability.slots}

    moving = free(await service.check_available_slots("bra_001", "svc_004", date(2026, 12, 8), own))
    assert "08:30" in moving  # the caller's own 08:00-09:00 no longer blocks its move
    assert "09:30" not in moving  # someone else's 10:00 still does
