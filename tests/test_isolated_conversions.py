# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolated conversions (``app/converters/_isolated.py``).

The table conversions run in a child process with memory and time limits,
and the child reports its result or error on stdout. PDF compression uses the
same child; its route tests are in ``tests/test_pdf_compress.py`` and, with a
stand-in child, ``tests/test_pdf_error_messages.py``. So do extracting and
splitting pages and PDF → PDF (``tests/test_pdf_split.py``), and inserting
pages (``tests/test_pdf_insert.py``).
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import tracemalloc
import types
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

import pytest

from app.converters import _isolated
from app.converters.base import (
    EncryptedPdfError,
    InvalidInputError,
    OutputTooLargeError,
    UnsupportedPdfEncryptionError,
)
from app.converters.pdf_pages import PdfPageExtractConverter
from app.converters.spreadsheet import (
    CsvToJsonConverter,
    CsvToXlsxConverter,
    JsonToCsvConverter,
)

_TOO_LARGE = "Too large; split it."


def _step_limits(
    monkeypatch, step: str, *, memory: int | None = None, seconds=None, file_bytes=None
):
    module, function, old_memory, old_seconds, old_file_bytes = _isolated._STEPS[step]
    limits = (
        module,
        function,
        memory or old_memory,
        seconds or old_seconds,
        file_bytes or old_file_bytes,
    )
    monkeypatch.setitem(_isolated._STEPS, step, limits)


# ── A real child ─────────────────────────────────────────────────────────────


def test_an_isolated_converter_converts_in_a_child(tmp_path):
    src, out = tmp_path / "in.csv", tmp_path / "out.json"
    src.write_text("a,b\n1,2\n", encoding="utf-8")
    assert CsvToJsonConverter().run(src, out) == out
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a": "1", "b": "2"}]


def test_the_childs_errors_come_back(tmp_path):
    src = tmp_path / "in.csv"
    src.write_text("a\n" + "x\n" * 1000, encoding="utf-8")
    with pytest.raises(OutputTooLargeError):
        CsvToJsonConverter().run(src, tmp_path / "out.json", max_output_bytes=100)
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(InvalidInputError, match="non-empty array of objects"):
        JsonToCsvConverter().run(bad, tmp_path / "out.csv")


def test_a_child_over_its_time_is_stopped(tmp_path, monkeypatch):
    _step_limits(monkeypatch, "convert", seconds=0.01)
    src = tmp_path / "in.csv"
    src.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(_isolated.TooComplexError, match="too large or complex to convert"):
        CsvToJsonConverter().run(src, tmp_path / "out.json")


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
@pytest.mark.parametrize(
    "converter",
    [CsvToXlsxConverter, CsvToJsonConverter],  # the sheet written by lxml, the JSON by Python
)
def test_a_file_past_its_size_limit_ends_the_child(tmp_path, monkeypatch, caplog, converter):
    if converter is CsvToXlsxConverter:
        from openpyxl.xml import LXML

        assert LXML  # openpyxl writes the sheet through lxml, not Python's files
    _step_limits(monkeypatch, "convert", file_bytes=2 * 1024 * 1024)
    src = tmp_path / "in.csv"
    src.write_text("a,b,c\n" + "1234567890,abcdefghij,klmnopqrst\n" * 100_000, encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="app.converters._isolated"):
        with pytest.raises(_isolated.TooComplexError, match="too large or complex to convert"):
            converter().run(src, tmp_path / "out")
    assert f"(status {-signal.SIGXFSZ})" in caplog.text


def test_the_convert_route_names_the_next_step_past_the_limits(client, auth_headers, monkeypatch):
    _step_limits(monkeypatch, "convert", seconds=0.01)
    res = client.post(
        "/api/v1/convert",
        headers=auth_headers,
        files={"file": ("t.csv", b"a,b\n1,2\n", "text/csv")},
        data={"target_format": "json"},
    )
    assert res.status_code == 400
    assert res.headers["X-FileMorph-Error-Code"] == "file_too_complex"
    assert "Split it into smaller files" in res.json()["detail"]


def test_only_isolated_converters_run_in_the_child(tmp_path):
    with pytest.raises(ValueError, match="doesn't run isolated"):
        _isolated._convert(
            "app.converters.document:MarkdownToHtmlConverter",
            tmp_path / "in.md",
            tmp_path / "out.html",
        )


