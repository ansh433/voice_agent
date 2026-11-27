"""Versioned evaluation-scenario catalog loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from .runner import (
    DatabaseStateExpectation,
    EvaluationScenario,
    PlannedToolCall,
    ToolCallExpectation,
)

SCENARIO_VERSION = "motor-mitra.read-only.v2"
INITIAL_SCENARIOS_PATH = Path(__file__).parents[2] / "evals" / "scenarios" / "read_only_v1.json"


def load_initial_scenarios() -> tuple[EvaluationScenario, ...]:
    """Load the six checked-in baseline scenarios."""
    return load_scenarios(INITIAL_SCENARIOS_PATH)


def load_scenarios(path: Path) -> tuple[EvaluationScenario, ...]:
    """Load one versioned scenario document from JSON."""
    document = cast(object, json.loads(path.read_text(encoding="utf-8")))
    if not isinstance(document, dict):
        raise ValueError("scenario document must be an object")
    typed_document = cast(dict[str, object], document)
    version = _string(typed_document, "version")
    if version != SCENARIO_VERSION:
        raise ValueError(f"unsupported scenario version: {version}")
    raw_scenarios = typed_document.get("scenarios")
    if not isinstance(raw_scenarios, list):
        raise ValueError("scenario document must contain a scenarios array")
    scenario_items = cast(list[object], raw_scenarios)
    scenarios = tuple(
        _scenario_from_mapping(version, cast(dict[str, object], item)) for item in scenario_items
    )
    scenario_ids = [scenario.scenario_id for scenario in scenarios]
    if len(scenario_ids) != len(set(scenario_ids)):
        raise ValueError("scenario IDs must be unique")
    return scenarios


def _scenario_from_mapping(version: str, raw: dict[str, object]) -> EvaluationScenario:
    database = _mapping(raw, "expected_final_database_state")
    return EvaluationScenario(
        version=version,
        scenario_id=_string(raw, "scenario_id"),
        language_bucket=_string(raw, "language_bucket"),
        initial_fixture_state=_string(raw, "initial_fixture_state"),
        user_goal=_string(raw, "user_goal"),
        expected_tool_calls=_expectations(raw, "expected_tool_calls"),
        allowed_tool_calls=_expectations(raw, "allowed_tool_calls"),
        forbidden_tool_calls=_strings(raw, "forbidden_tool_calls"),
        expected_final_database_state=DatabaseStateExpectation(
            appointment_count_delta=_integer(database, "appointment_count_delta"),
            appointment_command_count_delta=_integer(database, "appointment_command_count_delta"),
        ),
        deterministic_assertions=_strings(raw, "deterministic_assertions"),
        planned_tool_calls=tuple(
            PlannedToolCall(name=name, arguments=arguments)
            for name, arguments in _tool_calls(raw, "planned_tool_calls")
        ),
        safe_error_contains=_optional_string(raw, "safe_error_contains"),
        subjective_assertions=_strings(raw, "subjective_assertions"),
        expected_response=_optional_string(raw, "expected_response"),
        failure_mode=_optional_string(raw, "failure_mode"),
    )


def _expectations(raw: dict[str, object], key: str) -> tuple[ToolCallExpectation, ...]:
    return tuple(
        ToolCallExpectation(name=name, arguments=arguments)
        for name, arguments in _tool_calls(raw, key)
    )


def _tool_calls(raw: dict[str, object], key: str) -> tuple[tuple[str, dict[str, object]], ...]:
    items = raw.get(key, [])
    if not isinstance(items, list):
        raise ValueError(f"{key} must be an array")
    tool_items = cast(list[object], items)
    parsed: list[tuple[str, dict[str, object]]] = []
    for item in tool_items:
        if not isinstance(item, dict):
            raise ValueError(f"{key} entries must be objects")
        typed_item = cast(dict[str, object], item)
        arguments = typed_item.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError(f"{key}.arguments must be an object")
        parsed.append((_string(typed_item, "name"), cast(dict[str, object], arguments)))
    return tuple(parsed)


def _mapping(raw: dict[str, object], key: str) -> dict[str, object]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return cast(dict[str, object], value)


def _strings(raw: dict[str, object], key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"{key} must be an array of strings")
    strings: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, str):
            raise ValueError(f"{key} must be an array of strings")
        strings.append(item)
    return tuple(strings)


def _string(raw: dict[str, object], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_string(raw: dict[str, object], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string when supplied")
    return value


def _integer(raw: dict[str, object], key: str) -> int:
    value = raw.get(key)
    if not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value
