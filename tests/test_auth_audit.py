# SPDX-License-Identifier: AGPL-3.0-or-later
"""NEU-B.3 (slice a): auth events land in the audit chain.

ISO/IEC 27001:2022 A.8.5 ("Secure authentication") and A.5.16
("Identity management") expect successful and
failed authentication events to leave a tamper-evident trail.
NEU-B.1 shipped the chain itself; this slice wires four routes —
``/auth/register``, ``/auth/login``, ``/auth/forgot-password``,
``/auth/reset-password`` — into that chain. A refused confirmation on
``DELETE /auth/account`` is a failed authentication too.

These tests drive the routes through ``TestClient`` and inspect
the resulting ``audit_events`` rows, on the shared Cloud test database
(``cloud_db``, tests/support/db.py). ``cloud_db(audit_module)`` also
points ``app.core.audit.AsyncSessionLocal`` there, so ``record_event``'s
self-owned session uses the test database. Without that the helper
would early-return (no DATABASE_URL → no audit-log).

Properties verified
-------------------
1. Successful registration writes a single ``auth.register.success``
   row, with ``actor_user_id`` set to the new user's id.
2. A duplicate-email registration writes ``auth.register.duplicate``
   naming the existing account in ``actor_user_id``, with nothing
   derived from the email in the payload.
3. Successful login writes ``auth.login.success``.
4. Wrong-password login writes ``auth.login.failure`` naming the
   account; an unknown or inactive email leaves ``actor_user_id``
   empty. Neither records anything derived from the email, and both
   answer the client identically.
5. ``/auth/forgot-password`` writes ``auth.password_reset.requested``
   on the match path *and* the no-match path. The match path
   sets ``actor_user_id``; the no-match path leaves it null.
6. ``/auth/reset-password`` (happy path) writes
   ``auth.password_reset.completed`` with the user's id.
7. A refused confirmation of an account deletion writes
   ``auth.account_deletion.failure`` naming the account and nothing that was
   entered. A ``409`` (the only admin) or a ``422`` (a wrong word) records
   nothing.
8. The chain remains intact after the auth events — verifiable via
   ``audit.verify_chain``.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from httpx import Response
from sqlalchemy import select

from app.core import audit as audit_module
from app.core import email as email_mod
from app.core.audit import verify_chain
from app.core.auth import hash_password
from app.core.tokens import create_access_token, password_hash_version
from app.db.models import AuditEvent, RoleEnum, TierEnum, User

from tests.support.db import TestSession, cloud_db


_db = cloud_db(audit_module)


# ── Helpers ─────────────────────────────────────────────────────────────────


def _events_by_type(event_type: str) -> list[AuditEvent]:
    async def _q():
        async with TestSession() as s:
            res = await s.execute(
                select(AuditEvent)
                .where(AuditEvent.event_type == event_type)
                .order_by(AuditEvent.id.asc())
            )
            return list(res.scalars().all())

    return asyncio.run(_q())


def _all_events() -> list[AuditEvent]:
    async def _q():
        async with TestSession() as s:
            res = await s.execute(select(AuditEvent).order_by(AuditEvent.id.asc()))
            return list(res.scalars().all())

    return asyncio.run(_q())


async def _insert_user(
    *,
    email: str,
    password: str = "initial-password",
    is_active: bool = True,
    role: RoleEnum = RoleEnum.user,
) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password(password),
            tier=TierEnum.free,
            is_active=is_active,
            role=role,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


# ── 1. /register success ────────────────────────────────────────────────────


def test_register_success_writes_audit_event(client):
    res = client.post(
        "/api/v1/auth/register",
        json={"email": "fresh@example.com", "password": "abcdefghi"},
    )
    assert res.status_code == 201, res.text

    rows = _events_by_type("auth.register.success")
    assert len(rows) == 1
    assert rows[0].actor_user_id is not None
    # Email plaintext must not appear in the payload.
    assert "fresh@example.com" not in rows[0].payload_json


# ── 2. /register duplicate ──────────────────────────────────────────────────


def test_register_duplicate_names_the_existing_account(client):
    existing = asyncio.run(_insert_user(email="taken@example.com"))

    res = client.post(
        "/api/v1/auth/register",
        json={"email": "taken@example.com", "password": "abcdefghi"},
    )
    assert res.status_code == 409

    rows = _events_by_type("auth.register.duplicate")
    assert len(rows) == 1
    assert str(rows[0].actor_user_id) == str(existing.id)
    assert json.loads(rows[0].payload_json) == {}


# ── 3. /login success ──────────────────────────────────────────────────────


def test_login_success_writes_audit_event(client):
    user = asyncio.run(_insert_user(email="login@example.com", password="pw-correct-1"))

    res = client.post(
        "/api/v1/auth/login",
        json={"email": "login@example.com", "password": "pw-correct-1"},
    )
    assert res.status_code == 200, res.text

    rows = _events_by_type("auth.login.success")
    assert len(rows) == 1
    assert str(rows[0].actor_user_id) == str(user.id)


# ── 4. /login failure ──────────────────────────────────────────────────────


def test_login_failure_names_the_account_not_the_email(client):
    """Brute force against an account stays visible per account. The id
    sits outside the hash, so deleting the account clears it."""
    user = asyncio.run(_insert_user(email="login@example.com", password="pw-correct-1"))

    res = client.post(
        "/api/v1/auth/login",
        json={"email": "login@example.com", "password": "wrong-password"},
    )
    assert res.status_code == 401

    rows = _events_by_type("auth.login.failure")
    assert len(rows) == 1
    assert str(rows[0].actor_user_id) == str(user.id)
    assert json.loads(rows[0].payload_json) == {}


def test_login_failure_for_unknown_email_records_no_identifier(client):
    """No user in the DB at all: the attempt is recorded, but nothing
    about an address that belongs to no account."""
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "anything"},
    )
    assert res.status_code == 401

    rows = _events_by_type("auth.login.failure")
    assert len(rows) == 1
    assert rows[0].actor_user_id is None
    assert json.loads(rows[0].payload_json) == {}


def test_login_failure_for_inactive_account_records_no_actor(client):
    """Login only matches active accounts, and the event names only an
    account the route itself matched: no extra lookup."""
    asyncio.run(_insert_user(email="off@example.com", password="pw-correct-1", is_active=False))

    res = client.post(
        "/api/v1/auth/login",
        json={"email": "off@example.com", "password": "pw-correct-1"},
    )
    assert res.status_code == 401

    rows = _events_by_type("auth.login.failure")
    assert len(rows) == 1
    assert rows[0].actor_user_id is None


def test_wrong_password_and_unknown_email_answer_identically(client):
    """Naming the account in the audit log must not change what the
    client sees."""
    asyncio.run(_insert_user(email="login@example.com", password="pw-correct-1"))

    wrong = client.post(
        "/api/v1/auth/login",
        json={"email": "login@example.com", "password": "wrong-password"},
    )
    unknown = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "wrong-password"},
    )
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())


# ── 5. /forgot-password — match + no-match both record ─────────────────────


def test_forgot_password_match_writes_event_with_user_id(client, monkeypatch):
    monkeypatch.setattr(email_mod, "send_email", AsyncMock())

    user = asyncio.run(_insert_user(email="real@example.com"))

    res = client.post("/api/v1/auth/forgot-password", json={"email": "real@example.com"})
    assert res.status_code == 200

    rows = _events_by_type("auth.password_reset.requested")
    assert len(rows) == 1
    assert str(rows[0].actor_user_id) == str(user.id)
    assert json.loads(rows[0].payload_json) == {}


def test_forgot_password_no_match_writes_event_without_user_id(client, monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)

    res = client.post("/api/v1/auth/forgot-password", json={"email": "nobody@example.com"})
    assert res.status_code == 200
    mock.assert_not_awaited()

    rows = _events_by_type("auth.password_reset.requested")
    assert len(rows) == 1
    assert rows[0].actor_user_id is None
    assert json.loads(rows[0].payload_json) == {}


# ── 6. /reset-password — completed event ───────────────────────────────────


def test_reset_password_completion_writes_event(client, monkeypatch):
    """End-to-end: forgot → reset → login. Audit chain has the
    completed event with the user's id."""
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)

    user = asyncio.run(_insert_user(email="u@example.com", password="old-pw-123"))

    client.post("/api/v1/auth/forgot-password", json={"email": "u@example.com"})
    text_body = mock.await_args.kwargs["text"]
    token = text_body[text_body.find("token=") + len("token=") :].split()[0].strip()

    res = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "brand-new-pw-456"},
    )
    assert res.status_code == 200

    rows = _events_by_type("auth.password_reset.completed")
    assert len(rows) == 1
    assert str(rows[0].actor_user_id) == str(user.id)


