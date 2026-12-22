# SPDX-License-Identifier: AGPL-3.0-or-later
"""DOCX complexity detector + engine-resolution unit tests.

These tests pin the routing decision that selects between the
high-fidelity LibreOffice path and the mammoth + WeasyPrint fallback in
``app/converters/document.py``. The detector itself never runs
LibreOffice — it just probes the DOCX OPC ZIP for the features mammoth
silently drops — so the tests are pure-Python and run on every host
(including Windows dev boxes that lack GTK/Pango).
"""

from __future__ import annotations

import io
import struct
import time
import zipfile
from pathlib import Path

import pytest

from app.converters.document import (
    _detect_docx_complexity,
    _docx_is_complex,
    _resolve_office_engine,
)


# ── Fixture builders ─────────────────────────────────────────────────────────


def _make_simple_docx(path: Path) -> Path:
    from docx import Document

    doc = Document()
    doc.add_paragraph("A simple paragraph.")
    doc.add_paragraph("A second simple paragraph.")
    doc.save(str(path))
    return path


def _inject_part(src: Path, dst: Path, part_name: str, body: bytes) -> Path:
    """Add a raw zip entry to a DOCX. Used to simulate the *presence* of
    features (footnotes.xml, header1.xml, …) without faking valid OOXML —
    the detector decides on presence, not validity."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.namelist():
            zout.writestr(item, zin.read(item))
        zout.writestr(part_name, body)
    return dst


def _rewrite_part(src: Path, dst: Path, part: str, transform) -> Path:
    """Apply ``transform(part_bytes) -> bytes`` to one part of a DOCX."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == part:
                data = transform(data)
            zout.writestr(item, data)
    return dst


def _rewrite_document_xml(src: Path, dst: Path, transform) -> Path:
    """Apply ``transform(document_xml_bytes) -> bytes`` to word/document.xml."""
    return _rewrite_part(src, dst, "word/document.xml", transform)


# ── _detect_docx_complexity ──────────────────────────────────────────────────


def test_simple_docx_has_no_complex_features(tmp_path):
    docx = _make_simple_docx(tmp_path / "simple.docx")
    flags = _detect_docx_complexity(docx)
    assert flags == {k: False for k in flags}
    assert not _docx_is_complex(flags)


