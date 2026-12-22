# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the tool pages tell their users when the server refuses a file.

- No English on a German page: the tool scripts (convert and compress, the PDF
  tools, redaction) word every refusal themselves, from the server's code
  (``X-FileMorph-Error-Code``) and the numbers in its JSON body, never with
  the server's English ``detail``, a batch file's ``error_message`` or the
  browser's own error text. A code a page doesn't know gets a general text.
- Every refusal the server words for the user carries a code of its own, so a
  page can say the same in its language: no ``InvalidInputError`` without one.
- A batch names each failed file's problem in the page's language: the server
  sends a code per file (``X-FileMorph-Batch-Failure-Codes``, ``error_code``
  in the JSON and the manifest) with the numbers its text names.
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
from PIL import Image

from app.api.routes.auth import get_optional_user
from app.converters import _ffmpeg, _isolated, _metadata, base, document, spreadsheet, video
from app.converters.base import InvalidInputError
from app.converters.registry import get_converter
from app.core import image_hardening
from app.core import quotas as quotas_module
from app.core.batch import BatchFileResult, batch_summary_headers
from app.core.config import settings
from app.core.i18n import _js_i18n_strings
from app.core.quotas import QUOTAS
from app.main import app
from tests.support.app_js import error_texts

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js"
CATALOGUE = _js_i18n_strings(lambda message: message)
BLOB = re.compile(r'<script id="fm-i18n-strings" type="application/json">(.*?)</script>', re.S)
_MB = 1024 * 1024
_EXECUTABLE = b"MZ\x90\x00" + b"\x00" * 20

# The tool scripts these checks cover.
_SCRIPTS = ["app.js", "pdf-tools.js", "redact.js"]

# Ways a script shows a text that no page translated.
_UNTRANSLATED = [
    (r"\.detail\b", "the server's English detail"),
    (r"\.error_message\b", "a batch file's English error_message"),
    (r"\b(?:e|err|error)\.message\b", "the browser's English error text"),
    (r"\bshowError\(\s*['\"]", "a message from a literal"),
    (r"\.textContent\s*=\s*['\"][A-Za-z]", "a text from a literal"),
]


def _js(script: str) -> str:
    """A script without its comment lines: a comment may name ``detail``."""
    return re.sub(r"(?m)^\s*//.*$", "", (JS / script).read_text(encoding="utf-8"))


def _code(response) -> str | None:
    return response.headers.get("X-FileMorph-Error-Code")


def _image(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, format=fmt)
    return buf.getvalue()


# ── the scripts ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("script", _SCRIPTS)
def test_tool_scripts_take_their_texts_from_the_page(script):
    """On /de/ these showed English: a text file that isn't UTF-8 or an
    unreadable image on the converter, a refusal the PDF tools didn't know,
    a file too large for redaction, every reason in a batch's list, and
    "Failed to fetch" after a lost connection."""
    js = _js(script)
    for pattern, what in _UNTRANSLATED:
        assert not re.search(pattern, js), f"{script} shows {what}: use a catalogue key"


def test_the_strings_the_tool_scripts_ask_for_exist():
    asked = re.compile(r"\b(?:i18nText|t)\(\s*'(\w+)'|\b(?:i18n|I18N)\.(\w+)")
    for script in _SCRIPTS:
        js = _js(script)
        keys = {next(g for g in m.groups() if g) for m in asked.finditer(js)}
        keys |= set(error_texts(js).values())
        assert keys, script
        assert keys <= set(CATALOGUE), f"{script}: {keys - set(CATALOGUE)} missing in FM_I18N"


def test_a_batch_list_names_each_problem_by_its_code():
    """The list under a partly failed batch showed the server's English reasons."""
    js = _js("app.js")
    assert "'X-FileMorph-Batch-Failure-Codes'" in js
    assert "'X-FileMorph-Batch-Failures'" not in js


