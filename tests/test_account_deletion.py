# SPDX-License-Identifier: AGPL-3.0-or-later
"""Self-service account deletion — free path (slice c.1) + paid path (slice c.2).

Covers ``docs/gdpr-account-deletion-design.md`` § 11.

Free path (slice c.1):

1. Happy path — free account: ``DELETE /api/v1/auth/account`` with the
   right password, the right ``confirm_email``, ``confirm_word="DELETE"``,
   and a valid bearer JWT returns 204. The user row, related ApiKey and
   Passkey rows, and any related FileJob/UsageRecord rows are removed (SET NULL
   anonymisation is exercised at the schema level by the migration; only
   the User row is checked here on the free path).
2. Confirmation gate uniformity — wrong password / wrong confirm_email
   both return the same 400; wrong confirm_word is a Pydantic 422.
   confirm_email matches as sign-in matches it: in any case of A–Z, and
   only that.
3. Auth gate — no Authorization header → 401.
4. Last-admin guard — sole active admin → 409 whether the confirmation
   matches or not, before any Stripe call; a deleted account kept for the tax
   records is no other admin, even with the admin role.
5. Confirmation email — fire-and-forget; SMTP failure logged, no rollback.
6. Login/forgot-password after deletion are enumeration-safe.
7. Audit / structured-log shape — ``deletion_mode='free'``, ``email_domain``
   only (no plaintext address).

Paid path (slice c.2):

8.  Happy path — Stripe-linked account: ``204``; the ``users`` row is
    **retained** in the restricted state (only ``email`` /
    ``stripe_customer_id`` / ``tier`` / ``created_at`` survive; ``is_active``
    False; ``password_hash`` is the ``DELETED:`` sentinel; ``deleted_at``
    stamped; ``email_verified_at`` / ``preferred_lang`` / ``subscription_status``
    nulled). ApiKey and Passkey rows are removed; FileJob/UsageRecord/
    AiUsageRecord ``user_id`` nulled.
    ``cancel_active_subscriptions`` is called once with the customer id.
9.  Role reset — a paid admin with a peer admin: row retained with
    ``role='user'``.
10. Login after a paid-path delete → 401 with any password (the sentinel
    hash + ``is_active``/``deleted_at`` guards block it).
11. Re-registration of the same email after a paid-path delete → 201, a
    fresh row with a new UUID, ``stripe_customer_id`` NULL, ``tier='free'``;
    the old retained row is untouched (the partial unique index
    ``ix_users_email_lower_active`` lets the two coexist).
12. Stripe error during the cancel-first pass → ``500``; the account is
    unchanged and no confirmation email is sent.
13. ``deletion_mode='tax_retained'`` in the structured log + audit payloads;
    ``deleted_password_sentinel`` is bcrypt-rejected.
14. The restricted state also overwrites what changed after the sign-in
    loaded the row (e.g. an admin role given meanwhile).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
import stripe
from sqlalchemy import select, update

from app.api.routes import auth as auth_route
from app.core import email as email_mod
from app.core.account_deletion import TAX_RETAINED, perform_account_deletion
from app.core.auth import deleted_password_sentinel, hash_password, verify_password
from app.db.models import AiUsageRecord, ApiKey, FileJob, Passkey, RoleEnum, TierEnum, User

from tests.support.db import TestSession, cloud_db, insert_deleted_user


_db = cloud_db()


@pytest.fixture
def mock_send_email(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


@pytest.fixture
def mock_cancel_subs(monkeypatch):
    """Mock the Stripe cancel-first pass. Patched where the deletion
    service imports it (``app.core.account_deletion``), not in
    ``app.core.billing`` — the name is already bound into the service
    module's namespace by import time."""
    mock = AsyncMock()
    monkeypatch.setattr("app.core.account_deletion.cancel_active_subscriptions", mock)
    return mock


# ── Helpers ────────────────────────────────────────────────────────────────────


