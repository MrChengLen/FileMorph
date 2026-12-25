# SPDX-License-Identifier: AGPL-3.0-or-later
"""The navigation bar, in Chromium and in WebKit.

The bar stays at the top while the page scrolls and fits a 320-px screen, an
anchor lands below it rather than under it, and the phone menu closes when one
of its links is followed, the keyboard focus leaves the bar, a tap lands
beside it (and does nothing else) or a file is dragged in beside it; nothing,
not even the cookie bar, lies over the open menu. The language choice opens and
closes as it should: a tap on its button, Escape (with the focus back on the
button), a tap outside, tabbing on, and it never sits open on top of the open
menu.
tests/test_nav_menu_button.py and tests/test_language_picker.py pin the markup.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, expect

# An iPhone SE (the bar with the Menu button) and a laptop (the full bar).
_PHONE = {"width": 375, "height": 667}
_LAPTOP = {"width": 1280, "height": 800}
# The narrowest phone screen in use, and a phone held sideways, on which the
# open menu reaches down to the cookie bar.
_NARROW = {"width": 320, "height": 568}
_SIDEWAYS = {"width": 667, "height": 300}
# An iPad held upright: the bar with the Menu button, and a file can be dragged
# in from another app.
_TABLET = {"width": 768, "height": 1024}

# Whether a tap on the middle of the element reaches it rather than something
# lying on top of it.
_REACHED_AT_ITS_MIDDLE = """el => {
  const r = el.getBoundingClientRect();
  return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
}"""


def _bar_bottom(page: Page) -> float:
    box = page.locator("body > nav").bounding_box()
    return box["y"] + box["height"]


def _scroll_y(page: Page) -> float:
    """How far the page scrolled, once it did (a fragment scrolls right after
    the address changes); 0 if it did not within two seconds."""
    for _ in range(40):
        y = page.evaluate("window.scrollY")
        if y > 0:
            return y
        page.wait_for_timeout(50)
    return 0


@pytest.fixture
def phone(browser: Browser) -> Iterator[Page]:
    """A fresh page as the page fixture gives it, on a phone's touch screen."""
    context = browser.new_context(viewport=_PHONE, has_touch=True)
    try:
        yield context.new_page()
    finally:
        context.close()


