# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adding passkeys to an account, signing in with one, renaming and removing
them (``app/api/routes/passkeys.py``).

A ``PasskeyDevice`` stands in for the browser and the device behind it. What
the device's answer has to get right is covered in ``test_passkeys.py``; here
it is what the routes make of it: whose passkey it is, what it takes to add
one, how often an answer counts, who is told and what is recorded.

The limits are in ``test_rate_limit_routes.py``, what needs a real PostgreSQL
(two requests at once) in ``test_audit_postgres.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from fido2.utils import websafe_encode
from httpx import Response
from sqlalchemy import func, select, update

from app.api.routes.passkeys import MAX_PASSKEYS
from app.core import audit as audit_module
from app.core import email as email_mod
from app.core import tokens
from app.core.auth import hash_password
from app.core.config import settings
from app.core.tokens import (
    create_access_token,
    create_password_reset_token,
    password_hash_version,
)
from app.db.base import get_db
from app.db.models import AuditEvent, Passkey, User
from app.main import app
from tests.support import passkey_device
from tests.support.db import TestSession, cloud_db
from tests.support.passkey_device import USER_PRESENT, PasskeyDevice, sign_in, sign_in_body

_AUTH = "/api/v1/auth"
_PASSWORD = "initial-password"
_GOOGLE = "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4"

_db = cloud_db(audit_module)


