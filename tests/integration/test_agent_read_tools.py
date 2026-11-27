"""PostgreSQL-backed coverage at the LiveKit read-tool boundary."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.state import SessionData
from agent.tools import create_tools
from domain import DefaultBusinessService, StorageUnavailableError
from evaluation import ScenarioRunner, load_initial_scenarios
from storage import Database, PostgresBusinessRepository

pytestmark = pytest.mark.integration


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


class StorageUnavailableService:
    """Inject the public storage boundary failure needed by one scenario."""

    async def list_services(self, branch_id: str | None = None) -> object:
        del branch_id
        raise StorageUnavailableError()


async def test_read_tools_return_seeded_single_shop_data(
    repository: PostgresBusinessRepository,
) -> None:
    logger = RecordingLogger()
    service = DefaultBusinessService(repository)
    customer = await service.get_customer("cus_001")
    branches = await service.list_branches("Mumbai")
    branch = next(item for item in branches if item.branch_id == "bra_001")
    context = SimpleNamespace(
        userdata=SessionData(
            customer_id=customer.customer_id,
            first_name=customer.full_name.split(maxsplit=1)[0],
            preferred_language=customer.preferred_language,
            branch=branch,
        )
    )
    tools = {tool.id: tool for tool in create_tools(service, logger)}

    services = await tools["list_services"](ctx=context)
    appointments = await tools["get_my_appointments"](ctx=context, which="past")

    assert len(services["services"]) == 6
    assert appointments["appointments"]
    assert [event for event, _ in logger.events] == [
        "tool_started",
        "tool_completed",
        "tool_started",
        "tool_completed",
    ]


async def test_initial_evaluation_scenarios_are_read_only_against_seeded_postgres(
    database: Database,
    repository: PostgresBusinessRepository,
) -> None:
    service = DefaultBusinessService(repository)

    async def snapshot() -> dict[str, int]:
        async with database.connection() as connection:
            return {
                "appointment_count": await connection.fetchval("SELECT count(*) FROM appointments"),
                "appointment_command_count": await connection.fetchval(
                    "SELECT count(*) FROM appointment_commands"
                ),
            }

    def select_service(scenario: object, default_service: object) -> object:
        if getattr(scenario, "failure_mode", None) == "storage_unavailable":
            return StorageUnavailableService()
        return default_service

    runner = ScenarioRunner(
        service,
        snapshot_database=snapshot,
        service_for_scenario=select_service,
    )
    results = [await runner.run(scenario) for scenario in load_initial_scenarios()]

    assert all(result.passed for result in results)
    assert all(
        result.final_database_state
        == {"appointment_count_delta": 0, "appointment_command_count_delta": 0}
        for result in results
    )
