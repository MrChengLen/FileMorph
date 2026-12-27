# SPDX-License-Identifier: AGPL-3.0-or-later
"""NEU-C.1.a: PDF/A-2b markup converter (pikepdf).

Pins the structural anchors a PDF/A consumer (or a downstream
veraPDF run from NEU-C.1.c) looks for:

1. The output is a valid PDF that pikepdf can re-open.
2. The XMP metadata declares ``pdfaid:part = 2`` and
   ``pdfaid:conformance = B``.
3. There is exactly one ``OutputIntent`` with subtype
   ``GTS_PDFA1`` and an embedded ICC profile.
4. PDF/A-forbidden surfaces are absent: no ``/JavaScript`` action,
   no ``/EmbeddedFiles`` name tree, no catalog ``/OpenAction``.
5. The conversion is idempotent — running the converter twice on
   the same input produces structurally equivalent output (different
   InstanceID, same conformance markers).

Conformance scope: the slice produces a *markup-only* PDF/A. A
source PDF with unembedded fonts will pass these tests but will
fail veraPDF's "all fonts embedded" check. That gap is closed by
NEU-C.1.b (ghostscript re-render).

Windows local-dev note
----------------------
``pikepdf`` bundles its own libqpdf shared lib. On Windows, if
``app.api.routes.auth`` loads first (it transitively pulls
cryptography + sqlalchemy ORM + Jinja2), the qpdf DLL fails to
initialise and the process segfaults during ``import pikepdf``.
This is a *test-collection* problem on Windows only — Linux CI
loads the libraries cleanly, and production runs on Linux. Tests
import ``pikepdf`` lazily *inside* each test function, gated on
``pytest.importorskip``, so collection on Windows does not
trigger the DLL load. A future investigation may find a clean
import-order fix; until then the skip is the contract.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import signal
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from reportlab.pdfgen import canvas

# Windows quirk: importing ``pikepdf`` after the auth-route's native
# stack (cryptography + sqlalchemy ORM + Jinja2) is loaded segfaults
# the process during qpdf DLL initialisation. The PDF/A path runs
# fine on Linux (CI + production), so the tests execute there; on
# Windows we skip the whole module rather than crash collection.
# The conftest unconditionally imports ``app.main`` (which loads the
# auth route), so by the time these fixtures run the DLL load order
# is already the broken one.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pikepdf qpdf DLL conflicts with auth-route native deps on Windows; "
    "Linux CI + production are unaffected.",
)

from app.converters import _ghostscript, _isolated  # noqa: E402
from app.converters.base import InvalidInputError  # noqa: E402
from app.converters.pdfa import (  # noqa: E402
    _MAX_SWEEP_OBJECTS,
    PdfToPdfaConverter,
    _keeps_content,
    markup_step,
)
from app.core.quotas import _MB, QUOTAS  # noqa: E402


@pytest.fixture
def simple_pdf(tmp_path) -> Path:
    """Build a small PDF with embedded Helvetica via reportlab.

    reportlab subsets and embeds the standard 14 fonts on output —
    enough to satisfy the "looks like a sane source PDF" precondition
    for the markup-only converter."""
    path = tmp_path / "source.pdf"
    c = canvas.Canvas(str(path))
    c.setFont("Helvetica", 14)
    c.drawString(72, 720, "FileMorph PDF/A test fixture")
    c.drawString(72, 700, "Second line — covers two-content-stream output.")
    c.showPage()
    c.save()
    return path


@pytest.fixture
def converted(tmp_path, simple_pdf) -> Path:
    out = tmp_path / "out.pdf"
    PdfToPdfaConverter().convert(simple_pdf, out)
    return out


def test_xmp_declares_pdfa_part_and_conformance(converted):
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(converted)) as pdf:
        with pdf.open_metadata() as meta:
            part = meta.get("pdfaid:part")
            conformance = meta.get("pdfaid:conformance")
    assert part == "2", f"expected pdfaid:part=2, got {part!r}"
    assert conformance == "B", f"expected pdfaid:conformance=B, got {conformance!r}"


def test_xmp_contains_document_and_instance_ids(converted):
    """DocumentID and InstanceID are mandatory for veraPDF and let
    a downstream auditor correlate copies of the same document."""
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(converted)) as pdf:
        with pdf.open_metadata() as meta:
            doc_id = meta.get("xmpMM:DocumentID")
            instance_id = meta.get("xmpMM:InstanceID")
    assert doc_id and doc_id.startswith("uuid:"), f"DocumentID={doc_id!r}"
    assert instance_id and instance_id.startswith("uuid:"), f"InstanceID={instance_id!r}"


def test_output_intent_is_gts_pdfa1_with_icc(converted):
    """Exactly one OutputIntent of subtype GTS_PDFA1 with an
    embedded ICC profile stream."""
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(converted)) as pdf:
        intents = pdf.Root.get("/OutputIntents")
        assert intents is not None, "no /OutputIntents on catalog"
        assert len(intents) == 1
        oi = intents[0]
        assert str(oi["/S"]) == "/GTS_PDFA1"
        icc = oi["/DestOutputProfile"]
        assert icc is not None
        # ICC stream must declare 3 components for sRGB.
        assert int(icc["/N"]) == 3
        # And carry actual bytes (the sRGB profile is a few hundred bytes).
        assert len(bytes(icc.read_bytes())) > 100


@pytest.mark.parametrize("ghostscript", [True, False], ids=["ghostscript", "no-ghostscript"])
@pytest.mark.parametrize("key", ["/OpenAction", "/A"])
def test_forbidden_surfaces_are_stripped(tmp_path, simple_pdf, monkeypatch, key, ghostscript):
    """Inject a script that runs on opening and a /JavaScript name tree into
    a source PDF and confirm that nothing of them is left in the output,
    wherever Ghostscript, if it is installed, puts the script. Guards against
    a silent regression where a future refactor drops the strip pass."""
    pikepdf = pytest.importorskip("pikepdf")
    if not ghostscript:
        monkeypatch.setattr(_ghostscript, "is_available", lambda: False)
    spiked = tmp_path / "spiked.pdf"
    with pikepdf.open(str(simple_pdf)) as pdf:
        pdf.Root[key] = pikepdf.Dictionary(
            S=pikepdf.Name("/JavaScript"),
            JS=pikepdf.String("app.alert('xss');"),
        )
        names = pdf.Root.get("/Names") or pikepdf.Dictionary()
        names["/JavaScript"] = pikepdf.Dictionary(Names=pikepdf.Array())
        pdf.Root["/Names"] = names
        pdf.save(str(spiked))

    out = tmp_path / "cleaned.pdf"
    PdfToPdfaConverter().convert(spiked, out)

    assert b"app.alert" not in out.read_bytes()  # its dictionaries are plain text
    with pikepdf.open(str(out)) as pdf:
        assert "/OpenAction" not in pdf.Root
        names = pdf.Root.get("/Names")
        if names is not None:
            assert "/JavaScript" not in names
            assert "/EmbeddedFiles" not in names


def _js(code: str):
    from pikepdf import Dictionary, Name, String

    return Dictionary(S=Name("/JavaScript"), JS=String(code))


def _annot(pdf, subtype, **entries):
    from pikepdf import Array, Dictionary, Name

    if isinstance(subtype, str):
        subtype = Name(subtype)
    return pdf.make_indirect(
        Dictionary(Type=Name("/Annot"), Subtype=subtype, Rect=Array([0, 0, 9, 9]), **entries)
    )


def _convert_without_ghostscript(pdf, tmp_path, monkeypatch) -> Path:
    """Save ``pdf`` and convert it on the markup-only path, which also runs
    when Ghostscript fails; return the output's path."""
    monkeypatch.setattr(_ghostscript, "is_available", lambda: False)
    src, out = tmp_path / "in.pdf", tmp_path / "out.pdf"
    pdf.save(str(src))
    PdfToPdfaConverter().convert(src, out)
    return out


