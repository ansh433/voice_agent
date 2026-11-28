"""Optional Langfuse metadata for deterministic scenario runs."""

from __future__ import annotations

from langfuse import Langfuse
from langfuse.types import TraceContext

from configuration import LangfuseSettings

from .runner import ScenarioResult


class LangfuseScenarioReporter:
    """Attach scenario metadata without making Langfuse part of correctness."""

    def __init__(self, client: Langfuse, run_id: str) -> None:
        self._client = client
        self._run_id = run_id
        self._trace_id = client.create_trace_id(seed=run_id)

    @property
    def trace_url(self) -> str | None:
        """Return the trace URL when the configured Langfuse host supports it."""
        return self._client.get_trace_url(trace_id=self._trace_id)

    def record_run_started(self) -> None:
        """Record stable run-level metadata."""
        self._client.create_event(
            trace_context=self._trace_context(),
            name="motor_mitra.evaluation.run",
            metadata={"run_id": self._run_id, "evaluation_version": "read-only.v2"},
        )

    def record_scenario(self, result: ScenarioResult) -> None:
        """Record the result as metadata rather than an authoritative score."""
        self._client.create_event(
            trace_context=self._trace_context(),
            name="motor_mitra.evaluation.scenario",
            input={"scenario_id": result.scenario_id, "language_bucket": result.language_bucket},
            output=result.to_dict(),
            metadata={
                "run_id": self._run_id,
                "deterministic_passed": result.passed,
                "failure_categories": list(result.failure_categories),
            },
        )
        self._client.create_score(
            trace_id=self._trace_id,
            name=f"deterministic.{result.scenario_id}",
            value=1.0 if result.passed else 0.0,
            data_type="NUMERIC",
        )

    def flush(self) -> None:
        """Flush event delivery before the CLI returns."""
        self._client.flush()

    def _trace_context(self) -> TraceContext:
        return {"trace_id": self._trace_id}


def create_langfuse_reporter(
    settings: LangfuseSettings,
    run_id: str,
) -> LangfuseScenarioReporter | None:
    """Construct optional evaluation metadata export from existing credentials."""
    if not settings.is_configured:
        return None
    assert settings.langfuse_public_key is not None
    assert settings.langfuse_secret_key is not None
    return LangfuseScenarioReporter(
        Langfuse(
            public_key=settings.langfuse_public_key.get_secret_value(),
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_base_url,
        ),
        run_id,
    )
