# SPDX-License-Identifier: AGPL-3.0-or-later
"""Public docs quote limits from the code — pin them so they cannot drift.

The pricing page reads ``app/core/quotas.py`` directly; the markdown docs copy
the numbers by hand, and they drifted. After the 2026-05-25 pricing overhaul
the API guide still showed the old tier table (plus a per-tier "API/min"
column, although the rate limit is per IP and the same for every tier), three
docs said anonymous uploads cap at 20 MB, and the self-hosting guide gave Pro
and Business the old concurrency caps. These tests read the numbers back out
of the markdown and compare them with the code, so the next quota change fails
CI until the docs follow.

The same goes for the status codes and error messages the docs quote: those
tests call the route and look for its answer in the markdown. What the security
docs and the pricing page say about the upload checks and the concurrency cap
is checked against the routes and helpers that implement them. And for what the
docs say about the ``pillow-heif`` wheel: those tests read the installed wheel
and ``requirements.lock``.

A "not found" failure means a sentence was reworded: check the new wording
against the code, then update the pattern here.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.metadata
import io
import json
import re
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from app.api.routes.auth import get_optional_user
from app.api.routes.convert import _MAX_TARGET_LEN, _download_name
from app.converters import _ffmpeg, _ghostscript, _isolated, _limited_exec, _pdf_text
from app.converters import document as document_converters
from app.converters.pdf_pages import _MAX_SELECTION_CHARS
from app.core.batch import BatchFileResult, build_batch_zip
from app.core.concurrency import ConcurrencyExhausted
from app.core.config import Settings, settings
from app.core.engine import ENGINE_DIR
from app.core.processing import BLOCKED_MAGIC, actor_id
from app.core.quotas import _MB, QUOTAS
from app.core.request_limits import SMALL_BODY_LIMIT_BYTES
from app.main import app

DOCS = Path(__file__).resolve().parent.parent / "docs"
ROUTES = DOCS.parent / "app" / "api" / "routes"


def _text(doc: str) -> str:
    return (DOCS / doc).read_text(encoding="utf-8")


def _section(doc: str, heading: str) -> str:
    """The text under the line ``heading`` in ``docs/<doc>``, up to the next heading.

    A ``#`` line inside a fenced code block is a shell comment, not a heading."""
    text = _text(doc)
    assert f"\n{heading}\n" in text, f"{doc}: heading {heading!r} not found"
    body = text[text.index(f"\n{heading}\n") + len(heading) + 2 :]
    lines, fenced = [], False
    for line in body.split("\n"):
        if line.startswith("```"):
            fenced = not fenced
        elif line.startswith("#") and not fenced:
            break
        lines.append(line)
    return "\n".join(lines)


def _first_table(markdown: str) -> list[dict[str, str]]:
    """The first markdown table in ``markdown``, one dict per body row."""
    lines = markdown.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("|")), None)
    assert start is not None, "no markdown table under this heading"
    rows = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    header, _separator, *body = rows
    return [dict(zip(header, row)) for row in body]


def _mb(cell: str) -> int:
    number, unit = cell.split()
    assert unit == "MB", cell
    return int(number) * _MB


def _calls(cell: str) -> int | None:
    """``1,000`` / ``1 000`` → 1000, ``unlimited`` → None, ``n/a`` → 0 (the
    anonymous value: no account, so no monthly counter — only the per-IP rate
    limit)."""
    if cell == "unlimited":
        return None
    if cell.startswith("n/a"):
        return 0
    return int(cell.replace(",", "").replace(" ", ""))


# API-guide column → (TierQuota field, cell parser).
_GUIDE_COLUMNS = {
    "Max file size": ("max_file_size_bytes", _mb),
    "Max files / batch": ("max_files_per_batch", int),
    "Output cap": ("output_cap_bytes", _mb),
    "Concurrent requests": ("concurrency", int),
    "API calls / month": ("api_calls_per_month", _calls),
}


def test_api_guide_tier_table_matches_quotas():
    rows = _first_table(_section("api-usage-guide.md", "## Tier Quotas & Discovery"))
    # An extra column fails here on purpose. The old "API/min" column promised
    # paid tiers 60/min, but the rate limit is per client IP and per route, the
    # same for every tier (the @limiter.limit decorators on the routes).
    assert set(rows[0]) == {"Tier", *_GUIDE_COLUMNS}
    assert [row["Tier"] for row in rows] == list(QUOTAS)
    for row in rows:
        quota = QUOTAS[row["Tier"]]
        for column, (field, parse) in _GUIDE_COLUMNS.items():
            assert parse(row[column]) == getattr(quota, field), (
                f"{row['Tier']} / {column}: the doc says {row[column]!r}, "
                f"quotas.py says {getattr(quota, field)!r}"
            )


def test_api_reference_monthly_quota_table_matches_quotas():
    section = _section("api-reference.md", "### Monthly call quota (per user)")
    documented = {
        row["Tier"].lower(): _calls(row["Monthly API calls"]) for row in _first_table(section)
    }
    assert documented == {tier: q.api_calls_per_month for tier, q in QUOTAS.items()}
    # The example 429 body quotes a tier's limit as app/core/usage.py prints it.
    examples = re.findall(r"\((\d+) per month for tier '(\w+)'\)", section)
    assert examples, "api-reference.md: the example 429 body was not found"
    for limit, tier in examples:
        assert int(limit) == QUOTAS[tier].api_calls_per_month, f"429 example: {tier}"


@pytest.mark.parametrize(
    "doc, pattern",
    [
        ("api-usage-guide.md", r"\*\*(\d+) MB\*\* per file"),
        ("security-overview.md", r"Anonymous uploads cap at (\d+) MB"),
        ("vendor-security-questionnaire.md", r"Size cap, per tier\*\* — anonymous (\d+) MB"),
    ],
)
def test_docs_quote_the_anonymous_upload_cap(doc, pattern):
    text = " ".join(_text(doc).split())  # undo the markdown line wraps
    found = re.findall(pattern, text)
    assert found, f"{doc}: the anonymous size-cap sentence was not found"
    assert {int(n) * _MB for n in found} == {QUOTAS["anonymous"].max_file_size_bytes}


