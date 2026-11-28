"""Behavior coverage for public evaluation artifacts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluation import ScenarioResult, ToolCallResult, write_run_artifacts


@pytest.mark.unit
def test_artifacts_include_machine_json_and_a_concise_scenario_report(tmp_path: Path) -> None:
    result = ScenarioResult(
        scenario_id="service-listing-hi",
        language_bucket="hi",
        passed=True,
        failure_categories=(),
        tool_trajectory=(
            ToolCallResult(
                name="list_services",
                arguments={},
                output={"shop": "MotorMitra Andheri East", "services": []},
                safe_error=None,
                duration_ms=8.5,
            ),
        ),
        final_database_state={
            "appointment_count_delta": 0,
            "appointment_command_count_delta": 0,
        },
        deterministic_assertions={"no_appointment_mutations": True},
        latency_ms=11.0,
        trace_url="https://langfuse.example/trace/abc",
    )

    artifacts = write_run_artifacts("run-123", (result,), tmp_path)

    payload = json.loads(artifacts.json_path.read_text(encoding="utf-8"))
    markdown = artifacts.markdown_path.read_text(encoding="utf-8")
    assert payload["run_id"] == "run-123"
    assert payload["scenarios"][0]["tool_trajectory"][0]["name"] == "list_services"
    assert "service-listing-hi" in markdown
    assert "Pass" in markdown
    assert "list_services" in markdown
    assert "11.0" in markdown
    assert "https://langfuse.example/trace/abc" in markdown
