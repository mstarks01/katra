"""What a lead shows where the scopes of its facts do not settle a join.

``tests/fixtures/scoped-leads.json`` holds the cases: the rows of a catalog, and
the leads that the rules of STRIDE give from them, as the prompt of a lane shows
them. It also holds the versions of the rules that gave the leads. After a
change on purpose to a rule, step ``SCOPE_RULE_VERSION`` or the
``candidate_rules_version`` of STRIDE, then write the leads again with
``python -m tests.test_scoped_leads --write``. The writer refuses other leads
for the same rows where no version changed.
"""

from __future__ import annotations

import json
import weakref
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from katra.assertions import (
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    SupportSpan,
    assertion_id,
)
from katra.candidates import (
    MAX_FACT_CHARS,
    MAX_OPEN_CHARS,
    Candidate,
    JoinedFacts,
    generate_candidates,
)
from katra.claims import Ground
from katra.frameworks import PACKAGES
from katra.graph_api import ANY_SCOPE, RecordGraph, SettledFacts, SystemGraph
from katra.scopes import SCOPE_RULE_VERSION, KnownEnvironment, ScopeJoin, join_scopes
from katra.sources import ANSWERS_LABEL
from tests.factories import (
    refused_projections,
    sample_report,
    sample_threat,
    valid_model,
)
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_catalog_properties import JOIN_RULES
from tests.test_graph_api import CLERK, LOGIN, NOTES, TOKEN, _subjects
from tests.test_projection_record import stored
from tests.test_scopes import fact, named

STRIDE = PACKAGES["stride"]

FIXTURE = Path(__file__).parent / "fixtures" / "scoped-leads.json"
GUEST = "principal:guest"


@cache
def held() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(FIXTURE.read_text())
    return found


def catalog_of(rows: list[dict[str, Any]]) -> AssertionCatalog:
    """The catalog of ``rows``, each with the parts of its assertion ID, and
    with an ``origin`` where that is not the assertion pass."""
    span = SupportSpan(source_label=NOTES, digest="0" * 64, start=0, end=1, quote="q")
    said = span.model_copy(update={"source_label": ANSWERS_LABEL})
    return AssertionCatalog(
        subjects=_subjects(
            Subject(id=CLERK, type="principal", label="clerk"),
            Subject(id=GUEST, type="principal", label="guest"),
            Subject(id=TOKEN, type="credential", label="session token"),
        ),
        entries=[
            Assertion(
                subject=row["subject"],
                predicate=row["predicate"],
                value=row["value"],
                scope=[Qualifier(kind=k, value=v) for k, v in row.get("scope", [])],
                basis="stated",
                origin=row.get("origin", "assertion-pass"),
                support=[said if row.get("origin") == "answer" else span],
            )
            for row in rows
        ],
    )


def join_leads(graph: SystemGraph) -> list[Candidate]:
    return [
        lead
        for lane in generate_candidates(graph, STRIDE.lanes, STRIDE.rules).values()
        for lead in lane.candidates
        if lead.rule_id in JOIN_RULES
    ]


