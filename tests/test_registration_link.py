# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registering by emailed link, and registering where no mail can go out.

Where SMTP is set up, ``POST /api/v1/auth/register`` takes the address and
answers every one the same way: 202 with one body. A new address is mailed a
link to the page where the password is chosen (``/complete-registration``);
the owner of a taken one is mailed a note that the account exists. So neither
the answer nor its timing tells a caller whether an address has an account,
and nobody creates an account for an inbox they cannot read.
``POST /api/v1/auth/complete-registration`` creates the account from the
link, confirmed.

Without SMTP no link could arrive: ``/register`` creates the account at once
(201, 409 for a taken address), as before.

Database: the shared Cloud test database (``cloud_db``), emptied before every
test, with the audit log and the daily counters on it. ``send_email`` is an
``AsyncMock``, so no mail leaves the process. The TestClient runs a
response's background tasks before it returns. Timing is checked by the work
each answer does, not by the clock: this database makes bcrypt cheap.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import jwt
import pytest
from sqlalchemy import event, false, func, select

from app.api.routes import auth as auth_route
from app.core import audit as audit_module
from app.core import email as email_mod
from app.core import metrics as metrics_module
from app.core.auth import hash_password
from app.core.config import settings
from app.core.tokens import (
    ALGORITHM,
    _encode_claims,
    create_access_token,
    create_email_verify_token,
    create_password_reset_token,
    create_signup_token,
)
from app.db.models import AuditEvent, DailyMetric, User
from tests.support.db import TestSession, cloud_db, engine
from tests.support.signup import COMPLETE, REGISTER, signup_token

_db = cloud_db(audit_module, metrics_module)

_REQUESTED = {"message": "Check your inbox for an email with the next step."}
_TAKEN = {"detail": "Email already registered."}
_LINK_INVALID = {"detail": "Sign-up link is invalid or has expired."}
_PASSWORD = "a-new-password"

_LINK_PAGE_SCRIPT = (
    Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "complete-registration.js"
)
_SIGN_UP_SCRIPT = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "register.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"), reason="Node is not installed"
)

# Runs the link page's script against a stand-in for the page (its elements,
# the link's fragment), fires DOMContentLoaded and prints what it shows.
_LOAD_LINK_PAGE_JS = r"""
const fs = require('fs');
const vm = require('vm');
const [script, hash, answer] = process.argv.slice(2);
const elements = {};
let focused = '';
function element(id) {
  if (!elements[id]) {
    // Hidden at first, as on the page.
    const classes = new Set(['no-token-msg', 'error-msg'].includes(id) ? ['hidden'] : []);
    const listeners = {};
    elements[id] = {
      textContent: '', value: '', dataset: {}, listeners,
      addEventListener: (type, fn) => { listeners[type] = fn; },
      // The attribute's name for its text: the error box shows which text.
      getAttribute: (name) => name,
      // A box takes focus only once it has a tabIndex, as in a browser.
      focus() { if ('tabIndex' in this) focused = id; },
      classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
      get hidden() { return classes.has('hidden'); },
    };
  }
  return elements[id];
}
const onLoad = [];
const document = {
  getElementById: element,
  addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') onLoad.push(fn); },
};
// The server's answer to the password, when the test names one.
const fetch = async () => ({ ok: false, status: Number(answer) });
const page = { document, window: { location: { hash } }, atob, TextDecoder, URLSearchParams, fetch };
vm.createContext(page);
vm.runInContext(fs.readFileSync(script, 'utf8'), page);
onLoad.forEach((fn) => fn());
(async () => {
  if (answer) {
    element('new-password').value = 'a-long-password';
    element('confirm-password').value = 'a-long-password';
    element('complete-btn').listeners.click();
    await new Promise((done) => setTimeout(done, 0));
  }
  const error = element('error-msg');
  console.log(JSON.stringify({
    address: element('signup-email').textContent,
    username: element('signup-username').value,
    form: !element('form-section').hidden,
    invalid_link: !element('no-token-msg').hidden,
    error: error.hidden ? '' : error.textContent,
    focus: focused,
  }));
})();
"""

