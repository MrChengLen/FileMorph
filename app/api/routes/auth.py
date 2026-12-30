# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated

import stripe
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import email as email_mod
from app.core.account_deletion import deletion_mode_for, perform_account_deletion
from app.core.audit import record_event as audit_record
from app.core.auth import DUMMY_PASSWORD_HASH, hash_password, verify_password
from app.core.i18n import SUPPORTED_LOCALES, get_locale, normalize_locale
from app.core.login_budget import (
    LoginBudgetSpent,
    clear_login_budget,
    forget_first_refusal,
    require_login_budget,
)
from app.core.mail_budget import require_mail_budget, spend_mail_budget
from app.core.passkeys import passkeys_enabled
from app.core.tokens import (
    create_access_token,
    create_email_verify_token,
    create_password_reset_token,
    create_refresh_token,
    create_signup_token,
    decode_email_verify_token,
    decode_password_reset_token,
    decode_session_token,
    decode_signup_token,
    password_hash_version,
)
from app.core.config import settings
from app.core.metrics import increment as metric_increment
from app.core.rate_limit import (
    RefusalBudget,
    account_or_ip,
    client_site_key,
    count_refusal,
    limiter,
    not_ipv6_client,
)
from app.core.security import find_active_api_key
from app.db.accounts import live_user_by_email
from app.db.base import get_db
from app.db.email_case import fold_email
from app.db.models import Passkey, RoleEnum, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Auth"])


# ── Schemas ───────────────────────────────────────────────────────────────────


_PASSWORD_MAX = 128
"""Hard cap on inbound passwords. bcrypt reads only the first 72 bytes
(``app/core/auth.py`` cuts them off explicitly), but accepting
megabyte-sized inputs would let a caller burn server CPU with each login
attempt — a cheap DoS vector. 128 is comfortably past every real-world
password manager."""
_PASSWORD_MIN = 8


def _password_long_enough(v: str) -> str:
    if len(v) < _PASSWORD_MIN:
        raise ValueError(f"Password must be at least {_PASSWORD_MIN} characters.")
    return v


NewPassword = Annotated[str, Field(max_length=_PASSWORD_MAX), AfterValidator(_password_long_enough)]
"""A password being set (registering, a reset): 8 to ``_PASSWORD_MAX``
characters. Signing in takes any length up to the cap."""


class RegisterRequest(BaseModel):
    email: EmailStr
    # Read only where this deployment sends no mail: there the account is
    # created at once. With mail, the password is chosen on the page the
    # emailed link opens (``/complete-registration``).
    password: NewPassword | None = None


class RegistrationRequestedResponse(BaseModel):
    message: str


class CompleteRegistrationRequest(BaseModel):
    token: str
    password: NewPassword


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., max_length=_PASSWORD_MAX)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class UserResponse(BaseModel):
    id: str
    email: str
    tier: str
    role: str
    created_at: datetime
    # PR-J: mirrors the Stripe subscription status so the dashboard can
    # surface a "payment issue — update your card" banner when this is
    # ``past_due`` / ``incomplete``. ``None`` = never subscribed.
    subscription_status: str | None = None
    # PR-i18n-3: the language transactional email is sent in (``de`` /
    # ``en``). ``None`` = no explicit preference → operator default
    # (``LANG_DEFAULT``). Set via PUT /auth/account/language.
    preferred_lang: str | None = None
    # The dashboard offers a new verification email while this is false.
    # Required: a default of False would show that offer to every verified
    # user whose response forgot the field.
    email_verified: bool


class ResendVerificationResponse(BaseModel):
    message: str
    # True: confirmed already, so no email was sent. A 200 with False means
    # one was handed to the mail server.
    email_verified: bool


class PreferredLanguageRequest(BaseModel):
    preferred_lang: str

    @field_validator("preferred_lang")
    @classmethod
    def _supported_locale(cls, v: str) -> str:
        if v not in SUPPORTED_LOCALES:
            raise ValueError(f"unsupported locale; choose one of {sorted(SUPPORTED_LOCALES)}")
        return v


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: NewPassword


class VerifyEmailRequest(BaseModel):
    token: str


class DeleteAccountRequest(BaseModel):
    """Three-field re-confirmation: each field defends a different mistake.

    * ``password`` — defends against a stolen JWT being used by someone
      who doesn't know the password.
    * ``confirm_email`` — defends against the user being signed into the
      wrong account.
    * ``confirm_word`` — defends against an accidental form submission;
      must be the literal string ``DELETE``.

    See ``docs/gdpr-account-deletion-design.md`` § 3 for the rationale.
    """

    password: str = Field(..., max_length=_PASSWORD_MAX)
    confirm_email: EmailStr
    confirm_word: str

    @field_validator("confirm_word")
    @classmethod
    def must_be_literal_DELETE(cls, v: str) -> str:
        if v != "DELETE":
            raise ValueError('confirm_word must be exactly "DELETE".')
        return v


# ── Dependency ────────────────────────────────────────────────────────────────


async def get_current_user(
    authorization: str | None = Header(None),
    db: AsyncSession | None = Depends(get_db),
) -> User:
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database not configured."
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated.")
    return await _session_user(db, authorization.removeprefix("Bearer "), expected_type="access")


