# SPDX-License-Identifier: AGPL-3.0-or-later
"""Insert pages into a PDF — a "Morph > Convert" structural operation.

``POST /api/v1/pdf/insert`` (``app/api/routes/pdf_pages.py``) puts a whole
second file into a PDF — at the start, after a given page or at the end. The
file can be a PDF, a Word document (``.docx``, rendered by LibreOffice:
``word_to_pdf``) or an image (one page: ``image_to_pdf``). Both run in the app
process, like ``/convert``. ``insert_pages`` then reads both PDFs, checks the
position and assembles the result in a child process with memory and time
limits (``app/converters/_isolated.py``), like ``/pdf/compress``: all PDF
work stays within those limits, none runs in the app process — but for the
PDF Pillow writes for a TIFF whose pages differ in resolution, which
``image_to_pdf`` reads back to give each page its size. A problem
the user can fix comes back as data (``{"refused": …}``) naming the form
field, so the route can say which input it is about.

The PDF is cloned, not rebuilt: its bookmarks, links, named destinations, form
fields, document info, XMP metadata and language survive, and its bookmarks
keep leading to their pages, but for the cases below. Its page labels (printed
numbers such as i, ii, 1, 2) survive only when the pages go at the end —
anywhere else every later label would be wrong, so viewers fall back to plain
page numbers. The inserted file's bookmarks are not taken over. A link, button
or other annotation on an inserted page is dropped if its destination (/Dest)
or a GoTo action in its /A or /AA could lead into the PDF — one to a
destination name the PDF uses as well, say — and so is an action a page runs
as it opens or closes (/AA) if a GoTo action in it could; actions chained
after another (/Next) count as well. A name counts only if pypdf reads it as
printable ASCII and if it leads to an inserted page wherever a viewer may look
it up in the result, as pypdf reads the names there: a jump to a name that
exists nowhere goes too. The check is a best effort: actions that run
JavaScript, give a viewer command (/Named), follow an article thread or act on
form fields (SubmitForm, ResetForm, Hide) are not looked into, nor are the
actions of a form field's /Parent, a page's steps in full-screen mode
(/PresSteps), and the address of a web link or an action that opens a file
(GoToR, GoToE, Launch), which a viewer may resolve to a place in the PDF
itself (#page=2). The inserted file's own names are kept as they are: one a
viewer reads as a name of the PDF — the same name where the PDF keeps its
names in the catalog's /Dests, or a crafted one — may lead the PDF's links and
bookmarks there to an inserted page. Likewise a name of the PDF that isn't
printable ASCII may read in a viewer as one of the inserted file's names and
lead a jump on an inserted page into the PDF. Where the PDF's destination tree
has /Kids at its root and pypdf leaves them there (before 7.2), the inserted
file's names go and with them all named links on its pages. A destination of
the PDF that gives its page by number, not by reference, keeps the number:
pages inserted before that page shift where it leads.

An image page — or a page for each page of a multi-page TIFF — gets the size
of its neighbour — the page before it, or the first page when it goes at the
start — turned to the image's orientation, with the image fitted and centred.
"""

from __future__ import annotations

import logging
import subprocess
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

from app.converters.base import EncryptedPdfError, InvalidInputError, OutputTooLargeError
from app.converters.pdf_pages import (
    _MAX_SELECTION_PAGES,
    UnreadablePdfError,
    _open_reader,
    _reading_pdf,
)
from app.core.image_hardening import _UNREADABLE_IMAGE

if TYPE_CHECKING:
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, PdfObject

logger = logging.getLogger(__name__)

_SAVE_AS_PDF = "In Word, save it as a PDF (File → Save as → PDF) and insert the PDF."
_NOT_CONVERTED = f"The Word file couldn't be converted. {_SAVE_AS_PDF}"
_TOO_MANY_PAGES = (
    f"This PDF has more than {_MAX_SELECTION_PAGES:,} pages, the most an insertion handles. "
    f"Extract up to {_MAX_SELECTION_PAGES:,} pages with /api/v1/pdf/extract first."
)
_TOO_MANY_TOGETHER = (
    f"Together the files have more than {_MAX_SELECTION_PAGES:,} pages, the most an "
    f"insertion handles. Extract fewer pages from either file with /api/v1/pdf/extract first."
)
# Steps the check of one annotation's jumps may take, far more than any real
# one needs; past them it counts as leading into the PDF (a /Next that loops).
_MAX_ACTIONS = 100


