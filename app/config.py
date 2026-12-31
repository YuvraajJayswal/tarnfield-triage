"""Application configuration loaded strictly from environment variables."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load local env files without overriding real environment variables.
load_dotenv(BASE_DIR / ".env.local", override=False)
load_dotenv(BASE_DIR / ".env", override=False)


def normalize_database_url(url: str) -> str:
    """Ensure SQLAlchemy uses the psycopg3 dialect (`postgresql+psycopg://`).

    Per CORRECTIONS.md #5, convert any `postgresql://` or `postgres://` URL.
    """
    cleaned = url.strip()
    if cleaned.startswith("postgresql+psycopg://"):
        return cleaned
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    return cleaned


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    database_url_unpooled: str
    gemini_api_key: str
    gemini_model: str
    daily_llm_call_limit: int
    email_enabled: bool
    neon_auth_base_url: str
    neon_auth_jwks_url: str
    app_session_secret: str
    cron_token: str
    app_base_url: str
    open_file_cap: int = 8
    max_file_bytes: int = 10 * 1024 * 1024
    max_submission_bytes: int = 25 * 1024 * 1024
    max_files_per_submission: int = 10
    cookie_secure: bool = False

    @property
    def sqlalchemy_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError("DATABASE_URL is not set.")
        return normalize_database_url(self.database_url)

    @property
    def sqlalchemy_migration_url(self) -> str:
        raw = self.database_url_unpooled or self.database_url
        if not raw:
            raise RuntimeError("DATABASE_URL_UNPOOLED / DATABASE_URL is not set.")
        return normalize_database_url(raw)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    app_base_url = os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")
    cookie_secure = _parse_bool(
        os.getenv("COOKIE_SECURE"),
        default=app_base_url.startswith("https://"),
    )
    return Settings(
        database_url=os.getenv("DATABASE_URL", ""),
        database_url_unpooled=os.getenv("DATABASE_URL_UNPOOLED", ""),
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        daily_llm_call_limit=int(os.getenv("DAILY_LLM_CALL_LIMIT", "500")),
        # Real SMTP sending is off in v1 (CORRECTIONS.md #1); outbox only.
        email_enabled=_parse_bool(os.getenv("EMAIL_ENABLED"), default=False),
        neon_auth_base_url=os.getenv("NEON_AUTH_BASE_URL", "").rstrip("/"),
        neon_auth_jwks_url=os.getenv("NEON_AUTH_JWKS_URL", ""),
        app_session_secret=os.getenv("APP_SESSION_SECRET", ""),
        cron_token=os.getenv("CRON_TOKEN", ""),
        app_base_url=app_base_url,
        open_file_cap=8,
        cookie_secure=cookie_secure,
    )
