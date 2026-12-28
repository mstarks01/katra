"""Each request to an Identity Source (ADR 0140).

The discovery document, the JWKS, the token endpoint and the pushed
authorization request endpoint of each source, and the JWKS fetch of the
``/v1`` verifier, all go through :meth:`SourceTransport.handle_request`:
**the one function that makes a request to a source.** Each ``httpx`` client
of a source, also the Authlib client of the web app, carries that transport
(:meth:`SourceRequests.client`).

The transport resolves the host itself, refuses each address that is
link-local (``169.254.0.0/16``, ``fe80::/10``) or a cloud metadata address,
and connects to the address that it checked, with the host name kept for the
``Host`` header and the TLS check. So a name that resolves to a metadata
address only after the save also fails. A private address stays allowed,
because a company provider often has one. The transport follows no redirect:
a redirect answer fails the request. It accepts only ``https``.

The network below the transport keeps no connection after a request: the
pinned request names the address, so a kept connection to that address could
serve another host name with no check of its certificate. The transport asks
for an answer with no content encoding, refuses an encoded answer, and stops
the read of a body at :data:`MAX_ANSWER_BYTES` or :data:`MAX_ANSWER_SECONDS`.
"""

from __future__ import annotations

import ipaddress
import socket
import time
from collections.abc import Callable
from typing import Any

import httpx

#: How long one request to a source may take.
SOURCE_TIMEOUT_SECONDS = 5.0
#: The most bytes of one answer of a source that the service reads.
MAX_ANSWER_BYTES = 1024 * 1024
#: How long one answer may take in total, from the start of the request to
#: the end of its body. The timeout of each read does not stop a source that
#: sends one byte at a time.
MAX_ANSWER_SECONDS = 2 * SOURCE_TIMEOUT_SECONDS

#: The cloud metadata addresses outside the link-local ranges: the AWS IPv6
#: metadata service, the Google Cloud IPv6 metadata service, the Alibaba
#: Cloud metadata service, the Azure wire server and the Oracle Cloud legacy
#: metadata service. The IPv4 metadata address of each cloud,
#: ``169.254.169.254``, is link-local. A resolver gives each address as free
#: text, so no type of this service holds them.
METADATA_ADDRESSES: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address] = (
    frozenset(
        ipaddress.ip_address(text)
        for text in (
            "fd00:ec2::254",
            "fd20:ce::254",
            "100.100.100.200",
            "168.63.129.16",
            "192.0.0.192",
        )
    )
)
#: The NAT64 prefix of RFC 6052: the low 32 bits of an address in it are an
#: IPv4 address.
NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")
#: The local-use NAT64 prefix of RFC 8215. Its IPv4 address can sit at
#: several places, so the check refuses each address in it.
NAT64_LOCAL_PREFIX = ipaddress.ip_network("64:ff9b:1::/48")

#: Gives the addresses of a host and a port.
Resolver = Callable[[str, int], list[str]]
#: Gives the network below the check, with the connection limits it must keep.
Network = Callable[[httpx.Limits], httpx.BaseTransport]
#: The connection limits of the network: no kept connection, because the
#: pinned request names the address, so a kept connection to that address
#: could serve another host name with no check of its certificate.
NETWORK_LIMITS = httpx.Limits(max_keepalive_connections=0)


class SourceRefused(Exception):
    """A request to a source that the service refuses, or that failed: a
    forbidden address, a redirect, a name with no address, a plain ``http``
    URL, a connection error or an answer that is not what the caller needs."""


def _resolve(host: str, port: int) -> list[str]:
    """The addresses of ``host`` from the operating system's resolver."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(entry[4][0]) for entry in found]


def _network(limits: httpx.Limits) -> httpx.BaseTransport:
    """The network of the operating system, with ``limits``."""
    return httpx.HTTPTransport(limits=limits)


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address that an IPv4-mapped, a 6to4 or a NAT64 address holds,
    or ``None``."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in NAT64_PREFIX:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def forbidden(address: str) -> bool:
    """Whether a connection to ``address`` is refused: a link-local or a cloud
    metadata address, also inside an IPv4-mapped, a 6to4 or a NAT64 IPv6
    address, and each address of :data:`NAT64_LOCAL_PREFIX` (ADR 0140). The
    transport calls it for each address of a host."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in NAT64_LOCAL_PREFIX:
            return True
        ip = _embedded_ipv4(ip) or ip
    return ip.is_link_local or ip in METADATA_ADDRESSES


