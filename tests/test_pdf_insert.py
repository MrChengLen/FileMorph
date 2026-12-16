# SPDX-License-Identifier: AGPL-3.0-or-later
"""Insert pages into a PDF (``POST /api/v1/pdf/insert``).

Covers the engine (``app/converters/pdf_insert.py``) and the route
(``app/api/routes/pdf_pages.py``):

* the pages go where asked — at the start, after page N, at the end — and the
  PDF keeps its bookmarks (on the right pages), its document info, and its
  page labels when the pages are appended;
* a link, button or page action on an inserted page whose destination or
  GoTo action could lead into the PDF is dropped;
* an image page takes its neighbour's size, turned to the image's
  orientation, the image fitted;
* Word files go through LibreOffice only, and the error says what to do
  without it;
* every error about one of the inputs names its form field
  (``X-FileMorph-Error-Field``) next to its code;
* no PDF is read in the app process: the child reads, counts and merges.

Fixtures are built in-process with pypdf and Pillow (page widths tell the
pages apart); LibreOffice is replaced by a stub that writes a PDF.
"""

from __future__ import annotations

import codecs
import dataclasses
import re
import zipfile
from io import BytesIO
from pathlib import Path

import pypdf
import pytest
from PIL import Image, ImageFile
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    RectangleObject,
    TextStringObject,
    create_string_object,
)

from app.converters import document, pdf_insert
from app.converters._isolated import TooComplexError
from app.converters.base import OutputTooLargeError
from app.converters.image import _ImageToPdfConverter
from app.converters.pdf_insert import WordNotConvertedError, insert_pages, word_to_pdf
from app.core import quotas as quotas_module

_A4 = (595, 842)
# From 7.2 pypdf's merge() folds a destination tree with /Kids at its root
# into one /Names array as it adds names.
_FOLDS_DESTS = tuple(int(part) for part in pypdf.__version__.split(".")[:2]) >= (7, 2)


def _writer(widths: list[int], height: int = 200) -> PdfWriter:
    writer = PdfWriter()
    for width in widths:
        writer.add_blank_page(width=width, height=height)
    return writer


def _bytes(writer: PdfWriter) -> bytes:
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pdf(widths: list[int]) -> bytes:
    return _bytes(_writer(widths))


def _widths(data: bytes) -> list[int]:
    return [round(float(p.mediabox.width)) for p in PdfReader(BytesIO(data)).pages]


def _png(size: tuple[int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _link(writer: PdfWriter, page_index: int, action: DictionaryObject) -> None:
    _annot(writer, page_index, {"/Subtype": NameObject("/Link"), "/A": action})


def _annot(writer: PdfWriter, page_index: int, entries: dict[str, PdfObject]) -> None:
    """Put an annotation with ``entries`` on a page."""
    page = writer.pages[page_index]
    annot = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Rect"): RectangleObject((10, 10, 50, 30)),
        }
    )
    annot.update({NameObject(key): value for key, value in entries.items()})
    annots = page.get("/Annots", ArrayObject())
    annots.append(writer._add_object(annot))
    page[NameObject("/Annots")] = annots


def _goto(name: str) -> DictionaryObject:
    return DictionaryObject(
        {NameObject("/S"): NameObject("/GoTo"), NameObject("/D"): TextStringObject(name)}
    )


def _uri(url: str) -> DictionaryObject:
    return DictionaryObject(
        {NameObject("/S"): NameObject("/URI"), NameObject("/URI"): TextStringObject(url)}
    )


def _link_targets(reader: PdfReader, page_index: int) -> list[str]:
    """Where the links on a page lead: a destination name or a URL each."""
    actions = [a.get_object()["/A"] for a in reader.pages[page_index].get("/Annots", [])]
    return [action.get("/D") or action.get("/URI") for action in actions]


def _dest_pages(reader: PdfReader) -> dict[str, int]:
    """The page each named destination leads to."""
    return {
        name: reader.get_destination_page_number(dest)
        for name, dest in reader.named_destinations.items()
    }


def _kids_dests(writer: PdfWriter, pages: dict[str, int]) -> None:
    """Root the destination tree in /Kids as pdfTeX does past six names: a
    middle node over leaves of two names each (pdfTeX's hold six)."""
    names = sorted(pages)
    leaves: list[PdfObject] = []
    for pair in (names[i : i + 2] for i in range(0, len(names), 2)):
        entries: list[PdfObject] = []
        for name in pair:
            page = writer.pages[pages[name]].indirect_reference
            entries += [TextStringObject(name), ArrayObject([page, NameObject("/Fit")])]
        leaves.append(_tree_node(writer, "/Names", entries, pair))
    middle = _tree_node(writer, "/Kids", leaves, names)
    root = DictionaryObject({NameObject("/Kids"): ArrayObject([middle])})
    writer.root_object[NameObject("/Names")] = DictionaryObject(
        {NameObject("/Dests"): writer._add_object(root)}
    )


def _tree_node(
    writer: PdfWriter, key: str, items: list[PdfObject], names: list[str]
) -> IndirectObject:
    """A name tree node holding ``items`` under ``key``, its /Limits the
    first and last of ``names``, added to ``writer``."""
    limits = ArrayObject([TextStringObject(names[0]), TextStringObject(names[-1])])
    node = DictionaryObject({NameObject(key): ArrayObject(items), NameObject("/Limits"): limits})
    return writer._add_object(node)


