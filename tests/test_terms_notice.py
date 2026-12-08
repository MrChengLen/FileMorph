# SPDX-License-Identifier: AGPL-3.0-or-later
"""The terms are named where people agree to them, and read the way German law allows.

1. Every tool card names the terms right below its start button, under the
   location hint, and the sign-up form names them together with the privacy
   policy: German law (§ 305(2) BGB) wants the terms pointed out when the
   contract is made, a footer link alone is not enough.
2. The terms leave the files, and the duty to be allowed to use them, with
   the uploader (an indemnity only for a breach they are to blame for, a
   right to block), use the usual German liability clause instead of a
   blanket exclusion (§§ 307, 309 No. 7 BGB) and agree on Hamburg as the
   place of jurisdiction only with merchants (§ 38 ZPO), keeping the
   home-country protection of consumers (Art. 6 Rome I). No warranty
   disclaimer is left, in the terms or in the imprint, and the terms say
   they are filemorph.io's.
3. The German terms say "du" throughout, the AI-only paragraphs included,
   and no template string of MIN_CHECKED_MSGID_CHARS or more characters
   shows in English, headings included.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from jinja2.ext import babel_extract

TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "templates" / "terms.html"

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
def test_sign_up_form_names_terms_and_privacy(client, accounts_on, locale):
    hint = _main(client, f"/{locale}/register").find(id="reg-btn").find_next("p")
    assert _text(hint) == SIGN_UP_HINT[locale]
    assert [a["href"] for a in hint.find_all("a")] == [f"/{locale}/terms", f"/{locale}/privacy"]


TERMS = {
    "en": [
        "These Terms apply to filemorph.io",
        "You are responsible for the files you upload.",
        "Infringe the intellectual property, personality or data protection rights of others",
        "you indemnify us against that claim",
        "the necessary costs of our legal defence at statutory fee rates",
        "This does not apply if the breach is not your fault.",
        "we may refuse your requests and block your account",
        "serious or repeated breaches, we may terminate it",
        "We are liable without limitation for intent and gross negligence, including that of "
        "our legal representatives and vicarious agents",
        "and then only for the typical, foreseeable damage",
        "you also keep the protection of the mandatory provisions of the law of the country "
        "where you usually live",
        "If you are a merchant or a legal entity under public law, the place of jurisdiction is Hamburg",
    ],
    "de": [
        "Diese Bedingungen gelten für filemorph.io",
        "Du bist für die Dateien verantwortlich, die du hochlädst.",
        "geistiges Eigentum, Persönlichkeits- oder Datenschutzrechte anderer",
        "stellst du uns davon frei",
        "der notwendigen Kosten unserer Rechtsverteidigung in gesetzlicher Höhe",
        "Das gilt nicht, wenn du den Verstoß nicht zu vertreten hast.",
        "können wir deine Anfragen ablehnen und dein Konto sperren",
        "wiederholten Verstößen können wir es kündigen",
        "Wir haften unbeschränkt für Vorsatz und grobe Fahrlässigkeit, auch unserer "
        "gesetzlichen Vertreter und Erfüllungsgehilfen",
        "und dann nur für den typischen, vorhersehbaren Schaden",
        "behältst du zusätzlich den Schutz der zwingenden Vorschriften des Landes, "
        "in dem du gewöhnlich lebst",
        "Bist du Kaufmann oder eine juristische Person des öffentlichen Rechts, ist Hamburg Gerichtsstand.",
    ],
}
# The blanket exclusion, the warranty disclaimers and Hamburg for everyone.
OLD_TERMS = {
    "en": [
        "To the extent permitted by applicable law",
        "without warranty",
        "Place of jurisdiction is Hamburg",
    ],
    "de": [
        "Soweit nach geltendem Recht zulässig",
        "wie besehen",
        "ohne Garantie",
        "Gerichtsstand ist Hamburg",
    ],
}


@pytest.mark.parametrize("locale", ["en", "de"])
def test_terms_hold_up_under_german_law(client, locale):
    text = _text(_main(client, f"/{locale}/terms"))
    missing = [fact for fact in TERMS[locale] if fact not in text]
    assert not missing, missing
    stale = [old for old in OLD_TERMS[locale] if old in text]
    assert not stale, stale


# The imprint called the Community Edition "without warranty and at the
# user's own risk", which § 5 of the terms now contradicts.
IMPRINT = {
    "en": ("For filemorph.io, our Terms of Use apply.", ["without warranty", "own risk"]),
    "de": (
        "Für filemorph.io gelten unsere Nutzungsbedingungen.",
        ["ohne Garantie", "eigene Verantwortung"],
    ),
}


@pytest.mark.parametrize("locale", ["en", "de"])
def test_imprint_points_to_the_terms_instead_of_a_disclaimer(client, locale):
    path = "/en/imprint" if locale == "en" else "/de/impressum"  # EN URL alias of /impressum
    text = _text(_main(client, path))
    notice, disclaimers = IMPRINT[locale]
    assert notice in text
    stale = [old for old in disclaimers if old in text]
    assert not stale, stale


# Shorter strings can turn up inside German text by chance. The privacy test
# uses the same limit, so the section headings are checked on both pages.
MIN_CHECKED_MSGID_CHARS = 8


def test_german_terms_say_du_and_have_no_english_fallback(client, redact_enabled):
    # With the redaction add-on on, so the AI-only paragraphs are rendered too.
    text = _text(_main(client, "/de/terms"))
    assert "Schwärzung" in text
    assert not re.search(r"\b(Ihr|Ihre|Ihrer|Ihren|Ihrem|Ihnen)\b", text)
    with TEMPLATE.open("rb") as fh:
        msgids = [msg for _, _, msg, _ in babel_extract(fh, ["_"], [], {})]
    leaked = [msg[:60] for msg in msgids if len(msg) >= MIN_CHECKED_MSGID_CHARS and msg in text]
    assert not leaked, leaked
