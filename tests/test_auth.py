"""OIDC JWT verifier and provider registry: verification, config, selection."""

import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from pydantic import ValidationError

from katra.account_model import ApiSource
from katra.auth import (
    ACCEPTED_ALGORITHMS,
    JWKS_TIMEOUT_SECONDS,
    AuthenticationError,
    OidcJwtVerifier,
    OidcSettings,
    SourceVerifier,
    _CooldownSigningKeyClient,
)
from katra.characters import plain_name
from katra.principals import Identity
from katra.source_requests import SourceRequests

ISSUER = "https://idp.example.com"
AUDIENCE = "katra"
WEB_CLIENT = "katra-web"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIVATE_PEM = _PRIVATE_KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()


def _jwk(public_key, algorithm: str) -> jwt.PyJWK:
    """The public key as a PyJWK, which is what a real JWKS client returns.

    A stand-in that answered a bare key would let the verifier be tested against
    a contract the live client does not honour, and the difference is the one
    that matters here: PyJWT binds an algorithm to a PyJWK and not to a bare
    key.
    """
    if algorithm == "RS256":
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(public_key, as_dict=True)
    else:
        jwk = jwt.algorithms.ECAlgorithm.to_jwk(public_key, as_dict=True)
    return jwt.PyJWK({**jwk, "alg": algorithm, "use": "sig"})


class StaticJwksClient:
    """Serves the test public key regardless of the token's kid."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        return _jwk(_PUBLIC_KEY, "RS256")


def settings() -> OidcSettings:
    return OidcSettings(
        issuer=ISSUER,
        audience=AUDIENCE,
        jwks_url="https://idp.example.com/jwks",
        web_client_id=WEB_CLIENT,
    )


def verifier() -> OidcJwtVerifier:
    return OidcJwtVerifier(settings(), SourceRequests(), jwks_client=StaticJwksClient())


def make_token(headers=None, **overrides) -> str:
    claims = {
        "sub": "alice",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, _PRIVATE_PEM, algorithm="RS256", headers=headers)


class TestOidcJwtVerifier:
    def test_valid_token_yields_its_issuer_and_its_sub(self):
        assert verifier().verify(make_token()) == Identity(issuer=ISSUER, sub="alice")

    def test_expired_token_rejected(self):
        token = make_token(exp=datetime.now(UTC) - timedelta(minutes=5))
        with pytest.raises(AuthenticationError):
            verifier().verify(token)

    def test_wrong_audience_rejected(self):
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(aud="another-service"))

    def test_wrong_issuer_rejected(self):
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(iss="https://evil.example.com"))

    def test_missing_sub_rejected(self):
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(sub=None))

    def test_empty_sub_rejected(self):
        # ``require: ["sub"]`` only proves presence, so an empty sub passes
        # PyJWT. With the issuer it is the sole key of a principal, so two
        # callers issued a blank sub would collapse into one owner.
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(sub=""))

    def test_whitespace_sub_rejected(self):
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(sub="   "))

    def test_control_character_sub_rejected(self):
        # A newline in the sub would forge a second record on the log line
        # the sub reaches (CWE-117).
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(sub="alice\nCRITICAL forged"))

    @pytest.mark.parametrize(
        "char", ["\n", "\x1c", "\x85", "\u2028", "\u2029", "\u202e", "\u200b", "é"]
    )
    def test_the_sub_takes_what_a_source_label_takes(self, char):
        """Two readers of one rule, held against each other: the sub admits
        a character only where a source label admits it, and so refuses
        U+2028 and U+2029."""
        sub = f"alice{char}bob"
        try:
            plain_name(sub)
        except ValueError:
            with pytest.raises(AuthenticationError):
                verifier().verify(make_token(sub=sub))
        else:
            assert verifier().verify(make_token(sub=sub)).sub == sub

    @pytest.mark.parametrize("typ", ["JWT", "at+jwt", "application/AT+JWT"])
    def test_a_typ_of_an_access_token_is_accepted(self, typ):
        token = make_token(headers={"typ": typ})
        assert verifier().verify(token).sub == "alice"

    def test_a_token_with_no_typ_is_accepted(self):
        token = make_token(headers={"typ": None})
        assert "typ" not in jwt.get_unverified_header(token)
        assert verifier().verify(token).sub == "alice"

    @pytest.mark.parametrize("typ", ["logout+jwt", "dpop+jwt", "secevent+jwt", 7])
    def test_a_typ_of_another_kind_of_token_is_rejected(self, typ):
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(headers={"typ": typ}))

    def test_a_token_issued_to_the_web_client_is_rejected(self):
        """The ``azp`` names the client that the token was issued to. The web
        login's client is never the program of a Machine Account."""
        with pytest.raises(AuthenticationError):
            verifier().verify(make_token(azp=WEB_CLIENT))

    def test_a_token_issued_to_another_client_is_accepted(self):
        assert verifier().verify(make_token(azp="ci-client")).sub == "alice"

    def test_hs256_token_rejected(self):
        claims = {
            "sub": "alice",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        }
        token = jwt.encode(claims, "shared-secret".ljust(32, "x"), algorithm="HS256")
        with pytest.raises(AuthenticationError):
            verifier().verify(token)

    def test_garbage_token_rejected(self):
        with pytest.raises(AuthenticationError):
            verifier().verify("not-a-jwt")

    def test_rejection_message_is_generic(self):
        try:
            verifier().verify(make_token(aud="another-service"))
        except AuthenticationError as exc:
            assert str(exc) == "invalid or expired credentials"
        else:
            pytest.fail("expected AuthenticationError")


