"""The identity sources of the Sign-in page: the save of an OIDC source and its checks,
the client secret, the test login and the limit of one source for people
(ADRs 0137, 0144, 0150, 0154).

The ``web`` fixture serves the web app over a new store and the local
provider of :mod:`tests.oidc_provider`, logged in as the seeded administrator
``operator`` through a passkey.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from katra import secret_key
from katra.config_files import SETTINGS_DIR_VAR
from katra.secret_key import CLIENT_SECRET_FIELD, decrypt, generate_key, load_keys
from katra.sql_store import accounts as accounts_table
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import sessions as sessions_table
from tests.factories import memory_store, refuse_to_make_a_key
from tests.oidc_provider import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeProvider
from tests.test_login import rows, write
from tests.test_machine_accounts import SAME_ORIGIN, SECURE, events
from tests.test_webapp import startup_for, tiers  # noqa: F401
from webapp.client_files import GOOGLE_ISSUER
from webapp.main import create_app
from webapp.workspace import Workspace


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def settings_dir(tmp_path, monkeypatch):
    """A settings directory of the test's own, where the save of a client
    secret makes ``secret.key``."""
    monkeypatch.setenv(SETTINGS_DIR_VAR, str(tmp_path))
    return tmp_path


@pytest.fixture
def web(tiers, provider, settings_dir):  # noqa: F811
    store = memory_store()
    app = create_app(
        startup_for(tiers), Workspace(store=store), sources=provider.requests()
    )
    with TestClient(app, base_url=SECURE) as client:
        yield client, store


def source_body(**changes) -> dict:
    body = {
        "name": "Company login",
        "logs_people_in": True,
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }
    body.update(changes)
    return {name: value for name, value in body.items() if value is not None}


def add_source(client, **changes):
    return client.post(
        "/identity-sources", json=source_body(**changes), headers=SAME_ORIGIN
    )


def oidc_rows(store):
    return rows(
        store,
        select(identity_sources_table).where(identity_sources_table.c.kind == "oidc"),
    )


def listed(client) -> list[dict]:
    answer = client.get("/identity-sources/list")
    assert answer.status_code == 200, answer.text
    return answer.json()["sources"]


class TestTheSave:
    def test_a_new_source_is_off_unconfirmed_and_invitation_only(self, web, provider):
        client, store = web
        made = add_source(client)
        assert made.status_code == 201, made.text
        [row] = oidc_rows(store)
        assert (row.enabled, row.confirmed_at, row.admits) == (
            False,
            None,
            "invitation",
        )
        assert row.jwks_url == f"{ISSUER}/jwks"
        assert "identity_source_created" in events(store)
        assert provider.paths() == ["/.well-known/openid-configuration", "/jwks"]

    def test_the_client_secret_is_aes_gcm_under_the_secret_key(self, web, settings_dir):
        client, store = web
        add_source(client)
        [row] = oidc_rows(store)
        assert CLIENT_SECRET.encode() not in row.client_secret
        keys = load_keys({SETTINGS_DIR_VAR: str(settings_dir)})
        assert keys.current is not None
        plain = decrypt(keys.current, row.id, CLIENT_SECRET_FIELD, row.client_secret)
        assert plain == CLIENT_SECRET

    def test_a_key_file_that_no_save_published_encrypts_the_secret(
        self, web, settings_dir
    ):
        """A ``secret.key`` that the process did not load, as a failed first
        save of a vendor key leaves it, encrypts the client secret (#2464,
        F7)."""
        client, store = web
        made = generate_key(settings_dir / "secret.key")
        assert add_source(client).status_code == 201
        [row] = oidc_rows(store)
        plain = decrypt(made, row.id, CLIENT_SECRET_FIELD, row.client_secret)
        assert plain == CLIENT_SECRET
        assert (settings_dir / "secret.key").read_bytes() == made.material

    def test_a_key_file_that_fails_its_rules_refuses_the_source(
        self, web, settings_dir
    ):
        client, store = web
        (settings_dir / "secret.key").write_bytes(b"short")
        (settings_dir / "secret.key").chmod(0o600)
        refused = add_source(client)
        assert refused.status_code == 422, refused.text
        assert "32 bytes" in refused.json()["message"]
        assert oidc_rows(store) == []

    def test_a_key_that_cannot_be_written_names_the_reason(self, web, monkeypatch):
        """The words are those of the Settings save (``key_not_made``)."""

        monkeypatch.setattr(secret_key, "generate_key", refuse_to_make_a_key)
        client, store = web
        refused = add_source(client)
        assert refused.status_code == 500, refused.text
        assert refused.json()["message"] == (
            "The secret key could not be made: Permission denied"
        )
        assert oidc_rows(store) == []

    def test_the_page_never_shows_the_secret(self, web):
        client, _ = web
        add_source(client)
        answer = client.get("/identity-sources/list")
        assert CLIENT_SECRET not in answer.text
        [shown] = [item for item in listed(client) if item["kind"] == "oidc"]
        assert shown["secret_set"] is True
        assert shown["secret_changed_at"]

    @pytest.mark.parametrize(
        ("changes", "words"),
        [
            ({"issuer": "https://idp.test/other"}, "another issuer"),
            ({"code_challenge_methods_supported": ["plain"]}, "S256"),
            ({"jwks_uri": "https://idp.test/none"}, "signing keys"),
        ],
    )
    def test_a_failed_discovery_check_changes_nothing(
        self, web, provider, changes, words
    ):
        client, store = web
        provider.metadata_changes = changes
        made = add_source(client)
        assert made.status_code == 422, made.text
        assert words in made.json()["message"]
        assert oidc_rows(store) == []
        assert "identity_source_created" not in events(store)

    @pytest.mark.parametrize(
        "changes", [{"alg": "ES256"}, {"use": "enc"}, {"kty": "EC"}]
    )
    def test_a_jwks_with_no_rs256_signing_key_changes_nothing(
        self, web, provider, changes
    ):
        client, store = web
        provider.key_changes = changes
        made = add_source(client)
        assert made.status_code == 422, made.text
        assert "signing keys" in made.json()["message"]
        assert oidc_rows(store) == []

    def test_the_save_sends_one_pushed_authorization_request(self, web, provider):
        client, _ = web
        provider.par = True
        assert add_source(client).status_code == 201
        assert provider.paths().count("/par") == 1
        [par] = [request for request in provider.seen if request.url.path == "/par"]
        assert par.headers["authorization"].startswith("Basic ")

    def test_a_refused_pushed_authorization_request_changes_nothing(
        self, web, provider
    ):
        client, store = web
        provider.par = True
        made = add_source(client, client_secret="a-wrong-secret")
        assert made.status_code == 422
        assert "client secret" in made.json()["message"]
        assert oidc_rows(store) == []

    @pytest.mark.parametrize("path", ["/.well-known/openid-configuration", "/jwks"])
    def test_a_deeply_nested_answer_is_a_failed_check(self, web, provider, path):
        """A body of nested arrays makes the JSON reader raise
        ``RecursionError``; the save names a failed check."""
        client, store = web
        provider.raw[path] = ("application/json", b"[" * 200_000)
        made = add_source(client)
        assert made.status_code == 422, made.text
        assert oidc_rows(store) == []

    def test_client_secret_post_sends_the_secret_in_the_body(self, web, provider):
        client, store = web
        provider.par = True
        provider.metadata_changes = {
            "token_endpoint_auth_methods_supported": ["client_secret_post"]
        }
        made = add_source(client)
        assert made.status_code == 201, made.text
        [par] = [request for request in provider.seen if request.url.path == "/par"]
        assert "authorization" not in par.headers
        assert b"client_secret=" in par.content
        assert oidc_rows(store)[0].token_endpoint_auth_method == "client_secret_post"

    @pytest.mark.parametrize(
        ("stated", "stored"),
        [
            (None, "client_secret_basic"),
            (["client_secret_basic"], "client_secret_basic"),
            (["private_key_jwt", "client_secret_post"], "client_secret_post"),
            (
                ["client_secret_post", "client_secret_basic"],
                "client_secret_basic",
            ),
        ],
    )
    def test_the_save_takes_the_client_method_from_discovery(
        self, web, provider, stated, stored
    ):
        """The save stores the first method of ``TokenAuthMethod`` that the
        provider states, and ``client_secret_basic`` where it states no list
        (ADR 0168)."""
        client, store = web
        provider.metadata_changes = {"token_endpoint_auth_methods_supported": stated}
        assert add_source(client).status_code == 201
        assert oidc_rows(store)[0].token_endpoint_auth_method == stored

    @pytest.mark.parametrize("stated", [["private_key_jwt"], [], "client_secret_basic"])
    def test_a_provider_with_no_method_of_katra_refuses_a_web_client(
        self, web, provider, stated
    ):
        client, store = web
        provider.metadata_changes = {"token_endpoint_auth_methods_supported": stated}
        made = add_source(client)
        assert made.status_code == 422, made.text
        assert "client authentication" in made.json()["message"]
        assert oidc_rows(store) == []

    def test_a_source_that_only_checks_v1_tokens_needs_no_client_method(
        self, web, provider
    ):
        client, store = web
        provider.metadata_changes = {
            "token_endpoint_auth_methods_supported": ["private_key_jwt"]
        }
        made = add_source(
            client,
            logs_people_in=False,
            client_id=None,
            client_secret=None,
            api_audience="katra-api",
        )
        assert made.status_code == 201, made.text
        assert oidc_rows(store)[0].token_endpoint_auth_method is None

    def test_a_body_that_names_a_client_method_is_refused(self, web):
        """Code decides the method, so a body that names one is refused."""
        client, store = web
        made = add_source(client, token_endpoint_auth_method="client_secret_post")
        assert made.status_code == 400
        assert oidc_rows(store) == []

    def test_a_source_that_only_checks_v1_tokens_is_off_at_the_save(self, web):
        """The administrator turns it on with one click and no test login."""
        client, store = web
        made = add_source(
            client,
            logs_people_in=False,
            client_id=None,
            client_secret=None,
            api_audience="katra-api",
        )
        assert made.status_code == 201, made.text
        [row] = oidc_rows(store)
        assert (row.enabled, row.client_id, row.api_audience) == (
            False,
            None,
            "katra-api",
        )
        turned = client.put(
            f"/identity-sources/{row.id}/status",
            json={"enabled": True},
            headers=SAME_ORIGIN,
        )
        assert turned.status_code == 200, turned.text
        assert oidc_rows(store)[0].enabled is True

    def test_an_api_audience_equal_to_the_client_id_is_refused(self, web):
        """An ID Token for the web client would then pass as a ``/v1`` token
        (ADR 0146)."""
        client, store = web
        made = add_source(client, api_audience=CLIENT_ID)
        assert made.status_code == 400
        assert "API audience" in made.json()["message"]
        assert oidc_rows(store) == []

    def test_a_save_needs_a_recent_login(self, web):
        client, store = web
        write(
            store,
            update(sessions_table).values(
                login_at=datetime.now(UTC) - timedelta(minutes=20)
            ),
        )
        made = add_source(client)
        assert (made.status_code, made.json()["reason"]) == (401, "reauth-required")
        assert oidc_rows(store) == []

    @pytest.mark.member
    def test_a_member_cannot_see_or_change_a_source(self, web):
        client, store = web
        assert client.get("/identity-sources/list").status_code == 403
        assert add_source(client).status_code == 403
        assert oidc_rows(store) == []


def google_file(**changes) -> str:
    """The OAuth client JSON of a Google web application, with the client of
    :class:`~tests.oidc_provider.FakeProvider`."""
    web = {
        "client_id": CLIENT_ID,
        "project_id": "katra-test",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_secret": CLIENT_SECRET,
        "redirect_uris": [f"{SECURE}/login/callback"],
    } | changes
    return json.dumps({"web": web})


def file_body(text: str, **changes) -> dict:
    return {"name": "Google", "logs_people_in": True, "client_file": text} | changes


class TestAClientFile:
    """The add form reads the issuer, the client ID and the secret from the
    provider's Client File (ADR 0168)."""

    def test_a_google_file_makes_the_source(self, web, provider, settings_dir):
        client, store = web
        provider.issuer = GOOGLE_ISSUER
        made = client.post(
            "/identity-sources", json=file_body(google_file()), headers=SAME_ORIGIN
        )
        assert made.status_code == 201, made.text
        [row] = oidc_rows(store)
        assert (row.issuer, row.client_id, row.enabled) == (
            GOOGLE_ISSUER,
            CLIENT_ID,
            False,
        )
        keys = load_keys({SETTINGS_DIR_VAR: str(settings_dir)})
        assert keys.current is not None
        plain = decrypt(keys.current, row.id, CLIENT_SECRET_FIELD, row.client_secret)
        assert plain == CLIENT_SECRET

    @pytest.mark.parametrize(
        "typed",
        [
            {"issuer": ISSUER},
            {"client_id": CLIENT_ID},
            {"client_secret": CLIENT_SECRET},
        ],
    )
    def test_a_file_beside_a_typed_value_is_refused(self, web, provider, typed):
        client, store = web
        provider.issuer = GOOGLE_ISSUER
        made = client.post(
            "/identity-sources",
            json=file_body(google_file(), **typed),
            headers=SAME_ORIGIN,
        )
        assert made.status_code == 400
        assert "client file" in made.json()["message"]
        assert oidc_rows(store) == []
        assert provider.seen == []

    def test_a_file_of_another_shape_is_refused_without_its_secret(self, web):
        client, store = web
        text = json.dumps(
            {"installed": {"client_id": "x", "client_secret": "s3cr3t-v"}}
        )
        made = client.post(
            "/identity-sources", json=file_body(text), headers=SAME_ORIGIN
        )
        assert made.status_code == 400
        assert "The page takes three client files" in made.json()["message"]
        assert "s3cr3t-v" not in made.text
        assert oidc_rows(store) == []

    def test_the_file_values_pass_the_checks_of_a_typed_field(self, web):
        """A Keycloak file on an ``http`` server gives an ``http`` issuer,
        which the issuer field refuses."""
        client, store = web
        text = json.dumps(
            {
                "realm": "staff",
                "auth-server-url": "http://keycloak.test/",
                "resource": CLIENT_ID,
                "credentials": {"secret": CLIENT_SECRET},
            }
        )
        made = client.post(
            "/identity-sources", json=file_body(text), headers=SAME_ORIGIN
        )
        assert made.status_code == 400
        assert "https URL" in made.json()["message"]
        assert oidc_rows(store) == []


