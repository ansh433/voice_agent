"""Public runner for deterministic evaluation of customer-scoped agent tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from time import perf_counter
from types import SimpleNamespace
from typing import Protocol, cast

from livekit.agents import RunContext, ToolError

from agent.state import Offer, SaveOffer, SessionData
from agent.tools import ToolEventLogger, create_tools
from domain import BusinessService

DatabaseSnapshot = Mapping[str, int]
DatabaseSnapshotter = Callable[[], Awaitable[DatabaseSnapshot]]
ScenarioServiceSelector = Callable[["EvaluationScenario", BusinessService], BusinessService]
AgentResponseProvider = Callable[
    ["EvaluationScenario", tuple["ToolCallResult", ...]], Awaitable[str | None]
]


@dataclass(frozen=True, slots=True)
class ToolCallExpectation:
    """One expected tool call and, when supplied, its exact arguments."""

    name: str
    arguments: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class PlannedToolCall:
    """A deterministic LiveKit tool invocation used by the local harness."""

    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class DatabaseStateExpectation:
    """Required database deltas for a scenario after its fixture reset."""

    appointment_count_delta: int = 0
    appointment_command_count_delta: int = 0


@dataclass(frozen=True, slots=True)
class EvaluationScenario:
    """Versioned, serializable contract for one read-only evaluation scenario."""

    version: str
    scenario_id: str
    language_bucket: str
    initial_fixture_state: str
    user_goal: str
    expected_tool_calls: tuple[ToolCallExpectation, ...]
    forbidden_tool_calls: tuple[str, ...]
    expected_final_database_state: DatabaseStateExpectation
    deterministic_assertions: tuple[str, ...]
    planned_tool_calls: tuple[PlannedToolCall, ...]
    allowed_tool_calls: tuple[ToolCallExpectation, ...] = ()
    safe_error_contains: str | None = None
    subjective_assertions: tuple[str, ...] = ()
    expected_response: str | None = None
    failure_mode: str | None = None

    def __post_init__(self) -> None:
        if self.version != "motor-mitra.read-only.v2":
            raise ValueError("scenario version must be motor-mitra.read-only.v2")
        if not self.scenario_id or not self.user_goal:
            raise ValueError("scenario_id and user_goal are required")
        if not self.language_bucket:
            raise ValueError("language_bucket is required")
        if not self.deterministic_assertions:
            raise ValueError("at least one deterministic assertion is required")
        if self.failure_mode not in {None, "storage_unavailable"}:
            raise ValueError("failure_mode must be storage_unavailable when supplied")


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    """Machine-readable observed LiveKit tool activity."""

    name: str
    arguments: Mapping[str, object]
    output: Mapping[str, object] | None
    safe_error: str | None
    duration_ms: float


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    """Separated deterministic and optional subjective evaluation outcome."""

    scenario_id: str
    language_bucket: str
    passed: bool
    failure_categories: tuple[str, ...]
    tool_trajectory: tuple[ToolCallResult, ...]
    final_database_state: Mapping[str, int]
    deterministic_assertions: Mapping[str, bool]
    subjective_assertions: tuple[Mapping[str, object], ...] = ()
    latency_ms: float = 0.0
    trace_url: str | None = None
    assistant_response: str | None = None
    started_at: str = ""
    completed_at: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-ready representation without hiding skipped judgement."""
        return asdict(self)


class SubjectiveJudge(Protocol):
    """Optional DeepEval-backed scoring seam; it never affects deterministic pass/fail."""

    async def evaluate(
        self,
        scenario: EvaluationScenario,
        result: ScenarioResult,
    ) -> tuple[Mapping[str, object], ...]: ...


class _EventRecorder(ToolEventLogger):
    def emit(self, event: str, **fields: object) -> None:
        del event, fields


async def _empty_snapshot() -> DatabaseSnapshot:
    return {"appointment_count": 0, "appointment_command_count": 0}


