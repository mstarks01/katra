"""What ``prepare`` gives the lane agents, with no session (ADR 0178)."""

from __future__ import annotations

import ast
import copy
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import GoldenCase, load_corpus
from katra.assertions import AssertionProposal, AssertionRecord, CatalogProposal
from katra.claims import FrameworkName
from katra.frameworks import PACKAGES
from katra.frameworks.stride.record import STRIDE_CATEGORIES
from katra.graph import preparation_inputs
from katra.graph_api import RecordGraph
from katra.graph_state import (
    STATE_BOUNDARY_CROSSINGS,
    STATE_DOMAIN_SKILLS,
    STATE_EVIDENCE_CATALOG,
    STATE_SYSTEM_MODEL,
    Lane,
    LaneArtifact,
)
from katra.markdown_loader import MarkdownLoader
from katra.preparation import Preparation, derive_preparation, render_crossings
from katra.sources import render_fenced
from katra.system_model import UNKNOWN, Assumption, SystemModel, control_from_text
from tests.factories import DEFAULT_FRAMEWORKS, repo_package_loaders, valid_model

BOTH: tuple[FrameworkName, ...] = ("asvs", "stride")
ASVS_OPTIONS = {"asvs": {"level": 1}}

#: A row whose value the catalog projects into the ``exposure`` of the web app.
INTERNAL = CatalogProposal(
    assertions=[
        AssertionProposal(
            subject_type="component",
            subject="process:web-app",
            predicate="internet-exposure",
            value="internal",
            basis="inferred",
            explanation="the description says who can reach the web app",
        )
    ]
)


def derive(
    model: SystemModel,
    frameworks: Sequence[FrameworkName] = DEFAULT_FRAMEWORKS,
    options: Mapping[str, Any] | None = None,
) -> Preparation:
    """The preparation of ``model`` with no assertion pass."""
    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), None)
    return derive_preparation(
        inputs,
        options or {},
        frameworks,
        MarkdownLoader(REPO_ROOT / "domains"),
        repo_package_loaders(frameworks),
    )


@pytest.mark.parametrize("module", ["preparation", "extraction_gate"])
def test_the_module_reaches_no_session_deadline_or_graph(module: str):
    """The effects of ``prepare`` and of the validate nodes stay in
    ``katra.graph`` (ADR 0178)."""
    path = REPO_ROOT / "src" / "katra" / f"{module}.py"
    imported = {
        name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
        for name in (getattr(node, "module", None), alias.name)
    }

    assert not imported & {
        "graph",
        "katra.graph",
        "job_deadline",
        "katra.job_deadline",
        "GraphKeys",
        "SessionState",
    }


@pytest.mark.parametrize("projected", [False, True])
def test_the_derivation_leaves_its_input_unchanged(projected: bool):
    """The session holds the model and the options, and only ``prepare``
    writes the session. A catalog that moves a field gives a new model."""
    model = valid_model()
    record = AssertionRecord.of(INTERNAL, model, {}) if projected else None
    given = (model.model_dump(mode="json"), record, copy.deepcopy(ASVS_OPTIONS))
    before = copy.deepcopy(given)

    inputs, projected_model, _ = preparation_inputs(given[0], given[1])
    derive_preparation(
        inputs,
        given[2],
        BOTH,
        MarkdownLoader(REPO_ROOT / "domains"),
        repo_package_loaders(BOTH),
    )

    assert given == before
    assert (projected_model is not None) is projected


@pytest.mark.parametrize("case", load_corpus(CORPUS_DIR), ids=lambda case: case.id)
def test_each_lane_reads_each_document_that_its_fired_rules_name(case: GoldenCase):
    """The preparation drops no matched note and no matched case of a corpus
    model, so each document is in the text that the lane reads."""
    prepared = derive(case.model, BOTH, ASVS_OPTIONS)
    loaders = repo_package_loaders(BOTH)

    kinds: tuple[tuple[str, LaneArtifact], ...] = (
        ("notes", "reference_notes"),
        ("cases", "prior_cases"),
    )

    dropped = [
        f"{framework} {lane}: {kind}/{document}"
        for framework, held in prepared.lanes.items()
        for lane, found in held.inputs.candidates.items()
        for kind, artifact in kinds
        for document, rules in getattr(PACKAGES[framework].knowledge, kind).items()
        if {candidate.rule_id for candidate in found.candidates}.intersection(rules)
        and loaders[framework].load(f"{kind}/{document}").strip()
        not in held.inputs.artifacts[lane][artifact]
    ]

    assert not dropped


