"""DeepEval scoring limited to subjective agent behavior."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from deepeval.metrics import GEval
from deepeval.models.base_model import DeepEvalBaseLLM
from deepeval.test_case import LLMTestCase, SingleTurnParams
from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel

from .runner import EvaluationScenario, ScenarioResult


class GroqDeepEvalModel(DeepEvalBaseLLM):
    """Documented DeepEval custom-model adapter for the existing Groq account."""

    def __init__(self, model: str, api_key: str) -> None:
        self._api_key = api_key
        self._model_name = model
        super().__init__(model=model)  # pyright: ignore[reportUnknownMemberType]

    def load_model(self) -> GroqDeepEvalModel:
        self._client = OpenAI(api_key=self._api_key, base_url="https://api.groq.com/openai/v1")
        self._async_client = AsyncOpenAI(
            api_key=self._api_key,
            base_url="https://api.groq.com/openai/v1",
        )
        return self

    def get_model_name(self) -> str:
        """Identify the existing Groq model in DeepEval output."""
        return self._model_name

    def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> str:
        completion = self._client.chat.completions.create(
            model=self._model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        output = completion.choices[0].message.content or ""
        return cast(str, schema.model_validate_json(output)) if schema is not None else output

    async def a_generate(
        self,
        prompt: str,
        schema: type[BaseModel] | None = None,
    ) -> str:
        completion = await self._async_client.chat.completions.create(
            model=self._model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        output = completion.choices[0].message.content or ""
        return cast(str, schema.model_validate_json(output)) if schema is not None else output


class DeepEvalSubjectiveJudge:
    """Score only optional quality criteria and never alter deterministic results."""

    def __init__(self, model: GroqDeepEvalModel | None) -> None:
        self._model = model

    @classmethod
    def without_credentials(cls) -> DeepEvalSubjectiveJudge:
        """Return a no-network judge that clearly records skipped subjective scoring."""
        return cls(model=None)

    @classmethod
    def using_groq(cls, *, api_key: str, model: str) -> DeepEvalSubjectiveJudge:
        """Use the configured Groq model through DeepEval's custom-model API."""
        return cls(model=GroqDeepEvalModel(model=model, api_key=api_key))

    async def evaluate(
        self,
        scenario: EvaluationScenario,
        result: ScenarioResult,
    ) -> tuple[Mapping[str, object], ...]:
        """Return per-criterion DeepEval scores or an explicit non-failing skip."""
        if self._model is None:
            return _skipped_scores(scenario, "Groq judge credentials are not configured")
        if result.assistant_response is None:
            return _skipped_scores(scenario, "no captured agent response is available for judging")
        case = LLMTestCase(
            input=scenario.user_goal,
            actual_output=result.assistant_response,
            expected_output=scenario.expected_response,
        )
        scores: list[Mapping[str, object]] = []
        for assertion in scenario.subjective_assertions:
            metric = GEval(
                name=assertion,
                criteria=(
                    f"Assess only this subjective agent behavior: {assertion}. "
                    "Do not judge database correctness, side effects, or exact tool arguments; "
                    "those are already validated deterministically."
                ),
                evaluation_params=[
                    SingleTurnParams.INPUT,
                    SingleTurnParams.ACTUAL_OUTPUT,
                    SingleTurnParams.EXPECTED_OUTPUT,
                ],
                model=self._model,
            )
            await metric.a_measure(case)
            scores.append(
                {
                    "assertion": assertion,
                    "status": "scored",
                    "score": metric.score,
                    "passed": metric.is_successful(),
                    "reason": metric.reason,
                }
            )
        return tuple(scores)


def _skipped_scores(
    scenario: EvaluationScenario,
    reason: str,
) -> tuple[Mapping[str, object], ...]:
    return tuple(
        {"assertion": assertion, "status": "skipped", "reason": reason}
        for assertion in scenario.subjective_assertions
    )
