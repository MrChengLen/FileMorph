# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the pages offer passkeys, and in which words.

The sign-in page has a button for it and lets the browser suggest a passkey in
the email field; the account page has the list, the account menu the way there.
Choosing a new password removes every passkey, so the page and the mail say it.
All of this shows only where passkeys work: with accounts, at an address
browsers make them for (tests/test_passkeys.py has those addresses).

The scripts show their texts as the page carries them, so each has to be there
in both languages, with the same placeholders. What the scripts do:
tests/test_passkey_scripts.py, and in real browsers tests/browser/test_passkeys.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.api.routes import auth as auth_routes
from app.core import passkeys
from app.core.config import settings
from tests.support.passkey_device import PasskeyDevice

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"), reason="Node is not installed"
)

_SITE = "https://files.example.com"
_NO_HTTPS = "http://files.example.com"
_NO_DOMAIN = "https://192.0.2.10"

_LOCALHOST = "http://localhost:8000"

_RESET_NOTE = {
    "en": "removes them all from your account. Delete the old ones in your password manager",
    "de": "entfernt sie alle aus deinem Konto. Lösche die alten in deinem Passwortmanager",
}


def _page(client: TestClient, path: str, **headers: str) -> BeautifulSoup:
    response = client.get(path, headers=headers)
    assert response.status_code == 200, path
    return BeautifulSoup(response.text, "html.parser")


def _scripts(page: BeautifulSoup) -> set[str]:
    return {Path(tag["src"].split("?")[0]).name for tag in page.find_all("script", src=True)}


# ── Only where they work ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("base_url", "host", "offered"),
    [
        (_SITE, "files.example.com", True),
        (_LOCALHOST, "localhost:8000", True),
        (_LOCALHOST, "192.0.2.10:8000", False),
        (_NO_HTTPS, "files.example.com", False),
        (_NO_DOMAIN, "192.0.2.10", False),
    ],
)
def test_the_pages_offer_passkeys_only_where_they_work(
    client, accounts_on, monkeypatch, base_url, host, offered
):
    monkeypatch.setattr(settings, "app_base_url", base_url)
    sign_in, account, reset = (
        _page(client, f"/en/{page}", host=host) for page in ("login", "dashboard", "reset-password")
    )
    offers = {
        "button": sign_in.find(id="passkey-btn") is not None,
        "suggestion": "webauthn" in sign_in.find(id="email")["autocomplete"].split(),
        "script of the sign-in page": "login-passkey.js" in _scripts(sign_in),
        "menu": sign_in.find(id="nav-auth-desktop").has_attr("data-passkeys"),
        "list": account.find(id="passkeys") is not None,
        "script of the account page": "dashboard-passkeys.js" in _scripts(account),
        "note on the reset page": _RESET_NOTE["en"] in reset.get_text(),
        # Nor does any other text there name them.
        **{f"{page.title.text}": "asskey" in str(page) for page in (sign_in, account, reset)},
    }
    assert set(offers.values()) == {offered}, offers


@pytest.mark.parametrize(("base_url", "said"), [(_SITE, True), (_NO_HTTPS, False)])
@pytest.mark.parametrize("locale", ["en", "de"])
def test_the_reset_mail_says_that_passkeys_go(accounts_on, monkeypatch, locale, base_url, said):
    monkeypatch.setattr(settings, "app_base_url", base_url)
    _, html, text = auth_routes._render_reset_emails(
        "alice@example.com", f"{base_url}/reset-password#token=t", locale
    )
    assert (_RESET_NOTE[locale] in html, _RESET_NOTE[locale] in text) == (said, said)


def test_the_button_waits_for_a_browser_that_can_use_passkeys(client, accounts_on):
    """Without the script, or in a browser without passkeys, nobody sees a
    button that does nothing."""
    assert "hidden" in _page(client, "/en/login").find(id="passkey-login")["class"]


@pytest.mark.parametrize("locale", ["en", "de"])
def test_the_way_out_after_a_lost_device_is_one_that_works(
    client, accounts_on, monkeypatch, locale
):
    """Resetting the password takes an email. Where the server sends none, only
    whoever runs it can sign a device out."""
    hints = []
    for smtp_host in ("smtp.example.com", ""):
        monkeypatch.setattr(settings, "smtp_host", smtp_host)
        card = _page(client, f"/{locale}/dashboard").find(id="passkeys")
        links = [a["href"] for a in card.find_all("a")]
        assert links == ([f"/{locale}/forgot-password"] * 2 if smtp_host else [])
        hints.append(card.find(id="passkeys-lost").get_text(" ", strip=True))
    asks_the_operator = {"en": "ask whoever runs this site", "de": "bitte den Betreiber"}
    assert [asks_the_operator[locale] in hint for hint in hints] == [False, True]


@pytest.mark.parametrize(("locale", "waits"), [("en", "tomorrow"), ("de", "morgen")])
def test_too_many_attempts_to_add_one_name_both_waits(client, accounts_on, locale, waits):
    """Five a minute, twenty a day: "in a minute" alone would be wrong for the
    second."""
    status = _page(client, f"/{locale}/dashboard").find(id="passkey-form-status")
    assert "minute" in status["data-err-429"].lower() and waits in status["data-err-429"]


