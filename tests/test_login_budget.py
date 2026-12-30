# SPDX-License-Identifier: AGPL-3.0-or-later
"""The budget of failed sign-ins per email address (``app/core/login_budget.py``).

Ten sign-ins with one address in the 15 minutes from the first, however many
IP addresses they come from; a successful sign-in and a password reset start
the count afresh. Rate limiting is off in the suite (``RATELIMIT_ENABLED=0``
in tests/conftest.py); the tests below turn it on for themselves and send
each attempt from another IPv6 /48 network, so that only the address budget
can refuse it.
"""

import asyncio
import logging
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from limits.storage import MemoryStorage
from limits.storage import memory as limits_memory

from app.core import audit as audit_module
from app.core.auth import hash_password
from app.core.login_budget import login_attempt_key
from app.core.rate_limit import limiter
from app.core.tokens import (
    create_access_token,
    create_password_reset_token,
    password_hash_version,
)
from app.db.models import TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db
from tests.support.email_case import FOLDED_ADDRESSES
from tests.support.passkey_device import PasskeyDevice, add, ask_to_add, sign_in

PER_WINDOW = 10  # mirrors _LOGIN_BUDGET in app/core/login_budget.py
_MINUTE = 60
_LOGIN = "/api/v1/auth/login"
_RESET = "/api/v1/auth/reset-password"
_PASSWORD = "login-budget-password-1"
_WRONG_PASSWORD = "not-the-password-1"
_WRONG = {"detail": "Invalid email or password."}
_BUDGET_SPENT = {
    "detail": "Too many failed sign-ins with this email address. "
    "Please try again in 15 minutes, or reset your password."
}
_real_time = time.time

_db = cloud_db(audit_module)


@pytest.fixture
def rate_limiter_enabled() -> Iterator[None]:
    """The limiter on, with fresh storage, for one test; off again afterwards."""
    limiter.enabled = True
    limiter.reset()
    try:
        yield
    finally:
        limiter.enabled = False


class _ShiftedClock:
    """Stands in for the ``time`` module of limits' memory storage, running
    ``offset`` seconds ahead; everything but ``time()`` is the real module's."""

    def __init__(self) -> None:
        self.offset = 0.0

    def time(self) -> float:
        return _real_time() + self.offset

    def __getattr__(self, name: str) -> object:
        return getattr(time, name)


@pytest.fixture
def limiter_clock(monkeypatch) -> _ShiftedClock:
    """Moves the limiter's clock forward without waiting."""
    clock = _ShiftedClock()
    monkeypatch.setattr(limits_memory, "time", clock)
    return clock


def _from_new_network(n: int, url: str, body: dict[str, str]) -> Response:
    """One request from the n-th /48 network of the IPv6 documentation range.
    No ``with``: the app is already started by the ``client`` fixture each
    test asks for."""
    other_network = TestClient(app, client=(f"2001:db8:{n + 1:x}::1", 50000))
    try:
        return other_network.post(url, json=body)
    finally:
        other_network.close()


def _login(n: int, email: str, password: str) -> Response:
    return _from_new_network(n, _LOGIN, {"email": email, "password": password})


async def _insert_user(email: str) -> User:
    async with TestSession() as s:
        user = User(email=email, password_hash=hash_password(_PASSWORD), tier=TierEnum.free)
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


def _new_address(label: str) -> str:
    return f"login-{label}-{uuid4().hex[:12]}@example.com"


# ── The budget ────────────────────────────────────────────────────────────────


def test_failed_sign_ins_are_refused_past_the_budget_alike_for_any_address(
    client, rate_limiter_enabled
):
    """Ten wrong passwords for an account, each from another network: the
    eleventh attempt gets a 429 without Retry-After, even with the right
    password. An address without an account gets the very same answers, so
    they never tell whether it has one. Another account is not affected."""
    user = asyncio.run(_insert_user(_new_address("known")))
    unknown = _new_address("unknown")
    answers = {}
    for email in (user.email, unknown):
        attempts = [_login(n, email, _WRONG_PASSWORD) for n in range(PER_WINDOW)]
        attempts.append(_login(PER_WINDOW, email, _PASSWORD))
        assert "retry-after" not in attempts[-1].headers
        answers[email] = [(res.status_code, res.json()) for res in attempts]
    assert answers[user.email] == [(401, _WRONG)] * PER_WINDOW + [(429, _BUDGET_SPENT)]
    assert answers[unknown] == answers[user.email]

    other = asyncio.run(_insert_user(_new_address("other")))
    assert _login(PER_WINDOW + 1, other.email, _PASSWORD).status_code == 200


