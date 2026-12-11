"""Bearer-token verification for the `/v1` API.

Every `/v1` route requires a valid bearer token, and verification returns only
the token's issuer and its ``sub`` claim. That pair names a **Principal** of an
OIDC **Identity Source**, and job ownership binds to the Account that the
Principal links to, never to the ``sub`` (ADR 0146).

:class:`SourceVerifier` trusts the OIDC source rows that have an API audience.
It reads the token's ``iss`` claim, takes the one source of that issuer, and
checks the signature through the source's JWKS, and the issuer, the audience
and the expiry. A token of an issuer that no such row names is refused.

Failure detail is asymmetric on purpose. The service logs the reason a token was
rejected, and callers see one generic :class:`AuthenticationError`, because
token errors must not become an oracle for probing the verifier.

The service holds each JWKS endpoint to three bounds the library does not
impose. It must be ``https``; see :meth:`OidcSettings._https_jwks`. Its fetch
goes through the one request function of the sources
(:class:`~katra.source_requests.SourceTransport`), which refuses a link-local
or metadata address and follows no redirect, in place of ``PyJWKClient``'s
own ``urllib`` fetch (ADR 0140). Its fetch may not stall a request past
:data:`JWKS_TIMEOUT_SECONDS`. A fetch that fails or times out raises
``PyJWKClientConnectionError``, which is a ``PyJWTError``, so it lands on the
same fail-closed path as a bad token: the service refuses the request rather
than serving it on an unverified identity.

:func:`verified_claims` applies the algorithm allow list and the key rules
(ADR 0140). The ``/v1`` verifier calls it, and the web app calls it for an ID
Token and a logout token, and adds its own checks after it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Sequence
from typing import Any, Literal, Protocol, get_args

import jwt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from katra.account_model import ApiSource
from katra.characters import plain_name
from katra.principals import Identity
from katra.source_requests import SourceRefused, SourceRequests

logger = logging.getLogger(__name__)

# The one algorithm that the verifier accepts: RS256, which OIDC Core requires
# each provider to implement. No source row and no provider widens it. It
# leaves out ``none``, the unsigned JWT, and each ``HS*`` algorithm: the keys
# come from a public JWKS endpoint, so a verifier that accepts HMAC lets an
# attacker sign a token with the public key as the HMAC secret.
Algorithm = Literal["RS256"]
ACCEPTED_ALGORITHMS: tuple[Algorithm, ...] = get_args(Algorithm)

# How long a JWKS fetch may hold a request before verification gives up.
# PyJWKClient's own default is 30s, which is a request-path stall an unreachable
# or slow identity provider can impose on every unverified token at once — the
# keys are cached, so this stall happens on a cold cache and on every rotation.
# Stated rather than inherited: the number belongs to this service's latency
# budget, not to the library's.
JWKS_TIMEOUT_SECONDS = 5.0

# The shortest interval between two JWKS re-fetches. PyJWKClient re-fetches the
# whole key set on any `kid` it has not cached, and reads that `kid` from the
# token's UNVERIFIED header — so without this an unauthenticated caller sending a
# fresh random `kid` per request forces one outbound fetch each time, defeating
# the key cache. This caps re-fetches to one per interval: a `kid` missing from
# the cached set fails fast while the cooldown holds.
JWKS_REFRESH_COOLDOWN_SECONDS = 60.0

# How long a fetched JWKS serves before the next request fetches it again:
# the default lifespan of PyJWKClient's own cache.
JWKS_CACHE_SECONDS = 300.0

#: The ``typ`` header values of an access token, in lower case: the plain
#: JWT that most providers write, and the type of RFC 9068. A ``/v1`` token
#: with another ``typ``, such as ``logout+jwt``, is another kind of token.
AccessTokenType = Literal["jwt", "at+jwt", "application/at+jwt"]
ACCESS_TOKEN_TYPES: frozenset[AccessTokenType] = frozenset(get_args(AccessTokenType))


class AuthenticationError(Exception):
    """Bearer credentials are missing, malformed, or failed verification."""


class SourceOff(AuthenticationError):
    """The token verifies against an OIDC source that is off."""


class TokenVerifier(Protocol):
    """What the API layer requires of an auth backend."""

    def verify(self, token: str, sources: Sequence[ApiSource]) -> Identity: ...


class OidcSettings(BaseModel):
    """Where and how the OIDC JWTs of one source are verified."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    jwks_url: str = Field(min_length=1)
    #: The client ID of the source's web login, or ``None`` for a source with
    #: no web login. A token issued to that client is not a program's token.
    web_client_id: str | None

    @field_validator("jwks_url")
    @classmethod
    def _https_jwks(cls, value: str) -> str:
        """Refuse a JWKS URL that is not HTTPS.

        The signing keys fetched from here are the whole basis on which a token
        is trusted, so plaintext transport makes token verification forgeable by
        anyone on the path: substitute the key set, sign your own token, become
        any principal. Refused rather than warned about, and with no loopback
        exemption: the account tables build these settings from each OIDC source
        row, and a row that they refuse takes only its own source out of use. A
        local identity provider that speaks HTTP is a test fixture, which reaches
        :class:`OidcJwtVerifier` by constructing it directly.
        """
        if not value.lower().startswith("https://"):
            raise ValueError("jwks_url must be an https:// URL")
        return value


