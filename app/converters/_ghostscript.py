# SPDX-License-Identifier: AGPL-3.0-or-later
"""NEU-C.1.b: ghostscript-based PDF/A-2b re-render.

Wraps a subprocess call to ghostscript's ``pdfwrite`` device with the
PDF/A-2 conformance flags. Re-rendering is what closes the gap left
by the markup-only path in :mod:`app.converters.pdfa`: a source PDF
with unembedded fonts gets all its glyphs subset-embedded by gs,
which is what veraPDF (NEU-C.1.c) needs to validate at level 2b.

Why a separate module
---------------------
The pdfa.py markup path has zero external runtime dependencies — it
works on every platform pikepdf supports. The ghostscript path is
*optional*: if ``gs`` is not on PATH (Windows local-dev, slim
container images, air-gapped builds), the converter must fall back
to markup-only without crashing. Keeping the gs-specific code in
its own module lets the orchestrator in pdfa.py make a clean
availability check at call time and keeps subprocess plumbing out
of the converter itself.

Why a generated PDFA_def.ps file
--------------------------------
``-dPDFA=2`` alone tells gs to emit the PDF/A-2 markers, but the
spec requires an OutputIntent dictionary with an embedded ICC
profile and gs has no built-in default. The standard pattern is to
feed gs a small PostScript prefix file that registers an ICC stream
and references it from ``/OutputIntents`` on the catalog. We
generate this file at runtime so the ICC bytes (sRGB IEC61966-2.1)
are bundled with the output without depending on the host's gs lib
directory layout — different distros put srgb.icc in different
places.

Conformance scope
-----------------
This slice produces a PDF that veraPDF accepts at level 2b on the
common case (modern editors, embedded or standard fonts). It does
*not* attempt repairs on broken inputs (encrypted, tagged-PDF
violations, unembeddable Type 3 fonts). For those, the markup-only
fallback still produces a structurally valid file that will fail
veraPDF — a clear signal to the operator that the source needs
manual remediation.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO

from app.converters._limited_exec import FOLDER_FULL, PARENT_PID_ENV
from app.core.config import settings

logger = logging.getLogger(__name__)


# Ghostscript executable names, in lookup order: ``gs`` on Linux/macOS, then
# the Windows console builds (``gswin64c`` preferred over ``gswin32c`` because
# the 32-bit one chokes on PDFs above ~2 GiB). Single source of truth —
# ``app/converters/document.py`` imports this tuple so the office-image
# subprocess hardening neutralises exactly the names this resolver would find.
_GS_BINARY_NAMES = ("gs", "gswin64c", "gswin32c")


def _resolve_binary() -> str | None:
    """Locate the ghostscript executable on PATH.

    Tries each name in :data:`_GS_BINARY_NAMES` in order. Returns None if none
    is found — callers must check :func:`is_available` before invoking the
    converter."""
    for name in _GS_BINARY_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


# Resolved at import time so callers can short-circuit without paying
# the shutil.which cost on every conversion. None means gs not on PATH.
_GS_BINARY: str | None = _resolve_binary()

# What one run may take: this much time, and on Linux, where gs starts
# through _limited_exec.py, this much address space and this much per file
# it writes, and 5 s more CPU time than its time limit (it runs on one CPU,
# so the time limit ends a run first). A PDF the size of the largest upload
# (500 MB, 10,000 pages) took at most 56 s and 461 MiB and wrote at most its
# own size. When gs stops at a limit, pdfa.py falls back to the markup-only
# path as on any other failure, or refuses a portfolio. At the memory limit gs
# may instead go on without what it failed to draw (see ``_CONTENT_MISSING``).
_GIB = 1024 * 1024 * 1024
_TIME_LIMIT_SECONDS = 60
_MEMORY_LIMIT_BYTES = 2 * _GIB
_FILE_LIMIT_BYTES = _GIB
# On Linux also this much in all its temporary files together, and this many
# of them. gs writes the images that go into its result there at least twice,
# and every PDF a portfolio holds, those of a portfolio in it too, into a file
# of its own; all of them stay until it ends. A portfolio the size of the
# largest upload took 1.5 GiB in 11 files, one of 500 one-page PDFs 506 files
# and 45 s.
_TEMP_LIMIT_BYTES = 2 * _GIB
_TEMP_LIMIT_FILES = 10_000
_LIMITED_EXEC = Path(__file__).with_name("_limited_exec.py")

# gs goes on after most errors in a PDF and still exits 0. With one of these
# messages on its stdout, though, its result can lack content: every page, a
# page it couldn't find, the rest of a page, or an image. An image is damaged or
# takes more memory to decode than the limit above (a JPEG 2000 image of
# 14,000 x 14,000 pixels in colour does); gs says the same for both, and also
# when only a few lines of the image are damaged. ``-q`` would hide that
# message. Pages can also be missing without a message, so pdfa.py counts them.
# gs 10.0 to 10.08 word all four alike; 9.55 words only the first one like this.
_CONTENT_MISSING = (
    b"No pages will be processed",
    b"Couldn't get page info",
    b"Page drawing error occurred",
    b"recoverable image error",
)
_STDOUT_CHUNK_BYTES = 64 * 1024


class GhostscriptError(RuntimeError):
    """Raised when ghostscript invocation fails or is unavailable."""


def is_available() -> bool:
    """True if a ghostscript binary was found on PATH at import time."""
    return _GS_BINARY is not None


# PostScript prefix that registers the embedded sRGB ICC stream as the
# document's OutputIntent. The {icc_path} placeholder is filled in at
# runtime; PostScript needs forward slashes even on Windows.
#
# The double-braces around {{icc_PDFA}}, {{OutputIntent_PDFA}} and
# {{Catalog}} are how we escape PostScript's literal ``{}`` from
# Python's ``str.format`` — the actual file gets single braces back.
_PDFA_DEF_TEMPLATE = """%!
[ /Title (FileMorph PDF/A Output) /DOCINFO pdfmark
[/_objdef {{icc_PDFA}} /type /stream /OBJ pdfmark
[{{icc_PDFA}} <</N 3>> /PUT pdfmark
[{{icc_PDFA}} ({icc_path}) (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFA}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFA}} <<
  /Type /OutputIntent
  /S /GTS_PDFA1
  /OutputConditionIdentifier (sRGB IEC61966-2.1)
  /Info (sRGB IEC61966-2.1)
  /DestOutputProfile {{icc_PDFA}}
>> /PUT pdfmark
[{{Catalog}} <</OutputIntents [ {{OutputIntent_PDFA}} ]>> /PUT pdfmark
"""


def rerender_to_pdfa(
    input_path: Path,
    output_path: Path,
    *,
    icc_bytes: bytes,
    timeout: int = _TIME_LIMIT_SECONDS,
) -> str | None:
    """Run ghostscript with the PDF/A-2 device, embedding fonts.

    Writes the sRGB ICC profile and a generated PDFA_def.ps to a
    temporary directory, then invokes gs with ``-dPDFA=2``. The
    PostScript prefix wires the ICC stream into ``/OutputIntents``,
    so the resulting PDF passes the §6.2.2 OutputIntent requirement
    in a single pass. gs gets the app's environment without its secrets
    and no stdin, and keeps its own temporary files in that directory too,
    so none are left in the system temp dir when it is stopped halfway.

    Returns None, or gs's message if ``output_path`` can lack content of the
    PDF (``_CONTENT_MISSING``).

    Raises :class:`GhostscriptError` on any failure mode (binary not
    on PATH, non-zero exit, timeout, a stop at a limit above). The
    orchestrator in pdfa.py catches that exception and falls back to the
    markup-only path — the gs path is opportunistic, never load-bearing.
    Only a portfolio is refused then."""
    from app.converters.document import _is_secret_env_name  # document imports this module

    if _GS_BINARY is None:
        raise GhostscriptError("ghostscript not on PATH")

    with tempfile.TemporaryDirectory(prefix="fm_gs_") as tmpdir:
        tmp = Path(tmpdir)
        icc_path = tmp / "srgb.icc"
        icc_path.write_bytes(icc_bytes)
        pdfa_def = tmp / "PDFA_def.ps"
        pdfa_def.write_text(
            _PDFA_DEF_TEMPLATE.format(
                icc_path=str(icc_path).replace("\\", "/"),
            ),
            encoding="utf-8",
        )

        # ``-dPDFACompatibilityPolicy=1``: gs drops a feature PDF/A-2
        # forbids, with a warning, and goes on writing PDF/A (0 would give
        # up on PDF/A, 2 would abort). The markup pass in pdfa.py strips
        # the active content again either way, on this output and on the
        # original when gs fails.
        cmd = [
            _GS_BINARY,
            # ``-dSAFER`` confines the job to the files it is handed: the
            # input, the output, and the generated PDFA_def.ps / ICC prefix
            # in the temp dir. It is the default since gs 9.50, but we set it
            # explicitly so the sandbox does not depend on the installed gs
            # version or on a distro that shipped a different default.
            "-dSAFER",
            "-dBATCH",
            "-dNOPAUSE",
            "-dNOOUTERSAVE",
            "-dPDFA=2",
            "-dPDFACompatibilityPolicy=1",
            "-sProcessColorModel=DeviceRGB",
            "-sColorConversionStrategy=RGB",
            "-sDEVICE=pdfwrite",
            f"-sOutputFile={output_path}",
            str(pdfa_def),
            str(input_path),
        ]

        if sys.platform == "linux":
            watch = ("--watch", tmpdir, _TEMP_LIMIT_BYTES, _TEMP_LIMIT_FILES)
            limits = map(str, (*watch, _MEMORY_LIMIT_BYTES, timeout + 5, _FILE_LIMIT_BYTES))
            # -I -S: no PYTHON* environment variable, user or site directory reaches it.
            cmd = [sys.executable, "-I", "-S", str(_LIMITED_EXEC), *limits, *cmd]

        env = {k: v for k, v in os.environ.items() if not _is_secret_env_name(k)}
        env.update(TMPDIR=tmpdir, TEMP=tmpdir, TMP=tmpdir)
        env[PARENT_PID_ENV] = str(os.getpid())  # the process gs ends with
        # Its notes on stdout (a line per page and per font it loads) and its
        # error messages grow with the PDF and can quote it, so the app keeps
        # neither: it looks through the notes for ``_CONTENT_MISSING``, and
        # only a debugging instance (APP_DEBUG) reads the error messages, to
        # put them into the error.
        debug = settings.app_debug
        read_end, write_end = os.pipe()
        with (
            open(read_end, "rb") as notes,
            ThreadPoolExecutor(max_workers=1) as reader,
            # Last, so that it is closed first: the reader stops when gs and
            # this process have both closed their end.
            open(write_end, "wb") as gs_stdout,
        ):
            missing = reader.submit(_missing_content, notes)
            try:
                result = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=gs_stdout,
                    stderr=subprocess.PIPE if debug else subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise GhostscriptError(f"ghostscript timed out after {timeout}s") from exc

        if result.returncode != 0:
            detail = ""
            if debug:
                tail = result.stderr.decode("utf-8", errors="replace")[-500:].strip()
                detail = f": {tail or '<no stderr>'}"
            raise GhostscriptError(f"ghostscript {_ending(result.returncode)}{detail}")

    return missing.result()


def _missing_content(notes: BinaryIO) -> str | None:
    """The first of ``_CONTENT_MISSING`` found in what gs prints, or None.

    Reads ``notes`` to their end, so that gs never waits on a full pipe, and
    keeps one chunk of them at a time."""
    overlap = max(map(len, _CONTENT_MISSING)) - 1  # a message can span two chunks
    found = None
    window = b""
    while chunk := notes.read(_STDOUT_CHUNK_BYTES):
        window = window[-overlap:] + chunk
        if found is None:
            found = next((message for message in _CONTENT_MISSING if message in window), None)
    return found.decode() if found else None


def _ending(returncode: int) -> str:
    """How gs ended, for the log: ``exit 1``, the limit on its temporary files,
    or the signal that stopped it — SIGXFSZ at the file size limit, SIGKILL at
    the CPU time limit or from the kernel when the host ran short of memory.
    The memory limit has no ending of its own: gs handles a failed allocation
    like any other error, so it ends with an exit status, or goes on and exits
    0 without what it failed to draw (``_CONTENT_MISSING``)."""
    if returncode == FOLDER_FULL:
        return "stopped at the limit on its temporary files"
    if returncode >= 0:
        return f"exit {returncode}"
    try:
        return f"stopped by {signal.Signals(-returncode).name}"
    except ValueError:
        return f"stopped by signal {-returncode}"
