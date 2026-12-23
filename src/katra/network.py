"""The network settings of the web app and the checks that stop its start
(ADRs 0141, 0152, 0154, 0177).

The network settings are the **Public Origin**, the bind, the port, the
certificate file, the key file, the TLS termination and the trusted proxy
list. Only the process environment gives them, and a change needs a restart.

:func:`network_settings` is **the one check** of these settings. A value
that fails it raises :class:`NetworkConfigError`, which names the setting,
and the start stops. It passes only where each check below passes:

1. The origin is ``http`` or ``https``, with a host, an optional port and
   nothing else.
2. An ``http`` origin has the host ``localhost``, and an ``https`` origin has
   a DNS name as its host, because a passkey cannot belong to an IP address.
   A host whose last label is a number is an address, because a browser
   reads it as an IPv4 address.
3. An ``https`` origin with a bind that is not loopback has a certificate
   file and a key file that match, unless the TLS termination is
   ``platform``. The key file is a
   secret file, which :func:`~katra.config_files.read_secret_file` reads
   (ADR 0092).
4. The trusted proxy list holds no network of prefix length 0, such as
   ``0.0.0.0/0`` or ``::/0``.
5. The certificate names the host of the origin.
6. An ``http`` origin has no certificate file and no key file, because the
   browser then opens ``http`` and the app serves only TLS.
7. The TLS termination is ``app`` or ``platform`` in any case, and an unset
   value is ``app`` (ADR 0177). ``platform`` states that a platform in front
   of the app, such as Cloud Run, terminates TLS. It needs an ``https``
   origin and no certificate file and no key file, and the app then serves
   plain ``http`` on each bind.

The app serves TLS itself where the two files are set, with TLS 1.2 as the
minimum version.
"""

from __future__ import annotations

import ipaddress
import os
import re
import ssl
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Literal, get_args
from urllib.parse import urlsplit

from cryptography import x509

from katra.config_files import read_private, read_secret_file
from katra.errors import ConfigError
from katra.store_settings import closed_setting

PUBLIC_ORIGIN_VAR = "KATRA_PUBLIC_ORIGIN"
BIND_VAR = "KATRA_BIND"
PORT_VAR = "KATRA_PORT"
TLS_CERT_FILE_VAR = "KATRA_TLS_CERT_FILE"
TLS_KEY_FILE_VAR = "KATRA_TLS_KEY_FILE"
TLS_TERMINATION_VAR = "KATRA_TLS_TERMINATION"
TRUSTED_PROXIES_VAR = "KATRA_TRUSTED_PROXIES"

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8000

#: Where TLS ends: ``app`` keeps checks 3, 5 and 6, and ``platform`` states
#: that a platform in front of the app terminates TLS (check 7, ADR 0177).
TlsTermination = Literal["app", "platform"]
DEFAULT_TLS_TERMINATION: TlsTermination = "app"
_TERMINATIONS: dict[TlsTermination, None] = dict.fromkeys(get_args(TlsTermination))

#: The HSTS header of each response of an ``https`` origin. It never holds
#: ``preload`` (ADR 0141).
HSTS = "max-age=31536000; includeSubDomains"

#: The schemes of a Public Origin.
Scheme = Literal["http", "https"]
_DEFAULT_PORTS: dict[Scheme, int] = {"http": 80, "https": 443}

#: A DNS name: labels of letters, digits and hyphens, no hyphen at an end.
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
#: A last label that a browser reads as a number, so the host as IPv4.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")
_MAX_NAME_CHARS = 253

#: The networks of the trusted proxy list.
TrustedProxies = tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]


class NetworkConfigError(ConfigError):
    """A network setting that the start refuses. The message names the
    setting."""


def tls_files(env: Mapping[str, str]) -> tuple[str, str]:
    """The certificate file and the key file that ``env`` names, each ``""``
    where it names none. :func:`network_settings` and the Settings page read
    them."""
    return env.get(TLS_CERT_FILE_VAR, "").strip(), env.get(TLS_KEY_FILE_VAR, "").strip()


def network_variables() -> tuple[str, ...]:
    """The variables that :func:`network_settings` reads."""
    return (
        PUBLIC_ORIGIN_VAR,
        BIND_VAR,
        PORT_VAR,
        TLS_CERT_FILE_VAR,
        TLS_KEY_FILE_VAR,
        TLS_TERMINATION_VAR,
        TRUSTED_PROXIES_VAR,
    )


