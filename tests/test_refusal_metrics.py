# SPDX-License-Identifier: AGPL-3.0-or-later
"""The counters of refused requests and the audit entry for a refused sign-in.

Each request a budget refuses adds one to the day's counter
``refused.<route>.<budget>`` (app/core/rate_limit.py): the route's name and
which budget refused it, nothing about the request. The first refusal of an
address in 15 minutes is also written to the audit log as
``auth.login.refused``, linked to the account the address belongs to, if
there is one (app/core/login_budget.py); an entry that could not be written
comes with the next refusal. Rate limiting is off in the suite
(``RATELIMIT_ENABLED=0`` in tests/conftest.py); the tests below turn it on for
themselves.
"""

import asyncio
import hashlib
import re
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from limits.storage import memory as limits_memory
from sqlalchemy import select, text

from app.api.routes import auth as auth_route
from app.api.routes import cockpit as cockpit_route
from app.api.routes import passkeys as passkeys_route
from app.core import audit as audit_module
from app.core import metrics as metrics_module
from app.core.audit import AuditWriteError
from app.core.auth import hash_password
from app.core.config import settings
from app.core.login_budget import login_attempt_key
from app.core.metrics import _VALID_METRIC_KEY
from app.core.rate_limit import (
    _BUDGET_OF_KEY_FUNC,
    RefusalBudget,
    limiter,
    refusal_metric_key,
)
from app.core.tokens import (
    create_access_token,
    create_password_reset_token,
    password_hash_version,
)
from app.db.models import AuditEvent, DailyMetric, TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db

# Mirror the limits of POST /auth/login (app/api/routes/auth.py) and the
# budget per address (app/core/login_budget.py).
PER_IP = 5
PER_IPV6_NETWORK = 20
PER_ADDRESS = 10
PER_ACCOUNT = 10  # PUT /auth/account/language
_MINUTE = 60
_LOGIN = "/api/v1/auth/login"
_LANGUAGE = "/api/v1/auth/account/language"
_PASSWORD = "refusal-metrics-password-1"
_WRONG_PASSWORD = "not-the-password-1"
_IPV4 = "192.0.2."  # documentation range
_IPV6 = "2001:db8:"  # documentation range
_REFUSED = "auth.login.refused"
_COCKPIT_METRICS_JS = (
    Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "cockpit-metrics.js"
)
_real_time = time.time

_db = cloud_db(audit_module, metrics_module)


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


def _network(n: int) -> str:
    """A client in the n-th /48 network of the IPv6 documentation range."""
    return f"{_IPV6}{n + 1:x}::1"


def _request_from(host: str, method: str, url: str, **kwargs: object) -> Response:
    """One request from ``host``. No ``with``: the app is already started by
    the ``client`` fixture each test asks for."""
    caller = TestClient(app, client=(host, 50000))
    try:
        return caller.request(method, url, **kwargs)
    finally:
        caller.close()


def _login_from(host: str, email: str, password: str = _WRONG_PASSWORD) -> Response:
    return _request_from(host, "POST", _LOGIN, json={"email": email, "password": password})


def _new_address(label: str) -> str:
    return f"refused-{label}-{uuid4().hex[:12]}@example.com"


async def _insert_user(email: str) -> User:
    async with TestSession() as s:
        user = User(email=email, password_hash=hash_password(_PASSWORD), tier=TierEnum.free)
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


def _counters() -> dict[str, int]:
    async def _query() -> dict[str, int]:
        async with TestSession() as s:
            counts: dict[str, int] = {}
            for row in (await s.execute(select(DailyMetric))).scalars():
                counts[row.metric_key] = counts.get(row.metric_key, 0) + row.count
            return counts

    return asyncio.run(_query())


def _refused_events() -> list[AuditEvent]:
    async def _query() -> list[AuditEvent]:
        async with TestSession() as s:
            result = await s.execute(
                select(AuditEvent).where(AuditEvent.event_type == _REFUSED).order_by(AuditEvent.id)
            )
            return list(result.scalars().all())

    return asyncio.run(_query())