def test_active_content_is_removed_without_ghostscript(tmp_path, monkeypatch):
    """Actions, additional actions and embedded files PDF/A-2 forbids go from
    the document, its page and annotations; the permitted link and page
    navigation stay."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    page = pdf.pages[0].obj
    page["/A"] = _js("page")
    page["/AA"] = Dictionary(O=_js("page open"))
    page["/PresSteps"] = Dictionary(Type=Name("/NavNode"), NA=_js("next step"))
    filespec = pdf.make_indirect(
        Dictionary(
            Type=Name("/Filespec"), F=String("a.txt"), EF=Dictionary(F=pdf.make_stream(b"secret"))
        )
    )
    page["/AF"] = Array([filespec])
    attachment = _annot(pdf, "/FileAttachment", FS=filespec, AA=Dictionary(E=_js("enter")))
    uri = Dictionary(S=Name("/URI"), URI=String("https://example.com"))
    uri["/Next"] = Array([_js("then"), Dictionary(S=Name("/URI"), URI=String("https://a.example"))])
    page["/Annots"] = Array(
        [
            _annot(pdf, "/Link", A=_js("link"), AF=Array([filespec])),
            _annot(pdf, "/Link", A=uri),
            _annot(pdf, "/Link", A=Dictionary(S=Name("/Named"), N=Name("/Print"))),
            _annot(pdf, "/Link", A=Dictionary(S=Name("/Named"), N=Name("/NextPage"))),
            attachment,
            _annot(pdf, "/Popup", Parent=attachment),  # still points at the attachment
            _annot(
                pdf,
                "/Widget",
                FT=Name("/Btn"),
                T=String("send"),
                A=Dictionary(S=Name("/SubmitForm"), F=String("https://example.com/form")),
                AA=Dictionary(D=_js("down")),
            ),
            _annot(
                pdf,
                "/Link",
                A=Dictionary(
                    S=Name("/GoToR"),
                    D=Array([0, Name("/Fit")]),
                    F=Dictionary(
                        Type=Name("/Filespec"),
                        F=String("other.pdf"),
                        EF=Dictionary(F=pdf.make_stream(b"copy")),
                    ),
                ),
            ),
        ]
    )
    widget = page["/Annots"][6]
    pdf.Root["/AcroForm"] = Dictionary(Fields=Array([widget]), XFA=pdf.make_stream(b"<xdp/>"))
    pdf.Root["/NeedsRendering"] = True
    pdf.Root["/OpenAction"] = _js("open")
    pdf.Root["/AF"] = Array([filespec])
    pdf.Root["/Collection"] = Dictionary(Type=Name("/Collection"))
    pdf.Root["/Names"] = Dictionary(
        JavaScript=Dictionary(Names=Array([String("js"), _js("named")])),
        EmbeddedFiles=Dictionary(Names=Array([String("a.txt"), filespec])),
        AlternatePresentations=Dictionary(Names=Array()),
        Renditions=Dictionary(Names=Array()),
        Templates=Dictionary(Names=Array()),
    )
    item = pdf.make_indirect(Dictionary(Title=String("t"), A=_js("bookmark")))
    item["/Next"] = item  # a sibling chain that loops back on itself
    pdf.Root["/Outlines"] = pdf.make_indirect(
        Dictionary(Type=Name("/Outlines"), First=item, Last=item)
    )

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        root, page = pdf.Root, pdf.pages[0].obj
        for key in ("/A", "/AA", "/PresSteps", "/AF"):
            assert key not in page
        annots = list(page["/Annots"])
        assert [str(a["/Subtype"]) for a in annots] == [
            "/Link",
            "/Link",
            "/Link",
            "/Link",
            "/Popup",
            "/Widget",
            "/Link",
        ]
        assert "/A" not in annots[0]
        assert annots[1]["/A"]["/URI"] == "https://example.com"
        assert "/Next" not in annots[1]["/A"]
        assert "/A" not in annots[2]
        assert annots[3]["/A"]["/N"] == "/NextPage"
        assert "/A" not in annots[5] and "/AA" not in annots[5]
        assert annots[6]["/A"]["/F"]["/F"] == "other.pdf"
        assert not any(
            isinstance(o, pikepdf.Stream) and o.read_bytes() in (b"secret", b"copy", b"<xdp/>")
            for o in pdf.objects
        )
        assert "/XFA" not in root["/AcroForm"]
        for key in ("/NeedsRendering", "/OpenAction", "/AF", "/Collection"):
            assert key not in root
        assert list(root["/Names"].keys()) == []
        assert "/A" not in root["/Outlines"]["/First"]


def test_active_content_in_a_stream_is_removed_too(tmp_path, monkeypatch):
    """Viewers read a stream's own dictionary where a PDF has a stream in place
    of a dictionary. Each object that can hold active content is a stream here."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200, 200)).obj

    def stream(**entries):
        return pdf.make_stream(b"", **entries)

    def annot(subtype, **entries):
        rect = Array([0, 0, 9, 9])
        return stream(Type=Name.Annot, Subtype=Name(subtype), Rect=rect, **entries)

    def copy_of_a_file():
        return Dictionary(F=pdf.make_stream(b"secret"))

    attachment = annot("/FileAttachment", FS=stream(F=String("a.txt"), EF=copy_of_a_file()))
    shown = b"0 0 9 9 re f"  # by the page, whose content it is as well
    png_row = zlib.compress(b"\2" + shown)
    parms = Dictionary(Predictor=12, Columns=len(shown))
    attachment.write(png_row, filter=Name.FlateDecode, decode_parms=parms)
    page.Contents = attachment
    other_pdf = stream(F=String("other.pdf"), EF=copy_of_a_file())
    page.Annots = Array(
        [
            attachment,
            annot("/Popup", Parent=attachment),  # still points at the attachment
            annot("/Link", A=stream(S=Name.JavaScript, JS=String("link"))),
            annot("/Link", A=stream(S=Name.GoToR, F=other_pdf, Next=_js("then"))),
            annot("/Widget", Parent=stream(T=String("group"), AA=Dictionary(K=_js("group")))),
        ]
    )
    pdf.Root.Names = stream(
        JavaScript=Dictionary(Names=Array([String("js"), _js("named")])),
        EmbeddedFiles=Dictionary(Names=Array()),
    )
    pdf.Root.AcroForm = stream(XFA=String("<xdp/>"), Fields=Array([stream(A=_js("field"))]))
    pdf.Root.Outlines = stream(First=stream(Title=String("t"), A=_js("bookmark")))

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        assert [str(a.Subtype) for a in annots] == ["/Popup", "/Link", "/Link", "/Widget"]
        assert annots[2].A.F.F == "other.pdf"
        assert pdf.pages[0].Contents.read_bytes() == shown
    written = out.read_bytes()  # its dictionaries are plain text
    for name in (b"/JavaScript", b"/AA", b"/EF", b"/EmbeddedFiles", b"/XFA"):
        assert name not in written


