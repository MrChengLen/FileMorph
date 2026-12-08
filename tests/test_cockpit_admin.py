# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin cockpit — auth gating, CRUD and timeseries tests.

Database: the shared Cloud test database (``cloud_db``, tests/support/db.py),
emptied before every test, the audit writer's sessions included; tests that act
as a user override ``get_current_user``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.api.routes.auth import get_current_user
from app.api.routes.cockpit import _AUDITED_FIELDS, PatchUserRequest, _changeable_user, _changes
from app.core import audit as audit_module
from app.core.auth import hash_password
from app.core.config import settings
from app.db.models import AuditEvent, RoleEnum, TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db


_db = cloud_db(audit_module)


@pytest.fixture(autouse=True)
def _drop_user_override():
    yield
    app.dependency_overrides.pop(get_current_user, None)


# ── helpers ────────────────────────────────────────────────────────────────────


async def _insert_user(
    *,
    email: str,
    role: RoleEnum = RoleEnum.user,
    tier: TierEnum = TierEnum.free,
    is_active: bool = True,
    created_at: datetime | None = None,
    deleted_at: datetime | None = None,
    stripe_customer_id: str | None = None,
) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password("test-password"),
            role=role,
            tier=tier,
            is_active=is_active,
            deleted_at=deleted_at,
            stripe_customer_id=stripe_customer_id,
        )
        if created_at is not None:
            user.created_at = created_at
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


async def _load_user(user_id: uuid.UUID) -> User | None:
    async with TestSession() as s:
        return await s.get(User, user_id)


def _act_as(user: User) -> None:
    async def _current_user():
        return user

    app.dependency_overrides[get_current_user] = _current_user


# ── Auth gating ────────────────────────────────────────────────────────────────


# Every cockpit API route, read from the app — a new one is checked without
# touching this list. Each declares its own Depends(require_admin).
# `app.routes` holds unresolved `include_router` wrappers in this FastAPI
# version; `iter_route_contexts` yields the prefixed routes (see
# test_rate_limit_routes.py).
_COCKPIT_ROUTES = sorted(
    (method, ctx.path)
    for ctx in iter_route_contexts(app.routes)
    if isinstance(ctx.original_route, APIRoute) and ctx.path.startswith("/api/v1/cockpit")
    for method in ctx.methods - {"HEAD", "OPTIONS"}
)


def test_the_cockpit_routes_are_found():
    # Guards the parametrisation below against quietly checking nothing.
    assert len(_COCKPIT_ROUTES) >= 6, _COCKPIT_ROUTES


@pytest.mark.parametrize(
    ("method", "path"), _COCKPIT_ROUTES, ids=[f"{m} {p}" for m, p in _COCKPIT_ROUTES]
)
def test_every_cockpit_route_turns_away_non_admins(client, method, path):
    url = path.replace("{user_id}", str(uuid.uuid4()))
    # No override on get_current_user -> real dep runs -> no header -> 401.
    assert client.request(method, url, json={}).status_code == 401
    # A signed-in regular user -> 403.
    _act_as(asyncio.run(_insert_user(email="u@x.test", role=RoleEnum.user)))
    res = client.request(method, url, json={})
    assert res.status_code == 403, res.text
    assert "admin" in res.json()["detail"].lower()


def test_stats_admin_ok_shape(client):
    admin = asyncio.run(_insert_user(email="a@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.get("/api/v1/cockpit/stats")
    assert res.status_code == 200
    data = res.json()
    # Admin himself counts: 1 total, 1 admin role.
    assert data["users"]["total"] == 1
    assert data["users"]["by_role"]["admin"] == 1
    assert data["users"]["by_role"]["user"] == 0
    assert data["users"]["by_tier"]["free"] == 1
    assert data["signups_7d"] == 1
    assert data["operations_total"] == 0
    assert data["failed_24h"] == 0
    assert "active_24h" in data


# ── Users list / filters / pagination ──────────────────────────────────────────


def test_users_list_basic(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="alice@x.test", tier=TierEnum.pro))
    asyncio.run(_insert_user(email="bob@x.test", tier=TierEnum.business))
    _act_as(admin)

    res = client.get("/api/v1/cockpit/users")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 3
    assert data["page"] == 1
    emails = {u["email"] for u in data["items"]}
    assert emails == {"admin@x.test", "alice@x.test", "bob@x.test"}


def test_users_list_filter_by_tier(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="alice@x.test", tier=TierEnum.pro))
    asyncio.run(_insert_user(email="bob@x.test", tier=TierEnum.business))
    _act_as(admin)

    res = client.get("/api/v1/cockpit/users?tier=pro")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["email"] == "alice@x.test"


def test_users_list_search_substring(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="alice@x.test"))
    asyncio.run(_insert_user(email="bob@x.test"))
    _act_as(admin)

    res = client.get("/api/v1/cockpit/users?q=alic")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["email"] == "alice@x.test"