async def _insert_user(
    *,
    email: str,
    password: str = "initial-password",
    tier: TierEnum = TierEnum.free,
    role: RoleEnum = RoleEnum.user,
    is_active: bool = True,
    stripe_customer_id: str | None = None,
    subscription_status: str | None = None,
    preferred_lang: str | None = None,
    email_verified_at=None,
) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password(password),
            tier=tier,
            role=role,
            is_active=is_active,
            stripe_customer_id=stripe_customer_id,
            subscription_status=subscription_status,
            preferred_lang=preferred_lang,
            email_verified_at=email_verified_at,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


async def _insert_api_key(user_id: uuid.UUID, key_hash: str = "a" * 64) -> ApiKey:
    async with TestSession() as s:
        key = ApiKey(user_id=user_id, key_hash=key_hash, label="test")
        s.add(key)
        await s.commit()
        await s.refresh(key)
        return key


async def _insert_passkey(user_id: uuid.UUID) -> None:
    async with TestSession() as s:
        s.add(Passkey(user_id=user_id, credential_id=user_id.bytes, public_key=b"key"))
        await s.commit()


async def _insert_file_job(user_id: uuid.UUID) -> FileJob:
    async with TestSession() as s:
        job = FileJob(
            user_id=user_id,
            original_name="x.png",
            source_format="png",
            target_format="webp",
            file_size_bytes=123,
        )
        s.add(job)
        await s.commit()
        await s.refresh(job)
        return job


async def _insert_ai_usage(user_id: uuid.UUID) -> AiUsageRecord:
    async with TestSession() as s:
        row = AiUsageRecord(user_id=user_id, operation="redact", credits_charged=1)
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return row


def _login(client, email: str, password: str = "initial-password") -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _delete_body(email: str, password: str = "initial-password") -> dict:
    return {
        "password": password,
        "confirm_email": email,
        "confirm_word": "DELETE",
    }


def _delete(client, email: str, token: str, password: str = "initial-password"):
    return client.request(
        "DELETE",
        "/api/v1/auth/account",
        json=_delete_body(email, password),
        headers={"Authorization": f"Bearer {token}"},
    )


async def _user_exists(email: str) -> bool:
    """Any row with this email (live or tax-retained)."""
    async with TestSession() as s:
        r = await s.execute(select(User).where(User.email == email))
        return r.scalar_one_or_none() is not None


async def _fetch_retained_user(email: str) -> User | None:
    """The single ``deleted_at IS NOT NULL`` row for this email, if any."""
    async with TestSession() as s:
        r = await s.execute(select(User).where(User.email == email, User.deleted_at.is_not(None)))
        return r.scalar_one_or_none()


async def _fetch_live_user(email: str) -> User | None:
    """The single ``deleted_at IS NULL`` row for this email, if any."""
    async with TestSession() as s:
        r = await s.execute(select(User).where(User.email == email, User.deleted_at.is_(None)))
        return r.scalar_one_or_none()


async def _count_users(email: str) -> int:
    async with TestSession() as s:
        r = await s.execute(select(User).where(User.email == email))
        return len(r.scalars().all())


async def _count_api_keys(user_id: uuid.UUID) -> int:
    async with TestSession() as s:
        r = await s.execute(select(ApiKey).where(ApiKey.user_id == user_id))
        return len(r.scalars().all())


async def _passkey_owners() -> list[uuid.UUID]:
    async with TestSession() as s:
        return list(await s.scalars(select(Passkey.user_id)))


async def _linked_user_id(
    model: type[FileJob] | type[AiUsageRecord], row_id: uuid.UUID
) -> uuid.UUID | None:
    async with TestSession() as s:
        r = await s.execute(select(model.user_id).where(model.id == row_id))
        return r.scalar_one()


# ── Free path: happy path ─────────────────────────────────────────────────────


def test_delete_account_checks_the_password_in_a_worker_thread(
    client, mock_send_email, monkeypatch
):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")
    where: list[str] = []

    def spy(plain, hashed):
        try:
            asyncio.get_running_loop()
            where.append("event loop")
        except RuntimeError:
            where.append("worker thread")
        return verify_password(plain, hashed)

    monkeypatch.setattr(auth_route, "verify_password", spy)
    assert _delete(client, "alice@example.com", token).status_code == 204
    assert where == ["worker thread"]