def test_active_content_inherited_through_parent_is_removed(tmp_path, monkeypatch):
    """Firefox's viewer looks for /AA and /Annots along a page's /Parent chain
    too, and for /AA along the catalog's."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary

    pdf = pikepdf.new()
    for _ in range(2):
        pdf.add_blank_page(page_size=(200, 200))
    above = pdf.make_indirect(Dictionary())
    beside_the_tree = pdf.make_indirect(Dictionary(Parent=above))
    pdf.pages[1].obj.Parent = beside_the_tree
    for node in (pdf.Root.Pages, beside_the_tree, above):
        node.AA = Dictionary(O=_js("page open"))
        node.Annots = Array([_annot(pdf, "/FileAttachment"), _annot(pdf, "/Link", A=_js("link"))])
    pdf.Root.Parent = Dictionary(AA=Dictionary(WC=_js("close")))

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        tree, beside_the_tree = (page.obj.Parent for page in pdf.pages)
        for node in (tree, beside_the_tree, beside_the_tree.Parent):
            assert [str(annot.Subtype) for annot in node.Annots] == ["/Link"]
    written = out.read_bytes()  # its dictionaries are plain text
    for name in (b"/JavaScript", b"/AA", b"/FileAttachment"):
        assert name not in written


def test_actions_outside_a_are_checked_too(tmp_path, monkeypatch):
    """Without an /A, Firefox's viewer takes a dictionary in /Dest for a
    link's, button's or bookmark's action, and else a bookmark's /AA."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200, 200)).obj
    first_page = Array([page, Name.Fit])
    go_to = Dictionary(S=Name.GoTo, D=first_page, Next=_js("then"))
    page.Annots = Array(
        [
            _annot(pdf, "/Link", Dest=_js("link")),
            _annot(pdf, "/Link", Dest=go_to),
            _annot(pdf, "/Link", Dest=first_page),
            _annot(pdf, "/Widget", FT=Name.Btn, T=String("b"), TU=String("tip"), Dest=_js("push")),
        ]
    )
    pdf.Root.AcroForm = Dictionary(Fields=page.Annots)
    second = pdf.make_indirect(Dictionary(Title=String("2"), AA=Dictionary(D=_js("down"))))
    first = pdf.make_indirect(Dictionary(Title=String("1"), Dest=_js("bookmark"), Next=second))
    pdf.Root.Outlines = pdf.make_indirect(Dictionary(First=first))

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        forbidden, go_to, destination, button = pdf.pages[0].obj.Annots
        assert "/Dest" not in forbidden and "/Dest" not in button
        assert go_to.Dest.S == "/GoTo" and go_to.Dest.D[1] == "/Fit"
        assert destination.Dest[1] == "/Fit"
    written = out.read_bytes()  # its dictionaries are plain text
    for name in (b"/JavaScript", b"/AA"):
        assert name not in written


