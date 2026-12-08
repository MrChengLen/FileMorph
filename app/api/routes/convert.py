# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse, Response

from app.api.deps import caller_tier, require_api_key
from app.api.routes.auth import get_optional_user
from app.converters._ffmpeg import media_time_limit
from app.converters.base import (
    InvalidInputError,
    OutputTooLargeError,
    UnsupportedConversionError,
)
from app.converters.registry import _ensure_loaded, get_converter
from app.core.audit import record_event as audit_record
from app.core.batch import (
    BATCH_ZIP_NAME,
    BatchFileError,
    BatchFileResult,
    batch_error_response,
    batch_summary_headers,
    build_batch_zip,
)
from app.core.concurrency import acquire_slot
from app.core.data_classification import DEFAULT_CLASSIFICATION as DATA_CLASSIFICATION_DEFAULT
from app.core.errors import CodedHTTPException
from app.core.image_hardening import DECOMPRESSION_BOMB
from app.core.metrics import increment as metric_increment
from app.core.observability import record_conversion
from app.core.processing import BLOCKED_MAGIC, actor_id, sha256_file
from app.core.quotas import (
    _MB,
    file_too_large_message,
    get_quota,
    higher_cap_hint,
    larger_batches_hint,
)
from app.core.rate_limit import limiter
from app.core.responses import TempDirFileResponse
from app.core.usage import enforce_monthly_quota, record_usage
from app.core.utils import content_disposition, safe_download_name
from app.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter()

# Trigger converter registration on module load
_ensure_loaded()

# Target formats whose token is not a file extension. PDF/A is a PDF profile
# (ISO 19005) that OSes only open as ``.pdf``; the ``_pdfa`` stem suffix follows
# the ``_compressed`` / ``_pages`` convention for outputs that share their
# source's extension. app/static/js/app.js mirrors this map for its fallback
# download name.
_DOWNLOAD_SUFFIX: dict[str, str] = {"pdfa": "_pdfa.pdf"}

# Upper bound for a /convert/batch target token. Registered tokens have at most
# 4 characters; a test in tests/test_convert_batch.py keeps every one within it.
_MAX_TARGET_LEN = 16


def _download_name(original_stem: str, tgt_ext: str) -> str:
    return safe_download_name(original_stem, _DOWNLOAD_SUFFIX.get(tgt_ext, f".{tgt_ext}"))


def _output_too_large(output_size: int | None, cap: int) -> str:
    """The start of the output-cap message. ``None``: the converter stopped
    writing at the cap, so the full size is unknown."""
    cap_mb = cap // _MB
    if output_size is None:
        return f"Output too large (over the {cap_mb} MB cap)."
    return f"Output too large ({output_size // _MB} MB > {cap_mb} MB cap)."


# Table targets: only the table conversions write them, and a table splits.
_TABLE_TARGETS = ("csv", "json")


@router.post("/convert", tags=["Convert"], dependencies=[Depends(require_api_key)])
@limiter.limit("10/minute")
async def convert_file(
    request: Request,
    file: UploadFile,
    target_format: str = Form(..., description="Target format, e.g. 'jpg', 'pdf', 'mp3'"),
    quality: int = Form(85, ge=1, le=100, description="Quality 1-100 (where applicable)"),
    user: User | None = Depends(get_optional_user),
) -> Response:
    tier = caller_tier(request, user)
    async with acquire_slot(actor_id=actor_id(request, user, tier), tier=tier):
        with media_time_limit():
            return await _do_convert(request, file, target_format, quality, user, tier)


