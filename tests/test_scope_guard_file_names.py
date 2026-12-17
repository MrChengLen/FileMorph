# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scope guard reads file names as git stores them.

git's plain list of changed files quotes an "unusual" name: in double quotes,
with C-style escapes, always for a tab, a line break, a double quote or a
backslash and, unless core.quotePath is off, for a byte beyond ASCII such as
an umlaut. No path rule matches that spelling, and no file has that name, so
the content checks found no lines to read. A loop over the list also split
names at spaces. Either way a file passed both hooks unchecked, and the
scope-guard workflow matched its path rules against the same quoted names.

Pinned here, for spaces, tabs, double quotes and umlauts in a name:

- both hooks and the workflow block a forbidden or internal path, also when
  the name is not UTF-8 (an umlaut in Latin-1);
- both hooks read every added line of such a file (the workflow's content
  check reads the whole diff at once), whatever the user's color, external
  diff and pathspec settings, read it through its text conversion and, where
  that fails, without it, and block only when git cannot show the changes at
  all;
- all three read an added line that is not UTF-8, also in a UTF-8 locale, and
  the lines of a file with a NUL byte, also of one git takes for binary
  (UTF-16 text, a NUL byte in its first 8,000 bytes, marked -diff), without
  the shell's warning about the byte, and an added line that starts with
  "++", which the diff shows as "+++", like the line that names the file;
- a clean file with such a name passes;
- a name with a line break, another control character, also one beyond ASCII
  such as U+009B, or a backslash blocks before any rule prints it, and the
  message lists it as git quotes it, also where core.quotePath is off;
- the workflow's list of changed files starts no line with a name, as the
  runner reads a log line that starts with "::" as a command;
- both hooks are executable in git, as git on Linux and macOS skips a hook
  that is not.

A moved file is new under its name, too. git lists it as a rename, which a
list of added, copied and modified files leaves out, so it passed unchecked.
Pinned: both hooks and the workflow apply the path rules to its new name and
block a line break in it; the hooks read all its lines, and the workflow the
lines it adds, or all of them when it comes from a path the content check
exempts; a clean one passes. A symlink that became a file, a change of type,
was left out the same way: pinned, the path rules in all three and the hooks
reading its lines.

