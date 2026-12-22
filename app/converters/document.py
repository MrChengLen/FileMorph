# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import codecs
import email.message
import logging
import os
import re
import shutil
import signal
import subprocess
import zipfile
import zlib
from pathlib import Path
from typing import IO

from app.converters._ghostscript import _GS_BINARY_NAMES
from app.converters.base import (
    BaseConverter,
    EncryptedPdfError,
    InvalidInputError,
    OutputTooLargeError,
    UnsupportedPdfEncryptionError,
    read_utf8_text,
)
from app.converters.pdf_pages import _MAX_SELECTION_PAGES as _TEXT_MAX_PAGES
from app.converters.registry import register

logger = logging.getLogger(__name__)


def _deny_url_fetcher():
    """Return a WeasyPrint URL fetcher that refuses every URL (SSRF prevention).

    Every resource WeasyPrint loads (stylesheet, ``@import``, font, image, SVG
    image, attachment; over http(s), ``file:`` or ``data:``) goes through the
    fetcher's ``fetch``, which refuses it: WeasyPrint logs an error and renders
    without the resource (an ``@color-profile`` source aborts the render
    instead). WeasyPrint 70 accepts only such an object (it reads the fetcher's
    ``_fail_on_errors``, so a plain function breaks the render at the first
    resource). Use a fresh one per render, ``url_fetcher=_deny_url_fetcher()``:
    the fetcher keeps per-request state.
    """
    from weasyprint.urls import URLFetcher  # local import: WeasyPrint loads Pango

    class _DenyURLFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            raise OSError("Network access disabled")

    return _DenyURLFetcher()


def _in_child(
    converter: BaseConverter, input_path: Path, output_path: Path, *, max_output_bytes: int | None
) -> str:
    """The text an ``isolated`` converter writes for ``input_path``.

    The converter runs in a child process with memory and time limits
    (``BaseConverter.run``) and writes into a file next to ``output_path``,
    which is gone again afterwards: once the response starts, only the result
    may be left in the request's temp folder. The child writes at most
    ``max_output_bytes`` (``_write_within``), else the call raises
    :class:`OutputTooLargeError`: a small upload can make it produce hundreds
    of megabytes. This process checks the size again before it reads the
    file in.
    """
    part = output_path.with_name(f"{output_path.stem}.part")
    try:
        converter.run(input_path, part, max_output_bytes=max_output_bytes)
        if max_output_bytes is not None and part.stat().st_size > max_output_bytes:
            raise OutputTooLargeError
        return part.read_bytes().decode("utf-8")
    finally:
        part.unlink(missing_ok=True)


def _write_within(path: Path, text: str, max_output_bytes: int | None) -> None:
    """Write ``text`` to ``path`` as UTF-8, or raise
    :class:`OutputTooLargeError` without writing anything if it takes more
    than ``max_output_bytes``."""
    data = text.encode()
    if max_output_bytes is not None and len(data) > max_output_bytes:
        raise OutputTooLargeError
    path.write_bytes(data)


# WeasyPrint renders HTML into a PDF in the app process, without the limits of
# a child, and needs memory and time in step with the HTML. The HTML it gets
# (an uploaded HTML file, a mail made into HTML, what a Markdown or Word file
# becomes) is capped far below the output caps: 10 MB is a few thousand pages
# of text.
_MAX_PDF_HTML_BYTES = 10 * 1024 * 1024
_TOO_LONG_FOR_PDF = (
    "This document is too long to turn into a PDF in one go. Split it into smaller "
    "documents and convert them one by one."
)


def _refuse_past_pdf_html_cap(html_bytes: int) -> None:
    """Refuse HTML of ``html_bytes`` for WeasyPrint past ``_MAX_PDF_HTML_BYTES``
    (``file_too_complex``)."""
    if html_bytes > _MAX_PDF_HTML_BYTES:
        raise InvalidInputError(_TOO_LONG_FOR_PDF, code="file_too_complex")


def _html_for_pdf(converter: BaseConverter, input_path: Path, output_path: Path) -> str:
    """The HTML ``converter`` makes of ``input_path`` in a child process
    (``_in_child``), for WeasyPrint: past ``_MAX_PDF_HTML_BYTES`` the file is
    refused (``file_too_complex``)."""
    try:
        return _in_child(converter, input_path, output_path, max_output_bytes=_MAX_PDF_HTML_BYTES)
    except OutputTooLargeError:
        raise InvalidInputError(_TOO_LONG_FOR_PDF, code="file_too_complex") from None


# What the routes suggest (``output_cap_tip``, read via getattr) for a
# document past the output cap, instead of their general tip about image and
# audio formats: a document has no more compact format to convert to.
DOCUMENT_OUTPUT_CAP_TIP = "Split the document into smaller files and convert them one by one"


class _DocumentConverter(BaseConverter):
    """A conversion registered in this module; past the output cap it gets
    ``DOCUMENT_OUTPUT_CAP_TIP``."""

    output_cap_tip = DOCUMENT_OUTPUT_CAP_TIP


# ---------------------------------------------------------------------------
# DOCX → PDF — two-engine routing
# ---------------------------------------------------------------------------
# Default engine is selected by ``settings.office_engine`` (see
# ``app/core/config.py``):
#
#   - ``auto``: detect DOCX complexity (footnotes / headers / footers /
#     sections / OLE); route complex docs to LibreOffice if ``soffice`` is
#     available, else fall back to mammoth + WeasyPrint and surface a
#     warning header so the caller knows fidelity was reduced.
#   - ``libreoffice``: always invoke ``soffice --headless --convert-to pdf``.
#   - ``mammoth``: always run the pure-Python pipeline; never call
#     LibreOffice. Predictable but limited; documented in
#     ``docs/formats.md``.
#
# The converter stores a list of warnings on ``self.warnings`` after
# convert() returns; the calling route reads it and emits an
# ``X-FileMorph-Warnings`` response header. The route layer cannot inspect
# DOCX internals itself — that's the converter's responsibility.