def test_docs_quote_the_default_request_cap():
    """``MAX_UPLOAD_SIZE_MB`` caps every whole request before any tier limit."""
    default = Settings.model_fields["max_upload_size_mb"].default
    quoted = {}
    for doc in sorted(DOCS.glob("*.md")):
        text = " ".join(doc.read_text(encoding="utf-8").split())
        found = re.findall(r"MAX_UPLOAD_SIZE_MB`? \(default:? (\d+)", text)
        if found:
            quoted[doc.name] = {int(n) for n in found}
    assert quoted, "no doc quotes the MAX_UPLOAD_SIZE_MB default any more"
    assert quoted == {name: {default} for name in quoted}


def test_docs_quote_the_small_body_limit():
    """The routes that take no file accept at most ``SMALL_BODY_LIMIT_BYTES``."""
    for doc, pattern in [
        ("api-reference.md", r"or (\d+) MB on any other endpoint"),
        ("api-usage-guide.md", r"take at most (\d+) MB per request"),
        ("architecture.md", r"(\d+) MB on every other route"),
        ("threat-model.md", r"on the file endpoints, (\d+) MB elsewhere"),
    ]:
        found = re.findall(pattern, _flat(doc))
        assert found, f"{doc}: the small-body limit sentence was not found"
        assert {int(n) * _MB for n in found} == {SMALL_BODY_LIMIT_BYTES}, doc


@pytest.mark.parametrize(
    ("doc", "pattern"),
    [
        ("api-reference.md", r"counts once\. At most ([\d ]+) characters"),
        ("formats.md", r"counts once\) and be at most ([\d ]+) characters"),
    ],
)
def test_docs_quote_the_page_selection_length_limit(doc, pattern):
    found = re.findall(pattern, " ".join(_text(doc).split()))
    assert found, f"{doc}: the page-selection length sentence was not found"
    assert {int(n.replace(" ", "")) for n in found} == {_MAX_SELECTION_CHARS}


@pytest.mark.parametrize("doc", ["api-reference.md", "formats.md", "security-overview.md"])
def test_docs_quote_the_unpacked_word_file_limit(doc):
    found = re.findall(r"(?:over|more than) (\d+) MB unpacked", _flat(doc))
    assert found, f"{doc}: the unpacked-size sentence was not found"
    assert {int(n) * _MB for n in found} == {document_converters._MAX_UNPACKED_BYTES}


@pytest.mark.parametrize("doc", ["api-reference.md", "formats.md", "security-overview.md"])
def test_docs_quote_the_word_directory_limit(doc):
    found = re.findall(r"ZIP directory over (\d+) MB", _flat(doc))
    assert found, f"{doc}: the directory-size sentence was not found"
    assert {int(n) * _MB for n in found} == {document_converters._MAX_DIRECTORY_BYTES}


