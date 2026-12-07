# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin cockpit — auth gating, CRUD and timeseries tests.

Database: the shared Cloud test database (``cloud_db``, tests/support/db.py),
emptied before every test; tests that act as a user override ``get_current_user``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import update

from app.api.routes.auth import get_current_user
from app.api.routes.cockpit import _changeable_user
from app.core.auth import hash_password
from app.db.models import RoleEnum, TierEnum, User
from app.main import app
from tests.support.db import TestSession, cloud_db


_db = cloud_db()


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
