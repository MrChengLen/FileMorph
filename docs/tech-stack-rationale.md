# Tech-Stack Rationale

Why FileMorph picks the libraries it picks. This doc is for OSS
contributors and self-hosters who want to read or extend the code —
not a marketing pitch and not a tutorial. Each library gets three to
five lines: **what** it does in this project, **why** it was chosen,
and the closest **alternative** (with the trade-off). Version
ranges live in `requirements.txt` and the exact versions the image
installs in `requirements.lock`; those files are the source of truth
and change faster than this one.

If you are looking for **how to install** the stack, see
[`installation.md`](installation.md). For **how to deploy**, see
[`self-hosting.md`](self-hosting.md). For **which converter handles
which format**, see [`formats.md`](formats.md). The internals of the
plugin registry live in `app/converters/`.

## Reading Guide

Three constraints shape every choice on this page, and they are
worth stating up front so the rationales make sense:

1. **AGPLv3 license-compatibility.** FileMorph is published under
   AGPLv3 with a commercial-relicensing option. A dependency licensed
   under GPLv3-only is *not* compatible — it would force the project
   to drop the dual-license offering. MIT / BSD / Apache-2.0 / LGPL /
   AGPLv3 are all fine. This rules out a handful of otherwise
   attractive libraries; where that happens it is called out.
2. **Async-first.** The application is FastAPI on Uvicorn, which
   means the request handler runs inside an `asyncio` event loop. A
   synchronous library that does meaningful CPU work (image encoding,
   PDF rendering, FFmpeg invocation) cannot run in the handler
   directly — it has to be moved off the loop with
   `asyncio.to_thread(...)`. The libraries below are picked with this
   constraint in mind.
3. **Self-host-able on a single Hetzner box.** A self-hoster who
   pulls the repo, sets a few env-vars and runs Docker Compose
   should get a working install. Dependencies that demand a
   heavyweight side-car (Redis, Elasticsearch) are deferred to the
   "Future Considerations" section rather than baked into the
   default deploy.

If you spot a contradiction between this doc and the code, the code
wins — please open a PR to fix the doc.

---

## Core Web Framework

The HTTP-and-templating layer is intentionally boring. The interesting
part of FileMorph is what happens after the request arrives (the
converter pipeline); the routing layer just needs to deliver bytes
in and out, render a few admin templates, and validate inputs at the
boundary.

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **FastAPI** | HTTP routing, dependency injection, request/response models | Async-native, Pydantic-first, OpenAPI auto-generated. Lets the converter routes stay terse. | Flask (synchronous, no schema-first), Starlette (lower-level, no DI) |
| **Uvicorn[standard]** | ASGI server in front of FastAPI | The `[standard]` extras pull in `httptools` + `websockets` for the throughput path the FastAPI docs recommend. | Hypercorn (HTTP/2-capable), Daphne (Django-ASGI heritage) |
| **python-multipart** | Parses `multipart/form-data` uploads | FastAPI requires it for `File()` parameters. No direct import in the app code — pulled in transitively. | None practical; multipart is a wire-format, not a design choice. |
| **Jinja2** | Server-side HTML for `/`, `/pricing`, `/dashboard`, `/cockpit` | Deliberate: no React/Vue build pipeline, CSP-friendly, fast time-to-interactive. The few client-side interactions live in plain `app/static/js/*.js`. | Mako (faster, less ergonomic), Chevron (logic-less Mustache — too restrictive for our admin views) |

**Note on the no-SPA choice.** FileMorph's UI is a small set of forms
plus a converter widget. A bundler would dominate the maintenance
budget for a feature surface that doesn't need it. Adding React later
is a one-page swap if it ever pays off; ripping out a build pipeline
once it's in is harder.

---

## Validation & Settings

Pydantic shows up in two distinct roles: as the schema layer for
request and response bodies (where it's effectively the FastAPI
default), and as the configuration layer that reads environment
variables into a typed `Settings` object. Both are deliberate single
points of validation — the application code below the boundary
trusts the types it gets and does not re-validate.

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **Pydantic v2** | Request/response schemas, automatic 422 validation errors | The Rust-backed `pydantic-core` is roughly an order of magnitude faster than v1 and is the model layer FastAPI is built around. | marshmallow (older, less FastAPI integration), attrs (data-class only, no validation) |
| **pydantic-settings** | Loads `Settings(BaseSettings)` from `.env` + environment | Canonical settings live in `app/core/config.py`. Type-checked, single source of truth for env-vars. | dynaconf (more features but heavier), environs (thin wrapper around os.environ) |

