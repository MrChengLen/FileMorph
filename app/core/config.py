# SPDX-License-Identifier: AGPL-3.0-or-later
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.compat import data_dir
from app.core.quotas import QUOTAS


def _default_keys_file() -> str:
    return str(data_dir() / "api_keys.json")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_debug: bool = False
    app_version: str = "1.5.0"

    api_keys_file: str = ""  # resolved below if empty

    # Quota tier for the keys in ``api_keys_file``. No account stands behind
    # them, so they get the anonymous limits unless the operator names a tier
    # from app/core/quotas.py here. Accounts (JWT, dashboard keys) keep their
    # own tier and callers without a key stay anonymous — see
    # ``app/api/deps.py::caller_tier`` and docs/self-hosting.md.
    api_keys_file_tier: str = "anonymous"

    max_upload_size_mb: int = 100

    cors_origins: str = "http://localhost:8000"
    jwt_secret: str = "dev-secret-change-me-min-32-chars-long"

    # PR-J: RFC 7519 §4.1.1 (iss) + §4.1.3 (aud) claims. Every token this
    # deployment mints carries ``iss=jwt_issuer`` and ``aud=jwt_audience``;
    # every decode path validates them. Defense-in-depth: a token minted by
    # a *different* FileMorph deployment (or another service that happens to
    # share a leaked secret) is rejected even if the HMAC checks out,
    # because the audience/issuer won't match. The defaults are
    # deployment-agnostic; a multi-tenant operator running several FileMorph
    # instances behind one identity provider gives each a distinct
    # ``JWT_AUDIENCE`` so a token scoped to instance A can't be replayed
    # against instance B. Changing either value invalidates all in-flight
    # tokens on the next request (same blast radius as rotating JWT_SECRET).
    jwt_issuer: str = "filemorph"
    jwt_audience: str = "filemorph-api"

    # Stripe (leave empty to disable billing)
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_pro_price_id: str = ""
    stripe_business_price_id: str = ""

    # Whether to expose /pricing — independent of Stripe availability. With
    # Stripe keys the page shows the bookable plans; without them it shows the
    # free variant (our server with fair limits, self-hosting, the commercial
    # license), which is what filemorph.io runs. Self-hosters default to off
    # (no hosted offer to describe).
    pricing_page_enabled: bool = False

    # Displayed prices (deployment-agnostic). These are DISPLAY-ONLY strings
    # surfaced on /pricing + /enterprise via app/core/pricing.py — the Stripe
    # price IDs above remain the source of truth for the actual charge. Empty
    # by default so a self-hoster who flips PRICING_PAGE_ENABLED on does NOT
    # inherit filemorph.io's amounts; the tiers then render without a price
    # ("Contact us" on the plan cards, which need Stripe; "on request" for the
    # Compliance tiers). An operator sets these in its own deployment env.
    # Plain numbers, no currency symbol (the € is rendered by the template).
    price_currency: str = "EUR"
    price_pro_display: str = ""
    price_business_display: str = ""
    price_compliance_starter_display: str = ""
    price_compliance_standard_display: str = ""
    price_compliance_enterprise_display: str = ""

    # Public status page (uptime and history), linked in the footer's Product
    # group. Empty = no link: a self-hosted instance has no status page unless
    # its operator runs one. filemorph.io sets its own in its deployment env.
    status_page_url: str = ""

    # The folder with the operator's imprint, privacy policy and terms of use
    # (app/core/operator_pages.py; docs/self-hosting.md, "Add your legal pages").
    # FileMorph ships none: each instance needs texts of its own. Empty = none
    # of the three pages exists and nothing links to them.
    operator_pages_dir: str = ""

    # S10-lite analytics: per-day counter increments for page views,
    # conversions, registrations, failures and refused requests. Default on —
    # the counters are aggregates only, no personal data, no cookie-banner
    # implication. Self-hosters who don't want the table populated can set
    # this false; the cockpit then renders an empty-state notice.
    metrics_enabled: bool = True

    # Compliance-Edition audit log (NEU-B.1). When false, ``record_event``
    # is fire-and-forget — failures get logged at WARNING and the request
    # path is unaffected. When true (Compliance Edition default; opt-in
    # for any deployment that needs ISO/IEC 27001:2022 A.8.15 logging), a
    # failed audit write raises AuditWriteError and the calling route
    # refuses to serve a result it could not log. Self-hosters set
    # ``AUDIT_FAIL_CLOSED=true`` in their environment when they need the
    # strict mode.
    audit_fail_closed: bool = False

    # NEU-B.2 retention policy. The Cloud edition runs strict
    # zero-retention by design — every convert/compress flushes its temp
    # dir in a ``finally`` block, and there is no S3/R2 storage layer
    # active. ``retention_hours`` is therefore an informational knob
    # surfaced to self-hosters: it documents the operator's declared
    # retention window for any future storage-key-backed pipeline (the
    # ``FileJob.expires_at`` column is reserved for exactly this) and
    # is recorded into audit-event payloads where applicable. Default 0
    # means "ephemeral by design" and matches the Cloud-edition privacy
    # statement; Compliance-edition self-hosters who need a non-zero
    # retention window for eDiscovery/GoBD workflows set this to the
    # value their own privacy policy declares.
    retention_hours: int = 0

    # Background sweep cadence for orphaned ``fm_*`` temp dirs. The
    # request path removes its own temp dir (in a ``finally`` block, or as
    # the response ends); this sweep only catches crash-recovery cases where
    # a worker was killed mid-conversion. A startup sweep covers
    # process-restart crashes; the periodic sweep covers long-running
    # processes that stay up across many incidents. Every 10 minutes, with
    # the 10-minute max age below, a dir left behind goes within 20 minutes —
    # the "swept within minutes" the homepage promises
    # (tests/test_public_claims.py). Set to 0 to disable the periodic sweep
    # entirely (the startup sweep still runs).
    temp_sweep_interval_minutes: int = 10

    # How old a temp dir must be before the sweep removes it. Larger
    # than the longest plausible single conversion (xlsx-on-low-CPU can
    # take ~30 s; video conversions can run minutes). 10 minutes leaves
    # a wide safety margin while still cleaning up promptly after a
    # crash. Compliance-edition operators who run very long batch
    # pipelines can raise this to match their longest job.
    temp_sweep_max_age_minutes: int = 10

    # NEU-D.1 capacity guard. The pricing page advertises monthly
    # call quotas (25k Pro / 200k Business); without a parallelism
    # cap a single 25-file batch can OOM the worker on a 4 GB box.
    # The semaphore in app/core/concurrency.py enforces a global
    # cap and a per-actor cap on /convert + /compress. These three
    # knobs let the operator tune for the actual host:
    #
    # - max_global_concurrency: total parallel slots. Default 4 is
    #   sized for a 4 GB host with the existing per-tier output
    #   caps; raise to ~CPU-count on a bigger box.
    # - concurrency_acquire_timeout_seconds: how long a request
    #   waits before giving up on a slot. Small enough that callers
    #   fail fast under saturation, big enough to absorb the
    #   sub-second jitter of two requests racing for the same slot.
    # - concurrency_retry_after_seconds: value sent in the
    #   ``Retry-After`` header when the slot is denied. Doubling as
    #   the documentation contract for the rate-limited response.
    max_global_concurrency: int = 4
    concurrency_acquire_timeout_seconds: float = 0.5
    concurrency_retry_after_seconds: int = 5

    # Transactional email (leave smtp_host empty to disable sending — dev mode)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_from_name: str = "FileMorph"
    smtp_reply_to: str = ""

    # Recipient inbox for the public /contact form. Falls back at the
    # use-site to smtp_reply_to, then smtp_from_email. Empty everywhere →
    # the form still renders but submissions are logged and dropped (same
    # no-op-when-unconfigured behaviour as transactional email when
    # smtp_host is empty).
    contact_form_recipient_email: str = ""

    # Public base URL used when building links in outbound emails.
    app_base_url: str = "http://localhost:8000"

    # Default UI locale for visitors with no signal (no cookie, no
    # Accept-Language match, no URL prefix). FileMorph upstream defaults
    # to ``de`` (Hamburg-based operator, German tax registration). A
    # self-hoster targeting an EN-first audience can flip this with
    # ``LANG_DEFAULT=en`` in the deployment env without touching code.
    # Supported values: ``de``, ``en``.
    lang_default: str = "de"

    # Contact for security disclosures (referenced from /.well-known/security.txt
    # per RFC 9116). Self-hosters should override this to their own org's
    # security alias; the default value points at the upstream project so even
    # an unconfigured deployment is reachable rather than silently broken.
    security_contact_email: str = "security@filemorph.io"

    # Optional cross-origin base for heavy upload POSTs (convert/compress,
    # single + batch). Empty string keeps uploads same-origin — the only
    # reason to set this is when the main site sits behind a proxy that
    # caps request bodies (e.g. Cloudflare Free at 100 MB) and uploads
    # need to bypass it via a separate tunnel subdomain like
    # `https://api.example.com`. All non-upload API calls (formats, auth,
    # billing) stay same-origin regardless.
    api_base_url: str = ""

    # DOCX → PDF engine selection. The pure-Python pipeline
    # (mammoth + WeasyPrint) is fast and ships in every image but cannot
    # round-trip footnotes, headers/footers, multi-level numbering, TOC
    # fields, section page-setup, or OLE objects — exactly the elements
    # Behörden / Kanzleien / Klinik-Word-Docs depend on. The high-fidelity
    # path delegates to LibreOffice (``soffice --headless --convert-to pdf``)
    # which preserves all of those.
    #
    # Values:
    #   - ``auto`` (default): probe each DOCX for complex features
    #     (footnotes, headers/footers, multi-section, OLE); simple docs
    #     stay on mammoth+WeasyPrint, complex docs route to LibreOffice
    #     *if* ``soffice`` is on PATH, else fall back to mammoth and emit
    #     ``X-FileMorph-Warnings: engine=mammoth_fallback,…``.
    #   - ``libreoffice``: always use LibreOffice (errors at convert time
    #     if ``soffice`` is not on PATH). Recommended setting in the
    #     ``filemorph:office`` image variant.
    #   - ``mammoth``: always use the pure-Python path; never invoke
    #     LibreOffice. Recommended for self-hosters who run the slim image
    #     and explicitly accept the fidelity ceiling for predictability.
    #
    # Env var: ``FILEMORPH_OFFICE_ENGINE`` — the name the docs, .env.example
    # and the converter's error message use. The unprefixed ``OFFICE_ENGINE``
    # (the only name this field used to read) stays accepted; the documented
    # name wins when both are set in the same source (process env still
    # beats .env).
    office_engine: str = Field(
        default="auto",
        validation_alias=AliasChoices("FILEMORPH_OFFICE_ENGINE", "OFFICE_ENGINE"),
    )

    # Hard upper bound on how long a single ``soffice --convert-to`` call
    # may run before we kill it. 60 s is comfortable for a 100-page Word
    # report on a 4 GB host; raise on bigger boxes if you regularly
    # convert long forms. Ignored when ``office_engine=mammoth``.
    office_subprocess_timeout_seconds: int = 60

    # AI File Operations (Enterprise Edition — app/ee/, commercial-only; see
    # app/ee/README.md). Inert unless ai_operations_enabled is set — the same
    # "inert without env vars" pattern as Stripe/SMTP/audit. This is a
    # paid-only add-on for the hosted service, NOT an AGPL engine feature.
    #
    # Margin-opacity: the only cost-revealing knob is ai_credit_cost_redact,
    # and it lives HERE (env), never in source. Clients and the repo see only
    # "credits" — never a model id, token count, or euro cost. filemorph.io
    # sets the real cost in its private deployment env; the default below is a
    # neutral unit, not the production figure.
    ai_operations_enabled: bool = False
    # Comma-separated tiers allowed to call AI operations (paid-only gate).
    ai_eligible_tiers: str = "pro,business,enterprise"
    # Credits charged per redaction apply. Env-driven so the margin stays opaque.
    ai_credit_cost_redact: int = 1

    # Local tools: the engine that processes files in the browser, served from
    # app/static/engine/ under /static/engine/<tree-hash>/ (app/core/engine.py).
    # Part of the AGPL engine, not an add-on, but inert unless enabled like the
    # flag above: while off, every engine URL is a 404.
    local_tools_enabled: bool = False

    # Time limit for the audio and video work of one request (video/audio
    # convert + video compress): its ffmpeg runs, a batch's included,
    # share it, and ffmpeg is stopped when it is up. Bounds the worker
    # pool the same way the LibreOffice and ghostscript subprocesses
    # already are. 85 s keeps the answer within the 100 s a CDN in front
    # of the app (Cloudflare) waits for it; without one, raise it if your
    # deployment regularly converts long or HD footage.
    media_subprocess_timeout_seconds: int = 85

    @field_validator("api_keys_file_tier")
    @classmethod
    def _known_tier(cls, v: str) -> str:
        # A typo must stop the start-up: ``get_quota`` would quietly fall
        # back to anonymous, and the setting would look like it did nothing.
        # An empty value is unset, as for ``API_KEYS_FILE`` and ``API_BASE_URL``.
        tier = v.strip().lower() or "anonymous"
        if tier not in QUOTAS:
            raise ValueError(f"must be one of: {', '.join(QUOTAS)}")
        return tier

    def model_post_init(self, __context) -> None:
        if not self.api_keys_file:
            self.api_keys_file = _default_keys_file()

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def cors_origins_list(self) -> list[str]:
        if self.cors_origins == "*":
            return ["*"]
        return [o.strip() for o in self.cors_origins.split(",")]

    @property
    def cors_allow_credentials(self) -> bool:
        # Credentials only for an explicit origin list. A "*" anywhere in the
        # list lets every origin in, and with credentials on Starlette answers
        # each one with its own origin — "*,https://x" would hand credentials
        # to any site. "null" is the origin of every sandboxed iframe and
        # data:/file: page, so for credentials it is a wildcard too.
        origins = self.cors_origins_list
        return bool(origins) and not {"*", "null"} & set(origins)

    @property
    def ai_eligible_tiers_list(self) -> list[str]:
        return [t.strip() for t in self.ai_eligible_tiers.split(",") if t.strip()]