def test_the_block_ends_15_minutes_after_the_first_attempt(
    client, rate_limiter_enabled, limiter_clock
):
    """One wrong password, nine more ten minutes later: the right one is
    refused until the first attempt is 15 minutes old, attempts while blocked
    do not extend that, and it signs in right after."""
    user = asyncio.run(_insert_user(_new_address("window")))
    assert _login(0, user.email, _WRONG_PASSWORD).status_code == 401
    limiter_clock.offset += 10 * _MINUTE
    for n in range(1, PER_WINDOW):
        assert _login(n, user.email, _WRONG_PASSWORD).status_code == 401

    limiter_clock.offset += 4 * _MINUTE
    for n in range(PER_WINDOW, PER_WINDOW + 3):
        assert _login(n, user.email, _PASSWORD).status_code == 429

    limiter_clock.offset += 1.5 * _MINUTE
    assert _login(PER_WINDOW + 3, user.email, _PASSWORD).status_code == 200


def test_a_successful_sign_in_starts_the_count_afresh(client, rate_limiter_enabled):
    """Nine wrong passwords, then the right one: the owner has the full ten
    attempts again, not one."""
    user = asyncio.run(_insert_user(_new_address("success")))
    for n in range(PER_WINDOW - 1):
        assert _login(n, user.email, _WRONG_PASSWORD).status_code == 401
    assert _login(PER_WINDOW - 1, user.email, _PASSWORD).status_code == 200

    for n in range(PER_WINDOW, 2 * PER_WINDOW):
        assert _login(n, user.email, _WRONG_PASSWORD).status_code == 401
    assert _login(2 * PER_WINDOW, user.email, _PASSWORD).status_code == 429


def test_a_passkey_signs_in_past_the_budget(client, rate_limiter_enabled):
    """Someone else's wrong passwords hold up the owner's password, not the
    owner's passkey, which nobody can guess. Signing in with it does not start
    the count afresh: it proves nothing about the password."""
    user = asyncio.run(_insert_user(_new_address("passkey")))
    token = create_access_token(str(user.id), phv=password_hash_version(user.password_hash))
    headers = {"Authorization": f"Bearer {token}"}
    device = PasskeyDevice()
    asked = ask_to_add(client, headers, _PASSWORD).json()
    assert add(client, headers, asked, device).status_code == 201

    for n in range(PER_WINDOW):
        assert _login(n, user.email, _WRONG_PASSWORD).status_code == 401
    assert _login(PER_WINDOW, user.email, _PASSWORD).status_code == 429
    assert sign_in(client, device).status_code == 200
    assert _login(PER_WINDOW + 1, user.email, _PASSWORD).status_code == 429


def test_every_case_of_the_address_counts_toward_one_budget(client, rate_limiter_enabled):
    """The sign-in finds the account whatever the case of its address, so its
    attempts count together, or each spelling would bring ten more guesses.
    A successful sign-in in one case starts the count afresh for all."""
    user = asyncio.run(_insert_user(_new_address("case")))
    local, domain = user.email.split("@")
    spellings = [user.email.upper(), f"{local.capitalize()}@{domain}", user.email]
    for n in range(PER_WINDOW - 1):
        assert _login(n, spellings[n % 3], _WRONG_PASSWORD).status_code == 401
    assert _login(PER_WINDOW - 1, local.title() + "@" + domain, _PASSWORD).status_code == 200

    for n in range(PER_WINDOW, 2 * PER_WINDOW):
        assert _login(n, spellings[n % 3], _WRONG_PASSWORD).status_code == 401
    assert _login(2 * PER_WINDOW, user.email, _PASSWORD).status_code == 429