async def _do_convert(
    request: Request,
    file: UploadFile,
    target_format: str,
    quality: int,
    user: User | None,
    tier: str,
) -> Response:
    src_ext = Path(file.filename or "").suffix.lstrip(".").lower()
    tgt_ext = target_format.strip().lower().lstrip(".")

    if not src_ext:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot determine source format from filename.",
            headers={"X-FileMorph-Error-Code": "unsupported_format"},
        )

    try:
        converter = get_converter(src_ext, tgt_ext)
    except UnsupportedConversionError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(e),
            headers={"X-FileMorph-Error-Code": "unsupported_format"},
        )

    # Tier-based file size enforcement (per-tier limits: app/core/quotas.py).
    # ``tier`` is passed in from the wrapper that already acquired the
    # NEU-D.1 concurrency slot — keep it identical to the slot's tier
    # so cap-enforcement and capacity-accounting agree on who the
    # caller is.
    quota = get_quota(tier)
    if file.size is not None and file.size > quota.max_file_size_bytes:
        detail = file_too_large_message(tier, quota.max_file_size_bytes)
        # Structured code in a response header lets the UI distinguish
        # "your upload was too big" (this site) from
        # "the rendered output exceeded the cap" (further down, after
        # conversion completed). Both currently return 413; without the
        # disambiguator the client cannot tell whether to apologise for
        # the user's input or to suggest a more efficient target format.
        raise CodedHTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            detail,
            code="input_too_large",
            values={"max_size_mb": quota.max_file_size_bytes // _MB},
        )

    # PR-M: monthly API-call quota gate. Anonymous + Enterprise tiers
    # are exempt; everyone else runs against the limit defined in
    # app/core/quotas.py. Raises HTTPException(429) with Retry-After
    # set to the next month boundary when the limit is reached.
    await enforce_monthly_quota(user)

    # GDPR: keep original stem only for Content-Disposition, never as a filesystem path
    original_stem = Path(file.filename or "").stem

    # A-1 + GDPR: UUID temp names — no PII on disk, no path traversal
    _t0 = time.monotonic()
    tmp_dir = tempfile.mkdtemp(prefix="fm_")
    try:
        temp_stem = uuid.uuid4().hex
        input_path = Path(tmp_dir) / f"{temp_stem}.{src_ext}"
        output_path = Path(tmp_dir) / f"{temp_stem}.{tgt_ext}"

        with input_path.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        # The framework's own copy (on disk above 1 MB) goes now, not after the
        # response.
        await file.close()
        input_size_bytes = input_path.stat().st_size

        # A-1: Magic-byte validation
        with open(input_path, "rb") as f:
            header = f.read(16)
        if any(header.startswith(sig) for sig in BLOCKED_MAGIC):
            raise HTTPException(
                status_code=400,
                detail="File type not permitted.",
                headers={"X-FileMorph-Error-Code": "file_type_not_permitted"},
            )

        try:
            # Offload sync C-binding call (Pillow/FFmpeg/WeasyPrint/pypdf) to a
            # worker thread so the event-loop can serve parallel requests.
            await asyncio.to_thread(
                converter.run,
                input_path,
                output_path,
                quality=quality,
                max_output_bytes=quota.output_cap_bytes,
            )
        except HTTPException:
            raise
        except OutputTooLargeError:
            output_disk_size = None  # stopped writing at the cap: answered below
        except DECOMPRESSION_BOMB as exc:
            # P3-4: Pillow's DecompressionBombWarning is filtered to an error
            # at startup (see app/core/image_hardening.py); the Error class
            # fires above the 2× ceiling. Both land here. Return 400
            # with a structured error code so the UI can render a distinct
            # "image too large to decode safely" message rather than the
            # generic "Conversion failed".
            logger.warning("decompression bomb rejected: %s -> %s (%s)", src_ext, tgt_ext, exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Image dimensions exceed safety limits — decoding would "
                    "use excessive memory. Reduce the image size and retry."
                ),
                headers={"X-FileMorph-Error-Code": "decompression_bomb"},
            )
        except InvalidInputError as exc:
            # The converter named a problem the user can fix (e.g. a text file
            # that isn't UTF-8). Its message is caller-safe; a 400 tells the
            # user what to change, where the generic 500 was a dead end. Its
            # code goes along (an encrypted PDF the code it has on the PDF
            # routes, a video too long for a GIF its own), and the numbers its
            # message names into the body: the page words it in its language.
            code = getattr(exc, "error_code", "invalid_input")
            logger.info(
                "invalid input rejected: %s -> %s (%s)",
                src_ext,
                tgt_ext,
                exc,
                extra={"operation": "convert", "reason": code},
            )
            raise CodedHTTPException(
                status.HTTP_400_BAD_REQUEST, str(exc), code=code, values=exc.values
            )
        except Exception:
            # A-3: log the failure server-side (type and traceback; the text only
            # with APP_DEBUG — it can quote the upload), generic message to client
            logger.exception("Conversion error: %s -> %s", src_ext, tgt_ext)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Conversion failed. Verify your file is valid and the format is supported.",
                headers={"X-FileMorph-Error-Code": "convert_failed"},
            )
        else:
            output_disk_size = output_path.stat().st_size

        # Only the result is needed to answer; the upload goes now. PDF → PDF
        # writes its result over the upload, so there the one file stays.
        if input_path != output_path:
            input_path.unlink(missing_ok=True)

        # S1-B: Output-cap check — reject before loading into memory. Guards
        # against bandwidth amplification (JPG→PNG ~5-10×, MP3→WAV ~11×).
        if output_disk_size is None or output_disk_size > quota.output_cap_bytes:
            # A converter can name its own way to a smaller output (video → GIF:
            # a shorter clip).
            if tgt_ext in _TABLE_TARGETS:
                tip = "Split the table into smaller files and convert them one by one"
            else:
                tip = getattr(converter, "output_cap_tip", None) or (
                    "Try a more efficient target (WebP/AVIF for images, FLAC for audio)"
                )
            hint = f"{tip}. {higher_cap_hint(tier)}"
            # S4-foundation: record the rejection so dashboards can count
            # cap-hits per tier / format-pair. Success log alone would miss
            # this outcome entirely.
            logger.info(
                "conversion rejected",
                extra={
                    "operation": "convert",
                    "reason": "output_cap",
                    "tier": tier,
                    "src_format": src_ext,
                    "tgt_format": tgt_ext,
                    "input_size_bytes": input_size_bytes,
                    "output_size_bytes": output_disk_size,
                    "cap_bytes": quota.output_cap_bytes,
                    "duration_ms": round((time.monotonic() - _t0) * 1000),
                    "success": False,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"{_output_too_large(output_disk_size, quota.output_cap_bytes)} {hint}",
                headers={"X-FileMorph-Error-Code": "output_cap_exceeded"},
            )

        # S3: stream the output from disk instead of buffering into RAM. The
        # response removes the temp dir once it ends, sent in full or cut off
        # (TempDirFileResponse). On any error path below (or above, before this
        # block), the except handler cleans up sync.
        download_name = _download_name(original_stem, tgt_ext)
        output_size_bytes = output_disk_size

        # NEU-B.2: integrity hash for downstream auditors / eDiscovery /
        # GoBD-archival workflows. Cheap to compute (single pass over the
        # already-on-disk output, bounded by the quota cap), and gives the
        # caller a tamper-detection anchor without us having to keep the
        # file or sign it. Read in chunks so large outputs don't double
        # the memory footprint.
        output_hash = await asyncio.to_thread(sha256_file, output_path)
        amplification_ratio = (
            round(output_size_bytes / input_size_bytes, 3) if input_size_bytes > 0 else None
        )
        logger.info(
            "conversion complete",
            extra={
                "operation": "convert",
                "tier": tier,
                "src_format": src_ext,
                "tgt_format": tgt_ext,
                "input_size_bytes": input_size_bytes,
                "output_size_bytes": output_size_bytes,
                "file_size_bytes": output_size_bytes,  # legacy key kept for existing dashboards
                "amplification_ratio": amplification_ratio,
                "duration_ms": round((time.monotonic() - _t0) * 1000),
                "success": True,
            },
        )
        # S10-lite: per-format-pair counter for the cockpit. metric_increment
        # is fire-and-forget — no try/except needed (it swallows internally).
        # It opens its own session so a metrics failure can't corrupt the
        # request's transaction (and there is none here, but the principle
        # is what keeps batch + auth integrations safe).
        await metric_increment(f"convert.{src_ext}-to-{tgt_ext}")
        # Prometheus mirror of the same per-format-pair signal, scrape-friendly.
        record_conversion("convert", src_ext, tgt_ext, "success")
        # NEU-B.1: tamper-evident audit trail. Same fire-and-forget shape as
        # the metric write; Compliance Edition flips ``audit_fail_closed``
        # so this raises and the request fails closed instead. The payload
        # carries no file content — only metadata sufficient for an
        # ISO/IEC 27001:2022 A.8.15 retrospective review.
        await audit_record(
            "convert.success",
            actor_user_id=user.id if user is not None else None,
            payload={
                "src": src_ext,
                "tgt": tgt_ext,
                "input_bytes": input_size_bytes,
                "output_bytes": output_size_bytes,
                "output_sha256": output_hash,
                "tier": tier,
                "data_classification": getattr(
                    request.state, "data_classification", DATA_CLASSIFICATION_DEFAULT
                ),
            },
        )
        # PR-M: record one row toward the monthly-quota counter. Anonymous
        # callers (no user_id) are skipped — there is no caller identity
        # to attribute the row to. Fire-and-forget; a failed insert logs
        # at WARNING but never breaks the request.
        await record_usage(
            user_id=user.id if user is not None else None,
            api_key_id=None,
            endpoint="convert",
            file_size_bytes=input_size_bytes,
            duration_ms=round((time.monotonic() - _t0) * 1000),
        )
    except HTTPException as exc:
        # Clean up first: with AUDIT_FAIL_CLOSED the audit write below can
        # raise, and nothing after it would run.
        shutil.rmtree(tmp_dir, ignore_errors=True)
        # Track conversion failures separately from infrastructure errors
        # so the cockpit can show a meaningful failure-rate. We swallow the
        # metric write itself — the user-visible exception still propagates.
        await metric_increment("failures.convert")
        record_conversion("convert", src_ext, tgt_ext, "failure")
        await audit_record(
            "convert.failure",
            actor_user_id=user.id if user is not None else None,
            payload={
                "src": src_ext,
                "tgt": tgt_ext,
                "status_code": exc.status_code,
                "data_classification": getattr(
                    request.state, "data_classification", DATA_CLASSIFICATION_DEFAULT
                ),
            },
        )
        raise
    except BaseException:
        # The response takes over the temp dir only once it is returned; clean
        # up synchronously on any failure before that (cancellation, unexpected
        # error). HTTPException is handled above so we can also count the failure.
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    response_headers = {"X-Output-SHA256": output_hash}
    # Converters that need to flag fidelity-relevant decisions (e.g. the
    # DOCX→PDF complexity router falling back from LibreOffice to mammoth
    # when soffice is absent) write a list of label tokens to
    # ``converter.warnings``. We surface them on a structured response
    # header so the client UI can render an out-of-PDF notice — the
    # in-document yellow banner is reserved for anonymous-tier callers.
    converter_warnings = getattr(converter, "warnings", None)
    if converter_warnings:
        # Tokens are comma-joined; each is ``key=value`` (see the
        # _COMPLEXITY_FEATURE_TO_LABEL map in app/converters/document.py).
        response_headers["X-FileMorph-Warnings"] = ",".join(converter_warnings)
    return TempDirFileResponse(
        output_path,
        tmp_dir=tmp_dir,
        media_type="application/octet-stream",
        filename=download_name,
        headers=response_headers,
    )


@router.post("/convert/batch", tags=["Convert"], dependencies=[Depends(require_api_key)])
@limiter.limit("3/minute")
async def convert_batch(
    request: Request,
    files: list[UploadFile] = File(..., description="Files to convert (multi-upload)"),
    target_formats: list[str] = Form(
        ...,
        description="Target format per uploaded file, same order and length as `files`.",
    ),
    quality: int = Form(85, ge=1, le=100),
    user: User | None = Depends(get_optional_user),
) -> Response:
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files uploaded.")

    tier = caller_tier(request, user)
    # NEU-D.1: a batch counts as one concurrency slot — the per-file
    # work is sequential inside the route, so a 25-file batch holds
    # the slot for 25× the per-file cost. Per-file accounting would
    # double-charge against the per-actor cap and starve real second
    # requests. The slot lives long enough that the global cap
    # serialises bursts of large batches across users. Its audio and
    # video files share one time limit (media_time_limit).
    async with acquire_slot(actor_id=actor_id(request, user, tier), tier=tier):
        with media_time_limit():
            return await _do_convert_batch(request, files, target_formats, quality, user, tier)


async def _do_convert_batch(
    request: Request,
    files: list[UploadFile],
    target_formats: list[str],
    quality: int,
    user: User | None,
    tier: str,
) -> Response:
    quota = get_quota(tier)
    if len(files) > quota.max_files_per_batch:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Batch size {len(files)} exceeds tier limit of {quota.max_files_per_batch}. "
                f"{larger_batches_hint(tier)}"
            ),
            headers={"X-FileMorph-Error-Code": "batch_too_large"},
        )

    # Mixed-format batches send one target per input file. The Web UI renders
    # a per-row dropdown; CLI callers pass repeated `target_formats` form keys
    # (e.g. `-F target_formats=pdf -F target_formats=pdf`). Mismatched length
    # is a client bug — reject before we touch disk.
    if len(target_formats) != len(files):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"target_formats has {len(target_formats)} entries but {len(files)} files "
                "were uploaded. One target per file is required."
            ),
        )

    # A target longer than _MAX_TARGET_LEN is a client error, like the length
    # mismatch above, so the whole batch is refused before any file is processed.
    if any(len(t.strip()) > _MAX_TARGET_LEN for t in target_formats):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unknown target format. GET /api/v1/formats lists the supported ones.",
        )

    # PR-M: monthly quota gate. One batch counts as one API call (matches the
    # pricing-page wording). Same gate is also at the top of single /convert.
    await enforce_monthly_quota(user)

    _t0 = time.monotonic()
    results: list[BatchFileResult] = []
    # Aggregate per-key counts for the post-loop metrics flush. One UPSERT
    # per unique key (typically 1-3) instead of N round-trips for an N-file
    # batch — keeps a 100-file batch from hammering the metrics table.
    metric_counts: dict[str, int] = {}

    for upload, raw_target in zip(files, target_formats):
        tgt_ext = raw_target.strip().lower().lstrip(".")
        original_stem = Path(upload.filename or "").stem
        src_ext = Path(upload.filename or "").suffix.lstrip(".").lower()
        size_in = upload.size or 0
        out_name = _download_name(original_stem, tgt_ext)

        try:
            if not src_ext:
                raise BatchFileError(
                    "Cannot determine source format from filename.", code="unsupported_format"
                )
            if size_in > quota.max_file_size_bytes:
                raise BatchFileError(
                    file_too_large_message(tier, quota.max_file_size_bytes),
                    code="input_too_large",
                    values={"max_size_mb": quota.max_file_size_bytes // _MB},
                )
            converter = get_converter(src_ext, tgt_ext)

            tmp_dir = tempfile.mkdtemp(prefix="fm_")
            try:
                temp_stem = uuid.uuid4().hex
                input_path = Path(tmp_dir) / f"{temp_stem}.{src_ext}"
                output_path = Path(tmp_dir) / f"{temp_stem}.{tgt_ext}"

                with input_path.open("wb") as f:
                    shutil.copyfileobj(upload.file, f)
                await upload.close()  # the framework's own copy goes now

                with open(input_path, "rb") as f:
                    header = f.read(16)
                if any(header.startswith(sig) for sig in BLOCKED_MAGIC):
                    raise BatchFileError("File type not permitted.", code="file_type_not_permitted")

                try:
                    await asyncio.to_thread(
                        converter.run,
                        input_path,
                        output_path,
                        quality=quality,
                        max_output_bytes=quota.output_cap_bytes,
                    )
                except OutputTooLargeError:
                    output_disk_size = None  # stopped writing at the cap
                else:
                    output_disk_size = output_path.stat().st_size

                # S1-B: Output-cap check — reject before loading into memory.
                if output_disk_size is None or output_disk_size > quota.output_cap_bytes:
                    if tgt_ext in _TABLE_TARGETS:
                        tip = "Split the table"
                    else:
                        tip = getattr(converter, "output_cap_tip", None) or "Try WebP/AVIF"
                    raise BatchFileError(
                        f"{_output_too_large(output_disk_size, quota.output_cap_bytes)} "
                        f"{tip}. {higher_cap_hint(tier)}",
                        code="output_cap_exceeded",
                    )

                content = output_path.read_bytes()
                # The one converter note the page words per file in a batch: a
                # multi-page TIFF as a picture format kept its first page.
                notes = [
                    w for w in getattr(converter, "warnings", None) or [] if w == "pages=first"
                ]
                results.append(
                    BatchFileResult(
                        name=out_name,
                        status="ok",
                        size_in=size_in,
                        size_out=len(content),
                        content=content,
                        notes=notes,
                    )
                )
                key = f"convert.{src_ext}-to-{tgt_ext}"
                metric_counts[key] = metric_counts.get(key, 0) + 1
                record_conversion("convert_batch", src_ext, tgt_ext, "success")
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        except UnsupportedConversionError as e:
            results.append(
                BatchFileResult(
                    name=out_name,
                    status="error",
                    size_in=size_in,
                    error_message=str(e),
                    error_code="unsupported_format",
                )
            )
            metric_counts["failures.convert"] = metric_counts.get("failures.convert", 0) + 1
            record_conversion("convert_batch", src_ext, tgt_ext, "failure")
        except (BatchFileError, InvalidInputError) as e:
            # Only messages written for the client: this route's own checks and
            # fixable input problems a converter named. Library ValueErrors
            # (UnicodeDecodeError, JSONDecodeError, some Pillow errors) carry
            # internals, so they take the generic branch below (CWE-209).
            results.append(
                BatchFileResult(
                    name=out_name,
                    status="error",
                    size_in=size_in,
                    error_message=str(e),
                    error_code=getattr(e, "error_code", "invalid_input"),
                    error_values=e.values,
                )
            )
            metric_counts["failures.convert"] = metric_counts.get("failures.convert", 0) + 1
            record_conversion("convert_batch", src_ext, tgt_ext, "failure")
        except Exception:
            logger.exception("Batch conversion error on one file")
            results.append(
                BatchFileResult(
                    name=out_name,
                    status="error",
                    size_in=size_in,
                    error_message="Conversion failed. Verify the file is valid.",
                    error_code="convert_failed",
                )
            )
            metric_counts["failures.convert"] = metric_counts.get("failures.convert", 0) + 1
            record_conversion("convert_batch", src_ext, tgt_ext, "failure")

    # Flush aggregated counters — one UPSERT per unique key, all on isolated
    # sessions so a metrics failure can't poison the response.
    for key, count in metric_counts.items():
        await metric_increment(key, by=count)

    duration_ms = round((time.monotonic() - _t0) * 1000)
    zip_bytes, summary = build_batch_zip(results, operation="convert", duration_ms=duration_ms)
    rejected_output_cap = sum(
        1 for r in results if r.status == "error" and "Output too large" in (r.error_message or "")
    )
    logger.info(
        "batch convert complete",
        extra={
            "operation": "convert_batch",
            "tier": tier,
            "rejected_output_cap": rejected_output_cap,
            **summary,
        },
    )

    if summary["succeeded"] == 0:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=batch_error_response(results, summary),
        )

    # PR-M: one row per HTTP call (not per-file inside the batch) — matches
    # the pricing-page wording "API calls per month". File-level counts go
    # into the metrics table for the cockpit.
    await record_usage(
        user_id=user.id if user is not None else None,
        api_key_id=None,
        endpoint="convert/batch",
        file_size_bytes=sum(r.size_in for r in results),
        duration_ms=duration_ms,
    )

    response_headers = {"Content-Disposition": content_disposition(BATCH_ZIP_NAME)}
    # P2-1: structured batch summary on the response so the UI can render
    # per-file results without parsing the ZIP. The manifest.json inside
    # the ZIP remains the source of truth for callers who want the full
    # detail; these headers cover the common interactive flow.
    response_headers.update(batch_summary_headers(results, summary))
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers=response_headers,
    )