class WordNotConvertedError(InvalidInputError):
    """A Word file that can't be turned into pages here: no LibreOffice on
    this server (or the operator chose the simple engine), a file that isn't
    a .docx, is over the unpacked-size limit or packed in a way Word doesn't
    use, or LibreOffice failed on it. The message says to insert it as a
    PDF instead."""

    error_code = "word_not_converted"


def image_to_pdf(input_path: Path, output_path: Path) -> None:
    """Write the PDF of an image the way image → PDF does — a page, or a page
    for each page of a multi-page TIFF; metadata stripped, turned upright,
    alpha flattened. Past the format check Pillow
    can still fail on a damaged image (a truncated JPEG raises ``OSError``):
    that is the file's fault, so it becomes an ``InvalidInputError``. An
    image over the size limit keeps its own error (``DECOMPRESSION_BOMB``)."""
    from app.converters.image import _ImageToPdfConverter
    from app.core.image_hardening import DECOMPRESSION_BOMB

    try:
        _ImageToPdfConverter().convert(input_path, output_path)
    except (InvalidInputError, *DECOMPRESSION_BOMB):
        raise
    except Exception as exc:
        logger.info("image for insertion unreadable: %s", type(exc).__name__)
        raise InvalidInputError(_UNREADABLE_IMAGE, code="image_unreadable") from None


def _is_docx(path: Path) -> bool:
    """Whether ``path`` looks like a Word document: a ZIP with
    ``word/document.xml``. A ZIP that can't even be listed (a damaged one, a
    member name that isn't valid UTF-8) is none."""
    try:
        with zipfile.ZipFile(path) as archive:
            return "word/document.xml" in archive.namelist()
    except Exception:
        return False


def word_to_pdf(input_path: Path, output_path: Path) -> None:
    """Render a ``.docx`` with LibreOffice. Not with the simple engine
    (mammoth): it drops images and much of the layout, and in the middle of a
    finished document that would look like our mistake. LibreOffice picks its
    import filter from the content, not the name, so only a ZIP holding
    ``word/document.xml`` goes to it: a renamed RTF, DOC or HTML file doesn't
    reach those importers."""
    from app.converters.document import (
        _convert_via_libreoffice,
        _soffice_available,
        _unpacked_within_limit,
    )
    from app.core.config import settings

    if settings.office_engine.lower() == "mammoth" or not _soffice_available():
        raise WordNotConvertedError(f"This server doesn't convert Word files. {_SAVE_AS_PDF}")
    if not _is_docx(input_path):
        raise WordNotConvertedError(f"This isn't a Word document in .docx format. {_SAVE_AS_PDF}")
    if not _unpacked_within_limit(input_path):
        raise WordNotConvertedError(
            "This Word file is too large once unpacked, or packed in a way Word doesn't use. "
            f"{_SAVE_AS_PDF}"
        )
    try:
        _convert_via_libreoffice(
            input_path, output_path, timeout_s=settings.office_subprocess_timeout_seconds
        )
    except (subprocess.TimeoutExpired, RuntimeError) as exc:
        logger.info("word to pdf for insertion failed: %s", type(exc).__name__)
        raise WordNotConvertedError(_NOT_CONVERTED) from None


def _resolved(obj: DictionaryObject, key: str) -> PdfObject | None:
    """``obj[key]``, resolved where it is a reference, or ``None``."""
    value = obj.get(key)
    return None if value is None else value.get_object()


def _dest_name(dest: PdfObject | None) -> str | None:
    """The name ``dest`` leads to, as viewers look it up — a name object
    without its slash, a string as it is — or ``None`` if it is neither."""
    from pypdf.generic import NameObject

    if isinstance(dest, NameObject):
        return dest[1:]
    return str(dest) if isinstance(dest, str) else None


