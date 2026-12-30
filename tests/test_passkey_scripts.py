# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the passkey scripts make of refusals, cancelled prompts and lost answers.

The scripts of the sign-in page and of the account page run in Node, on a
stand-in for the browser: the page as the server renders it, and a device, an
API and a clock that do what the test says. The same scripts in real browsers,
where all goes well: tests/browser/test_passkeys.py.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup, Comment, Tag
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.templates import templates

JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"), reason="Node is not installed"
)

_SITE = "https://files.example.com"
_PHONE = {
    "id": "7",
    "credential_id": "aWQ",
    "label": "Phone",
    "created_at": "2027-01-08T10:00:00Z",
    "last_used_at": None,
}

# What the password manager hears when that one is gone.
_DROPPED = {"rpId": "files.example.com", "credentialId": _PHONE["credential_id"]}

# The browser, as far as the scripts use it. A test's steps follow it: they tap,
# type, let the device answer and time pass, and return what to check
# (``look()`` when they return nothing).
_BROWSER_JS = r"""
const fs = require('fs');
const vm = require('vm');
const { main, watched, scripts, address, supported, ...given } = JSON.parse(fs.readFileSync(0, 'utf8'));
let { answers, passkeys } = given;
const settle = () => new Promise(setImmediate);
const failure = (name) => Object.assign(new Error(name), { name });
const bytes = (text) => new TextEncoder().encode(text).buffer;

// ── The page ──
let focused = null;
const attribute = (key) => 'data-' + key.replace(/[A-Z]/g, (c) => '-' + c.toLowerCase());
class Element {
  constructor(tag, attrs = {}, children = []) {
    this.tag = tag;
    this.attrs = { ...attrs };
    this.id = attrs.id || '';
    this.classes = new Set((attrs.class || '').split(' '));
    this.listeners = {};
    this.value = '';
    this.disabled = false;
    this.replaceChildren(...children);
    if (tag === 'template') {
      this.content = { firstElementChild: this.children.find((child) => child.tag) };
      this.children = [];
    }
    this.dataset = new Proxy(this.attrs, {
      get: (all, key) => all[attribute(key)],
      set: (all, key, value) => { all[attribute(key)] = String(value); return true; },
    });
  }
  static from({ tag, attrs, children }) {
    return new Element(tag, attrs, children.map((child) => (child.tag ? Element.from(child) : child)));
  }
  cloneNode() {
    const attrs = { ...this.attrs, class: [...this.classes].join(' ') };
    return new Element(this.tag, attrs, this.children.map((child) => (child.tag ? child.cloneNode() : child)));
  }
  replaceChildren(...children) {
    this.children = children;
    for (const child of children) if (child.tag) child.parent = this;
  }
  replaceWith(other) {
    const beside = this.parent.children;
    beside[beside.indexOf(this)] = other;
    other.parent = this.parent;
  }
  get textContent() { return this.children.map((child) => (child.tag ? child.textContent : child)).join(' '); }
  set textContent(text) { this.replaceChildren(String(text)); }
  set className(names) { this.classes = new Set(names.split(' ')); }
  get classList() {
    return {
      add: (name) => this.classes.add(name),
      remove: (name) => this.classes.delete(name),
      toggle: (name, on) => (on ? this.classes.add(name) : this.classes.delete(name)),
    };
  }
  get shown() { return !this.classes.has('hidden') && (!this.parent || this.parent.shown); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  setAttribute(name, value) { this.attrs[name] = value; }
  below() { return this.children.filter((child) => child.tag).flatMap((child) => [child, ...child.below()]); }
  matches(selector) {
    const [, name, value] = selector.match(/^\[(.+)="(.*)"\]$/) || [];
    return name ? this.attrs[name] === value : this.tag === selector;
  }
  querySelector(selector) {
    let found = [this];
    for (const part of selector.split(' ')) {
      found = found.flatMap((element) => element.below().filter((child) => child.matches(part)));
    }
    return found[0] || null;
  }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  // Up to the document, unless a listener stops it.
  fire(type, more = {}) {
    let stopped = false;
    const event = { target: this, stopPropagation: () => { stopped = true; }, ...more };
    for (let at = this; at && !stopped; at = at === document ? null : at.parent || document) {
      for (const listener of at.listeners[type] || []) listener(event);
    }
  }
  // A control takes focus, a box only once it has a tabIndex, as in a browser.
  focus() { if (['button', 'input'].includes(this.tag) || 'tabIndex' in this) focused = this; }
  select() {}
}
const root = Element.from(main);
const byId = (id) => root.below().find((element) => element.id === id);
const document = {
  listeners: {},
  addEventListener: Element.prototype.addEventListener,
  getElementById: byId,
  createElement: (tag) => new Element(tag),
  hasFocus: () => true,
};
const part = (name) => byId('passkeys-list').querySelector('[data-part="' + name + '"]');

// ── The device: every prompt waits for an answer ──
const prompts = [];
function prompt(kind, request) {
  return new Promise((resolve, reject) => {
    if (prompts.some((other) => other.open)) throw failure('OperationError');
    const asked = { kind: request.mediation || kind, open: true };
    asked.end = async (settleIt, outcome) => { asked.open = false; settleIt(outcome); await settle(); };
    asked.answer = () => asked.end(resolve, { rawId: bytes('id'), response: {
      clientDataJSON: bytes('client'), attestationObject: bytes('made'),
      authenticatorData: bytes('device'), signature: bytes('signed'), userHandle: bytes('alice'),
    } });
    asked.refuse = (name) => asked.end(reject, failure(name));
    if (request.signal) request.signal.addEventListener('abort', () => asked.refuse('AbortError'));
    prompts.push(asked);
  });
}
const device = {
  answer: () => prompts.at(-1).answer(),
  refuse: (name) => prompts.at(-1).refuse(name),
};

// ── The API: what the test names, else what goes well. Status 0: no network ──
const calls = [];
let held = null;
// Answers wait until the function it returns is called.
function hold() {
  let release;
  held = new Promise((resolve) => { release = resolve; });
  return async () => { held = null; release(); await settle(); };
}
const usual = {
  'POST /passkey-login/options': () => ({ options: { challenge: 'YXNr' }, state: 'state ' + calls.length }),
  'POST /passkey-login': () => ({ access_token: 'access', refresh_token: 'refresh' }),
  'GET /passkeys': () => passkeys,
  'POST /passkeys/options': () => ({
    options: { user: { id: 'YWxpY2U' }, challenge: 'YXNr', excludeCredentials: [] }, state: 'state ' + calls.length,
  }),
  'POST /passkeys': () => { passkeys = [PHONE]; return PHONE; },
  'PATCH /passkeys/7': ({ label }) => { passkeys = [{ ...passkeys[0], label }]; return passkeys[0]; },
  'DELETE /passkeys/7': () => { passkeys = []; },
};
async function request(url, { method = 'GET', body } = {}) {
  const call = method + ' ' + url.replace('/api/v1/auth', '');
  const sent = body && JSON.parse(body);
  calls.push(sent ? [call, sent] : [call]);
  await held;
  const answer = answers[call] || { status: call === 'POST /passkeys' ? 201 : 200, body: usual[call](sent) };
  if (!answer.status) throw new TypeError('no network');
  return {
    status: answer.status,
    ok: answer.status < 300,
    headers: { get: () => answer.code || null },
    json: async () => { if (!answer.body) throw new SyntaxError('no JSON'); return answer.body; },
  };
}

// ── The window ──
let now = Date.parse('2027-01-08T12:00:00Z');
const kept = {};
const told = [];
const questions = [];
const listeners = {};
let confirms = true;
const page = {
  document, atob, btoa, Uint8Array, URL, AbortController, fetch: request, FM: { authFetch: request },
  DATE_LOCALE: 'en-GB',
  Date: class extends Date { static now() { return now; } },
  navigator: { credentials: { create: (r) => prompt('create', r), get: (r) => prompt('get', r) } },
  localStorage: { setItem: (key, value) => { kept[key] = value; } },
  location: { origin: address, href: '' },
  setInterval: (check) => { listeners.minute = check; },
  addEventListener: (type, listener) => { listeners[type] = listener; },
  confirm: (question) => { questions.push(question); return confirms; },
};
if (supported) {
  page.PublicKeyCredential = {
    isConditionalMediationAvailable: async () => true,
    signalUnknownCredential: async (which) => { told.push(which); },
  };
}
page.window = page;

// ── The steps ──
async function tap(target) {
  const element = typeof target === 'string' ? byId(target) : target;
  if (!element.shown) throw new Error('nothing to tap');
  if (element.disabled) return;
  element.focus();
  element.fire('click');
  await settle();
}
async function press(element, key) {
  element.fire('keydown', { key });
  await settle();
}
const pass = (minutes) => { now += minutes * 60 * 1000; };
const textOf = (id) => (byId(id).shown ? byId(id).textContent : null);
// As it is now: what happens later doesn't change it.
const look = () => structuredClone({
  shown: Object.fromEntries(watched.map((id) => [id, textOf(id)])),
  focus: focused && (focused.id || focused.getAttribute('data-part')),
  prompts: prompts.map((asked) => asked.kind),
  open: prompts.filter((asked) => asked.open).length,
  calls, kept, told, questions, left: page.location.href,
});
async function askToAdd() {
  await tap('add-passkey-btn');
  byId('passkey-password').value = 'a password';
  await tap('passkey-continue-btn');
}
async function rename(name) {
  await tap(part('rename'));
  byId('passkeys-list').querySelector('input').value = name;
  await tap(part('save'));
}
vm.createContext(page);
for (const script of scripts) vm.runInContext(fs.readFileSync(script, 'utf8'), page);
(async () => {
  for (const listener of document.listeners.DOMContentLoaded) listener();
  await settle();
  const seen = await steps();
  console.log(JSON.stringify(seen === undefined ? look() : seen));
})();
"""


