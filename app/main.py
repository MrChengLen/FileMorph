# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import ctypes
import glob
import logging
import re
import shutil
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import QueryParams
from starlette.middleware.gzip import GZipMiddleware

# Import-time hardening: flip Pillow's DecompressionBombWarning to a hard
# error before any route module pulls in a converter that calls
# Image.open(). See module docstring for the rationale.
import app.core.image_hardening  # noqa: F401  — side-effect import
from app.api.routes import ai, compress, contact, convert, formats, health, pages, seo
from app.api.routes import pdf_pages as pdf_pages_route
from app.api.routes import auth as auth_route
from app.api.routes import billing as billing_route
from app.api.routes import cockpit as cockpit_route
from app.api.routes import keys as keys_route
from app.api.routes import passkeys as passkeys_route
from app.compat import base_dir, setup_ffmpeg_path
from app.core import operator_pages
from app.core.assets import file_version, static_url, tailwind_css_filename
from app.core.audit import delete_expired_events
from app.core.config import jwt_secret_error, settings
from app.core.csp import CSP_PROFILES
from app.core.data_classification import (
    REQUEST_HEADER as _DATA_CLASSIFICATION_HEADER,
    RESPONSE_HEADER as _DATA_CLASSIFICATION_RESPONSE_HEADER,
    normalize_classification as _normalize_data_classification,
)
from app.core.email import smtp_configured
from app.core.errors import CodedHTTPException, coded_http_exception_handler
from app.core.engine import ENGINE_DIR, ENGINE_URL_PREFIX, EngineFiles, engine_tree_hash
from app.core.i18n import (
    SUPPORTED_LOCALES,
    base_path,
    load_catalogs,
    localized_context,
    localized_url,
    resolve_locale,
)
from app.core.jsonld import build_site_jsonld
from app.core.logging_config import configure_logging
from app.core.metrics import increment as metric_increment
from app.core.observability import setup_metrics
from app.core.passkeys import passkeys_offered
from app.core.rate_limit import limiter, rate_limit_exceeded
from app.core.request_limits import RequestLimitsMiddleware
from app.core.templates import templates
from app.converters.registry import _ensure_loaded
from app.db.base import AsyncSessionLocal, accounts_enabled, engine

# Make bundled ffmpeg available before anything else loads
setup_ffmpeg_path()

# A-9: Structured logging configured before first use
configure_logging(debug=settings.app_debug)

logger = logging.getLogger("filemorph.startup")

# Cloud Edition only (the engine exists when DATABASE_URL is set): logins are
# JWTs signed with JWT_SECRET, so a published or short secret lets anyone forge
# one. Checked on import rather than in ``lifespan`` so that no server option
# (uvicorn ``--lifespan off``) can skip it. Alembic doesn't import this module.
# Exit code 3 is uvicorn's STARTUP_FAILURE and gunicorn's WORKER_BOOT_ERROR: with
# several workers the whole server stops instead of restarting them forever.
if engine is not None:
    _jwt_secret_error = jwt_secret_error(settings.jwt_secret)
    if _jwt_secret_error:
        logger.critical(_jwt_secret_error)
        raise SystemExit(3)

# Linux: other processes of the app's user, the conversion children among
# them, can't read this process's environment or memory through /proc or
# attach to it, and it writes no core dump; a debugger that attaches to a
# running process (gdb, py-spy) needs root for it. Afterwards /proc/self
# belongs to root: this process can't write its own /proc files, such as
# oom_score_adj. A program the app starts is dumpable again after execve;
# the conversion children turn that off themselves
# (app/converters/_isolated.py). On import, like the JWT check; if the
# kernel refuses the setting, the app doesn't start.
if sys.platform == "linux":
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        logger.critical(
            "Refusing to start: the kernel refused PR_SET_DUMPABLE (errno %d).",
            ctypes.get_errno(),
        )
        raise SystemExit(3)

_SITE_JSONLD, _SITE_JSONLD_CSP_SOURCE = build_site_jsonld(settings.app_base_url)

