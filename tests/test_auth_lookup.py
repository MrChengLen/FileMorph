# SPDX-License-Identifier: AGPL-3.0-or-later
"""Account lookup and password checks in the auth routes.

* An address names one account whatever its case: the database refuses a
  second live account in another case, and register, sign-in and "forgot
  password" find the account in any case. Mail goes to the spelling stored.
* The reset email is sent after the response.
* Sign-in checks the password against a dummy hash when no account matches.
* bcrypt runs in a worker thread, not on the event loop, and reads the first
  72 bytes of a password.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import bcrypt
import pytest
from fastapi import BackgroundTasks
from sqlalchemy import literal, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.api.routes import auth as auth_route
from app.core import email as email_mod
from app.core.auth import DUMMY_PASSWORD_HASH, hash_password, verify_password
from app.core.tokens import create_password_reset_token, password_hash_version
from app.db.accounts import live_user_by_email
from app.db.email_case import email_key, fold_email
from app.db.models import User
from tests.support.db import TestSession, cloud_db, insert_deleted_user
from tests.support.email_case import FOLDED_ADDRESSES

_db = cloud_db()
# Made at import, before the fixture makes bcrypt cheap: a real cost-12 hash
# (test_the_dummy_hash_is_a_valid_cost_12_bcrypt_hash compares the two).
_PASSWORD_HASH = hash_password("correct-password")


@pytest.fixture
def sent_mail(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


def _add_users(*emails: str) -> list[User]:
    async def _insert():
        users = [User(email=e, password_hash=_PASSWORD_HASH, preferred_lang="en") for e in emails]
        async with TestSession() as session:
            session.add_all(users)
            await session.commit()
        return users

    return asyncio.run(_insert())


def _forgot(client, email: str):
    return client.post("/api/v1/auth/forgot-password", json={"email": email})


def _where_called(real, calls: list[str]):
    """Wrap ``real`` to record whether it ran on the event loop's thread."""

    def wrapper(*args):
        try:
            asyncio.get_running_loop()
            calls.append("event loop")
        except RuntimeError:
            calls.append("worker thread")
        return real(*args)

    return wrapper


# ── Forgot password ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("entered", ["%@example.com", "_eal@example.com"])
def test_forgot_password_needs_the_whole_address(client, sent_mail, entered):
    _add_users("real@example.com")
    res = _forgot(client, entered)
    assert res.status_code == 200
    assert res.json() == auth_route._ENUMERATION_SAFE_RESPONSE
    sent_mail.assert_not_awaited()


@pytest.mark.parametrize("entered", ["mixed.case@example.com", "MIXED.CASE@EXAMPLE.COM"])
def test_forgot_password_ignores_case(client, sent_mail, entered):
    _add_users("Mixed.Case@example.com")
    assert _forgot(client, entered).status_code == 200
    assert sent_mail.await_args.kwargs["to"] == "Mixed.Case@example.com"


def test_forgot_password_matches_a_non_ascii_address_as_stored(client, sent_mail):
    """Only A–Z fold, on both sides: ``Ä`` stays as it is, so Python's
    ``lower()`` on the address entered alone would miss this account."""
    _add_users("\u00c4rger@example.com")
    assert _forgot(client, "\u00c4rger@example.com").status_code == 200
    sent_mail.assert_awaited_once()


# ── One account per address, in any case ────────────────────────────────────


def test_a_second_live_account_in_another_case_is_refused():
    _add_users("Twin@example.com")
    with pytest.raises(IntegrityError):
        _add_users("twin@example.com")


@pytest.mark.parametrize(("address", "folded"), FOLDED_ADDRESSES)
def test_only_a_to_z_fold_in_python_and_in_the_database(address, folded):
    """``fold_email`` keys the sign-in budget, ``email_key`` the lookup and the
    index: they fold alike. tests/test_audit_postgres.py holds PostgreSQL to
    the same."""

    async def _in_the_database() -> str:
        async with TestSession() as s:
            return (await s.execute(select(email_key(literal(address))))).scalar_one()

    assert fold_email(address) == folded
    assert asyncio.run(_in_the_database()) == folded


def test_postgresql_compares_under_the_c_collation():
    """Both sides of the lookup fold under ``COLLATE "C"`` on PostgreSQL, so
    only A–Z fold whatever the database's locale (checked without one)."""
    sql = str(live_user_by_email("a@example.com").compile(dialect=postgresql.dialect()))
    assert 'lower(users.email COLLATE "C") = lower(' in sql, sql
    assert sql.count('COLLATE "C"') == 2, sql


def test_a_deleted_account_leaves_its_address_free_in_any_case():
    """A deleted account kept for the tax records holds no address, whatever
    the case of the new one."""
    asyncio.run(insert_deleted_user("Kept@example.com"))
    _add_users("kept@example.com")