# The codes each script's requests can bring back: its routes' own and those
# of the converters, compressors and checks they run.
_SENT = re.compile(r'"X-FileMorph-Error-Code"\]?\s*[:=]\s*"(\w+)"|\b(?:error_)?code\s*=\s*"(\w+)"')
_SOURCES = {
    "app.js": [
        "app/api/routes/convert.py",
        "app/api/routes/compress.py",
        "app/converters/*.py",
        "app/compressors/*.py",
        "app/core/image_hardening.py",
        "app/core/request_limits.py",
        "app/core/concurrency.py",
    ],
    "pdf-tools.js": [
        "app/api/routes/pdf_pages.py",
        "app/converters/pdf_insert.py",
        "app/converters/pdf_pages.py",
        # An image to insert becomes a page as image → PDF makes it.
        "app/converters/image.py",
        "app/converters/_metadata.py",
        "app/core/image_hardening.py",
        "app/core/request_limits.py",
        "app/core/concurrency.py",
    ],
    "redact.js": [
        "app/api/routes/ai.py",
        "app/core/ai_credits.py",
        "app/core/request_limits.py",
        "app/core/concurrency.py",
    ],
}
# Codes a page's own requests never bring back: a page selection and the
# position and Word file of an insertion come from the PDF tools' routes, and
# the redaction page sends no entity types.
_NOT_FROM_THE_PAGE = {
    "app.js": {"invalid_page_selection", "invalid_position", "word_not_converted"},
    "redact.js": {"unknown_entity_type"},
}


def _sent(patterns: list[str]) -> set[str]:
    codes = set()
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            for match in _SENT.finditer(path.read_text(encoding="utf-8")):
                codes.add(next(g for g in match.groups() if g))
    return codes


@pytest.mark.parametrize("script", sorted(_SOURCES))
def test_every_code_a_page_can_get_has_its_text(script):
    sent = _sent(_SOURCES[script]) - _NOT_FROM_THE_PAGE.get(script, set())
    js = _js(script)
    handled = set(re.findall(r"code === '(\w+)'", js)) | set(error_texts(js))
    assert sent, script
    assert sent <= handled, f"{script} has no text for {sorted(sent - handled)}"


def _calls(source: str, name: str):
    """The argument text of each call of ``name`` in ``source``."""
    for match in re.finditer(rf"(?<!class )\b{name}\(", source):
        depth, end = 1, match.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(source[end], 0)
            end += 1
        yield source[match.end() : end - 1]


def test_every_fixable_problem_names_its_code():
    """A message without a code reaches a page only as the server's English."""
    for path in (ROOT / "app").rglob("*.py"):
        for args in _calls(path.read_text(encoding="utf-8"), "InvalidInputError"):
            assert "code=" in args, f"{path.relative_to(ROOT)}: InvalidInputError({args[:60]}…)"


# Where a code comes with one server text, the page's English text is that
# text, so English pages read as before. A code with several texts
# (file_too_complex, invalid_pdf) gets one general text, without the API path
# some of them name.
@pytest.mark.parametrize(
    "key, module, name",
    [
        ("errorDocxUnreadable", document, "_DOCX_UNREADABLE"),
        ("errorFileTooComplex", base, "_TOO_LARGE_TO_CONVERT"),
        ("errorImageUnreadable", image_hardening, "_UNREADABLE_IMAGE"),
        ("errorJsonNotTable", spreadsheet, "_NOT_A_TABLE"),
        ("errorMediaOutOfTime", _ffmpeg, "_OUT_OF_TIME"),
        ("errorMediaTooComplex", _ffmpeg, "_TOO_COMPLEX"),
        ("errorMediaTooLong", _ffmpeg, "_TOO_LONG"),
        ("errorMediaUnsupported", _ffmpeg, "_NOT_A_SUPPORTED_MEDIA_FORMAT"),
        ("errorNoVideoPicture", video, "_NO_VIDEO_PICTURE"),
        ("errorTextNotUtf8", base, "_NOT_UTF8"),
        ("errorTiffDamaged", _metadata, "_DAMAGED_PAGE"),
        ("errorVideoTooLarge", _ffmpeg, "_TOO_MANY_PIXELS"),
        ("errorWorkbookEmpty", spreadsheet, "_NO_CELLS"),
    ],
)
def test_english_pages_read_the_servers_text(key, module, name):
    assert CATALOGUE.get(key) == getattr(module, name, None), key


def test_a_size_refusal_names_the_limit():
    """input_too_large said "File too large." on the converter and the PDF
    tools, and the server's English "(20 MB max for your plan)" on redaction."""
    assert "{max_size_mb}" in CATALOGUE["errorInputTooLarge"]
    # Each page fills it from the answer: the body, or a batch file's values.
    app_js = _js("app.js")
    for call in (
        "errorText(errCode, data,",
        "errorText(first.error_code, first.error_values",
        "errorText(fields[0], Object.fromEntries(new URLSearchParams(fields[1]",
    ):
        assert call in app_js, call
    # errorText hands them on to the table's texts (the {seconds} of the media
    # refusals too).
    assert "i18nText(ERROR_TEXTS[code], '', values)" in app_js
    for script in ("pdf-tools.js", "redact.js"):
        assert re.search(r"t\('errorInputTooLarge', '[^']*', data\)", _js(script)), script


