# SPDX-License-Identifier: AGPL-3.0-or-later
"""PDF → PDF/A-2b converter (NEU-C.1.a markup + NEU-C.1.b re-render).

Goal of this module
-------------------
Produce a PDF that veraPDF accepts at conformance level 2b. Two
paths cooperate:

1. **NEU-C.1.b — ghostscript re-render** (when ``gs`` is on PATH):
   gs's ``pdfwrite`` device with ``-dPDFA=2`` re-rasterises the
   content stream, embeds every font subset, drops PDF/A-forbidden
   features, and writes an ``OutputIntent`` from a generated
   PDFA_def.ps. This is what closes the "fonts must be embedded"
   gap — a source PDF with bare standard-14 references comes out
   with proper subset embeds.

2. **NEU-C.1.a — pikepdf markup pass** (always runs after gs, or
   alone when gs is unavailable): asserts the PDF/A markers
   pikepdf can write deterministically — XMP ``pdfaid:part=2`` /
   ``conformance=B``, ``xmpMM:DocumentID`` / ``InstanceID``, a
   clean ``/ID`` array, ``OutputIntent`` if not already present,
   and a sweep of the active content PDF/A-2 forbids: additional
   actions (``/AA``), JavaScript and other forbidden actions on the
   document, its pages, annotations, form fields and bookmarks,
   embedded files, and media/3D annotations.

Combined behaviour
------------------
Best case (gs available, source well-formed): the re-render path
produces a veraPDF-2b-clean output.

Common case (gs unavailable on minimal hosts, e.g. Windows local-dev
or a slim container): ``markup-only`` path produces a structurally
valid PDF/A that declares 2b. veraPDF will accept it for sources
that already had embedded fonts; for sources that didn't, veraPDF
flags "fonts not embedded" and the operator knows to install gs
or use the source's authoring tool to re-export. The same path takes a
PDF that gs fails on, or whose content gs leaves out of its result: it
works on the original. Content can still be missing then if the PDF is
damaged: qpdf leaves out a page it can't read, and reads a stream whose end
it can't find as empty.

We never raise on a missing or broken gs install — the markup path
is the floor, gs is the upgrade. The one exception is a portfolio that gs
fails on: it is refused, because PDF/A-2b made from the original has no
embedded files and would show the portfolio's cover alone.

Why pikepdf is imported lazily
------------------------------
pikepdf bundles its own libqpdf shared object. On Windows the
combination of (a) the Python auth-route's transitive native deps
(cryptography + sqlalchemy ORM + Jinja2) loaded first and (b) the
qpdf DLL loaded second produces a process-level segfault during
DLL initialisation. ``import pikepdf`` therefore sits inside the two
steps that read the PDF, ``check_step`` and ``markup_step``. They run
in child processes (``app/converters/_isolated.py``), so the app process
never loads qpdf for a PDF/A.

The converter is registered as ``(pdf, pdfa)`` so users invoke it
through the existing ``/api/v1/convert?target_format=pdfa`` route
without learning a new endpoint.
"""

from __future__ import annotations

import logging
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from app.converters.base import (
    _TOO_LARGE_TO_CONVERT,
    _UNREADABLE_PDF,
    DOCUMENT_OUTPUT_CAP_TIP,
    BaseConverter,
    InvalidInputError,
    open_pikepdf,
)
from app.converters.registry import register

if TYPE_CHECKING:
    from collections.abc import Callable

    import pikepdf as pikepdf_mod  # for type hints only

logger = logging.getLogger(__name__)


_PDFA_NAMESPACE = "http://www.aiim.org/pdfa/ns/id/"


# The white-space bytes the PDF spec lists (and that Ghostscript skips) before
# the ``%PDF-`` header: NUL, tab, line feed, form feed, carriage return, space.
# Stripping exactly these — and no other control bytes — before the header check
# keeps an accepted file to ``<white-space>* %PDF-``, which Ghostscript also
# reads as a PDF. See ``_has_pdf_header``.
_PDF_LEADING_WHITESPACE = b"\x00\t\n\f\r "