@pytest.mark.parametrize("step", sorted(_isolated._STEPS))
def test_every_step_names_a_function_the_child_can_run(step):
    module, function, *_ = _isolated._STEPS[step]
    assert callable(getattr(importlib.import_module(module), function))


def test_pdf_to_pdf_converts_in_a_child_with_the_limits_of_pdf_extract(tmp_path, monkeypatch):
    """/convert's PDF → PDF copies every page, as /pdf/extract does: the same limits."""
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _fake_child('{"result": null}', seen=seen))
    out = tmp_path / "out.pdf"
    assert PdfPageExtractConverter().run(tmp_path / "in.pdf", out) == out
    limits = _isolated._STEPS["pdf-to-pdf"][2:]
    assert limits == _isolated._STEPS["pdf-extract"][2:]
    assert seen["command"][3:7] == ["pdf-to-pdf", *(str(limit) for limit in limits)]
    kwargs = json.loads(seen["command"][7])
    assert kwargs["converter"] == "app.converters.pdf_pages:PdfPageExtractConverter"


def test_pdf_to_pdf_keeps_every_page_in_a_real_child(tmp_path):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for width in (200, 300, 400):
        writer.add_blank_page(width=width, height=200)
    src, out = tmp_path / "in.pdf", tmp_path / "out.pdf"
    with src.open("wb") as f:
        writer.write(f)
    PdfPageExtractConverter().run(src, out)
    assert [round(float(p.mediabox.width)) for p in PdfReader(out).pages] == [200, 300, 400]


def test_the_child_hardens_pillow_and_caps_itself(tmp_path):
    src, out = tmp_path / "in.csv", tmp_path / "out.json"
    src.write_text("a\n1\n", encoding="utf-8")
    kwargs = {
        "converter": "app.converters.spreadsheet:CsvToJsonConverter",
        "input_path": str(src),
        "output_path": str(out),
    }
    limits = [str(256 * 1024 * 1024), "60", str(64 * 1024 * 1024)]
    argv = ["x", "convert", *limits, json.dumps(kwargs)]
    probe = "\n".join(
        [
            "import runpy, sys, warnings",
            f"sys.argv = {argv!r}",
            "runpy.run_module('app.converters._isolated', run_name='__main__')",
            "from PIL import EpsImagePlugin, Image",
            "try:",
            "    warnings.warn('probe', Image.DecompressionBombWarning)",
            "    print('not raised')",
            "except Image.DecompressionBombWarning:",
            "    print('raised')",
            "print(EpsImagePlugin.gs_binary)",
        ]
    )
    if sys.platform == "linux":
        probe += (
            "\nimport ctypes, resource, signal"
            "\nlibc, deathsig = ctypes.CDLL(None), ctypes.c_int()"
            "\nlibc.prctl(2, ctypes.byref(deathsig), 0, 0, 0)"  # PR_GET_PDEATHSIG
            "\nprint(*('%d/%d' % resource.getrlimit(limit) for limit in (resource.RLIMIT_AS, "
            "resource.RLIMIT_CPU, resource.RLIMIT_FSIZE, resource.RLIMIT_CORE, "
            "resource.RLIMIT_NPROC)), "
            "libc.prctl(3, 0, 0, 0, 0), "  # PR_GET_DUMPABLE
            "libc.prctl(39, 0, 0, 0, 0), "  # PR_GET_NO_NEW_PRIVS
            "deathsig.value, signal.getsignal(signal.SIGXFSZ) == signal.SIG_DFL)"
        )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        check=True,
    )
    lines = res.stdout.splitlines()
    assert json.loads(lines[0]) == {"result": None}
    assert lines[1:3] == ["raised", "False"]  # bomb warnings raise; no Ghostscript
    if sys.platform == "linux":
        # The limits, soft/hard alike so the child can't raise them again; no
        # core dump, no processes or threads of its own; no new privileges;
        # SIGKILL when its parent ends; and SIGXFSZ's default action, so a
        # write past the file size limit ends the child.
        memory, _, file_bytes = limits
        caps = [f"{cap}/{cap}" for cap in (memory, "65", file_bytes, "0", "0")]
        assert lines[3].split() == [*caps, "0", "1", str(int(signal.SIGKILL)), "True"]
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a": "1"}]


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
def test_the_child_keeps_a_lower_hard_limit():
    # A hard limit the host already set lower stays, now as soft and hard limit.
    probe = (
        "import resource; from app.converters._isolated import limit_resources; "
        "resource.setrlimit(resource.RLIMIT_CPU, (80, 80)); "
        "limit_resources(2**30, 95, 2**30); "
        "print('%d/%d' % resource.getrlimit(resource.RLIMIT_CPU))"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        check=True,
    )
    assert res.stdout.split() == ["80/80"]


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
def test_a_child_that_ignores_sigxcpu_is_killed_at_its_cpu_limit():
    probe = "\n".join(
        [
            "import signal",
            "from app.converters._isolated import limit_resources",
            "limit_resources(2**30, 1, 2**30)",
            "signal.signal(signal.SIGXCPU, signal.SIG_IGN)",
            "while True:",
            "    pass",
        ]
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        timeout=30,
        check=False,
    )
    assert res.returncode == -signal.SIGKILL, res.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