The hooks run with ``sh`` and the workflow's steps with ``bash -e``, as on
GitHub's runners, in throwaway repositories (``tests/support/hook_repo.py``).
Files go straight into the index: Windows allows no tab or line break in a
file name on disk.
"""

from __future__ import annotations

import codecs
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.support.hook_repo import HOOKS, REPO, HookRepo, completed, require

WORKFLOW = REPO / ".github" / "workflows" / "scope-guard.yml"
CLEAN = "print('hello')\n"
BACKSLASH = chr(92)

ODD_NAMES = {
    "space": "my notes",
    "tab": "my\tnotes",
    "double-quote": 'my "notes"',
    "umlaut": "Übersicht",
}
# Names the guard refuses before any rule prints them. In a list of one name
# per line, a line feed would make two names of one; a carriage return, an
# escape sequence or another control character would rewrite the terminal or
# the log, also one beyond ASCII such as U+009B, which terminals may read as
# the start of an escape sequence; and Git for Windows reads a backslash as a
# slash, so the hooks there would read another file. A tab stays allowed.
REFUSED = {
    "line-feed": "my\nnotes",
    "carriage-return": "my\rnotes",
    "escape": "my\x1b[2Knotes",
    "bell": "my\anotes",
    "delete": "my\x7fnotes",
    "c1-control": "my\x9b2Knotes",
    "backslash": f"my{BACKSLASH}notes",
}
# How git's plain list escapes them, with core.quotePath on: a character
# beyond ASCII as the octal codes of its UTF-8 bytes.
ESCAPED = {
    "\n": "\\n",
    "\r": "\\r",
    "\x1b": "\\033",
    "\a": "\\a",
    "\x7f": "\\177",
    "\x9b": "\\302\\233",
    BACKSLASH: BACKSLASH * 2,
}
# A raw control character in a message, bar a tab and the line feeds that end
# its lines.
RAW_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# "Übersicht" in Latin-1, which is not UTF-8.
LATIN_1 = b"\xdcbersicht"

# A path rule: a path it blocks, how the hooks' message goes on after the
# path, and the workflow's step.
PATH_RULES = {
    "ops-only": ("runbooks/{}.md", "is ops-only", "Block ops-only files"),
    "internal": ("docs/{}-plan.md", "belongs in", "Block strategic / business-internal docs"),
}
CONTENT_STEP = "Block ops-content patterns"
# Files git takes for binary, and so shows no line of unless told to: UTF-16
# text, as Windows PowerShell 5.1 writes it with ">", a NUL byte in the first
# 8,000 bytes, and a file the change itself marks -diff.
BINARY_KINDS = ["utf-16", "nul-at-the-start", "marked-binary"]
# A file long enough for git to see it as moved after a line is added.
LINES = "".join(f"line {n}\n" for n in range(20))

# bash as macOS's sh runs it: in POSIX mode, with an echo that reads backslashes.
MACOS_SH = ("--posix", "-O", "xpg_echo")
# git config that changed the lines the hooks read: colors put an escape code
# before each added line, and an external diff tool prints a file its own way,
# without the '+' of an added line.
USER_CONFIGS = {"color": ("color.ui", "always"), "external-diff": ("diff.external", "cat")}
# Pathspec settings git refuses next to --literal-pathspecs.
PATHSPEC_SETTINGS = ["GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"]


def _ops_sample() -> str:
    """An ops name the hooks block, taken from the hook itself: spelled out in
    this file, it would trip the very checks that guard the file."""
    script = HOOKS["pre-commit"].read_text(encoding="utf-8")
    match = re.search(r"^OPS_PATTERNS='([^']+)'$", script, re.MULTILINE)
    assert match, "no OPS_PATTERNS= assignment"
    return next(part for part in match[1].split("|") if re.fullmatch(r"[A-Za-z0-9_ ]+", part))


def _quoted(name: str) -> str:
    """``name`` as git's plain list shows a name the guard refuses: in quotes,
    with C-style escapes."""
    return '"' + "".join(ESCAPED.get(char, char) for char in name) + '"'


def _latin_1_path(rule: str) -> bytes:
    return PATH_RULES[rule][0].encode().replace(b"{}", LATIN_1)


def _latin_1_ops_line() -> bytes:
    """A line saved in Latin-1, not UTF-8, with an ops name after its umlaut."""
    return f"# Server für {_ops_sample()}\n".encode("latin-1")


def _ops_file_with_a_nul_byte() -> bytes:
    """A file with a NUL byte that git still shows as text, as git looks for
    one in the first 8,000 bytes only, and an ops name after the byte. grep
    without -a printed none of its lines, and the shell warns about a NUL
    byte in what it is handed."""
    filler = b"# filler\n" * 1000
    return filler + b"DATA = '" + bytes(1) + b"'\n" + f"HOST = '{_ops_sample()}'\n".encode()


def _moved(repo: HookRepo, old: str, new: str, content: str = CLEAN, added: str = "") -> None:
    """Stage ``old`` moved to ``new``, as ``git mv`` does, plus the line
    ``added``, after a push that holds ``old``. git lists the move as a
    rename (diff.renames, on by default)."""
    repo.git("config", "diff.renames", "true")
    repo.stage(old, content)
    repo.pushed = repo.settle()
    repo.git("rm", "-q", "--cached", "--", old)
    repo.stage(new, content + added)


def _type_changed(repo: HookRepo, path: str, content: str) -> None:
    """Stage a file ``path`` where a symlink of that name was, after a push
    that holds the link: git lists it as changed in type (T), which a list of
    added, copied and modified files leaves out."""
    repo.stage(path, "target", mode="120000")
    repo.pushed = repo.settle()
    repo.stage(path, content)


def _stage_binary_ops_file(repo: HookRepo, kind: str) -> None:
    """Stage app/data.txt with an ops name, as a file git takes for binary."""
    line = f"HOST = '{_ops_sample()}'\n"
    if kind == "utf-16":
        content = codecs.BOM_UTF16_LE + line.encode("utf-16-le")
    elif kind == "nul-at-the-start":
        content = bytes(1) + line.encode()
    else:
        repo.write(".gitattributes", "*.txt -diff\n")
        content = line.encode()
    repo.stage("app/data.txt", content)


def _utf8_locale(repo: HookRepo) -> None:
    """Run in a UTF-8 locale, where grep's '.' matches no byte of a Latin-1
    umlaut and grep leaves out a line that holds one, so the checks must read
    byte by byte (LC_ALL=C)."""
    for name in ("LC_ALL", "LC_CTYPE"):
        repo.env.pop(name, None)
    repo.env["LANG"] = "C.UTF-8"


@pytest.fixture
def repo(tmp_path: Path) -> HookRepo:
    require("sh", "git")
    return HookRepo.create(tmp_path / "repo", shutil.which("sh") or "sh")


# ── The hooks ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("odd", list(ODD_NAMES))
@pytest.mark.parametrize("rule", list(PATH_RULES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_apply_path_rules_to_any_name(
    repo: HookRepo, hook: str, rule: str, odd: str
) -> None:
    template, message, _ = PATH_RULES[rule]
    path = template.format(ODD_NAMES[odd])
    repo.stage(path, CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert f"{path} {message}" in done.stderr


@pytest.mark.parametrize("rule", list(PATH_RULES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_apply_path_rules_to_a_name_that_is_not_utf8(
    repo: HookRepo, hook: str, rule: str
) -> None:
    path = _latin_1_path(rule)
    repo.stage(path, CLEAN)
    _utf8_locale(repo)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert f"{path.decode('utf-8', 'replace')} {PATH_RULES[rule][1]}" in done.stderr


@pytest.mark.parametrize("odd", list(ODD_NAMES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_the_added_lines_of_any_name(repo: HookRepo, hook: str, odd: str) -> None:
    path = f"app/{ODD_NAMES[odd]}.py"
    repo.stage(path, f"HOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert f"{path} contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("macos_sh", [False, True], ids=["sh", "macos-sh"])
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_lines_after_a_backslash_c(
    repo: HookRepo, hook: str, macos_sh: bool
) -> None:
    """The echo of dash (the sh of Debian and Ubuntu) and of macOS's sh ends
    its output at a backslash-c, so nothing after one got checked. bash
    stands in for macOS's sh, also where sh's echo leaves backslashes be."""
    if macos_sh:
        require("bash")
        repo.sh, repo.sh_args = shutil.which("bash") or "bash", MACOS_SH
    repo.stage("app/paths.py", f"HOME = r'C:{BACKSLASH}code'\nHOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/paths.py contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_an_added_line_that_starts_with_two_pluses(
    repo: HookRepo, hook: str
) -> None:
    """The diff shows it as "+++", like the line that names the file. Here an
    AsciiDoc passthrough."""
    repo.stage("docs/guide.adoc", f"++{_ops_sample()}++\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "docs/guide.adoc contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_an_added_line_that_is_not_utf8(repo: HookRepo, hook: str) -> None:
    repo.stage("app/settings.py", _latin_1_ops_line())
    _utf8_locale(repo)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/settings.py contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_the_lines_of_a_file_with_a_nul_byte(repo: HookRepo, hook: str) -> None:
    repo.stage("app/data.txt", _ops_file_with_a_nul_byte())
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/data.txt contains an ops-content pattern" in done.stderr
    assert "null byte" not in done.stderr


@pytest.mark.parametrize("kind", BINARY_KINDS)
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_a_file_git_takes_for_binary(repo: HookRepo, hook: str, kind: str) -> None:
    _stage_binary_ops_file(repo, kind)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/data.txt contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("config", list(USER_CONFIGS))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_the_added_lines_whatever_the_git_config(
    repo: HookRepo, hook: str, config: str
) -> None:
    repo.git("config", *USER_CONFIGS[config])
    repo.stage("app/settings.py", f"HOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/settings.py contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("setting", PATHSPEC_SETTINGS)
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_the_added_lines_whatever_the_pathspec_setting(
    repo: HookRepo, hook: str, setting: str
) -> None:
    repo.stage("app/settings.py", f"HOST = '{_ops_sample()}'\n")
    repo.env[setting] = "1"
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/settings.py contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_block_when_git_cannot_show_a_change(repo: HookRepo, hook: str) -> None:
    """A diff git cannot show, here as the file's old version is gone, leaves
    no added line to check."""
    repo.stage("app/settings.py", CLEAN)
    repo.pushed = repo.settle()
    old = repo.git("rev-parse", "HEAD:app/settings.py")
    loose = repo.root / ".git" / "objects" / old[:2] / old[2:]
    loose.chmod(stat.S_IWRITE)  # git writes objects read-only, which Windows enforces
    loose.unlink()
    repo.stage("app/settings.py", f"{CLEAN}VALUE = 1\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "git could not show the" in done.stderr


def _broken_text_conversion(repo: HookRepo) -> None:
    """Git for Windows converts PDF and Word files to text for a diff, but its
    converter knows an ending in lower or upper case only and fails on
    "Report.Pdf"."""
    info = repo.root / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("*.pdf diff=broken\n", encoding="utf-8", newline="\n")
    repo.git("config", "core.ignoreCase", "true")
    repo.git("config", "diff.broken.textconv", "false")


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_pass_a_clean_file_whose_text_conversion_fails(repo: HookRepo, hook: str) -> None:
    _broken_text_conversion(repo)
    repo.stage("docs/Report.Pdf", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("kind", ["text", "binary"])
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_a_file_whose_text_conversion_fails(
    repo: HookRepo, hook: str, kind: str
) -> None:
    """Also one git takes for binary, as it does most PDF files."""
    _broken_text_conversion(repo)
    line = f"HOST = '{_ops_sample()}'\n".encode()
    repo.stage("docs/Report.Pdf", bytes(1) + line if kind == "binary" else line)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "docs/Report.Pdf contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_a_file_through_its_text_conversion(repo: HookRepo, hook: str) -> None:
    """Git for Windows shows a Word file as text only through its converter,
    so the hooks read what the converter shows. This one decodes ROT13: the
    file holds the ops name only once converted."""
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    rot13 = letters[13:26] + letters[:13] + letters[39:] + letters[26:39]
    info = repo.root / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("*.doc diff=rot13\n", encoding="utf-8", newline="\n")
    repo.git("config", "diff.rot13.textconv", f"sed y/{letters}/{rot13}/")
    line = f"HOST = '{_ops_sample()}'\n"
    repo.stage("docs/notes.doc", line.translate(str.maketrans(letters, rot13)))
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "docs/notes.doc contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("odd", list(ODD_NAMES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_pass_a_clean_file_whatever_its_name(repo: HookRepo, hook: str, odd: str) -> None:
    repo.stage(f"docs/{ODD_NAMES[odd]}.md", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("refused", list(REFUSED))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_refuse_a_name_with_a_control_character_or_a_backslash(
    repo: HookRepo, hook: str, refused: str
) -> None:
    """Before any rule prints the name, as the one for internal docs would,
    and in quotes also where core.quotePath leaves the bytes beyond ASCII
    unquoted."""
    path = f"docs/{REFUSED[refused]}-plan.md"
    repo.git("config", "core.quotePath", "false")
    repo.stage(path, CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "contains a line break, another control character or a backslash" in done.stderr
    assert _quoted(path) in done.stderr
    assert not RAW_CONTROL.search(done.stderr), done.stderr


@pytest.mark.parametrize("rule", list(PATH_RULES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_apply_path_rules_to_a_moved_file(repo: HookRepo, hook: str, rule: str) -> None:
    template, message, _ = PATH_RULES[rule]
    path = template.format("notes")
    _moved(repo, "docs/notes.md", path)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert f"{path} {message}" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_block_a_file_moved_to_a_name_with_a_line_break(
    repo: HookRepo, hook: str
) -> None:
    path = f"docs/{REFUSED['line-feed']}.md"
    _moved(repo, "docs/notes.md", path)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "contains a line break" in done.stderr
    assert _quoted(path) in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_the_lines_added_to_a_moved_file(repo: HookRepo, hook: str) -> None:
    _moved(repo, "docs/notes.md", "docs/guide.md", LINES, f"HOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "docs/guide.md contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_a_file_moved_out_of_an_exempt_path(repo: HookRepo, hook: str) -> None:
    """The content checks exempt CHANGELOG.md, not the name it is moved to."""
    _moved(repo, "CHANGELOG.md", "docs/changes.md", f"HOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "docs/changes.md contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_pass_a_clean_moved_file(repo: HookRepo, hook: str) -> None:
    _moved(repo, "docs/notes.md", "docs/guide.md", LINES, "line 20\n")
    done = repo.check(hook)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("rule", list(PATH_RULES))
@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_apply_path_rules_to_a_symlink_that_became_a_file(
    repo: HookRepo, hook: str, rule: str
) -> None:
    template, message, _ = PATH_RULES[rule]
    path = template.format("notes")
    _type_changed(repo, path, CLEAN)
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert f"{path} {message}" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_read_a_symlink_that_became_a_file(repo: HookRepo, hook: str) -> None:
    _type_changed(repo, "app/settings.py", f"HOST = '{_ops_sample()}'\n")
    done = repo.check(hook)
    assert done.returncode == 1, done.stderr
    assert "app/settings.py contains an ops-content pattern" in done.stderr


@pytest.mark.parametrize("hook", list(HOOKS))
def test_the_hooks_pass_a_clean_symlink_that_became_a_file(repo: HookRepo, hook: str) -> None:
    _type_changed(repo, "app/settings.py", CLEAN)
    done = repo.check(hook)
    assert done.returncode == 0, done.stderr


def test_both_hooks_are_executable_in_git() -> None:
    """git on Linux and macOS skips a hook that is not executable, with only a
    hint, so the guard would not run there at all. A Windows checkout ignores
    the mode, so the index is what counts."""
    require("git")
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    listed = subprocess.run(
        ["git", "ls-files", "--stage", "--", *(f".githooks/{name}" for name in HOOKS)],
        cwd=REPO,
        env=env,
        capture_output=True,
        check=True,
        encoding="utf-8",
    ).stdout
    modes = {line.split("\t")[1]: line.split()[0] for line in listed.splitlines()}
    assert modes == {f".githooks/{name}": "100755" for name in HOOKS}, modes


# ── The workflow ─────────────────────────────────────────────────────────────


def _step_script(name: str) -> str:
    """The script of the scope-check job's step ``name``."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["scope-check"]["steps"]
    return next(step["run"] for step in steps if step.get("name") == name)


