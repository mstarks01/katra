"""The Controls page and its routes: an owner lists, writes, edits and
deletes Controls (#2157, ADR 0127).

Offline, through the first-run app over an in-memory store.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import shutil
import subprocess
import threading
from functools import partial
from types import SimpleNamespace
from typing import cast

import anyio
import anyio.to_thread
import pytest
from anyio import wait_all_tasks_blocked
from fastapi.testclient import TestClient

from katra import PACKAGES, Report, job_answers
from katra.api import max_body_bytes, max_control_body_bytes
from katra.claims import (
    UNKNOWN_KEY_FIELDS,
    MitigatingRow,
    ReturnedClaim,
    UnknownRef,
)
from katra.controls import (
    ALIASES_FULL,
    CONTROL_ROW_FIELD_MAX_CHARS,
    MAX_CONTROL_ALIASES,
    MAX_CONTROL_FACTS,
    MAX_CONTROL_ROWS,
    ROWS_FULL,
    SCOPE_WORDS,
    ControlDocument,
    ControlRow,
    ControlScope,
    scope_phrase,
)
from katra.fact_answers import FACT_VALUE_MAX_CHARS
from katra.frameworks import lane_of
from katra.frameworks.asvs.catalog import requirement_text
from katra.job_controls import (
    FACT_MEANINGS,
    MATCH_MEANINGS,
    controls_section,
)
from katra.jobs import JobRecord, PipelineCompleted
from katra.sources import MAX_LABEL_CHARS
from katra.system_model import ELEMENT_ID_MAX_CHARS, ELEMENT_TYPE_NOUNS
from tests import test_webapp
from tests.factories import sample_analysis
from tests.source_tree import REPO_ROOT
from tests.test_controls import fact, row
from tests.test_structural_readers import sound_report
from tests.test_webapp import LOOPBACK, SAME_ORIGIN, WEBAPP_LIMITS
from tests.test_webapp_controls import BOB, ORDERS_DB, Owner, ZonedRunner
from tests.test_webapp_questions import app_for, ran
from webapp import report_page
from webapp.controls_page import ControlSave
from webapp.report_export import (
    CSV_COLUMNS,
    JUDGEMENT_CELLS,
    judgement_cells,
    report_csv,
)
from webapp.workspace import Workspace

tiers = test_webapp.tiers

LIMITS = test_webapp.WEBAPP_CONTROL_LIMITS


@pytest.fixture
def owner(tiers):
    return Owner(tiers)


def body(**changed) -> dict:
    """A save the page sends: one fact and one row."""
    return {
        "name": "Orders DB encrypted at rest",
        "scope": {"type": "store", "name": "Orders DB", "aliases": ["orders database"]},
        "facts": [fact()],
        "rows": [row()],
        **changed,
    }


def create(owner, **changed):
    return owner.client.post(
        "/workspace/controls", json=body(**changed), headers=SAME_ORIGIN
    )


def replace(owner, control_id: str, sent: dict):
    return owner.client.put(
        f"/workspace/controls/{control_id}", json=sent, headers=SAME_ORIGIN
    )


def delete(owner, control_id: str):
    return owner.client.delete(f"/workspace/controls/{control_id}", headers=SAME_ORIGIN)


def listed(owner) -> list[dict]:
    answered = owner.client.get("/workspace/controls")
    assert answered.status_code == 200, answered.text
    return answered.json()


class TestCreate:
    def test_a_save_is_listed(self, owner):
        created = create(owner)
        assert created.status_code == 201, created.text
        control = created.json()
        assert re.fullmatch(r"control-[0-9a-f]{32}", control["id"])
        assert "evidence" not in control
        assert control["framework_names"] == {
            row["framework"]: PACKAGES[row["framework"]].display_name
            for row in control["rows"]
        }
        assert listed(owner) == [control]

    def test_a_save_that_sends_evidence_is_refused(self, owner):
        sent = [{"name": "rds.tf", "class": "code", "text": "encrypted = on\n"}]
        refused = create(owner, evidence=sent)
        assert refused.status_code == 400, refused.text
        assert listed(owner) == []

    @pytest.mark.parametrize(
        ("changed", "message"),
        [
            ({"name": " "}, "Give the Control a name."),
            (
                {"scope": {"type": "store", "name": "", "aliases": []}},
                "Name what the Control protects, or choose the whole application.",
            ),
            (
                {"facts": [], "rows": []},
                (
                    "Add at least one fact or one row. A Control with neither"
                    " changes nothing."
                ),
            ),
            (
                {"facts": [fact(), fact(value="AES-128")]},
                (
                    "The fact “encryption_at_rest” appears twice. One Control"
                    " writes one value for one fact."
                ),
            ),
            ({"rows": [row(), row()]}, "The row V11.2 appears twice."),
            (
                {"facts": [fact("trust_zone", "boundary:dmz")]},
                (
                    "A Control places no element, so it writes no trust_zone."
                    " Protect the zone instead."
                ),
            ),
            (
                {
                    "facts": [
                        {
                            "key": ["", "encryption_at_rest", "", "", "", "database"],
                            "value": "yes",
                        }
                    ]
                },
                "A fact names one fact, in one spelling.",
            ),
            (
                {"scope": {"type": "application"}},
                (
                    "The whole application takes no fact. Name the units the"
                    " Control covers, or choose the part that a fact is about."
                ),
            ),
            (
                {"facts": [{"key": ["", "", "", "", "", "database"], "value": "yes"}]},
                (
                    "A Control states a protection: the questions about the"
                    " part, its encryption at rest or its exposure. The"
                    " description states the rest."
                ),
            ),
            (
                {"rows": [row(unit="V99.9")]},
                "unit 'V99.9' is not a unit of framework 'asvs'",
            ),
            (
                {"scope": {"type": "flow", "name": "Orders", "aliases": []}},
                (
                    "Input should be 'application', 'entity', 'process', 'store'"
                    " or 'boundary'"
                ),
            ),
        ],
    )
    def test_each_document_refusal(self, owner, changed, message):
        refused = create(owner, **changed)
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"].endswith(message)
        assert listed(owner) == []

    def test_a_repeated_name_is_refused(self, owner):
        assert create(owner).status_code == 201
        again = create(owner, scope={"type": "application"}, facts=[])
        assert again.status_code == 409
        assert again.json()["message"] == (
            "You already have a Control named “Orders DB encrypted at rest”. Give"
            " this Control a different name."
        )

    def test_an_alias_another_scope_holds_is_refused(self, owner):
        owner.keep("WAF", {"type": "store", "name": "Orders database"})
        refused = create(owner)
        assert refused.status_code == 409
        assert refused.json()["message"] == (
            "Another Control protects a scope with one of these names. Remove the"
            " alias, or change the name."
        )

    def test_the_count_limit(self, owner):
        for number in range(LIMITS.max_controls):
            owner.keep(f"Control {number}", {"type": "application"})
        refused = create(owner)
        assert refused.status_code == 409
        assert refused.json()["message"] == (
            "Controls holds 50 Controls, the most it can keep. Delete a Control"
            " before you add another."
        )

    def test_a_body_past_the_job_guard_reaches_the_control_rules(self, owner):
        """A save with more text than one job's body holds is read, so its
        refusal names the rule it breaks and not the body size."""
        aliases = [f"{number} " + "a" * 190 for number in range(1200)]
        scope = {"type": "store", "name": "Orders DB", "aliases": aliases}
        assert len(json.dumps(body(scope=scope))) > max_body_bytes(WEBAPP_LIMITS)
        refused = create(owner, scope=scope)
        assert refused.status_code == 400, refused.text
        assert refused.json()["message"] == ALIASES_FULL

    def test_the_guard_counts_the_bounds_the_models_state(self):
        """The guard counts each Control field from a constant. A field that
        the models add, or a bound that they raise, breaks this test and not a
        save of a full Control."""

        def longest(model) -> dict[str, int | None]:
            return {
                name: next(
                    (
                        rule.max_length
                        for rule in field.metadata
                        if hasattr(rule, "max_length")
                    ),
                    None,
                )
                for name, field in model.model_fields.items()
            }

        assert set(ControlSave.model_fields) == {
            "name",
            "scope",
            "facts",
            "rows",
        }
        assert set(longest(ControlRow).values()) == {CONTROL_ROW_FIELD_MAX_CHARS}
        keys = longest(UnknownRef)
        assert all(
            keys[name] is None or keys[name] <= ELEMENT_ID_MAX_CHARS
            for name in UNKNOWN_KEY_FIELDS
        )

    def test_the_guard_holds_a_control_with_every_field_at_its_bound(self):
        """Every bounded field at its bound, in 4-byte characters, as a page
        sends it."""

        def wide(chars: int) -> str:
            return "\U0001f600" * chars

        label = wide(MAX_LABEL_CHARS)
        sent = {
            "name": label,
            "scope": {
                "type": "store",
                "name": label,
                "aliases": [label] * MAX_CONTROL_ALIASES,
            },
            "facts": [
                {
                    "key": [wide(ELEMENT_ID_MAX_CHARS)] * len(UNKNOWN_KEY_FIELDS),
                    "value": wide(FACT_VALUE_MAX_CHARS),
                }
            ]
            * MAX_CONTROL_FACTS,
            "rows": [
                dict.fromkeys(
                    ("framework", "unit", "version"), wide(CONTROL_ROW_FIELD_MAX_CHARS)
                )
            ]
            * MAX_CONTROL_ROWS,
        }
        full = json.dumps(sent, ensure_ascii=False).encode()
        assert len(full) <= max_control_body_bytes()

    def test_an_unknown_key_is_refused(self, owner):
        refused = create(owner, owner_id="someone")
        assert refused.status_code == 400

    def test_a_fact_with_a_detail_is_refused(self, owner):
        refused = create(owner, facts=[fact() | {"detail": "but not the logs"}])
        assert refused.status_code == 400
        assert refused.json()["message"] == "A fact of a Control takes no detail."


class TestReplace:
    def test_an_edit_replaces_the_control(self, owner):
        control = create(owner).json()
        sent = body(name="Orders DB with KMS") | {"updated_at": control["updated_at"]}
        replaced = replace(owner, control["id"], sent)
        assert replaced.status_code == 200, replaced.text
        edited = replaced.json()
        assert edited["id"] == control["id"]
        assert edited["name"] == "Orders DB with KMS"
        assert listed(owner) == [edited]

    def test_an_edit_that_read_an_old_version_is_refused(self, owner):
        control = create(owner).json()
        first = body(name="First") | {"updated_at": control["updated_at"]}
        assert replace(owner, control["id"], first).status_code == 200
        second = replace(owner, control["id"], first | {"name": "Second"})
        assert second.status_code == 409
        assert second.json() == {
            "message": (
                "This Control changed in another tab or window after you opened it."
            ),
            "current": listed(owner)[0],
        }
        assert second.json()["current"]["name"] == "First"

    @pytest.mark.member
    def test_another_owner_s_control_is_missing(self, owner):
        foreign = owner.keep("Theirs", {"type": "application"}, owner_id=BOB)
        sent = body() | {"updated_at": "2026-11-04T00:00:00Z"}
        assert replace(owner, foreign, sent).status_code == 404
        assert replace(owner, f"control-{'0' * 32}", sent).status_code == 404

    def test_an_edit_that_sends_evidence_is_refused(self, owner):
        control = create(owner).json()
        sent = body(evidence=[]) | {"updated_at": control["updated_at"]}
        assert replace(owner, control["id"], sent).status_code == 400


def test_no_route_reads_an_evidence_file(owner):
    control = create(owner).json()
    answered = owner.client.get(
        f"/workspace/controls/{control['id']}/evidence/evidence-{'0' * 32}"
    )
    assert answered.status_code in {404, 405}


class TestDelete:
    def test_a_delete_removes_the_control(self, owner):
        control = create(owner).json()
        assert delete(owner, control["id"]).status_code == 204
        assert listed(owner) == []
        gone = delete(owner, control["id"])
        assert gone.status_code == 404

    @pytest.mark.member
    def test_another_owner_s_control_is_missing(self, owner):
        foreign = owner.keep("Theirs", {"type": "application"}, owner_id=BOB)
        assert delete(owner, foreign).status_code == 404
        assert delete(owner, "not-an-id").status_code == 404
        assert asyncio.run(owner.store.get_control(foreign, BOB))


class TestCrossOrigin:
    def test_each_write_route_refuses_a_cross_origin_request(self, owner):
        control = create(owner).json()
        client = owner.client
        sent = body() | {"updated_at": control["updated_at"]}
        path = f"/workspace/controls/{control['id']}"
        refused = [
            client.post("/workspace/controls", json=body(name="Other")),
            client.put(path, json=sent),
            client.delete(path),
        ]
        assert [answer.status_code for answer in refused] == [403, 403, 403]
        assert listed(owner) == [control]


class TestThePage:
    def test_the_page_carries_a_strict_nonce_csp(self, owner):
        page = owner.client.get("/controls")
        assert page.status_code == 200
        csp = page.headers["Content-Security-Policy"]
        assert "default-src 'none'" in csp
        assert "connect-src 'self'" in csp
        assert "unsafe-inline" not in csp
        nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
        for _, attributes in re.findall(r"<(script|style)([^>]*)>", page.text):
            assert f'nonce="{nonce}"' in attributes

    def test_the_page_reads_the_unit_labels_from_the_catalog(self, owner):
        payload = test_webapp._island(
            owner.client.get("/controls").text, "controls_page"
        )
        asvs = {unit["id"]: unit for unit in payload["units"]["asvs"]["units"]}
        assert asvs["V2.4.1"]["label"] == requirement_text("V2.4.1")
        assert asvs["V2"]["label"] == "Validation and Business Logic"
        assert asvs["V2.4"]["grain"] == "section" and asvs["V2.4"]["label"]
        assert payload["units"]["asvs"]["version"] == "5.0.0"
        assert {unit["id"] for unit in payload["units"]["stride"]["units"]} >= {
            "spoofing",
            "tampering",
        }
        assert payload["limits"]["max_controls"] == LIMITS.max_controls
        # The page checks each count with the sentence the save refuses with.
        assert payload["limits"]["max_aliases"] == MAX_CONTROL_ALIASES
        assert payload["limits"]["max_rows"] == MAX_CONTROL_ROWS
        assert payload["at_limit"] == {
            "aliases": ALIASES_FULL,
            "rows": ROWS_FULL,
            "controls": (
                "Controls holds 50 Controls, the most it can keep. Delete a Control"
                " before you add another."
            ),
        }
        assert "evidence_classes" not in payload
        # A STRIDE finding always names an element; an ASVS finding may name none.
        assert payload["units"]["stride"]["names_an_element"] is True
        assert payload["units"]["asvs"]["names_an_element"] is False

    def test_the_sidebar_lists_controls_between_files_and_settings(self, owner):
        page = owner.client.get("/controls").text
        files = page.index('href="/files"')
        controls = page.index('href="/controls"')
        settings = page.index('href="/settings"')
        assert files < controls < settings


class MitigatingRunner(ZonedRunner):
    """Completes a report in which the ``spoofing`` row of one Control covers
    two STRIDE findings, as code decides it (ADR 0172), and a claim on
    ``tampering`` that no row covers went back to the deferred set."""

    control = ""

    async def run(self, job, on_node):
        outcome = await super().run(job, on_node)
        if job.pauses() or not self.control:
            return outcome
        report = outcome.report
        [block] = [one for one in report.analyses if one.framework == "stride"]
        [claim] = block.claims
        covered = [claim, claim.model_copy(update={"id": f"{claim.id}-2"})]
        mitigated = sample_analysis(
            [],
            mitigated_claims=covered,
            mitigating_rows=[
                MitigatingRow(claim_id=one.id, control=self.control, unit="spoofing")
                for one in covered
            ],
            returned_claims=[
                ReturnedClaim(
                    claim_id="stride-returned", unit="tampering", needs="code"
                )
            ],
        )
        analyses = [mitigated if one is block else one for one in report.analyses]
        return PipelineCompleted(
            report=report.model_copy(update={"analyses": analyses})
        )


def _markdown(text: str) -> str:
    """``text`` as the Markdown export escapes it."""
    from webapp.report_export import _text

    return _text(text)


@pytest.fixture
def mitigating(tiers):
    owner = Owner(tiers)
    owner.runner = MitigatingRunner()
    owner.client = TestClient(
        app_for(tiers, owner.runner, workspace=Workspace(store=owner.store)),
        base_url=LOOPBACK,
    )
    stride = [
        row(unit, framework="stride", version="1.0")
        for unit in ("spoofing", "tampering", "repudiation")
    ]
    # A row of another version, which the job leaves out. The owner types
    # the version, so it holds markup the export must escape.
    stride.append(row("denial-of-service", framework="stride", version="<b>0.9</b>"))
    waf = owner.keep("WAF", {"type": "application"}, rows=stride, facts=[])
    db = owner.keep("Encrypted", ORDERS_DB)
    gone = owner.keep("Billing", {"type": "process", "name": "Billing"})
    owner.runner.control = waf
    run_id = owner.paused(waf, db, gone)
    started = owner.answer(run_id, revision=0)
    assert started.status_code == 200, started.text
    child = started.json()["run"]
    ran(owner.client, child)
    held = asyncio.run(owner.store.get(child))
    assert held.status == "completed", held.error
    return owner, child, (waf, db, gone)


#: The words that name the row of the WAF Control that covers both findings.
WAF_SPOOFING = f"WAF ({PACKAGES['stride'].display_name} spoofing (version 1.0))"


class TestTheReportSection:
    def test_the_json_export_carries_each_fact_state_and_row_outcome(self, mitigating):
        owner, child, _ = mitigating
        exported = owner.client.get(f"/report/{child}/export.json")
        assert exported.status_code == 200, exported.text
        assert "attachment" in exported.headers["content-disposition"]
        body = exported.json()
        assert body["report"]["job"]["id"] == child
        section = {entry["name"]: entry for entry in body["controls"]}
        assert list(section) == ["WAF", "Encrypted", "Billing"]
        rows = {one["unit"]: one for one in section["WAF"]["rows"]}
        assert {unit: one["outcome"] for unit, one in rows.items()} == {
            "spoofing": "mitigates",
            "tampering": "no-finding",
            "repudiation": "no-finding",
            "denial-of-service": "left-out",
        }
        assert rows["spoofing"]["findings"] == ["S-01", "S-01-2"]
        assert rows["tampering"]["findings"] == []
        stride = PACKAGES["stride"].display_name
        assert rows["spoofing"]["title"] == f"{stride} spoofing (version 1.0)"
        assert rows["denial-of-service"]["title"] == (
            f"{stride} denial-of-service (version <b>0.9</b>)"
        )
        assert rows["denial-of-service"]["outcome_text"] == "left out"
        assert rows["repudiation"]["outcome_text"] == "no finding"
        assert rows["denial-of-service"]["meaning"] == (
            f"Left out: this row names version <b>0.9</b> of {stride}, and the"
            " analysis ran version 1.0, so the service did not read it."
        )
        assert rows["spoofing"]["meaning"].startswith("Mitigates: you state")
        assert "“Mitigation applied”" in rows["spoofing"]["meaning"]
        assert [one["outcome"] for one in section["Encrypted"]["rows"]] == [
            "wider-unit"
        ]
        assert section["WAF"]["outcome"] == "application"
        assert section["WAF"]["meaning"] == MATCH_MEANINGS["application"]
        assert [
            (fact["value"], fact["state"]) for fact in section["Encrypted"]["facts"]
        ] == [("AES-256", "written")]
        assert section["Encrypted"]["facts"][0]["meaning"] == FACT_MEANINGS["written"]
        assert section["Encrypted"]["elements"] == [
            {"id": "store:orders-db", "name": "Orders DB"}
        ]
        assert (section["Billing"]["state"], section["Billing"]["reason"]) == (
            "left-out",
            "missing-element",
        )
        [block] = [
            one for one in body["report"]["analyses"] if one["framework"] == "stride"
        ]
        assert block["claims"] == []
        assert [one["id"] for one in block["mitigated_claims"]] == ["S-01", "S-01-2"]

    def test_the_markdown_export_gives_each_outcome_its_sentence(self, mitigating):
        """A row of each :data:`~katra.job_controls.RowOutcome` shows in the
        Markdown export with its version, the sentence the page shows and each
        finding it covers."""
        from typing import get_args

        from katra.job_controls import RowOutcome, SectionEntry
        from webapp.report_export import controls_markdown

        owner, child, _ = mitigating
        sent = owner.client.get(f"/report/{child}/export.json").json()["controls"]
        entry = SectionEntry.model_validate(sent[0])
        [template] = entry.rows[:1]
        rows = [
            template.model_copy(
                update={
                    "unit": outcome,
                    "title": f"stride {outcome} (version {template.version})",
                    "outcome": outcome,
                    "meaning": f"The sentence of {outcome}.",
                    "findings": ["A-1"] if outcome == "mitigates" else [],
                }
            )
            for outcome in get_args(RowOutcome)
        ]
        text = "\n".join(controls_markdown([entry.model_copy(update={"rows": rows})]))
        for one in rows:
            label = f" · {one.label}" if one.label else ""
            assert f"- Row: {one.title}{label} — {one.meaning}" in text
        assert text.count("  - Finding: ") == 1
        assert "  - Finding: A-1" in text

    def test_the_page_and_the_markdown_export_read_the_title_of_a_row(self):
        """The page and the Markdown export read ``SectionRow.title`` for the
        framework, unit and version of a row, so neither spells that phrase."""
        import inspect

        from webapp.report_export import controls_markdown

        script = test_webapp.page_javascript("report_view.js")
        assert "${row.title}" in script
        assert "row.title" in inspect.getsource(controls_markdown)
        assert "(version " not in script + inspect.getsource(controls_markdown)

    def test_the_page_and_the_export_show_one_summary_of_each_stage(self, mitigating):
        from katra.job_controls import SectionEntry, section_summary

        owner, child, _ = mitigating
        sent = owner.client.get(f"/report/{child}/export.json").json()["controls"]
        summary = section_summary([SectionEntry.model_validate(one) for one in sent])
        rows = "1 mitigates, 2 wider unit, 2 no finding, 1 left out."
        assert summary == [
            ("Match", "3 copied: 2 applied, 1 left out."),
            ("Facts", "1 written."),
            ("Rows", rows),
        ]
        page = owner.client.get(f"/report/{child}").text
        assert test_webapp._island(page, "controls_summary") == [
            list(line) for line in summary
        ]
        markdown = owner.client.get(f"/report/{child}/export.md").text
        assert (
            "## Controls\n\n- Match: 3 copied: 2 applied, 1 left out.\n"
            f"- Facts: 1 written.\n- Rows: {rows}\n\n### WAF"
        ) in markdown

    def test_a_stage_with_no_count_says_none(self, mitigating):
        from katra.job_controls import SectionEntry, section_summary

        owner, child, _ = mitigating
        sent = owner.client.get(f"/report/{child}/export.json").json()["controls"]
        billing = SectionEntry.model_validate(sent[2]).model_copy(update={"rows": []})
        assert section_summary([billing]) == [
            ("Match", "1 copied: 1 left out."),
            ("Facts", "none."),
            ("Rows", "none."),
        ]

    def test_the_markdown_export_carries_the_section_as_text(self, mitigating):
        owner, child, _ = mitigating
        exported = owner.client.get(f"/report/{child}/export.md")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/markdown")
        text = exported.text
        stride = PACKAGES["stride"].display_name
        assert "## Controls" in text
        assert "### WAF" in text
        assert f"- Row: {stride} spoofing (version 1.0) — Mitigates: you state" in text
        assert "  - Finding: S-01\n  - Finding: S-01-2\n" in text
        assert (
            f"- Row: {stride} denial-of-service (version \\<b\\>0.9\\</b\\>) — Left"
            f" out: this row names version \\<b\\>0.9\\</b\\> of {stride}, and the"
            " analysis ran version 1.0" in text
        )
        assert "<b>0.9" not in text
        assert f"- Row: {stride} repudiation (version 1.0) — No finding: no" in text
        assert "— no-finding" not in text
        assert "AES-256 — the Control wrote it onto an open fact" in text
        assert "— written" not in text
        assert (
            "Protects the process “Billing”: left out, because no part of this"
            " description has the name or an alias." in text
        )
        assert "Protects the whole application: it applies with no match." in text
        assert "Protects the data store “Orders DB”: " in text
        assert "the store “" not in text
        assert "applied to Orders DB." in text

    def test_a_covered_finding_is_listed_only_under_mitigation_applied(
        self, mitigating
    ):
        """A covered finding sits in its own group of the Markdown export,
        with the row that covers it, and in no other findings list."""
        owner, child, _ = mitigating
        text = owner.client.get(f"/report/{child}/export.md").text
        stride = f"## {PACKAGES['stride'].display_name}"
        block = text[text.index(stride) :]
        block = block[: block.index("\n## ", len(stride))]
        findings = block[block.index("### Findings") :]
        assert "### Mitigation applied" in block
        findings = findings[: findings.index("### Mitigation applied")]
        assert "S-01" not in findings
        assert "No finding." in findings
        mitigated = block[block.index("### Mitigation applied") :]
        assert "- **S-01** Session cookie theft enables account takeover" in mitigated
        assert "- **S-01-2** Session cookie theft" in mitigated
        assert mitigated.count(f"  - Control: {_markdown(WAF_SPOOFING)}") == 2
        assert "### Ruled out" not in block

    def test_the_exports_and_the_pages_read_one_scope_phrase(self, mitigating):
        """The Markdown export, the JSON export, the report page and the
        Controls list (the form page and the Controls page) name each scope
        with :func:`scope_phrase`."""
        owner, child, _ = mitigating
        page = owner.client.get(f"/report/{child}").text
        sent = owner.client.get(f"/report/{child}/export.json").json()["controls"]
        markdown = owner.client.get(f"/report/{child}/export.md").text
        held = owner.client.get("/workspace/controls").json()
        for entry in [*test_webapp._island(page, "controls"), *sent, *held]:
            phrase = scope_phrase(ControlScope.model_validate(entry["scope"]))
            assert entry["scope_phrase"] == phrase
            assert f"Protects {phrase}: " in markdown

    def test_the_page_reads_the_state_words_and_the_mitigation(self, mitigating):
        """The page gets the words of each state, the heading of the group of
        covered findings and the words of each covering row from the service."""
        from katra.job_controls import MITIGATION_HEADING, RESOLUTION_WORDS

        owner, child, (waf, _, _) = mitigating
        page = owner.client.get(f"/report/{child}").text
        island = test_webapp._island(page, "mitigation")
        assert island["heading"] == MITIGATION_HEADING
        assert island["rows"]["stride"][f"{waf} spoofing"] == WAF_SPOOFING
        assert MITIGATION_HEADING == "Mitigation applied"
        states = {
            entry["state"]: entry["state_text"]
            for entry in test_webapp._island(page, "controls")
        }
        assert states == dict(RESOLUTION_WORDS)

    def test_the_csv_export_holds_a_row_for_each_finding(self, mitigating):
        owner, child, _ = mitigating
        exported = owner.client.get(f"/report/{child}/export.csv")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/csv")
        assert 'filename="report.csv"' in exported.headers["content-disposition"]
        assert exported.text.startswith("﻿")
        header, *rows = csv.reader(exported.text.removeprefix("﻿").splitlines())
        assert tuple(header) == CSV_COLUMNS
        stride = [dict(zip(header, one, strict=True)) for one in rows]
        stride = [one for one in stride if one["framework"] == "stride"]
        assert stride[0] == {
            "framework": "stride",
            "id": "S-01",
            "title": "Session cookie theft enables account takeover",
            "status": "needs-info",
            "severity": "high",
            "category": "spoofing",
            "affected elements": "Customer → Web App",
            "description": "Stolen session cookies let an attacker impersonate"
            " the customer against the web app.",
            "mitigation": "Set HttpOnly and Secure on cookies",
            "controls": WAF_SPOOFING,
            "based on": "Based on: System description",
            "quotes removed": "",
        }
        assert [one["id"] for one in stride] == ["S-01", "S-01-2"]

    def test_the_report_page_carries_the_section(self, mitigating):
        owner, child, _ = mitigating
        page = owner.client.get(f"/report/{child}").text
        assert [entry["name"] for entry in test_webapp._island(page, "controls")] == [
            "WAF",
            "Encrypted",
            "Billing",
        ]
        (sent,) = re.findall(
            r'<script type="application/json" id="controls"[^>]*>(.*?)</script>',
            page,
        )
        assert "\\u003cb>0.9" in sent

    def test_an_unknown_report_is_missing(self, mitigating):
        owner, _, _ = mitigating
        for path in ("export.md", "export.json", "export.csv"):
            assert owner.client.get(f"/report/job-missing/{path}").status_code == 404

    def test_one_owner_s_slow_section_leaves_another_owner_s_read_free(
        self, monkeypatch
    ):
        """One owner's slow sections queue behind each other, and never in
        front of another owner's report read (#2505)."""
        started, release = threading.Event(), threading.Event()

        def computing(controls, *args):
            if controls == ["slow"]:
                started.set()
                release.wait(10)
            return controls

        monkeypatch.setattr(report_page, "controls_section", computing)

        def record(owner_id: str, controls: list[str]) -> JobRecord:
            return cast(
                JobRecord,
                SimpleNamespace(
                    owner_id=owner_id,
                    controls=controls,
                    control_scopes=None,
                    control_facts=None,
                ),
            )

        report = cast(Report, SimpleNamespace(system_model=None, analyses=[]))

        async def section_of(record: JobRecord, report: Report) -> list:
            return await job_answers.built_off_loop(
                record.owner_id, partial(report_page._section, record, report)
            )

        async def scenario() -> list:
            async with anyio.create_task_group() as group:
                for _ in range(2):
                    group.start_soon(section_of, record("slow-owner", ["slow"]), report)
                # One slow read holds its thread; the other waits for a slot.
                assert await anyio.to_thread.run_sync(started.wait, 5)
                await wait_all_tasks_blocked()
                with anyio.fail_after(5):
                    other = await section_of(record("other-owner", ["fast"]), report)
                release.set()
            return other

        assert anyio.run(scenario) == ["fast"]
        assert job_answers._ALL_READS.total_tokens == 2

    @pytest.mark.parametrize("path", ["", "/export.md", "/export.json", "/export.csv"])
    def test_the_section_is_computed_off_the_event_loop(
        self, mitigating, monkeypatch, path
    ):
        """The section reads each row of each Control of the job, and on the
        event loop's thread a slow read stops each other request of the web
        app (#2505)."""
        owner, child, _ = mitigating
        loops = []

        def computing(*args):
            try:
                loops.append(asyncio.get_running_loop())
            except RuntimeError:
                loops.append(None)
            return controls_section(*args)

        monkeypatch.setattr(report_page, "controls_section", computing)
        answered = owner.client.get(f"/report/{child}{path}")
        assert answered.status_code == 200, answered.text
        assert loops == [None]


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_the_csv_export_reads_each_lane_through_lane_of(framework):
    report = sound_report(framework)
    (block,) = [one for one in report.analyses if one.framework == framework]
    header, *rows = csv.reader(io.StringIO(report_csv(report, [])))
    cells = [dict(zip(header, one, strict=True)) for one in rows]
    claims = [*block.claims, *block.rejected_claims]
    assert [one["id"] for one in cells] == [claim.id for claim in claims]
    assert [one["category"] for one in cells] == [
        str(lane_of(claim) or "") for claim in claims
    ]
    assert {one["framework"] for one in cells} == {framework}