def _tree(tag: Tag) -> dict[str, Any]:
    children: list[Any] = []
    for child in tag.children:
        if isinstance(child, Tag):
            children.append(_tree(child))
        elif not isinstance(child, Comment) and child.strip():
            children.append(" ".join(child.split()))
    attrs = {k: " ".join(v) if isinstance(v, list) else v for k, v in tag.attrs.items()}
    return {"tag": tag.name, "attrs": attrs, "children": children}


class RenderedPage:
    def __init__(self, client: TestClient, path: str, scripts: list[str], watched: list[str]):
        self._main = BeautifulSoup(client.get(path).text, "html.parser").main
        self._scripts = [str(JS / script) for script in scripts]
        self._watched = watched

    def text(self, element: str, name: str) -> str:
        """The text the page carries for its script in that attribute."""
        return self._main.find(id=element)[name]

    def run(self, steps: str = "", **browser: Any) -> Any:
        given = {
            "main": _tree(self._main),
            "watched": self._watched,
            "scripts": self._scripts,
            "address": _SITE,
            "supported": True,
            "passkeys": [],
            "answers": {},
            **browser,
        }
        code = f"const PHONE = {json.dumps(_PHONE)};{_BROWSER_JS}async function steps() {{{steps}}}"
        result = subprocess.run(
            [NODE, "-e", code],
            input=json.dumps(given),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)


