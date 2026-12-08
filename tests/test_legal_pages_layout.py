# SPDX-License-Identifier: AGPL-3.0-or-later
"""The legal pages read as heading, short paragraphs, then the content.

The terms and the privacy policy got this layout in 2026-12 (the imprint
already had it): no wall of text. These checks keep the pages from sliding
back into run-on paragraphs:

1. Every subsection has a heading of its own (h3) instead of a bold lead-in
   inside a paragraph: 2a–2i, the two providers in § 3a and account deletion
   in the privacy policy; redaction (§ 4) and the early expiry of the right
   of withdrawal (§ 9) in the terms.
2. In the privacy policy, every "Legal basis:" and "Retention:" opens its
   own paragraph as a bold label, in both languages; none sits inside one.
3. No paragraph runs longer than MAX_PARAGRAPH_CHARS.
"""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup, Tag


def _main(client, path: str) -> Tag:
    res = client.get(path)
    assert res.status_code == 200
    return BeautifulSoup(res.text, "html.parser").find("main")


def _text(node: Tag) -> str:
    return " ".join(node.get_text(" ", strip=True).split())


SUBHEADINGS = {
    "/en/privacy": [
        "2a. Uploaded files",
        "2b. User accounts (Cloud Edition)",
        "2c. Transactional emails",
        "2d. Server logs",
        "2e. API keys",
        "2f. Contact form and email",
        "2g. Online cancellation (Cloud Edition)",
        "2h. Audit log (Cloud Edition)",
        "2i. PII redaction (paid add-on)",
        "Zoho (email)",
        "Stripe (payments — only while we offer paid plans; currently we do not)",
        "Account deletion",
    ],
    "/de/privacy": [
        "2a. Hochgeladene Dateien",
        "2b. Nutzerkonten (Cloud Edition)",
        "2c. Transaktions-E-Mails",
        "2d. Server-Logs",
        "2e. API-Keys",
        "2f. Kontaktformular und E-Mail",
        "2g. Online-Kündigung (Cloud Edition)",
        "2h. Audit-Log (Cloud Edition)",
        "2i. PII-Schwärzung (kostenpflichtige Zusatzfunktion)",
        "Zoho (E-Mail)",
        "Stripe (Zahlungen – nur solange wir kostenpflichtige Tarife anbieten; derzeit nicht)",
        "Konto-Löschung",
    ],
    "/en/terms": [
        "Redaction — scope and no guarantee of anonymization",
        "Early expiration of the right of withdrawal",
    ],
    "/de/terms": [
        "Schwärzung — Umfang und keine Garantie der Anonymisierung",
        "Vorzeitiges Erlöschen des Widerrufsrechts",
    ],
}


@pytest.mark.parametrize("path", list(SUBHEADINGS))
def test_every_subsection_has_its_own_heading(client, redact_enabled, path):
    # With the redaction add-on on, so § 2i and the terms' redaction part render too.
    headings = [_text(h) for h in _main(client, path).find_all("h3")]
    expected = SUBHEADINGS[path]
    assert [h for h in headings if h in expected] == expected


LABELS = {"en": ("Legal basis:", "Retention:"), "de": ("Rechtsgrundlage:", "Speicherdauer:")}


@pytest.mark.parametrize("locale", ["en", "de"])
def test_legal_basis_and_retention_open_their_paragraph(client, redact_enabled, locale):
    # Every occurrence of a label counts, so one that slides back into the
    # middle of a paragraph fails too, not only one that loses its bold.
    main = _main(client, f"/{locale}/privacy")
    for label in LABELS[locale]:
        openers = [
            p
            for p in main.find_all("p")
            if p.strong and _text(p.strong) == label and _text(p).startswith(label)
        ]
        assert openers, label
        assert len(openers) == _text(main).count(label), label


# Beyond this a paragraph reads as a wall of text on a phone; today's longest
# (the objection box in the privacy policy) stays below it.
MAX_PARAGRAPH_CHARS = 1000


@pytest.mark.parametrize("path", list(SUBHEADINGS))
def test_no_paragraph_is_a_wall_of_text(client, redact_enabled, path):
    longest = max((_text(p) for p in _main(client, path).find_all("p")), key=len)
    assert len(longest) <= MAX_PARAGRAPH_CHARS, longest[:80]
