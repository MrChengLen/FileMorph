# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scope guard reads private identifiers from a local, untracked list.

A deny-list entry that spells out a private value (a personal e-mail address,
say) would publish that value in a public repository. So the hooks spell out
only public identifiers, and ``.githooks/private-identifiers.sh`` (sourced by
pre-commit and pre-push) loads private ones from
``<git common dir>/info/scope-guard-private-patterns``: inside the git
directory, never committed, shared by every worktree of the clone. The
scope-guard workflow cannot see the list: a pull-request job holds no secret
(``tests/test_supply_chain_hygiene.py``).

Pinned here:

- the tracked guard files name no e-mail domain but the public one;
- both hooks source the shared check and keep the public patterns in sync;
- the shared check matches byte-wise (LC_ALL=C), and its list probe runs grep
  exactly as the scan does, on each entry alone;
- a listed identifier is blocked case-insensitively, without the check
  echoing it, in every place: files ``ALLOW_RE`` exempts, escaped spellings,
  renamed files, odd, non-ASCII, binary or empty file names, binary and
  UTF-16 content, and lines after a NUL byte or in another encoding;
- pre-push looks at every commit it sends, side branches, what a merge commit
  adds itself and unrelated histories included, at their authors, messages
  and other headers (a merged signed tag), and at the names refs are pushed
  under and annotated tags (a tag of a tag too), also on the first push of a
  new branch, whatever the user's log.diffMerges, log.showRoot and
  i18n.logOutputEncoding, and with local replace refs; a ref to a tree or
  blob blocks; commits the remote already has (by its remote-tracking refs as
  last fetched, or its old tip) or origin has are skipped;
- list slips (Windows or old Mac line endings, no final newline, a byte order
  mark, an inline comment) still block, an escaped or bracketed '+' matches,
  and an unusable list (unreadable, not UTF-8, an invalid regex, an entry that
  matches an empty or one-letter line, ends in an unescaped backslash or holds
  a bare '+') blocks instead of passing silently, and so does a git or grep
  step of the check that fails;
- without a list the hooks skip that one check with a notice, while every
  other check still blocks: no silent fail-open;
- the check leaves no temporary files behind (they hold a copy of the list);
- linked worktrees use the main checkout's list.

