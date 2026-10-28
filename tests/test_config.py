from datetime import date

import pytest
from pydantic import ValidationError

from analyst_auditor.config import Budgets, Settings


def offline(**overrides) -> Settings:
    """Settings without the developer's real .env, so tests are hermetic."""
    return Settings(_env_file=None, **overrides)


def test_loads_without_any_keys(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    settings = offline()
    assert settings.openrouter_api_key is None
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        settings.require_openrouter_key()


def test_feature_flags_override_from_env(monkeypatch):
    monkeypatch.setenv("FEATURES__QUOTE_LOCK", "false")
    monkeypatch.setenv("TOOL_MODE", "replay")
    settings = offline()
    assert settings.features.quote_lock is False
    assert settings.features.code_gate is True
    assert settings.tool_mode == "replay"


def test_v1_model_env_name_still_works(monkeypatch):
    monkeypatch.delenv("DEFAULT_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "some/model")
    assert offline().default_model == "some/model"


def test_invalid_tool_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("TOOL_MODE", "sometimes")
    with pytest.raises(ValidationError):
        offline()


def test_page_budget_cannot_start_above_ceiling():
    with pytest.raises(ValidationError, match="page_ceiling"):
        Budgets(initial_pages=20, page_ceiling=15)


def test_secrets_are_masked_when_dumped():
    settings = offline(openrouter_api_key="sk-or-very-secret")
    assert "very-secret" not in settings.model_dump_json()
    assert "very-secret" not in repr(settings)
    assert settings.require_openrouter_key() == "sk-or-very-secret"


def test_as_of_defaults_to_today_but_can_be_pinned():
    assert offline().effective_as_of == date.today()
    assert offline(as_of_date=date(2026, 1, 1)).effective_as_of == date(2026, 1, 1)


def test_langfuse_needs_flag_and_both_keys():
    assert not offline(langfuse_public_key="pk").langfuse_enabled
    assert not offline(features={"langfuse": True}, langfuse_public_key="pk").langfuse_enabled
    assert offline(
        features={"langfuse": True}, langfuse_public_key="pk", langfuse_secret_key="sk"
    ).langfuse_enabled
