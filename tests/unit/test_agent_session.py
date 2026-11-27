"""Unit coverage for the LiveKit voice composition."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, cast

import httpx2 as httpx
import pytest
from livekit.agents import AgentSession, JobProcess, inference, llm, metrics, stt, tts, vad
from livekit.agents.voice.events import (
    AgentStateChangedEvent,
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    ErrorEvent,
    MetricsCollectedEvent,
    UserInputTranscribedEvent,
    UserStateChangedEvent,
)

from agent.events import SessionIdentifiers, VoiceEventLogger
from agent.main import prewarm_process
from agent.pipeline import (
    DEEPGRAM_KEYTERMS,
    LLM_TIMEOUT_SECONDS,
    ProviderFactories,
    VoicePipeline,
    create_turn_handling_options,
    create_voice_pipeline,
)
from agent.prompts import MOTOR_MITRA_INSTRUCTIONS, WELCOME_GREETING
from agent.session import PREWARMED_VAD_KEY, Assistant
from configuration import VoicePipelineSettings
from domain import BusinessService


class FakeProvider:
    """Record deterministic provider cleanup without external I/O."""

    def __init__(self, *, close_error: Exception | None = None) -> None:
        self.close_calls = 0
        self.close_error = close_error

    async def aclose(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


class FakeEventSession:
    """Capture LiveKit-style event subscriptions for direct dispatch."""

    def __init__(self) -> None:
        self.handlers: dict[str, Callable[[Any], None]] = {}

    def on(self, event: str, callback: Callable[[Any], None]) -> Callable[[Any], None]:
        self.handlers[event] = callback
        return callback


def _settings() -> VoicePipelineSettings:
    return VoicePipelineSettings(
        _env_file=None,
        deepgram_api_key="deepgram-secret",
        deepgram_model="nova-3",
        deepgram_language="multi",
        groq_api_key="groq-secret",
        groq_api_key_2=None,
        groq_api_key_3=None,
        groq_api_key_4=None,
        groq_model="openai/gpt-oss-20b",
        sarvam_api_key="sarvam-secret",
        sarvam_tts_model="bulbul:v3",
        sarvam_tts_speaker="shubh",
        sarvam_tts_language="hi-IN",
    )


@pytest.mark.unit
def test_assistant_is_bilingual_voice_first_and_has_no_write_tool() -> None:
    assistant = Assistant(
        cast(BusinessService, object()),
        VoiceEventLogger(SessionIdentifiers(session_id="job", correlation_id="correlation")),
    )

    assert assistant.instructions == MOTOR_MITRA_INSTRUCTIONS
    assert [tool.id for tool in assistant.tools] == [
        "list_services",
        "get_my_appointments",
        "propose_booking",
        "propose_reschedule",
        "propose_cancel",
    ]  # no write tool: only the confirmation step can save
    assert "Reply in the caller's language" in MOTOR_MITRA_INSTRUCTIONS
    assert "Never say a booking, change or cancellation is done" in MOTOR_MITRA_INSTRUCTIONS
    assert "Namaste" in WELCOME_GREETING


@pytest.mark.unit
def test_pipeline_factory_passes_pinned_provider_configuration() -> None:
    calls: dict[str, dict[str, object]] = {}
    recognizer = FakeProvider()
    response_model = FakeProvider()
    synthesizer = FakeProvider()

    def make_stt(**kwargs: object) -> stt.STT[object]:
        calls["stt"] = kwargs
        return cast(stt.STT[object], recognizer)

    def make_llm(**kwargs: object) -> llm.LLM[object]:
        calls["llm"] = kwargs
        return cast(llm.LLM[object], response_model)

    def make_tts(**kwargs: object) -> tts.TTS[object]:
        calls["tts"] = kwargs
        return cast(tts.TTS[object], synthesizer)

    pipeline = create_voice_pipeline(
        _settings(),
        factories=ProviderFactories(stt=make_stt, llm=make_llm, tts=make_tts),
    )

    assert pipeline.stt is recognizer
    assert pipeline.llm is response_model
    assert pipeline.tts is synthesizer
    assert calls["stt"] == {
        "model": "nova-3",
        "language": "multi",
        "keyterm": DEEPGRAM_KEYTERMS,
        "api_key": "deepgram-secret",
    }
    assert calls["llm"]["model"] == "openai/gpt-oss-20b"
    assert calls["llm"]["api_key"] == "groq-secret"
    assert calls["llm"]["reasoning_effort"] == "low"
    timeout = calls["llm"]["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == LLM_TIMEOUT_SECONDS
    assert calls["tts"] == {
        "model": "bulbul:v3",
        "language": "hi-IN",
        "speaker": "shubh",
        "api_key": "sarvam-secret",
    }


@pytest.mark.unit
def test_turn_handling_uses_audio_inference_and_allows_interruptions() -> None:
    detector = cast(inference.TurnDetector, object())

    options = create_turn_handling_options(detector_factory=lambda: detector)

    assert options["turn_detection"] is detector
    assert options["interruption"] == {"enabled": True}


@pytest.mark.unit
async def test_pipeline_cleanup_is_complete_idempotent_and_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recognizer = FakeProvider(close_error=RuntimeError("provider secret must not escape"))
    response_model = FakeProvider()
    synthesizer = FakeProvider()
    pipeline = VoicePipeline(
        stt=cast(stt.STT[object], recognizer),
        llm=cast(llm.LLM[object], response_model),
        tts=cast(tts.TTS[object], synthesizer),
    )
    event_logger = VoiceEventLogger(
        SessionIdentifiers(session_id="job-1", correlation_id="correlation-1")
    )
    caplog.set_level(logging.INFO, logger="agent.events")

    await pipeline.aclose(event_logger=event_logger, reason="participant_disconnected")
    await pipeline.aclose(event_logger=event_logger, reason="duplicate_callback")

    assert recognizer.close_calls == 1
    assert response_model.close_calls == 1
    assert synthesizer.close_calls == 1
    messages = [record.getMessage() for record in caplog.records]
    assert any('"event":"provider_cleanup_failed"' in message for message in messages)
    assert any('"event":"providers_closed"' in message for message in messages)
    assert all("provider secret" not in message for message in messages)


@pytest.mark.unit
def test_event_logging_covers_timeline_with_shared_correlation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_session = FakeEventSession()
    event_logger = VoiceEventLogger(
        SessionIdentifiers(session_id="job-2", correlation_id="correlation-2")
    )
    event_logger.bind(cast(AgentSession[object], fake_session))
    caplog.set_level(logging.INFO, logger="agent.events")

    fake_session.handlers["user_state_changed"](
        UserStateChangedEvent(old_state="listening", new_state="speaking")
    )
    fake_session.handlers["agent_state_changed"](
        AgentStateChangedEvent(old_state="listening", new_state="thinking")
    )
    fake_session.handlers["user_input_transcribed"](
        UserInputTranscribedEvent(transcript="Saturday ko service", is_final=True)
    )
    fake_session.handlers["conversation_item_added"](
        ConversationItemAddedEvent(
            item=llm.ChatMessage(role="user", content=["Saturday ko service"])
        )
    )
    fake_session.handlers["conversation_item_added"](
        ConversationItemAddedEvent(
            item=llm.ChatMessage(role="assistant", content=["Kaunsi service chahiye?"])
        )
    )
    fake_session.handlers["error"](
        ErrorEvent(error=RuntimeError("api-key-never-log"), source=object())
    )
    fake_session.handlers["metrics_collected"](
        MetricsCollectedEvent(
            metrics=metrics.LLMMetrics(
                label="groq.LLM",
                request_id="request-1",
                timestamp=1.0,
                duration=0.6,
                ttft=0.2,
                cancelled=False,
                completion_tokens=20,
                prompt_tokens=100,
                prompt_cached_tokens=0,
                reasoning_tokens=8,
                total_tokens=128,
                tokens_per_second=40.0,
            ),
            created_at=1.6,
        )
    )
    fake_session.handlers["close"](CloseEvent(reason=CloseReason.PARTICIPANT_DISCONNECTED))

    payloads = [json.loads(record.getMessage()) for record in caplog.records]
    assert [payload["event"] for payload in payloads] == [
        "user_state_changed",
        "agent_state_changed",
        "user_transcript",
        "conversation_item",
        "conversation_item",
        "session_error",
        "llm_metrics",
        "session_closed",
    ]
    assert payloads[2]["transcript"] == "Saturday ko service"
    assert payloads[3] == {
        "event": "conversation_item",
        "role": "user",
        "text": "Saturday ko service",
        "interrupted": False,
    }
    assert payloads[4] == {
        "event": "conversation_item",
        "role": "assistant",
        "text": "Kaunsi service chahiye?",
        "interrupted": False,
    }
    assert payloads[-2]["reasoning_tokens"] == 8
    assert payloads[-1]["reason"] == "participant_disconnected"
    assert all(record.session_id == "job-2" for record in caplog.records)
    assert all(record.correlation_id == "correlation-2" for record in caplog.records)
    assert all("api-key-never-log" not in record.getMessage() for record in caplog.records)


@pytest.mark.unit
def test_process_prewarm_stores_loader_result() -> None:
    loaded_vad = cast(vad.VAD, object())
    proc = cast(JobProcess, type("FakeProcess", (), {"userdata": {}})())

    prewarm_process(proc, vad_loader=lambda: loaded_vad)

    assert proc.userdata[PREWARMED_VAD_KEY] is loaded_vad
