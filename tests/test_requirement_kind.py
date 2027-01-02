"""The folder of a requirement framework gives its record types (ADR 0190).

A second standard of the kind ``requirement`` comes from a trial folder with a catalog
of its own, and no Python. It takes a name of the closed set of names, because a claim
holds no other one. Each test holds ASVS and the trial standard at the same time, so a
type that reads the catalog of the other one fails.
"""

from __future__ import annotations

import json
import shutil
from types import MappingProxyType
from typing import NamedTuple, cast

import pytest
from pydantic import ValidationError

from evals.harness.paths import REPO_ROOT
from katra import frameworks
from katra.claims import CONDITIONAL_GROUNDS, Claim, Proposal, ScopeRefusal
from katra.critic import assemble_claims, complete_rulings
from katra.critic_round import rulings_of
from katra.evidence import evidence_catalog, resolve_proposals
from katra.frameworks import (
    PACKAGES,
    SCHEMAS,
    FrameworkPackage,
    FrameworkPackageError,
    FrameworkSchemas,
    folder,
    question_kinds_of,
)
from katra.frameworks.folder import Catalog, RequirementLevel
from katra.frameworks.requirement import (
    DraftRequirementRuling,
    RequirementAnalysis,
    requirement_framework,
)
from katra.graph_api import RecordGraph, graph_elements, graph_text
from katra.sources import text_digest
from tests.factories import sample_ruling, valid_model

GRAPH = RecordGraph.of_projected(valid_model(), None)
CATALOG = evidence_catalog(valid_model())
#: A fact that the input states, so it opens no question.
STATED = next(
    ref for ref, ground in CATALOG.items() if ground.kind not in CONDITIONAL_GROUNDS
)
TEXT = "Verify that the trial standard has words of its own."


class Standard(NamedTuple):
    package: FrameworkPackage
    schemas: FrameworkSchemas

    @property
    def record(self) -> type[DraftRequirementRuling]:
        return cast(type[DraftRequirementRuling], self.package.record)

    @property
    def catalog(self) -> Catalog:
        return self.record.catalog


ASVS = Standard(PACKAGES["asvs"], SCHEMAS["asvs"])


@pytest.fixture
def trial(tmp_path, monkeypatch) -> Standard:
    """A standard with another version, subject and lane. Its requirement V6.2.1 has
    another text and level, and it asks for a document. It has no V6.2.2."""
    root = tmp_path / "stride"
    shutil.copytree(REPO_ROOT / "frameworks" / "asvs", root)
    for name in (
        "framework.toml",
        "catalog.json",
        "applicability.json",
        "lead_rules/rules.toml",
    ):
        text = (root / name).read_text("utf-8")
        text = text.replace('"5.0.0"', '"9.1"')
        for key in ('"lane": ', "lane = "):
            text = text.replace(f'{key}"authentication"', f'{key}"sign-in"')
        (root / name).write_text(text, "utf-8")
    catalog = json.loads((root / "catalog.json").read_text("utf-8"))
    rows = [one for one in catalog["requirements"] if one["id"] != "V6.2.2"]
    next(one for one in rows if one["id"] == "V6.2.1").update(text=TEXT, level=3)
    written = json.dumps(catalog | {"requirements": rows})
    (root / "catalog.json").write_text(written, "utf-8")
    rules = json.loads((root / "applicability.json").read_text("utf-8"))
    rules["requirements"] = [x for x in rules["requirements"] if x["id"] != "V6.2.2"]
    (root / "applicability.json").write_text(json.dumps(rules), "utf-8")
    lines = json.loads((root / "questions.json").read_text("utf-8"))
    del lines["V6.2.2"]
    lines["V6.2.1"]["line"] = "Does {element} follow the trial standard?"
    (root / "questions.json").write_text(json.dumps(lines), "utf-8")
    described = (root / "framework.toml").read_text("utf-8")
    old = text_digest((REPO_ROOT / "frameworks/asvs/catalog.json").read_text("utf-8"))
    described = (
        described.replace(old, text_digest(written))
        .replace("every web application or service", "every mobile application")
        .replace('"V6.1.1",', '"V6.1.1", "V6.2.1",')
    )
    (root / "framework.toml").write_text(described, "utf-8")

    monkeypatch.setattr(folder, "DEFAULT_FRAMEWORKS_DIR", tmp_path)
    package, schemas = requirement_framework(folder.load_folder("stride"))
    schemas.rulings.question_kinds = question_kinds_of(package)
    for table, held in (("PACKAGES", package), ("SCHEMAS", schemas)):
        carried = {**getattr(frameworks, table), "stride": held}
        monkeypatch.setattr(frameworks, table, MappingProxyType(carried))
    return Standard(package, schemas)


def _answer(held: Standard, lane: str, **fields: object) -> list[Proposal]:
    """One answer of the lane agent, as the lane schema of ``held`` reads it."""
    answer = {
        "title": "No password rule is stated",
        "description": "The input does not say.",
        "evidence_refs": [STATED],
        "requirement": "2.1",
        "direction_and_kind": "gap",
    }
    schema = held.schemas.lane_proposals(lane)
    return list(schema.model_validate({"claims": [answer | fields]}).claims)


def _filed(held: Standard, lane: str) -> Claim:
    """The draft that the service makes of one answer of the lane agent."""
    resolved = resolve_proposals(
        _answer(held, lane), CATALOG, held.package, lane, graph_text(GRAPH)
    )
    (draft,) = resolved.drafts
    return draft