@dataclass(frozen=True)
class PublicOrigin:
    """The scheme, the host and the port at which people reach the web app.

    ``str()`` gives the origin as a browser sends it: the default port of the
    scheme is left out.
    """

    scheme: Scheme
    host: str
    port: int

    def __str__(self) -> str:
        if self.port == _DEFAULT_PORTS[self.scheme]:
            return f"{self.scheme}://{self.host}"
        return f"{self.scheme}://{self.host}:{self.port}"


@dataclass(frozen=True)
class NetworkSettings:
    """The network settings that passed :func:`network_settings`.

    ``tls`` is the context of the app's own TLS, or ``None`` where the app
    serves plain ``http``.
    """

    origin: PublicOrigin
    bind: str
    port: int
    proxies: TrustedProxies
    termination: TlsTermination
    tls: ssl.SSLContext | None = field(compare=False)

    @property
    def allowed_host(self) -> str:
        """The one host that the ``Host`` check accepts: the origin's host."""
        return self.origin.host

    @property
    def hsts(self) -> bool:
        """Whether each response carries :data:`HSTS`."""
        return self.origin.scheme == "https"

    @property
    def plain_http_warning(self) -> str | None:
        """The warning that the start logs where the app serves plain ``http``
        on a bind that is not loopback, or ``None``. The app cannot see who
        reaches the port: on Docker, the host addresses that publish it, and
        behind a platform, whether the platform is the only path to it (ADRs
        0141, 0177)."""
        if self.tls is not None or _is_loopback(self.bind):
            return None
        if self.termination == "platform":
            return (
                f"the bind {self.bind} is not loopback and {TLS_TERMINATION_VAR}"
                f" is platform: the app serves plain http on port {self.port};"
                " make sure that only the platform that terminates TLS can reach"
                " this port"
            )
        return (
            f"the bind {self.bind} is not loopback and the Public Origin"
            f" {self.origin} is http: publish this port on 127.0.0.1 only, or"
            " set an https origin"
        )


def network_settings(env: Mapping[str, str]) -> NetworkSettings:
    """The network settings of ``env``, or :class:`NetworkConfigError`.

    **The one check of the network settings.** The start of the web app
    calls it. An unset or empty variable takes its default: the bind
    ``127.0.0.1``, the port ``8000``, the origin ``http://localhost:<port>``,
    the TLS termination ``app``, no TLS and no trusted proxy.
    """
    port = _port(env.get(PORT_VAR, "").strip())
    bind = _bind(env.get(BIND_VAR, "").strip() or DEFAULT_BIND)
    text = env.get(PUBLIC_ORIGIN_VAR, "").strip()
    origin = _origin(text) if text else _default_origin(port)
    proxies = trusted_proxies(env)
    termination = _termination(env.get(TLS_TERMINATION_VAR, "").strip())
    cert, key = tls_files(env)
    tls = None
    if termination == "platform":
        _check_platform(origin, cert, key)
    elif cert or key:
        tls = _tls(env, origin, cert, key)
    elif origin.scheme == "https" and not _is_loopback(bind):
        raise NetworkConfigError(
            f"an https {PUBLIC_ORIGIN_VAR} with the bind {bind} needs the app's"
            f" own TLS: set {TLS_CERT_FILE_VAR} and {TLS_KEY_FILE_VAR}, or bind"
            " a loopback address behind a proxy, or set"
            f" {TLS_TERMINATION_VAR}=platform where a platform that terminates"
            " TLS is the only path to the port"
        )
    return NetworkSettings(origin, bind, port, proxies, termination, tls)


def network_defaults(env: Mapping[str, str]) -> dict[str, str]:
    """The value that :func:`network_settings` gives each unset setting of
    ``env`` that has a default, for the Settings page. ``env`` holds network
    settings that passed the start check."""
    defaults = {
        PORT_VAR: str(DEFAULT_PORT),
        BIND_VAR: DEFAULT_BIND,
        TLS_TERMINATION_VAR: DEFAULT_TLS_TERMINATION,
        PUBLIC_ORIGIN_VAR: str(_default_origin(_port(env.get(PORT_VAR, "").strip()))),
    }
    return {
        var: value for var, value in defaults.items() if not env.get(var, "").strip()
    }


def _default_origin(port: int) -> PublicOrigin:
    """The default Public Origin: ``http://localhost`` on the port."""
    return PublicOrigin("http", "localhost", port)


