# SPDX-License-Identifier: AGPL-3.0-or-later
"""NEU-C.1.b: ghostscript-backed re-render path of PdfToPdfaConverter.

Exercises the upgrade path that closes the "fonts must be embedded"
gap in the markup-only slice. Pinned behaviours:

1. After re-render, every font referenced from the page tree carries
   a ``/FontFile*`` byte stream — i.e. nothing is left as a bare
   standard-14 reference.
2. When the gs invocation fails (simulated subprocess error), the
   converter falls back to the markup-only path and still produces
   a valid output — the gs path is opportunistic, not load-bearing.
3. On Linux, a gs run that writes past its file size limit is
   stopped (SIGXFSZ), and one under a memory limit too small for it
   fails; both take the same markup-only path.
4. gs exits 0 on most damaged PDFs, and without an image that takes
   more memory to decode than it has. When pages or images are missing
   from its result, the PDF/A is made from the original.
5. On Linux, a gs run past the limit on its temporary files, where it
   unpacks the PDFs of a portfolio, is stopped too. A portfolio that gs
   fails on is refused.

The PDF/A markers and the stripping of forbidden surfaces after the gs
round-trip are pinned in test_pdfa.py: its ``converted`` fixture takes
this path wherever Ghostscript is installed, as in CI.

Skips
-----
* Windows: pikepdf's bundled qpdf DLL conflicts with the auth-route's
  native deps when imported in the same process. Linux CI and Linux
  production are unaffected. (Same conftest interaction as
  ``test_pdfa.py``.)
* Hosts without ``gs``/``gswin64c`` on PATH: the gs path can't run,
  so the gs-specific assertions would be meaningless. The fallback
  test (2) is also gated on gs availability because it patches the
  gs entry-point — without gs ``is_available()`` returns False at
  import time and the orchestrator never enters the gs branch in the
  first place, making the patch a no-op.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

# See module docstring for why both gates apply.
pytestmark = [
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="pikepdf qpdf DLL conflicts with auth-route native deps on Windows; "
        "Linux CI + production are unaffected.",
    ),
    pytest.mark.skipif(
        shutil.which("gs") is None
        and shutil.which("gswin64c") is None
        and shutil.which("gswin32c") is None,
        reason="ghostscript not on PATH; markup-only path is covered by test_pdfa.py",
    ),
]

from app.converters.base import InvalidInputError  # noqa: E402
from app.converters.pdfa import PdfToPdfaConverter  # noqa: E402


@pytest.fixture
def simple_pdf(tmp_path) -> Path:
    """Build a small PDF with a Helvetica draw call.

    Helvetica is one of PDF's standard 14 fonts — reportlab references
    it by name without embedding glyph data. That is exactly the
    "fonts not embedded" failure mode PDF/A-2b rejects, and what
    NEU-C.1.b's gs re-render is meant to fix."""
    path = tmp_path / "source.pdf"
    c = canvas.Canvas(str(path))
    c.setFont("Helvetica", 14)
    c.drawString(72, 720, "FileMorph PDF/A re-render fixture")
    c.drawString(72, 700, "Two lines, standard-14 reference only.")
    c.showPage()
    c.save()
    return path


def _all_fonts_have_embedded_program(pdf) -> tuple[int, int]:
    """Walk page resources and report (total_fonts, embedded_fonts).

    A font is considered embedded if its ``/FontDescriptor`` carries
    a ``/FontFile``, ``/FontFile2`` (TrueType), or ``/FontFile3``
    (OpenType / Type 1C) stream. Fonts without a descriptor or
    without a font-file entry are the standard-14 references that
    PDF/A-2b rejects."""
    total = 0
    embedded = 0
    for page in pdf.pages:
        resources = page.get("/Resources")
        if resources is None:
            continue
        fonts = resources.get("/Font")
        if fonts is None:
            continue
        for _name, font in fonts.items():
            total += 1
            descriptor = font.get("/FontDescriptor")
            if descriptor is None:
                continue
            if any(k in descriptor for k in ("/FontFile", "/FontFile2", "/FontFile3")):
                embedded += 1
    return total, embedded


def test_rerender_embeds_all_fonts(simple_pdf, tmp_path):
    """Every font reference in the output has its glyph program
    embedded. Without the gs pass, reportlab's Helvetica reference
    would come through as a bare standard-14 entry — gs subset-embeds
    it as part of the PDF/A-2 conversion."""
    pikepdf = pytest.importorskip("pikepdf")
    out = tmp_path / "rerendered.pdf"
    PdfToPdfaConverter().convert(simple_pdf, out)

    with pikepdf.open(str(out)) as pdf:
        total, embedded = _all_fonts_have_embedded_program(pdf)

    assert total > 0, "no fonts found in output — fixture or extractor broke"
    assert embedded == total, (
        f"{embedded}/{total} fonts embedded; PDF/A-2b requires every font to ship its glyph program"
    )


