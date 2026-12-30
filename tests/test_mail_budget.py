# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily budget of account emails per recipient address
(``app/core/mail_budget.py``).

Registering (the sign-up link, or the note to the owner of a taken address),
a new verification email and forgot-password share 10 emails a day per
address, however the address is spelled and from whichever IP the requests
come. Rate limiting is off in the suite (``RATELIMIT_ENABLED=0`` in
tests/conftest.py); the tests below turn it on for themselves, as
tests/test_rate_limit_routes.py does, and send each request from a new IP so
that only the address budget can refuse it.
"""

import asyncio
import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from limits.storage import MemoryStorage
from limits.storage import memory as limits_memory
from sqlalchemy import func, select

from app.core import audit as audit_module
from app.core import email as email_mod
from app.core.auth import hash_password
from app.core.mail_budget import mail_recipient_key
from app.core.rate_limit import limiter
from app.core.tokens import create_access_token, password_hash_version
from app.db.models import TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db
from tests.support.passkey_device import PasskeyDevice, add, ask_to_add

PER_DAY = 10  # mirrors _MAIL_BUDGET in app/core/mail_budget.py
_PASSWORD = "budget-test-password-1"
_REGISTER = "/api/v1/auth/register"
_FORGOT = "/api/v1/auth/forgot-password"
_RESEND = "/api/v1/auth/resend-verification"
_BUDGET_SPENT = {"detail": "Too many emails to this address today. Please try again tomorrow."}
_HOUR = 60 * 60
_DAY = 24 * _HOUR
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


@pytest.fixture
def mail_sent(monkeypatch, email_on) -> AsyncMock:
    """A server with SMTP whose mails are captured: none leaves the process."""
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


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


def _from_new_ip(n: int, method: str, url: str, **kwargs) -> Response:
    """One request from the n-th address of a test range. No ``with``: the
    app is already started by the ``client`` fixture each test asks for."""
    other_ip = TestClient(app, client=(f"203.0.113.{n + 1}", 50000))
    try:
        return other_ip.request(method, url, **kwargs)
    finally:
        other_ip.close()


def _register(n: int, email: str) -> Response:
    """Ask for a sign-up link: the answer is 202 whatever happens next."""
    return _from_new_ip(n, "POST", _REGISTER, json={"email": email})


def _register_at_once(n: int, email: str) -> Response:
    """Register where no mail goes out: the account is made at once."""
    return _from_new_ip(n, "POST", _REGISTER, json={"email": email, "password": _PASSWORD})


def _forgot(n: int, email: str) -> Response:
    return _from_new_ip(n, "POST", _FORGOT, json={"email": email})


async def _insert_user(email: str, verified: bool = False, active: bool = True) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password(_PASSWORD),
            tier=TierEnum.free,
            is_active=active,
            email_verified_at=datetime.now(UTC) if verified else None,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


def _accounts_for(email: str) -> int:
    async def _count() -> int:
        async with TestSession() as s:
            result = await s.execute(select(func.count(User.id)).where(User.email == email))
            return int(result.scalar_one())

    return asyncio.run(_count())


def _bearer_headers(user: User) -> dict[str, str]:
    token = create_access_token(
        str(user.id), phv=password_hash_version(user.password_hash), role=user.role.value
    )
    return {"Authorization": f"Bearer {token}"}


def _new_address(label: str) -> str:
    return f"budget-{label}-{uuid4().hex[:12]}@example.com"


# ── The three routes share one budget per address ────────────────────────────


def test_register_sends_no_link_past_the_address_budget(
    client, rate_limiter_enabled, mail_sent, caplog
):
    """Ten sign-up links for one inbox, each asked for from a new IP and
    spelled another way, go out. The eleventh spelling gets the very same
    answer, no mail and so no account; another address is not affected."""
    caplog.set_level(logging.INFO)
    local = _new_address("reg").split("@")[0]
    spellings = [
        f"{local}@example.com",
        f"{local.upper()}+0@Example.com",
        *[f"{local}+{i}@example.com" for i in range(1, PER_DAY - 1)],
        f"{local.capitalize()}+over@example.com",
    ]
    answers = [_register(n, email) for n, email in enumerate(spellings)]
    assert [res.status_code for res in answers] == [202] * (PER_DAY + 1)
    assert len({res.text for res in answers}) == 1, "the answer must not change"
    assert mail_sent.await_count == PER_DAY
    assert local not in caplog.text.lower(), "an address reached the log"

    assert _register(PER_DAY + 1, _new_address("reg-other")).status_code == 202
    assert mail_sent.await_count == PER_DAY + 1


def test_notes_to_the_owner_of_an_address_count_toward_its_budget(
    client, rate_limiter_enabled, mail_sent
):
    """Registering a taken address again and again: its owner gets ten notes
    that day, then nothing, and the answer never changes. No reset link goes
    out after that either."""
    user = asyncio.run(_insert_user(_new_address("owner")))
    answers = [_register(n, user.email) for n in range(PER_DAY + 1)]
    assert [res.status_code for res in answers] == [202] * (PER_DAY + 1)
    assert len({res.text for res in answers}) == 1, "the answer must not change"
    assert mail_sent.await_count == PER_DAY

    assert _forgot(PER_DAY + 1, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY
    assert _accounts_for(user.email) == 1


def test_without_mail_register_stops_at_the_address_budget(client, rate_limiter_enabled, caplog):
    """Where no mail goes out the account is made at once, and registering
    still counts: ten accounts for one inbox in a day, each from a new IP and
    spelled another way. The eleventh spelling gets a 429 without
    Retry-After and no account; another address is not affected. (Upper and
    lower case alone would not make another account.)"""
    caplog.set_level(logging.INFO)
    local = _new_address("reg-at-once").split("@")[0]
    spellings = [f"{local}@example.com", f"{local.upper()}+0@Example.com"] + [
        f"{local}+{i}@example.com" for i in range(1, PER_DAY - 1)
    ]
    for n, email in enumerate(spellings):
        res = _register_at_once(n, email)
        assert res.status_code == 201, f"{email}: {res.text}"

    over = f"{local.capitalize()}+over@example.com"
    res = _register_at_once(PER_DAY, over)
    assert res.status_code == 429, res.text
    assert "retry-after" not in res.headers
    assert res.json() == _BUDGET_SPENT
    assert _accounts_for(over) == 0
    assert local not in caplog.text.lower(), "an address reached the log"

    res = _register_at_once(PER_DAY + 1, _new_address("reg-other"))
    assert res.status_code == 201, res.text


def test_forgot_password_sends_no_email_past_the_budget(client, rate_limiter_enabled, mail_sent):
    """Ten reset links to one account go out; the eleventh request gets the
    very same answer, and no email. Another account is not affected."""
    user = asyncio.run(_insert_user(_new_address("reset")))
    answers = [_forgot(n, user.email) for n in range(PER_DAY + 1)]
    assert [res.status_code for res in answers] == [200] * (PER_DAY + 1)
    assert len({res.text for res in answers}) == 1, "the answer must not change"
    assert mail_sent.await_count == PER_DAY

    other = asyncio.run(_insert_user(_new_address("reset-other")))
    assert _forgot(PER_DAY + 1, other.email).status_code == 200
    assert mail_sent.await_count == PER_DAY + 1


def test_resend_verification_is_refused_once_the_budget_is_spent(
    client, rate_limiter_enabled, mail_sent
):
    """After ten reset emails to the address, a new verification email for
    it is refused with a 429, and none goes out."""
    user = asyncio.run(_insert_user(_new_address("resend")))
    for n in range(PER_DAY):
        assert _forgot(n, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY

    res = client.post(_RESEND, headers=_bearer_headers(user))
    assert res.status_code == 429, res.text
    assert mail_sent.await_count == PER_DAY


def test_deletion_is_confirmed_past_the_budget_but_not_followed_by_a_new_account(
    client, rate_limiter_enabled, mail_sent
):
    """The deletion confirmation goes out even past the budget; the address
    cannot then start over with a new account the same day: no sign-up link
    goes out."""
    user = asyncio.run(_insert_user(_new_address("delete")))
    for n in range(PER_DAY):
        assert _forgot(n, user.email).status_code == 200

    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        headers=_bearer_headers(user),
        json={"password": _PASSWORD, "confirm_email": user.email, "confirm_word": "DELETE"},
    )
    assert res.status_code == 204, res.text
    assert mail_sent.await_count == PER_DAY + 1
    assert mail_sent.await_args.kwargs["to"] == user.email

    assert _register(PER_DAY, user.email).status_code == 202
    assert mail_sent.await_count == PER_DAY + 1
    assert _accounts_for(user.email) == 0


def test_the_deletion_confirmation_does_not_count(client, rate_limiter_enabled, mail_sent):
    """Nine reset emails, then the deletion confirmation: a sign-up link for
    the address still goes out as the tenth counted email, and only the next
    one is held back."""
    user = asyncio.run(_insert_user(_new_address("delete-free")))
    for n in range(PER_DAY - 1):
        assert _forgot(n, user.email).status_code == 200

    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        headers=_bearer_headers(user),
        json={"password": _PASSWORD, "confirm_email": user.email, "confirm_word": "DELETE"},
    )
    assert res.status_code == 204, res.text
    assert _register(PER_DAY, user.email).status_code == 202
    assert mail_sent.await_count == PER_DAY + 1  # nine resets, the confirmation, the link

    local, domain = user.email.split("@")
    assert _register(PER_DAY + 1, f"{local}+again@{domain}").status_code == 202
    assert mail_sent.await_count == PER_DAY + 1


def test_the_note_about_a_new_passkey_goes_out_past_the_budget_and_does_not_count(
    client, rate_limiter_enabled, mail_sent
):
    """Whoever spends an address's budget must not keep its owner from hearing
    that a passkey was added; nor does hearing it cost them a reset link."""
    user = asyncio.run(_insert_user(_new_address("passkey")))
    headers = _bearer_headers(user)
    for sent_before, resets in ((0, PER_DAY - 1), (PER_DAY, 1)):
        assert mail_sent.await_count == sent_before
        for n in range(resets):
            assert _forgot(sent_before + n, user.email).status_code == 200
        asked = ask_to_add(client, headers, _PASSWORD).json()
        assert add(client, headers, asked, PasskeyDevice()).status_code == 201
        assert "passkey" in mail_sent.await_args.kwargs["subject"].lower()
    assert mail_sent.await_count == PER_DAY + 2  # ten resets, two notes
    assert _forgot(PER_DAY + 1, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY + 2


def test_new_verification_emails_count_toward_the_budget(client, rate_limiter_enabled, mail_sent):
    """Five accounts for one inbox, registered before mail was set up: a new
    verification email for each and five reset links make ten emails, and a
    sign-up link for the inbox is then not sent."""
    local = _new_address("resend-spends").split("@")[0]
    users = [asyncio.run(_insert_user(f"{local}+{i}@example.com")) for i in range(PER_DAY // 2)]
    for user in users:
        res = client.post(_RESEND, headers=_bearer_headers(user))
        assert res.status_code == 200, res.text
    for n in range(PER_DAY // 2):
        assert _forgot(n, users[0].email).status_code == 200
    assert mail_sent.await_count == PER_DAY

    assert _register(PER_DAY, f"{local}@example.com").status_code == 202
    assert mail_sent.await_count == PER_DAY


def test_requests_with_nothing_to_send_do_not_count(client, rate_limiter_enabled, mail_sent):
    """Resets for an address without an account, and registrations of the
    address of a deactivated account, send nothing and spend nothing: the
    inbox still gets ten emails."""
    email = _new_address("nothing")
    local, domain = email.split("@")
    deactivated = f"{local}+off@{domain}"
    asyncio.run(_insert_user(deactivated, active=False))
    for n in range(PER_DAY):
        assert _forgot(n, email).status_code == 200
        assert _register(PER_DAY + n, deactivated).status_code == 202
    assert mail_sent.await_count == 0

    for n in range(2 * PER_DAY, 3 * PER_DAY):
        assert _register(n, f"{local}+{n}@{domain}").status_code == 202
    assert mail_sent.await_count == PER_DAY

    assert _register(3 * PER_DAY, email).status_code == 202
    assert mail_sent.await_count == PER_DAY


def test_a_new_verification_email_for_a_confirmed_address_does_not_count(
    client, rate_limiter_enabled, mail_sent
):
    """Asking for a new verification email when the address is confirmed
    already sends nothing, so all ten reset links still go out."""
    user = asyncio.run(_insert_user(_new_address("confirmed"), verified=True))
    for _ in range(3):  # the route's own limit: 3 a minute
        res = client.post(_RESEND, headers=_bearer_headers(user))
        assert res.status_code == 200, res.text
        assert res.json()["email_verified"] is True
    for n in range(PER_DAY):
        assert _forgot(n, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY


def test_the_budget_lasts_24_hours_from_the_first_email(
    client, rate_limiter_enabled, mail_sent, limiter_clock
):
    """One email, nine more an hour later: the address gets the next one a
    minute after the first is 24 hours old, not a minute before."""
    user = asyncio.run(_insert_user(_new_address("window")))
    assert _forgot(0, user.email).status_code == 200
    limiter_clock.offset += _HOUR
    for n in range(1, PER_DAY):
        assert _forgot(n, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY

    limiter_clock.offset += _DAY - _HOUR - 60
    assert _forgot(PER_DAY, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY

    limiter_clock.offset += 2 * 60
    assert _forgot(PER_DAY + 1, user.email).status_code == 200
    assert mail_sent.await_count == PER_DAY + 1


def test_the_budget_is_off_while_the_limiter_is(client, mail_sent):
    """The suite's default (``RATELIMIT_ENABLED=0``): no budget either."""
    local = _new_address("off").split("@")[0]
    for i in range(PER_DAY + 1):
        res = client.post(_REGISTER, json={"email": f"{local}+{i}@example.com"})
        assert res.status_code == 202, f"registration {i + 1}: {res.text}"
    assert mail_sent.await_count == PER_DAY + 1


