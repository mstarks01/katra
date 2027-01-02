"""The Candidates that a Claim answers, from the lane input to the report page
(#3129, ADR 0185).

A lane agent states the link, and code checks it. No value of the link costs a
Claim or a lane, no critic reads it, and code adds none.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import ValidationError

from evals.harness.paths import REPO_ROOT
from katra import graph, graph_state, report_marks
from katra.assertions import AssertionCatalog, AssertionRecord, Qualifier
from katra.candidates import (
    CONDITIONAL_SCOPES,
    Candidate,
    CandidateSet,
    as_lanes_read,
    by_id,
    generate_candidates,
    leads,
)
from katra.claims import (
    MAX_REFS_PER_PROPOSAL,
    NOT_A_CANDIDATE_ID,
    REFUSED_REFERENCE,
    AnsweredCandidate,
    UnresolvedCandidate,
)
from katra.critic_round import CriticRound
from katra.evidence import prepared_model
from katra.fan_in import FanIn, fan_in
from katra.frameworks import PACKAGES, TEXT_PACKAGES, FrameworkName, schemas_for
from katra.graph import unfence
from katra.graph_api import RecordGraph, SystemGraph
from katra.graph_state import FrameworkNodes
from katra.jobs import Checkpoint, JobRecord, PipelineCompleted, Resumption
from katra.markdown_loader import MarkdownLoader
from katra.preparation import LaneInputs, framework_lane_inputs
from katra.prompts import ANALYZE_PROMPT_NAME
from katra.report import Report
from katra.report_marks import (
    ANSWERED_NOTE,
    answered_leads,
    dropped_candidate_lines,
)
from katra.scopes import SCOPE_RULE_VERSION
from katra.system_model import ElementControl, SystemModel
from katra.target_batches import batch_candidates, joined_proposals
from tests.factories import (
    SCRIPTED_FRAMEWORKS,
    adk_runner,
    claims_json,
    in_thread,
    refused_projections,
    sample_proposal,
    sample_report,
    sample_ruling,
    sample_selection,
    sample_threat,
    scripted_pipeline,
    valid_model,
)
from tests.test_control_coverage import _app, _row
from tests.test_graph_api import CREDENTIAL, LOGIN, TOKEN, _subjects, row
from tests.test_pipeline import CRITIC, block
from tests.test_projection_record import SOURCES, stored
from tests.test_prompt_lints import PACKAGE_LOADERS
from tests.test_scoped_leads import catalog_of, held
from tests.test_stride_rule_parity import name_of, parity
from tests.test_stride_rule_parity import record as parity_record
from webapp.report_export import report_markdown
from webapp.report_page import _marks_payload

STRIDE = PACKAGES["stride"]


def open_model() -> SystemModel:
    """The shared valid model, where the sources say nothing about the controls
    of the login. The scripted lane of each package has two leads or more, and
    the tampering lane has one."""
    model = valid_model()
    (login,) = (flow for flow in model.data_flows if flow.id == LOGIN)
    login.authentication = ElementControl(state="unknown", detail="not said")
    login.encryption_in_transit = ElementControl(state="unknown", detail="not said")
    model.external_entities[0].kind = "external-system"
    model.processes[0].description = "Serves the login page."
    return model


GRAPH = RecordGraph.of_projected(open_model(), None)
#: The rows of a job whose spoofing lane has a conditional lead: one of the two
#: facts names an environment.
OPEN_ROWS = [
    row(LOGIN, "credential-presented", TOKEN, quote="session token"),
    row(
        TOKEN,
        "credential-rotation",
        "not-rotated",
        quote="token sits in a vault",
        scope=[Qualifier(kind="environment", value="production")],
    ),
]
STANDING = "spoofing-standing-credential"


def lane_candidates(graph_: SystemGraph, framework: FrameworkName, lane: str):
    package = PACKAGES[framework]
    return by_id(
        as_lanes_read(generate_candidates(graph_, package.lanes, package.rules))[lane]
    )


SPOOFING = lane_candidates(GRAPH, "stride", "spoofing")


def merged(refs: Any, framework: FrameworkName = "stride", **fields: Any) -> FanIn:
    """The fan-in of the one scripted proposal of ``framework``, whose lane
    answered with ``refs`` as its Candidate IDs, through the JSON that a node
    reads."""
    script = SCRIPTED_FRAMEWORKS[framework]
    (proposal,) = json.loads(script.proposal)["claims"]
    answer = json.dumps({"claims": [proposal | {"candidate_refs": refs} | fields]})
    batch = schemas_for(framework).proposals.model_validate_json(answer)
    return fan_in({script.lane: batch}, PACKAGES[framework], GRAPH, {})


def dropped(found: FanIn) -> list[tuple[str, str]]:
    return [(each.reference, each.cause) for each in found.marks.unresolved_candidates]


def critic_reads(found: FanIn, framework: FrameworkName) -> str:
    """The view of the drafts of ``found`` that their critic reads."""
    view = CriticRound.of(
        framework,
        GRAPH,
        found.drafts,
        found.marks,
        quotes_checked=found.quotes_checked,
        ruled_in=(),
    ).view()
    return json.dumps(view)


@pytest.mark.parametrize("framework", TEXT_PACKAGES)
def test_each_candidate_of_a_lane_has_its_own_id(framework):
    package = PACKAGES[framework]
    found = as_lanes_read(generate_candidates(GRAPH, package.lanes, package.rules))
    for held_set in found.values():
        assert len(by_id(held_set)) == len(held_set.candidates)


@pytest.mark.parametrize("entry", parity(), ids=name_of)
def test_a_rule_and_its_elements_name_one_candidate_of_a_lane(entry):
    """A stored link holds the rule and the elements, so no lane has two
    Candidates of one rule on the same elements."""
    model, catalog = parity_record(entry)
    typed = RecordGraph.of_projected(prepared_model(model, catalog), catalog)
    for package in TEXT_PACKAGES.values():
        found = generate_candidates(typed, package.lanes, package.rules)
        assert len(leads(found)) == sum(len(each.candidates) for each in found.values())


def test_a_target_batch_shows_the_ids_of_the_whole_lane():
    whole = as_lanes_read(generate_candidates(GRAPH, STRIDE.lanes, STRIDE.rules))[
        "spoofing"
    ]
    targets = ("entity:customer", "process:web-app")
    for target in targets:
        for candidate in batch_candidates(whole, (target,), targets).candidates:
            assert SPOOFING[candidate.id] == candidate


def test_an_id_is_no_part_of_what_a_rule_gives():
    """The JSON of a Candidate that no lane reads holds no ID, so the digests
    of the rules and an archived lane input read as they did."""
    plain = generate_candidates(GRAPH, STRIDE.lanes, STRIDE.rules)["spoofing"]
    assert all("id" not in each for each in plain.model_dump()["candidates"])
    assert CandidateSet.model_validate_json(plain.model_dump_json()) == plain


def lane_input(model: SystemModel, catalog: AssertionCatalog | None) -> LaneInputs:
    """What the STRIDE lanes read, as the prepare node renders it."""
    return framework_lane_inputs(
        FrameworkNodes("stride"),
        RecordGraph.of_projected(model, catalog),
        {},
        PACKAGE_LOADERS["stride"],
    )


@pytest.mark.parametrize("name", held()["cases"])
def test_only_a_conditional_lead_says_that_its_facts_are_not_settled(name):
    """The lane agent reads one sentence on each conditional lead. Each other
    lead and each question keep the text that the rules give."""
    case = held()["cases"][name]
    catalog = catalog_of(case["rows"])
    rules = generate_candidates(
        RecordGraph.of_projected(valid_model(), catalog), STRIDE.lanes, STRIDE.rules
    )
    for lane, rendered in lane_input(valid_model(), catalog).artifacts.items():
        found = json.loads(unfence(rendered["candidates"]))
        for lead in found["candidates"]:
            is_open = lead.get("scope_evidence") == "conditional"
            assert lead.pop("scope_note", None) == (
                CONDITIONAL_SCOPES if is_open else None
            )
            del lead["id"]
        assert found == rules[lane].model_dump(mode="json")


@pytest.mark.parametrize("framework", TEXT_PACKAGES)
def test_a_proposal_names_none_one_or_several_candidates(framework):
    script = SCRIPTED_FRAMEWORKS[framework]
    read = lane_candidates(GRAPH, framework, script.lane)
    assert len(read) > 1
    for refs in ([], list(read)[:1], list(read)):
        found = merged(refs, framework)
        (draft,) = found.drafts
        assert draft.id == script.claim_id
        assert found.marks.answered_candidates == [
            AnsweredCandidate(
                claim_id=draft.id,
                rule_id=read[ref].rule_id,
                element_ids=read[ref].element_ids,
            )
            for ref in refs
        ]
        assert dropped(found) == []


def test_the_prompt_names_the_list():
    """An agent fills only a list that its prompt names."""
    prompt = MarkdownLoader(REPO_ROOT / "prompts").load(ANALYZE_PROMPT_NAME)
    assert "- **`candidate_refs`** — " in prompt


@pytest.mark.parametrize("framework", TEXT_PACKAGES)
def test_the_schema_of_a_lane_shows_the_list_as_it_shows_the_evidence_list(framework):
    """A provider accepts the list where it accepts its sibling. The field that
    code writes is not in the schema."""
    schema = json.dumps(schemas_for(framework).proposals.model_json_schema())
    assert "other_batch_candidate_refs" not in schema
    (fields,) = [
        found["properties"]
        for found in json.loads(schema)["$defs"].values()
        if "candidate_refs" in found.get("properties", {})
    ]
    shape = {key: fields["candidate_refs"][key] for key in ("type", "items")}
    assert shape == {"type": "array", "items": {"type": "string"}}
    assert fields["candidate_refs"].keys() == fields["evidence_refs"].keys()
    assert fields["candidate_refs"]["maxItems"] == fields["evidence_refs"]["maxItems"]


@pytest.mark.parametrize(
    ("refs", "answered", "marks"),
    [
        ([], 0, []),
        (None, 0, []),
        (["C1", " C1 ", "C1"], 1, []),
        (["", "  "], 0, []),
        (["C99"], 0, [("C99", "unknown")]),
        (["c1"], 0, [("c1", "unknown")]),
        ("C1", 1, []),
        (1, 0, [(NOT_A_CANDIDATE_ID, "unknown")]),
        ({"id": "C1"}, 0, [(NOT_A_CANDIDATE_ID, "unknown")]),
        (["C1", 7, None, ["C1"]], 1, [(NOT_A_CANDIDATE_ID, "unknown")]),
        ([10**4000], 0, [(NOT_A_CANDIDATE_ID, "unknown")]),
        (["x" * 900], 0, [("x" * 300, "unknown")]),
        (["see https://example.com/a"], 0, [(REFUSED_REFERENCE, "unknown")]),
        (["\u202eC1"], 0, [(REFUSED_REFERENCE, "unknown")]),
        (["process:web-app"], 0, [("process:web-app", "unknown")]),
    ],
    ids=lambda value: repr(value)[:30],
)
def test_no_shape_of_the_list_costs_the_claim(refs, answered, marks):
    found = merged(refs)
    assert [draft.id for draft in found.drafts] == ["S-01"]
    assert len(found.marks.answered_candidates) == answered
    assert dropped(found) == marks
    assert found.marks.dropped_claims == []


def test_a_list_past_its_limit_keeps_the_first_ids_and_one_mark():
    refs = [f"X{place}" for place in range(5000)]
    found = merged(["C1", *refs])
    assert len(found.drafts) == 1
    assert len(found.marks.answered_candidates) == 1
    marks = dropped(found)
    assert marks[:-1] == [(ref, "unknown") for ref in refs[: MAX_REFS_PER_PROPOSAL - 1]]
    assert marks[-1] == (refs[MAX_REFS_PER_PROPOSAL - 1], "over-limit")


def test_an_id_of_another_target_batch_is_marked_and_the_claim_stays():
    """Each batch reads its own Candidates, so a proposal cannot answer one that
    only another call of the lane read."""
    batches = [("entity:customer",), ("process:web-app",)]
    lane = CandidateSet(
        lane="spoofing",
        questions={"R1": "one?", "R2": "two?"},
        candidates=tuple(
            Candidate(id=ref, rule_id=rule, lane="spoofing", element_ids=(element,))
            for ref, rule, element in (
                ("C1", "R1", "entity:customer"),
                ("C2", "R2", "process:web-app"),
            )
        ),
    )
    answers = [
        [{"affected_element_ids": [own], "candidate_refs": ["C1", " C2", "C9"]}]
        for (own,) in batches
    ]
    kept, strays = joined_proposals("stride", "spoofing", batches, answers, lane)

    assert strays == []
    assert [
        (entry["candidate_refs"], entry["other_batch_candidate_refs"]) for entry in kept
    ] == [(["C1", "C9"], ["C2"]), (["C2", "C9"], ["C1"])]

    found = merged(["C1"], other_batch_candidate_refs=["C2"])
    assert len(found.drafts) == len(found.marks.answered_candidates) == 1
    assert dropped(found) == [("C2", "other-target-batch")]


def test_the_limit_counts_the_ids_of_the_call_first():
    """An ID of another batch takes no place from a good one."""
    others = [f"C{place}" for place in range(100, 100 + MAX_REFS_PER_PROPOSAL)]
    found = merged(["C1"], other_batch_candidate_refs=others)
    assert len(found.marks.answered_candidates) == 1
    assert dropped(found) == [
        *((ref, "other-target-batch") for ref in others[:-1]),
        (others[-1], "over-limit"),
    ]


def test_a_claim_that_two_drafts_share_has_the_candidates_of_the_kept_draft():
    script = SCRIPTED_FRAMEWORKS["asvs"]
    (proposal,) = json.loads(script.proposal)["claims"]
    first, *others = lane_candidates(GRAPH, "asvs", script.lane)
    lost = {"evidence_refs": ["crossing:flow:ghost"], "candidate_refs": ["C98"]}
    batch = schemas_for("asvs").proposals.model_validate(
        {
            "claims": [
                proposal | lost,
                proposal | {"candidate_refs": [first]},
                proposal | {"candidate_refs": ["C99", *others]},
            ]
        }
    )
    found = fan_in({script.lane: batch}, PACKAGES["asvs"], GRAPH, {})
    assert len(found.drafts) == len(found.marks.answered_candidates) == 1
    assert dropped(found) == []


@pytest.mark.parametrize("framework", TEXT_PACKAGES)
def test_the_link_changes_no_draft_and_no_input_of_the_critic(framework):
    """The critic reads the same bytes, and each Claim ID and each count of the
    coverage stays."""

    def read(refs: list[str]) -> tuple[Any, ...]:
        found = merged(refs, framework)
        drafts = [draft.model_dump_json() for draft in found.drafts]
        return drafts, critic_reads(found, framework), found.coverage

    lane = SCRIPTED_FRAMEWORKS[framework].lane
    assert read([]) == read([*lane_candidates(GRAPH, framework, lane), "C99"])


# --- Through a job ------------------------------------------------------------


def run_job(
    checkpoint: Checkpoint, refs: Mapping[str, list[str]], *, follow_up: bool = False
) -> tuple[Report, str]:
    """The Report of a job that runs from ``checkpoint``, whose lanes name the
    Candidates ``refs`` holds by claim, and what its critic read. The critic
    keeps S-01, rejects S-02 and keeps T-01, which a Control covers."""

    def claims(lane: str, *ids: str) -> str:
        return claims_json(
            *(sample_proposal(one, lane, candidate_refs=refs[one]) for one in ids)
        )

    rejected = {"rejected_because": "reasoning", "reason": "It does not follow."}
    replies = {
        graph_state.Lane("stride", "spoofing").node_name: claims(
            "spoofing", "S-01", "S-02"
        ),
        graph_state.Lane("stride", "tampering").node_name: claims("tampering", "T-01"),
        CRITIC: claims_json(
            sample_ruling("S-01"),
            sample_ruling("S-02", verdict=rejected),
            sample_ruling("T-01"),
        ),
    }
    pipeline, models = scripted_pipeline(replies, entry=graph.ENTRY_RESUME)
    job = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=SOURCES,
        frameworks=sample_selection(),
        controls=[_app(_row("tampering", "stride"))],
        resumption=Resumption(
            follow_up=follow_up, parent_id="job-parent", checkpoint=checkpoint
        ),
    )
    job.transition("running")

    async def on_node(node: str) -> None:
        del node

    outcome = in_thread(adk_runner(pipeline).run(job, on_node))
    assert isinstance(outcome, PipelineCompleted)
    return outcome.report, "\n".join(models[CRITIC].seen)


def open_checkpoint() -> Checkpoint:
    catalog = AssertionCatalog(subjects=_subjects(CREDENTIAL), entries=OPEN_ROWS)
    return Checkpoint(
        system_model=open_model(),
        assertions=AssertionRecord(proposed=len(catalog.entries), catalog=catalog),
    )


def ids_of(checkpoint: Checkpoint, lane: str) -> dict[str, str]:
    """The ID of each Candidate of ``lane``, by its rule. One element has one
    lead of each rule here."""
    return {
        found.rule_id: ref
        for ref, found in lane_candidates(checkpoint.graph(), "stride", lane).items()
    }


def open_refs(start: Checkpoint) -> dict[str, list[str]]:
    """What the lanes of :func:`run_job` name: S-01 and S-02 the conditional
    lead, S-02 an ID that names nothing too, and T-01 a lead of its lane."""
    standing = ids_of(start, "spoofing")[STANDING]
    tampering = next(iter(ids_of(start, "tampering").values()))
    return {"S-01": [standing], "S-02": [standing, "C99"], "T-01": [tampering]}


def test_each_claim_keeps_its_link_through_the_critic_a_save_and_a_follow_up():
    start = open_checkpoint()
    refs = open_refs(start)

    report, critic_read = run_job(start, refs)
    unlinked, critic_read_without = run_job(start, {one: [] for one in refs})

    held_block = block(report)
    assert [claim.id for claim in held_block.claims] == ["S-01"]
    assert [claim.id for claim in held_block.mitigated_claims] == ["T-01"]
    assert [claim.id for claim in held_block.rejected_claims] == ["S-02"]
    links = {
        each.claim_id: each.rule_id for each in held_block.answered_candidates or ()
    }
    assert links.keys() == {"S-01", "S-02", "T-01"}
    assert links["S-01"] == links["S-02"] == STANDING
    assert [
        (each.claim_id, each.reference) for each in held_block.unresolved_candidates
    ] == [("S-02", "C99")]
    assert critic_read == critic_read_without
    assert block(unlinked).answered_candidates == []
    assert [claim.id for claim in block(unlinked).all_claims()] == [
        claim.id for claim in held_block.all_claims()
    ]

    again = stored(report)
    assert block(again) == held_block
    before = answered_leads(held_block, report.graph())
    assert answered_leads(block(again), again.graph()) == before
    (lead,) = before["S-01"]
    assert lead.scopes.startswith(
        "The facts behind this question hold together only if"
    )
    assert [(each.reason, len(each.facts)) for each in lead.comparisons] == [
        ("A fact names an environment, and another fact names none", 2)
    ]
    assert any(TOKEN in fact for fact in lead.comparisons[0].facts)

    later, _ = run_job(Checkpoint.of_report(again), refs, follow_up=True)
    assert block(later).answered_candidates == held_block.answered_candidates
    assert answered_leads(block(later), later.graph()) == before


def test_a_report_with_no_record_of_links_loads_and_says_nothing():
    """A Report from before the field holds ``None``, which is not "no claim
    names a Candidate"."""
    payload = sample_report().model_dump(mode="json")
    del payload["analyses"][0]["answered_candidates"]
    del payload["analyses"][0]["unresolved_candidates"]
    old = Report.model_validate(payload)
    assert block(old).answered_candidates is None
    assert answered_leads(block(old), old.graph()) == {}