def _disguised(name: str) -> str:
    """``name`` for pikepdf to write as, for "/AA", ``/##341A``: qpdf doesn't
    read "/AA" there, but saves ``/#41A``, where a viewer does."""
    high, low = f"{ord(name[1]):02x}"
    return f"/\0\0{ord(high):x}{low}{name[2:]}"


@pytest.mark.filterwarnings("ignore:This document has 1 form widget")  # the unlisted one
def test_no_name_hides_active_content(tmp_path, monkeypatch):
    """Every dictionary that can lead a viewer to active content does so here
    under a name qpdf doesn't recognise."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200, 200)).obj
    other_pdf = Dictionary(F=String("other.pdf"))
    link = _annot(pdf, "/Link", A=Dictionary(S=Name.GoToR, D=String("x"), F=other_pdf))
    group = pdf.make_indirect(Dictionary(T=String("group")))
    page.Annots = Array(
        [
            link,
            _annot(pdf, "/Link", A=Dictionary(S=Name(_disguised("/JavaScript")), JS="x")),
            _annot(pdf, _disguised("/Widget"), Parent=Dictionary(AA=Dictionary(K=_js("key")))),
            _annot(pdf, "/FileAttachment\0zz", FS=Dictionary(EF=pdf.make_stream(b"secret"))),
            _annot(pdf, "/Widget", Parent=group),
        ]
    )
    pdf.Root.Names = Dictionary()
    pdf.Root.AcroForm = Dictionary(Fields=Array([]))
    bookmark = pdf.make_indirect(Dictionary(Title=String("t")))
    pdf.Root.Outlines = Dictionary(First=bookmark)
    root = pdf.Root
    for node in (
        *(pdf.trailer, root, root.Names, root.AcroForm, root.Outlines, bookmark),
        *(root.Pages, page, link, link.A, link.A.F, group),
    ):
        node[_disguised("/AA")] = Dictionary(O=_js("hidden"))

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        annots = pdf.pages[0].obj.Annots
        assert [str(annot.Subtype) for annot in annots] == ["/Link", "/Link", "/Widget"]
        assert annots[0].A.F.F == "other.pdf"
    written = out.read_bytes()  # its dictionaries are plain text
    for name in (b"/#", b"/JavaScript", b"/FileAttachment", b"/EF"):
        assert name not in written


@pytest.mark.parametrize("place", ["catalog", "beside-the-catalog"])
def test_no_page_hides_from_the_sweep(tmp_path, monkeypatch, place):
    """Viewers look for /Linearized in the first object of a file. There it can
    name a page, with actions of its own, that isn't among the document's."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Dictionary, Name

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    if place == "catalog":
        pdf.Root.Linearized = 1
    else:  # the first object in the file, when the trailer holds the catalog itself
        first = pdf.make_indirect(Dictionary(Linearized=1))
        pdf.trailer.Root = Dictionary(A0=first, Type=Name.Catalog, Pages=pdf.Root.Pages)

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    first_object = out.read_bytes().partition(b" obj")[2].partition(b"endobj")[0]
    assert b"/Catalog" in first_object
    assert b"/Linearized" not in first_object