def _destinations(item: PdfObject) -> list[PdfObject | None] | None:
    """Every destination ``item`` — an annotation, or an action a page runs
    as it opens or closes — can lead to: its /Dest, and the /D of each GoTo
    action in its /A, its /AA and their /Next chains. ``None`` if that takes
    more than ``_MAX_ACTIONS`` steps."""
    from pypdf.generic import ArrayObject, DictionaryObject

    dests, todo, budget = [], [item], _MAX_ACTIONS
    while todo:
        node = todo.pop().get_object()
        if isinstance(node, DictionaryObject):
            if "/Dest" in node:
                dests.append(node["/Dest"])
            if _resolved(node, "/S") == "/GoTo":
                dests.append(_resolved(node, "/D"))
            chained = [node[key] for key in ("/A", "/Next") if key in node]
            aa = _resolved(node, "/AA")  # actions keyed by what sets them off
            triggered = aa.values() if isinstance(aa, DictionaryObject) else ()
        elif isinstance(node, ArrayObject):  # a /Next of several actions
            chained, triggered = node, ()
        else:
            continue
        budget -= len(chained) + len(triggered)
        if budget < 0:
            return None
        todo += chained
        todo += triggered
    return dests


def _display_size(page) -> tuple[float, float]:
    """Width and height a viewer shows ``page`` at: its crop box, turned by
    its /Rotate."""
    width, height = abs(float(page.cropbox.width)), abs(float(page.cropbox.height))
    return (height, width) if page.rotation % 180 else (width, height)


def _fit_image_page(page, width: float, height: float):
    """``page`` — the one page Pillow wrote for an image — resized to
    ``width`` × ``height`` turned to the image's orientation, the image fitted
    and centred."""
    from pypdf import Transformation
    from pypdf.generic import RectangleObject

    w, h = float(page.mediabox.width), float(page.mediabox.height)
    if (w - h) * (width - height) < 0:  # a square image keeps the neighbour's turn
        width, height = height, width
    scale = min(width / w, height / h)
    page.add_transformation(
        Transformation().scale(scale).translate((width - w * scale) / 2, (height - h * scale) / 2)
    )
    page.mediabox = RectangleObject((0, 0, width, height))
    return page


def _dests_root(writer: PdfWriter) -> PdfObject | None:
    """The root node of the PDF's named-destination tree, or ``None``."""
    names = writer.root_object.get("/Names")
    dests = names.get_object().get("/Dests") if names is not None else None
    return dests.get_object() if dests is not None else None


def _drop_damaged_names(writer: PdfWriter) -> None:
    """Drop the PDF's /Names, the /Dests in it or the /Names array at the
    top of that tree where it isn't the dictionary or array it must be, as in
    a damaged PDF: no name can be looked up there, and pypdf's merge() fails
    on it when the inserted file brings names."""
    from pypdf.generic import ArrayObject, DictionaryObject

    node = writer.root_object
    levels = (("/Names", DictionaryObject), ("/Dests", DictionaryObject), ("/Names", ArrayObject))
    for key, kind in levels:
        if key not in node:
            return
        if not isinstance(node[key], kind):
            del node[key]
            return
        node = node[key]


def _named_dests(writer: PdfWriter) -> list[tuple[str, PdfObject | None]]:
    """Each destination name of the result, as pypdf reads it, with a
    destination it leads to, wherever a viewer may look it up: every /Names
    array of the destination tree — of a node with /Kids as well — and the
    catalog's older /Dests."""
    from pypdf.generic import ArrayObject, DictionaryObject

    pairs, seen_names, seen_kids = [], set(), set()
    root = _dests_root(writer)
    nodes = [] if root is None else [root]
    while nodes:
        node = nodes.pop().get_object()
        if not isinstance(node, DictionaryObject):
            continue
        # A damaged tree may loop or share an array among many nodes: each
        # array is read once as /Names and once as /Kids, so one that is
        # both still has its names read.
        names = _resolved(node, "/Names")
        if isinstance(names, ArrayObject) and id(names) not in seen_names:
            seen_names.add(id(names))
            pairs += zip(names[::2], names[1::2])
        kids = _resolved(node, "/Kids")
        if isinstance(kids, ArrayObject) and id(kids) not in seen_kids:
            seen_kids.add(id(kids))
            nodes += kids
    dests = _resolved(writer.root_object, "/Dests")
    if isinstance(dests, DictionaryObject):
        pairs += dests.items()
    # A crafted PDF may list one name object many times: each is read once,
    # and kept, so that its id stays its own.
    read: dict[int, tuple[PdfObject, str | None]] = {}
    named = []
    for key, value in pairs:
        key = key.get_object()
        if id(key) not in read:
            read[id(key)] = (key, _dest_name(key))
        if (name := read[id(key)][1]) is not None:
            named.append((name, value.get_object()))
    return named