@pytest.mark.skipif(
    sys.platform == "linux" and os.getuid() == 0, reason="root starts processes past the limit"
)
def test_the_child_can_start_no_process_or_thread():
    probe = "\n".join(
        [
            "import os, threading",
            "from app.converters._isolated import limit_resources",
            "limit_resources(2**30, 60, 2**30)",
            "try:",
            "    pid = os.fork()",
            "except BlockingIOError:",
            "    print('no process')",
            "else:",
            "    if pid == 0:",
            "        os._exit(0)",
            "    print('process')",
            "try:",
            "    threading.Thread(target=int).start()",
            "except RuntimeError:",
            "    print('no thread')",
            "else:",
            "    print('thread')",
        ]
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        check=True,
    )
    assert res.stdout.splitlines() == ["no process", "no thread"]


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
def test_a_child_ends_with_its_parent():
    # A parent starts a child the way spawn does and exits once the child has
    # set itself up. The child would sleep on, but it holds this test's stderr
    # pipe, so the run below returns only when the child has ended too.
    child = "\n".join(
        [
            "import os, time",
            "from app.converters._isolated import limit_resources",
            "limit_resources(2**30, 60, 2**30)",
            "print(os.getpid(), flush=True)",
            "time.sleep(30)",
        ]
    )
    parent = "\n".join(
        [
            "import os, subprocess, sys",
            f"env = dict(os.environ, {_isolated._PARENT_PID_ENV}=str(os.getpid()))",
            f"cmd = [sys.executable, '-c', {child!r}]",
            "child = subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env)",
            "print(child.stdout.readline().decode().strip(), flush=True)",
            "os._exit(0)",  # without waiting for the child
        ]
    )
    res = subprocess.run(
        [sys.executable, "-c", parent],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        timeout=20,
        check=True,
    )
    assert res.stdout.strip().isdigit(), res.stderr  # the child had set itself up


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
def test_a_child_whose_parent_ended_first_ends_at_once():
    # A parent that ends before the child has set itself up leaves the child
    # to another process: the child's parent is no longer the one spawn named.
    probe = (
        "from app.converters._isolated import limit_resources; "
        "limit_resources(2**30, 60, 2**30); print('still running')"
    )
    env = {**os.environ, _isolated._PARENT_PID_ENV: str(os.getpid() + 1)}  # not this process
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        env=env,
        check=False,
    )
    assert (res.returncode, res.stdout) == (1, "")