@pytest.fixture
def at_its_address(accounts_on, email_on, monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_base_url", _SITE)
    monkeypatch.setitem(templates.env.globals, "app_base_url", _SITE)


@pytest.fixture
def sign_in(client, at_its_address) -> RenderedPage:
    scripts = ["login.js", "webauthn.js", "login-passkey.js"]
    return RenderedPage(client, "/en/login", scripts, ["passkey-login", "error-msg"])


@pytest.fixture
def account(client, at_its_address) -> RenderedPage:
    watched = ["add-passkey-btn", "passkey-form", "passkey-form-status", "passkey-msg"]
    watched += ["passkeys-list", "passkeys-lost"]
    scripts = ["webauthn.js", "dashboard-passkeys.js"]
    return RenderedPage(client, "/en/dashboard", scripts, watched)


# Where a browser has no passkeys for this site: which text says it on the
# account page, and what is wrong.
_NOT_HERE = [
    pytest.param("wrong-address", {"address": "https://www.files.example.com"}, id="www"),
    pytest.param("wrong-address", {"address": f"{_SITE}:8443"}, id="another-port"),
    # Without https no browser has any: only the right address helps.
    pytest.param(
        "wrong-address", {"address": "http://files.example.com", "supported": False}, id="http"
    ),
    pytest.param(
        "wrong-address", {"address": "http://192.0.2.10:8000", "supported": False}, id="ip-address"
    ),
    pytest.param("unsupported", {"supported": False}, id="old-browser"),
]

# ── The sign-in page ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("_reason", "browser"), _NOT_HERE)
def test_no_passkey_is_offered_where_none_would_work(sign_in, _reason, browser):
    seen = sign_in.run(**browser)
    assert seen["shown"] == {"passkey-login": None, "error-msg": None}
    assert seen["calls"] == seen["prompts"] == []


def test_the_button_and_the_suggestion_take_turns(sign_in):
    """A browser takes one request at a time, so the button ends the waiting
    suggestion; once its prompt is cancelled the suggestion is back."""
    offered, tapped, tapped_again, cancelled = sign_in.run("""
        const offered = look();
        await tap('passkey-btn');
        const tapped = look();
        await tap('passkey-btn');
        const again = look();
        pass(1);
        await device.refuse('NotAllowedError');
        return [offered, tapped, again, look()];
    """)
    assert (offered["prompts"], offered["open"]) == (["conditional"], 1)
    assert (tapped["prompts"], tapped["open"]) == (["conditional", "get"], 1)
    assert tapped_again == tapped
    assert cancelled["prompts"] == ["conditional", "get", "conditional"]
    assert cancelled["shown"]["error-msg"] is None


@pytest.mark.parametrize("name", ["NotAllowedError", "SecurityError"])
def test_a_browser_that_turns_the_tap_down_at_once_is_not_met_with_silence(sign_in, name):
    refused, tapped_again = sign_in.run(f"""
        await tap('passkey-btn');
        await device.refuse('{name}');
        const refused = look();
        await tap('passkey-btn');
        return [refused, look()];
    """)
    assert refused["shown"]["error-msg"] == sign_in.text("error-msg", "data-passkey-err")
    assert tapped_again["shown"]["error-msg"] is None


def test_a_suggestion_the_browser_turns_down_is_not_asked_for_again(sign_in):
    seen = sign_in.run("await device.refuse('NotAllowedError');")
    assert (seen["prompts"], seen["open"]) == (["conditional"], 0)
    assert seen["shown"]["error-msg"] is None


@pytest.mark.parametrize("again", ["await tap('passkey-btn');", ""], ids=["button", "suggestion"])
@pytest.mark.parametrize(
    ("status", "text"),
    [(401, "data-passkey-err"), (429, "data-passkey-err-429"), (0, "data-passkey-err")],
)
def test_after_a_refused_sign_in_the_next_try_is_a_new_one(sign_in, status, text, again):
    refused, checking, signed_in = sign_in.run(
        f"""
        await device.answer();  // the suggestion
        const refused = look();
        answers = {{}};
        {again}
        const goOn = hold();
        await device.answer();
        const checking = look();
        await goOn();
        return [refused, checking, look()];
        """,
        answers={"POST /passkey-login": {"status": status}},
    )
    assert refused["shown"]["error-msg"] == sign_in.text("error-msg", text)
    assert refused["left"] == "" and refused["kept"] == {}
    assert (refused["prompts"], refused["open"]) == (["conditional"] * 2, 1)
    assert checking["shown"]["error-msg"] is None
    states = [call[1]["state"] for call in signed_in["calls"] if call[0] == "POST /passkey-login"]
    assert len(set(states)) == 2
    assert signed_in["left"] == "/dashboard"
    assert signed_in["kept"] == {"fm_access_token": "access", "fm_refresh_token": "refresh"}


def test_while_a_sign_in_is_checked_no_second_one_starts(sign_in):
    """login.js ignores Enter, too, while the password button is disabled."""
    before, checking, after = sign_in.run(
        """
        const buttons = () => [
          byId('passkey-btn').disabled, byId('login-btn').disabled, byId('passkey-btn-label').textContent,
        ];
        const before = buttons();
        const goOn = hold();
        await device.answer();
        const checking = buttons();
        await goOn();
        return [before, checking, buttons()];
        """,
        answers={"POST /passkey-login": {"status": 401}},
    )
    assert before == after == [False, False, "Sign in with a passkey"]
    assert checking == [True, True, "Signing in…"]


def test_without_options_the_button_says_so(sign_in):
    seen = sign_in.run(
        "await tap('passkey-btn');", answers={"POST /passkey-login/options": {"status": 0}}
    )
    assert seen["prompts"] == []
    assert seen["shown"]["error-msg"] == sign_in.text("error-msg", "data-passkey-err")


def test_old_options_are_replaced_before_the_device_is_asked(sign_in):
    seen = sign_in.run("""
        pass(4);
        await tap('passkey-btn');
        await device.answer();
    """)
    assert [call[0] for call in seen["calls"]] == [
        "POST /passkey-login/options",
        "POST /passkey-login/options",
        "POST /passkey-login",
    ]
    assert seen["calls"][-1][1]["state"] == "state 2"


def test_the_waiting_suggestion_gets_new_options_in_time(sign_in):
    early, late = sign_in.run("""
        pass(2);
        listeners.minute();
        await settle();
        const early = look();
        pass(2);
        listeners.minute();
        await settle();
        return [early, look()];
    """)
    assert early["prompts"] == ["conditional"]
    assert (late["prompts"], late["open"]) == (["conditional"] * 2, 1)
    assert len(late["calls"]) == 2


def test_a_password_sign_in_that_is_running_wins(sign_in):
    seen = sign_in.run("""
        byId('login-btn').disabled = true;
        await tap('passkey-btn');
        const tapped = prompts.length;
        await device.answer();  // the suggestion
        return { ...look(), tapped };
    """)
    assert seen["tapped"] == 1
    assert [call[0] for call in seen["calls"]] == ["POST /passkey-login/options"]


def test_enter_on_the_suggestion_does_not_send_an_empty_password(sign_in):
    picked, typed = sign_in.run(
        """
        await press(byId('email'), 'Enter');
        const picked = look();
        byId('password').value = 'a password';
        await press(byId('email'), 'Enter');
        return [picked, look()];
        """,
        answers={"POST /login": {"status": 401}},
    )
    assert picked["focus"] == "password"
    assert "POST /login" not in [call[0] for call in picked["calls"]]
    assert typed["calls"][-1] == ["POST /login", {"email": "", "password": "a password"}]


# ── The account page: adding ──────────────────────────────────────────────────


@pytest.mark.parametrize(("reason", "browser"), _NOT_HERE)
def test_the_account_says_why_none_can_be_added_here(account, reason, browser):
    """The others can still be renamed and removed; the reason stays."""
    seen = account.run("await rename('Tablet');", passkeys=[_PHONE], **browser)
    said = account.text("passkey-msg", f"data-{reason}").replace("{address}", _SITE)
    assert seen["shown"]["passkey-msg"] == said
    assert seen["shown"]["add-passkey-btn"] is None
    assert "Tablet" in seen["shown"]["passkeys-list"]


def test_the_add_button_says_what_it_adds(account):
    button = "byId('add-passkey-btn')"
    assert account.run(f"return byId({button}.getAttribute('aria-describedby')).textContent;") == (
        "Passkeys"
    )


def test_adding_asks_for_the_password_and_shows_the_new_one(account):
    asked, tapped_again, added = account.run("""
        await askToAdd();
        const asked = { ...look(), password: byId('passkey-password').value };
        await tap('add-passkey-btn');
        const again = look();
        await device.answer();
        return [asked, again, look()];
    """)
    assert asked.pop("password") == ""  # it left its field
    assert asked["shown"]["passkey-form"] is None
    assert asked["shown"]["passkey-msg"] == account.text("passkey-msg", "data-waiting")
    assert (tapped_again["shown"], tapped_again["prompts"]) == (asked["shown"], ["create"])
    assert "“Phone” is saved" in added["shown"]["passkey-msg"]
    assert added["focus"] == "passkey-msg"
    assert "Phone" in added["shown"]["passkeys-list"] and added["shown"]["passkeys-lost"]


@pytest.mark.parametrize(
    ("answer", "text", "told"),
    [
        ({"status": 400, "body": {}, "code": "passkey_rejected"}, "refused", True),
        ({"status": 429, "body": {}}, "refused", True),
        ({"status": 409, "body": {"max": 10}, "code": "passkey_limit"}, "limit", True),
        ({"status": 409, "body": {}, "code": "passkey_exists"}, "exists", False),
        # It may have been stored all the same.
        ({"status": 500, "body": {}}, "interrupted", False),
        ({"status": 201}, "interrupted", False),
        ({"status": 0}, "interrupted", False),
    ],
)
def test_a_passkey_that_was_not_saved_is_never_called_saved(account, answer, text, told):
    """The password manager has it by then. It is told to drop its copy only
    where the server certainly has none."""
    seen, again = account.run(
        """
        await askToAdd();
        await device.answer();
        const seen = look();
        await tap('add-passkey-btn');
        return [seen, look()];
        """,
        answers={"POST /passkeys": answer},
    )
    said = account.text("passkey-msg", f"data-{text}").replace("{max}", "10")
    assert (seen["shown"]["passkey-msg"], seen["focus"]) == (said, "passkey-msg")
    assert seen["told"] == ([_DROPPED] if told else [])
    assert again["shown"]["passkey-form"] is not None  # the next try starts anew


def test_a_cancelled_prompt_can_be_opened_again_without_the_password(account):
    cancelled, soon, late = account.run("""
        await askToAdd();
        await device.refuse('NotAllowedError');
        const cancelled = look();
        pass(3);
        await tap('add-passkey-btn');
        const soon = look();
        await device.refuse('NotAllowedError');
        pass(2);
        await tap('add-passkey-btn');
        return [cancelled, soon, look()];
    """)
    assert cancelled["shown"]["passkey-msg"] == account.text("passkey-msg", "data-cancelled")
    assert (soon["prompts"], soon["open"]) == (["create"] * 2, 1)
    # The server no longer takes an answer to these options.
    assert late["prompts"] == ["create"] * 2
    assert late["shown"]["passkey-form"] is not None and late["shown"]["passkey-msg"] is None


def test_cancelling_empties_the_password_field(account):
    opened, cancelled, password = account.run("""
        await tap('add-passkey-btn');
        const opened = look();
        byId('passkey-password').value = 'a password';
        await tap('passkey-cancel-btn');
        return [opened, look(), byId('passkey-password').value];
    """)
    assert opened["focus"] == "passkey-password"
    assert (cancelled["shown"]["passkey-form"], password) == (None, "")
    assert cancelled["focus"] == "add-passkey-btn"


def test_the_password_can_be_sent_with_enter(account):
    seen = account.run("""
        await tap('add-passkey-btn');
        byId('passkey-password').value = 'a password';
        await press(byId('passkey-password'), 'Enter');
    """)
    assert seen["calls"][-1] == ["POST /passkeys/options", {"password": "a password"}]
    assert seen["prompts"] == ["create"]


def test_while_a_passkey_is_saved_other_taps_do_nothing(account):
    saving, tapped, saved = account.run(
        """
        await askToAdd();
        const goOn = hold();
        await device.answer();
        const saving = look();
        await tap('add-passkey-btn');
        await tap(part('rename'));
        await tap(part('remove'));
        const tapped = { ...look(), renaming: part('edit').shown };
        await goOn();
        return [saving, tapped, look()];
        """,
        passkeys=[_PHONE],
    )
    assert saving["shown"]["passkey-msg"] == account.text("passkey-msg", "data-waiting")
    assert tapped["shown"] == saving["shown"] and not tapped["renaming"]
    assert (tapped["calls"], tapped["questions"]) == (saving["calls"], [])
    assert "“Phone” is saved" in saved["shown"]["passkey-msg"]


def test_a_device_that_has_one_already_says_so(account):
    seen = account.run("await askToAdd(); await device.refuse('InvalidStateError');")
    assert seen["shown"]["passkey-msg"] == account.text("passkey-msg", "data-exists")


@pytest.mark.parametrize(
    ("status", "text"),
    [(400, "err-400"), (422, "err-422"), (429, "err-429"), (503, "err"), (0, "err")],
)
def test_a_refused_password_is_said_at_its_field(account, status, text):
    refused, checking, opened_again = account.run(
        """
        await askToAdd();
        const refused = look();
        const goOn = hold();
        await tap('passkey-continue-btn');
        const checking = look();
        await goOn();
        await tap('passkey-cancel-btn');
        await tap('add-passkey-btn');
        return [refused, checking, look()];
        """,
        answers={"POST /passkeys/options": {"status": status, "body": {}}},
    )
    said = account.text("passkey-form-status", f"data-{text}")
    assert (refused["shown"]["passkey-form-status"], refused["focus"]) == (said, "passkey-password")
    assert checking["shown"]["passkey-form-status"] == ""
    assert opened_again["shown"]["passkey-form-status"] == ""
    assert opened_again["prompts"] == []


def test_a_full_account_is_told_the_limit_before_the_device_is_asked(account):
    answers = {"POST /passkeys/options": {"status": 409, "body": {"max": 10}}}
    seen = account.run("await askToAdd();", answers=answers)
    said = account.text("passkey-msg", "data-limit").replace("{max}", "10")
    assert (seen["shown"]["passkey-msg"], seen["shown"]["passkey-form"]) == (said, None)
    assert seen["prompts"] == []


# ── The account page: the list ────────────────────────────────────────────────


def test_the_list_says_when_each_was_added_and_used(account):
    used = {**_PHONE, "id": "8", "label": "", "last_used_at": "2027-01-09T10:00:00Z"}
    seen = account.run(passkeys=[_PHONE, used])
    assert "Created 8 Jan 2027 · Never used" in seen["shown"]["passkeys-list"]
    assert "Passkey from 8 Jan 2027" in seen["shown"]["passkeys-list"]  # it has no name
    assert "Created 8 Jan 2027 · Last used 9 Jan 2027" in seen["shown"]["passkeys-list"]


def test_a_list_that_cannot_be_loaded_is_not_called_empty(account):
    seen = account.run(answers={"GET /passkeys": {"status": 500}})
    assert seen["shown"]["passkeys-list"] == account.text("passkeys-list", "data-load-failed")
    assert seen["shown"]["passkeys-lost"] is None


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        ({"status": 429}, "err-429"),
        ({"status": 422}, "err-422"),
        ({"status": 500}, "err"),
        # Half an answer: saving it once more does no harm.
        ({"status": 200}, "err"),
        ({}, "err"),
    ],
)
def test_a_name_that_was_not_saved_stays_in_its_field(account, answer, text):
    seen = account.run(
        """
        const row = () => [part('status').textContent, part('edit').shown];
        await rename('Tablet');
        const refused = row();
        await tap(part('cancel'));
        await tap(part('rename'));
        return [refused, row()];
        """,
        passkeys=[_PHONE],
        answers={"PATCH /passkeys/7": answer},
    )
    assert seen == [[account.text("passkey-msg", f"data-{text}"), True], ["", True]]


