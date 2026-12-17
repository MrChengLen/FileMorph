# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for ``scripts/scope_review.py`` — the soft advisory layer.

Pins the rule semantics so that a pattern regression (or the rule list
silently drifting) trips CI rather than disappearing into a dev's local
hook output. The git-diff parser gets one check against a canned diff in the
encoding test below, and checks on real diffs in throwaway repositories: a
moved file, a symlink that became a file, file names git quotes, the user's
git config and added lines that look like headers. Otherwise only the local
pre-commit hook runs it, with ``|| true``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

from tests.support.hook_repo import HookRepo, require

# scripts/ isn't a package; import scope_review.py directly.
_SPEC = importlib.util.spec_from_file_location(
    "scope_review", Path("scripts/scope_review.py").resolve()
)
assert _SPEC and _SPEC.loader
scope_review = importlib.util.module_from_spec(_SPEC)
sys.modules["scope_review"] = scope_review
_SPEC.loader.exec_module(scope_review)


def _scan(lines: list[tuple[str, int, str]]) -> list[scope_review.Finding]:
    return scope_review._scan(lines)


# ── Positive cases — the patterns we want to flag ────────────────────────────


def test_hardcoded_saas_url_is_flagged():
    findings = _scan([("app/api/routes/billing.py", 1, '    url = "https://filemorph.io"')])
    assert len(findings) == 1
    assert findings[0].rule.label == "hardcoded SaaS URL"


def test_jsonld_typed_block_is_flagged():
    findings = _scan(
        [("app/core/jsonld.py", 1, '    {"@type": "WebApplication", "name": "FileMorph"}')]
    )
    assert any(f.rule.label == "JSON-LD structured-data block" for f in findings)


def test_pricing_route_is_flagged():
    findings = _scan([("app/api/routes/seo.py", 1, '    routes.append(("/pricing", "0.8"))')])
    assert any(f.rule.label == "Stripe-gated route" for f in findings)


def test_hardcoded_price_is_flagged():
    findings = _scan([("app/templates/pricing.html", 1, "    <span>€7/mo</span>")])
    assert any(f.rule.label == "hardcoded price/currency" for f in findings)


def test_smtp_host_is_flagged():
    findings = _scan([("app/core/email.py", 1, '    host = "smtp.zoho.eu"')])
    assert any(f.rule.label == "hardcoded SMTP host" for f in findings)


def test_saas_email_is_flagged():
    findings = _scan([("app/core/auth.py", 1, '    sender = "no-reply@filemorph.io"')])
    assert any(f.rule.label == "hardcoded SaaS email address" for f in findings)


def test_ipv4_literal_is_flagged():
    findings = _scan([("app/main.py", 1, '    host = "203.0.113.42"')])
    assert any(f.rule.label == "literal IPv4 address" for f in findings)


# ── Exempt paths — patterns are allowed in these places ───────────────────────


def test_readme_is_exempt_from_saas_url_rule():
    findings = _scan([("README.md", 1, "Visit https://filemorph.io to try the hosted version.")])
    assert findings == []


def test_docs_md_is_exempt():
    findings = _scan([("docs/self-hosting.md", 1, "Upstream: https://filemorph.io")])
    assert findings == []


def test_tests_directory_is_exempt():
    findings = _scan([("tests/test_x.py", 1, 'assert "https://filemorph.io" in body')])
    assert findings == []


def test_base_html_template_is_exempt_for_legitimate_upstream_links():
    """``base.html`` carries the GitHub-link in nav/footer — that's expected."""
    findings = _scan(
        [("app/templates/base.html", 1, '    <a href="https://filemorph.io">Upstream</a>')]
    )
    assert findings == []


# ── Output formatting ────────────────────────────────────────────────────────


def test_format_with_no_findings_states_clean():
    out = scope_review._format([])
    assert "No App-repo/Ops-repo concerns" in out


def test_format_with_findings_includes_route_guidance():
    """Each finding must show the App-repo vs. Ops-repo routing guidance —
    that's the whole point of the tool: making the routing decision visible
    at commit time."""
    findings = _scan([("app/api/routes/billing.py", 1, '    url = "https://filemorph.io"')])
    out = scope_review._format(findings)
    assert "App-repo" in out and "Ops-repo" in out
    assert "fix:" in out
    assert "why:" in out


# ── main() exit code ──────────────────────────────────────────────────────────


def test_main_returns_zero_even_with_findings(monkeypatch):
    """The advisory layer never blocks. Exit code must stay 0 regardless of
    findings — the hard scope-guard is the only blocker."""

    def fake_lines() -> list[tuple[str, int, str]]:
        return [("app/api/routes/billing.py", 1, '    url = "https://filemorph.io"')]

    monkeypatch.setattr(scope_review, "_staged_added_lines", fake_lines)
    assert scope_review.main() == 0


# ── Encoding guard — git diff stdout must decode UTF-8, not the Windows locale ──


