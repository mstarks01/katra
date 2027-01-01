"""Create the tables of the sql job store: the accounts and their ways in, the
audit records, the install row, the Deployment Settings, the jobs, their
events and usage rows, the Owner Files, the readings, the direct images and
the failures of a file's reading, and the Controls.

Revision ID: 0001
Revises:
"""

from typing import Literal, cast

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_JSON_COLUMNS = (
    "frameworks",
    "answers",
    "shown_early",
    "corrections",
    "draft",
    "skipped_early",
    "resumption",
    "carried",
    "carried_renames",
    "control_scopes",
    "control_facts",
    "checkpoint",
    "validation_issues",
    "failure",
    "certification",
    "unreported_nodes",
    "deadline",
)

#: Frozen copies of the closed sets of ``katra.account_model`` and
#: ``katra.audit``, which ``tests/test_account_schema.py`` holds to them. A
#: migration never imports the code it migrates for.
ROLES = ("administrator", "member")
ACCOUNT_KINDS = ("person", "machine")
LOGIN_PURPOSES = (
    "setup",
    "login",
    "passkey",
    "invitation",
    "link_code",
    "oidc",
    "test_login",
    "reauth",
)
LINK_METHODS = ("setup", "invitation", "link_code", "open_source")
TOKEN_AUTH_METHODS = ("client_secret_basic", "client_secret_post")
READING_STATES = ("draft", "confirmed")
REFUSAL_CAUSES = (
    "model",
    "off",
    "busy",
    "image",
    "decode",
    "file",
    "window",
    "vendor",
    "refused",
    "truncated",
    "no_dfd",
    "schema",
    "store",
    "fault",
)
FILE_FORMATS = ("text/plain", "text/vnd.mermaid", "image/png")
#: An image file holds the size of its upload, and a text file holds none.
IMAGE_SIZE = (
    "(format = 'image/png')"
    " = (source_width IS NOT NULL AND source_height IS NOT NULL)"
    " AND (source_width IS NULL) = (source_height IS NULL)"
)
AUDIT_OUTCOMES = ("allowed", "refused")
AUDIT_EVENTS = (
    "setup_completed",
    "recovery_started",
    "login",
    "login_refused",
    "logout",
    "session_ended",
    "access_any",
    "access_refused",
    "rate_limited",
    "passkey_added",
    "passkey_removed",
    "passkey_renamed",
    "settings_changed",
    "brand_changed",
    "account_created",
    "api_key_created",
    "api_key_revoked",
    "credential_used",
    "credential_refused",
    "secret_key_rotated",
    "secrets_reset",
    "vendor_access_tested",
    "invitation_created",
    "invitation_revoked",
    "link_code_created",
    "link_code_revoked",
    "link_code_used",
    "role_changed",
    "limits_changed",
    "account_disabled",
    "account_enabled",
    "account_deleted",
    "audit_read",
    "audit_swept",
    "audit_chain_broken",
    "restriction_changed",
    "restriction_removed",
    "team_created",
    "team_renamed",
    "team_deleted",
    "team_member_added",
    "team_member_removed",
    "identity_source_created",
    "identity_source_changed",
    "identity_source_enabled",
    "identity_source_disabled",
    "identity_source_removed",
    "identity_source_tested",
    "client_secret_unreadable",
    "client_secret_changed_outside",
    "principal_linked",
)


def _one_of(column: str, members: tuple[str, ...]) -> str:
    """The SQL of a ``CHECK`` that ``column`` holds one of ``members``. The
    migration keeps its own copy of the rule of ``katra.sql_store``, because
    a migration imports no code of the store it migrates."""
    return column + " IN (" + ", ".join(f"'{member}'" for member in members) + ")"


#: The databases that the store runs on, by their SQLAlchemy dialect name.
Dialect = Literal["sqlite", "postgresql"]

