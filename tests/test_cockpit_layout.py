# SPDX-License-Identifier: AGPL-3.0-or-later
"""The admin cockpit is built from the shared components.

These checks keep it from drifting back to hand-made markup:

- the page header with the one title token (text-h-page); the admin's
  address wraps instead of widening a phone's page;
- every field is the text_input or select component, every button the button
  component or part of a segmented switch;
- the search field takes no more characters than the user list's search;
- both range switches are the segmented component in a box that sets its
  width (a switch sized to its labels wrapped "30 d"); the scripts switch
  them by aria-pressed alone;
- the user table scrolls sideways in its own box, which takes the keyboard
  focus and carries the table's heading as its name; its head, rows and
  pager share the card's insets;
- the edit dialog is a native <dialog> named by its heading;
- the tier and role choices are the ones of the account model;
- every part a script shows or hides sits in a flex column with gap;
- the row buttons cockpit.js builds wear the template's small buttons; when
  a reload replaces them, the focus goes back to the user's row;
- a part that fails to load (overview, signups chart, analytics, user list)
  says so in its error box with "Try again", which stays off while the part
  loads and then leaves the focus close;
- every API call, the analytics card's too, goes through the one helper
  that sends a lapsed sign-in to the login page;
- every text the scripts ask for by key is in the FM_I18N catalogue, so
  /de/ shows it in German.
"""

from __future__ import annotations

import re
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.api.routes.cockpit import _MAX_SEARCH_LENGTH
from app.core.i18n import _js_i18n_strings
from app.core.templates import templates
from app.db.models import RoleEnum, TierEnum

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
SCRIPTS = ("cockpit.js", "cockpit-metrics.js")
CARD_INSETS = {"px-4", "sm:px-card-pad-md"}
# The parts the scripts load, each with an error box and a "Try again".
LOAD_PARTS = ("stats", "chart", "metrics", "users")


def _main(client: TestClient) -> Tag:
    response = client.get("/en/cockpit")
    assert response.status_code == 200
    return BeautifulSoup(response.text, "html.parser").find("main")


def _classes(start_tag: str) -> set[str]:
    """The classes of a start tag that a script writes out as text."""
    match = re.search(r'class="([^"]+)"', start_tag)
    return set(match.group(1).split()) if match else set()


