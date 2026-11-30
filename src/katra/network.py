"""The network settings of the web app and the checks that stop its start
(ADRs 0141, 0152, 0154).

The network settings are the **Public Origin**, the bind, the port, the
certificate file, the key file and the trusted proxy list. Only the process
environment gives them, and a change needs a restart.

:func:`network_settings` is **the one check** of these settings. A value
that fails it raises :class:`NetworkConfigError`, which names the setting,
and the start stops. It passes only where each check of ADR 0141 passes:

1. The origin is ``http`` or ``https``, with a host, an optional port and
   nothing else.
2. An ``http`` origin has the host ``localhost``, and an ``https`` origin has
   a DNS name as its host, because a passkey cannot belong to an IP address.
3. An ``https`` origin with a bind that is not loopback has a certificate
   file and a key file that match. The group and other users cannot read the
   key file.
4. The trusted proxy list holds no network of prefix length 0, such as
   ``0.0.0.0/0`` or ``::/0``.
5. The certificate names the host of the origin.

The app serves TLS itself where the two files are set, with TLS 1.2 as the
minimum version. An ``http`` origin with TLS is refused, because the browser
then opens an address that the app does not serve.
"""

from __future__ import annotations

import ipaddress
import os
import re
import ssl
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, get_args
from urllib.parse import urlsplit

from cryptography import x509

from katra.config_files import private_fd
from katra.errors import ConfigError

PUBLIC_ORIGIN_VAR = "KATRA_PUBLIC_ORIGIN"
BIND_VAR = "KATRA_BIND"
PORT_VAR = "KATRA_PORT"
TLS_CERT_FILE_VAR = "KATRA_TLS_CERT_FILE"
TLS_KEY_FILE_VAR = "KATRA_TLS_KEY_FILE"
TRUSTED_PROXIES_VAR = "KATRA_TRUSTED_PROXIES"

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8000

#: The HSTS header of each response of an ``https`` origin. It never holds
#: ``preload`` (ADR 0141).
HSTS = "max-age=31536000; includeSubDomains"

#: The schemes of a Public Origin.
Scheme = Literal["http", "https"]
_DEFAULT_PORTS: dict[Scheme, int] = {"http": 80, "https": 443}

#: A DNS name: labels of letters, digits and hyphens, no hyphen at an end.
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_MAX_NAME_CHARS = 253

#: The networks of the trusted proxy list.
TrustedProxies = tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]


class NetworkConfigError(ConfigError):
    """A network setting that the start refuses. The message names the
    setting."""