async def _session_user(db: AsyncSession, token: str, expected_type: str) -> User:
    """Resolve an access or refresh token to its live user, or raise 401.

    The token's ``phv`` must match the user's current password hash, so a
    password reset ends every session issued before it. Commits ``db`` (see
    below): call it before anything writes to that session."""
    user_id, token_phv = decode_session_token(token, expected_type=expected_type)
    # asyncpg happily binds a str to a UUID column, but SQLAlchemy's generic
    # UUID type (used by the SQLite test engine) calls ``.hex`` on the value
    # and blows up on bare strings. Cast explicitly so this works on any
    # backend and rejects malformed subjects cleanly.
    try:
        user_uuid = uuid.UUID(user_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token.")
    # ``is_active`` already excludes a tax-retained (paid-path-deleted)
    # row; ``deleted_at IS NULL`` is defence-in-depth per
    # ``docs/gdpr-account-deletion-design.md`` § 5.B.
    result = await db.execute(
        select(User).where(
            User.id == user_uuid, User.is_active.is_(True), User.deleted_at.is_(None)
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found.")
    if password_hash_version(user.password_hash) != token_phv:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token."
        )
    # Ends the read transaction so the pooled connection goes back before the
    # route runs: a conversion keeps its request open for up to minutes, and
    # the open transaction would hold the connection and a lock on ``users``
    # that long. ``expire_on_commit=False`` keeps ``user``.
    await db.commit()
    return user


async def get_optional_user(
    authorization: str | None = Header(None),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    db: AsyncSession | None = Depends(get_db),
) -> User | None:
    """Resolve the caller to a ``User`` if possible, else ``None``.

    Two auth paths land on upload endpoints: the Web UI sends the JWT from
    /login (``Authorization: Bearer``), while API/CLI callers send an
    ``X-API-Key`` minted from the /dashboard. Both must resolve to the same
    ``User`` so tier-based quotas (batch size, file size, output cap) match
    the account. Bearer is preferred — it carries identity directly; the
    X-API-Key fallback looks up the DB-registered key by SHA-256 hash.
    """
    if db is None:
        return None
    if authorization and authorization.startswith("Bearer "):
        try:
            return await get_current_user(authorization=authorization, db=db)
        except HTTPException:
            pass
    if x_api_key:
        api_key = await find_active_api_key(db, x_api_key)
        if api_key:
            # Best-effort last-used timestamp; a transient commit failure
            # must not break the request the key was attached to.
            api_key.last_used_at = datetime.now(timezone.utc)
            try:
                await db.commit()
            except Exception:
                await db.rollback()
            return api_key.user
    # A lookup above that found nobody (an outdated token, a key from the key
    # file) left its read transaction open; end it, as in ``_session_user``.
    if db.in_transaction():
        await db.commit()
    return None


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """Gate an endpoint to admin role. Re-reads ``role`` from the loaded User
    instance so a promotion/demotion in the DB takes effect on the next request
    (the claim in the JWT is not trusted on its own)."""
    if current_user.role != RoleEnum.admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required."
        )
    return current_user


def _db_required(db: AsyncSession | None) -> AsyncSession:
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database not configured."
        )
    return db


def _token_pair(user: User, refresh_token: str | None = None) -> TokenResponse:
    """Access + refresh token for ``user``, both bound to the current password.

    ``/auth/refresh`` passes the presented refresh token back instead of
    minting a new one, so refreshing never extends a sign-in: it ends when
    that token expires, 30 days after login."""
    phv = password_hash_version(user.password_hash)
    return TokenResponse(
        access_token=create_access_token(str(user.id), phv=phv, role=user.role.value),
        refresh_token=refresh_token or create_refresh_token(str(user.id), phv=phv),
    )


def _support_contact() -> str:
    """Best-effort support address for user-facing copy.

    Self-hosters configure their own SMTP identity, so any hardcoded
    ``@filemorph.io`` address would ship our cloud team's inbox into
    third-party deployments — a scope-review.py "deployment-agnostic"
    violation. Prefer the operator's reply-to, fall back to the FROM
    address, and only fall back to a neutral phrase when neither is
    set (e.g. tests with no SMTP configured)."""
    return settings.smtp_reply_to or settings.smtp_from_email or "your administrator"


# ── Endpoints ─────────────────────────────────────────────────────────────────


