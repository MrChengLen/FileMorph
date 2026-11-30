# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homepage, /tools and /formats on the shared components (UI frame,
package 3c).

- Homepage: only the tool is a card; every reading section below it is a
  divided section (no box), #self-hosted included, in every variant.
- /tools and /formats: the shared page header, a 42rem intro and 24 px
  section headings.
- /formats: the chips are 32 px targets, and no element the format search
  hides by its hidden attribute carries a display class (one would beat the
  attribute, and a filtered-out group would stay visible); no chip carries a
  breakpoint display class (one would beat the hidden class).
"""

from __future__ import annotations

import re

import pytest
from bs4 import BeautifulSoup

from app.core.config import settings
from app.core.templates import templates

# Any Tailwind display utility, with or without variant prefixes (sm:grid,
# md:hover:flex …).
_DISPLAY = re.compile(
    r"^(?:[\w-]+:)*(?:block|inline(?:-block|-flex|-grid|-table)?|flex|grid|flow-root"
    r"|contents|list-item|table(?:-[\w-]+)?)$"
)


STRIPE_TEST_KEY = "sk_test_dummy"  # gitleaks:allow — a placeholder, never a real key


def _main(client, path: str) -> BeautifulSoup:
    return BeautifulSoup(client.get(path).text, "html.parser").find("main")


@pytest.fixture(
    params=[(False, False, 4), (True, False, 5), (True, True, 5)],
    ids=["community", "pricing-free", "pricing-plans"],
)
def homepage_variant(request, monkeypatch) -> int:
    """Commercial pages off (a Community self-host), on without Stripe
    (filemorph.io: the free teaser) and on with Stripe (the plans teaser);
    returns how many reading sections the homepage then has."""
    pricing, stripe, sections = request.param
    monkeypatch.setattr(settings, "pricing_page_enabled", pricing)
    monkeypatch.setitem(templates.env.globals, "pricing_enabled", pricing)
    monkeypatch.setattr(settings, "stripe_secret_key", STRIPE_TEST_KEY if stripe else "")
    monkeypatch.setitem(templates.env.globals, "stripe_enabled", stripe)
    return sections


@pytest.mark.parametrize("prefix", ["/en", "/de"])
def test_homepage_reading_sections_have_no_box(client, homepage_variant, prefix):
    main = _main(client, f"{prefix}/")
    sections = main.find_all("section", attrs={"data-component": "section"})
    assert len(sections) == homepage_variant
    for section in sections:
        classes = set(section["class"])
        assert {"border-t", "border-hairline", "text-base"} <= classes
        assert not classes & {"rounded-card", "rounded-xl", "bg-surface-raised", "p-card-pad-md"}
    assert sections[0]["id"] == "self-hosted"


@pytest.mark.parametrize("path", ["/en/tools", "/de/tools", "/en/formats", "/de/formats"])
def test_catalogue_pages_use_the_shared_page_header(client, path):
    main = _main(client, path)
    header = main.find(attrs={"data-component": "page-header"})
    assert header is not None
    assert "text-h-page" in header.find("h1")["class"]
    assert len(main.find_all("h1")) == 1
    # The intro sits in the 42rem reading column, right below the header.
    intro = header.find_next_sibling()
    assert "max-w-prose-narrow" in intro["class"]
    for h2 in main.find_all("h2"):
        assert {"text-h-sect", "text-ink"} <= set(h2["class"]), h2.get_text(strip=True)


def test_format_chips_are_32px_targets_at_14px(client):
    main = _main(client, "/en/formats")
    chips = main.select("[data-pair], [data-formats]")
    assert chips
    for chip in chips:
        assert {"min-h-8", "text-sm", "rounded-control"} <= set(chip["class"]), chip
        # A breakpoint display class would beat the hidden class the search sets.
        assert not [c for c in chip["class"] if ":" in c and _DISPLAY.match(c)], chip


def test_filter_groups_carry_no_display_class(client):
    """format-filter.js hides a group and the empty-state box with the hidden
    attribute; a display class on the same element would keep it visible."""
    main = _main(client, "/en/formats")
    hidden_by_attribute = main.select("[data-filter-group], #format-empty")
    assert len(hidden_by_attribute) > 1
    for el in hidden_by_attribute:
        assert not [c for c in el.get("class", []) if _DISPLAY.match(c)], el.name


@pytest.mark.parametrize(
    ("cls", "is_display"),
    [
        ("flex", True),
        ("sm:grid", True),
        ("md:hover:inline-flex", True),
        ("flow-root", True),
        ("table-row", True),
        ("hidden", False),
        ("space-y-4", False),
        ("flex-wrap", False),
        ("inline-block-x", False),
    ],
)
def test_display_pattern_catches_what_it_guards(cls, is_display):
    assert bool(_DISPLAY.match(cls)) is is_display
