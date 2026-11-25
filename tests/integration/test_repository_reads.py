"""Integration coverage for deterministic business-data reads."""

from __future__ import annotations

from datetime import time

import pytest

from domain.models import PreferredLanguage
from storage.repositories import PostgresBusinessRepository

pytestmark = pytest.mark.integration


async def test_customer_lookup_maps_seeded_domain_model(
    repository: PostgresBusinessRepository,
) -> None:
    customer = await repository.lookup_customer_by_phone("+910000000001")

    assert customer is not None
    assert customer.customer_id == "cus_001"
    assert customer.full_name == "Aarav Sharma"
    assert customer.preferred_language is PreferredLanguage.HINGLISH
    assert await repository.lookup_customer_by_phone("+919999999999") is None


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
    assert "svc_009" in andheri.supported_service_ids


async def test_branch_service_filter_returns_only_active_supported_services(
    repository: PostgresBusinessRepository,
) -> None:
    services = await repository.list_services("bra_001")

    assert [service.service_id for service in services] == [
        "svc_007",
        "svc_005",
        "svc_004",
        "svc_003",
        "svc_001",
        "svc_008",
        "svc_002",
        "svc_009",
        "svc_006",
    ]
