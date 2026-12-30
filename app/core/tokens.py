# SPDX-License-Identifier: AGPL-3.0-or-later
"""JWT token primitives — issuance, decoding, and the password-hash-version
fingerprint that binds session and reset tokens to a specific stored password.

Seven token types share the JWT secret and are discriminated only by the
``type`` claim:

- ``access``  — short-lived bearer credential (15 min, bound to ``phv``)
- ``refresh`` — session token (30 d from login, bound to ``phv``)
- ``reset``   — single-use password-reset link (30 min, bound to ``phv``)
- ``verify``  — email-verification link (7 d, bound to ``eat``)
- ``signup``  — link that finishes a registration (24 h, carries ``eml``)
- ``passkey_add``   — challenge for a new passkey (5 min, bound to ``phv``)
- ``passkey_login`` — challenge for signing in with one (5 min)

Every token also carries the RFC 7519 ``iss`` (issuer) and ``aud``
(audience) claims (PR-J). They are minted from ``settings.jwt_issuer`` /
``settings.jwt_audience`` and re-validated on every decode path: a token
minted by a different FileMorph deployment (or another service that
happens to share a leaked secret) is rejected even when the HMAC checks
out, because the issuer/audience won't match. The ``_ENCODE_CLAIMS``
helper centralises the issuer/audience injection so a new token type
can't accidentally ship without them, and ``_decode`` centralises the
matching validation.

Splitting these out of ``app/core/auth.py`` keeps password hashing
(``bcrypt``) physically separate from JWT issuance.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import HTTPException, status

from app.core.config import settings
from app.core.errors import CodedHTTPException

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 30
PASSWORD_RESET_TOKEN_EXPIRE_MINUTES = 30
EMAIL_VERIFY_TOKEN_EXPIRE_DAYS = 7
SIGNUP_TOKEN_EXPIRE_HOURS = 24
PASSKEY_TOKEN_EXPIRE_MINUTES = 5
MAX_TOKEN_LENGTH = 4096


# ── iss/aud helpers ───────────────────────────────────────────────────────────
#
# Every token gets ``iss``/``aud`` from settings, and every decode validates
# them. Routing all encode/decode through these two helpers means a future
# token type physically cannot ship without the claims (the helper adds them)
# and cannot skip the validation (the helper enforces it). PyJWT raises an
# ``InvalidTokenError`` subclass on a mismatch or a missing claim, so the
# ``except jwt.InvalidTokenError`` handler in every decoder covers it — no new
# error branches needed, just stricter checks.


def _encode_claims(claims: dict[str, Any]) -> dict[str, Any]:
    """Return ``claims`` with the standard ``iss``/``aud`` added."""
    return {**claims, "iss": settings.jwt_issuer, "aud": settings.jwt_audience}


def _decode(token: str) -> dict[str, Any]:
    """Decode + validate signature, expiry, issuer, and audience.

    All three claims are required: PyJWT checks ``exp`` only when a token
    carries it, so a signed token that leaves it out would never expire.

    A token FileMorph mints is a few hundred ASCII characters. Anything
    longer than ``MAX_TOKEN_LENGTH`` or not ASCII is refused before PyJWT
    parses it: parsing costs time in proportion to the length, and a lone
    surrogate would raise ``UnicodeEncodeError`` instead of an
    ``InvalidTokenError``.

    Raises ``jwt.InvalidTokenError`` (or a subclass) on any failure — the
    caller's ``except jwt.InvalidTokenError`` block turns that into the
    appropriate user-facing HTTP error without branching on the exact cause.
    """
    if len(token) > MAX_TOKEN_LENGTH or not token.isascii():
        raise jwt.DecodeError("Not a token FileMorph minted.")
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[ALGORITHM],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iss", "aud"]},
    )


# ── Access / refresh tokens ───────────────────────────────────────────────────
#
# Both carry the ``phv`` of the password hash they were issued under (see
# ``password_hash_version`` below). ``_session_user`` in ``app/api/routes/auth.py``
# compares it with the current hash, so a password change ends every session
# issued before it. A token without ``phv`` is rejected outright.


def create_access_token(subject: str, *, phv: str, role: str = "user") -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode(
        _encode_claims({"sub": subject, "exp": expire, "type": "access", "role": role, "phv": phv}),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def create_refresh_token(subject: str, *, phv: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    return jwt.encode(
        _encode_claims({"sub": subject, "exp": expire, "type": "refresh", "phv": phv}),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def decode_token(token: str, expected_type: str = "access") -> str:
    """Return the subject claim. Resolving a token to a user needs the ``phv``
    check too — see ``_session_user`` in ``app/api/routes/auth.py``."""
    sub, _phv = decode_session_token(token, expected_type=expected_type)
    return sub


def decode_session_token(token: str, expected_type: str = "access") -> tuple[str, str]:
    """Return ``(subject, phv)`` of an access or refresh token."""
    try:
        payload = _decode(token)
        if payload.get("type") != expected_type:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type."
            )
        sub: str | None = payload.get("sub")
        phv: str | None = payload.get("phv")
        if not sub or not phv:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token.")
        return sub, phv
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token."
        )


# ── Password-reset tokens ─────────────────────────────────────────────────────
#
# A reset token is a short-lived JWT bound to a *version* of the user's
# current password hash. Changing the password — either via a successful
# reset or an admin intervention — rotates the version and silently
# invalidates every outstanding reset token (and every session, whose
# tokens carry the same version). No DB table, no cleanup job, and
# single-use is implicit.


def password_hash_version(password_hash: str) -> str:
    """Return a short stable fingerprint of a password hash.

    We take the SHA-256 of the first 16 characters of the hash so neither a
    reset token nor a session token outlives a password change. The bcrypt
    string starts with ``$2b$12$`` plus a 22-char salt; these 16 chars are
    enough entropy to diverge on any new hash.

    If we ever migrate to argon2 the prefix shape changes — and every
    argon2id hash starts with the same 16 characters, so this function must
    change with it or the fingerprint never changes again
    (``test_every_new_hash_changes_the_phv`` pins that two hashes of one
    password get different fingerprints). Bump the reset JWT ``type`` claim
    (e.g. ``reset`` → ``reset_v2``) at the same time so in-flight tokens
    from the old scheme are rejected. If login ever rehashes a password
    (e.g. a higher bcrypt cost), that changes the fingerprint too and signs
    the user's other sessions out.
    """
    return hashlib.sha256(password_hash[:16].encode()).hexdigest()


def create_password_reset_token(
    subject: str, phv: str, ttl_minutes: int = PASSWORD_RESET_TOKEN_EXPIRE_MINUTES
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    return jwt.encode(
        _encode_claims({"sub": subject, "exp": expire, "type": "reset", "phv": phv}),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def decode_password_reset_token(token: str) -> tuple[str, str]:
    """Return ``(user_id, phv)`` from a reset JWT. Raises HTTP 400 on any
    issue — malformed, wrong type, expired, missing claims, or wrong
    issuer/audience — so the caller returns a user-friendly "invalid or
    expired" message without branching on the exact cause."""
    try:
        payload = _decode(token)
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired.",
        )
    if payload.get("type") != "reset":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired.",
        )
    sub = payload.get("sub")
    phv = payload.get("phv")
    if not sub or not phv:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired.",
        )
    return sub, phv


