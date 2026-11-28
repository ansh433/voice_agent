"""Machine-readable and concise human-readable evaluation artifacts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .runner import ScenarioResult


@dataclass(frozen=True, slots=True)
class RunArtifacts:
    """Paths created for one evaluation run."""

    json_path: Path
    markdown_path: Path


def write_run_artifacts(
    run_id: str,
    results: tuple[ScenarioResult, ...],
    output_directory: Path,
) -> RunArtifacts:
    """Write an individual-run JSON record and a compact aggregate report."""
    output_directory.mkdir(parents=True, exist_ok=True)
    json_path = output_directory / f"{run_id}.json"
    markdown_path = output_directory / f"{run_id}.md"
    payload = {
        "format_version": "motor-mitra.evaluation-result.v1",
        "run_id": run_id,
        "created_at": datetime.now(tz=UTC).isoformat(),
        "summary": {
            "total": len(results),
            "passed": sum(result.passed for result in results),
            "failed": sum(not result.passed for result in results),
        },
        "scenarios": [result.to_dict() for result in results],
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(_render_markdown(run_id, results), encoding="utf-8")
    return RunArtifacts(json_path=json_path, markdown_path=markdown_path)


def _render_markdown(run_id: str, results: tuple[ScenarioResult, ...]) -> str:
    passed = sum(result.passed for result in results)
    lines = [
        "# MotorMitra read-only evaluation report",
        "",
        f"Run: `{run_id}`  ",
        f"Deterministic result: {passed}/{len(results)} passed",
        "",
        (
            "| Scenario | Language | Result | Failure category | Tool trajectory | "
            "Latency (ms) | Trace |"
        ),
        "| --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for result in results:
        status = "Pass" if result.passed else "Fail"
        failures = ", ".join(result.failure_categories) or "—"
        trajectory = " → ".join(call.name for call in result.tool_trajectory) or "—"
        trace = result.trace_url or "—"
        lines.append(
            "| "
            f"{result.scenario_id} | {result.language_bucket} | {status} | {failures} | "
            f"{trajectory} | {result.latency_ms:.1f} | {trace} |"
        )
    lines.extend(
        [
            "",
            "Deterministic assertions, including PostgreSQL final state, are authoritative. "
            "Subjective DeepEval scores are reported in the JSON artifact separately.",
            "",
        ]
    )
    return "\n".join(lines)