# Runs the sign-up page's script against a stand-in for the page, with the
# password fields (opened before the server was set up for mail) or without,
# sends an address the server answers with 202 and prints what the page
# shows; with "again", after the button back to the form.
_LOAD_SIGN_UP_PAGE_JS = r"""
const fs = require('fs');
const vm = require('vm');
const [script, fields, again] = process.argv.slice(2);
const elements = {};
let focused = '';
let sent = null;
function element(id) {
  if (fields === 'address' && ['password', 'password2'].includes(id)) return null;
  if (!elements[id]) {
    // Hidden at first, as on the page.
    const hidden = ['error-msg', 'success-msg', 'restart-btn'].includes(id);
    const classes = new Set(hidden ? ['hidden'] : []);
    const listeners = {};
    elements[id] = {
      textContent: '', value: '', dataset: {}, listeners,
      addEventListener: (type, fn) => { listeners[type] = fn; },
      getAttribute: (name) => name,
      reportValidity: () => true,
      select() {},
      // A field takes focus, a box only once it has a tabIndex.
      focus() { if (id === 'email' || 'tabIndex' in this) focused = id; },
      classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
      get hidden() { return classes.has('hidden'); },
    };
  }
  return elements[id];
}
const onLoad = [];
const document = {
  getElementById: element,
  addEventListener: (type, fn) => { if (type === 'DOMContentLoaded') onLoad.push(fn); },
};
// The server's answer, the same for every address.
const fetch = async (url, init) => {
  sent = JSON.parse(init.body);
  return { ok: true, status: 202 };
};
const page = { document, window: {}, fetch };
vm.createContext(page);
vm.runInContext(fs.readFileSync(script, 'utf8'), page);
onLoad.forEach((fn) => fn());
(async () => {
  element('email').value = ' anna@example.com ';
  if (fields === 'password') {
    element('password').value = 'a-long-password';
    element('password2').value = 'a-long-password';
  }
  element('reg-btn').listeners.click();
  await new Promise((done) => setTimeout(done, 0));
  if (again) element('restart-btn').listeners.click();
  console.log(JSON.stringify({
    sent,
    form: !element('form-section').hidden,
    answer: !element('success-msg').hidden,
    sent_to: element('sent-to').textContent,
    restart: !element('restart-btn').hidden,
    error: !element('error-msg').hidden,
    focus: focused,
  }));
})();
"""


@pytest.fixture
def mail(monkeypatch, email_on) -> AsyncMock:
    """A server with SMTP whose mails are captured: none leaves the process."""
    mock = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", mock)
    return mock


async def _insert_user(email: str, *, lang: str = "en", active: bool = True) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password("initial-password"),
            preferred_lang=lang,
            is_active=active,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


def _users() -> list[User]:
    async def _query() -> list[User]:
        async with TestSession() as s:
            return list((await s.execute(select(User))).scalars().all())

    return asyncio.run(_query())


def _audit_events() -> list[tuple[str, object]]:
    async def _query() -> list[tuple[str, object]]:
        async with TestSession() as s:
            rows = await s.execute(
                select(AuditEvent.event_type, AuditEvent.actor_user_id).order_by(AuditEvent.id)
            )
            return [tuple(row) for row in rows.all()]

    return asyncio.run(_query())


def _counters() -> dict[str, int]:
    async def _query() -> dict[str, int]:
        async with TestSession() as s:
            rows = await s.execute(
                select(DailyMetric.metric_key, func.sum(DailyMetric.count)).group_by(
                    DailyMetric.metric_key
                )
            )
            return {key: int(count) for key, count in rows.all()}

    return asyncio.run(_query())


