"""LiveKit voice-pipeline construction and provider ownership."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import httpx2 as httpx
from livekit.agents import (
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    AgentSession,
    APIConnectOptions,
    APIStatusError,
    NotGivenOr,
    TurnHandlingOptions,
    inference,
    llm,
    stt,
    tts,
    vad,
)
from livekit.plugins import deepgram, elevenlabs, groq

from configuration import VoicePipelineSettings

from .events import VoiceEventLogger

DEEPGRAM_KEYTERMS = [
    "MotorMitra",
    "service centre",
    "servicing",
    "booking",
    "reschedule",
    "Andheri",
]
LLM_TIMEOUT_SECONDS = 20.0
logger = logging.getLogger(__name__)


class STTFactory(Protocol):
    """Construct the configured speech recognizer."""

    def __call__(
        self, *, model: str, language: str, keyterm: list[str], api_key: str
    ) -> stt.STT[object]: ...


class LLMFactory(Protocol):
    """Construct the configured response model."""

    def __call__(
        self,
        *,
        model: str,
        api_key: str,
        timeout: httpx.Timeout,
    ) -> llm.LLM[object]: ...


class TTSFactory(Protocol):
    """Construct the configured speech synthesizer."""

    def __call__(
        self,
        *,
        model: str,
        language: str,
        voice_id: str,
        api_key: str,
        sync_alignment: bool,
    ) -> tts.TTS[object]: ...


class TurnDetectorFactory(Protocol):
    """Construct the audio turn detector."""

    def __call__(self) -> inference.TurnDetector: ...


def _create_deepgram_stt(
    *, model: str, language: str, keyterm: list[str], api_key: str
) -> stt.STT[object]:
    return cast(
        stt.STT[object],
        deepgram.STT(model=model, language=language, keyterm=keyterm, api_key=api_key),
    )


def _create_groq_llm(*, model: str, api_key: str, timeout: httpx.Timeout) -> llm.LLM[object]:
    return cast(
        llm.LLM[object],
        groq.LLM(
            model=model,
            api_key=api_key,
            timeout=timeout,
        ),
    )


class GroqFailoverLLM(llm.LLM[object]):
    """Retry a Groq request with the next key only after a pre-response 429."""

    def __init__(self, providers: tuple[llm.LLM[object], ...]) -> None:
        super().__init__()
        if not providers:
            raise ValueError("at least one Groq provider is required")
        self._providers = providers

    @property
    def model(self) -> str:
        return self._providers[0].model

    @property
    def provider(self) -> str:
        return "groq-failover"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN,
        tool_choice: NotGivenOr[llm.ToolChoice] = NOT_GIVEN,
        extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN,
    ) -> llm.LLMStream:
        failover_conn_options = APIConnectOptions(
            max_retry=0,
            retry_interval=conn_options.retry_interval,
            timeout=conn_options.timeout,
        )
        return GroqFailoverStream(
            self,
            providers=self._providers,
            chat_ctx=chat_ctx,
            tools=tools or [],
            conn_options=failover_conn_options,
            parallel_tool_calls=parallel_tool_calls,
            tool_choice=tool_choice,
            extra_kwargs=extra_kwargs,
        )

    async def aclose(self) -> None:
        await asyncio.gather(*(provider.aclose() for provider in self._providers))


class GroqFailoverStream(llm.LLMStream):
    """Forward one provider stream and fail over before any response chunk."""

    _llm_attempt_span_name = None

    def __init__(
        self,
        llm_instance: GroqFailoverLLM,
        *,
        providers: tuple[llm.LLM[object], ...],
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        conn_options: APIConnectOptions,
        parallel_tool_calls: NotGivenOr[bool],
        tool_choice: NotGivenOr[llm.ToolChoice],
        extra_kwargs: NotGivenOr[dict[str, Any]],
    ) -> None:
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            llm_instance,
            chat_ctx=chat_ctx,
            tools=tools,
            conn_options=conn_options,
        )
        self._providers = providers
        self._parallel_tool_calls = parallel_tool_calls
        self._tool_choice = tool_choice
        self._extra_kwargs = extra_kwargs

    async def _run(self) -> None:
        for index, provider in enumerate(self._providers):
            emitted_response = False
            try:
                stream = provider.chat(
                    chat_ctx=self._chat_ctx,
                    tools=self._tools,
                    conn_options=APIConnectOptions(
                        max_retry=0,
                        retry_interval=self._conn_options.retry_interval,
                        timeout=self._conn_options.timeout,
                    ),
                    parallel_tool_calls=self._parallel_tool_calls,
                    tool_choice=cast(NotGivenOr[llm.ToolChoice], self._tool_choice),
                    extra_kwargs=self._extra_kwargs,
                )
                async with stream:
                    async for chunk in stream:
                        if chunk.has_response():
                            emitted_response = True
                        self._event_ch.send_nowait(chunk)
                return
            except APIStatusError as error:
                if (
                    error.status_code != 429
                    or emitted_response
                    or index == len(self._providers) - 1
                ):
                    raise
                logger.warning(
                    "Groq key rate limited; trying failover key",
                    extra={"key_index": index + 1},
                )


def _create_elevenlabs_tts(
    *,
    model: str,
    language: str,
    voice_id: str,
    api_key: str,
    sync_alignment: bool,
) -> tts.TTS[object]:
    return cast(
        tts.TTS[object],
        elevenlabs.TTS(
            model=model,
            language=language,
            voice_id=voice_id,
            api_key=api_key,
            sync_alignment=sync_alignment,
        ),
    )


@dataclass(frozen=True, slots=True)
class ProviderFactories:
    """Injectable provider constructors used by the pipeline factory."""

    stt: STTFactory = _create_deepgram_stt
    llm: LLMFactory = _create_groq_llm
    tts: TTSFactory = _create_elevenlabs_tts
    turn_detector: TurnDetectorFactory = inference.TurnDetector


DEFAULT_PROVIDER_FACTORIES = ProviderFactories()


@dataclass(slots=True)
class VoicePipeline:
    """Owned provider instances for one session."""

    stt: stt.STT[object]
    llm: llm.LLM[object]
    tts: tts.TTS[object]
    _closed: bool = field(default=False, init=False)
    _close_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    async def aclose(
        self,
        *,
        event_logger: VoiceEventLogger | None = None,
        reason: str = "session_shutdown",
    ) -> None:
        """Close every provider once while allowing the remaining closes to run."""
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True

            results = await asyncio.gather(
                self.stt.aclose(),
                self.llm.aclose(),
                self.tts.aclose(),
                return_exceptions=True,
            )
            for provider, result in zip(("stt", "llm", "tts"), results, strict=True):
                if isinstance(result, BaseException) and event_logger is not None:
                    event_logger.emit(
                        "provider_cleanup_failed",
                        provider=provider,
                        error_type=type(result).__name__,
                    )
            if event_logger is not None:
                event_logger.emit("providers_closed", reason=reason)


def create_voice_pipeline(
    settings: VoicePipelineSettings,
    *,
    factories: ProviderFactories = DEFAULT_PROVIDER_FACTORIES,
) -> VoicePipeline:
    """Create the fixed Stage 1 cascaded provider pipeline without network calls."""
    recognizer = factories.stt(
        model=settings.deepgram_model,
        language=settings.deepgram_language,
        keyterm=list(DEEPGRAM_KEYTERMS),
        api_key=settings.deepgram_api_key.get_secret_value(),
    )
    response_models = tuple(
        factories.llm(
            model=settings.groq_model,
            api_key=api_key,
            timeout=httpx.Timeout(LLM_TIMEOUT_SECONDS),
        )
        for api_key in settings.groq_api_keys
    )
    response_model = (
        response_models[0]
        if len(response_models) == 1
        else GroqFailoverLLM(response_models)
    )
    synthesizer = factories.tts(
        model=settings.eleven_model,
        language=settings.eleven_language,
        voice_id=settings.eleven_voice_id,
        api_key=settings.eleven_api_key.get_secret_value(),
        sync_alignment=True,
    )
    return VoicePipeline(stt=recognizer, llm=response_model, tts=synthesizer)


def create_turn_handling_options(
    *,
    detector_factory: TurnDetectorFactory = inference.TurnDetector,
) -> TurnHandlingOptions:
    """Create the interruptible audio-inference turn configuration."""
    return {
        "turn_detection": detector_factory(),
        "interruption": {"enabled": True},
    }


def create_agent_session(
    pipeline: VoicePipeline,
    *,
    vad_model: vad.VAD,
    detector_factory: TurnDetectorFactory = inference.TurnDetector,
    userdata: object | None = None,
) -> AgentSession[object]:
    """Compose a LiveKit session from prewarmed VAD and owned providers."""
    return AgentSession[object](
        stt=pipeline.stt,
        llm=pipeline.llm,
        tts=pipeline.tts,
        vad=vad_model,
        turn_handling=create_turn_handling_options(detector_factory=detector_factory),
        use_tts_aligned_transcript=True,
        userdata=userdata,
    )