def test_free_path_removes_only_the_accounts_own_passkeys(client, mock_send_email):
    user = asyncio.run(_insert_user(email="alice@example.com"))
    other = asyncio.run(_insert_user(email="bob@example.com"))
    for owner in (user, other):
        asyncio.run(_insert_passkey(owner.id))
    token = _login(client, "alice@example.com")
    assert _delete(client, "alice@example.com", token).status_code == 204
    assert asyncio.run(_passkey_owners()) == [other.id]


# ── Free path: re-confirmation gate uniformity ────────────────────────────────


def test_delete_account_wrong_password_returns_400(client):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")

    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        json={
            "password": "wrong-password",
            "confirm_email": "alice@example.com",
            "confirm_word": "DELETE",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "Confirmation did not match."
    assert asyncio.run(_user_exists("alice@example.com")) is True


def test_delete_account_wrong_confirm_email_returns_400(client):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")

    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        json={
            "password": "initial-password",
            "confirm_email": "bob@example.com",
            "confirm_word": "DELETE",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "Confirmation did not match."
    assert asyncio.run(_user_exists("alice@example.com")) is True


def test_delete_account_takes_confirm_email_in_any_case_of_a_to_z(client, mock_send_email):
    """The address is confirmed as sign-in matches it: whatever the case of
    its letters A–Z."""
    asyncio.run(_insert_user(email="Alice@example.com"))
    token = _login(client, "alice@example.com")

    assert _delete(client, "ALICE@example.com", token).status_code == 204
    assert asyncio.run(_user_exists("Alice@example.com")) is False


def test_delete_account_refuses_confirm_email_of_another_account(client):
    """Only A–Z fold, as at sign-in: ``Ärger@…`` and ``ärger@…`` are two
    accounts, so typing the one while signed in to the other is the mistake
    the field is there to catch. Python's ``lower()`` would have let it pass."""
    asyncio.run(_insert_user(email="\u00e4rger@example.com"))
    asyncio.run(_insert_user(email="\u00c4rger@example.com"))
    token = _login(client, "\u00e4rger@example.com")

    res = _delete(client, "\u00c4rger@example.com", token)
    assert res.status_code == 400
    assert res.json()["detail"] == "Confirmation did not match."
    assert asyncio.run(_user_exists("\u00e4rger@example.com")) is True
    assert asyncio.run(_user_exists("\u00c4rger@example.com")) is True


def test_delete_account_wrong_confirm_word_returns_422(client):
    """Pydantic validates ``confirm_word=='DELETE'`` at the schema layer
    rather than in the handler, so a wrong word is rejected as 422 by
    FastAPI's standard validation pipeline. The handler never runs."""
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")

    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        json={
            "password": "initial-password",
            "confirm_email": "alice@example.com",
            "confirm_word": "delete",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 422
    assert asyncio.run(_user_exists("alice@example.com")) is True


# ── Free path: auth gate ──────────────────────────────────────────────────────


def test_delete_account_without_bearer_returns_401(client):
    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        json=_delete_body("alice@example.com"),
    )
    assert res.status_code == 401


# ── Last-admin guard ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("confirm_email", "password"),
    [
        ("admin@example.com", "initial-password"),
        ("admin@example.com", "wrong-password"),
        ("someone-else@example.com", "initial-password"),
    ],
    ids=["right", "wrong-password", "wrong-address"],
)
def test_delete_account_last_admin_returns_409(client, mock_cancel_subs, confirm_email, password):
    """The only active admin cannot delete the account: the answer is the same
    whether the confirmation matches or not, and nothing is cancelled at
    Stripe."""
    asyncio.run(
        _insert_user(email="admin@example.com", role=RoleEnum.admin, stripe_customer_id="cus_admin")
    )
    token = _login(client, "admin@example.com")

    res = _delete(client, confirm_email, token, password)
    assert res.status_code == 409
    assert res.json()["detail"] == (
        "You are the only active admin. Promote another user to admin before deleting your account."
    )
    mock_cancel_subs.assert_not_awaited()
    assert asyncio.run(_user_exists("admin@example.com")) is True


def test_a_deleted_account_does_not_count_as_another_admin(client):
    """Only admins who can still sign in count. A deleted account kept for the
    tax records is none, even with the admin role and switched back on."""
    asyncio.run(_insert_user(email="admin@example.com", role=RoleEnum.admin))
    asyncio.run(insert_deleted_user("gone@example.com", role=RoleEnum.admin, is_active=True))
    token = _login(client, "admin@example.com")

    res = _delete(client, "admin@example.com", token)
    assert res.status_code == 409
    assert asyncio.run(_user_exists("admin@example.com")) is True


def test_delete_account_admin_with_peer_succeeds(client, mock_send_email):
    """Promoting a second admin first lets the original admin succeed."""
    asyncio.run(_insert_user(email="admin1@example.com", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="admin2@example.com", role=RoleEnum.admin))
    token = _login(client, "admin1@example.com")

    res = _delete(client, "admin1@example.com", token)
    assert res.status_code == 204
    assert asyncio.run(_user_exists("admin1@example.com")) is False
    assert asyncio.run(_user_exists("admin2@example.com")) is True


def test_delete_account_admin_with_peer_needs_the_right_confirmation(client):
    """An admin who is not the only one confirms like everybody else."""
    asyncio.run(_insert_user(email="admin1@example.com", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="admin2@example.com", role=RoleEnum.admin))
    token = _login(client, "admin1@example.com")

    for email, password in [
        ("admin1@example.com", "wrong-password"),
        ("admin2@example.com", "initial-password"),
    ]:
        res = _delete(client, email, token, password)
        assert res.status_code == 400
        assert res.json()["detail"] == "Confirmation did not match."
    assert asyncio.run(_user_exists("admin1@example.com")) is True
    assert asyncio.run(_user_exists("admin2@example.com")) is True


def test_the_admins_are_counted_once_the_password_is_checked(client, monkeypatch):
    """The check takes a moment. An admin whose only peer loses the role
    meanwhile is the last one."""
    asyncio.run(_insert_user(email="admin1@example.com", role=RoleEnum.admin))
    asyncio.run(_insert_user(email="admin2@example.com", role=RoleEnum.admin))
    token = _login(client, "admin1@example.com")

    async def demote_the_peer():
        async with TestSession() as s:
            await s.execute(
                update(User).where(User.email == "admin2@example.com").values(role=RoleEnum.user)
            )
            await s.commit()

    def check_while_the_peer_goes(plain, hashed):
        asyncio.run(demote_the_peer())
        return verify_password(plain, hashed)

    monkeypatch.setattr(auth_route, "verify_password", check_while_the_peer_goes)

    assert _delete(client, "admin1@example.com", token).status_code == 409
    assert asyncio.run(_user_exists("admin1@example.com")) is True


# ── Free path: confirmation email ─────────────────────────────────────────────


def test_delete_account_sends_confirmation_email(client, mock_send_email):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")

    # Accept-Language pins the confirmation-email locale to EN (default is de).
    res = client.request(
        "DELETE",
        "/api/v1/auth/account",
        json=_delete_body("alice@example.com"),
        headers={"Authorization": f"Bearer {token}", "Accept-Language": "en"},
    )
    assert res.status_code == 204
    mock_send_email.assert_awaited_once()
    kwargs = mock_send_email.await_args.kwargs
    assert kwargs["to"] == "alice@example.com"
    assert "deleted" in kwargs["subject"].lower()
    assert "alice@example.com" in kwargs["text"]
    # Free path → no tax-retention paragraph.
    assert "HGB" not in kwargs["text"]
    assert "HGB" not in kwargs["html"]


def test_delete_account_smtp_failure_does_not_roll_back(client, monkeypatch):
    """SMTP down at delete-time → row is still gone. The account was
    already removed before the email send; the email is informational."""
    failing = AsyncMock(side_effect=email_mod.EmailSendError("smtp down"))
    monkeypatch.setattr(email_mod, "send_email", failing)

    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")

    res = _delete(client, "alice@example.com", token)
    assert res.status_code == 204
    assert res.content == b""
    assert asyncio.run(_user_exists("alice@example.com")) is False


# ── Post-delete enumeration safety (free path) ────────────────────────────────


def test_login_after_deletion_is_enumeration_safe(client, mock_send_email):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")
    assert _delete(client, "alice@example.com", token).status_code == 204

    res = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "initial-password"},
    )
    assert res.status_code == 401
    assert "invalid" in res.json()["detail"].lower()


