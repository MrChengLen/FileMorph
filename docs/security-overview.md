# Security Overview

This document is a defensive-transparency snapshot of FileMorph's
security posture. It synthesises the internal code review captured in
[`security-pentest-report.md`](./security-pentest-report.md) (a
*static* analysis — see "What this is not" below), maps each historical
finding to the current code anchor that addresses it, and lists the
remaining limitations a self-hoster needs to be aware of when running
FileMorph in production.

It is written for three audiences at once:

- **Self-hosters** deploying FileMorph behind their own reverse proxy
  who need a checklist of operational settings that affect security.
- **Contributors** evaluating the codebase before adding a feature
  that touches authentication, file handling, or network boundaries.
- **Security researchers** looking for the disclosure path before
  reporting a finding.

## What this is

A single-page summary of the defenses in the codebase today, the
findings from a self-conducted code review (SAST plus manual review,
2026-04-19), and the operational steps a self-hoster takes to make
those defenses effective.

## What this is not

- **Not an external audit.** The findings document
  (`security-pentest-report.md`) was produced by automated static
  analysis and a manual code walkthrough. No external auditor and no
  third-party penetration tester has reviewed the code or a live
  instance. The report itself states this in its closing paragraph
  and labels its tester as "Automated static analysis + manual code
  review".
- **Not a compliance certification.** FileMorph is not ISO 27001,
  SOC 2, BSI Grundschutz, or PCI-DSS certified. Where this document
  references standards (OWASP, NIST), it does so to describe the
  shape of a control, not to claim conformance.
- **Not a runtime test report.** Dynamic testing (active fuzzing,
  timing measurements against a live instance, network-level SSRF
  verification) has not been carried out. Self-hosters and operators
  who require dynamic verification should commission their own.
- **Not exploit documentation.** Where findings are referenced, they
  are described conceptually with the code anchor of the fix. No
  step-by-step reproduction is included.

## Cross-references

