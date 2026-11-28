"""Text-mode conversation harness: real agent, real Groq model, disposable PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import asyncpg
import pytest
import pytest_asyncio
from livekit.agents import AgentSession, llm
from livekit.agents.voice.run_result import (
    AgentHandoffEvent,
    ChatMessageEvent,
    FunctionCallEvent,
    FunctionCallOutputEvent,
)

from agent.pipeline import MAX_TOOL_STEPS, create_response_model
from agent.prompts import build_prompt
from agent.session import Assistant
from agent.state import SessionData
from configuration import load_settings, load_voice_pipeline_settings
from domain import Appointment, DefaultBusinessService, FixedClock
from storage.db import Database
from storage.repositories import PostgresBusinessRepository

PROJECT_ROOT = Path(__file__).parents[2]
MIGRATION_PATHS = sorted((PROJECT_ROOT / "db/migrations").glob("*.up.sql"))
SEED_PATH = PROJECT_ROOT / "db/seed.sql"
REPORT_DIR = PROJECT_ROOT / "evals/reports"
IST = ZoneInfo("Asia/Kolkata")
# Monday morning: "kal" is Tuesday 8 Dec, Sunday hours are 09:00-14:00, other days 08:00-19:00.
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
TOMORROW = date(2026, 12, 8)
# A full suite sends ~25k prompt tokens. Bursting it in ~12 s made every Groq key hit 429s,
# so scenarios are spaced to keep the run near ~25k tokens per minute across the keys.
PAUSE_SECONDS = float(os.environ.get("SCENARIO_PAUSE_SECONDS", "7"))
# Callers take a few seconds per reply; back-to-back turns burst ~3k tokens each.
TURN_PAUSE_SECONDS = float(os.environ.get("SCENARIO_TURN_PAUSE_SECONDS", "3"))


class RateLimitCounter(logging.Handler):
    """Count Groq key failovers logged by the failover LLM."""

    def __init__(self) -> None:
        super().__init__()
        self.failovers = 0

    def emit(self, record: logging.LogRecord) -> None:
        if "rate limited" in record.getMessage():
            self.failovers += 1


@dataclass
class Turn:
    caller: str
    tool_calls: list[tuple[str, dict[str, object]]] = field(default_factory=list)
    tool_outputs: list[str] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    handoffs: list[str] = field(default_factory=list)  # agents that took over, by class name
    error: str | None = None
    seconds: float = 0.0
    llm_requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def reply(self) -> str:
        return " ".join(self.replies)

    def calls(self, name: str) -> list[dict[str, object]]:
        return [arguments for tool, arguments in self.tool_calls if tool == name]


class SilentLogger:
    def emit(self, event: str, **fields: object) -> None:
        del event, fields

    def bind(self, session: object) -> None:
        del session


@dataclass
class Conversation:
    """One caller session driven turn by turn in text mode."""

    session: AgentSession[SessionData]
    data: SessionData
    service: DefaultBusinessService
    name: str
    turns: list[Turn] = field(default_factory=list)
    current: Turn | None = None

    def record_metrics(self, event: object) -> None:
        metrics = getattr(event, "metrics", None)
        if self.current is None or getattr(metrics, "type", None) != "llm_metrics":
            return
        self.current.llm_requests += 1
        self.current.prompt_tokens += int(getattr(metrics, "prompt_tokens", 0))
        self.current.completion_tokens += int(getattr(metrics, "completion_tokens", 0))

    async def say(self, text: str) -> Turn:
        if self.turns:
            await asyncio.sleep(TURN_PAUSE_SECONDS)
        # Text runs skip on_user_turn_completed, so record the caller turn like audio does.
        self.data.turn += 1
        self.data.last_user_text = text
        turn = Turn(caller=text)
        self.current = turn
        started = time.perf_counter()
        try:
            result = await self.session.run(user_input=text)
        except Exception as error:  # recorded and asserted by the scenario
            turn.error = f"{type(error).__name__}: {error}"
            result = None
        turn.seconds = round(time.perf_counter() - started, 2)
        for event in result.events if result is not None else []:
            if isinstance(event, FunctionCallEvent):
                turn.tool_calls.append((event.item.name, json.loads(event.item.arguments or "{}")))
            elif isinstance(event, FunctionCallOutputEvent):
                turn.tool_outputs.append(event.item.output)
            elif isinstance(event, ChatMessageEvent) and event.item.role == "assistant":
                turn.replies.append(event.item.text_content or "")
            elif isinstance(event, AgentHandoffEvent):
                turn.handoffs.append(type(event.new_agent).__name__)
        self.turns.append(turn)
        return turn

    async def appointments(self) -> tuple[Appointment, ...]:
        return tuple(await self.service.list_customer_appointments(self.data.customer_id))


def _report(conversation: Conversation, outcome: str, rate_limits: dict[str, int]) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / "scenarios-latest.jsonl"
    record = {
        "scenario": conversation.name,
        "outcome": outcome,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        **rate_limits,
        "turns": [
            {
                "caller": turn.caller,
                "tool_calls": turn.tool_calls,
                "tool_outputs": turn.tool_outputs,
                "reply": turn.reply,
                "handoffs": turn.handoffs,
                "error": turn.error,
                "seconds": turn.seconds,
                "llm_requests": turn.llm_requests,
                "prompt_tokens": turn.prompt_tokens,
                "completion_tokens": turn.completion_tokens,
            }
            for turn in conversation.turns
        ],
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


@pytest.fixture(scope="session")
def test_database_url() -> str:
    database_url = os.environ.get("TEST_DATABASE_URL")
    if database_url is None:
        pytest.skip("TEST_DATABASE_URL is required for scenario tests")
    if not unquote(urlparse(database_url).path).removeprefix("/").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL database name must end with '_test'")
    return database_url


@pytest.fixture(scope="session")
def rate_limits() -> RateLimitCounter:
    counter = RateLimitCounter()
    logging.getLogger("agent.pipeline").addHandler(counter)
    return counter


@pytest_asyncio.fixture(autouse=True)
async def pace_groq_requests() -> AsyncGenerator[None]:
    """Space scenarios out so the Groq keys are not drained in one burst."""
    global _scenarios_started
    if _scenarios_started:
        await asyncio.sleep(PAUSE_SECONDS)
    _scenarios_started = True
    yield


_scenarios_started = False


@pytest_asyncio.fixture
async def business_service(test_database_url: str) -> AsyncGenerator[DefaultBusinessService]:
    connection = await asyncpg.connect(test_database_url)
    try:
        await connection.execute("DROP SCHEMA public CASCADE")
        await connection.execute("CREATE SCHEMA public")
        for migration_path in MIGRATION_PATHS:
            await connection.execute(migration_path.read_text(encoding="utf-8"))
        await connection.execute(SEED_PATH.read_text(encoding="utf-8"))
    finally:
        await connection.close()
    database = Database(test_database_url)
    await database.start()
    try:
        yield DefaultBusinessService(PostgresBusinessRepository(database), clock=FixedClock(NOW))
    finally:
        await database.close()


@pytest_asyncio.fixture
async def start_call(
    request: pytest.FixtureRequest,
    business_service: DefaultBusinessService,
    rate_limits: RateLimitCounter,
) -> AsyncGenerator[object]:
    """Return an async factory that opens a call for one seeded customer."""
    opened: list[tuple[Conversation, llm.LLM[object]]] = []
    failovers_before = rate_limits.failovers

    async def open_call(customer_id: str) -> Conversation:
        customer = await business_service.get_customer(customer_id)
        branch = next(
            item
            for item in await business_service.list_branches("Mumbai")
            if item.branch_id == "bra_001"
        )
        data = SessionData(
            customer_id=customer_id,
            first_name=customer.full_name.split(maxsplit=1)[0],
            preferred_language=customer.preferred_language,
            services=await business_service.list_services(branch.branch_id),
            branch=branch,
        )
        model = create_response_model(load_voice_pipeline_settings())
        session = AgentSession[SessionData](llm=model, userdata=data, max_tool_steps=MAX_TOOL_STEPS)
        await session.start(  # pyright: ignore[reportUnknownMemberType]
            Assistant(
                business_service,
                SilentLogger(),
                data,
                build_prompt(NOW, data, load_settings().shop_phone_number),
                clock=FixedClock(NOW),
            )
        )
        conversation = Conversation(session, data, business_service, request.node.name)
        session.on("metrics_collected", conversation.record_metrics)
        opened.append((conversation, model))
        return conversation

    yield open_call

    report = request.node.stash.get(OUTCOME_KEY, "unknown")
    for conversation, model in opened:
        _report(
            conversation,
            report,
            {"groq_key_failovers": rate_limits.failovers - failovers_before},
        )
        await conversation.session.aclose()
        await model.aclose()


OUTCOME_KEY = pytest.StashKey[str]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):  # type: ignore[no-untyped-def]
    report = yield
    if report.when == "call":
        item.stash[OUTCOME_KEY] = report.outcome
    return report