class _InsertedPages:
    """The inserted pages of the result, to tell whether an annotation or a
    page action on them can lead only to them."""

    def __init__(self, writer: PdfWriter, index: int, added: int) -> None:
        pages = writer.pages[index : index + added]
        self._refs = {page.indirect_reference.idnum for page in pages}
        self._indexes = range(index, index + added)
        self._names: dict[str, bool] = {}  # whether a name leads here wherever it is
        for name, dest in _named_dests(writer):
            self._names[name] = self._names.get(name, True) and self._explicit(dest)
        # Each item and each destination checked, with the answer: keeping
        # the object keeps its id its own.
        self._checked: dict[int, tuple[PdfObject, bool]] = {}
        self._dests_checked: dict[int, tuple[PdfObject | None, bool]] = {}

    def contain_targets_of(self, item: PdfObject) -> bool:
        """Whether everywhere ``item`` — an annotation or a page action — can
        lead to is one of these pages. An item that many pages share is
        checked once, and so is a destination that many items lead to."""
        item = item.get_object()
        if id(item) not in self._checked:
            dests = _destinations(item)
            safe = dests is not None and all(self._contain_once(dest) for dest in dests)
            self._checked[id(item)] = (item, safe)
        return self._checked[id(item)][1]

    def _contain_once(self, dest: PdfObject | None) -> bool:
        if id(dest) not in self._dests_checked:
            self._dests_checked[id(dest)] = (dest, self._contain(dest))
        return self._dests_checked[id(dest)][1]

    def _contain(self, dest: PdfObject | None) -> bool:
        name = _dest_name(dest)
        if name is None:
            return self._explicit(dest)
        # Only a name pypdf reads as printable ASCII counts: PDFium drops a
        # language code (ESC … ESC) from a name and reads UTF-8 after a
        # byte-order mark where pypdf keeps the mark (before bytes that
        # aren't UTF-8, or in a name object), and may then find one of the
        # PDF's names.
        return name.isascii() and name.isprintable() and self._names.get(name, False)

    def _explicit(self, dest: PdfObject | None) -> bool:
        """Whether the explicit destination ``dest`` — or a dictionary's /D,
        as the tree may hold it — leads to one of these pages: by reference,
        or by index, which viewers take as well."""
        from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

        if isinstance(dest, DictionaryObject):
            dest = _resolved(dest, "/D")
        page = dest[0] if isinstance(dest, ArrayObject) and dest else None
        if isinstance(page, IndirectObject):
            return page.idnum in self._refs
        return isinstance(page, int) and int(page) in self._indexes


class _CappedFile:
    """The output file, refusing more than ``limit`` bytes: the result stops
    at the caller's output cap instead of being written in full first."""

    def __init__(self, file, limit: int):
        self._file, self._left = file, limit

    def write(self, data: bytes) -> int:
        self._left -= len(data)
        if self._left < 0:
            raise OutputTooLargeError
        return self._file.write(data)

    def tell(self) -> int:
        return self._file.tell()

    def flush(self) -> None:
        self._file.flush()


def _refused(code: str, field: str, message: str, **extra) -> dict:
    """What ``insert_pages`` returns for an input the user can fix: the route
    answers it with a 400 that names ``field``."""
    return {"refused": {"code": code, "field": field, "message": message, **extra}}


def _unreadable(exc: Exception, field: str) -> dict:
    code = exc.error_code if isinstance(exc, EncryptedPdfError) else "invalid_pdf"
    return _refused(code, field, str(exc))