# Templates singleton lives in ``app/core/templates.py`` so the pages
# router can import it without pulling main.py (avoids import cycle).
templates.env.globals["api_base_url"] = settings.api_base_url
templates.env.globals["app_base_url"] = settings.app_base_url
templates.env.globals["tailwind_css"] = tailwind_css_filename()
# Every other script and stylesheet: /static/<path>?v=<content version>.
templates.env.globals["static_url"] = static_url
templates.env.globals["site_jsonld"] = _SITE_JSONLD
# Surfaced into templates so the /security page can render the same contact
# alias that /.well-known/security.txt advertises — one source of truth, set
# via SECURITY_CONTACT_EMAIL env-var on each deployment.
templates.env.globals["security_contact_email"] = settings.security_contact_email
# Pricing visibility: self-hosters default to off; SaaS turns it on. Two
# flags so the plans can show while the paid ones are not bookable.
templates.env.globals["pricing_enabled"] = bool(settings.pricing_page_enabled)
templates.env.globals["stripe_enabled"] = bool(settings.stripe_secret_key)
# Account emails need SMTP: without it the dashboard offers no "send a new
# verification email" that could only fail. The function itself, called per
# render like accounts_enabled below, so the page and the resend route read
# the same setting.
templates.env.globals["email_enabled"] = smtp_configured
# Status page link (footer): empty for self-hosters, set per deployment.
templates.env.globals["status_page_url"] = settings.status_page_url
# The legal pages exist where the operator put their texts in
# OPERATOR_PAGES_DIR; called per render, like the route, so every link to a
# page goes with it.
templates.env.globals["operator_page_available"] = operator_pages.available
# Accounts: the function itself, called per render like the limit messages and
# the account-page routes, so one switch (app/db/base.py) decides all three.
# Without accounts (Community Edition) the navigation and the developer teaser
# link no sign-in or sign-up form.
templates.env.globals["accounts_enabled"] = accounts_enabled
# Passkeys: accounts alone are not enough, browsers make them only for a site
# with a domain name and https. Called per render, like accounts_enabled, with
# the host the page was opened at.
templates.env.globals["passkeys_offered"] = passkeys_offered
# AI/redaction visibility: commercial EE add-on, inert (and UI-less) unless enabled.
# Gates the /redact page, the footer/homepage/pricing/enterprise links, and the
# client-hydrated eligible-only nav link — so an inert build advertises nothing.
templates.env.globals["ai_operations_enabled"] = bool(settings.ai_operations_enabled)
# Eligible paid tiers — surfaced (non-secret) so auth.js can show the /redact nav
# link only to a logged-in user whose tier may use the feature.
templates.env.globals["ai_eligible_tiers"] = settings.ai_eligible_tiers_list

# i18n helpers exposed as Jinja globals so base.html can build the
# language-switcher links and hreflang tags without the route having to
# pre-compute them.
templates.env.globals["supported_locales"] = SUPPORTED_LOCALES
templates.env.globals["localized_url"] = localized_url
templates.env.globals["base_path"] = base_path


def _sweep_stale_temp_dirs(*, max_age_seconds: int) -> int:
    """Remove any ``fm_*`` temp dir older than ``max_age_seconds``.

    Returns the number of dirs swept — useful for tests and for the
    INFO log line at the end of each periodic run. Errors on individual
    dirs are logged at WARNING and do not stop the sweep; a permission
    glitch on one stale dir should not leave the rest behind.

    The request path always removes its own temp dir — in a ``finally``
    block when it fails, and as the response ends once one is returned
    (``TempDirFileResponse``) — so this sweep only catches crash-recovery
    cases. The startup pass covers process restarts; the periodic pass
    covers long-running processes that stay up across many incidents.
    """
    tmp_root = Path(tempfile.gettempdir())
    cutoff = time.time() - max_age_seconds
    swept = 0
    for stale_dir in glob.glob(str(tmp_root / "fm_*")):
        try:
            p = Path(stale_dir)
            if p.is_dir() and p.stat().st_mtime < cutoff:
                shutil.rmtree(p, ignore_errors=True)
                logger.info("Swept stale temp dir: %s", stale_dir)
                swept += 1
        except Exception:
            logger.warning("Failed to sweep stale temp dir: %s", stale_dir)
    return swept