def test_a_link_on_an_element_that_the_model_does_not_hold_is_refused():
    link = AnsweredCandidate(
        claim_id="S-01", rule_id=STANDING, element_ids=("process:ghost",)
    )
    with pytest.raises(ValueError, match="answered candidate of claim 'S-01'"):
        sample_report(answered_candidates=[link])


@pytest.mark.parametrize("field", ["answered_candidates", "unresolved_candidates"])
def test_a_block_with_a_candidate_link_names_the_version_of_its_rules(field):
    """A page computes the lead of a link again, so a load refuses a block with a
    link, or with a dropped ID, and no version or another version. A block with
    neither loads with no version."""
    version = STRIDE.candidate_rules_version
    payload = shown_report().model_dump(mode="json")
    (held_block,) = payload["analyses"]
    held_block |= {"answered_candidates": [], "unresolved_candidates": []} | {
        field: held_block[field]
    }
    assert held_block[field]

    loaded = Report.model_validate(payload)
    assert bool(answered_leads(block(loaded), loaded.graph())) == (
        field == "answered_candidates"
    )
    held_block["candidate_rules_version"] = version + 1
    with pytest.raises(ValidationError, match=f"rules version {version + 1}, and"):
        Report.model_validate(payload)
    held_block["candidate_rules_version"] = None
    with pytest.raises(ValidationError, match="holds no candidate rules version"):
        Report.model_validate(payload)
    held_block[field] = []
    assert Report.model_validate(payload)