def _headers(res) -> dict[str, str]:
    return {name: value for name, value in res.headers.items() if name != "date"}


def _signup_token_signed_with(secret: str, **claims: object) -> str:
    payload = {
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        "type": "signup",
        "eml": "new@example.com",
        "lng": "en",
        **claims,
    }
    return jwt.encode(_encode_claims(payload), secret, algorithm=ALGORITHM)


# ── One answer for every address ─────────────────────────────────────────────


def test_every_address_gets_the_same_answer(client, mail):
    """A new address, a taken one in another case and one of a deactivated
    account: the same status, body and headers."""
    asyncio.run(_insert_user("taken@example.com"))
    asyncio.run(_insert_user("off@example.com", active=False))
    answers = [
        client.post(REGISTER, json={"email": email})
        for email in ("new@example.com", "Taken@Example.com", "off@example.com")
    ]
    assert [res.status_code for res in answers] == [202, 202, 202]
    assert answers[0].json() == _REQUESTED
    assert len({res.content for res in answers}) == 1
    assert _headers(answers[0]) == _headers(answers[1]) == _headers(answers[2])


def test_both_answers_take_the_same_steps(client, mail, monkeypatch):
    """What the time of an answer could tell: neither hashes a password, both
    run the same database statements, record one audit entry and leave one
    mail task for after the response."""
    asyncio.run(_insert_user("taken@example.com"))
    hashed: list[str] = []
    monkeypatch.setattr(auth_route, "hash_password", hashed.append)
    link, note = AsyncMock(), AsyncMock()
    monkeypatch.setattr(auth_route, "_send_registration_link_safe", link)
    monkeypatch.setattr(auth_route, "_send_account_exists_safe", note)

    def _statements_of(email: str) -> list[str]:
        statements: list[str] = []

        def _record(conn, cursor, statement, parameters, context, executemany) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        try:
            res = client.post(REGISTER, json={"email": email})
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)
        assert res.status_code == 202, res.text
        return statements

    for_new = _statements_of("new@example.com")
    for_taken = _statements_of("taken@example.com")
    assert for_new == for_taken
    assert hashed == []
    assert link.await_count == note.await_count == 1
    assert [name for name, _ in _audit_events()] == [
        "auth.register.requested",
        "auth.register.duplicate",
    ]


# ── The mails ────────────────────────────────────────────────────────────────


def test_a_new_address_is_mailed_a_link_and_no_account_is_made(client, mail):
    res = client.post(
        REGISTER, json={"email": "new@example.com"}, headers={"Accept-Language": "en"}
    )
    assert res.status_code == 202, res.text
    mail.assert_awaited_once()
    sent = mail.await_args.kwargs
    assert sent["to"] == "new@example.com"
    assert sent["subject"] == "Finish creating your FileMorph account"
    # In the fragment, never the query: the part after "#" is not sent to
    # the server, so it cannot land in an access log.
    assert "/complete-registration#token=" in sent["html"]
    assert "/complete-registration#token=" in sent["text"]
    assert "?token=" not in sent["html"] + sent["text"]
    assert _users() == []
    assert _audit_events() == [("auth.register.requested", None)]
    assert _counters() == {"registrations_started": 1}


def test_the_owner_of_a_taken_address_is_told_and_no_second_account_is_made(client, mail):
    """The note goes to the address as the account has it, in the account's
    language, with the ways in; it holds no sign-up link."""
    owner = asyncio.run(_insert_user("Owner@example.com", lang="en"))
    res = client.post(
        REGISTER, json={"email": "owner@EXAMPLE.com"}, headers={"Accept-Language": "de"}
    )
    assert res.status_code == 202, res.text
    mail.assert_awaited_once()
    sent = mail.await_args.kwargs
    assert sent["to"] == "Owner@example.com"
    assert sent["subject"] == "You already have a FileMorph account"
    for part in (sent["html"], sent["text"]):
        assert "/login" in part
        assert "/forgot-password" in part
    assert "token=" not in sent["html"] + sent["text"]
    assert [user.id for user in _users()] == [owner.id]
    assert _audit_events() == [("auth.register.duplicate", owner.id)]
    assert _counters() == {}