@pytest.mark.parametrize(
    "doc", ["api-reference.md", "architecture.md", "formats.md", "security-overview.md"]
)
def test_docs_quote_the_html_limit_for_a_pdf(doc):
    found = re.findall(r"HTML over (\d+) MB", _flat(doc))
    assert found, f"{doc}: the HTML-size sentence was not found"
    assert {int(n) * _MB for n in found} == {document_converters._MAX_PDF_HTML_BYTES}


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        ("formats.md", "stopped after {} seconds"),
        ("security-overview.md", "stops it after {} seconds"),
    ],
)
def test_docs_quote_the_pdf_to_text_time_limit(doc, sentence):
    limit = document_converters._TEXT_TIME_LIMIT_SECONDS
    assert sentence.format(limit) in " ".join(_text(doc).split())


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        ("architecture.md", "its CPU time at {} s"),
        ("security-overview.md", "its CPU time at {} seconds"),
    ],
)
def test_docs_quote_the_pdf_to_text_cpu_limit(doc, sentence):
    limit = _pdf_text._CPU_LIMIT_SECONDS
    assert sentence.format(limit) in " ".join(_text(doc).split())


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        ("architecture.md", "the file it writes at {} GiB"),
        ("security-overview.md", "the text file it writes at {} GiB"),
    ],
)
def test_docs_quote_the_pdf_to_text_file_limit(doc, sentence):
    limit = _pdf_text._FILE_LIMIT_BYTES // _isolated._GIB
    assert sentence.format(limit) in " ".join(_text(doc).split())


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        (
            "architecture.md",
            "stopped after {seconds} s, on Linux capped at {convert_gib} GiB of address "
            "space (the PDF ones: {pdf_gib} GiB) and {convert_file_gib} GiB per "
            "file written (the PDF ones: {pdf_file_gib} GiB)",
        ),
        (
            "security-overview.md",
            "stopped after {seconds} seconds, on Linux capped at {convert_gib} GiB of "
            "address space (the PDF ones: {pdf_gib} GiB), slightly more CPU time "
            "than the time limit and {convert_file_gib} GiB per file written (the PDF "
            "ones: {pdf_file_gib} GiB)",
        ),
    ],
)
def test_docs_quote_the_isolated_conversion_limits(doc, sentence):
    _, _, convert_memory, convert_s, convert_file = _isolated._STEPS["convert"]
    pdf_steps = ("pdf-compress", "pdf-extract", "pdf-split", "pdf-to-pdf")
    pdf_limits = {_isolated._STEPS[step][2:] for step in pdf_steps}
    assert len(pdf_limits) == 1, "the docs quote one set of limits for the PDF steps"
    [(pdf_memory, pdf_s, pdf_file)] = pdf_limits
    assert convert_s == pdf_s, "the docs quote one time limit for all these steps"
    expected = sentence.format(
        seconds=convert_s,
        convert_gib=convert_memory // _isolated._GIB,
        pdf_gib=pdf_memory // _isolated._GIB,
        convert_file_gib=convert_file // _isolated._GIB,
        pdf_file_gib=pdf_file // _isolated._GIB,
    )
    assert expected in " ".join(_text(doc).split())


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        (
            "architecture.md",
            "Ghostscript starts the same way, capped at {gs_gib} GiB of address space, "
            "{gs_file_gib} GiB per file written and slightly more CPU time than its time limit, "
            "and is stopped once its temporary files, among them the unpacked PDFs of a PDF "
            "portfolio, take more than {gs_temp_gib} GiB together or are more than "
            "{gs_temp_files:,}",
        ),
        (
            "architecture.md",
            "one checks that it opens, stopped after {check_s} s, and one writes the PDF/A "
            "markers, stopped after {markup_s} s, both on Linux capped at {gib} GiB of address "
            "space and {file_gib} GiB per file written — with Ghostscript's {gs_s} s at most "
            "{total_s} s, under the 100 s",
        ),
        (
            "security-overview.md",
            "stopped after {check_s} and {markup_s} seconds, capped at {gib} GiB of address "
            "space and {file_gib} GiB per file written, and a `400` with `file_too_complex`",
        ),
        (
            "security-overview.md",
            "capped at {gs_gib} GiB of address space, {gs_file_gib} GiB per file written and "
            "slightly more CPU time than its {gs_s}-second time limit. Its temporary files are "
            "capped at {gs_temp_gib} GiB together and at {gs_temp_files:,} files",
        ),
        ("security-overview.md", "looks into its temp dir {looks:.0f} times a second"),
        (
            "formats.md",
            "(stopped after {check_s} and {markup_s} seconds). Ghostscript is stopped after "
            "{gs_s} seconds",
        ),
        (
            "formats.md",
            "because the PDFs in it take more than {gs_temp_gib} GiB or {gs_temp_files:,} files "
            "of temporary space",
        ),
        (
            "api-reference.md",
            "because the PDFs in it take more than {gs_temp_gib} GiB or {gs_temp_files:,} files "
            "of temporary space",
        ),
        (
            "self-hosting.md",
            "Ghostscript may write up to {gs_temp_gib} GiB of temporary files and a result of "
            "up to {gs_file_gib} GiB. Up to `MAX_GLOBAL_CONCURRENCY` (default `{at_once}`) "
            "conversions run at once, so together they can take about {gs_disk_gib} GiB",
        ),
        (
            "self-hosting.md",
            "at its {gs_s}-second time limit or, on Linux, at one of its limits on memory "
            "({gs_gib} GiB of address space), CPU time, file size ({gs_file_gib} GiB per "
            "file written) and temporary files ({gs_temp_gib} GiB together, {gs_temp_files:,} "
            "files)",
        ),
    ],
)
def test_docs_quote_the_pdfa_limits(doc, sentence):
    """PDF/A parses the PDF in two children with one set of limits, and
    Ghostscript runs between them: together under the 100 s a CDN waits."""
    _, _, memory, check_s, file_bytes = _isolated._STEPS["pdfa-check"]
    _, _, markup_memory, markup_s, markup_file_bytes = _isolated._STEPS["pdfa-markup"]
    assert (memory, file_bytes) == (markup_memory, markup_file_bytes), "the docs quote one set"
    gs_s = _ghostscript._TIME_LIMIT_SECONDS
    total_s = check_s + gs_s + markup_s
    # Each limit includes starting its process. The rest of the 100 s is the
    # reserve for the work around them: storing the upload, waiting for a
    # conversion slot, hashing the output and cleaning up.
    assert total_s <= 90, "the docs promise an answer within the 100 s a CDN waits"
    at_once = Settings.model_fields["max_global_concurrency"].default
    expected = sentence.format(
        check_s=check_s,
        markup_s=markup_s,
        gs_s=gs_s,
        total_s=total_s,
        gib=memory // _isolated._GIB,
        file_gib=file_bytes // _isolated._GIB,
        gs_gib=_ghostscript._MEMORY_LIMIT_BYTES // _isolated._GIB,
        gs_file_gib=_ghostscript._FILE_LIMIT_BYTES // _isolated._GIB,
        gs_temp_gib=_ghostscript._TEMP_LIMIT_BYTES // _isolated._GIB,
        gs_temp_files=_ghostscript._TEMP_LIMIT_FILES,
        looks=1 / _limited_exec._LOOK_EVERY_SECONDS,
        at_once=at_once,
        gs_disk_gib=at_once
        * (_ghostscript._TEMP_LIMIT_BYTES + _ghostscript._FILE_LIMIT_BYTES)
        // _isolated._GIB,
    )
    assert expected in " ".join(_text(doc).split())


def test_compose_the_systemd_unit_and_ci_cap_processes_alike():
    """docker-compose.yml, the systemd unit in self-hosting.md and the
    container docker-pr.yml starts cap processes and threads at one number,
    which self-hosting.md quotes, and turn off core dumps."""
    compose = yaml.safe_load((DOCS.parent / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["filemorph"]
    limit = service["pids_limit"]
    assert service["ulimits"] == {"core": 0}
    unit = _section("self-hosting.md", "## systemd service (without Docker)")
    assert f"\nTasksMax={limit}\n" in unit
    assert "\nLimitCORE=0\n" in unit
    workflow = DOCS.parent / ".github" / "workflows" / "docker-pr.yml"
    assert f"--pids-limit {limit} --ulimit core=0" in workflow.read_text(encoding="utf-8")
    assert f"Processes and threads are capped too: at {limit} for" in _flat("self-hosting.md")


def test_docs_quote_the_media_time_limit():
    """``MEDIA_SUBPROCESS_TIMEOUT_SECONDS`` bounds a request's audio and video work."""
    default = Settings.model_fields["media_subprocess_timeout_seconds"].default
    quoted = {}
    for doc in sorted(DOCS.glob("*.md")):
        text = " ".join(doc.read_text(encoding="utf-8").split())
        found = re.findall(r"MEDIA_SUBPROCESS_TIMEOUT_SECONDS`,? \(?default:? (\d+)", text)
        found += re.findall(r"\| `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` \| `(\d+)` \|", text)
        if found:
            quoted[doc.name] = {int(n) for n in found}
    env_example = (DOCS.parent / ".env.example").read_text(encoding="utf-8")
    quoted[".env.example"] = {
        int(n) for n in re.findall(r"^MEDIA_SUBPROCESS_TIMEOUT_SECONDS=(\d+)$", env_example, re.M)
    }
    docs = {"api-usage-guide.md", "architecture.md", "formats.md", "security-overview.md"}
    assert docs | {"self-hosting.md", ".env.example"} <= set(quoted)
    assert quoted == {name: {default} for name in quoted}


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        (
            "architecture.md",
            "capped at {gib} GiB of address space and at the request's output cap per file written",
        ),
        (
            "security-overview.md",
            "caps its own address space at {gib} GiB, the size of each file it writes at the "
            "request's output cap ({file_gib} GiB where it has none) and its CPU time",
        ),
        ("security-overview.md", "encoders and filters use {threads} threads each"),
        ("security-overview.md", "a video frame larger than 4K, {width} × {height} pixels"),
        ("formats.md", "A video larger than 4K ({width} × {height} pixels"),
    ],
)
def test_docs_quote_the_ffmpeg_limits(doc, sentence):
    expected = sentence.format(
        gib=_ffmpeg._MEMORY_LIMIT_BYTES // _isolated._GIB,
        file_gib=_ffmpeg._FILE_LIMIT_BYTES // _isolated._GIB,
        threads=_ffmpeg.THREADS,
        width=_ffmpeg._MAX_WIDTH,
        height=_ffmpeg._MAX_HEIGHT,
    )
    assert expected in " ".join(_text(doc).split())


