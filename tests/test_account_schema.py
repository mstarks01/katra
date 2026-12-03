"""The account tables of revision 0001 (#2428, ADRs 0145, 0153, 0154): each
table, each constraint and the delete rule of each foreign key, on a
database that the migration made."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from tests.oidc_provider import ENDPOINTS
from tests.sql_stores import migrate

#: Each table of the first release.
TABLES = {
    "accounts",
    "api_keys",
    "audit_records",
    "controls",
    "deployment_settings",
    "framework_restrictions",
    "group_roles",
    "identity_sources",
    "install",
    "invitations",
    "job_events",
    "jobs",
    "link_codes",
    "login_records",
    "owner_files",
    "passkeys",
    "principals",
    "restriction_accounts",
    "restriction_teams",
    "sessions",
    "team_members",
    "teams",
    "usage_rows",
}

#: The delete rule of each foreign key, by table, column and referred table.
DELETE_RULES = {
    ("accounts", "bound_source_id", "identity_sources"): "SET NULL",
    ("group_roles", "source_id", "identity_sources"): "CASCADE",
    ("principals", "owner_id", "accounts"): "CASCADE",
    ("principals", "source_id", "identity_sources"): "CASCADE",
    ("passkeys", "principal_id", "principals"): "CASCADE",
    ("sessions", "owner_id", "accounts"): "CASCADE",
    ("sessions", "principal_id", "principals"): "CASCADE",
    ("sessions", "passkey_id", "passkeys"): "CASCADE",
    ("invitations", "source_id", "identity_sources"): "CASCADE",
    ("invitations", "created_by", "accounts"): "SET NULL",
    ("link_codes", "owner_id", "accounts"): "CASCADE",
    ("link_codes", "created_by", "accounts"): "SET NULL",
    ("login_records", "source_id", "identity_sources"): "CASCADE",
    ("login_records", "invitation_digest", "invitations"): "CASCADE",
    ("login_records", "link_code_digest", "link_codes"): "CASCADE",
    ("login_records", "link_session", "sessions"): "CASCADE",
    ("api_keys", "owner_id", "accounts"): "CASCADE",
    ("team_members", "team_id", "teams"): "CASCADE",
    ("team_members", "owner_id", "accounts"): "CASCADE",
    ("restriction_teams", "framework", "framework_restrictions"): "CASCADE",
    ("restriction_teams", "team_id", "teams"): "CASCADE",
    ("restriction_accounts", "framework", "framework_restrictions"): "CASCADE",
    ("restriction_accounts", "owner_id", "accounts"): "CASCADE",
    ("jobs", "owner_id", "accounts"): "CASCADE",
    ("job_events", "job_id", "jobs"): "CASCADE",
    ("owner_files", "owner_id", "accounts"): "CASCADE",
    ("controls", "owner_id", "accounts"): "CASCADE",
}

NOW = "2026-11-29 00:00:00"


@pytest.fixture(scope="module")
def database(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("schema") / "jobs.db"
    migrate(path)
    return path


@pytest.fixture
def db(database: Path, tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A copy of the migrated database, with foreign keys on."""
    copy = tmp_path / "jobs.db"
    copy.write_bytes(database.read_bytes())
    connection = sqlite3.connect(copy, isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    yield connection
    connection.close()


def source(db, source_id="s1", kind="passkey", **columns) -> None:
    values = {"id": source_id, "kind": kind, "admits": "invitation", "enabled": 1}
    values |= {"name": "Source", "created_at": NOW} | columns
    insert(db, "identity_sources", values)


def two_passkey_sources(db) -> None:
    source(db)
    source(db, "s2")


def account(db, owner_id="a1", kind="person", role="member") -> None:
    insert(
        db,
        "accounts",
        {
            "owner_id": owner_id,
            "kind": kind,
            "role": role,
            "name": owner_id,
            "made_by_recovery": 0,
            "created_at": NOW,
        },
    )


def insert(db, table: str, values: dict) -> None:
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    db.execute(
        f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values())
    )


