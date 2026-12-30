# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the account pages tell their users (the gaps the layout package 4a left).

- No dead end: "Confirm your email" sends users without a valid link to the
  dashboard for a new verification email, so the dashboard offers one while
  the address is unconfirmed, on a server that can send mail.
- No silent failure: a dashboard action the server refuses, or whose request
  never arrives, says so in a status line, and no button stays on "Creating…";
  an expired session leads to sign-in instead of a "try again" that cannot work.
- No English on a German page: the scripts take their texts from the page
  (the FM_I18N strings or data-* attributes), never from a literal or from
  the server's English ``detail``; dates follow the page's language.
- One request per submit: Enter pressed again while a form is sending does
  not send it a second time, and a form left for the dashboard works again
  when Back brings it back.
- A success screen readers hear: where the form disappears, focus moves to
  the success box (as on the cancellation page); the email confirmation,
  which runs on its own, is read out through the live region.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.i18n import _js_i18n_strings

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js"

# The account scripts these checks cover.
_SCRIPTS = [
    "complete-registration.js",
    "dashboard-passkeys.js",
    "dashboard.js",
    "forgot-password.js",
    "login-passkey.js",
    "login.js",
    "register.js",
    "reset-password.js",
    "verify-email.js",
    "webauthn.js",
]

# Ways a script shows a text that no page translated.
_UNTRANSLATED = [
    (r"\b(?:alert|confirm|showError)\(\s*['\"]", "a message from a literal"),
    (r"\.textContent\s*=\s*['\"][^'\"]", "a text from a literal"),
    (r"\.detail\b", "the server's English detail"),
]

# page → the refusals its error box explains (data-err: everything else)
_REFUSALS = {
    "/en/complete-registration": (
        "data-err-409",
        "data-err-422",
        "data-err-429",
        "data-err",
    ),
    "/en/forgot-password": ("data-err-422", "data-err-429", "data-err"),
    "/en/login": ("data-err-401", "data-err-422", "data-err-429", "data-err"),
    "/en/register": ("data-err-409", "data-err-422", "data-err-429", "data-err"),
    "/en/reset-password": ("data-err-400", "data-err-422", "data-err-429", "data-err"),
    "/en/verify-email": ("data-err-400", "data-err-429", "data-err"),
}

# script → the function a click and Enter both call
_SUBMITS = {
    "complete-registration.js": "doComplete",
    "forgot-password.js": "doReset",
    "login.js": "doLogin",
    "register.js": "doRegister",
    "reset-password.js": "doReset",
}


def _main(client: TestClient, path: str) -> Tag:
    response = client.get(path)
    assert response.status_code == 200, path
    return BeautifulSoup(response.text, "html.parser").find("main")


def _js(script: str) -> str:
    return (JS / script).read_text(encoding="utf-8")


def _function(js: str, name: str) -> str:
    """The body of ``function name(…)``, at any indentation."""
    # [ \t]*, not \s*: under re.M a \s* indent could start on a blank line
    # above the function and stretch the body into a later function.
    match = re.search(
        rf"^([ \t]*)(?:async )?function {name}\([^)]*\) \{{\n(.*?)\n\1\}}$", js, re.M | re.S
    )
    assert match, f"function {name} not found"
    return match.group(2)


def _is_status_line(tag: Tag) -> bool:
    return "text-sm" in tag["class"] and tag.get("aria-live") == "polite"


def test_dashboard_offers_a_new_verification_email(client, accounts_on, email_on):
    """verify-email sends users without a valid link to the dashboard, but no
    page called POST /auth/resend-verification."""
    verify = _main(client, "/en/verify-email")
    assert "dashboard" in verify.find(id="no-token-msg").get_text()
    assert "dashboard" in verify.find(id="error-msg")["data-err-400"]

    box = _main(client, "/en/dashboard").find(id="verify-box")
    assert box is not None, "no way to a new verification email on the dashboard"
    assert box["data-component"] == "notice" and "hidden" in box["class"]
    # Shown or hidden by dashboard.js: a flex column takes its gap with it.
    parent = set(box.parent["class"])
    assert {"flex", "flex-col"} <= parent and any(c.startswith("gap-") for c in parent)
    assert box.find("button", id="resend-verify-btn")
    assert _is_status_line(box.find(id="resend-verify-status"))

    js = _js("dashboard.js")
    assert "'/api/v1/auth/resend-verification'" in js
    assert "u.email_verified" in _function(js, "loadUser")
    # The mail server may take its time: the line says "Sending…" meanwhile.
    assert "_t('sending'" in _function(js, "resendVerification")


def test_dashboard_offers_no_verification_email_it_cannot_send(client, accounts_on, monkeypatch):
    """Without SMTP the button could only fail."""
    monkeypatch.setattr(settings, "smtp_host", "")
    assert _main(client, "/en/dashboard").find(id="verify-box") is None