def clean_sub(sub: str) -> str:
    """Return the ``sub`` claim, or reject one that cannot key a principal safely.

    ``require: ["sub"]`` only proves the claim is present, so PyJWT accepts an
    empty or whitespace ``sub``. With the issuer it is the sole key of a
    principal, with no RBAC above it, so two callers issued a blank ``sub``
    would collapse into one owner. A line break or a control character is
    rejected for a second reason: the ``sub`` reaches the log line that
    records a new principal, and a line break would forge a second record
    there (CWE-117). :func:`~katra.characters.plain_name` is the rule,
    as it is for a source label.
    """
    if not sub.strip():
        raise AuthenticationError("token sub is empty")
    try:
        return plain_name(sub)
    except ValueError as error:
        raise AuthenticationError(f"token sub {error}") from None


class SigningKeyClient(Protocol):
    """The slice of :class:`jwt.PyJWKClient` the verifier needs."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class _CooldownSigningKeyClient:
    """Wrap :class:`jwt.PyJWKClient` so an unknown ``kid`` cannot force a fetch.

    The bare client re-fetches the whole key set on any ``kid`` it has not
    cached, reading that ``kid`` from the token's unverified header — so an
    unauthenticated caller sending a fresh random ``kid`` per request forces one
    outbound JWKS fetch each time. This resolves against the cached set first,
    and re-fetches at most once per :data:`JWKS_REFRESH_COOLDOWN_SECONDS`: an
    unknown ``kid`` fails fast while the cooldown holds, so a genuine key
    rotation still resolves on the next refresh, but a random-``kid`` flood no
    longer reaches the network.
    """

    def __init__(self, client: JwkSetSource, *, cooldown_seconds: float) -> None:
        self._client = client
        self._cooldown_seconds = cooldown_seconds
        self._last_refresh = float("-inf")

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        kid = jwt.get_unverified_header(token).get("kid")
        key = self._match(kid, refresh=False)
        if key is not None:
            return key
        now = time.monotonic()
        if now - self._last_refresh < self._cooldown_seconds:
            raise jwt.PyJWKClientError(
                "no signing key matches the token's kid and JWKS refresh is on cooldown"
            )
        self._last_refresh = now
        key = self._match(kid, refresh=True)
        if key is None:
            raise jwt.PyJWKClientError(f"no signing key matches kid {kid!r}")
        return key

    def _match(self, kid: str | None, *, refresh: bool) -> jwt.PyJWK | None:
        """The signing key this token names, or ``None``.

        Narrowed to keys whose ``use`` is ``sig`` or unstated, which is what
        PyJWT's own client does. An issuer that publishes an encryption key in
        the same set is saying what that key is for, and verifying a signature
        with it uses the key against its stated purpose -- so the filter is the
        issuer's declaration being honoured rather than a guess about it.

        A token with no ``kid`` takes a key only where one signing key has an
        algorithm in :data:`ACCEPTED_ALGORITHMS`, because then no other key
        can verify the token (maintainer ruling R5 of #2441). OpenID Connect
        Core 1.0 section 10.1 tells a provider to send a ``kid`` where its
        JWKS holds several keys. PyJWT gives an RSA key with no ``alg`` the
        algorithm ``RS256``, and a key of another family another algorithm.
        """
        keys = [
            key
            for key in self._client.get_jwk_set(refresh=refresh).keys
            if key.public_key_use in ("sig", None)
        ]
        if kid is None:
            usable = [key for key in keys if key.algorithm_name in ACCEPTED_ALGORITHMS]
            return usable[0] if len(usable) == 1 else None
        return next((key for key in keys if key.key_id == kid), None)


class JwkSetSource(Protocol):
    """The slice of a JWKS client that :class:`_CooldownSigningKeyClient`
    reads."""

    def get_jwk_set(self, refresh: bool) -> jwt.PyJWKSet: ...


class _SourceJwkSet:
    """The JWKS of one URL, fetched through the request function of the
    sources (ADR 0140) and kept for :data:`JWKS_CACHE_SECONDS`, in place of
    ``PyJWKClient``'s own ``urllib`` fetch."""

    def __init__(self, uri: str, requests: SourceRequests) -> None:
        self.uri = uri
        self.timeout = JWKS_TIMEOUT_SECONDS
        self._requests = requests
        self._held: jwt.PyJWKSet | None = None
        self._fetched_at = float("-inf")

    def get_jwk_set(self, refresh: bool) -> jwt.PyJWKSet:
        fresh = time.monotonic() - self._fetched_at < JWKS_CACHE_SECONDS
        if self._held is not None and fresh and not refresh:
            return self._held
        try:
            found = self._requests.get_json(self.uri, timeout=self.timeout)
        except SourceRefused as exc:
            raise jwt.PyJWKClientConnectionError(
                f"the JWKS fetch failed: {exc}"
            ) from exc
        self._held = jwt.PyJWKSet.from_dict(found)
        self._fetched_at = time.monotonic()
        return self._held


def signing_keys(jwks_url: str, requests: SourceRequests) -> SigningKeyClient:
    """The key client of one JWKS: its fetch goes through ``requests``, and an
    unknown ``kid`` forces at most one fetch for each cooldown."""
    return _CooldownSigningKeyClient(
        _SourceJwkSet(jwks_url, requests),
        cooldown_seconds=JWKS_REFRESH_COOLDOWN_SECONDS,
    )


def typed_as(token: str, types: Collection[str]) -> bool:
    """Whether the ``typ`` header of ``token`` is absent, or is one of
    ``types`` in lower case. The token must parse as a JWT."""
    typ = jwt.get_unverified_header(token).get("typ")
    return typ is None or str(typ).lower() in types


def verified_claims(
    keys: SigningKeyClient,
    token: str,
    *,
    issuer: str,
    audience: str,
    require: Sequence[str],
) -> dict[str, Any]:
    """The claims of ``token``, signed by a key of ``keys`` with an algorithm
    of :data:`ACCEPTED_ALGORITHMS`, from exactly ``issuer`` and for
    ``audience``, or :class:`AuthenticationError` (ADR 0140)."""
    try:
        signing_key = keys.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            # The PyJWK itself, not its bare key. PyJWT then binds the
            # algorithm to the key it came with, and a token naming an
            # algorithm of another family -- RS256 against the EC key whose
            # `kid` it quotes -- is an InvalidAlgorithmError, which is a
            # PyJWTError. Handed the bare key instead, the same token
            # reaches a `prepare_key` that raises TypeError, which is not.
            signing_key,
            algorithms=list(ACCEPTED_ALGORITHMS),
            issuer=issuer,
            audience=audience,
            options={"require": list(require)},
        )
    # PyJWTError is the library's own contract and TypeError/ValueError are
    # what it raises out of a key it could not use. Both are the same answer
    # here: the caller sent a token this verifier will not accept. Catching
    # only the first let the second reach the 500 handler, which turned a
    # rejected token into an oracle for the JWKS -- one kid answering
    # differently from another is what the generic message exists to
    # prevent -- and wrote a traceback per request to the operator's log.
    except (jwt.PyJWTError, TypeError, ValueError) as exc:
        # repr of the message, never the message: pyjwt writes fields of the
        # unverified header into it (``crit`` verbatim), so a newline there
        # would forge a log record from an unauthenticated request.
        logger.info("rejected a token: %r", str(exc))
        raise AuthenticationError("invalid or expired credentials") from exc


