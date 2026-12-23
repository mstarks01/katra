"""The network settings and the start checks of ADR 0141, through
:func:`katra.network.network_settings`, and the client address through
:func:`katra.rate_limit.client_address`.
"""

from __future__ import annotations

import datetime
import errno
import ipaddress
import os
import ssl
import tempfile
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.requests import Request

from katra import network
from katra.network import (
    BIND_VAR,
    HSTS,
    PORT_VAR,
    PUBLIC_ORIGIN_VAR,
    TLS_CERT_FILE_VAR,
    TLS_KEY_FILE_VAR,
    TLS_TERMINATION_VAR,
    TRUSTED_PROXIES_VAR,
    NetworkConfigError,
    network_settings,
    trusted_proxies,
)
from katra.rate_limit import client_address


def tls_files(
    directory: Path,
    *names: str,
    key_mode: int = 0o600,
    stem: str = "server",
    password: bytes | None = None,
) -> dict[str, str]:
    """A self-signed certificate for ``names`` and its key, in ``directory``,
    as the two settings that name them. With no ``names``, the certificate
    has the common name katra.example.com and no subject alternative name."""
    key = ec.generate_private_key(ec.SECP256R1())
    common_name = names[0] if names else "katra.example.com"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
    )
    if names:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name) for name in names]),
            critical=False,
        )
    certificate = builder.sign(key, hashes.SHA256())
    cert_path = directory / f"{stem}.crt"
    key_path = directory / f"{stem}.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    cert_path.chmod(0o644)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()
            if password is None
            else serialization.BestAvailableEncryption(password),
        )
    )
    key_path.chmod(key_mode)
    return {TLS_CERT_FILE_VAR: str(cert_path), TLS_KEY_FILE_VAR: str(key_path)}


class TestTheDefaults:
    def test_the_default_origin_is_localhost_on_the_port_and_the_bind_loopback(self):
        network = network_settings({})
        assert str(network.origin) == "http://localhost:8000"
        assert (network.bind, network.port) == ("127.0.0.1", 8000)
        assert network.allowed_host == "localhost"
        assert network.tls is None
        assert network.proxies == ()

    def test_the_default_origin_follows_the_port(self):
        assert str(network_settings({PORT_VAR: "9000"}).origin) == (
            "http://localhost:9000"
        )

    def test_a_localhost_origin_with_a_wildcard_bind_is_allowed(self):
        network = network_settings({BIND_VAR: "0.0.0.0"})
        assert (network.bind, str(network.origin)) == (
            "0.0.0.0",
            "http://localhost:8000",
        )


class TestTheOriginShape:
    """Check 1: the origin is a scheme, a host and an optional port only."""

    @pytest.mark.parametrize(
        "origin",
        [
            "ftp://katra.example.com",
            "https://",
            "https://katra.example.com/",
            "https://katra.example.com/katra",
            "https://katra.example.com?a=1",
            "https://katra.example.com#top",
            "https://user@katra.example.com",
            "https://katra.example.com:0",
            "https://katra.example.com:99999",
            "https://katra example.com",
            "katra.example.com",
            "https://-katra.example.com",
        ],
    )
    def test_an_origin_with_more_or_less_is_refused(self, origin):
        with pytest.raises(NetworkConfigError, match=PUBLIC_ORIGIN_VAR):
            network_settings({PUBLIC_ORIGIN_VAR: origin})

    def test_the_default_port_of_the_scheme_is_left_out(self, tmp_path):
        files = tls_files(tmp_path, "katra.example.com")
        network = network_settings(
            {PUBLIC_ORIGIN_VAR: "HTTPS://Katra.Example.com:443", **files}
        )
        assert str(network.origin) == "https://katra.example.com"
        assert network.allowed_host == "katra.example.com"

    def test_another_port_stays(self):
        network = network_settings(
            {PUBLIC_ORIGIN_VAR: "https://katra.example.com:8443"}
        )
        assert str(network.origin) == "https://katra.example.com:8443"