def _script(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def _option_values(main: Tag, select_id: str) -> list[str]:
    return [option["value"] for option in main.find(id=select_id).find_all("option")]


def test_cockpit_has_the_page_header_and_one_title_token(client, accounts_on):
    main = _main(client)
    assert main.find(attrs={"data-component": "page-header"})
    headings = main.find_all("h1")
    assert len(headings) == 1 and "text-h-page" in headings[0]["class"]
    assert "break-words" in main.find(id="ck-admin-email")["class"]


def test_every_field_and_button_comes_from_a_component(client, accounts_on):
    main = _main(client)
    for field in main.find_all(["input", "select"]):
        if field.get("type") == "checkbox":
            continue
        owner = field.find_parent(attrs={"data-component": True})
        assert owner and owner["data-component"] in ("text_input", "select"), field.get("id")
    for button in main.find_all("button"):
        in_switch = button.find_parent(attrs={"data-component": "segmented"})
        assert button.get("data-component") == "button" or in_switch, button.get_text(strip=True)


def test_the_search_field_takes_no_more_than_the_list_searches(client, accounts_on):
    """A longer search would only be refused (422) and leave the list's
    error box up."""
    field = _main(client).find(id="users-q")
    assert field["maxlength"] == str(_MAX_SEARCH_LENGTH)


def test_range_switches_are_segmented_in_a_box_that_sets_their_width(client, accounts_on):
    main = _main(client)
    for switch_id in ("ck-signups-range", "ck-metrics-range"):
        switch = main.find(id=switch_id)
        assert switch["data-component"] == "segmented", switch_id
        assert switch["role"] == "group" and main.find(id=switch["aria-labelledby"]), switch_id
        buttons = switch.find_all("button")
        assert [b["data-days"] for b in buttons] == ["7", "30", "90"], switch_id
        assert [b["aria-pressed"] for b in buttons].count("true") == 1, switch_id
        assert {"w-full", "sm:w-48"} <= set(switch.parent["class"]), switch_id


def test_scripts_switch_the_ranges_by_aria_pressed_alone():
    """The segmented component's look follows aria-pressed; a script that also
    set classes would fight it (the old switches toggled border and text
    colours by hand)."""
    for name, function in (
        ("cockpit.js", "highlightRange"),
        ("cockpit-metrics.js", "highlightActiveRange"),
    ):
        body = re.search(rf"function {function}\(\) \{{(.*?)\n  \}}", _script(name), re.S)
        assert body, f"{name}: {function} is gone"
        assert "aria-pressed" in body.group(1) and "classList" not in body.group(1), name


def test_user_table_scrolls_in_its_own_focusable_box(client, accounts_on):
    """A data table keeps its columns and scrolls sideways in its own box on a
    narrow screen (WCAG 1.4.10 allows it for tables); the box takes the focus
    so the keyboard scrolls it too."""
    main = _main(client)
    table = main.find("table")
    box = table.parent
    assert "overflow-x-auto" in box["class"]
    assert box["tabindex"] == "0" and box["role"] == "region"
    assert main.find(id=box["aria-labelledby"]).name == "h2"
    heads = table.find_all("th")
    assert heads and all(th.get("scope") == "col" for th in heads)


def test_table_head_rows_and_pager_share_the_card_insets(client, accounts_on):
    """The card around the table has no padding of its own (padded='none'):
    its head, the cells cockpit.js writes and the pager line up on the
    card's 16/24-px insets."""
    main = _main(client)
    card = main.find("table").find_parent(attrs={"data-component": "card"})
    assert not [c for c in card["class"] if c.startswith(("p-", "sm:p-"))]
    for th in main.find_all("th"):
        assert CARD_INSETS <= set(th["class"]), th.get_text(strip=True)
    pager = main.find(id="users-range").parent
    assert CARD_INSETS <= set(pager["class"])
    cell = re.search(r"const CELL = '([^']+)';", _script("cockpit.js"))
    assert cell and CARD_INSETS <= set(cell.group(1).split())


def test_edit_dialog_is_a_native_dialog_named_by_its_heading(client, accounts_on):
    """showModal() keeps the page behind it inert, moves the focus in and
    closes it on Esc. A `hidden` class would keep the open dialog invisible:
    the browser hides a closed one by itself."""
    main = _main(client)
    dialog = main.find(id="edit-modal")
    assert dialog.name == "dialog"
    assert main.find(id=dialog["aria-labelledby"]).name == "h2"
    assert "hidden" not in dialog.get("class", [])
    panel = dialog.find("div")
    assert {"max-w-md", "rounded-card", "bg-surface-raised"} <= set(panel["class"])
    js = _script("cockpit.js")
    assert "dialog.showModal()" in js and "$('edit-modal').close()" in js
    # The close event comes a task late; reopened for the next user by then,
    # the dialog must keep that user's id.
    close = re.search(r"addEventListener\('close', \(\) => \{(.*?)\n    \}\);", js, re.S)
    assert close, "the dialog's close handler is gone"
    keep, forget = (
        close.group(1).find(s) for s in ("if (dialog.open) return;", "delete dialog.dataset.uid;")
    )
    assert -1 < keep < forget


def test_tier_and_role_choices_match_the_account_model(client, accounts_on):
    """The template lists the tiers and roles once, for the filters and the
    edit dialog. A tier added to the model but not there would leave the
    dialog without a choice for such a user, and Save would be refused."""
    main = _main(client)
    assert _option_values(main, "edit-tier") == [tier.value for tier in TierEnum]
    assert _option_values(main, "edit-role") == [role.value for role in RoleEnum]
    assert _option_values(main, "users-tier") == ["", *_option_values(main, "edit-tier")]
    assert _option_values(main, "users-role") == ["", *_option_values(main, "edit-role")]


def test_parts_a_script_toggles_sit_in_a_flex_column(client, accounts_on):
    """space-y counts siblings hidden by class, so the part after a hidden one
    keeps its top margin; in a flex column a hidden part takes its gap along."""
    main = _main(client)
    toggled = {
        part_id
        for name in SCRIPTS
        for part_id in re.findall(
            r"\$\('([\w-]+)'\)\.classList\.(?:add|remove|toggle)\('hidden'", _script(name)
        )
    }
    assert {
        "ck-dashboard",
        "edit-error",
        "metrics-extras",
        *(f"{part}-error" for part in LOAD_PARTS),
        "stats-grid",
        "signups-box",
    } <= toggled
    for part_id in sorted(toggled):
        parent = set(main.find(id=part_id).parent.get("class", []))
        assert {"flex", "flex-col"} <= parent, part_id
        assert any(c.startswith("gap-") for c in parent), part_id


def test_row_buttons_wear_the_small_buttons():
    """cockpit.js builds the user rows; Edit and Deactivate copy the classes of
    the template's small secondary and danger buttons, like the pager and the
    dialog. A class added to or dropped from the macro shows up here, not as
    two kinds of button."""
    macro = templates.env.get_template("_components/button.html").module.button
    js = _script("cockpit.js")
    for hook, variant in (("ck-edit", "secondary"), ("ck-deact", "danger")):
        rendered = BeautifulSoup(str(macro("x", variant=variant, size="sm")), "html.parser")
        tag = re.search(rf'<button[^>]*class="{hook} [^"]*"[^>]*>', js)
        assert tag, f"the {hook} button is no longer built in cockpit.js"
        assert _classes(tag.group(0)) - {hook} == set(rendered.button["class"]), hook


def test_each_part_shows_its_load_error_with_try_again(client, accounts_on):
    """The overview, the signups chart, the analytics card and the user list
    each have an error box, hidden until their load fails, with a "Try again"
    button that loads the part again; the analytics card had no such button,
    the others were a blank card. Once the part has loaded, the box and its
    button are gone: the focus goes to the section's heading."""
    main = _main(client)
    scripts = "\n".join(_script(name) for name in SCRIPTS)
    for part in LOAD_PARTS:
        box = main.find(id=f"{part}-error")
        assert "hidden" in box["class"], part
        notice = box.find(attrs={"data-component": "notice"})
        assert notice["data-tone"] == "err" and notice["role"] == "alert", part
        # Under the message box, not in it: the button's outline would
        # vanish on the box's tint.
        retry = box.find("button", id=f"{part}-retry")
        assert retry and retry["data-component"] == "button", part
        assert not retry.find_parent(attrs={"data-component": "notice"}), part
        assert f"wireRetry('{part}', " in scripts, part
        # The load shows the box when it fails and hides it once it works.
        ops = re.findall(
            rf"\$\('{part}-error'\)\.classList\.(toggle|add|remove)\('hidden'", scripts
        )
        assert "toggle" in ops or {"add", "remove"} <= set(ops), part
        heading = box.find_parent("section").find("h2")
        assert heading.get("tabindex") == "-1", part
        assert "focus:outline-none" in heading["class"], part


def test_try_again_stays_off_while_the_part_loads():
    """A second click starts no second load. Afterwards the focus goes to the
    section's heading if the box went, or back to the button if it is still
    up, instead of dropping to the page."""
    body = re.search(r"function wireRetry\(part, load\) \{(.*?)\n  \}", _script("cockpit.js"), re.S)
    assert body, "wireRetry is gone"
    steps = [
        "button.disabled = true;",
        "await load();",
        "} finally {",
        "button.disabled = false;",
        "querySelector('h2').focus()",
        "button.focus()",
    ]
    positions = [body.group(1).find(step) for step in steps]
    assert -1 not in positions and positions == sorted(positions), dict(zip(steps, positions))


def test_a_reload_hands_the_focus_back_to_the_users_row(client, accounts_on):
    """Saving or deactivating loads the list again, which replaces the row's
    buttons; so does a refused save behind its open dialog. The focus then
    goes to the user's new Edit button, or to the list's heading once the
    user is no longer listed, instead of dropping to the page."""
    js = _script("cockpit.js")
    helper = re.search(r"function refocusUser\(uid\) \{(.*?)\n  \}", js, re.S)
    assert helper, "refocusUser is gone"
    assert "document.body" in helper.group(1)
    assert "(edit || $('ck-users-title')).focus();" in helper.group(1)
    heading = _main(client).find(id="ck-users-title")
    assert heading.name == "h2" and heading.get("tabindex") == "-1"
    for name in ("deactivateUser", "saveEdit"):
        body = re.search(rf"async function {name}\(\w*\) \{{(.*?)\n  \}}", js, re.S)
        assert body, f"{name} is gone"
        reload = body.group(1).find("await Promise.all([loadUsers(), loadStats()]);")
        assert -1 < reload < body.group(1).find("refocusUser(uid)"), name
    close = re.search(r"addEventListener\('close', \(\) => \{(.*?)\n    \}\);", js, re.S)
    assert close and "refocusUser(dialog.dataset.uid);" in close.group(1)


def test_analytics_card_loads_through_the_helper():
    """The analytics card loads through cockpit.js's getJson like the other
    parts, so a lapsed sign-in leads to the login page and the answer for a
    range switched away from is dropped. A failed load hides the pairs and
    the failure rate along with the tiles: those of an earlier range would
    pass for the one selected now."""
    js = _script("cockpit.js")
    assert "window.FMCockpit = { getJson, DROP, wireRetry };" in js
    assert re.search(r"calls: \{[^}]*\bmetrics: 0", js)
    metrics = _script("cockpit-metrics.js")
    assert "getJson('metrics', " in metrics
    error = re.search(r"function showError\(\) \{(.*?)\n  \}", metrics, re.S)
    assert error and "$('metrics-extras').classList.add('hidden')" in error.group(1)


def test_every_api_call_goes_through_one_helper():
    """Each call reads its answer: a lapsed sign-in goes to the login page, a
    lost admin role to the forbidden card, a failure to the part's error box.
    A call that bypassed the helper, or a load that returned on a failed
    answer, would leave a blank card again."""
    js = _script("cockpit.js")
    assert js.count("window.FM.authFetch(") == 1
    assert "window.FM.authFetch(" not in _script("cockpit-metrics.js")
    helper = re.search(r"async function cockpitFetch\(url, opts\) \{(.*?)\n  \}", js, re.S)
    assert helper and "window.FM.authFetch(" in helper.group(1)
    assert "res.status === 401" in helper.group(1) and "LOGIN_URL" in helper.group(1)
    assert "res.status === 403" in helper.group(1) and "showForbidden()" in helper.group(1)
    # Only a part's latest load counts (getJson).
    assert "return call === state.calls[part] ? data : DROP;" in js
    for name in SCRIPTS:
        assert not re.search(r"if \(!res\.ok\)\s*\{?\s*return\b", _script(name)), name


def test_every_text_the_scripts_ask_for_is_in_the_catalogue():
    """A key the catalogue lacks shows the English fallback on /de/ too."""
    keys = set(_js_i18n_strings(lambda message: message))
    for name in SCRIPTS:
        asked = set(re.findall(r"\b_t\('(\w+)'", _script(name)))
        assert asked, f"{name} asks for no text"
        assert asked <= keys, f"{name}: {asked - keys} missing in _js_i18n_strings"
