"""The confirmation step: a LiveKit AgentTask that holds one offer until the caller decides.

A propose tool that finds a free slot awaits ConfirmOffer. Code says the offer back, so the
caller agrees to the exact offer that gets saved, and every reply to the caller's words must
call one of the task's decision tools. Only confirm_offer
saves, and the main agent hears "done" only after the save, so it has no moment in which it
could say a change is done without one.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Coroutine
from dataclasses import replace
from datetime import date, time
from typing import Any

from livekit.agents import (
    NOT_GIVEN,
    Agent,
    AgentTask,
    FlushSentinel,
    ModelSettings,
    NotGivenOr,
    RunContext,
    ToolError,
    function_tool,
    llm,
)
from livekit.agents.utils import is_given

from .prompts import spoken_date, spoken_time
from .speech import CleanSpeechAgent
from .state import Offer, SaveOffer, SessionData

# Recent conversation the task sees, so it reads the caller's answer in context.
HISTORY_ITEMS = 6

OFFER_PHRASES = {
    "book": "Book {service} on {slot}.",
    "reschedule": "Move the caller's {service} appointment to {slot}.",
    "cancel": "Cancel the caller's {service} appointment on {slot}.",
}

INSTRUCTIONS_TEMPLATE = (
    "You are MotorMitra's AI voice assistant. Your replies are spoken aloud.\n"
    "You have offered the caller this, and nothing is saved yet:\n"
    "{offer}\n\n"
    "Decide from the caller's latest words and call exactly one tool:\n"
    "- They agree to exactly this (yes, haan, theek hai, kar do, go ahead): confirm_offer.\n"
    "- They want a different day, time, service or appointment, or a different action than "
    "the offer (moving or cancelling when it is a new booking, or the reverse): change_offer.\n"
    "- They say no or want to leave it as it is: decline_offer.\n"
    "- They ask something or are unclear: not_decided_yet, then answer in one short "
    "sentence and ask again whether to go ahead.\n\n"
    "Shop facts for questions: {prices}. Every service takes about one hour.\n"
    "Reply in the caller's language: English, Hindi or Hinglish. Keep replies to 25 words or "
    "fewer. Say dates and times the way people speak, like '{slot}'. Never say 24-hour times, "
    "numeric dates or the year. Never say it is done: that is said after saving."
)

# Fixed text, like the greeting: an LLM read-back on gpt-oss sometimes tried to call a tool even
# with none offered, and Groq then failed the whole reply.
READ_BACKS = {
    "en": {
        "book": "{service} is free on {slot}. Shall I book it?",
        "reschedule": "I can move your {service} to {slot}. Shall I go ahead?",
        "cancel": "Shall I cancel your {service} on {slot}?",
    },
    "hinglish": {
        "book": "{service}, {slot} free hai. Book kar doon?",
        "reschedule": "Aapki {service} {slot} par shift kar doon?",
        "cancel": "Aapki {slot} wali {service} cancel kar doon?",
    },
}


def offer_slot(offer: Offer) -> str:
    """Thursday 10 December, 11 AM: the offer's date and time as they are spoken."""
    day, at = date.fromisoformat(offer.date), time.fromisoformat(offer.time)
    return f"{spoken_date(day)}, {spoken_time(at)}"


def read_back(offer: Offer, data: SessionData) -> str:
    """The question the caller answers, built from the same offer that gets saved."""
    style = "en" if data.preferred_language.value == "en" else "hinglish"
    return READ_BACKS[style][offer.action].format(
        service=offer.service_name,
        slot=offer_slot(offer),
    )


def confirmation_instructions(offer: Offer, data: SessionData) -> str:
    """Instructions for one offer: the decision tools and the facts a caller may ask about."""
    slot = offer_slot(offer)
    prices = ", ".join(f"{item.name} {item.base_price:.0f} rupees" for item in data.services)
    return INSTRUCTIONS_TEMPLATE.format(
        offer=OFFER_PHRASES[offer.action].format(service=offer.service_name, slot=slot),
        prices=prices or "unavailable",
        slot=slot,
    )


