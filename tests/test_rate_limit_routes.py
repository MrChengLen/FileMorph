# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route-level regression coverage for the slowapi rate limiter.

``app/core/rate_limit.py`` dropped the old ``default_limits=["60/minute"]``
because no ``SlowAPIMiddleware`` is installed — without it slowapi never
applies ``default_limits`` at all, so that "60/minute" was silently enforcing
nothing on every route. Limits now live entirely on explicit
``@limiter.limit(...)`` decorators, one per route, keyed by
``key_style="endpoint"`` so a path parameter (``/keys/{key_id}``) doesn't
split the budget across URLs.

The other half of this module: ``require_api_key`` is a FastAPI dependency,
and FastAPI resolves all dependencies for an endpoint *before* calling the
(slowapi-wrapped) endpoint itself — only then does the wrapper check its
route's limit. A request with a bad ``X-API-Key`` is rejected by the
dependency and never reaches a route's own limiter at all, so it would sail
through completely unthrottled if ``reject_failed_api_key`` didn't give
failed key attempts a budget of their own, counted per IP across every
endpoint that reads the header.

These tests pin the boundary of every one of those budgets, confirm the
``@limiter.exempt`` routes and the Prometheus escape hatch are deliberately
un-throttled rather than merely forgotten, and check that
docs/api-reference.md's table matches what the app actually enforces.

Most budgets are per client IP (``client_ip_key``, an IPv6 client per /64
network — section 9); sign-in, registration, a password reset request and the
contact and cancellation forms also count an IPv6 client per /48 network.
Twelve account-scoped routes (API keys, passkeys, billing, the email-language
setting, a new verification email) use ``key_func=account_or_ip`` instead, so
colleagues behind one office IP don't share a budget — a couple of tests below pin that
two different signed-in users on the same ``TestClient`` (same IP) do NOT
share one. Deleting the account counts per IP and per account on top (section
10). The new verification email and the two steps of adding a passkey also have
a daily cap; their tests move the limiter's clock instead of waiting a day, as
section 10 does for its hour.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from httpx import Response
from limits import RateLimitItem
from limits.storage import MemoryStorage
from limits.storage import memory as limits_memory
from sqlalchemy import select

from app.api.routes import auth as auth_module
from app.api.routes import billing as billing_module
from app.api.routes.keys import MAX_ACTIVE_KEYS
from app.core import audit as audit_module
from app.core import email as email_mod
from app.core import tokens as tokens_module
from app.core.auth import hash_password
from app.core.config import settings
from app.core.rate_limit import (
    account_or_ip,
    client_ip_key,
    client_site_key,
    limiter,
    not_ipv6_client,
)
from app.core.tokens import (
    create_access_token,
    create_refresh_token,
    create_signup_token,
    password_hash_version,
)
from app.db.models import ApiKey, AuditEvent, TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db

# Budgets under test (app/api/routes/{keys,billing,auth,passkeys}.py) — one source of
# truth for the parametrized test below and the routes that need dedicated
# setup (delete_key: pre-existing SQLite bug; checkout/portal: Stripe mocks +
# extra assertions). POST /api/v1/auth/refresh is `@limiter.exempt`, not
# budgeted at all — see the exempt-routes section instead.
N_PER_ROUTE = {
    "create_key": 10,  # POST /api/v1/keys (account)
    "list_keys": 120,  # GET /api/v1/keys (account)
    "delete_key": 30,  # DELETE /api/v1/keys/{key_id} (account)
    "checkout": 5,  # POST /api/v1/billing/checkout/{tier} (account)
    "portal": 5,  # POST /api/v1/billing/portal (account)
    "set_language": 10,  # PUT /api/v1/auth/account/language (account)
    "resend_verification": 3,  # POST /api/v1/auth/resend-verification (account)
    "list_passkeys": 120,  # GET /api/v1/auth/passkeys (account)
    "new_passkey_options": 5,  # POST /api/v1/auth/passkeys/options (account)
    "add_passkey": 10,  # POST /api/v1/auth/passkeys (account)
    "rename_passkey": 30,  # PATCH /api/v1/auth/passkeys/{passkey_id} (account)
    "remove_passkey": 30,  # DELETE /api/v1/auth/passkeys/{passkey_id} (account)
}
# Three of them also have a longer window.
RESEND_VERIFICATION_PER_DAY = 5
PASSKEYS_PER_DAY = 20  # new_passkey_options and add_passkey, each on its own


@pytest.fixture
def rate_limiter_enabled():
    """Flip the shared slowapi limiter ON for one test, fresh storage, always
    OFF again on teardown. A local copy of the identically-named fixture in
    tests/test_rate_limit.py, kept separate rather than imported across
    modules — duplicating ~10 lines beats a cross-module dependency between
    two files that otherwise evolve independently."""
    limiter.enabled = True
    if hasattr(limiter, "reset"):
        limiter.reset()
    elif hasattr(limiter, "_storage") and hasattr(limiter._storage, "reset"):
        limiter._storage.reset()
    try:
        yield
    finally:
        limiter.enabled = False


# ── Test database ────────────────────────────────────────────────────────────

_db = cloud_db(audit_module)


@pytest.fixture(scope="module", autouse=True)
def _install_overrides():
    original_secret = settings.stripe_secret_key
    original_pro = settings.stripe_pro_price_id
    original_biz = settings.stripe_business_price_id
    original_tier_to_price = dict(billing_module._TIER_TO_PRICE)
    settings.__dict__["stripe_secret_key"] = "sk_test_dummy"
    settings.__dict__["stripe_pro_price_id"] = "price_test_pro"
    settings.__dict__["stripe_business_price_id"] = "price_test_business"
    billing_module._TIER_TO_PRICE = {"pro": "price_test_pro", "business": "price_test_business"}
    yield
    settings.__dict__["stripe_secret_key"] = original_secret
    settings.__dict__["stripe_pro_price_id"] = original_pro
    settings.__dict__["stripe_business_price_id"] = original_biz
    billing_module._TIER_TO_PRICE = original_tier_to_price


# ── Small helpers ─────────────────────────────────────────────────────────────


async def _insert_user(
    *, email: str, password: str = "rl-test-password-1", stripe_customer_id: str | None = None
) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password(password),
            tier=TierEnum.free,
            stripe_customer_id=stripe_customer_id,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


def _bearer_headers(user: User) -> dict[str, str]:
    token = create_access_token(
        str(user.id), phv=password_hash_version(user.password_hash), role=user.role.value
    )
    return {"Authorization": f"Bearer {token}"}