def test_an_address_confirmed_meanwhile_ends_the_question(client, accounts_on, email_on):
    """Confirmed in another tab, then "Send" in this one: the box said "not
    confirmed yet" next to "already confirmed", with the button still there."""
    box = _main(client, "/en/dashboard").find(id="verify-box")
    assert box.find(id="verify-text")
    assert box.find(id="resend-verify-row").find("button", id="resend-verify-btn")
    body = _function(_js("dashboard.js"), "resendVerification")
    assert "dataset.tone = 'ok'" in body and "getElementById('verify-text')" in body
    assert "getElementById('resend-verify-row').classList.add('hidden')" in body


@pytest.mark.parametrize("path", ["/en/dashboard", "/de/dashboard"])
def test_too_many_verification_emails_promise_no_minute(client, accounts_on, email_on, path):
    """The route also caps the day, so its 429 cannot say "in a minute": it
    points to the mails already sent, then to later."""
    status = _main(client, path).find(id="resend-verify-status")
    refusal = status["data-err-429"].lower()
    assert "minute" not in refusal
    assert "spam" in refusal


def test_a_refused_revoke_says_so(client, accounts_on):
    """revokeKey() ignored the DELETE response: a refused revocation left the
    key in the list without a word."""
    status = _main(client, "/en/dashboard").find(id="revoke-key-status")
    assert status is not None and _is_status_line(status) and status.get("data-err")
    body = _function(_js("dashboard.js"), "revokeKey")
    assert "revoke-key-status" in body and "res.ok" in body


@pytest.mark.parametrize(
    "name",
    ["resendVerification", "saveEmailLang", "createKey", "revokeKey", "confirmDeleteAccount"],
)
def test_a_lost_connection_is_reported(name):
    """Without a catch, a request that never arrived ended the action in
    silence; "+ New Key" even stayed disabled on "Creating…"."""
    body = _function(_js("dashboard.js"), name)
    assert "catch (" in body, f"{name}: a failed request ends without a word"
    if name == "createKey":
        assert body.index("btn.disabled = false;") > body.index("catch ("), (
            "createKey: the button must come back after a failed request too"
        )


@pytest.mark.parametrize(
    "name",
    ["resendVerification", "saveEmailLang", "createKey", "revokeKey", "confirmDeleteAccount"],
)
def test_an_expired_session_leads_to_sign_in(name):
    """saveEmailLang said "Could not save — please try again" after the
    session ran out, and every retry got the same 401."""
    body = _function(_js("dashboard.js"), name)
    assert "res.status === 401" in body and "'/login'" in body, f"{name}: no way to sign-in"


def test_a_refused_deletion_explains_itself(client, accounts_on):
    """DELETE /account allows one attempt a minute and counts one refused for
    its password or address: the corrected retry showed "Something went
    wrong on our end". Without an answer the page cannot claim the account
    is unchanged."""
    status = _main(client, "/en/dashboard").find(id="delete-status")
    assert status.get("data-err-429") and status.get("data-err")
    assert "status.dataset.err" in _function(_js("dashboard.js"), "confirmDeleteAccount")


@pytest.mark.parametrize(
    ("path", "waits"),
    [("/en/dashboard", ("a minute", "an hour")), ("/de/dashboard", ("Minute", "Stunde"))],
)
def test_too_many_deletion_attempts_name_both_waits(client, accounts_on, path, waits):
    """One a minute per IP, five an hour per account: the page has one text
    for both, so "in a minute" alone would be wrong for the second."""
    refusal = _main(client, path).find(id="delete-status")["data-err-429"]
    assert all(wait in refusal for wait in waits), refusal


def test_the_deletion_doc_quotes_the_dialog(client, accounts_on):
    """The design document lists what the dialog shows for each answer, in
    the page's own words; a text without a row there fails too."""
    status = _main(client, "/en/dashboard").find(id="delete-status")
    doc = (ROOT / "docs" / "gdpr-account-deletion-design.md").read_text(encoding="utf-8")
    rows = dict(re.findall(r"^   \| (.+?) \| (.+) \|$", doc, re.M))
    answers = {
        "`400`, `422`": "data-err-400",
        "`409`": "data-err-409",
        "`429`": "data-err-429",
        "`500`, any other status": "data-err-500",
        "No answer": "data-err",
    }
    for answer, attr in answers.items():
        assert f'"{status[attr]}"' in rows[answer], answer
    assert "login page" in rows["`401`"]
    assert {attr for attr in status.attrs if attr.startswith("data-err")} == set(answers.values())
    script = _function(_js("dashboard.js"), "confirmDeleteAccount")
    assert "res.status === 422 ? 400 : res.status" in script
    assert "res ? status.getAttribute('data-err-500') : status.dataset.err" in script


