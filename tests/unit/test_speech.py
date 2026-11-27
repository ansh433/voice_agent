"""Tests for spoken-text cleanup at the TTS boundary."""

from __future__ import annotations

import pytest

from agent.speech import clean_tts_stream, clean_tts_text, strip_reasoning_leaks

pytestmark = pytest.mark.unit


async def _spoken(chunks: list[str]) -> str:
    async def source():
        for chunk in chunks:
            yield chunk

    return "".join([item async for item in clean_tts_stream(source())])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A\u202fB\u00a0C\u2011D", "A B C-D"),
        ("Tyre S\u200b\u200bervice", "Tyre Service"),
        ("आज आपकी सर्विस बुक कर दूँ?", "आज आपकी सर्विस बुक कर दूँ?"),
    ],
)
def test_clean_tts_text(text: str, expected: str) -> None:
    assert clean_tts_text(text) == expected


@pytest.mark.parametrize(
    "sentence",
    [
        "We need to give proper final response confirming cancellation.",
        "The user wants a brake service.",
        "Let's call propose_booking.",
        "Oops! Apologies.",
    ],
)
def test_planning_sentences_are_dropped(sentence: str) -> None:
    assert strip_reasoning_leaks(sentence) == ""


@pytest.mark.parametrize(
    "sentence",
    ["Let's book it for 11 am.", "We have 10:30 free.", "Need anything else?"],
)
def test_caller_facing_sentences_are_kept(sentence: str) -> None:
    assert strip_reasoning_leaks(sentence) == sentence


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        # The space between sentences must survive, however the stream is chunked.
        (["Hello.", " ", "World?"], "Hello. World?"),
        (["Hello.", " Next fragment"], "Hello. Next fragment"),
        (
            ["Namaste Aarav! Main MotorMitra hoon. Aapki"],
            "Namaste Aarav! Main MotorMitra hoon. Aapki",
        ),
        (["6 baje taken hai. Dusra", " time?"], "6 baje taken hai. Dusra time?"),
        # Decimals are not sentence breaks to pad.
        (["Price is 999.50 rupees."], "Price is 999.50 rupees."),
        # Leading whitespace before the first word is dropped.
        (["  Hello."], "Hello."),
    ],
)
async def test_stream_keeps_sentence_separators(chunks: list[str], expected: str) -> None:
    assert await _spoken(chunks) == expected


async def test_stream_drops_planning_and_parentheticals_but_keeps_the_reply() -> None:
    spoken = await _spoken(
        ["We need to check", " slots. (chec", "king...) यह एक सामान्य वाक्य", " है।"]
    )

    assert spoken == "यह एक सामान्य वाक्य है।"


async def test_blank_line_flood_collapses_to_one_space() -> None:
    spoken = await _spoken(["Appointment done.\n\n\n\nAapki", " service ready hai."])

    assert spoken == "Appointment done. Aapki service ready hai."


async def test_unclosed_parenthesis_gives_its_text_back() -> None:
    spoken = await _spoken(["Choose a time (morning or evening works best for you"])

    assert spoken == "Choose a time morning or evening works best for you"


async def test_closed_parenthesis_is_removed_with_a_single_space() -> None:
    spoken = await _spoken(["Kal 4 baje (16:00) theek hai?"])

    assert spoken == "Kal 4 baje theek hai?"