# ── Email-verification tokens ─────────────────────────────────────────────────
#
# A verify token is a JWT bound to the user's email *at issuance time*
# (``eat`` claim — "email at token"). On verify, the route compares the
# claim against the current user.email; a mismatch means the user has
# rotated their email since the token was issued, so the token is
# silently invalidated. This avoids a per-token DB row while keeping
# replay-after-rotation safe.


def create_email_verify_token(
    subject: str,
    email_at_issuance: str,
    ttl_days: int = EMAIL_VERIFY_TOKEN_EXPIRE_DAYS,
) -> str:
    """Mint a JWT for the email-verification link.

    ``email_at_issuance`` is the user's email address at the moment the
    token is created. Stored as the ``eat`` claim and re-checked on
    verification: if the user changed their email after the link was
    sent, the old link no longer auto-verifies the new address."""
    expire = datetime.now(timezone.utc) + timedelta(days=ttl_days)
    return jwt.encode(
        _encode_claims(
            {
                "sub": subject,
                "exp": expire,
                "type": "verify",
                "eat": email_at_issuance,
            }
        ),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def decode_email_verify_token(token: str) -> tuple[str, str]:
    """Return ``(user_id, email_at_issuance)``. Raises HTTP 400 on any
    issue — malformed, wrong type, expired, missing claims, or wrong
    issuer/audience — so the caller emits a user-friendly "invalid or
    expired" message without branching on the exact cause (and without
    leaking which token type a malformed JWT actually was)."""
    try:
        payload = _decode(token)
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is invalid or has expired.",
        )
    if payload.get("type") != "verify":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is invalid or has expired.",
        )
    sub = payload.get("sub")
    eat = payload.get("eat")
    if not sub or not eat:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verification link is invalid or has expired.",
        )
    return sub, eat


