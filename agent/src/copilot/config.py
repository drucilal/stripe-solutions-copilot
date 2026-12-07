"""Settings loaded from environment variables."""

import os
from dataclasses import dataclass


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    stripe_secret_key: str
    anthropic_api_key: str
    database_url: str


def load_settings(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ) if env is None else env

    missing = [
        name
        for name in ("STRIPE_SECRET_KEY", "ANTHROPIC_API_KEY", "DATABASE_URL")
        if not env.get(name)
    ]
    if missing:
        raise ConfigError(f"Missing environment variables: {', '.join(missing)}")

    stripe_key = env["STRIPE_SECRET_KEY"]
    # Refuse live keys outright: this project must only ever touch test mode.
    if not stripe_key.startswith(("sk_test_", "rk_test_")):
        raise ConfigError("STRIPE_SECRET_KEY must be a test-mode key (sk_test_ or rk_test_)")

    return Settings(
        stripe_secret_key=stripe_key,
        anthropic_api_key=env["ANTHROPIC_API_KEY"],
        database_url=env["DATABASE_URL"],
    )
