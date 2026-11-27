from pathlib import Path

import pytest
from pydantic import ValidationError

from configuration import (
    VoicePipelineSettings,
    load_settings,
)

pytestmark = pytest.mark.unit


def test_load_settings_rejects_pool_min_above_max(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_JWT_SECRET", "app-jwt-secret-for-unit-tests-32-bytes")
    monkeypatch.setenv("DATABASE_POOL_MIN_SIZE", "5")
    monkeypatch.setenv("DATABASE_POOL_MAX_SIZE", "2")

    with pytest.raises(ValueError, match="MIN_SIZE cannot exceed"):
        load_settings()


def test_load_settings_accepts_equal_pool_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_JWT_SECRET", "app-jwt-secret-for-unit-tests-32-bytes")
    monkeypatch.setenv("DATABASE_POOL_MIN_SIZE", "3")
    monkeypatch.setenv("DATABASE_POOL_MAX_SIZE", "3")

    settings = load_settings()

    assert settings.database_pool_min_size == settings.database_pool_max_size == 3


def test_application_settings_require_a_jwt_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # keep the real .env out of reach
    monkeypatch.delenv("APP_JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        load_settings()


def test_voice_pipeline_defaults_are_the_frozen_stage_one_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for variable in (
        "DEEPGRAM_MODEL",
        "DEEPGRAM_LANGUAGE",
        "GROQ_MODEL",
        "SARVAM_TTS_MODEL",
        "SARVAM_TTS_SPEAKER",
        "SARVAM_TTS_LANGUAGE",
    ):
        monkeypatch.delenv(variable, raising=False)

    settings = VoicePipelineSettings(
        _env_file=None,
        deepgram_api_key="deepgram-test-key",
        groq_api_key="groq-test-key",
        sarvam_api_key="sarvam-test-key",
    )

    assert settings.deepgram_model == "nova-3"
    assert settings.deepgram_language == "multi"
    assert settings.groq_model == "openai/gpt-oss-20b"
    assert settings.sarvam_tts_model == "bulbul:v3"
    assert settings.sarvam_tts_speaker == "shubh"
    assert settings.sarvam_tts_language == "hi-IN"
    assert "groq-test-key" not in repr(settings)
    assert "sarvam-test-key" not in repr(settings)


def test_groq_api_keys_are_returned_in_failover_order() -> None:
    settings = VoicePipelineSettings(
        _env_file=None,
        deepgram_api_key="deepgram-test-key",
        groq_api_key="groq-test-key-1",
        groq_api_key_2="groq-test-key-2",
        groq_api_key_3=None,
        groq_api_key_4="groq-test-key-4",
        sarvam_api_key="sarvam-test-key",
    )

    assert settings.groq_api_keys == (
        "groq-test-key-1",
        "groq-test-key-2",
        "groq-test-key-4",
    )