class TestTheOriginHost:
    """Check 2: ``http`` only on ``localhost``, ``https`` only on a DNS name."""

    @pytest.mark.parametrize(
        "origin", ["http://katra.example.com", "http://127.0.0.1:8000"]
    )
    def test_an_http_origin_needs_localhost(self, origin):
        with pytest.raises(NetworkConfigError, match=PUBLIC_ORIGIN_VAR):
            network_settings({PUBLIC_ORIGIN_VAR: origin})

    @pytest.mark.parametrize(
        "origin",
        [
            "https://192.0.2.7",
            "https://[2001:db8::1]",
            "https://[::1]:8443",
            "https://123",
            "https://1.2.3",
            "https://0x7f.1",
            "https://katra.0x1f",
            "https://katra.0x",
            "https://katra.example.123",
        ],
    )
    def test_an_https_origin_on_an_address_is_refused(self, origin):
        """A browser reads a host whose last label is a number as an IPv4
        address, so that host is an address too."""
        with pytest.raises(NetworkConfigError, match="DNS name"):
            network_settings({PUBLIC_ORIGIN_VAR: origin})

    @pytest.mark.parametrize(
        "origin", ["https://katra.example.com", "https://1x.example.com"]
    )
    def test_a_last_label_with_a_letter_is_a_dns_name(self, origin):
        assert str(network_settings({PUBLIC_ORIGIN_VAR: origin}).origin) == origin


class TestTheBindAndThePort:
    @pytest.mark.parametrize("bind", ["", " "])
    def test_an_empty_bind_takes_the_default(self, bind):
        assert network_settings({BIND_VAR: bind}).bind == "127.0.0.1"

    @pytest.mark.parametrize("bind", ["localhost", "0.0.0.0:80", "katra"])
    def test_a_bind_that_is_no_address_is_refused(self, bind):
        with pytest.raises(NetworkConfigError, match=BIND_VAR):
            network_settings({BIND_VAR: bind})

    @pytest.mark.parametrize("port", ["0", "65536", "80a", "-1", "٨٠"])
    def test_a_port_out_of_range_is_refused(self, port):
        with pytest.raises(NetworkConfigError, match=PORT_VAR):
            network_settings({PORT_VAR: port})


#: An ``https`` origin on a bind that is not loopback.
HTTPS = {PUBLIC_ORIGIN_VAR: "https://katra.example.com", BIND_VAR: "0.0.0.0"}


