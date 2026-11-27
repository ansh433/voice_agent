"""Tests for authenticated caller state and deterministic greetings."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from agent.prompts import build_prompt, greeting_for
from agent.session import resolve_customer_id
from agent.state import SessionData
from domain import Branch, OpeningHours, PreferredLanguage, ServiceType

pytestmark = pytest.mark.unit


def _session_data(language: PreferredLanguage) -> SessionData:
    return SessionData(
        customer_id="cus_hidden",
        first_name="Aarav",
        preferred_language=language,
        services=(
            ServiceType(
                service_id="svc_001",
                name="Cleaning Service",
                duration_minutes=60,
                description="Inspection",
                base_price="999.00",
            ),
        ),
        branch=Branch(
            branch_id="bra_001",
            name="MotorMitra Andheri East",
            locality="Andheri East",
            city="Mumbai",
            opening_hours=(OpeningHours(weekday=0, opens_at="08:00", closes_at="20:00"),),
            supported_service_ids=("svc_001",),
        ),
    )


def test_resolve_customer_id_prefers_dispatch_metadata() -> None:
    ctx = SimpleNamespace(
        job=SimpleNamespace(metadata='{"customer_id":"cus_001"}'),
        is_fake_job=lambda: False,
    )

    assert resolve_customer_id(ctx) == "cus_001"


def test_resolve_customer_id_uses_console_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_CUSTOMER_ID", "cus_console")
    ctx = SimpleNamespace(
        job=SimpleNamespace(metadata=""),
        room=SimpleNamespace(name="fake-room"),
        is_fake_job=lambda: True,
    )

    assert resolve_customer_id(ctx) == "cus_console"


def test_resolve_customer_id_uses_environment_for_livekit_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEV_CUSTOMER_ID", "cus_livekit_console")
    ctx = SimpleNamespace(
        job=SimpleNamespace(metadata=""),
        room=SimpleNamespace(name="console-e87fba19"),
        is_fake_job=lambda: False,
    )

    assert resolve_customer_id(ctx) == "cus_livekit_console"


def test_resolve_customer_id_requires_metadata_outside_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEV_CUSTOMER_ID", raising=False)
    ctx = SimpleNamespace(
        job=SimpleNamespace(metadata=""),
        room=SimpleNamespace(name="production-room"),
        is_fake_job=lambda: False,
    )

    with pytest.raises(RuntimeError, match="customer identity"):
        resolve_customer_id(ctx)


def test_greeting_template_selection() -> None:
    assert greeting_for(_session_data(PreferredLanguage.ENGLISH)).startswith("Hello Aarav!")
    assert greeting_for(_session_data(PreferredLanguage.HINGLISH)).startswith("Namaste Aarav!")


def test_prompt_contains_local_date_and_name_without_customer_id() -> None:
    prompt = build_prompt(
        datetime(2026, 11, 12, 9, 30),
        _session_data(PreferredLanguage.ENGLISH),
        "+91 22 5550 1234",
    )

    assert "Today: Thursday 12 November 2026" in prompt
    assert "Caller first name: Aarav" in prompt
    assert "MH01AA0001" not in prompt
    assert "cus_hidden" not in prompt
    assert "Monday 8 AM to 8 PM" in prompt
    assert "+91 22 5550 1234" in prompt
    assert "Cleaning Service" in prompt


def test_prompt_calendar_lists_two_weeks_with_weekdays_from_code() -> None:
    prompt = build_prompt(
        datetime(2026, 12, 5, 20, 0),
        _session_data(PreferredLanguage.HINGLISH),
        "+91 22 5550 1234",
    )

    assert "- today (aaj): Saturday 5 December = 2026-12-05" in prompt
    assert "- tomorrow (kal): Sunday 6 December = 2026-12-06" in prompt
    assert "- day after tomorrow (parso): Monday 7 December = 2026-12-07" in prompt
    assert "- Wednesday 9 December = 2026-12-09" in prompt
    assert "- Friday 18 December = 2026-12-18" in prompt
    assert "2026-12-19" not in prompt