def test_a_lost_connection_is_worded_by_the_page():
    """ "Network error: Failed to fetch": the second half was the browser's."""
    assert "{" not in CATALOGUE["errorNetwork"]


def test_no_text_takes_the_servers_detail():
    """A page fills a text with the numbers of the JSON body, which holds the
    English ``detail`` as well."""
    assert [key for key, text in CATALOGUE.items() if "{detail}" in text] == []


def test_the_redaction_summary_is_worded_whole():
    """A German "3 Fund(e)" stayed "Fund(e)" after redacting: the English
    "found" was replaced with "redacted"."""
    js = _js("redact.js")
    assert "replace(/found/" not in js
    assert "t('redactRedacted'" in js


def test_a_new_api_key_is_named_in_the_pages_language():
    js = (JS / "dashboard.js").read_text(encoding="utf-8")
    assert "'My API Key'" not in js.replace("_t('apiKeyDefaultLabel', 'My API Key')", "")
    assert "_t('apiKeyDefaultLabel'" in js


_NEW_KEYS = [
    "errorDocxUnreadable",
    "errorFileTooComplex",
    "errorImageUnreadable",
    "errorInputTooLarge",
    "errorJsonNotTable",
    "errorMediaOutOfTime",
    "errorMediaTooComplex",
    "errorMediaTooLong",
    "errorMediaUnsupported",
    "errorNetwork",
    "errorNoVideoPicture",
    "errorPdfTooManyPages",
    "errorTargetSizeUnsupported",
    "errorTextNotUtf8",
    "errorTiffDamaged",
    "errorUnsupportedFormat",
    "errorVideoTooLarge",
    "errorWorkbookEmpty",
    "redactDocumentUnreadable",
    "redactOutputTooLarge",
    "redactRedacted",
    "apiKeyDefaultLabel",
]


def test_the_texts_are_german_on_de(client):
    blobs = {}
    for lang in ("de", "en"):
        match = BLOB.search(client.get(f"/{lang}/").text)
        assert match, f"FM_I18N script tag missing on /{lang}/"
        blobs[lang] = json.loads(match.group(1))
    for key in _NEW_KEYS:
        assert blobs["de"][key] not in ("", blobs["en"][key]), key


# ── the server ────────────────────────────────────────────────────────────────


def _convert(client, headers, name: str, content: bytes, target: str):
    return client.post(
        "/api/v1/convert",
        headers=headers,
        files={"file": (name, content, "application/octet-stream")},
        data={"target_format": target},
    )


@pytest.mark.parametrize(
    "name, content, target, code",
    [
        # Excel's "CSV (Comma delimited)" export: windows-1252.
        ("excel.csv", "Name,Stadt\nMüller,Köln\n".encode("cp1252"), "json", "text_not_utf8"),
        ("notes.md", "# Grüße\n".encode("cp1252"), "html", "text_not_utf8"),
        ("data.json", b'{"name": "x"}', "csv", "json_not_table"),
        ("photo.png", b"not an image", "jpg", "image_unreadable"),
        # A renamed RTF: LibreOffice would convert it, as it would a DOC or HTML file.
        ("letter.docx", b"{\\rtf1 hello}", "pdf", "docx_unreadable"),
        ("letter.docx", b"{\\rtf1 hello}", "txt", "docx_unreadable"),
        ("doc.pdf", b"not a pdf", "txt", "invalid_pdf"),
        ("README", b"plain text", "pdf", "unsupported_format"),
        ("photo.png", _image("PNG"), "xyz", "unsupported_format"),
    ],
)
def test_a_refused_conversion_names_its_code(client, auth_headers, name, content, target, code):
    r = _convert(client, auth_headers, name, content, target)
    assert r.status_code in (400, 422) and _code(r) == code, (r.status_code, r.text)


def test_a_workbook_without_cells_names_its_code(client, auth_headers):
    from openpyxl import Workbook

    wb = Workbook()
    wb.create_chartsheet()
    wb.remove(wb.worksheets[0])
    buf = io.BytesIO()
    wb.save(buf)
    r = _convert(client, auth_headers, "chart.xlsx", buf.getvalue(), "csv")
    assert (r.status_code, _code(r)) == (400, "workbook_empty")


def test_compressing_an_unsupported_format_names_its_code(client, auth_headers):
    r = client.post(
        "/api/v1/compress",
        headers=auth_headers,
        files={"file": ("notes.txt", b"plain text", "text/plain")},
        data={"quality": "70"},
    )
    assert (r.status_code, _code(r)) == (422, "unsupported_format")