@pytest.mark.skipif(sys.platform != "linux", reason="the flag applies on Linux")
@pytest.mark.skipif(
    sys.platform == "linux" and os.getuid() == 0, reason="root reads any process's environment"
)
def test_a_child_cannot_read_the_environment_of_the_app_process():
    # A process starts a child of its own user, as the app starts the
    # conversion children, before and after it loads the app, which marks it
    # non-dumpable (app/main.py). The child reads its parent's environment
    # only before. A conversion child started after still sets itself up:
    # it writes its OOM score before it turns the flag off itself.
    reader = "\n".join(
        [
            "import os",
            "try:",
            "    open(f'/proc/{os.getppid()}/environ', 'rb').read()",
            "except PermissionError:",
            "    print('denied')",
            "else:",
            "    print('read')",
        ]
    )
    child = "\n".join(
        [
            "from app.converters._isolated import limit_resources",
            "limit_resources(2**30, 60, 2**30)",
            "print(open('/proc/self/oom_score_adj').read())",
        ]
    )
    parent = "\n".join(
        [
            "import subprocess, sys",
            "def run(code):",
            "    cmd = [sys.executable, '-c', code]",
            "    return subprocess.run(cmd, capture_output=True, encoding='utf-8', check=True).stdout",
            "own = open('/proc/self/oom_score_adj').read()",  # what a child inherits
            f"before = run({reader!r})",
            "import app.main",
            f"print(own, before, run({reader!r}), run({child!r}))",
        ]
    )
    res = subprocess.run(
        [sys.executable, "-c", parent],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        timeout=120,
        check=True,
    )
    own, *outcomes = res.stdout.split()
    assert outcomes == ["read", "denied", "1000"], res.stderr
    assert own != "1000"  # the child wrote its score, it didn't inherit it


@pytest.mark.skipif(sys.platform != "linux", reason="the flag applies on Linux")
def test_the_app_does_not_start_when_the_kernel_refuses_the_flag():
    # A libc whose prctl fails, as under a seccomp profile that refuses it.
    probe = "\n".join(
        [
            "import ctypes",
            "real = ctypes.CDLL",
            "class Refusing:",
            "    def __init__(self, lib):",
            "        self.lib = lib",
            "    def __getattr__(self, name):",
            "        return getattr(self.lib, name)",
            "    def prctl(self, *args):",
            "        ctypes.set_errno(1)",
            "        return -1",
            "def cdll(name, *args, **kwargs):",
            "    lib = real(name, *args, **kwargs)",
            "    return Refusing(lib) if name is None else lib",
            "ctypes.CDLL = cdll",
            "import app.main",
        ]
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        encoding="utf-8",
        cwd=_isolated._APP_ROOT,
        timeout=120,
        check=False,
    )
    assert res.returncode == 3, res.stderr  # as for a published JWT secret
    assert "Refusing to start: the kernel refused PR_SET_DUMPABLE (errno 1)." in res.stderr


# ── Within the child's memory limit ──────────────────────────────────────────


@pytest.mark.parametrize("converter", [CsvToJsonConverter, CsvToXlsxConverter])
def test_a_csv_is_read_row_by_row(tmp_path, converter):
    """A CSV is converted row by row: the memory taken grows with the longest
    row, not with the file."""
    src, tiny = tmp_path / "in.csv", tmp_path / "tiny.csv"
    # 8 MB in 16,000 cells, every row different
    src.write_bytes(b"a,b\n" + b"".join((b"%07d" % i) * 143 + b",1\n" for i in range(8000)))
    tiny.write_bytes(b"a,b\n1,2\n")
    converter().convert(tiny, tmp_path / "warm-up")  # lazy imports happen here
    tracemalloc.start()
    try:
        converter().convert(src, tmp_path / "out")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < src.stat().st_size // 4


# ── The parent's side, with a stand-in child ─────────────────────────────────


def _fake_child(stdout: str, returncode: int = 0, seen: dict | None = None):
    def run(command, **kwargs):
        if seen is not None:
            seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, returncode, stdout, None)

    return run


def test_the_child_gets_no_secrets_and_the_request_temp_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "not-for-the-child")
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _fake_child('{"result": 7}', seen=seen))
    assert _isolated.run_isolated("convert", too_large=_TOO_LARGE, tmp_dir=tmp_path) == 7
    _, _, memory, seconds, file_bytes = _isolated._STEPS["convert"]
    assert seen["command"][:7] == [
        *(sys.executable, "-m", "app.converters._isolated", "convert"),
        *(str(memory), str(seconds), str(file_bytes)),
    ]
    assert "JWT_SECRET" not in seen["env"]
    assert seen["env"]["TMPDIR"] == seen["env"]["TEMP"] == str(tmp_path)
    assert seen["env"]["MALLOC_ARENA_MAX"] == "2"
    assert seen["env"]["OPENBLAS_NUM_THREADS"] == "1"
    assert seen["env"][_isolated._PARENT_PID_ENV] == str(os.getpid())
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["stderr"] is subprocess.DEVNULL
    assert seen["timeout"] == seconds


