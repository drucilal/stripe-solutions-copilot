import pytest

from copilot.config import ConfigError, load_settings

VALID = {
    "STRIPE_SECRET_KEY": "sk_test_123",
    "ANTHROPIC_API_KEY": "key",
    "DATABASE_URL": "postgresql://copilot:copilot@localhost:5432/copilot",
}


def test_loads_valid_settings():
    settings = load_settings(VALID)
    assert settings.stripe_secret_key == "sk_test_123"


def test_reports_missing_variables():
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        load_settings({**VALID, "ANTHROPIC_API_KEY": ""})


def test_rejects_live_stripe_key():
    with pytest.raises(ConfigError, match="test-mode"):
        load_settings({**VALID, "STRIPE_SECRET_KEY": "sk_live_123"})


def test_accepts_restricted_test_key():
    assert load_settings({**VALID, "STRIPE_SECRET_KEY": "rk_test_123"})