@pytest.fixture(autouse=True)
def mail(monkeypatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


# ── Helpers ───────────────────────────────────────────────────────────────────


def _user(email: str = "owner@example.com", **fields: Any) -> User:
    async def _insert() -> User:
        async with TestSession() as s:
            user = User(email=email, password_hash=hash_password(_PASSWORD), **fields)
            s.add(user)
            await s.commit()
            return user

    return asyncio.run(_insert())


def _change(user: User, **values: Any) -> None:
    async def _update() -> None:
        async with TestSession() as s:
            await s.execute(update(User).where(User.id == user.id).values(**values))
            await s.commit()

    asyncio.run(_update())


def _reload(user: User) -> User:
    async def _get() -> User:
        async with TestSession() as s:
            return await s.get_one(User, user.id)

    return asyncio.run(_get())


def _fill(user: User, count: int) -> None:
    """Give the account ``count`` more passkeys, made by no device."""

    async def _insert() -> None:
        async with TestSession() as s:
            s.add_all(
                Passkey(user_id=user.id, credential_id=uuid.uuid4().bytes, public_key=b"key")
                for _ in range(count)
            )
            await s.commit()

    asyncio.run(_insert())


def _stored() -> int:
    async def _count() -> int:
        async with TestSession() as s:
            return await s.scalar(select(func.count()).select_from(Passkey))

    return asyncio.run(_count())


def _events() -> list[tuple[str, uuid.UUID | None, dict[str, Any]]]:
    async def _query() -> list[AuditEvent]:
        async with TestSession() as s:
            return list((await s.scalars(select(AuditEvent).order_by(AuditEvent.id))).all())

    return [
        (event.event_type, event.actor_user_id, json.loads(event.payload_json))
        for event in asyncio.run(_query())
    ]


def _session(user: User) -> dict[str, str]:
    token = create_access_token(str(user.id), phv=password_hash_version(user.password_hash))
    return {"Authorization": f"Bearer {token}"}


def _ask_to_add(client: TestClient, user: User, password: str = _PASSWORD) -> Response:
    return passkey_device.ask_to_add(client, _session(user), password)


def _add(
    client: TestClient,
    user: User,
    device: PasskeyDevice,
    asked: dict[str, Any] | None = None,
    **wrong: Any,
) -> Response:
    asked = asked or _ask_to_add(client, user).json()
    return passkey_device.add(client, _session(user), asked, device, **wrong)


def _device_of(client: TestClient, user: User, **kwargs: Any) -> PasskeyDevice:
    """A device whose passkey the account has."""
    device = PasskeyDevice(**kwargs)
    res = _add(client, user, device)
    assert res.status_code == 201, res.text
    return device


def _list(client: TestClient, user: User) -> list[dict[str, Any]]:
    res = client.get(f"{_AUTH}/passkeys", headers=_session(user))
    assert res.status_code == 200, res.text
    return res.json()


def _signed_in_as(client: TestClient, res: Response) -> str:
    assert res.status_code == 200, res.text
    me = client.get(
        f"{_AUTH}/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
    )
    assert me.status_code == 200, me.text
    return me.json()["email"]


def _code(res: Response) -> str | None:
    return res.headers.get("X-FileMorph-Error-Code")


# ── Adding one and signing in ─────────────────────────────────────────────────


def test_a_passkey_signs_in_next_to_the_password(client):
    user = _user()
    device = PasskeyDevice()
    res = _add(client, user, device)
    assert res.status_code == 201, res.text
    added = res.json()
    assert added.pop("id") and added.pop("created_at")
    assert added == {
        "credential_id": websafe_encode(device.credential_id),
        "label": "",
        "last_used_at": None,
    }
    assert _list(client, user) == [res.json()]

    signed_in = sign_in(client, device)
    assert _signed_in_as(client, signed_in) == user.email
    refreshed = client.post(
        f"{_AUTH}/refresh", json={"refresh_token": signed_in.json()["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    (passkey,) = _list(client, user)
    assert passkey["last_used_at"]

    by_password = client.post(f"{_AUTH}/login", json={"email": user.email, "password": _PASSWORD})
    assert _signed_in_as(client, by_password) == user.email


def test_passkeys_are_listed_in_the_order_they_were_added(client):
    user = _user()

    async def _insert() -> None:
        async with TestSession() as s:
            s.add_all(
                Passkey(
                    user_id=user.id,
                    credential_id=str(day).encode(),
                    public_key=b"key",
                    label=f"January {day}",
                    created_at=datetime(2027, 1, day, tzinfo=timezone.utc),
                )
                for day in (8, 6, 7)
            )
            await s.commit()

    asyncio.run(_insert())
    listed = [passkey["label"] for passkey in _list(client, user)]
    assert listed == ["January 6", "January 7", "January 8"]


def test_a_device_hears_which_passkeys_the_account_has(client):
    user, stranger = _user(), _user("stranger@example.com")
    device = _device_of(client, user)
    _device_of(client, stranger)
    asked = _ask_to_add(client, user).json()["options"]["excludeCredentials"]
    assert [known["id"] for known in asked] == [websafe_encode(device.credential_id)]


def test_adding_takes_the_password(client):
    """The session alone is not enough. 400, not 401: the page takes a 401 for
    the end of the session."""
    user = _user()
    res = _ask_to_add(client, user, password="not-the-password")
    assert res.status_code == 400, res.text
    assert res.json() == {"detail": "That password is wrong."}
    assert _events() == [("auth.passkey.failure", user.id, {})]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "passkeys", None),
        ("POST", "passkeys/options", {"password": _PASSWORD}),
        ("POST", "passkeys", {"state": "x"}),
        ("PATCH", f"passkeys/{uuid.UUID(int=1)}", {"label": "Phone"}),
        ("DELETE", f"passkeys/{uuid.UUID(int=1)}", None),
    ],
)
def test_the_passkeys_of_an_account_need_a_session(client, method, path, body):
    assert client.request(method, f"{_AUTH}/{path}", json=body).status_code == 401


# ── Whose passkey it is ───────────────────────────────────────────────────────


def test_another_account_can_neither_see_nor_change_a_passkey(client):
    owner, stranger = _user(), _user("stranger@example.com")
    device = _device_of(client, owner)
    (passkey,) = _list(client, owner)
    url = f"{_AUTH}/passkeys/{passkey['id']}"

    assert _list(client, stranger) == []
    renamed = client.patch(url, json={"label": "Mine now"}, headers=_session(stranger))
    assert renamed.status_code == 404, renamed.text
    assert client.delete(url, headers=_session(stranger)).status_code == 404

    assert _list(client, owner) == [passkey]
    assert _signed_in_as(client, sign_in(client, device)) == owner.email


def test_a_passkey_belongs_to_one_account(client):
    """The device that has one is told so and makes no second; an answer that
    brings the same one again changes nothing."""
    owner, stranger = _user(), _user("stranger@example.com")
    device = _device_of(client, owner)
    for user in (owner, stranger):
        res = _add(client, user, device)
        assert (res.status_code, _code(res)) == (409, "passkey_exists"), res.text
    assert _stored() == 1
    device.user_handle = owner.id.bytes
    assert _signed_in_as(client, sign_in(client, device)) == owner.email


def _unknown(client: TestClient, user: User) -> PasskeyDevice:
    device = PasskeyDevice()
    device.user_handle = user.id.bytes
    return device


def _with_another_key(client: TestClient, user: User) -> PasskeyDevice:
    device = PasskeyDevice(credential_id=_device_of(client, user).credential_id)
    device.user_handle = user.id.bytes
    return device


def _naming_another_account(client: TestClient, user: User) -> PasskeyDevice:
    device = _device_of(client, user)
    device.user_handle = _user("stranger@example.com").id.bytes
    return device


def _of_a_deactivated_account(client: TestClient, user: User) -> PasskeyDevice:
    device = _device_of(client, user)
    _change(user, is_active=False)
    return device


def _of_a_deleted_account(client: TestClient, user: User) -> PasskeyDevice:
    """Its passkeys are gone; ``deleted_at`` alone must be enough as well."""
    device = _device_of(client, user)
    _change(user, deleted_at=func.now())
    return device


@pytest.mark.parametrize(
    ("device_of", "on_record"),
    [
        (_unknown, False),
        (_with_another_key, True),
        (_naming_another_account, True),
        (_of_a_deactivated_account, False),
        (_of_a_deleted_account, False),
    ],
)
def test_a_refused_sign_in_does_not_say_why(client, device_of, on_record):
    """One answer for every cause. The audit log names the account only if a
    live one was found, as for a wrong password."""
    user = _user()
    device = device_of(client, user)
    before = len(_events())
    res = sign_in(client, device)
    assert res.status_code == 401
    assert res.json() == {
        "detail": "Signing in with this passkey did not work. Try again, or use your password."
    }
    assert _events()[before:] == [
        ("auth.login.failure", user.id if on_record else None, {"method": "passkey"})
    ]


def test_the_log_says_why_a_sign_in_was_refused(client, caplog):
    """The answers themselves are fine here; for one that is not, see
    ``test_passkeys.py``."""
    device, unknown = _device_of(client, _user()), PasskeyDevice()
    with caplog.at_level(logging.INFO, logger="app.api.routes.passkeys"):
        assert sign_in(client, unknown).status_code == 401
        body = sign_in_body(client, device)
        answers = [client.post(f"{_AUTH}/passkey-login", json=body) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [200, 401]
    assert [r.getMessage() for r in caplog.records if "refused" in r.getMessage()] == [
        "Passkey refused: no live account has it",
        "Passkey refused: the answer was used before, or the passkey is gone",
    ]


# ── How often an answer counts ────────────────────────────────────────────────


def test_an_answer_signs_in_only_once(client):
    user = _user()
    device = _device_of(client, user)
    earlier, body = sign_in_body(client, device), sign_in_body(client, device)
    assert _signed_in_as(client, client.post(f"{_AUTH}/passkey-login", json=body)) == user.email
    for spent in (body, earlier):  # one asked for before the sign-in is spent too
        assert client.post(f"{_AUTH}/passkey-login", json=spent).status_code == 401
    assert _signed_in_as(client, sign_in(client, device)) == user.email


def test_an_answer_that_comes_too_late_is_refused(client, monkeypatch):
    user = _user()
    device = _device_of(client, user)
    monkeypatch.setattr(tokens, "PASSKEY_TOKEN_EXPIRE_MINUTES", 0)
    for res in (sign_in(client, device), _add(client, user, PasskeyDevice())):
        assert (res.status_code, _code(res)) == (400, "passkey_state_invalid"), res.text
    assert _stored() == 1


def test_an_answer_counts_only_for_what_was_asked(client):
    """Every other state is refused: one for signing in, another account's, and
    one from before the password changed."""
    user, stranger = _user(), _user("stranger@example.com")
    before = _ask_to_add(client, user).json()
    to_sign_in = client.post(f"{_AUTH}/passkey-login/options").json()["state"]
    _change(user, password_hash=hash_password("another-password"))
    fresh = _reload(user)
    asked = _ask_to_add(client, fresh, "another-password").json()
    of_a_stranger = _ask_to_add(client, stranger).json()

    for other in (
        {**asked, "state": to_sign_in},
        {**asked, "state": "junk"},
        of_a_stranger,
        before,
    ):
        res = _add(client, fresh, PasskeyDevice(), other)
        assert (res.status_code, _code(res)) == (400, "passkey_state_invalid"), res.text
    assert _stored() == 0

    device = PasskeyDevice()
    assert _add(client, fresh, device, asked).status_code == 201
    body = {**sign_in_body(client, device), "state": asked["state"]}
    res = client.post(f"{_AUTH}/passkey-login", json=body)
    assert (res.status_code, _code(res)) == (400, "passkey_state_invalid"), res.text


def test_a_new_passkey_that_fails_the_checks_is_not_stored(client, mail):
    user = _user()
    for wrong in ({"origin": "https://evil.example"}, {"flags": USER_PRESENT}):
        res = _add(client, user, PasskeyDevice(), **wrong)
        assert (res.status_code, _code(res)) == (400, "passkey_rejected"), res.text
    assert _stored() == 0
    assert _events() == []
    mail.assert_not_awaited()


# ── What a request may bring ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("part", "longest"),
    [("rawId", 1364), ("clientDataJSON", 4096), ("attestationObject", 16384)],
)
def test_an_overlong_new_passkey_is_refused_before_it_is_read(client, part, longest):
    user = _user()
    asked = _ask_to_add(client, user).json()
    for length in (longest, longest + 1):
        credential = PasskeyDevice().create(asked["options"])
        _replace(credential, part, "A" * length)
        res = client.post(
            f"{_AUTH}/passkeys",
            json={"state": asked["state"], "credential": credential},
            headers=_session(user),
        )
        assert (res.status_code == 422) is (length > longest), (length, res.text)


@pytest.mark.parametrize(
    ("part", "longest"),
    [
        ("rawId", 1364),
        ("clientDataJSON", 4096),
        ("authenticatorData", 2048),
        ("signature", 2048),
        ("userHandle", 2048),
    ],
)
def test_an_overlong_sign_in_is_refused_before_it_is_read(client, part, longest):
    device = _device_of(client, _user())
    for length, answer in ((longest, 401), (longest + 1, 422)):
        body = sign_in_body(client, device)
        _replace(body["credential"], part, "A" * length)
        res = client.post(f"{_AUTH}/passkey-login", json=body)
        assert res.status_code == answer, (length, res.text)


def _replace(credential: dict[str, Any], part: str, value: str) -> None:
    holder = credential if part in credential else credential["response"]
    holder[part] = value


def test_the_longest_credential_id_fits(client):
    user = _user()
    device = _device_of(client, user, credential_id=b"x" * 1023)
    assert _signed_in_as(client, sign_in(client, device)) == user.email


def test_an_account_has_at_most_ten_passkeys(client):
    """Counted when the device is asked and again when the passkey arrives."""
    user, stranger = _user(), _user("stranger@example.com")
    _fill(user, MAX_PASSKEYS - 1)
    asked = _ask_to_add(client, user).json()
    assert _add(client, user, PasskeyDevice(), asked).status_code == 201

    for res in (_ask_to_add(client, user), _add(client, user, PasskeyDevice(), asked)):
        assert (res.status_code, _code(res)) == (409, "passkey_limit"), res.text
        assert res.json()["max"] == MAX_PASSKEYS == 10
    assert _stored() == MAX_PASSKEYS
    assert _add(client, stranger, PasskeyDevice()).status_code == 201


# ── Names ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ("Phone", "Phone"),
        ("  My \t new\nphone ", "My new phone"),
        ("Lenas Händy 👩‍💻", "Lenas Händy 👩‍💻"),
        ("<b>Phone</b>", "<b>Phone</b>"),
        ("x" * 100, "x" * 100),
    ],
)
def test_a_passkey_can_be_renamed(client, typed, shown):
    user = _user()
    _device_of(client, user)
    (passkey,) = _list(client, user)
    res = client.patch(
        f"{_AUTH}/passkeys/{passkey['id']}", json={"label": typed}, headers=_session(user)
    )
    assert res.status_code == 200, res.text
    assert res.json() == {**passkey, "label": shown}
    assert _list(client, user) == [res.json()]