def test_forgot_password_after_deletion_is_enumeration_safe(client, mock_send_email):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")
    _delete(client, "alice@example.com", token)
    mock_send_email.reset_mock()

    res = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "alice@example.com"},
    )
    assert res.status_code == 200
    assert "if this email exists" in res.json()["message"].lower()
    mock_send_email.assert_not_awaited()


# ── Free path: structured-log shape ───────────────────────────────────────────


def test_failed_confirmation_email_logs_the_domain_only(client, monkeypatch, caplog):
    """An SMTP error can name the recipient. send_email no longer chains it
    onto EmailSendError; should one ever be chained again, the route still
    logs the domain without the traceback (defence in depth)."""

    async def _refused(**kwargs):
        try:
            raise RuntimeError(f"recipient refused: {kwargs['to']}")
        except RuntimeError as exc:
            raise email_mod.EmailSendError("SMTP delivery failed") from exc

    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")
    monkeypatch.setattr(email_mod, "send_email", _refused)
    with caplog.at_level(logging.INFO):
        assert _delete(client, "alice@example.com", token).status_code == 204

    [failed] = [r for r in caplog.records if "confirmation email failed" in r.getMessage()]
    assert failed.exc_info is None
    assert "example.com" in failed.getMessage()
    assert "alice@example.com" not in caplog.text