def test_the_judgement_cells_name_each_judgement_field_of_each_record():
    """The table is keyed by the field, so a new package needs no row. Each
    judgement field a package's record declares has a row, and each row's
    field has its judgement type wherever a record declares it. The CSV reads
    the verdict as the status, so the verdict has no row."""
    from tests.test_evals_content import _is_shared_judgement, _ruled_records

    records = _ruled_records()
    declared = {
        name
        for record in records
        for name, field in record.model_fields.items()
        if _is_shared_judgement(field.annotation)
    }
    assert declared - {"verdict"} == set(JUDGEMENT_CELLS)
    assert all(
        _is_shared_judgement(record.model_fields[name].annotation)
        for record in records
        for name in JUDGEMENT_CELLS
        if name in record.model_fields
    )


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_the_report_page_reads_the_judgement_cells_the_csv_writes(framework):
    """``severityLevel`` and ``mitigationSummaries`` in report_view.js read the
    fields that :data:`JUDGEMENT_CELLS` reads, so each claim of each package is
    put to both."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH to run the page's script")
    script = test_webapp.page_javascript("report_view.js")
    helpers = "\n".join(
        re.search(rf"^\s*const {name} = .*;$", script, re.MULTILINE).group(0)
        for name in ("severityLevel", "mitigationSummaries")
    )
    claims = [
        claim
        for block in sound_report(framework).analyses
        for claim in [*block.claims, *block.rejected_claims]
    ]
    assert claims
    dumped = json.dumps([claim.model_dump(mode="json") for claim in claims])
    program = (
        f"{helpers}\nconst claims = {dumped};\n"
        "console.log(JSON.stringify(claims.map((t) =>"
        ' [severityLevel(t), mitigationSummaries(t).join(" | ")])));'
    )
    done = subprocess.run(
        [node, "-"], input=program, capture_output=True, text=True, check=True
    )
    assert json.loads(done.stdout) == [
        [cells["severity"], cells["mitigations"]]
        for cells in map(judgement_cells, claims)
    ]


def _section(owner, child) -> list:
    """The Controls section of the report of ``child``, as its JSON export
    sends it."""
    from katra.job_controls import SectionEntry

    sent = owner.client.get(f"/report/{child}/export.json").json()["controls"]
    return [SectionEntry.model_validate(one) for one in sent]


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋"])
def test_a_csv_cell_that_reads_as_a_formula_starts_with_an_apostrophe(mitigating, lead):
    owner, child, _ = mitigating
    body = owner.client.get(f"/report/{child}/export.json").json()["report"]
    claim = body["analyses"][0]["mitigated_claims"][0]
    claim["title"] = f'{lead}HYPERLINK("https://evil.example", "a, b")'
    claim["description"] = 'Two lines,\nwith "quotes".'
    text = report_csv(Report.model_validate(body), _section(owner, child))
    row = list(csv.reader(io.StringIO(text)))[1]
    assert row[2] == f'\'{lead}HYPERLINK("https://evil.example", "a, b")'
    assert row[7] == 'Two lines,\nwith "quotes".'


@pytest.mark.parametrize(
    ("title", "cell"),
    [
        # A spreadsheet that splits on ";" or on a tab starts a cell there, and
        # it starts a row at a line break, because the quote is not at the
        # start of its cell.
        ("Spoofed login;=cmd|' /C calc'!A0;", "Spoofed login;'=cmd|' /C calc'!A0;"),
        ("Spoofed login\t@SUM(1)", "Spoofed login\t'@SUM(1)"),
        ("Spoofed login;＝1", "Spoofed login;'＝1"),
        ("Spoofed login;+1", "Spoofed login;'+1"),
        ('Spoofed login;"=1+1;x', "Spoofed login;'\"=1+1;x"),
        ('Spoofed login\t"@SUM(1)\tx', "Spoofed login\t'\"@SUM(1)\tx"),
        ('Spoofed login\n"=1+1\nx', "Spoofed login\n'\"=1+1\nx"),
        ("A well-known key; a second point", "A well-known key; a second point"),
        ("Tokens = secrets - salt", "Tokens = secrets - salt"),
        ("Two lines\r\n\n=text\n- a bullet", "Two lines\r\n\n'=text\n'- a bullet"),
        ("Two lines\r\n\nof text - plain", "Two lines\r\n\nof text - plain"),
    ],
)
def test_a_csv_cell_has_no_formula_after_a_separator(mitigating, title, cell):
    owner, child, _ = mitigating
    body = owner.client.get(f"/report/{child}/export.json").json()["report"]
    body["analyses"][0]["mitigated_claims"][0]["title"] = title
    text = report_csv(Report.model_validate(body), _section(owner, child))
    for delimiter in ",;\t":
        cells = [
            part
            for row in csv.reader(io.StringIO(text), delimiter=delimiter)
            for part in row
        ]
        assert not [part for part in cells if part.startswith(tuple("=+-@＝＋－＠"))]
    assert list(csv.reader(io.StringIO(text)))[1][2] == cell


@pytest.mark.parametrize(
    ("title", "cell"),
    [
        (" =1+1", "' =1+1"),
        (" =1+1", "' =1+1"),
        ("　@SUM(1)", "'　@SUM(1)"),
        ("\u000b+1", "'\u000b+1"),
        (' "=1+1', "' \"=1+1"),
        ("Spoofed login; =1+1", "Spoofed login;' =1+1"),
        ("Spoofed login; 　-1", "Spoofed login;' 　-1"),
        ("Spoofed login\n =1+1", "Spoofed login\n' =1+1"),
        ("A well-known key; a second point", "A well-known key; a second point"),
    ],
)
def test_a_csv_cell_has_no_formula_after_leading_white_space(mitigating, title, cell):
    """A spreadsheet can drop the white space at the start of a cell and read
    the formula after it, so the guard reads past that white space."""
    owner, child, _ = mitigating
    body = owner.client.get(f"/report/{child}/export.json").json()["report"]
    body["analyses"][0]["mitigated_claims"][0]["title"] = title
    text = report_csv(Report.model_validate(body), _section(owner, child))
    assert list(csv.reader(io.StringIO(text)))[1][2] == cell


@pytest.mark.parametrize(
    ("value", "escaped"),
    [
        ("see https://evil.example/x", "see https\\://evil.example/x"),
        ("www.evil.example", "www\\.evil.example"),
        ("_www.evil.example", "\\_www\\.evil.example"),
        ("*WWW.evil.example", "\\*WWW\\.evil.example"),
        ("mail a@b.example", "mail a\\@b.example"),
        ("[x](javascript:y) <b>", "\\[x\\](javascript:y) \\<b\\>"),
        ("AES-256. Done.", "AES-256. Done."),
    ],
)
def test_the_markdown_export_escapes_markup_and_autolinks(value, escaped):
    from webapp.report_export import _text

    assert _text(value) == escaped


class TestTheTables:
    """Each table of the pages names each member of its set, so no value
    shows as ``undefined``."""

    def test_no_page_script_copies_a_sentence_of_a_service_table(self):
        """The pause, the reopened analysis, the report page and the Controls
        page read these sentences from the service, so no script holds one."""
        from katra.job_controls import (
            COVER_MEANINGS,
            USED_STATE_WORDS,
        )
        from tests.test_webapp import page_javascript
        from webapp.controls_page import SCOPE_HINTS

        scripts = "".join(
            page_javascript(name)
            for name in ("form_controls.js", "report_view.js", "controls.js")
        )
        sentences = [
            *COVER_MEANINGS.values(),
            *FACT_MEANINGS.values(),
            *filter(None, SCOPE_HINTS.values()),
            USED_STATE_WORDS["pending"],
            "left out, because",
        ]
        assert not [sentence for sentence in sentences if sentence in scripts]
        assert '"Mitigation applied"' not in scripts

    def test_each_row_meaning_formats_with_the_row_values(self):
        """The section formats every meaning with the row's version, its
        framework and the version the analysis ran, so no meaning holds a
        brace that the format reads."""
        from katra.job_controls import ROW_MEANINGS

        for meaning in ROW_MEANINGS.values():
            meaning.format(version="v", framework="f", ran="r")

    def test_the_page_tables_name_each_member(self):
        from typing import get_args

        from katra.controls import ScopeType
        from katra.job_controls import (
            COVER_MEANINGS,
            FACT_COUNT_WORDS,
            LEFT_OUT_MEANINGS,
            RESOLUTION_WORDS,
            ROW_MEANINGS,
            USED_STATE_WORDS,
            CoverReason,
            FactState,
            LeftOutReason,
            MatchOutcome,
            ResolutionState,
            RowOutcome,
            UsedState,
        )
        from webapp.controls_page import SCOPE_HINTS

        assert set(SCOPE_HINTS) == set(get_args(ScopeType))
        assert set(COVER_MEANINGS) == set(get_args(CoverReason))
        assert set(RESOLUTION_WORDS) == set(get_args(ResolutionState))
        assert set(USED_STATE_WORDS) == set(get_args(UsedState))

        assert set(SCOPE_WORDS) == set(get_args(ScopeType))
        assert set(ROW_MEANINGS) == set(get_args(RowOutcome))
        assert set(FACT_COUNT_WORDS) == set(get_args(FactState))
        assert set(MATCH_MEANINGS) == set(get_args(MatchOutcome))
        assert set(LEFT_OUT_MEANINGS) == set(get_args(LeftOutReason))
        assert set(FACT_MEANINGS) == set(get_args(FactState))

    def test_the_element_type_nouns_name_each_prefix_in_glossary_words(self):
        """Each element type prefix has a noun, and each noun is a
        GLOSSARY.md term."""
        from typing import get_args

        from katra.system_model import ElementPrefix

        assert set(ELEMENT_TYPE_NOUNS) == set(get_args(ElementPrefix))
        glossary = (REPO_ROOT / "GLOSSARY.md").read_text(encoding="utf-8")
        for noun in ELEMENT_TYPE_NOUNS.values():
            assert f"**{noun.title()}**" in glossary, noun

    def test_no_page_script_holds_an_element_type_or_scope_type_word(self):
        """Each page names an element type or a scope type with the words the
        server sends, which the Markdown export reads too. A noun that equals
        its key is also the key a script compares, so only the other words
        are refused.

        The test reads a word as a whole string in any of the three quotes,
        the form a table of words takes. It does not read a word in a sentence
        of a page, because page prose names a type in its own words, as in "a
        rectangle is an external entity".
        """
        words = {
            word
            for key, word in [
                *ELEMENT_TYPE_NOUNS.items(),
                *((key, words.noun) for key, words in SCOPE_WORDS.items()),
                *((key, words.label) for key, words in SCOPE_WORDS.items()),
            ]
            if word != key
        }
        for name in test_webapp.STATIC_SCRIPTS:
            script = test_webapp.page_javascript(name)
            for word in words:
                for quote in "\"'`":
                    assert f"{quote}{word}{quote}" not in script, (name, word)

    def test_the_fact_kind_tables_name_each_scope_and_kind(self):
        from typing import get_args

        from katra.controls import (
            SCOPE_FACT_KINDS,
            SCOPE_FACT_REFUSALS,
            ControlFactKind,
            ScopeType,
        )
        from webapp.controls_page import _FACT_OFFERS

        assert set(SCOPE_FACT_KINDS) == set(get_args(ScopeType))
        assert set(SCOPE_FACT_REFUSALS) == set(get_args(ScopeType))
        assert set(_FACT_OFFERS) == set(get_args(ControlFactKind))
        assert set().union(*SCOPE_FACT_KINDS.values()) == set(get_args(ControlFactKind))

    def test_the_page_offers_only_statements_of_a_protection(self):
        from webapp.controls_page import scope_types

        offered = {
            row["type"]: {one["label"] for one in row["statements"]}
            for row in scope_types()
        }
        assert offered["application"] == set()
        assert "Encrypts its data at rest." in offered["store"]
        assert "Only the internal network can reach it." in offered["process"]
        assert "The internet cannot reach it." in offered["process"]
        assert not any("?" in label for label in set().union(*offered.values()))

    def test_each_statement_the_page_offers_is_one_the_document_keeps(self):
        # The page and the document read the protective answer from two
        # places, so each tick must save.
        from webapp.controls_page import scope_types

        for scope_row in scope_types():
            for one in scope_row["statements"]:
                value = one["answer"] or "AES-256 by the KMS"
                fact = (
                    {"key": one["key"], "facets": {one["facet"]: value}}
                    if one["facet"]
                    else {"key": one["key"], "value": value}
                )
                scope = {"type": scope_row["type"], "name": "Orders DB", "aliases": []}
                held = ControlDocument.model_validate(
                    {
                        "id": "control-" + "a" * 32,
                        "name": "Tick",
                        "scope": scope,
                        "facts": [fact],
                        "rows": [],
                    }
                )
                assert held.facts, one["label"]
