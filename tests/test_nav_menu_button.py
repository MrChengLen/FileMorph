# SPDX-License-Identifier: AGPL-3.0-or-later
"""The menu button of the navigation bar (2026-10-29).

Below 1024 px the links sit behind a button that says "Menu" in words, is
44 px high and tells screen readers whether the menu is open (aria-expanded,
aria-controls). The full bar starts at 1024 px (lg:), because at 768 px its
items wrapped onto two lines. nav.js keeps aria-expanded in step, closes the
menu on Escape, when one of its links is followed, when the keyboard focus
leaves the bar, on a tap beside it (which does nothing else) and on a file
dragged in beside it. The bar stays at the top while the page scrolls, so the
menu opens inside it and scrolls on its own. There is no JS runner in the main
suite, so its guards are pinned on its source; tests/browser/test_navigation.py
runs it in real browsers.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

_NAV_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "nav.js"


@pytest.mark.parametrize(("prefix", "label"), [("/en", "Menu"), ("/de", "Menü")])
def test_menu_button_says_menu_and_is_big_enough(client, prefix, label):
    soup = BeautifulSoup(client.get(f"{prefix}/").text, "html.parser")
    button = soup.find(id="nav-toggle")
    assert button.name == "button" and button["type"] == "button"
    assert button.get_text(strip=True) == label
    assert not button.has_attr("aria-label"), "the visible word is its name"
    assert button["aria-expanded"] == "false"
    assert button["aria-controls"] == "nav-mobile-menu"
    assert soup.find(id=button["aria-controls"]) is not None
    assert "min-h-11" in button["class"], "44 px, for a thumb"


def test_full_bar_starts_at_1024_px(client, accounts_on):
    soup = BeautifulSoup(client.get("/en/").text, "html.parser")
    assert "lg:hidden" in soup.find(id="nav-toggle")["class"]
    assert {"hidden", "lg:flex"} <= set(soup.find(id="nav-menu")["class"])
    assert {"hidden", "lg:flex"} <= set(soup.find(id="nav-auth-desktop")["class"])
    assert {"hidden", "lg:hidden"} <= set(soup.find(id="nav-mobile-menu")["class"])
    assert "md:" not in str(soup.find("nav")), "one breakpoint for the bar, or it wraps at 768 px"


def test_bar_stays_at_the_top_and_anchors_land_below_it(client):
    soup = BeautifulSoup(client.get("/en/").text, "html.parser")
    bar = soup.find("nav")
    # Its own background, or the page would show through it while scrolling.
    assert {"sticky", "top-0", "bg-surface-page"} <= set(bar["class"])
    # The menu opens inside the bar, so it scrolls on its own when it is taller
    # than the screen below the bar (a phone held sideways).
    menu = soup.find(id="nav-mobile-menu")
    assert menu.find_parent("nav") is bar
    assert {"overflow-y-auto", "overscroll-contain"} <= set(menu["class"])
    # An anchor (/#self-hosted) lands below the bar, not under it: 77 px high
    # below 1024 px, 65 px from there.
    assert {"scroll-pt-24", "lg:scroll-pt-20"} <= set(soup.find("html")["class"])


def test_nav_js_keeps_aria_expanded_in_step_and_closes_on_escape():
    source = _NAV_JS.read_text(encoding="utf-8")
    assert "toggle.setAttribute('aria-expanded', String(open))" in source
    assert "menu.classList.toggle('hidden', !open)" in source
    assert "e.key === 'Escape'" in source and "toggle.focus()" in source
    # Only an Escape from the bar: the /formats search clears its field with it.
    assert "bar.contains(e.target)" in source
    # A followed link closes the menu: in the sticky bar it would cover the
    # section /#self-hosted scrolls to.
    assert "e.target.closest('a')" in source
    # So does the keyboard focus leaving the bar, or the menu would cover the
    # element it moves on to; a press on a link or button outside does not (the
    # page would move under the pointer before the click lands).
    assert "'focusin'" in source and "e.target.matches(':focus-visible')" in source


def test_a_tap_beside_the_open_menu_lands_on_a_backdrop(client):
    soup = BeautifulSoup(client.get("/en/").text, "html.parser")
    backdrop = soup.find(id="nav-backdrop")
    # It shows with the menu, so never from 1024 px: there it would swallow every
    # click on the page.
    assert {"hidden", "lg:hidden"} <= set(backdrop["class"])
    # It spans the screen under the bar (z-40) and over the page and the cookie
    # bar: the same z-30, but the cookie bar comes earlier in the page.
    assert {"fixed", "top-0", "right-0", "bottom-0", "w-full", "z-30"} <= set(backdrop["class"])
    assert "z-40" in soup.find("nav")["class"]
    assert "z-30" in soup.find(id="cookie-notice")["class"]
    assert backdrop.find_previous(id="cookie-notice") is not None
    source = _NAV_JS.read_text(encoding="utf-8")
    assert "backdrop?.classList.toggle('hidden', !open)" in source
    # The menu closes on the backdrop's click, not on pointerdown: the backdrop
    # would be gone before the click, which would land on the page the closing
    # menu had just moved up.
    assert "backdrop?.addEventListener('click'" in source
    # A file dragged in over it closes the menu, or the browser would open it.
    assert "backdrop?.addEventListener('dragenter'" in source
    # The menu does not need it: a page rendered without it keeps a working menu.
    assert "if (!toggle || !menu) return null;" in source