def test_ghostscript_failure_falls_back_to_markup(monkeypatch, simple_pdf, tmp_path):
    """Simulate a gs subprocess failure and confirm the converter
    still emits a valid PDF/A-2b output via the markup-only path."""
    from app.converters import _ghostscript as gs_mod

    pikepdf = pytest.importorskip("pikepdf")

    def boom(*args, **kwargs):
        raise gs_mod.GhostscriptError("simulated subprocess failure")

    monkeypatch.setattr(gs_mod, "rerender_to_pdfa", boom)

    out = tmp_path / "fallback.pdf"
    PdfToPdfaConverter().convert(simple_pdf, out)

    # The output is markup-only — markers present, but fonts are NOT
    # required to be embedded (that's the gap gs would have closed).
    with pikepdf.open(str(out)) as pdf:
        with pdf.open_metadata() as meta:
            assert meta.get("pdfaid:part") == "2"
            assert meta.get("pdfaid:conformance") == "B"
        assert pdf.Root.get("/OutputIntents") is not None


@pytest.mark.skipif(sys.platform != "linux", reason="gs's limits apply on Linux")
@pytest.mark.parametrize(
    ("limit", "value", "ending"),
    [
        ("_FILE_LIMIT_BYTES", 4096, "ghostscript stopped by SIGXFSZ"),
        # Too little for gs to start. It names no reason for that, nor for an
        # allocation that fails later on, so only the generic ending shows.
        ("_MEMORY_LIMIT_BYTES", 32 * 1024 * 1024, "ghostscript failed (ghostscript "),
        # The app's own PDF/A prefix is past this one, so the first look stops gs.
        ("_TEMP_LIMIT_BYTES", 1, "ghostscript stopped at the limit on its temporary files"),
    ],
    ids=["file-size", "memory", "temporary-files"],
)
def test_ghostscript_at_one_of_its_limits_falls_back_to_markup(
    monkeypatch, simple_pdf, tmp_path, caplog, limit, value, ending
):
    """A real gs run, stopped at one of its limits."""
    from app.converters import _ghostscript as gs_mod

    pikepdf = pytest.importorskip("pikepdf")
    monkeypatch.setattr(gs_mod, limit, value)
    out = tmp_path / "fallback.pdf"
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(simple_pdf, out)
    assert ending in caplog.text
    assert "mode=markup" in caplog.text
    with pikepdf.open(str(out)) as pdf, pdf.open_metadata() as meta:
        assert meta.get("pdfaid:conformance") == "B"


def _numbered_pages(count: int):
    """A PDF whose pages read "Page 1", "Page 2" and so on."""
    import pikepdf
    from pikepdf import Dictionary, Name

    pdf = pikepdf.new()
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
    for number in range(1, count + 1):
        page = pdf.add_blank_page(page_size=(200, 200))
        page.obj.Resources = Dictionary(Font=Dictionary(F1=font))
        page.obj.Contents = pdf.make_stream(b"BT /F1 14 Tf 20 100 Td (Page %d) Tj ET" % number)
    return pdf


def _add_image(pdf, data: bytes, filter_name: str, side: int) -> None:
    """Draw an image of ``side`` x ``side`` pixels on the first page, below its text."""
    from pikepdf import Array, Dictionary, Name

    page = pdf.pages[0].obj
    image = pdf.make_stream(data, Width=side, Height=side, BitsPerComponent=8)
    image.Type, image.Subtype = Name.XObject, Name.Image
    image.ColorSpace, image.Filter = Name.DeviceRGB, Name(filter_name)
    page.Resources.XObject = Dictionary(Im=image)
    page.Contents = Array([page.Contents, pdf.make_stream(b"q 90 0 0 90 20 5 cm /Im Do Q")])


def _drop_the_type_above_pages(pdf, first: int) -> None:
    """Move the pages from index ``first`` on below a node without /Type."""
    from pikepdf import Array, Dictionary

    tree = pdf.Root.Pages
    kids = list(tree.Kids)
    moved = kids[first:]
    node = pdf.make_indirect(Dictionary(Parent=tree, Kids=Array(moved), Count=len(moved)))
    for page in moved:
        page.Parent = node
    tree.Kids = Array([*kids[:first], node])


def _put_a_number_among_the_pages(pdf) -> None:
    pdf.Root.Pages.Kids.insert(1, 7)