def test_free_path_logs_deletion_mode_free(client, mock_send_email, caplog):
    asyncio.run(_insert_user(email="alice@example.com"))
    token = _login(client, "alice@example.com")
    with caplog.at_level(logging.INFO):
        assert _delete(client, "alice@example.com", token).status_code == 204

    recs = [r for r in caplog.records if r.getMessage() == "account_deletion"]
    assert len(recs) == 1
    assert recs[0].deletion_mode == "free"
    assert recs[0].email_domain == "example.com"
    # No plaintext address anywhere in the record.
    assert "alice@example.com" not in str(recs[0].__dict__)


# ── Paid path: happy path (restricted/tax-retained delete) ────────────────────


def test_paid_path_retains_restricted_row(client, mock_send_email, mock_cancel_subs):
    user = asyncio.run(
        _insert_user(
            email="paid@example.com",
            tier=TierEnum.pro,
            stripe_customer_id="cus_test_paid",
            subscription_status="active",
            preferred_lang="en",
        )
    )
    api_key = asyncio.run(_insert_api_key(user.id))
    other = asyncio.run(_insert_user(email="other@example.com"))
    for owner in (user, other):
        asyncio.run(_insert_passkey(owner.id))
    job = asyncio.run(_insert_file_job(user.id))
    ai_row = asyncio.run(_insert_ai_usage(user.id))
    token = _login(client, "paid@example.com")

    res = _delete(client, "paid@example.com", token)
    assert res.status_code == 204, res.text

    # Stripe cancel-first ran exactly once with the customer id.
    mock_cancel_subs.assert_awaited_once_with("cus_test_paid")

    # The users row is RETAINED in the restricted state.
    retained = asyncio.run(_fetch_retained_user("paid@example.com"))
    assert retained is not None
    assert retained.id == user.id
    assert retained.is_active is False
    assert retained.password_hash.startswith("DELETED:")
    assert retained.deleted_at is not None
    assert retained.role == RoleEnum.user
    # Kept for the HGB §257 / AO §147 record:
    assert retained.email == "paid@example.com"
    assert retained.stripe_customer_id == "cus_test_paid"
    assert retained.tier == TierEnum.pro
    # Nulled:
    assert retained.email_verified_at is None
    assert retained.preferred_lang is None
    assert retained.subscription_status is None

    # ApiKeys and passkeys removed; FileJob and AI usage anonymised.
    assert asyncio.run(_count_api_keys(user.id)) == 0
    assert asyncio.run(_passkey_owners()) == [other.id]
    assert asyncio.run(_linked_user_id(FileJob, job.id)) is None
    assert asyncio.run(_linked_user_id(AiUsageRecord, ai_row.id)) is None
    # ApiKey row itself is gone (CASCADE equivalent done explicitly).
    assert api_key.id is not None  # sanity: it existed before

    # Confirmation email includes the tax-retention paragraph.
    mock_send_email.assert_awaited_once()
    assert "HGB" in mock_send_email.await_args.kwargs["text"]