def _docx() -> bytes:
    """A ZIP with ``word/document.xml``: what the route lets go to LibreOffice."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def _insert(base: Path, insert: Path, out: Path, after_page, kind: str = "pdf") -> dict:
    """``insert_pages`` as the route calls it in the child, with a cap no
    fixture reaches."""
    return insert_pages(base, insert, out, after_page, kind, 10**9)


def _files(tmp_path: Path, base: bytes, insert: bytes) -> tuple[Path, Path, Path]:
    (tmp_path / "base.pdf").write_bytes(base)
    (tmp_path / "insert.pdf").write_bytes(insert)
    return tmp_path / "base.pdf", tmp_path / "insert.pdf", tmp_path / "out.pdf"


# ── Engine ───────────────────────────────────────────────────────────────────


def test_bookmarks_still_lead_to_their_pages(tmp_path):
    writer = _writer([200, 201, 202])
    for i in range(3):
        writer.add_outline_item(title=f"Chapter {i + 1}", page_number=i)
    writer.add_metadata({"/Title": "Term paper"})
    base, insert, out = _files(tmp_path, _bytes(writer), _pdf([300, 301]))

    _insert(base, insert, out, 1)

    reader = PdfReader(out)
    assert [(o.title, reader.get_destination_page_number(o)) for o in reader.outline] == [
        ("Chapter 1", 0),
        ("Chapter 2", 3),
        ("Chapter 3", 4),
    ]
    assert reader.metadata.title == "Term paper"


@pytest.mark.parametrize("index, kept", [(0, False), (2, False), (3, True)])
def test_page_labels_survive_only_when_appending(tmp_path, index, kept):
    """Printed numbers (i, ii, 1) would be wrong for every later page after an
    insertion before the end; appended pages continue the last range."""
    writer = _writer([200, 201, 202])
    writer.set_page_label(0, 1, style="/r")
    writer.set_page_label(2, 2, style="/D")
    base, insert, out = _files(tmp_path, _bytes(writer), _pdf([300]))

    _insert(base, insert, out, index)

    reader = PdfReader(out)
    assert ("/PageLabels" in reader.trailer["/Root"]) is kept
    if kept:
        assert reader.page_labels == ["i", "ii", "1", "2"]


def test_a_link_that_would_lead_into_the_pdf_is_dropped(tmp_path):
    """The inserted file names a destination "results" as the PDF does: after
    the merge its link would open the PDF's "results". Its other links stay."""
    base = _writer([200, 201, 202])
    base.add_named_destination("results", 2)
    insert = _writer([300, 301])
    insert.add_named_destination("results", 1)
    insert.add_named_destination("appendix", 1)
    for action in (_goto("results"), _goto("appendix"), _uri("https://example.org")):
        _link(insert, 0, action)
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    reader = PdfReader(out)
    assert sorted(_link_targets(reader, 1)) == ["appendix", "https://example.org"]
    assert reader.get_destination_page_number(reader.named_destinations["results"]) == 4


def test_a_destination_tree_with_kids_keeps_its_names(tmp_path):
    """pdfTeX roots the destination tree in /Kids once a document has more
    than six names (most LaTeX PDFs with links), and such a root must not
    hold /Names as well. From 7.2 pypdf's merge() folds the tree into one
    /Names array that takes the inserted file's names; before, the root keeps
    only its /Kids and the inserted file's named links go. Either way the
    PDF's names still lead where they did, and an inserted link to a name the
    PDF uses goes."""
    base = _writer([200, 201, 202])
    _kids_dests(base, {"intro": 0, "method": 1, "results": 2})
    _link(base, 0, _goto("results"))
    insert = _writer([300, 301])
    insert.add_named_destination("results", 0)
    insert.add_named_destination("appendix", 1)
    for action in (_goto("results"), _goto("appendix"), _uri("https://example.org")):
        _link(insert, 0, action)
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    reader = PdfReader(out)
    root = reader.trailer["/Root"]["/Names"]["/Dests"]
    shape = "/Names" if _FOLDS_DESTS else "/Kids"
    assert [key for key in ("/Kids", "/Names") if key in root] == [shape]
    pages = {"intro": 0, "method": 3, "results": 4}
    links = ["https://example.org"]
    if _FOLDS_DESTS:
        pages["appendix"] = 2
        links.insert(0, "appendix")
    assert _dest_pages(reader) == pages
    assert _link_targets(reader, 0) == ["results"]
    assert sorted(_link_targets(reader, 1)) == links


def test_an_insert_without_names_leaves_a_kids_tree_alone(tmp_path):
    """Most inserts bring no names, like this PDF without links. The PDF's
    tree keeps its /Kids, and its names still lead to their pages."""
    base = _writer([200, 201, 202])
    _kids_dests(base, {"intro": 0, "method": 1, "results": 2})
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _pdf([300]))

    _insert(base_path, insert_path, out, 1)

    reader = PdfReader(out)
    root = reader.trailer["/Root"]["/Names"]["/Dests"]
    assert [key for key in ("/Kids", "/Names") if key in root] == ["/Kids"]
    assert _dest_pages(reader) == {"intro": 0, "method": 2, "results": 3}


def test_a_name_counts_where_viewers_look_it_up(tmp_path):
    """The PDF keeps names in its destination tree and in the catalog's older
    /Dests as well. pypdf reads only the latter, pdf.js and PDFium look in the
    tree first: there "results" leads to the PDF's page. The inserted file's
    "intro" goes into the tree while the PDF's stays in the catalog, so either
    may win."""
    base = _writer([200, 201, 202])
    base.add_named_destination("results", 2)
    intro = ArrayObject([base.pages[0].indirect_reference, NameObject("/Fit")])
    base.root_object[NameObject("/Dests")] = DictionaryObject({NameObject("/intro"): intro})
    insert = _writer([300, 301])
    for name in ("results", "appendix", "intro"):
        insert.add_named_destination(name, 1)
        _link(insert, 0, _goto(name))
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    assert _link_targets(PdfReader(out), 1) == ["appendix"]