def _stored_rows() -> list[dict]:
    """Every column of every audit entry and counter, straight from the tables."""

    async def _query() -> list[dict]:
        async with TestSession() as s:
            rows = []
            for table in ("audit_events", "daily_metrics"):
                result = await s.execute(text(f"SELECT * FROM {table}"))
                rows += [dict(row) for row in result.mappings().all()]
            return rows

    return asyncio.run(_query())


def _spend_budget(email: str) -> None:
    """Ten wrong passwords for ``email``, each from another network."""
    for n in range(PER_ADDRESS):
        assert _login_from(_network(n), email).status_code == 401


# ── Counted per route and budget ──────────────────────────────────────────────


def test_a_refusal_per_ip_is_counted(client, rate_limiter_enabled):
    """Six sign-ins from one IP within a minute, each with another address:
    the limit per IP refuses the sixth, and the counter says so."""
    host = f"{_IPV4}10"
    for n in range(PER_IP):
        assert _login_from(host, _new_address(f"ip{n}")).status_code == 401
    assert _login_from(host, _new_address("ip-over")).status_code == 429
    assert _counters() == {"refused.login.ip": 1}


def test_a_refusal_per_ipv6_network_is_counted(client, rate_limiter_enabled):
    """Twenty-one sign-ins from as many /64 networks of one /48: the limit per
    /48 refuses the last, and the counter says so."""
    for n in range(PER_IPV6_NETWORK):
        assert _login_from(f"{_IPV6}1:{n:x}::1", _new_address(f"net{n}")).status_code == 401
    over = f"{_IPV6}1:{PER_IPV6_NETWORK:x}::1"
    assert _login_from(over, _new_address("net-over")).status_code == 429
    assert _counters() == {"refused.login.ipv6-48": 1}


def test_each_refusal_per_address_is_counted(client, rate_limiter_enabled):
    """Past an address's budget every attempt is refused and counted, from
    whichever network it comes."""
    email = _new_address("address")
    _spend_budget(email)
    for n in range(PER_ADDRESS, PER_ADDRESS + 3):
        assert _login_from(_network(n), email).status_code == 429
    assert _counters() == {"refused.login.address": 3}


def test_a_refusal_per_account_is_counted_under_its_route(client, rate_limiter_enabled):
    """Another route, limited per signed-in account: its own counter."""
    user = asyncio.run(_insert_user(_new_address("account")))
    token = create_access_token(str(user.id), phv=password_hash_version(user.password_hash))
    headers = {"Authorization": f"Bearer {token}"}
    body = {"preferred_lang": "de"}
    for n in range(PER_ACCOUNT):
        res = _request_from(_network(n), "PUT", _LANGUAGE, json=body, headers=headers)
        assert res.status_code == 200, res.text
    res = _request_from(_network(PER_ACCOUNT), "PUT", _LANGUAGE, json=body, headers=headers)
    assert res.status_code == 429
    assert _counters() == {"refused.set_preferred_language.account": 1}


def test_with_metrics_off_the_refusals_stay_and_nothing_is_counted(
    client, rate_limiter_enabled, monkeypatch
):
    """``METRICS_ENABLED=false``: the budgets refuse as before, no counter is written."""
    monkeypatch.setattr(settings, "metrics_enabled", False)
    email = _new_address("off")
    _spend_budget(email)
    assert _login_from(_network(PER_ADDRESS), email).status_code == 429
    host = f"{_IPV4}30"
    for n in range(PER_IP):
        assert _login_from(host, _new_address(f"off{n}")).status_code == 401
    assert _login_from(host, _new_address("off-over")).status_code == 429
    assert _counters() == {}