def test_an_empty_name_is_not_sent(account):
    said, calls = account.run(
        "await rename('  '); return [part('status').textContent, calls];", passkeys=[_PHONE]
    )
    assert said == account.text("passkey-msg", "data-err-422")
    assert calls == [["GET /passkeys"]]


def test_a_new_name_is_shown_and_the_focus_stays_in_its_row(account):
    seen = account.run(
        """
        await tap(part('rename'));
        const field = byId('passkeys-list').querySelector('input');
        field.value = ' Tablet ';
        await press(field, 'Enter');
        """,
        passkeys=[_PHONE],
    )
    assert ["PATCH /passkeys/7", {"label": "Tablet"}] in seen["calls"]
    assert "Tablet" in seen["shown"]["passkeys-list"]
    assert seen["focus"] == "rename"


def test_a_saved_name_leaves_the_one_being_typed_in_another_row(account):
    seen, renaming, typed = account.run(
        """
        const other = () => byId('passkeys-list').children[1];
        const its = (name) => other().querySelector('[data-part="' + name + '"]');
        await tap(its('rename'));
        other().querySelector('input').value = 'Kitchen';
        await rename('Work phone');
        return [look(), its('edit').shown, other().querySelector('input').value];
        """,
        passkeys=[_PHONE, {**_PHONE, "id": "8", "label": "Tablet"}],
    )
    assert "Work phone" in seen["shown"]["passkeys-list"]
    assert (renaming, typed) == (True, "Kitchen")
    assert [call[0] for call in seen["calls"]] == ["GET /passkeys", "PATCH /passkeys/7"]