def _break_the_contents_of_a_page(pdf) -> None:
    from pikepdf import Name

    pdf.pages[1].obj.Contents = pdf.make_stream(b"no deflate data", Filter=Name.FlateDecode)


def _add_a_broken_image(pdf) -> None:
    _add_image(pdf, b"\xff\xd8\xff\xe0 no JPEG", "/DCTDecode", 50)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda pdf: _drop_the_type_above_pages(pdf, 1), "pages"),  # gs says nothing
        (lambda pdf: _drop_the_type_above_pages(pdf, 0), "No pages will be processed"),
        (_put_a_number_among_the_pages, "Couldn't get page info"),
        (_break_the_contents_of_a_page, "Page drawing error occurred"),
        (_add_a_broken_image, "recoverable image error"),
    ],
    ids=["pages-silently", "all-pages", "page-tree", "page-contents", "image"],
)
def test_the_original_is_used_when_ghostscript_leaves_content_out(tmp_path, caplog, damage, reason):
    pikepdf = pytest.importorskip("pikepdf")
    pdf = _numbered_pages(3)
    damage(pdf)
    src, out = tmp_path / "damaged.pdf", tmp_path / "out.pdf"
    pdf.save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    assert f"ghostscript left content out ({reason}); using markup-only path" in caplog.text
    with pikepdf.open(str(out)) as result:
        assert len(result.pages) == 3
        assert b"(Page 3)" in result.pages[2].Contents.read_bytes()


@pytest.mark.skipif(sys.platform != "linux", reason="gs's limits apply on Linux")
@pytest.mark.parametrize(("side", "mode"), [(50, "rerender"), (5000, "markup")])
def test_an_image_too_large_for_ghostscripts_memory_limit_is_kept(
    monkeypatch, tmp_path, caplog, side, mode
):
    """gs needs memory for the whole of a JPEG 2000 image. Past its limit it
    draws the page without the image and exits 0. The limit is lowered here:
    the real one takes an image like 14,000 x 14,000 pixels."""
    from app.converters import _ghostscript as gs_mod

    pikepdf = pytest.importorskip("pikepdf")
    monkeypatch.setattr(gs_mod, "_MEMORY_LIMIT_BYTES", 192 * 1024 * 1024)
    jpeg_2000 = io.BytesIO()
    Image.new("RGB", (side, side), (200, 30, 90)).save(jpeg_2000, "JPEG2000")
    pdf = _numbered_pages(1)
    _add_image(pdf, jpeg_2000.getvalue(), "/JPXDecode", side)
    src, out = tmp_path / "scan.pdf", tmp_path / "out.pdf"
    pdf.save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    assert f"mode={mode}" in caplog.text
    if mode == "markup":
        assert "ghostscript left content out (recoverable image error)" in caplog.text
        with pikepdf.open(str(out)) as result:
            image = result.pages[0].Resources.XObject.Im
            assert image.read_raw_bytes() == jpeg_2000.getvalue()
    else:
        assert "left content out" not in caplog.text


def _make_portfolio(pdf, files: dict[str, bytes]) -> None:
    """Turn ``pdf`` into a portfolio of ``files``, with its pages as the cover."""
    import pikepdf

    for name, content in files.items():
        pdf.attachments[name] = pikepdf.AttachedFileSpec(pdf, content, filename=name)
    pdf.Root.Collection = pikepdf.Dictionary(Type=pikepdf.Name.Collection)


def _saved(pdf, **options) -> bytes:
    content = io.BytesIO()
    pdf.save(content, **options)
    return content.getvalue()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (lambda: b"%PDF-1.4\nno objects here\n", "Could not read the PDF"),
        (lambda: _saved(_numbered_pages(0)), "The PDF has no pages"),
    ],
    ids=["only-a-header", "no-pages"],
)
def test_a_pdf_without_a_page_is_refused(tmp_path, caplog, content, message):
    """gs makes one blank page of it and exits 0."""
    pytest.importorskip("pikepdf")
    src = tmp_path / "in.pdf"
    src.write_bytes(content())
    with pytest.raises(InvalidInputError, match=message):
        PdfToPdfaConverter().convert(src, tmp_path / "out.pdf")
    assert "(No pages will be processed); the original can't be used" in caplog.text


def test_a_portfolio_keeps_the_pages_of_the_pdfs_in_it(tmp_path, caplog):
    """gs renders the PDFs in a portfolio, not its cover page. Its result is
    used even without an image it can't read: PDF/A-2b made from the original
    has no embedded files, so only the cover page would be left."""
    pikepdf = pytest.importorskip("pikepdf")
    damaged, portfolio = _numbered_pages(2), _numbered_pages(1)
    _add_a_broken_image(damaged)
    _make_portfolio(portfolio, {"a.pdf": _saved(_numbered_pages(2)), "b.pdf": _saved(damaged)})
    src, out = tmp_path / "portfolio.pdf", tmp_path / "out.pdf"
    portfolio.save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    assert "(recoverable image error); using its result, which has more pages" in caplog.text
    with pikepdf.open(str(out)) as result:
        assert len(result.pages) == 4