@pytest.mark.parametrize(
    "typed", ["", " \t ", "\u200b", "\u200b \u200b", "x" * 101, "a\x00b", "a\x1bb", None]
)
def test_a_name_that_shows_nothing_or_breaks_something_is_refused(client, typed):
    user = _user()
    _device_of(client, user)
    (passkey,) = _list(client, user)
    res = client.patch(
        f"{_AUTH}/passkeys/{passkey['id']}", json={"label": typed}, headers=_session(user)
    )
    assert res.status_code == 422, res.text
    assert _list(client, user) == [passkey]


@pytest.mark.parametrize(
    ("language", "label"),
    [("en", "Google Password Manager"), ("de", "Google Passwortmanager")],
)
def test_the_app_that_keeps_it_gives_the_first_name(client, language, label):
    """In the language of the account's mails, else in the browser's."""
    chosen = _user(preferred_lang=language)
    asked = _ask_to_add(client, chosen).json()
    assert _add(client, chosen, PasskeyDevice(aaguid=_GOOGLE), asked).json()["label"] == label

    user = _user("other@example.com")
    asked = _ask_to_add(client, user).json()
    res = client.post(
        f"{_AUTH}/passkeys",
        json={
            "state": asked["state"],
            "credential": PasskeyDevice(aaguid=_GOOGLE).create(asked["options"]),
        },
        headers={**_session(user), "Accept-Language": language},
    )
    assert res.json()["label"] == label, res.text