def _run_steps(repo: HookRepo, *names: str) -> list[subprocess.CompletedProcess[str]]:
    """Run the workflow's steps ``names`` on the commits since the last push
    (what is staged is committed first), as GitHub runs a step: bash -e on
    its script, with the range of the pull request filled in."""
    require("bash")
    base, head = repo.pushed, repo.settle()
    repo.pushed = head
    runner_temp = repo.root.parent / "runner-temp"
    runner_temp.mkdir(exist_ok=True)
    env = {**repo.env, "RUNNER_TEMP": runner_temp.as_posix()}
    results = []
    for name in names:
        script = (
            _step_script(name)
            .replace("${{ steps.range.outputs.BASE }}", base)
            .replace("${{ steps.range.outputs.HEAD }}", head)
        )
        assert "${{" not in script, f"{name}: an expression is left unfilled"
        path = repo.root.parent / "step.sh"
        path.write_bytes(script.encode("utf-8"))
        done = subprocess.run(
            [shutil.which("bash") or "bash", "-e", path.as_posix()],
            cwd=repo.root,
            env=env,
            capture_output=True,
        )
        results.append(completed(done))
    return results


def _listed_after_error(done: subprocess.CompletedProcess[str]) -> list[str]:
    """The lines a failed step prints after its ::error:: line."""
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::" in done.stdout, done.stdout
    return done.stdout.split("::error::", 1)[1].split("\n")[1:]