def _utf16(text: str) -> TextStringObject:
    """``text`` as a PDF may write it, in UTF-16."""
    return create_string_object(codecs.BOM_UTF16_BE + text.encode("utf-16-be"))


@pytest.mark.parametrize(
    "target, kept",
    [
        (TextStringObject("results\x1b\u656e\x1b"), False),
        (TextStringObject("results\x1ben\x1b"), False),
        (TextStringObject("\xef\xbb\xbfresults\xff"), False),
        (NameObject("/\ufeffresults"), False),
        (_utf16("appendix"), True),
    ],
    ids=[
        "language-code",
        "language-code-in-ascii",
        "utf-8-mark-and-bad-byte",
        "name-with-utf-8-mark",
        "ascii-in-utf-16",
    ],
)
def test_a_name_counts_only_as_printable_ascii(tmp_path, target, kept):
    """PDFium drops a language code (ESC en ESC) from a name and reads UTF-8
    after a byte-order mark, where pypdf keeps them: to it each of the first
    four names is "results", which leads to the PDF's page. The inserted file
    gives that name to a page of its own and jumps there as its first page
    opens; the jump goes. A name of printable ASCII reads the same in every
    viewer, in UTF-16 as well."""
    base = _writer([200, 201, 202])
    base.add_named_destination("results", 2)
    insert = _writer([300, 301])
    insert.add_named_destination(target[1:] if isinstance(target, NameObject) else target, 1)
    action = DictionaryObject({NameObject("/S"): NameObject("/GoTo"), NameObject("/D"): target})
    insert.pages[0][NameObject("/AA")] = DictionaryObject({NameObject("/O"): action})
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    assert len(PdfReader(out).pages[1].get("/AA", {})) == int(kept)


def _written_as_references(writer: PdfWriter, name: str) -> None:
    action = _goto(name)
    action[NameObject("/S")] = writer._add_object(NameObject("/GoTo"))
    _annot(writer, 0, {"/Subtype": writer._add_object(NameObject("/Link")), "/A": action})


def _link_with_dest(writer: PdfWriter, name: str) -> None:
    _annot(writer, 0, {"/Subtype": NameObject("/Link"), "/Dest": TextStringObject(name)})


def _after_a_web_link(writer: PdfWriter, name: str) -> None:
    action = _uri("https://example.org")
    action[NameObject("/Next")] = _goto(name)
    _link(writer, 0, action)


def _in_a_list_after_a_web_link(writer: PdfWriter, name: str) -> None:
    action = _uri("https://example.org")
    action[NameObject("/Next")] = ArrayObject([_uri("https://example.com"), _goto(name)])
    _link(writer, 0, action)


def _button(writer: PdfWriter, name: str) -> None:
    _annot(writer, 0, {"/Subtype": NameObject("/Widget"), "/A": _goto(name)})


def _button_on_release(writer: PdfWriter, name: str) -> None:
    triggers = DictionaryObject({NameObject("/U"): _goto(name)})
    _annot(writer, 0, {"/Subtype": NameObject("/Widget"), "/AA": triggers})


def _page_opening(writer: PdfWriter, name: str) -> None:
    writer.pages[0][NameObject("/AA")] = DictionaryObject({NameObject("/O"): _goto(name)})


@pytest.mark.parametrize("name, kept", [("results", False), ("appendix", True), ("nowhere", False)])
@pytest.mark.parametrize(
    "jump",
    [
        _link_with_dest,
        _written_as_references,
        _after_a_web_link,
        _in_a_list_after_a_web_link,
        _button,
        _button_on_release,
        _page_opening,
    ],
    ids=[
        "link-with-dest",
        "written-as-references",
        "after-a-web-link",
        "in-a-list-after-a-web-link",
        "button",
        "button-on-release",
        "page-opening",
    ],
)
def test_every_jump_into_the_pdf_is_dropped(tmp_path, jump, name, kept):
    """Written in any of these ways, a jump to "results" would open the
    PDF's page in the result and goes; one to "appendix", a name only the
    inserted file has, stays; one to "nowhere", a name neither has, goes as
    well."""
    base = _writer([200, 201, 202])
    base.add_named_destination("results", 2)
    insert = _writer([300, 301])
    insert.add_named_destination("results", 1)
    insert.add_named_destination("appendix", 1)
    jump(insert, name)
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    page = PdfReader(out).pages[1]
    assert len(page.get("/Annots", [])) + len(page.get("/AA", {})) == int(kept)


