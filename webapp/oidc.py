"""The OIDC protocol steps of the web app (ADR 0140).

Authlib's low-level ``httpx`` client runs the protocol steps: the
authorization URL with ``state``, ``nonce`` and a PKCE ``S256`` challenge,
the pushed authorization request, and the code exchange with
``client_secret_basic`` or ``client_secret_post``. Each request goes through
the one request function of the sources
(:class:`~katra.source_requests.SourceTransport`).

Katra checks the tokens. :func:`~katra.auth.verified_claims`, the reader of
the ``/v1`` verifier, holds the algorithm allow list and the key rules. This
module adds the ``nonce``, ``azp`` and exact ``issuer`` checks of an ID Token,
the RFC 9207 ``iss`` check of the callback, the ``auth_time`` check of a
recent login, and the ``events``, ``nonce`` and ``typ`` checks of a logout
token.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args
from urllib.parse import parse_qsl, urlsplit

import httpx
import jwt

# Authlib ships no type information.
from authlib.integrations.httpx_client import OAuth2Client
from authlib.integrations.httpx_client.oauth2_client import OAuthError
from pydantic import BaseModel, ConfigDict

from katra.account_model import TokenAuthMethod
from katra.auth import (
    AuthenticationError,
    SigningKeyClient,
    clean_sub,
    signing_keys,
    typed_as,
    verified_claims,
)
from katra.source_requests import (
    SOURCE_TIMEOUT_SECONDS,
    SourceRefused,
    SourceRequests,
    json_object,
)

logger = logging.getLogger(__name__)

#: The scopes of each login.
SCOPE = "openid profile email"
#: The path of the callback of each OIDC source: the redirect URI is the
#: Public Origin and this path.
CALLBACK_PATH = "/login/callback"
#: How much earlier than its login record the ``auth_time`` of a recent
#: login may be (ADR 0140).
AUTH_TIME_SKEW = timedelta(seconds=60)
#: The ``events`` member of a back-channel logout token.
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
#: The ``typ`` values of a logout token that the endpoint accepts; it also
#: accepts a token with no ``typ`` (ADR 0139).
LogoutType = Literal["logout+jwt", "application/logout+jwt"]
LOGOUT_TYPES: frozenset[LogoutType] = frozenset(get_args(LogoutType))


class SourceCheckFailed(Exception):
    """A check of a source failed. The message names the check for the
    administrator and holds no secret."""


class LoginFailed(Exception):
    """A step of an OIDC login failed. The message goes to the log only; the
    person sees the plain refusal page."""


class Endpoints(BaseModel):
    """The endpoints of a discovery document that a login reads, as the
    source row keeps them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    authorization: str
    token: str
    end_session: str | None
    par: str | None
    #: The UserInfo endpoint, which each login reads where it is stated.
    userinfo: str | None
    #: Whether the provider sends the RFC 9207 ``iss`` parameter.
    iss_parameter: bool


@dataclass(frozen=True)
class Discovered:
    """What the discovery check of a source found. ``method`` is the client
    authentication of :func:`client_method`, or ``None`` where the provider
    states no method that Katra supports."""

    endpoints: Endpoints
    jwks_url: str
    method: TokenAuthMethod | None


@dataclass(frozen=True)
class Client:
    """The client of Katra at one source. ``secret`` is plain text in
    memory, for one request."""

    client_id: str
    secret: str = ""
    method: TokenAuthMethod = "client_secret_basic"


def _https(document: Mapping[str, Any], name: str) -> str:
    value = document.get(name)
    if not isinstance(value, str) or not value.lower().startswith("https://"):
        raise SourceCheckFailed(f"The discovery document names no https {name}.")
    return value


def _signing_key_held(jwks: Mapping[str, Any]) -> bool:
    """Whether ``jwks`` holds a key that can sign an ID Token with RS256, the
    one algorithm of the verifier."""
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return False
    return any(
        isinstance(key, dict)
        and key.get("kty") == "RSA"
        and key.get("use") in ("sig", None)
        and key.get("alg") in ("RS256", None)
        for key in keys
    )


#: The client authentication of a provider that states no list: the default
#: of OpenID Connect Discovery 1.0.
DEFAULT_CLIENT_METHOD: TokenAuthMethod = "client_secret_basic"