@pytest.mark.parametrize(
    "stderr, returncode, code",
    [
        (b"Codec (cinepak) not on whitelist 'h264'", 1, "media_unsupported"),
        (b"Picture size 8192x4320 exceeds specified max pixel count 8847360", 1, "video_too_large"),
        (b"Error while decoding stream #0:0: Cannot allocate memory", 1, "media_too_complex"),
    ],
)
def test_each_media_problem_names_its_code(stderr, returncode, code):
    result = subprocess.CompletedProcess(["ffmpeg"], returncode, b"", stderr)
    with pytest.raises(InvalidInputError) as caught:
        _ffmpeg._raise_on_failure("ffmpeg", result)
    assert caught.value.error_code == code


def test_a_media_time_limit_names_its_seconds(monkeypatch):
    def time_out(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(settings, "media_subprocess_timeout_seconds", 85)
    monkeypatch.setattr(_ffmpeg.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(_ffmpeg, "_exec", time_out)
    with pytest.raises(InvalidInputError) as caught:
        _ffmpeg._run("ffmpeg", ["-i", "in.mp4"], timeout=None)
    assert (caught.value.error_code, caught.value.values) == ("media_too_long", {"seconds": 85})
    late = _ffmpeg.out_of_time()
    assert (late.error_code, late.values) == ("media_out_of_time", {"seconds": 85})


@pytest.mark.parametrize(
    "path, patch", [("/api/v1/convert", "convert"), ("/api/v1/compress", "compress")]
)
def test_the_numbers_a_refusal_names_come_in_its_body(
    client, auth_headers, monkeypatch, path, patch
):
    """A page fills its text with them: the English detail stays out."""

    def refuse(*args, **kwargs):
        raise InvalidInputError(
            _ffmpeg._TOO_LONG.format(seconds=85), code="media_too_long", values={"seconds": 85}
        )

    if patch == "convert":
        monkeypatch.setattr(type(get_converter("png", "jpg")), "convert", refuse)
        data, name = {"target_format": "jpg"}, "a.png"
    else:
        monkeypatch.setattr("app.api.routes.compress.compress_image", refuse)
        data, name = {"quality": "70"}, "a.jpg"
    r = client.post(
        path,
        headers=auth_headers,
        files={"file": (name, _image("PNG" if name.endswith("png") else "JPEG"), "image/png")},
        data=data,
    )
    assert (r.status_code, _code(r)) == (400, "media_too_long")
    assert r.json()["seconds"] == 85


def _child(monkeypatch, outcome: dict):
    stdout = json.dumps(outcome) + "\n"
    monkeypatch.setattr(
        _isolated,
        "spawn",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout, ""),
    )


def test_a_childs_refusal_keeps_its_code(monkeypatch, tmp_path):
    _child(monkeypatch, {"error": "invalid", "message": "No cells.", "code": "workbook_empty"})
    with pytest.raises(InvalidInputError) as caught:
        _isolated.run_isolated("convert", too_large="x", tmp_dir=tmp_path)
    assert (str(caught.value), caught.value.error_code) == ("No cells.", "workbook_empty")


@pytest.mark.parametrize("code", ["a\r\nSet-Cookie: x", "代码", "a" * 49])
def test_a_childs_code_is_a_name_or_nothing(monkeypatch, tmp_path, code):
    """What the sandboxed child reports goes into a header: short ASCII or none."""
    _child(monkeypatch, {"error": "invalid", "message": "m", "code": code})
    with pytest.raises(InvalidInputError) as caught:
        _isolated.run_isolated("convert", too_large="x", tmp_dir=tmp_path)
    assert getattr(caught.value, "error_code", None) is None


def _fake_user(tier: str):
    user = MagicMock()
    user.tier.value = tier
    return user


@pytest.fixture
def free_user_1mb(monkeypatch):
    """A signed-in free user whose files may be 1 MB."""
    monkeypatch.setitem(
        quotas_module.QUOTAS, "free", dataclasses.replace(QUOTAS["free"], max_file_size_bytes=_MB)
    )
    app.dependency_overrides[get_optional_user] = lambda: _fake_user("free")
    yield
    app.dependency_overrides.pop(get_optional_user, None)


@pytest.fixture
def redaction_on(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "ai_operations_enabled", True)
    monkeypatch.setitem(settings.__dict__, "ai_eligible_tiers", "free,pro,business,enterprise")


_TOO_BIG = b"\xff\xd8\xff\xe0" + bytes(_MB)


@pytest.mark.parametrize(
    "path, name, data",
    [
        ("/api/v1/convert", "a.jpg", {"target_format": "png"}),
        ("/api/v1/compress", "a.jpg", {"quality": "70"}),
        ("/api/v1/pdf/split", "a.pdf", {}),
        ("/api/v1/ai/redact/detect", "a.txt", {}),
    ],
)
def test_a_file_too_large_names_the_limit(
    client, auth_headers, free_user_1mb, redaction_on, path, name, data
):
    r = client.post(
        path, headers=auth_headers, files={"file": (name, _TOO_BIG, "image/jpeg")}, data=data
    )
    assert (r.status_code, _code(r)) == (413, "input_too_large")
    assert r.json()["max_size_mb"] == 1


def test_a_failed_batch_names_each_files_code(client, auth_headers, free_user_1mb):
    files = [
        ("files", ("evil.jpg", _EXECUTABLE, "image/jpeg")),
        ("files", ("README", b"plain text", "text/plain")),
        ("files", ("big.jpg", _TOO_BIG, "image/jpeg")),
        ("files", ("excel.csv", "Name\nMüller\n".encode("cp1252"), "text/csv")),
    ]
    r = client.post(
        "/api/v1/convert/batch",
        headers=auth_headers,
        data={"target_formats": ["png", "pdf", "png", "json"]},
        files=files,
    )
    assert r.status_code == 422
    entries = r.json()["files"]
    assert [f["error_code"] for f in entries] == [
        "file_type_not_permitted",
        "unsupported_format",
        "input_too_large",
        "text_not_utf8",
    ]
    assert entries[2]["error_values"] == {"max_size_mb": 1}


def test_a_failed_compress_batch_names_each_files_code(client, auth_headers, free_user_1mb):
    files = [
        ("files", ("notes.txt", b"plain text", "text/plain")),
        ("files", ("big.jpg", _TOO_BIG, "image/jpeg")),
        ("files", ("evil.jpg", _EXECUTABLE, "image/jpeg")),
    ]
    r = client.post(
        "/api/v1/compress/batch", headers=auth_headers, data={"quality": "70"}, files=files
    )
    assert r.status_code == 422
    assert [f["error_code"] for f in r.json()["files"]] == [
        "unsupported_format",
        "input_too_large",
        "file_type_not_permitted",
    ]


def test_a_partly_failed_batch_sends_the_codes_in_a_header(client, auth_headers, free_user_1mb):
    files = [
        ("files", ("good.png", _image("PNG"), "image/png")),
        ("files", ("evil one.png", _EXECUTABLE, "image/png")),
    ]
    r = client.post(
        "/api/v1/convert/batch",
        headers=auth_headers,
        data={"target_formats": ["jpg", "jpg"]},
        files=files,
    )
    assert r.status_code == 200
    entries = [e.split("|") for e in r.headers["X-FileMorph-Batch-Failure-Codes"].split(";")]
    assert [[unquote(field) for field in e] for e in entries] == [
        ["evil one.jpg", "file_type_not_permitted"]
    ]


def test_a_batch_codes_list_carries_the_numbers():
    results = [
        BatchFileResult(name="ok.png", status="ok", size_in=1, size_out=1, content=b"x"),
        BatchFileResult(
            name="a b.png",
            status="error",
            size_in=1,
            error_message="File too large (1 MB max for your plan).",
            error_code="input_too_large",
            error_values={"max_size_mb": 1},
        ),
    ]
    summary = {"total": 2, "succeeded": 1, "failed": 1}
    headers = batch_summary_headers(results, summary)
    assert headers["X-FileMorph-Batch-Failure-Codes"] == "a%20b.png|input_too_large|max_size_mb%3D1"
    # The English list stays as it was for API clients.
    assert headers["X-FileMorph-Batch-Failures"].startswith("a%20b.png|File%20too%20large")


def test_a_long_batch_keeps_every_code():
    """The page words its list from the codes, so they take the 4 KB first."""
    results = [
        BatchFileResult(
            name=f"datei-{i:02}.png",
            status="error",
            size_in=1,
            error_message="Conversion failed. Verify the file is valid. " * 3,
            error_code="convert_failed",
        )
        for i in range(20)
    ]
    headers = batch_summary_headers(results, {"total": 20, "succeeded": 0, "failed": 20})
    assert headers["X-FileMorph-Batch-Failure-Codes"].split(";") == [
        f"datei-{i:02}.png|convert_failed" for i in range(20)
    ]
    assert headers["X-FileMorph-Batch-Failures"].endswith(";...")
