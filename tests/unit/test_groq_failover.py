"""Tests for Groq API-key failover."""

from __future__ import annotations

from typing import Any

import pytest
from livekit.agents import APIConnectOptions, APIStatusError, llm

from agent.pipeline import GroqFailoverLLM

pytestmark = pytest.mark.unit


class FakeLLMStream(llm.LLMStream):
    def __init__(self, provider: FakeLLM) -> None:
        super().__init__(
            provider,
            chat_ctx=llm.ChatContext(),
            tools=[],
            conn_options=APIConnectOptions(max_retry=0),
        )
        self._provider = provider

    async def _run(self) -> None:
        if self._provider.status_code is not None:
            raise APIStatusError(
                "request failed",
                status_code=self._provider.status_code,
                retryable=False,
            )
        self._event_ch.send_nowait(
            llm.ChatChunk(id="response", delta=llm.ChoiceDelta(content=self._provider.content))
        )


class FakeLLM(llm.LLM[object]):
    def __init__(self, *, status_code: int | None = None, content: str = "ok") -> None:
        super().__init__()
        self.status_code = status_code
        self.content = content

    @property
    def model(self) -> str:
        return "fake-model"

    @property
    def provider(self) -> str:
        return "fake"

    def chat(self, **kwargs: Any) -> llm.LLMStream:
        return FakeLLMStream(self)


async def test_groq_failover_uses_next_provider_after_pre_response_429() -> None:
    rotating = GroqFailoverLLM(
        (
            FakeLLM(status_code=429),
            FakeLLM(content="fallback response"),
        )
    )

    result = await rotating.chat(chat_ctx=llm.ChatContext()).collect()

    assert result.text == "fallback response"


async def test_groq_failover_does_not_hide_non_rate_limit_errors() -> None:
    rotating = GroqFailoverLLM(
        (
            FakeLLM(status_code=500),
            FakeLLM(content="must not be used"),
        )
    )

    with pytest.raises(APIStatusError, match="request failed"):
        await rotating.chat(chat_ctx=llm.ChatContext()).collect()