_ADDRESS_TAKEN = "Email already registered."
_REGISTRATION_REQUESTED = {"message": "Check your inbox for an email with the next step."}


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_202_ACCEPTED: {
            "model": RegistrationRequestedResponse,
            "description": "Mail is set up: the next step goes to the address by email.",
        }
    },
)
@limiter.limit("20/minute", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("5/minute")
async def register(
    request: Request,
    body: RegisterRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession | None = Depends(get_db),
):
    """Register an address: by emailed link where mail is set up, else at once.

    With SMTP every address gets the same ``202``: a new one is mailed a link
    to choose the password (``/complete-registration``), one with an account
    a note saying so. Both take the same steps before the answer — one
    lookup, one audit entry, the mail after the response — so neither the
    answer nor its timing tells whether the address has an account. Without
    SMTP no link could arrive: the account is created at once (``201`` with
    tokens, ``409`` for a taken address)."""
    db = _db_required(db)
    if email_mod.smtp_configured():
        return await _request_registration(request, body, background_tasks, db)
    return await _register_without_mail(request, body, db)


async def _request_registration(
    request: Request, body: RegisterRequest, background_tasks: BackgroundTasks, db: AsyncSession
) -> JSONResponse:
    # The address in any case. A tax-retained (paid-path-deleted) row keeps
    # its email for the 10-year HGB §257 / AO §147 record, but it does not
    # block re-registration: the lookup and the unique index skip it alike.
    result = await db.execute(live_user_by_email(body.email))
    owner = result.scalar_one_or_none()
    # Ends the read transaction before the audit write and the response.
    # ``expire_on_commit=False`` keeps ``owner``.
    await db.commit()
    locale = await get_locale(request)
    # One audit entry and one mail after the response on either path; the
    # mail tasks get plain values, not the row of a session that is closed
    # by the time they run.
    if owner is None:
        await audit_record("auth.register.requested")
        background_tasks.add_task(_send_registration_link_safe, body.email, locale)
    else:
        # A taken address names the account it belongs to. Nothing derived
        # from the address goes into the payload, which the hash chain could
        # never erase; the account id sits outside it and is cleared when
        # the account is deleted.
        await audit_record("auth.register.duplicate", actor_user_id=owner.id)
        background_tasks.add_task(
            _send_account_exists_safe,
            owner.id,
            owner.email,
            owner.preferred_lang or locale,
            owner.is_active,
        )
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=_REGISTRATION_REQUESTED)


async def _register_without_mail(
    request: Request, body: RegisterRequest, db: AsyncSession
) -> TokenResponse:
    if body.password is None:
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body", "password"), "msg": "Field required"}]
        )
    # The address in any case; a tax-retained row does not count (above).
    existing = await db.execute(live_user_by_email(body.email))
    existing_user = existing.scalar_one_or_none()
    if existing_user:
        # Recorded against the account it names, as in _request_registration.
        await audit_record("auth.register.duplicate", actor_user_id=existing_user.id)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_ADDRESS_TAKEN)
    # An address that has had its emails for the day gets no new account
    # either (app/core/mail_budget.py).
    require_mail_budget(body.email)
    return await _create_account(
        db,
        email=body.email,
        password=body.password,
        locale=await get_locale(request),
        verified=False,
    )