def test_a_deactivated_account_gets_no_mail(client, mail):
    """It could not sign in; forgot-password mails it nothing either."""
    asyncio.run(_insert_user("off@example.com", active=False))
    assert client.post(REGISTER, json={"email": "off@example.com"}).status_code == 202
    mail.assert_not_awaited()
    assert len(_users()) == 1


def test_a_password_sent_along_is_not_used(client, mail):
    """A client written for the old contract still sends one: the account is
    made only from the link, with the password chosen there."""
    body = {"email": "new@example.com", "password": "sent-along-password"}
    res = client.post(REGISTER, json=body)
    assert res.status_code == 202, res.text
    assert _users() == []
    res = client.post(COMPLETE, json={"token": signup_token(mail), "password": _PASSWORD})
    assert res.status_code == 201, res.text
    login = {"email": "new@example.com", "password": "sent-along-password"}
    assert client.post("/api/v1/auth/login", json=login).status_code == 401


@pytest.mark.parametrize("taken", [False, True], ids=["new", "taken"])
def test_a_failed_mail_still_answers_202_and_logs_no_address(client, monkeypatch, caplog, taken):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.test")
    failing = AsyncMock(side_effect=email_mod.EmailSendError("simulated smtp down"))
    monkeypatch.setattr(email_mod, "send_email", failing)
    if taken:
        asyncio.run(_insert_user("private.person@example.com"))

    res = client.post(REGISTER, json={"email": "private.person@example.com"})
    assert res.status_code == 202, res.text
    assert res.json() == _REQUESTED
    failing.assert_awaited_once()
    assert "register:" in caplog.text, "the failure was not logged"
    assert "private.person" not in caplog.text
    # No link went out, so no registration counts as started.
    assert _counters() == {}


@pytest.mark.parametrize("taken", [False, True], ids=["new", "taken"])
def test_the_address_budget_holds_back_either_mail(client, mail, monkeypatch, taken):
    """An address that has had its emails for the day gets neither the link
    nor the note, and the same answer; no registration counts as started."""
    monkeypatch.setattr(auth_route, "spend_mail_budget", lambda address: False)
    if taken:
        asyncio.run(_insert_user("new@example.com"))
    res = client.post(REGISTER, json={"email": "new@example.com"})
    assert res.status_code == 202, res.text
    assert res.json() == _REQUESTED
    mail.assert_not_awaited()
    assert _counters() == {}


# ── Completing from the link ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("accept_language", "expected_lang"),
    [("de", "de"), ("en-US,en;q=0.9", "en"), (None, "de")],  # no signal: LANG_DEFAULT
)
def test_the_link_creates_a_confirmed_account_in_the_language_of_the_request(
    client, mail, accept_language, expected_lang
):
    """The language is the one the address was entered in, not that of the
    browser the link is opened in."""
    headers = {"Accept-Language": accept_language} if accept_language else {}
    assert client.post(REGISTER, json={"email": "new@example.com"}, headers=headers).status_code
    other = {"Accept-Language": "en" if expected_lang == "de" else "de"}
    res = client.post(
        COMPLETE, json={"token": signup_token(mail), "password": _PASSWORD}, headers=other
    )
    assert res.status_code == 201, res.text
    assert res.json()["access_token"] and res.json()["refresh_token"]
    (user,) = _users()
    assert user.email == "new@example.com"
    assert user.email_verified_at is not None
    assert user.preferred_lang == expected_lang
    login = {"email": "new@example.com", "password": _PASSWORD}
    assert client.post("/api/v1/auth/login", json=login).status_code == 200
    assert [name for name, _ in _audit_events()][:3] == [
        "auth.register.requested",
        "auth.register.success",
        "auth.email_verification.completed",
    ]
    assert _counters() == {"registrations_started": 1, "registrations": 1}


