# Vendor Security Questionnaire — Standard Answers

This document is FileMorph's standing answer to the recurring questions
that appear in procurement security questionnaires — VSA, SIG / SIG Lite,
CAIQ, BSI Grundschutz-style vendor reviews, KRITIS / B3S supplier
checklists, and the ad-hoc DPO worksheets used in the German public
sector and the *Heilberufe*. It exists so a prospect's reviewer can
read the substance in one place, without waiting for a sales cycle,
and so the operator (filemorph.io) can hand a single PDF in response
to a questionnaire instead of re-deriving the answers each time.

> **Status.** Plain-English answers that mirror the binding documents
> in `docs/` and `COMMERCIAL-LICENSE.md`. Where a reviewer needs the
> binding language for an Article 28 attachment or a contract Annex,
> follow the "See also" link at the end of each section — those are
> the canonical sources. The structure here is the *questionnaire*
> view; the structure there is the *contract* view. Where the two
> drift, the canonical source wins.
>
> This document covers the FileMorph **software** as published and the
> **filemorph.io** SaaS deployment operated on top of it. A self-hoster
> running the AGPL build is the controller / operator of their own
> deployment — application-level facts in this document are accurate for
> the code they are running; deployment-level questions (hosting,
> network, on-call, backup) they answer for themselves. The same split
> appears in [`dpa-tom-annex.md`](./dpa-tom-annex.md).
>
> Application-level answers describe the current code on `main`. The
> newest tagged release, v1.5.0 (November 2026), includes everything merged
> before that tag; later changes are in [`changelog.d/`](../changelog.d/)
> until the next release folds them into [`CHANGELOG.md`](../CHANGELOG.md).

---

## 0. Vendor identification

