"""Behavior coverage for the public read-only evaluation runner."""

from __future__ import annotations

from decimal import Decimal

import pytest

from domain import Branch, Customer, PreferredLanguage, ServiceType
from evaluation import (
    DatabaseStateExpectation,
    DeepEvalSubjectiveJudge,
    EvaluationScenario,
    PlannedToolCall,
    ScenarioResult,
    ScenarioRunner,
    ToolCallExpectation,
    load_initial_scenarios,
)


class ReadOnlyService:
    """Small public-service fake used to exercise LiveKit tool behavior."""

    async def get_customer(self, customer_id: str) -> Customer:
        assert customer_id == "cus_001"
        return Customer(
            customer_id=customer_id,
            full_name="Aarav Sharma",
            phone="+910000000001",
            preferred_language=PreferredLanguage.HINGLISH,
        )

    async def list_branches(self, city: str | None = None) -> tuple[Branch, ...]:
        assert city == "Mumbai"
        return (
            Branch(
                branch_id="bra_001",
                name="MotorMitra Andheri Service Shop",
                locality="Andheri East",
                city="Mumbai",
            ),
        )

    async def list_services(self, branch_id: str | None = None) -> tuple[ServiceType, ...]:
        assert branch_id == "bra_001"
        return (
            ServiceType(
                service_id="svc_001",
                name="Cleaning Service",
                duration_minutes=60,
                description="Exterior wash and interior cleaning.",
                base_price=Decimal("999.00"),
            ),
        )

    async def list_customer_appointments(self, customer_id: str) -> tuple[object, ...]:
        assert customer_id == "cus_001"
        return ()


@pytest.mark.unit
async def test_runner_reports_a_passing_read_only_service_listing_with_machine_readable_data() -> (
    None
):
    scenario = EvaluationScenario(
        version="motor-mitra.read-only.v2",
        scenario_id="service-listing-en",
        language_bucket="en",
        initial_fixture_state="seed_v1",
        user_goal="What services do you offer?",
        expected_tool_calls=(ToolCallExpectation(name="list_services", arguments={}),),
        forbidden_tool_calls=("create_appointment", "reschedule_appointment", "cancel_appointment"),
        expected_final_database_state=DatabaseStateExpectation(
            appointment_count_delta=0,
            appointment_command_count_delta=0,
        ),
        deterministic_assertions=("read_only",),
        planned_tool_calls=(PlannedToolCall(name="list_services", arguments={}),),
    )

    result = await ScenarioRunner(ReadOnlyService()).run(scenario)

    assert result.passed is True
    assert result.failure_categories == ()
    assert [call.name for call in result.tool_trajectory] == ["list_services"]
    assert result.final_database_state == {
        "appointment_count_delta": 0,
        "appointment_command_count_delta": 0,
    }


@pytest.mark.unit
def test_initial_scenarios_cover_all_required_read_only_outcomes() -> None:
    scenarios = load_initial_scenarios()

    assert {scenario.scenario_id for scenario in scenarios} == {
        "service-listing-hi",
        "service-prices-en",
        "upcoming-appointments-en",
        "past-appointments-hinglish",
        "invalid-appointment-range-en",
        "storage-failure-en",
    }
    assert all(
        scenario.expected_final_database_state.appointment_count_delta == 0
        and scenario.expected_final_database_state.appointment_command_count_delta == 0
        for scenario in scenarios
    )
    storage_failure = next(
        scenario for scenario in scenarios if scenario.scenario_id == "storage-failure-en"
    )
    assert storage_failure.failure_mode == "storage_unavailable"


@pytest.mark.unit
async def test_deepeval_judging_is_skipped_without_a_captured_agent_response() -> None:
    scenario = load_initial_scenarios()[0]
    result = ScenarioResult(
        scenario_id=scenario.scenario_id,
        language_bucket=scenario.language_bucket,
        passed=True,
        failure_categories=(),
        tool_trajectory=(),
        final_database_state={"appointment_count_delta": 0, "appointment_command_count_delta": 0},
        deterministic_assertions={"no_appointment_mutations": True},
    )

    scores = await DeepEvalSubjectiveJudge.without_credentials().evaluate(scenario, result)

    assert all(score["status"] == "skipped" for score in scores)
    assert all("credentials" in str(score["reason"]) for score in scores)


@pytest.mark.unit
async def test_runner_exposes_a_captured_agent_response_to_the_response_provider() -> None:
    scenario = EvaluationScenario(
        version="motor-mitra.read-only.v2",
        scenario_id="response-capture",
        language_bucket="en",
        initial_fixture_state="seed_v1",
        user_goal="What services do you offer?",
        expected_tool_calls=(ToolCallExpectation(name="list_services", arguments={}),),
        forbidden_tool_calls=(),
        expected_final_database_state=DatabaseStateExpectation(),
        deterministic_assertions=("read_only",),
        planned_tool_calls=(PlannedToolCall(name="list_services", arguments={}),),
    )

    async def response_provider(
        _scenario: EvaluationScenario, _trajectory: tuple[object, ...]
    ) -> str:
        return "MotorMitra offers inspection and maintenance services."

    result = await ScenarioRunner(ReadOnlyService(), response_provider=response_provider).run(
        scenario
    )

    assert result.assistant_response == "MotorMitra offers inspection and maintenance services."