async def _periodic_temp_sweep(
    *, interval_seconds: int, max_age_seconds: int, stop_event: asyncio.Event
) -> None:
    """Run :func:`_sweep_stale_temp_dirs` on a fixed cadence.

    Wakes up either when the interval elapses or when the lifespan
    asks the loop to stop (via ``stop_event.set()``). Any per-tick
    exception is caught and logged so a transient FS error doesn't
    kill the loop and quietly stop sweeping forever.
    """
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            pass
        if stop_event.is_set():
            return
        try:
            # Off the event loop: removing a leftover dir can take a while.
            await asyncio.to_thread(_sweep_stale_temp_dirs, max_age_seconds=max_age_seconds)
        except Exception:
            logger.exception("Periodic temp-dir sweep raised; continuing")


# Expired audit entries are deleted at start-up and then once a day.
_AUDIT_RETENTION_INTERVAL_SECONDS = 24 * 60 * 60


async def _periodic_audit_retention(*, interval_seconds: int, stop_event: asyncio.Event) -> None:
    """Run :func:`delete_expired_events` now and then every
    ``interval_seconds`` until ``stop_event`` is set. A failed run is
    logged and does not end the loop: the next run deletes what it left."""
    while not stop_event.is_set():
        try:
            await delete_expired_events()
        except Exception:
            logger.exception("Audit retention run raised; continuing")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(debug=settings.app_debug)
    _ensure_loaded()
    # The translation catalogues compile from locale/*/messages.po; doing it
    # here logs a broken one at start-up instead of on the first page.
    load_catalogs()
    operator_pages.log_status()

    # Set when the app shuts down; ends the background loops below.
    stop = asyncio.Event()
    retention_task: asyncio.Task | None = None
    if engine is not None:
        from app.db.base import Base
        import app.db.models  # noqa: F401 — register all ORM models

        # Only bootstrap schema directly for the in-memory test engine.
        # Postgres (prod) is managed by Alembic migrations (`alembic upgrade head`).
        is_memory_sqlite = engine.url.get_backend_name() == "sqlite" and (
            engine.url.database in (None, "", ":memory:")
        )
        if is_memory_sqlite:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            logger.info("In-memory SQLite schema created for test harness.")
        else:
            logger.info("Database engine configured; schema managed by Alembic.")
            # Only where the migrations manage the schema: the in-memory
            # test harness has neither the trigger nor old entries.
            retention_task = asyncio.create_task(
                _periodic_audit_retention(
                    interval_seconds=_AUDIT_RETENTION_INTERVAL_SECONDS, stop_event=stop
                ),
                name="audit-retention",
            )

    if shutil.which("ffmpeg") is None:
        logger.warning(
            "ffmpeg not found on PATH. Video and audio conversion/compression will not work."
        )
    elif shutil.which("ffprobe") is None:
        logger.warning("ffprobe not found on PATH. Video to GIF conversion will not work.")

    # A-8 / NEU-B.2: Sweep stale fm_ temp dirs on startup. Crash-recovery
    # only — the request path cleans its own dirs in a ``finally`` block.
    sweep_max_age = max(60, settings.temp_sweep_max_age_minutes * 60)
    _sweep_stale_temp_dirs(max_age_seconds=sweep_max_age)

    # NEU-B.2: keep sweeping while the process runs, so a long-lived
    # worker that survives many incidents does not accumulate orphans.
    sweep_task: asyncio.Task | None = None
    if settings.temp_sweep_interval_minutes > 0:
        interval = settings.temp_sweep_interval_minutes * 60
        sweep_task = asyncio.create_task(
            _periodic_temp_sweep(
                interval_seconds=interval,
                max_age_seconds=sweep_max_age,
                stop_event=stop,
            ),
            name="temp-sweep",
        )

    try:
        yield
    finally:
        stop.set()
        running = [task for task in (sweep_task, retention_task) if task is not None]
        if running:
            # One budget for both loops, well inside Docker's 10 s stop grace.
            _, late = await asyncio.wait(running, timeout=5)
            for task in late:
                task.cancel()