class TestAnEdit:
    def test_an_empty_secret_field_keeps_the_secret(self, web):
        client, store = web
        add_source(client)
        [before] = oidc_rows(store)
        changed = client.put(
            f"/identity-sources/{before.id}",
            json=source_body(name="Renamed", client_secret="", issuer=None),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [after] = oidc_rows(store)
        assert after.name == "Renamed"
        assert after.client_secret == before.client_secret
        assert "identity_source_changed" in events(store)

    def test_an_edit_takes_the_client_method_from_discovery_again(self, web, provider):
        client, store = web
        add_source(client)
        [row] = oidc_rows(store)
        provider.metadata_changes = {
            "token_endpoint_auth_methods_supported": ["client_secret_post"]
        }
        changed = client.put(
            f"/identity-sources/{row.id}",
            json=source_body(client_secret="", issuer=None),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        assert oidc_rows(store)[0].token_endpoint_auth_method == "client_secret_post"

    def test_an_edit_takes_no_client_file(self, web):
        """The issuer never changes, so an edit has no file to read."""
        client, store = web
        add_source(client)
        [row] = oidc_rows(store)
        changed = client.put(
            f"/identity-sources/{row.id}",
            json={"name": "Renamed", "client_file": google_file()},
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 400
        assert oidc_rows(store)[0].name == "Company login"

    def test_the_issuer_never_changes(self, web):
        client, store = web
        add_source(client)
        [row] = oidc_rows(store)
        changed = client.put(
            f"/identity-sources/{row.id}",
            json=source_body(issuer="https://idp.test/new"),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 400
        assert oidc_rows(store)[0].issuer == ISSUER

    def v1_source(self, client) -> str:
        made = add_source(
            client,
            logs_people_in=False,
            client_id=None,
            client_secret=None,
            api_audience="katra-api",
        )
        assert made.status_code == 201, made.text
        return made.json()["id"]

    def test_a_new_web_client_makes_the_source_wait_for_a_test_login(self, web):
        """A web client makes the source a source for people, which stays
        off until a test login (ADR 0154)."""
        client, store = web
        source_id = self.v1_source(client)
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(issuer=None, api_audience="katra-api"),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 200, changed.text
        [row] = oidc_rows(store)
        assert (row.client_id, row.enabled, row.confirmed_at) == (
            CLIENT_ID,
            False,
            None,
        )

    def test_a_new_web_client_with_no_secret_asks_for_the_secret(self, web):
        client, store = web
        source_id = self.v1_source(client)
        changed = client.put(
            f"/identity-sources/{source_id}",
            json=source_body(issuer=None, client_secret="", api_audience="katra-api"),
            headers=SAME_ORIGIN,
        )
        assert changed.status_code == 400
        assert "needs its secret" in changed.json()["message"]
        assert oidc_rows(store)[0].client_id is None


class TestAnUnreadableSecret:
    def test_it_takes_only_its_source_out_of_use(self, web, settings_dir):
        """A ciphertext that fails its check takes its source out of use, and
        the rest of the app works (ADR 0150)."""
        client, store = web
        add_source(client)
        [row] = oidc_rows(store)
        broken = bytearray(row.client_secret)
        broken[-1] ^= 1
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.id == row.id)
            .values(client_secret=bytes(broken)),
        )
        [shown] = [item for item in listed(client) if item["kind"] == "oidc"]
        assert shown["secret_unreadable"] is True
        assert client.get("/workspace/runs").status_code == 200
        started = client.post(
            f"/identity-sources/{row.id}/test-login", headers=SAME_ORIGIN
        )
        assert started.status_code == 409
        assert len(rows(store, select(accounts_table.c.owner_id))) == 1


class TestTheStart:
    def test_each_unreadable_secret_writes_an_error_line_and_a_record(
        self,
        tiers,  # noqa: F811
        provider,
        settings_dir,
        caplog,
    ):
        """At the start, a secret that fails its check takes only its source
        out of use, with one error line and one Audit Record of its own event
        (ADR 0150)."""
        store = memory_store()
        app = create_app(
            startup_for(tiers), Workspace(store=store), sources=provider.requests()
        )
        with TestClient(app, base_url=SECURE) as client:
            assert add_source(client).status_code == 201
        [row] = oidc_rows(store)
        broken = bytearray(row.client_secret)
        broken[-1] ^= 1
        write(
            store,
            update(identity_sources_table)
            .where(identity_sources_table.c.id == row.id)
            .values(client_secret=bytes(broken)),
        )
        again = create_app(
            startup_for(tiers), Workspace(store=store), sources=provider.requests()
        )
        with caplog.at_level("ERROR"), TestClient(again, base_url=SECURE) as client:
            assert client.get("/workspace/runs").status_code == 200
        assert "client_secret_changed_outside" in events(store)
        assert any(row.id in record.getMessage() for record in caplog.records)


class TestThePages:
    def test_the_page_shows_the_administration_banners_and_the_menu_link(self, web):
        client, _ = web
        page = client.get("/sign-in", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert 'id="sources"' in page.text
        assert 'href="/sign-in" aria-current="page"' in page.text

    def test_each_administration_page_shows_a_source_that_waits(self, web):
        client, _ = web
        add_source(client)
        for path in ("/accounts", "/sign-in", "/settings"):
            page = client.get(path, headers={"Accept": "text/html"})
            assert "New identity sources that wait for a test login: 1." in page.text, (
                path
            )

    @pytest.mark.parametrize(
        ("changes", "waits"),
        [
            ({}, 1),
            (
                {
                    "logs_people_in": False,
                    "client_id": None,
                    "client_secret": None,
                    "api_audience": "katra-api",
                },
                0,
            ),
        ],
    )
    def test_the_page_marks_only_a_source_for_people_that_waits(
        self, web, changes, waits
    ):
        """A source that only checks ``/v1`` tokens has no test login, so it
        never waits for one; the passkey source never does either."""
        client, _ = web
        assert add_source(client, **changes).status_code == 201
        marked = {item["kind"]: item["waits_for_test_login"] for item in listed(client)}
        assert marked == {"passkey": False, "oidc": bool(waits)}
        page = client.get("/accounts", headers={"Accept": "text/html"})
        banner = f"New identity sources that wait for a test login: {waits}."
        assert (banner in page.text) is bool(waits)

    @pytest.mark.member
    def test_a_member_sees_no_link_to_the_page(self, web):
        client, _ = web
        page = client.get("/account", headers={"Accept": "text/html"})
        assert 'href="/sign-in"' not in page.text

    def test_the_login_page_shows_the_providers_before_the_passkey(self, web):
        client, _ = web
        page = client.get("/login").text
        assert page.index('id="providers"') < page.index('id="login"')

    def test_the_login_page_lists_only_a_source_that_logs_people_in(self, web):
        client, _ = web
        add_source(client)
        assert client.get("/login/sources").json() == {"sources": []}