def test_the_migration_makes_each_table_of_the_first_release(database):
    engine = create_engine(f"sqlite:///{database}")
    held = set(inspect(engine).get_table_names()) - {"alembic_version"}
    engine.dispose()
    assert held == TABLES


def test_the_first_release_has_no_table_of_a_deferred_feature(database):
    """ADR 0154: no move, no Removal Mark, no Pending Change of the network
    settings, no Legal Hold."""
    engine = create_engine(f"sqlite:///{database}")
    inspector = inspect(engine)
    names = set(inspector.get_table_names())
    columns = {column["name"] for column in inspector.get_columns("accounts")}
    install = {column["name"] for column in inspector.get_columns("install")}
    engine.dispose()
    assert not names & {"moves", "removal_marks", "pending_changes", "instances"}
    assert "legal_hold_at" not in columns
    assert "recovery_number" in install
    assert "recovery_disarmed_at" not in install


def test_each_foreign_key_has_its_delete_rule(database):
    engine = create_engine(f"sqlite:///{database}")
    inspector = inspect(engine)
    held = {
        (table, key["constrained_columns"][0], key["referred_table"]): (
            key["options"].get("ondelete") or "NO ACTION"
        )
        for table in inspector.get_table_names()
        for key in inspector.get_foreign_keys(table)
    }
    engine.dispose()
    assert held == DELETE_RULES


def test_an_account_delete_removes_each_dependent_row(db):
    source(db)
    account(db)
    insert(
        db,
        "principals",
        {
            "id": "p1",
            "owner_id": "a1",
            "source_id": "s1",
            "sub": "x",
            "linked_at": NOW,
            "link_method": "setup",
        },
    )
    insert(
        db,
        "sessions",
        {
            "id_sha256": "h",
            "owner_id": "a1",
            "principal_id": "p1",
            "login_at": NOW,
            "last_used_at": NOW,
            "browser_label": "b",
        },
    )
    db.execute("DELETE FROM accounts WHERE owner_id = 'a1'")
    assert db.execute("SELECT count(*) FROM principals").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM sessions").fetchone() == (0,)


def test_a_source_delete_keeps_the_account_it_bound(db):
    source(db)
    account(db)
    db.execute("UPDATE accounts SET bound_source_id = 's1'")
    db.execute("DELETE FROM identity_sources")
    assert db.execute("SELECT bound_source_id FROM accounts").fetchone() == (None,)


@pytest.mark.parametrize(
    ("statement", "why"),
    [
        (lambda db: account(db, kind="machine", role="administrator"), "machine"),
        (lambda db: account(db, role="owner"), "role"),
        (lambda db: account(db, kind="bot"), "kind"),
        (two_passkey_sources, "one passkey source"),
        (lambda db: source(db, issuer="https://x"), "passkey columns"),
        (lambda db: source(db, kind="oidc"), "oidc columns"),
        (
            lambda db: source(
                db,
                kind="oidc",
                issuer="https://x",
                jwks_url="https://x/k",
                client_id="c",
                token_endpoint_auth_method="client_secret_basic",
                endpoints=ENDPOINTS,
                group_claim="groups",
            ),
            "a mapped source is open",
        ),
        (
            lambda db: source(
                db,
                kind="oidc",
                issuer="https://x",
                jwks_url="https://x/k",
                client_id="c",
                token_endpoint_auth_method="private_key_jwt",
                endpoints=ENDPOINTS,
            ),
            "a token auth method of the set",
        ),
        (
            lambda db: source(
                db,
                kind="oidc",
                issuer="https://x",
                jwks_url="https://x/k",
                client_id="c",
            ),
            "a web client names its auth method and its endpoints",
        ),
        (
            lambda db: db.execute(
                "INSERT INTO install (id, recovery_number, settings_revision,"
                " audit_seq, audit_hash) VALUES (2, 0, 0, 0, 'x')"
            ),
            "one install row",
        ),
        (
            lambda db: insert(
                db,
                "deployment_settings",
                {"key": "k", "value": "v", "ciphertext": b"c"},
            ),
            "a value or a secret",
        ),
        (
            lambda db: insert(
                db,
                "audit_records",
                {
                    "seq": 1,
                    "time": NOW,
                    "event": "login",
                    "outcome": "maybe",
                    "detail": "{}",
                    "prev_hash": "0",
                    "hash": "1",
                },
            ),
            "audit outcome",
        ),
        (
            lambda db: insert(
                db,
                "audit_records",
                {
                    "seq": 1,
                    "time": NOW,
                    "event": "drop_table",
                    "outcome": "allowed",
                    "detail": "{}",
                    "prev_hash": "0",
                    "hash": "1",
                },
            ),
            "audit event",
        ),
    ],
)
def test_each_constraint_refuses_its_row(db, statement, why):
    with pytest.raises(sqlite3.IntegrityError):
        statement(db)