| Topic | Document |
|---|---|
| Detailed findings list (PT-001 … PT-013) | [`docs/security-pentest-report.md`](./security-pentest-report.md) |
| Privacy and data flow (Community + Cloud Edition) | [`docs/gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md) |
| Deployment configuration | [`docs/self-hosting.md`](./self-hosting.md) |
| Library and dependency rationale | [`docs/tech-stack-rationale.md`](./tech-stack-rationale.md) |

---

## Threat Model

### What FileMorph aims to protect

- **User-uploaded files.** Treated as potentially sensitive. Files
  are decoded into `BytesIO` in memory and, where a temporary
  directory is required (multi-step conversions), into a UUID-named
  scratch path that is removed in the request's `finally` block.
  Originals are never written to disk under their original filename.
- **User credentials (Cloud Edition).** Passwords are bcrypt-hashed
  with an adaptive cost factor before persistence. Authentication
  artefacts on the wire are short-lived JWTs (15-minute access /
  30-day refresh).
- **Passkeys (Cloud Edition).** Only the public key is stored, which
  signs nobody in; the private key stays with the user.
- **API keys (Cloud Edition).** Stored as SHA-256 hashes; raw keys
  are revealed once at creation and never logged.

### What is intentionally out of scope

- **OS-level multi-tenant sandboxing.** All requests share a worker.
  Per-request isolation is logical (separate `BytesIO` instances,
  separate temp paths), not a sandbox-per-user. A self-hoster who
  needs OS-level isolation should run one instance per tenant.
- **Application-level DoS resistance.** Rate limiting is in-memory
  and per-instance; behind a single instance the limiter is
  effective, but multi-instance deployments need an external store
  (see "Known Limitations").
- **Side-channel resistance.** Library-level timing leaks (in
  Pillow encoding, WeasyPrint rendering, ffmpeg processing) are not
  mitigated.
- **Client-device security.** localStorage handling of API keys is
  documented as a known trade-off; clients on compromised devices
  are out of the threat model.

### Trust boundaries

A typical deployment crosses these boundaries, in order:

1. Client → reverse proxy (Caddy or nginx) — TLS termination.
2. Reverse proxy → FileMorph application container — HTTP loopback.
3. Application → Postgres (Cloud Edition) — credentials in env.
4. Application → outbound services (Stripe API, Zoho SMTP) over
   TLS, both with secrets in env.

Each boundary is the responsibility of the operator to configure
correctly; the application makes a number of assumptions about its
environment that are listed under "Operational Hardening" below.

---

## Authentication & Authorization

### API-key authentication

Used by both Community Edition (single static key in
`data/api_keys.json`) and Cloud Edition (per-user keys in the
`api_keys` table).

| Property | Implementation | Code anchor |
|---|---|---|
| Storage | SHA-256 hash, never raw | `app/core/security.py` |
| Comparison (file) | `hmac.compare_digest` (constant-time) | `app/core/security.py::validate_api_key` |
| Comparison (Cloud) | Indexed lookup by SHA-256 hash; revoked keys and deactivated or deleted owners rejected | `app/core/security.py::find_active_api_key` |
| Reveal policy | Once, at creation; never logged | `app/api/routes/keys.py` (Cloud) |

Both paths hash the presented key with SHA-256 before comparing.
The per-user keys are looked up by that hash rather than compared
in constant time: a timing leak could reveal at most a stored
digest, which is useless without a preimage of a 256-bit random key.

### Password authentication (Cloud Edition)

| Property | Implementation | Code anchor |
|---|---|---|
| Hashing | bcrypt, adaptive cost factor | `app/core/auth.py::hash_password` |
| Verification | bcrypt `checkpw` | `app/core/auth.py::verify_password` |
| Session token | JWT, 15-minute access + 30-day refresh | `app/core/auth.py::create_access_token` |

bcrypt is the standard choice for memorised-secret hashing per
OWASP's Password Storage Cheat Sheet, and is accepted under
NIST SP 800-63B §5.1.1.2 as a "memorized secret" hashing primitive.

### Passkeys (Cloud Edition)

Users can add passkeys (WebAuthn) to their account and then sign in with
a fingerprint, a face or the device's PIN. The password keeps working: a
passkey is a second way in, not a second factor.

| Property | Implementation | Code anchor |
|---|---|---|
| Stored | Credential ID, public key, a name, when it was added and last used. The private key, the fingerprint and the face never reach FileMorph. | `app/db/models.py::Passkey` |
| Where it works | Only at the domain in `APP_BASE_URL`. An answer counts only from exactly that address, and never from a frame in another site's page. | `app/core/passkeys.py::relying_party`, `::_server` |
| User verification | Required, when adding and when signing in. | `app/core/passkeys.py::_state` |
| Challenge | Random, signed by the server, valid for 5 minutes and for one purpose. One for adding is also bound to the account and its current password. | `app/core/tokens.py::create_passkey_add_token`, `::create_passkey_login_token` |
| Replay | An answer signs in once: a passkey used since its challenge was made is refused. | `app/api/routes/passkeys.py::_mark_used` |
| Adding one | Takes the account's password, so a stolen session is not enough. At most 10 per account; the owner gets an email about each. | `app/api/routes/passkeys.py` |
| Removing | One by one from any signed-in session, without the password. All of them with a password reset, together with every session, and with the account. | `app/api/routes/passkeys.py`, `app/api/routes/auth.py::reset_password`, `app/core/account_deletion.py` |

Adding and removing one, and a wrong password when adding, go to the
audit log (`auth.passkey.added`, `auth.passkey.removed`,
`auth.passkey.failure`); a sign-in is recorded like one with the password.
FileMorph asks for no attestation: which app keeps a passkey is the
device's own claim and serves as its first name only. The signature
counter is not looked at, because a passkey that is synced between
devices always reports 0.

### Why two hashing schemes

API keys are high-entropy (32 random bytes) and are checked on
every request — a fast SHA-256 hash is the right trade-off.
Passwords are low-entropy and infrequent — bcrypt's
adaptive cost is the right trade-off. The two paths are
deliberately separate.

### Admin role

The administrative cockpit (`/cockpit`) requires both a valid JWT
and `role='admin'` on the user record. The role is rechecked
against the database on every request — a stale token cannot
escalate after a role change.

### Authentication resolution

`get_optional_user` in `app/api/routes/auth.py` resolves the
caller from either an `Authorization: Bearer` JWT or an
`X-API-Key` header. Tier-based quotas (batch size, output cap)
are enforced through whichever path produced the user. The
regression guard in
`tests/test_upload_auth_resolution.py` covers both paths.

### Historical findings addressed in this area

- **PT-002 (Critical).** Non-constant-time API-key comparison was
  replaced with `hmac.compare_digest` in `app/core/security.py`.
- **PT-006 (High).** Rate-limit bypass via `X-Forwarded-For`
  spoofing. `get_remote_address` reads the socket peer, not the
  header, so forging `X-Forwarded-For` only bites where uvicorn
  has been configured to trust it. Item 3 of "Operational
  Hardening" below covers both that case and the opposite
  failure mode — the shipped default, where all traffic shares a
  single bucket per endpoint. The account endpoints (API keys,
  passkeys, billing, email language, a new verification email) count
  per signed-in account, so they stay per user either way; deleting an
  account counts per account on top of its limit per IP, at five
  requests an hour. Rejected
  `X-API-Key` attempts have their own budget: past 30 per minute
  per IP they get `429` instead of `401`, while a valid key is
  never refused. Emails with an account link (registration, a new
  verification email, a password reset) are capped at 10 per
  address a day across the three routes, whatever the IP or
  account; the count is kept under a keyed hash of the address.
  Failed sign-ins are capped the same way, at 10 per address in
  15 minutes, and sign-in (with a password or a passkey),
  registration, finishing a registration from its link, a password
  reset request and the contact and cancellation forms also count an
  IPv6 client per /48 network.
  Every request a route's limit or the
  failed-sign-in budget refuses adds one to a daily counter named
  after the route and the limit (`refused.login.address`,
  `refused.login.ip`, `refused.login.ipv6-48`, …) — never an
  address, an IP or a key — and the cockpit shows the refused
  sign-ins per day; a rejected API key and an email over its budget
  are not counted. The first refusal of an address in 15 minutes is
  also written to the audit log as `auth.login.refused`, linked to
  the account the address belongs to, if there is one.
  The per-endpoint limits are listed in
  [`api-reference.md` § Rate Limiting](./api-reference.md#rate-limiting).

### What is not provided

FileMorph does not bundle an OAuth provider, SAML SSO, or built-in
multi-factor authentication (a passkey does not add to the password, it
stands beside it). Operators who require those should front the
deployment with a reverse-proxy authenticator such as Authelia or
oauth2-proxy.

---

## Input Validation

### Upload pipeline

Every upload passes through these checks before it reaches a
converter:

1. **Magic-byte deny-list.** The first bytes of the upload are
   compared against `BLOCKED_MAGIC` (`[b"MZ", b"\x7fELF", b"#!/",
   b"<?ph"]`). Files that start with a PE, ELF, shell-script or
   PHP signature are rejected before any decoder touches them.
2. **Format from the file extension.** The converter is chosen
   from the file extension, not detected from content; the
   `Content-Type` the client sends is not used. Image uploads are
   then opened only by the readers listed under "Image formats"
   below, audio and video uploads only by the demuxers listed under
   "Audio and video formats".
3. **Path safety.** The original filename is never used as a
   filesystem path. Where a temporary path is needed, it uses a
   UUID stem under a `fm_`-prefixed scratch directory.
4. **Size cap, per tier.** Anonymous uploads cap at 30 MB; Free,
   Pro, Business, Enterprise scale up — see `app/core/quotas.py`.

### Download pipeline

The original filename is preserved only in the
`Content-Disposition` header, where it is filtered through
`safe_download_name()` and written by `content_disposition()`, both
in `app/core/utils.py`. Control and format characters (a bidi
override among them), path separators and the characters Windows
forbids in a name are stripped; a name beyond ASCII travels
RFC 8187-encoded, so a malicious filename cannot inject header bytes
or break the parser.

### Formulas in table output

A spreadsheet program that opens a CSV runs a cell that starts with `=`,
`+`, `-` or `@` as a formula, and a formula can, for example, send the
sheet's data to a web address. XLSX → CSV and JSON → CSV therefore put an
apostrophe in front of text that starts with one of these, a tab or a
carriage return, in the header row too, so the program shows it as text;
numbers stay as they are. CSV → XLSX stores text that starts with `=` as
text, never as a formula.

The apostrophe guards the cells as the file separates them, with commas.
Text inside a cell stays as it is: guarding it too would change ordinary
text, such as a list in a cell, in every program that reads the file. A
program that splits the file at another character reads other cells, which
the guard does not cover, so formula text at their start can run as a
formula. Excel splits a CSV that way when it opens it by double-click under
regional settings with the semicolon as list separator, the default in
Germany and most regions that write decimals with a comma. Opened through
Data → From Text/CSV with Comma as the delimiter, Excel reads the cells the
guard covers. `tests/test_csv_formulas.py` pins the apostrophe, the text
left as it is inside a cell and CSV → XLSX.

### WeasyPrint SSRF hardening

WeasyPrint accepts HTML and CSS, both of which can reference
external URLs. To prevent server-side request forgery, every
`weasyprint.HTML(...)` call passes `url_fetcher=_deny_url_fetcher()`,
defined in `app/converters/document.py` and applied at all four
call sites there (HTML, Markdown, email and the pure-Python DOCX
path). The fetcher rejects every URL unconditionally, remote, `file:`
and `data:` alike, so WeasyPrint never opens a network connection or
reads a file the document points to. A test in
`tests/test_to_pdf_converters.py` renders a page that asks for a
resource of each kind (stylesheet, font, image, SVG image,
attachment) through all four call sites and fails if any of them
loads; CI fails if WeasyPrint cannot render on the test runner, so
that test cannot skip there. Self-hosters should not disable this.

### PDF → TXT, table and text conversions and the PDF tools in a child process

pypdf's text extraction runs in a child Python process
(`app/converters/_pdf_text.py`), started by `PdfToTxtConverter` in
`app/converters/document.py`. The parent stops it after 30 seconds and the
conversion gets a `400`; on Linux the child caps its own address space at
1 GiB, its CPU time at 35 seconds and the text file it writes at 1 GiB. Like
the LibreOffice subprocess below, the child gets the environment without
application secrets; it reads no stdin, its diagnostic output is discarded,
and it reports its outcome on stdout (for an unreadable PDF with the exception
class). `tests/test_pdf_to_text_process.py` pins the page cap, the time limit,
the environment and the memory, CPU and file size caps.

The table conversions (XLSX → CSV, CSV → XLSX, CSV → JSON, JSON → CSV),
DOCX → TXT, TXT → PDF, the Markdown step of Markdown → HTML and → PDF, the
mammoth step of DOCX → PDF, PDF compression, page
extraction (`/pdf/extract`), splitting (`/pdf/split`) and PDF → PDF run the
same way, through `app/converters/_isolated.py`:
stopped after 90 seconds, on Linux capped at 1 GiB of address space (the PDF
ones: 3 GiB), slightly more CPU time than the time limit and 2 GiB per file
written (the PDF ones: 1 GiB), where a write past the limit ends the child.
On Linux all of these caps, and those of the PDF → TXT child, are
hard limits, which a child cannot raise again without root privileges; no
child writes a core dump or gains privileges through a setuid program, each
ends when the app process that started it ends, and none starts processes or
threads of its own unless the app runs as root. A file over these limits gets
a `400` (`file_too_complex`; PDF compression, extraction and splitting:
`pdf_too_complex`) whose message names the next step. The child's temporary
files go to the request's own temp folder, which the route removes. A split
writes its pages there as files; the route reads them back under names it
makes itself, taking only their number from the child, and only plain files,
together at most the caller's output cap. A page selection or
PDF the user can fix comes back from extract and split as data with the
route's error code. WeasyPrint still renders HTML to PDF in the app process
(Markdown → PDF, DOCX → PDF through mammoth, HTML → PDF, EML → PDF). The
HTML it gets, whether uploaded, made from a mail or written by the Markdown
and mammoth steps, has a cap of its own, far below the output caps: HTML
over 10 MB (a few thousand pages of text) gets a `400` (`file_too_complex`)
before WeasyPrint sees it.
Inserting pages into a PDF (`/pdf/insert`) reads, checks and combines the
two files in such a child too: stopped after 30 seconds, capped at 1 GiB of
address space and 1 GiB per file written, and a `400` with `pdf_too_complex`
past them (a Word file's LibreOffice run, at most 60 seconds, comes first).
No PDF is read in the app process. The child writes the result only up to
the caller's output cap, and an input it refuses comes back as data naming
the form field, so each error still says which input it is about.
PDF → PDF/A parses the PDF in two such children, one before Ghostscript that
checks it opens and counts its pages, and one after it that writes the PDF/A
markers into Ghostscript's result or into the original: stopped after 10 and 20
seconds, capped at 3 GiB of address space and 1 GiB per file written, and a
`400` with `file_too_complex` past them; `tests/test_pdfa.py` pins what PDF/A
does at these limits and at Ghostscript's.
`tests/test_isolated_conversions.py` pins the limits, the environment and how
the child's errors come back.

On Linux the app process marks itself non-dumpable as it loads
(`app/main.py`): no other process of its user, these children included, can
read its environment or memory through `/proc` or attach to it, and it writes
no core dump. Each of these children is dumpable again after `execve` and
turns that off itself. Ghostscript, which the app runs for the PDF/A
re-render, gets the app's environment without its secrets, as these children,
LibreOffice, ffmpeg and ffprobe do. In the Docker image the app runs under
tini, the image's init (PID 1), which holds the same environment. Its program
is execute-only for every user but root, and the kernel makes a process
non-dumpable when it runs a program its user can't read; the image starts
tini through `env`, which holds none of the capabilities Docker grants the
container's first process (among the defaults `CAP_DAC_OVERRIDE`, which would
let it read the program). So no other process of `appuser` can read tini's
environment or attach to it either — unless the container runs as root or the
host sets `fs.suid_dumpable` to 1, a debugging mode.

Docker starts other processes in the running container with the same
environment: the health check `docker-compose.yml` defines, which runs `curl`
every 10 seconds, and every command run through `docker exec` or
`docker compose exec`. curl's program is execute-only as well, and the health
check runs it without a shell, so the health check is non-dumpable too. That
holds because `docker-compose.yml` drops all capabilities: with Docker's
default ones, Docker starts such a process from one that holds
`CAP_DAC_OVERRIDE`, the kernel finds the program readable, and the health
check is dumpable. A command run through `docker exec` whose program
`appuser` can read (a shell, `python`) is dumpable while it runs. The app's
code and its Python packages belong to root and are read-only for `appuser`;
the app writes only to `/app/data` and the temp dir.
`tests/test_isolated_conversions.py` checks that a child can't read the app
process's environment and that the app doesn't start without the setting,
`tests/test_office_gs_isolation.py` the environment Ghostscript gets,
`tests/test_container_init.py` that the image starts tini and the health
check runs curl, both with their programs execute-only, and
`.github/workflows/docker-pr.yml` the app process, tini, curl as
`docker exec` starts it, and the file permissions in the built image.

### Office image: LibreOffice subprocess hardening

On the `filemorph:office` image, DOCX→PDF conversion can delegate to a
LibreOffice (`soffice`) subprocess that parses the uploaded document. As
defense-in-depth, that subprocess is run with a reduced environment
(`_soffice_child_env` in `app/converters/document.py`): the application's
secrets (signing key, database URL, Stripe and SMTP credentials) are dropped
from the child environment, and a Ghostscript stub is placed ahead of any real
`gs` on its `PATH`, so the subprocess cannot start Ghostscript. Every other
system binary stays available, so the conversion itself is unaffected.
FileMorph's own PDF/A re-render resolves Ghostscript in the app process and
keeps working, as does the pure-Python (mammoth) path. This is in the same
spirit as the Pillow setting that keeps WeasyPrint from reaching Ghostscript
(`app/core/image_hardening.py`).

Past its time limit (`OFFICE_SUBPROCESS_TIMEOUT_SECONDS`), the subprocess is
stopped as a whole: `soffice` starts in a process group of its own, so
LibreOffice's worker process (`soffice.bin`) is killed along with the launcher
(`_run_soffice` in `app/converters/document.py`).

The PDF/A re-render runs only on an upload whose first non-blank bytes are the
`%PDF-` header (`_has_pdf_header` in `app/converters/pdfa.py`); any other
upload is refused with a caller-safe `400` before that stage, so only files
that present as PDFs reach Ghostscript. On Linux Ghostscript starts through
`app/converters/_limited_exec.py`, as ffmpeg does (see "Audio and video
conversions: ffmpeg's limits"), capped at 2 GiB of address space, 1 GiB per
file written and slightly more CPU time than its 60-second time limit. Its
temporary files are capped at 2 GiB together and at 10,000 files, because it
unpacks the PDFs in a PDF portfolio there. No resource limit of a process
covers a folder, so `_limited_exec.py` keeps running as Ghostscript's parent,
looks into its temp dir 20 times a second and stops it past either cap; what
Ghostscript writes between two looks comes on top. Ghostscript reads no stdin.
What it writes grows with the PDF and can quote it, so the app keeps none of
it: it searches the notes on stdout, a chunk at a time, for the few fixed
messages that say a page or an image is missing, and only a debugging instance
(`APP_DEBUG`) reads the error messages. When Ghostscript stops at a limit, as
on any other failure, the conversion takes the markup-only path, and the log
says how Ghostscript ended (its exit status, the signal or the limit that
stopped it), not which file it was. Only a portfolio that Ghostscript fails on
gets a `400` with `file_too_complex`, because the markup-only path would keep
its cover alone. That path, which works on the original PDF, also takes over
when Ghostscript leaves content out without failing: at the memory limit an
allocation fails, and it may go on without the page or image that needed it.
The log then names Ghostscript's message, or `pages` when its result has fewer
pages than the PDF or can't be read.

`tests/test_office_gs_isolation.py` pins the subprocess environment,
Ghostscript's limits and what it reads and keeps,
`tests/test_pdfa_ghostscript.py` the cap on its temporary files with real
portfolios, `tests/test_office_timeout.py` the stop at the time limit, and
`.github/workflows/docker-pr.yml` exercises a DOCX→PDF conversion and a time
limit on the office image.

### Decompression bombs

`Image.MAX_IMAGE_PIXELS` is enforced as a *hard* limit (around 89
megapixels by default, tunable via the
`FILEMORPH_IMAGE_MAX_MEGAPIXELS` env var). Pillow's stock behaviour
is to *warn but continue decoding* between the configured limit and
2× the limit — a denial-of-service vector for a conversion service
because a 200 kB PNG claiming 60 000 × 60 000 pixels in its IHDR
chunk would coast past every input-size check and pin the worker
decoding into ~14 GB of memory before the output-cap guard could
reject the result. `app/core/image_hardening.py` flips the
`DecompressionBombWarning` to a synchronously raised
`DecompressionBombError` at startup so every `Image.open(...)` site
in the codebase fails fast. The /convert and /compress route handlers
catch the error specifically and return HTTP 400 with
`X-FileMorph-Error-Code: decompression_bomb`, distinct from the
generic 500 the catch-all handler would otherwise emit. Pillow checks
only the first page of a multi-page TIFF on opening; the pages of one
are all decoded for compressing it, converting it to PDF or TIFF or
inserting it into a PDF, so
`strip_pages` (`app/converters/_metadata.py`) checks each page's size
before decoding it and refuses a TIFF whose pages together take more
memory than one colour image at the same limit (a black-and-white or
grey page a quarter of a colour one; a page without width or height is
damaged), that has more than 1 000
pages, or whose pages take longer than 15 seconds to read — a crafted
file can make every page header slow to parse, which no page or pixel
count catches (`400`, `tiff_too_large`). A page whose header or pixels
can't be read is a `400` (`tiff_damaged`) — not a server error, and not
fewer pages without a word; only a pointer to a next page past the end
of the file (a scanner's stray pointer) ends it quietly. The per-tier
output cap (see "Output Bandwidth Guards") remains in place as a
defence-in-depth second layer for any pathological input that passes
the pixel check but produces an oversized output.

A Word file (DOCX → PDF, DOCX → TXT, a `.docx` inserted into a PDF) whose
parts add up to more than 300 MB unpacked, as its ZIP directory states, is
refused before anything unpacks it: a `400` with `file_too_complex`, on
`/pdf/insert` with `word_not_converted`. Python's `zipfile`, through which
mammoth and python-docx read the file, never returns more of a stored or
deflated part than the directory states; a file with a part packed any
other way (bzip2, LZMA; Word never writes one) is refused the same way,
as is one with an encrypted part or a ZIP directory over 1 MB: `zipfile`
reads the whole directory into the app process, an object per part, and a
megabyte holds tens of thousands of empty parts, while Word's own directory
takes a few kilobytes. Its size comes from the record at the end of the
file, before the directory is read. A file that isn't a ZIP, or whose
ZIP directory lists no Word main part (`word/document.xml`,
`word/document2.xml` and so on), such as a renamed RTF or DOC, gets a `400`
with `docx_unreadable` (on `/pdf/insert`: `word_not_converted`) before
either engine runs: LibreOffice picks its importer from the content, not
the name. The check goes by that list alone, not by what the parts hold. A
file whose ZIP directory or `word/document.xml` is damaged gets the same
`400`, as does damage that mammoth or python-docx meet later. Content
nested deeper than mammoth can follow (from about 50 tables one inside
the other) and parts linked in a chain longer than python-docx can follow
(about a thousand) get a `400` with `file_too_complex`. The DOCX → PDF
router reads `word/document.xml` a megabyte at a time.

### Image formats

Image uploads to `/convert` and `/compress` (and their batch routes)
are opened with Pillow limited to the formats FileMorph accepts: JPEG
(multi-picture JPEGs included), PNG, WebP, GIF, BMP, TIFF, ICO,
HEIC/HEIF and AVIF. Pillow ships readers for many other formats; they
are not used on these uploads, which keeps the code that parses an
uploaded image to what the service needs. The list is one constant,
`IMAGE_INPUT_FORMATS`, and the image converters and compressors open
every upload through `open_image()` (both in
`app/core/image_hardening.py`). A file none of the listed readers
recognises is answered with HTTP 400 and
`X-FileMorph-Error-Code: image_unreadable`.

### Audio and video formats

ffmpeg reads audio and video uploads only with the demuxers for the
formats FileMorph accepts: MP3, WAV, FLAC, Ogg (incl. Opus), AAC, ASF
(WMA, WMV), MP4/MOV/M4A, AVI, Matroska (MKV, WebM) and FLV. ffmpeg still
recognises other formats, but refuses to open an upload in one of them, and
an upload is opened as a local file only. The list is one constant,
`INPUT_DEMUXERS`, and the media converters and the video compressor open
every upload through `media_input()` (both in
`app/converters/_ffmpeg.py`). Before a video becomes a GIF, ffprobe reads its
frame size and length with the same demuxer and decoder lists (`probe_video()`,
numeric fields only). An upload in another format is answered with HTTP 400
and `X-FileMorph-Error-Code: media_unsupported`. The same goes for a
stream in a codec outside `INPUT_DECODERS`, the decoders for the common audio,
video and subtitle codecs of these formats; a video frame larger than 4K,
4096 × 2160 pixels (`MAX_PIXELS`), which the decoder refuses to allocate, gets
`video_too_large`.

### Audio and video conversions: ffmpeg's limits

The ffmpeg and ffprobe runs of a request share one time limit,
`MEDIA_SUBPROCESS_TIMEOUT_SECONDS` (default 85 seconds, under the 100 seconds
a CDN like Cloudflare waits for an answer), the files of a batch included.
The program is stopped when the time is up, and the file gets a `400`
(`media_too_long`, or `media_out_of_time` when the files before it in a batch
took the time; video → GIF: `video_too_complex`) whose message names the
next step. On Linux ffmpeg and ffprobe start through
`app/converters/_limited_exec.py`, which first caps its own address space at
3 GiB, the size of each file it writes at the request's output cap (1 GiB
where it has none) and its CPU time, as hard limits; turns off its core dump;
sets no-new-privileges and SIGKILL for when the app process ends; and makes
itself the first process the kernel stops when the host runs short of memory.
Then it starts ffmpeg or ffprobe, which keeps all of that. ffmpeg's decoders,
encoders and filters use 2 threads each, so the memory a conversion takes
doesn't grow with the host's CPU count. Like the other child processes, both
get the environment without application secrets and read no stdin. The error
output the app reads back from them is bounded — the start and the end are
kept (they carry the message the caller needs) and the middle is dropped — so
a file that makes the tools log a great deal does not grow the app's own
memory. `tests/test_media_limits.py` pins the limits, the environment and how
each way a run stops comes back to the caller.

### Historical findings addressed in this area

- **PT-001 (Critical).** Path traversal via the upload filename
  was closed by switching to UUID stems and never trusting the
  client-supplied name as a path component.
- **PT-007 (Medium), partially addressed.** `BLOCKED_MAGIC` in
  the upload routes rejects files that start with an executable or
  script signature. The review's recommendation, checking the
  content against the file extension, is not implemented: the
  extension still selects the converter (item 2 of the upload
  pipeline above).
- **PT-008 (Medium).** WeasyPrint SSRF was closed by
  `_deny_url_fetcher`, a URL fetcher that refuses every URL.
- **PT-013 (Medium).** Output filename injection in
  `Content-Disposition` was closed by `safe_download_name()`.

---

## Output Bandwidth Guards

A converter that takes a 50 MB JPG and produces a 500 MB PNG is
not a bug in the converter — it is the JPG-to-PNG ratio. But it
*is* a bandwidth-amplification risk: a single anonymous request
costing 50 MB of ingress can cost 500 MB of egress. On a
metered-bandwidth host this directly maps to cost.

### Per-tier output cap

After conversion, but before the response is streamed, the byte
length of the produced output is compared against
`quota.output_cap_bytes` (`app/core/quotas.py`). If it exceeds the
cap, the request returns HTTP 413 with a structured error and the
output is discarded. XLSX → CSV, JSON → CSV, CSV → JSON and `/pdf/split`
don't wait for the end: they stop writing as soon as their output passes the cap.

The caps are monotone: anonymous &lt; free &lt; pro &lt; business
≤ enterprise. The exact values live in code rather than in this
document so they evolve with the quotas without requiring a doc
update.

### Logging

Cap rejections emit a structured log line carrying
`reason=output_cap`, `tier`, `operation`, and `cap_bytes`, so
operational dashboards can distinguish "user hit a cap" from
"converter failed". The regression guard is
`tests/test_observability_logs.py`.

### What is not capped

Currently the cap is **per file**, not aggregated across a batch.
A batch of small files that each fit under the cap can still
produce a large total response. This is listed as a known
limitation below.

---

## Transport & Headers

### TLS

FileMorph itself is HTTP-only; TLS is terminated at the reverse
proxy. The deployment template in `docs/self-hosting.md` uses
Caddy, which provisions and renews certificates automatically.

### Content Security Policy

The CSP is built in `app/main.py::_build_csp_header`, once per
profile, and each route picks its profile (`app/core/csp.py`):

- **`default`** — most pages, as described below.
- **`hybrid`** — adds `img-src blob:` for previews of files the
  browser holds: ones it processed itself, or a converted result. The
  pages with the converter (home, `/compress`, `/convert/…`) use it,
  so the result card can show a picture of an image result.
- **`local`** — for strict pages (so far the device check at
  `/device-check`, served only with `LOCAL_TOOLS_ENABLED`); also sent with every file of the
  browser engine under `/static/engine/` (it governs a file that runs
  as a worker; a module a page imports runs under that page's
  profile). The browser refuses fetch, XHR, WebSocket, EventSource,
  beacons and form posts (`connect-src 'none'`,
  `form-action 'none'`), plugins and frames. It does not stop
  navigation, pop-up windows or workers started from a script outside
  the engine mount (they run under their own profile) or WebRTC, and
  the page may still request images, scripts and styles from this
  origin: `local` keeps the app's own code from uploading, it does not
  contain a hostile script. The browser tests (`tests/browser/`, run by
  `.github/workflows/browser.yml` in Chromium and WebKit) try fetch,
  XHR, `sendBeacon`, WebSocket, EventSource and a form post on a
  `local` page and check that no request reaches the server, while the
  same probes on a `default` page do. `tests/test_engine_code.py` looks
  for those and the other channels in the engine's own code: a lint
  against slips, not a containment.

`script-src` allows the whole origin (`'self'`), not `/static/`
only: a path needs the origin written out, and behind some proxies
the app cannot know the origin the browser sees. Regression guards:
`tests/test_csp_profiles.py`. Every response carries its route's
profile, a 500 included: Starlette sends that from outside the
security-headers middleware, so the error handler sets the headers
itself. Highlights of `default`:

- `default-src 'self'` — no third-party content by default.
- `script-src 'self' 'sha256-…'` — all executable JavaScript ships
  as external `/static/js/*.js` files; there are no inline event
  handlers and no inline bootstrap. The single pinned `sha256-`
  source covers the inline JSON-LD structured-data block
  (`type="application/ld+json"`), whose bytes are derived from
  `app/core/jsonld.py` at startup so the hash can never drift from
  what the template renders. Regression guard:
  `tests/test_csp_no_unpinned_inline_scripts.py` fails the build if
  any page ships an inline executable `<script>` whose hash is not
  in its own CSP. The JSON-LD block and the text catalogue the scripts
  read (`type="application/json"`) are written with `<`, `>`, `&` and
  `'` escaped (Jinja's `htmlsafe_json_dumps`, the escaping behind
  `|tojson`), so no value can end their element; guard:
  `tests/test_script_json.py`.
- `connect-src 'self'` — extended to include `API_BASE_URL` when
  that environment variable is set, so cross-origin uploads to a
  separate API subdomain pass through the policy.
- `base-uri 'self'` — a `<base>` tag injected via XSS cannot
  repoint the page's relative URLs at an attacker origin.
- `frame-ancestors 'none'` — not embeddable in another origin.

### CORS

`CORS_ORIGINS` is an allow-list, never `*` when credentials are
sent: a `*` in the list, alone or next to other origins, turns
credentials off, and so does `null` (the origin of every sandboxed
iframe and `data:`/`file:` page). The default in `.env.example` is
`http://localhost:8000` — self-hosters set the actual production
origin(s) explicitly.

`expose_headers=["Content-Disposition"]` is set on the
`CORSMiddleware` so cross-origin client code can read the
download filename. Without it, browsers hide the header from
JavaScript and downloads silently lose their filename.

### Defensive headers

All headers below are set by `_apply_security_headers` in `app/main.py`
— from the `security_headers` middleware, and from the 500 handler,
which Starlette runs outside every middleware — with one caveat for
HSTS — see below the table.
Regression guards live in `tests/test_security_headers.py`.

| Header | Value | Purpose |
|---|---|---|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` when app-emitted (HTTPS only). filemorph.io instead serves `max-age=15552000` (6 months, no `includeSubDomains`) from the Cloudflare edge. | Force HTTPS on subsequent visits. The middleware reads `request.url.scheme` so the header is only emitted when the proxy reports `X-Forwarded-Proto: https` **and** uvicorn trusts that proxy — see the caveat below the table. |
| `X-Content-Type-Options` | `nosniff` | Prevent MIME-sniffing |
| `X-Frame-Options` | `DENY` | Defence-in-depth alongside `frame-ancestors` |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Limit referrer leakage |
| `Permissions-Policy` | `camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()` | Lock the converter site out of features it never needs; future XSS or third-party include cannot prompt the user for camera/mic/geolocation. |

**HSTS caveat.** `request.url.scheme` reports `https` only when uvicorn
accepts the proxy's `X-Forwarded-Proto`, and uvicorn trusts that header
from `127.0.0.1` alone unless `--forwarded-allow-ips` says otherwise. In
a Docker deployment the proxy reaches the container across the bridge
network, so the connection does not originate from `127.0.0.1`, the
header is discarded, and the middleware emits no HSTS. filemorph.io is
deployed this way; its HSTS therefore comes from the Cloudflare edge
rather than from this middleware. Self-hosters behind Docker are in the
same position — [`docs/self-hosting.md`](./self-hosting.md) covers
both fixes.
`tests/test_security_headers.py` exercises the middleware directly and
does not cover this deployment-level condition.

### Network-layer change discipline

A change that introduces a new cross-origin endpoint or upload
route must audit four hardening points in the same commit — CSP
`connect-src`, `CORS_ORIGINS`, `expose_headers`, and the
`.env.example` plus self-hosting docs. Regression tests in
`tests/test_batch_ui_sanity.py` enforce two of those checks
mechanically.

### Historical findings addressed in this area

- **PT-003 (High).** The previously broken combination of
  `allow_origins=["*"]` with `allow_credentials=True` was
  replaced by the `CORS_ORIGINS` allow-list described above.
- **PT-004 (High).** Internal exception details no longer reach
  the client — the global error handler returns a generic
  message and logs the stack trace server-side.
- **PT-005 (High).** The defensive headers in the table above
  were absent in the audited revision and were added in
  `app/main.py`'s middleware stack.

---

## Data Privacy

### File data

- Files are decoded into `BytesIO` in memory; nothing is written
  to disk under the original filename.
- Where a temp path is needed for a multi-step pipeline, the path
  uses a `fm_`-prefixed directory and a UUID stem.
- The upload is deleted as soon as the result exists, together with the
  web framework's own copy of it. Cleanup removes the request's temp
  dir, with the result, when the response ends — sent in full or cut
  off — and in the request's `finally` block when the conversion fails.
  LibreOffice and Ghostscript keep their own temporary files in that
  dir, or in an `fm_`-prefixed one of their own.
- A startup sweep, plus a periodic background sweep
  (`TEMP_SWEEP_INTERVAL_MINUTES`, default 10 min), removes any
  `fm_`-prefixed directory older than `TEMP_SWEEP_MAX_AGE_MINUTES`
  (default 10 min) — defence in depth for the case where a worker
  was killed before its `finally` could execute.
- Image conversions and compressions strip EXIF / XMP / IPTC
  metadata (GPS coordinates, camera serial, photographer name,
  capture timestamps) by default — see
  [`app/converters/_metadata.py`](../app/converters/_metadata.py).
  ICC colour profiles are preserved so wide-gamut workflows are
  not visibly desaturated. A profile describes the colour space.
  A display profile (a macOS screenshot's, say) can name the
  monitor — make, model, and in Apple's `mmod` tag its serial
  number — and carry a profile name its user chose; never the
  place or the capture time. One over 4 MB is dropped (print
  profiles stay under about 2 MB; a larger one would only cost
  encode time). The resolution (dpi) stays as well: it is the
  size on paper — a fax's non-square pixels — not personal data.
  There is no per-request opt-out: a caller who
  needs metadata kept holds the original. When compressing would
  not make a JPEG, PNG or WebP smaller, the original comes back
  instead (`original=kept`), put together anew from the parts of
  the picture — see
  [`app/converters/_lossless_strip.py`](../app/converters/_lossless_strip.py):
  metadata, thumbnails and other parts are left out (a file with
  a part it can't judge keeps the re-encode), the colour profile
  follows the rules above, and the decoded picture is checked to
  be unchanged. The coded image data and a JPEG's tables are
  copied as they are, so — unlike a re-encode — bytes hidden inside
  them stay; no camera or editor writes metadata there.
- Video conversions and compressions copy no metadata from the
  source — no container or stream tags (location, device, capture
  time) and no chapters — see
  [`app/converters/_ffmpeg.py`](../app/converters/_ffmpeg.py).
  Rotation is kept: it is applied to the frames, so portrait clips
  stay upright. Audio conversions keep only the music tags (title,
  artist, album artist, album, track number, genre, the year of the
  date) and drop every other tag, cover art and chapters.
- Successful conversion and compression responses carry an
  `X-Output-SHA256` header — a streaming SHA-256 of the bytes the
  client receives. The same hash lands in the audit-log payload
  (`output_sha256`), so an external auditor can verify the file
  they hold matches the attestation FileMorph made at the moment
  of conversion. This is the integrity-anchor that turns the
  audit-log hash chain (NEU-B.1) into something a downstream
  workflow (GoBD-archival, beA-Anhang-Trail, eDiscovery) can act
  on without trusting the application path.
- Each audit entry records its hash format (`hash_version`), and
  `app/core/audit.py` specifies each format; the current one covers the
  event type, the UTC timestamp, the payload and the previous entry's
  hash. The account ID stays outside the hash so that account deletion
  can clear it. `VERIFY_CHAIN_SQL` in `app/core/audit.py` checks the
  whole chain in plain Postgres SQL (Postgres 16 or later).
- Audit entries are kept for three years. Once a day the application
  deletes the expired ones except the newest, which stays as the start
  of the chain until a younger entry expires (`delete_expired_events` in
  `app/core/audit.py`). That is the only deletion the append-only
  trigger allows, and it refuses TRUNCATE (Migration 015). Each run
  records how many entries it deleted as an entry of its own; the chain
  checks accept the oldest entry's link to a deleted one only when such
  a record names that link and was written about three years after the
  entry.
- `RETENTION_HOURS` is an informational knob (default `0` =
  ephemeral by design; the Cloud edition's published privacy
  position). Compliance-edition self-hosters who plan to use the
  reserved `FileJob.expires_at` column for a future storage-key
  pipeline set it to the value their privacy policy declares.

### Account data (Cloud Edition)

- Email and bcrypt-hashed password live in Postgres (`users`
  table).
- Passkeys live in `passkeys`: credential ID, public key, name, when
  added and last used.
- API keys live as SHA-256 hashes in `api_keys`.
- Original filenames are not persisted. The `usage_records` table
  records only an operation type, byte counts, and a timestamp. The
  audit log keeps the metadata of each single-file convert/compress —
  format (or format pair), byte counts, tier, data-classification
  label, and the output SHA-256 as `output_sha256` (see "File data"
  above); that hash is the verification anchor the audit trail is built
  on, not a record of the file's contents. The audit log records no IP
  address.
- **Self-service account deletion** lives at `DELETE
  /api/v1/auth/account` (Art. 17 GDPR), fully self-service on both
  paths: a last-active-admin guard returning 409, three-field
  re-confirmation (`password`, `confirm_email`,
  `confirm_word="DELETE"`) with every refusal for the password or the
  address in the audit log (`auth.account_deletion.failure`),
  and a confirmation email after commit (204 on success). Free /
  never-paid accounts get a full hard-delete: `api_keys` and
  `passkeys` rows are removed, and `file_jobs` and `usage_records`
  actor IDs are nulled (analytics integrity preserved).
  Accounts that have ever touched Stripe take the restricted
  **tax-retained** path instead: any active subscription is
  cancelled first (a Stripe error aborts the whole request with 500
  and leaves the account unchanged), then the `users` row is kept
  with only `email` / `stripe_customer_id` / `tier` / `created_at`
  surviving, for the HGB §257 / AO §147 ten-year retention window
  (permitted under Art. 17(3)(b) GDPR) — see
  [`gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md)
  § 5.B for the design.

The full data-flow analysis, including the sub-processor list
(Cloudflare for DNS and as the edge proxy that terminates TLS, Stripe for
payments, Zoho for transactional email), lives in
[`gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md).

---

## Operational Hardening (Self-Hoster Checklist)

The application's defences depend on the deployment configuration
to be effective. The following list is grouped by importance.

### Mandatory

1. **Set `CORS_ORIGINS` to your actual origin.** Never leave it
   empty, never set it to `*`, never include scheme variants you
   do not actually serve. The default in `.env.example` is a
   localhost placeholder for development.
2. **Run behind a reverse proxy.** Do not expose Uvicorn directly
   to the public internet. Caddy and nginx are both well-trodden
   choices; the deployment template in `docs/self-hosting.md`
   uses Caddy.
3. **Configure trust-proxy correctly.** The rate limiter keys on
   `request.client.host` — `get_remote_address` reads the socket
   peer only, never the `X-Forwarded-For` header itself. uvicorn
   rewrites that value from `X-Forwarded-For`, but only when the
   peer is covered by `FORWARDED_ALLOW_IPS` (default
   `127.0.0.1`). Under Docker the proxy reaches the container
   across the bridge network, so the default never matches and
   **every request keys to the same bridge-gateway address — all
   visitors share one budget per IP-counted endpoint (10
   conversions per minute for everyone, five logins per minute
   for everyone).** Set
   `FORWARDED_ALLOW_IPS` to your proxy's address as the container
   sees it; this is the same knob as "HSTS behind Docker" in
   [`docs/self-hosting.md`](./self-hosting.md). Never `*`:
   uvicorn then takes the leftmost, client-supplied hop and the
   key becomes forgeable through your proxy. Pair it with
   proxy-side `set_real_ip_from` (nginx) or `trusted_proxies`
   (Caddy) so the proxy does not pass a client-supplied
   `X-Forwarded-For` through in the first place. If a CDN sits in
   front of your proxy, the proxy must also take the visitor's
   address from the CDN's header (for Cloudflare,
   `CF-Connecting-IP`), and only for requests from the CDN's
   address ranges — otherwise every visitor keys to a CDN edge
   address. An IPv6 client counts per /64 network (`ip_key` in
   `app/core/rate_limit.py`), the block one connection usually
   gets, so switching addresses inside it keeps the same budget;
   a connection with a larger block (/56, /48) still gets one
   budget per /64 in it, except on sign-in (with a password or a
   passkey), registration, finishing a registration from its link,
   a password reset request and the contact and cancellation forms,
   which also count per /48 (and sign-in with a password per email
   address). IPv4 visitors who reach the app through an inbound
   IPv4-to-IPv6 translator (SIIT-DC, NAT46) arrive from one /64 and
   share one budget, unless a proxy in front passes on their own
   address.
4. **Use a strong `JWT_SECRET` (Cloud Edition).** Minimum 32
   bytes of cryptographic randomness. Rotation invalidates all
   active sessions, which is the desired behaviour after a
   suspected compromise. With `DATABASE_URL` set, the app refuses
   to start when `JWT_SECRET` is shorter than 32 characters or one
   of the placeholders published in this repository; that check
   cannot judge randomness, so generate the value (e.g.
   `secrets.token_urlsafe(32)`).
5. **`pip-audit -r requirements.lock` is a blocking gate in CI.**
   The lockfile is audited rather than `requirements.txt` because it
   is what the image installs: every direct and transitive Python
   dependency, pinned to an exact version and hash. It is checked
   against PyPI's advisory feed and against OSV, and the three lockfiles
   CI installs its own tools from (`requirements-uv.lock`,
   `requirements-sbom.lock`, `requirements-browser.lock`) are audited
   the same way.
   Every CI run fails the build on any finding it cannot ignore. If
   an upstream advisory is genuinely unfixable, add the ID to
   `--ignore-vuln` in `.github/workflows/ci.yml` with a comment
   naming the package and reason — never silence the whole step.
   Self-hosters running an out-of-tree fork should recompile
   `requirements.lock` whenever they change `requirements.txt` (see
   "Reproducible builds" in [`docs/self-hosting.md`](./self-hosting.md))
   and run `pip-audit -r requirements.lock`, once more with `-s osv`,
   on the same cadence as their dependency updates.

### Recommended

6. **Run the container as a non-root user.** The provided
   Dockerfile does this; verify in any custom build. Keep the
   restrictions `docker-compose.yml` adds (all capabilities
   dropped, `no-new-privileges`, a cap on processes and threads,
   no core dumps); the systemd unit in
   [`docs/self-hosting.md`](./self-hosting.md) runs the app as a
   non-root user of its own with `NoNewPrivileges=`, the same cap and
   no core dumps. In a custom build, keep the app's code owned by
   root, as the provided Dockerfile does: `appuser` needs write access
   to `/app/data` only. On Linux the process that loads `app/main.py`
   makes itself non-dumpable, so run it as the only server process, as
   the image and the systemd unit do — in the image under tini, which is
   non-dumpable too. The image brings its own init, so leave Docker's
   off: no `docker run --init` or `init: true` in Compose, and
   `init: false` (`docker run --init=false`) where the daemon's
   `daemon.json` turns it on for all containers. It would run ahead of
   tini as PID 1 with the container's environment, which other processes
   of the container's user could read. Keep the health check as
   `docker-compose.yml` has it, curl in exec form (`["CMD", "curl", …]`)
   with all capabilities dropped: a shell form (`CMD-SHELL`, a plain
   string, `docker run --health-cmd`) starts a shell the container's user
   can read, with the container's environment. A debugger or profiler
   that attaches to the app (gdb, py-spy) needs root — in a container,
   root with the `SYS_PTRACE` capability.
7. **Add an upload size cap at the proxy.** The application
   enforces per-tier caps, but a proxy-level cap (in Caddy:
   `request_body { max_size 100MB }`) trims malicious requests
   earlier and avoids the application even decoding them.
8. **Throttle authentication endpoints.** The app limits
   `/auth/login` per IP, per IPv6 /48 and per email address, and
   `/auth/passkey-login` per IP and per IPv6 /48, each instance in
   its own memory; fail2ban, Caddy's rate-limit module, or nginx's
   `limit_req` against both add a layer in front of it that also
   spans several instances. How often the app refuses a sign-in is
   counted per day and shown in the cockpit.
9. **Encrypt Postgres backups at rest** (Cloud Edition).
   Backups contain bcrypt-hashed passwords and API-key hashes;
   neither is reversible, but both are sensitive in aggregate. The
   public keys of passkeys in them sign nobody in.

### Cloud Edition specific

10. **Rotate the Stripe webhook secret on suspicion.** Webhooks
    are signed with that secret; rotation invalidates any
    intercepted webhook URL.
11. **Keep SMTP credentials in environment, not in `.env`
    committed to a repo.** `.env.example` is the template.
12. **Run the app without the database superuser.** By default the
    Cloud overlay's app logs in as the superuser, which can run
    programs in the database container; `self-hosting.md` ("Without
    the database superuser") switches it to a role of its own.

---

## Known Limitations

These are documented gaps, not defects. Each is shipped as-is
because the trade-off is intentional or because the fix is on the
backlog.

### Single-instance rate limiting

The slowapi limiter (`app/core/rate_limit.py`) uses in-memory
storage. A multi-instance deployment will give each worker its
own bucket, multiplying the effective ceiling. The replacement is
an external Redis backend, which is not currently installed.
Single-instance deployments are not affected, though a restart
starts every count afresh.

### Failed sign-ins can hold up the owner's sign-in

Failed sign-ins count per email address
(`app/core/login_budget.py`), so whoever keeps guessing at an
address holds up its owner's new sign-ins while they go on and for
up to 15 minutes after. Passkeys, API keys and sessions already
signed in keep working. A password reset ends the wait unless the
guessing goes on, and it also ends every existing sign-in and removes
the account's passkeys. The trade-off is
intentional: telling the owner's browser apart from a guesser's
would take a sign-in marker that stays in the browser after
sign-out, and FileMorph keeps none.

### Stripe webhook coverage

The webhook handler dispatches on `customer.subscription.created`,
`customer.subscription.updated`, `customer.subscription.deleted` (tier
reverts to Free) and `invoice.payment_failed` (sends the debounced
dunning email). `checkout.session.completed` and
`invoice.payment_succeeded` are not handled — the subscription events
above already carry the tier change, so a successful checkout or
renewal doesn't need a separate handler to take effect.

### Email verification

Where the server sends mail (SMTP set up), registering creates no
account: `POST /auth/register` answers every address with the same
`202` and mails a new address a sign-up link, the owner of a taken
one a note that the account exists, so the answer does not tell
whether an address has an account. The link carries a JWT with the
address (`eml` claim, 24-hour TTL); `POST /auth/complete-registration`
with it and a password creates the account, its address confirmed.
Without SMTP no link could arrive: the account is created at once, its
address unconfirmed, and `POST /auth/register` answers `409` for a
taken address. An unconfirmed address is confirmed with a
verification link, a JWT bound to the email at issuance (`eat` claim,
7-day TTL) — a later email change silently invalidates the link
without a per-token DB row. `POST /auth/verify-email` and
`POST /auth/resend-verification` land the result. Because registering
mails whatever address is typed in, registration, `resend-verification` and `forgot-password` together
send at most 10 emails to one address in 24 hours
(`app/core/mail_budget.py`); a new IP address, or deleting the account
and registering again, starts no new count. Verification is **not**
currently a gate on log-in; verified state is recorded on `users.email_verified_at`
and is available to features that need it (e.g. billing flows).
Operators who want a hard log-in gate add the check in
`get_current_user` before this lands as a default.

### Metrics endpoint is unauthenticated by design

`GET /api/v1/metrics` exposes Prometheus exposition (request
counts, latency histograms, per-format conversion counters) when
`METRICS_ENABLED=true` (the default). Like every Prometheus
target it carries **no authentication** — the standard pattern is
to keep the endpoint reachable only from the scraper, not the
public internet. Self-hosters **must** restrict it at the reverse
proxy. Caddy example:

```caddyfile
filemorph.example.com {
  @metrics path /api/v1/metrics
  handle @metrics {
    # Allow only the Prometheus host; everyone else gets 403.
    @notprom not remote_ip 10.0.0.0/8 127.0.0.1
    respond @notprom 403
    reverse_proxy localhost:8000
  }
  reverse_proxy localhost:8000
}
```

The endpoint never emits file contents, user identifiers, or
secrets — only aggregate counters and timings — so an accidental
exposure leaks operational shape, not personal data. Set
`METRICS_ENABLED=false` to remove the endpoint entirely on
single-tenant deployments that don't run Prometheus.

### Grafana dashboards / alerting not yet wired

The `/api/v1/metrics` endpoint exists, but the Prometheus +
Grafana stack that scrapes it (scrape config, dashboards-as-code,
alert rules for uptime / error-rate / p95 latency) lives in the
private `filemorph-ops` repo and is tracked as a follow-up. Until
it is deployed there is no alerting on rate-limit hits, error
rates, or latency percentiles: the requests a route's limit refuses
are counted per day and the refused sign-ins shown in the cockpit, but
nothing raises an alert on them. Treat the dashboard/alert layer as
a prerequisite for running the metrics endpoint unattended in
production — wire your own scrape + alerting stack against the
metric families in [`self-hosting.md`](./self-hosting.md#monitoring--metrics)
until then.

### API key in browser localStorage (PT-010)

The web UI persists the API key in `localStorage` so users do not
re-enter it on each visit. An XSS that bypasses the CSP could
read it. The CSP is the primary defence; the trade-off is
documented in the pentest report and accepted.

### Output cap is per-file, not per-batch

Bandwidth amplification is bounded per file, not aggregated
across the files in a batch upload. A batch designed to scrape
the per-file cap many times over could still produce a large
total egress. An aggregate cap is on the backlog.

### CSV formula guard follows the commas

The apostrophe XLSX → CSV and JSON → CSV put in front of formula text
guards each cell as the file's commas separate it; text inside a cell
stays as it is. A program that splits a CSV at another character, such as
Excel opening it by double-click under regional settings with the
semicolon as list separator (the default in Germany and most regions that
write decimals with a comma), reads cells the guard does not cover; formula
text at their start can run as a formula. "Formulas in table output"
above says how to open such a file instead.

### No published PGP key for encrypted reports

`security@filemorph.io` accepts plain email; encrypted mail is
welcome on request — see [`SECURITY.md`](../SECURITY.md) for the
current disclosure channel. The maintainer public keys in
[`release-signing.md`](./release-signing.md) verify release signatures;
for an encrypted report, ask for a key at the same address, as
`SECURITY.md` says.

### No public bug-bounty programme

Reports are welcomed and acknowledged (see "Disclosure" below),
but monetary rewards are not offered.

---

## Disclosure & Update Process

### Reporting a finding

See [`SECURITY.md`](../SECURITY.md) for the current disclosure
channel, or send email directly to `security@filemorph.io`. Plain
email is acceptable; encrypted mail is welcome — request a PGP key
at the same address.

In the report, please include:

- A description of the issue and where in the code or live
  service it manifests.
- The version or commit you tested against.
- A proof of concept where possible. A code snippet or
  request-trace is enough; full exploit code is appreciated but
  not required.
- Your preferred attribution (real name, handle, or anonymous).

### Service-level expectations

| Stage | Target |
|---|---|
| Acknowledgement | Within 72 hours |
| Initial triage | Within 7 days |
| Patch and disclosure | Within 90 days |

The 90-day window is the industry-standard expectation; severe
findings are typically patched faster.

### Out of scope

- Denial-of-service tests against `filemorph.io`.
- Social-engineering of maintainers or contributors.
- Findings on abandoned branches.
- Issues that depend on a compromised end-user device (e.g. an
  attacker who already has shell access).

### CVE history in dependencies

Two dependency CVEs were addressed by raising the minimum version in
`requirements.txt`. The image installs the versions pinned in
`requirements.lock`, and the blocking `pip-audit -r requirements.lock`
gate fails the build if a pinned version is still affected:

| CVE | Affected dependency | Fix |
|---|---|---|
| CVE-2024-28219 | Pillow &lt; 10.3.0 (heap buffer overflow in `_imagingcms`) | `Pillow>=10.3.0` |
| CVE-2024-53981 | python-multipart &lt; 0.0.18 (ReDoS in boundary parsing) | `python-multipart>=0.0.18` |

Self-hosters who fork this repository should recompile
`requirements.lock` after updating dependencies and re-run
`pip-audit -r requirements.lock`, once more with `-s osv` — the
lockfile, not `requirements.txt`, is what the image installs.

### Accepted advisories

One Python advisory is currently allow-listed in CI. A finding that is
genuinely unfixable upstream and not reachable here is allow-listed
with `--ignore-vuln` in `.github/workflows/ci.yml` and its weekly copy
`.github/workflows/deps-latest.yml`, with its reasoning next to the
`pip-audit` step and a row here naming the reason and when to
re-evaluate it:

| Advisory | Affected component | Reason | Re-evaluate |
|---|---|---|---|
| CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9) | Pillow 13.0.0 (`requirements.lock`) | Moderate (CVSS 4.0 5.7); `ImageMath` checks its integer division and modulo for a zero divisor but not for `INT32_MIN` divided by `-1`, which raises a hardware exception and ends the process. No Pillow release fixes it yet. Not reachable here: FileMorph never calls `ImageMath`, Pillow 13.0.0 calls it nowhere itself, and neither does any other locked package that imports Pillow; `tests/test_supply_chain_hygiene.py` fails if FileMorph starts calling `ImageMath` or the lockfile moves off Pillow 13.0.0 while the ignore stands. Added 2026-12-22 | 2027-01-21 and at each release (Medium in [`docs/patch-policy.md`](./patch-policy.md)); dropped with the first Pillow release that fixes it |

The vendored browser code is checked against OSV by
`scripts/check_vendor_advisories.py`. Its `ACCEPTED` list holds these
advisories, each for one version and only until its review date:

| Advisory | Affected component | Reason | Re-evaluate |
|---|---|---|---|
| GHSA-qm7q-q8h9-jg8q | DOMPurify 3.4.17, bundled in Swagger UI 5.34.1 (`/docs`) | Moderate; needs DOMPurify's `SAFE_FOR_TEMPLATES` option and a template engine that compiles the sanitized DOM. Swagger UI's only `sanitize()` call leaves the option off and inserts the result via React's `dangerouslySetInnerHTML`; `/docs` runs no template engine | 2027-02-26, or earlier with the first Swagger UI release that bundles DOMPurify 3.4.18 or later; none does yet (5.36.0 still ships 3.4.17). The date allows for a winter pause like the last one, when Swagger UI released nothing from 2025-12-11 to 2026-02-16 |
| GHSA-hrxw-jjj6-2g2j | DOMPurify 3.4.17, bundled in Swagger UI 5.34.1 (`/docs`) | High; a `SAFE_FOR_TEMPLATES` bypass through a nested `<form>`, the variant of GHSA-qm7q-q8h9-jg8q that still works on DOMPurify 3.4.18, which fixed that advisory; 3.5.0 and later fix it. Like the row above it needs that option and a template engine that compiles the sanitized DOM; Swagger UI's only `sanitize()` call leaves the option off and also forbids `<form>`, and `/docs` runs no template engine. The 30 days `docs/patch-policy.md` sets for High apply to confirmed issues; review found none reachable here, and no Swagger UI release ships the fix yet | 2027-02-26, or earlier with the first Swagger UI release that bundles DOMPurify 3.5.0 or later; none does yet (5.36.0 still ships 3.4.17). One such release clears both rows |

The explorer at `/docs` renders only this server's own `/openapi.json`;
`tests/test_api_docs_page.py` keeps the options that could change that out
of `api-docs.js` and lets the page load no script besides the Swagger UI
bundle and `api-docs.js`.

### Update cadence

- `pip-audit -r requirements.lock` runs in CI as a blocking gate
  (Operational Hardening, item 5) and weekly in `deps-latest`.
- `scripts/check_vendor_advisories.py` checks the vendored browser code
  against OSV, as a blocking gate in CI and weekly in `deps-latest`.
- Dependabot checks for updates and opens PRs for them: weekly for the
  Python requirements and GitHub Actions, every weekday for the Docker
  base image (`.github/dependabot.yml`). It does not touch
  `requirements.lock`, so a Python update reaches the image once the
  lockfile is recompiled (`deps-lock` workflow).
- Code-level security fixes are released on the same cadence as
  feature releases — there is no separate security-only release
  channel today.

---

## Source code anchors referenced in this document

For readers who want to jump directly to the code:

| Concern | File |
|---|---|
| API-key hashing and verification | `app/core/security.py` |
| Password hashing and JWT issuance | `app/core/auth.py` |
| Passkeys: the checks, the routes, the challenges | `app/core/passkeys.py`, `app/api/routes/passkeys.py`, `app/core/tokens.py` |
| Rate limiter | `app/core/rate_limit.py` |
| Account emails per address | `app/core/mail_budget.py` |
| Failed sign-ins per address | `app/core/login_budget.py` |
| Counting refused requests | `app/core/rate_limit.py` (`rate_limit_exceeded`, `count_refusal`) |
| Magic-byte deny-list | `app/core/processing.py` (`BLOCKED_MAGIC`); enforced in `app/api/routes/convert.py`, `compress.py`, `pdf_pages.py` + `ai.py` |
| Image-format allow-list | `app/core/image_hardening.py` (`IMAGE_INPUT_FORMATS`, `open_image`) |
| Audio/video demuxer and decoder allow-lists, frame size limit | `app/converters/_ffmpeg.py` (`INPUT_DEMUXERS`, `INPUT_DECODERS`, `MAX_PIXELS`, `media_input`) |
| ffmpeg's time, memory, CPU-time and file size limits | `app/converters/_ffmpeg.py` (`media_time_limit`, `run_ffmpeg`), `app/converters/_limited_exec.py` |
| Ghostscript's time, memory, CPU-time, file size and temporary-file limits | `app/converters/_ghostscript.py` (`rerender_to_pdfa`), `app/converters/_limited_exec.py` |
| WeasyPrint SSRF hardening | `app/converters/document.py` (search `_deny_url_fetcher`) |
| Office image: hardened LibreOffice subprocess env | `app/converters/document.py` (search `_soffice_child_env`) |
| Security headers (HSTS, Permissions-Policy, CSP, etc.) | `app/main.py::_apply_security_headers`, called by the `security_headers` middleware and `server_error_handler` |
| CSP and CORS middleware | `app/main.py::_build_csp_header`, profiles in `app/core/csp.py` |
| Browser-engine delivery (tree hash, MIME type, `local` CSP) | `app/core/engine.py` |
| `local` CSP in real browsers (Chromium, WebKit) | `tests/browser/`, `.github/workflows/browser.yml` |
| Per-tier quotas and output cap | `app/core/quotas.py` |
| Filename sanitisation | `app/core/utils.py::safe_download_name` |
| Auth resolution (Bearer + API key) | `app/api/routes/auth.py::get_optional_user` |
| Bandwidth-cap regression test | `tests/test_bandwidth.py` |
| Structured-logging regression test | `tests/test_observability_logs.py` |
| Auth-resolution regression test | `tests/test_upload_auth_resolution.py` |

---

*Last revised 2026-12-22. The findings synthesised here are
sourced from the static code review dated 2026-04-19 and the
current state of the repository. The 2026-09-28 revision corrects
drift against the code: the account-deletion section now reflects
the shipped tax-retained deletion path (no longer a 409 refusal),
the Stripe webhook coverage table matches what is actually wired,
the audit-log paragraph acknowledges the persisted output-hash
attestation, and the accepted-advisories table lists the
CVEs currently allow-listed in CI; the 2026-10-06 revision adds
CVE-2026-85394 (`python-jose`); the 2026-10-08 revisions add
CVE-2026-106443 (`weasyprint`) and the office-image LibreOffice
subprocess hardening, and drop CVE-2026-85394 and PYSEC-2026-1325
with the move from `python-jose` to PyJWT; the 2026-10-09 revision
drops CVE-2026-55073 and CVE-2026-106443 with the upgrade to
WeasyPrint 70, which leaves no advisory allow-listed; the 2026-10-20
revision adds the OSV check of the vendored browser code and its two
accepted DOMPurify advisories (GHSA-6688-9rhm-gjv2,
GHSA-p98j-92pf-mc4p); the 2026-10-23 revision accepts three more
(GHSA-c6gr-qvv4-5v3f, GHSA-cg2g-xh64-v4q7, GHSA-mrv2-3pqr-j5jr), which no
Swagger UI release fixes yet; the 2026-10-24 revision has the pip-audit
gate ask OSV as well and cover the lockfiles of CI's own tools; the
2026-11-04 revision drops the five DOMPurify advisories with Swagger UI
5.34.1 (DOMPurify 3.4.17), which leaves none accepted; the 2026-12-03
revision accepts GHSA-qm7q-q8h9-jg8q, which no Swagger UI release fixes
yet, against that DOMPurify 3.4.17 until 2026-12-31; the 2026-12-05
revision moves that date to 2027-02-26 and accepts GHSA-hrxw-jjj6-2g2j
(High), which no Swagger UI release fixes either, until the same date;
the 2026-12-22 revision allow-lists CVE-2026-137940 (`pillow`), which no
Pillow release fixes yet.*
