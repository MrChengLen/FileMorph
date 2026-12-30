# Architecture

This document is a one-page overview of how a FileMorph deployment is wired,
intended for procurement reviewers, security teams, and self-hosters who
need to know what runs where before approving a deployment. For the deeper
control-by-control description see
[`security-overview.md`](./security-overview.md); for data-flow specifics
see [`gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md).

## Component map

```mermaid
flowchart LR
    User([Browser / API client]) -->|HTTPS| Proxy[Reverse proxy<br/>Caddy / Cloudflare<br/>TLS termination, rate limit]
    Proxy -->|HTTP| App[FastAPI app<br/>uvicorn worker]

    subgraph App_Internal[FileMorph application]
        Mw[Middleware:<br/>CORS, GZip, locale,<br/>security headers,<br/>request-body limits,<br/>page views, metrics,<br/>data classification]
        Routes[API routes<br/>/convert, /compress, /pdf,<br/>/ai, /formats, /contact,<br/>/auth, /keys, /billing,<br/>/cockpit, /health]
        Conv[Converter registry<br/>plugin-based]
        Mw --> Routes --> Conv
    end

    App --> Mw
    Conv -->|Pillow / WeasyPrint /<br/>pikepdf / openpyxl| InMemory[(BytesIO<br/>+ UUID temp dir)]
    Conv -->|asyncio.to_thread| FFmpeg[ffmpeg, soffice, gs<br/>subprocesses]

    Routes -.->|optional, Cloud Edition| DB[(PostgreSQL<br/>users, api_keys,<br/>file_jobs, daily_metrics)]
    Routes -.->|optional, Cloud Edition| Stripe[Stripe API<br/>checkout + webhooks]
    Routes -.->|optional, any edition| SMTP[SMTP relay<br/>contact form,<br/>account email]

    InMemory -->|response stream| Proxy
    Proxy -->|HTTPS| User

    classDef ext fill:#1f2937,stroke:#6366f1,color:#e5e7eb
    classDef opt fill:#1f2937,stroke:#374151,color:#9ca3af,stroke-dasharray: 4 2
    class Stripe,SMTP,DB opt
    class Proxy,FFmpeg ext
```

## Request lifecycle

Every conversion or compression request follows the same path:

1. **TLS termination** at the reverse proxy (Caddy in self-hosted, Cloudflare
   plus Caddy in the SaaS deployment). The application itself never receives
   raw TCP.
2. **Middleware** (`app/main.py`):
   - **security headers** — sets `X-Content-Type-Options`,
     `X-Frame-Options`, a strict CSP in the profile the route picks
     (`app/core/csp.py`), whose `connect-src` is derived from the configured
     `API_BASE_URL` (`'none'` in the `local` profile), a `Referrer-Policy` of
     `strict-origin-when-cross-origin`, a `Permissions-Policy`, and HSTS on
     HTTPS;
   - CORS and GZip;
   - **request-body limits** (`app/core/request_limits.py`) —
     `MAX_UPLOAD_SIZE_MB` (default 100) per request on the file endpoints,
     1 MB on every other route, counted as the body arrives (a
     `Content-Length` above the limit is refused before anything is read);
     a form body declared in a charset other than UTF-8 gets `415`;
   - locale resolver (from the URL prefix, no cookie);
   - data classification — reads `X-Data-Classification` and echoes it on
     the response;
   - page-view counter, and request metrics (`app/core/observability.py`;
     only with `METRICS_ENABLED`, the default).
3. **Authentication**, as route dependencies — optional on the conversion
   routes: a request without credentials runs on the anonymous tier. An
   `X-API-Key` header, if sent, is checked by `require_api_key`
   (`app/api/deps.py`): it is accepted if it is in the `api_keys.json` file
   (keys made with `scripts/generate_api_key.py`; `validate_api_key()`, a
   SHA-256 + `hmac.compare_digest` constant-time check) or is an active key
   in the `api_keys` table (keys created in the dashboard, Cloud Edition;
   `find_active_api_key()`, a lookup by SHA-256 hash). Both live in
   `app/core/security.py`. Any other key gets `401`, and `429` once the IP
   has sent 30 rejected keys in a minute. Web-UI flows
   use JWT bearer tokens, issued after a sign-in with the password
   (`app/api/routes/auth.py`) or a passkey (`app/api/routes/passkeys.py`)
   and carried in the `Authorization: Bearer` header; the browser keeps
   them in `localStorage`, not a cookie — FileMorph sets **no cookies**
   (see § 6 of filemorph.io's privacy policy).
   `get_optional_user` (`app/api/routes/auth.py`) resolves a bearer token or
   a dashboard key to the account whose tier limits apply; a key from the
   key file runs on `API_KEYS_FILE_TIER` (default: anonymous), and
   `caller_tier()` in `app/api/deps.py` makes that choice.
4. **Rate limiting** via `slowapi`, checked after the dependencies — 10
   requests per minute per IP for the convert and compress endpoints (every
   limit: [`api-reference.md`](./api-reference.md#rate-limiting)); the
   limiter state is in-memory and resets on restart.
5. **Magic-byte check** before any conversion runs — uploads matching the
   PE, ELF, shell-script, or PHP prefixes are rejected with HTTP 400
   (`"File type not permitted."`; in a batch, only that file fails).
6. **Converter dispatch** through the plugin registry
   (`app/converters/registry.py`). Each plugin runs in `asyncio.to_thread`
   so that synchronous C bindings (Pillow saves, WeasyPrint, pikepdf) and
   the external programs — ffmpeg, LibreOffice (`soffice`, office image
   only) and Ghostscript (`gs`, PDF/A) — do not block the event loop. Each
   external program runs under a time limit: ffmpeg
   `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` (default 85 s for all of a request's
   audio and video work; video → GIF at most 85 s for all its steps
   together), LibreOffice `OFFICE_SUBPROCESS_TIMEOUT_SECONDS` (default
   60 s), Ghostscript 60 s. On Linux LibreOffice runs in a process group
   of its own, so its limit stops the worker (`soffice.bin`) along with
   the `soffice` launcher. On Linux ffmpeg and ffprobe start through
   `app/converters/_limited_exec.py`, capped at 3 GiB of address space and
   at the request's output cap per file written. Ghostscript starts the same
   way, capped at 2 GiB of address space, 1 GiB per file written and
   slightly more CPU time than its time limit, and is stopped once its
   temporary files, among them the unpacked PDFs of a PDF portfolio, take
   more than 2 GiB together or are more than 10,000. When it stops at one of
   these limits, as on any other Ghostscript failure, or leaves pages or
   images out of its result, PDF/A takes the markup-only path; only a
   portfolio that Ghostscript fails on gets a `400`, because that path would
   keep its cover alone. Before and after Ghostscript, PDF/A parses the PDF
   only in child processes
   (`app/converters/_isolated.py`, below): one checks that it opens,
   stopped after 10 s, and one writes the PDF/A markers, stopped after
   20 s, both on Linux capped at 3 GiB of address space and 1 GiB per file
   written — with Ghostscript's 60 s at most 90 s, under the 100 s a CDN
   like Cloudflare waits for an answer.
   PDF → TXT runs pypdf in a child Python process
   (`app/converters/_pdf_text.py`) for the same reason: it is stopped after
   30 s, and on Linux its address space is capped at 1 GiB, its CPU time
   at 35 s and the file it writes at 1 GiB. The table conversions
   (XLSX/CSV/JSON), DOCX → TXT, TXT → PDF, the Markdown step of Markdown
   conversions, the mammoth step of DOCX → PDF, PDF compression, page
   extraction, splitting and PDF → PDF run in a child process the same way
   (`app/converters/_isolated.py`): stopped after 90 s, on Linux capped at
   1 GiB of address space (the PDF ones: 3 GiB) and 2 GiB per file
   written (the PDF ones: 1 GiB), with their temporary files in the
   request's own temp folder. The Markdown and mammoth steps write their
   HTML, and DOCX → TXT its text, only up to a cap, which the app process
   checks again before it reads the result in: the request's output cap
   for Markdown → HTML and DOCX → TXT, and for the HTML WeasyPrint renders
   into a PDF, HTML over 10 MB is refused. An HTML file or a mail whose
   HTML is over 10 MB is refused before WeasyPrint gets it too.
7. **Output stream + temp cleanup.** Converted bytes are returned via a
   streaming response. The upload is deleted as soon as the result exists,
   together with the web framework's own copy of it (PDF → PDF writes its
   result over the upload). The request's UUID-named temp dir
   — the result and LibreOffice's scratch files — is removed when the
   response ends, sent in full or cut off (`app/core/responses.py`), or in
   the request's `finally` block when the conversion fails. Ghostscript's PDF/A
   run keeps its scratch files in an `fm_gs_*` dir of its own, removed after
   the run. A sweep on app start and every ten minutes deletes any `fm_*`
   temp dir older than ten minutes (a worker killed mid-request).

## What lives where

| Concern | Location |
|---|---|
| HTTP entry point | `app/main.py` |
| Middleware (data classification, page-view counter, security headers, locale, GZip, CORS, request-body limits) | `app/main.py`; request metrics in `app/core/observability.py`; request-body limits in `app/core/request_limits.py` |
| API routes | `app/api/routes/` |
| Auth (API-key check, JWT issue/verify, password hashing) | `app/api/deps.py`, `app/core/security.py`, `app/core/tokens.py`, `app/core/auth.py`, `app/api/routes/auth.py` |
| Passkeys (WebAuthn, Cloud Edition) | `app/core/passkeys.py`, `app/api/routes/passkeys.py`; in the browser `app/static/js/webauthn.js`, `login-passkey.js`, `dashboard-passkeys.js` |
| Converter plugins | `app/converters/` |
| ORM models (Cloud Edition) | `app/db/models.py` |
| Migrations | `alembic/versions/` |
| Configuration | `app/core/config.py` (env-var driven; `.env` for local dev) |

## Deployment shape

A typical deployment is a single FastAPI process behind a reverse proxy.
The container image is published to GHCR and bundles ffmpeg and the
converter dependencies; the proxy is the operator's choice (Caddy is the
documented default — see [`self-hosting.md`](./self-hosting.md)). In the
image, tini runs as PID 1 and starts the app: it passes the container's
signals on to it and reaps child processes that end after their parent.

PostgreSQL and Stripe belong to the Cloud Edition: the application
connects to PostgreSQL only when `DATABASE_URL` is set and to Stripe only
when `STRIPE_SECRET_KEY` is set, and a deployment without accounts
(Community Edition self-host) needs neither. The SMTP relay is optional on
every edition — it sends the contact form (`POST /api/v1/contact`) and,
with accounts, the account emails — and is used only when `SMTP_HOST` is
set. The dashed boxes in the
diagram above mark these optional attachments. ffmpeg is not one of them:
it is a local program, bundled in the container image, that audio and
video conversion need on every edition.

## Statelessness and horizontal scaling

The application keeps no per-request state on disk beyond the transient
temp directory described above. A horizontally scaled deployment is
possible today, with two caveats:

- The `slowapi` rate limiter uses in-memory storage, so each replica
  enforces its own quota. For a single-tenant compliance deployment this
  is usually adequate; multi-replica SaaS deployments should swap in a
  Redis backend.
- The `daily_metrics` counters use Postgres-side `ON CONFLICT` UPSERTs
  with a per-call session, so concurrent writers are race-free.

## See also

- [`self-hosting.md`](./self-hosting.md) — runtime configuration, env-vars,
  reverse-proxy examples.
- [`security-overview.md`](./security-overview.md) — control-by-control
  description plus the threat model.
- [`gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md) — data flow and
  retention semantics.
- [`sub-processors.md`](./sub-processors.md) — third-party services a
  deployment may touch.
