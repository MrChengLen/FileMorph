# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checks on a passkey device's answer (``app/core/passkeys.py``).

``PasskeyDevice`` answers with real keys and signatures, so each test below
changes one thing about an answer that otherwise passes. Its answers and the
checks could share a mistake, though: one example from the WebAuthn
specification stands apart from both.

The routes around this module are covered in ``test_passkey_routes.py``.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import pytest
from fido2 import cbor
from fido2.cose import ES256, ES384, RS256, EdDSA
from fido2.utils import websafe_decode, websafe_encode

from app.core import passkeys
from app.core.config import settings
from app.core.passkeys import NewPasskey, PasskeyRefused, RelyingParty
from tests.support.passkey_device import USER_PRESENT, USER_VERIFIED, PasskeyDevice

PARTY = RelyingParty(id="files.example.org", origin="https://files.example.org")
USER_ID = uuid.UUID("7d3c1a52-6a0e-4b8f-9a37-2f1f5a0f4c11")

# What an answer can get wrong about where and for what it was given.
_WRONG_CLIENT_DATA = [
    pytest.param({"origin": "https://evil.example"}, id="another-site"),
    pytest.param({"origin": "https://www.files.example.org"}, id="a-subdomain"),
    pytest.param({"origin": "https://example.org"}, id="the-parent-domain"),
    pytest.param({"origin": "https://files.example.org:8443"}, id="another-port"),
    pytest.param({"origin": "http://files.example.org"}, id="no-https"),
    pytest.param({"crossOrigin": True}, id="in-a-frame-elsewhere"),
    pytest.param({"topOrigin": "https://evil.example"}, id="names-a-page-around-it"),
    pytest.param({"challenge": websafe_encode(b"another challenge")}, id="another-challenge"),
]
_WRONG_FLAGS = [
    pytest.param(USER_PRESENT, id="owner-not-recognised"),
    pytest.param(USER_VERIFIED, id="nobody-there"),
]


def _device(**kwargs: Any) -> PasskeyDevice:
    return PasskeyDevice(origin=PARTY.origin, **kwargs)


def _add(device: PasskeyDevice, **wrong: Any) -> NewPasskey:
    options, challenge = passkeys.new_passkey_options(
        PARTY, user_id=USER_ID, email="user@example.com", known_ids=[]
    )
    return passkeys.check_new_passkey(PARTY, challenge, device.create(options, **wrong))


def _sign_in(device: PasskeyDevice, stored: NewPasskey, **wrong: Any) -> None:
    options, challenge = passkeys.sign_in_options(PARTY)
    _check_sign_in(challenge, device.get(options, **wrong), stored)


def _check_sign_in(challenge: str, answer: dict[str, Any], stored: NewPasskey) -> None:
    passkeys.check_sign_in(
        PARTY,
        challenge,
        answer,
        credential_id=stored.credential_id,
        public_key=stored.public_key,
        user_id=USER_ID,
    )


# ── The site ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("base_url", "party"),
    [
        ("https://files.example.org", PARTY),
        ("https://files.example.org/", PARTY),
        ("https://Files.Example.org:443/app", PARTY),
        (
            "https://files.example.org:8443",
            RelyingParty("files.example.org", "https://files.example.org:8443"),
        ),
        (
            "https://xn--bcher-kva.example",
            RelyingParty("xn--bcher-kva.example", "https://xn--bcher-kva.example"),
        ),
        ("http://localhost:8000", RelyingParty("localhost", "http://localhost:8000")),
        ("http://localhost:80", RelyingParty("localhost", "http://localhost")),
        ("https://localhost", RelyingParty("localhost", "https://localhost")),
    ],
)
def test_the_site_comes_from_the_base_url(monkeypatch, base_url, party):
    monkeypatch.setattr(settings, "app_base_url", base_url)
    assert passkeys.relying_party() == party