def test_staged_added_lines_decodes_git_output_as_utf8(monkeypatch):
    """On Windows ``text=True`` alone falls back to cp1252, which raises
    ``UnicodeDecodeError`` on any UTF-8 continuation byte (em-dash, smart
    quotes, non-Latin-1 source). The fix pins ``encoding="utf-8"`` and
    ``errors="replace"``. Pin both kwargs so a future regression can't
    silently re-introduce the crash."""
    import subprocess as _subprocess

    captured: dict = {}

    class _FakeProc:
        returncode = 0
        stdout = "+++ b/x.py\n@@ -0,0 +1 @@\n+x = 1\n"

    def fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr(_subprocess, "run", fake_run)
    # One added line, attributed to its file; the "+++" header is no line.
    assert scope_review._staged_added_lines() == [("x.py", 1, "x = 1")]

    assert captured["kwargs"].get("encoding") == "utf-8"
    assert captured["kwargs"].get("errors") == "replace"
    assert captured["kwargs"].get("text") is True


URL_LINE = 'URL = "https://filemorph.io"'


def _review_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HookRepo:
    """A throwaway repository, its git run as the hook runs it: with the
    repository's config only."""
    require("git")
    repo = HookRepo.create(tmp_path / "repo", "sh")
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.setenv(key, repo.env[key])
    monkeypatch.chdir(repo.root)
    return repo


def test_staged_added_lines_include_a_moved_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git lists a moved file as a rename, which a list of added, copied and
    modified files leaves out: none of its lines got a review."""
    repo = _review_repo(tmp_path, monkeypatch)
    repo.git("config", "diff.renames", "true")
    repo.stage("docs/notes.md", f"{URL_LINE}\n")
    repo.settle()
    repo.git("rm", "-q", "--cached", "--", "docs/notes.md")
    repo.stage("app/notes.py", f"{URL_LINE}\n")
    assert scope_review._staged_added_lines() == [("app/notes.py", 1, URL_LINE)]


def test_staged_added_lines_include_a_symlink_that_became_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git lists it as changed in type, which such a list leaves out too."""
    repo = _review_repo(tmp_path, monkeypatch)
    repo.stage("app/notes.py", "target", mode="120000")
    repo.settle()
    repo.stage("app/notes.py", f"{URL_LINE}\n")
    assert scope_review._staged_added_lines() == [("app/notes.py", 1, URL_LINE)]


@pytest.mark.parametrize(
    "name",
    ["my notes", "my\tnotes", 'my "notes"', "Übersicht"],
    ids=["space", "tab", "quote", "umlaut"],
)
def test_staged_added_lines_name_the_file_as_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """git's diff header puts a name with a tab, a double quote or an umlaut in
    quotes, with escape codes, and a tab after a name with a space. The review
    gave the lines of such a file to the file before it, here an exempt one."""
    repo = _review_repo(tmp_path, monkeypatch)
    repo.stage("CHANGELOG.md", "x\n")
    repo.stage(f"app/{name}.py", f"{URL_LINE}\n")
    lines = scope_review._staged_added_lines()
    assert lines == [("CHANGELOG.md", 1, "x"), (f"app/{name}.py", 1, URL_LINE)]


@pytest.mark.parametrize(
    "setting",
    [
        ("diff.noprefix", "true"),
        ("diff.mnemonicPrefix", "true"),
        ("diff.external", "cat"),
        ("core.quotePath", "false"),
    ],
    ids=["no-prefix", "mnemonic-prefix", "external-diff", "umlauts-unquoted"],
)
def test_staged_added_lines_whatever_the_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: tuple[str, str]
) -> None:
    """Other prefixes than a/ and b/, or an external diff tool, left the review
    no line it took for an added one; and with core.quotePath off, git puts
    the umlaut of a name it quotes for its tab in the quotes as it is."""
    repo = _review_repo(tmp_path, monkeypatch)
    repo.git("config", *setting)
    repo.stage("app/Über\tnotes.py", f"{URL_LINE}\n")
    assert scope_review._staged_added_lines() == [("app/Über\tnotes.py", 1, URL_LINE)]


def test_staged_added_lines_keep_a_line_that_starts_with_two_pluses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shown as "+++", it looked like a file header and was left out."""
    repo = _review_repo(tmp_path, monkeypatch)
    line = f"++ {URL_LINE}"
    repo.stage("app/notes.py", f"{line}\n")
    assert scope_review._staged_added_lines() == [("app/notes.py", 1, line)]


def test_staged_added_lines_keep_a_line_with_a_form_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Split there, the text after the form feed was no added line."""
    repo = _review_repo(tmp_path, monkeypatch)
    line = f"x = 1\f{URL_LINE}"
    repo.stage("app/notes.py", f"{line}\n")
    assert scope_review._staged_added_lines() == [("app/notes.py", 1, line)]