class TestTheAppsOwnTls:
    """Checks 3, 5 and 6, and the TLS 1.2 floor."""

    def test_an_https_origin_on_a_network_bind_needs_the_certificate(self):
        with pytest.raises(NetworkConfigError, match=TLS_CERT_FILE_VAR):
            network_settings(HTTPS)

    def test_an_https_origin_on_loopback_runs_plain_http_behind_a_proxy(self):
        network = network_settings({PUBLIC_ORIGIN_VAR: "https://katra.example.com"})
        assert network.tls is None
        assert network.hsts

    @pytest.mark.filterwarnings("ignore:ssl.TLSVersion.TLSv1:DeprecationWarning")
    def test_the_certificate_and_its_key_serve_tls_1_2_or_later(
        self, tmp_path, monkeypatch
    ):
        """The floor holds where the OpenSSL default allows TLS 1.0."""

        new = ssl.SSLContext.__new__

        def low_floor(cls, *args, **kwargs):
            context = new(cls, *args, **kwargs)
            context.minimum_version = ssl.TLSVersion.TLSv1
            return context

        monkeypatch.setattr(ssl.SSLContext, "__new__", low_floor)
        network = network_settings(
            {**HTTPS, **tls_files(tmp_path, "katra.example.com")}
        )
        assert network.tls is not None
        assert network.tls.minimum_version == ssl.TLSVersion.TLSv1_2

    def test_the_context_holds_the_key_that_the_check_read(self, tmp_path, monkeypatch):
        """A key file that replaces the path after the check does not reach
        the context."""
        files = tls_files(tmp_path, "katra.example.com")
        other = tls_files(tmp_path, "katra.example.com", stem="other")
        parse = x509.load_pem_x509_certificates

        def parse_then_swap(pem: bytes) -> list[x509.Certificate]:
            os.replace(other[TLS_KEY_FILE_VAR], files[TLS_KEY_FILE_VAR])
            return parse(pem)

        monkeypatch.setattr(x509, "load_pem_x509_certificates", parse_then_swap)
        assert network_settings({**HTTPS, **files}).tls is not None

    def test_a_wildcard_certificate_names_one_label(self, tmp_path):
        files = tls_files(tmp_path, "*.example.com")
        assert network_settings({**HTTPS, **files}).tls is not None
        with pytest.raises(NetworkConfigError, match="does not name"):
            network_settings(
                {**files, PUBLIC_ORIGIN_VAR: "https://a.katra.example.com"}
            )

    def test_a_certificate_of_another_host_is_refused(self, tmp_path):
        files = tls_files(tmp_path, "other.example.com")
        with pytest.raises(NetworkConfigError, match=TLS_CERT_FILE_VAR):
            network_settings({**HTTPS, **files})

    def test_a_key_of_another_certificate_is_refused(self, tmp_path):
        files = tls_files(tmp_path, "katra.example.com")
        other = tls_files(tmp_path, "katra.example.com", stem="other")
        files[TLS_KEY_FILE_VAR] = other[TLS_KEY_FILE_VAR]
        with pytest.raises(NetworkConfigError, match=TLS_KEY_FILE_VAR):
            network_settings({**HTTPS, **files})

    def test_an_encrypted_key_is_refused_by_its_setting(self, tmp_path):
        """The start asks for no password: it names the encrypted key."""
        files = tls_files(tmp_path, "katra.example.com", password=b"secret")
        with pytest.raises(NetworkConfigError, match=f"{TLS_KEY_FILE_VAR}.*encrypted"):
            network_settings({**HTTPS, **files})

    @pytest.mark.parametrize("memory", [True, False])
    def test_the_key_loads_from_memory_or_an_unnamed_file(
        self, tmp_path, monkeypatch, memory
    ):
        """A kernel with ``memfd_create`` holds the key in memory; another
        system holds it in an unnamed temporary file."""
        made = []

        def memfd_create(name: str, flags: int = 0) -> int:
            made.append(name)
            return os.open(tmp_path, os.O_RDWR | os.O_TMPFILE, 0o600)

        if memory:
            monkeypatch.setattr(os, "memfd_create", memfd_create, raising=False)
            monkeypatch.setattr(os, "MFD_CLOEXEC", 1, raising=False)
        else:
            monkeypatch.delattr(os, "memfd_create", raising=False)
        files = tls_files(tmp_path, "katra.example.com")
        assert network_settings({**HTTPS, **files}).tls is not None
        assert len(made) == (2 if memory else 0)

    def test_a_kernel_that_refuses_memfd_create_uses_an_unnamed_file(
        self, tmp_path, monkeypatch
    ):
        """A kernel or a seccomp profile can refuse ``memfd_create``."""
        made = []
        original = tempfile.TemporaryFile

        def refused(name: str, flags: int = 0) -> int:
            raise OSError(errno.ENOSYS, "Function not implemented")

        def temporary_file() -> object:
            made.append(True)
            return original()

        monkeypatch.setattr(os, "memfd_create", refused, raising=False)
        monkeypatch.setattr(os, "MFD_CLOEXEC", 1, raising=False)
        monkeypatch.setattr(tempfile, "TemporaryFile", temporary_file)
        files = tls_files(tmp_path, "katra.example.com")
        assert network_settings({**HTTPS, **files}).tls is not None
        assert len(made) == 2

    def test_a_memory_file_that_does_not_open_closes_its_descriptor(
        self, tmp_path, monkeypatch
    ):
        made = []

        def memfd_create(name: str, flags: int = 0) -> int:
            made.append(os.open(tmp_path, os.O_RDWR | os.O_TMPFILE, 0o600))
            return made[-1]

        def no_open(*args: object, **kwargs: object) -> None:
            raise OSError(errno.EMFILE, "Too many open files")

        monkeypatch.setattr(os, "memfd_create", memfd_create, raising=False)
        monkeypatch.setattr(os, "MFD_CLOEXEC", 1, raising=False)
        monkeypatch.setattr(network, "open", no_open, raising=False)
        files = tls_files(tmp_path, "katra.example.com")
        with pytest.raises(NetworkConfigError, match=TLS_KEY_FILE_VAR):
            network_settings({**HTTPS, **files})
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(made[0])

    def test_no_place_for_the_key_is_refused_by_its_setting(
        self, tmp_path, monkeypatch
    ):
        """A read-only root file system has no temporary directory."""

        def no_directory(*args: object, **kwargs: object) -> None:
            raise FileNotFoundError("No usable temporary directory")

        monkeypatch.delattr(os, "memfd_create", raising=False)
        monkeypatch.setattr(tempfile, "TemporaryFile", no_directory)
        files = tls_files(tmp_path, "katra.example.com")
        with pytest.raises(NetworkConfigError, match=TLS_KEY_FILE_VAR):
            network_settings({**HTTPS, **files})

    def test_a_certificate_with_no_alternative_name_is_refused(self, tmp_path):
        """The common name names no host: only a DNS alternative name does."""
        with pytest.raises(NetworkConfigError, match="does not name"):
            network_settings({**HTTPS, **tls_files(tmp_path)})

    @pytest.mark.parametrize("mode", [0o440, 0o400, 0o640])
    def test_the_group_may_read_the_key(self, tmp_path, mode):
        """The key file follows the rule of each secret file (ADR 0092), so a
        Kubernetes ``fsGroup`` mount works."""
        files = tls_files(tmp_path, "katra.example.com", key_mode=mode)
        assert network_settings({**HTTPS, **files}).tls is not None

    @pytest.mark.parametrize(
        ("mode", "words"),
        [(0o604, "other users read"), (0o660, "group or other users write")],
    )
    def test_a_key_that_others_read_or_the_group_writes_is_refused(
        self, tmp_path, mode, words
    ):
        """The refusal names the setting, as each start refusal does."""
        files = tls_files(tmp_path, "katra.example.com", key_mode=mode)
        with pytest.raises(NetworkConfigError, match=f"^{TLS_KEY_FILE_VAR}: .*{words}"):
            network_settings({**HTTPS, **files})

    def test_a_missing_key_names_its_setting_once(self, tmp_path):
        files = tls_files(tmp_path, "katra.example.com")
        os.remove(files[TLS_KEY_FILE_VAR])
        with pytest.raises(NetworkConfigError) as refused:
            network_settings({**HTTPS, **files})
        assert str(refused.value).count(TLS_KEY_FILE_VAR) == 1

    @pytest.mark.parametrize("missing", [TLS_CERT_FILE_VAR, TLS_KEY_FILE_VAR])
    def test_one_file_without_the_other_is_refused(self, tmp_path, missing):
        files = tls_files(tmp_path, "katra.example.com")
        del files[missing]
        with pytest.raises(NetworkConfigError, match=missing):
            network_settings({**HTTPS, **files})

    def test_a_missing_file_is_refused_by_its_setting(self, tmp_path):
        files = tls_files(tmp_path, "katra.example.com")
        os.remove(files[TLS_CERT_FILE_VAR])
        with pytest.raises(NetworkConfigError, match=TLS_CERT_FILE_VAR):
            network_settings({**HTTPS, **files})

    def test_tls_on_an_http_origin_is_refused(self, tmp_path):
        """Check 6: the browser opens ``http``, and the app serves only TLS."""
        with pytest.raises(NetworkConfigError, match="needs an https"):
            network_settings(tls_files(tmp_path, "localhost"))

    def test_hsts_is_only_for_an_https_origin_and_never_preloads(self):
        assert not network_settings({}).hsts
        assert HSTS == "max-age=31536000; includeSubDomains"


