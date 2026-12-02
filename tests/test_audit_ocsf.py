"""Each OCSF event of an Audit Record holds the attributes that its class
requires in the pinned OCSF 1.10.0 schema (ADR 0145).

``tests/fixtures/ocsf-1.10.0-required.json`` is a copy of the required
attributes and the ``at_least_one`` constraints of each class and object
that the encoder writes, from the schema that its ``source`` field names.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest

from katra.account_model import Actor
from katra.audit import (
    OCSF_CLASSES,
    OCSF_SUBJECTS,
    AuditEntry,
    AuditEvent,
    AuditRow,
    OcsfClass,
    ocsf,
)

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "ocsf-1.10.0-required.json").read_text()
)

#: An account that acts from a browser.
PERSON = Actor(
    owner_id="a1",
    name="Ada",
    email="ada@example.com",
    client_address="127.0.0.1",
    request_id="r1",
)
#: The service itself: a sweep, a start check or a command.
SERVICE = Actor()
#: A client that no account names.
CLIENT = Actor(client_address="127.0.0.1", request_id="r1")


def _entry(
    event: AuditEvent,
    actor: Actor = PERSON,
    target: str | None = None,
    outcome: str = "allowed",
    **detail: Any,
) -> AuditEntry:
    return AuditEntry(
        event=event,
        outcome=outcome,  # type: ignore[arg-type]
        actor=actor,
        target_kind=None if target is None else "account",
        target_id=target,
        detail=detail,
    )


#: One row for each event, with the actor, the target and the detail that
#: its writer gives.
EXAMPLES: dict[AuditEvent, AuditEntry] = {
    "setup_completed": _entry("setup_completed", target="a1", made_by_recovery=False),
    "recovery_started": _entry("recovery_started", SERVICE, recovery_number=1),
    "login": _entry("login"),
    "login_refused": _entry("login_refused", outcome="refused", reason="no-web-login"),
    "logout": _entry("logout", target="a1", cause="logout"),
    "session_ended": _entry("session_ended", target="b2", cause="ended"),
    "access_any": AuditEntry(
        event="access_any",
        outcome="allowed",
        actor=PERSON,
        target_kind="job",
        target_id="j1",
        detail={"permission": "read", "owner_id": "b2"},
    ),
    "access_refused": AuditEntry(
        event="access_refused",
        outcome="refused",
        actor=PERSON,
        target_kind="job",
        target_id="j1",
        detail={"reason": "not-owner"},
    ),
    "rate_limited": _entry("rate_limited", CLIENT, outcome="refused", route="login"),
    "passkey_added": _entry("passkey_added", target="a1", passkey_id="p1"),
    "passkey_removed": _entry("passkey_removed", target="a1", passkey_id="p1"),
    "passkey_renamed": _entry("passkey_renamed", target="a1", passkey_id="p1"),
    "settings_changed": _entry("settings_changed", changes=["retention"]),
    "account_created": _entry("account_created", target="b2", kind="person"),
    "api_key_created": _entry("api_key_created", target="b2", api_key_id="k1"),
    "api_key_revoked": _entry("api_key_revoked", target="b2", api_key_id="k1"),
    "credential_used": _entry("credential_used", credential="api_key", id="k1"),
    "credential_refused": _entry(
        "credential_refused", outcome="refused", reason="expired"
    ),
    "secret_key_rotated": _entry("secret_key_rotated", SERVICE, count=2),
    "secrets_reset": _entry("secrets_reset", vendor_keys=[], client_secrets=0),
    "invitation_created": _entry("invitation_created", role="member"),
    "invitation_revoked": _entry("invitation_revoked", role="member"),
    "link_code_created": _entry("link_code_created", target="b2"),
    "link_code_revoked": _entry("link_code_revoked", target="b2"),
    "link_code_used": _entry("link_code_used", target="b2"),
    "role_changed": _entry("role_changed", target="b2", to="administrator"),
    "limits_changed": _entry("limits_changed", target="b2"),
    "account_disabled": _entry("account_disabled", target="b2", sessions_ended=1),
    "account_enabled": _entry("account_enabled", target="b2"),
    "account_deleted": _entry("account_deleted", target="b2", jobs=0),
    "audit_read": _entry("audit_read", route="export"),
    "audit_swept": _entry("audit_swept", SERVICE, deleted=3),
    "audit_chain_broken": _entry(
        "audit_chain_broken", SERVICE, outcome="refused", seq=3, by="sweep"
    ),
    "restriction_changed": _entry("restriction_changed", framework="asvs"),
    "restriction_removed": _entry("restriction_removed", framework="asvs"),
    "team_created": _entry("team_created", team_id="t1", name="Red"),
    "team_renamed": _entry("team_renamed", team_id="t1", before="Red", after="Blue"),
    "team_deleted": _entry("team_deleted", team_id="t1", name="Red", frameworks=[]),
    "team_member_added": _entry("team_member_added", team_id="t1", owner_id="b2"),
    "team_member_removed": _entry("team_member_removed", team_id="t1", owner_id="b2"),
    "identity_source_created": _entry("identity_source_created", source_id="s1"),
    "identity_source_changed": _entry("identity_source_changed", source_id="s1"),
    "identity_source_enabled": _entry("identity_source_enabled", source_id="s1"),
    "identity_source_disabled": _entry("identity_source_disabled", source_id="s1"),
    "identity_source_removed": _entry("identity_source_removed", source_id="s1"),
    "identity_source_tested": _entry("identity_source_tested", source_id="s1"),
    "client_secret_unreadable": _entry(
        "client_secret_unreadable", SERVICE, outcome="refused", source_id="s1"
    ),
    "client_secret_changed_outside": _entry(
        "client_secret_changed_outside", SERVICE, outcome="refused", source_id="s1"
    ),
    "principal_linked": AuditEntry(
        event="principal_linked",
        outcome="allowed",
        actor=Actor(owner_id="a1", issuer="https://idp.example", sub="u-1"),
        target_kind="account",
        target_id="a1",
        detail={"principal_id": "pr1", "source_id": "s1"},
    ),
}


def _line(entry: AuditEntry) -> dict[str, Any]:
    row = AuditRow(
        seq=1,
        time=datetime(2026, 12, 1, tzinfo=UTC),
        entry=entry,
        prev_hash="0" * 64,
        hash="1" * 64,
    )
    return json.loads(json.dumps(ocsf(row)))


def _faults(value: dict[str, Any], rules: dict[str, Any], path: str) -> list[str]:
    """Each required attribute and ``at_least_one`` set that ``value`` lacks,
    and the faults of each typed object that it holds."""
    held = {key for key, item in value.items() if item is not None}
    faults = [
        f"{path}.{key} is missing" for key in rules["required"] if key not in held
    ]
    faults += [
        f"{path} has none of {names}"
        for names in rules["at_least_one"]
        if held.isdisjoint(names)
    ]
    for key in sorted(held & SCHEMA["types"].keys()):
        kind = SCHEMA["types"][key]
        if kind not in SCHEMA["objects"]:
            continue
        items = value[key] if isinstance(value[key], list) else [value[key]]
        for item in items:
            faults += _faults(item, SCHEMA["objects"][kind], f"{path}.{key}")
    return faults


def test_each_event_has_an_example():
    assert set(EXAMPLES) == set(get_args(AuditEvent))


def test_the_copy_is_of_the_version_that_the_encoder_writes():
    line = _line(EXAMPLES["login"])
    assert line["metadata"]["version"] == SCHEMA["version"]
    assert SCHEMA["source"].endswith(f"/v{SCHEMA['version']}")


def test_each_class_has_one_row_of_subjects():
    assert set(OCSF_SUBJECTS) == set(get_args(OcsfClass))


def test_each_class_of_the_table_is_in_the_schema_copy():
    used = {class_uid for class_uid, _, _ in OCSF_CLASSES.values()}
    assert {str(class_uid) for class_uid in used} <= SCHEMA["classes"].keys()
    for class_uid, category_uid, _ in OCSF_CLASSES.values():
        assert SCHEMA["classes"][str(class_uid)]["category_uid"] == category_uid


@pytest.mark.parametrize("event", sorted(EXAMPLES))
def test_the_event_holds_each_attribute_its_class_requires(event):
    line = _line(EXAMPLES[event])
    rules = SCHEMA["classes"][str(line["class_uid"])]
    assert _faults(line, rules, event) == []


def test_the_subject_of_an_account_change_is_the_target_not_the_actor():
    line = _line(EXAMPLES["role_changed"])
    assert line["user"]["uid"] == "b2"
    assert line["actor"]["user"]["uid"] == "a1"


def test_the_user_of_a_login_is_the_account_that_logs_in():
    line = _line(EXAMPLES["login"])
    assert line["user"]["uid"] == "a1"


def test_a_team_member_event_names_the_team_and_the_member():
    line = _line(EXAMPLES["team_member_added"])
    assert line["group"]["uid"] == "t1"
    assert line["user"]["uid"] == "b2"
