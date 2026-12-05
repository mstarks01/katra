"""Each request to an Identity Source goes through one transport, which
refuses a link-local or cloud metadata address and follows no redirect
(ADR 0140)."""

from __future__ import annotations

import time

import httpx
import pytest

from katra import source_requests
from katra.source_requests import MAX_ANSWER_BYTES, SourceRefused, SourceRequests


class Recorder:
    """The network below the check: it records each request that reaches it."""

    def __init__(self, status: int = 200, headers: dict | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self._status = status
        self._headers = headers or {}

    def transport(self, limits: httpx.Limits | None = None) -> httpx.MockTransport:
        """The network, as the factory that :class:`SourceRequests` calls
        with its limits."""

        def answer(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            return httpx.Response(
                self._status, json={"ok": True}, headers=self._headers
            )

        return httpx.MockTransport(answer)


def resolving(*addresses: str):
    def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "169.254.10.1",
        "fe80::1",
        "fd00:ec2::254",
        "100.100.100.200",
        "168.63.129.16",
        "fd20:ce::254",
        "192.0.0.192",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b::6464:64c8",
        "2002:a9fe:a9fe::1",
        "2002:a83f:8110::1",
    ],
)
def test_a_link_local_or_metadata_address_fails_with_no_connection(address):
    network = Recorder()
    requests = SourceRequests(network.transport, resolving(address))
    with pytest.raises(SourceRefused):
        requests.get_json(
            "https://idp.test/.well-known/openid-configuration", timeout=5
        )
    assert network.seen == []


@pytest.mark.parametrize("address", ["64:ff9b::a00:5", "2002:a00:5::1"])
def test_a_nat64_or_6to4_address_of_a_private_ipv4_address_works(address):
    network = Recorder()
    requests = SourceRequests(network.transport, resolving(address))
    assert requests.get_json("https://idp.test/jwks", timeout=5) == {"ok": True}


@pytest.mark.parametrize("address", ["64:ff9b:1:a9fe:a9:fe00::", "64:ff9b:1::a00:5"])
def test_each_address_of_the_local_use_nat64_prefix_fails(address):
    """The prefix ``64:ff9b:1::/48`` (RFC 8215) can hold an IPv4 address at
    several places, so the check refuses each address in it."""
    network = Recorder()
    requests = SourceRequests(network.transport, resolving(address))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert network.seen == []


def test_one_bad_address_of_several_fails_the_request():
    network = Recorder()
    requests = SourceRequests(network.transport, resolving("10.0.0.5", "169.254.1.1"))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert network.seen == []


def test_a_private_address_works_and_the_connection_uses_the_checked_address():
    network = Recorder()
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    assert requests.get_json("https://idp.test/jwks", timeout=5) == {"ok": True}
    [sent] = network.seen
    assert sent.url.host == "10.0.0.5"
    assert sent.headers["host"] == "idp.test"
    assert sent.extensions["sni_hostname"] == "idp.test"


def test_a_name_that_resolves_to_metadata_after_the_save_fails():
    """The check reads the address of each connection, so a DNS change after
    the save does not pass."""
    network = Recorder()
    answers = iter([["10.0.0.5"], ["169.254.169.254"]])
    requests = SourceRequests(network.transport, lambda host, port: next(answers))
    requests.get_json("https://idp.test/jwks", timeout=5)
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert len(network.seen) == 1


def test_a_redirect_fails_and_is_not_followed():
    network = Recorder(302, {"location": "http://169.254.169.254/latest"})
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert len(network.seen) == 1


def test_the_transport_refuses_a_redirect_for_a_client_that_follows_one():
    """The refusal is the transport's own: a client with
    ``follow_redirects=True`` gets it too."""
    network = Recorder(302, {"location": "https://idp.test/other"})
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    with (
        httpx.Client(transport=requests.transport, follow_redirects=True) as client,
        pytest.raises(SourceRefused),
    ):
        client.get("https://idp.test/jwks")
    assert len(network.seen) == 1


class _Chunks(httpx.SyncByteStream):
    """An answer body of many chunks that counts the chunks read."""

    def __init__(self, count: int, size: int) -> None:
        self.read = 0
        self._count = count
        self._size = size

    def __iter__(self):
        for _ in range(self._count):
            self.read += 1
            yield b" " * self._size


