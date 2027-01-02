"""The folder of a threat framework gives its record types (ADR 0190).

A second framework of the kind ``threat`` comes from a trial folder with lanes of its
own, and no Python. It takes a name of the closed set of names, because a claim holds
no other one.
"""

from __future__ import annotations

import json
import shutil
from types import MappingProxyType
from typing import NamedTuple

import pytest
from pydantic import ValidationError

from evals.harness.paths import REPO_ROOT
from katra import frameworks
from katra.claims import Claim, RuledClaim
from katra.controls import CONTROL_ROW_FIELD_MAX_CHARS
from katra.critic import assemble_claims, complete_rulings
from katra.critic_round import rulings_of
from katra.evidence import evidence_catalog, resolve_proposals
from katra.frameworks import (
    PACKAGES,
    SCHEMAS,
    FrameworkPackage,
    FrameworkSchemas,
    folder,
    question_kinds_of,
)
from katra.frameworks.threat import ThreatAnalysis, threat_framework
from katra.graph_api import RecordGraph, graph_elements, graph_text
from tests.factories import sample_proposal, sample_ruling, valid_model

GRAPH = RecordGraph.of_projected(valid_model(), None)
LANES = ("linking", "tampering", "detecting")


class Trial(NamedTuple):
    package: FrameworkPackage
    schemas: FrameworkSchemas


@pytest.fixture
def trial(tmp_path, monkeypatch) -> Trial:
    root = tmp_path / "asvs"
    shutil.copytree(REPO_ROOT / "frameworks" / "stride", root)
    for path in (
        root / "framework.toml",
        root / "lead_rules/rules.toml",
        root / "lead_rules/rules.rego",
    ):
        text = path.read_text("utf-8")
        text = text.replace("spoofing", "linking").replace("repudiation", "detecting")
        path.write_text(text.replace('prefix = "S"', 'prefix = "L"'), "utf-8")
    monkeypatch.setattr(folder, "DEFAULT_FRAMEWORKS_DIR", tmp_path)
    package, schemas = threat_framework(folder.load_folder("asvs"))
    schemas.rulings.question_kinds = question_kinds_of(package)
    for table, held in (("PACKAGES", package), ("SCHEMAS", schemas)):
        carried = {**getattr(frameworks, table), "asvs": held}
        monkeypatch.setattr(frameworks, table, MappingProxyType(carried))
    return Trial(package, schemas)


def _filed(trial: Trial, lane: str, **fields: str) -> Claim:
    """The draft that the service makes of one answer of the lane agent."""
    answer = {"claims": [sample_proposal(**fields).model_dump()]}
    batch = trial.schemas.lane_proposals(lane).model_validate(answer)
    resolved = resolve_proposals(
        batch.claims,
        evidence_catalog(valid_model()),
        trial.package,
        lane,
        graph_text(GRAPH),
    )
    (draft,) = resolved.drafts
    return draft


def _ruled(trial: Trial, draft: Claim) -> tuple[list[RuledClaim], list[RuledClaim]]:
    rulings = complete_rulings(
        [draft], rulings_of([sample_ruling(draft.id).model_dump()], trial.schemas)
    )
    done = assemble_claims([draft], rulings, GRAPH, trial.schemas, ruled_in=())
    return list(done.claims), list(done.rejected_claims)


def _block(trial: Trial, kept: list[RuledClaim]) -> ThreatAnalysis:
    block = trial.schemas.block
    made = block(
        framework="asvs",
        framework_version=trial.package.version,
        disclaimer="A trial framework.",
        claims=kept,
        summary=block.summarize(kept, []),
    )
    assert isinstance(made, ThreatAnalysis)
    return made


def test_a_second_folder_files_rules_on_and_counts_a_finding(trial):
    draft = _filed(trial, "linking")
    kept, rejected = _ruled(trial, draft)
    block = _block(trial, kept)

    assert (draft.id, draft.framework, trial.package.control_unit_of(draft)) == (
        "L-01",
        "asvs",
        "linking",
    )
    assert not rejected
    assert block.block_issues(set(graph_elements(GRAPH))) == []
    assert block.summary.by_category == {"linking": 1}
    again = trial.schemas.block.model_validate_json(block.model_dump_json())
    assert again == block


def test_the_block_counts_the_lanes_of_the_folder_and_no_other(trial):
    kept, _ = _ruled(trial, _filed(trial, "linking"))
    block = _block(trial, kept)
    stored = block.model_dump()
    stored["summary"]["by_category"] = {"spoofing": 1}
    with pytest.raises(ValidationError, match="by_category"):
        trial.schemas.block.model_validate(stored)

    block.summary.by_category["linking"] = 2
    assert block.block_issues(set(graph_elements(GRAPH))) == [
        "summary.by_category does not match the asvs analysis's own contents"
    ]


def test_the_verb_table_of_the_folder_decides_the_lanes_of_a_verb(trial):
    draft = _filed(trial, "linking", verb="flood")
    kept, rejected = _ruled(trial, draft)

    assert not kept
    assert rejected[0].verdict.rejected_because == "lane"
    assert "denial-of-service" in rejected[0].verdict.reason


def test_the_longest_lanes_of_a_folder_fit_a_rejection_and_a_control(
    trial, monkeypatch
):
    lanes = tuple(
        f"{number:0{folder.MAX_LANE_CHARS}}" for number in range(folder.MAX_LANES)
    )
    monkeypatch.setattr(trial.package.record, "lanes_of_verb", {"flood": lanes})
    _, rejected = _ruled(trial, _filed(trial, "linking", verb="flood"))

    assert rejected[0].verdict.rejected_because == "lane"
    assert lanes[-1] in rejected[0].verdict.reason
    assert folder.MAX_LANE_CHARS <= CONTROL_ROW_FIELD_MAX_CHARS


def test_the_lanes_of_the_folder_are_the_closed_set_of_the_record(trial):
    """A stored finding of another framework of the kind is refused."""
    draft = _filed(trial, "linking").model_dump()

    for package, lane in ((trial.package, "spoofing"), (PACKAGES["stride"], "linking")):
        with pytest.raises(ValidationError, match="category"):
            package.record.model_validate({**draft, "category": lane})


def test_two_frameworks_of_the_kind_change_nothing_in_each_other(trial):
    stride = json.dumps(SCHEMAS["stride"].block.model_json_schema())
    other = json.dumps(trial.schemas.block.model_json_schema())

    assert "linking" not in stride
    assert "spoofing" not in other
    assert trial.schemas.block.__name__ == "AsvsAnalysis"
    assert SCHEMAS["stride"].block.__name__ == "StrideAnalysis"
    assert SCHEMAS["stride"].ruled_record is not trial.schemas.ruled_record


def test_no_answer_schema_of_the_kind_holds_a_lane():
    """The service knows the lane of each agent, so no answer names one."""
    schemas = SCHEMAS["stride"]
    sent = json.dumps(
        [shape.model_json_schema() for shape in (schemas.proposals, schemas.rulings)]
    )
    assert not [lane for lane in PACKAGES["stride"].lanes if f'"{lane}"' in sent]