# ── The key ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "spelling",
    [
        "Anna.Berg@Example.com",
        "ANNA.BERG@EXAMPLE.COM",
        "anna.berg+news@example.com",
        " anna.berg@example.com ",
    ],
)
def test_spellings_of_one_inbox_share_a_key(spelling):
    assert mail_recipient_key(spelling) == mail_recipient_key("anna.berg@example.com")


def test_gmail_dots_and_alias_share_a_key():
    assert mail_recipient_key("A.n.n.a+x@googlemail.com") == mail_recipient_key("anna@gmail.com")


@pytest.mark.parametrize(
    "other", ["annaberg@example.com", "anna.berg@example.org", "anna.bergen@example.com"]
)
def test_other_addresses_get_other_keys(other):
    assert mail_recipient_key(other) != mail_recipient_key("anna.berg@example.com")


def test_the_limiter_storage_holds_no_address(client, rate_limiter_enabled, mail_sent):
    """The budget is counted under the HMAC, and no stored key names the address."""
    email = _new_address("keys")
    assert _register(0, email).status_code == 202
    assert isinstance(limiter._storage, MemoryStorage), "reads memory storage's keys"
    keys = list(limiter._storage.storage)
    assert any(mail_recipient_key(email) in key for key in keys), keys
    assert not any(email.split("@")[0] in key.lower() for key in keys), keys
