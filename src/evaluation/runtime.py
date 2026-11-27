"""PostgreSQL-backed execution support for the checked-in evaluation catalog."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlparse

import asyncpg

from domain import BusinessService, StorageUnavailableError
from storage import Database

from .runner import DatabaseSnapshot, EvaluationScenario

PROJECT_ROOT = Path(__file__).parents[2]
MIGRATION_PATHS = (
    PROJECT_ROOT / "db" / "migrations" / "20261008190000_initial_schema.up.sql",
    PROJECT_ROOT / "db" / "migrations" / "20261112000000_customer_password_hash.up.sql",
    PROJECT_ROOT / "db" / "migrations" / "20261113170000_nullable_appointment_vehicle.up.sql",
)
SEED_PATH = PROJECT_ROOT / "db" / "seed.sql"


async def reset_evaluation_database(database_url: str) -> None:
    """Rebuild the explicitly named disposable test database from frozen fixtures."""
    database_name = unquote(urlparse(database_url).path).removeprefix("/")
    if not database_name.endswith("_test"):
        raise ValueError("evaluation database name must end with '_test'")
    connection = await asyncpg.connect(database_url)
    try:
        await connection.execute("DROP SCHEMA public CASCADE")
        await connection.execute("CREATE SCHEMA public")
        for migration_path in MIGRATION_PATHS:
            await connection.execute(migration_path.read_text(encoding="utf-8"))
        await connection.execute(SEED_PATH.read_text(encoding="utf-8"))
    finally:
        await connection.close()


def database_snapshotter(database: Database) -> Callable[[], Awaitable[DatabaseSnapshot]]:
    """Create a final-state reader used independently of the tool adapters."""

    async def snapshot() -> DatabaseSnapshot:
        async with database.connection() as connection:
            return {
                "appointment_count": await connection.fetchval("SELECT count(*) FROM appointments"),
                "appointment_command_count": await connection.fetchval(
                    "SELECT count(*) FROM appointment_commands"
                ),
            }

    return snapshot


def select_scenario_service(
    scenario: EvaluationScenario,
    service: BusinessService,
) -> BusinessService:
    """Apply the one catalogued, public-boundary storage failure injection."""
    if scenario.failure_mode == "storage_unavailable":
        return cast(BusinessService, _StorageUnavailableReadService(service))
    return service


class _StorageUnavailableReadService:
    def __init__(self, delegate: BusinessService) -> None:
        del delegate

    async def list_services(self, branch_id: str | None = None) -> object:
        del branch_id
        raise StorageUnavailableError()
