"""Run the deterministic read-only evaluation catalog locally."""

from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from configuration import load_langfuse_settings
from domain import DefaultBusinessService
from storage import Database, PostgresBusinessRepository

from .langfuse import create_langfuse_reporter
from .reporting import write_run_artifacts
from .runner import ScenarioResult, ScenarioRunner
from .runtime import database_snapshotter, reset_evaluation_database, select_scenario_service
from .scenarios import load_initial_scenarios
from .subjective import DeepEvalSubjectiveJudge


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run MotorMitra read-only tool evaluations")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("TEST_DATABASE_URL"),
        help="Disposable PostgreSQL URL; its database name must end in _test",
    )
    parser.add_argument("--output-directory", type=Path, default=Path("evals/reports"))
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if not args.database_url:
        raise ValueError("--database-url or TEST_DATABASE_URL is required")
    await reset_evaluation_database(args.database_url)
    run_id = f"read-only-{uuid4().hex}"
    reporter = create_langfuse_reporter(load_langfuse_settings(), run_id)
    if reporter is not None:
        reporter.record_run_started()
    database = Database(args.database_url)
    await database.start()
    try:
        runner = ScenarioRunner(
            DefaultBusinessService(PostgresBusinessRepository(database)),
            snapshot_database=database_snapshotter(database),
            service_for_scenario=select_scenario_service,
            subjective_judge=_subjective_judge(),
        )
        results: list[ScenarioResult] = []
        for scenario in load_initial_scenarios():
            result = await runner.run(scenario)
            if reporter is not None:
                result = replace(result, trace_url=reporter.trace_url)
                reporter.record_scenario(result)
            results.append(result)
        artifacts = write_run_artifacts(run_id, tuple(results), args.output_directory)
    finally:
        await database.close()
        if reporter is not None:
            reporter.flush()
    print(artifacts.json_path)
    print(artifacts.markdown_path)
    return 0 if all(result.passed for result in results) else 1


def _subjective_judge() -> DeepEvalSubjectiveJudge:
    api_key = os.environ.get("GROQ_API_KEY")
    if api_key is None:
        return DeepEvalSubjectiveJudge.without_credentials()
    return DeepEvalSubjectiveJudge.using_groq(
        api_key=api_key,
        model=os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"),
    )


def main() -> None:
    """Run the catalog with a deterministic database reset."""
    raise SystemExit(asyncio.run(_run(_arguments())))


if __name__ == "__main__":
    main()