def test_self_hosting_quotes_the_per_tier_concurrency():
    text = " ".join(_text("self-hosting.md").split())
    match = re.search(
        r"anonymous and free get (\d+) concurrent request, "
        r"Pro (\d+), Business (\d+), Enterprise (\d+)",
        text,
    )
    assert match, "self-hosting.md: the per-tier concurrency sentence was not found"
    anonymous_and_free, pro, business, enterprise = map(int, match.groups())
    documented = {
        "anonymous": anonymous_and_free,
        "free": anonymous_and_free,
        "pro": pro,
        "business": business,
        "enterprise": enterprise,
    }
    assert documented == {tier: q.concurrency for tier, q in QUOTAS.items()}


_CE_LIMITS = "## Limits on a Community Edition instance"


def test_docs_quote_the_community_edition_limits():
    """Without a database every caller is anonymous, API keys included (unless
    ``API_KEYS_FILE_TIER`` says otherwise) — the docs quote those limits."""
    anonymous = QUOTAS["anonymous"]
    section = " ".join(_section("self-hosting.md", _CE_LIMITS).split())
    match = re.search(
        r"(\d+) MB per file, (\d+) file per batch, a (\d+) MB output cap "
        r"and (\d+) concurrent request per client IP",
        section,
    )
    assert match, "self-hosting.md: the Community Edition limits sentence was not found"
    size, batch, output, concurrency = map(int, match.groups())
    assert (size * _MB, batch, output * _MB, concurrency) == (
        anonymous.max_file_size_bytes,
        anonymous.max_files_per_batch,
        anonymous.output_cap_bytes,
        anonymous.concurrency,
    )
    # installation.md and the .env.example comment quote the first two.
    env_example = (DOCS.parent / ".env.example").read_text(encoding="utf-8")
    for name, text in [
        ("installation.md", _text("installation.md")),
        (".env.example", re.sub(r"\n#\s*", " ", env_example)),
    ]:
        short = re.search(r"(\d+) MB per file, (\d+) file per batch", " ".join(text.split()))
        assert short, f"{name}: the Community Edition limits sentence was not found"
        assert (int(short[1]) * _MB, int(short[2])) == (
            anonymous.max_file_size_bytes,
            anonymous.max_files_per_batch,
        ), name


def test_self_hosting_sizes_a_key_tier_by_the_code():
    """What one key-file key can take: a batch's memory and the global slots."""
    section = " ".join(_section("self-hosting.md", _CE_LIMITS).split())
    memory = re.search(r"files per batch × output cap \(`(\w+)`: (\d+) × (\d+) MB\)", section)
    assert memory, "self-hosting.md: the batch memory sentence was not found"
    quota = QUOTAS[memory[1]]
    assert (int(memory[2]), int(memory[3]) * _MB) == (
        quota.max_files_per_batch,
        quota.output_cap_bytes,
    )
    slots = re.search(
        r"`business` \((\d+)\) and `enterprise` \((\d+)\) allow more parallel requests "
        r"than the default `MAX_GLOBAL_CONCURRENCY` of (\d+)",
        section,
    )
    assert slots, "self-hosting.md: the parallel-requests sentence was not found"
    business, enterprise, global_cap = map(int, slots.groups())
    assert (business, enterprise, global_cap) == (
        QUOTAS["business"].concurrency,
        QUOTAS["enterprise"].concurrency,
        Settings.model_fields["max_global_concurrency"].default,
    )
    assert min(business, enterprise) > global_cap, "the sentence says both exceed the cap"


def test_docs_name_the_api_keys_file_tier_setting():
    default = Settings.model_fields["api_keys_file_tier"].default
    env_example = (DOCS.parent / ".env.example").read_text(encoding="utf-8")
    assert re.findall(r"^API_KEYS_FILE_TIER=(\w+)$", env_example, re.M) == [default]
    section = " ".join(_section("self-hosting.md", _CE_LIMITS).split())
    choices = re.search(r"set `API_KEYS_FILE_TIER` to ((?:`\w+`(?:, | or )?)+)", section)
    assert choices, "self-hosting.md: the list of API_KEYS_FILE_TIER values was not found"
    assert re.findall(r"`(\w+)`", choices[1]) == [tier for tier in QUOTAS if tier != default]
    # MAX_UPLOAD_SIZE_MB alone never unlocked the larger tiers on a self-host.
    guide = " ".join(_text("api-usage-guide.md").split())
    assert "raise it if the larger tier limits should apply" not in guide
    assert "`API_KEYS_FILE_TIER`" in guide


def test_docs_name_the_local_tools_setting_and_the_hash_recipe():
    default = Settings.model_fields["local_tools_enabled"].default
    env_example = (DOCS.parent / ".env.example").read_text(encoding="utf-8")
    assert re.findall(r"^LOCAL_TOOLS_ENABLED=(\w+)$", env_example, re.M) == [str(default).lower()]
    # The engine URLs carry the git tree id of the engine directory.
    engine = ENGINE_DIR.relative_to(DOCS.parent).as_posix()
    assert f"git rev-parse <tag>:{engine}" in _text("self-hosting.md")