@pytest.mark.parametrize(
    "base_url",
    [
        "http://files.example.org",
        "https://192.0.2.10",
        "https://[2001:db8::10]",
        "http://127.0.0.1:8000",
        "https://bücher.example",
        "https://files.example.org:port",
        "ftp://localhost",
        "files.example.org",
        "",
    ],
)
def test_no_passkeys_where_a_browser_makes_none(monkeypatch, accounts_on, base_url):
    monkeypatch.setattr(settings, "app_base_url", base_url)
    assert passkeys.relying_party() is None
    assert not passkeys.passkeys_enabled()


def test_passkeys_need_accounts(accounts):
    assert passkeys.relying_party() is not None  # the default address is localhost
    assert passkeys.passkeys_enabled() is accounts
    assert passkeys.passkeys_offered("localhost") is accounts


@pytest.mark.parametrize(
    ("base_url", "host", "offered"),
    [
        ("http://localhost:8000", "localhost", True),
        ("http://localhost:8000", "127.0.0.1", True),
        ("http://localhost:8000", "::1", True),
        ("http://localhost:8000", "192.0.2.10", False),
        ("http://localhost:8000", "files.example.org", False),
        ("http://localhost:8000", None, False),
        # Elsewhere the page names the address they work at.
        ("https://files.example.org", "files.example.org", True),
        ("https://files.example.org", "www.files.example.org", True),
        ("http://files.example.org", "files.example.org", False),
    ],
)
def test_localhost_is_an_address_only_on_the_server_itself(
    monkeypatch, accounts_on, base_url, host, offered
):
    monkeypatch.setattr(settings, "app_base_url", base_url)
    assert passkeys.passkeys_offered(host) is offered


# ── What the device is asked for ──────────────────────────────────────────────


def test_a_new_passkey_is_asked_for_with_an_owner_check_and_kept_on_the_device():
    options, challenge = passkeys.new_passkey_options(
        PARTY, user_id=USER_ID, email="user@example.com", known_ids=[b"known"]
    )
    assert json.loads(json.dumps(options)) == {
        "rp": {"id": "files.example.org", "name": "FileMorph"},
        "user": {
            "id": websafe_encode(USER_ID.bytes),
            "name": "user@example.com",
            "displayName": "user@example.com",
        },
        "challenge": challenge,
        "pubKeyCredParams": [
            {"type": "public-key", "alg": algorithm} for algorithm in (-7, -8, -257)
        ],
        "timeout": 300_000,
        "excludeCredentials": [{"type": "public-key", "id": websafe_encode(b"known")}],
        "authenticatorSelection": {
            "residentKey": "required",
            "requireResidentKey": True,
            "userVerification": "required",
        },
        "attestation": "none",
    }


def test_a_sign_in_names_no_account_and_asks_for_an_owner_check():
    options, challenge = passkeys.sign_in_options(PARTY)
    assert json.loads(json.dumps(options)) == {
        "challenge": challenge,
        "timeout": 300_000,
        "rpId": "files.example.org",
        "userVerification": "required",
    }


def test_every_challenge_is_new():
    assert passkeys.sign_in_options(PARTY)[1] != passkeys.sign_in_options(PARTY)[1]


# ── Answers that pass ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("algorithm", [ES256, EdDSA, RS256])
def test_a_new_passkey_signs_in(algorithm):
    device = _device(algorithm=algorithm)
    stored = _add(device)
    assert stored.credential_id == device.credential_id
    _sign_in(device, stored)


def test_the_provider_gives_the_first_name():
    known = _device(aaguid="ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4")
    assert _add(known).provider == "Google Password Manager"
    assert _add(_device()).provider == ""


def test_the_longest_credential_id_is_accepted_and_no_longer_one():
    longest = b"x" * passkeys.MAX_CREDENTIAL_ID_BYTES
    assert _add(_device(credential_id=longest)).credential_id == longest
    with pytest.raises(PasskeyRefused):
        _add(_device(credential_id=longest + b"x"))


