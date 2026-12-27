"""The network posture of the web app through its routes: the ``Host`` check,
HSTS, ``/healthz``, the client address behind a proxy, the start check and
the passkeys of the current host (ADRs 0141, 0151, 0154).
"""

from __future__ import annotations

import logging
import os
import socket
import ssl
import threading
import time
from contextlib import ExitStack

import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import select

from katra.network import (
    BIND_VAR,
    HSTS,
    PORT_VAR,
    PUBLIC_ORIGIN_VAR,
    TLS_CERT_FILE_VAR,
    TLS_TERMINATION_VAR,
    TRUSTED_PROXIES_VAR,
    NetworkConfigError,
)
from katra.rate_limit import LIMITS
from katra.sql_store import install
from tests.factories import HANG_SECONDS, memory_store
from tests.passkeys import Authenticator
from tests.test_api import auth, make_client
from tests.test_login import CODE, SAME_ORIGIN, log_in, rows, set_up, start_setup
from tests.test_network import tls_files
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.main import create_app, server_config
from webapp.workspace import Workspace

pytestmark = pytest.mark.no_login

EXAMPLE = "https://katra.example.com"


@pytest.fixture
def started(tiers):  # noqa: F811
    """Start an app with ``env`` over the process environment, and give a
    client of ``base_url`` from the address ``peer``."""
    with ExitStack() as stack:

        def start(
            base_url="https://localhost:8000",
            store=None,
            peer="192.0.2.50",
            **env,
        ):
            store = memory_store() if store is None else store
            app = create_app(
                startup_for(tiers), Workspace(store=store), env={**os.environ, **env}
            )
            client = TestClient(app, base_url=base_url, client=(peer, 50000))
            return stack.enter_context(client), store

        yield start


class TestTheHostCheck:
    def test_the_default_origin_accepts_only_localhost(self, started):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        assert client.get("/setup").status_code == 200
        refused = client.get("/setup", headers={"Host": "127.0.0.1:8000"})
        assert refused.status_code == 400

    def test_an_origin_accepts_only_its_host(self, started):
        client, _ = started(EXAMPLE, **{PUBLIC_ORIGIN_VAR: EXAMPLE})
        assert client.get("/setup").status_code == 200
        assert client.get("/setup", headers={"Host": "localhost"}).status_code == 400

    def test_no_forwarded_header_sets_the_host_or_the_scheme(self, started):
        client, _ = started(EXAMPLE, **{PUBLIC_ORIGIN_VAR: EXAMPLE})
        forwarded = {
            "Host": "evil.example.net",
            "X-Forwarded-Host": "katra.example.com",
            "X-Forwarded-Proto": "https",
        }
        assert client.get("/setup", headers=forwarded).status_code == 400

    def test_the_passkey_options_name_the_origin_host_whatever_the_headers(
        self, started
    ):
        client, _ = started(
            EXAMPLE, **{PUBLIC_ORIGIN_VAR: EXAMPLE, "KATRA_SETUP_CODE": CODE}
        )
        options = client.post(
            "/setup/options",
            json={"code": CODE, "name": "Ada"},
            headers={**SAME_ORIGIN, "X-Forwarded-Host": "evil.example.net"},
        )
        assert options.json()["rp"]["id"] == "katra.example.com"


class TestTheHealthCheck:
    def test_it_needs_no_credential_and_no_setup(self, started):
        client, _ = started()
        answer = client.get("/healthz")
        assert (answer.status_code, answer.json()) == (200, {"status": "ok"})

    @pytest.mark.parametrize("host", ["10.1.2.3:8000", "katra-1.internal"])
    def test_it_passes_the_host_check(self, started, host):
        client, _ = started()
        assert client.get("/healthz", headers={"Host": host}).status_code == 200