@pytest.mark.parametrize(
    "page, kept",
    [
        (lambda insert: NumberObject(0), False),
        (lambda insert: NumberObject(1), True),
        (lambda insert: insert.pages[1].indirect_reference, True),
    ],
    ids=["a-page-number-into-the-pdf", "a-page-number-of-an-inserted-page", "an-inserted-page"],
)
def test_a_jump_to_a_page_counts_in_the_result(tmp_path, page, kept):
    """Viewers take a page number for a page as well, counted in the result:
    there page 0 is the PDF's first page."""
    insert = _writer([300, 301])
    dest = ArrayObject([page(insert), NameObject("/Fit")])
    action = DictionaryObject({NameObject("/S"): NameObject("/GoTo"), NameObject("/D"): dest})
    _annot(insert, 0, {"/Subtype": NameObject("/Widget"), "/A": action})
    base_path, insert_path, out = _files(tmp_path, _pdf([200, 201, 202]), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    assert len(PdfReader(out).pages[1].get("/Annots", [])) == int(kept)


def test_an_action_chain_that_loops_is_dropped(tmp_path):
    """A /Next that leads back to its own action never ends: the check stops
    after a few steps, and the link goes."""
    insert = _writer([300, 301])
    action = _uri("https://example.org")
    ref = insert._add_object(action)
    action[NameObject("/Next")] = ref
    _annot(insert, 0, {"/Subtype": NameObject("/Link"), "/A": ref})
    base_path, insert_path, out = _files(tmp_path, _pdf([200, 201, 202]), _bytes(insert))

    _insert(base_path, insert_path, out, 1)

    assert len(PdfReader(out).pages[1].get("/Annots", [])) == 0


def test_a_page_action_many_pages_share_is_checked_once(tmp_path, monkeypatch):
    """A crafted file can give every page the same /AA: its actions are
    checked once, and it is filtered in place and once, so the pages still
    share it in the result instead of holding a copy each, and its entries
    are gone through once, not once for each page."""
    base = _writer([200, 201, 202])
    base.add_named_destination("results", 2)
    insert = _writer([300, 301, 302])
    insert.add_named_destination("appendix", 1)
    actions = DictionaryObject(
        {NameObject("/O"): _goto("results"), NameObject("/C"): _goto("appendix")}
    )
    shared = insert._add_object(actions)
    for page in insert.pages:
        page[NameObject("/AA")] = shared
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))
    checked, looked_up = [], []
    destinations = pdf_insert._destinations
    monkeypatch.setattr(
        pdf_insert, "_destinations", lambda item: checked.append(item) or destinations(item)
    )
    contain = pdf_insert._InsertedPages.contain_targets_of
    monkeypatch.setattr(
        pdf_insert._InsertedPages,
        "contain_targets_of",
        lambda self, item: looked_up.append(item) or contain(self, item),
    )

    _insert(base_path, insert_path, out, 1)

    pages = PdfReader(out).pages[1:4]
    assert len({page.raw_get("/AA").idnum for page in pages}) == 1
    assert list(pages[0]["/AA"]) == ["/C"]
    assert len(checked) == 2
    assert len(looked_up) == 2


def test_a_destination_many_annotations_lead_to_is_checked_once(tmp_path, monkeypatch):
    """A crafted file can give many annotations the same chain of actions:
    each destination in it is checked once, not once for each annotation."""
    insert = _writer([300, 301])
    insert.add_named_destination("appendix", 1)
    shared = insert._add_object(_goto("appendix"))
    for _ in range(3):
        _annot(insert, 0, {"/Subtype": NameObject("/Link"), "/A": shared})
    base_path, insert_path, out = _files(tmp_path, _pdf([200, 201, 202]), _bytes(insert))
    checked = []
    contain = pdf_insert._InsertedPages._contain
    monkeypatch.setattr(
        pdf_insert._InsertedPages,
        "_contain",
        lambda self, dest: checked.append(dest) or contain(self, dest),
    )

    _insert(base_path, insert_path, out, 1)

    assert _link_targets(PdfReader(out), 1) == ["appendix"] * 3
    assert len(checked) == 1


def test_a_name_the_pdf_lists_many_times_is_read_once(tmp_path, monkeypatch):
    """A crafted PDF can list one name object many times in its destination
    tree: it is read once, not once for each time it is listed."""
    base = _writer([200, 201, 202])
    key = base._add_object(TextStringObject("results"))
    dest = ArrayObject([base.pages[2].indirect_reference, NameObject("/Fit")])
    names = DictionaryObject({NameObject("/Names"): ArrayObject([key, dest] * 3)})
    base.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/Dests"): names})
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _pdf([300]))
    read = []
    name_of = pdf_insert._dest_name
    monkeypatch.setattr(pdf_insert, "_dest_name", lambda dest: read.append(dest) or name_of(dest))

    _insert(base_path, insert_path, out, 1)

    assert read.count("results") == 1


def test_a_destination_tree_that_loops_does_not_stop_the_insertion(tmp_path):
    """A damaged PDF's destination tree may list a node among its own /Kids:
    the check reads each array once, and the pages go in."""
    base = _writer([200, 201, 202])
    node = DictionaryObject()
    ref = base._add_object(node)
    node[NameObject("/Kids")] = ArrayObject([ref])
    base.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/Dests"): ref})
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _pdf([300]))

    assert _insert(base_path, insert_path, out, 1) == {"inserted_pages": 1, "page_count": 4}


def test_a_destination_tree_that_shares_its_names_reads_them_once():
    """A damaged PDF's tree may give many nodes the same /Names array: its
    names are read once, not once for each node."""
    writer = _writer([200, 201])
    names = writer._add_object(ArrayObject([TextStringObject("results"), ArrayObject()]))
    kids = [writer._add_object(DictionaryObject({NameObject("/Names"): names})) for _ in range(3)]
    tree = DictionaryObject({NameObject("/Kids"): ArrayObject(kids)})
    writer.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/Dests"): tree})

    assert len(pdf_insert._named_dests(writer)) == 1


@pytest.mark.parametrize("kids_first", [True, False], ids=["kids-first", "names-first"])
def test_an_array_that_is_names_and_kids_has_its_names_read(kids_first):
    """A crafted tree may use one array as one node's /Names and another's
    /Kids: its names are read wherever the walk meets it first, so none can
    hide from the check."""
    writer = _writer([200, 201])
    page = writer.pages[1].indirect_reference
    entries = [TextStringObject("results"), ArrayObject([page, NameObject("/Fit")])]
    shared = writer._add_object(ArrayObject(entries))
    as_names = writer._add_object(DictionaryObject({NameObject("/Names"): shared}))
    as_kids = writer._add_object(DictionaryObject({NameObject("/Kids"): shared}))
    # The walk takes the last node first.
    nodes = [as_names, as_kids] if kids_first else [as_kids, as_names]
    tree = DictionaryObject({NameObject("/Kids"): ArrayObject(nodes)})
    writer.root_object[NameObject("/Names")] = DictionaryObject({NameObject("/Dests"): tree})

    assert [name for name, _ in pdf_insert._named_dests(writer)] == ["results"]