class SourceTransport(httpx.BaseTransport):
    """The transport of each client of a source."""

    def __init__(self, inner: httpx.BaseTransport, lookup: Resolver) -> None:
        self._inner = inner
        self._lookup = lookup

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """**The one function that makes a request to a source.** It checks
        each address of the host before any connection, connects to the
        checked address, refuses a redirect or an encoded answer, and reads
        at most :data:`MAX_ANSWER_BYTES` of the body or
        :data:`MAX_ANSWER_SECONDS` from the start of the request.

        The deadline counts the time of the headers, but it does not stop
        their read: the network below applies only the timeout of one read
        (:data:`SOURCE_TIMEOUT_SECONDS`) to each read of the headers. The
        check of the deadline runs after each chunk of the body, so one more
        read of up to :data:`SOURCE_TIMEOUT_SECONDS` can pass it."""
        url = request.url
        if url.scheme != "https":
            raise SourceRefused("a source URL must be https")
        try:
            addresses = self._lookup(url.host, url.port or 443)
        except OSError as exc:
            raise SourceRefused(f"the host {url.host!r} does not resolve") from exc
        if not addresses:
            raise SourceRefused(f"the host {url.host!r} has no address")
        if any(forbidden(address) for address in addresses):
            raise SourceRefused(
                f"the host {url.host!r} resolves to a link-local or metadata address"
            )
        headers = request.headers.copy()
        headers["Accept-Encoding"] = "identity"
        pinned = httpx.Request(
            request.method,
            url.copy_with(host=addresses[0]),
            headers=headers,
            content=request.content,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        deadline = time.monotonic() + MAX_ANSWER_SECONDS
        try:
            answer = self._inner.handle_request(pinned)
            try:
                body = _bounded_body(answer, url.host, deadline)
            finally:
                answer.close()
        except httpx.HTTPError as exc:
            raise SourceRefused(f"the request to {url.host!r} failed") from exc
        return httpx.Response(
            answer.status_code,
            headers=answer.headers,
            stream=httpx.ByteStream(body),
            extensions=answer.extensions,
        )


def _bounded_body(answer: httpx.Response, host: str, deadline: float) -> bytes:
    """The body of ``answer``, read in chunks up to :data:`MAX_ANSWER_BYTES`
    and up to the :func:`time.monotonic` value ``deadline``, or
    :class:`SourceRefused` for a redirect, an encoded answer, a larger body
    or a slower one. The check runs after each chunk, so one more read can
    pass the deadline."""
    if answer.is_redirect:
        raise SourceRefused(f"the source at {host!r} answered with a redirect")
    if answer.headers.get("content-encoding", "identity").lower() != "identity":
        raise SourceRefused(f"the source at {host!r} sent an encoded answer")
    stream = answer.stream
    if not isinstance(stream, httpx.SyncByteStream):
        raise SourceRefused(f"the source at {host!r} sent no readable answer")
    body = bytearray()
    for chunk in stream:
        body += chunk
        if len(body) > MAX_ANSWER_BYTES:
            raise SourceRefused("the answer of the source is too large")
        if time.monotonic() > deadline:
            raise SourceRefused(f"the answer of the source at {host!r} is too slow")
    return bytes(body)


class SourceRequests:
    """The clients of the sources, over one :class:`SourceTransport`. A test
    gives the network below the check and the resolver."""

    def __init__(
        self, network: Network = _network, resolve: Resolver = _resolve
    ) -> None:
        self.transport = SourceTransport(network(NETWORK_LIMITS), resolve)

    def client_options(self) -> dict[str, Any]:
        """The options of each ``httpx`` client of a source: the transport,
        no proxy from the environment, no redirect and the timeout."""
        return {
            "transport": self.transport,
            "trust_env": False,
            "follow_redirects": False,
            "timeout": SOURCE_TIMEOUT_SECONDS,
        }

    def client(self) -> httpx.Client:
        return httpx.Client(**self.client_options())

    def get_json(self, url: str, *, timeout: float) -> dict[str, Any]:
        """The JSON object at ``url``, or :class:`SourceRefused`."""
        with self.client() as client:
            try:
                answer = client.get(
                    url, headers={"Accept": "application/json"}, timeout=timeout
                )
            except httpx.HTTPError as exc:
                raise SourceRefused(f"the request to {url!r} failed") from exc
        return json_object(answer)


def json_object(answer: httpx.Response) -> dict[str, Any]:
    """The JSON object of a ``2xx`` answer of a source, or
    :class:`SourceRefused`. The transport bounds the size of the answer, not
    its depth: a deeply nested body raises ``RecursionError`` in the
    parser, which is a refusal too."""
    if not answer.is_success:
        raise SourceRefused(f"the source answered {answer.status_code}")
    try:
        found = answer.json()
    except (ValueError, RecursionError) as exc:
        raise SourceRefused("the answer of the source is not JSON") from exc
    if not isinstance(found, dict):
        raise SourceRefused("the answer of the source is not a JSON object")
    return found