The behaviour tests run the real hooks with ``sh`` in throwaway repositories
with the stand-in address below, so the Linux CI runner, which never has the
list, exercises them on every run. Assertion messages never show compared
values: the CI log of a public repo is public too.
"""

from __future__ import annotations

import codecs
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOKS = {name: REPO / ".githooks" / name for name in ("pre-commit", "pre-push")}
SHARED_CHECK = REPO / ".githooks" / "private-identifiers.sh"
WORKFLOW = REPO / ".github" / "workflows" / "scope-guard.yml"
GUARD_FILES = (*HOOKS.values(), SHARED_CHECK, WORKFLOW)
LIST_NAME = "scope-guard-private-patterns"
PUBLIC_MAIL_DOMAIN = "filemorph.io"
BLOCKED = "a private identifier from the local list"

# A stand-in private identifier on the reserved .example domain, never a real address.
PRIVATE_ADDRESS = "jane.doe@private-mail.example"
PRIVATE_PATTERN = r"jane\.doe@private-mail\.example"
# A second entry, so the scan also runs with a list of two.
OTHER_PATTERN = r"nobody\.else@other-mail\.example"
CLEAN = "print('hello')\n"
ZERO = "0" * 40  # pre-push's SHA for a branch the remote does not have yet
NUL = bytes(1)
BACKSLASH = chr(92)

# Local part, "@" and a domain whose last label is alphabetic.
_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?P<domain>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")


def _mail_domains(text: str) -> set[str]:
    """The e-mail domains in ``text``, read as the hook reads a line: also
    without backslashes and square brackets, so regex spellings count too."""
    plain = re.sub(r"[\\\[\]]", "", text)
    return {m["domain"].lower() for m in _MAIL.finditer(plain)}


def _assignment(script: str, var: str) -> str:
    """Right-hand side of the one-line ``VAR=...`` assignment in a script."""
    match = re.search(rf"^{re.escape(var)}=(.+)$", script, re.MULTILINE)
    assert match, f"no {var}= assignment"
    return match.group(1)


def _public_sample() -> str:
    """A text the hooks' public PATTERNS must block, taken from the hook itself.

    Spelled out in this file, it would trip the very hook that guards the file.
    """
    patterns = _assignment(HOOKS["pre-commit"].read_text(encoding="utf-8"), "PATTERNS")
    return next(
        part for part in patterns.strip("'").split("|") if re.fullmatch(r"[A-Za-z0-9 ]+", part)
    )


def _require(*tools: str) -> None:
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail(f"missing {', '.join(missing)}, which GitHub's runners have")
        pytest.skip(f"needs {', '.join(missing)}")


def _completed(done: subprocess.CompletedProcess[bytes]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        done.args,
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


# ── The tracked files ────────────────────────────────────────────────────────


def test_the_mail_scan_sees_regex_spellings() -> None:
    """Self-test: the hooks escape the dots of their patterns, and the scan
    below must still see such an address, in any regex spelling."""
    spellings = (
        PRIVATE_PATTERN,
        f"jane{BACKSLASH}.doe@private{BACKSLASH}-mail{BACKSLASH}.example",
        "jane[.]doe[@]private-mail[.]example",
    )
    seen = all(_mail_domains(text) == {"private-mail.example"} for text in spellings)
    assert seen, "the e-mail scan misses a regex spelling"


# The public contact is in the hooks' and the workflow's patterns, which also
# proves the scan sees their regex spelling; the shared check names no address.
_MAIL_DOMAINS: dict[Path, set[str]] = {
    HOOKS["pre-commit"]: {PUBLIC_MAIL_DOMAIN},
    HOOKS["pre-push"]: {PUBLIC_MAIL_DOMAIN},
    WORKFLOW: {PUBLIC_MAIL_DOMAIN},
    SHARED_CHECK: set(),
}


@pytest.mark.parametrize("path", GUARD_FILES, ids=lambda path: path.name)
def test_guard_files_name_only_the_public_mail_domain(path: Path) -> None:
    as_expected = _mail_domains(path.read_text(encoding="utf-8")) == _MAIL_DOMAINS[path]
    assert as_expected, (
        f"{path.name}: the e-mail domains differ from the expected ones ({PUBLIC_MAIL_DOMAIN} "
        f"only, none in the shared check). Private identifiers belong in the local list "
        f"(.git/info/{LIST_NAME}), never in a tracked file."
    )


def test_both_hooks_source_the_shared_check_and_keep_public_patterns_in_sync() -> None:
    scripts = {name: path.read_text(encoding="utf-8") for name, path in HOOKS.items()}
    sourced = all('. "$(dirname "$0")/private-identifiers.sh"' in text for text in scripts.values())
    assert sourced, "both hooks must source .githooks/private-identifiers.sh"
    in_sync = _assignment(scripts["pre-commit"], "PATTERNS") == _assignment(
        scripts["pre-push"], "PATTERNS"
    )
    assert in_sync, "PATTERNS drifted between pre-commit and pre-push: keep them identical."
    # Inside the common git directory: never committed, the same for every worktree.
    expected = '"$(git rev-parse --git-common-dir)/info/' + LIST_NAME + '"'
    pinned = _assignment(SHARED_CHECK.read_text(encoding="utf-8"), "PRIVATE_LIST") == expected
    assert pinned, "PRIVATE_LIST must point at the list in the common git directory"


def test_the_shared_check_matches_byte_wise_with_one_way_of_calling_grep() -> None:
    """In a UTF-8 locale BSD tr, sed and grep stop at the first invalid byte,
    and nothing after it gets scanned, so every byte-wise tool runs under
    LC_ALL=C. The list probe runs grep exactly as the scan does, on each entry
    alone, so a grep that cannot run the scan fails the probe (GNU tools pass
    either way, hence pinned here rather than shown by running)."""
    text = SHARED_CHECK.read_text(encoding="utf-8")
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    byte_wise = [line for line in code if re.search(r"\btr -d|\bsed -e p|\bgrep -a", line)]
    under_c = bool(byte_wise) and all("LC_ALL=C" in line for line in byte_wise)
    assert under_c, "run every tr, sed and grep of the scan under LC_ALL=C"
    scan = 'LC_ALL=C grep -aEiq -e "$PRIVATE_PATTERNS"'
    probe = scan.replace("$PRIVATE_PATTERNS", "$entry")
    same_call = text.count(scan) == 1 and text.count(probe) == 1
    assert same_call, "the list probe must call grep exactly as the scan does"


# ── The hooks at work ────────────────────────────────────────────────────────


class _Repo:
    """A throwaway repository to run a hook in, isolated from the user's git config."""

    def __init__(self, root: Path, sh: str, env: dict[str, str]) -> None:
        self.root = root
        self.sh = sh
        self.env = env
        self.head = ""
        self.pushed = ""  # what the remote has; pre-push checks the commits after it

    @classmethod
    def create(cls, root: Path, sh: str) -> _Repo:
        root.mkdir()
        global_config = root.parent / "gitconfig"
        global_config.write_text("", encoding="utf-8")
        # The check copies the list into a temporary directory, so check()
        # makes sure none stays behind.
        tmp = root.parent / "tmp"
        tmp.mkdir()
        # GIT_DIR & co. would point git at another repository (git sets them for hooks).
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            GIT_CONFIG_GLOBAL=str(global_config),
            GIT_CONFIG_NOSYSTEM="1",
            PRECOMMIT_SKIP_RUFF="1",
            TMPDIR=str(tmp),
        )
        repo = cls(root, sh, env)
        repo.git("init", "-q")
        repo.pushed = repo.settle()
        return repo

    def worktree(self, name: str) -> _Repo:
        """A linked worktree of this repository, on a new branch."""
        root = self.root.parent / name
        self.git("worktree", "add", "-q", "-b", name, str(root))
        linked = _Repo(root, self.sh, self.env)
        linked.head = linked.pushed = linked.git("rev-parse", "HEAD")
        return linked

    def git(self, *args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-c",
                "core.longpaths=true",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=True,
            encoding="utf-8",
        ).stdout.strip()

    def list_path(self) -> Path:
        return self.root / ".git" / "info" / LIST_NAME

    def write_list(self, data: str | bytes) -> None:
        """Write the private-identifier list; bytes keep line endings and encoding as given."""
        self.list_path().parent.mkdir(exist_ok=True)
        self.list_path().write_bytes(data.encode("utf-8") if isinstance(data, str) else data)

    def write(self, rel: str, content: str | bytes) -> None:
        """Write ``rel`` and stage it."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        self.git("add", "--", rel)

    def commit(self, message: str, email: str = "test@example.com") -> str:
        """Commit whatever is staged, hooks skipped, as author and committer ``email``."""
        self.git(
            "-c",
            f"user.email={email}",
            "commit",
            "-q",
            "--no-verify",
            "--allow-empty",
            "-m",
            message,
        )
        self.head = self.git("rev-parse", "HEAD")
        return self.head

    def settle(self) -> str:
        """Commit whatever is staged, so the next change stands alone."""
        return self.commit("change")

    def check(
        self,
        hook: str,
        remote: str = "origin",
        ref: str = "refs/heads/main",
        sha: str = "",
        remote_ref: str = "",
    ) -> subprocess.CompletedProcess[str]:
        """Run ``hook``: pre-commit on what is staged, pre-push on every commit
        since the last push (what is staged is committed first), pushing ``sha``
        (the new tip by default) from ``ref`` to ``remote_ref`` (the same name
        by default) on ``remote``."""
        stdin = ""
        args: list[str] = []
        if hook == "pre-push":
            # git passes the remote's name (the URL when pushing to one) and its
            # URL, and a line per pushed ref.
            args = [remote, "https://example.invalid/repo.git"]
            tip = self.settle()
            stdin = f"{ref} {sha or tip} {remote_ref or ref} {self.pushed}\n"
        # Bytes in: a text-mode pipe on Windows turns "\n" into "\r\n", and the
        # hook's `read` would keep the "\r" in the last SHA. git sends plain LF.
        done = subprocess.run(
            [self.sh, HOOKS[hook].as_posix(), *args],
            cwd=self.root,
            env=self.env,
            input=stdin.encode("utf-8"),
            capture_output=True,
        )
        tidy = not any(Path(self.env["TMPDIR"]).iterdir())
        assert tidy, f"{hook} left temporary files behind"
        if hook == "pre-commit":
            self.settle()
        else:
            self.pushed = self.head
        return _completed(done)


@pytest.fixture
def repo(tmp_path: Path) -> _Repo:
    _require("sh", "git")
    return _Repo.create(tmp_path / "repo", shutil.which("sh") or "sh")


def _blocked(done: subprocess.CompletedProcess[str]) -> bool:
    """Blocked by the private check, without echoing the value: neither its
    local part nor its domain."""
    output = (done.stdout + done.stderr).lower()
    return (
        done.returncode == 1
        and BLOCKED in done.stderr
        and "jane" not in output
        and "mail.example" not in output
    )


@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_listed_identifier_is_blocked_without_echoing_it(repo: _Repo, hook: str) -> None:
    repo.write_list(f"# private identifiers\n\n{OTHER_PATTERN}\n{PRIVATE_PATTERN}\n")
    repo.write("app/notes.py", CLEAN)
    clean = repo.check(hook)
    assert clean.returncode == 0, clean.stderr
    assert "NOTICE" not in clean.stderr
    repo.write("app/notes.py", f'CONTACT = "{PRIVATE_ADDRESS.upper()}"\n')
    done = repo.check(hook)
    assert _blocked(done), done.stderr


_PLACES: dict[str, tuple[str, str | bytes]] = {
    # ALLOW_RE exempts CHANGELOG.md, and the hooks themselves, from the other checks.
    "allow-re-file": ("CHANGELOG.md", f"Contact: {PRIVATE_ADDRESS}\n"),
    "escaped-spelling": (".githooks/pre-commit", f"PATTERNS='{PRIVATE_PATTERN}'\n"),
    "bracket-spelling": ("docs/contact.md", "jane[.]doe[@]private-mail[.]example\n"),
    "space-in-name": ("docs/my notes.md", f"{PRIVATE_ADDRESS}\n"),
    "umlaut-in-name": ("docs/Übersicht.md", f"{PRIVATE_ADDRESS}\n"),
    "in-the-name": (f"docs/{PRIVATE_ADDRESS}.md", CLEAN),
    "binary-file-name": (f"docs/{PRIVATE_ADDRESS}.png", b"PNG" + NUL * 8),
    "empty-file-name": (f"docs/{PRIVATE_ADDRESS}.keep", b""),
    "inside-a-binary": (
        "tests/sample.pdf",
        b"%PDF-1.7\n" + NUL + b"\n<xmp>" + PRIVATE_ADDRESS.encode() + b"</xmp>\n",
    ),
    "utf-16-text": ("docs/contact.txt", f"contact: {PRIVATE_ADDRESS}\n".encode("utf-16-le")),
    # git still diffs this as text (no NUL in the first 8000 bytes); the NUL must
    # not hide the lines after it.
    "after-a-late-nul": (
        "docs/log.txt",
        b"x\n" * 5000 + NUL + b"\n" + PRIVATE_ADDRESS.encode() + b"\n",
    ),
    "latin-1-line": (
        "docs/table.csv",
        "café;".encode("latin-1") + PRIVATE_ADDRESS.encode() + b"\n",
    ),
}


@pytest.mark.parametrize("place", list(_PLACES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_every_place_and_spelling_counts(repo: _Repo, hook: str, place: str) -> None:
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write(*_PLACES[place])
    done = repo.check(hook)
    assert _blocked(done), done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_renamed_file_counts(repo: _Repo, hook: str) -> None:
    """The per-file checks look only at added, copied and modified files."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    lines = "".join(f"line {n}\n" for n in range(20))
    repo.write("docs/notes.md", lines)
    repo.settle()
    repo.git("mv", "docs/notes.md", "docs/renamed.md")
    repo.write("docs/renamed.md", lines + f"{PRIVATE_ADDRESS}\n")
    done = repo.check(hook)
    assert _blocked(done), done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_listed_non_ascii_file_name_counts(repo: _Repo, hook: str) -> None:
    """git spells such a name in quoted octal unless told not to, and that
    spelling never matches. An empty file shows up by its name alone."""
    repo.write_list("müller-privat\n")
    repo.write("docs/müller-privat.keep", b"")
    done = repo.check(hook)
    unseen = "müller" not in (done.stdout + done.stderr).lower()
    assert done.returncode == 1 and BLOCKED in done.stderr and unseen, done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_an_entry_for_a_literal_backslash_matches(repo: _Repo, hook: str) -> None:
    """Each line is matched as it is too, not only without backslashes."""
    repo.write_list(f"C:{BACKSLASH * 2}Users{BACKSLASH * 2}jane\n")
    repo.write("app/paths.py", f"HOME = r'C:{BACKSLASH}Users{BACKSLASH}jane'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert BLOCKED in done.stderr


@pytest.mark.parametrize("plus", [f"{BACKSLASH}+", "[+]"], ids=["backslash", "brackets"])
@pytest.mark.parametrize("hook", list(HOOKS))
def test_an_escaped_plus_matches(repo: _Repo, hook: str, plus: str) -> None:
    """The rule against a bare '+' leaves an escaped one, one in brackets and
    a quantifier after ']' alone."""
    repo.write_list(f"jane{plus}news[0-9]+@plus-mail{BACKSLASH}.example\n")
    repo.write("app/notes.py", "# jane+news42@plus-mail.example\n")
    done = repo.check(hook)
    assert _blocked(done), done.stderr


def _added_then_removed(repo: _Repo) -> None:
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    repo.settle()
    repo.write("app/notes.py", CLEAN)


def _removed_again_on_a_merged_side_branch(repo: _Repo) -> None:
    repo.git("checkout", "-q", "-b", "side")
    _added_then_removed(repo)
    repo.settle()
    repo.git("checkout", "-q", "-")
    repo.git("merge", "-q", "--no-ff", "--no-edit", "side")


def _merge_that_adds(rel: str, content: str | bytes) -> Callable[[_Repo], object]:
    """No commit on either branch has it: the merge commit adds it, as a
    conflict resolution can."""

    def merge(repo: _Repo) -> None:
        repo.git("checkout", "-q", "-b", "side")
        repo.write("docs/side.md", CLEAN)
        repo.settle()
        repo.git("checkout", "-q", "-")
        repo.git("merge", "-q", "--no-ff", "--no-commit", "side")
        repo.write(rel, content)

    return merge


def _an_unrelated_history(rel: str, content: str | bytes) -> Callable[[_Repo], object]:
    """The first push of a branch that shares no commit with origin/main: its
    first commit counts too."""

    def orphan(repo: _Repo) -> None:
        repo.git("update-ref", "refs/remotes/origin/main", repo.head)
        repo.git("checkout", "-q", "--orphan", "fresh")
        repo.write(rel, content)
        repo.pushed = ZERO

    return orphan


def _a_merged_signed_tag(repo: _Repo) -> None:
    """A merge of a signed tag keeps the tag's text, tagger included, in a
    header of the merge commit (mergetag), though the tag itself stays local."""
    repo.git("checkout", "-q", "-b", "side")
    repo.write("docs/side.md", CLEAN)
    side = repo.settle()
    tag = repo.root.parent / "tag.txt"
    tag.write_bytes(
        (
            f"object {side}\ntype commit\ntag v1\n"
            f"tagger Test <{PRIVATE_ADDRESS}> 1700000000 +0000\n\nRelease\n"
            "-----BEGIN PGP SIGNATURE-----\n\nc2lnbmF0dXJl\n-----END PGP SIGNATURE-----\n"
        ).encode()
    )
    repo.git("update-ref", "refs/tags/v1", repo.git("hash-object", "-t", "tag", "-w", str(tag)))
    repo.git("checkout", "-q", "-")
    repo.git("merge", "-q", "--no-ff", "-m", "Merge release", "v1")


_HISTORY: dict[str, Callable[[_Repo], object]] = {
    # The pushed tip no longer has it, but the commit before it does.
    "added-then-removed": _added_then_removed,
    # The merge brings no change at all, but a commit on the merged branch has it.
    "on-a-merged-side-branch": _removed_again_on_a_merged_side_branch,
    "added-by-the-merge-itself": _merge_that_adds("app/notes.py", f"# {PRIVATE_ADDRESS}\n"),
    # An empty file has no added line, only its name.
    "named-by-the-merge-itself": _merge_that_adds(f"docs/{PRIVATE_ADDRESS}.keep", b""),
    "in-an-unrelated-history": _an_unrelated_history("app/notes.py", f"# {PRIVATE_ADDRESS}\n"),
    "named-in-an-unrelated-history": _an_unrelated_history(f"docs/{PRIVATE_ADDRESS}.keep", b""),
    "a-merged-signed-tag": _a_merged_signed_tag,
    "author-email": lambda repo: repo.commit("change", email=PRIVATE_ADDRESS),
    "commit-message": lambda repo: repo.commit(f"Contact {PRIVATE_ADDRESS}"),
}


@pytest.mark.parametrize("case", list(_HISTORY))
def test_pre_push_checks_every_commit_and_its_metadata(repo: _Repo, case: str) -> None:
    repo.write_list(PRIVATE_PATTERN + "\n")
    _HISTORY[case](repo)
    done = repo.check("pre-push")
    assert _blocked(done), done.stderr


@pytest.mark.parametrize(
    ("setting", "case"),
    [
        ("log.diffMerges=off", "added-by-the-merge-itself"),
        ("log.diffMerges=off", "named-by-the-merge-itself"),
        ("log.showRoot=false", "in-an-unrelated-history"),
        ("log.showRoot=false", "named-in-an-unrelated-history"),
        # In UTF-7 an '@' turns into '+AEA-'.
        ("i18n.logOutputEncoding=UTF-7", "author-email"),
        ("i18n.logOutputEncoding=UTF-7", "commit-message"),
    ],
)
def test_the_users_log_settings_hide_nothing(repo: _Repo, setting: str, case: str) -> None:
    """git log follows these settings, which can hide what a merge commit or a
    first commit adds, or re-encode a commit, headers included, so the hook
    pins its own and reads commits as stored."""
    repo.git("config", *setting.split("="))
    repo.write_list(PRIVATE_PATTERN + "\n")
    _HISTORY[case](repo)
    done = repo.check("pre-push")
    assert _blocked(done), done.stderr


def _known_to(repo: _Repo, remote: str) -> None:
    """A commit authored with the private address, which ``remote`` already has."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    known = repo.commit("change", email=PRIVATE_ADDRESS)
    repo.git("update-ref", f"refs/remotes/{remote}/main", known)
    repo.write("app/notes.py", CLEAN)


def test_pre_push_skips_commits_the_remote_already_has(repo: _Repo) -> None:
    """They are public there anyway: rescanning them could only block the push."""
    _known_to(repo, "origin")
    done = repo.check("pre-push")
    assert done.returncode == 0, done.stderr


def test_a_copy_on_another_remote_is_no_reason_to_skip(repo: _Repo) -> None:
    """The push goes to origin, so a commit only another remote has still counts."""
    _known_to(repo, "backup")
    done = repo.check("pre-push")
    assert _blocked(done), done.stderr


def test_a_push_by_url_skips_what_origin_already_has(repo: _Repo) -> None:
    """git then passes the URL instead of a remote's name. origin is the public
    repository, so what it has is public anyway."""
    _known_to(repo, "origin")
    done = repo.check("pre-push", remote="https://example.invalid/repo.git")
    assert done.returncode == 0, done.stderr


def test_a_push_to_another_remote_skips_what_it_already_has(repo: _Repo) -> None:
    _known_to(repo, "backup")
    done = repo.check("pre-push", remote="backup")
    assert done.returncode == 0, done.stderr


def test_the_remotes_old_tip_marks_what_it_already_has(repo: _Repo) -> None:
    """Also without a remote-tracking ref for it: a push by URL, or refs not
    fetched yet."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.pushed = repo.commit("change", email=PRIVATE_ADDRESS)
    repo.write("app/notes.py", CLEAN)
    done = repo.check("pre-push", remote="https://example.invalid/repo.git")
    assert done.returncode == 0, done.stderr


def test_an_old_tip_the_clone_lacks_is_no_reason_to_skip(repo: _Repo) -> None:
    """Every commit not on origin counts then. (git log cannot take the unknown
    SHA, and the file checks after the private check stop on it.)"""
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    repo.pushed = "1" * 40
    done = repo.check("pre-push")
    assert done.returncode != 0, done.stderr
    assert BLOCKED in done.stderr


def test_pre_push_checks_the_first_push_of_a_new_branch(repo: _Repo) -> None:
    """The remote has no such branch yet (an all-zero SHA): the commits since
    the branch left origin/main count."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.git("update-ref", "refs/remotes/origin/main", repo.head)
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    repo.pushed = ZERO
    done = repo.check("pre-push")
    assert _blocked(done), done.stderr


def test_replace_refs_hide_nothing(repo: _Repo) -> None:
    """git replace works locally only: the push sends the original commit, so
    the hook must read that one, not its stand-in."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    parent = repo.pushed
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    leaky = repo.settle()
    stand_in = repo.git("commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", "change")
    repo.git("replace", leaky, stand_in)
    done = repo.check("pre-push", sha=leaky)
    assert _blocked(done), done.stderr


_REFS: dict[str, tuple[str, str, list[list[str]]]] = {
    # The name the remote gets, as in: git push origin main:<value>.
    "remote-ref-name": ("refs/heads/main", f"refs/heads/{PRIVATE_ADDRESS}", []),
    # An annotated tag's own text, which no commit holds.
    "tag-message": (
        "refs/tags/v1",
        "refs/tags/v1",
        [["tag", "-a", "v1", "-m", f"Contact {PRIVATE_ADDRESS}"]],
    ),
    "tagger": (
        "refs/tags/v1",
        "refs/tags/v1",
        [["-c", f"user.email={PRIVATE_ADDRESS}", "tag", "-a", "v1", "-m", "Release"]],
    ),
    # A tag of a tag: the push sends the inner one too.
    "inner-tag": (
        "refs/tags/v1",
        "refs/tags/v1",
        [
            ["tag", "-a", "inner", "-m", f"Contact {PRIVATE_ADDRESS}"],
            ["tag", "-a", "v1", "-m", "Release", "inner"],
        ],
    ),
}


@pytest.mark.parametrize("case", list(_REFS))
def test_pre_push_checks_ref_names_and_tags(repo: _Repo, case: str) -> None:
    """The first push of a ref whose commits are all clean."""
    ref, remote_ref, make_tags = _REFS[case]
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write("app/notes.py", CLEAN)
    repo.settle()
    for command in make_tags:
        repo.git(*command)
    sha = repo.git("rev-parse", ref) if make_tags else ""
    repo.pushed = ZERO
    done = repo.check("pre-push", ref=ref, sha=sha, remote_ref=remote_ref)
    assert _blocked(done), done.stderr


@pytest.mark.parametrize(
    ("target", "annotated"),
    [("tree", True), ("blob", True), ("tree", False)],
    ids=["tag-of-a-tree", "tag-of-a-blob", "ref-to-a-tree"],
)
def test_a_ref_to_a_tree_or_blob_blocks(repo: _Repo, target: str, annotated: bool) -> None:
    """git log reads commits only, so the check cannot read what such a ref
    holds: it blocks rather than pass it unread."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    leaky = repo.git("write-tree") if target == "tree" else repo.git("rev-parse", ":app/notes.py")
    repo.write("app/notes.py", CLEAN)  # no commit holds the value
    repo.settle()
    if annotated:
        repo.git("tag", "-a", "v1", "-m", "Release", leaky)
    else:
        repo.git("update-ref", "refs/tags/v1", leaky)
    repo.pushed = ZERO
    done = repo.check("pre-push", ref="refs/tags/v1", sha=repo.git("rev-parse", "refs/tags/v1"))
    assert done.returncode == 1, done.stderr
    assert "cannot read" in done.stderr


_SLIPS = {
    "windows-line-endings": f"# saved on Windows\r\n  {PRIVATE_PATTERN}  \r\n\r\n".encode(),
    "old-mac-line-endings": f"# saved on an old Mac\r{OTHER_PATTERN}\r{PRIVATE_PATTERN}\r".encode(),
    "byte-order-mark": codecs.BOM_UTF8 + (PRIVATE_PATTERN + "\n").encode(),
    "inline-comment": f"{PRIVATE_PATTERN}  # mine\n".encode(),
    # Notepad saves a file without one.
    "no-final-newline": PRIVATE_PATTERN.encode(),
}


@pytest.mark.parametrize("slip", list(_SLIPS))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_list_slips_still_block(repo: _Repo, hook: str, slip: str) -> None:
    repo.write_list(_SLIPS[slip])
    repo.write("app/notes.py", CLEAN)
    clean = repo.check(hook)
    assert clean.returncode == 0, clean.stderr
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    done = repo.check(hook)
    assert _blocked(done), done.stderr


_UNUSABLE = {
    "utf-16-with-bom": ((PRIVATE_PATTERN + "\n").encode("utf-16"), "is not UTF-8 text"),
    # Valid UTF-8 byte by byte (ASCII plus NUL), so only the NUL check sees it.
    "utf-16-without-bom": ((PRIVATE_PATTERN + "\n").encode("utf-16-le"), "is not UTF-8 text"),
    "windows-code-page": ("jöhn\n".encode("cp1252"), "is not UTF-8 text"),
    "invalid-regex": (b"(jane\n", "is unusable"),
    "matches-everything": (b"jane|\n", "is unusable"),
    "matches-almost-anything": (b".\n", "is unusable"),
    # Joined to the next entry, it would swallow the '|' between them.
    "entry-ending-in-a-backslash": (
        f"{PRIVATE_PATTERN}\njane{BACKSLASH}\nother\n".encode(),
        "is unusable",
    ),
    # A quantifier there: the entry would never match the address it spells.
    "bare-plus": (b"jane+news@plus-mail.example\n", "is unusable"),
    "bare-plus-without-final-newline": (b"jane+news@plus-mail.example", "is unusable"),
    "plus-before-the-at": (b"jane+@plus-mail.example\n", "is unusable"),
    "plus-after-an-underscore": (b"jane_+news@plus-mail.example\n", "is unusable"),
    # First, it has nothing to repeat, and greps differ on it.
    "leading-plus": (b"+1 555 0100\n", "is unusable"),
}


@pytest.mark.parametrize("case", list(_UNUSABLE))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_an_unusable_list_blocks_every_commit(repo: _Repo, hook: str, case: str) -> None:
    data, message = _UNUSABLE[case]
    repo.write_list(data)
    repo.write("app/notes.py", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert message in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_list_that_cannot_be_read_blocks_every_commit(repo: _Repo, hook: str) -> None:
    repo.list_path().mkdir(parents=True)
    repo.write("app/notes.py", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "cannot be read" in done.stderr


# A grep that fails on one kind of call, as a grep.exe on Windows once crashed,
# told apart by its first argument and argument count: the scan (-aEiq, -e,
# the patterns, a file), the filter for added lines (-a, the pattern, a file)
# or the rule against a bare '+' (-Eq, the rule). Every other call goes to the
# real grep, the next one on PATH.
_FAILING_GREP = """#!/bin/sh
case "$1 $#" in
$FAILING_CALL)
  exit 2
  ;;