def test_bar_stays_at_the_top_while_the_page_scrolls(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    page.evaluate("window.scrollTo(0, 1200)")
    assert _scroll_y(page) > 0
    assert abs(page.locator("body > nav").bounding_box()["y"]) < 1


def test_bar_fits_a_320_px_screen(page: Page, server) -> None:
    # Logo, flag and Menu button in one row: nothing cut off and nothing to
    # scroll sideways.
    page.set_viewport_size(_NARROW)
    page.goto(f"{server.base_url}/de/")
    toggle = page.locator("#nav-toggle").bounding_box()
    assert toggle["x"] + toggle["width"] <= _NARROW["width"]
    assert page.locator("body > nav").evaluate("nav => nav.scrollWidth") <= _NARROW["width"]


def test_an_anchor_lands_below_the_bar(page: Page, server) -> None:
    page.set_viewport_size(_LAPTOP)
    page.goto(f"{server.base_url}/en/")
    page.locator("#nav-menu").get_by_role("link", name="Self-host").click()
    expect(page).to_have_url(re.compile(r"/en/#self-hosted$"))
    assert _scroll_y(page) > 0
    assert page.locator("#self-hosted").bounding_box()["y"] >= _bar_bottom(page)


def test_a_followed_menu_link_closes_the_menu(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    toggle = page.locator("#nav-toggle")
    menu = page.locator("#nav-mobile-menu")
    toggle.click()
    expect(menu).to_be_visible()
    menu.get_by_role("link", name="Self-host").click()
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert _scroll_y(page) > 0
    assert page.locator("#self-hosted").bounding_box()["y"] >= _bar_bottom(page)


def test_tabbing_out_of_the_menu_closes_it(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    toggle = page.locator("#nav-toggle")
    menu = page.locator("#nav-mobile-menu")
    toggle.click()
    expect(menu).to_be_visible()
    menu.get_by_role("link").last.focus()
    page.keyboard.press("Tab")
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")


def test_a_tap_beside_the_open_menu_closes_it_and_does_nothing_else(phone: Page, server) -> None:
    phone.goto(f"{server.base_url}/en/")
    notice = phone.locator("#cookie-notice")
    expect(notice).to_be_visible()  # a fresh browser shows the cookie bar
    toggle = phone.locator("#nav-toggle")
    menu = phone.locator("#nav-mobile-menu")
    toggle.tap()
    expect(menu).to_be_visible()
    # The cookie bar's button, below the open menu: a tap on it reaches the
    # backdrop only. Passed on, it would press the button, which stays under the
    # finger while the closing menu moves the page up.
    box = phone.locator("#cookie-notice-dismiss").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    assert y > _bar_bottom(phone)
    assert (
        phone.evaluate("([x, y]) => document.elementFromPoint(x, y).id", [x, y]) == "nav-backdrop"
    )
    phone.touchscreen.tap(x, y)
    expect(menu).to_be_hidden()
    expect(phone.locator("#nav-backdrop")).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(notice).to_be_visible()  # "Got it" was not pressed


def test_a_file_dragged_in_beside_the_open_menu_closes_it(page: Page, server) -> None:
    page.set_viewport_size(_TABLET)
    page.goto(f"{server.base_url}/en/")
    toggle = page.locator("#nav-toggle")
    menu = page.locator("#nav-mobile-menu")
    toggle.click()
    expect(menu).to_be_visible()
    # The drop zone of the converter lies under the backdrop: dropped there, the
    # file would be opened by the browser itself.
    zone = page.locator("#drop-zone")
    box = zone.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    assert page.evaluate("([x, y]) => document.elementFromPoint(x, y).id", [x, y]) == "nav-backdrop"
    page.locator("#nav-backdrop").dispatch_event("dragenter")
    expect(menu).to_be_hidden()
    expect(page.locator("#nav-backdrop")).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert zone.evaluate(_REACHED_AT_ITS_MIDDLE)  # a drop now lands in the zone


def test_nothing_covers_the_open_menu(page: Page, server) -> None:
    # A fresh browser shows the cookie bar at the bottom of the screen.
    page.set_viewport_size(_SIDEWAYS)
    page.goto(f"{server.base_url}/en/")
    notice = page.locator("#cookie-notice")
    expect(notice).to_be_visible()
    menu = page.locator("#nav-mobile-menu")
    page.locator("#nav-toggle").click()
    expect(menu).to_be_visible()
    box = menu.bounding_box()
    assert notice.bounding_box()["y"] < box["y"] + box["height"]  # the two overlap
    for link in menu.get_by_role("link").all():
        link.scroll_into_view_if_needed()
        assert link.evaluate(_REACHED_AT_ITS_MIDDLE), link.inner_text()


def test_language_choice_opens_and_closes(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    button = page.locator("#lang-toggle")
    panel = page.locator("#lang-menu")
    expect(button).to_be_visible()
    expect(panel).to_be_hidden()
    button.click()
    expect(panel).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()
    button.click()
    expect(panel).to_be_visible()
    # A tap on the page's heading at its left end, clear of the panel on the
    # right; Playwright refuses the click if anything covers that spot.
    page.locator("main h1").click(position={"x": 4, "y": 4})
    expect(panel).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")


def test_tabbing_out_of_the_language_choice_closes_it(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    panel = page.locator("#lang-menu")
    page.locator("#lang-toggle").click()
    expect(panel).to_be_visible()
    panel.get_by_role("link").last.focus()
    page.keyboard.press("Tab")  # on to the Menu button
    expect(panel).to_be_hidden()


def test_menu_and_language_choice_are_never_open_together(page: Page, server) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{server.base_url}/en/")
    toggle = page.locator("#nav-toggle")
    menu = page.locator("#nav-mobile-menu")
    panel = page.locator("#lang-menu")
    toggle.click()
    expect(menu).to_be_visible()
    page.locator("#lang-toggle").click()
    expect(panel).to_be_visible()
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(menu).to_be_visible()
    expect(panel).to_be_hidden()


def test_choosing_a_language_opens_the_page_in_it(page: Page, server) -> None:
    page.set_viewport_size(_LAPTOP)
    page.goto(f"{server.base_url}/en/tools")
    page.locator("#lang-toggle").click()
    page.locator("#lang-menu").get_by_role("link", name="Deutsch").click()
    expect(page).to_have_url(f"{server.base_url}/de/tools")
    expect(page.locator("html")).to_have_attribute("lang", "de")
