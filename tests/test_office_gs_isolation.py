# SPDX-License-Identifier: AGPL-3.0-or-later
"""The office-image DOCX→PDF path runs LibreOffice without reaching Ghostscript.

On the ``filemorph:office`` image, a complex DOCX is rendered by a LibreOffice
(``soffice``) subprocess. That subprocess is run with a reduced environment as
defense-in-depth: application secrets are dropped from it, and a Ghostscript
stub is prepended to its ``PATH`` so it cannot start the real ``gs``.
FileMorph's own PDF/A path resolves Ghostscript in the app process and must
keep working, with the app's secrets dropped from that gs as well and, on
Linux, its memory, CPU time, file size and temporary files capped; the
pure-Python (mammoth) path is unaffected.

These tests fake ``shutil.which`` and the calls that start ``soffice``/``gs``
(``_run_soffice``, ``subprocess.run``) so the wiring is asserted on any
platform, with no real ``soffice`` or ``gs`` installed. The real office
image is exercised end-to-end in ``.github/workflows/docker-pr.yml``.
"""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path

import pytest

from app.converters import _ghostscript, document
from app.converters._limited_exec import FOLDER_FULL, PARENT_PID_ENV
from app.core.config import settings


def test_gs_binary_names_are_a_single_source_of_truth():
    # document.py neutralises exactly the names _ghostscript.py would find —
    # the same object, so the two cannot drift apart.
    assert document._GS_BINARY_NAMES is _ghostscript._GS_BINARY_NAMES
    assert "gs" in document._GS_BINARY_NAMES


def test_is_secret_env_name_flags_app_secrets_not_libreoffice_vars():
    for name in (
        "JWT_SECRET",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "SMTP_PASSWORD",
        "SMTP_USERNAME",
        "DATABASE_URL",
        "ANTHROPIC_API_KEY",  # a future AI-provider key — caught by the KEY substring
        "jwt_secret",  # case-insensitive
    ):
        assert document._is_secret_env_name(name), name
    # None of LibreOffice's / fontconfig's own vars contain a secret fragment.
    for name in (
        "HOME",
        "LANG",
        "LC_ALL",
        "PATH",
        "TMPDIR",
        "XDG_RUNTIME_DIR",
        "FONTCONFIG_PATH",
        "USER",
    ):
        assert not document._is_secret_env_name(name), name


def test_denial_shims_are_written_for_every_gs_name(tmp_path):
    shim_dir = tmp_path / ".nogs"
    document._write_ghostscript_denial_shims(shim_dir)
    for name in document._GS_BINARY_NAMES:
        shim = shim_dir / name
        assert shim.is_file(), name
        assert shim.read_text() == "#!/bin/sh\nexit 127\n"
        if os.name == "posix":
            assert shim.stat().st_mode & stat.S_IXUSR, f"{name} not executable"


def test_child_env_prepends_shims_and_drops_secrets(monkeypatch, tmp_path):
    shim_dir = tmp_path / ".nogs"
    real_gs_dir = str(tmp_path / "usr-bin")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "venv"), real_gs_dir]))
    monkeypatch.setenv("JWT_SECRET", "super-secret-value")
    monkeypatch.setenv("HOME", "/home/appuser")

    document._write_ghostscript_denial_shims(shim_dir)
    scratch_dir = tmp_path / "tmp"
    env = document._soffice_child_env(shim_dir, scratch_dir)

    # LibreOffice's own temporary files go into the given dir, not /tmp.
    assert {env[name] for name in ("TMPDIR", "TEMP", "TMP")} == {str(scratch_dir)}
    # Shim dir is first on PATH; the real /usr/bin is still present after it.
    entries = env["PATH"].split(os.pathsep)
    assert entries[0] == str(shim_dir)
    assert real_gs_dir in entries  # /usr/bin kept — only gs is shadowed
    # Secrets dropped, non-secrets kept.
    assert "JWT_SECRET" not in env
    assert env.get("HOME") == "/home/appuser"
    # The app process environment is untouched.
    assert os.environ["JWT_SECRET"] == "super-secret-value"