# JWT_SECRET values published in this repository: the default above, and the
# value docker-compose.cloud.yml filled in when JWT_SECRET was unset (until
# 2026-09). Fine for the Community Edition, which issues no logins.
_PUBLISHED_JWT_SECRETS = frozenset(
    {"dev-secret-change-me-min-32-chars-long", "change-me-in-production-min-32-chars"}
)


def jwt_secret_error(secret: str) -> str | None:
    """Why ``secret`` must not sign Cloud Edition logins, or ``None`` if it may.

    Logins are HS256 JWTs: with a published or short secret, anyone who knows
    a user's id can sign a valid token for that account. The message is meant
    for the operator's log, so it never quotes the secret.
    """
    # Env files passed on verbatim (``docker run --env-file``) keep quotes and
    # trailing spaces, so match the placeholders without them.
    if secret.strip("\"' \t\r\n") in _PUBLISHED_JWT_SECRETS:
        problem = "is unset or a published placeholder"
    elif len(secret) < 32:
        problem = "is shorter than 32 characters"
    else:
        return None
    return (
        f"Refusing to start: DATABASE_URL is set, so user accounts are on, but JWT_SECRET "
        f"{problem}. Anyone could sign a valid login token with it. Set JWT_SECRET to at "
        "least 32 random characters, for example the output of "
        'python -c "import secrets; print(secrets.token_urlsafe(32))", in .env or the '
        "app's environment. See .env.example and docs/self-hosting.md. A new JWT_SECRET "
        "signs every user out."
    )


settings = Settings()