def trusted_proxies(env: Mapping[str, str]) -> TrustedProxies:
    """The trusted proxy list of ``env``: addresses and networks separated by
    commas, or :class:`NetworkConfigError` (check 4). The ``/v1`` app reads
    the list through it too."""
    text = env.get(TRUSTED_PROXIES_VAR, "").strip()
    if not text:
        return ()
    networks = []
    for at, item in enumerate(text.split(",")):
        try:
            network = ipaddress.ip_network(item.strip())
        except ValueError:
            raise NetworkConfigError(
                f"item {at} of {TRUSTED_PROXIES_VAR} is not an address or a"
                " network with no host bits, such as 10.0.0.0/8"
            ) from None
        if network.prefixlen == 0:
            raise NetworkConfigError(
                f"{TRUSTED_PROXIES_VAR} must not trust every address ({network})"
            )
        networks.append(network)
    return tuple(networks)


def _termination(text: str) -> TlsTermination:
    """Check 7: the TLS termination, ``app`` where ``text`` is empty. A value
    out of the set stops the start."""
    return closed_setting(
        text or DEFAULT_TLS_TERMINATION,
        TLS_TERMINATION_VAR,
        _TERMINATIONS,
        NetworkConfigError,
    )


def _check_platform(origin: PublicOrigin, cert: str, key: str) -> None:
    """Check 7 for ``platform``: an ``https`` origin, and no certificate file
    and no key file, because the platform and not the app terminates TLS."""
    if origin.scheme != "https":
        raise NetworkConfigError(
            f"{TLS_TERMINATION_VAR}=platform needs an https {PUBLIC_ORIGIN_VAR}"
        )
    if cert or key:
        name = TLS_CERT_FILE_VAR if cert else TLS_KEY_FILE_VAR
        raise NetworkConfigError(
            f"{TLS_TERMINATION_VAR}=platform refuses {name}: the platform"
            " terminates TLS, so the app serves no TLS of its own"
        )


def _port(text: str) -> int:
    if not text:
        return DEFAULT_PORT
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 65535:
        raise NetworkConfigError(f"{PORT_VAR} must be a whole number from 1 to 65535")
    return int(text)


def _bind(text: str) -> str:
    """The bind as the socket takes it. An IPv4-mapped bind stays IPv6, so
    the bind does not read through :func:`parse_address`."""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise NetworkConfigError(
            f"{BIND_VAR} must be an IP address, such as 127.0.0.1 or 0.0.0.0"
        ) from None


def _is_loopback(bind: str) -> bool:
    """Whether the bind, which :func:`_bind` checked, is a loopback address.
    The one reader of that rule: the start check and
    :attr:`NetworkSettings.plain_http_warning` call it."""
    return ipaddress.ip_address(bind).is_loopback


def _origin(text: str) -> PublicOrigin:
    """Checks 1 and 2."""
    shape = (
        f"{PUBLIC_ORIGIN_VAR} must be http or https, a host and an optional"
        " port, and nothing else, such as https://katra.example.com"
    )
    if not text.isascii() or any(mark in text for mark in "?#@ \t"):
        raise NetworkConfigError(shape)
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        raise NetworkConfigError(shape) from None
    host = parts.hostname or ""
    if scheme not in get_args(Scheme) or not host or parts.path:
        raise NetworkConfigError(shape)
    if port == 0:
        raise NetworkConfigError(shape)
    if scheme == "http":
        if host != "localhost":
            raise NetworkConfigError(
                f"an http {PUBLIC_ORIGIN_VAR} must have the host localhost; use"
                " https for any other host"
            )
    elif parse_address(host) is not None or _NUMBER.fullmatch(host.split(".")[-1]):
        raise NetworkConfigError(
            f"an https {PUBLIC_ORIGIN_VAR} must have a DNS name as its host,"
            " because a passkey cannot belong to an IP address"
        )
    elif not _is_dns_name(host):
        raise NetworkConfigError(shape)
    checked: Scheme = "https" if scheme == "https" else "http"
    return PublicOrigin(checked, host, port or _DEFAULT_PORTS[checked])


