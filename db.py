from collections.abc import Generator
import os
from pathlib import Path

from dotenv import load_dotenv
from psycopg import Connection
from psycopg_pool import ConnectionPool

BASE_DIR = Path(__file__).resolve().parent

# Load local env files without overriding already-exported environment variables.
# Matches `neon deploy` output (.env.local, or .env if present).
load_dotenv(BASE_DIR / ".env.local", override=False)
load_dotenv(BASE_DIR / ".env", override=False)

_pool: ConnectionPool | None = None


def get_database_url() -> str:
    """Return the pooled DATABASE_URL for normal application queries."""
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Run `neon deploy` or `neon env pull` to populate .env.local."
        )
    return url


def get_unpooled_database_url() -> str:
    """Return the direct DATABASE_URL_UNPOOLED for migrations, DDL, and session-level ops."""
    url = os.getenv("DATABASE_URL_UNPOOLED")
    if not url:
        raise RuntimeError(
            "DATABASE_URL_UNPOOLED is not set. Run `neon deploy` or `neon env pull` to populate .env.local."
        )
    return url


def open_pool() -> ConnectionPool:
    """Initialize and return the shared pooled Postgres connection pool."""
    global _pool
    if _pool is not None:
        return _pool

    _pool = ConnectionPool(
        conninfo=get_database_url(),
        min_size=0,
        max_size=5,
        # PgBouncer transaction pooling does not support server-side prepared statements across clients.
        kwargs={"prepare_threshold": None},
        # Validate connections before handing them out (handles Neon scale-to-zero disconnects).
        check=ConnectionPool.check_connection,
        open=True,
    )
    return _pool


def close_pool() -> None:
    """Close the shared connection pool if open."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_pool() -> ConnectionPool:
    """Return the active connection pool, opening it lazily if needed."""
    if _pool is None:
        return open_pool()
    return _pool


def get_db() -> Generator[Connection, None, None]:
    """FastAPI dependency yielding a pooled Postgres connection."""
    with get_pool().connection() as conn:
        yield conn