def test_paid_path_admin_with_peer_resets_role(client, mock_send_email, mock_cancel_subs):
    asyncio.run(
        _insert_user(
            email="paidadmin@example.com",
            role=RoleEnum.admin,
            stripe_customer_id="cus_admin",
        )
    )
    asyncio.run(_insert_user(email="keeper@example.com", role=RoleEnum.admin))
    token = _login(client, "paidadmin@example.com")

    assert _delete(client, "paidadmin@example.com", token).status_code == 204

    retained = asyncio.run(_fetch_retained_user("paidadmin@example.com"))
    assert retained is not None
    assert retained.role == RoleEnum.user
    # The peer admin is untouched.
    keeper = asyncio.run(_fetch_live_user("keeper@example.com"))
    assert keeper is not None and keeper.role == RoleEnum.admin and keeper.is_active is True


def test_paid_path_overwrites_what_changed_since_the_sign_in(mock_cancel_subs):
    """The sign-in put the row in the request's session, and SQLAlchemy leaves
    out of an UPDATE every column whose new value equals the one it loaded. A
    change committed since (the admin role, a confirmed address, a language, a
    subscription status) must still give way to the restricted state."""
    user = asyncio.run(_insert_user(email="paid@example.com", stripe_customer_id="cus_stale"))

    async def delete_with_the_sign_in_copy() -> None:
        async with TestSession() as db:
            signed_in = await db.get(User, user.id)
            # Core, not ORM: the copy in the session stays as the sign-in saw it.
            users = User.__table__
            await db.execute(
                update(users)
                .where(users.c.id == user.id)
                .values(
                    role=RoleEnum.admin,
                    email_verified_at=datetime.now(timezone.utc),
                    preferred_lang="de",
                    subscription_status="active",
                )
            )
            await perform_account_deletion(db, signed_in, TAX_RETAINED)

    asyncio.run(delete_with_the_sign_in_copy())

    retained = asyncio.run(_fetch_retained_user("paid@example.com"))
    assert retained is not None
    assert retained.password_hash.startswith("DELETED:")
    assert retained.deleted_at is not None
    assert (
        retained.is_active,
        retained.role,
        retained.email_verified_at,
        retained.preferred_lang,
        retained.subscription_status,
    ) == (False, RoleEnum.user, None, None, None)


def test_login_after_paid_path_delete_returns_401(client, mock_send_email, mock_cancel_subs):
    asyncio.run(_insert_user(email="paid@example.com", stripe_customer_id="cus_x"))
    token = _login(client, "paid@example.com")
    assert _delete(client, "paid@example.com", token).status_code == 204

    # Old correct password — still 401 (sentinel hash + is_active/deleted_at guards).
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "paid@example.com", "password": "initial-password"},
    )
    assert res.status_code == 401
    # Any password — also 401.
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "paid@example.com", "password": "whatever-else"},
    )
    assert res.status_code == 401