async def _create_account(
    db: AsyncSession, *, email: str, password: str, locale: str, verified: bool
) -> TokenResponse:
    """Create the account, count and record it, and sign it in.

    ``locale`` seeds the language of its emails (``preferred_lang``): the one
    the visitor registered in, changeable from the dashboard. ``verified``:
    the request proved the address is the caller's (the emailed link)."""
    user = User(
        email=email,
        password_hash=await asyncio.to_thread(hash_password, password),
        preferred_lang=locale,
        email_verified_at=datetime.now(timezone.utc) if verified else None,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        # Another request created an account for the address between the
        # lookup and this insert, and the unique index turned this one away.
        await db.rollback()
        # The class name only: the database's own text names the address.
        logger.info("register: the database refused the account (%s)", type(exc.orig).__name__)
        # from None: the database's error, address and all, does not travel
        # on with the answer.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_ADDRESS_TAKEN) from None
    await db.refresh(user)
    # The cockpit's registrations count. Metrics and the audit log open
    # their own sessions, so a failure there can't touch the committed row.
    await metric_increment("registrations")
    # ISO/IEC 27001:2022 A.5.16 — account creation, with the new user's id.
    await audit_record("auth.register.success", actor_user_id=user.id)
    if verified:
        # The emailed link confirmed the address, as the verification link does.
        await audit_record("auth.email_verification.completed", actor_user_id=user.id)
    return _token_pair(user)


@router.post(
    "/complete-registration", response_model=TokenResponse, status_code=status.HTTP_201_CREATED
)
@limiter.limit("20/minute", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("5/minute")
async def complete_registration(
    request: Request,
    body: CompleteRegistrationRequest,
    db: AsyncSession | None = Depends(get_db),
):
    """Finish a registration from its emailed link: create the account with
    the password chosen on the link's page, and sign it in.

    The link proves the caller reads the address's mail, so the account
    starts confirmed, and a ``409`` for a taken address tells its owner
    nothing new. ``400`` for a link that is invalid or older than a day."""
    db = _db_required(db)
    address, locale = decode_signup_token(body.token)
    result = await db.execute(live_user_by_email(address))
    if result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_ADDRESS_TAKEN)
    # Checked again: the server may no longer offer the language the link was sent in.
    return await _create_account(
        db, email=address, password=body.password, locale=normalize_locale(locale), verified=True
    )


async def _sign_in_account(db: AsyncSession, address: str) -> User | None:
    """The active account a sign-in with ``address`` is for, if there is one."""
    result = await db.execute(live_user_by_email(address).where(User.is_active.is_(True)))
    return result.scalar_one_or_none()


async def _record_login_refusal(
    request: Request, db: AsyncSession, address: str, *, first: bool
) -> None:
    """Count a sign-in the budget per address refused. The first refusal of
    an address in 15 minutes also goes to the audit log, linked like a failed
    sign-in to the account the address belongs to, if there is one.

    The answer stays a ``429`` whatever fails here; an entry that could not be
    written is tried again with the next refusal."""
    await count_refusal(request, RefusalBudget.ADDRESS)
    if not first:
        return
    try:
        account = await _sign_in_account(db, address)
        written = await audit_record(
            "auth.login.refused",
            actor_user_id=account.id if account is not None else None,
        )
    except Exception as exc:
        # The database out of reach, or AUDIT_FAIL_CLOSED with a failed write:
        # a refusal serves nothing that would have to be on record.
        logger.warning(
            "auth: a refused sign-in could not be written to the audit log (%s)", type(exc).__name__
        )
        written = None
    if written is None:
        forget_first_refusal(address)


@router.post("/login", response_model=TokenResponse)
@limiter.limit("20/minute", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("5/minute")
async def login(request: Request, body: LoginRequest, db: AsyncSession | None = Depends(get_db)):
    db = _db_required(db)
    # Before the lookup and the password check, for an address with an
    # account or without one alike (app/core/login_budget.py). Counted as
    # the lookup folds the address, so every spelling it takes for one
    # account counts toward one budget.
    address = fold_email(body.email)
    try:
        require_login_budget(address)
    except LoginBudgetSpent as refusal:
        await _record_login_refusal(request, db, address, first=refusal.first)
        raise
    # The account in any case; a deactivated one is turned away like an
    # unknown address.
    user = await _sign_in_account(db, address)
    # Without an account, check against a dummy hash: the same bcrypt work
    # as a wrong password.
    password_ok = await asyncio.to_thread(
        verify_password,
        body.password,
        user.password_hash if user is not None else DUMMY_PASSWORD_HASH,
    )
    if not user or not password_ok:
        # NEU-B.3: ISO/IEC 27001:2022 A.8.5 — record failed authentication. A
        # wrong password names the account the lookup above matched, so
        # attempts against it stay visible; the id sits outside the hash
        # chain and is cleared when the account is deleted. An address
        # without an active account leaves no trace of itself. The client
        # gets the same answer either way.
        await audit_record(
            "auth.login.failure",
            actor_user_id=user.id if user is not None else None,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password."
        )
    clear_login_budget(address)
    # NEU-B.3: successful authentication, with user identity. The
    # session-token issuance below is contingent on this audit row
    # under audit_fail_closed=True (Compliance edition).
    await audit_record(
        "auth.login.success",
        actor_user_id=user.id,
    )
    return _token_pair(user)


# Deliberately unlimited. A request costs one signature check (plus one
# indexed lookup for a valid token), and the web UI logs the user out when a
# refresh fails — so junk requests that used up a per-IP limit would sign out
# everyone behind that IP (every visitor, when the proxy doesn't forward
# client IPs) without protecting anything.
@router.post("/refresh", response_model=TokenResponse)
@limiter.exempt
async def refresh(body: RefreshRequest, db: AsyncSession | None = Depends(get_db)):
    db = _db_required(db)
    user = await _session_user(db, body.refresh_token, expected_type="refresh")
    return _token_pair(user, refresh_token=body.refresh_token)


def _user_response(user: User) -> UserResponse:
    return UserResponse(
        id=str(user.id),
        email=user.email,
        tier=user.tier.value,
        role=user.role.value,
        created_at=user.created_at,
        subscription_status=user.subscription_status,
        preferred_lang=user.preferred_lang,
        email_verified=user.email_verified_at is not None,
    )


# Deliberately unlimited. A route limit is checked after the dependencies, so
# ``get_current_user`` has already done all the work (token check + DB lookup)
# and a limit would only guard the serialisation below. The web UI calls this
# on every page view of a signed-in user and sends a failed dashboard load to
# /login, so a per-IP limit would log offices out without protecting anything.
@router.get("/me", response_model=UserResponse)
@limiter.exempt
async def me(user: User = Depends(get_current_user)):
    return _user_response(user)


@router.put("/account/language", response_model=UserResponse)
@limiter.limit("10/minute", key_func=account_or_ip)
async def set_preferred_language(
    request: Request,
    body: PreferredLanguageRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession | None = Depends(get_db),
):
    """Set the language FileMorph sends this user's transactional email in.

    Persisted on ``users.preferred_lang``. Used wherever email is rendered
    outside an HTTP request (the dunning mail fired from a Stripe webhook)
    and as the first choice for request-context mail too (reset / resend /
    deletion confirmation). It does **not** change the web-UI locale, which
    stays URL-prefix-driven — see ``app/core/i18n.py``.

    Auth: JWT bearer (``get_current_user``), like ``GET /auth/me``. Body:
    ``{"preferred_lang": "de" | "en"}`` — an unsupported value is a 422
    from the Pydantic validator.
    """
    db = _db_required(db)
    user.preferred_lang = body.preferred_lang
    await db.commit()
    await db.refresh(user)
    return _user_response(user)


_ENUMERATION_SAFE_RESPONSE = {
    "message": "If this email exists, you'll receive a reset link shortly."
}


def _build_reset_url(token: str) -> str:
    # The token rides in the URL fragment: browsers never send the part
    # after "#" to the server, so it stays out of every access log on the
    # way. reset-password.js reads it and POSTs it.
    base = settings.app_base_url.rstrip("/")
    return f"{base}/reset-password#token={token}"


def _render_reset_emails(user_email: str, reset_url: str, locale: str) -> tuple[str, str, str]:
    return email_mod.render_email(
        "password_reset",
        locale=locale,
        user_email=user_email,
        reset_url=reset_url,
        # Mails render without the web pages' globals.
        passkeys=passkeys_enabled(),
        app_base_url=settings.app_base_url.rstrip("/"),
    )


async def _send_reset_email_safe(user_id: uuid.UUID, to: str, reset_url: str, locale: str) -> None:
    """Background task after the forgot-password response; never raises SMTP errors."""
    subject, html, text = _render_reset_emails(user_email=to, reset_url=reset_url, locale=locale)
    try:
        await email_mod.send_email(to=to, subject=subject, html=html, text=text)
        logger.info("forgot_password: reset email dispatched user=%s", user_id)
    except email_mod.EmailSendError:
        # send_email logged the cause; this line adds the account, nothing
        # from the exception (it can quote the address). The caller got its
        # 200 already, the same answer as for an unknown address.
        logger.error("forgot_password: email delivery failed user=%s", user_id)


# ── Registration emails (sent after the 202 of /register) ─────────────────────
#
# Each spends the address's mail budget (app/core/mail_budget.py) and skips
# its mail once the day is spent. The caller has its answer already, the
# same in every case.


def _build_signup_url(token: str) -> str:
    # In the fragment, as in _build_reset_url: the browser never sends it on.
    return f"{settings.app_base_url.rstrip('/')}/complete-registration#token={token}"


async def _send_registration_link_safe(address: str, locale: str) -> None:
    """A new address: mail the link that finishes its registration, and
    count the registration as started once the link went out. A failed
    delivery is logged, never raised."""
    if not spend_mail_budget(address):
        return
    base = settings.app_base_url.rstrip("/")
    subject, html, text = email_mod.render_email(
        "registration_link",
        locale=locale,
        user_email=address,
        link_url=_build_signup_url(create_signup_token(address, locale)),
        app_base_url=base,
    )
    try:
        await email_mod.send_email(to=address, subject=subject, html=html, text=text)
    except email_mod.EmailSendError:
        # send_email logged the cause; this line names the domain only.
        logger.error("register: link email failed (domain=%s)", address.rpartition("@")[2])
        return
    await metric_increment("registrations_started")


async def _send_account_exists_safe(
    user_id: uuid.UUID, to: str, locale: str, account_active: bool
) -> None:
    """An address with an account: tell its owner, with the ways to sign in.
    A failed delivery is logged, never raised. A deactivated account could
    not sign in, so it gets no mail and spends no budget, as at
    forgot-password."""
    if not account_active or not spend_mail_budget(to):
        return
    base = settings.app_base_url.rstrip("/")
    subject, html, text = email_mod.render_email(
        "registration_account_exists",
        locale=locale,
        user_email=to,
        login_url=f"{base}/login",
        forgot_url=f"{base}/forgot-password",
        app_base_url=base,
    )
    try:
        await email_mod.send_email(to=to, subject=subject, html=html, text=text)
    except email_mod.EmailSendError:
        logger.error("register: account note failed user=%s", user_id)


# ── Email-verification helpers (NEU-B.3 slice b) ──────────────────────────────


def _build_verify_url(token: str) -> str:
    # Fragment, not query — see _build_reset_url. The token also carries
    # the address it was issued for (``eat``).
    base = settings.app_base_url.rstrip("/")
    return f"{base}/verify-email#token={token}"


def _render_verify_emails(user_email: str, verify_url: str, locale: str) -> tuple[str, str, str]:
    return email_mod.render_email(
        "verify_email",
        locale=locale,
        user_email=user_email,
        verify_url=verify_url,
        app_base_url=settings.app_base_url.rstrip("/"),
    )


async def _send_verify_email_safe(user: User, locale: str) -> bool:
    """Send the verification email; ``True`` once it was handed to SMTP.

    Never raises into the caller. For an account that registered without a
    link (the emailed link confirms the address itself) and asks again from
    the dashboard. The resend route reports the result, so ``False`` covers
    both mails that did not go out: no SMTP on this deployment
    (``send_email`` skips the mail) and a failed delivery. ``locale`` picks
    the language: the user's saved ``preferred_lang``, falling back to the
    request locale."""
    token = create_email_verify_token(str(user.id), user.email)
    verify_url = _build_verify_url(token)
    subject, html, text = _render_verify_emails(
        user_email=user.email, verify_url=verify_url, locale=locale
    )
    try:
        await email_mod.send_email(to=user.email, subject=subject, html=html, text=text)
    except email_mod.EmailSendError:
        logger.exception("verify_email: delivery failed user=%s", user.id)
        return False
    if not email_mod.smtp_configured():
        return False  # send_email has logged the skip
    logger.info("verify_email: dispatched user=%s", user.id)
    return True


@router.post("/forgot-password", status_code=status.HTTP_200_OK)
@limiter.limit("12/minute", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("3/minute")
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession | None = Depends(get_db),
):
    # Always return the same payload, whether or not the email exists —
    # this keeps the endpoint enumeration-safe. Any branching / error is
    # logged server-side only. The email goes out after the response.
    if db is None:
        logger.warning("forgot_password: DB not configured, returning generic 200")
        return _ENUMERATION_SAFE_RESPONSE

    # The address in any case; the mail goes to the spelling stored.
    result = await db.execute(live_user_by_email(body.email))
    user = result.scalar_one_or_none()
    # Ends the read transaction so the pooled connection goes back before the
    # mail is sent. ``expire_on_commit=False`` keeps ``user``.
    await db.commit()
    # NEU-B.3: every reset-request lands in the audit chain — both the
    # match-and-send path and the no-match early-return path. It names
    # the account the lookup above matched, if any; nothing derived from
    # the address goes into the payload, which could not be erased on request.
    await audit_record(
        "auth.password_reset.requested",
        actor_user_id=user.id if user is not None else None,
    )
    if user is None or not user.is_active:
        email_domain = body.email.split("@", 1)[-1] if "@" in body.email else "invalid"
        logger.info("forgot_password: no active user (domain=%s, no email sent)", email_domain)
        return _ENUMERATION_SAFE_RESPONSE
    if not spend_mail_budget(user.email):
        # The address has had its emails for the day: the same answer, no mail.
        return _ENUMERATION_SAFE_RESPONSE

    phv = password_hash_version(user.password_hash)
    token = create_password_reset_token(str(user.id), phv)
    reset_url = _build_reset_url(token)
    # An explicit account-level email-language preference wins over the
    # locale of whatever device requested the reset; otherwise match the
    # request context.
    locale = user.preferred_lang or await get_locale(request)
    background_tasks.add_task(_send_reset_email_safe, user.id, user.email, reset_url, locale)
    return _ENUMERATION_SAFE_RESPONSE


@router.post("/reset-password", status_code=status.HTTP_200_OK)
@limiter.limit("5/minute")
async def reset_password(
    request: Request, body: ResetPasswordRequest, db: AsyncSession | None = Depends(get_db)
):
    db = _db_required(db)
    user_id, token_phv = decode_password_reset_token(body.token)
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired.",
        )
    # ``deleted_at IS NULL``: a deleted account kept for the tax records
    # hears what an unknown one hears; ``is_active`` alone would let it
    # through once someone switched it back on.
    result = await db.execute(select(User).where(User.id == uid, User.deleted_at.is_(None)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired.",
        )
    # phv mismatch = password has been changed since the token was issued
    # (either by a prior successful reset or by an admin). Reject.
    if password_hash_version(user.password_hash) != token_phv:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is no longer valid.",
        )

    user.password_hash = await asyncio.to_thread(hash_password, body.new_password)
    # The new hash ends every session. The passkeys go too: one could be
    # someone else's and would outlive the password it was added with. The
    # account's row first: it waits for a passkey being added at this moment
    # (``_locked_account`` in passkeys.py), which is then removed as well.
    await db.flush()
    await db.execute(delete(Passkey).where(Passkey.user_id == user.id))
    await db.commit()
    # Whoever holds the reset link reads the account's mail: the new
    # password signs in at once, even after a run of failed sign-ins.
    clear_login_budget(fold_email(user.email))
    logger.info("reset_password: password updated user=%s", user.id)
    # NEU-B.3: ISO/IEC 27001:2022 A.5.17 — credential changes are audit-relevant.
    # Order is "commit then audit" because the audit log uses its own
    # session and there is no two-phase commit between the user-table
    # write and the audit-events insert. Under ``audit_fail_closed``,
    # a failure here surfaces as a 500 *after* the password change
    # has already landed; the chain still records the attempt on the
    # next successful operation by this user. A future iteration that
    # binds the audit insert into the same DB transaction (single-DB
    # deployments) closes that gap; cross-DB Compliance setups need a
    # separate design.
    await audit_record(
        "auth.password_reset.completed",
        actor_user_id=user.id,
    )
    return {"message": "Password updated."}


# ── Email verification endpoints (NEU-B.3 slice b) ────────────────────────────


@router.post("/verify-email", status_code=status.HTTP_200_OK)
@limiter.limit("10/minute")
async def verify_email(
    request: Request,
    body: VerifyEmailRequest,
    db: AsyncSession | None = Depends(get_db),
):
    """Consume a verification token and stamp ``email_verified_at``.

    Idempotent: re-verifying an already-verified email returns 200 with
    a no-op confirmation. The ``eat`` claim binds the token to the
    user's email at issuance time, so a token issued before an email
    rotation cannot auto-verify the new address."""
    db = _db_required(db)
    user_id, email_at_issuance = decode_email_verify_token(body.token)
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is invalid or has expired.",
        )
    # ``deleted_at IS NULL``: as in ``reset_password``. A deleted account
    # keeps its address, so a link sent before the deletion still matches.
    result = await db.execute(select(User).where(User.id == uid, User.deleted_at.is_(None)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is invalid or has expired.",
        )
    # Email rotation since the token was issued silently invalidates the
    # link — same UX as password-reset's phv-mismatch path.
    if user.email != email_at_issuance:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is no longer valid.",
        )

    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(timezone.utc)
        await db.commit()
        # NEU-B.3: ISO/IEC 27001:2022 A.5.16 — credential / identity-binding
        # changes are audit-relevant. Same "commit then audit" ordering
        # as password-reset.completed; under audit_fail_closed the
        # state change has already landed if the audit insert fails.
        await audit_record(
            "auth.email_verification.completed",
            actor_user_id=user.id,
        )
        logger.info("verify_email: user=%s verified", user.id)

    return {"message": "Email verified."}