@pytest.mark.parametrize("odd", list(ODD_NAMES))
@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_applies_path_rules_to_any_name(repo: HookRepo, rule: str, odd: str) -> None:
    template, _, step = PATH_RULES[rule]
    path = template.format(ODD_NAMES[odd])
    repo.stage(path, CLEAN)
    [done] = _run_steps(repo, step)
    assert path in _listed_after_error(done)


@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_applies_path_rules_to_a_name_that_is_not_utf8(
    repo: HookRepo, rule: str
) -> None:
    path = _latin_1_path(rule)
    repo.stage(path, CLEAN)
    _utf8_locale(repo)
    [done] = _run_steps(repo, PATH_RULES[rule][2])
    assert path.decode("utf-8", "replace") in _listed_after_error(done)


@pytest.mark.parametrize("odd", list(ODD_NAMES))
def test_the_workflow_reads_the_added_lines_of_any_name(repo: HookRepo, odd: str) -> None:
    repo.stage(f"app/{ODD_NAMES[odd]}.py", f"HOST = '{_ops_sample()}'\n")
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


def test_the_workflow_reads_an_added_line_that_starts_with_two_pluses(repo: HookRepo) -> None:
    repo.stage("docs/guide.adoc", f"++{_ops_sample()}++\n")
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


def test_the_workflow_reads_an_added_line_that_is_not_utf8(repo: HookRepo) -> None:
    repo.stage("app/settings.py", _latin_1_ops_line())
    _utf8_locale(repo)
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