def leads_of(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    graph = RecordGraph.of_projected(valid_model(), catalog_of(rows))
    return [lead.model_dump(mode="json") for lead in join_leads(graph)]


@pytest.mark.parametrize("name", held()["cases"])
def test_the_leads_of_each_case(name):
    """The JSON of each lead is that of the fixture, on both graphs."""
    case = held()["cases"][name]
    catalog = catalog_of(case["rows"])
    model = valid_model()

    assert leads_of(case["rows"]) == case["leads"]
    memory = MemoryGraph(memory_record(model, catalog))
    assert join_leads(memory) == join_leads(RecordGraph.of_extracted(model, catalog))


def test_the_fixture_is_of_the_versions_of_the_rules():
    assert held()["versions"] == versions()


def versions() -> dict[str, int]:
    return {
        "scope_rule_version": SCOPE_RULE_VERSION,
        "candidate_rules_version": STRIDE.candidate_rules_version,
    }


def test_the_writer_refuses_changed_leads_of_one_version(tmp_path):
    changed = json.loads(FIXTURE.read_text())
    next(iter(changed["cases"].values()))["leads"] = []
    path = tmp_path / "leads.json"
    path.write_text(json.dumps(changed))
    with pytest.raises(SystemExit, match="step SCOPE_RULE_VERSION"):
        write(path)

    changed["versions"]["scope_rule_version"] += 1
    path.write_text(json.dumps(changed))
    write(path)
    assert path.read_text() == FIXTURE.read_text()


def test_the_cases_hold_each_evidence():
    """A case with no lead is a join that an environment rejects. A lead with
    no ``scope_evidence`` is full."""
    found = {
        lead.get("scope_evidence", "full")
        for case in held()["cases"].values()
        for lead in case["leads"] or [{"scope_evidence": "rejected"}]
    }
    assert found == {"full", "mixed", "conditional", "rejected"}


@pytest.mark.parametrize("name", held()["cases"])
def test_a_conditional_lead_states_no_joined_fact(name):
    """The facts of a conditional lead hold what the rule read on the model
    only, so no joined fact reads as settled."""
    for lead in held()["cases"][name]["leads"]:
        if lead.get("scope_evidence") == "conditional":
            assert set(lead["facts"]) <= {"authentication", "authentication_state"}
            assert lead["scope_open"]["comparisons"]


def test_an_open_fact_stays_with_its_own_comparison():
    """The clerk joins in full and the guest does not, so the facts of the lead
    name the clerk only."""
    (lead,) = held()["cases"]["two principals, and one is open"]["leads"]
    assert lead["scope_evidence"] == "mixed"
    assert GUEST not in json.dumps(lead["facts"])
    (each,) = lead["scope_open"]["comparisons"]
    assert CLERK not in json.dumps(each)


def test_a_cut_says_how_many_comparisons_it_leaves_out():
    """The texts of the comparisons stay under their limit, and the evidence
    and the count of all comparisons do not change."""
    joined = JoinedFacts.of(
        join_scopes(
            SettledFacts((fact(f"P{n}", *named("environment", f"e{n}")),)),
            SettledFacts((fact("R"),)),
        )
        for n in range(300)
    )
    shown = joined.scope_open()

    assert joined.evidence == "conditional"
    assert shown is not None
    chars = sum(len(text) for each in shown.comparisons for text in each.facts)
    assert MAX_OPEN_CHARS / 2 < chars <= MAX_OPEN_CHARS
    assert shown.left_out > 0
    assert len(shown.comparisons) + shown.left_out == 300


def test_the_facts_of_many_joins_keep_no_join():
    """A lead on many principals reads one join at a time, and it keeps only the
    comparisons that it shows."""
    alive: list[weakref.ref[ScopeJoin]] = []
    known = get_args(KnownEnvironment)

    def joins() -> Iterator[ScopeJoin]:
        scoped = tuple(
            fact(f"P{n}", *named("environment", known[n % 4])) for n in range(40)
        )
        for at in range(5):
            assert [each() for each in alive[:-1]] == [None] * len(alive[:-1])
            join = join_scopes(SettledFacts(scoped), SettledFacts((fact(f"R{at}"),)))
            alive.append(weakref.ref(join))
            yield join
            del join

    joined = JoinedFacts.of(joins())

    assert joined.open_count == 5 * len(known)
    assert 0 < len(joined.compared) < len(known)


def test_a_long_comparison_is_shown_and_shows_its_cut():
    """The first comparison is always shown, and each text of it is cut."""
    many = tuple(fact(f"P{n}", *named("resource", f"r{n}")) for n in range(300))
    joined = JoinedFacts.of([join_scopes(*[SettledFacts(many)] * 4)])
    shown = joined.scope_open()

    assert shown is not None
    (each,) = shown.comparisons
    assert [len(text) for text in each.facts] == [MAX_FACT_CHARS] * 4
    assert all(text.endswith("…") for text in each.facts)


@pytest.mark.parametrize(
    ("evidence", "is_open"),
    [("full", True), ("conditional", False), ("mixed", False), (None, True)],
)
def test_a_lead_that_hides_its_evidence_is_refused(evidence, is_open):
    joined = JoinedFacts.of(
        [
            join_scopes(
                SettledFacts((fact("P", *named("resource", "r")),)),
                SettledFacts((fact("R"),)),
            )
        ]
    )
    with pytest.raises(ValidationError, match="open comparison"):
        Candidate(
            rule_id="rule",
            lane="spoofing",
            element_ids=(LOGIN,),
            scope_evidence=evidence,
            scope_open=joined.scope_open() if is_open else None,
        )


def test_a_stored_report_gives_its_leads_again():
    """A confirmed Claim and a conditional lead through a save and a load. The
    lead computed again has the same facts, groups and reasons, and two
    observations of one assertion ID stay two."""
    presented = {"subject": LOGIN, "predicate": "credential-presented", "value": TOKEN}
    rows = [
        presented,
        {**presented, "origin": "answer"},
        {
            "subject": TOKEN,
            "predicate": "credential-rotation",
            "value": "not-rotated",
            "scope": [["condition", "tenant A"]],
        },
    ]
    catalog = catalog_of(rows)
    ground = Ground(kind="assertion", assertion=assertion_id(catalog.entries[2]))
    report = sample_report(
        threats=[sample_threat(grounds=[ground])],
        assertions=refused_projections(
            AssertionRecord(
                proposed=3, catalog=catalog, scope_rule_version=SCOPE_RULE_VERSION
            )
        ),
        candidate_rules_version=STRIDE.candidate_rules_version,
    )

    again = stored(report)

    assert again is not report
    (claim,) = again.analyses[0].claims
    assert (claim.verdict.status, claim.grounds) == ("confirmed", [ground])
    assert again.assertions is not None
    assert again.assertions.scope_rule_version == SCOPE_RULE_VERSION
    assert again.analyses[0].candidate_rules_version == STRIDE.candidate_rules_version
    before, after = report.graph(), again.graph()
    (lead,) = join_leads(after)
    assert [lead] == join_leads(before)
    assert lead.scope_evidence == "conditional"
    joins = [
        join_scopes(
            graph.facts(LOGIN, "credential-presented", scope=ANY_SCOPE).settled,
            graph.facts(TOKEN, "credential-rotation", scope=ANY_SCOPE).settled,
        )
        for graph in (before, after)
    ]
    assert joins[0] == joins[1]
    (each,) = joins[1].open
    first, second = each.steps[0]
    assert first.id == second.id
    assert (first.origin, second.origin) == ("assertion-pass", "answer")
    assert lead.scope_open is not None
    assert lead.scope_open.comparisons[0].facts[0].count(TOKEN) == 2


def write(path: Path) -> None:
    """Write the leads of each case of ``path`` again, or refuse where they
    change and no version did."""
    found = json.loads(path.read_text())
    cases = {
        name: {"rows": case["rows"], "leads": leads_of(case["rows"])}
        for name, case in found["cases"].items()
    }
    changed = [name for name in cases if cases[name] != found["cases"][name]]
    if changed and found["versions"] == versions():
        raise SystemExit(
            "step SCOPE_RULE_VERSION or candidate_rules_version of stride: the rules"
            f" give other leads for {', '.join(changed)}"
        )
    text = json.dumps({"versions": versions(), "cases": cases}, indent=1)
    path.write_text(text + "\n")


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.test_scoped_leads --write")
    write(FIXTURE)
