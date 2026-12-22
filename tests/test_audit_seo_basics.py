# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/audit_seo_basics.py follows the sitemap index at /sitemap.xml, and
fetches the sitemaps it lists from the audited instance only."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# scripts/ isn't a package; import the script directly.
_SPEC = importlib.util.spec_from_file_location(
    "audit_seo_basics",
    Path(__file__).resolve().parent.parent / "scripts" / "audit_seo_basics.py",
)
assert _SPEC and _SPEC.loader
audit = importlib.util.module_from_spec(_SPEC)
sys.modules["audit_seo_basics"] = audit
_SPEC.loader.exec_module(audit)

_BASE = "https://files.example"
_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def _index(*locs: str) -> str:
    entries = "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locs)
    return f'<sitemapindex xmlns="{_NS}">{entries}</sitemapindex>'


def _urlset(count: int) -> str:
    entries = "".join(f"<url><loc>{_BASE}/{n}</loc></url>" for n in range(count))
    return f'<urlset xmlns="{_NS}">{entries}</urlset>'


class _Response:
    def __init__(self, text: str | None) -> None:
        self.status_code = 404 if text is None else 200
        self.text = text or ""

    def raise_for_status(self) -> None:
        if self.status_code != 200:
            raise audit.requests.HTTPError(f"status {self.status_code}")


class _Session:
    """Answers from a dict of URL to body (404 for any other URL) and notes
    every URL it is asked for."""

    def __init__(self, bodies: dict[str, str]) -> None:
        self.bodies = bodies
        self.asked: list[str] = []

    def get(self, url: str, timeout: float) -> _Response:
        self.asked.append(url)
        return _Response(self.bodies.get(url))


def test_counts_the_urls_of_every_sitemap_the_index_lists():
    session = _Session(
        {
            f"{_BASE}/sitemap.xml": _index(
                f"{_BASE}/sitemap-pages.xml", f"{_BASE}/sitemap-tools.xml"
            ),
            f"{_BASE}/sitemap-pages.xml": _urlset(2),
            f"{_BASE}/sitemap-tools.xml": _urlset(3),
        }
    )
    result = audit.check_sitemap_xml(_BASE, session)
    assert (result.status, result.detail) == ("pass", "200 OK, 5 URL entries in 2 sitemaps")


def test_a_listed_sitemap_that_does_not_answer_fails_the_check():
    session = _Session({f"{_BASE}/sitemap.xml": _index(f"{_BASE}/sitemap-pages.xml")})
    assert audit.check_sitemap_xml(_BASE, session).status == "fail"


def test_listed_sitemaps_are_fetched_from_the_audited_instance_only():
    # A <loc> whose path holds a whole URL must not send the audit to that host.
    loc = f"{_BASE}/https://elsewhere.example/sitemap.xml"
    session = _Session({f"{_BASE}/sitemap.xml": _index(loc)})
    audit.check_sitemap_xml(_BASE, session)
    assert session.asked == [f"{_BASE}/sitemap.xml", loc]