def test_register_refuses_the_address_in_another_case(client, sent_mail):
    body = {"email": "Anna.Berg@example.com", "password": "a-new-password"}
    assert client.post("/api/v1/auth/register", json=body).status_code == 201
    again = {"email": "anna.berg@EXAMPLE.com", "password": "another-password"}
    res = client.post("/api/v1/auth/register", json=again)
    assert res.status_code == 409
    assert res.json()["detail"] == "Email already registered."


@pytest.mark.parametrize("entered", ["mixed.case@example.com", "MIXED.CASE@EXAMPLE.COM"])
def test_sign_in_finds_the_account_in_any_case(client, entered):
    (user,) = _add_users("Mixed.Case@example.com")
    res = client.post("/api/v1/auth/login", json={"email": entered, "password": "correct-password"})
    assert res.status_code == 200, res.text
    me = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
    )
    assert me.json()["email"] == user.email


def test_the_reset_mail_is_sent_after_the_response(sent_mail):
    _add_users("real@example.com")

    async def _call():
        tasks = BackgroundTasks()
        request = Request(
            {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
        )
        body = auth_route.ForgotPasswordRequest(email="real@example.com")
        async with TestSession() as db:
            answer = await auth_route.forgot_password.__wrapped__(
                request=request, body=body, background_tasks=tasks, db=db
            )
        assert answer == auth_route._ENUMERATION_SAFE_RESPONSE
        sent_mail.assert_not_awaited()  # nothing was sent while answering
        await tasks()
        sent_mail.assert_awaited_once()
        assert sent_mail.await_args.kwargs["to"] == "real@example.com"

    asyncio.run(_call())


# ── Sign-in ──────────────────────────────────────────────────────────────────


def test_sign_in_without_an_account_checks_the_dummy_hash(client, monkeypatch):
    checked: list[str] = []

    def _verify(password, password_hash):
        checked.append(password_hash)
        return False

    monkeypatch.setattr(auth_route, "verify_password", _verify)
    _add_users("real@example.com")
    for email in ("nobody@example.com", "real@example.com"):
        res = client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password"})
        assert res.status_code == 401
        assert res.json()["detail"] == "Invalid email or password."
    assert checked == [DUMMY_PASSWORD_HASH, _PASSWORD_HASH]


def test_the_dummy_hash_is_a_valid_cost_12_bcrypt_hash():
    assert DUMMY_PASSWORD_HASH[:7] == _PASSWORD_HASH[:7] == "$2b$12$"
    # bcrypt itself, not verify_password: that one turns a malformed hash into False.
    assert bcrypt.checkpw(b"correct-password", DUMMY_PASSWORD_HASH.encode()) is False


# ── bcrypt off the event loop ────────────────────────────────────────────────


def test_sign_in_checks_the_password_in_a_worker_thread(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(auth_route, "verify_password", _where_called(verify_password, calls))
    _add_users("real@example.com")
    res = client.post(
        "/api/v1/auth/login", json={"email": "real@example.com", "password": "correct-password"}
    )
    assert res.status_code == 200
    assert calls == ["worker thread"]


def test_register_hashes_the_password_in_a_worker_thread(client, sent_mail, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(auth_route, "hash_password", _where_called(hash_password, calls))
    res = client.post(
        "/api/v1/auth/register", json={"email": "new@example.com", "password": "a-new-password"}
    )
    assert res.status_code == 201
    assert calls == ["worker thread"]


def test_reset_hashes_the_password_in_a_worker_thread(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(auth_route, "hash_password", _where_called(hash_password, calls))
    (user,) = _add_users("real@example.com")
    token = create_password_reset_token(str(user.id), password_hash_version(user.password_hash))
    res = client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "a-new-password"}
    )
    assert res.status_code == 200
    assert calls == ["worker thread"]


def test_long_passwords_register_and_sign_in(client, sent_mail):
    password = "\u00e4" * 60  # 120 bytes in UTF-8
    res = client.post(
        "/api/v1/auth/register", json={"email": "long@example.com", "password": password}
    )
    assert res.status_code == 201, res.text
    res = client.post(
        "/api/v1/auth/login", json={"email": "long@example.com", "password": password}
    )
    assert res.status_code == 200, res.text


def test_a_hash_of_the_first_72_bytes_verifies_the_whole_password():
    # The hash bcrypt 4 stored for a long password: it only ever read 72 bytes.
    password = "x" * 100
    old_hash = bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(rounds=4)).decode()
    assert verify_password(password, old_hash) is True
    assert verify_password("x" * 71, old_hash) is False