_COMPLEXITY_FEATURE_TO_LABEL = {
    "footnotes": "footnotes",
    "endnotes": "endnotes",
    "headers": "headers",
    "footers": "footers",
    "ole": "ole_objects",
    "sections": "multi_section_layout",
    "equations": "equations",
    "multilevel_lists": "multilevel_lists",
}


# A Word document whose parts add up to more than this unpacked is refused
# before anything unpacks it: a small upload can unpack to gigabytes (a "zip
# bomb"), and LibreOffice, mammoth and python-docx hold a document several
# times its unpacked size in memory. The sizes come from the ZIP's directory,
# and Python's zipfile (mammoth, python-docx) returns no more of a part than
# that for the two ways Word packs a part, stored and deflated. Some Python
# versions unpack a part packed any other way (bzip2, LZMA) whole, whatever
# size the directory states, so such a file is refused too, as is one with an
# encrypted part (Word encrypts a whole file, which is then no ZIP).
_MAX_UNPACKED_BYTES = 300 * 1024 * 1024
_WORD_PACKING = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
_ENCRYPTED_PART = 0x1  # a part's flag bit for encryption
# The directory lists every part, and zipfile reads all of it into memory,
# with an object per part, in the app process: a megabyte of upload holds
# tens of thousands of empty parts. Word's own directory takes a few
# kilobytes, tens with many images, so a larger one than this is refused
# before it is read. Its size comes from the record at the end of the file,
# the one zipfile reads it by.
_MAX_DIRECTORY_BYTES = 1024 * 1024
_DOCX_TOO_LARGE = (
    "This Word document is too large to convert once unpacked, or packed in a way "
    "Word doesn't use. Split it into smaller documents, or save it as a PDF in "
    "Word, and try again."
)
_DOCX_UNREADABLE = (
    "Could not read this Word document: it is damaged, protected with a password, or not "
    "a .docx file. Open it in Word, save it as a .docx without a password, and try again."
)
# mammoth follows a document's content, and python-docx the links between
# its parts, one level inside the other: content nested deep enough (from
# about 50 tables one inside the other) or a chain of about a thousand linked
# parts takes more levels than Python allows.
_DOCX_TOO_DEEP = (
    "This Word document is nested too deeply to convert here. Open it in Word and save "
    "it in the format you need from there."
)
# What reading a damaged ZIP raises: a broken directory or header
# (BadZipFile), a name that isn't in the encoding it claims
# (UnicodeDecodeError), damaged or cut-off packed data (zlib.error, EOFError),
# a ZIP version or feature zipfile doesn't read (NotImplementedError).
_DAMAGED_ZIP = (zipfile.BadZipFile, UnicodeDecodeError, zlib.error, EOFError, NotImplementedError)


def _directory_bytes(path: Path) -> int | None:
    """The size of the ZIP directory of ``path`` as the record at its end
    states it, read as ``zipfile.ZipFile`` reads it; None without one."""
    try:
        with path.open("rb") as f:
            end = zipfile._EndRecData(f)
    except (zipfile.BadZipFile, OSError):
        return None
    return None if end is None else end[zipfile._ECD_SIZE]


def _unpacked_within_limit(path: Path) -> bool:
    """Whether the ZIP at ``path`` is packed the way Word packs it, read
    from its directory without unpacking anything: a directory of at most
    ``_MAX_DIRECTORY_BYTES``, parts packed as ``_WORD_PACKING`` and not
    encrypted, together at most ``_MAX_UNPACKED_BYTES`` unpacked. A file
    that isn't a readable ZIP passes: ``_is_docx`` refuses it next."""
    directory = _directory_bytes(path)
    if directory is not None and directory > _MAX_DIRECTORY_BYTES:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            parts = zf.infolist()
    except (*_DAMAGED_ZIP, OSError):
        return True
    return (
        all(
            part.compress_type in _WORD_PACKING and not part.flag_bits & _ENCRYPTED_PART
            for part in parts
        )
        and sum(part.file_size for part in parts) <= _MAX_UNPACKED_BYTES
    )


# Word names a document's main part ``word/document.xml``; some files carry
# it as ``word/document2.xml`` and so on, which mammoth and python-docx read
# as well.
_MAIN_PART = re.compile(r"word/document\d*\.xml")


def _is_docx(path: Path) -> bool:
    """Whether ``path`` looks like a Word document: a ZIP with a main part
    (``_MAIN_PART``). A ZIP that can't even be listed (a damaged one, a member
    name that isn't valid UTF-8) is none. Ask after ``_unpacked_within_limit``,
    which keeps an oversized directory unread."""
    try:
        with zipfile.ZipFile(path) as archive:
            return any(_MAIN_PART.fullmatch(name) for name in archive.namelist())
    except Exception:
        return False


def _check_word_file(path: Path) -> None:
    """Refuse ``path`` unless it is a Word document within the limits, from
    its ZIP directory alone: first one over them, then one that isn't a .docx
    (LibreOffice reads many formats and would convert any of them)."""
    if not _unpacked_within_limit(path):
        raise InvalidInputError(_DOCX_TOO_LARGE, code="file_too_complex")
    if not _is_docx(path):
        raise InvalidInputError(_DOCX_UNREADABLE, code="docx_unreadable")


# ``word/document.xml`` is scanned a chunk at a time: unpacked it can be far
# larger than the upload. Each chunk is scanned together with the end of the
# one before, so a tag split between the two is found too.
_SCAN_CHUNK_BYTES = 1024 * 1024
_SCAN_OVERLAP_CHARS = 256  # longer than any tag the scan looks for
_SECTION_TAG = "<w:sectPr"
# Bounded and ending at the next tag, so the search takes time in step
# with the text.
_MULTILEVEL_ITEM = re.compile(r'<w:ilvl\b[^<>]{0,200}w:val="[1-9]')