def test_api_guide_duplicate_name_example_matches_build_batch_zip():
    same = BatchFileResult(name="a.png", status="ok", size_in=1, size_out=1, content=b"x")
    zip_bytes, _summary = build_batch_zip([same] * 3, operation="convert", duration_ms=0)
    names = zipfile.ZipFile(io.BytesIO(zip_bytes)).namelist()
    assert names == ["a.png", "a_1.png", "a_2.png"]
    paragraph = _section("api-usage-guide.md", "### Duplicate filenames").strip().split("\n\n")[0]
    for name in names[1:]:
        assert f"`{name}`" in paragraph, f"the guide's duplicate-name example lacks {name}"


# ── Status codes and error messages ──────────────────────────────────────────


def _flat(doc: str) -> str:
    """``docs/<doc>`` with its line wraps undone, so a quote may span lines."""
    return " ".join(_text(doc).split())


def _with_placeholders(message: str) -> str:
    """A route's error message with its sizes written the way the guide writes them."""
    message = re.sub(r"\(\d+ MB > \d+ MB cap\)", "(N MB > M MB cap)", message)
    message = re.sub(r"\(over the \d+ MB cap\)", "(over the M MB cap)", message)
    return re.sub(r"\(\d+ MB max for your plan\)", "(N MB max for your plan)", message)


def _upload(
    client,
    auth_headers,
    path: str,
    content: bytes,
    *,
    name: str = "a.jpg",
    content_type: str = "image/jpeg",
    **data,
):
    field = "files" if path.endswith("/batch") else "file"
    files = [(field, (name, content, content_type))]
    return client.post(path, headers=auth_headers, files=files, data=data)


def test_api_guide_quotes_the_output_cap_messages(client, sample_jpg, monkeypatch, accounts):
    # A one-byte cap makes every output too large. Requests without credentials
    # run on the anonymous tier, whose hint depends on the edition.
    tiny = dataclasses.replace(QUOTAS["anonymous"], output_cap_bytes=1)
    monkeypatch.setitem(QUOTAS, "anonymous", tiny)
    anonymous: dict[str, str] = {}
    jpg = sample_jpg.read_bytes()
    convert = _upload(client, anonymous, "/api/v1/convert", jpg, target_format="png")
    batch = _upload(client, anonymous, "/api/v1/convert/batch", jpg, target_formats="png")
    compress = _upload(client, anonymous, "/api/v1/compress", jpg, quality="85")
    assert (convert.status_code, batch.status_code, compress.status_code) == (413, 422, 413)

    guide = _flat("api-usage-guide.md")
    assert "Output too large;" not in guide, "the guide still quotes the old wording"
    # A batch file's error_message is quoted in full ...
    batch_message = _with_placeholders(batch.json()["files"][0]["error_message"])
    assert f'"{batch_message}"' in guide
    # ... the single-file 413s by the sentence they share, plus /compress's hint.
    shared = "Output too large (N MB > M MB cap)."
    assert f'"{shared}"' in guide
    for response in (convert, compress):
        assert _with_placeholders(response.json()["detail"]).startswith(shared)
    compress_hint = _with_placeholders(compress.json()["detail"])[len(shared) :].strip()
    assert f'"{compress_hint}"' in guide
    # Table conversions stop at the cap: their own wording, quoted the same way.
    csv_text = b"a,b\n1,2\n"
    table = _upload(
        client,
        anonymous,
        "/api/v1/convert",
        csv_text,
        name="t.csv",
        content_type="text/csv",
        target_format="json",
    )
    table_batch = _upload(
        client,
        anonymous,
        "/api/v1/convert/batch",
        csv_text,
        name="t.csv",
        content_type="text/csv",
        target_formats="json",
    )
    assert (table.status_code, table_batch.status_code) == (413, 422)
    stopped = "Output too large (over the M MB cap)."
    assert f'"{stopped}"' in guide
    assert _with_placeholders(table.json()["detail"]).startswith(stopped)
    table_message = _with_placeholders(table_batch.json()["files"][0]["error_message"])
    assert f'"{table_message}"' in guide


def test_api_guide_quotes_the_file_size_message(client, auth_headers, sample_jpg, monkeypatch):
    # A signed-in free user whose plan allows one byte per file.
    tiny = dataclasses.replace(QUOTAS["free"], max_file_size_bytes=1)
    monkeypatch.setitem(QUOTAS, "free", tiny)
    user = MagicMock()
    user.tier.value = "free"
    app.dependency_overrides[get_optional_user] = lambda: user
    try:
        r = _upload(
            client, auth_headers, "/api/v1/convert", sample_jpg.read_bytes(), target_format="png"
        )
    finally:
        app.dependency_overrides.pop(get_optional_user, None)
    assert r.status_code == 413
    assert f'"{_with_placeholders(r.json()["detail"])}"' in _flat("api-usage-guide.md")


def test_docs_quote_the_batch_size_message(client, sample_jpg, accounts):
    # Two files on the anonymous tier, which takes one per request.
    files = [("files", (f"{i}.jpg", sample_jpg.read_bytes(), "image/jpeg")) for i in range(2)]
    r = client.post("/api/v1/convert/batch", files=files, data={"target_formats": ["png", "png"]})
    assert (r.status_code, r.headers.get("X-FileMorph-Error-Code")) == (400, "batch_too_large")
    message = re.sub(
        r"^Batch size \d+ exceeds tier limit of \d+\.",
        "Batch size N exceeds tier limit of M.",
        r.json()["detail"],
    )
    guide = _flat("api-usage-guide.md")
    assert f'"{message}"' in guide
    assert "`X-FileMorph-Error-Code: batch_too_large`" in guide
    codes = _section("api-reference.md", "### Error codes")
    assert "| `batch_too_large` | `400` |" in codes