@pytest.mark.filterwarnings("ignore:This document has 1 form widget")  # the unlisted one
def test_every_form_field_and_bookmark_is_swept(tmp_path, monkeypatch):
    """Form fields lose their actions wherever the form puts them, a field
    the form lists only through its widget included; a bookmark that is also
    listed as a form field doesn't keep the other bookmarks from the sweep."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))

    def field(name, kid):
        parent = pdf.make_indirect(
            Dictionary(
                FT=Name("/Tx"), T=String(name), Kids=Array([kid]), AA=Dictionary(C=_js(name))
            )
        )
        kid["/Parent"] = parent
        return parent

    hidden_widget = _annot(pdf, "/Widget", AA=Dictionary(K=_js("hidden")))  # on no page
    listed = field("listed", hidden_widget)
    page_widget = _annot(pdf, "/Widget", AA=Dictionary(K=_js("visible")))
    field("unlisted", page_widget)  # reached through page_widget only
    pdf.pages[0].obj["/Annots"] = Array([page_widget])

    goto = Dictionary(S=Name("/GoTo"), D=Array([pdf.pages[0].obj, Name("/Fit")]))
    last = pdf.make_indirect(Dictionary(Title=String("last"), A=goto))
    second = pdf.make_indirect(Dictionary(Title=String("second"), A=_js("2"), Next=last))
    child = pdf.make_indirect(Dictionary(Title=String("child"), A=_js("child")))
    first = pdf.make_indirect(Dictionary(Title=String("first"), Next=second, First=child))
    pdf.Root["/Outlines"] = pdf.make_indirect(Dictionary(Type=Name("/Outlines"), First=first))
    pdf.Root["/AcroForm"] = Dictionary(Fields=Array([first, listed]))

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        listed = pdf.Root["/AcroForm"]["/Fields"][1]
        page_widget = pdf.pages[0].obj["/Annots"][0]
        for obj in (listed, listed["/Kids"][0], page_widget, page_widget["/Parent"]):
            assert "/AA" not in obj
        first = pdf.Root["/Outlines"]["/First"]
        assert "/A" not in first["/Next"]
        assert "/A" not in first["/First"]
        assert first["/Next"]["/Next"]["/A"]["/S"] == "/GoTo"


def test_annotations_shared_by_pages_stay_one_array(tmp_path, monkeypatch):
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.add_blank_page(page_size=(200, 200))
    shared = pdf.make_indirect(
        Array([_annot(pdf, "/Link", A=_js("link")), _annot(pdf, "/FileAttachment")])
    )
    for page in pdf.pages:
        page.obj["/Annots"] = shared

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        first, second = (page.obj["/Annots"] for page in pdf.pages)
        assert first.is_indirect and first.objgen == second.objgen
        assert [str(a["/Subtype"]) for a in first] == ["/Link"]
        assert "/A" not in first[0]


@pytest.mark.parametrize(("links", "keys"), [(20, 0), (1, 1000)])
def test_a_pdf_with_more_than_the_sweep_checks_is_refused(tmp_path, monkeypatch, links, keys):
    """The markup step runs in this process here: a patched limit doesn't
    reach the child that runs it in a conversion."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array

    monkeypatch.setattr("app.converters.pdfa._MAX_SWEEP_OBJECTS", 10)
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    more = {f"K{number}": number for number in range(keys)}
    pdf.pages[0].obj["/Annots"] = Array([_annot(pdf, "/Link", **more) for _ in range(links)])
    src = tmp_path / "in.pdf"
    pdf.save(str(src))

    with pytest.raises(InvalidInputError, match="Split it into smaller PDFs"):
        markup_step(src, tmp_path / "out.pdf")


def test_malformed_entries_do_not_fail_the_conversion(tmp_path, monkeypatch):
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array, Dictionary, Name, String

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    not_utf8 = pikepdf.Object.parse(b"/#FF")  # a name whose byte isn't UTF-8
    chain = None
    for i in range(3000):  # a long chain of follow-up actions
        action = Dictionary(S=Name("/URI"), URI=String(f"https://example.com/{i}"))
        if chain is not None:
            action["/Next"] = chain
        chain = pdf.make_indirect(action)
    pdf.pages[0].obj["/Annots"] = Array(
        [
            _annot(pdf, "/Link", A=Dictionary(S=Array([Name("/URI")]), URI=String("x"))),
            _annot(pdf, "/Link", A=Dictionary(S=Name("/Named"), N=Array([Name("/NextPage")]))),
            _annot(pdf, Array([Name("/FileAttachment")]), AA=Dictionary(E=_js("enter"))),
            _annot(pdf, "/Link", A=chain),
            _annot(pdf, not_utf8, AA=Dictionary(E=_js("enter"))),
            _annot(pdf, "/Link", A=Dictionary(S=not_utf8)),
            _annot(pdf, "/Link", A=Dictionary(S=Name("/Named"), N=not_utf8)),
            Dictionary(Type=Name("/Annot"), A=Dictionary(URI=String("x"))),  # no types
        ]
    )
    pdf.Root["/AcroForm"] = Dictionary(Fields=5)

    out = _convert_without_ghostscript(pdf, tmp_path, monkeypatch)

    with pikepdf.open(str(out)) as pdf:
        annots = pdf.pages[0].obj["/Annots"]
        assert "/A" not in annots[0] and "/A" not in annots[1]
        assert "/AA" not in annots[2]
        assert annots[3]["/A"]["/URI"] == "https://example.com/2999"
        assert "/Next" not in annots[3]["/A"]
        assert "/AA" not in annots[4]
        assert "/A" not in annots[5] and "/A" not in annots[6]
        assert "/A" not in annots[7]


def test_id_array_is_set(converted):
    """/ID is mandatory in PDF/A — gives the file a stable identity
    hash a downstream system can compare across copies."""
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(converted)) as pdf:
        ids = pdf.trailer.get("/ID")
        assert ids is not None
        assert len(ids) == 2


def test_idempotent_conformance(tmp_path, simple_pdf):
    """Running the converter on its own output keeps conformance
    intact. InstanceID changes (a new save = a new instance);
    DocumentID and the part/conformance markers stay stable in
    spec terms (DocumentID may change too — that is acceptable for
    a markup-only converter that re-creates the metadata)."""
    pikepdf = pytest.importorskip("pikepdf")
    out1 = tmp_path / "a.pdf"
    out2 = tmp_path / "b.pdf"
    PdfToPdfaConverter().convert(simple_pdf, out1)
    PdfToPdfaConverter().convert(out1, out2)

    with pikepdf.open(str(out2)) as pdf:
        with pdf.open_metadata() as meta:
            assert meta.get("pdfaid:part") == "2"
            assert meta.get("pdfaid:conformance") == "B"
        assert pdf.Root.get("/OutputIntents") is not None