def test_an_answer_over_the_bound_fails_before_the_whole_body_is_read():
    size = 64 * 1024
    body = _Chunks(count=4 * MAX_ANSWER_BYTES // size, size=size)
    network = httpx.MockTransport(lambda request: httpx.Response(200, stream=body))
    requests = SourceRequests(lambda limits: network, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert body.read <= MAX_ANSWER_BYTES // size + 1


class _SlowChunks(httpx.SyncByteStream):
    """An answer body that sends a small chunk at each interval."""

    def __init__(self, interval: float) -> None:
        self.read = 0
        self._interval = interval

    def __iter__(self):
        for _ in range(1000):
            time.sleep(self._interval)
            self.read += 1
            yield b" "


def test_a_slow_answer_fails_at_the_deadline_of_the_read(monkeypatch):
    """Each chunk comes inside the timeout of one read, so only a deadline
    over the whole body stops a source that sends one byte at a time."""
    monkeypatch.setattr(source_requests, "MAX_ANSWER_SECONDS", 0.05)
    body = _SlowChunks(interval=0.01)
    network = httpx.MockTransport(lambda request: httpx.Response(200, stream=body))
    requests = SourceRequests(lambda limits: network, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert body.read < 100


def test_the_deadline_of_the_read_counts_the_time_of_the_headers(monkeypatch):
    """The deadline starts before the network reads the headers, so a source
    that sends its headers slowly has less time left for the body."""
    monkeypatch.setattr(source_requests, "MAX_ANSWER_SECONDS", 0.05)

    def slow_headers(request: httpx.Request) -> httpx.Response:
        time.sleep(0.2)
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    network = httpx.MockTransport(slow_headers)
    requests = SourceRequests(lambda limits: network, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused, match="too slow"):
        requests.get_json("https://idp.test/jwks", timeout=5)


def test_an_encoded_answer_fails():
    """A compressed body could grow past the bound when it is decoded."""
    network = Recorder(200, {"content-encoding": "gzip"})
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)
    assert network.seen[0].headers["accept-encoding"] == "identity"


def test_the_network_keeps_no_connection_for_another_host_name():
    """The pinned request names the address, so a kept connection to that
    address could serve another host name with no check of its certificate."""
    given: list[httpx.Limits] = []

    def network(limits: httpx.Limits) -> httpx.BaseTransport:
        given.append(limits)
        return Recorder().transport(limits)

    SourceRequests(network, resolving("10.0.0.5"))
    [limits] = given
    assert limits.max_keepalive_connections == 0


def test_the_authlib_client_of_the_web_app_is_an_httpx_client():
    """The web app gives Authlib's client the options of each client of a
    source, so the source transport carries its requests only while that
    client is an ``httpx`` client."""
    from authlib.integrations.httpx_client import OAuth2Client

    assert issubclass(OAuth2Client, httpx.Client)


def test_a_plain_http_url_fails():
    network = Recorder()
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    with pytest.raises(SourceRefused):
        requests.get_json("http://idp.test/jwks", timeout=5)
    assert network.seen == []


def test_a_name_that_does_not_resolve_fails():
    network = Recorder()
    requests = SourceRequests(network.transport, resolving())
    with pytest.raises(SourceRefused):
        requests.get_json("https://idp.test/jwks", timeout=5)


def test_a_client_of_the_transport_ignores_proxy_settings(monkeypatch):
    """A proxy from the environment would make the connection to another
    address than the checked one."""
    monkeypatch.setenv("HTTPS_PROXY", "http://169.254.169.254:3128")
    network = Recorder()
    requests = SourceRequests(network.transport, resolving("10.0.0.5"))
    with requests.client() as client:
        assert client.get("https://idp.test/jwks").status_code == 200
    assert network.seen[0].url.host == "10.0.0.5"


class TestTheV1JwksFetch:
    """The ``/v1`` verifier fetches its JWKS through the same transport, in
    place of ``PyJWKClient``'s own ``urllib`` fetch (ADR 0140)."""

    def _token_and_jwks(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        token = jwt.encode(
            {"iss": "https://idp.test", "aud": "katra-api", "sub": "ci", "exp": 2**33},
            key,
            algorithm="RS256",
            headers={"kid": "k1"},
        )
        return token, {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}

    def _sources(self):
        from katra.account_model import ApiSource

        return (
            ApiSource(
                issuer="https://idp.test",
                audience="katra-api",
                jwks_url="https://idp.test/jwks",
                web_client_id=None,
                enabled=True,
            ),
        )

    def test_a_jwks_on_a_private_address_verifies_a_token(self):
        from katra.auth import SourceVerifier

        token, jwks = self._token_and_jwks()
        seen = []

        def answer(request):
            seen.append(request)
            return httpx.Response(200, json=jwks)

        requests = SourceRequests(
            lambda limits: httpx.MockTransport(answer), resolving("10.1.2.3")
        )
        identity = SourceVerifier(requests).verify(token, self._sources())
        assert identity.sub == "ci"
        assert seen[0].url.host == "10.1.2.3"

    def test_a_jwks_url_that_reaches_metadata_fails_with_no_connection(self):
        from katra.auth import AuthenticationError, SourceVerifier

        token, _ = self._token_and_jwks()
        network = Recorder()
        requests = SourceRequests(network.transport, resolving("169.254.169.254"))
        with pytest.raises(AuthenticationError):
            SourceVerifier(requests).verify(token, self._sources())
        assert network.seen == []