async def _bulk_insert_keys(user_id, count: int, *, is_active: bool) -> None:
    """Insert `count` ApiKey rows directly — bypassing POST /keys (and its
    own 10/minute limit) so the key-cap tests can set up an exact count."""
    async with TestSession() as s:
        for _ in range(count):
            s.add(
                ApiKey(
                    user_id=user_id,
                    key_hash=hashlib.sha256(uuid4().bytes).hexdigest(),
                    label="bulk",
                    is_active=is_active,
                )
            )
        await s.commit()


async def _insert_active_key_for(user_id, raw_key: str) -> None:
    """Insert one ApiKey row a caller can then authenticate with using
    `raw_key` — only its SHA-256 hash is stored, matching find_active_api_key."""
    async with TestSession() as s:
        s.add(
            ApiKey(
                user_id=user_id,
                key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
                label="db-valid",
                is_active=True,
            )
        )
        await s.commit()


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


def _convert_png(client, sample_jpg, headers: dict[str, str] | None = None):
    with sample_jpg.open("rb") as fp:
        return client.post(
            "/api/v1/convert",
            headers=headers,
            files={"file": ("sample.jpg", fp, "image/jpeg")},
            data={"target_format": "png"},
        )


_WRONG_KEY_HEADERS = {"X-API-Key": "definitely-not-a-real-key"}


def _assert_not_lockout_429(res) -> None:
    """The request gets through: a 200, or at worst a 429 from /convert's OWN
    10/minute limit — never the failed-API-key lockout, and never a 401 or
    500 either. The two 429s are distinguishable by body shape: slowapi's own
    handler answers {"error": ...}, the lockout in app/core/rate_limit.py
    answers {"detail": ...}."""
    if res.status_code == 429:
        body = res.json()
        assert "error" in body and "detail" not in body, (
            f"expected the route's own limiter here, not the failed-key lockout: {body}"
        )
    else:
        assert res.status_code == 200, res.text


# ══ 1. Per-route N+1 boundaries ═══════════════════════════════════════════════


_PASSKEY_REQUESTS = {
    "list_passkeys": ("GET", "", None),
    "new_passkey_options": ("POST", "/options", {"password": "not-the-password-1"}),
    "add_passkey": (
        "POST",
        "",
        {
            "state": "junk",
            "credential": {
                "rawId": "",
                "response": {"clientDataJSON": "", "attestationObject": ""},
            },
        },
    ),
    "rename_passkey": ("PATCH", f"/{uuid4()}", {"label": "Phone"}),
    "remove_passkey": ("DELETE", f"/{uuid4()}", None),
}


