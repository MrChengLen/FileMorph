# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/promote_admin.py — the command that makes an account an admin.

Database: the shared Cloud test database (``cloud_db``, tests/support/db.py),
emptied before every test. The script opens its own session, so the fixture
points its ``AsyncSessionLocal`` at the test database.
"""

from __future__ import annotations

import asyncio
import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.auth import hash_password
from app.db.models import RoleEnum, User

from tests.support import db as test_db
from tests.support.db import TestSession, cloud_db, insert_deleted_user

# scripts/ isn't a package; load promote_admin.py directly.
_SPEC = importlib.util.spec_from_file_location(
    "promote_admin", Path(__file__).resolve().parent.parent / "scripts" / "promote_admin.py"
)
assert _SPEC and _SPEC.loader
promote_admin = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(promote_admin)

_db = cloud_db(promote_admin, override_get_db=False)


@pytest.fixture(autouse=True)
def _engine(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without DATABASE_URL the script stops before its query: the test
    # database's engine stands in for a configured one.
    monkeypatch.setattr(promote_admin, "engine", test_db.engine)


async def _insert_live_user(email: str) -> User:
    async with TestSession() as s:
        user = User(email=email, password_hash=hash_password("test-password"))
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


async def _roles(email: str) -> dict[uuid.UUID, RoleEnum]:
    async with TestSession() as s:
        rows = (await s.execute(select(User).where(User.email == email))).scalars().all()
        return {row.id: row.role for row in rows}


def test_a_deleted_account_is_not_promoted(capsys: pytest.CaptureFixture[str]) -> None:
    """A deleted account kept for the tax records is no account to promote:
    the script finds none and changes nothing."""
    gone = asyncio.run(insert_deleted_user("gone@example.com"))

    assert asyncio.run(promote_admin._promote("gone@example.com")) == 1
    assert "No user with email 'gone@example.com' found." in capsys.readouterr().err
    assert asyncio.run(_roles("gone@example.com")) == {gone.id: RoleEnum.user}


def test_the_live_account_is_promoted_beside_a_deleted_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Signing up again after a deletion leaves two rows with one address.
    The script promotes the live one instead of stopping at two."""
    gone = asyncio.run(insert_deleted_user("back@example.com"))
    live = asyncio.run(_insert_live_user("back@example.com"))

    assert asyncio.run(promote_admin._promote("back@example.com")) == 0
    assert "Promoted back@example.com: user → admin" in capsys.readouterr().out
    assert asyncio.run(_roles("back@example.com")) == {
        gone.id: RoleEnum.user,
        live.id: RoleEnum.admin,
    }


def test_the_account_is_found_in_any_case(capsys: pytest.CaptureFixture[str]) -> None:
    """The address in another case names the same account, and the output
    names it as registered; a deleted one beside it stays as it is."""
    gone = asyncio.run(insert_deleted_user("Back.Again@example.com"))
    live = asyncio.run(_insert_live_user("Back.Again@example.com"))

    assert asyncio.run(promote_admin._promote("back.again@EXAMPLE.com")) == 0
    assert "Promoted Back.Again@example.com: user → admin" in capsys.readouterr().out
    assert asyncio.run(_roles("Back.Again@example.com")) == {
        gone.id: RoleEnum.user,
        live.id: RoleEnum.admin,
    }