# --- In the views of a report -------------------------------------------------


def shown_report() -> Report:
    """A Report whose finding names a settled lead, and one that the rules do
    not give, and an ID that code dropped for each cause."""
    settled = next(iter(SPOOFING.values()))
    report = sample_report(
        [sample_threat()],
        answered_candidates=[
            AnsweredCandidate(
                claim_id="S-01",
                rule_id=settled.rule_id,
                element_ids=settled.element_ids,
            ),
            AnsweredCandidate(
                claim_id="S-01", rule_id="gone-rule", element_ids=("process:web-app",)
            ),
        ],
        unresolved_candidates=[
            UnresolvedCandidate(
                claim_id="S-01", reference="<b>C9</b>", cause="unknown"
            ),
            UnresolvedCandidate(
                claim_id="S-01", reference="C8", cause="other-target-batch"
            ),
            UnresolvedCandidate(claim_id="S-01", reference="C7", cause="over-limit"),
        ],
        candidate_rules_version=STRIDE.candidate_rules_version,
    )
    model = open_model()
    return Report.model_validate(
        report.model_dump(mode="json")
        | {
            "system_model": model.model_dump(mode="json"),
            "boundary_crossings": [
                crossing.model_dump(mode="json")
                for crossing in model.boundary_crossings()
            ],
        }
    )