def test_the_workflow_reads_the_lines_of_a_file_with_a_nul_byte(repo: HookRepo) -> None:
    repo.stage("app/data.txt", _ops_file_with_a_nul_byte())
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout
    assert "null byte" not in done.stderr


@pytest.mark.parametrize("kind", BINARY_KINDS)
def test_the_workflow_reads_a_file_git_takes_for_binary(repo: HookRepo, kind: str) -> None:
    _stage_binary_ops_file(repo, kind)
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


@pytest.mark.parametrize("odd", list(ODD_NAMES))
def test_the_workflow_passes_a_clean_file_whatever_its_name(repo: HookRepo, odd: str) -> None:
    repo.stage(f"docs/{ODD_NAMES[odd]}.md", CLEAN)
    steps = [step for _, _, step in PATH_RULES.values()] + [CONTENT_STEP]
    for name, done in zip(steps, _run_steps(repo, *steps), strict=True):
        assert done.returncode == 0, f"{name}: {done.stdout}{done.stderr}"


@pytest.mark.parametrize("refused", list(REFUSED))
@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_refuses_a_name_with_a_control_character_or_a_backslash(
    repo: HookRepo, rule: str, refused: str
) -> None:
    """Before the log shows the name, as the list of changed files would, and
    in quotes also where core.quotePath leaves the bytes beyond ASCII
    unquoted."""
    path = f"docs/{REFUSED[refused]}-plan.md"
    repo.git("config", "core.quotePath", "false")
    repo.stage(path, CLEAN)
    [done] = _run_steps(repo, PATH_RULES[rule][2])
    assert "contains a line break, another control character or a backslash" in done.stdout
    assert _quoted(path) in _listed_after_error(done)
    assert not RAW_CONTROL.search(done.stdout + done.stderr), done.stdout