def test_prepare_derives_crossings_rather_than_trusting_them():
    prepared = derive(valid_model())

    assert prepared.output["element_count"] == 7
    assert prepared.output["crossing_count"] == 1
    # Four, because a flow says what it does: the login flow's `operations`
    # is `unknown`, and an unstated attribute is a fact an agent may ground a
    # question on. `_attribute_entry` reads every type-specific field through
    # `control_state`, so the catalog holds each such field with no change of
    # its own.
    assert prepared.output["evidence_count"] == 4
    assert (
        "flow:entity:customer>process:web-app>login"
        in prepared.rendered[STATE_BOUNDARY_CROSSINGS]
    )
    assert "process:web-app" in prepared.rendered[STATE_SYSTEM_MODEL]


@pytest.mark.parametrize(
    ("assumed", "placed"),
    [
        ((), True),
        (("entity:customer",), True),
        (("process:web-app",), True),
        (("entity:customer", "process:web-app"), True),
        (("process:web-app",), False),
    ],
)
def test_each_crossing_reads_as_the_json_form_of_a_boundary_crossing(
    assumed: tuple[str, ...], placed: bool
):
    """The crossing block of the typed graph is the JSON form of each
    Boundary Crossing of the model: its zones, ``decided`` and each end whose
    zone an Assumption names."""
    model = valid_model()
    model.assumptions += [
        Assumption(
            assumption="the zone is inferred",
            element_id=element_id,
            attribute="trust_zone",
            basis="the sources name no zone",
        )
        for element_id in assumed
    ]
    if not placed:
        model.data_stores[0].trust_zone = UNKNOWN
    crossings = model.boundary_crossings()
    assert any(crossing.assumed_endpoints for crossing in crossings) == bool(assumed)

    assert render_crossings(RecordGraph.of_projected(model, None)) == render_fenced(
        [crossing.model_dump(mode="json") for crossing in crossings]
    )


def test_prepare_marks_an_undecidable_crossing_in_the_block_the_agents_read():
    """ADR 0039 rule 4 reaches a lane agent and the critic through this block.

    Both prompts tell their reader what ``decided`` means, and both read this
    rendering. Dumping the crossing without defaults would take the field away
    and leave the instruction pointing at nothing, so the field is asserted in
    the text rather than on the object.
    """
    model = valid_model()
    model.data_stores[0].trust_zone = UNKNOWN

    prepared = derive(model)

    # Two: the login flow crosses, and the store's flow cannot be compared. Eligibility
    # for analysis is what the second one confers.
    assert prepared.output["crossing_count"] == 2
    block = prepared.rendered[STATE_BOUNDARY_CROSSINGS]
    assert '"decided": false' in block
    assert '"decided": true' in block


def test_prepare_shows_the_agents_the_evidence_catalog_as_references():
    """The closed set an agent picks from, and no more than that.

    Rendered as a table of IDs and what each asserts, never as the resolved
    objects: the fields behind an entry are element and flow IDs of the model in
    the block above, so sending those too would restate what the agent is
    already reading. The table shape is load-bearing rather than cosmetic — a
    JSON array of IDs read as a specimen of the format and got composed from
    (#138).
    """
    prepared = derive(valid_model())

    rendered = prepared.rendered[STATE_EVIDENCE_CATALOG]
    assert "| `crossing:flow:entity:customer>process:web-app>login` |" in rendered
    assert "crosses a trust boundary" in rendered
    assert not rendered.lstrip().startswith("["), "a list is what agents composed from"