# Counted per account, as on the key, billing and language routes: a new IP is
# no new budget, and colleagues behind one IP don't share one. Each request
# mails the account's address, which registering without a link never proved
# to be the user's own, so the day cap bounds how many one account can have
# sent there.
# The address has a day budget of its own, shared with registering and
# forgot-password (app/core/mail_budget.py), so a new account for it is no new
# budget. One mail is enough (its link works for 7 days, and so do the older
# ones); five a day still cover a lost mail and retries after a 503, which
# count as well. The minute comes first: a click it refuses spends none of
# the day.
@router.post(
    "/resend-verification",
    status_code=status.HTTP_200_OK,
    response_model=ResendVerificationResponse,
)
@limiter.limit("3/minute;5/day", key_func=account_or_ip)
async def resend_verification(request: Request, user: User = Depends(get_current_user)):
    """Send a fresh verification email to the authenticated user.

    Auth-required and limited per account (see above). Returns 200 with a no-op
    message when the email is already verified (rather than 4xx) — the
    user-visible UX is "we tried to help you" regardless of state, and we
    never confirm verification state of an arbitrary email to an
    unauthenticated caller. ``email_verified`` tells the two 200s apart. A
    mail that did not go out is a 503: the dashboard shows "sent" only for
    a 200."""
    if user.email_verified_at is not None:
        return ResendVerificationResponse(message="Email already verified.", email_verified=True)
    require_mail_budget(user.email)
    sent = await _send_verify_email_safe(user, user.preferred_lang or await get_locale(request))
    await audit_record(
        "auth.email_verification.requested",
        actor_user_id=user.id,
        payload={"trigger": "resend"},
    )
    if not sent:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The verification email could not be sent. Please try again later.",
        )
    return ResendVerificationResponse(message="Verification email sent.", email_verified=False)


