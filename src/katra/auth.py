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

The service holds each JWKS endpoint to two bounds the library does not impose.
It must be ``https``; see :meth:`OidcSettings._https_jwks`. Its fetch may not
stall a request past :data:`JWKS_TIMEOUT_SECONDS`. A fetch that fails or times
out raises ``PyJWKClientConnectionError``, which is a ``PyJWTError``, so it
lands on the same fail-closed path as a bad token: the service refuses the
request rather than serving it on an unverified identity.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Protocol

import jwt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from katra.account_model import ApiSource
from katra.principals import Identity
from katra.sources import plain_name

logger = logging.getLogger(__name__)

# What an OIDC provider may be trusted to have signed with. An **allowlist**,
# and the two omissions are the entire security content of it:
#
# * ``none`` — the unsigned-JWT algorithm. Accepting it makes every token
#   forgeable by anyone who can spell JSON.
# * ``HS*`` — HMAC. The keys here arrive from a JWKS endpoint and are *public*,
#   so accepting a symmetric algorithm alongside asymmetric ones is the classic
#   key-confusion attack: an attacker re-signs a token they wrote using the
#   public key as the HMAC secret, and verification passes because the verifier
#   was willing to treat a verification key as a signing key. This is why the
#   set cannot simply be "whatever PyJWT implements", and why a deployment
#   cannot widen it: an operator does not get to add ``HS256`` here by putting
#   it in a variable.
#
# What remains is the asymmetric families a standards-compliant IdP actually
# advertises. RS256 is the OIDC Core mandatory-to-implement algorithm and stays
# the default, so a deployment that sets nothing verifies exactly what it
# verified before.
ALLOWED_ALGORITHMS: frozenset[str] = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES384",
        "ES512",
        "EdDSA",
    }
)

DEFAULT_ALGORITHMS: tuple[str, ...] = ("RS256",)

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


class AuthenticationError(Exception):
    """Bearer credentials are missing, malformed, or failed verification."""


class TokenVerifier(Protocol):
    """What the API layer requires of an auth backend."""

    def verify(self, token: str, sources: Sequence[ApiSource]) -> Identity: ...


class OidcSettings(BaseModel):
    """Where and how the OIDC JWTs of one source are verified."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    jwks_url: str = Field(min_length=1)
    algorithms: tuple[str, ...] = DEFAULT_ALGORITHMS

    @field_validator("algorithms")
    @classmethod
    def _allowed_algorithms(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Hold the accepted algorithms to :data:`ALLOWED_ALGORITHMS`.

        Configurable, but from a fixed set rather than from whatever the IdP
        advertises. Reading the algorithm list out of an issuer's discovery
        document would let the party being verified decide how it is verified,
        which inverts the trust relationship the check exists to establish; and
        an unconstrained variable would let a deployment write ``HS256`` beside
        a JWKS URL and turn a public key into a signing secret.

        An empty list is refused rather than read as "no restriction": PyJWT
        treats an empty ``algorithms`` as an error anyway, and a verifier whose
        accepted set is silently empty is the shape a fail-open bug takes.
        """
        if not value:
            raise ValueError("at least one signing algorithm is required")
        rejected = sorted(set(value) - ALLOWED_ALGORITHMS)
        if rejected:
            allowed = ", ".join(sorted(ALLOWED_ALGORITHMS))
            raise ValueError(
                f"unsupported signing algorithm(s): {', '.join(rejected)}."
                f" Allowed: {allowed}. Symmetric (HS*) and unsigned ('none')"
                " algorithms are refused: JWKS keys are public, so accepting"
                " one would let a public key be used as a signing secret."
            )
        return value

    @field_validator("jwks_url")
    @classmethod
    def _https_jwks(cls, value: str) -> str:
        """Refuse a JWKS URL that is not HTTPS.

        The signing keys fetched from here are the whole basis on which a token
        is trusted, so plaintext transport makes token verification forgeable by
        anyone on the path: substitute the key set, sign your own token, become
        any principal. Refused rather than warned about, and with no loopback
        exemption — this is deploy-time configuration, and a local identity
        provider that speaks HTTP is a test fixture, which reaches
        :class:`OidcJwtVerifier` by constructing it directly rather than through
        the environment.
        """
        if not value.lower().startswith("https://"):
            raise ValueError("jwks_url must be an https:// URL")
        return value