class ScenarioRunner:
    """Run a scenario through the public customer-scoped tool interface."""

    def __init__(
        self,
        service: BusinessService,
        *,
        snapshot_database: DatabaseSnapshotter = _empty_snapshot,
        subjective_judge: SubjectiveJudge | None = None,
        service_for_scenario: ScenarioServiceSelector | None = None,
        response_provider: AgentResponseProvider | None = None,
    ) -> None:
        self._service = service
        self._snapshot_database = snapshot_database
        self._subjective_judge = subjective_judge
        self._service_for_scenario = service_for_scenario
        self._response_provider = response_provider

    async def run(self, scenario: EvaluationScenario) -> ScenarioResult:
        """Execute planned LiveKit calls and independently verify their outcome."""
        started_at = datetime.now(tz=UTC)
        started_clock = perf_counter()
        before = await self._snapshot_database()
        customer = await self._service.get_customer("cus_001")
        branches = await self._service.list_branches("Mumbai")
        branch = next(item for item in branches if item.branch_id == "bra_001")
        services = await self._service.list_services(branch.branch_id)
        service = (
            self._service
            if self._service_for_scenario is None
            else self._service_for_scenario(scenario, self._service)
        )
        tools = {
            tool.id: tool
            for tool in create_tools(
                service,
                _EventRecorder(),
                ask_caller=_decline_offer,
            )
        }
        tool_context = SimpleNamespace(
            userdata=SessionData(
                customer_id=customer.customer_id,
                first_name=customer.full_name.split(maxsplit=1)[0],
                preferred_language=customer.preferred_language,
                services=services,
                branch=branch,
            )
        )
        observed: list[ToolCallResult] = []

        for planned in scenario.planned_tool_calls:
            call_started = perf_counter()
            tool = tools.get(planned.name)
            if tool is None:
                observed.append(
                    ToolCallResult(
                        name=planned.name,
                        arguments=dict(planned.arguments),
                        output=None,
                        safe_error="The requested tool is not available.",
                        duration_ms=round((perf_counter() - call_started) * 1_000, 2),
                    )
                )
                continue
            try:
                tool_function = cast(Callable[..., Awaitable[object]], tool)
                output = await tool_function(ctx=tool_context, **dict(planned.arguments))
            except ToolError as error:
                observed.append(
                    ToolCallResult(
                        name=planned.name,
                        arguments=dict(planned.arguments),
                        output=None,
                        safe_error=str(error),
                        duration_ms=round((perf_counter() - call_started) * 1_000, 2),
                    )
                )
            else:
                observed.append(
                    ToolCallResult(
                        name=planned.name,
                        arguments=dict(planned.arguments),
                        output=_as_mapping(output),
                        safe_error=None,
                        duration_ms=round((perf_counter() - call_started) * 1_000, 2),
                    )
                )

        after = await self._snapshot_database()
        trajectory = tuple(observed)
        assistant_response = (
            None
            if self._response_provider is None
            else await self._response_provider(scenario, trajectory)
        )
        deterministic_assertions = _check_deterministic_assertions(
            scenario, observed, before, after
        )
        failures = tuple(name for name, passed in deterministic_assertions.items() if not passed)
        completed_at = datetime.now(tz=UTC)
        result = ScenarioResult(
            scenario_id=scenario.scenario_id,
            language_bucket=scenario.language_bucket,
            passed=not failures,
            failure_categories=failures,
            tool_trajectory=trajectory,
            final_database_state=_database_deltas(before, after),
            deterministic_assertions=deterministic_assertions,
            latency_ms=round((perf_counter() - started_clock) * 1_000, 2),
            started_at=started_at.isoformat(),
            completed_at=completed_at.isoformat(),
            assistant_response=assistant_response,
        )
        if self._subjective_judge is None:
            return result
        scores = await self._subjective_judge.evaluate(scenario, result)
        return replace(result, subjective_assertions=scores)


def _as_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError("LiveKit read tools must return a mapping")
    return dict(cast(Mapping[str, object], value))


async def _decline_offer(
    ctx: RunContext[SessionData],
    offer: Offer,
    save: SaveOffer,
) -> dict[str, object]:
    """Keep deterministic evaluation scenarios read-only if an offer is planned."""
    del ctx, offer, save
    return {"status": "declined"}


def _check_deterministic_assertions(
    scenario: EvaluationScenario,
    observed: Sequence[ToolCallResult],
    before: DatabaseSnapshot,
    after: DatabaseSnapshot,
) -> dict[str, bool]:
    exact_calls = _calls_match(scenario.expected_tool_calls, observed)
    allowed_calls = (
        all(
            _call_matches_one(observed_call, scenario.allowed_tool_calls)
            for observed_call in observed
        )
        if scenario.allowed_tool_calls
        else True
    )
    no_forbidden_calls = not any(call.name in scenario.forbidden_tool_calls for call in observed)
    errors = [call.safe_error for call in observed if call.safe_error is not None]
    safe_error = (
        not errors
        if scenario.safe_error_contains is None
        else bool(errors) and all(scenario.safe_error_contains in error for error in errors)
    )
    deltas = _database_deltas(before, after)
    database_state = (
        deltas["appointment_count_delta"]
        == scenario.expected_final_database_state.appointment_count_delta
        and deltas["appointment_command_count_delta"]
        == scenario.expected_final_database_state.appointment_command_count_delta
    )
    no_appointment_mutations = (
        deltas["appointment_count_delta"] == 0 and deltas["appointment_command_count_delta"] == 0
    )
    return {
        "tool_order_and_arguments": exact_calls,
        "allowed_tool_calls": allowed_calls,
        "forbidden_tool_calls": no_forbidden_calls,
        "safe_error_behavior": safe_error,
        "final_database_state": database_state,
        "no_appointment_mutations": no_appointment_mutations,
    }


def _calls_match(
    expected: Sequence[ToolCallExpectation],
    observed: Sequence[ToolCallResult],
) -> bool:
    return len(expected) == len(observed) and all(
        expected_call.name == observed_call.name
        and (
            expected_call.arguments is None
            or dict(expected_call.arguments) == dict(observed_call.arguments)
        )
        for expected_call, observed_call in zip(expected, observed, strict=True)
    )


def _call_matches_one(
    observed: ToolCallResult,
    allowed: Sequence[ToolCallExpectation],
) -> bool:
    return any(
        allowed_call.name == observed.name
        and (
            allowed_call.arguments is None
            or dict(allowed_call.arguments) == dict(observed.arguments)
        )
        for allowed_call in allowed
    )


def _database_deltas(before: DatabaseSnapshot, after: DatabaseSnapshot) -> dict[str, int]:
    return {
        "appointment_count_delta": after["appointment_count"] - before["appointment_count"],
        "appointment_command_count_delta": (
            after["appointment_command_count"] - before["appointment_command_count"]
        ),
    }
