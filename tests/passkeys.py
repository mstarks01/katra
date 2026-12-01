"""A software authenticator for the passkey tests: it answers the options
that the web app gives, as a browser and a device would, with an ES256 key
pair and user verification.

It writes the ``none`` attestation and signs each assertion over the
authenticator data and the hash of the client data, so ``webauthn`` checks
each response as it checks a real one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from katra.network import network_settings

#: The default Public Origin of the web app.
_ORIGIN = network_settings({}).origin

#: The flags of the authenticator data: user present, user verified, and
#: attested credential data.
_PRESENT, _VERIFIED, _ATTESTED = 0x01, 0x04, 0x40


def text64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def bytes64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _client_data(kind: str, challenge: str, origin: str) -> bytes:
    return json.dumps(
        {"type": kind, "challenge": challenge, "origin": origin}, separators=(",", ":")
    ).encode()


@dataclass
class Authenticator:
    """One passkey on one device."""

    origin: str = str(_ORIGIN)
    rp_id: str = _ORIGIN.host
    #: The count that the next assertion sends; ``None`` sends zero each time.
    sign_count: int | None = 1
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    credential_id: bytes = field(default_factory=lambda: os.urandom(32))
    user_handle: bytes = b""

    def _auth_data(self, flags: int, count: int, attested: bytes = b"") -> bytes:
        rp_hash = hashlib.sha256(self.rp_id.encode()).digest()
        return rp_hash + bytes([flags]) + struct.pack(">I", count) + attested

    def public_key(self) -> bytes:
        """The COSE public key of the passkey, as the store keeps it."""
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )

    def created(self, options: dict[str, Any]) -> dict[str, Any]:
        """The registration response to ``options``."""
        self.user_handle = bytes64(options["user"]["id"])
        attested = (
            bytes(16)
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self.public_key()
        )
        auth_data = self._auth_data(_PRESENT | _VERIFIED | _ATTESTED, 0, attested)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client = _client_data("webauthn.create", options["challenge"], self.origin)
        return {
            "id": text64(self.credential_id),
            "rawId": text64(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": text64(client),
                "attestationObject": text64(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
        }

    def asserted(
        self, options: dict[str, Any], *, verified: bool = True
    ) -> dict[str, Any]:
        """The assertion that answers ``options``."""
        count = 0 if self.sign_count is None else self.sign_count
        if self.sign_count is not None:
            self.sign_count += 1
        flags = _PRESENT | (_VERIFIED if verified else 0)
        auth_data = self._auth_data(flags, count)
        client = _client_data("webauthn.get", options["challenge"], self.origin)
        signature = self.key.sign(
            auth_data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": text64(self.credential_id),
            "rawId": text64(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": text64(client),
                "authenticatorData": text64(auth_data),
                "signature": text64(signature),
                "userHandle": text64(self.user_handle),
            },
            "clientExtensionResults": {},
        }