class TestThePlatformTermination:
    """Check 7: ``KATRA_TLS_TERMINATION`` is ``app`` or ``platform``. With
    ``platform``, the origin is ``https``, the app has no certificate file and
    no key file, and the app serves plain ``http`` on each bind (ADR 0177)."""

    @pytest.mark.parametrize("value", ["proxy", "none", "yes", "app,platform"])
    def test_a_value_out_of_the_set_is_refused(self, value):
        with pytest.raises(NetworkConfigError, match=TLS_TERMINATION_VAR):
            network_settings({**HTTPS, TLS_TERMINATION_VAR: value})

    @pytest.mark.parametrize("value", ["", " ", "app"])
    def test_app_and_unset_keep_the_rule_of_the_app_s_own_tls(self, value):
        assert network_settings({TLS_TERMINATION_VAR: value}).termination == "app"
        with pytest.raises(NetworkConfigError, match=TLS_CERT_FILE_VAR):
            network_settings({**HTTPS, TLS_TERMINATION_VAR: value})

    @pytest.mark.parametrize("value", ["platform", "Platform", " PLATFORM "])
    def test_the_value_is_read_in_any_case(self, value):
        """The value reads as each closed setting reads:
        :func:`~katra.store_settings.closed_setting` strips it and folds its
        case."""
        network = network_settings({**HTTPS, TLS_TERMINATION_VAR: value})
        assert network.termination == "platform"

    @pytest.mark.parametrize("bind", ["0.0.0.0", "::", "127.0.0.1", "::1"])
    def test_platform_with_an_https_origin_serves_plain_http(self, bind):
        network = network_settings(
            {**HTTPS, BIND_VAR: bind, TLS_TERMINATION_VAR: "platform"}
        )
        assert network.termination == "platform"
        assert network.tls is None
        assert network.hsts

    @pytest.mark.parametrize("bind", ["0.0.0.0", "127.0.0.1"])
    def test_platform_with_an_http_origin_is_refused(self, bind):
        with pytest.raises(NetworkConfigError, match=f"{TLS_TERMINATION_VAR}.*https"):
            network_settings({BIND_VAR: bind, TLS_TERMINATION_VAR: "platform"})

    @pytest.mark.parametrize(
        "names",
        [
            (TLS_CERT_FILE_VAR,),
            (TLS_KEY_FILE_VAR,),
            (TLS_CERT_FILE_VAR, TLS_KEY_FILE_VAR),
        ],
    )
    @pytest.mark.parametrize("bind", ["0.0.0.0", "127.0.0.1"])
    def test_platform_with_a_tls_file_is_refused(self, tmp_path, names, bind):
        files = tls_files(tmp_path, "katra.example.com")
        env = {**HTTPS, BIND_VAR: bind, TLS_TERMINATION_VAR: "platform"}
        env |= {name: files[name] for name in names}
        with pytest.raises(
            NetworkConfigError, match=f"{TLS_TERMINATION_VAR}.*{names[0]}"
        ):
            network_settings(env)


