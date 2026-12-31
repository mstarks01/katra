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
from katra.claims import FrameworkName
from katra.field_capabilities import with_field_capabilities
from katra.framework_views import FrameworkView, _option_choices, framework_views
from katra.frameworks import PACKAGES, readers_of_capabilities, reads_capabilities
from katra.graph import preparation_inputs
from katra.markdown_loader import MarkdownLoader
from katra.preparation import derive_preparation
from katra.report import FrameworkSelection, Report
from katra.sources import source_texts
from katra.system_model import CapabilityStatement, SystemModel, quoted_citations
from tests.factories import repo_package_loaders, sample_report, valid_model

NAMES: tuple[FrameworkName, ...] = tuple(PACKAGES)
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
    (view,) = framework_views(report, report.graph(), [added])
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
    for options in _option_choices(package):
        chosen = {selected: next(_option_choices(PACKAGES[selected])), added: options}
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
        if not reads_capabilities([added]):
            fired = job.lanes[added].inputs.candidates.values()
            assert [lead.candidate for lead in view.leads] == [
                candidate.model_copy(update={"id": None, "scope_note": None})
                for held in fired
                for candidate in held.candidates
            ]
            assert view.leads
    assert seen == {unit.entry.unit for unit in view.units}