@pytest.mark.parametrize(
    "names",
    [
        ArrayObject([NameObject("/Dests")]),
        DictionaryObject({NameObject("/Dests"): NumberObject(5)}),
        DictionaryObject(
            {NameObject("/Dests"): DictionaryObject({NameObject("/Names"): NumberObject(5)})}
        ),
    ],
    ids=["names-a-list", "dests-a-number", "tree-names-a-number"],
)
def test_an_odd_destination_list_does_not_stop_the_insertion(tmp_path, names):
    """A damaged PDF may hold the wrong kind of object under /Names or
    /Dests: the pages go in as if it had no names, and the inserted file's
    names with them."""
    base = _writer([200, 201, 202])
    base.root_object[NameObject("/Names")] = names
    insert = _writer([300])
    insert.add_named_destination("appendix", 0)
    _link(insert, 0, _goto("appendix"))
    base_path, insert_path, out = _files(tmp_path, _bytes(base), _bytes(insert))

    assert _insert(base_path, insert_path, out, 1) == {"inserted_pages": 1, "page_count": 4}
    assert _link_targets(PdfReader(out), 1) == ["appendix"]


@pytest.mark.parametrize(
    "image, index, neighbour_rotation, expected",
    [
        ((300, 400), 2, 0, _A4),
        ((400, 300), 2, 0, (842, 595)),
        ((300, 400), 0, 0, _A4),
        ((300, 400), 2, 90, _A4),
        ((400, 300), 2, 90, (842, 595)),
        ((300, 300), 2, 90, (842, 595)),
    ],
    ids=[
        "portrait",
        "landscape",
        "at-start",
        "turned-neighbour",
        "turned-neighbour-landscape",
        "square-keeps-the-neighbours-turn",
    ],
)
def test_an_image_page_takes_its_neighbours_size(
    tmp_path, image, index, neighbour_rotation, expected
):
    """A4 neighbour, the image's orientation: a phone photo fills an A4 page,
    a landscape chart a landscape one; a neighbour shown turned counts as
    shown."""
    writer = _writer([_A4[0]] * 2, height=_A4[1])
    if neighbour_rotation:
        writer.pages[max(index - 1, 0)].rotate(neighbour_rotation)
    (tmp_path / "photo.png").write_bytes(_png(image))
    image_pdf = tmp_path / "photo.pdf"
    _ImageToPdfConverter().convert(tmp_path / "photo.png", image_pdf)
    base = tmp_path / "base.pdf"
    base.write_bytes(_bytes(writer))
    out = tmp_path / "out.pdf"

    assert _insert(base, image_pdf, out, index, kind="image") == {
        "inserted_pages": 1,
        "page_count": 3,
    }

    page = PdfReader(out).pages[index]
    assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) == expected
    # Fitted and centred: one uniform scale, the image touching two opposite edges.
    a, _, _, d, e, f = (
        float(n)
        for n in re.findall(
            rb"(\S+) (\S+) (\S+) (\S+) (\S+) (\S+) cm", page.get_contents().get_data()
        )[0]
    )
    w, h = image[0] * 72 / 150, image[1] * 72 / 150
    assert a == pytest.approx(d)
    assert min(e, f) == pytest.approx(0, abs=0.01)
    assert a * w + 2 * e == pytest.approx(expected[0], abs=0.01)
    assert a * h + 2 * f == pytest.approx(expected[1], abs=0.01)


def test_a_pdf_without_pages_is_refused(tmp_path):
    base, insert, out = _files(tmp_path, _bytes(PdfWriter()), _pdf([300]))

    refused = _insert(base, insert, out, None)["refused"]

    assert (refused["code"], refused["field"]) == ("invalid_pdf", "file")


@pytest.mark.parametrize(
    "base_pages, insert_pages_, field", [(4, 1, "file"), (2, 2, "insert_file")]
)
def test_the_page_cap_names_the_file(tmp_path, monkeypatch, base_pages, insert_pages_, field):
    """Over the cap alone it is the PDF; only together, the file to insert.
    Both messages name the next step."""
    monkeypatch.setattr(pdf_insert, "_MAX_SELECTION_PAGES", 3)
    base, insert, out = _files(tmp_path, _pdf([200] * base_pages), _pdf([300] * insert_pages_))

    refused = _insert(base, insert, out, None)["refused"]

    assert (refused["code"], refused["field"]) == ("pdf_too_many_pages", field)
    assert "/api/v1/pdf/extract" in refused["message"]


def test_a_position_past_the_end_names_the_page_count(tmp_path):
    base, insert, out = _files(tmp_path, _pdf([200, 201, 202]), _pdf([300]))

    refused = _insert(base, insert, out, 4)["refused"]

    assert (refused["code"], refused["field"], refused["page_count"]) == (
        "invalid_position",
        "after_page",
        3,
    )
    assert not out.exists()


def test_an_encrypted_pdf_is_counted_by_its_pages(tmp_path):
    """pypdf before 6.21.3 took an encrypted PDF's page count from the file
    unchecked; the position check and the headers rest on the pages the clone
    holds."""
    writer = _writer([200, 201, 202])
    writer.encrypt(user_password="", owner_password="owner")
    claimed_one = re.sub(rb"/Count 3", b"/Count 1", _bytes(writer), count=1)
    base, insert, out = _files(tmp_path, claimed_one, _pdf([300]))

    assert _insert(base, insert, out, 3) == {"inserted_pages": 1, "page_count": 4}


def test_the_result_stops_at_the_output_cap(tmp_path):
    base, insert, out = _files(tmp_path, _pdf([200] * 20), _pdf([300] * 20))

    with pytest.raises(OutputTooLargeError):
        insert_pages(base, insert, out, None, "pdf", 1000)


