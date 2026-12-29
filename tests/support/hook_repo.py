# SPDX-License-Identifier: AGPL-3.0-or-later
"""Throwaway repositories to run the scope-guard hooks in.

The hooks run with ``sh``, as git runs them, in a repository whose git config
is isolated from the user's. Used by the tests of the private-identifier
check, of how the hooks read file names and of how pre-commit finds the
interpreter for its script checks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOKS = {name: REPO / ".githooks" / name for name in ("pre-commit", "pre-push")}
LIST_NAME = "scope-guard-private-patterns"


def require(*tools: str) -> None:
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail(f"missing {', '.join(missing)}, which GitHub's runners have")
        pytest.skip(f"needs {', '.join(missing)}")


def completed(done: subprocess.CompletedProcess[bytes]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        done.args,
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


class HookRepo:
    """A throwaway repository to run a hook in, isolated from the user's git config."""

    def __init__(self, root: Path, sh: str, env: dict[str, str]) -> None:
        self.root = root
        self.sh = sh
        self.sh_args: tuple[str, ...] = ()  # options for the shell, before the hook
        self.env = env
        self.head = ""
        self.pushed = ""  # what the remote has; pre-push checks the commits after it

    @classmethod
    def create(cls, root: Path, sh: str) -> HookRepo:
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

    def worktree(self, name: str) -> HookRepo:
        """A linked worktree of this repository, on a new branch."""
        root = self.root.parent / name
        self.git("worktree", "add", "-q", "-b", name, str(root))
        linked = HookRepo(root, self.sh, self.env)
        linked.sh_args = self.sh_args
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

    def stage(self, rel: str | bytes, content: str | bytes, mode: str = "100644") -> None:
        """Stage ``rel`` straight into the index, as it is: Windows allows no
        tab or line break in a file name on disk, git does (core.protectNTFS
        off, which Git for Windows turns on). Bytes give a name that is not
        UTF-8; ``mode`` 120000 gives a symlink to ``content``."""
        data = content.encode("utf-8") if isinstance(content, str) else content
        name = rel.encode("utf-8") if isinstance(rel, str) else rel
        blob = self._git_input(data, "hash-object", "-w", "--stdin").strip()
        entry = mode.encode("ascii") + b" " + blob + b"\t" + name + bytes(1)
        self._git_input(
            entry, "-c", "core.protectNTFS=false", "update-index", "--add", "-z", "--index-info"
        )

    def _git_input(self, data: bytes, *args: str) -> bytes:
        """git with ``data`` on stdin, as bytes: a text-mode pipe on Windows
        turns a line feed into CR LF."""
        return subprocess.run(
            ["git", "-c", "core.longpaths=true", *args],
            cwd=self.root,
            env=self.env,
            input=data,
            capture_output=True,
            check=True,
        ).stdout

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
            [self.sh, *self.sh_args, HOOKS[hook].as_posix(), *args],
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
        return completed(done)
