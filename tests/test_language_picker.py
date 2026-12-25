# SPDX-License-Identifier: AGPL-3.0-or-later
"""The language choice in the navigation bar.

A button with the round flag of the page's language opens a small panel with
one link per language, each named in its own language. It sits in the bar at
every width (it was a "DE | EN" pair of text links, on phones hidden in the
menu). The button says whether the panel is open; the panel is a disclosure,
not a menu, so Tab walks its links. The flags are inline SVG: Windows draws no
flag emoji. nav.js opens and closes the panel; there is no JS runner in the
main suite, so its guards are pinned on its source, and
tests/browser/test_navigation.py runs it in real browsers.
"""

from __future__ import annotations

import re
from itertools import takewhile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from app.core.i18n import SUPPORTED_LOCALES

_NAV_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "nav.js"
# The regional indicator symbols that make up a flag emoji.
_FLAG_EMOJI = re.compile("[\U0001f1e6-\U0001f1ff]")


def _soup(client, path: str) -> BeautifulSoup:
    return BeautifulSoup(client.get(path).text, "html.parser")


@pytest.mark.parametrize(
    ("prefix", "name"),
    [("/en", "Choose language (English)"), ("/de", "Sprache wählen (Deutsch)")],
)
def test_button_names_the_choice_and_the_current_language(client, prefix, name):
    button = _soup(client, f"{prefix}/").find(id="lang-toggle")
    assert button.name == "button" and button["type"] == "button"
    assert button["aria-label"] == name
    # The flag and the chevron are pictures: the name comes from aria-label alone.
    assert not button.get_text(strip=True)
    assert all(svg.get("aria-hidden") == "true" for svg in button("svg"))


def test_button_opens_a_disclosure_and_is_big_enough(client):
    soup = _soup(client, "/en/")
    button = soup.find(id="lang-toggle")
    assert button["aria-expanded"] == "false"
    assert button["aria-controls"] == "lang-menu"
    assert {"min-h-11", "min-w-11"} <= set(button["class"]), "44 px, for a thumb"
    panel = soup.find(id=button["aria-controls"])
    assert "hidden" in panel["class"]
    assert not panel.has_attr("role"), "a disclosure, not a menu: Tab walks its links"
    # Only the flag below 640 px, a chevron next to it from there.
    chevron = button("svg")[-1]
    assert {"hidden", "sm:block"} <= set(chevron["class"])


@pytest.mark.parametrize("prefix", ["/en", "/de"])
def test_panel_lists_each_language_in_its_own_name(client, prefix):
    panel = _soup(client, f"{prefix}/tools").find(id="lang-menu")
    links = [(a["href"], a["hreflang"], a["lang"], a.get_text(strip=True)) for a in panel("a")]
    assert links == [
        ("/de/tools", "de", "de", "Deutsch"),
        ("/en/tools", "en", "en", "English"),
    ]
    current = [a["hreflang"] for a in panel("a") if a.get("aria-current") == "true"]
    assert current == [prefix.strip("/")]
    # The names sit in the template: a language added to the app needs its line there.
    assert {a["hreflang"] for a in panel("a")} == set(SUPPORTED_LOCALES)


def test_flags_are_pictures_not_emoji(client):
    html = client.get("/en/").text
    assert not _FLAG_EMOJI.search(html), "Windows shows a flag emoji as two letters"
    picker = BeautifulSoup(html, "html.parser").find(id="lang-picker")
    flags = picker("svg", attrs={"viewbox": ["0 0 5 3", "0 0 60 30"]})
    # One on the button, one per link.
    assert len(flags) == 3
    assert all(flag["aria-hidden"] == "true" for flag in flags)


def test_one_language_choice_in_the_bar_at_every_width(client, accounts_on):
    html = client.get("/en/").text
    soup = BeautifulSoup(html, "html.parser")
    bar = soup.find("nav")
    toggle = bar.find(id="lang-toggle")
    between = takewhile(lambda tag: tag is not bar, toggle.parents)
    assert not [tag for tag in between if "hidden" in tag.get("class", [])], (
        "something between the bar and the language choice hides it at some width"
    )
    # Not a second time in either menu.
    assert len(soup("a", hreflang=True)) == 2
    assert soup.find(id="nav-mobile-menu").find("a", hreflang=True) is None
    assert soup.find(id="nav-menu").find("a", hreflang=True) is None
    # Desktop: links, language, Sign In. Below 1024 px: language, then Menu.
    order = ["nav-menu", "lang-toggle", "nav-auth-desktop", "nav-toggle"]
    positions = [html.index(f'id="{part}"') for part in order]
    assert positions == sorted(positions)


def test_old_switcher_is_gone(client):
    bar = _soup(client, "/en/").find("nav")
    assert bar.find(attrs={"role": "group"}) is None
    assert "Switch to German" not in str(bar) and "Switch to English" not in str(bar)


def test_nav_js_opens_and_closes_the_panel():
    source = _NAV_JS.read_text(encoding="utf-8")
    assert "langToggle.setAttribute('aria-expanded', String(open))" in source
    assert "langMenu.classList.toggle('hidden', !open)" in source
    # A tap outside closes it: pointerdown, iOS sends no click for a tap on text.
    assert "'pointerdown'" in source
    # So does the focus moving on, and Escape, which hands the focus back.
    assert "'focusout'" in source and "relatedTarget" in source
    assert "langToggle.focus()" in source
    # One layer at a time: opening the panel closes the phone menu below it.
    assert "closeMenu()" in source and "setUpLanguagePicker(setUpMenu())" in source