# The codes the web UI words in the page's language (tests/test_server_error_codes.py).
@pytest.mark.parametrize(
    "code, status",
    [
        ("compress_failed", 500),
        ("convert_failed", 500),
        ("docx_unreadable", 400),
        ("file_too_complex", 400),
        ("file_type_not_permitted", 400),
        ("image_unreadable", 400),
        ("json_not_table", 400),
        ("media_out_of_time", 400),
        ("media_too_complex", 400),
        ("media_too_long", 400),
        ("media_unsupported", 400),
        ("no_video_picture", 400),
        ("request_too_large", 413),
        ("server_busy", 503),
        ("target_size_unsupported", 415),
        ("text_not_utf8", 400),
        ("tiff_damaged", 400),
        ("tiff_too_large", 400),
        ("video_too_large", 400),
        ("workbook_empty", 400),
    ],
)
def test_api_reference_lists_the_codes_the_web_ui_words(code, status):
    codes = _section("api-reference.md", "### Error codes")
    assert f"| `{code}` | `{status}` |" in codes


def test_docs_quote_the_batch_length_mismatch_status(client, auth_headers, sample_jpg):
    # One file, two targets.
    r = _upload(
        client,
        auth_headers,
        "/api/v1/convert/batch",
        sample_jpg.read_bytes(),
        target_formats=["png", "png"],
    )
    assert r.status_code == 422
    layout = " ".join(_section("api-usage-guide.md", "### Multipart layout").split())
    assert f"Mismatch → `{r.status_code} " in layout
    reference = _section("api-reference.md", "### POST `/api/v1/convert/batch`")
    assert "applied to all" not in reference, "one target_formats value is not broadcast"
    # So both batch examples send one target per file.
    for section in (layout, reference):
        assert section.count('"files=@') == section.count('"target_formats=')


def test_docs_state_the_batch_target_bound():
    for doc, heading in (
        ("api-reference.md", "### POST `/api/v1/convert/batch`"),
        ("api-usage-guide.md", "### Multipart layout"),
    ):
        text = " ".join(_section(doc, heading).split())
        assert f"longer than {_MAX_TARGET_LEN} characters" in text, doc


def test_api_guide_manifest_example_matches_the_route(client, auth_headers, sample_jpg):
    # A target no converter has fails the only file: 422 with the manifest shape.
    r = _upload(
        client, auth_headers, "/api/v1/convert/batch", sample_jpg.read_bytes(), target_formats="xyz"
    )
    assert r.status_code == 422
    body = r.json()
    section = _section("api-usage-guide.md", "### Manifest schema")
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    assert set(example["summary"]) == set(body["summary"])
    assert example["summary"]["operation"] == body["summary"]["operation"]
    # manifest.json (partial success) has the example's keys; the 422 body
    # leaves out size_out.
    ok = BatchFileResult(name="a.png", status="ok", size_in=1, size_out=1, content=b"x")
    failed = BatchFileResult(name="b.png", status="error", size_in=1, error_message="x")
    zip_bytes, _summary = build_batch_zip([ok, failed], operation="convert", duration_ms=0)
    manifest = json.loads(zipfile.ZipFile(io.BytesIO(zip_bytes)).read("manifest.json"))
    for entry in example["files"]:
        assert set(entry) == set(manifest["files"][0]), entry["name"]
        assert set(entry) - {"size_out"} == set(body["files"][0]), entry["name"]
    # Entries are named after the output: the multipart example's files and targets.
    layout = _section("api-usage-guide.md", "### Multipart layout")
    sources = re.findall(r'"files=@([^"]+)"', layout)
    targets = re.findall(r'"target_formats=([^"]+)"', layout)
    expected = [_download_name(Path(src).stem, tgt) for src, tgt in zip(sources, targets)]
    assert [entry["name"] for entry in example["files"]] == expected


def test_docs_quote_the_magic_byte_rejection(client, auth_headers):
    r = _upload(client, auth_headers, "/api/v1/convert", b"MZ" + bytes(64), target_format="png")
    assert (r.status_code, r.json()["detail"]) == (400, "File type not permitted.")
    for doc, pattern in [
        ("architecture.md", r"PHP prefixes are rejected with HTTP (\d+)"),
        ("threat-model.md", r"before any decoder runs; HTTP (\d+) returned"),
        ("api-usage-guide.md", r'Rejected with `(\d+) "File type not permitted\."`'),
    ]:
        found = re.findall(pattern, _flat(doc))
        assert found, f"{doc}: the magic-byte rejection sentence was not found"
        assert {int(code) for code in found} == {r.status_code}, doc


def test_api_guide_quotes_the_unreadable_image_message(client, auth_headers):
    r = _upload(client, auth_headers, "/api/v1/convert", b"not an image", target_format="png")
    assert (r.status_code, r.headers.get("X-FileMorph-Error-Code")) == (400, "image_unreadable")
    first_sentence = r.json()["detail"].split(". ")[0]
    assert f'"{first_sentence}. …"' in _flat("api-usage-guide.md")


def test_api_guide_format_discovery_matches_the_route(client):
    section = _section("api-usage-guide.md", "## Format Discovery — `GET /api/v1/formats`")
    keys = set(client.get("/api/v1/formats").json())
    read = set(re.findall(r'formats\["(\w+)"\]', section))
    assert read, "api-usage-guide.md: the /formats example was not found"
    assert read <= keys, f"the example reads {sorted(read - keys)}; /formats has {sorted(keys)}"
    # The endpoint is free of quota, not of the rate limit.
    source = (ROUTES / "formats.py").read_text(encoding="utf-8")
    limit = re.search(r'@limiter\.limit\("(\d+)/minute"\)', source)
    assert limit, "formats.py: the @limiter.limit decorator was not found"
    quoted = re.findall(r"(\d+) requests/min per client IP", " ".join(section.split()))
    assert quoted == [limit.group(1)]


def test_self_hosting_does_not_promise_no_rate_limits():
    """The per-IP limits are route decorators, so every instance runs them."""
    why = " ".join(_section("self-hosting.md", "## Why self-host?").split())
    assert "no rate limit" not in why.lower()
    assert "`@limiter.limit(...)` decorators in `app/api/routes/*.py`" in why
    assert any("@limiter.limit(" in p.read_text(encoding="utf-8") for p in ROUTES.glob("*.py"))