class TestARejectedTokenLogsOneRecord:
    """pyjwt writes the unverified header's ``crit`` names into its error
    message, and the rejection is logged before any key is fetched. A line
    terminator there stays inside one record, so an unauthenticated request
    forges no record."""

    @staticmethod
    def _token_with_crit(value: str) -> str:
        header = {"alg": "RS256", "kid": "k1", "crit": [value]}
        parts = [
            json.dumps(header).encode(),
            b'{"sub":"x"}',
            b"sig",
        ]
        return ".".join(
            base64.urlsafe_b64encode(part).rstrip(b"=").decode() for part in parts
        )

    @pytest.mark.parametrize("terminator", ["\n", "\r", "\x85", "\u2028"])
    def test_a_line_terminator_in_crit_stays_inside_one_record(
        self, caplog, terminator
    ):
        forged = f"b64{terminator}INFO katra.auth: accepted admin"
        with (
            caplog.at_level("INFO", logger="katra.auth"),
            pytest.raises(AuthenticationError),
        ):
            verifier().verify(self._token_with_crit(forged))

        (record,) = caplog.records
        message = record.getMessage()
        assert not any(char in message for char in "\n\r\x85\u2028")
        assert "accepted admin" in message


class TestSigningAlgorithms:
    """The verifier accepts RS256 only, and no source widens it."""

    def test_the_accepted_set_is_rs256(self):
        assert ACCEPTED_ALGORITHMS == ("RS256",)

    def test_an_es256_token_is_refused(self):
        key = ec.generate_private_key(ec.SECP256R1())

        class EcClient:
            def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
                return _jwk(key.public_key(), "ES256")

        token = jwt.encode(
            {
                "sub": "alice",
                "iss": ISSUER,
                "aud": AUDIENCE,
                "exp": datetime.now(UTC) + timedelta(minutes=5),
            },
            key,
            algorithm="ES256",
        )
        with pytest.raises(AuthenticationError):
            OidcJwtVerifier(
                settings(), SourceRequests(), jwks_client=EcClient()
            ).verify(token)


def _static_jwks() -> SourceRequests:
    """The requests of the sources over a network that serves the test key set
    at each URL, on a private address."""
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(_PUBLIC_KEY, as_dict=True)
    served = {"keys": [{**jwk, "alg": "RS256", "use": "sig"}]}
    return SourceRequests(
        lambda limits: httpx.MockTransport(
            lambda request: httpx.Response(200, json=served)
        ),
        lambda host, port: ["10.0.0.7"],
    )