def test_an_unreadable_word_result_is_the_word_files_problem(tmp_path):
    """What LibreOffice wrote is the Word file's problem, not a "PDF" the
    user never uploaded."""
    base, insert, out = _files(tmp_path, _pdf([200]), b"%PDF-1.7 broken")

    refused = _insert(base, insert, out, None, kind="docx")["refused"]

    assert (refused["code"], refused["field"]) == ("word_not_converted", "insert_file")


def test_word_needs_libreoffice(tmp_path, monkeypatch):
    monkeypatch.setattr(document, "_soffice_available", lambda: False)
    with pytest.raises(WordNotConvertedError, match="save it as a PDF"):
        word_to_pdf(tmp_path / "in.docx", tmp_path / "out.pdf")


def test_word_never_takes_the_simple_engine(tmp_path, monkeypatch):
    """mammoth drops images and layout: an operator who chose it gets the
    PDF advice, not a rough page in the middle of a finished document."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "office_engine", "mammoth")
    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    with pytest.raises(WordNotConvertedError):
        word_to_pdf(tmp_path / "in.docx", tmp_path / "out.pdf")


def test_word_conversion_failure_names_no_internals(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("soffice exited with status 1: secret path /tmp/x")

    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    monkeypatch.setattr(document, "_convert_via_libreoffice", fail)
    (tmp_path / "in.docx").write_bytes(_docx())
    with pytest.raises(WordNotConvertedError) as info:
        word_to_pdf(tmp_path / "in.docx", tmp_path / "out.pdf")
    assert "soffice" not in str(info.value) and "save it as a PDF" in str(info.value)


def _zip_with_a_bad_name() -> bytes:
    """A ZIP whose member name is flagged UTF-8 but isn't: listing it raises
    UnicodeDecodeError, not BadZipFile."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
        archive.writestr("placeholder.xml", "x")
    data = buf.getvalue()
    name = b"placeholder.xml"
    bad = b"\xff" * len(name)
    assert data.count(name) == 2, "ZIP layout changed — test setup bug"
    data = data.replace(name, bad)
    # Set the UTF-8 flag (bit 11) in the member's local and central header.
    for magic, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.rindex(magic, 0, data.index(bad, data.index(magic)))
        flags = int.from_bytes(data[start + offset : start + offset + 2], "little") | 0x800
        data = data[: start + offset] + flags.to_bytes(2, "little") + data[start + offset + 2 :]
    return data


@pytest.mark.parametrize(
    "content", [b"{\\rtf1 hello}", _zip_with_a_bad_name()], ids=["rtf", "bad-zip-name"]
)
def test_word_refuses_what_is_not_a_docx(tmp_path, monkeypatch, content):
    """Neither a renamed RTF nor a ZIP that can't be listed reaches LibreOffice;
    both get the Word advice, not a 500."""
    called = []
    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    monkeypatch.setattr(document, "_convert_via_libreoffice", lambda *a, **k: called.append(a))
    (tmp_path / "in.docx").write_bytes(content)
    with pytest.raises(WordNotConvertedError, match=".docx format"):
        word_to_pdf(tmp_path / "in.docx", tmp_path / "out.pdf")
    assert called == []


def _post(
    client,
    auth_headers,
    base: bytes,
    insert: bytes,
    insert_name="insert.pdf",
    base_name="report.pdf",
    **data,
):
    return client.post(
        "/api/v1/pdf/insert",
        files={
            "file": (base_name, base, "application/pdf"),
            "insert_file": (insert_name, insert, "application/octet-stream"),
        },
        data={k: str(v) for k, v in data.items()},
        headers=auth_headers,
    )


def _field(response) -> str | None:
    return response.headers.get("X-FileMorph-Error-Field")


def _code(response) -> str | None:
    return response.headers.get("X-FileMorph-Error-Code")


def test_route_inserts_after_the_given_page(client, auth_headers):
    r = _post(client, auth_headers, _pdf([200, 201, 202]), _pdf([300]), after_page=2)

    assert r.status_code == 200, r.text
    assert _widths(r.content) == [200, 201, 300, 202]
    assert r.headers["X-FileMorph-Inserted-Pages"] == "1"
    assert r.headers["X-FileMorph-Page-Count"] == "4"
    assert "report_inserted.pdf" in r.headers["content-disposition"]


@pytest.mark.parametrize(
    "data, expected",
    [
        ({}, [200, 201, 300]),
        ({"after_page": 0}, [300, 200, 201]),
        ({"after_page": 2}, [200, 201, 300]),
    ],
    ids=["end-by-default", "start", "after-the-last"],
)
def test_route_start_and_end(client, auth_headers, data, expected):
    r = _post(client, auth_headers, _pdf([200, 201]), _pdf([300]), **data)

    assert r.status_code == 200, r.text
    assert _widths(r.content) == expected


def test_route_refuses_a_page_past_the_end_and_names_the_count(client, auth_headers):
    r = _post(client, auth_headers, _pdf([200, 201, 202]), _pdf([300]), after_page=4)

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("invalid_position", "after_page")
    assert r.headers["X-FileMorph-Page-Count"] == "3"


def test_route_fits_an_image_to_its_neighbour(client, auth_headers):
    base = _bytes(_writer([_A4[0]] * 2, height=_A4[1]))

    r = _post(
        client, auth_headers, base, _png((300, 400)), insert_name="signature.png", after_page=1
    )

    assert r.status_code == 200, r.text
    page = PdfReader(BytesIO(r.content)).pages[1]
    assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) == _A4