@pytest.mark.parametrize(
    ("stdout", "returncode", "error", "message"),
    [
        ('{"error": "output_too_large"}', 0, OutputTooLargeError, ""),
        ('{"error": "encrypted"}', 0, EncryptedPdfError, "password"),
        ('{"error": "unsupported_encryption"}', 0, UnsupportedPdfEncryptionError, "certificate"),
        ('{"error": "invalid", "message": "Fix it."}', 0, InvalidInputError, "Fix it."),
        ('{"error": "out_of_memory"}', 0, _isolated.TooComplexError, _TOO_LARGE),
        ("", -9, _isolated.TooComplexError, _TOO_LARGE),  # stopped by a limit
        ('{"error": "failed", "type": "KeyError"}', 0, RuntimeError, "KeyError"),
        ("not json", 1, RuntimeError, "status 1"),
    ],
)
def test_child_outcomes_map_to_the_usual_errors(
    tmp_path, monkeypatch, stdout, returncode, error, message
):
    monkeypatch.setattr(subprocess, "run", _fake_child(stdout, returncode))
    with pytest.raises(error) as excinfo:
        _isolated.run_isolated("convert", too_large=_TOO_LARGE, tmp_dir=tmp_path)
    assert type(excinfo.value) is error  # e.g. the child's own message is no TooComplexError
    assert message in str(excinfo.value)


@pytest.mark.parametrize(("error_type", "logged"), [("KeyError", "KeyError"), ("a b/c", "-")])
def test_an_unexpected_child_error_is_logged_by_type(
    tmp_path, monkeypatch, caplog, error_type, logged
):
    stdout = json.dumps({"error": "failed", "type": error_type})
    monkeypatch.setattr(subprocess, "run", _fake_child(stdout))
    with caplog.at_level(logging.WARNING, logger="app.converters._isolated"):
        with pytest.raises(RuntimeError):
            _isolated.run_isolated("convert", too_large=_TOO_LARGE, tmp_dir=tmp_path)
    assert f"isolated convert failed (status 0): {logged}" in caplog.messages


# ── Text conversions in a child ──────────────────────────────────────────────


def _docx(path: Path, *paragraphs: tuple[str, str | None]) -> Path:
    from docx import Document

    doc = Document()
    for text, style in paragraphs:
        doc.add_paragraph(text, style=style)
    doc.save(path)
    return path


def test_docx_to_txt_and_txt_to_pdf_convert_in_a_child(tmp_path):
    from app.converters.document import DocxToTxtConverter, TxtToPdfConverter

    assert DocxToTxtConverter.isolated and TxtToPdfConverter.isolated
    out = tmp_path / "out.txt"
    DocxToTxtConverter().run(_docx(tmp_path / "in.docx", ("Hallo Welt", None)), out)
    assert out.read_text(encoding="utf-8") == "Hallo Welt"

    txt, pdf = tmp_path / "in.txt", tmp_path / "out.pdf"
    txt.write_text("Zeile 1\nZeile 2\n", encoding="utf-8")
    TxtToPdfConverter().run(txt, pdf)
    assert pdf.read_bytes().startswith(b"%PDF")