def test_convert_via_libreoffice_runs_soffice_with_hardened_env(monkeypatch, tmp_path):
    """The routing guard the hardening turns on: ``soffice`` is invoked with a
    Ghostscript stub ahead of any real gs, app secrets stripped, and
    documented flags."""
    real_gs_dir = str(tmp_path / "usr-bin")
    fake_soffice = str(tmp_path / "soffice")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "venv"), real_gs_dir]))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_do_not_leak")

    def fake_which(cmd, path=None):
        if cmd == "soffice" and path is None:
            return fake_soffice
        return None

    monkeypatch.setattr(document.shutil, "which", fake_which)

    calls = {}

    def fake_run(argv, **kwargs):
        calls["argv"] = argv
        calls["kwargs"] = kwargs
        # The gs stub must exist on the child PATH at invocation time, ahead of
        # the real gs dir, so a child looking up gs by name hits the stub.
        shim_first = kwargs["env"]["PATH"].split(os.pathsep)[0]
        assert (Path(shim_first) / "gs").is_file(), "gs stub missing at call time"
        # Its temporary files go into a dir that exists, inside the staging
        # dir, so they leave with it.
        scratch = Path(kwargs["env"]["TMPDIR"])
        assert scratch.is_dir(), "scratch dir missing at call time"
        assert scratch.parent == out.parent / f".soffice_{out.stem}"
        outdir = Path(argv[argv.index("--outdir") + 1])
        (outdir / f"{Path(argv[-1]).stem}.pdf").write_bytes(b"%PDF-1.7\n")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(document, "_run_soffice", fake_run)

    src = tmp_path / "in.docx"
    src.write_bytes(b"PK\x03\x04")  # the fake runner never reads it
    out = tmp_path / "out.pdf"

    document._convert_via_libreoffice(src, out, timeout_s=42)

    assert out.read_bytes().startswith(b"%PDF")

    argv = calls["argv"]
    assert argv[0] == fake_soffice
    assert "--headless" in argv
    assert "pdf:writer_pdf_Export" in argv

    kwargs = calls["kwargs"]
    assert kwargs["timeout"] == 42

    env = kwargs["env"]
    assert "STRIPE_SECRET_KEY" not in env  # secret stripped from the child
    assert real_gs_dir in env["PATH"].split(os.pathsep)  # /usr/bin kept intact
    # The staging dir (shims included) is cleaned up after the call.
    assert not (out.parent / f".soffice_{out.stem}").exists()
    # The app process keeps its secret and PATH.
    assert os.environ["STRIPE_SECRET_KEY"] == "sk_live_do_not_leak"


def test_run_soffice_hands_over_the_env_and_returns_like_subprocess_run():
    """``_run_soffice`` starts the program with exactly the env it is given and
    returns its status and captured output (soffice's stderr can quote the
    document) the way ``subprocess.run(capture_output=True)`` would."""
    code = "import os, sys; sys.stdout.write(os.environ['FM_PROBE']); sys.stderr.write('e'); sys.exit(3)"
    env = {**os.environ, "FM_PROBE": "env reached the child"}
    result = document._run_soffice([sys.executable, "-c", code], timeout=30, env=env)
    assert (result.returncode, result.stdout, result.stderr) == (3, b"env reached the child", b"e")


def test_the_pdfa_rerender_runs_ghostscript_without_secrets(monkeypatch, tmp_path):
    """FileMorph's own Ghostscript call gets the app's environment without its
    secrets too, with ``PATH`` as it is: no stub there, it runs the real gs."""
    monkeypatch.setenv("JWT_SECRET", "not-for-the-child")
    monkeypatch.setenv("DATABASE_URL", "postgresql://not-for-the-child")
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(_ghostscript.subprocess, "run", fake_run)
    _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")

    assert "JWT_SECRET" not in seen["env"]
    assert "DATABASE_URL" not in seen["env"]
    assert seen["env"]["PATH"] == os.environ["PATH"]
    assert os.environ["JWT_SECRET"] == "not-for-the-child"  # the app keeps it