# "Packed Attestation with ES256 Credential" in the test vectors of Web
# Authentication Level 3 (https://www.w3.org/TR/webauthn-3/#sctn-test-vectors).
# Its device checked the owner in both steps, as few there did. Its attestation
# is not looked at here, and the user handle is left out there.
_SPEC_PARTY = RelyingParty(id="example.org", origin="https://example.org")
_SPEC_CREDENTIAL_ID = "c9a6f5b3462d02873fea0c56862234f99f081728084e511bb7760201a89054a5"
_SPEC_NEW = {
    "challenge": "c1184a5fddf8045e13dc47f54b61f5a656b666b59018f16d870e9256e9952012",
    "clientDataJSON": "7b2274797065223a22776562617574686e2e637265617465222c226368616c6c656e6765223a227752684b58393334424634543345663153324831706c61325a725751475046746877365356756d56494249222c226f726967696e223a2268747470733a2f2f6578616d706c652e6f7267222c2263726f73734f726967696e223a66616c73652c22657874726144617461223a22636c69656e74446174614a534f4e206d617920626520657874656e6465642077697468206164646974696f6e616c206669656c647320696e20746865206675747572652c207375636820617320746869733a20396138624e596a4b436757724258552d66436c316167227d",
    "attestationObject": "a363666d74667061636b65646761747453746d74a363616c6726637369675847304502203f19ec4b229f46ab8c45eff29b904ff10c0390dc40bf1216f04a78f4ceba3425022100fe7041a32759aff05a0f9f26c70a999c7a284451ba89234a1d3483c25e21925b637835638159022530820221308201c8a00302010202110088c220f83c8ef1feafe94deae45faad0300a06082a8648ce3d0403023062311e301c06035504030c15576562417574686e207465737420766563746f7273310c300a060355040a0c0357334331253023060355040b0c1c41757468656e74696361746f72204174746573746174696f6e204341310b30090603550406130241413020170d3234303130313030303030305a180f33303234303130313030303030305a305f311e301c06035504030c15576562417574686e207465737420766563746f7273310c300a060355040a0c0357334331223020060355040b0c1941757468656e74696361746f72204174746573746174696f6e310b30090603550406130241413059301306072a8648ce3d020106082a8648ce3d03010703420004a91ba4389409dd38a428141940ca8feb1ac0d7b4350558104a3777a49322f3798440f378b3398ab2d3bb7bf91322c92eb23556f59ad0a836fec4c7663b0e4dc3a360305e300c0603551d130101ff04023000300e0603551d0f0101ff040403020780301d0603551d0e04160414a589ba72d060842ab11f74fb246bdedab16f9b9b301f0603551d2304183016801445aff715b0dd786741fee996ebc16547a3931b1e300a06082a8648ce3d040302034700304402201726b9d85ecd8a5ed51163722ca3a20886fd9b242a0aa0453d442116075defd502207ef471e530ac87961a88a7f0d0c17b091ffc6b9238d30f79f635b417be5910e768617574684461746158a4bfabc37432958b063360d3ad6461c9c4735ae7f8edd46592a5e0f01452b2e4b54d00000000876ca4f52071c3e9b25509ef2cdf7ed60020c9a6f5b3462d02873fea0c56862234f99f081728084e511bb7760201a89054a5a50102032620012158201cf27f25da591208a4239c2e324f104f585525479a29edeedd830f48e77aeae522582059e4b7da6c0106e206ce390c93ab98a15a5ec3887e57f0cc2bece803b920c423",
}
_SPEC_SIGN_IN = {
    "challenge": "b1106fa46a57bef1781511c0557dc898a03413d5f0f17d244630c194c7e1adb5",
    "clientDataJSON": "7b2274797065223a22776562617574686e2e676574222c226368616c6c656e6765223a2273524276704770587676463446524841565833496d4b4130453958773858306b526a44426c4d6668726255222c226f726967696e223a2268747470733a2f2f6578616d706c652e6f7267222c2263726f73734f726967696e223a66616c73652c22657874726144617461223a22636c69656e74446174614a534f4e206d617920626520657874656e6465642077697468206164646974696f6e616c206669656c647320696e20746865206675747572652c207375636820617320746869733a20415a4d77794d78496244382d756775464e7036723851227d",
    "authenticatorData": "bfabc37432958b063360d3ad6461c9c4735ae7f8edd46592a5e0f01452b2e4b50d00000000",
    "signature": "30450220694969d3ee928de6f02ef23a9c644d7d779916451734a94b432542f498a1ebe90221008b0819c824218a97152cd099c55bfb1477b29d900a49a64018314f9bfccda163",
}