def _scan_document_xml(xml: IO[bytes]) -> tuple[int, bool, bool]:
    """The number of ``<w:sectPr>`` tags in ``word/document.xml`` and whether
    it holds equations and multi-level list items."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
    sections, equations, multilevel = 0, False, False
    carried = ""
    while chunk := xml.read(_SCAN_CHUNK_BYTES):
        text = carried + decoder.decode(chunk)
        # Only the tags that end in the new chunk: the others were counted before.
        sections += text.count(_SECTION_TAG, max(0, len(carried) - len(_SECTION_TAG) + 1))
        equations = equations or "<m:oMath" in text
        multilevel = multilevel or _MULTILEVEL_ITEM.search(text) is not None
        carried = text[-_SCAN_OVERLAP_CHARS:]
    return sections, equations, multilevel


def _detect_docx_complexity(input_path: Path) -> dict[str, bool]:
    """Inspect the DOCX as a ZIP and return a feature-presence map.

    A DOCX is an OPC ZIP container; complex features ship as additional
    XML parts. Probing the namelist + a scan of ``word/document.xml``
    (``_scan_document_xml``) is enough to decide whether the doc carries
    anything mammoth would silently lose. We deliberately don't parse the
    XML — feature detection is a routing hint, not a validator. A file whose
    ``word/document.xml`` can't be unpacked (damaged data or header) is
    refused here, before either engine gets it.
    """
    flags = {key: False for key in _COMPLEXITY_FEATURE_TO_LABEL}
    try:
        with zipfile.ZipFile(input_path) as zf:
            for name in zf.namelist():
                if name == "word/footnotes.xml":
                    flags["footnotes"] = True
                elif name == "word/endnotes.xml":
                    flags["endnotes"] = True
                elif name.startswith("word/header"):
                    flags["headers"] = True
                elif name.startswith("word/footer"):
                    flags["footers"] = True
                elif name.startswith("word/embeddings/"):
                    flags["ole"] = True
            try:
                xml = zf.open("word/document.xml")
            except KeyError:
                return flags
            with xml:
                sections, equations, multilevel = _scan_document_xml(xml)
    except OSError:
        # Unreadable here — let the engine itself raise a clearer error
        # downstream. No complexity flags = mammoth path.
        return flags
    # ValueError: a part said to start at an offset no file reaches.
    except (*_DAMAGED_ZIP, ValueError):
        raise InvalidInputError(_DOCX_UNREADABLE, code="docx_unreadable") from None

    # Multi-section layout — more than one ``<w:sectPr>`` means at least
    # one mid-document section break (landscape pages, two-column inserts,
    # different headers per section).
    flags["sections"] = sections > 1
    # OMML / MathML equations — Word stores them inline as ``<m:oMath>``.
    flags["equations"] = equations
    # Multi-level numbered lists — ``<w:ilvl w:val="N">`` with N>0.
    # mammoth flattens these to nested <ol> without the original number
    # format strings, breaking § references in legal briefs.
    flags["multilevel_lists"] = multilevel
    return flags


def _docx_is_complex(flags: dict[str, bool]) -> bool:
    """Any complex feature triggers the high-fidelity path."""
    return any(flags.values())


def _soffice_available() -> bool:
    """Check whether LibreOffice's ``soffice`` binary is on PATH.

    Cached at function-level via ``shutil.which`` — Python caches the
    PATH walk poorly across calls, but for a short-lived request the cost
    is negligible (<1 ms on Linux). A long-running worker that wants to
    skip the check can wire a module-level cache; we keep the helper
    side-effect-free for testability.
    """
    return shutil.which("soffice") is not None or shutil.which("libreoffice") is not None


def _resolve_office_engine(
    configured: str, *, docx_is_complex: bool, soffice_available: bool
) -> tuple[str, list[str]]:
    """Pick the engine for one conversion + collect any routing warnings.

    Returns ``(engine, warnings)`` where ``engine`` is one of
    ``libreoffice`` / ``mammoth``. The warnings list goes back to the
    route handler for inclusion in the ``X-FileMorph-Warnings`` header.
    """
    cfg = configured.lower()
    if cfg == "libreoffice":
        if not soffice_available:
            # Fail loud — the operator explicitly asked for the
            # high-fidelity path. Surface the misconfiguration instead
            # of silently degrading.
            raise RuntimeError(
                "FILEMORPH_OFFICE_ENGINE=libreoffice but neither `soffice` nor `libreoffice` "
                "is on PATH. Use the filemorph:office image variant or set the engine to "
                "`auto` / `mammoth`."
            )
        return "libreoffice", []
    if cfg == "mammoth":
        return "mammoth", []
    # auto
    if docx_is_complex and soffice_available:
        return "libreoffice", []
    if docx_is_complex and not soffice_available:
        return "mammoth", ["engine=mammoth_fallback", "reason=soffice_unavailable"]
    return "mammoth", []


# Environment-variable names whose values are application secrets that a
# program the app starts on an upload (LibreOffice, Ghostscript, the
# conversion children) has no need for. Matched case-insensitively: the
# substrings cover the app's secret families
# (``JWT_SECRET``, ``STRIPE_SECRET_KEY``, ``STRIPE_WEBHOOK_SECRET``,
# ``SMTP_PASSWORD``, and any ``*_KEY`` such as a future AI-provider key), and
# the exact set catches secret names without a telltale fragment. A secret
# introduced under an unusual name must be added here. None of these programs'
# own variables (``HOME``, ``LANG``/``LC_*``, ``XDG_*``, ``FONTCONFIG_*``,
# ``TMPDIR``, ``PATH``, ``USER``, ``GS_*`` …) contain any of these, so
# dropping the matches does not disturb the conversion.
_SECRET_ENV_SUBSTRINGS = ("SECRET", "PASSWORD", "PASSWD", "TOKEN", "KEY")
_SECRET_ENV_NAMES = ("DATABASE_URL", "SMTP_USERNAME")


def _is_secret_env_name(name: str) -> bool:
    """True if ``name`` is an application secret to keep out of a child process."""
    upper = name.upper()
    return upper in _SECRET_ENV_NAMES or any(s in upper for s in _SECRET_ENV_SUBSTRINGS)


def _write_ghostscript_denial_shims(shim_dir: Path) -> None:
    """Create non-functional ``gs`` stubs in ``shim_dir``.

    When this directory is first on a child's ``PATH``, a process that looks up
    Ghostscript by name finds a stub that does nothing and exits non-zero,
    instead of the real ``gs``. Prepending a shim directory — rather than
    removing Ghostscript's own directory from ``PATH`` — keeps every other
    system binary available to ``soffice`` and its launcher; only Ghostscript
    is neutralised. The stub is a fixed string, so no caller input reaches it.
    """
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in _GS_BINARY_NAMES:
        shim = shim_dir / name
        shim.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8", newline="\n")
        try:
            shim.chmod(0o755)
        except OSError as exc:  # pragma: no cover - non-POSIX filesystems
            # A non-executable stub would be skipped by the child's PATH
            # lookup, silently re-exposing the real gs — surface it.
            logger.warning("could not mark Ghostscript stub %s executable: %s", shim, exc)


def _soffice_child_env(shim_dir: Path, scratch_dir: Path) -> dict[str, str]:
    """Environment for the ``soffice`` child process.

    A fresh dict built from the app environment with application secrets
    dropped (see :func:`_is_secret_env_name`) and ``shim_dir`` — the
    Ghostscript stubs — prepended to ``PATH`` so the child cannot start the
    real Ghostscript. LibreOffice's own temporary files go into
    ``scratch_dir``, inside the call's staging dir, so they leave with it
    instead of piling up in the system temp dir after a timeout. The app
    process environment is never mutated, so FileMorph's own PDF/A path
    (``_ghostscript._GS_BINARY``, resolved in this process) still finds the
    real ``gs``; the pure-Python (mammoth) path runs in a child of its own
    (``BaseConverter.run``) and is unaffected either way.
    """
    env = {k: v for k, v in os.environ.items() if not _is_secret_env_name(k)}
    env["PATH"] = os.pathsep.join(filter(None, [str(shim_dir), os.environ.get("PATH", "")]))
    env.update(TMPDIR=str(scratch_dir), TEMP=str(scratch_dir), TMP=str(scratch_dir))
    return env


def _run_soffice(
    args: list[str], *, timeout: float, env: dict[str, str]
) -> subprocess.CompletedProcess:
    """``subprocess.run(args, capture_output=True, timeout=timeout, env=env)``
    for ``soffice``, except that past ``timeout`` all of LibreOffice stops.

    ``soffice`` is a launcher: the conversion runs in LibreOffice's worker
    (``soffice.bin``), a child of the launcher. Past its timeout,
    ``subprocess.run`` stops only the program it started, which would leave
    the worker running. Started in a session of its own, the call is one
    process group, and past the timeout — or on any other error while
    waiting — the whole group is killed.
    """
    with subprocess.Popen(  # noqa: S603 — binary resolved via shutil.which, no shell
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except BaseException:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:  # pragma: no cover - os.killpg is POSIX-only
                proc.kill()
            raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _convert_via_libreoffice(input_path: Path, output_path: Path, timeout_s: int) -> None:
    """Render DOCX → PDF using LibreOffice headless.

    ``soffice --headless --convert-to pdf:writer_pdf_Export --outdir <tmp>
    <input>`` writes the result as ``<tmp>/<input-stem>.pdf``. We then
    move it to the caller's ``output_path``.

    soffice insists on writing relative to ``--outdir`` and cannot be
    pointed at an exact output filename, hence the staging directory.
    """
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if binary is None:
        raise RuntimeError("LibreOffice binary not found on PATH")
    work_dir = output_path.parent / f".soffice_{output_path.stem}"
    work_dir.mkdir(exist_ok=True)
    try:
        # Ghostscript stubs for this call, prepended to the child PATH below so
        # LibreOffice cannot start the real gs while rendering the document.
        shim_dir = work_dir / ".nogs"
        _write_ghostscript_denial_shims(shim_dir)
        scratch_dir = work_dir / "tmp"
        scratch_dir.mkdir()
        # ``--norestore`` disables document recovery, ``--nofirststartwizard``
        # skips the per-profile setup prompt, ``--nolockcheck`` allows
        # parallel instances. The user-profile directory is per-call so two
        # concurrent conversions don't clobber each other's lockfiles.
        profile_uri = (work_dir / "userprofile").resolve().as_uri()
        result = _run_soffice(
            [
                binary,
                "--headless",
                "--norestore",
                "--nofirststartwizard",
                "--nolockcheck",
                f"-env:UserInstallation={profile_uri}",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                str(work_dir),
                str(input_path),
            ],
            timeout=timeout_s,
            # Reduced child env: app secrets dropped, gs stubs ahead of the
            # real Ghostscript on PATH. See _soffice_child_env.
            env=_soffice_child_env(shim_dir, scratch_dir),
        )
        # soffice's stderr can quote the document; it goes into the error
        # (and so into a log line) only on a debugging instance (APP_DEBUG).
        from app.core.config import settings

        stderr = result.stderr.decode("utf-8", errors="replace")
        if result.returncode != 0:
            detail = f": {stderr[:500].strip() or '(no stderr)'}" if settings.app_debug else ""
            raise RuntimeError(f"soffice exited with status {result.returncode}{detail}")
        produced = work_dir / f"{input_path.stem}.pdf"
        if not produced.exists():
            detail = f" stderr: {stderr[:200]!r}" if settings.app_debug else ""
            raise RuntimeError(
                f"soffice reported success but produced no PDF at {produced}.{detail}"
            )
        shutil.move(str(produced), str(output_path))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


class _DocxToHtmlBody(BaseConverter):
    """DOCX → the HTML of its body, with mammoth, in a child process with
    memory and time limits (``BaseConverter.run``): a small upload can hold a
    document mammoth needs gigabytes and minutes for. The first line it
    writes is ``1`` if mammoth reported a warning, else ``0``; the HTML
    follows, at most ``max_output_bytes``. An image becomes an ``<img>``
    without its data: WeasyPrint loads none (``_deny_url_fetcher``) and shows
    the alt text either way, and inlined, images would make the HTML many
    times the size of the text."""

    isolated = True

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        from xml.parsers.expat import ExpatError  # what mammoth's XML parser raises

        import mammoth  # local import — keeps startup fast for self-hosters who only convert images

        try:
            with input_path.open("rb") as f:
                result = mammoth.convert_to_html(
                    f, convert_image=mammoth.images.img_element(lambda image: {})
                )
        # OSError: a part said to start before the file does. KeyError: a link
        # to a part that isn't there. ValueError: the document has no body, or
        # a part said to start at an offset no file reaches.
        except (*_DAMAGED_ZIP, OSError, ExpatError, KeyError, ValueError):
            raise InvalidInputError(_DOCX_UNREADABLE, code="docx_unreadable") from None
        except RecursionError:
            raise InvalidInputError(_DOCX_TOO_DEEP, code="file_too_complex") from None
        had_warnings = any(m.type == "warning" for m in result.messages)
        _write_within(
            output_path, f"{int(had_warnings)}\n{result.value}", kwargs.get("max_output_bytes")
        )
        return output_path


def _convert_via_mammoth(input_path: Path, output_path: Path) -> bool:
    """Pure-Python fallback: mammoth → HTML (in a child process) → WeasyPrint.

    Returns True iff mammoth raised conversion warnings (i.e. structural
    fidelity loss the caller should know about). HTML past
    ``_MAX_PDF_HTML_BYTES`` is refused before WeasyPrint gets it.
    """
    import weasyprint

    html = _html_for_pdf(_DocxToHtmlBody(), input_path, output_path)
    warned, _, html_body = html.partition("\n")
    full_html = (
        "<!DOCTYPE html><html><head>"
        "<style>body{font-family:sans-serif;margin:2cm;line-height:1.6}"
        "table{border-collapse:collapse}"
        "td,th{border:1px solid #999;padding:4pt}</style>"
        f"</head><body>{html_body}</body></html>"
    )
    weasyprint.HTML(string=full_html, url_fetcher=_deny_url_fetcher()).write_pdf(str(output_path))
    return warned == "1"


@register(("docx", "pdf"))
class DocxToPdfConverter(_DocumentConverter):
    """DOCX → PDF with engine selection by configuration + DOCX complexity.

    The caller (route handler) inspects ``self.warnings`` after
    ``convert()`` returns. Empty list means a clean high-fidelity
    conversion; otherwise the warnings name the fidelity-affecting
    decisions (e.g. ``engine=mammoth_fallback`` when LibreOffice was
    requested but absent and the converter degraded gracefully).
    """

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.engine_used: str | None = None

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        # Local import so test code can monkeypatch settings without
        # picking up a stale module-level reference.
        from app.core.config import settings

        _check_word_file(input_path)
        flags = _detect_docx_complexity(input_path)
        is_complex = _docx_is_complex(flags)
        soffice = _soffice_available()
        engine, route_warnings = _resolve_office_engine(
            settings.office_engine,
            docx_is_complex=is_complex,
            soffice_available=soffice,
        )
        self.warnings.extend(route_warnings)

        if engine == "libreoffice":
            try:
                _convert_via_libreoffice(
                    input_path,
                    output_path,
                    timeout_s=settings.office_subprocess_timeout_seconds,
                )
                self.engine_used = "libreoffice"
            except (subprocess.TimeoutExpired, RuntimeError) as exc:
                # If the operator explicitly required LibreOffice, propagate
                # the failure so the caller learns about the misconfiguration
                # or a sick worker. In `auto`, treat a runtime failure as a
                # graceful fallback to mammoth — the caller still gets a PDF.
                if settings.office_engine.lower() == "libreoffice":
                    raise
                logger.warning(
                    "LibreOffice convert failed (%s) — falling back to mammoth pipeline",
                    exc,
                )
                self.warnings.append("engine=mammoth_fallback")
                self.warnings.append("reason=soffice_runtime_error")
                had = _convert_via_mammoth(input_path, output_path)
                self.engine_used = "mammoth"
                if had:
                    # mammoth flagged structural simplifications. Surface the
                    # generic label here; the per-feature breakdown lives in
                    # _detect_docx_complexity above and is already on
                    # self.warnings via the route-warning path.
                    self.warnings.append("fidelity=reduced")
            return output_path

        # engine == "mammoth"
        had = _convert_via_mammoth(input_path, output_path)
        self.engine_used = "mammoth"
        if is_complex:
            for feat, present in flags.items():
                if present:
                    self.warnings.append(f"simplified={_COMPLEXITY_FEATURE_TO_LABEL[feat]}")
        elif had:
            self.warnings.append("fidelity=reduced")
        return output_path


# ---------------------------------------------------------------------------
# DOCX → TXT
# ---------------------------------------------------------------------------
@register(("docx", "txt"))
class DocxToTxtConverter(_DocumentConverter):
    # In a child process with memory and time limits: python-docx holds the
    # whole document, several times its unpacked size. The text is written
    # only up to ``max_output_bytes``.
    isolated = True

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        from docx import Document  # python-docx
        from lxml.etree import XMLSyntaxError  # what python-docx's XML parser raises

        _check_word_file(input_path)
        try:
            # Closed on every path: an upload that is still open can't be deleted on Windows.
            with input_path.open("rb") as upload:
                paragraphs = Document(upload).paragraphs
        # KeyError: a part the document needs is missing. ValueError: its main
        # part is no Word document (python-docx refuses a .docm or .dotx), or a
        # part said to start at an offset no file reaches. AttributeError: the
        # document has no body. TypeError: a link between parts has no target.
        # OSError: a part said to start before the file does.
        except (
            *_DAMAGED_ZIP,
            OSError,
            XMLSyntaxError,
            KeyError,
            ValueError,
            AttributeError,
            TypeError,
        ):
            raise InvalidInputError(_DOCX_UNREADABLE, code="docx_unreadable") from None
        except RecursionError:
            raise InvalidInputError(_DOCX_TOO_DEEP, code="file_too_complex") from None
        text = "\n".join(p.text for p in paragraphs)
        _write_within(output_path, text, kwargs.get("max_output_bytes"))
        return output_path


# ---------------------------------------------------------------------------
# TXT → PDF
# ---------------------------------------------------------------------------
@register(("txt", "pdf"))
class TxtToPdfConverter(_DocumentConverter):
    # In a child process with memory and time limits: reportlab keeps every
    # page in memory until it saves, so a long text holds a lot of it.
    isolated = True

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas

        text = input_path.read_text(encoding="utf-8", errors="replace")
        c = canvas.Canvas(str(output_path), pagesize=A4)
        width, height = A4
        margin = 50
        y = height - margin
        line_height = 14

        c.setFont("Helvetica", 11)
        for line in text.splitlines():
            if y < margin:
                c.showPage()
                c.setFont("Helvetica", 11)
                y = height - margin
            c.drawString(margin, y, line[:120])  # truncate very long lines
            y -= line_height

        c.save()
        return output_path


# ---------------------------------------------------------------------------
# PDF → TXT
# ---------------------------------------------------------------------------
# pypdf extracts the text in a child process (app/converters/_pdf_text.py):
# some PDFs take it a long time, and only a process can be stopped from
# outside. Past the time limit the child is stopped and the conversion
# refused; on Linux the child's address space, CPU time and file size are
# capped too.
_TEXT_TIME_LIMIT_SECONDS = 30

_TEXT_TOO_MANY_PAGES = (
    f"This PDF has more than {_TEXT_MAX_PAGES:,} pages, the most a PDF-to-text "
    f"conversion handles. Extract up to {_TEXT_MAX_PAGES:,} pages at a time with "
    "/api/v1/pdf/extract and convert each part."
)
_TEXT_TOO_LARGE = (
    "This PDF is too large or complex to extract its text in one go. Extract "
    "fewer pages with /api/v1/pdf/extract and convert them in parts."
)


@register(("pdf", "txt"))
class PdfToTxtConverter(_DocumentConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        from app.converters._isolated import spawn

        args = ["app.converters._pdf_text", str(input_path.resolve()), str(output_path.resolve())]
        try:
            # App secrets stay out of the child, as for soffice.
            result = spawn(
                [*args, str(_TEXT_MAX_PAGES)],
                timeout=_TEXT_TIME_LIMIT_SECONDS,
                tmp_dir=output_path.parent,
            )
        except subprocess.TimeoutExpired:
            logger.info("pdf to txt: stopped after %s s", _TEXT_TIME_LIMIT_SECONDS)
            raise InvalidInputError(_TEXT_TOO_LARGE, code="file_too_complex") from None
        outcome, _, detail = (result.stdout.strip().splitlines() or [""])[-1].partition(" ")
        if outcome == "ok":
            return output_path
        if outcome == "encrypted":
            raise EncryptedPdfError()
        if outcome == "unsupported_encryption":
            raise UnsupportedPdfEncryptionError()
        if outcome == "too_many_pages":
            raise InvalidInputError(_TEXT_TOO_MANY_PAGES, code="pdf_too_many_pages")
        if outcome == "too_large":
            raise InvalidInputError(_TEXT_TOO_LARGE, code="file_too_complex")
        if outcome == "unreadable":
            logger.info("unreadable PDF: %s", detail)
            raise InvalidInputError(
                "Could not read the PDF. Verify the file is valid.", code="invalid_pdf"
            )
        if result.returncode < 0:  # stopped by a signal: memory, CPU time or file size
            logger.info("pdf to txt: stopped by a limit (status %s)", result.returncode)
            raise InvalidInputError(_TEXT_TOO_LARGE, code="file_too_complex")
        # A logged error shows its type, not its text: name the child's here,
        # and nothing that isn't a name.
        failure = detail or outcome
        failure = failure if failure.isidentifier() else "-"
        logger.warning("pdf to txt child failed (status %s): %s", result.returncode, failure)
        raise RuntimeError(f"pdf to txt child failed (status {result.returncode}): {failure}")


# ---------------------------------------------------------------------------
# Markdown → HTML
# ---------------------------------------------------------------------------
class _MarkdownToHtmlBody(BaseConverter):
    """Markdown → the HTML of its body, in a child process with memory and
    time limits (``BaseConverter.run``): for some input python-markdown needs
    time that grows with the square of the text, over ten seconds for 40 KB.
    It writes the HTML only up to ``max_output_bytes``."""

    isolated = True

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        import markdown

        html = markdown.markdown(read_utf8_text(input_path), extensions=["tables", "fenced_code"])
        _write_within(output_path, html, kwargs.get("max_output_bytes"))
        return output_path


@register(("md", "html"))
class MarkdownToHtmlConverter(_DocumentConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        html = _in_child(
            _MarkdownToHtmlBody(),
            input_path,
            output_path,
            max_output_bytes=kwargs.get("max_output_bytes"),
        )
        output_path.write_text(f"<!DOCTYPE html><html><body>{html}</body></html>", encoding="utf-8")
        return output_path


# ---------------------------------------------------------------------------
# Markdown → PDF  (via HTML → WeasyPrint)
# ---------------------------------------------------------------------------
@register(("md", "pdf"))
class MarkdownToPdfConverter(_DocumentConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        import weasyprint

        html = _html_for_pdf(_MarkdownToHtmlBody(), input_path, output_path)
        full_html = (
            "<!DOCTYPE html><html><head>"
            "<style>body{font-family:sans-serif;margin:2cm;line-height:1.6}</style>"
            f"</head><body>{html}</body></html>"
        )
        weasyprint.HTML(string=full_html, url_fetcher=_deny_url_fetcher()).write_pdf(
            str(output_path)
        )
        return output_path


# ---------------------------------------------------------------------------
# HTML → PDF  (via WeasyPrint)
# ---------------------------------------------------------------------------
def _html_source(raw: bytes) -> str | bytes:
    """Decode an uploaded HTML file for WeasyPrint.

    UTF-8 (the common case) is decoded here. Anything else is returned as
    bytes, so WeasyPrint's parser honours the BOM / ``<meta charset>`` (with
    its windows-1252 fallback) — e.g. Word's "Save as Web Page" ``.htm``,
    which is windows-1252 and used to come out with every umlaut replaced by
    U+FFFD. Pure stdlib, so it is unit-testable on every host, not just CI.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