def test_the_budget_folds_only_a_to_z(client, rate_limiter_enabled):
    """The key folds the address as the lookup does: A–Z alone. ``ÄRGER-…``
    and ``ärger-…`` are two addresses, so ``ÄRGER-…`` neither finds the
    account nor spends its budget. Python's ``lower()`` would have spent it."""
    user = asyncio.run(_insert_user(f"\u00e4rger-{uuid4().hex[:12]}@example.com"))
    other = "\u00c4RGER" + user.email[len("\u00e4rger") :]
    for n in range(PER_WINDOW):
        assert _login(n, other, _PASSWORD).status_code == 401
    assert _login(PER_WINDOW, user.email, _PASSWORD).status_code == 200


def test_a_password_reset_lifts_the_block(client, rate_limiter_enabled):
    """Whoever holds the reset link reads the account's mail: the new
    password signs in at once, without waiting out the 15 minutes — also
    when the failed attempts spelled the address in another case."""
    user = asyncio.run(_insert_user(_new_address("reset").capitalize()))
    for n in range(PER_WINDOW):
        assert _login(n, user.email.upper(), _WRONG_PASSWORD).status_code == 401
    assert _login(PER_WINDOW, user.email, _PASSWORD).status_code == 429

    token = create_password_reset_token(str(user.id), password_hash_version(user.password_hash))
    new_password = "login-budget-password-2"
    body = {"token": token, "new_password": new_password}
    res = _from_new_network(PER_WINDOW + 1, _RESET, body)
    assert res.status_code == 200, res.text
    assert _login(PER_WINDOW + 2, user.email, new_password).status_code == 200


def test_the_budget_keeps_no_address_and_logs_nothing(client, rate_limiter_enabled, caplog):
    """The budget is counted under the HMAC: no stored key names the address,
    and neither it nor a client address reaches the log, not even past the
    budget."""
    caplog.set_level(logging.INFO)
    email = asyncio.run(_insert_user(_new_address("keys"))).email
    for n in range(PER_WINDOW + 1):
        _login(n, email, _WRONG_PASSWORD)
    assert isinstance(limiter._storage, MemoryStorage), "reads memory storage's keys"
    keys = list(limiter._storage.storage)
    assert any(login_attempt_key(email) in key for key in keys), keys
    local = email.split("@")[0]
    assert not any(local in key.lower() for key in keys), keys
    assert local not in caplog.text.lower(), "an address reached the log"
    assert "2001:db8" not in caplog.text.lower(), "a client address reached the log"


def test_the_budget_is_off_while_the_limiter_is(client):
    """The suite's default (``RATELIMIT_ENABLED=0``): no budget either."""
    user = asyncio.run(_insert_user(_new_address("off")))
    wrong = {"email": user.email, "password": _WRONG_PASSWORD}
    for _ in range(PER_WINDOW + 1):
        assert client.post(_LOGIN, json=wrong).status_code == 401
    right = {"email": user.email, "password": _PASSWORD}
    assert client.post(_LOGIN, json=right).status_code == 200


# ── The key ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("address", "folded"), FOLDED_ADDRESSES)
def test_the_key_folds_the_address_itself(address, folded):
    """The key folds A–Z itself, as the lookup does, and no other letter:
    an address passed unfolded counts toward the one budget of its
    account, and ``Ärger`` keeps a count apart from ``ärger``."""
    assert login_attempt_key(address) == login_attempt_key(folded)
    if folded != folded.lower():
        assert login_attempt_key(folded) != login_attempt_key(folded.lower())


@pytest.mark.parametrize(
    "other",
    [
        "anna.berg+news@example.com",
        "annaberg@example.com",
        "anna.berg@example.org",
    ],
)
def test_every_other_address_has_a_count_of_its_own(other):
    """Only A–Z are folded, by the key itself (above). Unlike for the email
    budget, a ``+tag``, a dot or another domain is another account to the
    sign-in, with a count of its own."""
    assert login_attempt_key(other) != login_attempt_key("anna.berg@example.com")