def insert_pages(
    base_path: Path,
    insert_path: Path,
    output_path: Path,
    after_page: int | None,
    kind: str,
    max_output_bytes: int,
) -> dict:
    """Write ``base_path`` with the pages of ``insert_path`` (a PDF; for
    ``kind`` ``docx`` LibreOffice's, for ``image`` Pillow's — one page, or a
    multi-page TIFF's each — fitted to its neighbour) after its page
    ``after_page`` — 0 for the start, ``None`` for the end.

    Runs in the child process (step ``pdf-insert``). Returns
    ``{"inserted_pages": …, "page_count": …}``, or ``_refused`` data for an
    unreadable or locked file, one without pages or over the page cap, or a
    position past the end. Damage that only shows while copying raises
    ``UnreadablePdfError``; a result past ``max_output_bytes``
    ``OutputTooLargeError``.
    """
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject

    try:
        base = _open_reader(base_path)
        with _reading_pdf():
            writer = PdfWriter(clone_from=base)
            # The pages the clone holds: pypdf before 6.21.3 took an encrypted
            # PDF's page count from the file unchecked.
            base_count = len(writer.pages)
    except (EncryptedPdfError, UnreadablePdfError) as exc:
        return _unreadable(exc, "file")
    if base_count == 0:
        return _refused("invalid_pdf", "file", "The PDF has no pages.")
    if base_count > _MAX_SELECTION_PAGES:
        return _refused("pdf_too_many_pages", "file", _TOO_MANY_PAGES)
    index = base_count if after_page is None else after_page
    if index > base_count:
        plural = "s" if base_count != 1 else ""
        return _refused(
            "invalid_position",
            "after_page",
            f"The PDF has {base_count} page{plural}: insert after a page from 1 to "
            f"{base_count}, or after page 0 for the start.",
            page_count=base_count,
        )

    try:
        insert = _open_reader(insert_path)
        with _reading_pdf():
            claimed = len(insert.pages)
    except (EncryptedPdfError, UnreadablePdfError) as exc:
        if kind == "docx":  # LibreOffice wrote it: the Word file is the problem
            return _refused("word_not_converted", "insert_file", _NOT_CONVERTED)
        return _unreadable(exc, "insert_file")
    if claimed == 0:
        if kind == "docx":
            return _refused("word_not_converted", "insert_file", _NOT_CONVERTED)
        return _refused("invalid_pdf", "insert_file", "The file to insert has no pages.")
    if base_count + claimed > _MAX_SELECTION_PAGES:
        return _refused("pdf_too_many_pages", "insert_file", _TOO_MANY_TOGETHER)

    with _reading_pdf():
        _drop_damaged_names(writer)
        # A destination tree with /Kids at its root (pdfTeX builds one past
        # six names, so most LaTeX PDFs with links have it) must not hold
        # /Names as well. From 7.2 pypdf's merge() folds such a tree into one
        # /Names array as it adds the inserted file's names; before, it put
        # the array next to the /Kids, and viewers then found none of the
        # PDF's names.
        dests = _dests_root(writer)
        kids_root = dests is not None and "/Kids" in dests and "/Names" not in dests
        if kind == "image":
            size = _display_size(writer.pages[max(index - 1, 0)])
            for offset, page in enumerate(insert.pages):  # a multi-page TIFF: a page each
                writer.insert_page(page, index + offset)
                # In the writer: pypdf 7 wants it there.
                _fit_image_page(writer.pages[index + offset], *size)
        else:
            writer.merge(index, insert, import_outline=False)
        added = len(writer.pages) - base_count
        if base_count + added > _MAX_SELECTION_PAGES:
            return _refused("pdf_too_many_pages", "insert_file", _TOO_MANY_TOGETHER)
        # A root that still has its /Kids keeps only them: the inserted file's
        # names go, and with them every named link on its pages.
        dests = _dests_root(writer)
        kids_root = kids_root and "/Kids" in dests
        if kids_root:
            dests.pop(NameObject("/Names"), None)
        if index < base_count and "/PageLabels" in writer.root_object:
            del writer.root_object["/PageLabels"]
        # A destination or GoTo action on an inserted page that could lead into
        # the PDF goes: one to a name the PDF uses as well, say, which leads to
        # the PDF's page.
        inserted = _InsertedPages(writer, index, added)
        # Each /AA filtered, kept so that its id stays its own.
        filtered: dict[int, DictionaryObject] = {}
        for page in writer.pages[index : index + added]:
            # Changed in place and once: pages may share their /AA, and a copy
            # for each would multiply it in the result, as going through it
            # again for each would multiply the time.
            actions = _resolved(page, "/AA")
            if isinstance(actions, DictionaryObject):
                if id(actions) not in filtered:
                    filtered[id(actions)] = actions
                    unsafe = [k for k, a in actions.items() if not inserted.contain_targets_of(a)]
                    for key in unsafe:
                        del actions[key]
                if not actions:
                    del page["/AA"]
            annots = _resolved(page, "/Annots")
            if not isinstance(annots, ArrayObject):
                continue
            keep = [a for a in annots if inserted.contain_targets_of(a)]
            if len(keep) < len(annots):
                page[NameObject("/Annots")] = ArrayObject(keep)
        with output_path.open("wb") as f:
            writer.write(_CappedFile(f, max_output_bytes))
    return {"inserted_pages": added, "page_count": base_count + added}