class TestTheStartWarning:
    """The start warns where the app serves plain ``http`` on a bind that is
    not loopback (ADRs 0141, 0177)."""

    @pytest.mark.parametrize(
        ("env", "warned"),
        [
            ({BIND_VAR: "0.0.0.0"}, "http"),
            ({BIND_VAR: "::"}, "http"),
            ({}, None),
            ({PUBLIC_ORIGIN_VAR: "https://katra.example.com"}, None),
            ({**HTTPS, TLS_TERMINATION_VAR: "platform"}, "platform"),
            ({**HTTPS, BIND_VAR: "::", TLS_TERMINATION_VAR: "platform"}, "platform"),
            ({**HTTPS, BIND_VAR: "127.0.0.1", TLS_TERMINATION_VAR: "platform"}, None),
        ],
    )
    def test_plain_http_off_loopback_has_a_warning(self, env, warned):
        """The warning names the bind, and with ``platform`` the setting."""
        network = network_settings(env)
        warning = network.plain_http_warning
        if warned is None:
            assert warning is None
            return
        assert warning is not None
        assert network.bind in warning
        assert (TLS_TERMINATION_VAR in warning) is (warned == "platform")
        assert ("127.0.0.1 only" in warning) is (warned == "http")

    def test_the_warning_is_none_where_the_app_serves_tls(self, tmp_path):
        network = network_settings(
            {**HTTPS, **tls_files(tmp_path, "katra.example.com")}
        )
        assert network.plain_http_warning is None


