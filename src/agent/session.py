"""LiveKit voice-agent session lifecycle and composition."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterable, AsyncIterator
from typing import cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from livekit import rtc
from livekit.agents import Agent, JobContext, ModelSettings, llm, vad

from configuration import (
    Settings,
    VoicePipelineSettings,
    load_settings,
    load_voice_pipeline_settings,
)
from domain import BusinessService, DefaultBusinessService, SystemClock
from observability.langfuse import LangfuseTraceRuntime, setup_langfuse
from storage import Database, PostgresBusinessRepository

from .events import SessionIdentifiers, VoiceEventLogger
from .pipeline import (
    DEFAULT_PROVIDER_FACTORIES,
    ProviderFactories,
    create_agent_session,
    create_voice_pipeline,
)
from .prompts import MOTOR_MITRA_INSTRUCTIONS, build_prompt, greeting_for
from .speech import clean_tts_stream
from .state import SessionData
from .tools import ToolEventLogger, create_read_tools

PREWARMED_VAD_KEY = "motor_mitra_silero_vad"


class Assistant(Agent):
    """MotorMitra assistant with the bounded read-only business tools."""

    def __init__(
        self,
        business_service: BusinessService,
        event_logger: ToolEventLogger,
        session_data: SessionData | None = None,
        instructions: str | None = None,
    ) -> None:
        self._session_data = session_data
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            instructions=instructions or MOTOR_MITRA_INSTRUCTIONS,
            tools=create_read_tools(business_service, event_logger),
        )

    async def on_user_turn_completed(
        self,
        turn_ctx: llm.ChatContext,
        new_message: llm.ChatMessage,
    ) -> None:
        """Record each completed caller turn for confirmation safety."""
        if self._session_data is not None:
            self._session_data.caller_spoke(new_message.text_content or "")
        await super().on_user_turn_completed(turn_ctx, new_message)

    async def tts_node(
        self,
        text: AsyncIterable[str],
        model_settings: ModelSettings,
    ) -> AsyncIterator[rtc.AudioFrame]:
        """Clean streamed model text before sending it to speech synthesis."""
        async for frame in Agent.default.tts_node(
            self,
            clean_tts_stream(text),
            model_settings,
        ):
            yield frame


async def start_business_service(
    settings: Settings | None = None,
) -> tuple[BusinessService, Database]:
    """Start the session-scoped PostgreSQL service used by voice tools."""
    resolved_settings = settings or load_settings()
    database = Database(
        str(resolved_settings.database_url),
        min_pool_size=resolved_settings.database_pool_min_size,
        max_pool_size=resolved_settings.database_pool_max_size,
        acquire_timeout_seconds=resolved_settings.database_acquire_timeout_seconds,
        query_timeout_seconds=resolved_settings.database_command_timeout_seconds,
    )
    await database.start()
    return DefaultBusinessService(PostgresBusinessRepository(database)), database


def get_prewarmed_vad(ctx: JobContext) -> vad.VAD:
    """Return the process-scoped Silero model or fail with an actionable error."""
    vad_model = ctx.proc.userdata.get(PREWARMED_VAD_KEY)
    if not isinstance(vad_model, vad.VAD):
        raise RuntimeError("Silero VAD was not prewarmed in the LiveKit worker process")
    return vad_model


async def run_voice_session(
    ctx: JobContext,
    *,
    settings: VoicePipelineSettings | None = None,
    factories: ProviderFactories = DEFAULT_PROVIDER_FACTORIES,
    business_service: BusinessService | None = None,
) -> None:
    """Start MotorMitra, greet the caller, and register safe provider cleanup."""
    customer_id = resolve_customer_id(ctx)
    application_settings = load_settings()
    expected_identity = f"cust-{customer_id}"
    if not ctx.is_fake_job():
        participant = await ctx.wait_for_participant()
        if participant.identity != expected_identity:
            ctx.shutdown("customer identity mismatch")
            return

    identifiers = SessionIdentifiers(
        session_id=ctx.job.id,
        correlation_id=uuid4().hex,
    )
    event_logger = VoiceEventLogger(identifiers)
    trace_runtime: LangfuseTraceRuntime | None = None
    try:
        trace_runtime = setup_langfuse(
            {
                "langfuse.session.id": ctx.room.name,
                "langfuse.tags": ["livekit", "motor-mitra", "voice-agent"],
            }
        )
        if trace_runtime is not None:
            event_logger.emit("langfuse_tracing_enabled")
    except Exception as error:
        event_logger.emit("langfuse_setup_failed", error_type=type(error).__name__)

    database: Database | None = None
    if business_service is None:
        try:
            business_service, database = await start_business_service(application_settings)
            event_logger.emit("business_service_started")
        except Exception as error:
            event_logger.emit(
                "business_service_start_failed",
                error_type=type(error).__name__,
            )
            raise

    customer = await business_service.get_customer(customer_id)
    branches = await business_service.list_branches("Mumbai")
    branch = next((item for item in branches if item.branch_id == "bra_001"), None)
    if branch is None:
        raise RuntimeError("Andheri branch is unavailable")
    services = await business_service.list_services(branch.branch_id)
    session_data = SessionData(
        customer_id=customer_id,
        first_name=customer.full_name.split(maxsplit=1)[0],
        preferred_language=customer.preferred_language,
        services=services,
        branch=branch,
    )
    business_now = SystemClock().now().astimezone(ZoneInfo(application_settings.business_time_zone))

    pipeline = create_voice_pipeline(
        settings or load_voice_pipeline_settings(),
        factories=factories,
    )
    session = create_agent_session(
        pipeline,
        vad_model=get_prewarmed_vad(ctx),
        detector_factory=factories.turn_detector,
        userdata=session_data,
    )
    event_logger.bind(session)

    try:
        await session.start(  # pyright: ignore[reportUnknownMemberType]
            room=ctx.room,
            agent=Assistant(
                business_service,
                event_logger,
                session_data,
                build_prompt(business_now, session_data),
            ),
        )
        event_logger.emit("session_started", room_name=ctx.room.name)
        session.say(greeting_for(session_data), allow_interruptions=True)
    except Exception as error:
        event_logger.emit("session_start_failed", error_type=type(error).__name__)
        await session.aclose()
        await pipeline.aclose(event_logger=event_logger, reason="startup_failure")
        if database is not None:
            await database.close()
        raise

    async def close_pipeline(reason: str) -> None:
        await pipeline.aclose(event_logger=event_logger, reason=reason)
        if database is not None:
            await database.close()
            event_logger.emit("business_service_closed", reason=reason)
        if trace_runtime is not None:
            trace_runtime.flush()
            event_logger.emit("langfuse_traces_flushed", reason=reason)

    ctx.add_shutdown_callback(close_pipeline)


def resolve_customer_id(ctx: JobContext) -> str:
    """Resolve the authenticated customer from dispatch metadata or console env."""
    metadata = ctx.job.metadata
    if metadata:
        try:
            payload = json.loads(metadata)
        except json.JSONDecodeError:
            payload = {}
        typed_payload = cast(dict[str, object], payload) if isinstance(payload, dict) else {}
        customer_id = typed_payload.get("customer_id")
        if isinstance(customer_id, str) and customer_id:
            return customer_id

    if ctx.is_fake_job():
        customer_id = os.getenv("DEV_CUSTOMER_ID")
        if customer_id:
            return customer_id
    raise RuntimeError("customer identity is missing from the LiveKit dispatch")