def test_a_link_in_a_language_the_server_does_not_offer_gets_the_default(client):
    """The link's language is signed, but the server may no longer offer it:
    the account gets LANG_DEFAULT instead."""
    token = create_signup_token("new@example.com", "xx-XX-long")
    res = client.post(COMPLETE, json={"token": token, "password": _PASSWORD})
    assert res.status_code == 201, res.text
    (user,) = _users()
    assert user.preferred_lang == "de"


def test_a_second_link_makes_no_second_account(client, mail):
    """The same link twice, or a second link for the address in another case."""
    client.post(REGISTER, json={"email": "anna@example.com"})
    first = signup_token(mail)
    client.post(REGISTER, json={"email": "Anna@Example.com"})
    second = signup_token(mail)

    assert client.post(COMPLETE, json={"token": first, "password": _PASSWORD}).status_code == 201
    for token in (first, second):
        res = client.post(COMPLETE, json={"token": token, "password": "other-password"})
        assert res.status_code == 409, res.text
        assert res.json() == _TAKEN
    assert len(_users()) == 1


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: "not-a-token", id="garbage"),
        pytest.param(lambda: _signup_token_signed_with("another-secret-" * 3), id="forged"),
        pytest.param(
            lambda: _signup_token_signed_with(
                settings.jwt_secret, exp=datetime.now(timezone.utc) - timedelta(seconds=1)
            ),
            id="expired",
        ),
        pytest.param(lambda: _signup_token_signed_with(settings.jwt_secret, eml=""), id="no-eml"),
        pytest.param(lambda: create_access_token("user-1", phv="phv-1"), id="access"),
        pytest.param(lambda: create_password_reset_token("user-1", "phv-1"), id="reset"),
        pytest.param(lambda: create_email_verify_token("user-1", "a@example.com"), id="verify"),
    ],
)
def test_a_link_that_is_not_a_sign_up_link_is_refused(client, token):
    """One answer for every cause, and no account."""
    res = client.post(COMPLETE, json={"token": token(), "password": _PASSWORD})
    assert res.status_code == 400, res.text
    assert res.json() == _LINK_INVALID
    assert _users() == []


def test_a_link_is_valid_for_24_hours():
    claims = jwt.decode(
        create_signup_token("a@example.com", "en"), options={"verify_signature": False}
    )
    lifetime = claims["exp"] - datetime.now(timezone.utc).timestamp()
    assert 24 * 3600 - 60 < lifetime <= 24 * 3600


@pytest.mark.parametrize("password", ["short", "x" * 129], ids=["7-chars", "129-chars"])
def test_the_password_on_the_link_page_must_be_8_to_128_characters(client, password):
    token = create_signup_token("new@example.com", "en")
    res = client.post(COMPLETE, json={"token": token, "password": password})
    assert res.status_code == 422, res.text
    assert _users() == []


def test_two_clicks_on_one_link_at_once_make_one_account(client, monkeypatch):
    """Both requests find the address free; the unique index lets one insert
    through, and the other gets the 409 the lookup would have given."""
    asyncio.run(_insert_user("new@example.com"))  # the faster click's account
    monkeypatch.setattr(auth_route, "live_user_by_email", lambda _: select(User).where(false()))
    token = create_signup_token("New@example.com", "en")
    res = client.post(COMPLETE, json={"token": token, "password": _PASSWORD})
    assert res.status_code == 409, res.text
    assert res.json() == _TAKEN
    assert len(_users()) == 1


# ── Without mail ─────────────────────────────────────────────────────────────