esac
PATH=${PATH#*:}
exec grep "$@"
"""


@pytest.mark.parametrize(
    ("call", "message"),
    [("-aEiq 4", "could not run"), ("-a 3", "could not run"), ("-Eq 2", "is unusable")],
    ids=["scan", "added-lines-filter", "plus-rule"],
)
@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_grep_that_fails_blocks(repo: _Repo, hook: str, call: str, message: str) -> None:
    """Only the scan's "no match" passes, a filter that fails must not drop
    the lines it never wrote, and a rule that cannot run must not wave an
    entry through."""
    fake = repo.root.parent / "bin"
    fake.mkdir()
    (fake / "grep").write_bytes(_FAILING_GREP.encode())
    (fake / "grep").chmod(0o755)
    repo.env["PATH"] = f"{fake}{os.pathsep}{repo.env['PATH']}"
    repo.env["FAILING_CALL"] = call
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write("app/notes.py", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert message in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_a_git_step_that_fails_blocks(repo: _Repo, hook: str) -> None:
    """git diff and git log -p stop half-way on a blob they cannot read, and
    the scan must not pass on what they wrote before."""
    repo.write_list(PRIVATE_PATTERN + "\n")
    repo.write("app/notes.py", CLEAN)
    repo.settle()
    blob = repo.git("rev-parse", "HEAD:app/notes.py")
    loose = repo.root / ".git" / "objects" / blob[:2] / blob[2:]
    loose.chmod(0o644)
    loose.unlink()
    repo.write("app/notes.py", "print('bye')\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "could not run" in done.stderr


@pytest.mark.parametrize(
    "list_text", [None, "# comments only\n\n"], ids=["no-list", "comments-only"]
)
@pytest.mark.parametrize("hook", list(HOOKS))
def test_without_a_list_only_that_check_is_skipped(
    repo: _Repo, hook: str, list_text: str | None
) -> None:
    if list_text is not None:
        repo.write_list(list_text)
    repo.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    skipped = repo.check(hook)
    assert skipped.returncode == 0, skipped.stderr
    assert "no private-identifier list" in skipped.stderr
    # Every other check still runs: the public patterns block as before.
    repo.write("app/notes.py", f"# {_public_sample()}\n")
    blocked = repo.check(hook)
    assert blocked.returncode == 1, blocked.stderr
    assert "app/notes.py contains a personal identifier" in blocked.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_linked_worktrees_use_the_main_checkouts_list(repo: _Repo, hook: str) -> None:
    linked = repo.worktree("linked")
    repo.write_list(PRIVATE_PATTERN + "\n")
    linked.write("app/notes.py", f"# {PRIVATE_ADDRESS}\n")
    done = linked.check(hook)
    assert _blocked(done), done.stderr
