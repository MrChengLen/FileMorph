# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic QA fixtures for the manual test of the tool pages' messages.

Generates the files the manual checklist refers to. Each file but the first
makes a tool page refuse it, and the page must word the refusal in its own
language:

* ``foto.jpg`` — a small valid JPEG, the file that converts (also in a batch)
* ``zu-gross-31mb.jpg`` — that JPEG padded to 31 MB, more than an anonymous
  caller may upload (``ANONYMOUS_LIMIT_MB``): the size message with the limit
* ``programm-getarnt.jpg`` / ``programm-getarnt.pdf`` — a Windows program's
  first bytes under an image's and a PDF's name: the file-type message
* ``bild-kaputt.png`` — a line of text under an image's name: the
  image-unreadable message
* ``tabelle-windows1252.csv`` — a CSV in windows-1252, the encoding of Excel's
  classic CSV export: the not-UTF-8 message
* ``gesperrt.pdf`` — a three-page PDF locked with the password ``filemorph``:
  the password message
* ``kein-echtes-pdf.pdf`` — a line of text under a PDF's name: the
  unreadable-PDF message of PDF → PDF/A
* ``ton-im-au-format.mp4`` — one second of silence as Sun AU audio, a format
  FileMorph's ffmpeg doesn't read, under a video's name: the
  unsupported-media message

Same call => byte-identical output on every run (the locked PDF comes from
``make_testdata_pdf_error_messages``, which seeds its encryption). Output
directory defaults to ``docs-internal/testdata/tool-messages/`` next to this
repo checkout (the folder is gitignored — commit this script, never the data)
and can be overridden as the first CLI argument.

Run:
    python scripts/make_testdata_tool_messages.py [output_dir]
"""

from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

from make_testdata_pdf_error_messages import PASSWORD, _locked, _three_pages
from PIL import Image

# The anonymous file limit of app/core/quotas.py; the big file is 1 MB more.
ANONYMOUS_LIMIT_MB = 30
MB = 1024 * 1024
# A Windows program starts with "MZ": refused before any decoder runs.
PROGRAM_HEAD = b"MZ" + bytes(62)
# Sun AU: big-endian header of magic, data offset, data size, encoding
# (2 = 8-bit linear PCM), sample rate and channels.
AU_RATE = 8000


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(40, 120, 200)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _au_silence() -> bytes:
    header = struct.pack(">4sIIIII", b".snd", 24, AU_RATE, 2, AU_RATE, 1)
    return header + bytes(AU_RATE)


def main() -> None:
    out = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else (
            Path(__file__).resolve().parent.parent / "docs-internal" / "testdata" / "tool-messages"
        )
    )
    out.mkdir(parents=True, exist_ok=True)
    jpeg = _jpeg()
    big = (ANONYMOUS_LIMIT_MB + 1) * MB
    files = {
        "foto.jpg": jpeg,
        f"zu-gross-{ANONYMOUS_LIMIT_MB + 1}mb.jpg": jpeg + bytes(big - len(jpeg)),
        "programm-getarnt.jpg": PROGRAM_HEAD,
        "programm-getarnt.pdf": PROGRAM_HEAD,
        "bild-kaputt.png": b"Das ist kein Bild.\n",
        "tabelle-windows1252.csv": "Name,Stadt\r\nMüller,Köln\r\nÖzdemir,Düsseldorf\r\n".encode(
            "cp1252"
        ),
        "gesperrt.pdf": _locked(_three_pages(), "AES-256", PASSWORD),
        "kein-echtes-pdf.pdf": b"Das ist kein PDF.\n",
        "ton-im-au-format.mp4": _au_silence(),
    }
    for name, data in files.items():
        (out / name).write_bytes(data)
        print(f"{name:26} {len(data):10} B")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