# ── Account deletion (NEU-B.3 slice c.1 free path + PR-D slice c.2 paid path) ──
#
# Execution lives in ``app/core/account_deletion.py`` (free hard-delete vs.
# tax-retained restricted delete — see ``docs/gdpr-account-deletion-design.md``
# §§ 4 + 5.B). This route owns the HTTP contract: the three-field
# re-confirmation gate, the last-admin guard, the audit events, the
# structured log, and the confirmation email.


_DELETE_GENERIC_400 = "Confirmation did not match."
_DELETE_STRIPE_500 = "Something went wrong on our end. Your account is unchanged."


def _render_account_deleted_emails(
    user_email: str, deleted_at_iso: str, locale: str, deletion_mode: str
) -> tuple[str, str, str]:
    return email_mod.render_email(
        "account_deleted",
        locale=locale,
        user_email=user_email,
        deleted_at=deleted_at_iso,
        deletion_mode=deletion_mode,
        app_base_url=settings.app_base_url.rstrip("/"),
        support_email=_support_contact(),
    )


async def _send_account_deleted_email_safe(
    user_email: str, deleted_at_iso: str, locale: str, deletion_mode: str
) -> None:
    """Confirmation email after a successful deletion. Never raises into
    the caller — the deletion is already final, the email is informational.
    A delivery failure is logged for the operator audit trail. ``locale``
    is captured from the row before it is mutated/deleted (the user's
    ``preferred_lang``, falling back to the request locale); ``deletion_mode``
    (``"free"`` / ``"tax_retained"``) picks whether the tax-retention
    paragraph is included."""
    subject, html, text = _render_account_deleted_emails(
        user_email, deleted_at_iso, locale, deletion_mode
    )
    try:
        await email_mod.send_email(to=user_email, subject=subject, html=html, text=text)
    except email_mod.EmailSendError:
        # This message names the domain only; send_email has logged the
        # error type and SMTP code.
        logger.error(
            "account_deletion: confirmation email failed (domain=%s)",
            user_email.rsplit("@", 1)[-1],
        )