def test_prepare_strips_the_source_fields_from_the_rendered_model():
    """The agents and the critic read the model; only ``{input_text}`` has quotes.

    Once the full source text is in the same request, an element's excerpt is a
    lossy duplicate of it — and leaving it in preserves exactly the failure
    finding-level attribution was written against: an agent reaching for the
    nearest excerpt instead of the span that triggered its finding.
    """
    model = valid_model()
    excerpt = model.processes[0].citations[0].excerpt
    assert excerpt, "the fixture must carry an excerpt for this to prove anything"

    prepared = derive(model)

    rendered = prepared.rendered[STATE_SYSTEM_MODEL]
    assert excerpt not in rendered
    for field in ("citations", "source_excerpt", "source_label", "source_speaker"):
        assert field not in rendered
    # notes stays: the prompt binds it, and it is what lets the critic spot a
    # quote lifted out of a note — which the ladder verifies happily.
    assert "notes" in rendered


def test_prepare_renders_each_lanes_candidates_under_its_own_key():
    """One session state for all the lane agents: a lane cannot read another's leads."""
    prepared = derive(valid_model())

    for category in STRIDE_CATEGORIES:
        text = prepared.rendered[Lane("stride", category).key("candidates")]
        assert f'"lane": "{category}"' in text
        others = set(STRIDE_CATEGORIES) - {category}
        assert not any(f'"lane": "{other}"' in text for other in others)


def test_prepare_gives_each_lane_its_own_denominators():
    """The scope line is per lane because the rule counts are.

    Elements and crossings are properties of the model and identical across the
    six, but which rules ran and how many fired is not — and a lane reading
    another's firing count would be told it had leads it never got.
    """
    prepared = derive(valid_model())

    for category in STRIDE_CATEGORIES:
        text = prepared.rendered[Lane("stride", category).key("scope")]
        assert f"{category} rules ran" in text
        assert "7 elements" in text


def test_prepare_fences_candidate_facts():
    """Facts carry caller words, so they get the model's own fencing."""
    prepared = derive(valid_model())

    text = prepared.rendered[Lane("stride", "information-disclosure").key("candidates")]
    assert text.startswith("```")


def test_prepare_selects_domain_packs_from_the_model():
    prepared = derive(valid_model())

    # The fixture runs FastAPI over HTTPS against Cloud SQL Postgres.
    assert prepared.output["domain_packs"] == ["http-api", "databases"]
    assert "# HTTP and API Security" in prepared.rendered[STATE_DOMAIN_SKILLS]


def test_prepare_renders_no_pack_block_when_none_is_earned():
    model = valid_model()
    model.processes[0].technology = "a shell script"
    model.data_stores[0].technology = "a flat file"
    for flow in model.data_flows:
        flow.protocol = "local"
        flow.authentication = control_from_text("a shared unix account")

    prepared = derive(model)

    assert prepared.rendered[STATE_DOMAIN_SKILLS] == ""


def test_prepare_measures_no_catalog_leads_where_it_holds_no_catalog():
    """``None`` and not 0: a job that ran no pass measured nothing."""
    prepared = derive(valid_model())

    assert prepared.lanes["stride"].retrieved["catalog_leads"] is None


def test_a_lane_agent_is_told_which_level_its_job_asked_for():
    """A framework whose options select what applies has to tell its agents.

    Rendered neutrally, from the package's own field names: this seam knows no
    package, and a framework with no options renders nothing extra.
    """
    prepared = derive(valid_model(), BOTH, ASVS_OPTIONS)

    asvs_scope = prepared.rendered[Lane("asvs", "cryptography").key("scope")]
    stride_scope = prepared.rendered[Lane("stride", "spoofing").key("scope")]

    assert "asvs with level 1" in asvs_scope
    assert "asked for" not in stride_scope


def test_a_lane_agent_is_told_what_the_applicability_rule_decided():
    """#1291: the prepared prompt carries the rule's applies and open lists."""
    prepared = derive(valid_model(), BOTH, ASVS_OPTIONS)

    asvs_scope = prepared.rendered[
        Lane("asvs", "encoding-and-sanitization").key("scope")
    ]
    stride_scope = prepared.rendered[Lane("stride", "spoofing").key("scope")]

    assert "apply by the service's rule" in asvs_scope
    assert "is open" in asvs_scope
    assert "is open" not in stride_scope
