# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's legal pages: imprint, privacy policy and terms of use.

Their texts belong to whoever runs the instance, so FileMorph ships none.
``settings.operator_pages_dir`` names a folder with one HTML fragment per page
and language, ``<page>.<locale>.html`` (``impressum.de.html``,
``privacy.en.html`` …); docs/self-hosting.md ("Add your legal pages") describes the
format. A page without a file in any language does not exist on the instance:
its route answers 404, and the footer and the forms link nowhere. An opening
``<p><small>…</small></p>`` (the date of the text, its legal basis) shows
under the page heading, as on FileMorph's other text pages.

A fragment is inserted as it is and never evaluated as a template. It is
trusted like the settings, since only the operator can put it there; the
Content-Security-Policy (``script-src 'self'``) stops an inline script in it,
not a form, a redirect or a link. Only a file inside the folder is read, never
one a link in it points to elsewhere. Each file is read again once it changes,
so an edited text shows without a restart, as does one whose permissions were
fixed.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from markupsafe import Markup

from app.core.config import settings
from app.core.i18n import SUPPORTED_LOCALES

logger = logging.getLogger(__name__)

# Far above any legal text (filemorph.io's privacy policy: about 30 KB). A
# larger file is a mistake, not a page.
MAX_BYTES = 512 * 1024

# The opening <p><small>…</small></p>; the content may not close the <small>.
_META = re.compile(r"\A\s*<p>\s*<small>((?:(?!</small>).)*)</small>\s*</p>", re.DOTALL)


class OperatorPage(StrEnum):
    IMPRESSUM = "impressum"
    PRIVACY = "privacy"
    TERMS = "terms"


@dataclass(frozen=True)
class OperatorText:
    body: Markup
    # The line under the page heading; None when the text opens without one.
    meta: Markup | None
    # The language the text is written in, for the page's ``lang`` attribute:
    # another one than the visitor's when that file is missing.
    lang: str


def text(page: OperatorPage, locale: str) -> OperatorText | None:
    """The page's text in ``locale``, else in another language; None without one."""
    if not settings.operator_pages_dir:
        return None
    for lang in (locale, *(other for other in SUPPORTED_LOCALES if other != locale)):
        parts = _load(_path(page, lang))
        if parts is not None:
            meta, body = parts
            return OperatorText(body=body, meta=meta, lang=lang)
    return None


def available(page: OperatorPage | str) -> bool:
    """Whether the instance has the page in any language.

    Takes the page's name as well, for the templates; an unknown name raises
    ValueError instead of hiding a link for good.
    """
    return text(OperatorPage(page), SUPPORTED_LOCALES[0]) is not None


def log_status() -> None:
    """Say at start-up which pages the instance serves and what keeps one off."""
    folder = settings.operator_pages_dir
    if not folder:
        logger.info(
            "OPERATOR_PAGES_DIR is not set: no imprint, privacy policy or terms of use "
            '(docs/self-hosting.md, "Add your legal pages")'
        )
        return
    # Not Path.is_dir(): up to Python 3.12 it raises where a folder above
    # may not be entered, and the start-up would stop.
    if not os.path.isdir(folder):
        logger.error(
            "OPERATOR_PAGES_DIR %s is no folder the app can reach: no imprint, privacy policy"
            " or terms of use",
            folder,
        )
        return
    served = []
    for page in OperatorPage:
        langs = [lang for lang in SUPPORTED_LOCALES if _load(_path(page, lang)) is not None]
        if not langs:
            continue
        served.append(f"{page} ({', '.join(langs)})")
        for missing in sorted(set(SUPPORTED_LOCALES) - set(langs)):
            logger.warning(
                "%s has no text in %s: those visitors get it in %s", page, missing, langs[0]
            )
    if served:
        logger.info("Legal pages from %s: %s", folder, "; ".join(served))
    else:
        logger.error(
            "OPERATOR_PAGES_DIR %s holds no readable page: no imprint, privacy policy or "
            "terms of use",
            folder,
        )


def _path(page: OperatorPage, lang: str) -> Path:
    return Path(settings.operator_pages_dir) / f"{page}.{lang}.html"


def _load(path: Path) -> tuple[Markup | None, Markup] | None:
    try:
        real = path.resolve(strict=True)
        info = real.stat()
    except (OSError, RuntimeError):  # missing; links in a loop raise RuntimeError up to 3.12
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return _read(path, real, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


# Keyed on the file the path leads to, its times and size as well: a changed
# file is read again, and so is one whose permissions were fixed, which
# changes only its ctime.
@lru_cache(maxsize=32)
def _read(
    path: Path, real: Path, mtime_ns: int, ctime_ns: int, size: int
) -> tuple[Markup | None, Markup] | None:
    """The file's line for under the heading and its body, or None, logged once
    per version, when it cannot serve as a page: a link to a file outside the
    folder, too large, unreadable, not UTF-8 or empty."""
    # A link may lead anywhere, /proc/self/environ included: only a file in
    # the folder is a page.
    if not real.is_relative_to(Path(settings.operator_pages_dir).resolve()):
        logger.warning("%s: a link to a file outside OPERATOR_PAGES_DIR, not served", path)
        return None
    if size > MAX_BYTES:
        logger.warning("%s: larger than %d bytes, not served", path, MAX_BYTES)
        return None
    try:
        with real.open("rb") as fh:  # the file checked above, wherever a link leads
            raw = fh.read(MAX_BYTES + 1)
    except OSError as exc:
        logger.warning("%s: cannot be read (%s), not served", path, exc.strerror)
        return None
    if len(raw) > MAX_BYTES:  # grew after the size was taken
        logger.warning("%s: larger than %d bytes, not served", path, MAX_BYTES)
        return None
    try:
        # utf-8-sig: an editor's byte-order mark would show as a stray character.
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        logger.warning("%s: not UTF-8 at byte %d, not served", path, exc.start)
        return None
    match = _META.match(content)
    meta = match.group(1).strip() if match else ""
    body = content[match.end() :] if match else content
    if not body.strip():
        logger.warning("%s: empty, not served", path)
        return None
    return (Markup(meta) if meta else None), Markup(body)