def test_route_accepts_pdf_to_pdfa(client, auth_headers, simple_pdf):
    """End-to-end: /api/v1/convert?target_format=pdfa returns a
    PDF/A-marked output via the existing route — confirms the
    registry wiring picked up the new converter."""
    pikepdf = pytest.importorskip("pikepdf")
    with simple_pdf.open("rb") as f:
        resp = client.post(
            "/api/v1/convert",
            files={"file": ("source.pdf", f, "application/pdf")},
            data={"target_format": "pdfa"},
            headers=auth_headers,
        )
    assert resp.status_code == 200, resp.text
    assert resp.content[:4] == b"%PDF"

    # Materialise the response into pikepdf so we can verify the markers
    # came back through the route, not just the converter unit.
    out_path = simple_pdf.parent / "via_route.pdf"
    out_path.write_bytes(resp.content)
    with pikepdf.open(str(out_path)) as pdf:
        with pdf.open_metadata() as meta:
            assert meta.get("pdfaid:part") == "2"


# ── At the limits ────────────────────────────────────────────────────────────
#
# The app process never parses the PDF. Two child processes do, ``pdfa-check``
# before Ghostscript and ``pdfa-markup`` after it, and Ghostscript itself, with
# limits of its own.
# Past a child's limits the request gets the answer every isolated conversion
# gives; when Ghostscript stops at one of its own, the conversion takes the
# markup-only path, as on any other Ghostscript failure, or refuses a portfolio.


@pytest.fixture
def no_ghostscript(monkeypatch):
    """The markup pass runs on the original PDF, as when Ghostscript fails."""
    monkeypatch.setattr(_ghostscript, "is_available", lambda: False)


def _limits(
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    *,
    seconds: float | None = None,
    file_bytes: int | None = None,
) -> None:
    module, function, memory, old_seconds, old_file_bytes = _isolated._STEPS[step]
    limits = (module, function, memory, seconds or old_seconds, file_bytes or old_file_bytes)
    monkeypatch.setitem(_isolated._STEPS, step, limits)


def _pdf_with_noise(path: Path, size: int) -> Path:
    """A one-page PDF carrying ``size`` random bytes, which no compression
    shrinks, in a stream the PDF/A keeps."""
    import pikepdf

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.Root.Noise = pdf.make_stream(os.urandom(size))
    pdf.save(str(path))
    return path


def _convert_via_route(client: TestClient, auth_headers: dict[str, str], pdf: Path) -> Response:
    return client.post(
        "/api/v1/convert",
        files={"file": ("source.pdf", pdf.read_bytes(), "application/pdf")},
        data={"target_format": "pdfa"},
        headers=auth_headers,
    )


@pytest.mark.parametrize("step", ["pdfa-check", "pdfa-markup"])
def test_a_pdf_past_a_childs_limits_gets_the_400_of_every_isolated_conversion(
    client, auth_headers, simple_pdf, monkeypatch, no_ghostscript, step
):
    _limits(monkeypatch, step, seconds=0.01)
    resp = _convert_via_route(client, auth_headers, simple_pdf)
    assert resp.status_code == 400
    assert resp.headers["X-FileMorph-Error-Code"] == "file_too_complex"
    assert "Split it into smaller files" in resp.json()["detail"]


def test_a_file_that_is_no_pdf_is_refused_before_the_check_child(
    client, auth_headers, tmp_path, monkeypatch
):
    """The header gate comes first: a large file that is no PDF gets its
    answer from 1 KiB, not from qpdf searching all of it in the check child
    until its time limit."""
    _limits(monkeypatch, "pdfa-check", seconds=0.01)
    not_a_pdf = tmp_path / "archive.pdf"
    not_a_pdf.write_bytes(b"PK\x03\x04" + os.urandom(4096))
    resp = _convert_via_route(client, auth_headers, not_a_pdf)
    assert resp.status_code == 400
    assert resp.headers["X-FileMorph-Error-Code"] == "invalid_pdf"
    assert "This file is not a PDF" in resp.json()["detail"]


def test_a_pdf_past_the_sweep_gets_its_400_from_the_markup_child(
    client, auth_headers, tmp_path, no_ghostscript
):
    """The sweep's refusal leaves the child with its text and code. Its limit
    can't be patched there, so the page carries one annotation entry more:
    the sweep counts an /Annots array before it reads an entry."""
    pikepdf = pytest.importorskip("pikepdf")
    from pikepdf import Array

    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.pages[0].obj["/Annots"] = Array([0] * (_MAX_SWEEP_OBJECTS + 1))
    src = tmp_path / "in.pdf"
    pdf.save(str(src))

    resp = _convert_via_route(client, auth_headers, src)
    assert resp.status_code == 400
    assert resp.headers["X-FileMorph-Error-Code"] == "file_too_complex"
    assert "Split it into smaller PDFs and convert each one." in resp.json()["detail"]


@pytest.mark.skipif(sys.platform != "linux", reason="the limits apply on Linux")
def test_a_markup_child_writing_past_its_file_size_limit_is_stopped(
    tmp_path, monkeypatch, no_ghostscript, caplog
):
    """A write past the limit ends the child (SIGXFSZ): the same refusal as
    past its time limit."""
    pytest.importorskip("pikepdf")
    _limits(monkeypatch, "pdfa-markup", file_bytes=256 * 1024)
    src = _pdf_with_noise(tmp_path / "in.pdf", 512 * 1024)
    with caplog.at_level(logging.INFO, logger="app.converters._isolated"):
        with pytest.raises(_isolated.TooComplexError, match="too large or complex to convert"):
            PdfToPdfaConverter().convert(src, tmp_path / "out.pdf")
    assert f"(status {-signal.SIGXFSZ})" in caplog.text