# ── Losing them ───────────────────────────────────────────────────────────────


def test_a_removed_passkey_no_longer_signs_in(client):
    """Sessions go on, also the one it started: a password reset ends those."""
    user = _user()
    lost, kept = _device_of(client, user), _device_of(client, user)
    started = sign_in(client, lost)
    (removed,) = [
        passkey
        for passkey in _list(client, user)
        if passkey["credential_id"] == websafe_encode(lost.credential_id)
    ]
    url = f"{_AUTH}/passkeys/{removed['id']}"
    assert client.delete(url, headers=_session(user)).status_code == 204
    assert client.delete(url, headers=_session(user)).status_code == 404

    assert sign_in(client, lost).status_code == 401
    assert _signed_in_as(client, started) == user.email
    assert _signed_in_as(client, sign_in(client, kept)) == user.email


def test_a_password_reset_removes_every_passkey_of_the_account(client):
    """Otherwise a passkey someone else added would outlive the password the
    owner changes because of it."""
    user, stranger = _user(), _user("stranger@example.com")
    devices = [_device_of(client, user) for _ in range(2)]
    other = _device_of(client, stranger)
    session = sign_in(client, devices[0]).json()

    token = create_password_reset_token(str(user.id), password_hash_version(user.password_hash))
    res = client.post(
        f"{_AUTH}/reset-password", json={"token": token, "new_password": "a-new-password"}
    )
    assert res.status_code == 200, res.text

    assert [sign_in(client, device).status_code for device in devices] == [401, 401]
    me = client.get(f"{_AUTH}/me", headers={"Authorization": f"Bearer {session['access_token']}"})
    assert me.status_code == 401
    assert _signed_in_as(client, sign_in(client, other)) == stranger.email
    # The owner can add the same device again, with the new password.
    user = _reload(user)
    asked = _ask_to_add(client, user, "a-new-password").json()
    assert _add(client, user, devices[0], asked).status_code == 201
    assert _signed_in_as(client, sign_in(client, devices[0])) == user.email