app = FastAPI(
    title="FileMorph",
    description=(
        "Convert and compress files between formats via REST API or Web UI.\n\n"
        "**Authentication**: optional on the file endpoints — without credentials a "
        "request runs on the anonymous tier. An `X-API-Key` that is sent must be valid "
        "(otherwise 401; 429 once an IP has sent 30 rejected keys in a minute). Keys "
        "come from the dashboard (Cloud Edition) or from "
        "`python scripts/generate_api_key.py` (self-hosted). The account endpoints take "
        "`Authorization: Bearer <token>` from `/api/v1/auth/login` or "
        "`/api/v1/auth/passkey-login`."
    ),
    version=settings.app_version,
    lifespan=lifespan,
    # The built-in /docs and /redoc load their UI from a CDN with an inline
    # start script, which the CSP blocks. /docs is served by the pages router
    # from vendored files instead; /redoc is not offered.
    docs_url=None,
    redoc_url=None,
)

# ── Middleware ────────────────────────────────────────────────────────────────

app.state.limiter = limiter
# slowapi's 429, counted per route and budget first (app/core/rate_limit.py).
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded)
# A refusal with the numbers its text names next to ``detail`` (app/core/errors.py).
app.add_exception_handler(CodedHTTPException, coded_http_exception_handler)

# Request-body limits (app/core/request_limits.py). Added first, so it is the
# innermost middleware: its 413/415 answers pass through CORS and the
# security headers like any route's response. Every middleware added after
# it runs outside it, so none of them may read the request body: that would
# read it before the limits apply.
app.add_middleware(RequestLimitsMiddleware)

# A-2: CORS fix — conditional credentials, restricted methods/headers.
# `expose_headers` is load-bearing for cross-origin downloads: browsers hide
# non-simple response headers from JS unless the server lists them. The Web
# UI reads `Content-Disposition` to derive the download filename; without
# this, the JS fallback kicks in and the saved file has no extension.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["GET", "POST"],
    allow_headers=["X-API-Key", "Content-Type", "Authorization"],
    expose_headers=[
        "Content-Disposition",
        "X-FileMorph-Achieved-Bytes",
        "X-FileMorph-Converged",
        "X-FileMorph-Recompressible-Images",
        "X-FileMorph-Batch-Failed",
        "X-FileMorph-Batch-Failure-Codes",
        "X-FileMorph-Batch-Failures",
        "X-FileMorph-Batch-Notes",
        "X-FileMorph-Batch-Succeeded",
        "X-FileMorph-Batch-Total",
        "X-FileMorph-Error-Code",
        "X-FileMorph-Error-Field",
        "X-FileMorph-Final-Quality",
        "X-FileMorph-Inserted-Pages",
        "X-FileMorph-Page-Count",
        "X-FileMorph-Warnings",
        "X-FileMorph-AI-Entities-Redacted",
        "X-FileMorph-AI-Credits-Cost",
        "X-FileMorph-AI-Credits-Remaining",
        "X-Output-SHA256",
        "X-Data-Classification",
    ],
)

# Compress text responses (HTML, JSON, CSS, JS). Binary file downloads are
# typically already compressed (JPEG/PNG/MP4) so the 1 KB floor avoids
# pointless re-compression overhead on tiny responses.
app.add_middleware(GZipMiddleware, minimum_size=1024)


