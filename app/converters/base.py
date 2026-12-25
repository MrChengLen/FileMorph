# SPDX-License-Identifier: AGPL-3.0-or-later
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    import pikepdf
    from pypdf import PdfReader


class UnsupportedConversionError(Exception):
    def __init__(self, src: str, tgt: str):
        super().__init__(f"Conversion from '{src}' to '{tgt}' is not supported.")
        self.src = src
        self.tgt = tgt


class InvalidInputError(Exception):
    """A problem with the upload the user can fix; routes show ``str(exc)``.

    Raise it only with a message written for the user that names the fix,
    and with its ``code``: the routes send it as ``X-FileMorph-Error-Code``,
    and the web pages show their own text for it, in the page's language.
    ``values`` are the numbers the message names (``{"seconds": 85}``); the
    routes add them to the JSON body, for the pages to fill in. A subclass
    may name its code as the class attribute ``error_code`` instead.
    """

    def __init__(
        self, message: str = "", *, code: str | None = None, values: dict[str, int] | None = None
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.error_code = code
        self.values = dict(values or {})


class OutputTooLargeError(Exception):
    """The converter stopped writing: the output would pass ``max_output_bytes``.

    Converters that can write far more than they read take the caller's
    output cap as ``max_output_bytes``. The routes answer this like an
    output over the cap (413 ``output_cap_exceeded``).
    """


class EncryptedPdfError(InvalidInputError):
    """The PDF opens only with a password, and FileMorph never asks for one.

    pypdf raises ``FileNotDecryptedError`` on such a file, pikepdf
    ``PasswordError``. A PDF with only an owner password opens without one
    and never gets here. Its subclass :class:`UnsupportedPdfEncryptionError`
    covers encryption no password opens. The routes send ``error_code`` as
    ``X-FileMorph-Error-Code``.
    """

    error_code = "pdf_encrypted"
    message = (
        "This PDF is password-protected. Remove the password "
        "(e.g. open the file and print it to a new PDF) and try again."
    )

    # ``*_args``: copy and pickle re-create an exception from its args; the
    # message stays fixed either way.
    def __init__(self, *_args: object) -> None:
        super().__init__(self.message)


class UnsupportedPdfEncryptionError(EncryptedPdfError):
    """The PDF is encrypted some other way than with a password.

    With a certificate (``/Adobe.PubSec``), a DRM plug-in's own security
    handler, or a method the PDF libraries don't implement. No password
    would open it, so it gets its own code and message.
    """

    error_code = "pdf_encryption_unsupported"
    message = (
        "This PDF is protected with a certificate or an unsupported encryption. "
        "Remove the protection (e.g. ask the sender for an unprotected copy) and try again."
    )


class VideoTooLongError(InvalidInputError):
    """The video is longer than a GIF may be (``GIF_MAX_SECONDS`` in
    ``app/converters/_ffmpeg.py``). It is refused, never cut short: a GIF of
    only its start would look like the whole clip. The routes send
    ``error_code`` as ``X-FileMorph-Error-Code``."""

    error_code = "video_too_long"
    message = (
        "This video is longer than 30 seconds, the maximum for a GIF. Shorten it to "
        "30 seconds or less (for example in your phone's gallery or a video editor), "
        "or convert it to MP4 or WebM instead."
    )

    def __init__(self, *_args: object) -> None:
        super().__init__(self.message)


class TiffTooLargeError(InvalidInputError):
    """A multi-page TIFF with more pages, or more image data across its
    pages, than one file may have — or one taking longer to read than a
    scanned document does — all its pages are decoded at once (``strip_pages``
    in ``app/converters/_metadata.py``). The routes send ``error_code`` as
    ``X-FileMorph-Error-Code``."""

    error_code = "tiff_too_large"
    message = (
        "This TIFF has more pages or pixels than one file may have. Split it into "
        "smaller files (a few pages each) and try again."
    )

    def __init__(self, *_args: object) -> None:
        super().__init__(self.message)


class VideoTooComplexError(InvalidInputError):
    """The video has too many pixels, or takes too long to decode, to become a
    GIF within the time budget (``GIF_MAX_SOURCE_PIXELS`` and
    ``GIF_TIME_BUDGET_SECONDS`` in ``app/converters/_ffmpeg.py``)."""

    error_code = "video_too_complex"
    message = (
        "This video is too large to turn into a GIF in time. Use a shorter clip or "
        "a lower resolution (for example 1080p), then try again."
    )

    def __init__(self, *_args: object) -> None:
        super().__init__(self.message)


class NoAudioTrackError(InvalidInputError):
    """The video has no sound to save as an audio file (video → audio in
    ``app/converters/video.py``). The routes send ``error_code`` as
    ``X-FileMorph-Error-Code``."""

    error_code = "no_audio_track"
    message = (
        "This video has no sound, so there is nothing to save as audio. Choose a "
        "video with sound and try again."
    )

    def __init__(self, *_args: object) -> None:
        super().__init__(self.message)


def open_pypdf(path: Path) -> "PdfReader":
    """``pypdf.PdfReader(path)``; :class:`UnsupportedPdfEncryptionError` if
    pypdf can't handle the file's encryption.

    pypdf implements only the standard (password) security handler. Its
    constructor reads the encryption dictionary and raises
    ``NotImplementedError`` for any other handler, a ``/SubFilter``, or an
    unknown ``/V`` or crypt-filter method. Checked in pypdf 6.19: in the
    constructor that error comes only from reading the encryption
    dictionary. Later it means an unsupported stream filter instead, so only
    the constructor is guarded. A missing password shows up on the first
    object read, as ``FileNotDecryptedError``.
    """
    from pypdf import PdfReader

    try:
        return PdfReader(str(path))
    except NotImplementedError as exc:
        raise UnsupportedPdfEncryptionError() from exc


def open_pikepdf(path: Path) -> "pikepdf.Pdf":
    """``pikepdf.open(path)``, raising the errors above for an encrypted PDF
    it can't open.

    A missing password is ``PasswordError``; qpdf says the same for a
    ``/SubFilter`` or an unknown crypt-filter method under the standard
    handler. A security handler qpdf lacks (a certificate, DRM), an unknown
    ``/R`` or ``/V``, or a damaged encryption dictionary is a plain
    ``PdfError`` naming the encryption dictionary, e.g. "(encryption
    dictionary, offset 409): unsupported encryption filter"; all of them are
    refused here, before ghostscript could render the file undecrypted. Any
    other ``PdfError`` propagates unchanged.

    pikepdf is imported here, not at module load (Windows DLL load order,
    see ``app/converters/pdfa.py``).
    """
    import pikepdf

    try:
        return pikepdf.open(str(path))
    except pikepdf.PasswordError as exc:
        raise EncryptedPdfError() from exc
    except pikepdf.PdfError as exc:
        if "encryption dictionary" not in str(exc):
            raise
        raise UnsupportedPdfEncryptionError() from exc


_NOT_UTF8 = (
    "The file is not UTF-8 text. Re-save it as UTF-8 (in Excel: Save As → "
    "CSV UTF-8; in text editors: Save As → Encoding) and try again."
)


def read_utf8_text(path: Path) -> str:
    """Decode an uploaded text file as UTF-8, or tell the user how to fix it.

    Line endings are kept as-is; a leading BOM is dropped. A bare
    ``UnicodeDecodeError`` names codec, byte and offset — no help to a user.
    """
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidInputError(_NOT_UTF8, code="text_not_utf8") from exc


@contextmanager
def open_utf8_text(path: Path) -> Iterator[TextIO]:
    """An uploaded text file, checked like :func:`read_utf8_text` and opened
    for reading line by line.

    The whole file is decoded once, in chunks, before the caller gets a line,
    so a file that isn't UTF-8 gets the same ``InvalidInputError`` before
    anything is converted. Line endings are kept as-is (the CSV readers rely
    on that); a leading BOM, as in Excel's "CSV UTF-8", is dropped.
    """
    with path.open(encoding="utf-8-sig", newline="") as f:
        try:
            while f.read(65536):
                pass
        except UnicodeDecodeError as exc:
            raise InvalidInputError(_NOT_UTF8, code="text_not_utf8") from exc
        f.seek(0)
        yield f


_TOO_LARGE_TO_CONVERT = (
    "This file is too large or complex to convert in one go. Split it into "
    "smaller files and convert them one by one."
)
_UNREADABLE_PDF = "Could not read the PDF. Verify the file is valid."

# What the routes suggest (``output_cap_tip``, read via getattr) for a
# document past the output cap, instead of their general tip about image and
# audio formats: a document has no more compact format to convert to. Kept
# here rather than in ``document``, so a converter that runs in a child
# process gets it without importing the app's settings and database layer.
DOCUMENT_OUTPUT_CAP_TIP = "Split the document into smaller files and convert them one by one"


class BaseConverter(ABC):
    """Abstract base class for all file converters."""

    # True for a converter the routes run in a child process with memory and
    # time limits (``run()``). The child passes back only the errors
    # ``run_isolated`` maps, so e.g. no ``DecompressionBombError``.
    isolated: bool = False
    # The child step it runs in, and so its limits (``_STEPS`` in
    # ``app/converters/_isolated.py``).
    isolated_step: str = "convert"

    @abstractmethod
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        """Convert input_path and write result to output_path. Returns output_path."""
        ...

    def run(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        """Convert the way the routes do: ``convert()`` in this process, or for
        an ``isolated`` converter in a child process with memory, time and
        file size limits (``app/converters/_isolated.py``)."""
        if not self.isolated:
            return self.convert(input_path, output_path, **kwargs)
        from app.converters._isolated import run_isolated

        run_isolated(
            self.isolated_step,
            too_large=_TOO_LARGE_TO_CONVERT,
            tmp_dir=output_path.parent,
            converter=f"{type(self).__module__}:{type(self).__qualname__}",
            input_path=input_path,
            output_path=output_path,
            **kwargs,
        )
        return output_path