def decision_settings(model_settings: ModelSettings) -> ModelSettings:
    """Require a tool call in a reply to the caller's words.

    LiveKit leaves tool_choice unset only for a reply to a caller turn. A reply after a tool
    result passes "auto", so it stays free to speak.
    """
    if is_given(model_settings.tool_choice):
        return model_settings
    return replace(model_settings, tool_choice="required")


class ConfirmOffer(CleanSpeechAgent, AgentTask[dict[str, object]]):
    """Reads one offer back; ends when the caller agrees, declines or asks for a change."""

    def __init__(
        self,
        offer: Offer,
        save: SaveOffer,
        data: SessionData,
        *,
        chat_ctx: NotGivenOr[llm.ChatContext] = NOT_GIVEN,
    ) -> None:
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            instructions=confirmation_instructions(offer, data),
            chat_ctx=chat_ctx,
        )
        self._offer = offer
        self._save = save
        self._data = data
        self.outcome: dict[str, object] | None = None

    async def on_enter(self) -> None:
        self.session.say(read_back(self._offer, self._data))  # pyright: ignore[reportUnknownMemberType]

    async def on_user_turn_completed(
        self,
        turn_ctx: llm.ChatContext,
        new_message: llm.ChatMessage,
    ) -> None:
        self._data.caller_spoke(new_message.text_content or "")
        await super().on_user_turn_completed(turn_ctx, new_message)

    def llm_node(
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> (
        AsyncIterable[llm.ChatChunk | str | FlushSentinel]
        | Coroutine[Any, Any, AsyncIterable[llm.ChatChunk | str | FlushSentinel]]
        | Coroutine[Any, Any, str]
        | Coroutine[Any, Any, llm.ChatChunk]
        | Coroutine[Any, Any, None]
    ):
        return Agent.default.llm_node(self, chat_ctx, tools, decision_settings(model_settings))

    @function_tool()
    async def confirm_offer(self) -> dict[str, object] | None:
        """Save the offer. Call only when the caller clearly agrees to it."""
        if self.done():
            return None
        if self._data.turn <= self._offer.made_at_turn:
            return {"status": "wait_for_caller", "next": "Ask the caller and wait for an answer."}
        outcome: dict[str, object]
        try:
            outcome = await self._save(self._offer, self._data.last_user_text)
        except ToolError as error:
            outcome = {"status": "not_saved", "reason": error.message}
        self._finish(outcome)
        return None

    @function_tool()
    async def change_offer(self, caller_wants: str) -> None:
        """The caller wants a different day, time, service or appointment instead.

        Args:
            caller_wants: What they asked for, in English, such as "same day at 12 PM".
        """
        self._finish(
            {
                "status": "caller_wants_change",
                "caller_wants": caller_wants,
                "next": "Nothing is saved. Check the new request with the matching propose tool.",
            }
        )

    @function_tool()
    async def decline_offer(self) -> None:
        """The caller said no or wants to leave things as they are."""
        self._finish(
            {
                "status": "declined",
                "next": "Nothing was saved or changed. Ask if they need anything else.",
            }
        )

    @function_tool()
    async def not_decided_yet(self) -> dict[str, object]:
        """The caller asked something or was unclear. Answer them, then ask again."""
        return {
            "offer_still_open": True,
            "next": "Answer in one short sentence, then ask again whether to go ahead.",
        }

    def _finish(self, outcome: dict[str, object]) -> None:
        if not self.done():
            self.outcome = outcome
            self.complete(outcome)


async def ask_caller_to_confirm(
    ctx: RunContext[SessionData],
    offer: Offer,
    save: SaveOffer,
) -> dict[str, object]:
    """Hand the conversation to ConfirmOffer and return what the caller decided."""
    history = ctx.session.current_agent.chat_ctx.copy(
        exclude_function_call=True,
        exclude_instructions=True,
    )
    return await ConfirmOffer(
        offer,
        save,
        ctx.userdata,
        chat_ctx=history.truncate(max_items=HISTORY_ITEMS),
    )
