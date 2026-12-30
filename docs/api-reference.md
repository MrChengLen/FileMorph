# API Reference

FileMorph provides a REST API for programmatic file conversion and compression.
All responses are either a file download (`application/octet-stream`) or JSON.

**Base URL**: `http://localhost:8000/api/v1`

---

## Authentication

FileMorph supports two parallel authentication schemes:

| Scheme | Header | Issued by | Use case |
|---|---|---|---|
| **API key** (Community) | `X-API-Key: <key>` | `scripts/generate_api_key.py` | Self-host scripts, automation, CLI tooling |
| **JWT Bearer** (Cloud overlay) | `Authorization: Bearer <token>` | `POST /api/v1/auth/login`, `POST /api/v1/auth/passkey-login` | Browser sessions, multi-user deployments |

The file endpoints (`/convert`, `/compress`, their `/batch` variants, `/pdf/*` and `/ai/redact/*`) take either header but need neither: a request without credentials runs on the anonymous tier (so `/ai/redact/apply`, which needs a paid plan, answers it with `403`). Credentials you do send are checked. An `X-API-Key` must be valid — a key from `scripts/generate_api_key.py` or an active key created in the dashboard (`POST /api/v1/keys`) — otherwise the answer is `401`, and `429` once your IP has sent 30 rejected keys in a minute (see [Failed API-key attempts](#failed-api-key-attempts)). An invalid or expired Bearer token is not rejected on these endpoints: it is ignored, and the request runs without your account — refresh the token before it expires (see the [API usage guide](api-usage-guide.md#refresh-the-access-token)). `/health`, `/ready`, `/formats` and `/contact` are public; the account endpoints (`/api/v1/auth/*`, `/api/v1/keys`, `/api/v1/billing/*`) require a JWT unless the tables below say otherwise.

### API key (Community Edition)

Generate a key:
```bash
python scripts/generate_api_key.py
# or via Docker:
docker compose exec filemorph python scripts/generate_api_key.py
```

Keys are stored as SHA-256 hashes in `data/api_keys.json`. The plaintext key is shown exactly once at generation time. There is no key-rotation endpoint in the Community Edition — generate a new key and remove the old hash from the JSON file.

Requests with these keys run on the anonymous tier unless `API_KEYS_FILE_TIER` names another one — see [Limits on a Community Edition instance](self-hosting.md#limits-on-a-community-edition-instance).

### JWT Bearer (Cloud overlay)

When `DATABASE_URL` is configured, the Cloud overlay enables registration / login / refresh:

```bash
# Register where the server sends mail (SMTP set up): the address only. The
# answer is 202 whether or not the address has an account. A new address gets
# an email with a link to choose the password, the owner of a taken one a note.
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com"}'

# Finish from the emailed link (valid 24 h): the token is the part after
# "#token=". Returns access + refresh tokens.
curl -X POST http://localhost:8000/api/v1/auth/complete-registration \
  -H "Content-Type: application/json" \
  -d '{"token":"<token-from-the-link>","password":"correct-horse-battery-staple"}'

# Register where the server sends no mail: the account is created at once
# (returns access + refresh tokens)
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"correct-horse-battery-staple"}'

# Login on a returning device
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"correct-horse-battery-staple"}'

# Use the access token
curl http://localhost:8000/api/v1/auth/me \
  -H "Authorization: Bearer <access-token>"

# Refresh expired access tokens (15 min TTL on access, 30 d on refresh)
curl -X POST http://localhost:8000/api/v1/auth/refresh \
  -H "Content-Type: application/json" \
  -d '{"refresh_token":"<your-refresh-token>"}'
```

Logged-in users can also generate API keys bound to their account at `POST /api/v1/keys`; those keys count against the user's tier quota rather than the anonymous tier.

All tokens (access, refresh, password-reset, email-verify, sign-up, the `state` of a passkey request) carry the RFC 7519 `iss` and `aud` claims — `iss=JWT_ISSUER` (default `filemorph`), `aud=JWT_AUDIENCE` (default `filemorph-api`) — and every decode path validates them. A token minted by a different FileMorph deployment, or by anything that shares a leaked `JWT_SECRET` but uses a different audience, is rejected before any business logic runs. Multi-instance operators behind one identity provider should set a distinct `JWT_AUDIENCE` per instance. Changing either value invalidates every in-flight token on the next request.

---

## Endpoints

### Cloud-Edition endpoints (account / billing / keys)

The endpoints in this section only respond when the Cloud overlay is configured (`DATABASE_URL` set, and where applicable `STRIPE_SECRET_KEY`). Without those, they return `503 Service Unavailable`. With `DATABASE_URL` set, the app does not start at all unless `JWT_SECRET` is at least 32 characters and not a published placeholder (see [`docs/self-hosting.md`](self-hosting.md#jwt-secret-cloud-edition)). All require `Authorization: Bearer <jwt>` unless noted.

**Auth (`/api/v1/auth/*`)**

| Method + Path | Auth | Purpose |
|---|---|---|
| `POST /api/v1/auth/register` | none | Register an address. **Where the server sends mail (SMTP set up):** body `{"email"}`, and every address gets the same `202` with `{"message": "Check your inbox for an email with the next step."}`, so the answer doesn't tell whether it has an account. A new address gets an email, in the request locale, with a link to `/complete-registration` (valid 24 h); the owner of an address with an account gets a note saying so, with links to sign in and to choose a new password (a deactivated account gets nothing). No account exists until the link is used; a `password` sent along is not used (it must still be 8 to 128 characters). **Without mail:** body `{"email", "password"}`; the account is created at once and the answer is `201` with access + refresh tokens, `409` for an address that has an account, `429` and no account when the address has had its account emails for the day (see [Account emails per address](#account-emails-per-address)). Either way the request locale becomes the account's `preferred_lang`. |
| `POST /api/v1/auth/complete-registration` | signup-token in body | Finish a registration from its emailed link. Body `{"token", "password"}`, the password 8 to 128 characters. Creates the account with its address confirmed and returns `201` with access + refresh tokens. `400` for a link that is invalid or older than 24 hours, `409` once the address has an account (for example, the link was used already). |
| `POST /api/v1/auth/login` | none | Exchange email + password for access (15 min) + refresh (30 d) tokens. `429` after 10 failed sign-ins with the address in 15 minutes (see [Failed sign-ins per address](#failed-sign-ins-per-address)). |
| `POST /api/v1/auth/passkey-login/options` | none | First step of signing in with a passkey. Returns `{"options", "state"}`: `options` is what `navigator.credentials.get()` takes as `publicKey`, its binary values as base64url text; send `state` back within 5 minutes. `503` (`passkeys_unavailable`) where browsers make no passkeys for the site (see [Passkeys](self-hosting.md#passkeys)). |
| `POST /api/v1/auth/passkey-login` | the passkey | Second step. Body `{"state", "credential": {"rawId", "response": {"clientDataJSON", "authenticatorData", "signature", "userHandle"}}}`, the browser's answer as base64url text. Returns access + refresh tokens like `/auth/login`. One answer signs in once. `401` when it does not, always with the same text; `400` (`passkey_state_invalid`) when the `state` is too old: start again with the first step. |
| `POST /api/v1/auth/refresh` | none (refresh-token in body) | Issue a new access token. The refresh token in the response is the one you sent, so a sign-in ends 30 d after login. |
| `GET /api/v1/auth/me` | Bearer | Return the currently authenticated user (`id`, `email`, `tier`, `role`, `created_at`, `subscription_status`, `preferred_lang`, `email_verified`). |
| `PUT /api/v1/auth/account/language` | Bearer | Set the language for this user's transactional email. Body: `{"preferred_lang": "de"\|"en"}` — an unsupported value is a `422`. Returns the updated user object. This is **email** locale only; the web-UI locale stays URL-prefix driven (no cookie). |
| `POST /api/v1/auth/forgot-password` | none | Issue a single-use password-reset link via email (30 min TTL). Answers `200` with the same message whether or not the address has an account; once the address has had its account emails for the day, no email goes out (see [Account emails per address](#account-emails-per-address)). |
| `POST /api/v1/auth/reset-password` | reset-token in body | Set a new password. Every access and refresh token issued before the reset stops working, so all existing sign-ins end. Every passkey of the account is removed. |
| `POST /api/v1/auth/verify-email` | verify-token | Mark the user's email as verified. |
| `POST /api/v1/auth/resend-verification` | Bearer | Re-send the verification mail (auth-required and limited per account to avoid spam). `200` with `{"message", "email_verified"}`: `email_verified: true` means the address is confirmed already and nothing was sent, `false` that a new mail went to the mail server. `503` when the mail did not go out (no SMTP on this server, or delivery failed). `429` past 3 requests a minute or 5 a day, or once the address has had its account emails for the day (see Rate Limiting). |
| `GET /api/v1/auth/passkeys` | Bearer | List the account's passkeys, oldest first (`id`, `credential_id`, `label`, `created_at`, `last_used_at`). `label` is empty for one nobody has named. |
| `POST /api/v1/auth/passkeys/options` | Bearer | First step of adding a passkey. Body `{"password"}`: the session alone is not enough. Returns `{"options", "state"}` as above, for `navigator.credentials.create()`. `400` for a wrong password, `409` (`passkey_limit`) for an account that has 10. |
| `POST /api/v1/auth/passkeys` | Bearer | Second step. Body `{"state", "credential": {"rawId", "response": {"clientDataJSON", "attestationObject"}}}`. Returns the passkey (`201`), named after the password manager that keeps it if the server knows it, and tells the owner by email. `400` (`passkey_state_invalid`, `passkey_rejected`), `409` (`passkey_exists`, `passkey_limit`). |
| `PATCH /api/v1/auth/passkeys/{passkey_id}` | Bearer | Rename a passkey. Body `{"label"}`, 1 to 100 characters. `404` for one that is not the account's. |
| `DELETE /api/v1/auth/passkeys/{passkey_id}` | Bearer | Remove a passkey (`204`): it no longer signs in. Existing sign-ins go on, also those it started; a password reset ends them. `404` for one that is not the account's. |
| `DELETE /api/v1/auth/account` | Bearer | Self-service account deletion (GDPR Art. 17). Requires re-confirmation: current password, registered email, and the literal string `DELETE`. Success is `204`. `400` when the password or the email does not match, without saying which; the audit log records it as `auth.account_deletion.failure` with the account's id and nothing that was entered. The only active admin gets `409`, whether or not the password and the email match. `429` past 1 request a minute per IP or 5 an hour per account (see [Rate Limiting](#rate-limiting)). Free / never-paid accounts are hard-deleted; an account linked to Stripe is retained in a restricted state — only `email`, the Stripe customer id, the last `tier`, and `created_at` are kept for the 10-year HGB §257 / AO §147 invoice record (permitted by GDPR Art. 17(3)(b)), every other personal field is erased, and the row is hard-deleted at the end of the retention period. Any active Stripe subscription is cancelled first; a Stripe API error returns `500` and leaves the account unchanged. See [`docs/gdpr-account-deletion-design.md`](./gdpr-account-deletion-design.md). |

An email address is one account whatever the case of its letters A–Z:
`Anna@example.com` and `anna@example.com` cannot be two accounts,
signing in and a password reset find the account in either, and
deleting the account takes either as its confirmation. Other letters
before the @ count as typed, after Unicode normalization (`Ä` is not
`ä`). Emails go to the address as it was registered.

**API keys (`/api/v1/keys`)**

| Method + Path | Auth | Purpose |
|---|---|---|
| `POST /api/v1/keys` | Bearer | Create a new API key bound to the authenticated user (`201`). Plaintext key is shown exactly once in the response. JSON body `{"label": "…"}` — `label` is optional (at most 100 characters, default `My API Key`), the body is not: send `{}` for the default. An account holds at most 25 active keys; beyond that the response is `409 Conflict` — revoke a key you no longer use first. |
| `GET /api/v1/keys` | Bearer | List the user's active keys (`id`, `label`, `created_at`, `last_used_at`, `is_active`). The key itself is never shown again. |
| `DELETE /api/v1/keys/{id}` | Bearer | Revoke a key. |

**Billing (`/api/v1/billing/*`)**

| Method + Path | Auth | Purpose |
|---|---|---|
| `POST /api/v1/billing/checkout/{tier}` | Bearer | Start a Stripe Checkout for `pro` / `business`. Body MUST include `withdrawal_waiver_acknowledged: true` (BGB §356 (5) consent — see § 9 of filemorph.io's Terms of Use). Returns the Stripe Checkout URL; a `billing.checkout.withdrawal_waiver_recorded` audit event is written before the redirect. |
| `POST /api/v1/billing/portal` | Bearer | Return a Stripe Customer Portal URL so the user can manage card / cancel / re-subscribe. |
| `POST /api/v1/billing/cancellation` | none | Cancel a Pro / Business contract online without logging in (§ 312k BGB). JSON body: `email` (identifies the account; the confirmation goes to the address stored on a matching account, otherwise to this one), `contract` (`pro` / `business`), `kind` (`ordinary` / `extraordinary`), `reason` (at most 1000 characters, kept only for `extraordinary`, with control and invisible formatting characters removed), `end` (`earliest` / `date`) and `end_date` (ISO date, required for `end: "date"`, not before yesterday in UTC, so the visitor's own today is accepted in every time zone) — anything else is a `422`. Answers every valid request with `200 {"received_at": "2026-09-29T12:05:31Z", "email_sent": true}`, the same whether or not the address belongs to an account; `email_sent` is `false` when the confirmation (content, time of receipt, end of the contract) could not be handed to the mail server or was held back (filled honeypot, below). The reason is repeated in the confirmation only for an address that belongs to an account. An ordinary cancellation at the earliest date for an account with exactly one live subscription of that plan is set to end with the billing period in Stripe; every other case is emailed to the operator (`CONTACT_FORM_RECIPIENT_EMAIL` → `SMTP_REPLY_TO` → `SMTP_FROM_EMAIL`) to handle. Writes the audit events `billing.cancellation.received` and `billing.cancellation.scheduled` or `billing.cancellation.manual_review` (the matching account, if any; nothing derived from the email address, no IP address); with `AUDIT_FAIL_CLOSED`, a receipt that can't be recorded is a `500` before anything is done. Unlike `/contact`, a filled honeypot field is not dropped — a password manager may fill it on a real cancellation: the request goes to the operator marked as suspected spam, nothing is changed in Stripe, no confirmation is sent, and the answer says `email_sent: false`. `503` when `STRIPE_SECRET_KEY` or `DATABASE_URL` is unset. |
| `POST /api/v1/billing/webhook` | Stripe signature | Stripe → FileMorph webhook receiver. Handles `customer.subscription.{created,updated,deleted}` (tier sync from price + status) and `invoice.payment_failed` (dunning: marks `subscription_status=past_due`, sends a "payment failed — update your card" email once per retry cycle, keeps the paid tier during Stripe's grace window, and downgrades to Free only on a terminal status). Not exposed in OpenAPI. |

For schema details (request bodies, response shapes), open the auto-generated Swagger UI at `/docs` on the live deployment.

### AI operations — PII redaction (Enterprise Edition add-on)

Respond only when `AI_OPERATIONS_ENABLED` is set; otherwise `503 ai_unavailable`.
Two-phase. See [`pii-redaction.md`](pii-redaction.md) for capability + limits.

| Method | Endpoint | Body | Notes |
|---|---|---|---|
| `POST` | `/api/v1/ai/redact/detect` | `file`, `entity_types` (optional CSV) | **Free**, open to anonymous/free. Returns JSON `{findings:[{entity_type,value,location,confidence}], count, credits_estimate, credits_remaining}`. |
| `POST` | `/api/v1/ai/redact/apply` | `file`, `entity_types` (optional), `mode` (`replace`\|`mask`\|`remove`, default `replace`) | **Paid-tier only, credit-metered.** Returns the redacted file as a download — DOCX and XLSX keep their format, every text input comes back as UTF-8 text named `<name>.redacted.txt` — with headers `X-FileMorph-AI-Entities-Redacted`, `X-FileMorph-AI-Credits-Cost` and, when your tier has a monthly credit limit, `X-FileMorph-AI-Credits-Remaining`. |

`entity_types` is a comma-separated subset of `EMAIL`, `IBAN`, `PHONE`, `IPV4`,
`CREDIT_CARD` (case-insensitive); empty means all of them.

Each successful `apply` costs `AI_CREDIT_COST_REDACT` credits (default `1`),
counted against your tier's monthly allotment (calendar month, UTC;
`ai_credits_per_month` in `app/core/quotas.py`, unlimited on Enterprise). The
charge is made only after the output passed verification, so a failed run
costs nothing. `detect` is free: `credits_estimate` is what `apply` would
charge, and `credits_remaining` is `null` when there is no limit to count
against (anonymous callers, unlimited tiers).

Supported inputs: UTF-8 text (`.txt`, `.md`, `.csv`, `.tsv`, `.json`, `.xml`,
`.html`, `.yaml`, `.ini`, `.log` and a few aliases, or no extension), DOCX,
XLSX. Responses are credit-denominated only —
no model id, token count, or euro cost. Error codes (`X-FileMorph-Error-Code`):
`ai_unavailable` (503), `ai_plan_required` (403), `ai_credits_exhausted` (402),
`unsupported_format` (415, incl. PDF by design), `input_too_large` (413, the
limit as `max_size_mb` in the body),
`file_type_not_permitted` (400), `unknown_entity_type` (400),
`document_unreadable` (400),
`redaction_verification_failed` (500, fail-closed — no file returned),
`output_cap_exceeded` (413), `server_busy` (503).

---

### POST `/api/v1/convert`

Convert a file from one format to another.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The file to convert |
| `target_format` | string | Yes | Target format extension, e.g. `jpg`, `pdf`, `mp3` |
| `quality` | integer | No | Quality 1–100 (default: 85). Applies to lossy targets (JPEG, WebP, AVIF, video, lossy audio), not to GIF |

**Response**: `200 OK` — the converted file as a download, named `<name>.<target_format>` — `<name>_pdfa.pdf` for `target_format=pdfa` (see [Download names](#download-names)). A DOCX → PDF conversion whose layout had to be simplified also carries `X-FileMorph-Warnings` (see [Conversion warnings](#conversion-warnings)).

**Example — HEIC to JPG**
```bash
curl -X POST http://localhost:8000/api/v1/convert \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@photo.heic" \
  -F "target_format=jpg" \
  -F "quality=90" \
  --output photo.jpg
```

**Example — DOCX to PDF**
```bash
curl -X POST http://localhost:8000/api/v1/convert \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@document.docx" \
  -F "target_format=pdf" \
  --output document.pdf
```

**Example — Python (requests)**
```python
import requests

key = "YOUR_KEY"
with open("photo.heic", "rb") as f:
    response = requests.post(
        "http://localhost:8000/api/v1/convert",
        headers={"X-API-Key": key},
        files={"file": ("photo.heic", f, "image/heic")},
        data={"target_format": "jpg", "quality": 85},
    )

with open("photo.jpg", "wb") as out:
    out.write(response.content)
```

**Example — JavaScript (fetch)**
```javascript
const formData = new FormData();
formData.append("file", fileInput.files[0]);
formData.append("target_format", "jpg");
formData.append("quality", "85");

const response = await fetch("http://localhost:8000/api/v1/convert", {
  method: "POST",
  headers: { "X-API-Key": "YOUR_KEY" },
  body: formData,
});

const blob = await response.blob();
const url = URL.createObjectURL(blob);
// use url for download link
```

---

### POST `/api/v1/compress`

Reduce a file's size by re-encoding at a lower quality, keeping the same format.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The file to compress |
| `quality` | integer | No | Quality 1 (smallest) – 100 (best). Defaults to 85. Mutually exclusive with `target_size_kb` |
| `target_size_kb` | integer | No | Maximum output size in KB, at least `5`. Searches for the best quality that fits and scales the image down when even quality 1 doesn't (JPEG/WebP/AVIF only). Mutually exclusive with `quality` |

**Supported formats**: JPG, JPEG, PNG, WebP, AVIF, TIFF, TIF · MP4, MOV, AVI, MKV, WebM. FLV and WMV can be converted but not compressed (`422`). A video keeps its container; see [`formats.md`](formats.md#video) for the codecs and how `quality` maps onto them.

`target_size_kb` is JPEG/WebP/AVIF only — PNG/TIFF are lossless and quality has no effect on them. Sending `target_size_kb` with a PNG returns `415`. AVIF/AV1 encode is more CPU-intensive than JPEG/WebP, and target-size runs several encode passes.

**Response**: `200 OK` — the compressed file as a download (same format, `_compressed` suffix in filename).

Never larger than the original: when the result of a JPEG, PNG or WebP is not smaller than the upload (a photo compressed harder already), the response is the original instead, with its metadata cut out and `X-FileMorph-Warnings: original=kept`. The file is put together anew from the parts of the picture: the coded image data is copied unchanged (not re-encoded), EXIF, XMP, IPTC, comments, thumbnails and other parts are left out (a file with a part that can't be judged keeps the re-encode); the colour profile and a JPEG's orientation stay. With `target_size_kb` that happens only if the original fits the target; then `X-FileMorph-Achieved-Bytes` is its size and `X-FileMorph-Final-Quality` is absent. A PNG or WebP that is turned (EXIF orientation) or animated, TIFF, AVIF and video keep the re-encode.

When `target_size_kb` is set, the response also carries:

| Header | Description |
|---|---|
| `X-FileMorph-Achieved-Bytes` | Actual output size in bytes |
| `X-FileMorph-Final-Quality` | Quality value the search settled on (1–100) |
| `X-FileMorph-Converged` | `true` if the output is at most the target, else `false` |
| `X-FileMorph-Warnings` | Only when the image was scaled down, the target can't be reached, or the original came back (`original=kept`) — see [Target-size notes](#target-size-notes) |

The target is an upper bound: the result is the best quality whose output is at most `target_size_kb`, never above it (an image that already fits at quality 95 is returned at 95 — or as the original, if that is smaller: `original=kept`). If even quality `1` is too big, the image is scaled down — to where a good quality fits — and searched again; `X-FileMorph-Warnings: resized=<w>x<h>` names the new pixel size. The image's colour profile (ICC) stays in the result and counts toward the target; one that would take more than a quarter of the target is dropped instead. Only an image whose smallest size — short edge 16 px, quality `1` — still doesn't fit stays above the target: then it comes back unscaled at quality `1`, with `X-FileMorph-Converged: false` and `target=missed`.

**Example — Compress a JPG to 70% quality**
```bash
curl -X POST http://localhost:8000/api/v1/compress \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@large_photo.jpg" \
  -F "quality=70" \
  --output smaller_photo.jpg
```

**Example — Compress a JPG to a 500 KB target**
```bash
curl -X POST http://localhost:8000/api/v1/compress \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@large_photo.jpg" \
  -F "target_size_kb=500" \
  -D headers.txt \
  --output capped_photo.jpg

# headers.txt now contains X-FileMorph-Achieved-Bytes / X-FileMorph-Final-Quality
```

**Example — Compress a video**
```bash
curl -X POST http://localhost:8000/api/v1/compress \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@recording.mp4" \
  -F "quality=60" \
  --output recording_compressed.mp4
```

**Quality guide for images**

| Quality | Typical size reduction | Visual difference |
|---|---|---|
| 90 | ~20% | Nearly invisible |
| 80 | ~40% | Very subtle |
| 70 | ~55% | Slightly noticeable on close inspection |
| 60 | ~65% | Noticeable, acceptable for web thumbnails |
| 50 | ~70% | Clearly visible, good for previews |

---

### POST `/api/v1/pdf/extract`

Write a new PDF containing only a selected page range — a structural *morph*,
not a format conversion. Text, fonts and vector content are copied intact.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The source PDF (must be a `.pdf`) |
| `pages` | string | Yes | 1-based page selection — comma-separated singletons and `a-b` ranges, e.g. `1-3,5`. Sorted + de-duplicated; a page selected twice counts once. At most 65 536 characters. |

**Response**: `200 OK` (`application/pdf`) — the extracted pages as a download
(`_pages.pdf` suffix). An empty / reversed (`5-3`) / out-of-range / non-numeric
selection, or one longer than 65 536 characters, is a `400`; a non-PDF input is
a `422`. A selection may resolve to at
most 10 000 pages; a larger one is a `400` with `pdf_too_many_pages` (see
[Error codes](#error-codes)). The pages are extracted in their own process
with memory, time and file size limits; a PDF too large or complex for them
is a `400` with `pdf_too_complex`, whose `detail` names the next step: select
fewer pages and extract them in parts.

```bash
curl -X POST http://localhost:8000/api/v1/pdf/extract \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@report.pdf" \
  -F "pages=1-3,5" \
  --output report_pages.pdf
```

---

### POST `/api/v1/pdf/split`

Split a PDF into one single-page PDF per page, bundled as a ZIP.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The source PDF (must be a `.pdf`) |

**Response**: `200 OK` (`application/zip`) — one entry per page
(`page_001.pdf`, `page_002.pdf`, … zero-padded to the page count's width, so
entries sort correctly), `_pages.zip` suffix. A non-PDF input is a `422`; a
document over **10 000 pages** is a `400` with `pdf_too_many_pages` (rejected
before any work). The pages must also fit the tier output cap: the split
stops with a `413` as soon as they pass it. The split runs in its own process
with memory, time and file size limits; a PDF too large or complex for them
is a `400` with `pdf_too_complex`, whose `detail` names the next step: extract
fewer pages with `/api/v1/pdf/extract` and split them in parts.

```bash
curl -X POST http://localhost:8000/api/v1/pdf/split \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@report.pdf" \
  --output report_pages.zip
```

---

### POST `/api/v1/pdf/compress`

Shrink a PDF to at most a byte budget by recompressing its embedded raster
images, scaling them down if needed. Page count, layout and every glyph are
preserved; text/fonts/vector content are left intact. Honest by design — a PDF
with no recompressible images comes back valid and unchanged-in-content (see the
headers below), never a fake compression claim.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The source PDF (must be a `.pdf`) |
| `target_kb` | integer | Yes | Maximum output size in KB (`> 0`). The embedded images are recompressed via binary search on a global JPEG quality; when even the lowest quality is too big, their resolution is lowered and the search runs again. |

**Response**: `200 OK` (`application/pdf`) — the compressed PDF as a download
(`_compressed.pdf` suffix), plus:

| Header | Description |
|---|---|
| `X-FileMorph-Achieved-Bytes` | Actual output size in bytes |
| `X-FileMorph-Converged` | `true` if the output is at most the target, else `false` |
| `X-FileMorph-Recompressible-Images` | How many embedded images the engine could recompress (`0` ⇒ nothing to shrink) |
| `X-FileMorph-Warnings` | `scaled=<percent>` when the images were scaled down to fit — see [Target-size notes](#target-size-notes) |

A `target_kb` above the tier output cap is a `413` (rejected before any work);
a value beyond a 2 GB sanity ceiling, or a non-PDF / corrupt input, is a
`422` / `400`. A text/vector-only PDF returns `200` with
`X-FileMorph-Recompressible-Images: 0`; `X-FileMorph-Converged` is `true` only
if it already fits. A PDF whose text and fonts alone exceed the target gets
`false` as well: scaling images can't help it.
The compression runs in its own process with memory, time and file size
limits; a PDF too large or complex for them is a `400` with `X-FileMorph-Error-Code:
pdf_too_complex`, whose `detail` names the next step: extract fewer pages with
`/api/v1/pdf/extract` and compress them in parts.

```bash
curl -X POST http://localhost:8000/api/v1/pdf/compress \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@scan.pdf" \
  -F "target_kb=500" \
  -D headers.txt \
  --output scan_compressed.pdf

# headers.txt now carries X-FileMorph-Achieved-Bytes / -Converged /
# -Recompressible-Images
```

---

### POST `/api/v1/pdf/insert`

Insert a whole second file into a PDF — at the start, after a given page or at
the end. The file can be a PDF, a Word document (`.docx`) or an image; an image
becomes one page. The PDF keeps its bookmarks (leading to their pages, except
as noted below), links, form fields, document info and XMP metadata. Its page
labels (printed numbers such as i, ii, 1) survive only when the pages are
appended — anywhere else viewers fall back to plain page numbers. The inserted
file's bookmarks are not taken over, and a link, button or page action on an
inserted page whose destination or "go to" action could lead into the PDF is
dropped — one to a destination name the PDF uses as well, for instance, or to a
name that isn't plain ASCII text, which viewers may read in different ways —
and so is one to a name that exists nowhere. This is a best effort: actions
that run JavaScript, give a viewer command (such as "first page"), follow an
article thread or act on form fields (submit, reset, hide), the actions of a
form field's parent, a page's steps in full-screen presentations, and web
addresses and links to other files, which a viewer may resolve to a place in
the document itself (`#page=2`), are not checked. A name in the inserted file
that a viewer reads as one of the PDF's — the same name, where the PDF keeps
its names in the older `/Dests` dictionary, or a crafted one — may still make
some of the PDF's own links and bookmarks lead to the inserted pages; likewise,
a name of the PDF that isn't plain ASCII text may read as one of the inserted
file's and keep a jump on an inserted page that leads into the PDF. A bookmark
or link of the PDF that gives its page by number keeps the number, so pages
inserted before that page shift where it leads. Where the PDF keeps its
destination names in a tree with `/Kids` at its root (pdfTeX does past six
names), pypdf 7.2 and later take the inserted file's names over as well; with
an older pypdf they are not taken over, and all named links on the inserted
pages are dropped.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `file` | file | Yes | The PDF to insert into (must be a `.pdf`) |
| `insert_file` | file | Yes | What to insert: a `.pdf` (all its pages), a `.docx` (converted with LibreOffice) or an image (`jpg`, `png`, `webp`, `avif`, `heic`, `tiff`, `gif`, `bmp`, `ico`; one page — a multi-page TIFF a page each — metadata stripped and turned upright) |
| `after_page` | integer | No | Insert after this page, counted from the PDF's first page (not its printed page numbers); `0` inserts at the start. Leave it out to append at the end. |

An image page — each page of a multi-page TIFF — gets the size of the page
before it (the first page when it goes at the start), turned to the image's
orientation, with the image fitted and centred. PDF and Word pages keep their own size.

**Response**: `200 OK` (`application/pdf`) — the combined PDF as a download
(`_inserted.pdf` suffix), plus:

| Header | Description |
|---|---|
| `X-FileMorph-Inserted-Pages` | How many pages were inserted |
| `X-FileMorph-Page-Count` | The result's page count |

Each file must fit the tier's upload cap, the result its output cap (`413`
otherwise), and both together at most **10 000 pages** (`400`,
`pdf_too_many_pages`). The request counts as one call. An error about one of
the two files or the position carries `X-FileMorph-Error-Field: file`,
`insert_file` or `after_page`, so a client can show it next to that field:

- `after_page` past the PDF's last page is a `400` with `invalid_position`, and
  `X-FileMorph-Page-Count` carries the PDF's page count.
- An `insert_file` of another type is a `415` with `unsupported_format`; a
  non-PDF `file` is a `422`. A malformed field (e.g. a negative `after_page`)
  is FastAPI's validation `422`, without `X-FileMorph-Error-Field`.
- A Word file on a server without LibreOffice (or one set to the `mammoth`
  engine), a file named `.docx` that isn't one, one over 300 MB unpacked,
  with a ZIP directory over 1 MB or packed in a way Word doesn't use, or one
  LibreOffice can't convert, is a
  `400` with `word_not_converted`: save it as a PDF in Word and insert the
  PDF. An image that can't be decoded is a `400` with
  `image_unreadable`, a damaged page of a multi-page TIFF one with
  `tiff_damaged`, one over the size limit `decompression_bomb`.
- An unreadable or locked PDF is a `400` with `invalid_pdf`, `pdf_encrypted` or
  `pdf_encryption_unsupported`.

The pages are combined in their own process with memory, time and file size
limits; files too large or complex for them are a `400` with `pdf_too_complex`.
A PDF marked as PDF/A keeps the mark, which the inserted pages need not meet:
convert the result with `target_format=pdfa` to be sure. The form fields of
an inserted PDF come along with its pages.

```bash
curl -X POST http://localhost:8000/api/v1/pdf/insert \
  -H "X-API-Key: YOUR_KEY" \
  -F "file=@thesis.pdf" \
  -F "insert_file=@statement.docx" \
  -F "after_page=21" \
  -D headers.txt \
  --output thesis_inserted.pdf

# headers.txt now carries X-FileMorph-Inserted-Pages / -Page-Count
```

---

### POST `/api/v1/convert/batch`

Convert several files in one request. Returns a ZIP archive with all converted outputs.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `files` | files (≥1) | Yes | One or more files to convert |
| `target_formats` | string[] | Yes | Target format per file, repeated once per file in the same order (length must match `files`, otherwise `422`; a value longer than 16 characters also refuses the whole batch with `422`) |
| `quality` | integer | No | Quality 1–100 (default 85). Applied uniformly. |

**Response**: `200 OK` (`application/zip`, named `filemorph-batch.zip`) — archive with one entry per successful conversion. If at least one file fails, a `manifest.json` is added at archive root listing per-file results (success ZIP-only is preferred for all-success runs to keep the output clean). The `X-FileMorph-Batch-*` headers carry the counts and the failed files (see [Batch headers](#batch-headers)); `X-FileMorph-Batch-Failed` above `0` means the ZIP holds a `manifest.json`.

A run with **every** file failing returns `422 Unprocessable Content` with a JSON body listing per-file errors.

```bash
curl -X POST http://localhost:8000/api/v1/convert/batch \
  -H "X-API-Key: YOUR_KEY" \
  -F "files=@a.heic" -F "files=@b.png" -F "files=@c.gif" \
  -F "target_formats=jpg" -F "target_formats=jpg" -F "target_formats=jpg" \
  --output batch.zip
```

---

### POST `/api/v1/compress/batch`

Compress several files in one request. Same response shape as `/convert/batch`.

**Authentication**: Optional — `X-API-Key` or `Authorization: Bearer`; without credentials the request runs on the anonymous tier (see [Authentication](#authentication))

**Request**: `multipart/form-data`

| Field | Type | Required | Description |
|---|---|---|---|
| `files` | files (≥1) | Yes | One or more files to compress |
| `quality` | integer | No | Quality 1–100 (default 85). Mutually exclusive with `target_size_kb`. |
| `target_size_kb` | integer | No | Maximum size in KB (at least `5`), applied to each file as for `/compress`; a file scaled down to fit is listed in `X-FileMorph-Batch-Notes`. JPEG/WebP/AVIF only — any other file in the batch fails on its own, with an `error_message` saying so. Mutually exclusive with `quality`. |

```bash
curl -X POST http://localhost:8000/api/v1/compress/batch \
  -H "X-API-Key: YOUR_KEY" \
  -F "files=@photo1.jpg" -F "files=@photo2.jpg" \
  -F "quality=70" \
  --output batch.zip
```

---

### GET `/api/v1/formats`

Returns all supported conversion and compression formats.

**Authentication**: Not required

**Response**: `200 OK` — JSON. An excerpt: `conversions` has one key per
source format, and only seven of them are shown here.

```json
{
  "conversions": {
    "jpg": ["jpeg", "png", "webp", "bmp", "tiff", "tif", "gif", "ico", "avif", "pdf"],
    "heic": ["jpg", "jpeg", "png", "webp", "bmp", "tiff", "tif", "gif", "ico", "avif", "pdf"],
    "docx": ["pdf", "txt"],
    "txt": ["pdf"],
    "csv": ["xlsx", "json"],
    "mp4": ["avi", "mov", "mkv", "webm", "flv", "wmv", "gif", "mp3", "m4a", "wav", "flac", "ogg", "aac", "opus", "wma"],
    "mp3": ["wav", "flac", "ogg", "m4a", "aac", "wma", "opus"]
  },
  "compression": {
    "image": ["jpg", "jpeg", "png", "webp", "tiff", "tif", "avif"],
    "video": ["mp4", "avi", "mov", "mkv", "webm"]
  }
}
```

Use this endpoint to populate format selection dropdowns in your application.

---

### GET `/api/v1/health`

Health check for monitoring and load balancer probes.

**Authentication**: Not required

**Response**: `200 OK` — JSON

```json
{"status": "ok"}
```

`/api/v1/health` is the unauthenticated liveness probe — it stays deliberately minimal
(no version or codec flags) so a public hit does not disclose deployment internals
(pentest finding PT-011). For readiness, use `GET /api/v1/ready`: it checks that the
database answers (reported as `skipped` when none is configured) and that the temp
directory is writable, e.g. `{"status": "ready", "checks": {"database": "ok",
"tempdir": "ok"}}`, and returns `503` with `"status": "not_ready"` when a check
fails. It does not check ffmpeg — the startup log warns when ffmpeg is missing.

---

### POST `/api/v1/contact`

Public contact form, linked from the German Impressum as the second, fast-direct contact channel required by DDG §5 (ECJ C-298/07). Anonymous; works on the Community edition too — the message is emailed to the operator (recipient resolved from `CONTACT_FORM_RECIPIENT_EMAIL` → `SMTP_REPLY_TO` → `SMTP_FROM_EMAIL`), with `Reply-To` set to the submitter. **The message is not persisted server-side** — only an audit event with the visitor's locale is recorded, nothing derived from the email address.

**Authentication**: Not required · **Rate limit**: 5 / hour per IP, 20 / hour per IPv6 /48

**Request body** (JSON): `email` (required), `message` (required, 20–5000 chars), `name` (optional, ≤120), `subject` (optional, ≤160; sent on one line — line breaks and runs of whitespace become a single space). Anti-spam: a hidden honeypot field plus the rate limit — automated-looking submissions receive a normal `200` and are silently dropped.

**Responses**: `200 {"detail": "Message sent."}` on success; `422` on validation errors; `429` when rate-limited; `502` if the mail cannot be sent; `503` if this server has no mail set up (both times the UI offers the direct `mailto:` fallback).

---

## Response Headers

Every successful conversion / compression carries integrity and classification metadata in response headers. CORS-enabled deployments expose these to browser clients (see `expose_headers` in `app/main.py`).

| Header | Value | Set on |
|---|---|---|
| `X-Output-SHA256` | Hex-encoded SHA-256 of the response body | every single-file `/convert` and `/compress` (not the batch ZIPs) |
| `X-Data-Classification` | One of `public`, `internal`, `confidential`, `restricted` | every response — echoes the request header value, defaults to `internal` when absent (NEU-C.3 / BSI-style taxonomy) |
| `X-FileMorph-Achieved-Bytes` | Actual output size in bytes | on `/compress` calls with `target_size_kb`, and on `/pdf/compress` |
| `X-FileMorph-Final-Quality` | Quality value the binary search settled on (1–100) | only on `/compress` calls with `target_size_kb` |
| `X-FileMorph-Converged` | `true` if the output is at most the target size, else `false` | on `/compress` calls with `target_size_kb`, and on `/pdf/compress` |
| `X-FileMorph-Batch-Total`, `X-FileMorph-Batch-Succeeded`, `X-FileMorph-Batch-Failed` | File counts of the batch | every `200` from `/convert/batch` and `/compress/batch` |
| `X-FileMorph-Batch-Failures` | The failed files and why (see [Batch headers](#batch-headers)) | batch `200` responses in which at least one file failed |
| `X-FileMorph-Batch-Failure-Codes` | The failed files with the code of each failure (see [Batch headers](#batch-headers)) | the same responses |
| `X-FileMorph-Batch-Notes` | The files with notes, e.g. scaled down to fit (see [Batch headers](#batch-headers)) | `/compress/batch` and `/convert/batch` `200` responses in which at least one file has notes |
| `X-FileMorph-Error-Code` | A fixed code for the reason of an error (see [Error codes](#error-codes)) | the error responses listed there |
| `X-FileMorph-Error-Field` | The form field an error is about: `file`, `insert_file` or `after_page` | `/pdf/insert` errors about one of its inputs |
| `X-FileMorph-Inserted-Pages`, `X-FileMorph-Page-Count` | Pages inserted, and the result's page count | every `200` from `/pdf/insert`; `X-FileMorph-Page-Count` also carries the PDF's page count on `invalid_position` |
| `X-FileMorph-Warnings` | Comma-separated `key=value` tokens (see [Conversion warnings](#conversion-warnings) and [Target-size notes](#target-size-notes)) | `/convert` DOCX → PDF, when the layout had to be simplified, and a multi-page TIFF converted to a picture format (`pages=first`); `/compress`, when the original came back (`original=kept`), and with `target_size_kb` when the image was scaled down or the target can't be reached; `/pdf/compress`, when the images were scaled down |
| `Retry-After` | Seconds the client should wait before retrying | on `503 Service Unavailable` (global concurrency cap) and on every `429` except the rate limiter's (slowapi, see Rate Limiting) and the per-address budgets' (account emails, failed sign-ins) — e.g. the per-tier concurrency cap and the monthly call quota |

The `X-Data-Classification` value is also written to the audit-log entry for the request, so a downstream auditor can answer "what classification of data was processed in this call" from the database alone (see `app/core/audit.py`).

### Batch headers

`X-FileMorph-Batch-Failures` lists each failed file as `<name>|<reason>`,
entries separated by `;`. Name and reason are percent-encoded, so a `|` or `;`
inside them cannot break the list — for example
`two.png|Conversion%20failed.%20Verify%20the%20file%20is%20valid.`. The header
is capped at about 4 KB: a longer list is cut and ends with the entry `...`,
while `manifest.json` in the ZIP always lists every file. The three count
headers always carry the full totals. A batch in which every file failed
returns the `422` JSON body instead, without these headers.

`X-FileMorph-Batch-Failure-Codes` lists the same files with the
[code](#error-codes) of each failure instead of its text, as
`<name>|<code>` or, for a code that carries numbers (see
[Error codes](#error-codes)), `<name>|<code>|<values>`
— the values form-encoded, then percent-encoded like every field, for
example `big.jpg|input_too_large|max_size_mb%3D20`. A client can word each
failure in its own language from it; the web UI does. It comes before
`X-FileMorph-Batch-Failures` within the same 4 KB, and is cut the same way.
`manifest.json` and the `422` body carry the code and the numbers per file as
`error_code` and `error_values`.

`X-FileMorph-Batch-Notes` lists, in the same form, each file that has notes,
within what the failure lists leave of the same 4 KB; the value is its comma-joined
[target-size notes](#target-size-notes) (`/convert/batch`: `pages=first`, see
[Conversion warnings](#conversion-warnings)), for example
`photo_compressed.jpg|resized%3D2400x1600`. The ZIP then contains
`manifest.json` too, with each file's `notes`.

### Error codes

Some error responses carry `X-FileMorph-Error-Code`, a fixed string a client
can branch on (the `detail` text may change):

| Code | Status | Meaning |
|---|---|---|
| `input_too_large` | `413` | A file is larger than your tier allows per file. The JSON body adds `max_size_mb`, that limit in MB |
| `output_cap_exceeded` | `413` | The result is larger than your tier's output cap. XLSX → CSV, JSON → CSV, CSV → JSON, `/pdf/split` and `/pdf/insert` stop writing as soon as they pass it; Markdown → HTML and DOCX → TXT stop once their output passes it |
| `request_too_large` | `413` | The request is larger than this server takes: `MAX_UPLOAD_SIZE_MB` (default: 100 MB) on a file endpoint, 1 MB on any other — refused before any work. The JSON body adds `max_size_mb`, that limit in MB |
| `target_size_exceeds_cap` | `413` | `target_size_kb` (`/compress`, `/compress/batch`) or `target_kb` (`/pdf/compress`) is above your tier's output cap — rejected before any work |
| `batch_too_large` | `400` | `/convert/batch`, `/compress/batch`: more files than your tier allows per request — rejected before any work |
| `compress_failed` | `500` | `/compress`: the compression failed for a reason the server names only in its log; the file may be damaged or not what its extension says |
| `convert_failed` | `500` | `/convert`: the conversion failed for a reason the server names only in its log; the file may be damaged or not what its extension says |
| `decompression_bomb` | `400` | The image's dimensions exceed the decoder's safety limit (`/convert`, `/compress`, an image for `/pdf/insert`) |
| `docx_unreadable` | `400` | `/convert` DOCX → PDF, DOCX → TXT: the file isn't a Word document in `.docx` format (a renamed RTF or DOC, a Word file protected with a password) or is damaged. Open it in Word, save it as a `.docx` without a password and try again |
| `file_too_complex` | `400` | `/convert`: the file is too large or complex to convert within the memory, time and file size limits — a table (XLSX → CSV, CSV → XLSX, CSV → JSON, JSON → CSV), DOCX → TXT, TXT → PDF, Markdown, DOCX → PDF through mammoth, a PDF → PDF, or a PDF → PDF/A; a Word file over 300 MB unpacked, packed in a way Word doesn't use, or with a ZIP directory over 1 MB, i.e. tens of thousands of parts (DOCX → PDF, DOCX → TXT); HTML over 10 MB for the PDF, a few thousand pages of text: an HTML file, a mail's HTML or what Markdown or a DOCX makes (HTML → PDF, EML → PDF, Markdown → PDF, DOCX → PDF through mammoth); a PDF whose text can't be extracted within 30 seconds (PDF → TXT); a PDF with an extreme number of annotations, form fields and bookmarks (PDF/A); a PDF portfolio that Ghostscript fails on, for example because the PDFs in it take more than 2 GiB or 10,000 files of temporary space (PDF/A). Split it into smaller files. A Word document nested deeper than the converter can follow — from about 50 tables one inside the other (DOCX → PDF through mammoth) or a chain of about a thousand linked parts (DOCX → TXT) — gets the same code: save it in Word in the format you need instead |
| `file_type_not_permitted` | `400` | The file starts like a program or script (PE, ELF, shell, PHP), whatever its extension — refused on every upload route before any decoder runs. In a batch only that file fails, as a per-file error without the header |
| `image_unreadable` | `400` | An image that isn't in a supported format or is too damaged to be recognised (`/convert`, `/compress`, `/pdf/insert`) |
| `invalid_input` | `400` | A problem you can fix that has no code of its own, named in `detail`. The problems this table lists have their own codes; treat it as the general case |
| `invalid_page_selection` | `400` | `/pdf/extract`: the `pages` selection is malformed, out of range or longer than 65 536 characters |
| `invalid_pdf` | `400` | `/pdf/extract`, `/pdf/split`, `/pdf/compress`, `/pdf/insert`: the PDF can't be read; `/pdf/extract`, `/pdf/split` and `/pdf/insert` also for a PDF with no pages. `/convert`: a PDF converted to TXT, PDF or PDF/A that can't be read; to PDF and PDF/A also for a PDF with no pages |
| `invalid_position` | `400` | `/pdf/insert`: `after_page` is past the PDF's last page; `X-FileMorph-Page-Count` carries its page count |
| `json_not_table` | `400` | `/convert` JSON → CSV: the JSON is not a non-empty array of objects |
| `media_out_of_time` | `400` | `/convert`, `/compress` and their batch routes: the time a request has for its audio and video work (`MEDIA_SUBPROCESS_TIMEOUT_SECONDS`, 85 s by default, shared by a batch's files) ran out before this file was done — in a batch, the files before it took it. Send it again on its own. The JSON body adds `seconds`, that limit |
| `media_too_complex` | `400` | `/convert`, `/compress`: the audio or video file is too large or complex to convert within the memory and CPU time limits. Convert a shorter part or a lower resolution |
| `media_too_long` | `400` | `/convert`, `/compress`: the audio or video file takes longer than `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` (85 s by default) to convert (video → GIF: `video_too_complex`). The JSON body adds `seconds`, that limit |
| `media_unsupported` | `400` | `/convert`, `/compress`: the file isn't in one of the audio or video formats FileMorph reads, or has a stream in a codec outside them |
| `no_audio_track` | `400` | `/convert` video → audio (MP3, M4A, WAV, …): the video has no sound to save. Choose a video with sound |
| `no_video_picture` | `400` | `/convert` video → GIF: the file has no video picture, e.g. an audio file. Choose a video file |
| `passkey_exists` | `409` | `/auth/passkeys`: this passkey has been added already, to this account or another |
| `passkey_limit` | `409` | `/auth/passkeys`, `/auth/passkeys/options`: the account has as many passkeys as it can. Remove one first. The JSON body adds `max`, that number |
| `passkey_rejected` | `400` | `/auth/passkeys`: the new passkey failed the server's checks, for example because it was made for another site. Delete it in the password manager and add a new one |
| `passkey_state_invalid` | `400` | `/auth/passkeys`, `/auth/passkey-login`: the `state` is older than 5 minutes, was made for something else, or the account's password has changed since. Start again with the first step |
| `passkeys_unavailable` | `503` | Adding a passkey or signing in with one: `APP_BASE_URL` has no domain name with https (see [Passkeys](self-hosting.md#passkeys)) |
| `pdf_encrypted` | `400` | The PDF needs a password to open (`/pdf/extract`, `/pdf/split`, `/pdf/compress`, `/pdf/insert`, `/convert`); remove the password and upload it again |
| `pdf_encryption_unsupported` | `400` | The PDF is encrypted with a certificate or a method FileMorph can't open, so no password would help (`/pdf/extract`, `/pdf/split`, `/pdf/compress`, `/pdf/insert`, `/convert`); remove the protection, e.g. by asking the sender for an unprotected copy |
| `pdf_too_complex` | `400` | `/pdf/compress`: the PDF is too large or complex to compress within the memory, time and file size limits. Extract fewer pages with `/pdf/extract` and compress them in parts. `/pdf/split`: the same for splitting — extract fewer pages, then split them in parts. `/pdf/extract`: the PDF is too large or complex to extract the selected pages within those limits; select fewer pages. `/pdf/insert`: the files are too large or complex to combine within those limits |
| `pdf_too_many_pages` | `400` | Over the 10 000-page cap: `/pdf/split` for a PDF with more pages, `/pdf/extract` for a selection that covers more, `/pdf/insert` for both files together, `/convert` PDF → PDF and PDF → TXT for a PDF with more. Extract in parts of up to 10 000 pages; for `/pdf/split`, then split each part |
| `server_busy` | `503` | The server is at its global concurrency cap (`MAX_GLOBAL_CONCURRENCY`) and did not process the request; retry after `Retry-After` seconds |
| `target_size_unsupported` | `415` | `/compress`, `/compress/batch`: `target_size_kb` with a format other than JPEG, WebP or AVIF. Leave it out: video then compresses by quality, PNG and TIFF losslessly |
| `text_not_utf8` | `400` | `/convert`: a Markdown, CSV or JSON file that isn't UTF-8 text. Save it as UTF-8 |
| `tiff_damaged` | `400` | `/convert`, `/compress`, `/pdf/insert`: a page of a multi-page TIFF is damaged and can't be read. Save the file again |
| `tiff_too_large` | `400` | `/compress`, `/convert` to PDF or TIFF, `/pdf/insert` (field `insert_file`): a multi-page TIFF with more than 1 000 pages, or whose pages together take more memory than one colour image at the size limit (`FILEMORPH_IMAGE_MAX_MEGAPIXELS`, 89 by default; a black-and-white or grey page takes a quarter of a colour one), or whose pages take longer than 15 seconds to read — its pages are decoded at once. Split it into smaller files |
| `unsupported_format` | `415` | `/pdf/insert`: the file to insert is not a PDF, a `.docx` or a supported image. Also `/convert` (`400` for a file name without an extension, `422` for a pair FileMorph doesn't convert) and `/compress` (`422` for a format it doesn't compress) |
| `video_too_complex` | `400` | `/convert` video → GIF: the video has more than 4096 × 2160 pixels, or can't be turned into a GIF within 85 seconds. Use a shorter clip or a lower resolution |
| `video_too_large` | `400` | `/convert`, `/compress`: the video has more than 4096 × 2160 pixels per frame (video → GIF: `video_too_complex`). Export it at 4K or lower |
| `video_too_long` | `400` | `/convert` video → GIF: the video is longer than 30 seconds. It is refused, not cut short; shorten it first, or convert it to MP4 or WebM |
| `word_not_converted` | `400` | `/pdf/insert`: this server can't convert the Word file (no LibreOffice, or the `mammoth` engine), the file isn't a `.docx`, is over 300 MB unpacked, has a ZIP directory over 1 MB or is packed in a way Word doesn't use, or LibreOffice failed on it. Save it as a PDF in Word and insert the PDF |
| `workbook_empty` | `400` | `/convert` XLSX → CSV: the workbook has no worksheet with cells, e.g. only chart sheets. Add a worksheet with the data |

The redaction endpoints add codes of their own, listed under
[AI operations](#ai-operations--pii-redaction-enterprise-edition-add-on).
These refusals carry the number their `detail` names in the JSON body too,
next to `detail`, so a client can word the refusal itself: `max_size_mb`
(`input_too_large`, `request_too_large`), `seconds` (`media_too_long`,
`media_out_of_time`) and `max` (`passkey_limit`). Other refusals, such as `output_cap_exceeded`, name
their numbers only in `detail`. In a batch each failed file has its code and
these numbers as `error_code` and `error_values` (see
[Batch headers](#batch-headers)).
Errors without the header — for example validation errors (`422`), rate
limits (`429`), the catch-all `500` `"Internal server error."` and the PDF
tools' `500`s — are identified by status and `detail`.

### Conversion warnings

`/convert` sets `X-FileMorph-Warnings` when a DOCX → PDF conversion ran on the
pure-Python engine and its layout had to be simplified, or when a multi-page
TIFF became a picture format. The result is still returned (`200`). The
tokens, comma-separated:

- `engine=mammoth_fallback` — the document needed LibreOffice, but the
  pure-Python engine ran; `reason=soffice_unavailable` (LibreOffice is not
  installed, e.g. in the slim image) or `reason=soffice_runtime_error`
  (LibreOffice failed) says why.
- `simplified=<feature>` — one per feature the pure-Python engine dropped or
  flattened: `footnotes`, `endnotes`, `headers`, `footers`, `ole_objects`,
  `multi_section_layout`, `equations`, `multilevel_lists`.
- `fidelity=reduced` — the pure-Python engine reported other simplifications.
- `pages=first` — a multi-page TIFF converted to a picture format: the result
  is its first page. Convert it to PDF for a page each. `/convert/batch` lists
  it per file in `X-FileMorph-Batch-Notes` and `manifest.json`.

For example `engine=mammoth_fallback,reason=soffice_unavailable,simplified=footnotes`.
The engine routing is described in [`formats.md`](formats.md#notes-on-docx--pdf).

### Target-size notes

`/compress` and `/pdf/compress` add these tokens to
`X-FileMorph-Warnings`; `/compress/batch` lists them per file in
`X-FileMorph-Batch-Notes` and in `manifest.json`:

- `original=kept` — `/compress`, with or without `target_size_kb`: the
  result would not have been smaller than the upload, so the original came
  back with its metadata cut out (JPEG, PNG, WebP).
- `resized=<w>x<h>` — `/compress` with `target_size_kb`: not even quality 1
  fit, so the image was scaled down to `<w>` × `<h>` pixels.
- `target=missed` — `/compress` with `target_size_kb`: not even the smallest
  size (short edge 16 px, quality 1) fits, so the image comes back unscaled
  at quality 1, still larger than the target.
- `scaled=<percent>` — `/pdf/compress`: not even the lowest quality fit, so the
  embedded images were scaled down to `<percent>` % of their resolution. They
  keep their place and size on the page.

### Download names

`Content-Disposition` names the download after the uploaded file:

| Endpoint | Download name |
|---|---|
| `/convert` | `<name>.<target_format>`; `<name>_pdfa.pdf` for `target_format=pdfa` |
| `/compress`, `/pdf/compress` | `<name>_compressed.<ext>` |
| `/pdf/extract`, `/pdf/split` | `<name>_pages.pdf`, `<name>_pages.zip` |
| `/pdf/insert` | `<name>_inserted.pdf`, after the PDF the pages went into |
| `/ai/redact/apply` | `<name>.redacted.<ext>` — `<name>.redacted.txt` for every text input |
| `/convert/batch`, `/compress/batch` | `filemorph-batch.zip`; the entries inside are named like single-file results |

`<name>` is the upload's name without its extension, letters of every script
with their accents, digits, spaces and punctuation included (`Grüße an Oma`).
Removed are path separators and the characters Windows forbids in a file
name (`\ / : * ? " < > |`) together with their lookalikes such as `／` and
`？`, control and format characters such as a bidi override, and dots and
spaces at either end; a name with nothing left becomes `result`. A browser's
form upload sends a quote, CR and LF in a file name as `%22`, `%0D` and
`%0A`; these three sequences are removed as well, so a name that holds the
text `%22` loses it. Punctuation such as `;`, `$`, `&` and `'` stays: quote
the name before you hand it to a shell. The whole name is capped at 200
bytes (UTF-8) by shortening only `<name>`, so the extension and suffixes such
as `_compressed` are kept.

A name in plain ASCII without `%` comes as `filename="Mein Urlaub.png"`. Any
other comes in both forms of RFC 6266: `filename*=UTF-8''Gr%C3%BC%C3%9Fe.png`,
the name percent-encoded (RFC 8187), and an ASCII stand-in in `filename` for
clients that read only that one (`Gru_e.png`). Browsers use `filename*`; read
it first in your own client too.

---

## Error Responses

Errors return JSON with a `detail` field:

```json
{
  "detail": "Conversion from 'jpg' to 'docx' is not supported."
}
```

Two exceptions: a `429` from the rate limiter (slowapi) reads
`{"error": "Rate limit exceeded: 10 per 1 minute"}` — with the limit of
the route you called — and has no `Retry-After` header; a batch in which
every file failed returns `422` with `{"summary": …, "files": […]}`.

| HTTP Status | Meaning |
|---|---|
| `400 Bad Request` | Missing or malformed request data (e.g. filename without extension), a batch with more files than your tier allows (`X-FileMorph-Error-Code: batch_too_large`), or file content that has to be fixed first — e.g. a Markdown, CSV or JSON file that isn't UTF-8 (`X-FileMorph-Error-Code: text_not_utf8`) or an image that can't be recognised (`image_unreadable`; `detail` names the fix), a password-protected PDF (`pdf_encrypted`) or a certificate-encrypted one (`pdf_encryption_unsupported`), or a video too long or too large for a GIF (`video_too_long`, `video_too_complex`), or a video without sound saved as audio (`no_audio_track`), or a file that starts like a program or script (`file_type_not_permitted`) |
| `401 Unauthorized` | An `X-API-Key` was sent but is not valid, or an endpoint that needs an account (`/auth/me`, `/keys`, `/billing/*`, …) got no valid `Authorization: Bearer` token. The file endpoints need no credentials: without them — or with an expired Bearer token — they run on the anonymous tier (see [Authentication](#authentication)) |
| `403 Forbidden` | Authenticated but role/tier doesn't permit the action (e.g. non-admin hitting `/cockpit/*`) |
| `413 Content Too Large` | Request exceeds `MAX_UPLOAD_SIZE_MB` (default: 100 MB) on a file endpoint or 1 MB on any other endpoint (`request_too_large`, the limit as `max_size_mb` in the body), a file exceeds your tier's size cap, or the output exceeds your tier's output cap |
| `415 Unsupported Media Type` | `target_size_kb` set on a lossless format (PNG/TIFF), a form body whose `Content-Type` names a charset other than UTF-8, or otherwise incompatible request shape |
| `422 Unprocessable Content` | Unsupported format combination, missing form field, `target_formats` count ≠ `files` count, or every file in a batch failed |
| `429 Too Many Requests` | Rate limit exceeded (see Rate Limiting section below), per-tier concurrency cap reached, monthly call quota used up, an address that has had its account emails for the day (a new verification email, or registering on a server that sends no mail), an address with too many failed sign-ins (see [Failed sign-ins per address](#failed-sign-ins-per-address)), or too many rejected API keys from your IP (see Rate Limiting — fix the key; waiting won't help) |
| `500 Internal Server Error` | Conversion failed (e.g. corrupt file, missing binary); `/convert` and `/compress` add `X-FileMorph-Error-Code: convert_failed` or `compress_failed` when the conversion or compression itself fails |
| `503 Service Unavailable` | Global concurrency cap reached (`MAX_GLOBAL_CONCURRENCY`). Response carries `Retry-After` and `X-FileMorph-Error-Code: server_busy`. |

---

## Rate Limiting

Every endpoint in a row has its own budget (`/convert` and `/compress`
allow 10 per minute each), and a path parameter does not split it:
`DELETE /api/v1/keys/{key_id}` has one budget, whichever key it names.
Most limits count per client IP address, an IPv6 client per /64 network:
one IPv6 connection usually gets a whole /64 and can switch between its
addresses at will. Signing in (with a password or a passkey), registering,
finishing a registration from its link, asking for a password reset and the
contact and cancellation forms also count an IPv6 client per /48 network
("per /48" below), at four times the route's own limit, so a connection
with a larger block (a /56, a /48) can't spread its requests over the many
/64s in it; any other client counts per IP only. The
account endpoints for API keys, passkeys, billing, the email language and a
new verification email count per signed-in account instead, so colleagues
behind one office IP don't share a budget, and a new IP address is no new
budget. Deleting an account counts per IP and also per account ("per
account" below), wherever the requests come from. Every API endpoint is
listed, including the five that are deliberately not limited; there is no
catch-all limit, so the HTML pages and `/static` are not rate-limited.

The client IP is the address uvicorn sees. Behind a reverse proxy that is
the visitor's address only when `FORWARDED_ALLOW_IPS` trusts the proxy —
and, if a CDN sits in front of the proxy, only when the proxy takes the
visitor's address from the CDN's header rather than passing on the CDN's
own. Otherwise all visitors share one budget per IP-counted endpoint (see
[`security-overview.md`](./security-overview.md) § Operational Hardening,
item 3).

| Endpoint | Limit | Counted per |
|---|---|---|
| `POST /api/v1/convert`, `POST /api/v1/compress` | 10 / minute | IP |
| `POST /api/v1/convert/batch`, `POST /api/v1/compress/batch` | 3 / minute | IP |
| `POST /api/v1/pdf/extract`, `POST /api/v1/pdf/split`, `POST /api/v1/pdf/compress`, `POST /api/v1/pdf/insert` | 10 / minute | IP |
| `POST /api/v1/ai/redact/detect` | 20 / minute | IP |
| `POST /api/v1/ai/redact/apply` | 10 / minute | IP |
| `GET /api/v1/formats` | 120 / minute | IP |
| `GET /api/v1/health`, `GET /api/v1/ready` | 30 / minute | IP |
| `POST /api/v1/auth/register`, `POST /api/v1/auth/login` | 5 / minute, 20 / minute per /48 | IP |
| `POST /api/v1/auth/passkey-login` | 5 / minute, 20 / minute per /48 | IP |
| `POST /api/v1/auth/complete-registration` | 5 / minute, 20 / minute per /48 | IP |
| `POST /api/v1/auth/reset-password` | 5 / minute | IP |
| `POST /api/v1/auth/forgot-password` | 3 / minute, 12 / minute per /48 | IP |
| `POST /api/v1/auth/verify-email` | 10 / minute | IP |
| `DELETE /api/v1/auth/account` | 1 / minute, 5 / hour per account | IP |
| `POST /api/v1/auth/resend-verification` | 3 / minute, 5 / day | account |
| `PUT /api/v1/auth/account/language` | 10 / minute | account |
| `GET /api/v1/auth/passkeys` | 120 / minute | account |
| `POST /api/v1/auth/passkeys/options` | 5 / minute, 20 / day | account |
| `POST /api/v1/auth/passkeys` | 10 / minute, 20 / day | account |
| `PATCH /api/v1/auth/passkeys/{passkey_id}`, `DELETE /api/v1/auth/passkeys/{passkey_id}` | 30 / minute | account |
| `POST /api/v1/keys` | 10 / minute | account |
| `GET /api/v1/keys` | 120 / minute | account |
| `DELETE /api/v1/keys/{key_id}` | 30 / minute | account |
| `POST /api/v1/billing/checkout/{tier}`, `POST /api/v1/billing/portal` | 5 / minute | account |
| `POST /api/v1/billing/cancellation` | 10 / hour, 40 / hour per /48 | IP |
| `GET /api/v1/cockpit/stats`, `GET /api/v1/cockpit/users`, `GET /api/v1/cockpit/timeseries`, `GET /api/v1/cockpit/usage-summary` | 30 / minute | IP |
| `PATCH /api/v1/cockpit/users/{user_id}`, `DELETE /api/v1/cockpit/users/{user_id}` | 10 / minute | IP |
| `POST /api/v1/contact` | 5 / hour, 20 / hour per /48 | IP |
| `POST /api/v1/auth/refresh` | not limited — a request costs one signature check, and a failed refresh signs the web user out, so a shared limit would let junk requests sign out everyone behind an IP | — |
| `POST /api/v1/auth/passkey-login/options` | not limited — a request costs a random number and a signature, and the sign-in page sends one each time it loads, so a shared limit would take passkeys away from everyone behind an IP | — |
| `GET /api/v1/auth/me` | not limited — the token check does the work before any limit could apply, and the web UI calls it on every page view | — |
| `POST /api/v1/billing/webhook` | not limited — Stripe signs every delivery and retries failed ones | — |
| `GET /api/v1/metrics` | not limited — Prometheus scrape target; restrict it at your proxy (see [`security-overview.md`](./security-overview.md)) | — |

A row with two limits enforces both. An hour or a day runs from the first
request it counts, not by the clock or the calendar. A request the minute
limit refuses does not count toward the day; one that ends in `503` (the
verification email did not go out) does. Likewise, a request refused by
the limit per IP does not count toward the limit per /48 or per account,
so one /64 alone can't use up the budget of its /48. A deletion request
counts for the account it is signed in to, also when it is refused for
the password or the email (`400`); failed sign-ins do not count there.
These limits, like the per-address budgets and the failed-key budget
below, count in the server's memory, so a restart starts them afresh; the
monthly quota further down is kept in the database.

When exceeded, the response is `429 Too Many Requests`. For higher
limits, self-host your own instance and adjust the decorators in
`app/api/routes/*.py` (slowapi `@limiter.limit("…/minute")`).

### Account emails per address

Registering (the sign-up link, or the note to the owner of an address
with an account), a new verification email and a password reset each send
an email to the address in question. The limits above
count per IP address or account, so on their own they don't bound how
often one address gets such an email. Together, the three send at most
10 to one address in 24 hours, counted from the first. Spellings of one
inbox count as one address: upper and lower case, a `+tag` in the local
part, and for Gmail the dots and `googlemail.com`. Once the address has
had its 10:

- `POST /api/v1/auth/register` gives its usual `202` but sends no email
  where the server sends mail, so no account can come of it that day;
  without mail it answers `429` and creates no account;
- `POST /api/v1/auth/resend-verification` answers `429`;
- `POST /api/v1/auth/forgot-password` gives its usual `200` but sends no
  email, so the answer still doesn't tell whether the address has an
  account.

The `429` has no `Retry-After` header — when the budget frees up depends
on the first email to the address, which need not have been yours — and
this body:

```json
{
  "detail": "Too many emails to this address today. Please try again tomorrow."
}
```

A request with nothing to send does not count: a reset for an address
without an account, a new verification email for an address confirmed
already, a registration for the address of a deactivated account, or one
refused with `409` (without mail). The
confirmation of an account deletion and the note about a new passkey are
always sent and do not count.
The server counts a keyed hash (HMAC) of the address, never the address
itself, in memory like the limits above. The budget is set in
`app/core/mail_budget.py`.

### Failed sign-ins per address

The limits above count per IP address, so on their own they don't bound
how many passwords someone with many addresses (a botnet, a large IPv6
block) can try for one account. `POST /api/v1/auth/login` therefore also
counts the attempts with each email address, wherever they come from,
and refuses the address after 10 failed attempts in the 15 minutes from
the first. The address counts as the sign-in looks it up: upper and
lower case of A–Z are one address, so `Anna@example.com` and `anna@example.com`
share one count, while a `+tag`, a dot or another domain is another
address with a count of its own. A successful sign-in, and a password reset
(`POST /api/v1/auth/reset-password`), start the count afresh. Signing in
with a passkey names no address and leaves nothing to guess, so it neither
counts nor starts the count afresh.

Past the 10, every sign-in with the address answers `429` — with the
right password too — until the 15 minutes are over. The answer has no
`Retry-After` header — when the budget frees up depends on the first
attempt with the address, which need not have been yours — and this
body:

```json
{
  "detail": "Too many failed sign-ins with this email address. Please try again in 15 minutes, or reset your password."
}
```

An address without an account counts the same way and gets the same
answers, so they don't tell whether it has one. Someone else's attempts
can hold up a new sign-in with your address for as long as they go on and
up to 15 minutes after they stop. Sessions already signed in, their
refresh tokens, passkeys and API keys keep working; a sign-in still ends
30 days after login. A password reset ends the wait at once, unless the attempts
go on or someone has also used up the address's account emails for the
day (see [Account emails per address](#account-emails-per-address)),
which holds back the reset email too. A reset also ends every existing
sign-in. This hold-up is accepted on purpose: telling your browser apart
from someone else's would take a sign-in marker that stays in the browser
after you sign out, and FileMorph keeps none. The server counts a keyed
hash (HMAC) of the address, never the address itself, in memory like the
limits above. The budget is set in `app/core/login_budget.py`.

### Failed API-key attempts

An `X-API-Key` the server does not accept is answered with `401` for the
first 30 attempts per minute per IP address (an IPv6 client per /64
network), counted across every endpoint that takes the header. After
that, each further rejected key from that address or /64 gets
`429 Too Many Requests`, with a `Retry-After`
header (seconds until the minute is over) and this body:

```json
{
  "detail": "Too many invalid API key attempts. Try again later."
}
```

A valid key is never refused and never counts, and requests without
`X-API-Key` are not affected. The budget is set in
`app/core/rate_limit.py`.

### Monthly call quota (per user)

Authenticated users are also limited per calendar month,
independently of the per-IP rate limits above:

| Tier | Monthly API calls |
|---|---|
| Anonymous | n/a (per-IP rate-limit only) |
| Free | 1,000 |
| Pro | 25,000 |
| Business | 200,000 |
| Enterprise | unlimited |

The gate counts every successful `POST /api/v1/convert`,
`/convert/batch`, `/compress`, `/compress/batch`, `/pdf/extract`,
`/pdf/split`, `/pdf/compress` and `/pdf/insert` as **one** call. A batch with 25
files counts as 1 call (matching the pricing-page wording "API calls
per month"), and so does an insertion with its two files. Failed conversions do not count toward the quota.

When the limit is reached, the response is `429 Too Many Requests`
with a `Retry-After` header in seconds pointing at the start of the
next calendar month, and a body explaining the limit:

```json
{
  "detail": "Monthly API call limit reached (1000 per month for tier 'free'). Quota resets 2026-06-01T00:00:00+00:00. Wait until the reset, or self-host FileMorph without a monthly limit."
}
```

The quota window is **calendar-month UTC** — the counter resets at
`00:00 UTC` on the 1st of every month. The pricing page advertises
identical figures; this gate is the runtime side of that promise.

---

## Swagger / OpenAPI

FileMorph auto-generates interactive API documentation:

- **Swagger UI**: `http://localhost:8000/docs` (served from FileMorph's own origin — a pinned, unmodified copy in `app/static/vendor/`, no CDN)
- **OpenAPI JSON**: `http://localhost:8000/openapi.json`

The Swagger UI lets you test all endpoints directly in the browser.

---

## Integration Examples

### PHP

```php
$ch = curl_init('http://localhost:8000/api/v1/convert');
curl_setopt_array($ch, [
    CURLOPT_POST => true,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_HTTPHEADER => ['X-API-Key: YOUR_KEY'],
    CURLOPT_POSTFIELDS => [
        'file' => new CURLFile('/path/to/photo.heic', 'image/heic', 'photo.heic'),
        'target_format' => 'jpg',
        'quality' => '85',
    ],
]);
$result = curl_exec($ch);
file_put_contents('/path/to/photo.jpg', $result);
```

### Node.js

```javascript
const FormData = require('form-data');
const fs = require('fs');
const axios = require('axios');

const form = new FormData();
form.append('file', fs.createReadStream('document.docx'));
form.append('target_format', 'pdf');

const response = await axios.post(
  'http://localhost:8000/api/v1/convert',
  form,
  {
    headers: { ...form.getHeaders(), 'X-API-Key': 'YOUR_KEY' },
    responseType: 'arraybuffer',
  }
);
fs.writeFileSync('document.pdf', response.data);
```

### C# / .NET

```csharp
using var client = new HttpClient();
client.DefaultRequestHeaders.Add("X-API-Key", "YOUR_KEY");

using var form = new MultipartFormDataContent();
form.Add(new StreamContent(File.OpenRead("photo.heic")), "file", "photo.heic");
form.Add(new StringContent("jpg"), "target_format");

var response = await client.PostAsync(
    "http://localhost:8000/api/v1/convert", form);
await File.WriteAllBytesAsync("photo.jpg", await response.Content.ReadAsByteArrayAsync());
```