def _has_pdf_header(path: Path) -> bool:
    """True only if the file's first non-white-space bytes are the ``%PDF-`` header.

    Stage 1 hands the file to Ghostscript, which reads it as a PDF or as a
    PostScript program from its leading bytes, not from the upload's name. A real
    PDF carries ``%PDF-`` first, optionally behind the white-space bytes the PDF
    spec permits there (``_PDF_LEADING_WHITESPACE``). This gate strips exactly
    those bytes and requires ``%PDF-`` immediately after, so every accepted file
    is one Ghostscript also reads as a PDF. A file that places any other byte —
    or a UTF-8 BOM — before the header, or carries no header, is refused even if
    ``%PDF-`` appears later in the window. A damaged PDF keeps the header at the
    front, so Ghostscript still gets its repair pass."""
    with path.open("rb") as fh:
        head = fh.read(1024)
    return head.lstrip(_PDF_LEADING_WHITESPACE)[:5] == b"%PDF-"


def _srgb_icc_bytes() -> bytes:
    """Return the bytes of a baseline sRGB ICC profile.

    Lazy-imports PIL.ImageCms inside the function — keeps module-load
    light and avoids dragging the colour-management lib into every
    process that just wants the route registry."""
    from PIL import ImageCms

    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    return profile.tobytes()


# Action types PDF/A-2 permits (ISO 19005-2, 6.5.1 forbids Launch, Sound,
# Movie, ResetForm, ImportData, Hide, SetOCGState, Rendition, Trans,
# GoTo3DView and JavaScript); a Named action only for page navigation. Any
# other action — forbidden or unknown — is removed.
_ALLOWED_ACTIONS = {"/GoTo", "/GoToR", "/GoToE", "/Thread", "/URI", "/SubmitForm", "/Named"}
_ALLOWED_NAMED_ACTIONS = {"/NextPage", "/PrevPage", "/FirstPage", "/LastPage"}
# Annotation types PDF/A-2 forbids or that carry an embedded file (6.3.1, 6.8).
_FORBIDDEN_ANNOTATIONS = {"/FileAttachment", "/Sound", "/Movie", "/Screen", "/3D", "/RichMedia"}
# Upper bound on the pages, annotations, form fields and bookmarks one sweep
# looks at. A file with more is refused rather than converted half-swept.
_MAX_SWEEP_OBJECTS = 200_000
# So many keys of a dictionary count like one of those objects: a file can put
# one dictionary with very many keys in the place of each.
_KEYS_PER_OBJECT = 50
_TOO_MANY_OBJECTS = (
    "This PDF has more links, form fields and bookmarks than a PDF/A conversion "
    "can check. Split it into smaller PDFs and convert each one."
)
_PORTFOLIO_NOT_CONVERTED = (
    "This PDF portfolio couldn't be converted in one go. Save the files in it "
    "separately and convert them one by one."
)

# What qpdf reads for a "#" in a name that no two hex digits follow, and writes
# back as a bare "#". A viewer can then find another name than the sweep did:
# Chrome's guesses the digits, and where an escaped digit came after the "#",
# the saved file holds a valid escape.
_STRAY_HASH = "\0"


def _name(value) -> str:
    """The name ``value`` as text, like ``"/Link"``, and "" for anything else."""
    import pikepdf

    return bytes(value).decode("latin-1") if isinstance(value, pikepdf.Name) else ""


def _is_dictionary(obj) -> bool:
    """True for a dictionary, and for a stream: where a PDF has a stream in
    place of a dictionary, viewers read the stream's own dictionary, so active
    content in it has to go as well."""
    import pikepdf

    return isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream))