@pytest.mark.parametrize(
    "leave", ["await tap(part('cancel'));", "await press(part('save'), 'Escape');"]
)
def test_renaming_can_be_left_without_a_change(account, leave):
    seen, renaming = account.run(
        f"""
        await tap(part('rename'));
        const field = byId('passkeys-list').querySelector('input');
        const opened = [part('edit').shown, field.value, focused === field];
        {leave}
        return [look(), [...opened, part('edit').shown]];
        """,
        passkeys=[_PHONE],
    )
    assert renaming == [True, "Phone", True, False]
    assert (seen["calls"], seen["focus"]) == ([["GET /passkeys"]], "rename")


def test_removing_asks_first(account):
    seen = account.run("confirms = false; await tap(part('remove'));", passkeys=[_PHONE])
    assert len(seen["questions"]) == 1 and "“Phone”" in seen["questions"][0]
    assert seen["calls"] == [["GET /passkeys"]]


def test_a_removed_passkey_leaves_the_list_and_the_password_manager(account):
    phone = {**_PHONE, "label": "$& Phone"}  # no pattern for String.replace
    seen = account.run("await tap(part('remove'));", passkeys=[phone])
    assert "“$& Phone” is removed" in seen["shown"]["passkey-msg"]
    assert seen["focus"] == "passkey-msg"
    assert seen["shown"]["passkeys-list"] == account.text("passkeys-list", "data-empty")
    # It may be the lost device's passkey that has just gone.
    assert seen["shown"]["passkeys-lost"]
    assert seen["told"] == [_DROPPED]