# ── The texts the scripts show ────────────────────────────────────────────────


def _texts(tag: Tag) -> dict[str, str]:
    return {
        name: value
        for name, value in tag.attrs.items()
        if name.startswith("data-") and name not in ("data-component", "data-tone")
    }


@pytest.mark.parametrize(
    ("page", "element"),
    [
        ("login", "error-msg"),
        ("dashboard", "passkey-form-status"),
        ("dashboard", "passkey-msg"),
        ("dashboard", "passkeys-list"),
    ],
)
def test_every_text_exists_in_both_languages(client, accounts_on, page, element):
    english, german = (
        _texts(_page(client, f"/{lang}/{page}").find(id=element)) for lang in ("en", "de")
    )
    assert english and english.keys() == german.keys()
    for name, text in english.items():
        assert text and german[name] and german[name] != text, name
        assert re.findall(r"{\w+}", german[name]) == re.findall(r"{\w+}", text), name


@pytest.mark.parametrize(
    ("script", "page"), [("login-passkey.js", "login"), ("dashboard-passkeys.js", "dashboard")]
)
def test_every_attribute_a_script_names_is_on_its_page(client, accounts_on, script, page):
    """tests/test_dataset_reads.py checks what is read as ``dataset.<key>``;
    this checks what is read by the attribute's name."""
    source = (JS / script).read_text(encoding="utf-8")
    names = set(re.findall(r"'(data-[a-z0-9-]+)'", source))
    assert names, f"{script} names no attribute: did the quotes change?"
    html = client.get(f"/en/{page}").text
    # 'data-err-' + status: one of them is enough here.
    missing = {n for n in names if f" {n}" + ("" if n.endswith("-") else '="') not in html}
    assert not missing


# ── Between the server and the device ─────────────────────────────────────────

# Runs webauthn.js with a stand-in for navigator.credentials that answers with
# what the test names, and prints what the device was asked and what comes back.
_RUN_JS = r"""
const fs = require('fs');
const vm = require('vm');
const { call, options, answer } = JSON.parse(fs.readFileSync(0, 'utf8'));
const buffer = (text) => new Uint8Array(Buffer.from(text, 'base64url')).buffer;
const response = {};
for (const [part, text] of Object.entries(answer.response)) response[part] = buffer(text);
let asked = null;
const device = async (request) => { asked = request; return { rawId: buffer(answer.rawId), response }; };
const page = {
  window: {}, atob, btoa, Uint8Array,
  navigator: { credentials: { create: device, get: device } },
};
vm.createContext(page);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), page);
const hex = (key, value) => (ArrayBuffer.isView(value) ? 'bytes:' + Buffer.from(value).toString('hex') : value);
page.window.FM_passkey[call](options, { mediation: 'conditional' }).then((sent) => {
  console.log(JSON.stringify({ asked, sent }, hex));
});
"""


def _run_in_node(call: str, options: dict, answer: dict) -> dict:
    result = subprocess.run(
        [NODE, "-e", _RUN_JS, str(JS / "webauthn.js")],
        input=json.dumps({"call": call, "options": options, "answer": answer}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_the_script_hands_over_bytes_and_returns_what_the_server_takes(accounts_on, monkeypatch):
    """The server's options hold binary values as text, the browser wants
    bytes, and the answer travels back as text: the server's own checks accept
    it, so both sides agree on every field."""
    monkeypatch.setattr(settings, "app_base_url", _SITE)
    party = passkeys.relying_party()
    user_id, known_id = uuid.uuid4(), bytes(range(250, 256)) * 6
    device = PasskeyDevice(origin=_SITE, credential_id=b"\xfb\xef\xff" * 6 + b"\xff")

    options, challenge = passkeys.new_passkey_options(
        party, user_id=user_id, email="alice@example.com", known_ids=[known_id]
    )
    answer = device.create(options)
    ran = _run_in_node("create", options, answer)
    # base64url without padding, whatever the bytes
    assert ran["sent"] == {part: answer[part] for part in ("rawId", "response")}
    asked = ran["asked"]["publicKey"]
    assert asked["user"]["id"] == f"bytes:{user_id.bytes.hex()}"
    assert [known["id"] for known in asked["excludeCredentials"]] == [f"bytes:{known_id.hex()}"]
    assert asked["rp"] == options["rp"] and asked["challenge"].startswith("bytes:")
    added = passkeys.check_new_passkey(party, challenge, ran["sent"])

    options, challenge = passkeys.sign_in_options(party)
    answer = device.get(options)
    ran = _run_in_node("get", options, answer)
    assert ran["sent"] == {part: answer[part] for part in ("rawId", "response")}
    assert ran["asked"]["mediation"] == "conditional"
    assert ran["asked"]["publicKey"]["challenge"].startswith("bytes:")
    passkeys.check_sign_in(
        party,
        challenge,
        ran["sent"],
        credential_id=added.credential_id,
        public_key=added.public_key,
        user_id=user_id,
    )