def parse_address(
    text: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP address that ``text`` spells, or ``None``. An IPv4-mapped IPv6
    address gives its IPv4 address, as a dual-stack socket means it."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _is_dns_name(host: str) -> bool:
    labels = host.split(".")
    return len(host) <= _MAX_NAME_CHARS and all(
        _LABEL.fullmatch(label) for label in labels
    )


def _tls(
    env: Mapping[str, str], origin: PublicOrigin, cert: str, key: str
) -> ssl.SSLContext:
    """The context of the app's own TLS: checks 3, 5 and 6, and TLS 1.2 as the
    minimum version. The context loads the bytes that the checks read."""
    if not cert or not key:
        missing = TLS_CERT_FILE_VAR if not cert else TLS_KEY_FILE_VAR
        raise NetworkConfigError(
            f"{missing} is not set: the app's own TLS needs"
            f" {TLS_CERT_FILE_VAR} and {TLS_KEY_FILE_VAR}"
        )
    if origin.scheme != "https":
        raise NetworkConfigError(
            f"{TLS_CERT_FILE_VAR} needs an https {PUBLIC_ORIGIN_VAR}"
        )
    pem = _read_certificate(cert)
    key_pem = _read_key(env)
    try:
        names = _dns_names(x509.load_pem_x509_certificates(pem)[0])
    except ValueError:
        raise NetworkConfigError(
            f"{TLS_CERT_FILE_VAR} names no PEM certificate"
        ) from None
    if not any(_matches(pattern, origin.host) for pattern in names):
        raise NetworkConfigError(
            f"the certificate of {TLS_CERT_FILE_VAR} does not name the host"
            f" {origin.host} of {PUBLIC_ORIGIN_VAR}"
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with _unnamed(pem, key_pem) as (cert_path, key_path):
            context.load_cert_chain(cert_path, key_path, password=_encrypted)
    except ssl.SSLError:
        raise NetworkConfigError(
            f"the key of {TLS_KEY_FILE_VAR} does not match the certificate"
            f" of {TLS_CERT_FILE_VAR}"
        ) from None
    except OSError as exc:
        raise NetworkConfigError(
            f"{TLS_KEY_FILE_VAR}: the app has no place to hold the key for its"
            f" TLS ({type(exc).__name__})"
        ) from None
    return context


def _encrypted() -> bytes:
    """The password callback of the key: the start asks for no password, so
    an encrypted key stops it."""
    raise NetworkConfigError(
        f"{TLS_KEY_FILE_VAR}: the key is encrypted; give the key without a password"
    )


def _read_certificate(path: str) -> bytes:
    """The content of the certificate file, read under the permission rule
    (:func:`~katra.config_files.private_fd`)."""
    try:
        return read_private(path, NetworkConfigError)
    except NetworkConfigError as exc:
        raise NetworkConfigError(f"{TLS_CERT_FILE_VAR}: {exc}") from None
    except OSError as exc:
        raise NetworkConfigError(
            f"{TLS_CERT_FILE_VAR} names a file this service cannot read"
            f" ({type(exc).__name__})"
        ) from None


def _read_key(env: Mapping[str, str]) -> bytes:
    """The content of the key file, a secret file
    (:func:`~katra.config_files.read_secret_file`). Each refusal names
    :data:`TLS_KEY_FILE_VAR` once."""
    try:
        content = read_secret_file(env, TLS_KEY_FILE_VAR, NetworkConfigError)
    except NetworkConfigError as exc:
        if TLS_KEY_FILE_VAR in str(exc):
            raise
        raise NetworkConfigError(f"{TLS_KEY_FILE_VAR}: {exc}") from None
    assert content is not None, "the caller checks that the key is set"
    return content


@contextmanager
def _unnamed(*contents: bytes) -> Iterator[list[str]]:
    """A path for each of ``contents``, because ``ssl`` loads a key only from
    a path. Each path opens a file with no name: a file in memory where the
    kernel gives ``memfd_create``, and an unnamed temporary file elsewhere. A
    system with no place for the file raises :class:`OSError`."""
    with ExitStack() as files:
        paths = []
        for content in contents:
            try:
                fd = os.memfd_create("katra-tls", os.MFD_CLOEXEC)
            except (AttributeError, OSError):
                file = files.enter_context(tempfile.TemporaryFile())
            else:
                files.callback(os.close, fd)
                file = files.enter_context(open(fd, "w+b", closefd=False))
            file.write(content)
            file.flush()
            file.seek(0)
            paths.append(f"/dev/fd/{file.fileno()}")
        yield paths


def _dns_names(certificate: x509.Certificate) -> list[str]:
    try:
        names = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )
    except x509.ExtensionNotFound:
        return []
    return [name.lower() for name in names.value.get_values_for_type(x509.DNSName)]


def _matches(pattern: str, host: str) -> bool:
    """Whether the certificate name ``pattern`` names ``host``. A wildcard
    stands for one whole label at the left."""
    if pattern.startswith("*."):
        label, _, rest = host.partition(".")
        return bool(label) and rest == pattern[2:]
    return pattern == host