class OidcJwtVerifier:
    """Validates an OIDC JWT (signature via JWKS, issuer, audience, expiry)."""

    def __init__(
        self,
        settings: OidcSettings,
        requests: SourceRequests,
        jwks_client: SigningKeyClient | None = None,
    ) -> None:
        self._settings = settings
        self._jwks_client = jwks_client or signing_keys(settings.jwks_url, requests)

    def verify(self, token: str) -> Identity:
        """Return the token's issuer and ``sub``, or raise :class:`AuthenticationError`.

        The issuer is the ``iss`` claim, which ``jwt.decode`` already held
        equal to the configured issuer. A ``typ`` header must be absent or of
        :data:`ACCESS_TOKEN_TYPES`, and an ``azp`` must not be the web
        client ID of the source.
        """
        claims = verified_claims(
            self._jwks_client,
            token,
            issuer=self._settings.issuer,
            audience=self._settings.audience,
            require=("exp", "iss", "aud", "sub"),
        )
        if not typed_as(token, ACCESS_TOKEN_TYPES):
            logger.info("rejected bearer token: its typ is not an access token's")
            raise AuthenticationError("invalid or expired credentials")
        web_client_id = self._settings.web_client_id
        if web_client_id is not None and claims.get("azp") == web_client_id:
            logger.info("rejected bearer token: its azp is the web client")
            raise AuthenticationError("invalid or expired credentials")
        return Identity(issuer=claims["iss"], sub=clean_sub(claims["sub"]))


