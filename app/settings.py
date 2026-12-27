"""Configuration (section 5 of the build brief).

Environment only. The settings refuse to load in production unless the secrets
are real ones, which is NFR-05 and SEC-15.
"""

import base64
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# these four values are shipped in .env.example; production must not use them
DEV_SESSION_SECRET = "dev-only-session-secret-change-me-32bytes"
DEV_KEK_B64 = base64.b64encode(b"dev-only-kek-32-bytes-long!!!!!!").decode()
DEV_KEK_BYTES = b"dev-only-kek-32-bytes-long!!!!!!"
assert len(DEV_KEK_BYTES) == 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = Field(default="dev")
    app_base_url: str = "http://localhost:8000"
    database_url: str = "postgresql+asyncpg://qr:qr@127.0.0.1:55432/qrpay"
    test_database_url: str = "postgresql+asyncpg://qr:qr@127.0.0.1:55432/qrpay_test"
    session_secret: str = DEV_SESSION_SECRET
    platform_kek: str = DEV_KEK_B64

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _asyncpg_query(cls, value: str) -> str:
        """Accept the connection string a host hands out without edits.

        Neon and Render print ``postgresql://user:pass@host/db?sslmode=require``.
        SQLAlchemy needs the driver named, and asyncpg spells the TLS switch
        ``ssl``; both are fixed here, so a pasted URL works as it is.
        """
        if value.startswith("postgres://"):
            value = "postgresql://" + value[len("postgres://"):]
        if value.startswith("postgresql://"):
            value = "postgresql+asyncpg://" + value[len("postgresql://"):]
        if "+asyncpg:" not in value or "?" not in value:
            return value
        base, query = value.split("?", 1)
        kept = []
        for pair in query.split("&"):
            key, _, arg = pair.partition("=")
            if key == "sslmode":
                kept.append(f"ssl={arg}")
            elif key not in {"channel_binding"}:
                kept.append(pair)
        return f"{base}?{'&'.join(kept)}" if kept else base

    # Show the demo error screens at /verify?state=... . Off by default, so a
    # normal visitor never sees a made-up state.
    debug_states: bool = False

    # Emergency switch for kiosk context (FR-32, FR-33). On by default. When
    # FEATURE_KIOSK_CONTEXT=false, kiosks report context type "none", issue
    # does not require a value and any supplied value is discarded. Stored
    # kiosk settings and old payment snapshots are kept, so staff can still
    # configure context and history still shows it; turning the flag back on
    # restores the configured behaviour without re-entering anything.
    feature_kiosk_context: bool = True

    # Emergency switch for mandatory TOTP two-factor authentication
    # (FR-28). On by default, and it must stay on in normal use: every
    # real sign-in needs the password and a code, and a real account
    # that has not enrolled is forced through setup. Set
    # FEATURE_TOTP=false only as a documented emergency bypass, for
    # example if enrolment is broken and every operator would be
    # locked out: the code and setup steps are then skipped and new
    # enrolments and resets are refused, while stored secrets and
    # recovery codes are kept. Turning it back on restores the gate
    # as it was; accounts that never enrolled are forced through
    # setup at their next sign-in.
    feature_totp: bool = True

    qr_ttl_seconds: int = 90
    payment_session_ttl_seconds: int = 300
    login_max_failures: int = 5
    login_lock_minutes: int = 15
    invite_ttl_hours: int = 168

    @property
    def is_prod(self) -> bool:
        # True when ENV is prod or production.
        return self.env.lower() in {"prod", "production"}

    @property
    def kek(self) -> bytes:
        """Decode PLATFORM_KEK. 32 raw bytes, base64 in the environment."""
        raw = base64.b64decode(self.platform_kek)
        if len(raw) != 32:
            raise ValueError("PLATFORM_KEK must decode to 32 bytes")
        return raw

    def validate_for_env(self) -> None:
        """Refuse to start (SEC-15, NFR-05). Called by the app factory."""
        if len(self.session_secret) < 32:
            raise ValueError("SESSION_SECRET must be at least 32 characters")
        self.kek  # raises when the value is not 32 bytes of base64

        if not self.is_prod:
            return

        if self.session_secret == DEV_SESSION_SECRET:
            raise ValueError("SESSION_SECRET is still the example value")
        if self.kek == DEV_KEK_BYTES:
            raise ValueError("PLATFORM_KEK is still the example value")
        if not self.app_base_url.startswith("https://"):
            raise ValueError("APP_BASE_URL must be https:// in production")
        if self.qr_ttl_seconds > 300:
            raise ValueError("QR_TTL_SECONDS above 300 s makes the single-use rule meaningless")


@lru_cache
def get_settings() -> Settings:
    # One cached Settings instance per process.
    return Settings()
