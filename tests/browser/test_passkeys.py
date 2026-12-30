# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkeys on the sign-in page and in the account, in Chromium and in WebKit.

The real pages and scripts under the real Content-Security-Policy. These
browsers have no fingerprint reader and this server has no database, so the
test stands in for both: the device answers with fixed bytes, the API from a
list the test keeps. What the server makes of a right and of a wrong answer is
tested without a browser (tests/test_passkeys.py, tests/test_passkey_routes.py).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, Route, expect
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.templates import templates
from app.db import base as db_base

_NOW = "2027-01-08T10:00:00Z"

# Runs before the page's own scripts. A browser without passkeys (WebKit on
# Linux) gets the names the scripts look for as well.
_DEVICE = """
const bytes = (text) => new TextEncoder().encode(text).buffer;
const answer = {
  rawId: bytes('id'),
  response: {
    clientDataJSON: bytes('client'), attestationObject: bytes('made'),
    authenticatorData: bytes('device'), signature: bytes('signed'), userHandle: bytes('alice'),
  },
};
window.PublicKeyCredential = function () {};
Object.defineProperty(navigator, 'credentials', {
  value: { create: async () => answer, get: async () => answer },
});
"""


class Account:
    """The API's stand-in: one account, its passkeys and what the page sent."""

    def __init__(self) -> None:
        self.passkeys: list[dict[str, Any]] = []
        self.sent: dict[str, Any] = {}

    def handle(self, route: Route) -> None:
        request = route.request
        call = f"{request.method} {urlsplit(request.url).path.removeprefix('/api/v1')}"
        self.sent[call] = request.post_data_json if request.post_data else None
        status, body = self._answer(call)
        route.fulfill(status=status, json=body)

    def _answer(self, call: str) -> tuple[int, Any]:
        match call:
            case "GET /auth/me":
                user = {"email": "alice@example.com", "tier": "free", "created_at": _NOW}
                return 200, user
            case "GET /keys":
                return 200, []
            case "POST /auth/passkey-login/options":
                return 200, {"options": {"challenge": "YXNr"}, "state": "asked"}
            case "POST /auth/passkey-login":
                return 200, {"access_token": "access", "refresh_token": "refresh"}
            case "GET /auth/passkeys":
                return 200, self.passkeys
            case "POST /auth/passkeys/options":
                options = {
                    "rp": {"id": "127.0.0.1", "name": "FileMorph"},
                    "user": {"id": "YWxpY2U", "name": "alice@example.com"},
                    "challenge": "YXNr",
                    "excludeCredentials": [],
                }
                return 200, {"options": options, "state": "asked"}
            case "POST /auth/passkeys":
                self.passkeys = [{"id": "1", "credential_id": "aWQ", "label": "Phone"}]
                self.passkeys[0] |= {"created_at": _NOW, "last_used_at": None}
                return 201, self.passkeys[0]
            case "PATCH /auth/passkeys/1":
                self.passkeys[0] |= self.sent[call]
                return 200, self.passkeys[0]
            case "DELETE /auth/passkeys/1":
                self.passkeys = []
                return 204, None
        return 404, {"detail": "Endpoint not found."}


@pytest.fixture
def account(page: Page, server, monkeypatch) -> Account:
    """The page on a server with accounts, with the stand-ins in place."""
    monkeypatch.setattr(db_base, "AsyncSessionLocal", async_sessionmaker())
    # The scripts offer passkeys at the site's own address only.
    monkeypatch.setitem(templates.env.globals, "app_base_url", server.base_url)
    account = Account()
    page.route("**/api/v1/**", account.handle)
    page.add_init_script(_DEVICE)
    return account


def test_a_passkey_signs_in(page: Page, server, account: Account) -> None:
    page.goto(f"{server.base_url}/en/login")
    page.get_by_role("button", name="Sign in with a passkey").click()
    expect(page.locator("#passkeys")).to_be_visible()  # the account page
    assert page.evaluate("localStorage.getItem('fm_access_token')") == "access"
    assert account.sent["POST /auth/passkey-login"] == {
        "state": "asked",
        "credential": {
            "rawId": "aWQ",
            "response": {
                "clientDataJSON": "Y2xpZW50",
                "authenticatorData": "ZGV2aWNl",
                "signature": "c2lnbmVk",
                "userHandle": "YWxpY2U",
            },
        },
    }


def test_a_passkey_is_added_renamed_and_removed(page: Page, server, account: Account) -> None:
    page.add_init_script("localStorage.setItem('fm_access_token', 'access')")
    page.goto(f"{server.base_url}/en/dashboard#passkeys")
    card = page.locator("#passkeys")
    expect(card).to_contain_text("No passkeys yet.")

    card.get_by_role("button", name="Add").click()
    card.get_by_label("Enter your password:").fill("a password")
    card.get_by_role("button", name="Continue").click()
    expect(card).to_contain_text("“Phone” is saved.")
    assert account.sent["POST /auth/passkeys/options"] == {"password": "a password"}
    assert account.sent["POST /auth/passkeys"] == {
        "state": "asked",
        "credential": {
            "rawId": "aWQ",
            "response": {"clientDataJSON": "Y2xpZW50", "attestationObject": "bWFkZQ"},
        },
    }

    row = card.get_by_role("listitem")
    row.get_by_role("button", name="Rename").click()
    row.get_by_label("Name").fill("Tablet")
    row.get_by_role("button", name="Save").click()
    expect(row).to_contain_text("Tablet")

    questions: list[str] = []
    page.on("dialog", lambda dialog: (questions.append(dialog.message), dialog.accept()))
    row.get_by_role("button", name="Remove").click()
    expect(card).to_contain_text("“Tablet” is removed.")
    expect(card).to_contain_text("No passkeys yet.")
    assert len(questions) == 1 and "“Tablet”" in questions[0]