def _fails_here(name: str) -> Callable[..., NoReturn]:
    """Stands in for ``name`` in this process: a step meant for a child
    fails the test if it runs here instead."""

    def fail(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail(f"{name} ran in the app process")

    return fail


def _render_here(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stands in for WeasyPrint, which needs Pango: collects the HTML of each
    render, checks that it gets the fetcher that denies every URL, and
    writes a stub PDF."""
    from app.converters import document

    rendered: list[str] = []

    class _Html:
        def __init__(self, *, string: str, url_fetcher: object) -> None:
            assert url_fetcher == "denies every URL"
            rendered.append(string)

        def write_pdf(self, target: str) -> None:
            Path(target).write_bytes(b"%PDF-")

    monkeypatch.setitem(sys.modules, "weasyprint", types.SimpleNamespace(HTML=_Html))
    monkeypatch.setattr(document, "_deny_url_fetcher", lambda: "denies every URL")
    return rendered


def test_markdown_converts_in_a_child_and_leaves_only_the_result(tmp_path, monkeypatch):
    import markdown

    from app.converters.document import MarkdownToHtmlConverter

    monkeypatch.setattr(markdown, "markdown", _fails_here("python-markdown"))
    src, out = tmp_path / "in.md", tmp_path / "out.html"
    src.write_text("# Titel\n\n| a |\n|---|\n| 1 |\n", encoding="utf-8")
    MarkdownToHtmlConverter().run(src, out)
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html><html><body><h1>Titel</h1>")
    assert "<td>1</td>" in html
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.md", "out.html"]


def test_a_markdown_file_that_is_not_utf8_gets_its_message_from_the_child(tmp_path, monkeypatch):
    from app.converters import document
    from app.converters.document import MarkdownToHtmlConverter

    monkeypatch.setattr(document, "read_utf8_text", _fails_here("the UTF-8 check"))
    src = tmp_path / "in.md"
    src.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(InvalidInputError) as exc:
        MarkdownToHtmlConverter().run(src, tmp_path / "out.html")
    assert exc.value.error_code == "text_not_utf8"
    assert [p.name for p in tmp_path.iterdir()] == ["in.md"]


def test_mammoth_runs_in_a_child_and_its_warnings_come_back(tmp_path, monkeypatch):
    import mammoth

    from app.converters import document

    rendered = _render_here(monkeypatch)
    monkeypatch.setattr(mammoth, "convert_to_html", _fails_here("mammoth"))

    plain = _docx(tmp_path / "plain.docx", ("Hallo", None))
    assert document._convert_via_mammoth(plain, tmp_path / "plain.pdf") is False
    styled = _docx(tmp_path / "styled.docx", ("Zitat", "Intense Quote"))
    assert document._convert_via_mammoth(styled, tmp_path / "styled.pdf") is True
    assert "<p>Hallo</p>" in rendered[0]
    assert "<p>Zitat</p>" in rendered[1]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "plain.docx",
        "plain.pdf",
        "styled.docx",
        "styled.pdf",
    ]


def _markdown(path: Path) -> Path:
    path.write_text("# Titel\n\n" + "Text " * 50, encoding="utf-8")
    return path


def test_html_past_the_output_cap_is_not_read_in(tmp_path):
    """Markdown → HTML: past the caller's output cap the HTML is neither
    written nor read in, and the routes answer with their 413."""
    from app.converters.document import MarkdownToHtmlConverter

    src = _markdown(tmp_path / "in.md")
    with pytest.raises(OutputTooLargeError):
        MarkdownToHtmlConverter().run(src, tmp_path / "out", max_output_bytes=100)
    assert [p.name for p in tmp_path.iterdir()] == [src.name]


def test_the_child_gets_the_cap(tmp_path, monkeypatch, in_process_child):
    """The cap reaches the child, which stops there, not only this process,
    which checks the size again before reading the HTML in."""
    from app.converters import document

    caps = []
    write_within = document._write_within

    def spy(path: Path, text: str, cap: int | None) -> None:
        caps.append(cap)
        write_within(path, text, cap)

    monkeypatch.setattr(document, "_write_within", spy)
    with pytest.raises(OutputTooLargeError):
        document.MarkdownToHtmlConverter().run(
            _markdown(tmp_path / "in.md"), tmp_path / "out", max_output_bytes=100
        )
    assert caps == [100]


@pytest.mark.parametrize(
    ("step", "source"),
    [
        ("_MarkdownToHtmlBody", lambda folder: _markdown(folder / "in.md")),
        ("_DocxToHtmlBody", lambda folder: _docx(folder / "in.docx", ("Text " * 50, None))),
        ("DocxToTxtConverter", lambda folder: _docx(folder / "in.docx", ("Text " * 50, None))),
    ],
)
def test_the_child_writes_nothing_past_the_cap(tmp_path, step, source):
    """In the child: a small upload can make hundreds of megabytes of HTML
    or text."""
    from app.converters import document

    src, out = source(tmp_path), tmp_path / "out"
    with pytest.raises(OutputTooLargeError):
        getattr(document, step)().convert(src, out, max_output_bytes=100)
    assert not out.exists()
    getattr(document, step)().convert(src, out, max_output_bytes=10_000)
    assert "Text Text" in out.read_text(encoding="utf-8")


def _html(path: Path) -> Path:
    path.write_text("<h1>Titel</h1>" + "<p>Text</p>" * 50, encoding="utf-8")
    return path


def _eml(path: Path) -> Path:
    path.write_bytes(
        b"From: a@example.org\r\nSubject: Titel\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n" + b"<p>Text</p>" * 50
    )
    return path


@pytest.mark.parametrize(
    ("converter", "source"),
    [
        ("MarkdownToPdfConverter", lambda folder: _markdown(folder / "in.md")),
        ("DocxToPdfConverter", lambda folder: _docx(folder / "in.docx", ("Text " * 50, None))),
        ("HtmlToPdfConverter", lambda folder: _html(folder / "in.html")),
        ("EmlToPdfConverter", lambda folder: _eml(folder / "in.eml")),
    ],
)
def test_html_for_a_pdf_past_its_own_cap_is_refused_before_weasyprint(
    tmp_path, monkeypatch, converter, source
):
    """WeasyPrint renders in the app process: the HTML it gets has a cap of
    its own, far below the output caps. Past it the file is refused whatever
    the caller's output cap, and nothing is left; below it, WeasyPrint gets
    the HTML."""
    from app.converters import document
    from app.core.config import settings

    monkeypatch.setitem(
        sys.modules, "weasyprint", types.SimpleNamespace(HTML=_fails_here("WeasyPrint"))
    )
    monkeypatch.setattr(settings, "office_engine", "mammoth")
    monkeypatch.setattr(document, "_MAX_PDF_HTML_BYTES", 100)
    src = source(tmp_path)
    with pytest.raises(InvalidInputError) as exc:
        getattr(document, converter)().run(src, tmp_path / "out", max_output_bytes=10**9)
    assert exc.value.error_code == "file_too_complex"
    assert "too long to turn into a PDF" in str(exc.value)
    assert [p.name for p in tmp_path.iterdir()] == [src.name]

    rendered = _render_here(monkeypatch)
    monkeypatch.setattr(document, "_MAX_PDF_HTML_BYTES", 10_000)
    getattr(document, converter)().run(src, tmp_path / "out", max_output_bytes=10**9)
    assert len(rendered) == 1 and "Text" in str(rendered[0])


def test_a_mail_text_past_the_cap_is_refused_before_it_is_escaped(tmp_path, monkeypatch):
    """Escaping makes a text up to six times as long (a quote becomes
    ``&quot;``), in the app process: a text that would be past the cap
    escaped is refused before it is escaped. One that fits is escaped, and
    the page as a whole can still be past the cap. A text of blanks only
    shows no body, whatever its length."""
    import html

    from app.converters import document

    escape, escaped = html.escape, []

    def spy(text: str, quote: bool = True) -> str:
        escaped.append(len(text))
        return escape(text, quote)

    monkeypatch.setattr(html, "escape", spy)
    rendered = _render_here(monkeypatch)
    monkeypatch.setattr(document, "_MAX_PDF_HTML_BYTES", 2000)
    src = tmp_path / "in.eml"
    head = b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    for quotes, escapes_it in ((400, False), (300, True)):
        src.write_bytes(head + b'"' * quotes)
        escaped.clear()
        with pytest.raises(InvalidInputError) as exc:
            document.EmlToPdfConverter().convert(src, tmp_path / "out.pdf")
        assert exc.value.error_code == "file_too_complex"
        assert (quotes in escaped) is escapes_it
    assert not rendered
    src.write_bytes(head + b" " * 3000)
    document.EmlToPdfConverter().convert(src, tmp_path / "out.pdf")
    assert len(rendered) == 1 and "(no readable body)" in rendered[0]


def test_mammoth_leaves_the_image_data_out_of_the_html(tmp_path):
    """WeasyPrint loads no image anyway, and inlined, images would make the
    HTML many times the size of the text."""
    from docx import Document
    from PIL import Image

    from app.converters.document import _DocxToHtmlBody

    picture = tmp_path / "picture.png"
    Image.new("RGB", (40, 40), (200, 30, 30)).save(picture)
    doc = Document()
    doc.add_paragraph("Bild:")
    doc.add_picture(str(picture))
    doc.save(tmp_path / "in.docx")
    out = tmp_path / "out.html"
    _DocxToHtmlBody().convert(tmp_path / "in.docx", out)
    html = out.read_text(encoding="utf-8")
    assert "<img" in html and "src=" not in html, html
