"""Small text filters for spoken agent replies, and the agent base that applies them."""

from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator

from livekit import rtc
from livekit.agents import Agent, ModelSettings

# Sentences that are the model planning to itself, not talking to the caller. Kept narrow:
# a caller-facing reply can start with "Let's", but never refers to "the user".
_LEAK_SENTENCE = re.compile(
    r"^\s*(?:we need to|we should|the user|the caller|user (?:says|wants|asks)|"
    r"now (?:we|i) (?:need|should|must)|need to (?:call|check|respond|answer)|"
    r"let's (?:call|check|respond|answer|craft)|oops\b|apologies\b|sorry,? the assistant)",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?।\n]")
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
# An unclosed "(" stops hiding text after this many characters and gives it back.
MAX_PARENTHETICAL_CHARS = 120


def clean_tts_text(text: str) -> str:
    """Replace spacing and punctuation characters that sound odd in TTS."""
    translated = text.translate(str.maketrans({"\u202f": " ", "\u00a0": " ", "\u2011": "-"}))
    return re.sub(r"[ \t]{2,}", " ", translated.translate(_INVISIBLE))


def strip_reasoning_leaks(text: str) -> str:
    """Drop a sentence that is the model's own planning rather than speech."""
    return "" if _LEAK_SENTENCE.match(text) else text


async def clean_tts_stream(chunks: AsyncIterable[str]) -> AsyncIterator[str]:
    """Clean streamed model text sentence by sentence, keeping the spaces between them."""
    buffer = ""
    hidden = ""  # text inside an open parenthesis
    depth = 0
    emitted = False
    needs_space = False  # dropped text used to separate two kept sentences

    def finish(sentence: str) -> str | None:
        nonlocal emitted, needs_space
        cleaned = clean_tts_text(strip_reasoning_leaks(sentence))
        if not cleaned.strip():
            needs_space = needs_space or bool(sentence)
            return None
        if not emitted:
            cleaned = cleaned.lstrip()
        elif needs_space and not cleaned[0].isspace():
            cleaned = " " + cleaned
        emitted, needs_space = True, False
        return cleaned

    async for chunk in chunks:
        for character in chunk:
            if character == "(":
                depth += 1
                hidden += character
            elif depth:
                hidden += character
                if character == ")":
                    depth -= 1
                    if not depth:
                        hidden = ""
                        needs_space = True
                elif len(hidden) > MAX_PARENTHETICAL_CHARS:
                    buffer += hidden[1:]
                    hidden, depth = "", 0
            else:
                buffer += character
        while (match := _SENTENCE_END.search(buffer)) is not None:
            sentence, buffer = buffer[: match.end()], buffer[match.end() :]
            if (cleaned := finish(sentence)) is not None:
                yield cleaned

    # An unclosed parenthesis at the end gives its text back rather than swallowing it.
    if (cleaned := finish(buffer + hidden[1:])) is not None:
        yield cleaned


class CleanSpeechAgent(Agent):
    """An agent whose streamed text is cleaned before it is sent to speech synthesis."""

    async def tts_node(
        self,
        text: AsyncIterable[str],
        model_settings: ModelSettings,
    ) -> AsyncIterator[rtc.AudioFrame]:
        async for frame in Agent.default.tts_node(self, clean_tts_stream(text), model_settings):
            yield frame