def test_route_inserts_a_word_file_through_libreoffice(client, auth_headers, monkeypatch):
    def libreoffice(input_path, output_path, timeout_s):
        output_path.write_bytes(_pdf([400, 401]))

    monkeypatch.setattr(document, "_soffice_available", lambda: True)
    monkeypatch.setattr(document, "_convert_via_libreoffice", libreoffice)
    r = _post(
        client,
        auth_headers,
        _pdf([200, 201]),
        _docx(),
        insert_name="statement.docx",
        after_page=1,
    )

    assert r.status_code == 200, r.text
    assert _widths(r.content) == [200, 400, 401, 201]
    assert r.headers["X-FileMorph-Inserted-Pages"] == "2"


def test_route_word_without_libreoffice_says_what_to_do(client, auth_headers, monkeypatch):
    monkeypatch.setattr(document, "_soffice_available", lambda: False)
    r = _post(client, auth_headers, _pdf([200]), b"PK\x03\x04docx", insert_name="statement.docx")

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("word_not_converted", "insert_file")
    assert "save it as a PDF" in r.json()["detail"]


@pytest.mark.parametrize(
    "name, hint", [("notes.txt", "can't be inserted"), ("thesis.odt", ".docx")]
)
def test_route_refuses_other_file_types(client, auth_headers, name, hint):
    r = _post(client, auth_headers, _pdf([200]), b"hello", insert_name=name)

    assert r.status_code == 415
    assert (_code(r), _field(r)) == ("unsupported_format", "insert_file")
    assert hint in r.json()["detail"]


def test_route_needs_a_pdf_to_insert_into(client, auth_headers):
    r = _post(client, auth_headers, b"PK\x03\x04", _pdf([300]), base_name="report.docx")

    assert r.status_code == 422
    assert _field(r) == "file"


@pytest.mark.parametrize("field", ["file", "insert_file"])
def test_route_names_the_unreadable_pdf(client, auth_headers, field):
    broken = b"%PDF-1.7\nthis is not a PDF\n%%EOF"
    files = {"file": _pdf([200]), "insert_file": _pdf([300])}
    files[field] = broken

    r = _post(client, auth_headers, files["file"], files["insert_file"])

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("invalid_pdf", field)
    assert "Traceback" not in r.text


def test_route_names_a_locked_pdf(client, auth_headers):
    writer = _writer([200])
    writer.encrypt("secret")

    r = _post(client, auth_headers, _bytes(writer), _pdf([300]))

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("pdf_encrypted", "file")


def test_route_blocks_an_executable_as_the_file_to_insert(client, auth_headers):
    r = _post(client, auth_headers, _pdf([200]), b"MZ\x90\x00 not a pdf", insert_name="x.pdf")

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("file_type_not_permitted", "insert_file")


def test_route_answers_a_refusal_with_its_field(client, auth_headers, monkeypatch):
    """What the child refuses comes back as a 400 that names the field."""

    def refuse(*args, **kwargs):
        return {
            "refused": {
                "code": "pdf_too_many_pages",
                "field": "insert_file",
                "message": "Together the files have too many pages.",
            }
        }

    monkeypatch.setattr("app.api.routes.pdf_pages.run_isolated", refuse)
    r = _post(client, auth_headers, _pdf([200]), _pdf([300]))

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("pdf_too_many_pages", "insert_file")
    assert r.json()["detail"] == "Together the files have too many pages."


@pytest.mark.parametrize(
    "refused",
    [
        {"code": "invalid_pdf", "field": "file\r\nX-Injected: 1", "message": "x"},
        {"code": "invalid pdf\r\n", "field": "file", "message": "x"},
    ],
    ids=["unknown-field", "code-not-a-name"],
)
def test_route_takes_only_known_fields_and_plain_codes_from_the_child(
    client, auth_headers, monkeypatch, refused
):
    """What the sandboxed child reports goes into headers and logs: anything
    but a known field and a plain code is a generic failure."""
    monkeypatch.setattr(
        "app.api.routes.pdf_pages.run_isolated", lambda *a, **k: {"refused": refused}
    )
    r = _post(client, auth_headers, _pdf([200]), _pdf([300]))

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("invalid_pdf", None)
    assert "X-Injected" not in r.headers


def test_route_reads_no_pdf_in_the_app_process(client, auth_headers, monkeypatch):
    """All PDF work runs within the child's limits: the app process reads no PDF."""

    def no_pdf_here(*args, **kwargs):
        raise AssertionError("a PDF was read in the app process")

    monkeypatch.setattr("app.converters.pdf_pages._open_reader", no_pdf_here)
    monkeypatch.setattr("app.converters.pdf_insert._open_reader", no_pdf_here)
    r = _post(client, auth_headers, _pdf([200, 201]), _pdf([300]), after_page=1)

    assert r.status_code == 200, r.text
    assert _widths(r.content) == [200, 300, 201]


def test_route_too_complex_points_on(client, auth_headers, monkeypatch):
    def too_complex(*args, too_large, **kwargs):
        raise TooComplexError(too_large)

    monkeypatch.setattr("app.api.routes.pdf_pages.run_isolated", too_complex)
    r = _post(client, auth_headers, _pdf([200]), _pdf([300]))

    assert r.status_code == 400
    assert _code(r) == "pdf_too_complex"
    assert "/api/v1/pdf/extract" in r.json()["detail"]