# ── Who is told ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("language", "subject", "way_back"),
    [
        ("en", "New passkey for your FileMorph account", "reset your password right away."),
        ("de", "Neuer Passkey für dein FileMorph-Konto", "Setze sofort dein Passwort zurück."),
    ],
)
def test_the_owner_is_told_about_a_new_passkey(client, mail, language, subject, way_back):
    user = _user(preferred_lang=language)
    _device_of(client, user, aaguid=_GOOGLE)
    mail.assert_awaited_once()
    sent = mail.await_args.kwargs
    assert (sent["to"], sent["subject"]) == (user.email, subject)
    for body in (sent["text"], sent["html"]):
        assert way_back in body
        assert user.email in body
        assert f"{settings.app_base_url}/forgot-password" in body
        assert " UTC" in body  # when it happened
        assert "Google" not in body  # the name could come from whoever added it


def test_a_mail_that_cannot_be_sent_changes_nothing(client, mail):
    user = _user()
    mail.side_effect = email_mod.EmailSendError("refused")
    _device_of(client, user)
    mail.assert_awaited_once()
    assert _stored() == 1


def test_the_record_names_the_account_and_nothing_else(client):
    user = _user()
    device = _device_of(client, user, aaguid=_GOOGLE)
    (passkey,) = _list(client, user)
    url = f"{_AUTH}/passkeys/{passkey['id']}"
    client.patch(url, json={"label": "Secret project phone"}, headers=_session(user))
    sign_in(client, device)
    client.delete(url, headers=_session(user))
    assert _events() == [
        ("auth.passkey.added", user.id, {}),
        ("auth.login.success", user.id, {"method": "passkey"}),
        ("auth.passkey.removed", user.id, {}),
    ]


