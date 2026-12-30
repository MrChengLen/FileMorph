# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in with a passkey, and the passkeys of an account: list, add,
rename, remove.

Adding one and signing in with one each take two requests: the page fetches
the options, passes them to the device and sends back its answer, together
with the ``state`` that came with the options (the challenge in a signed
token, ``app/core/tokens.py``). ``app/core/passkeys.py`` checks the answer.

A passkey is a second way in, next to the password and subject to it: adding
one takes the password, and a password reset removes them all
(``reset_password`` in ``app/api/routes/auth.py``). Removing one ends no
session, not even one it started; a password reset does.
"""

import asyncio
import logging
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import (
    _PASSWORD_MAX,
    TokenResponse,
    _db_required,
    _token_pair,
    get_current_user,
)
from app.core import email as email_mod
from app.core import passkeys
from app.core.audit import record_event as audit_record
from app.core.auth import verify_password
from app.core.config import settings
from app.core.errors import CodedHTTPException
from app.core.i18n import get_locale, translator_for
from app.core.rate_limit import account_or_ip, client_site_key, limiter, not_ipv6_client
from app.core.tokens import (
    create_passkey_add_token,
    create_passkey_login_token,
    decode_passkey_add_token,
    decode_passkey_login_token,
    password_hash_version,
)
from app.db.base import get_db
from app.db.models import Passkey, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Auth"])

MAX_PASSKEYS = 10
"""Passkeys per account. Phone, computer and password manager make three."""

_LABEL_MAX = 100

# The longest each part of a device's answer may be, in base64url characters.
# Reading a malformed one takes time with the square of its length, so the
# request is refused before anything reads it.
_CREDENTIAL_ID_MAX = passkeys.MAX_CREDENTIAL_ID_BYTES * 4 // 3
_CLIENT_DATA_MAX = 4096
_ATTESTATION_MAX = 16384
_SIGN_IN_PART_MAX = 2048


# ── Schemas ───────────────────────────────────────────────────────────────────
#
# The device's answer keeps the names the browser gives its parts. What else a
# browser sends along (``PublicKeyCredential.toJSON()``) is left out.


class _NewPasskeyParts(BaseModel):
    clientDataJSON: str = Field(..., max_length=_CLIENT_DATA_MAX)
    attestationObject: str = Field(..., max_length=_ATTESTATION_MAX)


class NewPasskeyCredential(BaseModel):
    rawId: str = Field(..., max_length=_CREDENTIAL_ID_MAX)
    response: _NewPasskeyParts


class _SignInParts(BaseModel):
    clientDataJSON: str = Field(..., max_length=_CLIENT_DATA_MAX)
    authenticatorData: str = Field(..., max_length=_SIGN_IN_PART_MAX)
    signature: str = Field(..., max_length=_SIGN_IN_PART_MAX)
    userHandle: str = Field(..., max_length=_SIGN_IN_PART_MAX)


class SignInCredential(BaseModel):
    rawId: str = Field(..., max_length=_CREDENTIAL_ID_MAX)
    response: _SignInParts


class PasskeyOptionsRequest(BaseModel):
    password: str = Field(..., max_length=_PASSWORD_MAX)


class PasskeyOptionsResponse(BaseModel):
    # What ``navigator.credentials`` takes as ``publicKey``, its binary
    # values as base64url text.
    options: dict[str, Any]
    state: str


class AddPasskeyRequest(BaseModel):
    state: str
    credential: NewPasskeyCredential


class PasskeyLoginRequest(BaseModel):
    state: str
    credential: SignInCredential


def _clean_label(value: str) -> str:
    label = " ".join(value.split())
    # Characters nobody sees, such as a zero-width space, are no name either.
    if not any(char.isprintable() and char != " " for char in label):
        raise ValueError("The name must not be empty.")
    # PostgreSQL stores no NUL, and no name needs the others.
    if any(unicodedata.category(char) == "Cc" for char in label):
        raise ValueError("The name must not contain control characters.")
    return label


class RenamePasskeyRequest(BaseModel):
    label: Annotated[str, Field(max_length=_LABEL_MAX), AfterValidator(_clean_label)]


class PasskeyResponse(BaseModel):
    id: str
    # The page passes it to the device's password manager, which can then
    # drop a passkey removed here.
    credential_id: str
    # "" for one nobody has named: the page shows the date instead.
    label: str
    created_at: datetime
    last_used_at: datetime | None


# ── Helpers ───────────────────────────────────────────────────────────────────


def _site() -> passkeys.RelyingParty:
    site = passkeys.relying_party()
    if site is None:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Passkeys need this site to have a domain name and https.",
            "passkeys_unavailable",
        )
    return site


def _passkey_response(passkey: Passkey) -> PasskeyResponse:
    return PasskeyResponse(
        id=str(passkey.id),
        credential_id=passkeys.credential_id_text(passkey.credential_id),
        label=passkey.label,
        created_at=passkey.created_at,
        last_used_at=passkey.last_used_at,
    )


def _not_found() -> HTTPException:
    """For a passkey of another account too: the answer never tells them apart."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Passkey not found.")