def test_every_route_limit_is_counted_under_a_budget():
    """Each limit counts under a key the counters know, and each limited
    route's counters are valid metric keys of its own: no limit refuses
    uncounted, and no two routes share a count. The counters take the
    route's name, its function's unless it names another."""
    assert limiter._route_limits, "no route limits found"
    names = [route.rsplit(".", 1)[1] for route in limiter._route_limits]
    assert len(names) == len(set(names)), "two limited routes would share their counters"
    for route, limits in limiter._route_limits.items():
        for limit in limits:
            assert limit.key_func in _BUDGET_OF_KEY_FUNC, (route, limit.key_func)
        name = route.rsplit(".", 1)[1]
        for budget in RefusalBudget:
            assert _VALID_METRIC_KEY.fullmatch(refusal_metric_key(name, budget)), (route, budget)
    assert not limiter._dynamic_route_limits, "count a dynamic limit as well"


def test_the_card_of_refused_sign_ins_adds_up_every_budget_of_both_sign_in_routes():
    """The cockpit's card takes the own limits of signing in with a password
    and with a passkey, and the budget per address, and its line names each of
    them: a limit added to one of the routes shows up there as well."""
    login = auth_route.login
    keys = {refusal_metric_key(login.__name__, RefusalBudget.ADDRESS): RefusalBudget.ADDRESS.value}
    for route in (login, passkeys_route.passkey_login):
        for limit in limiter._route_limits[f"{route.__module__}.{route.__name__}"]:
            budget = _BUDGET_OF_KEY_FUNC[limit.key_func]
            keys[refusal_metric_key(route.__name__, budget)] = budget.value
    assert cockpit_route._SIGN_IN_REFUSAL_KEYS == keys
    listed = re.search(
        r"const budgets = \[(.*)\];", _COCKPIT_METRICS_JS.read_text(encoding="utf-8")
    )
    assert listed, "the card's budgets not found in cockpit-metrics.js"
    assert set(re.findall(r"\['([a-z0-9-]+)',", listed.group(1))) == set(keys.values())


# ── The audit entry ───────────────────────────────────────────────────────────


def test_a_refused_sign_in_is_audited_once_per_address_and_window(
    client, rate_limiter_enabled, limiter_clock
):
    """Three refusals in a row leave one entry, linked to the account; a
    refusal after the 15 minutes a second one."""
    user = asyncio.run(_insert_user(_new_address("audited")))
    _spend_budget(user.email)
    for n in range(PER_ADDRESS, PER_ADDRESS + 3):
        assert _login_from(_network(n), user.email).status_code == 429
    assert [event.actor_user_id for event in _refused_events()] == [user.id]

    limiter_clock.offset += 15 * _MINUTE + 1
    _spend_budget(user.email)
    assert _login_from(_network(PER_ADDRESS), user.email).status_code == 429
    assert [event.actor_user_id for event in _refused_events()] == [user.id, user.id]


def test_a_refused_address_without_an_account_is_audited_without_one(client, rate_limiter_enabled):
    """The same answer as for an account, and an entry that names no account."""
    email = _new_address("unknown")
    _spend_budget(email)
    assert _login_from(_network(PER_ADDRESS), email).status_code == 429
    assert [event.actor_user_id for event in _refused_events()] == [None]


def test_a_password_reset_makes_the_next_refusal_a_first_one(client, rate_limiter_enabled):
    """The reset lifts the block; if the attempts go on, they are audited anew."""
    user = asyncio.run(_insert_user(_new_address("reset")))
    _spend_budget(user.email)
    assert _login_from(_network(PER_ADDRESS), user.email).status_code == 429

    token = create_password_reset_token(str(user.id), password_hash_version(user.password_hash))
    body = {"token": token, "new_password": "refusal-metrics-password-2"}
    res = _request_from(_network(PER_ADDRESS + 1), "POST", "/api/v1/auth/reset-password", json=body)
    assert res.status_code == 200, res.text

    _spend_budget(user.email)
    assert _login_from(_network(PER_ADDRESS), user.email).status_code == 429
    assert [event.actor_user_id for event in _refused_events()] == [user.id, user.id]