def _spec_answer(values: dict[str, str], **more: str) -> tuple[str, dict[str, Any]]:
    response = {name: websafe_encode(bytes.fromhex(value)) for name, value in values.items()}
    challenge = response.pop("challenge")
    raw_id = websafe_encode(bytes.fromhex(_SPEC_CREDENTIAL_ID))
    return challenge, {"rawId": raw_id, "response": {**response, **more}}


def test_the_example_of_the_specification_passes():
    challenge, answer = _spec_answer(_SPEC_NEW)
    stored = passkeys.check_new_passkey(_SPEC_PARTY, challenge, answer)
    assert stored.credential_id.hex() == _SPEC_CREDENTIAL_ID

    challenge, answer = _spec_answer(_SPEC_SIGN_IN, userHandle=websafe_encode(USER_ID.bytes))
    assert passkeys.credential_id_of(answer) == stored.credential_id
    passkeys.check_sign_in(
        _SPEC_PARTY,
        challenge,
        answer,
        credential_id=stored.credential_id,
        public_key=stored.public_key,
        user_id=USER_ID,
    )


# ── Answers that don't ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "wrong", [*_WRONG_CLIENT_DATA, pytest.param({"type": "webauthn.get"}, id="a-sign-in")]
)
def test_a_new_passkey_answered_elsewhere_is_refused(wrong):
    with pytest.raises(PasskeyRefused):
        _add(_device(), **wrong)


@pytest.mark.parametrize(
    "wrong", [*_WRONG_CLIENT_DATA, pytest.param({"type": "webauthn.create"}, id="a-new-passkey")]
)
def test_a_sign_in_answered_elsewhere_is_refused(wrong):
    device = _device()
    stored = _add(device)
    with pytest.raises(PasskeyRefused):
        _sign_in(device, stored, **wrong)


@pytest.mark.parametrize("flags", _WRONG_FLAGS)
def test_a_device_that_did_not_check_its_owner_is_refused(flags):
    device = _device()
    with pytest.raises(PasskeyRefused):
        _add(device, flags=flags)
    stored = _add(device)
    with pytest.raises(PasskeyRefused):
        _sign_in(device, stored, flags=flags)


def test_a_passkey_of_another_domain_is_refused():
    """The browser reports our address but the device used another domain's
    passkey: no browser does that, so only the hash of the domain tells."""
    device = _device()
    options, challenge = passkeys.new_passkey_options(
        PARTY, user_id=USER_ID, email="user@example.com", known_ids=[]
    )
    options["rp"] = {**options["rp"], "id": "evil.example"}
    with pytest.raises(PasskeyRefused):
        passkeys.check_new_passkey(PARTY, challenge, device.create(options))

    stored = _add(device)
    options, challenge = passkeys.sign_in_options(PARTY)
    with pytest.raises(PasskeyRefused):
        _check_sign_in(challenge, device.get({**options, "rpId": "evil.example"}), stored)


def test_a_key_type_that_was_not_offered_is_refused():
    with pytest.raises(PasskeyRefused):
        _add(_device(algorithm=ES384))


def test_a_signature_by_another_key_is_refused():
    device = _device()
    stored = _add(device)
    impostor = _device(credential_id=device.credential_id)
    impostor.user_handle = device.user_handle
    with pytest.raises(PasskeyRefused):
        _sign_in(impostor, stored)


def test_a_passkey_is_only_good_for_the_account_it_was_made_for():
    """The device says which account the passkey belongs to, outside what it
    signs. Not naming one is refused too."""
    device = _device()
    stored = _add(device)
    for user_handle in (uuid.uuid4().bytes, b""):
        device.user_handle = user_handle
        with pytest.raises(PasskeyRefused):
            _sign_in(device, stored)

    device.user_handle = USER_ID.bytes
    options, challenge = passkeys.sign_in_options(PARTY)
    answer = device.get(options)
    del answer["response"]["userHandle"]
    with pytest.raises(PasskeyRefused):
        _check_sign_in(challenge, answer, stored)