class SourceVerifier:
    """Verify a token against the OIDC source of its issuer (ADR 0146).

    One :class:`OidcJwtVerifier` serves each source, and the verifier keeps it
    while the source keeps its issuer, audience and JWKS URL, so its key cache
    lives across requests.
    """

    def __init__(self, requests: SourceRequests | None = None) -> None:
        self._verifiers: dict[OidcSettings, OidcJwtVerifier] = {}
        self._requests = requests or SourceRequests()

    def verify(self, token: str, sources: Sequence[ApiSource]) -> Identity:
        """The issuer and ``sub`` of ``token``, checked against the one source
        of ``sources`` that its unverified ``iss`` names. A token that
        verifies against a source that is off raises :class:`SourceOff`, so
        only a valid token learns the cause."""
        try:
            issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            logger.info("rejected bearer token: %r", str(exc))
            raise AuthenticationError("invalid or expired credentials") from exc
        source = next((row for row in sources if row.issuer == issuer), None)
        if source is None:
            logger.info("rejected bearer token: no API source has its issuer")
            raise AuthenticationError("invalid or expired credentials")
        settings = OidcSettings(
            issuer=source.issuer,
            audience=source.audience,
            jwks_url=source.jwks_url,
            web_client_id=source.web_client_id,
        )
        if settings not in self._verifiers:
            self._verifiers[settings] = OidcJwtVerifier(settings, self._requests)
        identity = self._verifiers[settings].verify(token)
        if not source.enabled:
            logger.info("rejected bearer token: its source is off")
            raise SourceOff("source-off")
        return identity