def test_api_reference_retry_after_row_matches_the_code():
    rows = _first_table(_section("api-reference.md", "## Response Headers"))
    set_on = next((row["Set on"] for row in rows if row["Header"] == "`Retry-After`"), None)
    assert set_on is not None, "api-reference.md: the Retry-After header row was not found"
    # Global cap → 503, per-actor cap → 429; the monthly-quota 429 is pinned
    # in tests/test_monthly_quota.py, slowapi's header-less 429 in
    # tests/test_rate_limit.py.
    for scope in ("global", "per_actor"):
        exc = ConcurrencyExhausted(scope=scope, retry_after_seconds=5)
        assert exc.headers["Retry-After"] == "5"
        assert f"`{exc.status_code}" in set_on, f"the row leaves out {exc.status_code}"
    assert "except the rate limiter's (slowapi" in set_on


# ── Upload checks and the concurrency cap ────────────────────────────────────

# How the docs used to describe BLOCKED_MAGIC: as an allow-list. It names the
# prefixes to refuse and lets every other file through — a deny-list.
_MAGIC_ALLOW_LIST = re.compile(r"magic[- ]byte allow-?list|BLOCKED_MAGIC`? allow-?list", re.I)


def test_docs_call_blocked_magic_a_deny_list(client, auth_headers):
    for prefix in BLOCKED_MAGIC:
        r = _upload(
            client, auth_headers, "/api/v1/convert", prefix + bytes(64), target_format="png"
        )
        # The detail, not just the 400: the image reader refuses these bytes too.
        assert (r.status_code, r.json()["detail"]) == (400, "File type not permitted."), prefix
    for doc in ("security-overview.md", "vendor-security-questionnaire.md"):
        quoted = re.search(r'\[b"MZ".*?\]', _flat(doc))
        assert quoted, f"{doc}: the quoted BLOCKED_MAGIC list was not found"
        assert ast.literal_eval(quoted.group(0)) == BLOCKED_MAGIC, doc
    claims = [
        f"{doc.name}: {match.group(0)!r}"
        for doc in sorted(DOCS.glob("*.md"))
        for match in _MAGIC_ALLOW_LIST.finditer(" ".join(doc.read_text(encoding="utf-8").split()))
    ]
    assert not claims, f"docs call the magic-byte deny-list an allow-list: {claims}"


def _names(source: str) -> set[str]:
    """The names a module's code uses; an import alone does not count."""
    return {node.id for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Name)}


def test_docs_name_every_upload_route_that_checks_magic_bytes():
    """Every route module that takes an upload runs the BLOCKED_MAGIC check, and
    the two docs that anchor the check name each of them — they named two of four."""
    names = {path.name: _names(path.read_text(encoding="utf-8")) for path in ROUTES.glob("*.py")}
    uploads = {module for module, used in names.items() if "UploadFile" in used}
    assert uploads, "no route takes an UploadFile any more — update this test"
    unchecked = sorted(module for module in uploads if "BLOCKED_MAGIC" not in names[module])
    assert not unchecked, f"routes take uploads without the magic-byte check: {unchecked}"
    for doc in ("security-overview.md", "threat-model.md"):
        line = next(
            (
                line
                for line in _text(doc).splitlines()
                if "(`BLOCKED_MAGIC`)" in line and "enforced in" in line
            ),
            None,
        )
        assert line, f"{doc}: the BLOCKED_MAGIC anchor was not found"
        named = set(re.findall(r"(\w+\.py)`", line.split("enforced in", 1)[1]))
        assert named == uploads, f"{doc} names {sorted(named)}; uploads go to {sorted(uploads)}"


# How the docs used to say the format is taken from the content.
_FORMAT_FROM_CONTENT = re.compile(
    r"determined from (?:the )?(?:bytes|content)|MIME type from content", re.I
)


def test_docs_say_the_extension_picks_the_converter(client, auth_headers, sample_jpg):
    """The file extension picks the converter; neither the bytes nor the
    Content-Type the client sends do. The security overview said the format "is
    determined from bytes"."""
    jpg = sample_jpg.read_bytes()
    r = _upload(
        client,
        auth_headers,
        "/api/v1/convert",
        jpg,
        content_type="application/pdf",
        target_format="png",
    )
    assert r.status_code == 200
    # A real JPEG under an unknown extension: the refusal names the extension.
    r = _upload(client, auth_headers, "/api/v1/convert", jpg, name="a.xyz", target_format="png")
    assert (r.status_code, r.json()["detail"]) == (
        422,
        "Conversion from 'xyz' to 'png' is not supported.",
    )
    for doc in ("security-overview.md", "vendor-security-questionnaire.md", "dpa-tom-annex.md"):
        assert "chosen from the file extension, not detected from content" in _flat(doc), doc
    claims = [
        f"{doc.name}: {match.group(0)!r}"
        for doc in sorted(DOCS.glob("*.md"))
        for match in _FORMAT_FROM_CONTENT.finditer(
            " ".join(doc.read_text(encoding="utf-8").split())
        )
    ]
    assert not claims, f"docs say the format is taken from the content: {claims}"


def test_concurrency_cap_is_described_per_account_or_ip(client, monkeypatch):
    """The per-actor cap counts per account, or per IP address for a request
    without one — never per API key. The 429 and the pricing page said "key"."""
    request = MagicMock()
    request.client.host = "203.0.113.7"
    assert actor_id(request, MagicMock(id=42), "pro") == "user:42"  # whichever key or token
    assert actor_id(request, None, "anonymous") == "ip:203.0.113.7"
    assert actor_id(request, None, "pro").startswith("ip:203.0.113.7")  # a key-file key
    detail = ConcurrencyExhausted(scope="per_actor", retry_after_seconds=1).detail
    assert "key" not in detail.lower()
    assert "account" in detail and "IP address" in detail
    monkeypatch.setattr(settings, "pricing_page_enabled", True)
    for locale, cap in (
        ("en", "per account (per IP address without an account)"),
        ("de", "pro Konto (ohne Konto: pro IP-Adresse)"),
    ):
        r = client.get(f"/{locale}/pricing")
        assert r.status_code == 200, locale
        page = " ".join(r.text.split())
        assert cap in page, f"/{locale}/pricing: the concurrency-cap sentence was not found"
        assert "per-key" not in page and "Pro-Key" not in page, locale