# A-4: Security headers middleware
def _build_csp_header(api_base_url: str, profile: str = "default") -> str:
    """Build the CSP header string for one profile (app/core/csp.py).

    `connect-src` gates `fetch()` / XHR targets. When the S1.5 upload
    split is active (`API_BASE_URL` set), heavy-upload POSTs go
    cross-origin to the tunnel subdomain — the CSP must list that
    origin or the browser blocks the request before it even hits the
    network. Empty default keeps same-origin deployments with a tight
    `'self'`-only policy.

    Self-hosted Tailwind (see scripts/build-tailwind.sh) lets us drop
    the cdn.tailwindcss.com allowances and the inline-config SHA-256
    hash. `unsafe-inline` stays on style-src because Tailwind-generated
    utility classes still produce inline style for animations/accents.

    `hybrid` adds `blob:` images, for previews of files the browser
    holds (processed itself, or a converted result). `local` keeps them
    and refuses data connections (`connect-src 'none'`, no `API_BASE_URL`
    either), form posts, plugins and frames (a same-origin frame would
    bring its own, looser policy); `worker-src` and `manifest-src` are
    pinned to this origin.

    `script-src` stays `'self'` instead of `/static/` paths only. A path
    needs the origin spelled out (`'self'` takes none), and the app does
    not reliably know the origin the browser sees: `APP_BASE_URL` and the
    `Host` header both differ from it behind some proxies and port
    mappings, and every script would then be blocked.
    """
    connect_src = "'self'"
    if api_base_url:
        connect_src = f"'self' {api_base_url}"
    # Inline JSON-LD blocks need their SHA-256 source-hash on script-src.
    # The hash is derived from the same canonical bytes the template renders,
    # so editing app/core/jsonld.py auto-updates both sides.
    script_src = f"'self' {_SITE_JSONLD_CSP_SOURCE}"
    img_src = "'self' data:" if profile == "default" else "'self' data: blob:"
    local_only = ""
    if profile == "local":
        connect_src = "'none'"
        local_only = (
            "form-action 'none'; worker-src 'self'; manifest-src 'self'; "
            "object-src 'none'; frame-src 'none'; "
        )
    return (
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' 'unsafe-inline'; "
        f"img-src {img_src}; "
        f"connect-src {connect_src}; "
        f"{local_only}"
        "base-uri 'self'; "
        "frame-ancestors 'none';"
    )


_CSP_HEADERS = {
    profile: _build_csp_header(settings.api_base_url, profile) for profile in CSP_PROFILES
}


# Permissions-Policy disables browser features the app does not need.
# Listing them as empty allow-lists prevents a future XSS or 3rd-party
# inclusion from prompting the user for camera/mic/geolocation. The
# string is static so we build it once at import time.
_PERMISSIONS_POLICY = (
    "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()"
)


@app.middleware("http")
async def locale_resolver(request: Request, call_next):
    """Resolve the active locale and stash it on ``request.state``.

    No cookie is written. The URL is the single source of truth — see
    ``app/core/i18n.py`` module docstring for the rationale and the
    privacy-policy commitment ("FileMorph sets no cookies on its own
    domain", § 6 of filemorph.io's privacy policy).
    """
    request.state.locale = resolve_locale(request)
    return await call_next(request)


def _apply_security_headers(request: Request, response: Response) -> None:
    """Set the security headers, the route's CSP profile among them.

    The middleware below calls it for every response a route or an exception
    handler returns. A 500 is the exception: Starlette answers it from
    ServerErrorMiddleware, outside every middleware added here, so
    ``server_error_handler`` calls it itself. Otherwise an error on a page
    that chose the ``local`` profile would come back with no CSP at all.
    """
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # The route picks the profile (app/core/csp.py); engine files get "local".
    response.headers["Content-Security-Policy"] = _CSP_HEADERS[
        getattr(request.state, "csp_profile", "default")
    ]
    # HSTS is meaningful only over HTTPS — ``request.url.scheme`` reflects
    # the proxy-forwarded protocol when ``X-Forwarded-Proto`` is honoured
    # (Caddy / nginx do this by default). Setting it on plain HTTP would
    # be ignored by browsers and noisy in dev.
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Permissions-Policy"] = _PERMISSIONS_POLICY


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    _apply_security_headers(request, response)
    return response