def test_without_mail_the_account_is_created_at_once(client, monkeypatch):
    """Unconfirmed, and no mail: none could go out."""
    send = AsyncMock()
    monkeypatch.setattr(email_mod, "send_email", send)
    body = {"email": "new@example.com", "password": _PASSWORD}
    res = client.post(REGISTER, json=body, headers={"Accept-Language": "en"})
    assert res.status_code == 201, res.text
    assert res.json()["access_token"] and res.json()["refresh_token"]
    (user,) = _users()
    assert user.email_verified_at is None
    assert user.preferred_lang == "en"
    send.assert_not_awaited()
    assert [name for name, _ in _audit_events()] == ["auth.register.success"]


def test_without_mail_a_taken_address_is_refused(client):
    owner = asyncio.run(_insert_user("taken@example.com"))
    body = {"email": "Taken@example.com", "password": _PASSWORD}
    res = client.post(REGISTER, json=body)
    assert res.status_code == 409, res.text
    assert res.json() == _TAKEN
    assert _audit_events() == [("auth.register.duplicate", owner.id)]


def test_without_mail_the_password_is_required(client):
    res = client.post(REGISTER, json={"email": "new@example.com"})
    assert res.status_code == 422, res.text
    assert [error["loc"] for error in res.json()["errors"]] == [["body", "password"]]
    assert _users() == []


def test_without_mail_a_registration_that_loses_the_race_gets_409(client, monkeypatch):
    """Two registrations for one address at once used to end in a 500 for
    the slower one: its lookup found the address free, and the unique index
    then refused its insert."""
    asyncio.run(_insert_user("racer@example.com"))  # the faster request's account
    monkeypatch.setattr(auth_route, "live_user_by_email", lambda _: select(User).where(false()))
    res = client.post(REGISTER, json={"email": "Racer@example.com", "password": _PASSWORD})
    assert res.status_code == 409, res.text
    assert res.json() == _TAKEN
    assert len(_users()) == 1


# ── The pages ────────────────────────────────────────────────────────────────


