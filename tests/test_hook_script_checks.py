# SPDX-License-Identifier: AGPL-3.0-or-later
"""pre-commit finds an interpreter for its two script checks.

The template-class check and the scope review are Python scripts. pre-commit
runs them with ``python`` from the PATH and, where there is none, with the
interpreter of the virtual environment in the main working tree: a linked
worktree usually has no ``.venv`` of its own. It asks git where that tree is.
A path written into the hook holds on one machine only, and there only until
the folder moves: after that, both checks were skipped without a word.

Pinned here, from a linked worktree of a throwaway repository
(``tests/support/hook_repo.py``) whose main working tree has a space in its
path:

- ``python`` on the PATH comes first;
- without one, both checks run with the main working tree's interpreter;
- a template-class check that fails blocks the commit, a scope review that
  fails does not;
- without any interpreter, the commit passes.

The interpreters are stand-ins, shell scripts that note the script they are
handed, so the checks themselves do not run here.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.support.hook_repo import HookRepo, require

# A space in it: the hook has to quote the path it builds.
MAIN_TREE = "main tree"
TEMPLATE = "app/templates/page.html"
CLASS_CHECK = "scripts/check_template_classes.py"
SCOPE_REVIEW = "scripts/scope_review.py"
# Notes the script it is handed, and fails once a file ".fail" lies next to it.
STAND_IN = '#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$0.calls"\n[ ! -e "$0.fail" ]\n'


def _venv_python(tmp_path: Path) -> Path:
    """Where pre-commit looks for the main working tree's interpreter."""
    return tmp_path / MAIN_TREE / ".venv" / "Scripts" / "python.exe"


def _stand_in(interpreter: Path) -> Path:
    """Put a stand-in interpreter at ``interpreter``."""
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(STAND_IN.encode())
    interpreter.chmod(0o755)
    return interpreter


def _calls(interpreter: Path) -> list[str]:
    """The scripts the stand-in at ``interpreter`` was handed, in order."""
    noted = interpreter.with_name(f"{interpreter.name}.calls")
    return noted.read_text(encoding="utf-8").split() if noted.exists() else []


def _path_without_python(tmp_path: Path) -> str:
    """The PATH with no ``python`` on it. A directory that holds one is
    replaced by links to everything else in it; on Windows, where a link needs
    a privilege, it is left out: git and its shell tools have directories of
    their own there."""
    kept: list[str] = []
    for number, entry in enumerate(filter(None, os.environ["PATH"].split(os.pathsep))):
        if shutil.which("python", path=entry) is None:
            kept.append(entry)
        elif os.name != "nt":
            links = tmp_path / f"path-{number}"
            links.mkdir()
            for tool in Path(entry).iterdir():
                if tool.name != "python":
                    (links / tool.name).symlink_to(tool)
            kept.append(str(links))
    return os.pathsep.join(kept)


@pytest.fixture
def linked(tmp_path: Path) -> HookRepo:
    """A linked worktree of a repository whose main working tree holds a
    stand-in interpreter, with no ``python`` on the PATH."""
    require("sh", "git")
    repo = HookRepo.create(tmp_path / MAIN_TREE, shutil.which("sh") or "sh")
    _stand_in(_venv_python(tmp_path))
    worktree = repo.worktree("linked")
    path = _path_without_python(tmp_path)
    assert shutil.which("python", path=path) is None, "python is still on the PATH"
    worktree.env = {**worktree.env, "PATH": path}
    return worktree


def test_python_on_the_path_comes_first(tmp_path: Path, linked: HookRepo) -> None:
    on_path = _stand_in(tmp_path / "bin" / "python")
    linked.env["PATH"] = os.pathsep.join([str(on_path.parent), linked.env["PATH"]])
    linked.write(TEMPLATE, "<p>hello</p>\n")
    done = linked.check("pre-commit")
    assert done.returncode == 0, done.stderr
    assert _calls(on_path) == [CLASS_CHECK, SCOPE_REVIEW]
    assert _calls(_venv_python(tmp_path)) == []


def test_pre_commit_runs_its_script_checks_with_the_main_trees_interpreter(
    tmp_path: Path, linked: HookRepo
) -> None:
    linked.write(TEMPLATE, "<p>hello</p>\n")
    done = linked.check("pre-commit")
    assert done.returncode == 0, done.stderr
    assert _calls(_venv_python(tmp_path)) == [CLASS_CHECK, SCOPE_REVIEW]


@pytest.mark.parametrize(
    ("staged", "check", "blocks"),
    [(TEMPLATE, CLASS_CHECK, True), ("app/notes.html", SCOPE_REVIEW, False)],
)
def test_only_a_failing_class_check_blocks_the_commit(
    tmp_path: Path, linked: HookRepo, staged: str, check: str, blocks: bool
) -> None:
    interpreter = _venv_python(tmp_path)
    interpreter.with_name(f"{interpreter.name}.fail").touch()
    linked.write(staged, "<p>hello</p>\n")
    done = linked.check("pre-commit")
    assert (done.returncode != 0) == blocks, done.stderr
    assert _calls(interpreter) == [check]


def test_without_an_interpreter_the_commit_passes(tmp_path: Path, linked: HookRepo) -> None:
    _venv_python(tmp_path).unlink()
    linked.write(TEMPLATE, "<p>hello</p>\n")
    done = linked.check("pre-commit")
    assert done.returncode == 0, done.stderr