#: The statements that make the trigger which refuses each ``UPDATE`` of
#: ``audit_records`` (ADR 0145), by the dialect name.
_NO_AUDIT_UPDATE: dict[Dialect, tuple[str, ...]] = {
    "sqlite": (
        (
            "CREATE TRIGGER audit_records_no_update BEFORE UPDATE ON audit_records"
            " BEGIN SELECT RAISE(ABORT, 'an audit record is never updated'); END"
        ),
    ),
    "postgresql": (
        (
            "CREATE FUNCTION audit_records_no_update() RETURNS trigger"
            " LANGUAGE plpgsql AS $$ BEGIN"
            " RAISE EXCEPTION 'an audit record is never updated'; END $$"
        ),
        (
            "CREATE TRIGGER audit_records_no_update BEFORE UPDATE ON audit_records"
            " FOR EACH ROW EXECUTE FUNCTION audit_records_no_update()"
        ),
    ),
}


def _time(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _account(name: str = "owner_id", *, ondelete: str = "CASCADE") -> sa.Column:
    return sa.Column(
        name,
        sa.String(64),
        sa.ForeignKey("accounts.owner_id", ondelete=ondelete),
        nullable=ondelete == "SET NULL",
        index=True,
    )


def _upgrade_accounts() -> None:
    op.create_table(
        "identity_sources",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("admits", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("issuer", sa.Text(), unique=True),
        sa.Column("client_id", sa.Text()),
        sa.Column("client_secret", sa.LargeBinary()),
        _time("secret_changed_at"),
        sa.Column("token_endpoint_auth_method", sa.String(32)),
        sa.Column("endpoints", sa.Text()),
        sa.Column("api_audience", sa.Text()),
        sa.Column("jwks_url", sa.Text()),
        sa.Column("group_claim", sa.Text()),
        sa.Column("mfa_rule", sa.Text()),
        _time("confirmed_at"),
        _time("created_at", nullable=False),
        sa.CheckConstraint("kind IN ('passkey', 'oidc')", name="source_kind"),
        sa.CheckConstraint("admits IN ('invitation', 'open')", name="source_admits"),
        sa.CheckConstraint(
            "token_endpoint_auth_method IS NULL OR "
            + _one_of("token_endpoint_auth_method", TOKEN_AUTH_METHODS),
            name="source_token_auth_method",
        ),
        sa.CheckConstraint(
            "kind <> 'passkey' OR (admits = 'invitation' AND issuer IS NULL"
            " AND client_id IS NULL AND client_secret IS NULL"
            " AND token_endpoint_auth_method IS NULL AND endpoints IS NULL"
            " AND api_audience IS NULL AND jwks_url IS NULL"
            " AND group_claim IS NULL AND mfa_rule IS NULL)",
            name="passkey_source_columns",
        ),
        sa.CheckConstraint(
            "kind <> 'oidc' OR client_id IS NOT NULL"
            " OR (client_secret IS NULL AND secret_changed_at IS NULL)",
            name="token_source_holds_no_secret",
        ),
        sa.CheckConstraint(
            "kind <> 'oidc' OR (issuer IS NOT NULL AND jwks_url IS NOT NULL"
            " AND (client_id IS NOT NULL OR api_audience IS NOT NULL))",
            name="oidc_source_columns",
        ),
        sa.CheckConstraint(
            "client_id IS NULL OR (token_endpoint_auth_method IS NOT NULL"
            " AND endpoints IS NOT NULL)",
            name="oidc_client_columns",
        ),
        sa.CheckConstraint(
            "group_claim IS NULL OR admits = 'open'", name="mapped_source_is_open"
        ),
    )
    op.create_index(
        "one_passkey_source",
        "identity_sources",
        ["kind"],
        unique=True,
        sqlite_where=sa.text("kind = 'passkey'"),
        postgresql_where=sa.text("kind = 'passkey'"),
    )
    op.create_table(
        "accounts",
        sa.Column("owner_id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text()),
        sa.Column("email_verified", sa.Boolean()),
        sa.Column(
            "bound_source_id",
            sa.String(64),
            sa.ForeignKey("identity_sources.id", ondelete="SET NULL"),
        ),
        _time("disabled_at"),
        sa.Column("made_by_recovery", sa.Boolean(), nullable=False),
        sa.Column("max_jobs_per_window", sa.Integer()),
        sa.Column("max_tokens_per_window", sa.BigInteger()),
        sa.Column("max_running_jobs", sa.Integer()),
        sa.Column("max_kept_jobs", sa.Integer()),
        _time("created_at", nullable=False),
        sa.CheckConstraint(_one_of("kind", ACCOUNT_KINDS), name="account_kind"),
        sa.CheckConstraint(_one_of("role", ROLES), name="account_role"),
        sa.CheckConstraint(
            "kind <> 'machine' OR role = 'member'", name="machine_is_member"
        ),
    )
    op.create_table(
        "group_roles",
        sa.Column(
            "source_id",
            sa.String(64),
            sa.ForeignKey("identity_sources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("group_value", sa.Text(), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.CheckConstraint(_one_of("role", ROLES), name="group_role"),
    )
    op.create_table(
        "principals",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column(
            "source_id",
            sa.String(64),
            sa.ForeignKey("identity_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sub", sa.Text(), nullable=False),
        sa.Column("last_email", sa.Text()),
        sa.Column("last_name", sa.Text()),
        _time("linked_at", nullable=False),
        sa.Column("link_method", sa.String(16), nullable=False),
        _time("last_login_at"),
        sa.UniqueConstraint("source_id", "sub"),
        sa.UniqueConstraint("owner_id", "source_id"),
        sa.CheckConstraint(
            _one_of("link_method", LINK_METHODS), name="principal_link_method"
        ),
    )
    op.create_table(
        "passkeys",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "principal_id",
            sa.String(64),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.BigInteger(), nullable=False),
        sa.Column("transports", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("rp_id", sa.Text(), nullable=False),
        _time("created_at", nullable=False),
        _time("last_used_at"),
    )
    op.create_table(
        "sessions",
        sa.Column("id_sha256", sa.String(64), primary_key=True),
        _account(),
        sa.Column(
            "principal_id",
            sa.String(64),
            sa.ForeignKey("principals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "passkey_id",
            sa.String(64),
            sa.ForeignKey("passkeys.id", ondelete="CASCADE"),
            index=True,
        ),
        sa.Column("amr", sa.Text()),
        sa.Column("acr", sa.Text()),
        _time("login_at", nullable=False),
        _time("last_used_at", nullable=False),
        _time("auth_time"),
        sa.Column("provider_sid", sa.Text()),
        sa.Column("provider_sub", sa.Text()),
        sa.Column("browser_label", sa.Text(), nullable=False),
        sa.Column("challenge", sa.LargeBinary()),
        sa.Column("test_login_claims", sa.Text()),
    )
    op.create_table(
        "invitations",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column(
            "source_id",
            sa.String(64),
            sa.ForeignKey("identity_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _time("expires_at", nullable=False),
        _account("created_by", ondelete="SET NULL"),
        _time("created_at", nullable=False),
        sa.CheckConstraint(_one_of("role", ROLES), name="invitation_role"),
    )
    op.create_table(
        "link_codes",
        sa.Column("digest", sa.String(64), primary_key=True),
        _account(),
        _time("expires_at", nullable=False),
        _account("created_by", ondelete="SET NULL"),
        _time("created_at", nullable=False),
    )
    op.create_table(
        "login_records",
        sa.Column("id_sha256", sa.String(64), primary_key=True),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("state", sa.Text()),
        sa.Column("nonce", sa.Text()),
        sa.Column("pkce_verifier", sa.Text()),
        sa.Column(
            "source_id",
            sa.String(64),
            sa.ForeignKey("identity_sources.id", ondelete="CASCADE"),
        ),
        sa.Column("return_page", sa.Text()),
        sa.Column(
            "invitation_digest",
            sa.String(64),
            sa.ForeignKey("invitations.digest", ondelete="CASCADE"),
        ),
        sa.Column(
            "link_code_digest",
            sa.String(64),
            sa.ForeignKey("link_codes.digest", ondelete="CASCADE"),
        ),
        sa.Column(
            "link_session",
            sa.String(64),
            sa.ForeignKey("sessions.id_sha256", ondelete="CASCADE"),
        ),
        sa.Column("held_identity", sa.Text()),
        sa.Column("challenge", sa.LargeBinary()),
        sa.Column("name", sa.Text()),
        sa.Column("user_handle", sa.LargeBinary()),
        _time("expires_at", nullable=False),
        sa.CheckConstraint(_one_of("purpose", LOGIN_PURPOSES), name="login_purpose"),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        _account(),
        sa.Column("hint", sa.String(4), nullable=False),
        _time("expires_at", nullable=False),
        _time("last_used_at"),
        _time("created_at", nullable=False),
    )
    op.create_table(
        "teams",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        _time("created_at", nullable=False),
    )
    op.create_table(
        "team_members",
        sa.Column(
            "team_id",
            sa.String(64),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "owner_id",
            sa.String(64),
            sa.ForeignKey("accounts.owner_id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "framework_restrictions",
        sa.Column("framework", sa.Text(), primary_key=True),
        _time("created_at", nullable=False),
    )
    op.create_table(
        "restriction_teams",
        sa.Column(
            "framework",
            sa.Text(),
            sa.ForeignKey("framework_restrictions.framework", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "team_id",
            sa.String(64),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "restriction_accounts",
        sa.Column(
            "framework",
            sa.Text(),
            sa.ForeignKey("framework_restrictions.framework", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "owner_id",
            sa.String(64),
            sa.ForeignKey("accounts.owner_id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )


def _upgrade_install() -> None:
    op.create_table(
        "audit_records",
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=False),
        _time("time", nullable=False),
        sa.Column("product_name", sa.Text(), nullable=False),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.String(64), index=True),
        sa.Column("account_name", sa.Text()),
        sa.Column("account_email", sa.Text()),
        sa.Column("client_address", sa.Text()),
        sa.Column("request_id", sa.Text()),
        sa.Column("issuer", sa.Text()),
        sa.Column("sub", sa.Text()),
        sa.Column("target_kind", sa.String(16)),
        sa.Column("target_id", sa.String(64)),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.CheckConstraint(_one_of("outcome", AUDIT_OUTCOMES), name="audit_outcome"),
        sa.CheckConstraint(_one_of("event", AUDIT_EVENTS), name="audit_event"),
    )
    for statement in _NO_AUDIT_UPDATE[cast(Dialect, op.get_bind().dialect.name)]:
        op.execute(statement)
    install = op.create_table(
        "install",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("recovery_number", sa.BigInteger(), nullable=False),
        sa.Column("setup_code_sha256", sa.String(64)),
        sa.Column("setup_by_recovery", sa.Boolean(), nullable=False),
        _time("setup_expires_at"),
        sa.Column("secret_key_id", sa.String(16)),
        sa.Column("settings_revision", sa.BigInteger(), nullable=False),
        sa.Column("audit_seq", sa.Integer(), nullable=False),
        sa.Column("audit_hash", sa.String(64), nullable=False),
        sa.Column("audit_break_seq", sa.Integer()),
        sa.CheckConstraint("id = 1", name="one_install_row"),
    )
    op.bulk_insert(
        install,
        [
            {
                "id": 1,
                "recovery_number": 0,
                "setup_by_recovery": False,
                "settings_revision": 0,
                "audit_seq": 0,
                "audit_hash": "0" * 64,
            }
        ],
    )
    op.create_table(
        "deployment_settings",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("value", sa.Text()),
        sa.Column("ciphertext", sa.LargeBinary()),
        sa.CheckConstraint(
            "(value IS NULL) <> (ciphertext IS NULL)", name="setting_value_or_secret"
        ),
    )


def upgrade() -> None:
    _upgrade_accounts()
    _upgrade_install()
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column("caller_role", sa.String(16), nullable=False),
        sa.Column("parent_id", sa.String(64), index=True),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        _time("started_at"),
        sa.Column("surface", sa.String(8)),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False),
        sa.Column("measured_tokens", sa.BigInteger()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("parent_revision", sa.Integer()),
        sa.Column("system_name", sa.Text()),
        sa.Column("title", sa.Text()),
        sa.Column("amends", sa.String(64)),
        sa.Column("adds", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("ask_questions", sa.Boolean(), nullable=False),
        sa.Column("continues_at_pause", sa.Boolean(), nullable=False),
        sa.Column("assertion_pass", sa.Boolean(), nullable=False),
        sa.Column("continue_refusal", sa.Text()),
        *(sa.Column(name, sa.Text(), nullable=False) for name in _JSON_COLUMNS),
        sa.Column("sources_sha256", sa.String(64), nullable=False),
        sa.Column("report_sha256", sa.String(64)),
        sa.Column("controls_sha256", sa.String(64)),
        sa.CheckConstraint("surface IN ('web', 'v1')", name="job_surface"),
        sa.CheckConstraint(_one_of("caller_role", ROLES), name="job_caller_role"),
    )
    op.create_table(
        "job_events",
        sa.Column(
            "job_id",
            sa.String(64),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("event", sa.Text(), nullable=False),
    )
    op.create_table(
        "usage_rows",
        sa.Column("job_id", sa.String(64), primary_key=True),
        sa.Column("owner_id", sa.String(64), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False),
        sa.Column("measured_tokens", sa.BigInteger()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("parent_id", sa.String(64), index=True),
        sa.Column("adds", sa.String(64)),
    )
    op.create_table(
        "owner_files",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("format", sa.String(32), nullable=False),
        sa.Column("source_width", sa.Integer()),
        sa.Column("source_height", sa.Integer()),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "name"),
        sa.CheckConstraint(_one_of("format", FILE_FORMATS), name="owner_file_format"),
        sa.CheckConstraint(IMAGE_SIZE, name="owner_file_image_size"),
    )
    op.create_table(
        "readings",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column(
            "owner_file_id",
            sa.String(64),
            sa.ForeignKey("owner_files.id", ondelete="CASCADE"),
            index=True,
        ),
        sa.Column("name", sa.Text()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("dfd", sa.Text(), nullable=False),
        sa.Column("read_dfd", sa.Text(), nullable=False),
        sa.Column("png_sha256", sa.String(64), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("source_width", sa.Integer(), nullable=False),
        sa.Column("source_height", sa.Integer(), nullable=False),
        sa.Column("sent_width", sa.Integer(), nullable=False),
        sa.Column("sent_height", sa.Integer(), nullable=False),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("confirmed_by", sa.String(64)),
        _time("confirmed_at"),
        sa.UniqueConstraint("owner_file_id", "state"),
        sa.CheckConstraint(_one_of("state", READING_STATES), name="reading_state"),
        sa.CheckConstraint(
            "(owner_file_id IS NULL) <> (name IS NULL)", name="reading_file_or_name"
        ),
        sa.CheckConstraint(
            "(state = 'confirmed')"
            " = (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL)",
            name="reading_confirm",
        ),
    )
    op.create_table(
        "direct_images",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("source_width", sa.Integer(), nullable=False),
        sa.Column("source_height", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("failure", sa.Text()),
        sa.Column("failure_cause", sa.String(16)),
        sa.CheckConstraint(
            _one_of("failure_cause", REFUSAL_CAUSES), name="direct_image_cause"
        ),
        sa.CheckConstraint(
            "(failure IS NULL) = (failure_cause IS NULL)", name="direct_image_failure"
        ),
    )
    op.create_table(
        "file_read_failures",
        sa.Column(
            "owner_file_id",
            sa.String(64),
            sa.ForeignKey("owner_files.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _account(),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("cause", sa.String(16), nullable=False),
        sa.CheckConstraint(_one_of("cause", REFUSAL_CAUSES), name="file_read_cause"),
    )
    op.create_table(
        "controls",
        sa.Column("id", sa.String(64), primary_key=True),
        _account(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_id", "name"),
    )


def downgrade() -> None:
    for table in (
        "controls",
        "file_read_failures",
        "direct_images",
        "readings",
        "owner_files",
        "usage_rows",
        "job_events",
        "jobs",
        "deployment_settings",
        "install",
        "audit_records",
        "restriction_accounts",
        "restriction_teams",
        "framework_restrictions",
        "team_members",
        "teams",
        "api_keys",
        "login_records",
        "link_codes",
        "invitations",
        "sessions",
        "passkeys",
        "principals",
        "group_roles",
        "accounts",
        "identity_sources",
    ):
        op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION audit_records_no_update()")