class TestHsts:
    def test_each_response_of_an_https_origin_carries_it(self, started):
        client, _ = started(EXAMPLE, **{PUBLIC_ORIGIN_VAR: EXAMPLE})
        for answer in (
            client.get("/healthz"),
            client.get("/setup"),
            client.get("/workspace/runs"),
            client.get("/setup", headers={"Host": "localhost"}),
        ):
            assert answer.headers["Strict-Transport-Security"] == HSTS
            assert "preload" not in answer.headers["Strict-Transport-Security"]

    def test_an_http_origin_sends_none(self, started):
        client, _ = started()
        assert "Strict-Transport-Security" not in client.get("/healthz").headers


class TestThePagesRefuseAFrame:
    @pytest.mark.parametrize("path", ["/setup", "/login"])
    def test_each_page_sends_frame_ancestors_none(self, started, path):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        if path == "/login":
            set_up(client)
        answer = client.get(path, headers={"Accept": "text/html"})
        assert answer.status_code == 200
        assert "frame-ancestors 'none'" in answer.headers["Content-Security-Policy"]

    @pytest.mark.parametrize(
        ("path", "status"), [("/login/callback", 400), ("/logged-out", 200)]
    )
    def test_each_oidc_page_sends_frame_ancestors_none(self, started, path, status):
        client, _ = started(KATRA_SETUP_CODE=CODE)
        set_up(client)
        answer = client.get(path, headers={"Accept": "text/html"})
        assert answer.status_code == status
        assert "frame-ancestors 'none'" in answer.headers["Content-Security-Policy"]


class TestTheClientAddress:
    """The rate limit counts the client behind a listed proxy, not the proxy."""

    def refuse(self, client, forwarded):
        return client.post(
            "/setup/options",
            json={"code": "x" * 40, "name": "E"},
            headers={**SAME_ORIGIN, "X-Forwarded-For": forwarded},
        )

    def test_a_listed_proxy_counts_each_client_apart(self, started):
        client, _ = started(
            peer="10.0.0.1", KATRA_SETUP_CODE=CODE, **{TRUSTED_PROXIES_VAR: "10.0.0.1"}
        )
        for _ in range(10):
            assert self.refuse(client, "198.51.100.1").status_code == 400
        assert self.refuse(client, "198.51.100.1").status_code == 429
        assert self.refuse(client, "198.51.100.2").status_code == 400

    def test_a_peer_that_is_not_listed_counts_as_itself(self, started):
        client, _ = started(peer="10.0.0.1", KATRA_SETUP_CODE=CODE)
        for at in range(10):
            assert self.refuse(client, f"198.51.100.{at}").status_code == 400
        assert self.refuse(client, "198.51.100.99").status_code == 429


class TestTheStart:
    def test_a_wrong_network_setting_stops_the_start(self, tiers):  # noqa: F811
        with pytest.raises(NetworkConfigError, match=TLS_CERT_FILE_VAR):
            create_app(
                startup_for(tiers),
                Workspace(store=memory_store()),
                env={**os.environ, PUBLIC_ORIGIN_VAR: EXAMPLE, BIND_VAR: "0.0.0.0"},
            )

    @pytest.mark.parametrize(
        ("bind", "https", "warned"),
        [
            ("0.0.0.0", False, True),
            ("::", False, True),
            ("127.0.0.1", False, False),
            ("::1", False, False),
            ("0.0.0.0", True, False),
            ("127.0.0.1", True, False),
        ],
    )
    def test_plain_http_off_loopback_logs_a_warning(
        self,
        tiers,  # noqa: F811
        tmp_path,
        caplog,
        bind,
        https,
        warned,
    ):
        """The start warns where the bind is not loopback and the origin is
        ``http``, because the app cannot see on which host addresses Docker
        publishes the port (ADR 0141)."""
        env = {**os.environ, BIND_VAR: bind}
        if https:
            env[PUBLIC_ORIGIN_VAR] = EXAMPLE
            if bind == "0.0.0.0":
                env.update(tls_files(tmp_path, "katra.example.com"))
        with caplog.at_level(logging.WARNING, logger="webapp"):
            create_app(startup_for(tiers), Workspace(store=memory_store()), env=env)
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
            and "127.0.0.1 only" in record.getMessage()
        ]
        assert len(warnings) == int(warned)
        if warned:
            assert bind in warnings[0]
            assert "http://localhost:8000" in warnings[0]

    @pytest.mark.parametrize(
        ("bind", "warned"), [("0.0.0.0", True), ("127.0.0.1", False)]
    )
    def test_platform_termination_off_loopback_logs_a_warning(
        self,
        tiers,  # noqa: F811
        caplog,
        bind,
        warned,
    ):
        """With ``KATRA_TLS_TERMINATION=platform`` on a bind that is not
        loopback, the start warns that the app serves plain ``http`` on the
        port, and names the setting and the bind (ADR 0177)."""
        env = {
            **os.environ,
            BIND_VAR: bind,
            PUBLIC_ORIGIN_VAR: EXAMPLE,
            TLS_TERMINATION_VAR: "platform",
        }
        with caplog.at_level(logging.WARNING, logger="webapp"):
            create_app(startup_for(tiers), Workspace(store=memory_store()), env=env)
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
            and TLS_TERMINATION_VAR in record.getMessage()
        ]
        assert len(warnings) == int(warned)
        if warned:
            assert bind in warnings[0]
            assert "plain http" in warnings[0]