# ── Sign-up tokens ────────────────────────────────────────────────────────────
#
# Registering with mail set up creates no account: it mails the address a
# link with this token. Whoever opens the link has the address's mail and
# chooses the password; only then does the account exist. The token names
# the address (``eml``) and the language the visitor registered in (``lng``),
# not an account, so nothing is stored until the link is used. Once the
# account exists, the address is taken and the link creates nothing more.

_SIGNUP_LINK_INVALID = "Sign-up link is invalid or has expired."


def create_signup_token(email: str, locale: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=SIGNUP_TOKEN_EXPIRE_HOURS)
    return jwt.encode(
        _encode_claims({"exp": expire, "type": "signup", "eml": email, "lng": locale}),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def decode_signup_token(token: str) -> tuple[str, str]:
    """Return ``(email, locale)``. Raises HTTP 400 on any issue, with one
    message for every cause, as the other link tokens do."""
    try:
        payload = _decode(token)
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_SIGNUP_LINK_INVALID)
    email = payload.get("eml")
    locale = payload.get("lng")
    if (
        payload.get("type") != "signup"
        or not isinstance(email, str)
        or not email
        or not isinstance(locale, str)
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_SIGNUP_LINK_INVALID)
    return email, locale


# ── Passkey challenges ────────────────────────────────────────────────────────
#
# The device signs a random challenge that the server has to recognise in the
# answer. The page keeps it in one of these tokens in between and sends the
# token back with the answer, so nothing is stored for a request nobody
# finishes. The two types keep a challenge to its purpose. One for signing in
# works once: ``passkey_login`` in ``app/api/routes/passkeys.py`` refuses a
# challenge older than the passkey's last sign-in. One for adding is tied to
# the account and its password. It takes more than one passkey while it is
# valid; how many is up to the limits of the route.


def _invalid_passkey_state() -> CodedHTTPException:
    return CodedHTTPException(
        status.HTTP_400_BAD_REQUEST,
        "This passkey request is invalid or has expired. Start again.",
        "passkey_state_invalid",
    )


def _create_passkey_token(token_type: str, claims: dict[str, Any]) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=PASSKEY_TOKEN_EXPIRE_MINUTES)
    return jwt.encode(
        _encode_claims({"exp": expire, "type": token_type, **claims}),
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )


def _decode_passkey_token(token: str, expected_type: str) -> dict[str, Any]:
    try:
        payload = _decode(token)
    except jwt.InvalidTokenError:
        raise _invalid_passkey_state()
    if payload.get("type") != expected_type or not isinstance(payload.get("chl"), str):
        raise _invalid_passkey_state()
    return payload


def create_passkey_add_token(subject: str, phv: str, challenge: str) -> str:
    return _create_passkey_token("passkey_add", {"sub": subject, "phv": phv, "chl": challenge})


def decode_passkey_add_token(token: str, *, subject: str, phv: str) -> str:
    """Return the challenge of a token minted for this account under its
    current password. Raises HTTP 400 on any issue, another account's token
    included, with one message for every cause."""
    payload = _decode_passkey_token(token, "passkey_add")
    if payload.get("sub") != subject or payload.get("phv") != phv:
        raise _invalid_passkey_state()
    return payload["chl"]


def create_passkey_login_token(challenge: str) -> str:
    # ``iat`` with its fraction, not the whole seconds PyJWT makes of a
    # ``datetime``: it is compared with the time of the last sign-in.
    return _create_passkey_token(
        "passkey_login", {"chl": challenge, "iat": datetime.now(timezone.utc).timestamp()}
    )


def decode_passkey_login_token(token: str) -> tuple[str, datetime]:
    """Return ``(challenge, issued_at)``. Raises HTTP 400 on any issue, with
    one message for every cause."""
    payload = _decode_passkey_token(token, "passkey_login")
    issued_at = payload.get("iat")
    if not isinstance(issued_at, (int, float)):
        raise _invalid_passkey_state()
    return payload["chl"], datetime.fromtimestamp(issued_at, timezone.utc)
