# SPDX-License-Identifier: AGPL-3.0-or-later
"""Document conversions past the output cap.

The convert routes answer a result past the caller's output cap with 413
``output_cap_exceeded`` and a tip. A document conversion names one that fits
a document, not the general one about image and audio formats.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.converters import document
from app.converters.registry import _registry
from app.core.quotas import QUOTAS

_TIP = "Split the document into smaller files and convert them one by one"
_MARKDOWN = ("notes.md", b"# Notes\n\nSome text.\n", "application/octet-stream")
_DOCUMENTS = {"docx", "txt", "pdf", "md", "html", "htm", "eml"}


def test_every_document_conversion_names_the_document_tip():
    pairs = [pair for pair in _registry if pair[0] in _DOCUMENTS]
    # DOCX → PDF/TXT, TXT → PDF, PDF → TXT/PDF/A/PDF, Markdown → HTML/PDF, HTML/HTM/EML → PDF
    assert len(pairs) >= 11, pairs
    for pair in pairs:
        assert _registry[pair].output_cap_tip == _TIP, pair
    assert document.DOCUMENT_OUTPUT_CAP_TIP == _TIP


@pytest.fixture
def one_byte_cap(monkeypatch):
    """The test key is anonymous; give that tier an output cap every result passes."""
    capped = dataclasses.replace(QUOTAS["anonymous"], output_cap_bytes=1)
    monkeypatch.setitem(QUOTAS, "anonymous", capped)


def test_a_document_past_the_cap_gets_the_document_tip(client, auth_headers, one_byte_cap):
    res = client.post(
        "/api/v1/convert",
        headers=auth_headers,
        files={"file": _MARKDOWN},
        data={"target_format": "html"},
    )
    assert res.status_code == 413
    assert res.headers["X-FileMorph-Error-Code"] == "output_cap_exceeded"
    detail = res.json()["detail"]
    assert f"{_TIP}." in detail and "WebP" not in detail, detail


def test_a_document_in_a_batch_past_the_cap_gets_the_document_tip(
    client, auth_headers, one_byte_cap
):
    res = client.post(
        "/api/v1/convert/batch",
        headers=auth_headers,
        files=[("files", _MARKDOWN)],
        data={"target_formats": ["html"]},
    )
    assert res.status_code == 422
    message = res.json()["files"][0]["error_message"]
    assert f"{_TIP}." in message and "WebP" not in message, message
