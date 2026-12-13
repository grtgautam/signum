"""NFR-05 and SEC-15: production refuses to start with example secrets or plain HTTP."""

import base64

import pytest

from app.settings import DEV_KEK_B64, DEV_SESSION_SECRET, Settings


def test_nfr_05_prod_refuses_example_secrets():
    settings = Settings(
        env="prod", app_base_url="https://pay.example.test", session_secret=DEV_SESSION_SECRET,
        platform_kek=base64.b64encode(b"b" * 32).decode(),
    )
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        settings.validate_for_env()


def test_nfr_05_prod_refuses_plain_http():
    settings = Settings(
        env="prod", app_base_url="http://pay.example.test",
        session_secret="a" * 40, platform_kek=base64.b64encode(b"b" * 32).decode(),
    )
    with pytest.raises(ValueError, match="https"):
        settings.validate_for_env()


def test_nfr_05_prod_accepts_real_values():
    settings = Settings(
        env="prod", app_base_url="https://pay.example.test",
        session_secret="a" * 40, platform_kek=base64.b64encode(b"b" * 32).decode(),
    )
    settings.validate_for_env()


def test_managed_postgres_url_is_rewritten_for_asyncpg():
    """Neon hands out libpq URLs; asyncpg rejects ?sslmode= and ?channel_binding=."""
    settings = Settings(database_url=(
        "postgresql+asyncpg://u:p@ep-x.eu-central-1.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    ))
    assert settings.database_url.endswith("?ssl=require")


def test_nfr_05_kek_must_be_32_bytes():
    settings = Settings(platform_kek=base64.b64encode(b"short").decode())
    with pytest.raises(ValueError, match="32 bytes"):
        settings.validate_for_env()