def test_the_pdfa_rerender_keeps_ghostscript_scratch_files_in_its_temp_dir(monkeypatch, tmp_path):
    """Ghostscript's own temporary files go into the dir that holds its
    PDF/A prefix — removed after the run, swept with the ``fm_*`` dirs if the
    process dies — not into the system temp dir."""
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["env"] = kwargs["env"]
        seen["scratch_existed"] = Path(kwargs["env"]["TMPDIR"]).is_dir()
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(_ghostscript.subprocess, "run", fake_run)
    _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")

    prefix_dir = next(Path(arg).parent for arg in seen["argv"] if arg.endswith("PDFA_def.ps"))
    assert prefix_dir.name.startswith("fm_")
    assert {seen["env"][name] for name in ("TMPDIR", "TEMP", "TMP")} == {str(prefix_dir)}
    assert seen["scratch_existed"]
    assert not prefix_dir.exists()


def _fake_gs_run(
    seen: dict[str, object], returncode: int = 0
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, returncode, stdout=None, stderr=b"")

    return fake_run


def test_on_linux_the_pdfa_rerender_starts_ghostscript_with_its_limits(monkeypatch, tmp_path):
    """On Linux gs starts through ``_limited_exec.py``: its temporary files, its
    address space and each file it writes capped, 5 s more CPU time than its
    time limit, and it ends with the app process."""
    monkeypatch.setattr(_ghostscript.sys, "platform", "linux")
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    seen: dict = {}
    monkeypatch.setattr(_ghostscript.subprocess, "run", _fake_gs_run(seen))
    _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")

    assert seen["argv"][:12] == [
        *(sys.executable, "-I", "-S", str(_ghostscript._LIMITED_EXEC)),
        *("--watch", seen["env"]["TMPDIR"]),
        *(str(_ghostscript._TEMP_LIMIT_BYTES), str(_ghostscript._TEMP_LIMIT_FILES)),
        # memory, the 60 s time limit's CPU time and 5 s more, file size
        *(str(_ghostscript._MEMORY_LIMIT_BYTES), "65", str(_ghostscript._FILE_LIMIT_BYTES)),
        "/usr/bin/gs",
    ]
    assert seen["timeout"] == 60
    assert seen["env"][PARENT_PID_ENV] == str(os.getpid())


@pytest.mark.parametrize(
    ("debug", "stderr"), [(False, subprocess.DEVNULL), (True, subprocess.PIPE)]
)
def test_ghostscript_reads_no_stdin_and_its_error_messages_stay_out_of_memory(
    monkeypatch, tmp_path, debug, stderr
):
    """gs's error messages grow with the PDF: only a debugging instance
    (APP_DEBUG) reads them, to put them into the error
    (``tests/test_log_privacy.py``)."""
    monkeypatch.setattr(settings, "app_debug", debug)
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    seen: dict = {}
    monkeypatch.setattr(_ghostscript.subprocess, "run", _fake_gs_run(seen))
    _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")
    assert (seen["stdin"], seen["stderr"]) == (subprocess.DEVNULL, stderr)