# S10-lite: paths the page-view counter ignores. Static assets, the API
# surface, and the OpenAPI/docs UI shouldn't count as "someone visited the
# site" — only navigations to user-facing HTML pages do. ``/api/*`` is
# excluded so the convert/compress route counters (per-format-pair) aren't
# double-counted by the generic page-view counter.
_PAGE_VIEW_IGNORED_PREFIXES: tuple[str, ...] = (
    "/static/",
    "/api/",
    "/docs",
    "/openapi",
    "/robots.txt",
    "/sitemap",  # the index /sitemap.xml and the /sitemap-*.xml it lists
    "/favicon",
    "/apple-touch-icon",
)


@app.middleware("http")
async def page_view_counter(request: Request, call_next):
    """Count one page-view per successful GET to a user-facing HTML page.

    Runs *after* the response so we only count successes (status 200-399).
    ``metric_increment`` opens its own session; the middleware merely checks
    the toggle + path filter and never raises.
    """
    response = await call_next(request)
    if (
        AsyncSessionLocal is not None
        and settings.metrics_enabled
        and request.method == "GET"
        and 200 <= response.status_code < 400
        and not any(request.url.path.startswith(p) for p in _PAGE_VIEW_IGNORED_PREFIXES)
    ):
        await metric_increment("page_views")
    return response


# NEU-C.3: BSI-style data-classification taxonomy on the request boundary.
# Reads ``X-Data-Classification`` from the caller, validates against the
# fixed vocabulary in :mod:`app.core.data_classification`, stores the
# resolved value on ``request.state`` so convert/compress can include it
# in their audit-log payloads, and echoes it back on the response so the
# caller can verify what the server actually used (which differs from
# the input on invalid values).
@app.middleware("http")
async def data_classification(request: Request, call_next):
    raw = request.headers.get(_DATA_CLASSIFICATION_HEADER)
    classification, was_valid = _normalize_data_classification(raw)
    request.state.data_classification = classification
    if not was_valid:
        # Truncate the rejected value before logging so a 4 KiB header
        # bomb doesn't pollute the structured-log shipper. 64 chars is
        # plenty to identify a typo while bounding the log line.
        rejected = raw[:64] if isinstance(raw, str) else repr(raw)
        logger.warning(
            "data_classification: rejected X-Data-Classification=%r — falling back to %s",
            rejected,
            classification,
        )
    response = await call_next(request)
    response.headers[_DATA_CLASSIFICATION_RESPONSE_HEADER] = classification
    return response


# ── Custom error handlers (A-5) ───────────────────────────────────────────────


@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Endpoint not found."}, status_code=404)
    return templates.TemplateResponse(
        request, "404.html", context=localized_context(request), status_code=404
    )


@app.exception_handler(500)
async def server_error_handler(request: Request, exc):
    logger.exception("Unhandled server error")
    if request.url.path.startswith("/api/"):
        response = JSONResponse({"detail": "Internal server error."}, status_code=500)
    else:
        response = templates.TemplateResponse(
            request, "500.html", context=localized_context(request), status_code=500
        )
    # This handler runs outside the security-headers middleware (see
    # _apply_security_headers), so the 500 gets its headers here.
    _apply_security_headers(request, response)
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    # Pydantic 2 puts raw exception objects into ``ctx["error"]`` for
    # ValueError-based field validators; ``jsonable_encoder`` renders them
    # to strings so the JSONResponse can serialize the payload.
    return JSONResponse(
        {"detail": "Invalid request parameters.", "errors": jsonable_encoder(exc.errors())},
        status_code=422,
    )


# ── Static files & templates ──────────────────────────────────────────────────

# S1-B: Long-lived cache for content-hashed assets, short revalidate for the
# rest. Regex matches `.abc12345.` or `-abc12345.` — 8+ hex chars sandwiched
# between a separator and the extension dot, the convention emitted by
# esbuild/vite/rollup hash-suffix builds. Today that is the Tailwind bundle
# (`tailwind.<sha>.css`, scripts/build-tailwind.sh). Scripts and the other
# stylesheets keep their plain names; templates link them with their content
# version (`?v=`, static_url() in app/core/assets.py), and a request whose
# version matches the file takes the immutable branch as well; one naming
# another version is not cached at all. Everything else — no version, favicon
# and images — takes the 5-min branch.
_HASHED_ASSET = re.compile(r"[-.][a-f0-9]{8,}\.")


