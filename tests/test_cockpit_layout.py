# SPDX-License-Identifier: AGPL-3.0-or-later
"""The admin cockpit is built from the shared components (UI frame, package 4b).

These checks keep it from drifting back to hand-made markup:

- the page header with the one title token (text-h-page); the admin's
  address wraps instead of widening a phone's page;
- every field is the text_input or select component, every button the button
  component or part of a segmented switch;
- both range switches are the segmented component in a box that sets its
  width (a switch sized to its labels wrapped "30 d"); the scripts switch
  them by aria-pressed alone;
- the user table scrolls sideways in its own box, which takes the keyboard
  focus and carries the table's heading as its name; its head, rows and
  pager share the card's insets;
- the edit dialog is a native <dialog> named by its heading;
- the tier and role choices are the ones of the account model;
- every part a script shows or hides sits in a flex column with gap;
- the row buttons cockpit.js builds wear the template's small buttons.
"""

from __future__ import annotations

import re
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.core.templates import templates
from app.db.models import RoleEnum, TierEnum

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
SCRIPTS = ("cockpit.js", "cockpit-metrics.js")
CARD_INSETS = {"px-4", "sm:px-card-pad-md"}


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
    assert "if (!dialog.open) delete dialog.dataset.uid" in js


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
            r"\$\('([\w-]+)'\)\.classList\.(?:add|remove)\('hidden'\)", _script(name)
        )
    }
    assert {"ck-dashboard", "edit-error", "metrics-extras"} <= toggled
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