# ── Authentication ───────────────────────────────────────────────────────────

# How the docs used to say that a file route needs an API key: the per-route
# "**Authentication**: Required" line, or a sentence making X-API-Key required.
_KEY_REQUIRED = re.compile(
    r"\*\*Authentication\*\*: Required"
    r"|requires? (?:the |an? )?`?X-API-Key"
    r"|X-API-Key`? header\)? (?:is )?required",
    re.IGNORECASE,
)


def test_docs_do_not_claim_the_file_routes_need_a_key(client, sample_jpg):
    """A file route runs a request without credentials on the anonymous tier;
    only a key that is sent has to be valid. The API reference said "Required"
    on every file route, and the /docs page said all endpoints require the key."""
    files = {"file": ("a.jpg", sample_jpg.read_bytes(), "image/jpeg")}
    data = {"target_format": "png"}
    assert client.post("/api/v1/convert", files=files, data=data).status_code == 200
    r = client.post("/api/v1/convert", headers={"X-API-Key": "not-a-key"}, files=files, data=data)
    assert r.status_code == 401
    assert not _KEY_REQUIRED.search(" ".join(app.description.split())), (
        "the /docs text calls the key required"
    )
    claims = [
        f"{doc.name}: {match.group(0)!r}"
        for doc in sorted(DOCS.glob("*.md"))
        for match in _KEY_REQUIRED.finditer(" ".join(doc.read_text(encoding="utf-8").split()))
    ]
    assert not claims, f"docs say the file routes need an API key: {claims}"


# ── pillow-heif: licence and libheif ─────────────────────────────────────────


def test_licence_docs_describe_the_installed_pillow_heif_wheel():
    """pillow-heif's metadata declares BSD-3-Clause, and that is all pip-licenses
    and the release SBOM report; the GPLv2 x265 its binary wheel bundles is
    stated only in the wheel's LICENSES_bundled.txt. The docs said the metadata
    declared GPLv2 and that a scan would flag it — true up to pillow-heif 1.5.0,
    whose GPLv2 classifier 1.6.0 removed. Both facts are read back from the
    installed wheel, so an upstream change fails here instead of in a licence
    review."""
    try:
        dist = importlib.metadata.distribution("pillow-heif")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("pillow-heif not installed")
    declared = dist.metadata.get("License-Expression") or dist.metadata.get("License")
    classifiers = [
        c for c in dist.metadata.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    assert (declared, classifiers) == ("BSD-3-Clause", []), (declared, classifiers)
    bundled = next((f for f in dist.files or [] if f.name == "LICENSES_bundled.txt"), None)
    assert bundled is not None, "the pillow-heif wheel no longer ships LICENSES_bundled.txt"
    notice = bundled.read_text(encoding="utf-8")
    assert "binary wheels: GPLv2" in notice
    assert re.search(r"^Name: x265\nLicense: GPLv2$", notice, re.MULTILINE), notice

    heading = "### `pillow-heif` — BSD-3-Clause metadata, GPLv2 binary wheel"
    section = " ".join(_section("third-party-licenses.md", heading).split())
    assert f"both report pillow-heif as **{declared}** and nothing else" in section
    assert "`x265` (GPL-2.0-or-later, HEVC *encode*)" in section
    assert "`LICENSES_bundled.txt`" in section
    rows = _first_table(_section("tech-stack-rationale.md", "## License Map"))
    licence = next((row["License"] for row in rows if row["Library"] == "pillow-heif"), None)
    assert licence is not None, "tech-stack-rationale.md: the pillow-heif row was not found"
    assert licence.startswith(f"{declared} (metadata)") and "`x265`" in licence, licence


_LIBHEIF_MINIMUM = re.compile(r"libheif (\d+\.\d+\.\d+) or newer")


def _prose(path: Path) -> str:
    """``path`` as one line of words, without Markdown blockquote markers or
    Dockerfile comment markers, so a sentence wrapped over several lines reads
    as it renders."""
    marker = r"^\s*#\s?" if path.name == "Dockerfile" else r"^\s*>\s?"
    lines = [re.sub(marker, "", line) for line in path.read_text(encoding="utf-8").splitlines()]
    return " ".join(" ".join(lines).split())


def test_docs_quote_the_libheif_minimum_of_the_locked_pillow_heif():
    """Built from source, pillow-heif needs a recent libheif — 1.23.1 from 1.5.0
    on, 1.23.4 from 1.8.0 on; its C source stops with an ``#error`` below it. The
    docs sent Linux users to their distribution's ``libheif-dev``, older than
    that on Debian 13 (1.19.8) until a security update. formats.md names the
    minimum with the pillow-heif version it belongs to. When requirements.lock
    moves pillow-heif, this fails until upstream's changelog has been checked
    for a new minimum and every doc quotes the same one."""
    lock = (DOCS.parent / "requirements.lock").read_text(encoding="utf-8")
    locked = re.search(r"^pillow-heif==(\S+)", lock, re.MULTILINE)
    assert locked, "requirements.lock: the pillow-heif pin was not found"
    anchor = re.search(
        r"`pillow-heif` (\d+\.\d+\.\d+), the version FileMorph pins, "
        rf"requires {_LIBHEIF_MINIMUM.pattern}",
        _prose(DOCS / "formats.md"),
    )
    assert anchor, "formats.md: the HEIC note no longer names the pinned pillow-heif"
    assert anchor.group(1) == locked.group(1), (
        f"formats.md gives the libheif minimum of pillow-heif {anchor.group(1)}, "
        f"requirements.lock pins {locked.group(1)}: check upstream's changelog for "
        "a new minimum, then update formats.md, installation.md, "
        "third-party-licenses.md and the Dockerfile comment, including what they "
        "say about Debian's libheif"
    )

    quoted: dict[str, list[str]] = {}
    for path in (*sorted(DOCS.glob("*.md")), DOCS.parent / "README.md", DOCS.parent / "Dockerfile"):
        for minimum in _LIBHEIF_MINIMUM.findall(_prose(path)):
            quoted.setdefault(minimum, []).append(path.name)
    assert set(quoted) == {anchor.group(2)}, f"the docs quote different minimums: {quoted}"