def test_reregister_same_email_after_paid_path_delete(client, mock_send_email, mock_cancel_subs):
    old = asyncio.run(_insert_user(email="paid@example.com", stripe_customer_id="cus_old"))
    token = _login(client, "paid@example.com")
    assert _delete(client, "paid@example.com", token).status_code == 204

    # Re-register the same email — allowed by the partial unique index.
    res = client.post(
        "/api/v1/auth/register",
        json={"email": "paid@example.com", "password": "brand-new-pw-123"},
    )
    assert res.status_code == 201, res.text

    # Two rows now: the retained old one + the fresh live one.
    assert asyncio.run(_count_users("paid@example.com")) == 2
    fresh = asyncio.run(_fetch_live_user("paid@example.com"))
    assert fresh is not None
    assert fresh.id != old.id
    assert fresh.stripe_customer_id is None
    assert fresh.tier == TierEnum.free
    assert fresh.deleted_at is None
    # The retained row is untouched.
    retained = asyncio.run(_fetch_retained_user("paid@example.com"))
    assert (
        retained is not None and retained.id == old.id and retained.stripe_customer_id == "cus_old"
    )

    # The fresh account can log in with its new password.
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "paid@example.com", "password": "brand-new-pw-123"},
        ).status_code
        == 200
    )


# ── Paid path: Stripe error aborts the whole thing ───────────────────────────


def test_paid_path_stripe_error_returns_500_and_leaves_account_unchanged(
    client, mock_send_email, monkeypatch
):
    monkeypatch.setattr(
        "app.core.account_deletion.cancel_active_subscriptions",
        AsyncMock(side_effect=stripe.error.StripeError("boom")),
    )
    user = asyncio.run(_insert_user(email="paid@example.com", stripe_customer_id="cus_fail"))
    api_key = asyncio.run(_insert_api_key(user.id))
    token = _login(client, "paid@example.com")

    res = _delete(client, "paid@example.com", token)
    assert res.status_code == 500
    assert "unchanged" in res.json()["detail"].lower()

    # Nothing was written: the row is exactly as before.
    live = asyncio.run(_fetch_live_user("paid@example.com"))
    assert live is not None
    assert live.is_active is True
    assert live.deleted_at is None
    assert not live.password_hash.startswith("DELETED:")
    assert live.stripe_customer_id == "cus_fail"
    assert asyncio.run(_count_api_keys(user.id)) == 1
    assert api_key.id is not None
    # No confirmation email on the abort path.
    mock_send_email.assert_not_awaited()


# ── Paid path: structured-log shape ───────────────────────────────────────────


def test_paid_path_logs_deletion_mode_tax_retained(
    client, mock_send_email, mock_cancel_subs, caplog
):
    asyncio.run(_insert_user(email="paid@example.com", stripe_customer_id="cus_log"))
    token = _login(client, "paid@example.com")
    with caplog.at_level(logging.INFO):
        assert _delete(client, "paid@example.com", token).status_code == 204

    recs = [r for r in caplog.records if r.getMessage() == "account_deletion"]
    assert len(recs) == 1
    assert recs[0].deletion_mode == "tax_retained"
    assert recs[0].email_domain == "example.com"
    assert "paid@example.com" not in str(recs[0].__dict__)


# ── Unit: the deleted-password sentinel ───────────────────────────────────────


def test_deleted_password_sentinel_is_bcrypt_rejected():
    s1 = deleted_password_sentinel()
    s2 = deleted_password_sentinel()
    assert s1.startswith("DELETED:")
    assert s1 != s2  # random suffix — two deleted rows never collide
    # bcrypt cannot parse it → verify returns False without raising.
    assert verify_password("anything", s1) is False
    assert verify_password("", s1) is False


# ── Dashboard: the "Danger zone" control ──────────────────────────────────────


def test_dashboard_renders_danger_zone(client, accounts_on):
    """The Danger Zone card + the three-field confirm form are in the
    /dashboard markup. Server-side /dashboard is unauthenticated (the JS
    does the auth redirect), so a bare GET on an instance with accounts
    returns the rendered template.
    The danger-button recipe is pinned so a macro refactor can't quietly
    re-style the destructive control."""
    res = client.get("/dashboard")
    assert res.status_code == 200
    text = res.text
    assert 'id="delete-account-btn"' in text
    assert 'id="delete-confirm-form"' in text
    assert 'id="delete-confirm-submit"' in text
    assert 'id="delete-confirm-email"' in text
    assert 'id="delete-confirm-password"' in text
    assert 'id="delete-confirm-word"' in text
    # The danger variant of the button macro: red outline, no hover.
    assert 'data-variant="danger"' in text
    assert "border border-red-900 text-red-400" in text