# url_fetcher=_deny_url_fetcher() is MANDATORY on every render: a
# crafted HTML could otherwise pull internal URLs or file:// (SSRF / local
# file read). WeasyPrint logs and skips each denied resource, so the render
# still succeeds — it just never fetches anything external. ``.htm`` is the
# same format under its short extension (the /convert/html-to-pdf picker
# offers it), so it shares this class and its guard.
@register(("html", "pdf"), ("htm", "pdf"))
class HtmlToPdfConverter(_DocumentConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        _refuse_past_pdf_html_cap(input_path.stat().st_size)
        import weasyprint

        html = _html_source(input_path.read_bytes())
        weasyprint.HTML(string=html, url_fetcher=_deny_url_fetcher()).write_pdf(str(output_path))
        return output_path


# ---------------------------------------------------------------------------
# EML (email) → PDF  (stdlib email parse → HTML → WeasyPrint)
# ---------------------------------------------------------------------------
# Renders the common headers + the message body (prefers the text/html part,
# else the escaped text/plain part). Same mandatory SSRF guard — an email's
# HTML part routinely references remote tracking pixels / images, which must
# never be fetched server-side.
#
# A mail names the character set of each text part and encoded header word
# itself. A label is decoded as named only if it is one of the character
# sets mail is written in (looked up in this table only, lower case with "-"
# for "_"); any other label is read as UTF-8, with undecodable bytes
# replaced. Labels that mail clients and browsers read as a superset get the
# superset: US-ASCII and ISO-8859-1 as Windows-1252, Shift_JIS as CP932,
# EUC-KR as CP949, GB2312 as GBK, Big5 as CP950.
_MAIL_CHARSETS = {
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "utf-16": "utf-16",
    "utf-16le": "utf-16-le",
    "utf-16be": "utf-16-be",
    "utf-32": "utf-32",
    "utf-32le": "utf-32-le",
    "utf-32be": "utf-32-be",
    "us-ascii": "cp1252",
    "ascii": "cp1252",
    **{
        f"{prefix}{n}": f"iso8859-{n}"
        for prefix in ("iso-8859-", "iso8859-")
        for n in (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16)
    },
    **dict.fromkeys(("iso-8859-1", "iso8859-1", "latin1", "latin-1"), "cp1252"),
    "iso-8859-8-i": "iso8859-8",
    **{f"windows-{n}": f"cp{n}" for n in range(1250, 1259)},
    **{f"cp{n}": f"cp{n}" for n in range(1250, 1259)},
    "cp437": "cp437",
    "cp850": "cp850",
    "cp852": "cp852",
    "cp866": "cp866",
    "ibm866": "cp866",
    "koi8-r": "koi8-r",
    "koi8-u": "koi8-u",
    "macintosh": "mac-roman",
    "x-mac-roman": "mac-roman",
    "tis-620": "tis-620",
    "windows-874": "cp874",
    "cp874": "cp874",
    **dict.fromkeys(("shift-jis", "sjis", "x-sjis", "windows-31j", "ms932", "cp932"), "cp932"),
    "euc-jp": "euc_jp",
    "x-euc-jp": "euc_jp",
    "iso-2022-jp": "iso2022_jp",
    **dict.fromkeys(("gb2312", "gbk", "x-gbk", "cp936"), "gbk"),
    "gb18030": "gb18030",
    **dict.fromkeys(("big5", "cp950"), "cp950"),
    "big5-hkscs": "big5hkscs",
    **dict.fromkeys(("euc-kr", "ks-c-5601-1987", "cp949"), "cp949"),
    "iso-2022-kr": "iso2022_kr",
}
_MAX_HEADER_CHARS = 8192  # a header is shown up to this many characters, then " […]"


def _mail_codec(label: object) -> str:
    """The codec for a charset label from a mail; UTF-8 for any other label."""
    if isinstance(label, str):
        return _MAIL_CHARSETS.get(label.strip().lower().replace("_", "-"), "utf-8")
    return "utf-8"  # None, or an RFC 2231 (charset, language, value) tuple


def _mail_word(word: re.Match) -> tuple[bytes, str] | None:
    """An encoded word's bytes and codec (RFC 2047); None if it is damaged."""
    import binascii
    from email import base64mime, quoprimime

    charset, encoding, encoded = word.group("charset", "encoding", "encoded")
    if encoding in "qQ":
        data = quoprimime.header_decode(encoded).encode("latin-1")
    else:
        try:
            data = base64mime.decode(encoded + "=" * (-len(encoded) % 4))
        except binascii.Error:
            return None
    # An RFC 2231 language tag ("iso-8859-1*de") is not part of the charset.
    return data, _mail_codec(charset.split("*", 1)[0])


def _mail_header(value: object) -> str:
    """A header's text, with its encoded words decoded in mail charsets only.

    The words are found and decoded here, not by ``email.header.decode_header``,
    which would also split the text at characters such as U+0085 that a raw
    8-bit header read as latin-1 contains.
    """
    from email.header import decode_header, ecre

    raw_8bit = not isinstance(value, str)
    if raw_8bit:
        # A compat32 Header: the line has raw 8-bit bytes. As a latin-1 string
        # (one character per byte) its encoded words are found below, and its
        # plain text goes back to those bytes, read as UTF-8.
        value = b"".join(chunk for chunk, _ in decode_header(value)).decode("latin-1")

    def plain(text: str) -> str:
        return text.encode("latin-1").decode("utf-8", "replace") if raw_8bit else text

    # Unfold continuation lines first, so a folded line keeps its space.
    value = re.sub(r"(?:\r\n|\r|\n)(?=[ \t])", "", value)
    shown = value[:_MAX_HEADER_CHARS]
    parts: list = []  # plain text as str, encoded words as [bytes, codec]
    end = 0
    for word in ecre.finditer(shown):
        gap, end = shown[end : word.start()], word.end()
        decoded = _mail_word(word)
        if decoded and parts and isinstance(parts[-1], list) and not gap.strip(" \t"):
            # Two encoded words: the space between them goes (RFC 2047, 6.2), and
            # words in one charset are decoded together (a character may span two).
            if parts[-1][1] == decoded[1]:
                parts[-1][0] += decoded[0]
                continue
        else:
            parts.append(plain(gap))
        parts.append(list(decoded) if decoded else plain(word.group(0)))  # damaged: as it is
    parts.append(plain(shown[end:]))
    text = "".join(p if isinstance(p, str) else p[0].decode(p[1], "replace") for p in parts)
    return text + " […]" if len(value) > _MAX_HEADER_CHARS else text


def _mail_text(part) -> str:
    """A text part's payload, decoded in the charset it names (see _mail_codec)."""
    try:
        label = part.get_param("charset")
    except (TypeError, ValueError):  # malformed RFC 2231 parameters: read as UTF-8
        label = None
    payload = part.get_payload(decode=True) or b""
    return payload.decode(_mail_codec(label), errors="replace")


class _MailMessage(email.message.Message):
    """A compat32 message that reads its boundary as ASCII text.

    A boundary is ASCII, so the charset an RFC 2231 boundary names is ignored,
    and malformed parameters read as no boundary at all.
    """

    def get_boundary(self, failobj=None):
        try:
            boundary = self.get_param("boundary")
        except (TypeError, ValueError):
            return failobj
        if boundary is None:
            return failobj
        if isinstance(boundary, tuple):  # RFC 2231: (charset, language, value)
            boundary = boundary[2]
        return boundary.rstrip()


def _mail_body_parts(part):
    """The text parts of the mail's own body: no attachments, no attached mails."""
    if part.get_content_disposition() == "attachment":
        return
    maintype = part.get_content_maintype()
    if maintype == "text":
        yield part
    elif maintype == "multipart" and part.is_multipart():
        for sub in part.get_payload():
            yield from _mail_body_parts(sub)


def _eml_to_html(raw: bytes) -> str:
    """Parse an ``.eml`` (RFC 5322 / MIME) into a self-contained HTML document.

    Pure stdlib (no WeasyPrint) so the escaping / body-selection logic is
    unit-testable on every host, not just CI. Header values are HTML-escaped;
    the body prefers the first ``text/html`` part of the mail's own body
    (attachments and attached mails don't count; left un-escaped — it *is*
    HTML, and it's rendered with no JS execution + the SSRF guard downstream)
    and falls back to the first escaped ``text/plain`` part, or a placeholder
    if empty. A text body whose escaped length in characters is past
    ``_MAX_PDF_HTML_BYTES`` is refused before it is escaped
    (``file_too_complex``). Parsed with the ``compat32`` policy, which decodes
    no header on its own: every charset the mail names goes through
    ``_mail_codec``, and boundaries are read without one (``_MailMessage``).
    """
    import html as html_lib
    from email import policy

    msg = email.message_from_bytes(raw, _class=_MailMessage, policy=policy.compat32)

    rows = []
    for key in ("From", "To", "Cc", "Date", "Subject"):
        val = msg.get(key)
        if val:
            rows.append(
                f"<tr><td class='k'>{html_lib.escape(key)}</td>"
                f"<td>{html_lib.escape(_mail_header(val))}</td></tr>"
            )
    header_html = "<table class='hdr'>" + "".join(rows) + "</table>"

    html_part = plain_part = None
    for part in _mail_body_parts(msg):
        subtype = part.get_content_subtype()
        if subtype == "html" and html_part is None:
            html_part = part
        elif subtype == "plain" and plain_part is None:
            plain_part = part
        if html_part is not None and plain_part is not None:
            break
    if html_part is not None:
        body_html = _mail_text(html_part)
    else:
        text = _mail_text(plain_part) if plain_part is not None else ""
        if text.strip():
            # Escaping makes the text up to six times as long ("&" becomes
            # "&amp;", a quote "&quot;"), in this process. Its escaped length
            # is counted first, in characters (each at least one byte), and a
            # text whose count is past the cap is refused as it is.
            longer_by = sum(
                text.count(char) * (len(html_lib.escape(char)) - 1) for char in "&<>\"'"
            )
            _refuse_past_pdf_html_cap(len(text) + longer_by)
            body_html = "<pre>" + html_lib.escape(text) + "</pre>"
        else:
            body_html = "<p>(no readable body)</p>"

    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<style>body{font-family:sans-serif;margin:2cm;line-height:1.5}"
        ".hdr{border-collapse:collapse;margin-bottom:1em;font-size:0.9em}"
        ".hdr td{padding:2px 8px;vertical-align:top}"
        ".hdr .k{font-weight:bold;color:#444}"
        "hr{border:none;border-top:1px solid #ccc}"
        "pre{white-space:pre-wrap;word-wrap:break-word;font-family:inherit}</style>"
        f"</head><body>{header_html}<hr>{body_html}</body></html>"
    )


@register(("eml", "pdf"))
class EmlToPdfConverter(_DocumentConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        full_html = _eml_to_html(input_path.read_bytes())
        _refuse_past_pdf_html_cap(len(full_html.encode("utf-8")))
        import weasyprint

        weasyprint.HTML(string=full_html, url_fetcher=_deny_url_fetcher()).write_pdf(
            str(output_path)
        )
        return output_path