def test_a_pdfa_over_the_output_cap_gets_the_413_of_every_conversion(
    client, auth_headers, tmp_path, monkeypatch, no_ghostscript
):
    """The markup child writes the whole PDF/A, and the route measures it
    against the caller's output cap, as before."""
    pytest.importorskip("pikepdf")
    capped = dataclasses.replace(QUOTAS["anonymous"], output_cap_bytes=_MB)
    monkeypatch.setitem(QUOTAS, "anonymous", capped)
    resp = _convert_via_route(client, auth_headers, _pdf_with_noise(tmp_path / "in.pdf", 2 * _MB))
    assert resp.status_code == 413
    assert resp.headers["X-FileMorph-Error-Code"] == "output_cap_exceeded"
    detail = resp.json()["detail"]
    assert detail.startswith("Output too large (") and "> 1 MB cap)." in detail


def _stop_ghostscript(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let Ghostscript stop at its file size limit."""

    def stopped(*_args: object, **_kwargs: object) -> None:
        raise _ghostscript.GhostscriptError("ghostscript stopped by SIGXFSZ")

    monkeypatch.setattr(_ghostscript, "is_available", lambda: True)
    monkeypatch.setattr(_ghostscript, "rerender_to_pdfa", stopped)


def test_ghostscript_at_a_limit_falls_back_to_the_markup_path(
    tmp_path, simple_pdf, monkeypatch, caplog
):
    """When Ghostscript stops at a limit, it ends as on any other failure: the
    markup-only path makes the PDF/A, and the log names the reason, not the
    file."""
    pikepdf = pytest.importorskip("pikepdf")
    _stop_ghostscript(monkeypatch)
    out = tmp_path / "out.pdf"
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(simple_pdf, out)
    with pikepdf.open(str(out)) as pdf, pdf.open_metadata() as meta:
        assert meta.get("pdfaid:part") == "2"
    assert (
        "ghostscript failed (ghostscript stopped by SIGXFSZ); using markup-only path" in caplog.text
    )
    assert "mode=markup" in caplog.text
    assert simple_pdf.name not in caplog.text
    assert out.name not in caplog.text


@pytest.mark.parametrize(
    ("portfolio", "status", "error_code"), [(True, 400, "file_too_complex"), (False, 200, None)]
)
def test_only_a_portfolio_is_refused_when_ghostscript_fails(
    client, auth_headers, tmp_path, monkeypatch, portfolio, status, error_code
):
    """The markup-only path would answer with the portfolio's cover alone. Any
    other PDF with a file attached, such as an e-invoice, keeps its pages."""
    pikepdf = pytest.importorskip("pikepdf")
    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.attachments["a.pdf"] = pikepdf.AttachedFileSpec(pdf, b"%PDF-1.4", filename="a.pdf")
    if portfolio:
        pdf.Root.Collection = pikepdf.Dictionary()
    src = tmp_path / "in.pdf"
    pdf.save(str(src))
    _stop_ghostscript(monkeypatch)
    resp = _convert_via_route(client, auth_headers, src)
    assert resp.status_code == status
    assert resp.headers.get("X-FileMorph-Error-Code") == error_code
    if portfolio:
        assert "Save the files in it separately" in resp.json()["detail"]


# ── What Ghostscript leaves out ──────────────────────────────────────────────
#
# Ghostscript goes on after most errors in a PDF and exits 0, with pages or
# images missing from its result. It is faked here and writes pages wider than
# the original's; tests/test_pdfa_ghostscript.py runs the real one.

_ORIGINAL_WIDTH, _RERENDERED_WIDTH = 200, 300


def _blank_pdf(path: Path, pages: int, width: int) -> Path:
    import pikepdf

    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(width, 200))
    pdf.save(str(path))
    return path


def _only_a_header(path: Path) -> None:
    path.write_bytes(b"%PDF-1.4\nno objects here\n")


def _fake_rerender(monkeypatch: pytest.MonkeyPatch, pages: int | None, missing: str | None) -> None:
    """Let Ghostscript write ``pages`` pages, or with None a PDF that can't be
    read, and report ``missing``."""

    def rerender(_src: Path, dst: Path, **_kwargs: object) -> str | None:
        if pages is None:
            _only_a_header(dst)
        else:
            _blank_pdf(dst, pages, _RERENDERED_WIDTH)
        return missing

    monkeypatch.setattr(_ghostscript, "is_available", lambda: True)
    monkeypatch.setattr(_ghostscript, "rerender_to_pdfa", rerender)


@pytest.mark.parametrize(
    ("rerendered", "pages", "complete", "keeps"),
    [
        (3, 3, True, True),
        (4, 3, True, True),  # a page qpdf gave up on, in a damaged PDF
        (2, 3, True, False),
        (1, None, True, True),  # repaired: qpdf can't open the PDF
        (1, 0, True, True),  # a page qpdf doesn't see
        (3, 3, False, False),
        (4, 3, False, True),
        (2, 0, False, True),
        (1, 0, False, False),  # may be the blank page Ghostscript writes for none
        (2, None, False, False),
    ],
)
def test_a_rerender_stands_in_for_the_original_only_with_all_its_pages(
    rerendered, pages, complete, keeps
):
    assert _keeps_content(rerendered, pages, complete) is keeps


@pytest.mark.parametrize(
    ("rerendered", "missing", "used", "reason"),
    [
        (2, None, "original", "(pages); using markup-only path"),
        (None, None, "original", "(pages); using markup-only path"),
        (
            *(3, "recoverable image error", "original"),
            "(recoverable image error); using markup-only path",
        ),
        (
            *(4, "Couldn't get page info", "re-render"),
            "(Couldn't get page info); using its result, which has more pages",
        ),
    ],
    ids=["fewer-pages", "unreadable", "image", "more-pages"],
)
def test_the_original_replaces_a_rerender_that_lacks_content(
    tmp_path, monkeypatch, caplog, rerendered, missing, used, reason
):
    """The PDF/A keeps every page of a three-page PDF, and the log says what
    Ghostscript left out."""
    pikepdf = pytest.importorskip("pikepdf")
    src = _blank_pdf(tmp_path / "in.pdf", 3, _ORIGINAL_WIDTH)
    out = tmp_path / "out.pdf"
    _fake_rerender(monkeypatch, rerendered, missing)
    with caplog.at_level(logging.INFO, logger="app.converters.pdfa"):
        PdfToPdfaConverter().convert(src, out)

    with pikepdf.open(str(out)) as pdf:
        widths = [int(page.mediabox[2]) for page in pdf.pages]
    if used == "original":
        assert widths == [_ORIGINAL_WIDTH] * 3
        assert "mode=markup" in caplog.text
    else:
        assert widths == [_RERENDERED_WIDTH] * rerendered
        assert "mode=rerender" in caplog.text
    assert f"ghostscript left content out {reason}" in caplog.text


def _without_pages(path: Path) -> None:
    _blank_pdf(path, 0, _ORIGINAL_WIDTH)


def _page_tree_in_a_loop(path: Path) -> None:
    """The PDF opens, but its pages can't be counted."""
    import pikepdf

    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.Root.Pages.Kids.append(pdf.Root.Pages)
    pdf.save(str(path))


def _wrong_page_count(path: Path) -> None:
    """qpdf gives up on this page tree with its own error, not a PdfError."""
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 9 9]/Resources<<>>>>"
    path.write_bytes(
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R 4 0 R 5]/Count 1>>endobj\n"
        b"3 0 obj" + page + b"endobj\n4 0 obj" + page + b"endobj\ntrailer<</Root 1 0 R>>\n"
    )