class TestTheTrustedProxies:
    """Check 4."""

    def test_the_list_holds_addresses_and_networks(self):
        network = network_settings({TRUSTED_PROXIES_VAR: "10.0.0.0/8, 2001:db8::1"})
        assert network.proxies == (
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("2001:db8::1/128"),
        )

    @pytest.mark.parametrize(
        "proxies", ["0.0.0.0/0", "::/0", "10.0.0.0/8,::/0", "10.0.0.1/8", "proxy", ","]
    )
    def test_a_list_that_trusts_everyone_or_is_no_list_is_refused(self, proxies):
        with pytest.raises(NetworkConfigError, match=TRUSTED_PROXIES_VAR):
            network_settings({TRUSTED_PROXIES_VAR: proxies})

    def test_the_v1_app_reads_the_same_list(self):
        assert trusted_proxies({TRUSTED_PROXIES_VAR: "192.0.2.1"}) == (
            ipaddress.ip_network("192.0.2.1/32"),
        )
        with pytest.raises(NetworkConfigError, match=TRUSTED_PROXIES_VAR):
            trusted_proxies({TRUSTED_PROXIES_VAR: "::/0"})


def request_from(peer: str | None, *forwarded: str) -> Request:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": headers,
            "client": None if peer is None else (peer, 50000),
        }
    )


PROXIES = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("2001:db8::/32"),
)


class TestTheClientAddress:
    def test_a_peer_that_is_no_listed_proxy_is_the_client(self):
        request = request_from("192.0.2.7", "198.51.100.1")
        assert client_address(request, PROXIES) == "192.0.2.7"

    def test_with_no_list_the_header_counts_for_nothing(self):
        assert client_address(request_from("10.0.0.1", "198.51.100.1"), ()) == (
            "10.0.0.1"
        )

    def test_a_listed_peer_gives_the_rightmost_address_that_is_no_proxy(self):
        request = request_from("10.0.0.1", "203.0.113.9, 198.51.100.1, 10.0.0.2")
        assert client_address(request, PROXIES) == "198.51.100.1"

    def test_two_headers_read_as_one_list(self):
        request = request_from("10.0.0.1", "203.0.113.9", "198.51.100.1")
        assert client_address(request, PROXIES) == "198.51.100.1"

    def test_an_ipv6_client_behind_a_proxy(self):
        request = request_from("2001:db8::5", "2001:db9::7")
        assert client_address(request, PROXIES) == "2001:db9::7"

    def test_a_dual_stack_peer_of_a_listed_ipv4_proxy_is_a_proxy(self):
        request = request_from("::ffff:10.0.0.1", "198.51.100.1")
        assert client_address(request, PROXIES) == "198.51.100.1"

    def test_a_listed_peer_with_no_header_is_the_client(self):
        assert client_address(request_from("10.0.0.1"), PROXIES) == "10.0.0.1"

    def test_a_listed_peer_with_an_empty_header_is_the_client(self):
        assert client_address(request_from("10.0.0.1", ""), PROXIES) == "10.0.0.1"

    def test_an_ipv4_mapped_entry_of_a_listed_proxy_is_a_proxy(self):
        request = request_from("10.0.0.1", "198.51.100.1, ::ffff:10.0.0.2")
        assert client_address(request, PROXIES) == "198.51.100.1"

    def test_a_chain_of_proxies_only_gives_its_leftmost_address(self):
        request = request_from("10.0.0.1", "10.0.0.3, 10.0.0.2")
        assert client_address(request, PROXIES) == "10.0.0.3"

    @pytest.mark.parametrize("junk", ["unknown", "198.51.100.1:443", "", "_"])
    def test_an_entry_that_is_no_address_stops_at_the_last_proxy(self, junk):
        """A client chooses no rate-limit bucket by the text that it sends."""
        request = request_from("10.0.0.1", f"198.51.100.1, {junk}, 10.0.0.2")
        assert client_address(request, PROXIES) == "10.0.0.2"

    def test_no_peer_is_no_address(self):
        assert client_address(request_from(None, "198.51.100.1"), PROXIES) is None