@pytest.mark.parametrize("script", _SCRIPTS)
def test_account_scripts_take_their_texts_from_the_page(script):
    """On /de/ these showed English: reset-password's checks and button,
    the server's detail on sign-in, sign-up, reset and confirmation, the
    fallback on verify-email and the question before deleting an account."""
    js = _js(script)
    for pattern, what in _UNTRANSLATED:
        assert not re.search(pattern, js), f"{script} shows {what}: use _t() or a data-* attribute"


def test_the_strings_the_account_scripts_ask_for_exist():
    keys = set(_js_i18n_strings(lambda message: message))
    for script in _SCRIPTS:
        asked = set(re.findall(r"\b_t\('(\w+)'", _js(script)))
        assert asked <= keys, f"{script}: {asked - keys} missing in _js_i18n_strings"


def test_dashboard_dates_follow_the_page_language():
    """ "Member since" was always German, also on /en/dashboard."""
    js = _js("dashboard.js")
    assert "toLocaleDateString('de-DE'" not in js
    assert "toLocaleDateString(DATE_LOCALE" in _function(js, "loadUser")


@pytest.mark.parametrize("path", sorted(_REFUSALS))
def test_the_servers_refusals_come_in_the_pages_language(client, accounts_on, path):
    """The texts for the server's refusals sit on the error box, translated
    with the page (an invalid or expired link names the way to a new one)."""
    box = _main(client, path).find(id="error-msg")
    for attr in _REFUSALS[path]:
        assert box.get(attr), f"{path}: #error-msg lacks {attr}"


def test_sign_up_by_email_explains_its_refusals_without_telling_who_has_an_account(
    client, accounts_on, email_on
):
    """Where mail is set up every address gets the same answer: no text for a
    409 that cannot come, and the 429 is the minute limit only (the day budget
    of the address never shows in the answer)."""
    box = _main(client, "/en/register").find(id="error-msg")
    assert box.get("data-err-422") and box.get("data-err")
    assert box.get("data-err-409") is None
    assert "tomorrow" not in box["data-err-429"]


@pytest.mark.parametrize(
    "path", ["/en/register", "/en/complete-registration", "/en/reset-password"]
)
def test_a_refused_password_length_names_both_limits(client, accounts_on, path):
    """The server counts characters, the page's check counts UTF-16 units:
    four emoji pass the page and fail the server as too short. Its 422 is
    about the length in both directions, never "at most 128" alone."""
    assert "8 to 128" in _main(client, path).find(id="error-msg")["data-err-422"]


@pytest.mark.parametrize("script", sorted(_SUBMITS))
def test_enter_again_while_sending_sends_nothing(script):
    """Enter in a field calls the submit function even while the button is
    disabled: a second request went out (and reset-password kept "Updating…"
    as the label to restore)."""
    body = _function(_js(script), _SUBMITS[script])
    guard = body.find("if (btn.disabled) return;")
    assert guard != -1 and guard < body.index("fetch("), f"{script}: no guard before the request"


@pytest.mark.parametrize("script", ["complete-registration.js", "login.js", "register.js"])
def test_back_to_a_form_left_for_the_dashboard_finds_it_working(script):
    """Back restores the page from the back/forward cache: with the guard
    above, a button still disabled from the successful submit refused every
    click and Enter until a reload."""
    body = _function(_js(script), _SUBMITS[script])
    leave = body.index("window.location.href = '/dashboard'")
    assert "btn.disabled = false;" in body[:leave], f"{script}: the button stays disabled"


@pytest.mark.parametrize("script", ["forgot-password.js", "register.js", "reset-password.js"])
def test_focus_moves_to_the_success_box(script):
    """The form section, with the button that had focus, disappears on
    success: focus fell back to the page and screen readers said nothing."""
    js = _js(script)
    focused = re.search(r"(\w+) = document\.getElementById\('success-msg'\);", js)
    assert focused, f"{script} no longer looks up the success box"
    box = focused.group(1)
    assert f"{box}.tabIndex = -1;" in js and f"{box}.focus();" in js


def test_a_confirmed_email_is_announced():
    """verify-email confirms on its own after loading, nothing has focus: the
    live region reads the result."""
    assert "window.FM_announce(" in _function(_js("verify-email.js"), "doVerify")


_TOP_LEVEL_FUNCTION = re.compile(r"^(?:async )?function (\w+)\(", re.M)


@pytest.mark.parametrize("script", sorted(p.name for p in JS.glob("*.js") if p.name != "app.js"))
def test_no_page_script_shares_a_global_function_with_app_js(script):
    """app.js loads after each page's own script, and of two global functions
    with one name the later wins: register.js's showError became app.js's,
    which looks for the converter's error box and threw."""
    shared = set(_TOP_LEVEL_FUNCTION.findall(_js(script))) & set(
        _TOP_LEVEL_FUNCTION.findall(_js("app.js"))
    )
    assert not shared, f"{script}: {sorted(shared)} also in app.js"
