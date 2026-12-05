"""A local OIDC provider for the tests of the OIDC sources (ADR 0140).

It answers the discovery document, the JWKS, the token endpoint, the
UserInfo endpoint and the pushed authorization request endpoint over an ``httpx`` mock transport, under
the transport of :mod:`katra.source_requests`, so each request of the web app
passes the address check on a private address. :meth:`FakeProvider.authorize`
plays the person at the provider: it reads the authorization URL that the
web app gave and returns the callback URL, as a browser would follow it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from katra.source_requests import SourceRequests
from tests.passkeys import text64
from webapp.oidc import Endpoints

ISSUER = "https://idp.test"
CLIENT_ID = "katra-web"
CLIENT_SECRET = "a-client-secret-of-the-test"
#: The private address that the provider's host resolves to.
PROVIDER_ADDRESS = "10.20.30.40"
#: The endpoints that a source row of :data:`ISSUER` keeps, for a test that
#: writes the row itself.
ENDPOINTS = Endpoints(
    authorization=f"{ISSUER}/authorize",
    token=f"{ISSUER}/token",
    end_session=None,
    par=None,
    userinfo=None,
    iss_parameter=False,
).model_dump_json()


@dataclass
class Code:
    """One authorization code, with what the token request must match."""

    challenge: str
    redirect_uri: str
    claims: dict[str, Any]


@dataclass
class FakeProvider:
    issuer: str = ISSUER
    client_id: str = CLIENT_ID
    client_secret: str = CLIENT_SECRET
    #: Whether discovery names a pushed authorization request endpoint.
    par: bool = False
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
    )
    #: Changes to the discovery document, such as another ``issuer``.
    metadata_changes: dict[str, Any] = field(default_factory=dict)
    #: Changes to the one key of the JWKS, such as another ``alg``; a change
    #: of ``None`` leaves a field out.
    key_changes: dict[str, Any] = field(default_factory=dict)
    #: The ``kid`` of the signing key and of each token header; ``None``
    #: leaves it out of both.
    kid: str | None = "k1"
    #: More public keys of the JWKS, after the signing key.
    extra_keys: list[dict[str, Any]] = field(default_factory=list)
    #: Each request that reached the provider, by its path.
    seen: list[httpx.Request] = field(default_factory=list)
    #: The query of the last authorization request.
    last_authorization: dict[str, str] = field(default_factory=dict)
    codes: dict[str, Code] = field(default_factory=dict)
    #: The ID Token claims of each access token that the token endpoint gave.
    access: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Changes to each UserInfo answer, such as another ``sub``.
    userinfo_changes: dict[str, Any] = field(default_factory=dict)
    #: The status of each UserInfo answer.
    userinfo_status: int = 200
    #: Changes to each token answer; a change of ``None`` leaves a field out.
    token_changes: dict[str, Any] = field(default_factory=dict)
    #: A raw answer, its media type and its body, for each path that serves
    #: one in place of its usual answer.
    raw: dict[str, tuple[str, bytes]] = field(default_factory=dict)

    def metadata(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
            "end_session_endpoint": f"{self.issuer}/logout",
            "userinfo_endpoint": f"{self.issuer}/userinfo",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }
        if self.par:
            document["pushed_authorization_request_endpoint"] = f"{self.issuer}/par"
        document.update(self.metadata_changes)
        return {name: value for name, value in document.items() if value is not None}

    def jwks(self) -> dict[str, Any]:
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        key = {**jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}
        key.update(self.key_changes)
        key = {name: value for name, value in key.items() if value is not None}
        return {"keys": [key, *self.extra_keys]}

    def requests(self) -> SourceRequests:
        """The request function of the sources over this provider, which
        resolves to a private address."""
        return SourceRequests(
            lambda limits: httpx.MockTransport(self.handle),
            lambda host, port: [PROVIDER_ADDRESS],
        )

    def paths(self) -> list[str]:
        return [request.url.path for request in self.seen]

    def _client_ok(self, request: httpx.Request, form: dict[str, str]) -> bool:
        basic = request.headers.get("authorization", "")
        if basic.startswith("Basic "):
            user, _, secret = base64.b64decode(basic[6:]).decode().partition(":")
            return (user, secret) == (self.client_id, self.client_secret)
        return (form.get("client_id"), form.get("client_secret")) == (
            self.client_id,
            self.client_secret,
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path in self.raw:
            media_type, body = self.raw[path]
            return httpx.Response(
                200, content=body, headers={"Content-Type": media_type}
            )
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.metadata())
        if path == "/jwks":
            return httpx.Response(200, json=self.jwks())
        if path == "/userinfo":
            return self._userinfo(request)
        form = {
            name: values[0]
            for name, values in parse_qs(request.content.decode()).items()
        }
        if not self._client_ok(request, form):
            return httpx.Response(401, json={"error": "invalid_client"})
        if path == "/par":
            if form.get("code_challenge_method") != "S256":
                return httpx.Response(400, json={"error": "invalid_request"})
            return httpx.Response(
                201, json={"request_uri": "urn:par:1", "expires_in": 60}
            )
        if path == "/token":
            return self._token(form)
        return httpx.Response(404)

    def _token(self, form: dict[str, str]) -> httpx.Response:
        code = self.codes.pop(form.get("code", ""), None)
        if code is None or form.get("redirect_uri") != code.redirect_uri:
            return httpx.Response(400, json={"error": "invalid_grant"})
        verifier = form.get("code_verifier", "")
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        if challenge != code.challenge:
            return httpx.Response(400, json={"error": "invalid_grant"})
        access_token = secrets.token_urlsafe(16)
        self.access[access_token] = code.claims
        answer = {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": 300,
            "id_token": self.sign(code.claims),
        } | self.token_changes
        return httpx.Response(
            200,
            json={name: value for name, value in answer.items() if value is not None},
        )

    def _userinfo(self, request: httpx.Request) -> httpx.Response:
        """The UserInfo answer of the bearer access token: the ``sub``, the
        ``name`` and the ``email`` of its ID Token, with
        :attr:`userinfo_changes`. A change of ``None`` leaves a claim out."""
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        claims = self.access.get(bearer)
        if claims is None:
            return httpx.Response(401)
        answer = {name: claims.get(name) for name in ("sub", "name", "email")}
        answer.update(self.userinfo_changes)
        answer = {name: value for name, value in answer.items() if value is not None}
        return httpx.Response(self.userinfo_status, json=answer)

    def sign(
        self, claims: dict[str, Any], headers: dict[str, Any] | None = None
    ) -> str:
        return jwt.encode(
            claims,
            self.key,
            algorithm="RS256",
            headers={**({"kid": self.kid} if self.kid else {}), **(headers or {})},
        )

    def authorize(
        self,
        url: str,
        sub: str = "alice",
        *,
        claims: dict[str, Any] | None = None,
        iss: str | None = ISSUER,
    ) -> str:
        """The callback that the provider sends the browser to after a
        login of ``sub`` with ``claims``. An ID Token claim of ``None`` is
        left out; ``iss`` is the RFC 9207 parameter, or ``None`` for none."""
        query = {
            name: values[0] for name, values in parse_qs(urlsplit(url).query).items()
        }
        self.last_authorization = query
        assert query["response_type"] == "code"
        assert query["client_id"] == self.client_id
        assert query["code_challenge_method"] == "S256"
        now = int(time.time())
        token_claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": sub,
            "aud": self.client_id,
            "azp": self.client_id,
            "exp": now + 300,
            "iat": now,
            "auth_time": now,
            "nonce": query["nonce"],
            "name": f"{sub.title()} Example",
            "email": f"{sub}@example.test",
            "amr": ["pwd", "mfa"],
            "acr": "urn:mfa",
        }
        token_claims.update(claims or {})
        token_claims = {
            name: value for name, value in token_claims.items() if value is not None
        }
        code = secrets.token_urlsafe(16)
        self.codes[code] = Code(
            challenge=query["code_challenge"],
            redirect_uri=query["redirect_uri"],
            claims=token_claims,
        )
        back = {"code": code, "state": query["state"]}
        if iss is not None:
            back["iss"] = iss
        # The path and the query only: the test client reaches the app at its
        # own base URL, not at the Public Origin of the redirect URI.
        return f"{urlsplit(query['redirect_uri']).path}?{urlencode(back)}"

    def logout_token(
        self,
        *,
        sub: str | None = "alice",
        sid: str | None = None,
        typ: str | None = "logout+jwt",
        events: Any = "default",
        nonce: str | None = None,
        audience: str | None = None,
        jti: Any = None,
    ) -> str:
        """A back-channel logout token (OpenID Connect Back-Channel Logout
        1.0), with a new ``jti`` unless ``jti`` gives one."""
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": audience or self.client_id,
            "iat": now,
            "exp": now + 120,
            "jti": secrets.token_urlsafe(8) if jti is None else jti,
            "events": (
                {"http://schemas.openid.net/event/backchannel-logout": {}}
                if events == "default"
                else events
            ),
            "sub": sub,
            "sid": sid,
            "nonce": nonce,
        }
        claims = {name: value for name, value in claims.items() if value is not None}
        if typ is None:
            # PyJWT always writes a ``typ``; a provider may leave it out.
            return _without_typ(self.key, claims)
        return jwt.encode(
            claims, self.key, algorithm="RS256", headers={"kid": "k1", "typ": typ}
        )


def _without_typ(key: rsa.RSAPrivateKey, claims: dict[str, Any]) -> str:
    """A JWS of ``claims`` whose header holds no ``typ``."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    head = text64(json.dumps({"alg": "RS256", "kid": "k1"}).encode())
    body = text64(json.dumps(claims).encode())
    signature = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{text64(signature)}"