def test_the_page_and_the_markdown_export_say_the_same_of_a_link():
    report = shown_report()
    payload = _marks_payload(report, report.graph())
    answered = payload["answered"]["stride"]
    settled, gone = (answered["leads"][at] for at in answered["by_claim"]["S-01"])
    markdown = report_markdown("Order Service", report, [])

    assert payload["answered_note"] == ANSWERED_NOTE
    assert ANSWERED_NOTE in markdown
    rule = next(iter(SPOOFING.values())).rule_id
    (question,) = [each.question for each in STRIDE.rules if each.rule_id == rule]
    assert settled["question"] == question
    assert (settled["scopes"], settled["comparisons"]) == ("", ())
    assert gone["question"].endswith("(gone-rule)")
    assert "gone-rule" in markdown
    lines = dropped_candidate_lines(block(report))["S-01"]
    assert payload["dropped_candidates"]["stride"]["S-01"] == lines
    assert [line.rsplit(": ", 1)[1] for line in lines] == ["<b>C9</b>", "C8", "C7"]
    assert "<b>" not in markdown


def scoped_report(name: str, claims: int = 1) -> Report:
    """A Report over the catalog of the case ``name`` of ``scoped-leads.json``,
    where each of ``claims`` findings answers each lead of the case."""
    case = held()["cases"][name]
    catalog = catalog_of(case["rows"])
    record = AssertionRecord(
        proposed=len(catalog.entries),
        catalog=catalog,
        scope_rule_version=SCOPE_RULE_VERSION,
    )
    ids = [f"S-{place:02}" for place in range(1, claims + 1)]
    return sample_report(
        [sample_threat(one) for one in ids],
        assertions=refused_projections(record),
        answered_candidates=[
            AnsweredCandidate(
                claim_id=one, rule_id=lead["rule_id"], element_ids=lead["element_ids"]
            )
            for one in ids
            for lead in case["leads"]
        ],
        candidate_rules_version=STRIDE.candidate_rules_version,
    )


