# SPDX-License-Identifier: AGPL-3.0-or-later
"""A device with one passkey, in software. It answers what the passkey routes
ask the way a browser hands a device's answer to the page
(``PublicKeyCredential.toJSON()``), with a real key and real signatures.

To test a check, name the part the answer should get wrong::

    device = PasskeyDevice()
    device.create(options)                                  # a right answer
    device.create(options, origin="https://evil.example")   # one from another site

``ask_to_add``, ``add`` and ``sign_in`` send the requests the page sends.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import struct
import uuid
from collections.abc import Mapping
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from fido2 import cbor
from fido2.cose import ES256, ES384, RS256, EdDSA
from fido2.utils import websafe_decode, websafe_encode
from httpx import Client, Response

# What the authenticator data can say about the user (WebAuthn, section 6.1).
USER_PRESENT = 0x01
USER_VERIFIED = 0x04
_NEW_PASSKEY_INCLUDED = 0x40

_AUTH = "/api/v1/auth"

_NEW_KEY = {
    ES256: lambda: ec.generate_private_key(ec.SECP256R1()),
    ES384: lambda: ec.generate_private_key(ec.SECP384R1()),
    EdDSA: ed25519.Ed25519PrivateKey.generate,
    RS256: lambda: rsa.generate_private_key(65537, 2048),
}
_SIGN = {
    ES256: lambda key, data: key.sign(data, ec.ECDSA(hashes.SHA256())),
    ES384: lambda key, data: key.sign(data, ec.ECDSA(hashes.SHA384())),
    EdDSA: lambda key, data: key.sign(data),
    RS256: lambda key, data: key.sign(data, padding.PKCS1v15(), hashes.SHA256()),
}


class PasskeyDevice:
    def __init__(
        self,
        *,
        origin: str = "http://localhost:8000",
        algorithm: type = ES256,
        aaguid: str = "00000000-0000-0000-0000-000000000000",
        credential_id: bytes | None = None,
    ) -> None:
        self.origin = origin
        self.credential_id = credential_id or secrets.token_bytes(32)
        self.user_handle = b""
        self._aaguid = uuid.UUID(aaguid).bytes
        self._algorithm = algorithm
        self._key = _NEW_KEY[algorithm]()

    def create(
        self,
        options: Mapping[str, Any],
        *,
        flags: int = USER_PRESENT | USER_VERIFIED,
        **client_data: Any,
    ) -> dict[str, Any]:
        """Answer ``navigator.credentials.create()``."""
        self.user_handle = websafe_decode(options["user"]["id"])
        public_key = self._algorithm.from_cryptography_key(self._key.public_key())
        auth_data = (
            _auth_data(options["rp"]["id"], flags | _NEW_PASSKEY_INCLUDED)
            + self._aaguid
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + cbor.encode(public_key)
        )
        attestation = {"fmt": "none", "attStmt": {}, "authData": auth_data}
        return self._answer(
            clientDataJSON=self._client_data("webauthn.create", options, client_data),
            attestationObject=cbor.encode(attestation),
        )

    def get(
        self,
        options: Mapping[str, Any],
        *,
        flags: int = USER_PRESENT | USER_VERIFIED,
        **client_data: Any,
    ) -> dict[str, Any]:
        """Answer ``navigator.credentials.get()``."""
        client_json = self._client_data("webauthn.get", options, client_data)
        auth_data = _auth_data(options["rpId"], flags)
        signed = auth_data + hashlib.sha256(client_json).digest()
        return self._answer(
            clientDataJSON=client_json,
            authenticatorData=auth_data,
            signature=_SIGN[self._algorithm](self._key, signed),
            userHandle=self.user_handle,
        )

    def _client_data(
        self, kind: str, options: Mapping[str, Any], changes: Mapping[str, Any]
    ) -> bytes:
        client_data = {
            "type": kind,
            "challenge": options["challenge"],
            "origin": self.origin,
            "crossOrigin": False,
        }
        return json.dumps({**client_data, **changes}).encode()

    def _answer(self, **response: bytes) -> dict[str, Any]:
        credential_id = websafe_encode(self.credential_id)
        return {
            "id": credential_id,
            "rawId": credential_id,
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "clientExtensionResults": {},
            "response": {name: websafe_encode(value) for name, value in response.items()},
        }


def ask_to_add(client: Client, headers: dict[str, str], password: str) -> Response:
    return client.post(f"{_AUTH}/passkeys/options", json={"password": password}, headers=headers)


def add(
    client: Client,
    headers: dict[str, str],
    asked: Mapping[str, Any],
    device: PasskeyDevice,
    **wrong: Any,
) -> Response:
    """Send the device's answer to ``asked``, the JSON of ``ask_to_add``."""
    body = {"state": asked["state"], "credential": device.create(asked["options"], **wrong)}
    return client.post(f"{_AUTH}/passkeys", json=body, headers=headers)


def sign_in_body(client: Client, device: PasskeyDevice, **wrong: Any) -> dict[str, Any]:
    asked = client.post(f"{_AUTH}/passkey-login/options").json()
    return {"state": asked["state"], "credential": device.get(asked["options"], **wrong)}


def sign_in(client: Client, device: PasskeyDevice, **wrong: Any) -> Response:
    return client.post(f"{_AUTH}/passkey-login", json=sign_in_body(client, device, **wrong))


def _auth_data(rp_id: str, flags: int) -> bytes:
    # The signature counter stays 0, as on every device that syncs passkeys.
    return hashlib.sha256(rp_id.encode()).digest() + struct.pack(">BI", flags, 0)
