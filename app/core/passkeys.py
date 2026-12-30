# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkeys (WebAuthn): what a page asks the device for, and the checks on the
device's answer. The only module that imports ``fido2``.

A passkey is a key pair the device makes for one site. The public key is
stored here; to sign in, the device recognises its owner by fingerprint, face
or PIN and then signs a random challenge with the private one.

This module knows neither HTTP nor the database: the routes
(``app/api/routes/passkeys.py``) find the account, carry the challenge from
the question to the answer and store the result.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from fido2 import cbor
from fido2.cose import ES256, RS256, CoseKey, EdDSA
from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    Aaguid,
    AttestationConveyancePreference,
    AttestedCredentialData,
    PublicKeyCredentialDescriptor,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialType,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.core.config import settings
from app.core.i18n import N_
from app.core.tokens import PASSKEY_TOKEN_EXPIRE_MINUTES
from app.db.base import accounts_enabled

logger = logging.getLogger(__name__)

MAX_CREDENTIAL_ID_BYTES = 1023
"""The longest credential id WebAuthn allows. A longer one would not fit the
unique index either."""

# Every device in use offers one of these, best first. Named here because
# fido2's own default grows with the installed ``cryptography`` and would add
# signatures too long for the size limits of the routes.
_ALGORITHMS = (ES256.ALGORITHM, EdDSA.ALGORITHM, RS256.ALGORITHM)

_DEFAULT_PORTS = {"https": 443, "http": 80}
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_APPLE = N_("Apple Passwords")
_GOOGLE = N_("Google Password Manager")
_WINDOWS = "Windows Hello"

# The app or system that keeps a new passkey, by the id it reports (AAGUID): a
# first name for the list, nothing more. Nobody vouches for the id, so nothing
# may depend on it.
_PROVIDERS = {
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": _APPLE,
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": _APPLE,
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": _GOOGLE,
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Chrome",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": _WINDOWS,
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": _WINDOWS,
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": _WINDOWS,
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "53414d53-554e-4700-0000-000000000000": "Samsung Pass",
    "fdb141b2-5d84-443e-8a35-4698c205a502": "KeePassXC",
}


class PasskeyRefused(Exception):
    """The device's answer did not pass the checks. Which one it failed is in
    the log; whoever sent the answer is not told."""


@dataclass(frozen=True)
class RelyingParty:
    """The site a passkey belongs to: its domain (``id``) and its address as
    the browser reports it (``origin``)."""

    id: str
    origin: str


@dataclass(frozen=True)
class NewPasskey:
    """What is stored of a passkey the device just made. ``provider`` names
    the app that keeps it, "" if unknown."""

    credential_id: bytes
    public_key: bytes
    provider: str


def _is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def relying_party() -> RelyingParty | None:
    """The site this deployment's passkeys belong to, taken from
    ``APP_BASE_URL``: the request's ``Host`` header is the caller's choice.

    ``None`` where a browser makes no passkeys: without https (``localhost``
    aside) and at an IP address. A name with other than ASCII letters counts
    only in its ``xn--`` form, which is how the browser reports it."""
    try:
        url = urlsplit(settings.app_base_url)
        host, port = url.hostname, url.port
    except ValueError:
        return None
    if not host or not host.isascii() or _is_ip_address(host):
        return None
    if url.scheme != "https" and not (url.scheme == "http" and host == "localhost"):
        return None
    origin = f"{url.scheme}://{host}"
    if port not in (None, _DEFAULT_PORTS[url.scheme]):
        origin += f":{port}"
    return RelyingParty(id=host, origin=origin)


def passkeys_enabled() -> bool:
    """Whether this deployment offers passkeys: it has accounts, and browsers
    make passkeys for its address."""
    return accounts_enabled() and relying_party() is not None


def passkeys_offered(host: str | None) -> bool:
    """Whether a page opened at ``host`` offers passkeys. ``localhost``, the
    default of ``APP_BASE_URL``, is an address only for whoever opens the page
    on the server itself; from anywhere else it leads nowhere."""
    site = relying_party()
    return passkeys_enabled() and (site.id != "localhost" or host in _LOCAL_HOSTS)


def _server(party: RelyingParty) -> Fido2Server:
    return Fido2Server(
        PublicKeyCredentialRpEntity(id=party.id, name="FileMorph"),
        # Who built the device does not matter here, so it is not asked for.
        attestation=AttestationConveyancePreference.NONE,
        # Left to itself, fido2 also takes an answer given on a subdomain, on
        # another port or in a frame on someone else's page.
        verify_origin=lambda origin: origin == party.origin,
        verify_top_origin=reject_cross_origin,
        timeout=PASSKEY_TOKEN_EXPIRE_MINUTES * 60_000,
        allowed_algorithms=_ALGORITHMS,
    )