def client_method(stated: object) -> TokenAuthMethod | None:
    """The client authentication that Katra uses at a provider whose
    discovery document states ``stated`` as
    ``token_endpoint_auth_methods_supported`` (ADR 0168).

    It is the first method of :data:`~katra.account_model.TokenAuthMethod`
    that the provider states, or :data:`DEFAULT_CLIENT_METHOD` where the
    provider states no list. ``None`` means that the provider states no
    method that Katra supports."""
    if stated is None:
        return DEFAULT_CLIENT_METHOD
    if not isinstance(stated, list):
        return None
    return next(
        (method for method in get_args(TokenAuthMethod) if method in stated), None
    )


def discover(requests: SourceRequests, issuer: str) -> Discovered:
    """Load the discovery document of ``issuer`` and check it: the exact
    issuer, PKCE with ``S256`` and the signing keys (ADR 0144). It raises
    :class:`SourceCheckFailed`."""
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        document = requests.get_json(url, timeout=SOURCE_TIMEOUT_SECONDS)
    except SourceRefused as exc:
        raise SourceCheckFailed(
            f"The discovery document of {issuer} did not load: {exc}."
        ) from None
    if document.get("issuer") != issuer:
        raise SourceCheckFailed(
            "The discovery document names another issuer. Give the issuer"
            " exactly as the provider states it."
        )
    methods = document.get("code_challenge_methods_supported")
    if not isinstance(methods, list) or "S256" not in methods:
        raise SourceCheckFailed("The provider does not state PKCE with S256.")
    algorithms = document.get("id_token_signing_alg_values_supported", ["RS256"])
    if not isinstance(algorithms, list) or "RS256" not in algorithms:
        raise SourceCheckFailed("The provider does not sign ID Tokens with RS256.")
    jwks_url = _https(document, "jwks_uri")
    try:
        jwks = requests.get_json(jwks_url, timeout=SOURCE_TIMEOUT_SECONDS)
    except SourceRefused as exc:
        raise SourceCheckFailed(f"The signing keys did not load: {exc}.") from None
    if not _signing_key_held(jwks):
        raise SourceCheckFailed("The signing keys hold no RS256 signing key.")
    par = document.get("pushed_authorization_request_endpoint")
    end_session = document.get("end_session_endpoint")
    userinfo = document.get("userinfo_endpoint")
    endpoints = Endpoints(
        authorization=_https(document, "authorization_endpoint"),
        token=_https(document, "token_endpoint"),
        end_session=_https(document, "end_session_endpoint") if end_session else None,
        par=_https(document, "pushed_authorization_request_endpoint") if par else None,
        userinfo=_https(document, "userinfo_endpoint") if userinfo else None,
        iss_parameter=document.get("authorization_response_iss_parameter_supported")
        is True,
    )
    return Discovered(
        endpoints=endpoints,
        jwks_url=jwks_url,
        method=client_method(document.get("token_endpoint_auth_methods_supported")),
    )


def _oauth(requests: SourceRequests, client: Client, redirect_uri: str) -> OAuth2Client:
    """Authlib's low-level client of ``client``, over the request function
    of the sources."""
    return OAuth2Client(
        client_id=client.client_id,
        client_secret=client.secret,
        token_endpoint_auth_method=client.method,
        scope=SCOPE,
        redirect_uri=redirect_uri,
        code_challenge_method="S256",
        **requests.client_options(),
    )


@dataclass(frozen=True)
class Start:
    """The start of a login at a source: the URL of the provider and the
    values that the login record keeps."""

    url: str
    state: str
    nonce: str
    verifier: str


def start(
    requests: SourceRequests,
    endpoints: Endpoints,
    client: Client,
    redirect_uri: str,
    *,
    fresh: bool = False,
) -> Start:
    """The authorization URL of a login with a new ``state``, ``nonce`` and
    PKCE verifier. A ``fresh`` login, the recent login of ADR 0139, sends
    ``prompt=login`` and ``max_age=0``."""
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    extra = {"prompt": "login", "max_age": "0"} if fresh else {}
    with _oauth(requests, client, redirect_uri) as oauth:
        url, _ = oauth.create_authorization_url(
            endpoints.authorization,
            state=state,
            code_verifier=verifier,
            nonce=nonce,
            **extra,
        )
    return Start(url=url, state=state, nonce=nonce, verifier=verifier)