async def _known_ids(db: AsyncSession, user_id: uuid.UUID) -> list[bytes]:
    """The credential ids of an account's passkeys, or 409 when no other fits."""
    result = await db.execute(select(Passkey.credential_id).where(Passkey.user_id == user_id))
    known_ids = list(result.scalars())
    if len(known_ids) >= MAX_PASSKEYS:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT,
            f"Passkey limit reached ({MAX_PASSKEYS}). "
            "Remove one you no longer need, then add a new one.",
            "passkey_limit",
            values={"max": MAX_PASSKEYS},
        )
    return known_ids


async def _locked_account(db: AsyncSession, user_id: uuid.UUID) -> User:
    """The signed-in account read afresh, its row locked until the commit
    (Postgres; SQLite has no row locks).

    Two requests adding a passkey at once then count one after the other, and
    a password reset or a deletion comes either before, and this request sees
    it, or after, and removes the new passkey with the others. FOR NO KEY
    UPDATE: the audit entry, written before the commit from a session of its
    own, checks this row with FOR KEY SHARE and would wait for FOR UPDATE."""
    result = await db.execute(
        select(User)
        .where(User.id == user_id, User.is_active.is_(True), User.deleted_at.is_(None))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found.")
    return user


async def _send_passkey_added_safe(
    user_id: uuid.UUID, to: str, locale: str, added_at: datetime
) -> None:
    """Tell the owner about the new passkey, with the way to undo it. Runs
    after the response and never raises SMTP errors. Not counted in the
    address's mail budget (``app/core/mail_budget.py``): a mail held back is
    the one its owner would have needed."""
    base = settings.app_base_url.rstrip("/")
    subject, html, text = email_mod.render_email(
        "passkey_added",
        locale=locale,
        user_email=to,
        added_at=added_at.strftime("%Y-%m-%d %H:%M UTC"),
        forgot_url=f"{base}/forgot-password",
        app_base_url=base,
    )
    try:
        await email_mod.send_email(to=to, subject=subject, html=html, text=text)
    except email_mod.EmailSendError:
        # send_email logged the cause; this line adds the account.
        logger.error("passkeys: note about a new passkey failed user=%s", user_id)


# ── Signing in ────────────────────────────────────────────────────────────────


# Deliberately unlimited. The sign-in page asks for these each time it loads,
# to offer the passkey while the email address is typed, so a limit per IP
# would take that away from everyone behind a shared one. A request costs a
# random number and a signature, and stores nothing.
@router.post("/passkey-login/options", response_model=PasskeyOptionsResponse)
@limiter.exempt
async def passkey_login_options(db: AsyncSession | None = Depends(get_db)):
    _db_required(db)
    options, challenge = passkeys.sign_in_options(_site())
    return PasskeyOptionsResponse(options=options, state=create_passkey_login_token(challenge))


@router.post("/passkey-login", response_model=TokenResponse)
@limiter.limit("20/minute", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("5/minute")
async def passkey_login(
    request: Request, body: PasskeyLoginRequest, db: AsyncSession | None = Depends(get_db)
):
    """Sign in with a passkey instead of address and password."""
    db = _db_required(db)
    site = _site()
    challenge, issued_at = decode_passkey_login_token(body.state)
    credential = body.credential.model_dump()
    account_id: uuid.UUID | None = None
    try:
        passkey, user = await _find_passkey(db, passkeys.credential_id_of(credential))
        account_id = user.id
        passkeys.check_sign_in(
            site,
            challenge,
            credential,
            credential_id=passkey.credential_id,
            public_key=passkey.public_key,
            user_id=user.id,
        )
        await _mark_used(db, passkey, issued_at)
    except passkeys.PasskeyRefused:
        # As for a wrong password (``login``): on record, with the account if
        # one was found, and the same answer whatever went wrong.
        await audit_record(
            "auth.login.failure", actor_user_id=account_id, payload={"method": "passkey"}
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Signing in with this passkey did not work. Try again, or use your password.",
        ) from None
    # As in ``login``: under audit_fail_closed no session without its entry.
    await audit_record("auth.login.success", actor_user_id=user.id, payload={"method": "passkey"})
    return _token_pair(user)


async def _find_passkey(db: AsyncSession, credential_id: bytes) -> tuple[Passkey, User]:
    """The passkey with this id and its live account."""
    result = await db.execute(
        select(Passkey, User)
        .join(User, User.id == Passkey.user_id)
        .where(
            Passkey.credential_id == credential_id,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
    )
    found = result.one_or_none()
    if found is None:
        logger.info("Passkey refused: no live account has it")
        raise passkeys.PasskeyRefused
    return found.Passkey, found.User


async def _mark_used(db: AsyncSession, passkey: Passkey, issued_at: datetime) -> None:
    """Note the sign-in, once per challenge: the same answer sent again finds
    the passkey used after its challenge was made. A passkey removed since it
    was looked up is not found either."""
    result = await db.execute(
        update(Passkey)
        .where(
            Passkey.id == passkey.id,
            or_(Passkey.last_used_at.is_(None), Passkey.last_used_at < issued_at),
        )
        .values(last_used_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if result.rowcount == 0:
        logger.info("Passkey refused: the answer was used before, or the passkey is gone")
        raise passkeys.PasskeyRefused


# ── The account's passkeys ────────────────────────────────────────────────────


@router.get("/passkeys", response_model=list[PasskeyResponse])
@limiter.limit("120/minute", key_func=account_or_ip)
async def list_passkeys(
    request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    result = await db.execute(
        select(Passkey).where(Passkey.user_id == user.id).order_by(Passkey.created_at, Passkey.id)
    )
    return [_passkey_response(passkey) for passkey in result.scalars()]


@router.post("/passkeys/options", response_model=PasskeyOptionsResponse)
@limiter.limit("5/minute;20/day", key_func=account_or_ip)
async def new_passkey_options(
    request: Request,
    body: PasskeyOptionsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The first step of adding a passkey. It takes the password: a passkey
    outlives the session, so a stolen one must not be enough to add it."""
    site = _site()
    if not await asyncio.to_thread(verify_password, body.password, user.password_hash):
        await audit_record("auth.passkey.failure", actor_user_id=user.id)
        # 400, not 401: the session is valid, and the page takes a 401 for its end.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="That password is wrong."
        )
    options, challenge = passkeys.new_passkey_options(
        site, user_id=user.id, email=user.email, known_ids=await _known_ids(db, user.id)
    )
    state = create_passkey_add_token(
        str(user.id), password_hash_version(user.password_hash), challenge
    )
    return PasskeyOptionsResponse(options=options, state=state)


# The limit per day counts here as well: one state takes several passkeys
# while it is valid, and each of them sends a mail.
@router.post("/passkeys", response_model=PasskeyResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute;20/day", key_func=account_or_ip)
async def add_passkey(
    request: Request,
    body: AddPasskeyRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    site = _site()
    user = await _locked_account(db, user.id)
    challenge = decode_passkey_add_token(
        body.state, subject=str(user.id), phv=password_hash_version(user.password_hash)
    )
    try:
        new = passkeys.check_new_passkey(site, challenge, body.credential.model_dump())
    except passkeys.PasskeyRefused:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This passkey could not be verified. "
            "Delete it in your password manager, then add a new one.",
            "passkey_rejected",
        ) from None
    # Counted again, now that the account is locked.
    await _known_ids(db, user.id)
    locale = user.preferred_lang or await get_locale(request)
    passkey = Passkey(
        user_id=user.id,
        credential_id=new.credential_id,
        public_key=new.public_key,
        label=translator_for(locale).gettext(new.provider) if new.provider else "",
    )
    db.add(passkey)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "This passkey has already been added.", "passkey_exists"
        ) from None
    # Before the commit: under audit_fail_closed no passkey without its entry.
    await audit_record("auth.passkey.added", actor_user_id=user.id)
    await db.commit()
    background_tasks.add_task(
        _send_passkey_added_safe, user.id, user.email, locale, passkey.created_at
    )
    return _passkey_response(passkey)


@router.patch("/passkeys/{passkey_id}", response_model=PasskeyResponse)
@limiter.limit("30/minute", key_func=account_or_ip)
async def rename_passkey(
    request: Request,
    passkey_id: uuid.UUID,
    body: RenamePasskeyRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        update(Passkey)
        .where(Passkey.id == passkey_id, Passkey.user_id == user.id)
        .values(label=body.label)
        .returning(Passkey)
    )
    passkey = result.scalar_one_or_none()
    if passkey is None:
        raise _not_found()
    await db.commit()
    return _passkey_response(passkey)


@router.delete("/passkeys/{passkey_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("30/minute", key_func=account_or_ip)
async def remove_passkey(
    request: Request,
    passkey_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        delete(Passkey).where(Passkey.id == passkey_id, Passkey.user_id == user.id)
    )
    if result.rowcount == 0:
        raise _not_found()
    await audit_record("auth.passkey.removed", actor_user_id=user.id)
    await db.commit()