_ENGINE_DIR_REAL = ENGINE_DIR.resolve()


class CachingStaticFiles(StaticFiles):
    def lookup_path(self, path: str):
        full_path, stat_result = super().lookup_path(path)
        # app/static/engine/ belongs to its own mount below, which wants the
        # tree hash in the URL. Aliases must not reach the files here without
        # one: /static/js%2f..%2fengine/… (a browser sends %2f as it is) and,
        # on Windows, /static/ENGINE/… or /static/engine./….
        if full_path and Path(full_path).is_relative_to(_ENGINE_DIR_REAL):
            return "", None
        return full_path, stat_result

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            version = QueryParams(scope["query_string"]).get("v")
            # The version of the file lookup_path resolved and stat'ed, never of
            # the request's own spelling of its path (`..` detours, any length).
            matches = bool(version) and version == file_version(response.path, response.stat_result)
            if _HASHED_ASSET.search(path) or matches:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif version:
                # Not this file's version: asked for before a deploy finished, or
                # answered by an old replica. The body doesn't belong to the URL.
                response.headers["Cache-Control"] = "no-store"
            else:
                response.headers["Cache-Control"] = "public, max-age=300, must-revalidate"
        return response


# The local engine, only under its tree hash (app/core/engine.py). Mounted
# before /static, which would otherwise answer for the same paths.
app.mount(
    ENGINE_URL_PREFIX,
    EngineFiles(directory=ENGINE_DIR, tree_hash=engine_tree_hash()),
    name="engine",
)
app.mount(
    "/static",
    CachingStaticFiles(directory=str(base_dir() / "app" / "static")),
    name="static",
)


# ── API Routers ───────────────────────────────────────────────────────────────

app.include_router(seo.router)  # /robots.txt, the sitemaps, /llms.txt, icons at the root
app.include_router(health.router, prefix="/api/v1")
app.include_router(formats.router, prefix="/api/v1")
app.include_router(convert.router, prefix="/api/v1")
app.include_router(compress.router, prefix="/api/v1")
# PDF page-extract + split — same-origin structural ops (Morph > Convert).
app.include_router(pdf_pages_route.router, prefix="/api/v1")
# AI operations (Enterprise Edition). Router is always mounted but every
# endpoint is inert (503) unless AI_OPERATIONS_ENABLED is set; the commercial
# app/ee engine is imported lazily inside the handlers, so a default self-host
# build never loads it.
app.include_router(ai.router, prefix="/api/v1")
app.include_router(contact.router, prefix="/api/v1")  # POST /api/v1/contact
app.include_router(auth_route.router, prefix="/api/v1")
app.include_router(passkeys_route.router, prefix="/api/v1")
app.include_router(keys_route.router, prefix="/api/v1")
app.include_router(billing_route.router, prefix="/api/v1")
app.include_router(cockpit_route.router, prefix="/api/v1")


# ── Web UI ────────────────────────────────────────────────────────────────────
#
# The pages router defines all 15 user-facing HTML routes once. We mount
# it three times so the same handler serves the unprefixed path
# (``x-default`` for SEO, defaults to the operator's ``LANG_DEFAULT``)
# AND the explicit ``/de/...`` + ``/en/...`` prefixes. ``LocaleMiddleware``
# resolves the active locale from the path so the per-request translator
# in :func:`app.core.i18n.localized_context` picks the right catalogue.

app.include_router(pages.router)  # /, /pricing, /enterprise, ...
app.include_router(pages.router, prefix="/de")  # /de/, /de/pricing, ...
app.include_router(pages.router, prefix="/en")  # /en/, /en/pricing, ...
app.include_router(pages.docs_router)  # /docs only: no /de or /en copy


# ── Observability ───────────────────────────────────────────────────────────────
#
# Wired last (after all routes) so the instrumentator middleware sits
# outermost and measures full request time, and so /api/v1/metrics is
# registered cleanly. No-op when METRICS_ENABLED=false. See
# app/core/observability.py for the metric surface and cardinality cap.
setup_metrics(app)