def push_authorization(
    requests: SourceRequests, endpoints: Endpoints, client: Client, redirect_uri: str
) -> None:
    """Send one pushed authorization request (RFC 9126), which checks the
    client ID, the client secret and the redirect URI together (ADR 0144).
    It raises :class:`SourceCheckFailed`."""
    if endpoints.par is None:
        return
    begun = start(requests, endpoints, client, redirect_uri)
    params = dict(parse_qsl(urlsplit(begun.url).query))
    with _oauth(requests, client, redirect_uri) as oauth:
        try:
            answer = oauth.request(
                "POST",
                endpoints.par,
                data=params,
                auth=oauth.client_auth(client.method),
                withhold_token=True,
            )
        except (SourceRefused, httpx.HTTPError) as exc:
            raise SourceCheckFailed(
                f"The pushed authorization request failed: {exc}."
            ) from None
    if answer.status_code != 201 or "request_uri" not in _answer_json(answer):
        raise SourceCheckFailed(
            "The provider refused the pushed authorization request. Check the"
            " client ID, the client secret and the redirect URI."
        )


def _answer_json(answer: httpx.Response) -> dict[str, Any]:
    try:
        return json_object(answer)
    except SourceRefused:
        return {}


@dataclass(frozen=True)
class Tokens:
    """What the token endpoint gives for a code: the ID Token, and the access
    token where the answer holds one."""

    id_token: str
    access_token: str | None


def exchange(
    requests: SourceRequests,
    endpoints: Endpoints,
    client: Client,
    redirect_uri: str,
    *,
    code: str,
    verifier: str,
) -> Tokens:
    """The tokens that the token endpoint gives for ``code``, or
    :class:`LoginFailed`."""
    with _oauth(requests, client, redirect_uri) as oauth:
        try:
            token = oauth.fetch_token(
                endpoints.token,
                grant_type="authorization_code",
                code=code,
                code_verifier=verifier,
            )
        except (
            SourceRefused,
            OAuthError,
            httpx.HTTPError,
            ValueError,
            RecursionError,
        ) as exc:
            raise LoginFailed(f"the code exchange failed: {exc!r}") from None
    id_token = token.get("id_token")
    if not isinstance(id_token, str):
        raise LoginFailed("the token answer holds no ID Token")
    access_token = token.get("access_token")
    return Tokens(
        id_token=id_token,
        access_token=access_token if isinstance(access_token, str) else None,
    )


def userinfo(
    requests: SourceRequests, endpoints: Endpoints, tokens: Tokens
) -> dict[str, Any] | None:
    """The claims of the UserInfo answer, through the transport of the
    sources, or ``None`` where the source states no UserInfo endpoint. A
    request that fails, an answer that is not a JSON object and a token
    answer with no access token raise :class:`LoginFailed`."""
    if endpoints.userinfo is None:
        return None
    if tokens.access_token is None:
        raise LoginFailed("the token answer holds no access token for UserInfo")
    with requests.client() as client:
        try:
            answer = client.get(
                endpoints.userinfo,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {tokens.access_token}",
                },
            )
            return json_object(answer)
        except (SourceRefused, httpx.HTTPError) as exc:
            raise LoginFailed(f"the UserInfo request failed: {exc!r}") from None


class SourceKeys:
    """The key client of each JWKS URL, kept across requests so that its
    cache and its refresh cooldown last."""

    def __init__(self, requests: SourceRequests) -> None:
        self._requests = requests
        self._clients: dict[str, SigningKeyClient] = {}

    def of(self, jwks_url: str) -> SigningKeyClient:
        if jwks_url not in self._clients:
            self._clients[jwks_url] = signing_keys(jwks_url, self._requests)
        return self._clients[jwks_url]


class LogoutTokenIds:
    """The ``jti`` of each back-channel logout token that the service
    accepted, kept until the token's ``exp``, so that the service refuses a
    second use of a token (OpenID Connect Back-Channel Logout 1.0, section
    2.6). The process keeps them: the first release runs one instance
    (ADR 0154)."""

    def __init__(self) -> None:
        self._held: dict[tuple[str, str], float] = {}

    def first_use(self, claims: Mapping[str, Any]) -> bool:
        """Return whether no kept token has the ``iss`` and the ``jti`` of the
        checked logout token ``claims``, and keep them until the ``exp``. It
        drops each expired entry first. The verifier holds the ``jti`` to
        text (:func:`~katra.auth.verified_claims`)."""
        now = time.time()
        self._held = {key: exp for key, exp in self._held.items() if exp > now}
        key = (claims["iss"], claims["jti"])
        if key in self._held:
            return False
        self._held[key] = float(claims["exp"])
        return True