def _fail_once(monkeypatch, name: str, error: Exception | None) -> None:
    """Make the sign-in route's ``name`` fail on its next call only: raise
    ``error``, or with ``None`` return ``None``, as the audit log does when a
    write fails without AUDIT_FAIL_CLOSED."""
    real = getattr(auth_route, name)
    calls = 0

    async def fail_first(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            if error is None:
                return None
            raise error
        return await real(*args, **kwargs)

    monkeypatch.setattr(auth_route, name, fail_first)


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("_sign_in_account", OSError("the database is out of reach")),
        ("audit_record", AuditWriteError("the audit log refused the write")),
        ("audit_record", None),
    ],
    ids=["database-out-of-reach", "audit-write-refused", "audit-write-dropped"],
)
def test_a_refusal_that_cannot_be_audited_stays_a_429_and_the_next_one_is_audited(
    client, rate_limiter_enabled, monkeypatch, name, error
):
    """The answer does not depend on the audit log, and the entry is not lost
    for the rest of the window: the next refusal writes it."""
    user = asyncio.run(_insert_user(_new_address("unrecorded")))
    _spend_budget(user.email)
    _fail_once(monkeypatch, name, error)

    unrecorded = _login_from(_network(PER_ADDRESS), user.email)
    assert unrecorded.status_code == 429
    assert _refused_events() == []

    recorded = _login_from(_network(PER_ADDRESS + 1), user.email)
    assert (recorded.status_code, recorded.json()) == (429, unrecorded.json())
    assert [event.actor_user_id for event in _refused_events()] == [user.id]
    assert _counters()[refusal_metric_key("login", RefusalBudget.ADDRESS)] == 2


def test_every_spelling_of_an_address_shares_its_budget_and_its_audit_entry(
    client, rate_limiter_enabled, monkeypatch
):
    """Budget, refusal note and account lookup take the address as the sign-in
    folds it: an entry that could not be written under one spelling is
    written with the next refusal under another, once, linked to the
    account."""
    user = asyncio.run(_insert_user(_new_address("spelling")))
    upper = user.email.upper()
    _spend_budget(upper)
    _fail_once(monkeypatch, "audit_record", None)

    assert _login_from(_network(PER_ADDRESS), upper).status_code == 429
    assert _refused_events() == []

    for n in range(PER_ADDRESS + 1, PER_ADDRESS + 3):
        assert _login_from(_network(n), user.email).status_code == 429
    assert [event.actor_user_id for event in _refused_events()] == [user.id]


def test_neither_counters_nor_audit_entries_keep_an_address_or_an_ip(client, rate_limiter_enabled):
    """Every column of what a refusal leaves behind: no address, nothing
    derived from it, no client IP."""
    user = asyncio.run(_insert_user(_new_address("private")))
    _spend_budget(user.email)
    assert _login_from(_network(PER_ADDRESS), user.email).status_code == 429
    host = f"{_IPV4}20"
    for n in range(PER_IP):
        assert _login_from(host, _new_address(f"private{n}")).status_code == 401
    assert _login_from(host, _new_address("private-over")).status_code == 429

    email = user.email
    local = email.split("@")[0]
    forbidden = {
        email,
        local,
        hashlib.sha256(email.encode("utf-8")).hexdigest(),
        login_attempt_key(email).removeprefix("login:"),
        _IPV4,
        _IPV6,
    }
    rows = _stored_rows()
    assert {row["event_type"] for row in rows if "event_type" in row} >= {_REFUSED}
    for row in rows:
        for column, stored in row.items():
            for value in forbidden:
                assert value not in str(stored), f"{column} keeps {value!r}"
    assert set(_counters()) == {"refused.login.address", "refused.login.ip"}
