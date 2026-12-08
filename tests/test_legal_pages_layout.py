# SPDX-License-Identifier: AGPL-3.0-or-later
"""The legal pages read as heading, short paragraphs, then the content.

The terms and the privacy policy got this layout in 2026-12 (the imprint
already had it): no wall of text. These checks keep the pages from sliding
back into run-on paragraphs:

1. Every subsection has a heading of its own (h3) instead of a bold lead-in
   inside a paragraph: 2a–2i, the two providers in § 3a and account deletion
   in the privacy policy; redaction (§ 4) and the early expiry of the right
   of withdrawal (§ 9) in the terms. The two redaction parts, heading and
   text, show only while the redaction add-on is on.
2. In the privacy policy, every "Legal basis:" and "Retention:" opens its
   own paragraph as a bold label, in both languages; none sits inside one.
3. No paragraph runs longer than its page's cap in MAX_PARAGRAPH_CHARS.
"""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup, Tag

from app.core.config import settings
from app.core.templates import templates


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


# The heading and a sentence from the end of each redaction part: all of them
# show with the add-on on, none with it off. The sentence catches an endif that
# slips up into the part; the "on" case fails once a sentence is reworded, so
# the list cannot go stale and check nothing.
ADD_ON_TEXT = {
    "/en/privacy": [
        "2i. PII redaction (paid add-on)",
        "Retention of redaction inputs and outputs: none.",
    ],
    "/de/privacy": [
        "2i. PII-Schwärzung (kostenpflichtige Zusatzfunktion)",
        "Aufbewahrung der Schwärzungs-Eingaben und -Ausgaben: keine.",
    ],
    "/en/terms": [
        "Redaction — scope and no guarantee of anonymization",
        "PDF input is intentionally not supported for redaction.",
    ],
    "/de/terms": [
        "Schwärzung — Umfang und keine Garantie der Anonymisierung",
        "PDF-Eingaben werden für die Schwärzung bewusst nicht unterstützt.",
    ],
}


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("path", list(ADD_ON_TEXT))
def test_redaction_parts_need_the_add_on(client, monkeypatch, path, on):
    # Switched on both surfaces, as in test_catalog: settings and template globals.
    monkeypatch.setattr(settings, "ai_operations_enabled", on)
    monkeypatch.setitem(templates.env.globals, "ai_operations_enabled", on)
    shown = [t for t in ADD_ON_TEXT[path] if t in _text(_main(client, path))]
    assert shown == (ADD_ON_TEXT[path] if on else [])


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


# A little above each page's longest paragraph today (privacy policy: the
# objection box; terms: the redaction notice), so neither page slides back
# towards long paragraphs. The old layout of both pages fails these caps.
MAX_PARAGRAPH_CHARS = {"privacy": 800, "terms": 500}


@pytest.mark.parametrize("path", list(SUBHEADINGS))
def test_no_paragraph_is_a_wall_of_text(client, redact_enabled, path):
    cap = MAX_PARAGRAPH_CHARS[path.rsplit("/", 1)[-1]]
    longest = max((_text(p) for p in _main(client, path).find_all("p")), key=len)
    assert len(longest) <= cap, longest[:80]
