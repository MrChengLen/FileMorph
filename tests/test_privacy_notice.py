# SPDX-License-Identifier: AGPL-3.0-or-later
"""The processor docs name the recipients the way filemorph.io's privacy policy does.

The policy is filemorph.io's own text, served from its deployment
(OPERATOR_PAGES_DIR); these docs describe the same setup:

1. Stripe through its Irish entity, Cloudflare under the Data Privacy
   Framework, Zoho with the rare support access from India.
2. No "no third-party CDN": the pages load nothing from another domain, but
   on filemorph.io every request passes Cloudflare.
"""

from __future__ import annotations

from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_processor_docs_name_the_same_entities():
    sub = (DOCS / "sub-processors.md").read_text(encoding="utf-8")
    assert "**Stripe Payments Europe, Ltd.**" in sub and "**Stripe Inc.**" not in sub
    assert "**Cloudflare, Inc.**" in sub and "Data Privacy Framework" in sub
    assert "Indian group company" in sub
    for name in ("vendor-security-questionnaire.md", "records-of-processing-template.md"):
        text = (DOCS / name).read_text(encoding="utf-8")
        assert "Stripe Payments Europe" in text, name
        assert "Indian group company" in text, name
        assert "Zoho EU, data centres in Amsterdam (NL) and Dublin (IE) |" not in text, name


def test_processor_docs_drop_the_no_cdn_claim():
    # Like § 6 of the policy: the pages load nothing from another domain, but on
    # filemorph.io every request passes Cloudflare — so no "no third-party CDN".
    for name in ("sub-processors.md", "vendor-security-questionnaire.md", "dpa-tom-annex.md"):
        assert "third-party CDN" not in (DOCS / name).read_text(encoding="utf-8"), name