| | |
|---|---|
| Vendor legal name | Lennart Seidel (sole proprietor, Germany) |
| Vendor address | Reetwerder 25b, 21029 Hamburg, Germany |
| Vendor tax status | Kleinunternehmer per §19 UStG (no VAT on invoices) |
| Primary contact | `hallo@filemorph.io` (sales / general) |
| Security contact | `security@filemorph.io` ([`SECURITY.md`](../SECURITY.md)) |
| Licensing contact | `licensing@filemorph.io` ([`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md)) |
| Support contact | `support@filemorph.io` ([`support-sla.md`](./support-sla.md)) |
| Public source code | [`github.com/MrChengLen/FileMorph`](https://github.com/MrChengLen/FileMorph) |
| Product editions | **Community Edition** (AGPL-3.0, self-host, anonymous conversions) and **Compliance Edition** (the same code under a per-server commercial licence, with support agreement and onboarding; self-hosted, so the vendor processes no data on the customer's behalf and no DPA is needed) — see [`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md) |

## 1. Product overview

### 1.1 What does the product do?

FileMorph is a self-hostable file-conversion service. It accepts an
upload over HTTPS, decodes the file in transient memory, runs the
requested conversion or compression (PDF/A-2b, image format pairs,
video transcodes, document extracts), and streams the converted bytes
back with a SHA-256 integrity header. No file content is persisted by
the application after the response is returned.

### 1.2 Where does it run?

The product is a single Linux container — Python 3.14 + FastAPI on
Uvicorn. It runs behind any reverse proxy (the deployment templates use
Caddy with automatic HTTPS) on any host the customer chooses. The
public SaaS at filemorph.io runs on a server at Hetzner Online GmbH in
Germany; connections go through Cloudflare (USA), which terminates TLS — see
§2.3. Self-hosted deployments place themselves wherever the
customer requires — on-premises, sovereign cloud, air-gapped.

### 1.3 What deployment models are supported?

- **SaaS** at `filemorph.io`, operated by the vendor — for casual use
  and small business plans.
- **Self-hosted Community Edition** under AGPL-3.0 — operator runs the
  unmodified container; no licence cost.
- **Self-hosted Compliance Edition** under the per-server commercial
  licence — the same code under a commercial licence instead of the
  AGPL, plus the contract chain (support agreement, onboarding — no DPA,
  as the vendor processes no data on the customer's behalf)
  and, for Enterprise / KRITIS, backports and offline-update tooling as
  agreed; details in [`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md).
  The audit-log fail-closed mode (`AUDIT_FAIL_CLOSED`) and PDF/A-2b
  conversion are part of the AGPL code and available to every
  deployment, and every release tag is GPG-signed (§8.3).

### 1.4 Who is the typical customer?

German public bodies, hospitals, law firms (Kanzleien), insurers, and
their service providers — buyers who require on-premises / sovereign
deployment, an audit trail, a signed contract chain (licence and
support agreement), and a named support escalation path. The product
is deliberately not aimed at the consumer "free online converter"
segment.

**See also:** [`docs/architecture.md`](./architecture.md),
[`docs/self-hosting.md`](./self-hosting.md),
[`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md).

---

## 2. Hosting, data residency, and data flow

### 2.1 Where is data hosted?

For the SaaS at filemorph.io: a server at Hetzner Online GmbH in
Germany; connections go through Cloudflare (USA) — see §2.3. Hetzner's
datacentres are ISO 27001-certified. For a
self-hosted deployment: wherever the customer runs the container —
their answer governs.

### 2.2 What data leaves the application?

By design, the FileMorph application code does not transmit user file
content, file names, or file hashes to any third party. The only
outbound calls in the application code are:

- PostgreSQL queries to the configured database (Cloud features).
- SMTP submissions to the configured relay: account and billing emails
  (Cloud features), and contact-form messages and cancellations that
  need manual handling to the operator — never file content.
- Stripe API calls — creating the customer and the Checkout and
  Billing-Portal sessions, setting a subscription to end when its holder
  cancels online, cancelling subscriptions when an account is deleted —
  and responses to Stripe's signed webhooks (paid tiers only).

There is no analytics beacon, no telemetry endpoint, no "phone home"
call, and the pages load nothing from another domain. Tailwind, fonts,
the Chart.js library used by the admin cockpit, and the Swagger UI
behind `/docs` are all served from the deployment's own origin. On
filemorph.io that origin sits behind Cloudflare, so these requests pass
through it like every other request (§2.3).

### 2.3 Are there third-country transfers?

For the SaaS:

- Payment processing for paid subscriptions (none offered at present):
  the contracting entity is **Stripe Payments Europe, Ltd.** (Ireland);
  Stripe also processes data in the United States — Stripe, LLC is
  certified under the EU-U.S. Data Privacy Framework, and the Stripe DPA
  contains the EU Standard Contractual Clauses (SCCs). Card data is
  collected by Stripe directly and never reaches FileMorph.
- Transactional email and the operator's mailbox sit with **Zoho
  Corporation GmbH** (contracting entity for Germany), EU data centres in
  Amsterdam (NL) and Dublin (IE).
  In rare cases staff of Zoho's Indian group company may access data
  remotely for technical support — a third-country transfer covered by
  the EU SCCs.
- Server hosting sits on Hetzner Online GmbH, data centre in Germany —
  no third-country transfer.
- DNS and the edge proxy are **Cloudflare, Inc.** (United States). The
  edge terminates TLS, so every request — uploaded files included — and
  every response passes through Cloudflare's network, which is global;
  covered by Cloudflare's EU-U.S. Data Privacy Framework certification
  (adequacy decision); the EU Standard Contractual Clauses in its DPA
  apply if the certification lapses.

For a self-hoster: their own configuration governs. The application
defaults emit no third-country traffic unless the operator wires Stripe,
a non-EU SMTP relay, or a non-EU edge proxy.

### 2.4 Sub-processors

Default sub-processors for an operator that enables every Cloud feature:
Hetzner (hosting), Cloudflare (optional edge proxy and DNS), Stripe
(payments), Zoho (transactional email and contact-form delivery), GitHub
(source distribution and issue tracking).
Each is listed with data category, region, and the toggle that disables
it in [`docs/sub-processors.md`](./sub-processors.md). A Community-Edition
self-host with no database, no SMTP relay, and no Stripe key contacts
**no sub-processors at all** at runtime.

**See also:** [`docs/sub-processors.md`](./sub-processors.md),
[`docs/gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md),
[`docs/records-of-processing-template.md`](./records-of-processing-template.md).

---

## 3. GDPR / Article 28 readiness

### 3.1 Will the vendor sign a Data Processing Agreement?

Yes. The template DPA is published in
[`docs/dpa-template.md`](./dpa-template.md) so a counsel or DPO can
review the substance before requesting the binding instrument. The
template:

- mirrors Article 28(3) GDPR clauses (subject matter, duration, nature
  and purpose, type of personal data, controller obligations, processor
  obligations);
- references [`docs/dpa-tom-annex.md`](./dpa-tom-annex.md) for the
  Article 32 TOMs ("Annex II");
- references [`docs/sub-processors.md`](./sub-processors.md) for the
  sub-processor list ("Annex III") with the 30-day prior-notice rule
  for any addition or replacement.

The vendor is willing to counter-sign reasonable controller-supplied
DPA variants instead, provided the substance matches the template.

For a self-hosted deployment — Community or Compliance Edition — the
customer operates FileMorph and the vendor processes no personal data
on the customer's behalf, so no DPA is needed (template §1).

### 3.2 Is there a Record of Processing Activities (Art. 30)?

Yes. [`docs/records-of-processing-template.md`](./records-of-processing-template.md)
contains the Article 30 register in the structure a DPO works in,
filled with the application-level facts and `[operator: …]`
placeholders for deployment-specific entries (legal entity, retention
values, DPO assessment). The operator (filemorph.io) maintains its own
filled-in register in this structure; a self-hoster forks the template
into their own register.

### 3.3 Where are the technical and organisational measures (Art. 32)?

In [`docs/dpa-tom-annex.md`](./dpa-tom-annex.md), grouped along the
four Article 32 categories — confidentiality, integrity, availability
and resilience, regular review. The annex is the "Annex II" the DPA
refers to and attaches to the counter-signed contract.

### 3.4 What is the lawful basis for processing?

- **A1 / file conversion:** Article 6(1)(b) GDPR — performance of the
  service contract requested by the user.
- **A2 / account management:** Article 6(1)(b) for paid customers,
  Article 6(1)(f) (legitimate interest) for free-tier account
  administration.
- **A3 / subscription billing:** Article 6(1)(b) + statutory retention
  duties under HGB §257 / AO §147 (typically 10 years for
  tax-relevant records) under Article 6(1)(c).
- **A4 / transactional email:** Article 6(1)(b) — performance of the
  service contract.
- **A5 / audit logging:** Article 6(1)(c) + Article 6(1)(f) —
  compliance with security obligations and operator's legitimate
  interest in defensible records.
- **A6 / server access logs:** Article 6(1)(f) — legitimate interest
  in operating and securing the service.

### 3.5 How are data-subject rights handled?

- **Access (Art. 15):** by request to `privacy@filemorph.io`. The data
  set is small — email, tier, passkeys (name, when added and last used),
  usage records, audit events — and can be exported as JSON.
- **Rectification (Art. 16):** by request to `privacy@filemorph.io` — the
  dashboard has no email or password change; a password is changed
  through the reset email. Tier changes happen via the Stripe customer
  portal.
- **Erasure (Art. 17):** self-service at `DELETE /api/v1/auth/account`.
  Two modes:
  - **Accounts without a Stripe customer id** → hard delete (cascades).
  - **Accounts with a Stripe customer id** (paid, or a checkout started
    but never paid) → restricted delete (HGB §257 / AO §147,
    Art. 17(3)(b)): `email`, `stripe_customer_id`, `tier`, `created_at`
    retained for tax purposes; the rest is nulled, `password_hash` is
    replaced with a sentinel, `deleted_at` is set; ApiKeys and Passkeys
    deleted, FileJob / UsageRecord anonymised; Stripe subscriptions
    cancelled first.
  Full design in [`docs/gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md).
- **Portability (Art. 20):** the export above is JSON; nothing is held
  in a proprietary format.
- **Restriction / objection (Art. 18 / 21):** by request to
  `privacy@filemorph.io`.

### 3.6 What is the retention regime?

- **File content:** ephemeral — deleted from memory and any temp path
  immediately after the response is returned. `RETENTION_HOURS`
  defaults to `0`. A startup sweep and a background sweep every
  `TEMP_SWEEP_INTERVAL_MINUTES` (default 10 min) remove any
  `fm_`-prefixed temp directory older than `TEMP_SWEEP_MAX_AGE_MINUTES`
  (default 10 min).
- **Account data:** until the user deletes the account.
- **Billing records:** statutory retention under HGB §257 / AO §147
  (typically 10 years from the end of the calendar year of the last
  transaction).
- **Audit log:** three years. Once a day the application deletes the
  expired entries except the newest, which stays as the start of the
  chain until a younger entry expires; that is the only deletion the
  append-only trigger allows. On a hard
  delete (accounts without a Stripe customer id) the actor identifier is
  nulled; the event type and payload stay for the rest of the three
  years.
- **Server access logs:** operator-side, per the operator's log-rotation
  policy.

**See also:** [`docs/dpa-template.md`](./dpa-template.md),
[`docs/dpa-tom-annex.md`](./dpa-tom-annex.md),
[`docs/records-of-processing-template.md`](./records-of-processing-template.md),
[`docs/gdpr-privacy-analysis.md`](./gdpr-privacy-analysis.md),
[`docs/gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md).

---

## 4. Encryption

### 4.1 In transit

TLS 1.2 or higher between client and reverse proxy. HSTS is served
per deployment. The managed service at filemorph.io serves
`Strict-Transport-Security: max-age=15552000` (6 months) from the
Cloudflare edge on every HTTPS response; `includeSubDomains` is
deliberately not set, so the policy binds only the hostnames actually
served through the edge, and the domain is not on the preload list.
Self-hosted deployments emit no HSTS from the application by default:
under Docker uvicorn does not trust the proxy's `X-Forwarded-Proto`,
so the operator sets the header at the proxy (recommended) or names
the proxy in `FORWARDED_ALLOW_IPS`, in which case the application's
own `max-age=31536000; includeSubDomains` applies — see
[`docs/self-hosting.md`](./self-hosting.md). The application itself is HTTP-only
inside the trust boundary — TLS is terminated at the operator's
reverse proxy. The deployment template uses Caddy, which provisions
and renews certificates automatically.

### 4.2 At rest

- **File content:** never written to disk under its original name; any
  temp path uses a UUID stem under an `fm_`-prefixed directory and is
  removed in the request's `finally` block. Disk-level encryption is
  the operator's choice — Hetzner volumes can be LUKS-encrypted at
  provisioning.
- **Passwords:** bcrypt with an adaptive cost factor —
  `app/core/auth.py`. Never reversible; never logged.
- **Passkeys:** the public key only — `app/db/models.py`. It signs
  nobody in; the private key never reaches the server.
- **API keys:** SHA-256 hashes only — `app/core/security.py`. Raw key
  is shown once at creation and never logged.
- **Audit log:** plain Postgres rows protected by an append-only
  trigger and a SHA-256 hash chain — `app/core/audit.py`, Migrations
  005, 012, 013 and 015. Backups protect the integrity of the at-rest copy; the
  chain detects retroactive edits to the hashed fields from a SQL dump
  alone (`VERIFY_CHAIN_SQL` in `app/core/audit.py`, Postgres 16 or
  later).
- **Database backups:** operator-side. The Compliance Edition deployment
  encrypts backups at rest and stores them off-site; the AGPL operator
  documents their own equivalent in their DPA Annex II.

### 4.3 Key management

- **`JWT_SECRET`** lives only in the environment of the application
  process (Cloud features) and, in the Docker image, of its init, tini,
  and of the processes Docker starts in the container (the health
  check, `docker exec`). Rotation invalidates all active sessions —
  the documented response to suspected compromise.
- **Stripe webhook secret** lives only in the environment; rotation
  invalidates any intercepted webhook URL.
- **GPG release-signing key:** documented setup in
  [`docs/release-signing.md`](./release-signing.md). The public key is
  published; the private key never leaves the maintainer's machine.

### 4.4 Cryptographic primitives

| Use | Primitive | Code anchor |
|---|---|---|
| API-key hashing | SHA-256 | `app/core/security.py` |
| API-key comparison | Key file: `hmac.compare_digest` (constant-time); per-user keys: lookup by SHA-256 hash | `app/core/security.py::validate_api_key`, `::find_active_api_key` |
| Password hashing | bcrypt, adaptive cost | `app/core/auth.py::hash_password` |
| Password verification | bcrypt `checkpw` | `app/core/auth.py::verify_password` |
| Passkey signatures | ES256, EdDSA (Ed25519) or RS256; only public keys are stored | `app/core/passkeys.py` |
| Session tokens | JWT HS256, 15-min access + 30-day refresh | `app/core/tokens.py::create_access_token` |
| Audit-log integrity | SHA-256 hash chain | `app/core/audit.py` |
| Output integrity | Streaming SHA-256, returned as `X-Output-SHA256` header and recorded in the audit-log payload | `app/core/audit.py`, `app/api/routes/convert.py`, `compress.py` |
| Release signing | GPG (OpenPGP) | [`docs/release-signing.md`](./release-signing.md) |
| Container-image signing | cosign keyless OIDC | [`docs/release-signing.md`](./release-signing.md) |

**See also:** [`docs/security-overview.md`](./security-overview.md),
[`docs/release-signing.md`](./release-signing.md).

---

## 5. Authentication and access control

### 5.1 How are end-users authenticated?

Three paths:

- **API key** (`X-API-Key` header) — single static key for Community
  Edition (`data/api_keys.json`), per-user keys for Cloud Edition.
  Stored as SHA-256 hashes; the key file is verified with
  `hmac.compare_digest`, per-user keys by lookup of that hash.
- **Email + password** (Cloud Edition) — bcrypt hash, short-lived JWT
  (15-min access / 30-day refresh).
- **Passkey** (Cloud Edition, if a user adds one) — WebAuthn, with the
  owner verified by the device; starts the same JWT session. Adding one
  takes the password. See
  [`security-overview.md` § Passkeys](./security-overview.md#passkeys-cloud-edition).

Where the server sends mail, registering mails a sign-up link (JWT with
the address in the `eml` claim, 24-hour TTL), and the account is created
from it with its address confirmed. Without SMTP the account starts
unconfirmed; once mail is set up, `/resend-verification` sends a
verification link (JWT bound to the email-at-issuance via the `eat`
claim, 7-day TTL). Operators who want a hard log-in gate add the check
in `get_current_user`; the verified-state flag is recorded on
`users.email_verified_at` either way.

Password reset uses a JWT + password-hash-version (`phv`) claim,
30-minute TTL, single-use (current `phv` invalidates after reset). It
ends every session and removes every passkey of the account.

### 5.2 How are administrators authenticated?

The administrative cockpit (`/cockpit`) requires both a valid JWT and
`role='admin'` on the user record. The role is rechecked against the
database on every request — a stale token cannot escalate after a
role change.

### 5.3 Is SSO / SAML / OIDC supported?

FileMorph does not bundle an OAuth provider, SAML SSO, or built-in
multi-factor authentication. Operators who require SSO front the
deployment with a reverse-proxy authenticator (Authelia, oauth2-proxy,
or the customer's existing IdP). SSO / SAML / OIDC as a built-in
feature is on the Compliance / KRITIS roadmap, build-on-demand for a
concrete customer engagement.

### 5.4 What about MFA?

End-user MFA is not currently bundled: a passkey (5.1) stands beside the
password and is not asked for on top of it. Operators who require MFA front
the log-in path with a reverse-proxy MFA enforcer (Authelia, Cloudflare
Access). The same applies to the administrative cockpit. Built-in MFA
is on the roadmap.

### 5.5 What about password policy?

Passwords are bcrypt-hashed with an adaptive cost factor. There is no
forced complexity rule beyond a minimum length — current research
(NIST SP 800-63B §5.1.1.2) favours length over composition rules,
which is what FileMorph follows. Operators with a stricter internal
policy can apply it at the reverse proxy or via an SSO front-end.

### 5.6 Are there role-based access controls?

Two roles: `user` and `admin`. Admin gates the cockpit; everything
else is per-user. Multi-role RBAC, team accounts, and SCIM
provisioning are roadmap items for the Enterprise / KRITIS tier and
are not in the AGPL or default-Compliance build today.

**See also:** [`docs/security-overview.md`](./security-overview.md)
§ "Authentication & Authorization".

---

## 6. Application security

### 6.1 What is the input-validation regime?

Every upload passes through:

1. **Magic-byte deny-list** — `BLOCKED_MAGIC = [b"MZ", b"\x7fELF",
   b"#!/", b"<?ph"]` in `app/core/processing.py` rejects files that
   start with a PE, ELF, shell-script or PHP signature before any
   decoder runs.
2. **Format from the file extension** — the converter is chosen from
   the file extension, not detected from content; the `Content-Type`
   the client sends is not used.
3. **Path safety** — the original filename is never used as a
   filesystem path. Temp paths use UUID stems under `fm_`-prefixed
   directories.
4. **Size cap, per tier** — anonymous 30 MB; Free, Pro, Business,
   Enterprise scale up. See `app/core/quotas.py`.
5. **Output cap, per tier** — bandwidth-amplification guard: a
   converter that turns 50 MB JPG into 500 MB PNG is rejected with
   HTTP 413 before the response is streamed.

### 6.2 Are OWASP Top 10 categories addressed?

The internal static code review
([`docs/security-pentest-report.md`](./security-pentest-report.md))
walks each OWASP Top 10 (2021) category and maps it to a code anchor
in [`docs/security-overview.md`](./security-overview.md). Highlights:

- **A01 Broken Access Control** — `get_optional_user` resolves the
  caller from JWT or API key; admin role is DB-rechecked per request.
- **A02 Cryptographic Failures** — bcrypt for passwords, SHA-256 for
  API keys (constant-time comparison for the key file, hash lookup for
  per-user keys); TLS terminated at the proxy; HSTS as described in §4.1.
- **A03 Injection** — SQLAlchemy parametrised queries throughout; no
  string-built SQL in the codebase.
- **A04 Insecure Design** — explicit threat model in
  [`docs/threat-model.md`](./threat-model.md); ephemeral-by-default
  data flow.
- **A05 Security Misconfiguration** — defensive headers (HSTS, CSP,
  X-Frame-Options, Referrer-Policy, Permissions-Policy); CORS allow-list;
  health endpoint discloses no version (PT-011 fixed in `a521459`).
- **A06 Vulnerable and Outdated Components** — `pip-audit` blocking CI
  gate; pinned dependencies; SBOM per release.
- **A07 Identification and Authentication Failures** — see §5 above.
- **A08 Software and Data Integrity Failures** — SBOM + cosign image
  signatures + GPG-signed Git tags; audit-log hash chain; output-
  integrity SHA-256 header.
- **A09 Security Logging and Monitoring** — structured logs, tamper-
  evident audit chain, `/api/v1/health` (liveness) and `/api/v1/ready`
  (DB + tempdir readiness).
- **A10 Server-Side Request Forgery** — WeasyPrint `url_fetcher`
  rejects every URL unconditionally; no other component opens
  outbound HTTP from request-derived data.

### 6.3 What about CSP, CORS, and security headers?

- **CSP:** `default-src 'self'`; `script-src 'self' 'sha256-…'` (the
  only hash is that of the inline JSON-LD structured-data block,
  computed from the same bytes the template renders —
  `app/core/jsonld.py`; Tailwind is a self-hosted stylesheet, and
  `tests/test_csp_no_unpinned_inline_scripts.py` fails on any
  executable inline script whose hash the policy does not list);
  `style-src 'self' 'unsafe-inline'`; `connect-src 'self'` extended to
  `API_BASE_URL` when set; `frame-ancestors 'none'`.
- **CORS:** `CORS_ORIGINS` allow-list, never `*` with credentials;
  `expose_headers` lists the response headers the web UI reads
  cross-origin — `Content-Disposition` for the download filename, the
  `X-FileMorph-*` result headers, `X-Output-SHA256` and
  `X-Data-Classification`.
- **Defensive headers:** HSTS (deployment-dependent, §4.1),
  `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy:
  strict-origin-when-cross-origin`, `Permissions-Policy` locking out
  camera / microphone / geolocation / payment / USB / FLoC.

Regression guards in `tests/test_security_headers.py` and
`tests/test_batch_ui_sanity.py` pin these mechanically.

### 6.4 Rate limiting and concurrency

- **Per-endpoint slowapi limits** — `app/core/rate_limit.py`. API
  endpoints have explicit limits, from 1 to 120 requests per minute
  (the contact form: 5 per hour; an online cancellation: 10 per hour;
  a new verification email: also 5 per day; adding a passkey: also 20
  per day; deleting an account: also 5 per hour per account), counted per
  client IP; the account endpoints (API keys, passkeys,
  billing, email language, a new verification email) count per
  signed-in account instead. Every limit, and the five endpoints
  exempt on purpose, are listed in
  [`api-reference.md` § Rate Limiting](./api-reference.md#rate-limiting).
  Emails with an account link (registration, a new verification
  email, a password reset) are capped at 10 per address a day,
  counted under a keyed hash of the address
  (`app/core/mail_budget.py`). Failed sign-ins are capped at 10 per
  address in 15 minutes, counted the same way
  (`app/core/login_budget.py`); sign-in (with a password or a
  passkey), registration, finishing a registration from its link, a
  password reset request and the contact and cancellation forms also
  count an IPv6 client per /48 network.
  In-memory; effective for a single instance. Multi-instance
  deployments need an external store (Redis); on the backlog.
- **Failed API keys** — rejected `X-API-Key` attempts have their own
  budget: past 30 per minute per IP they get `429` with `Retry-After`
  instead of `401`. The count starts only after both key checks have
  failed, so a valid key is never refused.
- **No IPs in the log** — the limiter's own "limit exceeded" log lines,
  which carry the client IP or account ID, are suppressed.
- **Concurrency limiter** — global semaphore + per-actor tier-bound
  semaphore with 0.5 s acquire timeout returns 503 (global capacity)
  / 429 (per-actor) with `Retry-After`. Every synchronous C-binding
  call (FFmpeg, WeasyPrint, Pillow, pypdf) runs in a worker thread,
  never on the event loop — a single user cannot stall the worker.

### 6.5 What about XSS, CSRF?

- **XSS:** Jinja2 autoescape on; no `safe` filter on user-derived
  values in templates. CSP `script-src 'self' 'sha256-…'` is the
  second line of defence.
- **CSRF:** the auth surface uses `X-API-Key` header or JWT bearer
  token, neither of which is sent automatically by the browser cross-
  origin. Cookie-based session state is not used for authenticated
  API calls — see the cookie-hygiene CI guard
  (`tests/test_security_headers.py::test_no_set_cookie_on_public_pages`).

### 6.6 Are there file-format risks?

The threat model lists the known classes:

- **Decompression bombs (image)** — an image above Pillow's
  `MAX_IMAGE_PIXELS` threshold (~89 megapixels by default, adjustable
  via `FILEMORPH_IMAGE_MAX_MEGAPIXELS`) is rejected before it is
  decoded: the warning is turned into an error at start-up, and the
  route answers `400` with `X-FileMorph-Error-Code: decompression_bomb`
  (since v1.1.0) — `app/core/image_hardening.py`. The per-tier output
  cap still rejects oversized output even when the input passes.
- **Image parsers** — image uploads to `/convert` and `/compress` are
  opened with Pillow limited to the formats FileMorph accepts (JPEG,
  PNG, WebP, GIF, BMP, TIFF, ICO, HEIC/HEIF, AVIF); Pillow's readers for
  other formats are not used on them. A file none of these readers
  recognises gets `400` with `X-FileMorph-Error-Code: image_unreadable` —
  `app/core/image_hardening.py`.
- **Audio and video parsers** — audio and video uploads are opened with
  ffmpeg limited to the demuxers of the formats FileMorph accepts (MP3,
  WAV, FLAC, Ogg/Opus, AAC, WMA/WMV, MP4/MOV/M4A, AVI, MKV/WebM, FLV) and
  the decoders of their common codecs, frames up to 4K, and only as a
  local file; an upload in another format gets `400` with
  `X-FileMorph-Error-Code: media_unsupported` — `app/converters/_ffmpeg.py`.
  On Linux ffmpeg and ffprobe run with memory, CPU time and file size
  limits, and a request's audio and video work has one time limit —
  `app/converters/_limited_exec.py`.
- **Zip slip / archive escape** — extraction routines normalise paths
  to a fixed temp directory and reject `..` components.
- **PDF metadata injection** — PDF/A-2b conversion strips uncontrolled
  metadata. veraPDF validates the converter's output in CI, on every
  pull request and push to `main`, against a worst-case fixture (a step
  of the required `lint-and-test` check in `.github/workflows/ci.yml`, so
  a conformance failure blocks the merge); no validator runs on
  individual requests.
- **EXIF / GPS leakage** — image conversions and compressions strip
  EXIF / XMP / IPTC metadata by default; ICC colour profile preserved
  so wide-gamut workflows are not visibly desaturated. Video
  conversions and compressions copy no tags or chapters from the
  source; audio conversions keep only the music tags (title, artist,
  album artist, album, track number, genre, year) —
  `app/converters/_ffmpeg.py`.

### 6.7 Do error messages disclose internals?

No (CWE-209). When a conversion or compression fails, the client gets
a fixed message ("Conversion failed. Verify …", "Compression failed.
…") and the exception is logged on the server only. The texts that do
reach the client are the routes' own messages (size limit, blocked
file type, output cap) and hints a converter writes for the user,
such as "Re-save it as UTF-8". The same rule covers each file of a
batch — the per-file message, the `X-FileMorph-Batch-Failures` header
and `manifest.json`; the batch routes used to echo library exception
text there, such as a decoder's codec and byte offset. Unhandled
errors on API routes return "Internal server error."

**See also:** [`docs/security-overview.md`](./security-overview.md),
[`docs/security-pentest-report.md`](./security-pentest-report.md),
[`docs/threat-model.md`](./threat-model.md).

---

## 7. Audit logging and integrity

### 7.1 What is logged?

Structured logs record operation metadata: operation type, format
pair, byte counts (in / out), duration, success flag, tier, data
classification. **No file content** is logged: a logged exception keeps its
type and traceback but not its text, and the document libraries' own
loggers are silent (the full text only with `APP_DEBUG=true`). The
regression guards are `tests/test_observability_logs.py` and
`tests/test_log_privacy.py`.

### 7.2 Is there a tamper-evident audit trail?

Yes. The audit log is a SHA-256 hash chain over append-only Postgres
rows protected by a database trigger
(`app/core/audit.py`, Migrations 005, 012, 013 and 015). Each entry records
which hash format it uses (`hash_version`), and `app/core/audit.py`
specifies each format; the current one covers the event type, the UTC
timestamp, the payload and the previous entry's hash. The account ID
stays outside the hash on purpose: the one update the trigger allows
is the database nulling it on an account's events when that account
is hard-deleted (Art. 17 GDPR), and the chain still verifies
afterwards. The one deletion it allows is that of entries older than
three years, which the application runs once a day, keeping the
newest expired entry as the start of the chain; it refuses TRUNCATE.
Each run records how many entries it deleted as an entry of its own;
the chain checks accept the oldest entry's link to a deleted one only
when such a record names that link and was written about three years
after the entry. The
`verify_chain` helper, or `VERIFY_CHAIN_SQL` (the same
check in plain Postgres SQL, Postgres 16 or later, no application code
needed), detects retroactive edits to the hashed fields from a SQL
dump alone. Keeping the `id`, `record_hash` and `occurred_at` of the
newest and of the oldest entry outside the database, for example
after each external audit, also shows changes the chain cannot show
on its own, such as entries removed from its end or its start. An
anchored entry may be missing only once it is older than three years;
a younger one that is gone means entries were removed.
Compatible with
ISO/IEC 27001:2022 A.8.15 (logging) expectations.

The chain identifies an actor by account ID (a random UUID), never by
email address, and records neither an IP address nor anything derived
from an email address; a failed login, a duplicate registration, a
password-reset request or an online cancellation names the account the
entered address belongs to, if there is one; an admin change in the
cockpit names the admin and, in an entry of its own, the changed
account. Entries written before this change (on filemorph.io: up to and including
12 October 2026; on a self-hosted instance: before it ran a release with
this change) may still hold a SHA-256 hash of an email address (failed logins,
duplicate registrations, password-reset requests, contact-form messages,
online cancellations) or, for account deletions, its domain. Recorded: registration, login (success and failure), email
verification, password reset, account deletion (a refused confirmation
too), subscription and payment events (including the withdrawal waiver at
checkout and dunning emails),
online cancellations, admin changes in the cockpit (old and new tier,
role or active status), single-file conversions and compressions
(success and failure), contact-form messages, and PII redactions where
enabled. Not recorded: API-key creation or revocation, batch
conversions / compressions, and the `/pdf/*` tools. There is no
email-change function.

### 7.3 What about output integrity?

Every successful response of the single-file `/convert` and
`/compress` endpoints carries an `X-Output-SHA256` header — a
streaming SHA-256 of the bytes the client receives; batch ZIPs, the
`/pdf/*` tools and PII redaction do not. The same hash lands in the
audit-log payload (`output_sha256`), so an external auditor can verify
a file matches the attestation FileMorph made at conversion time without trusting
the application path. This is the anchor that turns the audit-log
hash chain into something a downstream archival workflow (GoBD,
beA-Anhang-Trail, eDiscovery) can act on.

### 7.4 What about logs as a data category?

Audit-log entries are kept for three years: once a day the application
deletes the expired ones except the newest, which stays as the start of
the chain until a younger entry expires; that is the only deletion the
append-only trigger allows.
On a hard delete (accounts without a Stripe customer id) the actor
identifier is nulled while the event type and payload stay — the chain
integrity is preserved.

Server access logs (IP, request time, URL, status, response size)
are written by the reverse proxy and by the application server:
uvicorn's per-request access line (client address, method, path,
status) is on in the shipped container (`entrypoint.sh`); the
application drops the query string from that line. Links in account
emails carry their token after `#`, which browsers never send to the
server. The application log itself records no client IP address and
no recipient address — mail delivery logs the recipient's domain only,
and database errors leave out the statement's values.
Retention is per the operator's log-rotation policy.

**See also:** [`docs/records-of-processing-template.md`](./records-of-processing-template.md) A5.

---

## 8. Vulnerability management and patching

### 8.1 What is the patch policy?

[`docs/patch-policy.md`](./patch-policy.md) defines the post-triage
SLAs:

| Severity | CVSS v3.x | Patched release within |
|---|---|---|
| Critical | 9.0 – 10.0 | 7 days |
| High | 7.0 – 8.9 | 30 days |
| Medium | 4.0 – 6.9 | next regular release |
| Low | 0.1 – 3.9 | next regular release |

So far there have been six tagged releases: v1.1.0 (2026-06-01), then
v1.2.0, v1.2.1, v1.3.0 and v1.4.0 (all October 2026), then v1.5.0 (November 2026); there is no established release cadence yet, so
"next regular release" has no fixed date. Enterprise / KRITIS customers contract for backports
onto a fixed `vX.Y` line plus offline-update tooling — see
[`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md).

### 8.2 How are dependency vulnerabilities found?

- **`pip-audit -r requirements.lock`** runs as a blocking CI gate on
  every push — the lockfile, because that is what the image installs. A finding fails the build until it is either fixed by
  bumping the dependency or explicitly ignored via `--ignore-vuln`
  with a named, justified comment.
- The audit asks two advisory sources, PyPI's feed and OSV, and covers
  the three lockfiles CI installs its own tools from (uv, the SBOM
  generator, the browser tests' Playwright and pytest) as well; the
  `deps-latest` workflow repeats it weekly.
- `requirements.txt` states version ranges; `requirements.lock`
  pins every direct and transitive dependency to an exact version
  plus hash, and the image installs from it with
  `pip install --require-hashes`. Builds are therefore reproducible
  from source. CI flags any drift between the two files (the
  `lockfile-drift` job) and blocks a mismatch between the
  lockfile's Python version and the image's.
- A CycloneDX SBOM (`filemorph-{version}.cdx.json`) is attached to
  each release so downstream operators can diff their own copy.

### 8.3 Are releases signed?

- **Container images** are cosign-signed using keyless OIDC against
  the GitHub Actions identity that built them.
- **Git tags** are GPG-signed by the maintainer's key (setup and
  rotation procedure in [`docs/release-signing.md`](./release-signing.md)).
- The public GPG key is published; the private key never leaves the
  maintainer's machine.

### 8.4 Is there a public disclosure channel?

Yes. [`SECURITY.md`](../SECURITY.md) describes the disclosure
process:

| Stage | Target |
|---|---|
| Acknowledgement | Within 72 hours of receipt |
| Initial triage + severity | Within 7 days |
| Fix released | Critical within 7 days of triage, High within 30 days, Medium / Low in the next regular release (§8.1) |

Critical / High issues are also published as GitHub Security
Advisories out-of-band from the regular release cycle. Bug-bounty
rewards are not currently offered. Reports go by email to
`security@filemorph.io`; for encrypted mail, the PGP key is available
on request at the same address.

### 8.5 What about penetration testing?

The findings document
([`docs/security-pentest-report.md`](./security-pentest-report.md))
is a **self-conducted** code review: automated static analysis plus
a manual walkthrough, 2026-04-19, by the maintainer. No external
auditor and no third-party penetration tester has reviewed the code
or a live instance. Customers requiring an external pentest can
commission one against their own deployment; the application code is
public and the threat model is documented.

External penetration testing is on the roadmap and will be
commissioned ahead of the first KRITIS-tier customer engagement
that contractually requires it.

**See also:** [`docs/patch-policy.md`](./patch-policy.md),
[`SECURITY.md`](../SECURITY.md),
[`docs/release-signing.md`](./release-signing.md),
[`docs/security-pentest-report.md`](./security-pentest-report.md).

---

## 9. Incident response

### 9.1 What is the incident-response process?

[`docs/incident-response.md`](./incident-response.md) defines the
sequence:

1. **Confirm** the finding (reproduce it, identify the affected
   versions / deployments).
2. **Contain** (revoke compromised keys, rotate secrets, take the
   affected endpoint offline if necessary).
3. **Notify** affected controllers within 72 hours of becoming aware
   of a personal-data breach (GDPR Art. 33; where a DPA is in place,
   its §9). The
   notification includes the nature of the breach, the categories
   and approximate number of data subjects affected, the likely
   consequences, and the measures taken or proposed.
4. **Remediate** with a patched release on the patch-policy timeline.
5. **Post-mortem** documented and shared with the affected
   controllers; the relevant entries land in the audit chain.

### 9.2 Personal-data-breach notification SLA

Notification to the controller within 72 hours of becoming aware
(GDPR Art. 33). Where a DPA is in place, its breach-notification
clause (§9 of the standard template) applies for as long as the DPA
is in force.

### 9.3 Status page / customer notification

A public status page is published at
<https://mrchenglen.github.io/filemorph-status/> (Upptime on GitHub
Pages): GitHub Actions checks the website and the API every day, the
page keeps the uptime history, and an outage found by a check opens
an issue in its public repository. Material incidents are
communicated by email to the named contacts on the affected
contracts and via GitHub Security Advisories where appropriate.

**See also:** [`docs/incident-response.md`](./incident-response.md),
[`docs/dpa-template.md`](./dpa-template.md) §9.

---

## 10. Business continuity, backup, and DR

### 10.1 What is backed up?

For the SaaS at filemorph.io:

- **Database** (Postgres) — daily snapshots, encrypted at rest, retained
  per the operator's retention policy. The audit log is a
  Postgres table and is part of the same backup set.
- **Application code and configuration** — Git is the source of truth;
  releases are tagged, signed, and published as immutable container
  images.
- **Files** — there is no file store to back up. Conversions are
  ephemeral; nothing accumulates across requests.

For a self-hosted deployment: the operator answers per their backup
regime. The application is stateless beyond the database and the
environment configuration — recovery is "restore the database,
redeploy the signed image"; there is no separate file store to
rebuild.

### 10.2 RTO / RPO targets

No RTO / RPO targets are published for the SaaS. Self-hosters set
their own targets in their DPA Annex II `[operator: …]` placeholders.

For Compliance Edition customers, RTO / RPO targets are agreed
individually in the commercial agreement (e.g. for KRITIS B3S hospital
deployments).

### 10.3 Restore testing

Backups are tested by a quarterly restore-to-staging drill on the
SaaS. Self-hosters document their own testing cadence in their
register.

---

## 11. Source code, supply chain, and SBOM

### 11.1 Is the source code available?

Yes. The full source is published at
[`github.com/MrChengLen/FileMorph`](https://github.com/MrChengLen/FileMorph)
under AGPL-3.0-or-later. Every Python file carries an SPDX header —
`AGPL-3.0-or-later`, or `LicenseRef-FileMorph-Commercial` for the
modules under `app/ee/`. The commercial-only
modules live in `app/ee/` (currently PII redaction) under a separate
commercial licence — the source is in the same public repository, and
the modules stay inert unless their environment is configured
(`AI_OPERATIONS_ENABLED`); there is no licence-key mechanism. The
combined model and the rationale for not splitting the repo are
documented in
[`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md).

### 11.2 What is in the SBOM?

A CycloneDX SBOM (`filemorph-{version}.cdx.json`) is generated per
release and attached to the GitHub release. It lists every direct
and transitive Python dependency with version pin, licence and package
URL (purl) — the set `requirements.lock` installs into the image.
Operating-system packages of the image (e.g. FFmpeg, Ghostscript) are
not in it. The SBOM attached to v1.1.0 was generated before the
current method: it also lists the SBOM generator's own packages, and
components that declare their licence only as a `License-Expression`
appear without one. From v1.2.0 on, the release job generates it with
the current method. Self-hosters who
fork the repo regenerate it after their dependency updates.

### 11.3 Third-party licence compliance

[`docs/third-party-licenses.md`](./third-party-licenses.md) lists the
licences of every direct dependency. The dependency set is curated
to AGPL-compatible licences (Apache-2.0, BSD, MIT, MPL-2.0,
ISC, Python-2.0). LGPL and copyleft dependencies are loaded
dynamically and isolated per AGPL §13 best practice.

### 11.4 Supply-chain controls

- Every direct and transitive Python dependency pinned to an exact
  version and hash in `requirements.lock`, which the image installs
  with `pip install --require-hashes`; `requirements.txt` states
  version ranges, not exact pins.
- `pip-audit -r requirements.lock` blocking CI gate (§8.2).
- Container images cosign-signed (keyless OIDC).
- Git tags GPG-signed.
- SBOM attached to each release.
- The release workflow runs as two jobs: `sbom` installs the image's
  dependency set and the SBOM generator with read-only repository
  access; `verify-and-publish` checks the tag's GPG signature and
  publishes with write access, installs nothing, and receives the SBOM
  as an artifact. Neither job restores a cache or keeps the checkout's
  credentials. The generator is installed hash-pinned and wheels-only
  from `requirements-sbom.lock` — `.github/workflows/release.yml`,
  guarded by `tests/test_supply_chain_hygiene.py`.
- `.dockerignore` keeps secrets and local state (`.env*`, the API-key
  file in `data/`, `.git`, Python environments) out of the image build
  context — `tests/test_dockerignore.py`.
- Dependabot checks for updates and opens PRs for them: weekly for the
  Python requirements and GitHub Actions, every weekday for the Docker
  base image; a Python update reaches the image once `requirements.lock`
  is recompiled.

**See also:** [`docs/release-signing.md`](./release-signing.md),
[`docs/third-party-licenses.md`](./third-party-licenses.md),
[`docs/patch-policy.md`](./patch-policy.md).

---

## 12. Compliance, certifications, and applicable law

### 12.1 Which certifications does FileMorph hold?

**None.** The vendor does not claim ISO 27001, SOC 2, BSI Grundschutz,
PCI-DSS, or HIPAA conformance. Where a control matches the shape of a
standard (e.g. tamper-evident audit logging matches ISO/IEC
27001:2022 A.8.15), the documentation says so for orientation, not as a
conformance claim. See
[`docs/security-overview.md`](./security-overview.md) § "What this is
not".

### 12.2 Applicable law / jurisdiction

German law applies. Exclusive venue for disputes is Hamburg, Germany,
subject to mandatory consumer-protection law. The contract chain
(Commercial Licence Agreement, Support Framework) names this
explicitly.

### 12.3 Does FileMorph meet KRITIS / B3S / EVB-IT requirements?

The product is designed with the KRITIS / B3S buyer in mind —
audit-log hash chain, signed releases, on-premises / sovereign
deployment, AGPL source availability, TOM and DPA templates. Specific
conformance is engagement-by-engagement; the gaps (no external
pentest, no MFA, no SAML SSO) are listed in §5 and §8 above and are
on-demand build items via the Compliance Edition agreement.

### 12.4 What about export control?

The product is general-purpose application software (file conversion).
It does not contain cryptographic export-restricted components beyond
the standard TLS / hash primitives shipped with Python and OpenSSL,
which fall under ECCN 5D002 mass-market exemption.

**See also:** [`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md),
[`docs/commercial-license-agreement-template.md`](./commercial-license-agreement-template.md).

---

## 13. Support and service levels

### 13.1 What support does an AGPL self-hoster get?

- Public release notes, signed images, SBOM per release.
- GitHub Security Advisories for Critical / High issues.
- Best-effort community support via GitHub issues and discussions.
  No guaranteed response time, no private channel.
- The vulnerability-disclosure process applies to every deployment.

### 13.2 What does a Compliance Edition licence add?

The support framework in [`docs/support-sla.md`](./support-sla.md)
describes the *shape* of a commercial agreement; the figures are
contracted per engagement (no published grid yet — design-partner
phase). Typical elements:

- Acknowledgement / first-response window per severity (P1 – P4 ticket
  severity, independent of the CVSS severity that drives the patch
  clock).
- Coverage hours — by default Mon–Fri business hours, Europe/Berlin;
  extendable to 24×7 for Enterprise / KRITIS.
- Named contact and escalation path.
- Priority notification of security advisories (ahead of public
  disclosure, on request).
- Backports onto a fixed `vX.Y` line.
- Offline-update tooling (Enterprise / KRITIS).

### 13.3 What is the support SLA model?

Two independent clocks:

- **Security-fix timeline** (everyone) — see §8.1 above. CVSS-driven.
- **Support SLA** (Compliance Edition) — ticket-severity-driven, named
  in the commercial agreement.

A paid SLA buys priority *attention*; it does not shorten the security-
fix clock.

### 13.4 What is out of scope of support?

- Writing custom integration code (the OEM tier covers redistribution
  rights, not bespoke development).
- Issues in third-party services (Hetzner, Stripe, Zoho, Cloudflare).
- The customer's operating system, container host, network, or
  hardware.
- Performance tuning of customer infrastructure.
- Training beyond the dedicated-onboarding scope of the Enterprise
  tier.

**See also:** [`docs/support-sla.md`](./support-sla.md),
[`COMMERCIAL-LICENSE.md`](../COMMERCIAL-LICENSE.md).

---

## 14. Termination, data portability, and exit

### 14.1 What happens at end of contract?

Where a DPA is in place, its §10 governs: at the controller's
choice the processor either returns all personal data or deletes it,
with confirmation in writing. The 30-day grace period covers an
orderly export.

For SaaS subscriptions, the user cancels through the "Cancel contracts
here" link at the bottom of every page (no login needed, § 312k BGB) or
in the Stripe customer portal ("Manage billing" on the dashboard), and
triggers self-service account deletion;
the tax-retention path (HGB §257 / AO §147), which every account with a
Stripe customer id takes, keeps the four mandated fields, the rest is
nulled.

### 14.2 How is data exported?

JSON export of account data on request (Art. 20 GDPR). Conversion
results are downloaded by the user at conversion time; nothing is
held in a proprietary format. Audit-chain rows are SQL-dumpable for
migration to another system.

### 14.3 What about vendor lock-in?

The product is published under AGPL-3.0 in a single public repository
and runs on commodity infrastructure. A customer ending the engagement
can run the same container themselves with no re-implementation.
The commercial-only modules in `app/ee/` (PII redaction) stay inert
unless enabled by environment; the AGPL base remains fully functional
without them.

**See also:** [`docs/dpa-template.md`](./dpa-template.md) §10,
[`docs/gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md).

---

## 15. Personnel and operations

### 15.1 Who operates the SaaS?

The vendor is a sole proprietor; operations are carried out by the
named individual identified in §0. There is no separate operations
team. The Compliance Edition support framework is sized for this
reality — the trade-off (high transparency, signed release chain,
public source) is what the buyer gets in return.

### 15.2 Background checks

Not applicable — sole-proprietor operation. For the Compliance
Edition tier, identity is confirmed by the contract chain (Commercial
Licence Agreement, support agreement).

### 15.3 Subcontractors

The operator does not currently engage subcontractors who process
personal data on the FileMorph platform. Any future engagement
becomes a sub-processor under DPA §6 and is added to
[`docs/sub-processors.md`](./sub-processors.md) with the 30-day
prior-notice rule.

---

## 16. Privacy notice and public artefacts

| Artefact | Where |
|---|---|
| Public privacy notice | `https://filemorph.io/privacy` |
| Imprint (TMG § 5 / DDG § 5) | `https://filemorph.io/impressum` |
| Terms of service | `https://filemorph.io/terms` |
| Public contact form (DDG § 5 second channel) | `https://filemorph.io/contact` |
| Cookie / consent posture | No consent banner needed and none shown — the application sets no HTTP cookies at all, uses no analytics and no advertising cookies, and its pages load nothing from other domains. A dismissible, purely informational notice states this to first-time visitors; its dismissal flag and the signed-in JWT tokens live in browser localStorage and are strictly-necessary, not subject to consent under TDDDG § 25(2) (formerly TTDSG). On filemorph.io, Cloudflare may set its `cf_clearance` cookie once a visitor passes a security check — strictly necessary as well (TDDDG § 25(2) no. 2). The reasoning is documented in § 6 of filemorph.io's privacy policy. |
| Sub-processors | [`docs/sub-processors.md`](./sub-processors.md) |
| DPA template | [`docs/dpa-template.md`](./dpa-template.md) + [`docs/dpa-tom-annex.md`](./dpa-tom-annex.md) |
| Records of processing | [`docs/records-of-processing-template.md`](./records-of-processing-template.md) |
| Account deletion design | [`docs/gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md) |
| Security overview | [`docs/security-overview.md`](./security-overview.md) |
| Pentest report (self-conducted) | [`docs/security-pentest-report.md`](./security-pentest-report.md) |
| Threat model | [`docs/threat-model.md`](./threat-model.md) |
| Patch policy | [`docs/patch-policy.md`](./patch-policy.md) |
| Release signing | [`docs/release-signing.md`](./release-signing.md) |
| Support framework | [`docs/support-sla.md`](./support-sla.md) |
| Commercial Licence Agreement template | [`docs/commercial-license-agreement-template.md`](./commercial-license-agreement-template.md) |
| Self-hosting guide | [`docs/self-hosting.md`](./self-hosting.md) |
| API reference | [`docs/api-reference.md`](./api-reference.md) |

---

## How a prospect uses this document

1. **Initial review (no contract required).** A prospect's reviewer
   reads this document plus the cross-referenced canonical sources to
   decide whether FileMorph clears their internal threshold. No NDA
   or sales engagement is needed — the substance is public.
2. **Questionnaire response.** Where the prospect's procurement
   uses a SIG / CAIQ / VSA spreadsheet, the answers in this document
   map cell-by-cell. Cite this document by section number plus the
   cross-referenced canonical source where the questionnaire asks for
   "evidence".
3. **Contract chain.** When the prospect proceeds, the binding
   instruments are signed in this order:
   - Commercial Licence Agreement
     ([`docs/commercial-license-agreement-template.md`](./commercial-license-agreement-template.md)).
   - Where a DPA is needed: DPA + Annex II (TOM) + Annex III (sub-processor list)
     ([`docs/dpa-template.md`](./dpa-template.md),
     [`docs/dpa-tom-annex.md`](./dpa-tom-annex.md),
     [`docs/sub-processors.md`](./sub-processors.md)).
   - Support Framework / SLA, individually figured
     ([`docs/support-sla.md`](./support-sla.md)).
4. **Annual refresh.** This document is reviewed at least annually and
   on any material change (new sub-processor, new feature touching
   network or storage, change of host). The "Last revised" line at
   the bottom records the most recent review.

---

## Open items the prospect should know about

The product is pre-launch (design-partner phase). The following are
documented gaps, not defects — each is on the roadmap with a stated
trigger:

- **External penetration test** — commissioned ahead of the first
  KRITIS-tier engagement that contractually requires it.
- **SSO / SAML / OIDC** — build-on-demand for the Enterprise tier.
- **Built-in MFA** — build-on-demand; reverse-proxy MFA is the
  current path.
- **Redis-backed multi-instance rate limiting** — when a customer
  deployment requires more than one instance.

---

*Last revised: 2026-11-18.* This document is reviewed at least annually
and on any material change to the application, the sub-processor list,
or the contract chain.
