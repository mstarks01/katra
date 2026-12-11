"""The Deployment Settings in the job store, their revision and the stored
secrets (ADRs 0150, 0153, 0154), at the seam of the ``sql`` store."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select

from katra.audit import Actor, AuditEntry
from katra.secret_key import SecretKey, decrypt, encrypt, key_id_of
from katra.settings_rows import KeyMismatch, SettingsConflict
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import identity_sources as identity_sources_table
from katra.sql_store import install
from tests.factories import memory_store
from tests.oidc_provider import ENDPOINTS
from tests.test_login import rows

KEY = SecretKey(bytes(range(32)))
NEW = SecretKey(bytes(range(1, 33)))
VAR = "KATRA_ANTHROPIC_API_KEY_FILE"


def run(awaitable):
    return asyncio.run(awaitable)


def entry(**detail) -> AuditEntry:
    return AuditEntry(
        event="settings_changed", outcome="allowed", actor=Actor(), detail=detail
    )


def sealed(key: SecretKey = KEY, text: str = "sk-1") -> bytes:
    return encrypt(key, VAR, "ciphertext", text)


@pytest.fixture
def store():
    return memory_store()


class TestASave:
    def test_it_writes_the_rows_and_increases_the_revision(self, store):
        settings = store.settings

        revision, audit = run(
            settings.save(
                0,
                {"KATRA_TIMEOUT_MS": "1000", VAR: sealed()},
                entry=entry(changes={"KATRA_TIMEOUT_MS": "set"}),
            )
        )

        stored = run(settings.read())
        assert (revision, stored.revision) == (1, 1)
        assert stored.values == {"KATRA_TIMEOUT_MS": "1000"}
        assert decrypt(KEY, VAR, "ciphertext", stored.ciphertexts[VAR]) == "sk-1"
        assert [row.entry.event for row in audit] == ["settings_changed"]
        assert rows(store, select(audit_records_table.c.event)) == [
            ("settings_changed",)
        ]

    def test_a_save_with_no_entry_writes_no_record(self, store):
        """A save with no entry writes the rows and no Audit Record, also
        where it changes the display name."""
        changes = {"KATRA_BRAND_NAME": "Acme Security"}
        _, audit = run(store.settings.save(0, changes, entry=None))
        assert audit == []
        assert rows(store, select(audit_records_table.c.event)) == []

    def test_a_none_removes_the_row(self, store):
        settings = store.settings
        run(settings.save(0, {"KATRA_TIMEOUT_MS": "1000"}, entry=entry()))

        run(settings.save(1, {"KATRA_TIMEOUT_MS": None}, entry=entry()))

        assert run(settings.read()).values == {}
        assert run(settings.revision()) == 2

    def test_a_stale_revision_changes_nothing(self, store):
        settings = store.settings
        run(settings.save(0, {"KATRA_TIMEOUT_MS": "1000"}, entry=entry()))

        with pytest.raises(SettingsConflict):
            run(settings.save(0, {"KATRA_TIMEOUT_MS": "5"}, entry=entry()))

        stored = run(settings.read())
        assert (stored.revision, stored.values) == (1, {"KATRA_TIMEOUT_MS": "1000"})
        assert len(rows(store, select(audit_records_table))) == 1


class TestTheKeyId:
    def test_the_first_ciphertext_writes_the_key_id(self, store):
        settings = store.settings
        assert run(settings.read()).key_id is None

        run(settings.save(0, {VAR: sealed()}, entry=entry()))

        assert run(settings.read()).key_id == KEY.key_id

    def test_a_ciphertext_of_another_key_is_refused(self, store):
        settings = store.settings
        run(settings.save(0, {VAR: sealed()}, entry=entry()))

        with pytest.raises(KeyMismatch):
            run(settings.save(1, {VAR: sealed(NEW)}, entry=entry()))

        stored = run(settings.read())
        assert (stored.revision, stored.key_id) == (1, KEY.key_id)
        assert key_id_of(stored.ciphertexts[VAR]) == KEY.key_id

    def test_the_ciphertexts_of_two_keys_are_refused(self, store):
        """The ID that each ciphertext carries decides, so no caller can name
        one key ID for the ciphertexts of two keys."""
        settings = store.settings
        other = "KATRA_OPENAI_API_KEY_FILE"
        changes = {VAR: sealed(), other: encrypt(NEW, other, "ciphertext", "sk-2")}

        with pytest.raises(KeyMismatch):
            run(settings.save(0, changes, entry=entry()))

        stored = run(settings.read())
        assert (stored.revision, stored.key_id, stored.ciphertexts) == (0, None, {})

    def test_a_save_with_no_ciphertext_needs_no_key(self, store):
        settings = store.settings
        run(settings.save(0, {VAR: sealed()}, entry=entry()))

        run(settings.save(1, {"KATRA_TIMEOUT_MS": "5"}, entry=entry()))

        assert run(settings.revision()) == 2


def add_source(store, secret: bytes | None) -> None:
    async def add():
        async with store._transaction(writes=True) as connection:
            await connection.execute(
                insert(identity_sources_table).values(
                    id="src-1",
                    kind="oidc",
                    admits="invitation",
                    enabled=True,
                    name="Example",
                    issuer="https://id.example.com",
                    client_id="katra",
                    client_secret=secret,
                    token_endpoint_auth_method="client_secret_basic",
                    endpoints=ENDPOINTS,
                    jwks_url="https://id.example.com/jwks",
                    created_at=datetime.now(UTC),
                )
            )

    run(add())


class TestAKeyChange:
    def test_it_re_encrypts_each_row_and_writes_one_record(self, store):
        settings = store.settings
        run(settings.save(0, {VAR: sealed()}, entry=entry()))
        add_source(store, encrypt(KEY, "src-1", "client_secret", "cs-1"))

        audit = run(settings.rotate(KEY, NEW))

        stored = run(settings.read())
        assert (stored.revision, stored.key_id) == (1, NEW.key_id)
        assert decrypt(NEW, VAR, "ciphertext", stored.ciphertexts[VAR]) == "sk-1"
        [secret] = rows(store, select(identity_sources_table.c.client_secret))
        assert decrypt(NEW, "src-1", "client_secret", secret[0]) == "cs-1"
        assert [row.entry.event for row in audit] == ["secret_key_rotated"]
        assert audit[0].entry.detail == {"count": 2}

    def test_a_store_already_on_the_new_key_changes_nothing(self, store):
        settings = store.settings
        run(settings.save(0, {VAR: sealed(NEW)}, entry=entry()))

        assert run(settings.rotate(KEY, NEW)) == []
        assert len(rows(store, select(audit_records_table))) == 1


class TestTheReset:
    def test_it_clears_each_secret_and_the_key_id_with_one_record(self, store):
        settings = store.settings
        run(
            settings.save(
                0,
                {VAR: sealed(), "KATRA_TIMEOUT_MS": "5"},
                entry=entry(),
            )
        )
        add_source(store, encrypt(KEY, "src-1", "client_secret", "cs-1"))

        audit = run(settings.reset_secrets(Actor()))

        stored = run(settings.read())
        assert (stored.values, stored.ciphertexts) == ({"KATRA_TIMEOUT_MS": "5"}, {})
        assert (stored.key_id, stored.revision) == (None, 2)
        assert rows(store, select(identity_sources_table.c.client_secret)) == [(None,)]
        [row] = audit
        assert (row.entry.event, row.entry.detail) == (
            "secrets_reset",
            {"vendor_keys": [VAR], "client_secrets": 1},
        )
        assert "sk-1" not in json.dumps(row.entry.detail)
        assert rows(store, select(install.c.secret_key_id)) == [(None,)]