@pytest.mark.parametrize("name", held()["cases"])
def test_each_scoped_lead_is_named_by_its_rule_and_its_elements(name):
    """The leads of a case, open ones too, are apart by the two parts of a link,
    and a finding shows each open comparison in words."""
    report = scoped_report(name)
    found = generate_candidates(report.graph(), STRIDE.lanes, STRIDE.rules)
    assert len(leads(found)) == sum(len(each.candidates) for each in found.values())

    stored_leads = held()["cases"][name]["leads"]
    shown = answered_leads(block(report), report.graph()).get("S-01", [])
    starts = {"mixed": "Some facts behind", "conditional": "The facts behind"}
    reasons = {
        "scope-on-some-facts": "A fact names",
        "different-values": "The facts name ",
    }
    assert len(shown) == len(stored_leads)
    for lead, expected in zip(shown, stored_leads, strict=True):
        evidence = expected.get("scope_evidence")
        is_open = expected.get("scope_open", {"comparisons": []})["comparisons"]
        assert lead.scopes.startswith(starts[evidence]) if evidence else not lead.scopes
        assert [each.facts for each in lead.comparisons] == [
            tuple(each["facts"]) for each in is_open
        ]
        for line, each in zip(lead.comparisons, is_open, strict=True):
            assert line.reason.startswith(reasons[each["reason"]])