def _block(
    held: Standard, draft: Claim, level: RequirementLevel
) -> RequirementAnalysis:
    ruling = sample_ruling(draft.id).model_dump(
        exclude={"confidence", "recommendation"}
    )
    rulings = complete_rulings([draft], rulings_of([ruling], held.schemas))
    done = assemble_claims([draft], rulings, GRAPH, held.schemas, ruled_in=())
    block = cast(type[RequirementAnalysis], held.schemas.block)
    return block(
        framework=held.package.name,
        framework_version=held.package.version,
        disclaimer="A trial framework.",
        level=level,
        claims=done.claims,
        summary=block.summarize(done.claims, []),
        scope=block.scope_entries(
            lanes=held.package.lanes,
            claims=done.claims,
            options={"level": level},
            refusal=None,
            deferred={},
            ruled_out={},
            ruled_in={},
        ),
    )


def test_two_standards_file_rule_on_and_count_a_finding(trial):
    for held, lane, claim_id, size in (
        (ASVS, "authentication", "v5.0.0-6.2.1", 345),
        (trial, "sign-in", "v9.1-6.2.1", 344),
    ):
        draft = _filed(held, lane)
        block = _block(held, draft, 3)

        assert (draft.id, draft.framework) == (claim_id, held.package.name)
        assert block.block_issues(set(graph_elements(GRAPH))) == []
        assert block.summary.by_chapter == {lane: 1}
        assert len(block.scope) == size - 1
        again = held.schemas.block.model_validate_json(block.model_dump_json())
        assert again == block


def test_each_record_reads_the_catalog_of_its_own_folder(trial):
    mine, other = _filed(ASVS, "authentication"), _filed(trial, "sign-in")
    records = (ASVS.record, trial.record)

    assert [one.unit_of(mine) for one in records] == ["V6.2.1", ""]
    assert [one.unit_of(other) for one in records] == ["", "V6.2.1"]
    assert [one.unit_band("V6.2.1").label for one in records] == ["level 1", "level 3"]
    assert trial.record.unit_text(other) == TEXT != ASVS.record.unit_text(mine)
    assert trial.package.rank(other).label == "level 3"
    lines = [one.question_line(draft) for one, draft in zip(records, (mine, other))]
    assert lines[1] and lines[1].line == "Does {element} follow the trial standard?"
    assert lines[0] != lines[1]
    assert [
        held.package.id_rule.known(lane, "2.2")
        for held, lane in ((ASVS, "authentication"), (trial, "sign-in"))
    ] == [True, False]


def test_each_record_decides_with_the_catalog_of_its_own_folder(trial):
    for held, lane, subject, units in (
        (ASVS, "authentication", "every web application or service", 70),
        (trial, "sign-in", "every mobile application", 68),
    ):
        options = {"level": 1}
        entries = held.record.applicability(GRAPH, options)
        always = [one.reason for one in entries if one.unconditional]

        assert len(entries) == units
        assert always
        assert all(one.startswith(f"Applies to {subject}: ") for one in always)
        chapter = held.record.units_for({"level": 3}, lane)
        assert "V6.2.1" in chapter
        assert ("V6.2.2" in chapter) is (held is ASVS)


def test_each_standard_knows_its_own_document_requirements(trial):
    found = [
        held.record.partition_proposals(
            _answer(held, lane, direction_and_kind="question-code"),
            lane,
            ("prose",),
            (),
            CATALOG,
        )[1]
        for held, lane in ((ASVS, "authentication"), (trial, "sign-in"))
    ]
    assert found == [{"V6.2.1": "code"}, {}]


def test_each_lane_schema_offers_the_keys_of_its_own_catalog(trial):
    for held, lane, offered in (
        (ASVS, "authentication", True),
        (trial, "sign-in", False),
    ):
        schema = json.dumps(held.schemas.lane_proposals(lane).model_json_schema())
        assert '"2.1"' in schema
        assert ('"2.2"' in schema) is offered
        assert held.schemas.lane_proposals(lane) is held.schemas.lane_proposals(lane)


def test_each_block_lists_the_scope_of_its_own_catalog(trial):
    refusal = ScopeRefusal("undecidable", "the input never says")
    for held, size in ((ASVS, 345), (trial, 344)):
        entries = held.schemas.block.scope_entries(
            lanes=(),
            claims=[],
            options={"level": 3},
            refusal=refusal,
            deferred={},
            ruled_out={},
            ruled_in={},
        )
        assert len(entries) == size


def test_a_record_refuses_a_chapter_of_the_other_standard(trial):
    for held, lane, foreign in (
        (ASVS, "authentication", "sign-in"),
        (trial, "sign-in", "authentication"),
    ):
        draft = _filed(held, lane).model_dump()
        with pytest.raises(ValidationError, match="chapter"):
            held.record.model_validate(draft | {"chapter": foreign})
        block = _block(held, _filed(held, lane), 3).model_dump()
        block["summary"]["by_chapter"] = {foreign: 1}
        with pytest.raises(ValidationError, match="by_chapter"):
            held.schemas.block.model_validate(block)


def test_a_folder_with_no_catalog_makes_no_requirement_framework():
    with pytest.raises(FrameworkPackageError, match="has no catalog"):
        requirement_framework(folder.load_folder("stride"))