def _portfolio_with_a_pdf_under_ten_names():
    pdf, portfolio = _numbered_pages(20), _numbered_pages(1)
    pdf.Root.Noise = pdf.make_stream(os.urandom(2**20))
    _make_portfolio(portfolio, {"0.pdf": _saved(pdf)})
    for number in range(1, 10):
        portfolio.attachments[f"{number}.pdf"] = portfolio.attachments["0.pdf"]
    return portfolio


def _portfolio_of_portfolios():
    inner, outer = _numbered_pages(1), _numbered_pages(1)
    _make_portfolio(inner, {f"{number}.pdf": _saved(_numbered_pages(10)) for number in range(10)})
    _make_portfolio(outer, {f"{number}.pdf": _saved(inner) for number in range(2)})
    return outer


@pytest.mark.skipif(sys.platform != "linux", reason="gs's limits apply on Linux")
@pytest.mark.parametrize(
    ("make", "limit", "value", "ending"),
    [
        (_portfolio_with_a_pdf_under_ten_names, "_TEMP_LIMIT_BYTES", 5 * 2**20, "stopped at"),
        (_portfolio_of_portfolios, "_TEMP_LIMIT_FILES", 12, "stopped at"),
        (_portfolio_with_a_pdf_under_ten_names, "_FILE_LIMIT_BYTES", 2**19, "stopped by SIGXFSZ"),
        # Too little for gs to start, so it ends by itself (see above).
        (_portfolio_of_portfolios, "_MEMORY_LIMIT_BYTES", 32 * 2**20, ""),
    ],
    ids=["temporary-files-size", "temporary-files-number", "file-size", "memory"],
)
def test_a_portfolio_is_refused_when_ghostscript_fails_on_it(
    monkeypatch, tmp_path, caplog, make, limit, value, ending
):
    """The limits are lowered here. With the real ones, all 200 pages of the
    PDFs in the same portfolio are in the PDF/A."""
    from app.converters import _ghostscript as gs_mod

    pikepdf = pytest.importorskip("pikepdf")
    src, out = tmp_path / "portfolio.pdf", tmp_path / "out.pdf"
    make().save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)
    assert "mode=rerender" in caplog.text
    with pikepdf.open(str(out)) as result:
        assert len(result.pages) == 200
    out.unlink()

    monkeypatch.setattr(gs_mod, limit, value)
    with pytest.raises(InvalidInputError, match="Save the files in it separately") as refusal:
        PdfToPdfaConverter().convert(src, out)
    assert refusal.value.error_code == "file_too_complex"
    assert f"ghostscript failed (ghostscript {ending}" in caplog.text
    assert "portfolio refused" in caplog.text
    assert list(tmp_path.iterdir()) == [src]


def test_a_portfolio_keeps_its_cover_when_no_pdf_in_it_opens(tmp_path, caplog):
    """gs writes one blank page for it and exits 0."""
    pikepdf = pytest.importorskip("pikepdf")
    portfolio = _numbered_pages(1)
    password = pikepdf.Encryption(owner="owner", user="user")
    _make_portfolio(portfolio, {"a.pdf": _saved(_numbered_pages(2), encryption=password)})
    src, out = tmp_path / "portfolio.pdf", tmp_path / "out.pdf"
    portfolio.save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    assert "(No pages will be processed); using markup-only path" in caplog.text
    with pikepdf.open(str(out)) as result:
        assert b"(Page 1)" in result.pages[0].Contents.read_bytes()


def test_a_portfolio_without_pdfs_keeps_its_own_pages(tmp_path, caplog):
    """gs renders the portfolio's own pages then, so what it leaves out of
    them counts as in any other PDF."""
    pikepdf = pytest.importorskip("pikepdf")
    portfolio = _numbered_pages(2)
    _add_a_broken_image(portfolio)
    _make_portfolio(portfolio, {"notes.txt": b"no PDF"})
    src, out = tmp_path / "portfolio.pdf", tmp_path / "out.pdf"
    portfolio.save(str(src))
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    assert "(recoverable image error); using markup-only path" in caplog.text
    with pikepdf.open(str(out)) as result:
        assert "/Im" in result.pages[0].Resources.XObject
        assert len(result.pages) == 2