@pytest.mark.parametrize(
    "name",
    ["a known environment and its short name", "two environments that are not known"],
)
def test_an_open_difference_of_environments_does_not_say_that_they_differ(name):
    """The names differ, and nothing settles if the environments do."""
    report = scoped_report(name)
    ((lead,),) = answered_leads(block(report), report.graph()).values()
    assert [each.reason for each in lead.comparisons] == [
        "The facts name environments in different words"
    ]


def test_a_lead_says_how_many_comparisons_it_leaves_out():
    start = open_checkpoint()
    lead = lane_candidates(start.graph(), "stride", "spoofing")[
        ids_of(start, "spoofing")[STANDING]
    ]
    assert lead.scope_open is not None
    link = AnsweredCandidate(
        claim_id="S-01", rule_id=lead.rule_id, element_ids=lead.element_ids
    )
    words = {
        count: report_marks._answered_lead(
            link,
            "Why?",
            lead.model_copy(
                update={
                    "scope_open": lead.scope_open.model_copy(update={"left_out": count})
                }
            ),
        ).left_out
        for count in (0, 1, 300)
    }
    assert words == {
        0: "",
        1: "1 more open comparison",
        300: "300 more open comparisons",
    }


def test_the_payload_and_the_export_write_the_comparisons_of_a_lead_once():
    """The agents control the count of links. Forty findings on one lead write
    its comparisons as often as one finding does. A browser test holds the page."""
    name = "two principals, and one is open"
    (lead,) = held()["cases"][name]["leads"]
    (comparison,) = lead["scope_open"]["comparisons"]
    for claims in (1, 40):
        report = scoped_report(name, claims)
        payload = _marks_payload(report, report.graph())["answered"]["stride"]
        markdown = report_markdown("Order Service", report, [])
        (shown,) = payload["leads"]
        assert shown["shown_in"] == "S-01"
        assert payload["by_claim"] == {claim.id: [0] for claim in block(report).claims}
        assert markdown.count("where environment is staging") == 1
        assert markdown.count("S-01 shows what is open.") == claims - 1
    assert "where environment is staging" in " ".join(comparison["facts"])