def _run_instead_of_ghostscript(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """Let the re-render start a Python process with ``code``, not gs."""
    real_run = subprocess.run

    def run(_argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return real_run([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    monkeypatch.setattr(_ghostscript.subprocess, "run", run)


@pytest.mark.parametrize(
    ("notes", "missing"),
    [
        ("Processing pages 1 through 1.\nPage 1", None),
        ("   No pages will be processed (FirstPage > LastPage).", "No pages will be processed"),
        ("   **** Error: Couldn't get page info.", "Couldn't get page info"),
        ("   **** Error: Page drawing error occurred.", "Page drawing error occurred"),
        ("recoverable image error", "recoverable image error"),
    ],
)
def test_the_rerender_says_what_ghostscript_left_out(monkeypatch, tmp_path, notes, missing):
    """gs exits 0 although pages, the rest of a page or an image are missing
    from its result, and says so among its notes. Those can quote the PDF, so
    only the fixed words of the message leave the function, for the log."""
    _run_instead_of_ghostscript(monkeypatch, f"print({notes!r})")
    result = _ghostscript.rerender_to_pdfa(
        tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc"
    )
    assert result == missing


def test_long_ghostscript_notes_are_searched_in_chunks(monkeypatch, tmp_path):
    """gs prints lines per page and per font, so its notes grow with the PDF.
    Here they are 20 MiB, with the message across the border of two chunks:
    it is found, gs doesn't wait on a full pipe after it, and the app holds
    one chunk at a time."""
    message = "Page drawing error occurred"
    before = _ghostscript._STDOUT_CHUNK_BYTES - len(message) + 1  # all but its last byte
    code = (
        "import sys\n"
        f"sys.stdout.write('x' * {before} + {message!r})\n"
        "for _ in range(20): sys.stdout.write('x' * 2**20)"
    )
    _run_instead_of_ghostscript(monkeypatch, code)
    tracemalloc.start()
    try:
        result = _ghostscript.rerender_to_pdfa(
            tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc"
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result == message
    assert peak < 2**20


def test_a_ghostscript_stopped_at_its_time_limit_leaves_no_reader_waiting(monkeypatch, tmp_path):
    """The app reads gs's notes to their end: stopping gs has to bring it, or
    the request would hang."""
    _run_instead_of_ghostscript(
        monkeypatch, "import time; print('Page 1', flush=True); time.sleep(60)"
    )
    start = time.monotonic()
    with pytest.raises(_ghostscript.GhostscriptError, match="timed out after 1s"):
        _ghostscript.rerender_to_pdfa(
            tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc", timeout=1
        )
    assert time.monotonic() - start < 30


def test_elsewhere_the_pdfa_rerender_starts_ghostscript_directly(monkeypatch, tmp_path):
    monkeypatch.setattr(_ghostscript.sys, "platform", "win32")
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "gswin64c")
    seen: dict = {}
    monkeypatch.setattr(_ghostscript.subprocess, "run", _fake_gs_run(seen))
    _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")
    assert seen["argv"][0] == "gswin64c"


@pytest.mark.parametrize(
    ("returncode", "ending"),
    [
        (1, "exit 1"),
        (FOLDER_FULL, "stopped at the limit on its temporary files"),
        (-signal.SIGTERM, "stopped by SIGTERM"),
        (-200, "stopped by signal 200"),  # no signal of that number
    ],
)
def test_the_rerender_error_says_how_ghostscript_ended(monkeypatch, tmp_path, returncode, ending):
    """The reason PDF/A falls back to its markup-only path, as its log shows
    it: gs's exit status or the signal that stopped it (on Linux SIGXFSZ at
    its file size limit, SIGKILL at its CPU time limit)."""
    monkeypatch.setattr(settings, "app_debug", False)
    monkeypatch.setattr(_ghostscript, "_GS_BINARY", "/usr/bin/gs")
    monkeypatch.setattr(_ghostscript.subprocess, "run", _fake_gs_run({}, returncode))
    with pytest.raises(_ghostscript.GhostscriptError) as excinfo:
        _ghostscript.rerender_to_pdfa(tmp_path / "in.pdf", tmp_path / "out.pdf", icc_bytes=b"icc")
    assert str(excinfo.value) == f"ghostscript {ending}"


def test_building_child_env_does_not_mutate_the_process_and_stub_is_discoverable(tmp_path):
    """Building the child env leaves ``os.environ`` untouched (so FileMorph's
    own in-process gs lookup is unaffected), and on POSIX the stub resolves as
    ``gs`` — i.e. a child with the shim dir first on PATH would hit it."""
    before = dict(os.environ)
    shim_dir = tmp_path / ".nogs"
    document._write_ghostscript_denial_shims(shim_dir)
    document._soffice_child_env(shim_dir, tmp_path / "tmp")
    assert dict(os.environ) == before
    if os.name == "posix":
        assert shutil.which("gs", path=str(shim_dir)) == str(shim_dir / "gs")
