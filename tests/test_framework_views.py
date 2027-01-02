"""A finished assessment shows what code says of each framework that its job did
not select (#3182)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from functools import cache

import pytest

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import GoldenCase, development_cases, load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra.assertions import AssertionCatalog, AssertionRecord
from katra.capabilities import CAPABILITIES
from katra.claims import FrameworkName, UnknownRef
from katra.field_capabilities import with_field_capabilities
from katra.framework_views import FrameworkView, framework_views, option_sets
from katra.frameworks import PACKAGES, TEXT_PACKAGES
from katra.graph import preparation_inputs
from katra.markdown_loader import MarkdownLoader
from katra.model_size import MAX_ELEMENTS
from katra.open_facts import element_names, label_of, open_attribute
from katra.preparation import derive_preparation
from katra.report import FrameworkSelection, Report
from katra.sources import source_texts
from katra.system_model import (
    ZONE_ATTRIBUTE,
    CapabilityStatement,
    SystemModel,
    quoted_citations,
)
from tests.factories import drawn_model, repo_package_loaders, sample_report

NAMES: tuple[FrameworkName, ...] = tuple(TEXT_PACKAGES)
#: A selection of one framework, and a framework that it leaves out.
PAIRS = [(one, other) for one in NAMES for other in NAMES if one != other]


@cache
def cases() -> tuple[GoldenCase, ...]:
    return development_cases(load_corpus(CORPUS_DIR))


def catalog_of(case: GoldenCase) -> AssertionCatalog | None:
    folder = CORPUS_DIR / case.id
    if not facts_path(folder).is_file():
        return None
    return reference_catalog(load_facts(folder), case.model, source_texts(case.sources))


def record_of(catalog: AssertionCatalog | None) -> AssertionRecord | None:
    if catalog is None:
        return None
    return AssertionRecord(proposed=len(catalog.entries), catalog=catalog)


def finished(
    model: SystemModel,
    record: AssertionRecord | None,
    selected: Sequence[FrameworkName],
) -> Report:
    """The Report of a job that selected ``selected``, with the model and the
    record that ``prepare`` leaves, as a store gives them back. Its analysis
    blocks are those of the sample: a view reads none."""
    _, projected, held = preparation_inputs(model.model_dump(mode="json"), record)
    stored = model.model_dump(mode="json") if projected is None else projected
    report = sample_report()
    return report.model_copy(
        update={
            "system_model": SystemModel.model_validate(stored),
            "assertions": None
            if held is None
            else AssertionRecord.model_validate_json(held.model_dump_json()),
            "job": report.job.model_copy(
                update={"frameworks": [FrameworkSelection(name=n) for n in selected]}
            ),
        }
    )


def view_of(
    model: SystemModel,
    record: AssertionRecord | None,
    selected: FrameworkName,
    added: FrameworkName,
) -> FrameworkView:
    report = finished(model, record, [selected])
    (view,) = framework_views(report, report.graph(), [added], certified_only=False)
    return view


def stated(model: SystemModel) -> SystemModel:
    """``model`` with a capability reader's statements: every third capability
    of the table present, every third one absent and the others not stated."""
    quoted = next(c for e in model.elements() for c in quoted_citations(e))
    statements = [
        CapabilityStatement(
            capability=key,
            state="present" if place % 3 else "absent",
            source_excerpt=quoted.excerpt,
            source_label=quoted.label,
            origin="reader",
        )
        for place, key in enumerate(CAPABILITIES)
        if place % 3 != 2
    ]
    return with_field_capabilities(
        model.model_copy(update={"capabilities": statements})
    )


@pytest.mark.parametrize("reader", [False, True], ids=["fields", "statements"])
@pytest.mark.parametrize(("selected", "added"), PAIRS)
@pytest.mark.parametrize("case", cases(), ids=lambda case: case.id)
def test_a_view_equals_a_job_that_selects_the_framework_at_the_start(
    case, selected, added, reader
):
    """For one record, the view of a framework gives the precondition, the leads
    and the applicability that ``prepare`` gives a job that selects both
    frameworks at the start. The two read the same capability statements."""
    model = stated(case.model) if reader else with_field_capabilities(case.model)
    record = record_of(catalog_of(case))
    view = view_of(model, record, selected, added)

    package = PACKAGES[added]
    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), record)
    seen = set()
    for options in option_sets(package):
        chosen = {selected: next(option_sets(PACKAGES[selected])), added: options}
        job = derive_preparation(
            inputs,
            chosen,
            sorted(chosen),
            MarkdownLoader(REPO_ROOT / "domains"),
            repo_package_loaders(sorted(chosen)),
        )
        assert view.precondition == job.preconditions[added]
        if view.precondition != "satisfied":
            assert (view.leads, view.units, added in job.lanes) == ((), (), False)
            continue
        entries = package.record.applicability(job.graph, options)
        units = {unit.entry.unit: unit.entry for unit in view.units}
        assert [units[entry.unit] for entry in entries] == entries
        seen |= {entry.unit for entry in entries}
        if not entries:
            fired = job.lanes[added].inputs.candidates.values()
            assert [lead.candidate for lead in view.leads] == [
                candidate.model_copy(update={"id": None, "scope_note": None})
                for held in fired
                for candidate in held.candidates
            ]
            assert view.leads
    assert seen == {unit.entry.unit for unit in view.units}


def case(number: str) -> GoldenCase:
    (found,) = [each for each in cases() if each.id.startswith(number)]
    return found


def test_a_job_that_selected_each_framework_has_no_view():
    report = finished(case("01").model, None, NAMES)
    assert framework_views(report, report.graph(), NAMES, certified_only=False) == ()


def test_a_view_shows_only_the_frameworks_it_is_given():
    """The caller gives the frameworks that a user can run, and the view adds
    none."""
    report = finished(case("01").model, None, ["stride"])
    assert (
        framework_views(report, report.graph(), ["stride"], certified_only=False) == ()
    )


@pytest.mark.parametrize("name", NAMES)
def test_a_view_shows_the_units_or_the_leads_of_a_package(name):
    """A package whose record states the applicability of its units shows the
    units, and each other package shows its leads."""
    selected = next(other for other in NAMES if other != name)
    view = view_of(case("01").model, None, selected, name)
    assert view.precondition == "satisfied"
    assert bool(view.leads) != bool(view.units)


def test_an_unread_capability_is_not_an_unknown_one():
    """A requirement that waits on a capability that the job asked no reader for
    reads as not read, and the view names the question of the capability."""
    model = with_field_capabilities(case("01").model)
    view = view_of(model, None, "stride", "asvs")
    waiting = [unit for unit in view.units if unit.entry.state == "unknown"]
    assert waiting
    assert {unit.state for unit in waiting} == {"not-read"}
    for unit in waiting:
        assert unit.not_read
        assert set(unit.not_read) <= set(view.not_read)


def test_a_capability_that_two_statements_dispute_is_open_and_not_unread():
    """The assessment holds statements about the capability, so a new read is
    not what it waits on."""
    model = with_field_capabilities(case("01").model)
    quoted = next(c for e in model.elements() for c in quoted_citations(e))
    unread = view_of(model, None, "stride", "asvs")
    key = next(
        key for unit in unread.units for key in unit.entry.missing if unit.not_read
    )
    both = [
        CapabilityStatement(
            capability=key,
            state=state,
            source_excerpt=quoted.excerpt,
            source_label=quoted.label,
            origin="reader",
        )
        for state in ("present", "absent")
    ]
    disputed = model.model_copy(update={"capabilities": [*model.capabilities, *both]})
    view = view_of(disputed, None, "stride", "asvs")
    question = CAPABILITIES[key].page_question
    assert question not in view.not_read
    assert any(question in unit.unsettled for unit in view.units)
    assert all(question not in unit.not_read for unit in view.units)


def test_a_view_names_the_predicates_that_no_pass_extracted():
    """With no assertion catalog no pass read a predicate, so the view names each
    one that the framework reads. A job that ran the pass asked for those of its
    own frameworks."""
    model = with_field_capabilities(case("01").model)
    without = view_of(model, None, "asvs", "stride")
    record = record_of(catalog_of(case("01")))
    assert record is not None
    with_record = view_of(model, record, "asvs", "stride")
    assert without.not_read
    assert set(with_record.not_read) < set(without.not_read)


@pytest.mark.parametrize("selected", NAMES)
def test_a_view_changes_no_byte_of_the_report(selected):
    model = with_field_capabilities(case("01").model)
    report = finished(model, record_of(catalog_of(case("01"))), [selected])
    before = report.model_dump_json()
    framework_views(report, report.graph(), NAMES, certified_only=False)
    assert report.model_dump_json() == before


def test_a_lead_names_each_open_fact_that_its_rule_read():
    """A lead whose rule read an attribute that the Sources do not state gives
    the question of that attribute."""
    view = view_of(case("01").model, None, "asvs", "stride")
    read = [
        lead
        for lead in view.leads
        if str(lead.candidate.facts.get("encryption_in_transit")).startswith("unknown")
    ]
    assert read
    for lead in read:
        assert any("encrypted" in question for question in lead.open_facts)


@pytest.mark.parametrize(
    ("number", "zone_facts"),
    [("01", {"source_zone", "destination_zone"}), ("22", {"from_zone", "to_zone"})],
    ids=["a crossing", "a path through an unplaced element"],
)
def test_a_lead_names_each_open_trust_zone_that_its_rule_read(number, zone_facts):
    """A lead about a flow that crosses a trust boundary, or about a path
    through an element with no trust boundary, reads the zone of each end of its
    flows. Where no Source states that zone, the lead asks for it, also where an
    Assumption gives it."""
    model = case(number).model
    view = view_of(model, None, "asvs", "stride")
    graph = finished(model, None, ["asvs"]).graph()
    names = element_names(graph)
    ends = {flow.id: (flow.source, flow.destination) for flow in model.data_flows}
    asked = 0
    for lead in view.leads:
        if not zone_facts <= lead.candidate.facts.keys():
            continue
        flows = [ends[each] for each in lead.candidate.element_ids if each in ends]
        for end in {end for flow in flows for end in flow}:
            if open_attribute(graph, end, ZONE_ATTRIBUTE):
                zone = UnknownRef(element_id=end, attribute=ZONE_ATTRIBUTE)
                assert label_of(zone, names, graph) in lead.open_facts
                asked += 1
    assert asked


def test_every_option_is_a_closed_set_of_choices():
    """A view covers each choice of an option, so an option that is not a closed
    set gives a view no unit."""
    for name, package in TEXT_PACKAGES.items():
        assert list(option_sets(package)), name


def test_a_view_at_the_model_size_limit_asks_each_open_fact_once(monkeypatch):
    """A hub with a flow to and from each host has the most pairs of zones that
    a model can hold, so its open facts sit behind many leads. The view makes
    the question of each open fact one time, whatever number of leads read it."""
    hosts = (MAX_ELEMENTS - 1) // 4
    model = drawn_model(
        (
            tuple(f"Zone {i}" for i in range(hosts)),
            (
                ("Hub", "process", None),
                *((f"Host {i}", "process", f"Zone {i}") for i in range(hosts)),
            ),
            tuple(
                flow
                for i in range(hosts)
                for flow in ((f"Host {i}", "Hub", "in"), ("Hub", f"Host {i}", "out"))
            ),
        )
    )
    asked: Counter[tuple[str, str]] = Counter()

    def counted(fact, names, graph):
        asked[fact.element_id, fact.attribute] += 1
        return label_of(fact, names, graph)

    monkeypatch.setattr("katra.framework_views.label_of", counted)
    view = view_of(model, None, "asvs", "stride")
    assert len(view.leads) > len(asked)
    assert set(asked.values()) == {1}