def job(db, caller_role: str) -> None:
    """A job row of the account ``a1``, with ``caller_role`` and a filler
    value in each other column that needs one."""
    needed = {
        name: "0"
        for _, name, _, notnull, _, key in db.execute("PRAGMA table_info(jobs)")
        if notnull or key
    }
    insert(db, "jobs", needed | {"owner_id": "a1", "caller_role": caller_role})


def test_a_job_row_holds_a_role_of_the_set(db):
    account(db)
    job(db, "member")
    db.execute("DELETE FROM jobs")
    with pytest.raises(sqlite3.IntegrityError, match="job_caller_role"):
        job(db, "owner")


def test_a_principal_is_unique_on_its_source_and_sub(db):
    source(db)
    account(db)
    account(db, "a2")
    row = {"source_id": "s1", "sub": "x", "linked_at": NOW, "link_method": "setup"}
    insert(db, "principals", {"id": "p1", "owner_id": "a1"} | row)
    with pytest.raises(sqlite3.IntegrityError):
        insert(db, "principals", {"id": "p2", "owner_id": "a2"} | row)
    with pytest.raises(sqlite3.IntegrityError):
        insert(db, "principals", {"id": "p3", "owner_id": "a1"} | row | {"sub": "y"})


def test_the_trigger_refuses_an_update_of_an_audit_record(db):
    insert(
        db,
        "audit_records",
        {
            "seq": 1,
            "time": NOW,
            "event": "login",
            "outcome": "allowed",
            "detail": "{}",
            "prev_hash": "0",
            "hash": "1",
        },
    )
    with pytest.raises(sqlite3.IntegrityError, match="never updated"):
        db.execute("UPDATE audit_records SET event = 'logout'")


def test_the_install_row_starts_the_chain(db):
    assert db.execute(
        "SELECT recovery_number, setup_code_sha256, audit_seq, audit_hash,"
        " audit_break_seq FROM install"
    ).fetchall() == [(0, None, 0, "0" * 64, None)]


def test_the_migration_keeps_a_copy_of_each_closed_set():
    """The migration freezes the sets that its CHECKs read; each copy equals
    its Literal today."""
    import importlib.util
    from typing import get_args

    from katra.account_model import (
        AccountKind,
        LinkMethod,
        LoginPurpose,
        Role,
        TokenAuthMethod,
    )
    from katra.audit import AuditEvent, AuditOutcome

    path = (
        Path(__file__).resolve().parents[1]
        / "src/katra/migrations/scripts/versions/r0001_create_the_job_tables.py"
    )
    spec = importlib.util.spec_from_file_location("r0001", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.ROLES == get_args(Role)
    assert migration.ACCOUNT_KINDS == get_args(AccountKind)
    assert migration.LOGIN_PURPOSES == get_args(LoginPurpose)
    assert migration.LINK_METHODS == get_args(LinkMethod)
    assert migration.TOKEN_AUTH_METHODS == get_args(TokenAuthMethod)
    assert migration.AUDIT_OUTCOMES == get_args(AuditOutcome)
    assert migration.AUDIT_EVENTS == get_args(AuditEvent)