async def _is_last_active_admin(db: AsyncSession, user: User) -> bool:
    """Defends against a deployment locking itself out of the admin cockpit.

    Self-hosters typically run with a single admin account; the cloud op
    has more, but the guard belongs in the endpoint either way. If the
    caller is not an admin the answer is trivially False."""
    if user.role != RoleEnum.admin:
        return False
    # ``deleted_at IS NULL``: a deleted account kept for the tax records can
    # never sign in again, so it is no admin, whatever its row says.
    result = await db.execute(
        select(func.count(User.id)).where(
            User.role == RoleEnum.admin,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
    )
    active_admin_count = int(result.scalar_one())
    return active_admin_count <= 1


@router.delete("/account", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("5/hour", key_func=account_or_ip)
@limiter.limit("1/minute")
async def delete_account(
    request: Request,
    body: DeleteAccountRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession | None = Depends(get_db),
):
    """Self-service account deletion (DSGVO Art. 17).

    Two paths, decided by ``deletion_mode_for(user)`` in
    ``app/core/account_deletion.py``:

    * **free / never-paid** — full hard-delete of the ``users`` row;
      PostgreSQL clears the related rows via the ON DELETE cascades.
    * **tax-retained** — the account has touched Stripe; German tax law
      (HGB §257, AO §147) obliges a 10-year retention of the invoice →
      customer link, permitted by DSGVO Art. 17(3)(b). The ``users`` row
      is kept in a restricted state — only ``email`` / ``stripe_customer_id``
      / ``tier`` / ``created_at`` survive; ``api_keys`` and ``passkeys`` are
      still removed and ``file_jobs`` / ``usage`` still anonymised. Any
      active Stripe subscription is cancelled first; a Stripe error aborts
      the whole thing with 500 and the account is unchanged. See
      ``docs/gdpr-account-deletion-design.md`` § 5.B.

    Auth: JWT bearer only. ``X-API-Key`` is intentionally rejected — the
    API key is one of the things being deleted, so authenticating its
    own deletion has chicken-and-egg semantics. ``Depends(get_current_user)``
    reads only the ``Authorization`` header.

    Limits: one request a minute per IP and five an hour per account,
    wherever they come from. The limit per IP is checked first, and a
    request it refuses does not count for the account. Failed sign-ins have
    a budget of their own (``app/core/login_budget.py``): nobody without a
    session of the account can use up its five.

    Re-confirmation: three fields must match (``password``,
    ``confirm_email``, ``confirm_word == 'DELETE'``). A ``password`` /
    ``confirm_email`` mismatch returns the same generic 400, whose
    message does not say which one was wrong, and goes on record; a bad
    ``confirm_word`` is a Pydantic 422 before the body runs.
    """
    db = _db_required(db)

    # 1. Re-confirmation. The address matches as sign-in matches it: in any
    #    case of A–Z, and only that. ``confirm_word`` was validated by the
    #    Pydantic field validator.
    confirmed = fold_email(body.confirm_email) == fold_email(user.email) and (
        await asyncio.to_thread(verify_password, body.password, user.password_hash)
    )

    # 2. The last-admin guard answers first, so the only admin gets the same
    #    409 whether the confirmation matches or not. It counts the admins
    #    once the password is checked, and before any Stripe call or DB write,
    #    so one who pays can't have their subscription cancelled and *then* be
    #    refused.
    if await _is_last_active_admin(db, user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "You are the only active admin. Promote another user to admin "
                "before deleting your account."
            ),
        )
    if not confirmed:
        # Uniform 400 on any mismatch. A failed authentication, recorded as
        # one at sign-in is (ISO/IEC 27001:2022 A.8.5): the account's id,
        # nothing that was entered.
        await audit_record("auth.account_deletion.failure", actor_user_id=user.id)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_DELETE_GENERIC_400)

    # 3. Snapshot everything we need *before* the row is mutated/deleted.
    mode = deletion_mode_for(user)
    user_id = user.id
    user_email = user.email
    email_domain = user_email.split("@", 1)[1] if "@" in user_email else "unknown"
    # ``had_subscription`` is kept for c.1 log-shape compatibility; under
    # the conservative trigger it equals ``mode == "tax_retained"``.
    had_subscription = bool(user.stripe_customer_id)
    # The user's saved email language, falling back to the request locale —
    # captured now because the tax-retained path nulls ``preferred_lang``.
    email_locale = user.preferred_lang or await get_locale(request)

    # 4. Record the intent before the row changes. On the free path the
    #    ``actor_user_id`` FK becomes dangling and is nulled by the
    #    audit-events ON DELETE SET NULL cascade — event_type + payload +
    #    occurred_at survive for the auditor either way.
    await audit_record(
        "auth.account_deletion.requested",
        actor_user_id=user_id,
        payload={
            "had_subscription": had_subscription,
            "deletion_mode": mode,
        },
    )

    # 5. Execute. A Stripe error during the cancel-first pass leaves the
    #    database untouched → 500, account unchanged (atomicity, § 5.A).
    try:
        deleted_at_iso = await perform_account_deletion(db, user, mode)
    except stripe.error.StripeError:
        logger.exception("account_deletion: Stripe cancel failed for user=%s", user_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=_DELETE_STRIPE_500
        )

    # 6. Observability + confirmation email (the deletion is already final).
    logger.info(
        "account_deletion",
        extra={
            "user_id": str(user_id),
            "email_domain": email_domain,
            "had_subscription": had_subscription,
            "deletion_mode": mode,
        },
    )
    await audit_record(
        "auth.account_deletion.completed",
        payload={"deletion_mode": mode},
    )
    await _send_account_deleted_email_safe(user_email, deleted_at_iso, email_locale, mode)
    # 204 No Content — body intentionally empty.
    return None
