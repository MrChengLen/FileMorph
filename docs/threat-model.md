# Threat Model (STRIDE)

This document maps the STRIDE threat categories onto FileMorph's actual
controls and code anchors. It is the procurement-reviewer companion to
[`security-overview.md`](./security-overview.md): if the security overview
answers *what FileMorph does*, this file answers *what threats those
defences are aimed at*.

The model covers the application layer. Operating-system, container-runtime,
and reverse-proxy threats are the operator's responsibility — see
[`self-hosting.md`](./self-hosting.md) for the operational hardening
checklist that closes those.

## Scope

Threat-modelled assets:

- User-uploaded file content (in transit and during in-memory processing).
- User credentials (passwords, API keys, JWT session tokens — Cloud Edition).
- Account metadata (email, subscription tier, billing identifiers — Cloud Edition).
- Audit-relevant operational data (admin actions, structured logs).

Out of scope:

- Operating-system multi-tenant isolation (one-instance-per-tenant is the
  recommended pattern; see *Architecture*).
- Side-channel leaks inside Pillow / WeasyPrint / ffmpeg.
- Compromised client devices (XSS bypassing CSP, malware on the user's
  machine).
- Operator-level threats (rogue admin, hosting-provider compromise).

## STRIDE table

| Category | Concrete threat | Mitigation | Code / doc anchor | Residual risk |
|---|---|---|---|---|
| **S — Spoofing** | API caller pretends to hold a key they do not possess. | SHA-256-hashed key stores; the key file is compared in constant time via `hmac.compare_digest`, per-user keys are looked up by hash (revoked keys rejected). | `app/core/security.py::validate_api_key`, `::find_active_api_key` | None known. A lookup-timing leak could reveal at most a stored hash, useless without a preimage of a 256-bit random key. |
| **S — Spoofing** | Login as another user via stolen / replayed credential. | bcrypt password hash with adaptive cost; short-lived 15 min JWT access token + 30 day refresh token. | `app/core/auth.py::hash_password`, `create_access_token` | A leaked refresh token grants 30 days of access — operators should rotate `JWT_SECRET` on suspicion (invalidates all sessions). |
| **S — Spoofing** | Rate-limit bypass via spoofed `X-Forwarded-For`. | The rate limiter keys on `request.client.host` (slowapi's `get_remote_address`), never the header directly; uvicorn only substitutes that value from `X-Forwarded-For` when the peer is covered by `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). Setting it to `*` reopens the spoof. | [`self-hosting.md` § HSTS behind Docker](./self-hosting.md#hsts-behind-docker), PT-006 anchor in security-overview | Self-hoster misconfiguration. CI-level guard not possible — operational hardening item. |
| **S — Spoofing** | Rate-limit bypass by switching IPv6 addresses. | An IPv6 client counts per /64 network, the block one connection usually gets, so a new address inside it keeps the same budget; an IPv4 address in IPv6 form (`::ffff:`) counts as that IPv4 address. Sign-in, registration, finishing a registration from its link, a password reset request and the contact and cancellation forms also count per /48, at four times their own limit. | `app/core/rate_limit.py::ip_key`, `::client_site_key` | On the other routes a connection with a larger block (/56, /48) still gets one budget per /64 in it, and on those six a block larger than a /48 one per /48. Clients that share one /64 (an office network, public Wi-Fi, some hosting providers) share one budget, as behind one IPv4 address; on the six routes everyone in one /48 shares its budget — several households of one provider, a mobile carrier's customers, an office site, an internal network. |
| **S — Spoofing** | Password guessing against one account from many IP addresses (a botnet, a large IPv6 block). | Failed sign-ins count per email address, wherever they come from: after 10 in the 15 minutes from the first, the address is refused, with the right password too, until the 15 minutes are over. An address without an account counts the same way, so the answer never tells whether it has one; a successful sign-in or a password reset starts the count afresh. Counted under a keyed hash of the address as the sign-in looks it up, with A–Z in lower case: an address is one account whatever the case of A–Z and has one count; a `+tag`, a dot or another domain is another account with a count of its own. Each refusal is counted per day and shown in the cockpit; the first of an address in 15 minutes goes to the audit log as `auth.login.refused`, without the address. | `app/core/login_budget.py` | At most 10 guesses per account per window of 15 minutes from its first attempt. Accepted on purpose: whoever keeps guessing at an address holds up its owner's new sign-ins for as long as they go on and up to 15 minutes after they stop. Telling the owner's browser apart from a guesser's would take a sign-in marker that stays in the browser after sign-out, and FileMorph keeps none. API keys and sessions already signed in keep working; a sign-in still ends 30 days after login. A password reset ends the wait unless the guessing goes on, and it ends every existing sign-in; whoever has also used up the address's account emails for the day holds back the reset email too (account emails per address, below). The count is in memory: a restart starts it afresh, and several instances count separately. |
| **S — Spoofing** | An account registered for someone else's address: the registrant holds it before the owner signs up (pre-account hijacking), or keeps the owner from signing up. | Where the server sends mail, `/register` creates no account: it mails a link to the address, and only `/complete-registration` with that link (signed, valid 24 hours) creates the account, with the address confirmed. The link's page shows the address the account is for, so whoever is handed a link for someone else's address sees it before choosing a password. | `app/api/routes/auth.py::register`, `::complete_registration`, `app/core/tokens.py::create_signup_token` | Without SMTP no link could arrive: the account is created at once and its address stays unconfirmed (`email_verified: false`), so anyone can register any address there. Whoever reads the inbox can use the link for 24 hours, again after deleting the account it made. A link for an address that only looks like the reader's (`rn` for `m`, or a letter from another alphabet) can pass unnoticed: the page shows the address but cannot compare it with the reader's own. |
| **T — Tampering** | Malicious upload (PE, ELF, shell, PHP) reaches a converter. | Magic-byte deny-list rejects the request before any decoder runs; HTTP 400 returned. | `app/core/processing.py` (`BLOCKED_MAGIC`), enforced in `app/api/routes/convert.py`, `compress.py`, `pdf_pages.py` + `ai.py` | None known for the listed prefixes. |
| **T — Tampering** | Path traversal via filename injection. | Filenames never used as filesystem paths; UUID stems under a `fm_`-prefixed scratch dir. | `app/api/routes/convert.py` (temp-dir handling), PT-001 anchor | None known. |
| **T — Tampering** | Header injection via filename in `Content-Disposition`. | `safe_download_name()` strips control, format and path characters; `content_disposition()` writes the header in ASCII, a name beyond it RFC 8187-encoded. | `app/core/utils.py::safe_download_name`, `::content_disposition`, PT-013 anchor | None known. |
| **T — Tampering** | SSRF via WeasyPrint URL fetching. | `url_fetcher=_deny_url_fetcher()` denies every external fetch in WeasyPrint. | `app/converters/document.py::_deny_url_fetcher`, PT-008 anchor | Operator must not patch this out — documented as a do-not-disable hardening item. |
| **R — Repudiation** | User denies having performed a billable conversion. | Structured JSON logs record `operation`, `src_format`, `tgt_format`, `file_size_bytes`, `duration_ms`, `success` per request. | `app/core/logging_config.py` | Tamper-evident SHA-256 hash-chain audit log implemented (`app/core/audit.py`): each `record_hash` chains the previous, so altering an old row breaks every following one. |
| **R — Repudiation** | Admin denies having performed a privileged action. | Cockpit actions (tier changes, role changes, deactivations) are logged with admin user-id, target user-id, and the change, and recorded in the SHA-256 hash-chained audit log (`app/core/audit.py`): old and new value, the admin and the changed account each named by account ID in an entry of its own. With `AUDIT_FAIL_CLOSED`, a change that cannot be recorded is not made. | `app/api/routes/cockpit.py::_record_change` | Without `AUDIT_FAIL_CLOSED` a failed audit write does not stop the change; the application log still records it. The entries are written before the change commits: a commit that fails after them leaves entries for a change that was not made, and an entry naming the account that no change entry names means the change entry failed. |
| **I — Info disclosure** | Internal exception details leak via API error response. | Global error handler returns a generic message; stack traces stay in server logs only. | `app/main.py::server_error_handler`, PT-004 anchor | None known. |
| **I — Info disclosure** | File contents written to disk under attacker-controlled name. | Files decoded into `BytesIO`; UUID-stem temp paths if disk is needed; `finally`-block cleanup; startup sweep for stale `fm_*` dirs >10 min. | `app/api/routes/convert.py`, `app/main.py::lifespan` | Temp dir contents during the converter run could be read by a co-tenant on a multi-tenant host — out of scope (one-instance-per-tenant pattern). |
| **I — Info disclosure** | Cross-origin JavaScript reads response headers it should not. | Strict CORS allow-list (never `*` with credentials); `expose_headers` listed explicitly. | `app/main.py` middleware, PT-003 anchor | None known. |
| **I — Info disclosure** | Inline `<script>` exfiltrates data via XSS. | CSP `default-src 'self'`, `script-src 'self' 'sha256-…'` pinning the only allowed inline block. | `app/main.py::_build_csp_header`, PT-005 anchor | API-key in `localStorage` is readable by any same-origin script (PT-010) — accepted trade-off, documented under *Known Limitations*. |
| **I — Info disclosure** | Registration tells whether an address has an account (account enumeration). | Where the server sends mail, `/register` answers every address with the same `202` and body: a new address is mailed the sign-up link, the owner of a taken one a note that the account exists. Both answers take the same steps before the response (one lookup, one audit entry, no password hash); the mail goes out after it. | `app/api/routes/auth.py::_request_registration`, `tests/test_registration_link.py` | Without SMTP the account is created in the answer, so `/register` answers `409` for a taken address. Each attempt for a taken address mails its owner a note, within the 10 account emails a day. |
| **D — Denial of service** | Single client floods convert endpoint. | slowapi rate limit (10/min/IP) on `/convert` and `/compress`. | `app/core/rate_limit.py` | Multi-instance deployments split the bucket per worker — Redis backend is on backlog. |
| **D — Denial of service** | Decompression-bomb upload. | Pillow `MAX_IMAGE_PIXELS` enforced; per-tier output cap rejects oversized output post-conversion. A Word file is checked against its ZIP directory before anything unpacks it (300 MB unpacked, a directory up to 1 MB, Word's packing only); the HTML that WeasyPrint renders (an HTML file, a mail, Markdown or Word made into HTML) is capped at 10 MB. | `app/core/quotas.py`, `app/converters/document.py` | Per-batch aggregate cap not yet implemented — listed under *Known Limitations*. |
| **D — Denial of service** | Slow / oversized request body exhausts memory. | Body limits counted as the bytes arrive, with or without `Content-Length` (a declared length above the limit is refused unread): `MAX_UPLOAD_SIZE_MB` on the file endpoints, 1 MB elsewhere. Operator-level cap at the proxy is recommended. | `app/core/request_limits.py` | Slow-loris-style streaming attacks are the proxy's job. |
| **D — Denial of service** | Sync C-binding blocks event loop. | All synchronous binding calls (Pillow saves, WeasyPrint, pikepdf, ffmpeg) wrap in `asyncio.to_thread`. | `app/converters/*.py` | Pinned by code-review discipline — a synchronous C-binding call added outside `asyncio.to_thread` blocks every concurrent request on that worker. |
| **D — Denial of service** | Account emails (sign-up link or note, verification, password reset) sent over and over to one address to flood a stranger's inbox. | At most 10 account emails per address in 24 hours, shared by register, resend-verification and forgot-password and counted under a keyed hash of the normalised address; the route limits count per IP or account on top. | `app/core/mail_budget.py` | Whoever sends 10 requests for an address blocks its account emails for up to a day. The deletion confirmation is not counted, so each account registered for a spelling of the address can add one more email when it is deleted (password needed, 1 deletion a minute per IP). Aliases other than Gmail's and catch-all domains count as separate addresses, and the cancellation form's confirmation (`POST /api/v1/billing/cancellation`, 10 an hour per IP, 40 per IPv6 /48) is outside the budget. The count is in memory, so a restart starts it afresh and a multi-instance deployment splits it. |
| **E — Elevation of privilege** | Stale JWT continues to grant admin after demotion. | Admin role rechecked against the `users` table on every cockpit request — token cannot escalate after a role change. | `app/api/routes/cockpit.py` | None known. |
| **E — Elevation of privilege** | Plugin loaded from untrusted source executes during conversion. | Converter plugins are loaded only from `app/converters/` (filesystem-bound), not from request input. | `app/converters/registry.py::_ensure_loaded` | Any third-party plugin pack a self-hoster installs runs with full app privileges — vet plugins before installing. |
| **E — Elevation of privilege** | Container escape via converter sub-process. | Converters run inside the application container; no container-escape primitives are exposed to user input. | Containerised deployment | OS-level isolation is the operator's responsibility — the shipped [`docker-compose.yml`](../docker-compose.yml) already sets `no-new-privileges`, drops every Linux capability (`cap_drop: [ALL]`) and caps processes and threads (`pids_limit`), and the child processes for tables, the PDF tools and the text conversions (PDF → TXT, DOCX → TXT, TXT → PDF, the Markdown and mammoth steps) set `no-new-privileges` for themselves on Linux, whatever the setup; `read_only: true` (commented out, needs a `/tmp` tmpfs) is the stronger option for operators who want it. |

## Cross-references

- [`security-overview.md`](./security-overview.md) — full control catalogue,
  historical pentest findings (PT-001…PT-013), known limitations, and the
  operational hardening checklist.
- [`gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md) — data-flow
  analysis, retention semantics, sub-processor reasoning under GDPR Art. 28.
- [`self-hosting.md`](./self-hosting.md) — proxy configuration, env-var
  reference, the deployment template that activates the controls above.
- [`SECURITY.md`](../SECURITY.md) — disclosure policy, response-time
  targets, what's in/out of scope for vulnerability reports.

## Review cadence

This model is reviewed on each significant change to the request path,
the auth surface, or the converter plugin set. A new cross-origin
endpoint or upload route goes through the "quadruple-check" in the
[pull-request template](../.github/PULL_REQUEST_TEMPLATE.md) (CSP
`connect-src`/`script-src`, `CORS_ORIGINS`, `expose_headers`,
`.env.example` + self-hosting docs); changes to the auth or quota
boundaries get the same level of review.