def test_the_sign_up_page_asks_for_the_password_only_without_mail(client, accounts_on, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    assert 'id="password"' in client.get("/en/register").text
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.test")
    page = client.get("/en/register").text
    assert 'id="email"' in page
    assert 'id="password"' not in page


@pytest.mark.parametrize("smtp_host", ["", "smtp.example.test"])
def test_the_sign_up_page_can_show_the_uniform_answer_with_and_without_mail(
    client, accounts_on, monkeypatch, smtp_host
):
    """A page opened before the server was set up for mail gets the 202 as
    well: the answer and the way back to the form are on both pages."""
    monkeypatch.setattr(settings, "smtp_host", smtp_host)
    page = client.get("/en/register").text
    for element in ('id="success-msg"', 'id="sent-to"', 'id="restart-btn"'):
        assert element in page


def test_the_link_page_asks_for_the_password(client, accounts_on):
    res = client.get("/en/complete-registration")
    assert res.status_code == 200
    for element in ('id="new-password"', 'id="confirm-password"', 'id="complete-btn"'):
        assert element in res.text


def test_the_link_page_shows_the_address_the_account_is_for(client, accounts_on):
    """Whoever is handed a link for someone else's address sees it there, in
    full: the page's script writes it into text that wraps, where a field
    would cut a long address off."""
    page = client.get("/en/complete-registration").text
    assert re.search(r'<strong id="signup-email" class="[^"]*\bbreak-all\b[^"]*"></strong>', page)
    assert "This link creates an account for:" in page
    assert "Not your address? Then do not use this link." in page


def test_password_managers_save_the_new_password_with_its_address(client, accounts_on):
    """The page asks for no address: without a hidden field carrying it,
    password managers saved the new password without a username."""
    page = client.get("/en/complete-registration").text
    assert (
        '<input type="email" id="signup-username" name="username" autocomplete="username" hidden>'
        in page
    )


def _link_page(tmp_path: Path, token: str, answer: int | None = None) -> dict:
    """The page once loaded and, with ``answer``, once the server has
    answered the password with that status."""
    assert NODE, "CI must run the page's script; Node is on the runners"
    runner = tmp_path / "load_page.js"
    runner.write_text(_LOAD_LINK_PAGE_JS, encoding="utf-8", newline="\n")
    args = [NODE, str(runner), str(_LINK_PAGE_SCRIPT), f"#token={token}"]
    done = subprocess.run(
        args if answer is None else [*args, str(answer)],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _sign_up_page(tmp_path: Path, fields: str, again: bool = False) -> dict:
    """The sign-up page once the server has answered its address with 202
    and, with ``again``, once the button back to the form is used."""
    assert NODE, "CI must run the page's script; Node is on the runners"
    runner = tmp_path / "load_sign_up_page.js"
    runner.write_text(_LOAD_SIGN_UP_PAGE_JS, encoding="utf-8", newline="\n")
    args = [NODE, str(runner), str(_SIGN_UP_SCRIPT), fields]
    done = subprocess.run(
        [*args, "again"] if again else args,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _made_up_token(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"made.{payload}.up"


@needs_node
@pytest.mark.parametrize("address", ["anna@example.com", "anna@m\u00fcller.de"])
def test_the_link_page_shows_the_address_and_hands_it_to_password_managers(tmp_path, address):
    page = _link_page(tmp_path, create_signup_token(address, "en"))
    assert page == {
        "address": address,
        "username": address,
        "form": True,
        "invalid_link": False,
        "error": "",
        "focus": "",
    }


@needs_node
@pytest.mark.parametrize(
    ("fields", "body"),
    [
        ("address", {"email": "anna@example.com"}),
        # Opened before the server was set up for mail: the password goes too.
        ("password", {"email": "anna@example.com", "password": "a-long-password"}),
    ],
)
def test_the_sign_up_page_shows_the_same_answer_for_every_address(tmp_path, fields, body):
    """The answer takes the form's place and the focus, so screen readers
    read it out, and names the address the email goes to."""
    assert _sign_up_page(tmp_path, fields) == {
        "sent": body,
        "form": False,
        "answer": True,
        "sent_to": "anna@example.com",
        "restart": True,
        "error": False,
        "focus": "success-msg",
    }


@needs_node
def test_a_different_address_brings_the_form_back(tmp_path):
    page = _sign_up_page(tmp_path, "address", again=True)
    assert (page["form"], page["answer"], page["restart"]) == (True, False, False)
    assert page["focus"] == "email"


@needs_node
@pytest.mark.parametrize(
    "eml", ["Your account is locked. Call us now.", "no-address", "a" * 250 + "@example.com", 42]
)
def test_a_made_up_link_puts_no_text_of_its_own_on_the_page(tmp_path, eml):
    """The page reads the address without checking the signature (the
    server checks it when the password is sent): it shows what it read
    only if that is an address, else the way to a new link."""
    page = _link_page(tmp_path, _made_up_token({"eml": eml}))
    assert page == {
        "address": "",
        "username": "",
        "form": False,
        "invalid_link": True,
        "error": "",
        "focus": "",
    }


@needs_node
@pytest.mark.parametrize(
    ("answer", "invalid_link", "error", "focus"),
    [(400, True, "", "no-token-msg"), (409, False, "data-err-409", "")],
)
def test_a_link_the_server_refuses_leads_to_a_new_one(tmp_path, answer, invalid_link, error, focus):
    """A link past its 24 hours still shows the form (the page does not
    check the expiry; the server does) and is refused with the password
    (400): then the way to a new link, with the link, takes the form's
    place and the focus, so screen readers read it out. Any other refusal
    keeps the form and says why in the error box."""
    page = _link_page(tmp_path, create_signup_token("anna@example.com", "en"), answer)
    assert page["invalid_link"] is invalid_link
    assert page["form"] is not invalid_link
    assert page["error"] == error
    assert page["focus"] == focus