# ── 7. DELETE /account: a refused confirmation ──────────────────────────────


def _delete_account(client, user: User, **entered: str) -> Response:
    """Ask to delete ``user``'s account, signed in as them; ``entered``
    replaces what belongs in a field."""
    token = create_access_token(
        str(user.id), phv=password_hash_version(user.password_hash), role=user.role.value
    )
    right = {
        "password": "initial-password",
        "confirm_email": user.email,
        "confirm_word": "DELETE",
    }
    return client.request(
        "DELETE",
        "/api/v1/auth/account",
        json=right | entered,
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.mark.parametrize(
    "entered",
    [{"password": "wrong-password"}, {"confirm_email": "other@example.com"}],
    ids=["password", "address"],
)
def test_refused_deletion_names_the_account_and_nothing_entered(client, entered):
    """Each refused confirmation is on record, linked to the account like a
    failed sign-in; the entry says neither what was entered nor which field
    was wrong."""
    user = asyncio.run(_insert_user(email="leaving@example.com"))

    for _ in range(2):
        assert _delete_account(client, user, **entered).status_code == 400

    rows = _all_events()
    assert [row.event_type for row in rows] == ["auth.account_deletion.failure"] * 2
    for row in rows:
        assert str(row.actor_user_id) == str(user.id)
        assert json.loads(row.payload_json) == {}


def test_a_deletion_refused_for_another_reason_records_nothing(client):
    """The only admin (``409``) and a wrong word (``422``) are not refused for
    the password or the address: no failed confirmation."""
    admin = asyncio.run(_insert_user(email="admin@example.com", role=RoleEnum.admin))
    assert _delete_account(client, admin, password="wrong-password").status_code == 409
    user = asyncio.run(_insert_user(email="leaving@example.com"))
    assert _delete_account(client, user, confirm_word="delete").status_code == 422

    assert _all_events() == []


def test_a_confirmed_deletion_records_no_failure(client, monkeypatch):
    monkeypatch.setattr(email_mod, "send_email", AsyncMock())
    user = asyncio.run(_insert_user(email="leaving@example.com"))
    assert _delete_account(client, user).status_code == 204

    assert [row.event_type for row in _all_events()] == [
        "auth.account_deletion.requested",
        "auth.account_deletion.completed",
    ]


# ── 8. Chain integrity after auth events ────────────────────────────────────


def test_chain_remains_intact_after_auth_events(client):
    """Multi-event smoke test: a register, a login, a failed login.
    verify_chain must walk all three rows without flagging."""
    client.post(
        "/api/v1/auth/register",
        json={"email": "chain@example.com", "password": "abcdefghi"},
    )
    client.post(
        "/api/v1/auth/login",
        json={"email": "chain@example.com", "password": "abcdefghi"},
    )
    client.post(
        "/api/v1/auth/login",
        json={"email": "chain@example.com", "password": "wrong"},
    )

    rows = _all_events()
    assert len(rows) >= 3

    async def _verify():
        async with TestSession() as s:
            return await verify_chain(s)

    assert asyncio.run(_verify()) is None
