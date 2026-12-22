# SPDX-License-Identifier: AGPL-3.0-or-later
"""The terms of use are named where people agree to them.

Every tool card names the terms right below its start button, under the
location hint, and the sign-up form names them together with the privacy
policy: German law (§ 305(2) BGB) wants the terms pointed out when the
contract is made, a footer link alone is not enough. Here the instance has
its legal pages (``operator_pages``); tests/test_operator_pages.py covers
one without them.
"""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup, Tag

pytestmark = pytest.mark.usefixtures("operator_pages")

UPLOAD_HINT = {
    "en": "By uploading, you accept our Terms of Use.",
    "de": "Mit dem Hochladen akzeptierst du unsere Nutzungsbedingungen.",
}


def _main(client, path: str) -> Tag:
    res = client.get(path)
    assert res.status_code == 200
    return BeautifulSoup(res.text, "html.parser").find("main")


def _text(node: Tag) -> str:
    return " ".join(node.get_text().split())


def _assert_terms_hint_below(main: Tag, button_id: str, locale: str) -> None:
    hints = main.select('[data-component="terms-hint"]')
    assert len(hints) == 1, f"{len(hints)} terms hints on the page"
    location = main.find(id=button_id).find_next("p")
    assert location.get("data-component") == "location-hint"
    assert location.find_next("p") is hints[0], (
        "the terms hint is not right below the location hint"
    )
    assert _text(hints[0]) == UPLOAD_HINT[locale]
    assert hints[0].find("a")["href"] == f"/{locale}/terms"


@pytest.mark.parametrize("locale", ["en", "de"])
@pytest.mark.parametrize("path, button_id", [("/", "convert-btn"), ("/pdf/split", "pdf-submit")])
def test_start_button_names_the_terms(client, path, button_id, locale):
    _assert_terms_hint_below(_main(client, f"/{locale}{path}"), button_id, locale)


@pytest.mark.parametrize("locale", ["en", "de"])
def test_redact_scan_button_names_the_terms(client, redact_enabled, locale):
    _assert_terms_hint_below(_main(client, f"/{locale}/redact"), "redact-scan-btn", locale)


SIGN_UP_HINT = {
    "en": "By creating an account, you accept our Terms of Use. "
    "How we process your data is explained in our Privacy Policy.",
    "de": "Mit der Registrierung akzeptierst du unsere Nutzungsbedingungen. "
    "Wie wir deine Daten verarbeiten, steht in der Datenschutzerklärung.",
}


@pytest.mark.parametrize("locale", ["en", "de"])
@pytest.mark.parametrize(
    "path, button_id, fixtures",
    [
        ("/register", "reg-btn", ()),
        # Where mail is set up the form asks for the address, and the page the
        # emailed link opens creates the account: both name the terms.
        ("/register", "reg-btn", ("email_on",)),
        ("/complete-registration", "complete-btn", ()),
    ],
    ids=["register", "register-by-email", "complete-registration"],
)
def test_sign_up_form_names_terms_and_privacy(
    client, accounts_on, request, locale, path, button_id, fixtures
):
    for fixture in fixtures:
        request.getfixturevalue(fixture)
    hint = _main(client, f"/{locale}{path}").find(id=button_id).find_next("p")
    assert _text(hint) == SIGN_UP_HINT[locale]
    assert [a["href"] for a in hint.find_all("a")] == [f"/{locale}/terms", f"/{locale}/privacy"]
