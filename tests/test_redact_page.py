# SPDX-License-Identifier: AGPL-3.0-or-later
"""/redact page + discovery-surface gating (CP6).

The page route 404-gates on ``settings.ai_operations_enabled`` (runtime); the
template links/sections gate on the Jinja global of the same name (set once at
import). Tests patch BOTH so the enabled state is exercised. The inert state (the
default, no env var) is checked for every gated page by test_catalog.py.
"""


# ── page route gating ──────────────────────────────────────────────────────


def test_redact_renders_when_enabled(client, redact_enabled):
    for path in ("/redact", "/de/redact", "/en/redact"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert 'id="redact-tool"' in r.text


# ── honesty + no margin leak ───────────────────────────────────────────────


def test_redact_states_its_limits(client, redact_enabled):
    blob = client.get("/en/redact").text.lower()
    assert "anonymization" in blob  # the persistent "no guarantee" notice
    assert "names" in blob  # honest "does not detect names/addresses"


def test_redact_no_cost_structure_leak(client, redact_enabled):
    blob = client.get("/en/redact").text.lower()
    for tok in ("haiku", "sonnet", "gpt-", "bedrock", "vertex", "presidio", "€"):
        assert tok not in blob, f"margin/model leak on /redact: {tok!r}"