def same_text(sent: str, held: str) -> bool:
    """Whether ``sent`` is ``held``, in constant time. The compare reads the
    UTF-8 bytes, and keeps a lone surrogate, which JSON can hold, so each
    text is a value and none raises."""
    return secrets.compare_digest(
        sent.encode(errors="surrogatepass"), held.encode(errors="surrogatepass")
    )


def check_iss(endpoints: Endpoints, issuer: str, sent: str | None) -> None:
    """The RFC 9207 check of the callback: an ``iss`` parameter must name the
    issuer exactly, and a provider that states the parameter must send it."""
    if sent is None and not endpoints.iss_parameter:
        return
    if sent is None or not same_text(sent, issuer):
        raise LoginFailed("the iss parameter of the callback is not the issuer")


def id_token_claims(
    keys: SigningKeyClient,
    id_token: str,
    *,
    issuer: str,
    client_id: str,
    nonce: str,
    fresh_since: datetime | None = None,
) -> dict[str, Any]:
    """The claims of an ID Token, checked: the verifier's rules, then the
    ``nonce``, the ``azp`` and the ``sub``. A recent login (``fresh_since``,
    the time of its login record) also needs an ``auth_time`` no more than
    :data:`AUTH_TIME_SKEW` earlier (ADR 0140). It raises
    :class:`LoginFailed`."""
    try:
        claims = verified_claims(
            keys,
            id_token,
            issuer=issuer,
            audience=client_id,
            require=("exp", "iat", "iss", "aud", "sub", "nonce"),
        )
        claims["sub"] = clean_sub(str(claims["sub"]))
    except AuthenticationError as exc:
        raise LoginFailed(f"the ID Token was refused: {exc}") from None
    if not same_text(str(claims["nonce"]), nonce):
        raise LoginFailed("the nonce of the ID Token is not the login's")
    audience = claims["aud"]
    several = isinstance(audience, list) and len(audience) > 1
    if (several or "azp" in claims) and claims.get("azp") != client_id:
        raise LoginFailed("the azp of the ID Token is not the client")
    if fresh_since is not None:
        given = auth_time(claims)
        if given is None:
            raise LoginFailed("a recent login needs an auth_time")
        if given < fresh_since - AUTH_TIME_SKEW:
            raise LoginFailed("the auth_time is older than the login record")
    return claims


def auth_time(claims: Mapping[str, Any]) -> datetime | None:
    """The ``auth_time`` of checked ID Token claims, or ``None`` where it is
    absent or not a time: a number of seconds that is not a boolean. The
    check of a recent login and the session of a login read it."""
    value = claims.get("auth_time")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def logout_claims(
    keys: SigningKeyClient, token: str, *, issuer: str, client_id: str
) -> dict[str, Any]:
    """The claims of a back-channel logout token, checked: a ``typ`` that is
    absent or ``logout+jwt``, the verifier's rules, the logout event, no
    ``nonce``, and a ``sid`` or a ``sub`` (ADR 0139). It raises
    :class:`LoginFailed`."""
    try:
        typed = typed_as(token, LOGOUT_TYPES)
    except jwt.PyJWTError:
        raise LoginFailed("the logout token is not a JWT") from None
    if not typed:
        raise LoginFailed("the logout token has a wrong typ")
    try:
        claims = verified_claims(
            keys,
            token,
            issuer=issuer,
            audience=client_id,
            require=("iat", "iss", "aud", "exp", "jti"),
        )
    except AuthenticationError as exc:
        raise LoginFailed(f"the logout token was refused: {exc}") from None
    events = claims.get("events")
    if not isinstance(events, dict) or LOGOUT_EVENT not in events:
        raise LoginFailed("the logout token holds no logout event")
    if "nonce" in claims:
        raise LoginFailed("a logout token holds no nonce")
    if not isinstance(claims.get("sid"), str) and not isinstance(
        claims.get("sub"), str
    ):
        raise LoginFailed("the logout token names no sid and no sub")
    return claims


def endpoints_of(text: str) -> Endpoints:
    """The endpoints that a source row keeps as JSON."""
    return Endpoints.model_validate(json.loads(text))