def test_the_workflow_starts_no_log_line_with_a_name(repo: HookRepo) -> None:
    """The runner reads a log line that starts with "::" as a command, such
    as one that hides a word in the rest of the log. A plain name stands in:
    Git for Windows takes a name with ":" second for a drive and keeps it out
    of the index."""
    repo.stage("docs/notes.md", CLEAN)
    [done] = _run_steps(repo, PATH_RULES["ops-only"][2])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "docs/notes.md" in done.stdout
    assert "\ndocs/notes.md" not in "\n" + done.stdout, done.stdout


@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_applies_path_rules_to_a_moved_file(repo: HookRepo, rule: str) -> None:
    template, _, step = PATH_RULES[rule]
    path = template.format("notes")
    _moved(repo, "docs/notes.md", path)
    [done] = _run_steps(repo, step)
    assert path in _listed_after_error(done)


@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_applies_path_rules_to_a_symlink_that_became_a_file(
    repo: HookRepo, rule: str
) -> None:
    template, _, step = PATH_RULES[rule]
    path = template.format("notes")
    _type_changed(repo, path, CLEAN)
    [done] = _run_steps(repo, step)
    assert path in _listed_after_error(done)


@pytest.mark.parametrize("rule", list(PATH_RULES))
def test_the_workflow_blocks_a_file_moved_to_a_name_with_a_line_break(
    repo: HookRepo, rule: str
) -> None:
    path = f"docs/{REFUSED['line-feed']}.md"
    _moved(repo, "docs/notes.md", path)
    [done] = _run_steps(repo, PATH_RULES[rule][2])
    assert "contains a line break" in done.stdout
    assert _quoted(path) in _listed_after_error(done)


def test_the_workflow_reads_the_lines_added_to_a_moved_file(repo: HookRepo) -> None:
    _moved(repo, "docs/notes.md", "docs/guide.md", LINES, f"HOST = '{_ops_sample()}'\n")
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


def test_the_workflow_reads_a_file_moved_out_of_an_exempt_path(repo: HookRepo) -> None:
    _moved(repo, "CHANGELOG.md", "docs/changes.md", f"HOST = '{_ops_sample()}'\n")
    [done] = _run_steps(repo, CONTENT_STEP)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "::error::Forbidden ops-content" in done.stdout


def test_the_workflow_passes_a_clean_moved_file(repo: HookRepo) -> None:
    _moved(repo, "docs/notes.md", "docs/guide.md", LINES, "line 20\n")
    steps = [step for _, _, step in PATH_RULES.values()] + [CONTENT_STEP]
    for name, done in zip(steps, _run_steps(repo, *steps), strict=True):
        assert done.returncode == 0, f"{name}: {done.stdout}{done.stderr}"