def test_detects_footnotes(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _inject_part(simple, tmp_path / "with_footnotes.docx", "word/footnotes.xml", b"<x/>")
    flags = _detect_docx_complexity(docx)
    assert flags["footnotes"]
    assert _docx_is_complex(flags)


def test_detects_endnotes(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _inject_part(simple, tmp_path / "with_endnotes.docx", "word/endnotes.xml", b"<x/>")
    flags = _detect_docx_complexity(docx)
    assert flags["endnotes"]


def test_detects_headers(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _inject_part(simple, tmp_path / "with_header.docx", "word/header1.xml", b"<x/>")
    assert _detect_docx_complexity(docx)["headers"]


def test_detects_footers(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _inject_part(simple, tmp_path / "with_footer.docx", "word/footer1.xml", b"<x/>")
    assert _detect_docx_complexity(docx)["footers"]


def test_detects_ole_embeddings(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _inject_part(
        simple, tmp_path / "with_ole.docx", "word/embeddings/oleObject1.bin", b"\x00\x01\x02"
    )
    assert _detect_docx_complexity(docx)["ole"]


def test_detects_multi_section(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    # Two <w:sectPr> elements → multi-section layout.
    docx = _rewrite_document_xml(
        simple,
        tmp_path / "multi_section.docx",
        lambda xml: xml.replace(b"<w:sectPr", b"<w:sectPr/><w:sectPr", 1),
    )
    assert _detect_docx_complexity(docx)["sections"]


def test_detects_equations(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _rewrite_document_xml(
        simple,
        tmp_path / "equations.docx",
        lambda xml: xml.replace(b"<w:body>", b"<w:body><m:oMath><m:r/></m:oMath>", 1),
    )
    assert _detect_docx_complexity(docx)["equations"]


def test_detects_multilevel_lists(tmp_path):
    simple = _make_simple_docx(tmp_path / "base.docx")
    docx = _rewrite_document_xml(
        simple,
        tmp_path / "multilevel.docx",
        lambda xml: xml.replace(
            b"<w:body>",
            b'<w:body><w:p><w:pPr><w:numPr><w:ilvl w:val="2"/></w:numPr></w:pPr></w:p>',
            1,
        ),
    )
    assert _detect_docx_complexity(docx)["multilevel_lists"]


def test_an_unreadable_file_returns_no_complexity(tmp_path):
    flags = _detect_docx_complexity(tmp_path / "missing.docx")
    assert flags == {k: False for k in flags}
    assert not _docx_is_complex(flags)


def test_a_damaged_docx_is_refused_by_the_detector(tmp_path):
    """A ZIP whose document.xml can't be unpacked is the file's fault: a
    400 that names the next step, not a 500 from deep inside zipfile."""
    from app.converters.base import InvalidInputError

    for make in (
        _not_a_zip,
        _damaged_deflate,
        _newer_zip_version,
        _patched_data,
        _part_past_any_file,
    ):
        with pytest.raises(InvalidInputError) as exc:
            _detect_docx_complexity(make(tmp_path))
        assert exc.value.error_code == "docx_unreadable"


# ── _resolve_office_engine ───────────────────────────────────────────────────


def test_engine_auto_simple_doc_picks_mammoth():
    engine, warnings = _resolve_office_engine("auto", docx_is_complex=False, soffice_available=True)
    assert engine == "mammoth"
    assert warnings == []


def test_engine_auto_complex_doc_with_lo_picks_libreoffice():
    engine, warnings = _resolve_office_engine("auto", docx_is_complex=True, soffice_available=True)
    assert engine == "libreoffice"
    assert warnings == []


def test_engine_auto_complex_doc_without_lo_falls_back_with_warning():
    engine, warnings = _resolve_office_engine("auto", docx_is_complex=True, soffice_available=False)
    assert engine == "mammoth"
    assert "engine=mammoth_fallback" in warnings
    assert "reason=soffice_unavailable" in warnings


def test_engine_libreoffice_forced_without_lo_raises():
    """An operator who explicitly opts into LibreOffice must learn about a
    misconfigured worker — silent fallback would mask the wrong image
    being deployed."""
    with pytest.raises(RuntimeError, match="is on PATH"):
        _resolve_office_engine("libreoffice", docx_is_complex=False, soffice_available=False)


def test_engine_libreoffice_forced_with_lo_picks_libreoffice():
    engine, warnings = _resolve_office_engine(
        "libreoffice", docx_is_complex=False, soffice_available=True
    )
    assert engine == "libreoffice"
    assert warnings == []


def test_engine_mammoth_forced_ignores_complexity():
    engine, warnings = _resolve_office_engine(
        "mammoth", docx_is_complex=True, soffice_available=True
    )
    assert engine == "mammoth"
    assert warnings == []


def test_engine_value_is_case_insensitive():
    engine, _ = _resolve_office_engine("Mammoth", docx_is_complex=True, soffice_available=True)
    assert engine == "mammoth"
    engine, _ = _resolve_office_engine("LIBREOFFICE", docx_is_complex=False, soffice_available=True)
    assert engine == "libreoffice"


# ── DocxToPdfConverter routing (no actual rendering) ─────────────────────────


def test_converter_routes_complex_doc_to_libreoffice(tmp_path, monkeypatch):
    """When the detector flags complexity AND soffice is reachable,
    DocxToPdfConverter must invoke ``_convert_via_libreoffice`` and skip
    mammoth — verified by stubbing both functions."""
    from app.converters import document as doc_mod

    simple = _make_simple_docx(tmp_path / "base.docx")
    complex_docx = _inject_part(simple, tmp_path / "complex.docx", "word/footnotes.xml", b"<x/>")

    libreoffice_called = []
    mammoth_called = []

    def fake_lo(input_path, output_path, timeout_s):
        libreoffice_called.append((input_path, output_path, timeout_s))
        output_path.write_bytes(b"%PDF-1.4 fake")

    def fake_mammoth(input_path, output_path):
        mammoth_called.append((input_path, output_path))
        output_path.write_bytes(b"%PDF-1.4 fake")
        return False

    monkeypatch.setattr(doc_mod, "_convert_via_libreoffice", fake_lo)
    monkeypatch.setattr(doc_mod, "_convert_via_mammoth", fake_mammoth)
    monkeypatch.setattr(doc_mod, "_soffice_available", lambda: True)
    monkeypatch.setattr(doc_mod.shutil, "which", lambda name: "/usr/bin/soffice")

    converter = doc_mod.DocxToPdfConverter()
    out = tmp_path / "out.pdf"
    converter.convert(complex_docx, out)

    assert libreoffice_called, "LibreOffice path should have been invoked"
    assert not mammoth_called, "mammoth must not run when LibreOffice succeeds"
    assert converter.engine_used == "libreoffice"
    assert converter.warnings == []


def test_converter_falls_back_to_mammoth_with_warnings_when_no_soffice(tmp_path, monkeypatch):
    """Complex DOCX + no soffice on PATH → mammoth fallback + warnings."""
    from app.converters import document as doc_mod

    simple = _make_simple_docx(tmp_path / "base.docx")
    complex_docx = _inject_part(simple, tmp_path / "complex.docx", "word/header1.xml", b"<x/>")

    def fake_mammoth(input_path, output_path):
        output_path.write_bytes(b"%PDF-1.4 fake")
        return False  # had_warnings — not the same as the routing warnings

    monkeypatch.setattr(doc_mod, "_convert_via_mammoth", fake_mammoth)
    monkeypatch.setattr(doc_mod, "_soffice_available", lambda: False)

    converter = doc_mod.DocxToPdfConverter()
    out = tmp_path / "out.pdf"
    converter.convert(complex_docx, out)

    assert converter.engine_used == "mammoth"
    assert "engine=mammoth_fallback" in converter.warnings
    assert "reason=soffice_unavailable" in converter.warnings
    # The forced-mammoth path also names the simplified features so the
    # client can show a precise notice rather than a generic
    # "fidelity=reduced".
    assert any(w.startswith("simplified=headers") for w in converter.warnings)


def test_converter_runtime_error_in_auto_falls_back(tmp_path, monkeypatch):
    """If LibreOffice is on PATH but soffice exits non-zero (sick worker,
    broken profile, OOM), ``auto`` mode should still deliver a PDF via the
    mammoth fallback, at the cost of a routing warning."""
    from app.converters import document as doc_mod

    simple = _make_simple_docx(tmp_path / "base.docx")
    complex_docx = _inject_part(simple, tmp_path / "complex.docx", "word/footnotes.xml", b"<x/>")
    mammoth_called = []

    def fake_lo(input_path, output_path, timeout_s):
        raise RuntimeError("soffice exited with status 1")

    def fake_mammoth(input_path, output_path):
        mammoth_called.append(input_path)
        output_path.write_bytes(b"%PDF-1.4 fake")
        return False

    monkeypatch.setattr(doc_mod, "_convert_via_libreoffice", fake_lo)
    monkeypatch.setattr(doc_mod, "_convert_via_mammoth", fake_mammoth)
    monkeypatch.setattr(doc_mod, "_soffice_available", lambda: True)

    converter = doc_mod.DocxToPdfConverter()
    out = tmp_path / "out.pdf"
    converter.convert(complex_docx, out)

    assert converter.engine_used == "mammoth"
    assert "engine=mammoth_fallback" in converter.warnings
    assert "reason=soffice_runtime_error" in converter.warnings
    assert mammoth_called == [complex_docx]


def test_converter_runtime_error_propagates_under_forced_libreoffice(tmp_path, monkeypatch):
    """When the operator pins ``office_engine=libreoffice``, a runtime
    failure must propagate — silent fallback would hide a misconfigured
    image. The mammoth fallback is reserved for ``auto`` mode."""
    from app.converters import document as doc_mod
    from app.core.config import settings

    simple = _make_simple_docx(tmp_path / "simple.docx")

    def fake_lo(input_path, output_path, timeout_s):
        raise RuntimeError("soffice exited with status 1")

    monkeypatch.setattr(doc_mod, "_convert_via_libreoffice", fake_lo)
    monkeypatch.setattr(doc_mod, "_soffice_available", lambda: True)
    monkeypatch.setattr(settings, "office_engine", "libreoffice")

    converter = doc_mod.DocxToPdfConverter()
    out = tmp_path / "out.pdf"
    with pytest.raises(RuntimeError):
        converter.convert(simple, out)


# ── Unpacked size and the scan of document.xml ──────────────────────────────


def _docx_with_body(path: Path, body: str) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", f"<w:document><w:body>{body}</w:body></w:document>")
    return path


@pytest.fixture(scope="module")
def unpacked_too_large(tmp_path_factory) -> bytes:
    """A DOCX of about a megabyte whose ``word/document.xml`` unpacks past the limit."""
    from app.converters.document import _MAX_UNPACKED_BYTES

    path = tmp_path_factory.mktemp("bomb") / "bomb.docx"
    chunk = b" " * (1024 * 1024)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        with zf.open("word/document.xml", "w", force_zip64=True) as part:
            for _ in range(_MAX_UNPACKED_BYTES // len(chunk) + 1):
                part.write(chunk)
    return path.read_bytes()


@pytest.mark.parametrize("target", ["pdf", "txt"])
def test_a_docx_past_the_unpacked_limit_gets_a_400_that_names_the_next_step(
    client, auth_headers, unpacked_too_large, target
):
    res = client.post(
        "/api/v1/convert",
        headers=auth_headers,
        files={"file": ("bomb.docx", unpacked_too_large, "application/octet-stream")},
        data={"target_format": target},
    )
    assert res.status_code == 400
    assert res.headers["X-FileMorph-Error-Code"] == "file_too_complex"
    assert "save it as a PDF in Word" in res.json()["detail"]


@pytest.mark.parametrize("converter", ["DocxToPdfConverter", "DocxToTxtConverter"])
def test_a_docx_over_the_unpacked_limit_is_refused_before_anything_reads_it(
    tmp_path, monkeypatch, converter
):
    from app.converters import document
    from app.converters.base import InvalidInputError

    docx = _docx_with_body(tmp_path / "in.docx", "x" * 2000)
    monkeypatch.setattr(document, "_MAX_UNPACKED_BYTES", 1000)
    monkeypatch.setattr(document, "_is_docx", lambda path: pytest.fail("listed"))
    monkeypatch.setattr(document, "_detect_docx_complexity", lambda path: pytest.fail("read"))

    with pytest.raises(InvalidInputError) as exc:
        getattr(document, converter)().convert(docx, tmp_path / "out")
    assert exc.value.error_code == "file_too_complex"
    assert "too large to convert once unpacked" in str(exc.value)


def test_the_unpacked_limit_passes_a_docx_within_it_and_a_file_that_is_no_zip(tmp_path):
    from app.converters.document import _unpacked_within_limit

    assert _unpacked_within_limit(_docx_with_body(tmp_path / "in.docx", "x" * 2000))
    no_zip = tmp_path / "no.docx"
    no_zip.write_bytes(b"not a zip")
    assert _unpacked_within_limit(no_zip)


def test_insertion_refuses_a_word_file_over_the_unpacked_limit_before_libreoffice(
    tmp_path, monkeypatch
):
    from app.converters import document, pdf_insert

    docx = _docx_with_body(tmp_path / "in.docx", "x" * 2000)
    monkeypatch.setattr(document, "_MAX_UNPACKED_BYTES", 1000)
    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    monkeypatch.setattr(document, "_is_docx", lambda path: pytest.fail("listed"))
    monkeypatch.setattr(document, "_convert_via_libreoffice", lambda *a, **k: pytest.fail("ran"))

    with pytest.raises(pdf_insert.WordNotConvertedError, match="too large once unpacked"):
        pdf_insert.word_to_pdf(docx, tmp_path / "out.pdf")


@pytest.mark.parametrize("chunk_bytes", [1, 3, 7, 4096])
def test_the_scan_counts_tags_split_between_chunks_once(tmp_path, monkeypatch, chunk_bytes):
    from app.converters import document

    monkeypatch.setattr(document, "_SCAN_CHUNK_BYTES", chunk_bytes)
    two = '<w:sectPr/>ä<w:p/><w:sectPr/><m:oMath/><w:ilvl w:val="2"/>'
    flags = _detect_docx_complexity(_docx_with_body(tmp_path / "two.docx", two))
    assert flags["sections"] and flags["equations"] and flags["multilevel_lists"]

    one = '<w:p>ä</w:p><w:sectPr/><w:ilvl w:val="0"/>'
    flags = _detect_docx_complexity(_docx_with_body(tmp_path / "one.docx", one))
    assert not (flags["sections"] or flags["equations"] or flags["multilevel_lists"])


def test_the_scan_takes_time_in_step_with_the_text():
    from app.converters.document import _scan_document_xml

    start = time.perf_counter()
    assert _scan_document_xml(io.BytesIO(b"<w:ilvl" * 32_000)) == (0, False, False)
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("packing", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_part_packed_in_a_way_word_does_not_use_is_refused(tmp_path, packing):
    from app.converters.document import _unpacked_within_limit

    src = tmp_path / "in.docx"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>", compress_type=packing)
    assert not _unpacked_within_limit(src)


# ── Damaged files and files that are no Word document ───────────────────────


def _not_a_zip(folder: Path) -> Path:
    """What a password-protected Word file is: an OLE container, no ZIP."""
    path = folder / "protected.docx"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)
    return path


def _rtf(folder: Path) -> Path:
    path = folder / "letter.docx"
    path.write_bytes(b"{\\rtf1 hello}")
    return path


def _zip_without_document(folder: Path) -> Path:
    """A ZIP that holds no ``word/document.xml``, a workbook say."""
    path = folder / "workbook.docx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
    return path


def _central_entry(data: bytes, name: str) -> int:
    """Where the directory entry of the part ``name`` starts in ``data``."""
    return data.index(name.encode(), data.index(b"PK\x01\x02")) - 46


def _damaged_deflate(folder: Path) -> Path:
    """A Word document whose packed ``word/document.xml`` is damaged midway."""
    good = _make_simple_docx(folder / "good.docx")
    data = bytearray(good.read_bytes())
    with zipfile.ZipFile(good) as zf:
        info = zf.getinfo("word/document.xml")
    assert info.compress_size > 40, "too short to damage — test setup bug"
    name_len, extra_len = struct.unpack_from("<HH", data, info.header_offset + 26)
    start = info.header_offset + 30 + name_len + extra_len
    for i in range(start + 5, start + 25):
        data[i] ^= 0xFF
    path = folder / "damaged.docx"
    path.write_bytes(bytes(data))
    return path


def _bad_xml(folder: Path) -> Path:
    """A Word document whose ``word/document.xml`` stops halfway."""
    good = _make_simple_docx(folder / "good.docx")
    return _rewrite_document_xml(good, folder / "bad_xml.docx", lambda xml: xml[: len(xml) // 2])


def _bad_name(folder: Path) -> Path:
    """A Word document with a part whose name is flagged UTF-8 but isn't:
    listing the ZIP raises UnicodeDecodeError."""
    good = _make_simple_docx(folder / "good.docx")
    data = bytearray(
        _inject_part(good, folder / "named.docx", "word/media/ab.bin", b"x").read_bytes()
    )
    entry = _central_entry(data, "word/media/ab.bin")
    flags = struct.unpack_from("<H", data, entry + 8)[0]
    struct.pack_into("<H", data, entry + 8, flags | 0x800)
    data[entry + 46 + 11 : entry + 46 + 13] = b"\xff\xfe"
    path = folder / "bad_name.docx"
    path.write_bytes(bytes(data))
    return path


def _encrypted_part(folder: Path) -> Path:
    """A Word document whose ``word/document.xml`` is flagged as encrypted:
    zipfile won't unpack it without a password."""
    good = _make_simple_docx(folder / "good.docx")
    data = bytearray(good.read_bytes())
    entry = _central_entry(data, "word/document.xml")
    flags = struct.unpack_from("<H", data, entry + 8)[0]
    struct.pack_into("<H", data, entry + 8, flags | 0x1)
    path = folder / "encrypted.docx"
    path.write_bytes(bytes(data))
    return path


def _flag_document_xml(folder: Path, name: str, *, version: int = 0, flag: int = 0) -> Path:
    """A Word document whose directory entry for ``word/document.xml`` says
    it needs ZIP ``version`` (in tenths) or has ``flag`` set."""
    good = _make_simple_docx(folder / "good.docx")
    data = bytearray(good.read_bytes())
    entry = _central_entry(data, "word/document.xml")
    if version:
        struct.pack_into("<H", data, entry + 6, version)
    flags = struct.unpack_from("<H", data, entry + 8)[0]
    struct.pack_into("<H", data, entry + 8, flags | flag)
    path = folder / name
    path.write_bytes(bytes(data))
    return path


def _newer_zip_version(folder: Path) -> Path:
    """A part said to need ZIP version 6.4: zipfile won't even list the ZIP
    (NotImplementedError)."""
    return _flag_document_xml(folder, "zip64.docx", version=64)


def _patched_data(folder: Path) -> Path:
    """``word/document.xml`` flagged as patched data (bit 5): zipfile won't
    unpack it (NotImplementedError)."""
    return _flag_document_xml(folder, "patched.docx", flag=0x20)


def _part_before_the_file(folder: Path) -> Path:
    """A ZIP whose directory says its parts up to ``word/document.xml``
    start before the file does: zipfile seeks there (OSError)."""
    good = _make_simple_docx(folder / "good.docx")
    with zipfile.ZipFile(good) as zf:
        shift = zf.getinfo("word/document.xml").header_offset + 1
    data = bytearray(good.read_bytes())
    end = data.rindex(b"PK\x05\x06")
    struct.pack_into("<I", data, end + 16, struct.unpack_from("<I", data, end + 16)[0] + shift)
    path = folder / "before.docx"
    path.write_bytes(bytes(data))
    return path


def _part_past_any_file(folder: Path) -> Path:
    """A ZIP whose directory says, in a ZIP64 field, that
    ``word/document.xml`` starts at an offset no file reaches: zipfile seeks
    there (ValueError)."""
    good = _make_simple_docx(folder / "good.docx")
    data = bytearray(good.read_bytes())
    entry = _central_entry(data, "word/document.xml")
    name_length, extra_length = struct.unpack_from("<HH", data, entry + 28)
    struct.pack_into("<H", data, entry + 30, extra_length + 12)
    struct.pack_into("<I", data, entry + 42, 0xFFFFFFFF)  # the offset is in the ZIP64 field
    extra = entry + 46 + name_length
    data[extra:extra] = struct.pack("<HHQ", 0x0001, 8, 2**64 - 16)
    end = data.rindex(b"PK\x05\x06")
    struct.pack_into("<I", data, end + 12, struct.unpack_from("<I", data, end + 12)[0] + 12)
    path = folder / "past.docx"
    path.write_bytes(bytes(data))
    return path


def _link_without_target(folder: Path) -> Path:
    """A Word document with a link between parts that has no target:
    python-docx joins the path with None (TypeError)."""
    return _rewrite_part(
        _make_simple_docx(folder / "good.docx"),
        folder / "no-target.docx",
        "word/_rels/document.xml.rels",
        lambda rels: rels.replace(
            b"</Relationships>",
            b'<Relationship Id="rId99" Type="http://example.invalid/x"/></Relationships>',
        ),
    )


_W = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)


def _no_body(folder: Path) -> Path:
    """A Word document whose ``word/document.xml`` has no body."""
    good = _make_simple_docx(folder / "good.docx")
    return _rewrite_document_xml(
        good, folder / "no_body.docx", lambda xml: f"<w:document {_W}/>".encode()
    )


def _many_parts(folder: Path, count: int) -> Path:
    path = folder / "many.docx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        for i in range(count):
            zf.writestr(f"p/{i:05}", b"")
    return path


def test_a_zip_directory_past_its_limit_is_refused_before_zipfile_lists_it(tmp_path, monkeypatch):
    from app.converters import document

    docx = _many_parts(tmp_path, 20)
    monkeypatch.setattr(document, "_MAX_DIRECTORY_BYTES", 500)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: pytest.fail("listed"))
    assert not document._unpacked_within_limit(docx)


def test_tens_of_thousands_of_parts_are_refused_and_word_stays_far_below(tmp_path):
    """Word's own directory takes a few kilobytes; a megabyte holds tens of
    thousands of empty parts, each an object in the app process."""
    from app.converters import document
    from app.converters.base import InvalidInputError

    assert document._directory_bytes(_make_simple_docx(tmp_path / "word.docx")) < 10_000
    with pytest.raises(InvalidInputError) as exc:
        document.DocxToPdfConverter().convert(_many_parts(tmp_path, 25_000), tmp_path / "out")
    assert exc.value.error_code == "file_too_complex"


@pytest.mark.parametrize("converter", ["DocxToPdfConverter", "DocxToTxtConverter"])
def test_an_encrypted_part_is_refused_before_anything_unpacks_it(tmp_path, converter):
    from app.converters import document
    from app.converters.base import InvalidInputError

    with pytest.raises(InvalidInputError) as exc:
        getattr(document, converter)().convert(_encrypted_part(tmp_path), tmp_path / "out")
    assert exc.value.error_code == "file_too_complex"


@pytest.mark.parametrize("make", [_not_a_zip, _rtf, _zip_without_document])
def test_a_file_that_is_no_docx_is_refused_before_anything_reads_it(tmp_path, monkeypatch, make):
    """LibreOffice picks its importer from the content: a renamed RTF, DOC or
    HTML file would come back as a PDF of something else."""
    import docx as python_docx

    from app.converters import document
    from app.converters.base import InvalidInputError

    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    for engine in ("_convert_via_libreoffice", "_convert_via_mammoth"):
        monkeypatch.setattr(document, engine, lambda *a, **k: pytest.fail("converted"))
    monkeypatch.setattr(python_docx, "Document", lambda *a, **k: pytest.fail("read"))
    src = make(tmp_path)
    for converter in (document.DocxToPdfConverter(), document.DocxToTxtConverter()):
        with pytest.raises(InvalidInputError) as exc:
            converter.convert(src, tmp_path / "out")
        assert exc.value.error_code == "docx_unreadable"
        assert "save it as a .docx" in str(exc.value)


def _main_part_named_otherwise(folder: Path) -> Path:
    """A Word document whose main part is ``word/document2.xml``, with its
    links and content type to match."""
    good = _make_simple_docx(folder / "good.docx")
    path = folder / "document2.docx"
    renamed = {
        "word/document.xml": "word/document2.xml",
        "word/_rels/document.xml.rels": "word/_rels/document2.xml.rels",
    }
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name in ("_rels/.rels", "[Content_Types].xml"):
                data = data.replace(b"word/document.xml", b"word/document2.xml")
            dst.writestr(renamed.get(name, name), data)
    return path


def test_a_docx_whose_main_part_has_another_name_is_converted(tmp_path):
    """The main part need not be called word/document.xml: python-docx and
    mammoth find it through the document's links, and the check before them
    lets it through."""
    from app.converters import document

    src = _main_part_named_otherwise(tmp_path)
    document._check_word_file(src)
    document.DocxToTxtConverter().convert(src, tmp_path / "out.txt")
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").startswith("A simple paragraph.")
    document._DocxToHtmlBody().convert(src, tmp_path / "out.html")
    assert "A simple paragraph." in (tmp_path / "out.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "make",
    [
        _damaged_deflate,
        _bad_xml,
        _bad_name,
        _newer_zip_version,
        _patched_data,
        _part_before_the_file,
        _part_past_any_file,
        _no_body,
        _link_without_target,
    ],
)
def test_a_damaged_docx_gets_a_400_from_each_step_that_reads_it(tmp_path, make):
    """python-docx (DOCX → TXT) and mammoth (the step before WeasyPrint) raise
    zlib, XML, decoding, ZIP-feature, seek, missing-body and missing-target
    errors of their own: each is the file's fault."""
    from app.converters import document
    from app.converters.base import InvalidInputError

    src = make(tmp_path)
    for convert in (document.DocxToTxtConverter().convert, document._DocxToHtmlBody().convert):
        with pytest.raises(InvalidInputError) as exc:
            convert(src, tmp_path / "out")
        assert exc.value.error_code == "docx_unreadable"


def test_a_link_to_a_missing_part_gets_a_400_from_mammoth(tmp_path):
    """mammoth looks up where a link points; a link to a relationship the
    document doesn't have raises KeyError."""
    from app.converters import document
    from app.converters.base import InvalidInputError

    body = '<w:p><w:hyperlink r:id="rId99"><w:r><w:t>x</w:t></w:r></w:hyperlink></w:p>'
    src = _rewrite_document_xml(
        _make_simple_docx(tmp_path / "good.docx"),
        tmp_path / "dangling.docx",
        lambda xml: f"<w:document {_W}><w:body>{body}</w:body></w:document>".encode(),
    )
    with pytest.raises(InvalidInputError) as exc:
        document._DocxToHtmlBody().convert(src, tmp_path / "out")
    assert exc.value.error_code == "docx_unreadable"


def _nested(folder: Path, levels: int) -> Path:
    """A Word document whose paragraph sits in ``levels`` content controls,
    one inside the other."""
    body = (
        "<w:sdt><w:sdtContent>" * levels
        + "<w:p><w:r><w:t>A simple paragraph.</w:t></w:r></w:p>"
        + "</w:sdtContent></w:sdt>" * levels
    )
    return _rewrite_document_xml(
        _make_simple_docx(folder / "good.docx"),
        folder / f"nested{levels}.docx",
        lambda xml: f"<w:document {_W}><w:body>{body}</w:body></w:document>".encode(),
    )


def test_a_docx_nested_too_deeply_for_mammoth_gets_a_400(tmp_path):
    """mammoth follows a document one level inside the other: content nested
    deep enough takes more levels than Python allows, in the child process
    too. A few levels deep convert."""
    from app.converters import document
    from app.converters.base import InvalidInputError

    step = document._DocxToHtmlBody()
    with pytest.raises(InvalidInputError) as exc:
        document._html_for_pdf(step, _nested(tmp_path, 2000), tmp_path / "out.pdf")
    assert exc.value.error_code == "file_too_complex"
    assert "nested too deeply" in str(exc.value)
    html = document._html_for_pdf(step, _nested(tmp_path, 20), tmp_path / "out.pdf")
    assert "A simple paragraph." in html


def _chain(folder: Path, parts: int) -> Path:
    """A Word document whose main part links to a part that links to the
    next, ``parts`` long."""
    link = '<Relationship Id="rId{}" Type="http://example.invalid/next" Target="p{}.xml"/>'
    good = _make_simple_docx(folder / "good.docx")
    path = folder / f"chain{parts}.docx"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>", f"{link.format(99, 1)}</Relationships>".encode()
                )
            dst.writestr(name, data)
        for i in range(1, parts + 1):
            dst.writestr(f"word/p{i}.xml", "<x/>")
            if i < parts:
                dst.writestr(
                    f"word/_rels/p{i}.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                    f'relationships">{link.format(1, i + 1)}</Relationships>',
                )
    return path


def test_a_docx_whose_parts_link_in_a_long_chain_gets_a_400(tmp_path):
    """python-docx follows the links between parts one level inside the
    other: a chain of about a thousand parts (a few hundred kilobytes) takes
    more levels than Python allows, in the child process too. A short chain
    converts."""
    from app.converters import document
    from app.converters.base import InvalidInputError

    out = tmp_path / "out.txt"
    with pytest.raises(InvalidInputError) as exc:
        document.DocxToTxtConverter().run(_chain(tmp_path, 2000), out, max_output_bytes=10**7)
    assert exc.value.error_code == "file_too_complex"
    assert "nested too deeply" in str(exc.value)
    document.DocxToTxtConverter().run(_chain(tmp_path, 20), out, max_output_bytes=10**7)
    assert out.read_text(encoding="utf-8").startswith("A simple paragraph.")


def test_insertion_refuses_a_zip_that_zipfile_cannot_read_before_libreoffice(tmp_path, monkeypatch):
    """A ZIP version zipfile doesn't read is no .docx to insert: a 400, not a
    500 from the limit check."""
    from app.converters import document, pdf_insert

    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    monkeypatch.setattr(document, "_convert_via_libreoffice", lambda *a, **k: pytest.fail("ran"))

    with pytest.raises(pdf_insert.WordNotConvertedError, match="isn't a Word document"):
        pdf_insert.word_to_pdf(_newer_zip_version(tmp_path), tmp_path / "out.pdf")


@pytest.mark.parametrize("make", [_bad_xml, _part_past_any_file, _link_without_target])
@pytest.mark.parametrize("target", ["pdf", "txt"])
def test_a_damaged_docx_gets_a_400_that_names_the_next_step(
    client, auth_headers, tmp_path, monkeypatch, target, make
):
    """The refusal comes back with its code, from the child process too."""
    import sys
    import types

    from app.core.config import settings

    # WeasyPrint needs Pango; the file is refused before it would render.
    monkeypatch.setitem(
        sys.modules, "weasyprint", types.SimpleNamespace(HTML=lambda **k: pytest.fail("rendered"))
    )
    monkeypatch.setattr(settings, "office_engine", "mammoth")
    res = client.post(
        "/api/v1/convert",
        headers=auth_headers,
        files={"file": ("in.docx", make(tmp_path).read_bytes(), "application/octet-stream")},
        data={"target_format": target},
    )
    assert res.status_code == 400
    assert res.headers["X-FileMorph-Error-Code"] == "docx_unreadable"
    assert "save it as a .docx" in res.json()["detail"]