def _clean_sub(sub: str) -> str:
    """Return the ``sub`` claim, or reject one that cannot key a principal safely.

    ``require: ["sub"]`` only proves the claim is present, so PyJWT accepts an
    empty or whitespace ``sub``. With the issuer it is the sole key of a
    principal, with no RBAC above it, so two callers issued a blank ``sub``
    would collapse into one owner. A line break or a control character is
    rejected for a second reason: the ``sub`` reaches the log line that
    records a new principal, and a line break would forge a second record
    there (CWE-117). :func:`~katra.sources.plain_name` is the rule,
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

    def __init__(self, client: jwt.PyJWKClient, *, cooldown_seconds: float) -> None:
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
        """
        keys = [
            key
            for key in self._client.get_jwk_set(refresh=refresh).keys
            if key.public_key_use in ("sig", None)
        ]
        if kid is None:
            return keys[0] if len(keys) == 1 else None
        return next((key for key in keys if key.key_id == kid), None)


class OidcJwtVerifier:
    """Validates an OIDC JWT (signature via JWKS, issuer, audience, expiry)."""

    def __init__(
        self, settings: OidcSettings, jwks_client: SigningKeyClient | None = None
    ) -> None:
        self._settings = settings
        self._jwks_client = jwks_client or _CooldownSigningKeyClient(
            jwt.PyJWKClient(settings.jwks_url, timeout=JWKS_TIMEOUT_SECONDS),
            cooldown_seconds=JWKS_REFRESH_COOLDOWN_SECONDS,
        )

    def verify(self, token: str) -> Identity:
        """Return the token's issuer and ``sub``, or raise :class:`AuthenticationError`.

        The issuer is the ``iss`` claim, which ``jwt.decode`` already held
        equal to the configured issuer.
        """
        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                # The PyJWK itself, not its bare key. PyJWT then binds the
                # algorithm to the key it came with, and a token naming an
                # algorithm of another family -- RS256 against the EC key whose
                # `kid` it quotes -- is an InvalidAlgorithmError, which is a
                # PyJWTError. Handed the bare key instead, the same token
                # reaches a `prepare_key` that raises TypeError, which is not.
                signing_key,
                algorithms=list(self._settings.algorithms),
                issuer=self._settings.issuer,
                audience=self._settings.audience,
                options={"require": ["exp", "iss", "aud", "sub"]},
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
            logger.info("rejected bearer token: %r", str(exc))
            raise AuthenticationError("invalid or expired credentials") from exc
        return Identity(issuer=claims["iss"], sub=_clean_sub(claims["sub"]))


class SourceVerifier:
    """Verify a token against the OIDC source of its issuer (ADR 0146).

    One :class:`OidcJwtVerifier` serves each source, and the verifier keeps it
    while the source keeps its issuer, audience and JWKS URL, so its key cache
    lives across requests.
    """

    def __init__(self) -> None:
        self._verifiers: dict[OidcSettings, OidcJwtVerifier] = {}

    def verify(self, token: str, sources: Sequence[ApiSource]) -> Identity:
        """The issuer and ``sub`` of ``token``, checked against the one source
        of ``sources`` that its unverified ``iss`` names."""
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
            issuer=source.issuer, audience=source.audience, jwks_url=source.jwks_url
        )
        if settings not in self._verifiers:
            self._verifiers[settings] = OidcJwtVerifier(settings)
        return self._verifiers[settings].verify(token)
