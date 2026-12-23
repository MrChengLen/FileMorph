# SPDX-License-Identifier: AGPL-3.0-or-later
"""The account pages are built from the shared components (UI frame, package 4a).

Sign-in, registration, password reset, email confirmation, the dashboard, the
cancellation page and the page after deleting an account. These checks keep
them from drifting back to hand-made markup:

- one title token (text-h-page) on every account page;
- every message box on the forms is the notice component, errors with
  role="alert";
- every box or form section a script hides or shows sits in a flex column
  with gap: space-y counts siblings hidden by class, so while one is hidden
  the element after it keeps its top margin, an empty strip in the card;
- no stack ends with an empty status line: its top margin falls through to
  the bottom of the card as a strip;
- the dashboard's status lines share one size, and the Revoke button that
  dashboard.js builds wears the template's small danger button;
- the email address is never cut off;
- the account menu: a 44-px avatar target, and a panel the pointer reaches
  without crossing a gap.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.templates import templates

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
STRIPE_TEST_KEY = "sk_test_dummy"  # gitleaks:allow — a placeholder, never a real key

_ACCOUNT_PAGES = [
    "/en/login",
    "/en/register",
    "/en/complete-registration",
    "/en/forgot-password",
    "/en/reset-password",
    "/en/verify-email",
    "/en/dashboard",
    "/en/account-deleted",
    "/en/cancel",
]

# The boxes each form's script shows, with their tone.
_FORM_MESSAGES = {
    "/en/login": [("error-msg", "err")],
    "/en/register": [("error-msg", "err"), ("success-msg", "ok")],
    "/en/complete-registration": [("no-token-msg", "warn"), ("error-msg", "err")],
    "/en/forgot-password": [("error-msg", "err"), ("success-msg", "ok")],
    "/en/reset-password": [("no-token-msg", "warn"), ("error-msg", "err"), ("success-msg", "ok")],
    "/en/verify-email": [
        ("no-token-msg", "warn"),
        ("pending-msg", "info"),
        ("success-msg", "ok"),
        ("error-msg", "err"),
    ],
}

# A margin utility, with or without variants (mt-4, sm:mb-2, -mx-1 …).
_MARGIN = re.compile(r"^(?:[\w-]+:)*-?m[trblxy]?-")


@pytest.fixture
def stripe_on(monkeypatch):
    """The cancellation page and the dashboard's billing card render with Stripe
    only (the route reads ``settings``, the template the Jinja global)."""
    monkeypatch.setattr(settings, "stripe_secret_key", STRIPE_TEST_KEY)
    monkeypatch.setitem(templates.env.globals, "stripe_enabled", True)


def _main(client: TestClient, path: str) -> Tag:
    response = client.get(path)
    assert response.status_code == 200, path
    return BeautifulSoup(response.text, "html.parser").find("main")


def _classes(start_tag: str) -> set[str]:
    """The classes of a start tag that a script writes out as text."""
    match = re.search(r'class="([^"]+)"', start_tag)
    return set(match.group(1).split()) if match else set()


@pytest.mark.parametrize("path", _ACCOUNT_PAGES)
def test_account_pages_share_one_title_token(client, accounts_on, stripe_on, path):
    headings = _main(client, path).find_all("h1")
    assert len(headings) == 1 and "text-h-page" in headings[0]["class"], path


@pytest.mark.parametrize("path", _ACCOUNT_PAGES)
def test_no_stack_opens_with_a_box_shown_later(client, accounts_on, stripe_on, path):
    offenders = []
    for stack in _main(client, path).find_all(class_=re.compile(r"^space-y-")):
        first = next((child for child in stack.children if child.name), None)
        if first is not None and "hidden" in first.get("class", []):
            offenders.append(first.get("id") or first.name)
    assert not offenders, f"{path}: use a flex column with gap for {offenders}"


@pytest.mark.parametrize("path", sorted(_FORM_MESSAGES))
def test_parts_a_script_toggles_sit_in_a_flex_column(client, accounts_on, path):
    """forgot-password hides its form section after sending and shows the
    success box below it: in a space-y stack that box kept its 16-px top
    margin. In a flex column a hidden part takes its gap with it."""
    main = _main(client, path)
    parts = [box_id for box_id, _ in _FORM_MESSAGES[path]]
    if main.find(id="form-section"):
        parts.append("form-section")
    for part_id in parts:
        part = main.find(id=part_id)
        parent = set(part.parent.get("class", []))
        assert {"flex", "flex-col"} <= parent, part_id
        assert any(c.startswith("gap-") for c in parent), part_id
        assert not any(_MARGIN.match(c) for c in part.get("class", [])), part_id


@pytest.mark.parametrize("path", _ACCOUNT_PAGES)
def test_no_stack_ends_with_an_empty_status_line(client, accounts_on, stripe_on, path):
    """An empty status line at the end of a space-y stack keeps its top margin,
    and the margin falls through to the bottom of the card (the Danger zone
    had a 16-px strip under "Delete account"). In the middle of a stack it
    folds into the next gap."""
    offenders = []
    for stack in _main(client, path).find_all(class_=re.compile(r"^space-y-")):
        children = [child for child in stack.children if child.name]
        last = children[-1] if children else None
        if (
            last is not None
            and last.has_attr("aria-live")
            and "hidden" not in last.get("class", [])
            and not last.get_text(strip=True)
        ):
            offenders.append(last.get("id") or last.name)
    assert not offenders, f"{path}: move {offenders} up, e.g. above the buttons"


@pytest.mark.parametrize("path", sorted(_FORM_MESSAGES))
def test_account_form_messages_are_notices(client, accounts_on, path):
    main = _main(client, path)
    for box_id, tone in _FORM_MESSAGES[path]:
        box = main.find(id=box_id)
        assert box["data-component"] == "notice" and box["data-tone"] == tone, box_id
        assert "hidden" in box["class"], f"{box_id}: only the page's script shows it"
        if tone == "err":
            assert box.get("role") == "alert", box_id


def test_reset_password_error_sits_above_the_button_and_success_has_one_way_back(
    client, accounts_on
):
    main = _main(client, "/en/reset-password")
    ids = [el["id"] for el in main.find(id="form-section").find_all(id=True)]
    assert ids.index("error-msg") < ids.index("reset-btn"), "as on the other account forms"
    # The success box used to repeat the "Back to Sign In" link right above the
    # one that is always there.
    assert not main.find(id="success-msg").find("a")
    assert len(main.find_all("a", href="/en/login")) == 1


def test_dashboard_status_lines_share_one_size(client, accounts_on, stripe_on):
    main = _main(client, "/en/dashboard")
    for line_id in (
        "billing-action-status",
        "create-key-status",
        "revoke-key-status",
        "email-lang-status",
        "delete-status",
    ):
        line = main.find(id=line_id)
        assert "text-sm" in line["class"] and line["aria-live"] == "polite", line_id


def test_the_email_address_is_never_cut_off(client, accounts_on):
    """The address names the account: a long one wraps instead of ending in
    "…", on the dashboard and in the account menu."""
    email = set(_main(client, "/en/dashboard").find(id="user-email")["class"])
    assert "break-all" in email and "truncate" not in email
    js = (JS / "auth.js").read_text(encoding="utf-8")
    line = re.search(r"<p[^>]*>\$\{escapeHtml\(user\.email\)\}</p>", js)
    assert line, "the account menu no longer shows the email address"
    assert "break-all" in _classes(line.group(0)) and "truncate" not in _classes(line.group(0))


def test_revoke_wears_the_small_danger_button():
    """dashboard.js builds the key rows; their Revoke button copies the classes
    of the template's small danger button, so it looks like "Delete account".
    A changed macro shows up here, not as two different red buttons."""
    macro = templates.env.get_template("_components/button.html").module.button
    button = BeautifulSoup(str(macro("Revoke", variant="danger", size="sm")), "html.parser").button
    expected = {c for c in button["class"] if not c.startswith("disabled:")}
    js = (JS / "dashboard.js").read_text(encoding="utf-8")
    revoke = re.search(r"<button[^>]*data-revoke-id[^>]*>", js)
    assert revoke, "the Revoke button is no longer built in dashboard.js"
    assert expected <= _classes(revoke.group(0))


def test_account_menu_avatar_is_a_44px_target_and_its_panel_has_no_gap():
    """The 32-px circle sits in a 44-px button (the target size used across the
    site; WCAG 2.5.8 asks for 24 px) whose negative margin keeps the header
    height. The panel hangs from the bottom of the group with padding as a
    bridge (top-10 left an empty 8-px strip the pointer had to cross)."""
    js = (JS / "auth.js").read_text(encoding="utf-8")
    avatar = re.search(r"<button[^>]*aria-expanded[^>]*>", js)
    assert avatar and {"size-11", "-m-1.5"} <= _classes(avatar.group(0))
    # The panel is the element right after the avatar button (auth.js toggles
    # it as avatar.nextElementSibling).
    panel = re.search(r"</button>\s*<div[^>]*>", js[avatar.end() :])
    classes = _classes(panel.group(0)) if panel else set()
    assert {"absolute", "top-full", "pt-2"} <= classes and "top-10" not in classes
