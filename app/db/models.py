# SPDX-License-Identifier: AGPL-3.0-or-later
"""ORM models for the FileMorph database schema (C-1)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Optional

from datetime import date as date_type

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func, literal_column, text

from app.db.base import Base
from app.db.email_case import email_key


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class TierEnum(str, enum.Enum):
    free = "free"
    pro = "pro"
    business = "business"
    enterprise = "enterprise"


class RoleEnum(str, enum.Enum):
    user = "user"
    admin = "admin"


class JobStatusEnum(str, enum.Enum):
    processing = "processing"
    done = "done"
    error = "error"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Stored as typed. Uniqueness is enforced by the partial index
    # ``ix_users_email_lower_active`` (see __table_args__): an address is
    # unique, whatever the case of its letters A–Z (``app/db/email_case.py``),
    # only among rows with ``deleted_at IS NULL``.
    # A column-level ``unique=True`` would make the constraint unconditional
    # and block re-registration after a paid-path ("tax-retained") delete.
    # Look an account up with ``app/db/accounts.py``.
    email: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    tier: Mapped[TierEnum] = mapped_column(
        Enum(TierEnum, name="tier_enum"), nullable=False, default=TierEnum.free
    )
    role: Mapped[RoleEnum] = mapped_column(
        Enum(RoleEnum, name="role_enum"),
        nullable=False,
        default=RoleEnum.user,
        server_default=RoleEnum.user.value,
    )
    stripe_customer_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # PR-J: latest Stripe subscription status, mirrored from the webhook.
    # NULL = never subscribed (or pre-PR-J). Values follow Stripe's
    # ``Subscription.status`` enum verbatim: ``active``, ``trialing``,
    # ``past_due`` (a charge failed; Stripe is retrying — user keeps
    # access during the dunning window), ``unpaid`` / ``canceled`` /
    # ``incomplete_expired`` (terminal — tier dropped to free),
    # ``incomplete`` (first charge pending 3DS). The dashboard reads this
    # to surface a "payment issue — update your card" banner; the webhook
    # uses it to debounce the dunning email so a user gets one mail per
    # dunning cycle rather than one per retry.
    subscription_status: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # NEU-B.3 (slice b): NULL until the user clicks the verification link.
    # The verify route stamps ``func.now()``; a future iteration may gate
    # paid-tier upgrades or sensitive actions on this being non-NULL.
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # PR-i18n-3: the language FileMorph sends transactional email to this
    # user in (``de`` / ``en``). NULL = no explicit preference → fall back
    # to ``settings.lang_default``. Seeded at registration from the locale
    # the user signed up in; changeable from the dashboard. Distinct from
    # the *web-UI* locale, which stays URL-prefix-driven (no cookie) — this
    # column exists because outbound email is rendered outside any request
    # context and therefore has no other locale signal (e.g. the dunning
    # email fired from a Stripe webhook). See ``app/core/i18n.py``.
    preferred_lang: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    # PR-D (account-deletion slice c.2): set only on the paid-path
    # ("tax-retained") delete — the users row is kept in a restricted state
    # because German tax law (HGB §257, AO §147) obliges a 10-year retention
    # of the invoice → customer link; DSGVO Art. 17(3)(b) permits it. NULL on
    # every live account. The (future) purge job hard-deletes rows where
    # ``deleted_at < NOW() - INTERVAL '10 years 6 months'``. See
    # ``docs/gdpr-account-deletion-design.md`` §5.B.
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    api_keys: Mapped[list[ApiKey]] = relationship(
        "ApiKey", back_populates="user", cascade="all, delete-orphan"
    )
    file_jobs: Mapped[list[FileJob]] = relationship("FileJob", back_populates="user")
    usage_records: Mapped[list[UsageRecord]] = relationship("UsageRecord", back_populates="user")
    ai_usage_records: Mapped[list[AiUsageRecord]] = relationship(
        "AiUsageRecord", back_populates="user"
    )

    __table_args__ = (
        Index("ix_users_email", "email"),
        # Partial unique index: an address is unique, whatever the case of its
        # letters A–Z, only among *live* rows. A tax-retained (paid-path-deleted)
        # row keeps its email for the 10-year HGB §257 / AO §147 record but no
        # longer occupies the uniqueness slot, so the same person can
        # re-register. Migration 016 replaced the case-sensitive
        # ``ix_users_email_active``.
        Index(
            "ix_users_email_lower_active",
            email_key(literal_column("email")),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index("ix_users_created_at", "created_at"),
        Index("ix_users_role", "role"),
    )


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    key_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="SHA-256 hex digest of the raw key"
    )
    label: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Relationships
    user: Mapped[User] = relationship("User", back_populates="api_keys")
    usage_records: Mapped[list[UsageRecord]] = relationship("UsageRecord", back_populates="api_key")

    __table_args__ = (Index("ix_api_keys_key_hash", "key_hash"),)


class Passkey(Base):
    """A passkey (WebAuthn credential) an account can sign in with besides its
    password: the credential id and the public key the device handed over. The
    private key stays on the device or in its password manager.

    Has no relationship to :class:`User` on purpose: deleting an account would
    load it lazily, which an async session cannot do. Whoever ends an account
    or its password deletes these rows by name.
    """

    __tablename__ = "passkeys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # The COSE key as CBOR, the form the authenticator sends it in.
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # "" until the owner names it, unless the app that keeps it is known by name.
    label: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Also what makes a sign-in work only once, see ``passkey_login``.
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_passkeys_credential_id", "credential_id", unique=True),
        Index("ix_passkeys_user_id", "user_id"),
    )


class FileJob(Base):
    __tablename__ = "file_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    original_name: Mapped[str] = mapped_column(String, nullable=False)
    source_format: Mapped[str] = mapped_column(String, nullable=False)
    target_format: Mapped[str] = mapped_column(String, nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[Optional[str]] = mapped_column(
        String, nullable=True, comment="S3/R2 object key; NULL = ephemeral"
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    status: Mapped[JobStatusEnum] = mapped_column(
        Enum(JobStatusEnum, name="job_status_enum"),
        nullable=False,
        default=JobStatusEnum.processing,
    )

    # Relationships
    user: Mapped[Optional[User]] = relationship("User", back_populates="file_jobs")


class UsageRecord(Base):
    __tablename__ = "usage"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    api_key_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
    endpoint: Mapped[str] = mapped_column(String, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)

    # Relationships
    user: Mapped[Optional[User]] = relationship("User", back_populates="usage_records")
    api_key: Mapped[Optional[ApiKey]] = relationship("ApiKey", back_populates="usage_records")


class AiUsageRecord(Base):
    """EE: per-operation AI credit ledger (commercial AI add-on metering).

    One row per charged AI operation. Powers the per-tier monthly AI-credit
    gate (:mod:`app.core.ai_credits`) and the dashboard balance. Mirrors
    :class:`UsageRecord` but counts *credits* — the business unit — not raw
    API calls.

    Margin-opacity: ``credits_charged`` is the only client-facing unit.
    ``model`` / ``used_llm`` are kept server-side for the operator's own
    analytics (which model ran, local-vs-LLM) and are never surfaced to the
    client. The euro price of a credit and the provider token cost live in
    deployment env + pricing, never in this row — so the row cannot be used to
    derive the margin.
    """

    __tablename__ = "ai_usage"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    operation: Mapped[str] = mapped_column(String, nullable=False)
    credits_charged: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    used_llm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Relationships
    user: Mapped[Optional[User]] = relationship("User", back_populates="ai_usage_records")

    __table_args__ = (
        Index("ix_ai_usage_user_id_timestamp", "user_id", "timestamp"),
        Index("ix_ai_usage_operation", "operation"),
    )


class AuditEvent(Base):
    """Compliance Edition: tamper-evident operation log with hash chain.

    Each row's ``record_hash`` covers the previous row's hash plus the
    row's ``event_type``, ``occurred_at`` and ``payload_json``
    (``hash_version`` 2; rows written before that column existed carry
    1, ``SHA-256(prev_hash || canonical_payload)``), so any retroactive
    edit to a hashed field breaks the chain from that point on.
    ``actor_user_id`` is deliberately unhashed: it is personal data and
    must stay erasable (account deletion NULLs it).
    The verification routine walks the table in id order and recomputes
    each hash; the first mismatch is the tamper boundary.

    Append-only enforcement at the database layer (Postgres triggers in
    migrations 005 and 015) refuses UPDATE, DELETE and TRUNCATE, with two
    exceptions: the ``ON DELETE SET NULL`` cascade that clears
    ``actor_user_id`` when the account it names is deleted (migration
    012), and deleting an entry older than three years (migration 015,
    ``delete_expired_events``). The table's owner can switch the triggers
    off. SQLite (test harness only) skips them — the migrations scope them
    to ``dialect.name == 'postgresql'``.

    The ``payload_json`` column carries the canonical-JSON
    serialisation of the event details (sorted keys, no whitespace).
    The hash recipes are plain byte concatenations (spelled out in
    ``app/core/audit.py``), so an external auditor can recompute the
    chain from a SQL dump without depending on application code.

    See ``app/core/audit.py::record_event`` and ``verify_chain``.
    """

    __tablename__ = "audit_events"

    # ``BigInteger().with_variant(Integer, "sqlite")`` keeps Postgres on
    # bigserial (chain capacity > 2 billion rows) while letting SQLite
    # treat the column as INTEGER PRIMARY KEY → autoincrementing ROWID.
    # Plain ``BigInteger`` does not autoincrement on SQLite.
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    # Hashed to the microsecond (``hash_version`` 2): keep it a full-
    # precision timestamptz, or every such row stops verifying.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # The account an event concerns: the one that acted or, for an attempt
    # made without signing in — a failed login, a registration with a taken
    # address, a password-reset request, an online cancellation — the
    # account the route's own lookup matched. For those the request may have
    # come from anyone, so filter by event_type before reading it as "who".
    # An admin change in the cockpit is two entries: ``cockpit.user.target``
    # names the changed account, the entry with the change the admin.
    # Nulled by the database when the user is deleted (see the class
    # docstring). A ``User.audit_events`` relationship would need
    # ``passive_deletes="all"``: otherwise the ORM nulls the rows itself
    # while the user still exists, and the trigger refuses the deletion.
    actor_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # No IP address: the audit log stores none. Migration 014 dropped the
    # column that held them for entries written before 2026-10-10.
    payload_json: Mapped[str] = mapped_column(String, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Which recipe ``record_hash`` used. The writer always sets it; the
    # server default 1 labels rows from before migration 013.
    hash_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )

    __table_args__ = (
        Index("ix_audit_events_occurred_at", "occurred_at"),
        Index("ix_audit_events_event_type", "event_type"),
        Index("ix_audit_events_actor_user_id", "actor_user_id"),
    )


class DailyMetric(Base):
    """Per-day, per-key counter — S10-lite analytics aggregation surface.

    Composite primary key ``(date, metric_key)`` plus a ``count`` column. One
    row per (day, metric) regardless of traffic volume — atomic UPSERT in
    ``app.core.metrics.increment`` keeps it that way.

    Examples of ``metric_key``:

    - ``page_views`` — every GET to a non-API, non-static path
    - ``convert.jpg-to-pdf`` — successful conversion per format-pair
    - ``compress.jpg`` — successful compression per format
    - ``registrations`` — successful new-user registrations
    - ``registrations_started`` — registrations of a new address by emailed
      link, counted once the link is sent
    - ``failures.convert`` — failed conversions (any cause)
    - ``refused.login.ip`` — requests to a route that one of its budgets
      refused (``refused.<route>.<budget>``, app/core/rate_limit.py)

    Counters are not personal data: they're aggregates, comparable to standard
    web-server access-log roll-ups, so no Privacy-Policy update or DSGVO Art. 13
    notice is required for shipping this. Self-hosters who don't want the
    counters at all can set ``METRICS_ENABLED=false``.
    """

    __tablename__ = "daily_metrics"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    metric_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    __table_args__ = (Index("ix_daily_metrics_metric_key", "metric_key"),)