@pytest.mark.parametrize("fail_closed", [True, False])
def test_what_cannot_be_recorded_happens_only_without_fail_closed(monkeypatch, mail, fail_closed):
    """AUDIT_FAIL_CLOSED: no passkey, no removal and no session without its
    entry, and never an answer that says otherwise."""
    monkeypatch.setattr(settings, "audit_fail_closed", fail_closed)
    user = _user()
    with TestClient(app, raise_server_exceptions=False) as client:
        device = _device_of(client, user)
        (passkey,) = _list(client, user)
        mail.reset_mock()
        monkeypatch.setattr(
            audit_module, "_compute_hash_v2", Mock(side_effect=RuntimeError("no store"))
        )
        added = _add(client, user, PasskeyDevice())
        signed_in = sign_in(client, device)
        removed = client.delete(f"{_AUTH}/passkeys/{passkey['id']}", headers=_session(user))
    statuses = [res.status_code for res in (added, signed_in, removed)]
    if fail_closed:
        assert statuses == [500, 500, 500]
        assert _stored() == 1
        mail.assert_not_awaited()
    else:
        assert statuses == [201, 200, 204]
        assert _stored() == 1  # the new one
        mail.assert_awaited_once()


# ── Where there are none ──────────────────────────────────────────────────────


def test_a_site_browsers_make_no_passkeys_for_says_so(client, monkeypatch):
    """Existing ones can still be seen and removed."""
    user = _user()
    device = _device_of(client, user)
    asked = _ask_to_add(client, user).json()
    body = sign_in_body(client, device)
    monkeypatch.setattr(settings, "app_base_url", "http://files.example.org")
    for res in (
        _ask_to_add(client, user),
        _add(client, user, PasskeyDevice(), asked),
        client.post(f"{_AUTH}/passkey-login/options"),
        client.post(f"{_AUTH}/passkey-login", json=body),
    ):
        assert (res.status_code, _code(res)) == (503, "passkeys_unavailable"), res.text
    (passkey,) = _list(client, user)
    url = f"{_AUTH}/passkeys/{passkey['id']}"
    assert client.delete(url, headers=_session(user)).status_code == 204


def test_without_accounts_nobody_signs_in(client, monkeypatch):
    device = PasskeyDevice()
    body = sign_in_body(client, device)

    async def _no_database():
        yield None

    monkeypatch.setitem(app.dependency_overrides, get_db, _no_database)
    assert client.post(f"{_AUTH}/passkey-login/options").status_code == 503
    assert client.post(f"{_AUTH}/passkey-login", json=body).status_code == 503