@pytest.mark.parametrize(
    ("step", "call"),
    [
        ("await tap(part('remove'));", "DELETE /passkeys/7"),
        ("await rename('Tablet');", "PATCH /passkeys/7"),
    ],
)
def test_a_passkey_the_server_does_not_find_is_not_called_removed(account, step, call):
    """It may be gone, or another account has signed in since in another tab,
    and then it still works."""
    seen = account.run(f"passkeys = []; {step}", passkeys=[_PHONE], answers={call: {"status": 404}})
    assert seen["shown"]["passkey-msg"] == account.text("passkey-msg", "data-outdated")
    assert seen["focus"] == "passkey-msg"
    assert seen["shown"]["passkeys-list"] == account.text("passkeys-list", "data-empty")
    assert seen["told"] == []


@pytest.mark.parametrize(
    ("answer", "text"), [({"status": 429}, "err-429"), ({"status": 500}, "err"), ({}, "err")]
)
def test_a_passkey_that_was_not_removed_is_never_called_removed(account, answer, text):
    seen = account.run(
        "await tap(part('remove'));", passkeys=[_PHONE], answers={"DELETE /passkeys/7": answer}
    )
    assert seen["shown"]["passkey-msg"] == account.text("passkey-msg", f"data-{text}")
    assert "Phone" in seen["shown"]["passkeys-list"]
    assert seen["told"] == []


@pytest.mark.parametrize(
    ("call", "step"),
    [
        ("GET /passkeys", ""),
        ("POST /passkeys/options", "await askToAdd();"),
        ("POST /passkeys", "await askToAdd(); await device.answer();"),
        ("PATCH /passkeys/7", "await rename('Tablet');"),
        ("DELETE /passkeys/7", "await tap(part('remove'));"),
    ],
)
def test_an_ended_session_leads_to_the_sign_in_page(account, call, step):
    seen = account.run(step, passkeys=[_PHONE], answers={call: {"status": 401, "body": {}}})
    assert seen["left"] == "/login"
    # Not stored, so the new passkey would only be in the way.
    assert seen["told"] == ([_DROPPED] if call == "POST /passkeys" else [])