@pytest.mark.parametrize(
    ("rerender", "reason"),
    [
        ((1, "No pages will be processed"), "No pages will be processed"),
        ((None, None), "pages"),
        ("stopped", None),
        (None, None),
    ],
    ids=["blank-page", "unreadable", "stopped", "no-ghostscript"],
)
@pytest.mark.parametrize(
    ("write", "detail"),
    [
        (_without_pages, "The PDF has no pages."),
        (_page_tree_in_a_loop, "Could not read the PDF. Verify the file is valid."),
        (_wrong_page_count, "Could not read the PDF. Verify the file is valid."),
        (_only_a_header, "Could not read the PDF. Verify the file is valid."),
    ],
)
def test_a_pdf_without_a_page_to_keep_gets_a_400(
    client, auth_headers, tmp_path, monkeypatch, caplog, rerender, reason, write, detail
):
    """Ghostscript can turn such a PDF into one blank page, or into a file that
    can't be read, and exit 0; neither must go out as its PDF/A."""
    pytest.importorskip("pikepdf")
    src = tmp_path / "in.pdf"
    write(src)
    if rerender == "stopped":
        _stop_ghostscript(monkeypatch)
    elif rerender:
        _fake_rerender(monkeypatch, *rerender)
    else:
        monkeypatch.setattr(_ghostscript, "is_available", lambda: False)
    resp = _convert_via_route(client, auth_headers, src)
    assert resp.status_code == 400
    assert resp.headers["X-FileMorph-Error-Code"] == "invalid_pdf"
    assert resp.json()["detail"] == detail
    if reason:
        assert f"left content out ({reason}); the original can't be used" in caplog.text
    else:
        assert "left content out" not in caplog.text


def test_a_stop_at_a_limit_is_not_blamed_on_the_original(simple_pdf, tmp_path, monkeypatch, caplog):
    _fake_rerender(monkeypatch, 1, "recoverable image error")
    _limits(monkeypatch, "pdfa-markup", seconds=0.01)
    with pytest.raises(InvalidInputError) as refusal:
        PdfToPdfaConverter().convert(simple_pdf, tmp_path / "out.pdf")
    assert refusal.value.error_code == "file_too_complex"
    assert "ghostscript left content out (recoverable image error)" in caplog.text
    assert "the original can't be used" not in caplog.text


def test_the_pdf_children_load_neither_the_settings_nor_the_database_layer() -> None:
    """Every child of ``run_isolated`` imports ``image_hardening``, and each
    PDF child among them one of ``pdfa``, ``pdf_pages``, ``pdf_insert`` or
    ``compressors.pdf``. Importing
    ``document`` from there would load the app's settings (with a ``.env``
    in the app's folder) and the database layer at every start."""
    code = (
        "import sys\n"
        "import app.converters._isolated, app.core.image_hardening, app.compressors.pdf\n"
        "import app.converters.pdfa, app.converters.pdf_pages, app.converters.pdf_insert\n"
        "print(sorted(m for m in ('app.core.config', 'app.db.base', 'sqlalchemy') if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        cwd=_isolated._APP_ROOT,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"