The full Cloud-Edition env-var landscape (`DATABASE_URL`,
`JWT_SECRET`, `STRIPE_*`, `SMTP_*`, `PRICE_*`, `APP_BASE_URL`,
locale + sweep/quota knobs) lives in `app/core/config.py` and is
documented in `.env.example`.

A note on validation philosophy: FileMorph validates at the
*boundary* (where bytes arrive from outside) and trusts the types
internally. Adding redundant runtime checks inside trusted code is
discouraged — it's the kind of cargo-cult defensiveness that makes
codebases hard to read without making them safer.

---

## File Processing

The biggest dependency cluster — every converter is a thin
adapter over a battle-tested library. The plugin registry
(`app/converters/registry.py`) maps each `(source, target)` pair to
its converter class; a new format adds a `BaseConverter` subclass with
an `@register(("src", "tgt"))` decorator, plus one import line in
`_ensure_loaded()`, without touching the routes.

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **Pillow** | Image read/write/convert (JPG/PNG/WebP/AVIF and friends) | The de-facto Python image library. Wide format support, predictable memory profile, BSD-style license. | ImageMagick CLI (subprocess overhead, harder to sandbox), Wand (ImageMagick binding — heavier deploy) |
| **pillow-heif** | HEIC input (Apple Photos export) | Ships as a separate wheel rather than a Pillow-bundled plugin because of LGPL-vs-MIT licensing on the underlying `libheif`. Adding it as a plugin keeps the Pillow side license-clean. | pyheif (older, less maintained) |
| **pillow-avif-plugin** | AVIF read/write for Pillow | Importing it registers AVIF encode + decode with Pillow; the wheel bundles libavif, so no system package is needed. | Pillow's own AVIF plugin (recent Pillow wheels ship one) |
| **python-docx** | DOCX read/write | Microsoft OOXML reference implementation in Python. | python-pptx (PPTX-only, complementary), aspose-words (commercial) |
| **mammoth** | DOCX → HTML for the pure-Python DOCX → PDF path (then WeasyPrint) | Pure Python, runs in every image; the office image routes complex documents to LibreOffice instead (see [`formats.md`](./formats.md#notes-on-docx--pdf)). | LibreOffice headless alone (Word-grade, but ~280 MB larger image) |
| **pypdf** | PDF page extraction, split and text extraction (PDF → TXT) | Pure-Python, BSD-licensed, AGPLv3-compatible. Active fork of the PyPDF2 lineage. | PyPDF2 (deprecated upstream), pdfplumber (read-only, extraction-focused), PyMuPDF (faster but ~50 MB native binary) |
| **cryptography** | AES for pypdf | pypdf opens AES-encrypted PDFs only with it installed (`DependencyError` otherwise), e.g. an owner-password PDF, which FileMorph processes. Listed directly rather than as `pypdf[crypto]` so that Dependabot proposes its updates: the wheels bundle OpenSSL. | PyCryptodome (pypdf's other AES backend; pypdf tries cryptography first, and the image already shipped it) |
| **pikepdf** | PDF/A-2b output and PDF compression (recompressing embedded images) | Python binding to qpdf; the wheels bundle qpdf, so no system package is needed. Loaded lazily, only when a PDF/A or PDF-compress request needs it. | Ghostscript alone (an external program; the PDF/A path runs it first where installed, then pikepdf writes the PDF/A markup) |
| **reportlab** | PDF generation (TXT→PDF) | BSD-licensed Open Source Edition; the right tool when generating a PDF from scratch rather than transforming HTML. | WeasyPrint (HTML→PDF — different use-case, kept in parallel), fpdf2 (lighter, fewer features) |
| **WeasyPrint** | HTML/CSS → PDF | Used for any HTML-source PDF output (e.g. Markdown → HTML → PDF). SSRF-hardened in `app/converters/document.py` via `url_fetcher=_deny_url_fetcher()`. | wkhtmltopdf (deprecated; QtWebKit-based), Puppeteer/Playwright (Node.js + headless Chrome — much heavier) |
| **markdown** | Markdown → HTML pre-processing for the WeasyPrint pipeline | Stable, predictable output; the dialect FileMorph ships matches what most users expect from a Markdown converter. | mistune (faster but a different feature set), markdown-it-py (CommonMark-strict) |
| **openpyxl** | XLSX read/write | Pure Python, no Excel install required, predictable on Linux containers. | pandas (heavy dataframe overhead for simple reads), xlsxwriter (write-only) |
| **ffmpeg-python** | Wrapper around the FFmpeg CLI for audio **and** video conversion | The FFmpeg binary itself is the workhorse; this library just gives it a typed Python surface. The binary must be available in the deployment image (Dockerfile installs it). Audio previously went through pydub, which decoded the whole file to PCM in RAM and passed extensions as muxer names — direct invocation streams with constant memory (see `app/converters/_ffmpeg.py`). | moviepy (heavier abstraction, slower), pydub (unmaintained since 2021; RAM-bound), direct `subprocess.run` (no type hints, more boilerplate) |

**Event-loop discipline.** Every C-binding call (FFmpeg via
`ffmpeg-python`, WeasyPrint, `pypdf`, large Pillow saves) runs
through `asyncio.to_thread(...)`. A blocking call inside the FastAPI
event loop is a single-user denial-of-service.

**Why so many file libraries?** Each format family has a different
shape: images are pixel grids, PDFs are paginated stream objects,
DOCX is XML inside a zip, audio is samples plus metadata. There is
no single library that handles all of them well, and trying to use
one generic tool (ImageMagick, Pandoc, LibreOffice headless) means
inheriting that tool's idiosyncrasies for every conversion. The
adapter-per-format approach keeps each path debuggable in isolation.

**The plugin pattern.** `app/converters/registry.py` exposes a class
decorator, `@register(("src_ext", "tgt_ext"), ...)`, that takes one
`(source, target)` tuple per pair. A new converter is a subclass of
`BaseConverter` (`app/converters/base.py`) that implements
`convert(self, input_path, output_path, **kwargs) -> Path`; the routes
pass `quality` as a keyword argument. `get_converter()` looks the pair
up by extensions and instantiates the class, which the route in
`app/api/routes/convert.py` then calls; the core does not need to know
which library does the work. The registry does not scan the directory:
a new module must also be imported in `_ensure_loaded()` in
`app/converters/registry.py`, or its pairs are never registered. A
self-hoster adding a custom converter therefore changes two files —
the new module and that import list.

**SVG and exotic formats.** There is no SVG conversion: SVG is neither
an input nor an output format in the registry, and FileMorph ships no
SVG library. If you need SVG support, that's an open feature request,
not a deficiency in the existing stack — file an issue rather than
reaching for a heavyweight dependency.

---

## Limits & Infrastructure

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **python-dotenv** | Loads `.env` for local development | In production `pydantic-settings` reads directly from the process environment (Docker injects the values). `.env` is convenience for the dev loop. | `os.getenv` only (no `.env` support), direnv (shell-side, not Python) |
| **slowapi** | Per-route rate limits via `@limiter.limit(...)` decorators (e.g. 10 req/min on `/api/v1/convert` and `/api/v1/compress`; every limit is listed in [`api-reference.md`](./api-reference.md#rate-limiting)) — no middleware, so a route without a decorator is not limited | In-memory storage. Single-instance only — adequate for the current deployment. Multi-instance would require swapping in a Redis backend. | fastapi-limiter (Redis-mandatory), starlette-context-rate-limit (lighter but more glue) |

The shared limiter instance lives in `app/core/rate_limit.py`. Tests
disable it with `RATELIMIT_ENABLED=0`, set at the top of
`tests/conftest.py` before any app module is imported (slowapi reads
it when the limiter is created) — never remove that line, the limiter
accumulates hits across the test session and tests 11+ would start
returning 429. A test that checks a limit switches the limiter back on
for its own duration (`limiter.enabled = True`, see
`tests/test_rate_limit.py`).

---

## Auth & DB (Cloud Edition)

The Cloud-Edition stack — what makes filemorph.io a SaaS rather
than just a CLI tool. Every library here is also useful for a
self-hoster who wants accounts and email instead of a static API-key
file. The split-edition design is the point: a self-hoster who only
needs a converter behind an internal load balancer can leave
`DATABASE_URL` empty and run the file-only edition; a self-hoster
who wants user accounts, billing, or transactional email enables the
Cloud-Edition pieces by setting the right env-vars. Both share the
same code-base.

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **SQLAlchemy[asyncio] 2.x** | ORM with native async API | The 2.x rewrite removed the awkward `sync_session.run_sync(...)` shim. Async all the way down means no thread-pool tax on DB-heavy endpoints. | Tortoise-ORM (Django-style API, smaller community), encode/databases (low-level Query Builder, no ORM) |
| **Alembic** | Schema migrations | The de-facto migration tool for SQLAlchemy. `alembic.ini::sqlalchemy.url` is intentionally empty — `alembic/env.py` reads `DATABASE_URL` from the environment so the same migrations work in dev / staging / prod. | yoyo-migrations (DB-agnostic, but no ORM binding), Django migrations (Django-only) |
| **asyncpg** | Async PostgreSQL driver | Cython-compiled, the fastest Python Postgres driver by a wide margin. Connect via `postgresql+asyncpg://...`. | psycopg3-async (sync+async unified — slightly slower on the pure-async path), aiopg (psycopg2-wrapper, deprecated) |
| **PyJWT** | JWT encode/decode | Maintained, and no dependencies for HS256, the only algorithm FileMorph uses (so no `[crypto]` extra). `app/core/tokens.py` requires `exp`, `iss` and `aud` on every token. | python-jose (no release since 3.5.0, see below), authlib (full OAuth2 stack — overkill for JWT-only) |
| **bcrypt** | Password hashing | Used in `app/core/auth.py` for user-password verification. Adaptive cost factor; the work-factor is the standard knob to dial as hardware gets faster. NIST-approved. | argon2-cffi (winner of the Password Hashing Competition; bcrypt is "good enough" and ubiquitous), passlib (wrapper library — extra layer of indirection without a strong reason here) |
| **fido2** | Checks passkeys (WebAuthn) | Yubico's library. It needs only `cryptography`, which the image ships anyway. `app/core/passkeys.py` is the only module that imports it; it sets what the library leaves open: the exact address an answer may come from, the algorithms, and that the device must check its owner. | webauthn (four more packages: `cbor2`, `pyOpenSSL`, `pyasn1`, `pyasn1-modules`), checking the signatures by hand with `cryptography` (parsing CBOR and COSE keys is where such code goes wrong) |
| **email-validator** | RFC-5321/5322 validation behind Pydantic's `EmailStr` | Pulls in by default; gives meaningful 422 errors at the boundary instead of silently letting a malformed address into Stripe or Zoho. | stdlib `email.utils` (lax — accepts addresses that bounce), pyIsEmail (slower) |
| **aiosmtplib** | Async SMTP for transactional email (Zoho) | Lives in `app/core/email.py`. The TLS mode is chosen by port: `465` → implicit SSL from the first byte, anything else (we use `587`) → plain connect + STARTTLS. Hetzner Cloud blocks outbound port 465 by default for new accounts, so `587` is the path of least friction. | stdlib `smtplib` (sync-only — would block the event loop on every send) |

**API-key authentication** for the file-only edition lives in
`app/core/security.py` and uses SHA-256 + `hmac.compare_digest` (no
bcrypt). The constant-time comparison is critical and intentional;
do not "optimize" the loop to short-circuit.

**Why two hashing schemes?** API keys and passwords have different
threat models. An API key is a high-entropy random token (256 bits
from `secrets.token_urlsafe`) that the user never types — SHA-256 is
fine because the input space is already uncrackable. A password is
low-entropy human-chosen text that the user *does* type — bcrypt's
adaptive cost factor makes the per-guess cost expensive enough that
offline brute-force is impractical even on leaked hashes. Mixing
the two would either over-secure the keys (slow auth on hot paths)
or under-secure the passwords. They live in separate modules
deliberately.

---

## Payments

| Library | What it does | Why this | Alternative |
|---|---|---|---|
| **stripe** | Stripe Python SDK — Checkout sessions, webhook signature verification, Customer Portal | Stripe is the obvious default for an EU-based SaaS in 2026; the Python SDK is the canonical surface. Webhook signatures are verified via `stripe.Webhook.construct_event(...)`. | Paddle (Merchant of Record — handles EU VAT for you, but takes a higher cut; trade-off-discussion not duplicated here), LemonSqueezy (newer MoR, smaller reach) |

**Webhook coverage status.** `customer.subscription.created`,
`customer.subscription.updated`, `customer.subscription.deleted` and
`invoice.payment_failed` are handled today (`app/api/routes/billing.py`);
every other event type is acknowledged and ignored. The subscription
events set the tier from the price and status — including right after a
checkout, so `checkout.session.completed` is not handled.
`invoice.payment_failed` drives the dunning flow (`_handle_payment_failed`,
debounced via `subscription_status`). Recovery is detected via the
`customer.subscription.updated` transition out of a grace status back to
active, so a separate `invoice.payment_succeeded` handler is
intentionally not needed.

---

## License Map

Because FileMorph is AGPLv3 with a commercial-relicensing option,
the license of every direct dependency matters. The table below
captures what's currently in the tree; if you add a new dependency,
update this row in the same PR. The procurement-facing version of
this — the commercial-grant implications, the native-layer (FFmpeg /
libheif) caveats, and the machine-readable SBOM — is in
[`third-party-licenses.md`](./third-party-licenses.md).

| Library | License | Notes |
|---|---|---|
| FastAPI, Pydantic, Pydantic-Settings | MIT | Permissive. |
| Starlette, Uvicorn | BSD-3-Clause | Permissive. |
| python-multipart | Apache-2.0 | Permissive. |
| Jinja2, MarkupSafe | BSD-3-Clause | Permissive. |
| Pillow | MIT-CMU (HPND-style) | Permissive. |
| pillow-heif | BSD-3-Clause (metadata); binary wheel GPLv2 through the bundled `x265` | The metadata declares only BSD-3-Clause, the licence of pillow-heif's own source (pillow-heif 1.6.0 dropped the `GPLv2` classifier). The pre-built wheels bundle `libheif`/`libde265` (LGPL-3.0) **+ `x265` (GPL-2.0-or-later)**, which only the wheel's `LICENSES_bundled.txt` states. FileMorph uses it for HEIC *decode* only (the `libde265` path); `x265` is loaded with the bundled `libheif` but never called. A metadata-based scan will **not** flag this: `pip-licenses` and the release SBOM report BSD-3-Clause. Explanation and the GPL-free build option in [`third-party-licenses.md`](./third-party-licenses.md). |
| pillow-avif-plugin | MIT | Permissive (the wheel bundles libavif). |
| mammoth | BSD-2-Clause | Permissive (.docx → HTML for the *fallback* converter — the high-fidelity DOCX → PDF path delegates to LibreOffice in the `filemorph:office` image instead; see [`docs/formats.md`](./formats.md#notes-on-docx--pdf)). |
| python-docx | MIT | Permissive. |
| pypdf | BSD-3-Clause | Permissive (clean fork from PyPDF2's BSD heritage). |
| cryptography | Apache-2.0 OR BSD-3-Clause | Permissive, either licence; the wheels bundle OpenSSL (Apache-2.0). |
| reportlab | BSD-3-Clause (Open Source Edition) | Commercial Plus edition exists but we use OSE. |
| pikepdf | MPL-2.0 (wheels bundle `qpdf`, Apache-2.0) | File-level (weak) copyleft — fine for closed-source embedding; shipped unmodified. Used for PDF/A-2b output. |
| WeasyPrint | BSD-3-Clause | Permissive. |
| brotli | MIT | Permissive; WOFF2 fonts (through fonttools) and Brotli-compressed PDF streams (pypdf). |
| markdown | BSD-3-Clause | Permissive. |
| openpyxl | MIT | Permissive. |
| ffmpeg-python | Apache-2.0 (wrapper) over FFmpeg | Wrapper is Apache-2.0; the Docker image ships Debian's **GPL** FFmpeg build, invoked as a *separate program* (does not infect FileMorph's own license). An LGPL-only FFmpeg build is the option for a GPL-free artifact — see [`third-party-licenses.md`](./third-party-licenses.md). |
| python-dotenv | BSD-3-Clause | Permissive. |
| slowapi | MIT | Permissive. |
| SQLAlchemy, Alembic | MIT | Permissive. |
| Mako | MIT | Permissive; comes in through Alembic (migration template). |
| asyncpg | Apache-2.0 | Permissive. |
| PyJWT | MIT | Permissive. |
| bcrypt | Apache-2.0 | Permissive. |
| fido2 | BSD-2-Clause, with parts under Apache-2.0 and MPL-2.0 | Permissive. `fido2/hid/` (Apache-2.0, from pyu2f) and the public suffix list `fido2/public_suffix_list.dat` (MPL-2.0, shipped unmodified) come along; FileMorph uses neither. |
| email-validator | The Unlicense | Public-domain-equivalent. |
| dnspython | ISC | Permissive; comes in through email-validator. |
| aiosmtplib | MIT | Permissive. |
| stripe | MIT | Permissive. |
| certifi | MPL-2.0 | File-level (weak) copyleft, shipped unmodified; the CA bundle Stripe calls verify against (`app/core/billing.py`). |
| Babel | BSD-3-Clause | Permissive (i18n message catalogs). |
| prometheus-client | Apache-2.0 AND BSD-2-Clause | Permissive (`/api/v1/metrics`). |
| opentelemetry-api | Apache-2.0 | Permissive; comes in through FastAPI. |

Everything in the current runtime tree declares a permissive licence
(MIT, BSD, Apache-2.0, ISC, Unlicense, PSF, MIT-CMU) or a weak/file-level
copyleft one (MPL-2.0: `pikepdf`, `certifi`, a data file in `fido2`), apart from the tri-licensed
`pyphen` (GPLv2+ / LGPLv2+ / MPL-1.1, pick one). No Python package's own
source is GPL/AGPL strong copyleft that would constrain downstream
users. The copyleft that exists is native code at the edges, documented in
[`third-party-licenses.md`](./third-party-licenses.md): `pillow-heif`'s
binary wheel bundles a GPL-2.0-or-later HEVC encoder that FileMorph never
calls (HEIC decode only) and that metadata scanners do not report, and the
Docker image's FFmpeg is Debian's GPL build (a separate program, not linked
in). Neither constrains FileMorph's dual-license offering. If a future PR
brings in a GPL/AGPL Python dependency, this table and that doc are the
place to flag it.

---

## Future Considerations

These libraries are **not** in `requirements.txt` today. They are
listed here so a reader knows what the planned trajectory looks like
without having to read the changelog backwards.

| Library | What it would do | When it lands |
|---|---|---|
| **boto3** (commented in `requirements.txt`) | S3- or R2-compatible object storage | When FileMorph needs to scale beyond a single instance. The current stateless design — files held in `BytesIO`, temp dirs cleaned in `finally` blocks — is adequate for one box. |
| **Redis** | Multi-instance rate-limit storage (slowapi backend), session storage | When FileMorph runs on more than one application container. Not currently wired in. |
| **prometheus-fastapi-instrumentator** | Convenience wrapper for a `/metrics` endpoint | **Evaluated and rejected.** It pins `starlette<1.0.0`, which would hold the dependency below the `1.0.1` fix for PYSEC-2026-161 (Host-header URL-reconstruction). Metrics ship instead on the raw **`prometheus-client`** in `app/core/observability.py` — `GET /api/v1/metrics`, gated by `METRICS_ENABLED`. See the security-overview "Metrics endpoint" section. |
| **PostHog or Plausible** (external services, not Python deps) | Product / web analytics — both are GDPR-friendly, both can self-host | When the product needs funnel analysis or conversion tracking beyond what the structured logs already give. |

---

## How to Add a New Library

The bar for new dependencies is "this earns its weight". The
workflow:

1. **Add it to `requirements.txt`** with a `>=` constraint. Upper
   caps (`<N`) are reserved for libraries with a known breaking
   change, with a comment in `requirements.txt` saying why (e.g.
   `stripe<16`). Then recompile `requirements.lock`
   (command under "Reproducible builds" in
   [`self-hosting.md`](self-hosting.md)): the image installs only
   from the lockfile, and CI's `lockfile-drift` job fails until it
   matches `requirements.txt`.
2. **Run `pip-audit -r requirements.lock`** with the `--ignore-vuln`
   IDs from `.github/workflows/ci.yml`, then again with `-s osv` — CI
   runs the same audits, against PyPI's advisory feed and OSV, as a
   blocking gate, so a new dependency must not add a finding. On
   Windows, add `--disable-pip`: the lockfile is resolved for the
   Linux image, and the flag audits its hashed pins without
   installing them.
3. **Add an entry to this file** under the right category — what,
   why, alternative. Future contributors will read this before they
   read the source.
4. **Write an integration test** in `tests/`. New libraries without
   tests do not get merged.
5. **License-check.** AGPLv3 is contagious for derivative works;
   GPLv3-only dependencies are **not** compatible with AGPLv3 and
   would force a license change. MIT, BSD, Apache-2.0 and LGPL are
   fine. When in doubt, ask before committing.

The project rule is explicit: don't add features beyond what the
task requires. That applies to dependencies too. A second PDF
library "because it might be faster" is the kind of bloat that
makes a six-month-old project feel like a six-year-old one. Reuse
first; add only when the existing stack genuinely cannot do the
job.

## Considered and Rejected

A short list of libraries that came up during design and were
deliberately *not* included, with the reason. This section exists
so the same arguments don't have to be relitigated every six months.

- **Pandas** — Considered for XLSX read/write. Rejected: too heavy
  for the simple read/write paths FileMorph actually uses, and pulls
  in NumPy as a transitive dependency. `openpyxl` covers the use
  case at a fraction of the install size.
- **PyMuPDF** — Considered for PDF operations. Faster than `pypdf`,
  but ships a ~50 MB native binary and historically had license
  ambiguity (parts of the older MuPDF heritage). `pypdf` covers
  split, page extraction and text extraction, and `pikepdf` the PDF/A
  output and PDF compression — together the entire PDF surface today.
- **wkhtmltopdf** — Considered for HTML→PDF. Rejected: upstream
  deprecated, security-uncertain, and based on an old QtWebKit fork.
  WeasyPrint is the maintained replacement.
- **docx2pdf** — Considered for DOCX → PDF in the original Sprint-5
  cut. Rejected: requires Microsoft Word installed locally on Windows
  or LibreOffice on Linux at process startup; the previous import
  crashed at runtime on every container deployment that didn't
  provide one. The lesson — *some* DOCX features genuinely need a
  Word-class engine — drove the current two-engine routing in
  [`docs/formats.md`](./formats.md#notes-on-docx--pdf): the slim image
  keeps the pure-Python mammoth+WeasyPrint pipeline for simple docs
  (and as the fallback when LibreOffice is missing), the
  `filemorph:office` image bundles LibreOffice for the complex cases.
- **Aspose.Words for Python** — Considered for the high-fidelity DOCX
  → PDF path. Rejected for the AGPL base: a proprietary closed-source
  library linked into the running AGPL service does not survive
  AGPL § 13 scrutiny (Derivative Work, not Mere Aggregate). Could
  re-enter consideration as an `app/ee/` Compliance-Edition feature
  later if the OFL-metric-font output ever proves insufficient — but
  LibreOffice handles every Word feature observed in Behörden /
  Kanzlei / Klinik documents to date, at €0 licence cost.
- **Django** — Considered as the web framework. Rejected: synchronous
  request model would tax the file-conversion paths, and the ORM-
  centric design fits poorly with the largely stateless converter
  workload. FastAPI + SQLAlchemy gives the same ORM ergonomics
  without the synchronous tax.
- **python-jose** — The JWT library until 2026-10, replaced by
  PyJWT. It has had no release or commit since 3.5.0 (May 2025), and
  two advisories without a fix were accepted against it in CI:
  CVE-2026-85394 (algorithm confusion) and PYSEC-2026-1325 (in its
  `ecdsa` dependency). With its default options it also let a token
  without `aud` or `exp` through. Listed here so a future PR proposing
  it again has the prior context.

---

## See Also

- [`installation.md`](installation.md) — how to install the stack
- [`self-hosting.md`](self-hosting.md) — how to deploy
- [`development.md`](development.md) — local dev loop
- [`formats.md`](formats.md) — which converter handles which format
- `requirements.txt` — version ranges of the direct dependencies
- `requirements.lock` — the exact, hash-pinned versions the image installs
- `app/converters/` — the plugin registry
- `app/core/config.py` — the canonical Settings class
- `docs/security-overview.md` — security posture and self-hoster
  hardening checklist
