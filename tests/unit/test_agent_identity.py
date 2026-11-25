"""Tests for authenticated caller state and deterministic greetings."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from agent.prompts import build_prompt, greeting_for
from agent.session import resolve_customer_id
from agent.state import SessionData
from domain import PreferredLanguage, ServiceType, Vehicle

pytestmark = pytest.mark.unit


def _session_data(language: PreferredLanguage) -> SessionData:
    return SessionData(
        customer_id="cus_hidden",
        first_name="Aarav",
        preferred_language=language,
        vehicles=(
            Vehicle(
                vehicle_id="veh_001",
                customer_id="cus_hidden",
                registration_number="MH01AA0001",
                make="Maruti Suzuki",
                model="Baleno",
                year=2021,
            ),
        ),
        services=(
            ServiceType(
                service_id="svc_001",
                name="General Inspection",
                duration_minutes=60,
                description="Inspection",
                base_price="999.00",
            ),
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
    ctx = SimpleNamespace(job=SimpleNamespace(metadata=""), is_fake_job=lambda: True)

    assert resolve_customer_id(ctx) == "cus_console"


def test_resolve_customer_id_requires_metadata_outside_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEV_CUSTOMER_ID", raising=False)
    ctx = SimpleNamespace(job=SimpleNamespace(metadata=""), is_fake_job=lambda: False)

    with pytest.raises(RuntimeError, match="customer identity"):
        resolve_customer_id(ctx)


def test_greeting_template_selection() -> None:
    assert greeting_for(_session_data(PreferredLanguage.ENGLISH)).startswith("Hello Aarav!")
    assert greeting_for(_session_data(PreferredLanguage.HINGLISH)).startswith("Namaste Aarav!")


def test_prompt_contains_local_date_and_name_without_customer_id() -> None:
    prompt = build_prompt(
        datetime(2026, 11, 12, 9, 30),
        _session_data(PreferredLanguage.ENGLISH),
    )

    assert "Today's date: 2026-11-12" in prompt
    assert "Caller first name: Aarav" in prompt
    assert "MH01AA0001" in prompt
    assert "cus_hidden" not in prompt