def env_variables() -> tuple[str, ...]:
    """The variables that :func:`network_settings` reads."""
    return (
        PUBLIC_ORIGIN_VAR,
        BIND_VAR,
        PORT_VAR,
        TLS_CERT_FILE_VAR,
        TLS_KEY_FILE_VAR,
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
    tls: ssl.SSLContext | None = field(default=None, compare=False)

    @property
    def allowed_host(self) -> str:
        """The one host that the ``Host`` check accepts: the origin's host."""
        return self.origin.host

    @property
    def hsts(self) -> bool:
        """Whether each response carries :data:`HSTS`."""
        return self.origin.scheme == "https"


def network_settings(env: Mapping[str, str]) -> NetworkSettings:
    """The network settings of ``env``, or :class:`NetworkConfigError`.

    **The one check of the network settings.** The start of the web app
    calls it. An unset or empty variable takes its default: the bind
    ``127.0.0.1``, the port ``8000``, the origin ``http://localhost:<port>``,
    no TLS and no trusted proxy.
    """
    port = _port(env.get(PORT_VAR, "").strip())
    bind = _bind(env.get(BIND_VAR, DEFAULT_BIND).strip())
    text = env.get(PUBLIC_ORIGIN_VAR, "").strip()
    origin = _origin(text) if text else _default_origin(port)
    proxies = trusted_proxies(env)
    cert = env.get(TLS_CERT_FILE_VAR, "").strip()
    key = env.get(TLS_KEY_FILE_VAR, "").strip()
    tls = None
    if cert or key:
        tls = _tls(origin, cert, key)
    elif origin.scheme == "https" and not ipaddress.ip_address(bind).is_loopback:
        raise NetworkConfigError(
            f"an https {PUBLIC_ORIGIN_VAR} with the bind {bind} needs the app's"
            f" own TLS: set {TLS_CERT_FILE_VAR} and {TLS_KEY_FILE_VAR}, or bind"
            " a loopback address behind a proxy"
        )
    return NetworkSettings(origin, bind, port, proxies, tls)


def network_defaults(env: Mapping[str, str]) -> dict[str, str]:
    """The value that :func:`network_settings` gives each unset setting of
    ``env`` that has a default, for the Settings page. ``env`` holds network
    settings that passed the start check."""
    defaults = {
        PORT_VAR: str(DEFAULT_PORT),
        BIND_VAR: DEFAULT_BIND,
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


def _port(text: str) -> int:
    if not text:
        return DEFAULT_PORT
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 65535:
        raise NetworkConfigError(f"{PORT_VAR} must be a whole number from 1 to 65535")
    return int(text)


def _bind(text: str) -> str:
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise NetworkConfigError(
            f"{BIND_VAR} must be an IP address, such as 127.0.0.1 or 0.0.0.0"
        ) from None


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
    elif _is_address(host):
        raise NetworkConfigError(
            f"an https {PUBLIC_ORIGIN_VAR} must have a DNS name as its host,"
            " because a passkey cannot belong to an IP address"
        )
    elif not _is_dns_name(host):
        raise NetworkConfigError(shape)
    checked: Scheme = "https" if scheme == "https" else "http"
    return PublicOrigin(checked, host, port or _DEFAULT_PORTS[checked])


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_dns_name(host: str) -> bool:
    labels = host.split(".")
    return len(host) <= _MAX_NAME_CHARS and all(
        _LABEL.fullmatch(label) for label in labels
    )


def _tls(origin: PublicOrigin, cert: str, key: str) -> ssl.SSLContext:
    """The context of the app's own TLS: checks 3 and 5, and TLS 1.2 as the
    minimum version."""
    if not cert or not key:
        missing = TLS_KEY_FILE_VAR if cert else TLS_CERT_FILE_VAR
        raise NetworkConfigError(
            f"{missing} is not set: the app's own TLS needs"
            f" {TLS_CERT_FILE_VAR} and {TLS_KEY_FILE_VAR}"
        )
    if origin.scheme != "https":
        raise NetworkConfigError(
            f"{TLS_CERT_FILE_VAR} needs an https {PUBLIC_ORIGIN_VAR}"
        )
    pem = _read(cert, TLS_CERT_FILE_VAR, private=False)
    _read(key, TLS_KEY_FILE_VAR, private=True)
    try:
        names = _dns_names(x509.load_pem_x509_certificates(pem)[0])
    except ValueError:
        raise NetworkConfigError(
            f"{TLS_CERT_FILE_VAR} names no PEM certificate"
        ) from None
    if not any(_names(pattern, origin.host) for pattern in names):
        raise NetworkConfigError(
            f"the certificate of {TLS_CERT_FILE_VAR} does not name the host"
            f" {origin.host} of {PUBLIC_ORIGIN_VAR}"
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(cert, key)
    except ssl.SSLError:
        raise NetworkConfigError(
            f"the key of {TLS_KEY_FILE_VAR} does not match the certificate of"
            f" {TLS_CERT_FILE_VAR}"
        ) from None
    return context


def _read(path: str, var: str, *, private: bool) -> bytes:
    """The content of the file of ``var``, read under the permission rule
    (:func:`~katra.config_files.private_fd`). A ``private`` file is a key,
    which the group cannot read either (ADR 0141)."""
    try:
        with (
            private_fd(path, NetworkConfigError, secret=private) as fd,
            open(fd, "rb", closefd=False) as file,
        ):
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            data = file.read()
    except NetworkConfigError as exc:
        raise NetworkConfigError(f"{var}: {exc}") from None
    except OSError as exc:
        raise NetworkConfigError(
            f"{var} names a file this service cannot read ({type(exc).__name__})"
        ) from None
    if private and mode & stat.S_IRGRP:
        raise NetworkConfigError(f"{var}: mode {mode:04o} lets the group read the key")
    return data


def _dns_names(certificate: x509.Certificate) -> list[str]:
    try:
        names = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )
    except x509.ExtensionNotFound:
        return []
    return [name.lower() for name in names.value.get_values_for_type(x509.DNSName)]


def _names(pattern: str, host: str) -> bool:
    """Whether the certificate name ``pattern`` names ``host``. A wildcard
    stands for one whole label at the left."""
    if pattern.startswith("*."):
        label, _, rest = host.partition(".")
        return bool(label) and rest == pattern[2:]
    return pattern == host
