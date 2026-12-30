# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SQLAlchemy async engine and session factory.
Requires DATABASE_URL env var (postgresql+asyncpg://user:pass@host/db).
When DATABASE_URL is not set, the database layer is disabled (Community Edition mode).
"""

from __future__ import annotations

import os
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

DATABASE_URL = os.getenv("DATABASE_URL")
_SIDE_POOL_SIZE = 5


# pool_pre_ping: re-check a pooled connection before handing it out, so stale
# connections (killed by Postgres idle-timeout, network blip, failover) don't
# surface as mid-request errors.
# pool_recycle: force-close and replace any pooled connection older than 1 h,
# which keeps us ahead of Postgres/Hetzner cloud idle-kill timers.
# hide_parameters: a database error's text omits the statement's values —
# an email address or a password hash would otherwise reach the error log.
def _create_engine(**pool_limits: int) -> AsyncEngine | None:
    if not DATABASE_URL:
        return None
    return create_async_engine(
        DATABASE_URL,
        echo=False,
        pool_pre_ping=True,
        pool_recycle=3600,
        hide_parameters=True,
        **pool_limits,
    )


def _create_side_engine() -> AsyncEngine | None:
    if engine is None or isinstance(engine.pool, StaticPool):
        return engine  # an in-memory SQLite database exists only on its one connection
    return _create_engine(pool_size=_SIDE_POOL_SIZE, max_overflow=0)


engine = _create_engine()
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False) if engine else None

# Audit entries and usage counters are written beside a request, in a session of
# their own, while the request may still hold its connection. With one pool for
# both, enough requests at once would take every connection and then each wait
# for a second one. Code that uses this pool must not wait for the other.
_side_engine = _create_side_engine()
SideSessionLocal = (
    async_sessionmaker(_side_engine, expire_on_commit=False) if _side_engine else None
)


class Base(DeclarativeBase):
    pass


def accounts_enabled() -> bool:
    """Whether this instance has user accounts. They live in the database, so a
    Community Edition instance (no ``DATABASE_URL``) has none: signing up
    (POST /api/v1/auth/register) answers 503 there, and no message may send a
    caller to it."""
    return AsyncSessionLocal is not None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency. Yields None if database is not configured."""
    if AsyncSessionLocal is None:
        yield None  # type: ignore[misc]
        return
    async with AsyncSessionLocal() as session:
        yield session