def _request_factory(client, route_id: str):
    """One request-maker per "simple" route (single Bearer user, one call
    shape, reused across the whole N+1 sequence). checkout/portal/delete_key/
    refresh each need enough extra setup to warrant their own dedicated test
    below instead of living here."""
    user = asyncio.run(_insert_user(email=f"rl-{route_id}-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)
    if route_id == "list_keys":
        return lambda i: client.get("/api/v1/keys", headers=headers)
    if route_id == "set_language":
        return lambda i: client.put(
            "/api/v1/auth/account/language", json={"preferred_lang": "de"}, headers=headers
        )
    if route_id in _PASSKEY_REQUESTS:
        method, path, body = _PASSKEY_REQUESTS[route_id]
        return lambda i: client.request(
            method, f"/api/v1/auth/passkeys{path}", json=body, headers=headers
        )
    raise ValueError(f"unknown route_id {route_id!r}")


@pytest.mark.parametrize(
    "route_id,expected_status",
    [
        # create_key: test_create_key_rate_limit_is_per_account_not_per_ip.
        ("list_keys", 200),
        ("set_language", 200),
        ("list_passkeys", 200),
        ("new_passkey_options", 400),  # a wrong password counts as well
        ("add_passkey", 400),
        ("rename_passkey", 404),
        ("remove_passkey", 404),
    ],
)
def test_route_rate_limit_trips_after_n_requests(
    client, rate_limiter_enabled, route_id, expected_status
):
    """N requests against the route's own per-IP budget succeed; the
    (N + 1)th is rejected with 429."""
    n = N_PER_ROUTE[route_id]
    make_request = _request_factory(client, route_id)
    for i in range(n):
        res = make_request(i)
        assert res.status_code == expected_status, (
            f"{route_id}: request {i + 1}/{n} expected {expected_status}, got "
            f"{res.status_code}: {res.text}"
        )
    res = make_request(n)
    assert res.status_code == 429, (
        f"{route_id}: request {n + 1} expected 429, got {res.status_code}: {res.text}"
    )


def test_delete_key_rate_limit_trips_after_n_requests(rate_limiter_enabled):
    """DELETE /api/v1/keys/{key_id} 500s inside the handler body on the
    SQLite test engine: the handler compares ``key_id: str`` directly
    against the UUID ``ApiKey.id`` column, which the SQLite test engine
    can't bind — a separate, pre-existing issue, not fixed here. The
    limiter check in the decorator wrapper runs BEFORE the handler body, so
    it is unaffected: we only assert the 429 boundary here,
    tolerating whatever the buggy handler returns for the first N requests,
    via a dedicated ``TestClient(raise_server_exceptions=False)``. 31
    DIFFERENT uuid4() ids also prove ``key_style="endpoint"`` shares one
    budget for the whole route, not one per URL.
    """
    n = N_PER_ROUTE["delete_key"]
    user = asyncio.run(_insert_user(email=f"rl-delete-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)
    with TestClient(app, raise_server_exceptions=False) as raw_client:
        for i in range(n):
            res = raw_client.delete(f"/api/v1/keys/{uuid4()}", headers=headers)
            assert res.status_code != 429, f"request {i + 1}/{n} unexpectedly rate-limited"
        res = raw_client.delete(f"/api/v1/keys/{uuid4()}", headers=headers)
        assert res.status_code == 429, f"request {n + 1} expected 429, got {res.status_code}"


def test_checkout_rate_limit_shared_across_tiers(client, rate_limiter_enabled, monkeypatch):
    """The budget is per ROUTE (create_checkout_session), not per tier —
    alternating pro/business proves it is shared, and the Stripe/audit call
    counts prove the 6th (429) request did no Stripe or audit work at all."""
    n = N_PER_ROUTE["checkout"]
    user = asyncio.run(_insert_user(email=f"rl-checkout-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)

    monkeypatch.setattr(
        billing_module.stripe.Customer,
        "create",
        MagicMock(return_value=MagicMock(id="cus_rl_test")),
    )
    create_mock = MagicMock(return_value=MagicMock(url="https://checkout.stripe.test/rl"))
    monkeypatch.setattr(billing_module.stripe.checkout.Session, "create", create_mock)

    tiers = ["pro", "business"]
    for i in range(n):
        tier = tiers[i % 2]
        res = client.post(
            f"/api/v1/billing/checkout/{tier}",
            json={"withdrawal_waiver_acknowledged": True},
            headers=headers,
        )
        assert res.status_code == 200, f"request {i + 1}/{n} ({tier}): {res.text}"

    res = client.post(
        "/api/v1/billing/checkout/pro",
        json={"withdrawal_waiver_acknowledged": True},
        headers=headers,
    )
    assert res.status_code == 429, f"request {n + 1} expected 429, got {res.status_code}"

    assert create_mock.call_count == n, "the 6th (429) request must not have called Stripe"
    rows = _events_by_type("billing.checkout.withdrawal_waiver_recorded")
    assert len(rows) == n, "the 6th (429) request must not have written an audit row"


def test_portal_rate_limit_trips_after_n_requests(client, rate_limiter_enabled, monkeypatch):
    n = N_PER_ROUTE["portal"]
    user = asyncio.run(
        _insert_user(
            email=f"rl-portal-{uuid4().hex}@example.com", stripe_customer_id="cus_rl_portal"
        )
    )
    headers = _bearer_headers(user)
    monkeypatch.setattr(
        billing_module.stripe.billing_portal.Session,
        "create",
        MagicMock(return_value=MagicMock(url="https://billing.stripe.test/rl")),
    )

    for i in range(n):
        res = client.post("/api/v1/billing/portal", headers=headers)
        assert res.status_code == 200, f"request {i + 1}/{n}: {res.text}"
    res = client.post("/api/v1/billing/portal", headers=headers)
    assert res.status_code == 429, f"request {n + 1} expected 429, got {res.status_code}"


# ── Account-scoped budgets are per account, not per IP ───────────────────────


def test_checkout_rate_limit_is_per_account_not_per_ip(client, rate_limiter_enabled, monkeypatch):
    """checkout is keyed by account_or_ip: two different signed-in users on
    the SAME TestClient (same IP) must NOT share a budget."""
    n = N_PER_ROUTE["checkout"]
    user_a = asyncio.run(_insert_user(email=f"rl-acct-a-{uuid4().hex}@example.com"))
    user_b = asyncio.run(_insert_user(email=f"rl-acct-b-{uuid4().hex}@example.com"))
    headers_a = _bearer_headers(user_a)
    headers_b = _bearer_headers(user_b)

    monkeypatch.setattr(
        billing_module.stripe.Customer,
        "create",
        MagicMock(return_value=MagicMock(id="cus_rl_acct")),
    )
    monkeypatch.setattr(
        billing_module.stripe.checkout.Session,
        "create",
        MagicMock(return_value=MagicMock(url="https://checkout.stripe.test/rl-acct")),
    )

    for i in range(n):
        res = client.post(
            "/api/v1/billing/checkout/pro",
            json={"withdrawal_waiver_acknowledged": True},
            headers=headers_a,
        )
        assert res.status_code == 200, f"user A request {i + 1}/{n}: {res.text}"
    res = client.post(
        "/api/v1/billing/checkout/pro",
        json={"withdrawal_waiver_acknowledged": True},
        headers=headers_a,
    )
    assert res.status_code == 429, f"user A request {n + 1} expected 429, got {res.status_code}"

    # Same IP (same TestClient), different account: budget untouched.
    res = client.post(
        "/api/v1/billing/checkout/pro",
        json={"withdrawal_waiver_acknowledged": True},
        headers=headers_b,
    )
    assert res.status_code == 200, f"user B: {res.text}"


def test_create_key_rate_limit_is_per_account_not_per_ip(client, rate_limiter_enabled):
    n = N_PER_ROUTE["create_key"]
    user_a = asyncio.run(_insert_user(email=f"rl-acct-a-key-{uuid4().hex}@example.com"))
    user_b = asyncio.run(_insert_user(email=f"rl-acct-b-key-{uuid4().hex}@example.com"))
    headers_a = _bearer_headers(user_a)
    headers_b = _bearer_headers(user_b)

    for i in range(n):
        res = client.post("/api/v1/keys", json={"label": f"a-{i}"}, headers=headers_a)
        assert res.status_code == 201, f"user A request {i + 1}/{n}: {res.text}"
    res = client.post("/api/v1/keys", json={"label": "a-over"}, headers=headers_a)
    assert res.status_code == 429, f"user A request {n + 1} expected 429, got {res.status_code}"

    # Same IP (same TestClient), different account: budget untouched.
    res = client.post("/api/v1/keys", json={"label": "b-first"}, headers=headers_b)
    assert res.status_code == 201, f"user B: {res.text}"


# ── A new verification email: per account, and five a day ────────────────────

_RESEND = "/api/v1/auth/resend-verification"
_REAL_TIME = time.time


@pytest.fixture
def mail_sent(monkeypatch, email_on):
    """A server with SMTP whose mails are captured: none leaves the process."""
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


class _LimiterClock:
    """Stands in for the ``time`` module inside limits' memory storage, where
    the limiter reads the clock: moving it ends a window without waiting for
    it, while tokens and everything else keep the real time."""

    def __init__(self) -> None:
        self.offset = 0.0

    def time(self) -> float:
        return _REAL_TIME() + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += seconds


@pytest.fixture
def limiter_clock(monkeypatch) -> _LimiterClock:
    assert isinstance(limiter._storage, MemoryStorage), "the clock only moves memory storage"
    clock = _LimiterClock()
    monkeypatch.setattr(limits_memory, "time", clock)
    return clock


def test_resend_verification_limit_is_per_account_not_per_ip(
    client, rate_limiter_enabled, mail_sent
):
    """A colleague behind the same IP still gets a mail after the first
    account used up its minute."""
    n = N_PER_ROUTE["resend_verification"]
    user_a = asyncio.run(_insert_user(email=f"rl-resend-a-{uuid4().hex}@example.com"))
    user_b = asyncio.run(_insert_user(email=f"rl-resend-b-{uuid4().hex}@example.com"))
    headers_a = _bearer_headers(user_a)

    for i in range(n):
        res = client.post(_RESEND, headers=headers_a)
        assert res.status_code == 200, f"user A request {i + 1}/{n}: {res.text}"
    res = client.post(_RESEND, headers=headers_a)
    assert res.status_code == 429, f"user A request {n + 1} expected 429, got {res.status_code}"

    # Same IP (same TestClient), different account: budget untouched.
    res = client.post(_RESEND, headers=_bearer_headers(user_b))
    assert res.status_code == 200, f"user B: {res.text}"
    assert mail_sent.await_count == n + 1


def test_resend_verification_limit_follows_the_account_to_another_ip(
    client, rate_limiter_enabled, mail_sent
):
    """A new IP is no new budget: the same account is still refused there."""
    n = N_PER_ROUTE["resend_verification"]
    user = asyncio.run(_insert_user(email=f"rl-resend-ip-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)

    for i in range(n):
        res = client.post(_RESEND, headers=headers)
        assert res.status_code == 200, f"request {i + 1}/{n}: {res.text}"
    # No `with`: the app is already started by `client`.
    other_ip = TestClient(app, client=("203.0.113.7", 50000))
    try:
        res = other_ip.post(_RESEND, headers=headers)
    finally:
        other_ip.close()
    assert res.status_code == 429, f"other IP: expected 429, got {res.status_code}: {res.text}"
    assert mail_sent.await_count == n


def test_resend_verification_is_capped_per_day(
    client, rate_limiter_enabled, mail_sent, limiter_clock
):
    """Five mails a day per account, however they are spread over the day; a
    click the minute limit refuses does not count toward the five."""
    burst = N_PER_ROUTE["resend_verification"]
    per_day = RESEND_VERIFICATION_PER_DAY
    user = asyncio.run(_insert_user(email=f"rl-resend-day-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)

    # A burst first: the minute limit refuses the click after it.
    codes = [client.post(_RESEND, headers=headers).status_code for _ in range(burst + 1)]
    assert codes == [200] * burst + [429], codes

    # Later that day: the rest of the five, then the day refuses.
    limiter_clock.advance(61)
    responses = [client.post(_RESEND, headers=headers) for _ in range(per_day - burst + 1)]
    codes = [res.status_code for res in responses]
    assert codes == [200] * (per_day - burst) + [429], codes
    assert "per 1 day" in responses[-1].json()["error"], responses[-1].text
    assert mail_sent.await_count == per_day

    # A day after the first mail: one more goes out.
    limiter_clock.advance(24 * 60 * 60)
    res = client.post(_RESEND, headers=headers)
    assert res.status_code == 200, res.text


@pytest.mark.parametrize("route_id", ["new_passkey_options", "add_passkey"])
def test_adding_passkeys_is_capped_per_day(client, rate_limiter_enabled, limiter_clock, route_id):
    """The route that asks for the password is a place to try some, and each
    passkey stored sends a mail: twenty a day per account, however they are
    spread over it."""
    ask = _request_factory(client, route_id)
    burst = N_PER_ROUTE[route_id]
    for _ in range(PASSKEYS_PER_DAY // burst):
        assert [ask(i).status_code for i in range(burst)] == [400] * burst
        limiter_clock.advance(61)
    for hours in (0, 1):
        limiter_clock.advance(hours * 60 * 60)
        assert ask(0).status_code == 429, f"after {hours} h"
    limiter_clock.advance(23 * 60 * 60)
    assert ask(0).status_code == 400


# ══ 2. Exempt routes stay unthrottled even with the limiter ON ═══════════════


def test_auth_me_is_exempt_from_rate_limiting(client, rate_limiter_enabled):
    user = asyncio.run(_insert_user(email=f"rl-me-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)
    for i in range(150):
        res = client.get("/api/v1/auth/me", headers=headers)
        assert res.status_code == 200, f"request {i + 1}/150: {res.text}"


def test_billing_webhook_is_exempt_from_rate_limiting(client, rate_limiter_enabled, monkeypatch):
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_rl_test_dummy")
    for i in range(70):
        res = client.post(
            "/api/v1/billing/webhook",
            content=b'{"type":"customer.subscription.created"}',
            headers={"stripe-signature": "t=0,v1=deadbeef"},
        )
        assert res.status_code == 400, f"request {i + 1}/70: {res.text}"


def test_auth_refresh_is_exempt_from_rate_limiting(client, rate_limiter_enabled):
    """Mass-logout fix: junk refresh tokens must never lock out a real
    session. 350 garbage tokens all fail at JWT decode (401, before any DB
    access) and must never turn into 429; a VALID token right after must
    still succeed.
    """
    for i in range(350):
        res = client.post("/api/v1/auth/refresh", json={"refresh_token": "x"})
        assert res.status_code == 401, f"junk request {i + 1}/350: {res.text}"

    user = asyncio.run(_insert_user(email=f"rl-refresh-{uuid4().hex}@example.com"))
    token = create_refresh_token(str(user.id), phv=password_hash_version(user.password_hash))
    res = client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    assert res.status_code == 200, res.text


# ══ Privacy: slowapi's own logger must never leak an IP or account ═══════════


def test_slowapi_warning_never_logs_the_client_identifier(client, rate_limiter_enabled, caplog):
    """Privacy policy §7: rate-limiter identifiers (IP or account) must never
    be logged. slowapi's own "ratelimit ... exceeded" line (WARNING) would
    otherwise embed exactly that key; app/core/rate_limit.py silences it via
    ``logging.getLogger("slowapi").setLevel(logging.ERROR)``.

    Tripped on both an IP-keyed route (``GET /api/v1/health``, plain
    ``client_ip_key``) and an account-keyed one (``POST /keys``,
    ``account_or_ip``) — checking only the account-keyed route would make
    this vacuous, since its key is ``"user:<uuid>"`` and never contains an
    IP like "testclient" regardless of whether the level filter works.

    ``caplog`` is set to capture at WARNING globally — deliberately NOT
    scoped to the "slowapi" logger itself (``caplog.set_level(level,
    logger="slowapi")`` would override that ``setLevel(ERROR)`` call and
    defeat the point). If the app's call still holds, "slowapi" blocks the
    record before it is ever created, so caplog sees nothing from it at all;
    asserting on ``levelno`` rather than message content also means this
    still passes if slowapi ever legitimately logs something at ERROR.
    """
    caplog.set_level(logging.WARNING)

    codes = [client.get("/api/v1/health").status_code for _ in range(31)]
    # Only a limit that really trips can show the log line is silenced.
    assert codes[-1] == 429, codes

    user = asyncio.run(_insert_user(email=f"rl-logtest-{uuid4().hex}@example.com"))
    headers = _bearer_headers(user)
    n = N_PER_ROUTE["create_key"]
    codes = [
        client.post("/api/v1/keys", json={"label": f"log-{i}"}, headers=headers).status_code
        for i in range(n + 1)
    ]
    assert codes[-1] == 429, codes

    slowapi_records = [r for r in caplog.records if r.name == "slowapi"]
    assert not any(r.levelno < logging.ERROR for r in slowapi_records), (
        "slowapi emitted a record below ERROR (would carry the client "
        f"identifier): {[(r.levelname, r.getMessage()) for r in slowapi_records]}"
    )


# ══ 3. Key cap (limiter disabled — the default test state) ═══════════════════


def test_create_key_returns_409_at_25_active_keys(client):
    user = asyncio.run(_insert_user(email=f"cap-409-{uuid4().hex}@example.com"))
    asyncio.run(_bulk_insert_keys(user.id, MAX_ACTIVE_KEYS, is_active=True))
    res = client.post("/api/v1/keys", json={"label": "one-too-many"}, headers=_bearer_headers(user))
    assert res.status_code == 409
    assert "25" in res.json()["detail"]
    assert "Revoke" in res.json()["detail"]


def test_create_key_allows_new_key_when_cap_only_has_inactive_keys(client):
    user = asyncio.run(_insert_user(email=f"cap-inactive-{uuid4().hex}@example.com"))
    asyncio.run(_bulk_insert_keys(user.id, MAX_ACTIVE_KEYS, is_active=False))
    asyncio.run(_bulk_insert_keys(user.id, MAX_ACTIVE_KEYS - 1, is_active=True))
    res = client.post("/api/v1/keys", json={"label": "still-room"}, headers=_bearer_headers(user))
    assert res.status_code == 201, res.text


@pytest.mark.parametrize("length,expected_status", [(101, 422), (100, 201)])
def test_create_key_label_max_length(client, length, expected_status):
    user = asyncio.run(_insert_user(email=f"cap-label-{length}-{uuid4().hex}@example.com"))
    res = client.post("/api/v1/keys", json={"label": "x" * length}, headers=_bearer_headers(user))
    assert res.status_code == expected_status, res.text


# ══ 4/5/6. Failed-API-key budget ══════════════════════════════════════════════


def test_failed_api_key_budget_locks_out_then_recovers(
    client, auth_headers, sample_jpg, rate_limiter_enabled
):
    for i in range(30):
        res = _convert_png(client, sample_jpg, _WRONG_KEY_HEADERS)
        assert res.status_code == 401, f"attempt {i + 1}/30: {res.text}"

    res = _convert_png(client, sample_jpg, _WRONG_KEY_HEADERS)
    assert res.status_code == 429
    assert res.json()["detail"] == "Too many invalid API key attempts. Try again later."
    retry_after = int(res.headers["Retry-After"])
    assert 1 <= retry_after <= 60

    # A valid file-store key is never refused by the gate, lockout or not.
    res = _convert_png(client, sample_jpg, auth_headers)
    _assert_not_lockout_429(res)

    # No X-API-Key at all never even reaches reject_failed_api_key.
    res = _convert_png(client, sample_jpg)
    _assert_not_lockout_429(res)

    # A valid DB-registered key is accepted too, even mid-lockout.
    user = asyncio.run(_insert_user(email=f"rl-dbkey-{uuid4().hex}@example.com"))
    raw_key = secrets.token_urlsafe(16)
    asyncio.run(_insert_active_key_for(user.id, raw_key))
    res = _convert_png(client, sample_jpg, {"X-API-Key": raw_key})
    assert res.status_code == 200, res.text


def test_valid_key_never_consumes_failed_key_budget(
    client, auth_headers, sample_jpg, rate_limiter_enabled
):
    """31 requests with a VALID key — whatever /convert's own 10/minute
    limiter does to them past request 10 is irrelevant here. What matters:
    a wrong key right after still gets 401 (budget untouched), not 429."""
    for _ in range(31):
        _convert_png(client, sample_jpg, auth_headers)
    res = _convert_png(client, sample_jpg, _WRONG_KEY_HEADERS)
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid API key."


def test_failed_key_budget_is_noop_while_limiter_disabled(client, sample_jpg):
    """Default test state: RATELIMIT_ENABLED=0 (conftest.py). 40 wrong keys
    must all be 401 — reject_failed_api_key no-ops entirely while
    limiter.enabled is False."""
    for i in range(40):
        res = _convert_png(client, sample_jpg, _WRONG_KEY_HEADERS)
        assert res.status_code == 401, f"attempt {i + 1}/40: {res.text}"


# ══ 7. Every /api/ route is deliberately limited or exempt ═══════════════════

# `_route_limits` / `_exempt_routes` / `_default_limits` are slowapi 0.1.10
# internals, not a public API. If a slowapi upgrade renames them, this test
# fails loudly, which is the point: quietly losing this guard would be worse
# than a red CI run over a rename.
_METRICS_PATH = "/api/v1/metrics"  # added via add_api_route; bypasses both decorators

# This FastAPI version (0.142) resolves `include_router(prefix=...)`
# lazily: `app.routes` holds one private `_IncludedRouter` wrapper per
# `include_router()` call rather than flattened `APIRoute`s, so a plain
# `isinstance(route, APIRoute)` walk over `app.routes` silently finds only
# routes added straight on `app` (here, just /api/v1/metrics) and nothing
# else — 35 of 36 /api/ routes would go unchecked without anyone noticing.
# `iter_route_contexts` (fastapi.routing, not underscore-prefixed, used
# internally for OpenAPI generation) walks the same resolution FastAPI itself
# uses and yields the fully-prefixed path/methods/endpoint for every route.


def _iter_api_route_contexts():
    for route_context in iter_route_contexts(app.routes):
        if not isinstance(route_context.original_route, APIRoute):
            continue
        path = route_context.path
        if path and path.startswith("/api/"):
            yield route_context


def test_every_api_route_is_classified_limited_or_exempt():
    checked = 0
    for route_context in _iter_api_route_contexts():
        path = route_context.path
        if path == _METRICS_PATH:
            continue
        endpoint = route_context.endpoint
        name = f"{endpoint.__module__}.{endpoint.__name__}"
        assert name in limiter._route_limits or name in limiter._exempt_routes, (
            f"{path} ({name}) is neither rate-limited nor exempt — add "
            "@limiter.limit(...) or @limiter.exempt."
        )
        assert getattr(endpoint, "__wrapped__", None) is not None, (
            f"{path} ({name}) has no __wrapped__ — a decorator placed above "
            "@router.<verb> would show up exactly like this."
        )
        checked += 1
    assert checked > 0, "no /api/ routes found — the discovery loop above is broken"
    assert limiter._default_limits == [], (
        "default_limits must stay empty: with no SlowAPIMiddleware installed, "
        "slowapi never applies it, so a nonempty list here would be dead config."
    )


# ══ 8. docs/api-reference.md matches what the app enforces ═══════════════════

_DOCS_PATH = Path(__file__).resolve().parent.parent / "docs" / "api-reference.md"
_ENDPOINT_RE = re.compile(r"`([A-Z]+) (/api/[^`]+)`")
_NOT_LIMITED_COUNTED_PER = "—"  # em dash, docs' "Counted per" value for not-limited rows


def _parse_rate_limit_table(markdown: str) -> dict[tuple[str, str], tuple[str, str]]:
    """Parse the "## Rate Limiting" section into
    ``{(METHOD, path): (limit_cell, counted_per_cell)}``, stopping at the
    next ``## `` or ``### `` heading so the prose below the table (failed-key
    budget, monthly quota) is never mistaken for rows."""
    heading = "\n## Rate Limiting"
    body = markdown[markdown.index(heading) + len(heading) :]
    end = len(body)
    for marker in ("\n## ", "\n### "):
        idx = body.find(marker)
        if idx != -1:
            end = min(end, idx)
    section = body[:end]

    mapping: dict[tuple[str, str], tuple[str, str]] = {}
    for line in section.splitlines():
        line = line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 3:
            continue
        endpoints_cell, limit_cell, counted_per_cell = cells
        matches = _ENDPOINT_RE.findall(endpoints_cell)
        if not matches:
            continue  # header row or the `---|---|---` separator
        for method, path in matches:
            mapping[(method, path)] = (limit_cell, counted_per_cell)
    return mapping


def _limit_text(item: RateLimitItem) -> str:
    """One limit as the docs table writes it: "5 / day", or "5 / 24 hours"
    for a window several units long."""
    unit = item.GRANULARITY.name
    if item.multiples == 1:
        return f"{item.amount} / {unit}"
    return f"{item.amount} / {item.multiples} {unit}s"


# How the docs table writes a limit that comes on top of the ones in the
# route's "Counted per" cell and counts by something else.
_ON_TOP = {client_site_key: "per /48", account_or_ip: "per account"}


def _app_rate_limit_map() -> dict[tuple[str, str], tuple[str, str]]:
    """Mirror of `_parse_rate_limit_table`, built from the live app: the
    (limit, counted-per) pair each /api/ route (HEAD ignored) is expected to
    carry in the docs. A route with several limits ("3/minute;5/day") lists
    them all, in order: "3 / minute, 5 / day"; a limit that counts by
    something else comes last and says so: "20 / minute per /48", "5 / hour
    per account". "Counted per" is derived from the actual key_func of the
    limit checked first, so a route quietly switched between IP/account
    keying without a matching docs edit fails here."""
    mapping: dict[tuple[str, str], tuple[str, str]] = {}
    for route_context in _iter_api_route_contexts():
        path = route_context.path
        endpoint = route_context.endpoint
        name = f"{endpoint.__module__}.{endpoint.__name__}"
        if path == _METRICS_PATH or name in limiter._exempt_routes:
            value = ("not limited", _NOT_LIMITED_COUNTED_PER)
        elif name in limiter._route_limits:
            route_limits = limiter._route_limits[name]
            counted_by = route_limits[0].key_func
            own = [rl for rl in route_limits if rl.key_func is counted_by]
            on_top = [rl for rl in route_limits if rl.key_func is not counted_by]
            # Checked last, so a client past its own limit adds nothing to
            # the count of its /48 or of the account.
            assert counted_by is not client_site_key and route_limits == own + on_top, (
                f"{path}: a limit on top goes above the route's own decorator"
            )
            assert all(rl.key_func in _ON_TOP for rl in on_top), (
                f"{path}: the limit per IP goes below the one per account"
            )
            assert all(
                rl.exempt_when is not_ipv6_client for rl in on_top if rl.key_func is client_site_key
            ), f"{path}: a limit per /48 is for IPv6 clients only"
            counted_per = {account_or_ip: "account", client_ip_key: "IP"}[counted_by]
            limits_cell = ", ".join(
                [_limit_text(rl.limit) for rl in own]
                + [f"{_limit_text(rl.limit)} {_ON_TOP[rl.key_func]}" for rl in on_top]
            )
            value = (limits_cell, counted_per)
        else:
            pytest.fail(f"{path} ({name}) is neither limited nor exempt (see test 7)")
        for method in route_context.methods or ():
            if method == "HEAD":
                continue
            mapping[(method, path)] = value
    return mapping


def test_docs_rate_limit_table_matches_app():
    docs_map = _parse_rate_limit_table(_DOCS_PATH.read_text(encoding="utf-8"))
    app_map = _app_rate_limit_map()

    for (method, path), (expected_limit, expected_counted_per) in app_map.items():
        assert (method, path) in docs_map, (
            f"{method} {path} is enforced by the app but not documented in docs/api-reference.md"
        )
        limit_cell, counted_per_cell = docs_map[(method, path)]
        if expected_limit == "not limited":
            assert limit_cell.startswith("not limited"), (
                f"{method} {path} should read 'not limited...' in the docs, got {limit_cell!r}"
            )
            assert counted_per_cell == _NOT_LIMITED_COUNTED_PER, (
                f"{method} {path}: not-limited routes should show "
                f"{_NOT_LIMITED_COUNTED_PER!r}, got {counted_per_cell!r}"
            )
        else:
            assert limit_cell == expected_limit, (
                f"{method} {path}: docs say {limit_cell!r}, app enforces {expected_limit!r}"
            )
            # Also covers "rows marked 'account' are exactly the routes whose
            # key_func is account_or_ip" — same comparison, both directions.
            assert counted_per_cell == expected_counted_per, (
                f"{method} {path}: docs say counted per {counted_per_cell!r}, "
                f"app's key_func implies {expected_counted_per!r}"
            )

    for (method, path), _cells in docs_map.items():
        if path == _METRICS_PATH:
            continue  # only mounted when METRICS_ENABLED
        assert (method, path) in app_map, (
            f"{method} {path} is documented in docs/api-reference.md but no such route exists"
        )


# ══ 9. IPv6: one budget per /64, and one per /48 on seven routes ══════════════

# An IPv6 connection usually gets a whole /64 and can switch between its
# addresses at will, so ``client_ip_key`` counts an IPv6 client per /64.
# RFC 3849 documentation addresses.
_IPV6_FIRST = "2001:db8:1:2::1"
_IPV6_SAME_64 = "2001:db8:1:2::ffff"
_IPV6_OTHER_64 = "2001:db8:1:3::1"
_WRONG_LOGIN = {"email": "rl-nobody@example.com", "password": "not-the-password-1"}


def _client_at(host: str) -> TestClient:
    """A TestClient whose requests arrive from ``host``."""
    return TestClient(app, client=(host, 50000))


def _posts_from(host: str, path: str, body: dict[str, str], n: int) -> list[int]:
    with _client_at(host) as c:
        return [c.post(path, json=body).status_code for _ in range(n)]


def _logins_from(host: str, n: int) -> list[int]:
    return _posts_from(host, "/api/v1/auth/login", _WRONG_LOGIN, n)


def _wrong_keys_from(host: str, sample_jpg: Path, n: int) -> list[int]:
    with _client_at(host) as c:
        return [_convert_png(c, sample_jpg, _WRONG_KEY_HEADERS).status_code for _ in range(n)]


def test_login_budget_is_shared_within_one_ipv6_64(rate_limiter_enabled):
    """5 logins a minute per client: an address from the same /64 carries
    on with the count, an address from another /64 starts its own."""
    assert _logins_from(_IPV6_FIRST, 3) == [401] * 3
    assert _logins_from(_IPV6_SAME_64, 3) == [401, 401, 429]
    assert _logins_from(_IPV6_OTHER_64, 1) == [401]


def test_failed_api_key_budget_is_shared_within_one_ipv6_64(sample_jpg, rate_limiter_enabled):
    """30 wrong API keys a minute per client, counted the same way."""
    assert _wrong_keys_from(_IPV6_FIRST, sample_jpg, 30) == [401] * 30
    assert _wrong_keys_from(_IPV6_SAME_64, sample_jpg, 1) == [429]
    assert _wrong_keys_from(_IPV6_OTHER_64, sample_jpg, 1) == [401]


# A connection with a larger block (a /56, a /48) holds many /64s, each with
# its own budget. Where that pays — signing in with a password or a passkey,
# registering, finishing a registration from its link, asking for a password
# reset, the contact and cancellation forms — an IPv6 client also counts per
# /48: four times the route's own budget, so four /64s of one /48 use it up.
_SITE_64S = [f"2001:db8:5:{i:x}::1" for i in range(1, 6)]  # five /64s of 2001:db8:5::/48
_OTHER_SITE = "2001:db8:6:1::1"
_SITE_PASSWORD = "rl-site-password-1"


@pytest.mark.parametrize(
    ("path", "per_64", "per_48", "window", "answer"),
    [
        ("/api/v1/auth/login", 5, 20, "minute", 200),
        ("/api/v1/auth/passkey-login", 5, 20, "minute", 400),
        ("/api/v1/auth/register", 5, 20, "minute", 409),
        ("/api/v1/auth/complete-registration", 5, 20, "minute", 409),
        ("/api/v1/auth/forgot-password", 3, 12, "minute", 200),
        ("/api/v1/contact", 5, 20, "hour", 200),
        ("/api/v1/billing/cancellation", 10, 40, "hour", 200),
    ],
)
def test_seven_routes_also_count_an_ipv6_client_per_48(
    path, per_64, per_48, window, answer, rate_limiter_enabled
):
    """Requests that cost little: signing in with the right password, or with a
    passkey answer nobody asked for, signing
    up with a taken address or finishing from a link for one, a reset link
    for an address without an account, a contact message the honeypot drops,
    a cancellation it marks as spam. Four /64s use up their own budgets and
    with them their /48's; a fifth /64 of it is refused at once, by the limit
    per /48. Another /48 is not."""
    user = asyncio.run(
        _insert_user(email=f"rl-site-{uuid4().hex}@example.com", password=_SITE_PASSWORD)
    )
    body = {
        "/api/v1/auth/login": {"email": user.email, "password": _SITE_PASSWORD},
        "/api/v1/auth/passkey-login": {
            "state": "junk",
            "credential": {
                "rawId": "",
                "response": {
                    "clientDataJSON": "",
                    "authenticatorData": "",
                    "signature": "",
                    "userHandle": "",
                },
            },
        },
        "/api/v1/auth/register": {"email": user.email, "password": _SITE_PASSWORD},
        "/api/v1/auth/complete-registration": {
            "token": create_signup_token(user.email, "en"),
            "password": _SITE_PASSWORD,
        },
        "/api/v1/auth/forgot-password": {"email": "rl-nobody@example.com"},
        "/api/v1/contact": {
            "email": "rl-nobody@example.com",
            "message": "A message long enough to pass the form.",
            "website": "https://spam.example",
        },
        "/api/v1/billing/cancellation": {
            "email": "rl-nobody@example.com",
            "contract": "pro",
            "kind": "ordinary",
            "reason": "",
            "end": "earliest",
            "end_date": None,
            "website": "https://spam.example",
        },
    }[path]

    for host in _SITE_64S[:4]:
        assert _posts_from(host, path, body, per_64) == [answer] * per_64, host
    with _client_at(_SITE_64S[4]) as c:
        res = c.post(path, json=body)
    assert res.status_code == 429, res.text
    assert f"{per_48} per 1 {window}" in res.text, "refused by its /64's own limit"
    assert _posts_from(_OTHER_SITE, path, body, 1) == [answer]


def test_a_request_its_64_refuses_does_not_count_for_its_48(rate_limiter_enabled):
    """slowapi checks the route's own limit first and stops at a refusal, so
    the sixth sign-in from one /64 adds nothing to its /48's 20: three more
    /64s still get their five each, and only then is the /48 used up."""
    user = asyncio.run(
        _insert_user(email=f"rl-site-{uuid4().hex}@example.com", password=_SITE_PASSWORD)
    )
    body = {"email": user.email, "password": _SITE_PASSWORD}
    login = "/api/v1/auth/login"
    assert _posts_from(_SITE_64S[0], login, body, 6) == [200] * 5 + [429]
    for host in _SITE_64S[1:4]:
        assert _posts_from(host, login, body, 5) == [200] * 5, host
    assert _posts_from(_SITE_64S[4], login, body, 1) == [429]


# ══ 10. Deleting the account: one a minute per IP, five an hour per account ══

_DELETIONS_PER_HOUR = 5
_OWN_PASSWORD = "rl-test-password-1"  # what _insert_user sets
# RFC 5737 documentation addresses: each has a budget per IP of its own.
_CLIENT_IPS = [f"203.0.113.{i}" for i in range(1, 9)]


@pytest.fixture
def no_mail(monkeypatch):
    """The mail after a deletion goes nowhere."""
    monkeypatch.setattr(email_mod, "send_email", AsyncMock())


def _delete_account_from(
    host: str, user: User, password: str = _OWN_PASSWORD, confirm_email: str | None = None
) -> Response:
    """One ``DELETE /api/v1/auth/account`` from ``host``, signed in as ``user``."""
    # No `with`: the app is already started by the `client` fixture.
    c = _client_at(host)
    try:
        return c.request(
            "DELETE",
            "/api/v1/auth/account",
            json={
                "password": password,
                "confirm_email": confirm_email or user.email,
                "confirm_word": "DELETE",
            },
            headers=_bearer_headers(user),
        )
    finally:
        c.close()


def _account_exists(user: User) -> bool:
    async def _q():
        async with TestSession() as s:
            return await s.get(User, user.id) is not None

    return asyncio.run(_q())


def _use_up_deletion_budget(user: User) -> None:
    """Five refused confirmations, each from an IP with a budget of its own."""
    ips = _CLIENT_IPS[:_DELETIONS_PER_HOUR]
    codes = [_delete_account_from(ip, user, "not-the-password-1").status_code for ip in ips]
    assert codes == [400] * _DELETIONS_PER_HOUR, codes


def test_deletion_requests_count_per_account_wherever_they_come_from(
    client, rate_limiter_enabled, monkeypatch
):
    """Five an hour: a sixth request is refused from yet another IP, with the
    right password and a token of its own too."""
    user = asyncio.run(_insert_user(email=f"rl-delete-{uuid4().hex}@example.com"))
    _use_up_deletion_budget(user)

    monkeypatch.setattr(tokens_module, "ACCESS_TOKEN_EXPIRE_MINUTES", 10)  # another token
    res = _delete_account_from(_CLIENT_IPS[5], user)
    assert res.status_code == 429, res.text
    assert "5 per 1 hour" in res.json()["error"], "refused by the limit per IP"
    assert _account_exists(user)


def test_the_deletion_budget_is_back_after_an_hour(
    client, rate_limiter_enabled, limiter_clock, no_mail
):
    """An hour from the first request, not from the last one."""
    user = asyncio.run(_insert_user(email=f"rl-delete-hour-{uuid4().hex}@example.com"))
    _use_up_deletion_budget(user)

    limiter_clock.advance(59 * 60)
    assert _delete_account_from(_CLIENT_IPS[5], user).status_code == 429
    limiter_clock.advance(60)
    assert _delete_account_from(_CLIENT_IPS[6], user).status_code == 204
    assert not _account_exists(user)


def test_another_users_requests_do_not_count_for_the_account(client, rate_limiter_enabled, no_mail):
    """A stranger who enters the owner's address and password is refused and
    uses up their own budget, and a request without a sign-in uses up none:
    the owner can still delete the account."""
    owner = asyncio.run(_insert_user(email=f"rl-delete-own-{uuid4().hex}@example.com"))
    stranger = asyncio.run(_insert_user(email=f"rl-delete-other-{uuid4().hex}@example.com"))

    for ip in _CLIENT_IPS[:_DELETIONS_PER_HOUR]:
        res = _delete_account_from(ip, stranger, confirm_email=owner.email)
        assert res.status_code == 400, res.text
    assert _delete_account_from(_CLIENT_IPS[5], stranger).status_code == 429
    body = {"password": _OWN_PASSWORD, "confirm_email": owner.email, "confirm_word": "DELETE"}
    for _ in range(_DELETIONS_PER_HOUR + 1):
        assert client.request("DELETE", "/api/v1/auth/account", json=body).status_code == 401

    assert _account_exists(owner) and _account_exists(stranger)
    assert _delete_account_from(_CLIENT_IPS[6], owner).status_code == 204


def test_failed_sign_ins_do_not_count_as_deletion_requests(client, rate_limiter_enabled, no_mail):
    """Anyone who knows the address can fail to sign in with it. That holds
    up new sign-ins for a while, but uses up none of the five here."""
    user = asyncio.run(_insert_user(email=f"rl-delete-login-{uuid4().hex}@example.com"))
    wrong = {"email": user.email, "password": "not-the-password-1"}
    codes = [
        code for ip in _CLIENT_IPS[:3] for code in _posts_from(ip, "/api/v1/auth/login", wrong, 4)
    ]
    assert codes == [401] * 10 + [429] * 2, codes

    assert _delete_account_from(_CLIENT_IPS[0], user).status_code == 204


def test_a_deletion_request_its_ip_refuses_does_not_count_for_the_account(
    client, rate_limiter_enabled
):
    """slowapi checks the limit per IP first and stops at a refusal: pressing
    the button again within the minute costs nothing of the hour's five."""
    user = asyncio.run(_insert_user(email=f"rl-delete-ip-{uuid4().hex}@example.com"))
    ip, *others = _CLIENT_IPS
    again = [_delete_account_from(ip, user, "not-the-password-1") for _ in range(7)]
    assert [res.status_code for res in again] == [400] + [429] * 6
    assert all("1 per 1 minute" in res.json()["error"] for res in again[1:])

    for other in others[: _DELETIONS_PER_HOUR - 1]:
        assert _delete_account_from(other, user, "not-the-password-1").status_code == 400
    res = _delete_account_from(others[_DELETIONS_PER_HOUR - 1], user)
    assert res.status_code == 429 and "5 per 1 hour" in res.json()["error"], res.text


def test_a_token_that_expires_before_the_limit_counts_is_refused(
    client, rate_limiter_enabled, monkeypatch
):
    """The limit per account reads the token after the session check. One that
    has expired in between gets the same ``401`` as one that came too late,
    and nothing is deleted."""
    user = asyncio.run(_insert_user(email=f"rl-delete-ended-{uuid4().hex}@example.com"))
    still_valid = (str(user.id), password_hash_version(user.password_hash))
    monkeypatch.setattr(auth_module, "decode_session_token", lambda *_, **__: still_valid)
    monkeypatch.setattr(tokens_module, "ACCESS_TOKEN_EXPIRE_MINUTES", -1)

    assert _delete_account_from(_CLIENT_IPS[0], user).status_code == 401
    assert _account_exists(user)