def _permitted(action) -> bool:
    """True if ``action`` is an action PDF/A-2 permits."""
    if not _is_dictionary(action):
        return False
    kind = _name(action.get("/S"))
    return kind in _ALLOWED_ACTIONS and (
        kind != "/Named" or _name(action.get("/N")) in _ALLOWED_NAMED_ACTIONS
    )


def _clean_action(obj, drop: "Callable[..., None]") -> None:
    """Delete ``obj``'s ``/A`` unless PDF/A-2 permits it, and likewise a
    dictionary in ``/Dest``: a destination is an array, a name or a string, but
    Firefox's viewer takes a dictionary there for an action. A kept action
    loses the actions chained after it (``/Next``), so no chain has to be
    followed, and an embedded copy of the file it opens. ``drop`` is the
    sweep's."""
    for key in ("/A", "/Dest"):
        action = obj.get(key)
        if action is None or (key == "/Dest" and not _is_dictionary(action)):
            continue
        if not _permitted(action):
            del obj[key]
            continue
        drop(action, "/Next")
        target = action.get("/F")
        if _is_dictionary(target):
            drop(target, "/EF", "/RF")


def _strip_forbidden_surfaces(pdf: "pikepdf_mod.Pdf") -> None:
    """Remove the active content PDF/A-2b forbids and the files attached to
    the document, its pages and annotations.

    From the catalog: actions (the open action, ``/A``, and the additional
    ones, 6.5.2), associated files, a portfolio (``/Collection``),
    ``/NeedsRendering`` (6.4.2) and the ``/JavaScript``, ``/EmbeddedFiles``
    (6.8), ``/AlternatePresentations`` (6.10), ``/Renditions`` and
    ``/Templates`` name trees. From every page, and from what its ``/Parent``
    or the catalog's leads to: actions, presentation steps (6.10), associated
    files, and annotations of a forbidden type (6.3.1, 6.8) or of one qpdf
    can't settle (``_STRAY_HASH``), which are also emptied in case something
    else still points at them. The other annotations lose their associated
    files. They and the bookmarks lose their additional actions and any other
    action PDF/A-2 forbids (6.5.1), form fields and their widgets a permitted
    ``/A`` too (6.4.1). The AcroForm loses its XFA (6.4.2). So that a viewer
    finds nothing else in the saved file, each of these dictionaries also
    loses the keys qpdf can't settle, and the catalog ``/Linearized``.
    """
    import pikepdf

    budget = _MAX_SWEEP_OBJECTS

    def spend(count: int = 1) -> None:
        nonlocal budget
        budget -= count
        if budget < 0:
            raise InvalidInputError(_TOO_MANY_OBJECTS, code="file_too_complex")

    def drop(obj, *keys: str) -> None:
        """Delete ``keys`` from the dictionary ``obj``, and each key a viewer
        may read as another one than the sweep does (``_STRAY_HASH``)."""
        present = obj.keys()
        spend(len(present) // _KEYS_PER_OBJECT)
        for key in present:
            if key in keys or _STRAY_HASH in key:
                del obj[key]

    def walk(first_items, children_keys: tuple[str, ...]):
        """Yield the dictionaries reachable through ``children_keys``, each once."""
        # Per walk: fields and bookmarks are separate trees. Only indirect
        # objects can close a cycle, so only they are remembered, by object
        # number (pikepdf wraps a direct object anew on every access).
        seen: set[tuple[int, int]] = set()
        pending = list(first_items)
        while pending:
            item = pending.pop()
            if not _is_dictionary(item):
                continue
            if item.is_indirect:
                if item.objgen in seen:
                    continue
                seen.add(item.objgen)
            spend()
            yield item
            for key in children_keys:
                child = item.get(key)
                if isinstance(child, pikepdf.Array):
                    spend(len(child))
                    pending.extend(child)
                elif child is not None:
                    pending.append(child)

    drop(pdf.trailer)
    if not pdf.Root.is_indirect:
        # In the first object of a file, viewers look for /Linearized, which can
        # name a page that isn't among the document's. The saved file starts
        # with the catalog, if that is an object of its own.
        pdf.trailer["/Root"] = pdf.make_indirect(pdf.Root)
    catalog = pdf.Root
    drop(
        catalog,
        "/A",  # Firefox's viewer runs a script here on opening
        "/AA",
        "/OpenAction",
        "/JavaScript",
        "/JS",
        "/AF",
        "/Collection",
        "/NeedsRendering",
        "/Linearized",
    )

    names = catalog.get("/Names")
    if _is_dictionary(names):
        drop(
            names,
            "/JavaScript",
            "/EmbeddedFiles",
            "/AlternatePresentations",
            "/Renditions",
            "/Templates",
        )

    widgets = []
    seen_annots: set[tuple[int, int]] = set()
    spend(len(pdf.pages))
    pages = [page.obj for page in pdf.pages]
    # Firefox's viewer looks for /AA and /Annots along a page's /Parent chain
    # too, and for /AA along the catalog's.
    parents = walk([node.get("/Parent") for node in (catalog, *pages)], ("/Parent",))
    for node in (*pages, *parents):
        drop(node, "/A", "/AA", "/PresSteps", "/AF")
        annots = node.get("/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        if annots.is_indirect:  # an array several pages share is swept once
            if annots.objgen in seen_annots:
                continue
            seen_annots.add(annots.objgen)
        spend(len(annots))
        kept = []
        for annot in annots:
            if not _is_dictionary(annot):
                continue
            subtype = _name(annot.get("/Subtype"))
            if subtype in _FORBIDDEN_ANNOTATIONS or _STRAY_HASH in subtype:
                keys = list(annot.keys())
                spend(len(keys))
                for key in keys:  # a popup's /Parent may still point here
                    # The last three belong to a stream's data, which a page may show.
                    if key not in ("/Type", "/Subtype", "/Length", "/Filter", "/DecodeParms"):
                        del annot[key]
                continue
            drop(annot, "/AA", "/AF")
            if subtype == "/Widget":
                widgets.append(annot)  # loses its actions with the form fields below
            else:
                _clean_action(annot, drop)
            kept.append(annot)
        if len(kept) < len(annots):
            # In place, so a shared array stays one array; clear + extend
            # takes linear time where deleting entry by entry would not.
            annots.clear()
            annots.extend(kept)

    # Form fields and widgets: the walk goes down /Kids and up /Parent, so a
    # field the /Fields tree leaves out is reached through its widgets.
    seeds = widgets
    acroform = catalog.get("/AcroForm")
    if _is_dictionary(acroform):
        drop(acroform, "/XFA")
        for key in ("/Fields", "/CO"):
            fields = acroform.get(key)
            if isinstance(fields, pikepdf.Array):
                spend(len(fields))
                seeds.extend(fields)
    for field in walk(seeds, ("/Kids", "/Parent")):
        drop(field, "/AA", "/A")
        _clean_action(field, drop)  # an action in its /Dest

    outlines = catalog.get("/Outlines")
    if _is_dictionary(outlines):
        drop(outlines)
        for item in walk([outlines.get("/First")], ("/First", "/Next")):
            drop(item, "/AA")
            _clean_action(item, drop)


def _ensure_id_array(pdf: "pikepdf_mod.Pdf") -> None:
    """Ensure the document has a /ID array.

    PDF/A wants every file to have an ID array so two copies can
    be compared by their canonical identifier. pikepdf's
    ``generate_appearance_streams`` etc. don't touch /ID; we set it
    explicitly from a fresh UUID so identity is reproducible from
    the conversion act, not inherited from the source's /ID."""
    import pikepdf

    fresh = uuid.uuid4().hex.encode("ascii")
    pdf.trailer["/ID"] = pikepdf.Array([pikepdf.String(fresh), pikepdf.String(fresh)])


def _attach_output_intent(pdf: "pikepdf_mod.Pdf", icc_bytes: bytes) -> None:
    """Embed the sRGB ICC profile as an OutputIntent on the catalog.

    PDF/A-2b §6.2.2 requires exactly one OutputIntent of subtype
    ``GTS_PDFA1`` with a DestOutputProfile. Subtype is "GTS_PDFA1"
    even for PDF/A-2 — the spec inherited the name from PDF/A-1.

    Builds the ICC stream with the correct ``/N`` (number of colour
    components) and ``/Alternate`` device-space hints so a viewer
    that doesn't honour the embedded profile still renders sensible
    colour."""
    import pikepdf

    icc_stream = pdf.make_stream(icc_bytes)
    icc_stream["/N"] = 3
    icc_stream["/Alternate"] = pikepdf.Name("/DeviceRGB")

    output_intent = pikepdf.Dictionary(
        Type=pikepdf.Name("/OutputIntent"),
        S=pikepdf.Name("/GTS_PDFA1"),
        OutputConditionIdentifier=pikepdf.String("sRGB IEC61966-2.1"),
        Info=pikepdf.String("sRGB IEC61966-2.1"),
        DestOutputProfile=icc_stream,
    )
    pdf.Root["/OutputIntents"] = pikepdf.Array([output_intent])


def _set_pdfa_xmp(pdf: "pikepdf_mod.Pdf") -> None:
    """Write the XMP metadata block PDF/A-2b validators look for.

    Two namespaces matter:

    * ``pdfaid`` — declares ``part=2`` and ``conformance=B``. Without
      these tags the file is "just a PDF that happens to be
      well-formed"; with them, a validator treats it as an
      asserted PDF/A.
    * ``xmpMM`` — declares ``DocumentID`` and ``InstanceID``. The
      DocumentID is stable across saves; the InstanceID changes
      every time the file is re-encoded. Both are UUID URNs.
    """
    doc_id = f"uuid:{uuid.uuid4()}"
    instance_id = f"uuid:{uuid.uuid4()}"

    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdfaid:part"] = "2"
        meta["pdfaid:conformance"] = "B"
        meta["xmpMM:DocumentID"] = doc_id
        meta["xmpMM:InstanceID"] = instance_id


def check_step(input_path: Path) -> tuple[int | None, bool]:
    """Child step ``pdfa-check`` (``_STEPS`` in ``app/converters/_isolated.py``):
    refuse a PDF whose encryption FileMorph can't open, before Ghostscript.
    Returns how many pages the PDF has, for ``_keeps_content``, and whether it
    is a portfolio.

    Ghostscript doesn't fail on a user password we don't have; it renders the
    file without it and exits 0, and the markup pass would ship that as a
    PDF/A. open_pikepdf also refuses a certificate or an unsupported method
    here, rather than trusting Ghostscript to fail on those.

    Any other PDF that doesn't open, or whose pages can't be counted, is left
    to the stages after it, with None for the count: Ghostscript repairs some
    damaged files that pikepdf can't open, and ``markup_step`` refuses the
    others. A damaged file that qpdf has to rebuild to open takes longer; past
    the step's time limit it gets the answer for a file too large to convert."""
    import pikepdf

    try:
        with open_pikepdf(input_path) as pdf:
            # Ghostscript, too, takes a PDF with a /Collection for a portfolio.
            return len(pdf.pages), "/Collection" in pdf.Root
    except (pikepdf.PdfError, pikepdf.QpdfRuntimeError):
        return None, False


def markup_step(
    input_path: Path,
    output_path: Path,
    rerender_path: Path | None = None,
    pages: int | None = None,
    complete: bool = True,
) -> bool:
    """Child step ``pdfa-markup``: write the PDF/A-2b markers into the PDF and
    save it as ``output_path``. Takes Ghostscript's re-render
    (``rerender_path``) if there is one that can be read and stand in for the
    original (``_keeps_content``), else the original (``input_path``); refuses
    an original without pages or too damaged for pikepdf. Returns whether it
    took the re-render."""
    import pikepdf

    if rerender_path is not None:
        try:
            with pikepdf.open(str(rerender_path)) as pdf:
                if _keeps_content(len(pdf.pages), pages, complete):
                    _mark_up(pdf, output_path)
                    return True
        except (pikepdf.PdfError, pikepdf.QpdfRuntimeError):
            pass  # Ghostscript can exit 0 and leave a PDF without a catalog
    try:
        with pikepdf.open(str(input_path)) as pdf:
            if len(pdf.pages) == 0:
                raise InvalidInputError("The PDF has no pages.", code="invalid_pdf")
            _mark_up(pdf, output_path)
            return False
    except (pikepdf.PdfError, pikepdf.QpdfRuntimeError) as exc:
        raise InvalidInputError(_UNREADABLE_PDF, code="invalid_pdf") from exc


def _keeps_content(rerendered: int, pages: int | None, complete: bool) -> bool:
    """Whether a re-render of ``rerendered`` pages can stand in for a PDF of
    ``pages`` pages (from ``check_step``: None if they can't be counted).

    ``complete`` says that Ghostscript reported nothing missing. Pages are
    counted all the same, because it can drop some without a word: all below
    a node of the page tree that lacks its /Type, for one.

    A re-render that lacks content still counts if it has more pages than
    the PDF shows: those of the PDFs in a portfolio, which Ghostscript renders
    in place of its own, or one that qpdf gave up on in a damaged file. The
    original would lose whole pages. One page is never enough for that,
    because Ghostscript writes a blank one where it finds none."""
    if complete:
        return rerendered >= (pages or 0)
    return pages is not None and rerendered > max(pages, 1)


def _mark_up(pdf: "pikepdf_mod.Pdf", output_path: Path) -> None:
    """Write the PDF/A-2b markers into ``pdf`` and save it.

    Idempotent: the OutputIntent guard avoids appending a second one when
    Ghostscript already wrote it via PDFA_def.ps."""
    import pikepdf

    _strip_forbidden_surfaces(pdf)
    _ensure_id_array(pdf)
    if pdf.Root.get("/OutputIntents") is None:
        _attach_output_intent(pdf, _srgb_icc_bytes())
    _set_pdfa_xmp(pdf)
    # ``object_stream_mode=disable`` keeps the byte layout of the output
    # close to what an external auditor expects: PDF/A-2b allows object
    # streams, but disabling them produces a more readable file for
    # forensic review and makes the test assertions deterministic.
    pdf.save(
        str(output_path),
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        linearize=False,
    )


class PdfToPdfaConverter(BaseConverter):
    """Convert a PDF to PDF/A-2b.

    Tries the ghostscript re-render path first (NEU-C.1.b — embeds
    fonts, drops forbidden features) and falls back to the
    markup-only path (NEU-C.1.a) when gs is not on PATH, fails (a
    portfolio is refused then), or leaves content of the PDF out.
    Either way the output declares PDF/A-2b conformance and carries
    the structural anchors veraPDF expects.

    The app process reads only the PDF's header: the check before
    Ghostscript and the markup pass run in child processes with memory,
    time and file size limits (``check_step`` and ``markup_step``).
    Ghostscript runs in between, started by the app, because a child may
    not start processes. See the module docstring for the layered
    conformance scope and for the reason ``pikepdf`` is imported lazily."""

    output_cap_tip = DOCUMENT_OUTPUT_CAP_TIP

    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        from app.converters import _ghostscript as gs
        from app.converters._isolated import run_isolated

        # Only a file that declares itself a PDF may reach stage 1: Ghostscript
        # reads a file by its content, not by the upload's name, so it must
        # only be handed real PDFs, and the pikepdf markup pass cannot open a
        # non-PDF either. A damaged PDF that still carries the header passes
        # this gate so ghostscript keeps its chance to repair it. This refusal
        # says what to do; the markup pass would only call the PDF unreadable.
        # First, because it reads 1 KiB: on a large file that is no PDF, qpdf
        # in the check below searches all of it for objects and could run into
        # its time limit.
        if not _has_pdf_header(input_path):
            raise InvalidInputError(
                "This file is not a PDF. Convert it to PDF first, then upload "
                "the PDF to create a PDF/A.",
                code="invalid_pdf",
            )

        # Encryption we can't open: refuse before stage 1 (``check_step``).
        pages, portfolio = run_isolated(
            "pdfa-check",
            too_large=_TOO_LARGE_TO_CONVERT,
            tmp_dir=output_path.parent,
            input_path=input_path,
        )

        # Stage 1: optional ghostscript re-render. The gs binary is
        # opportunistic — if it's not on PATH (Windows local-dev,
        # slim container), or if it fails or leaves content out, on a
        # degenerate input or at one of its limits, the pikepdf markup pass
        # runs on the original. Only a portfolio that gs fails on is refused.
        # The gs intermediate goes into a tempfile so the source PDF
        # is never overwritten before the markup pass reads it — next to the
        # output, in the request's temp dir, so it leaves with that dir.
        gs_intermediate: Path | None = None
        rerender_path: Path | None = None
        missing: str | None = None

        if gs.is_available():
            tmp = tempfile.NamedTemporaryFile(
                suffix=".pdf", delete=False, prefix="fm_pdfa_gs_", dir=output_path.parent
            )
            tmp.close()
            gs_intermediate = Path(tmp.name)
            try:
                missing = gs.rerender_to_pdfa(
                    input_path, gs_intermediate, icc_bytes=_srgb_icc_bytes()
                )
                rerender_path = gs_intermediate
            except gs.GhostscriptError as exc:
                if portfolio:
                    # The markup pass would keep the portfolio's cover alone.
                    logger.warning("pdfa.convert: ghostscript failed (%s); portfolio refused", exc)
                    gs_intermediate.unlink(missing_ok=True)
                    raise InvalidInputError(
                        _PORTFOLIO_NOT_CONVERTED, code="file_too_complex"
                    ) from exc
                # Don't fail the whole convert — fall through with the
                # original input. The log names the reason (the time limit,
                # the signal that stopped gs, its exit status), so the
                # operator can see which conversions hit this path and why.
                logger.warning("pdfa.convert: ghostscript failed (%s); using markup-only path", exc)

        try:
            # Stage 2: pikepdf markup pass, on gs's re-rendered intermediate
            # or on the original PDF (gs unavailable / failed / left content
            # out).
            rerendered = run_isolated(
                "pdfa-markup",
                too_large=_TOO_LARGE_TO_CONVERT,
                tmp_dir=output_path.parent,
                input_path=input_path,
                output_path=output_path,
                rerender_path=rerender_path,
                pages=pages,
                complete=missing is None,
            )
        except InvalidInputError as exc:
            # invalid_pdf is about the original, which is only read when gs's
            # result can't be used.
            code = getattr(exc, "error_code", None)
            unusable = rerender_path is not None and code == "invalid_pdf"
            if missing or unusable:
                logger.warning(
                    "pdfa.convert: ghostscript left content out (%s)%s",
                    missing or "pages",
                    "; the original can't be used" if unusable else "",
                )
            raise
        finally:
            if gs_intermediate is not None:
                gs_intermediate.unlink(missing_ok=True)

        if rerender_path is not None and (missing or not rerendered):
            logger.warning(
                "pdfa.convert: ghostscript left content out (%s); using %s",
                missing or "pages",
                "its result, which has more pages" if rerendered else "markup-only path",
            )
        logger.info("pdfa.convert: mode=%s", "rerender" if rerendered else "markup")
        return output_path


# Register PDF → PDF/A as a first-class conversion target. Self-host
# operators with ghostscript on PATH will get the upgraded re-render
# path in NEU-C.1.b without changing the registration here.
register(("pdf", "pdfa"))(PdfToPdfaConverter)