def test_users_list_pagination(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    for i in range(5):
        asyncio.run(_insert_user(email=f"u{i}@x.test"))
    _act_as(admin)

    page1 = client.get("/api/v1/cockpit/users?page=1&limit=2").json()
    page2 = client.get("/api/v1/cockpit/users?page=2&limit=2").json()
    assert page1["total"] == 6 and len(page1["items"]) == 2
    assert page2["total"] == 6 and len(page2["items"]) == 2
    assert {u["email"] for u in page1["items"]} != {u["email"] for u in page2["items"]}


@pytest.mark.parametrize(
    ("params", "status_code"),
    [
        ({"q": "a" * 254}, 200),  # the longest email address there is
        ({"q": "a" * 255}, 422),
        ({"page": 100_000}, 200),
        ({"page": 100_001}, 422),
    ],
)
def test_users_list_caps_the_search_and_the_page(client, params, status_code):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    assert client.get("/api/v1/cockpit/users", params=params).status_code == status_code


# ── Patch / soft-delete ────────────────────────────────────────────────────────


def test_patch_user_changes_tier(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test", tier=TierEnum.free))
    _act_as(admin)

    res = client.patch(
        f"/api/v1/cockpit/users/{target.id}",
        json={"tier": "pro"},
    )
    assert res.status_code == 200
    assert res.json()["tier"] == "pro"

    # Re-list and confirm persisted
    listing = client.get("/api/v1/cockpit/users?q=target").json()
    assert listing["items"][0]["tier"] == "pro"


def test_patch_self_demotion_rejected(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.patch(f"/api/v1/cockpit/users/{admin.id}", json={"role": "user"})
    assert res.status_code == 409
    assert "demote" in res.json()["detail"].lower()


def test_patch_self_deactivate_rejected(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.patch(f"/api/v1/cockpit/users/{admin.id}", json={"is_active": False})
    assert res.status_code == 409


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_invalid_uuid_rejected(client, method):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.request(method, "/api/v1/cockpit/users/not-a-uuid", json={"tier": "pro"})
    assert res.status_code == 400


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_unknown_user_404(client, method):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.request(method, f"/api/v1/cockpit/users/{uuid.uuid4()}", json={"tier": "pro"})
    assert res.status_code == 404


def test_delete_soft_deletes_other_user(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test", is_active=True))
    _act_as(admin)

    res = client.delete(f"/api/v1/cockpit/users/{target.id}")
    assert res.status_code == 200
    assert res.json() == {"id": str(target.id), "is_active": False}

    # is_active should now be false when re-listed without filter
    data = client.get("/api/v1/cockpit/users?q=target").json()
    assert data["items"][0]["is_active"] is False


def test_delete_self_rejected(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)
    res = client.delete(f"/api/v1/cockpit/users/{admin.id}")
    assert res.status_code == 409


# ── Audit log ──────────────────────────────────────────────────────────────────


def _audit_entries() -> list[AuditEvent]:
    async def read() -> list[AuditEvent]:
        async with TestSession() as s:
            return list((await s.execute(select(AuditEvent).order_by(AuditEvent.id))).scalars())

    return asyncio.run(read())


def _first_broken_entry() -> int | None:
    async def verify() -> int | None:
        async with TestSession() as s:
            return await audit_module.verify_chain(s)

    return asyncio.run(verify())


def _assert_names_no_one(entry: AuditEvent, *accounts: User) -> None:
    """The payload is hashed and can never be erased: no id or address."""
    for account in accounts:
        for value in (str(account.id), account.id.hex, account.email, "x.test"):
            assert value not in entry.payload_json, f"{entry.event_type} keeps {value!r}"


def test_no_address_or_id_can_reach_a_change_payload():
    """A change goes into a hashed payload that can never be erased: only the
    tier, the role and the active status. A new field on the request is a
    choice made here, and never the address or the id."""
    assert set(PatchUserRequest.model_fields) == set(_AUDITED_FIELDS)
    assert set(_AUDITED_FIELDS) == {"tier", "role", "is_active"}
    user = User(email="target@x.test", tier=TierEnum.free, role=RoleEnum.user, is_active=True)
    wanted = {"email": "new@x.test", "id": str(uuid.uuid4()), "tier": "pro"}
    assert _changes(user, wanted) == {"tier": {"from": "free", "to": "pro"}}


def test_patch_records_who_changed_what(client):
    """Two linked entries: the first names the account, the second the admin
    and the change. Both names are outside the hash, where deleting the
    account can clear them; the second entry points to the first by its
    hash."""
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test", tier=TierEnum.free))
    _act_as(admin)

    body = {"tier": "pro", "is_active": False, "role": "user"}  # role stays as it is
    res = client.patch(f"/api/v1/cockpit/users/{target.id}", json=body)
    assert res.status_code == 200, res.text

    named, change = _audit_entries()
    assert (named.event_type, named.actor_user_id, named.payload_json) == (
        "cockpit.user.target",
        target.id,
        "{}",
    )
    assert (change.event_type, change.actor_user_id) == ("cockpit.user.updated", admin.id)
    assert json.loads(change.payload_json) == {
        "changes": {
            "tier": {"from": "free", "to": "pro"},
            "is_active": {"from": True, "to": False},
        },
        "target_entry": named.record_hash,
    }
    for entry in (named, change):
        _assert_names_no_one(entry, admin, target)
    assert _first_broken_entry() is None


def test_delete_records_who_deactivated_the_account(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test"))
    _act_as(admin)

    assert client.delete(f"/api/v1/cockpit/users/{target.id}").status_code == 200

    named, change = _audit_entries()
    assert (named.event_type, named.actor_user_id, named.payload_json) == (
        "cockpit.user.target",
        target.id,
        "{}",
    )
    assert (change.event_type, change.actor_user_id) == ("cockpit.user.deactivated", admin.id)
    assert json.loads(change.payload_json) == {
        "changes": {"is_active": {"from": True, "to": False}},
        "target_entry": named.record_hash,
    }
    for entry in (named, change):
        _assert_names_no_one(entry, admin, target)
    assert _first_broken_entry() is None


@pytest.mark.parametrize(
    ("method", "body", "is_active"),
    [("PATCH", {"tier": "free", "is_active": True}, True), ("DELETE", None, False)],
)
def test_a_request_that_changes_nothing_records_nothing(client, method, body, is_active):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test", is_active=is_active))
    _act_as(admin)

    res = client.request(method, f"/api/v1/cockpit/users/{target.id}", json=body)
    assert res.status_code == 200, res.text
    assert _audit_entries() == []


@pytest.mark.parametrize("fail_closed", [True, False])
@pytest.mark.parametrize(
    ("method", "body", "event_type", "made"),
    [
        ("PATCH", {"tier": "pro"}, "cockpit.user.updated", (TierEnum.pro, True)),
        ("DELETE", None, "cockpit.user.deactivated", (TierEnum.free, False)),
    ],
)
def test_a_change_it_cannot_record_is_made_only_without_fail_closed(
    monkeypatch, method, body, event_type, made, fail_closed
):
    """The entries are written before the change commits. When the second
    one fails, AUDIT_FAIL_CLOSED keeps the account as it was and gives the
    admin an error, never a success that was not recorded; without it the
    change goes through. Either way the entry naming the account stands
    alone and the chain stays intact."""
    monkeypatch.setattr(settings, "audit_fail_closed", fail_closed)
    real_hash = audit_module._compute_hash_v2

    def fail_on_the_change(prev_hash, event, occurred_at, canonical):
        if event == event_type:
            raise RuntimeError("audit store unavailable")
        return real_hash(prev_hash, event, occurred_at, canonical)

    monkeypatch.setattr(audit_module, "_compute_hash_v2", fail_on_the_change)
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    target = asyncio.run(_insert_user(email="target@x.test"))
    _act_as(admin)

    with TestClient(app, raise_server_exceptions=False) as raw_client:
        res = raw_client.request(method, f"/api/v1/cockpit/users/{target.id}", json=body)
    row = asyncio.run(_load_user(target.id))
    if fail_closed:
        assert res.status_code == 500
        assert res.json() == {"detail": "Internal server error."}
        assert (row.tier, row.is_active) == (TierEnum.free, True)
    else:
        assert res.status_code == 200, res.text
        assert (row.tier, row.is_active) == made
    assert [entry.event_type for entry in _audit_entries()] == ["cockpit.user.target"]
    assert _first_broken_entry() is None


# ── Deleted accounts kept for the tax records ──────────────────────────────────


def _insert_deleted_user() -> User:
    """A paid account after its deletion (app/core/account_deletion.py): the
    row stays for the tax records, deactivated, with its Stripe customer id."""
    return asyncio.run(
        _insert_user(
            email="gone@x.test",
            tier=TierEnum.pro,
            is_active=False,
            deleted_at=datetime.now(timezone.utc),
            stripe_customer_id="cus_cockpit_test",
        )
    )


@pytest.mark.parametrize("body", [{"is_active": True}, {"role": "admin"}, {"tier": "free"}])
def test_patch_refuses_a_deleted_account(client, body):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    gone = _insert_deleted_user()
    _act_as(admin)

    res = client.patch(f"/api/v1/cockpit/users/{gone.id}", json=body)
    assert res.status_code == 409
    assert "deleted" in res.json()["detail"].lower()

    row = asyncio.run(_load_user(gone.id))
    assert (row.is_active, row.role, row.tier) == (False, RoleEnum.user, TierEnum.pro)


def test_delete_refuses_a_deleted_account(client, caplog):
    """Refused, and logged: the cockpit lists no such account, so the call
    came straight to the API or met a deletion at the same moment."""
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    gone = _insert_deleted_user()
    _act_as(admin)

    with caplog.at_level(logging.WARNING):
        res = client.delete(f"/api/v1/cockpit/users/{gone.id}")
    assert res.status_code == 409
    assert "deleted" in res.json()["detail"].lower()
    expected = f"cockpit.refused_deleted_account admin={admin.id} target={gone.id}"
    assert any(r.getMessage() == expected for r in caplog.records)


def test_the_locked_read_sees_a_deletion_the_session_missed():
    """The sign-in put the admin's own row in the request's session, and a
    select hands back that copy unless it reads the row afresh: a deletion
    committed since must still stop a change to the row."""
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))

    async def change_after_deletion() -> int:
        async with TestSession() as db:
            signed_in = await db.get(User, admin.id)
            # Core, not ORM: the copy in the session stays as the sign-in saw it.
            users = User.__table__
            await db.execute(
                update(users)
                .where(users.c.id == admin.id)
                .values(deleted_at=datetime.now(timezone.utc))
            )
            with pytest.raises(HTTPException) as refused:
                await _changeable_user(db, str(admin.id), signed_in)
            return refused.value.status_code

    assert asyncio.run(change_after_deletion()) == 409


def test_users_list_leaves_out_deleted_accounts_and_sends_no_stripe_id(client):
    """A deleted account kept for the tax records is gone for the cockpit: not
    in the list, its total, the search or a filter. A row carries only what
    the page shows, so no Stripe customer id."""
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    asyncio.run(
        _insert_user(email="paid@x.test", tier=TierEnum.pro, stripe_customer_id="cus_cockpit_live")
    )
    asyncio.run(_insert_user(email="paused@x.test", is_active=False))
    _insert_deleted_user()
    _act_as(admin)

    res = client.get("/api/v1/cockpit/users")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 3
    emails = {row["email"] for row in data["items"]}
    assert emails == {"admin@x.test", "paid@x.test", "paused@x.test"}
    shown = {"id", "email", "tier", "role", "is_active", "created_at"}
    assert all(set(row) == shown for row in data["items"])
    assert "cus_cockpit_live" not in res.text

    found = client.get("/api/v1/cockpit/users?q=gone").json()
    assert (found["total"], found["items"]) == (0, [])
    # The deleted account is deactivated too, yet only the live one is found.
    found = client.get("/api/v1/cockpit/users?is_active=false").json()
    assert (found["total"], [row["email"] for row in found["items"]]) == (1, ["paused@x.test"])


def test_counts_and_signups_leave_out_deleted_accounts(client):
    """The overview's tiles and the signups chart count the accounts the list
    shows: a deleted one, kept for the tax records, counts nowhere."""
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _insert_deleted_user()
    _act_as(admin)

    stats = client.get("/api/v1/cockpit/stats").json()
    assert stats["users"]["total"] == 1
    assert stats["users"]["by_tier"]["pro"] == 0
    assert stats["users"]["by_role"]["user"] == 0
    assert stats["signups_7d"] == 1

    chart = client.get("/api/v1/cockpit/timeseries?metric=signups&bucket=day").json()
    assert sum(point["v"] for point in chart["points"]) == 1


# ── Timeseries ─────────────────────────────────────────────────────────────────


def test_timeseries_signups_by_day(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    now = datetime.now(timezone.utc)
    asyncio.run(_insert_user(email="d1@x.test", created_at=now - timedelta(days=1)))
    asyncio.run(_insert_user(email="d2@x.test", created_at=now - timedelta(days=1)))
    asyncio.run(_insert_user(email="d3@x.test", created_at=now - timedelta(days=3)))
    _act_as(admin)

    res = client.get("/api/v1/cockpit/timeseries?metric=signups&bucket=day")
    assert res.status_code == 200
    data = res.json()
    assert data["metric"] == "signups"
    assert data["bucket"] == "day"
    total = sum(p["v"] for p in data["points"])
    # 4 users created in last 30 days (admin + three inserted).
    assert total == 4


def test_timeseries_empty_range_returns_empty(client):
    admin = asyncio.run(_insert_user(email="admin@x.test", role=RoleEnum.admin))
    _act_as(admin)

    past_from = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
    past_to = (datetime.now(timezone.utc) - timedelta(days=300)).isoformat()
    res = client.get(
        "/api/v1/cockpit/timeseries",
        params={"metric": "signups", "bucket": "day", "from": past_from, "to": past_to},
    )
    assert res.status_code == 200
    assert res.json()["points"] == []