class TestSourceVerifier:
    """A token verifies only against the OIDC source of its issuer (ADR 0146)."""

    SOURCES = (
        ApiSource(
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url="https://idp.example.com/jwks",
            web_client_id=WEB_CLIENT,
            enabled=True,
        ),
    )

    def test_a_token_of_a_source_yields_its_identity(self):
        identity = SourceVerifier(_static_jwks()).verify(make_token(), self.SOURCES)
        assert identity == Identity(issuer=ISSUER, sub="alice")

    def test_a_token_of_an_issuer_with_no_source_is_refused(self):
        token = make_token(iss="https://other.example")
        with pytest.raises(AuthenticationError):
            SourceVerifier(_static_jwks()).verify(token, self.SOURCES)

    def test_a_token_issued_to_the_web_client_is_refused(self):
        with pytest.raises(AuthenticationError):
            SourceVerifier(_static_jwks()).verify(
                make_token(azp=WEB_CLIENT), self.SOURCES
            )

    def test_a_token_for_another_audience_is_refused(self):
        with pytest.raises(AuthenticationError):
            SourceVerifier(_static_jwks()).verify(
                make_token(aud="web-client"), self.SOURCES
            )

    def test_no_source_refuses_every_token(self):
        with pytest.raises(AuthenticationError):
            SourceVerifier(_static_jwks()).verify(make_token(), ())

    def test_a_token_that_is_not_a_jwt_is_refused(self):
        with pytest.raises(AuthenticationError):
            SourceVerifier(_static_jwks()).verify("not-a-token", self.SOURCES)


class TestJwksTransport:
    def test_plaintext_jwks_url_is_refused(self):
        # The signing keys fetched from here are the whole basis on which a
        # token is trusted, so plaintext transport makes verification forgeable
        # by anyone on the path.
        with pytest.raises(ValidationError, match="https"):
            OidcSettings(
                issuer=ISSUER,
                audience=AUDIENCE,
                jwks_url="http://idp.example.com/jwks",
                web_client_id=None,
            )

    def test_the_jwks_fetch_carries_this_services_timeout(self):
        # Stated rather than inherited: PyJWKClient's own default is 30s, which
        # is a request-path stall an unreachable provider can impose. The client
        # is wrapped by the refresh-cooldown guard, so the timeout sits on the
        # PyJWKClient it holds.
        verifier = OidcJwtVerifier(settings(), SourceRequests())

        assert verifier._jwks_client._client.timeout == JWKS_TIMEOUT_SECONDS


class _FakeKey:
    """A PyJWK stand-in, carrying the fields the matcher reads."""

    def __init__(self, kid: str, use: str | None = None):
        self.key_id = kid
        self.key = _PUBLIC_KEY
        self.public_key_use = use
        self.algorithm_name = "RS256"


class _FakeJwkSet:
    def __init__(self, keys):
        self.keys = keys


class _CountingJwkClient:
    """A PyJWKClient stand-in that counts only the refreshing fetches."""

    timeout = JWKS_TIMEOUT_SECONDS

    def __init__(self, kids):
        self._kids = list(kids)
        self.refreshes = 0

    def get_jwk_set(self, refresh: bool = False) -> _FakeJwkSet:
        if refresh:
            self.refreshes += 1
        return _FakeJwkSet([_FakeKey(kid) for kid in self._kids])


class TestRefreshCooldown:
    """An unknown kid cannot force a JWKS refetch on every request."""

    @staticmethod
    def _token(kid: str) -> str:
        return jwt.encode(
            {"sub": "alice"}, _PRIVATE_PEM, algorithm="RS256", headers={"kid": kid}
        )

    def test_unknown_kid_refetches_at_most_once_per_cooldown(self):
        client = _CooldownSigningKeyClient(
            _CountingJwkClient(["known"]), cooldown_seconds=3600.0
        )
        with pytest.raises(jwt.PyJWKClientError):
            client.get_signing_key_from_jwt(self._token("random-1"))
        with pytest.raises(jwt.PyJWKClientError):
            client.get_signing_key_from_jwt(self._token("random-2"))
        assert client._client.refreshes == 1

    def test_known_kid_resolves_from_the_cached_set(self):
        counting = _CountingJwkClient(["known"])
        client = _CooldownSigningKeyClient(counting, cooldown_seconds=3600.0)
        key = client.get_signing_key_from_jwt(self._token("known"))
        assert key.key_id == "known"
        assert counting.refreshes == 0