def test_route_hides_an_unexpected_failure(client, auth_headers, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("isolated pdf-insert failed: KeyError /secret/path")

    monkeypatch.setattr("app.api.routes.pdf_pages.run_isolated", boom)
    r = _post(client, auth_headers, _pdf([200]), _pdf([300]))

    assert r.status_code == 400
    assert _code(r) == "invalid_pdf"
    assert "secret" not in r.text and "KeyError" not in r.text


def test_route_names_a_damaged_image(client, auth_headers, monkeypatch):
    """A truncated JPEG passes the format check and fails while decoding:
    a 400 that names the field, not a bare 500. Importing WeasyPrint sets
    Pillow's LOAD_TRUNCATED_IMAGES for the whole process (then Pillow pads a
    cut-off image instead of failing), and an earlier test may have imported
    it: the test sets Pillow's default itself."""
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", False)
    buf = BytesIO()
    Image.effect_noise((200, 200), 90).convert("RGB").save(buf, format="JPEG")
    truncated = buf.getvalue()[: len(buf.getvalue()) // 2]

    r = _post(client, auth_headers, _pdf([200]), truncated, insert_name="scan.jpg")

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("image_unreadable", "insert_file")


# pytest resets the warning filters per test; apply_hardening turns the warning into
# an error at startup, so do the same here.
@pytest.mark.filterwarnings("error::PIL.Image.DecompressionBombWarning")
@pytest.mark.parametrize("limit", [100, 1000], ids=["over-twice-the-limit", "just-over"])
def test_route_names_an_image_over_the_size_limit(client, auth_headers, monkeypatch, limit):
    """40 x 40 pixels against a limit of 100 raises Pillow's error, against
    1000 its warning (made an error at startup): both are decompression_bomb."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)

    r = _post(client, auth_headers, _pdf([200]), _png((40, 40)), insert_name="big.png")

    assert r.status_code == 400
    assert (_code(r), _field(r)) == ("decompression_bomb", "insert_file")


def test_route_turns_a_portrait_photo_upright(client, auth_headers):
    """A phone photo stored landscape with EXIF orientation 6 is a portrait:
    it gets a portrait page next to an A4 page."""
    tags = Image.Exif()
    tags[0x0112] = 6  # Orientation
    buf = BytesIO()
    Image.new("RGB", (400, 300), (200, 30, 30)).save(buf, format="JPEG", exif=tags.tobytes())
    base = _bytes(_writer([_A4[1]] * 2, height=_A4[0]))  # landscape A4 neighbours

    r = _post(client, auth_headers, base, buf.getvalue(), insert_name="photo.jpg", after_page=1)

    assert r.status_code == 200, r.text
    page = PdfReader(BytesIO(r.content)).pages[1]
    assert (round(float(page.mediabox.width)), round(float(page.mediabox.height))) == _A4


def test_route_keeps_to_the_output_cap(client, auth_headers, monkeypatch):
    real = quotas_module.get_quota

    def small_cap(tier):
        return dataclasses.replace(real(tier), output_cap_bytes=100)

    monkeypatch.setattr("app.api.routes.pdf_pages.get_quota", small_cap)
    r = _post(client, auth_headers, _pdf([200]), _pdf([300]))

    assert r.status_code == 413
    assert _code(r) == "output_cap_exceeded"


@pytest.mark.parametrize("field", ["file", "insert_file"])
def test_route_names_the_file_over_the_size_cap(client, auth_headers, monkeypatch, field):
    real = quotas_module.get_quota
    big = _pdf([200] * 40)
    small = _pdf([200])

    def cap(tier):
        return dataclasses.replace(real(tier), max_file_size_bytes=len(small) + 10)

    monkeypatch.setattr("app.api.routes.pdf_pages.get_quota", cap)
    files = {"file": small, "insert_file": small}
    files[field] = big
    r = _post(client, auth_headers, files["file"], files["insert_file"])

    assert r.status_code == 413
    assert (_code(r), _field(r)) == ("input_too_large", field)


def test_insert_headers_are_exposed_cross_origin():
    """Network quadruple (c): a cross-origin page can read what the insertion
    reports — counts, and which field an error belongs to."""
    from starlette.middleware.cors import CORSMiddleware

    from app.main import app

    cors = next(m for m in app.user_middleware if m.cls is CORSMiddleware)
    expose = cors.kwargs["expose_headers"]
    for header in (
        "X-FileMorph-Error-Field",
        "X-FileMorph-Inserted-Pages",
        "X-FileMorph-Page-Count",
    ):
        assert header in expose


def test_docs_quote_the_insert_limits():
    """security-overview.md names the child's limits as _isolated sets them."""
    from app.converters import _isolated

    _, function, memory, seconds, file_bytes = _isolated._STEPS["pdf-insert"]
    assert function == "insert_pages"
    text = (Path(__file__).resolve().parent.parent / "docs" / "security-overview.md").read_text(
        encoding="utf-8"
    )
    expected = (
        f"stopped after {seconds} seconds, capped at {memory // _isolated._GIB} GiB of address "
        f"space and {file_bytes // _isolated._GIB} GiB per file written"
    )
    assert expected in " ".join(text.split())


# ── Page ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "prefix, h1, position_hint",
    [
        ("/en", "Insert pages into a PDF", "not by the printed page numbers"),
        ("/de", "Seiten in ein PDF einfügen", "nicht nach der gedruckten Seitenzahl"),
    ],
)
def test_the_page_offers_both_files_and_the_position(client, prefix, h1, position_hint):
    """The page has the two upload fields, the three positions (the end
    preselected), the counting hint and "Insert something else" — in the
    page's language."""
    html = client.get(f"{prefix}/pdf/insert").text

    assert h1 in html
    assert 'data-endpoint="/api/v1/pdf/insert"' in html
    for dom_id in ("pdf-drop", "pdf-insert-drop", "pdf-after-page", "pdf-insert-more"):
        assert f'id="{dom_id}"' in html
    assert re.search(r'value="end"[^>]*checked', html)
    assert position_hint in html
    accept = re.search(r'id="pdf-insert-file"[^>]*accept="([^"]+)"', html, re.S).group(1)
    assert {".pdf", ".docx", ".jpg", ".png"} <= set(accept.split(","))