def _state(challenge: str) -> dict[str, Any]:
    """What fido2 wants back of the state it gave out with the options. Only
    the challenge differs from one request to the next."""
    return {"challenge": challenge, "user_verification": UserVerificationRequirement.REQUIRED}


def new_passkey_options(
    party: RelyingParty, *, user_id: uuid.UUID, email: str, known_ids: Iterable[bytes]
) -> tuple[dict[str, Any], str]:
    """Return ``(options, challenge)`` for ``navigator.credentials.create()``.

    ``known_ids`` are the account's passkeys: a device that keeps one of them
    says so instead of making a second."""
    options, state = _server(party).register_begin(
        PublicKeyCredentialUserEntity(id=user_id.bytes, name=email, display_name=email),
        credentials=[
            PublicKeyCredentialDescriptor(type=PublicKeyCredentialType.PUBLIC_KEY, id=known_id)
            for known_id in known_ids
        ],
        # Kept on the device with the account's address, so that signing in
        # needs no address typed first.
        resident_key_requirement=ResidentKeyRequirement.REQUIRED,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return dict(options.public_key), state["challenge"]


def _check_types(response: Mapping[str, Any]) -> None:
    """Let only text and bytes through where fido2 expects them."""
    client_data = json.loads(websafe_decode(response["clientDataJSON"]).decode())
    if not isinstance(client_data["challenge"], str):
        raise TypeError("The challenge is not text.")
    if "attestationObject" in response:
        attestation = cbor.decode(websafe_decode(response["attestationObject"]))
        if not isinstance(attestation["authData"], bytes):
            raise TypeError("The authenticator data is not bytes.")


def check_new_passkey(
    party: RelyingParty, challenge: str, credential: Mapping[str, Any]
) -> NewPasskey:
    """Check the device's answer to ``new_passkey_options``. Raises
    :class:`PasskeyRefused`.

    ``credential`` is the browser's answer in JSON form. Bound its size first:
    reading it takes time with the square of its length."""
    try:
        _check_types(credential["response"])
        created = _server(party).register_complete(_state(challenge), credential).credential_data
        if len(created.credential_id) > MAX_CREDENTIAL_ID_BYTES:
            raise ValueError("Credential id too long.")
        return NewPasskey(
            credential_id=created.credential_id,
            public_key=cbor.encode(created.public_key),
            provider=_PROVIDERS.get(str(created.aaguid), ""),
        )
    except Exception as exc:  # fido2 lets through whatever a malformed part trips over
        raise _refused(exc) from None


def sign_in_options(party: RelyingParty) -> tuple[dict[str, Any], str]:
    """Return ``(options, challenge)`` for ``navigator.credentials.get()``.

    Names no account and no passkey: the device offers those it has for this
    site."""
    options, state = _server(party).authenticate_begin(
        user_verification=UserVerificationRequirement.REQUIRED
    )
    return dict(options.public_key), state["challenge"]


def credential_id_of(credential: Mapping[str, Any]) -> bytes:
    """The id of the passkey an answer claims to come from. Raises
    :class:`PasskeyRefused`."""
    try:
        return websafe_decode(credential["rawId"])
    except Exception as exc:
        raise _refused(exc) from None


def credential_id_text(credential_id: bytes) -> str:
    """A credential id as the browser writes it (base64url)."""
    return websafe_encode(credential_id)


def check_sign_in(
    party: RelyingParty,
    challenge: str,
    credential: Mapping[str, Any],
    *,
    credential_id: bytes,
    public_key: bytes,
    user_id: uuid.UUID,
) -> None:
    """Check the device's answer to ``sign_in_options`` against the stored
    passkey and its account. Raises :class:`PasskeyRefused`.

    The device's signature counter is not looked at: a passkey that is synced
    between devices always reports 0."""
    try:
        _check_types(credential["response"])
        stored = AttestedCredentialData.create(
            Aaguid.NONE, credential_id, CoseKey.parse(cbor.decode(public_key))
        )
        _server(party).authenticate_complete(_state(challenge), [stored], credential)
        if websafe_decode(credential["response"]["userHandle"]) != user_id.bytes:
            raise ValueError("The passkey names another account.")
    except Exception as exc:  # as in ``check_new_passkey``
        raise _refused(exc) from None


def _refused(exc: Exception) -> PasskeyRefused:
    # The traceback names the check that failed; the log leaves out the text
    # of the exception, which could quote the answer (JsonLogFormatter).
    logger.info("Passkey refused", exc_info=exc)
    return PasskeyRefused()