#: The settings of a start on a new host.
NEW_HOST = {PUBLIC_ORIGIN_VAR: EXAMPLE, "KATRA_SETUP_CODE": CODE}


class TestThePasskeysOfTheHost:
    """A passkey logs in and counts for the guard only on the host of the
    Public Origin (ADR 0154)."""

    def test_an_administrator_of_the_old_host_does_not_count(self, started):
        old, store = started(KATRA_SETUP_CODE=CODE)
        set_up(old)
        new, _ = started(EXAMPLE, store=store, **NEW_HOST)
        page = new.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert (page.status_code, page.headers["location"]) == (303, "/setup")

    def test_a_passkey_of_the_old_host_does_not_log_in(self, started):
        old, store = started(KATRA_SETUP_CODE=CODE)
        device = set_up(old)
        new, _ = started(EXAMPLE, store=store, **NEW_HOST)
        set_up(new, device=Authenticator(origin=EXAMPLE, rp_id="katra.example.com"))
        moved = Authenticator(
            origin=EXAMPLE,
            rp_id="katra.example.com",
            key=device.key,
            credential_id=device.credential_id,
            user_handle=device.user_handle,
        )
        assert log_in(new, moved).status_code == 400


class TestASetupCodeOfAnotherHost:
    """A Setup Code that a start on another host opened does not work on a
    host where an administrator can log in (ADR 0138)."""

    def closed(self, client) -> None:
        assert start_setup(client).status_code == 400
        page = client.get("/setup", follow_redirects=False)
        assert (page.status_code, page.headers["location"]) == (303, "/login")

    def test_a_start_on_the_first_host_again_deletes_the_digest(self, started):
        first, store = started(KATRA_SETUP_CODE=CODE)
        set_up(first)
        started(EXAMPLE, store=store, **NEW_HOST)
        assert rows(store, select(install.c.setup_code_sha256)) != [(None,)]
        again, _ = started(store=store)
        assert rows(store, select(install.c.setup_code_sha256)) == [(None,)]
        self.closed(again)

    def test_an_app_of_the_first_host_that_still_runs_refuses_it(self, started):
        first, store = started(KATRA_SETUP_CODE=CODE)
        set_up(first)
        new, _ = started(EXAMPLE, store=store, **NEW_HOST)
        self.closed(first)
        assert new.get("/setup").status_code == 200


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class TestTheServer:
    def test_the_server_binds_the_setting_and_reads_no_proxy_header(self, tiers):  # noqa: F811
        app = create_app(
            startup_for(tiers),
            Workspace(store=memory_store()),
            env={**os.environ, BIND_VAR: "0.0.0.0", PORT_VAR: "9123"},
        )
        config = server_config(app, app.state.access.network)
        config.load()
        assert (config.host, config.port, config.proxy_headers) == (
            "0.0.0.0",
            9123,
            False,
        )
        assert config.ssl is None

    def test_the_app_serves_tls_1_2_or_later_itself(self, tiers, tmp_path):  # noqa: F811
        port = free_port()
        files = tls_files(tmp_path, "localhost")
        app = create_app(
            startup_for(tiers),
            Workspace(store=memory_store()),
            env={
                **os.environ,
                **files,
                PORT_VAR: str(port),
                PUBLIC_ORIGIN_VAR: f"https://localhost:{port}",
            },
        )
        server = uvicorn.Server(server_config(app, app.state.access.network))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + HANG_SECONDS
            while not server.started:
                assert time.monotonic() < deadline, "the app did not start"
                time.sleep(0.05)
            trusted = ssl.create_default_context(cafile=files[TLS_CERT_FILE_VAR])
            with (
                socket.create_connection(
                    ("127.0.0.1", port), timeout=HANG_SECONDS
                ) as raw,
                trusted.wrap_socket(raw, server_hostname="localhost") as tls,
            ):
                tls.sendall(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
                answer = tls.recv(4096)
                version = tls.version()
            assert answer.startswith(b"HTTP/1.1 200")
            assert HSTS.encode() in answer
            assert version in ("TLSv1.2", "TLSv1.3")
            assert server.config.ssl.minimum_version == ssl.TLSVersion.TLSv1_2
        finally:
            server.should_exit = True
            thread.join(5)


class TestTheV1ClientAddress:
    """``/v1`` reads the same trusted proxy list from the process environment."""

    def client(self, monkeypatch, proxies: str | None) -> TestClient:
        if proxies is not None:
            monkeypatch.setenv(TRUSTED_PROXIES_VAR, proxies)
        built, _ = make_client()
        return TestClient(built.app, client=("10.0.0.1", 50000))

    def refused(self, client, forwarded: str) -> int:
        return client.get(
            "/v1/jobs/job-x",
            headers={**auth("forged-token"), "X-Forwarded-For": forwarded},
        ).status_code

    def test_a_listed_proxy_counts_each_client_apart(self, monkeypatch):
        client = self.client(monkeypatch, "10.0.0.0/8")
        for _ in range(LIMITS["v1"].calls):
            assert self.refused(client, "198.51.100.1") == 401
        assert self.refused(client, "198.51.100.1") == 429
        assert self.refused(client, "198.51.100.2") == 401

    @pytest.mark.parametrize(
        ("method", "path"), [("GET", "/v1/jobs/job-x"), ("POST", "/v1/account/link")]
    )
    def test_a_request_with_no_bearer_counts_nothing(self, monkeypatch, method, path):
        """A page of another site can send such a request from a visitor's
        address, and it guesses at no credential (ADR 0151)."""
        client = self.client(monkeypatch, None)
        for _ in range(LIMITS["v1"].calls + 1):
            answer = client.request(method, path, json={"code": "x"})
            assert answer.status_code == 401
        assert self.refused(client, "198.51.100.1") == 401

    def test_a_request_with_no_bearer_from_a_limited_address_gets_429(
        self, monkeypatch
    ):
        """The rate limit of an address runs before the credential check, so a
        request with no bearer from an address that the limit holds gets
        ``429``."""
        client = self.client(monkeypatch, None)
        for _ in range(LIMITS["v1"].calls):
            refused = client.get("/v1/jobs/job-x", headers=auth("forged-token"))
            assert refused.status_code == 401

        answer = client.get("/v1/jobs/job-x")

        assert answer.status_code == 429
        assert "Retry-After" in answer.headers

    def test_a_list_that_trusts_everyone_stops_the_start(self, monkeypatch):
        with pytest.raises(NetworkConfigError, match=TRUSTED_PROXIES_VAR):
            self.client(monkeypatch, "::/0")