def _nested(depth: int) -> str:
    return websafe_encode(b"\x81" * depth + b"\x00")  # a list in a list in a list …


@pytest.mark.parametrize(
    "response",
    [
        pytest.param({}, id="nothing"),
        pytest.param({"attestationObject": ""}, id="empty"),
        pytest.param({"attestationObject": "§§§§"}, id="not-base64"),
        pytest.param({"attestationObject": _nested(12_000)}, id="nested-too-deep"),
        pytest.param({"attestationObject": websafe_encode(cbor.encode([1]))}, id="not-a-map"),
        pytest.param(
            {"attestationObject": websafe_encode(cbor.encode({"fmt": "none"}))}, id="incomplete"
        ),
        pytest.param({"clientDataJSON": websafe_encode(b"[]")}, id="client-data-not-a-map"),
        pytest.param({"clientDataJSON": websafe_encode(b"\xff")}, id="client-data-not-text"),
        pytest.param({"attestationObject": 1}, id="a-number"),
        pytest.param({"attestationObject": None}, id="null"),
    ],
)
def test_junk_is_refused_whatever_it_trips_over(response):
    options, challenge = passkeys.new_passkey_options(
        PARTY, user_id=USER_ID, email="user@example.com", known_ids=[]
    )
    answer = _device().create(options)
    answer["response"] = {**answer["response"], **response} if response else {}
    with pytest.raises(PasskeyRefused):
        passkeys.check_new_passkey(PARTY, challenge, answer)


@pytest.mark.parametrize("value", [5, True, [1, 2]])
def test_what_should_be_text_or_bytes_is_checked_before_fido2_reads_it(monkeypatch, value):
    device = _device()
    stored = _add(device)
    options, for_adding = passkeys.new_passkey_options(
        PARTY, user_id=USER_ID, email="user@example.com", known_ids=[]
    )
    wrong_challenge, wrong_data = device.create(options, challenge=value), device.create(options)
    attestation = cbor.decode(websafe_decode(wrong_data["response"]["attestationObject"]))
    wrong_data["response"]["attestationObject"] = websafe_encode(
        cbor.encode({**attestation, "authData": value})
    )
    options, for_signing_in = passkeys.sign_in_options(PARTY)
    wrong_sign_in = device.get(options, challenge=value)

    read: list[RelyingParty] = []
    monkeypatch.setattr(passkeys, "_server", read.append)
    for answer in (wrong_challenge, wrong_data):
        with pytest.raises(PasskeyRefused):
            passkeys.check_new_passkey(PARTY, for_adding, answer)
    with pytest.raises(PasskeyRefused):
        _check_sign_in(for_signing_in, wrong_sign_in, stored)
    assert read == []


@pytest.mark.parametrize("answer", [{}, {"rawId": None}, {"rawId": "a"}, {"rawId": "§"}])
def test_an_answer_without_a_readable_id_is_refused(answer):
    with pytest.raises(PasskeyRefused):
        passkeys.credential_id_of(answer)


# ── The log ───────────────────────────────────────────────────────────────────


def test_the_log_names_the_failed_check_but_no_passkey(client, caplog):
    """``client`` starts the app, which sets the loggers up."""
    device = _device()
    with caplog.at_level(logging.DEBUG):
        stored = _add(device)
        _sign_in(device, stored)
        assert caplog.records == []
        with pytest.raises(PasskeyRefused):
            _sign_in(device, stored, origin="https://evil.example")
    (record,) = caplog.records
    assert record.name == "app.core.passkeys" and record.levelno == logging.INFO
    # Only the traceback names the check: the exception's own text could quote
    # the answer, and the formatter leaves that out.
    assert record.getMessage() == "Passkey refused"
    assert "origin" in str(record.exc_info[1])
    for spelling in (device.credential_id.hex(), websafe_encode(device.credential_id)):
        assert spelling not in caplog.text