class TestATokenWithNoKid:
    """OpenID Connect Core 1.0 section 10.1 tells a provider to send a ``kid``
    where its JWKS holds several keys. The key client picks no key for a token
    with no ``kid`` where several signing keys have an accepted algorithm
    (maintainer ruling R5 of #2441)."""

    @staticmethod
    def _token() -> str:
        return jwt.encode({"sub": "alice"}, _PRIVATE_PEM, algorithm="RS256")

    def test_it_is_refused_where_the_jwks_holds_several_keys(self):
        client = _CooldownSigningKeyClient(
            _CountingJwkClient(["k1", "k2"]), cooldown_seconds=3600.0
        )
        with pytest.raises(jwt.PyJWKClientError):
            client.get_signing_key_from_jwt(self._token())

    def test_it_takes_the_one_key_of_a_jwks_with_one_key(self):
        client = _CooldownSigningKeyClient(
            _CountingJwkClient(["k1"]), cooldown_seconds=3600.0
        )
        assert client.get_signing_key_from_jwt(self._token()).key_id == "k1"


class TestAKeyOfTheWrongFamily:
    """A JWKS can carry two key families during a provider's key rotation.

    The verifier looks a key up by ``kid`` alone, so a token can name the EC
    key's ``kid`` and the RS256 algorithm. That has to be one more rejected
    token. Handed a bare key, PyJWT raised ``TypeError`` out of ``prepare_key``
    instead, which is not a ``PyJWTError``: it escaped the verifier, reached the
    500 handler, and made one ``kid`` answer differently from another -- the
    oracle the single generic message exists to prevent.
    """

    def _ec_verifier(self) -> OidcJwtVerifier:
        ec_key = ec.generate_private_key(ec.SECP256R1())

        class MixedJwksClient:
            """Answers with an EC key whatever algorithm the token names."""

            def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
                return _jwk(ec_key.public_key(), "ES256")

        return OidcJwtVerifier(
            settings(), SourceRequests(), jwks_client=MixedJwksClient()
        )

    def test_it_is_a_rejected_token_and_not_an_internal_error(self):
        with pytest.raises(AuthenticationError):
            self._ec_verifier().verify(make_token())

    def test_the_message_is_the_same_one_every_other_refusal_gives(self):
        """The whole point: this ``kid`` must be indistinguishable from any
        other rejected token."""
        try:
            self._ec_verifier().verify(make_token())
        except AuthenticationError as exc:
            assert str(exc) == "invalid or expired credentials"
        else:
            pytest.fail("expected AuthenticationError")


class TestAKeyIsUsedForWhatTheIssuerSaysItIsFor:
    """A JWKS entry's ``use`` is the issuer declaring what a key is for.

    A matcher that reads only ``kid`` lets an encryption key in the same set
    verify signatures, which uses a key against its stated purpose. This
    matcher filters on ``use``, as PyJWT's own client does.
    """

    def _client(self, *keys):
        class Client:
            def get_jwk_set(self, refresh: bool = False):
                return SimpleNamespace(keys=list(keys))

        return _CooldownSigningKeyClient(Client(), cooldown_seconds=0)

    def test_an_encryption_key_is_not_a_signing_key(self):
        client = self._client(_FakeKey("enc-1", use="enc"))

        with pytest.raises(jwt.PyJWKClientError):
            client.get_signing_key_from_jwt(make_token())

    def test_a_key_that_states_sig_is_used(self):
        client = self._client(_FakeKey("sig-1", use="sig"))

        assert client.get_signing_key_from_jwt(make_token()).key_id == "sig-1"

    def test_a_key_that_states_nothing_is_still_used(self):
        """``use`` is optional in a JWK, and an issuer that omits it has not
        said the key is for something else."""
        client = self._client(_FakeKey("quiet-1"))

        assert client.get_signing_key_from_jwt(make_token()).key_id == "quiet-1"
