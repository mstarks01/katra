"""The source check of a stated ``technology`` or ``protocol``
(:func:`~katra.basis.unbased_attributes`).

One test for each class of value the check meets: a synonym that the table of
equivalent names reads, an inferred value with an Assumption, an inferred value
without one, and a value that no Source supports.
"""

from __future__ import annotations

from typing import get_args
from unittest import mock

import pytest

from evals import verify_corpus
from evals.harness.reference import load_case
from katra import basis
from katra.basis import (
    ATTRIBUTE_EQUIVALENTS,
    StatedAttribute,
    read_attributes,
    unbased_attributes,
)
from katra.graph_api import RecordGraph
from katra.sources import DEFAULT_DESCRIPTION_LABEL
from katra.system_model import Assumption, SystemModel
from katra.validation import attribute_flag_stated
from tests.factories import DESCRIPTION_TEXT, valid_model

LOGIN = "flow:entity:customer>process:web-app>login"
SOURCES = {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}


def _with(element_id: str, attribute: str, value: str) -> SystemModel:
    """The shared model with one ``technology`` or ``protocol`` replaced."""
    model = valid_model()
    lists = {}
    for field in ("processes", "data_stores", "data_flows"):
        lists[field] = [
            element.model_copy(update={attribute: value})
            if element.id == element_id
            else element
            for element in getattr(model, field)
        ]
    return model.model_copy(update=lists)


def _assumed(model: SystemModel, element_id: str, attribute: str) -> SystemModel:
    entry = Assumption(
        assumption="The login runs over HTTPS.",
        element_id=element_id,
        attribute=attribute,
        basis="A browser login to a web app.",
    )
    return model.model_copy(update={"assumptions": [*model.assumptions, entry]})


def _marked(model: SystemModel) -> list[tuple[str, str]]:
    return [
        (flag.element_id, flag.attribute)
        for flag in unbased_attributes(RecordGraph.of_projected(model, None), SOURCES)
    ]


def test_a_synonym_in_the_table_of_equivalent_names_is_not_marked():
    """The Source says "Postgres", and the store states "PostgreSQL"."""
    model = _with("store:orders-db", "technology", "PostgreSQL")
    assert ("store:orders-db", "technology") not in _marked(model)


def test_an_inferred_value_with_an_assumption_is_not_marked():
    model = _assumed(valid_model(), LOGIN, "protocol")
    assert (LOGIN, "protocol") not in _marked(model)


def test_an_inferred_value_without_an_assumption_is_marked():
    """No word of the description names the login's transport."""
    [flag] = unbased_attributes(RecordGraph.of_projected(valid_model(), None), SOURCES)
    assert (flag.element_id, flag.attribute, flag.value) == (LOGIN, "protocol", "HTTPS")
    assert flag.tokens == ("https",)
    assert flag.source_label == DEFAULT_DESCRIPTION_LABEL


def test_a_value_that_no_source_supports_is_marked():
    """The web app runs on Cloud Run, and the model states Kubernetes. The flag
    lists every word the check searched, the equivalent name with it."""
    model = _with("process:web-app", "technology", "Kubernetes")
    flags = {
        (flag.element_id, flag.attribute): flag
        for flag in unbased_attributes(RecordGraph.of_projected(model, None), SOURCES)
    }
    assert flags[("process:web-app", "technology")].tokens == ("kubernetes", "k8s")


def test_a_value_sharing_one_word_with_its_source_is_not_marked():
    assert ("store:orders-db", "technology") not in _marked(valid_model())


@pytest.mark.parametrize("value", ["unknown", "Unknown (not stated)", "none"])
def test_a_value_that_states_nothing_is_never_read(value):
    """``unknown``, a hedge that starts with it, and the absence ``none``
    are read by their leading token, as every other attribute is."""
    flags, read = read_attributes(
        RecordGraph.of_projected(_with(LOGIN, "protocol", value), None), SOURCES
    )
    assert (flags, read) == ([], 3)


def test_a_value_with_no_content_token_is_not_read():
    flags, read = read_attributes(
        RecordGraph.of_projected(_with(LOGIN, "protocol", "the"), None), SOURCES
    )
    assert (flags, read) == ([], 3)


def test_an_element_citing_a_source_the_job_never_carried_is_not_read():
    flags, read = read_attributes(
        RecordGraph.of_projected(valid_model(), None),
        {"Another source": DESCRIPTION_TEXT},
    )
    assert (flags, read) == ([], 0)


def test_the_table_of_equivalent_names_covers_exactly_the_checked_attributes():
    assert set(ATTRIBUTE_EQUIVALENTS) == set(get_args(StatedAttribute))


def test_each_equivalent_name_is_a_content_token():
    """A name the token rule drops could never match a Source word."""
    for table in ATTRIBUTE_EQUIVALENTS.values():
        for token, names in table.items():
            for word in (token, *names):
                assert basis.content_tokens(word) == (word,)


def test_the_check_counts_what_it_read_and_what_it_marked():
    flags, read = read_attributes(
        RecordGraph.of_projected(valid_model(), None), SOURCES
    )
    assert (read, len(flags)) == (4, 1)


def test_a_value_the_stopped_scan_reaches_is_neither_read_nor_marked():
    with mock.patch.object(basis, "MAX_SCAN_WORK", 0):
        flags, read = read_attributes(
            RecordGraph.of_projected(valid_model(), None), SOURCES
        )
    assert (flags, read) == ([], 0)


def test_a_flag_holds_only_while_the_model_states_its_value_unassumed():
    [flag] = unbased_attributes(RecordGraph.of_projected(valid_model(), None), SOURCES)
    assert attribute_flag_stated(flag, valid_model())
    assert not attribute_flag_stated(flag, _with(LOGIN, "protocol", "HTTP"))
    assert not attribute_flag_stated(flag, _assumed(valid_model(), LOGIN, "protocol"))


def test_the_check_and_the_gate_read_one_set_of_assumed_attributes():
    """The check reads the Assumptions through the typed graph, and the gate
    reads them from the model. Over Sources that echo no value, each flag
    that the check gives holds at the gate, and each stated value that an
    Assumption names gives no flag."""
    flagged = 0
    for case_dir in verify_corpus.case_dirs():
        case = load_case(case_dir)
        model = case.model
        for flow in model.data_flows[:1]:
            model = _assumed(model, flow.id, "protocol")
        graph = RecordGraph.of_projected(model, None)
        silent = {
            label: "zzz"
            for element in model.elements()
            for label, _ in graph.citations(element.id)
        }
        assumed = {
            (entry.element_id, entry.attribute) for entry in graph.assumed_values()
        }

        assert assumed == model.assumed_attributes(), case_dir.name
        flags = unbased_attributes(graph, silent)
        for flag in flags:
            assert attribute_flag_stated(flag, model), (case_dir.name, flag)
            assert (flag.element_id, flag.attribute) not in assumed
        flagged += len(flags)

    assert flagged, "the corpus gave no flag, so the test checked nothing"


def test_the_corpus_runs_clean_through_the_shipped_reader():
    """No blessed corpus value gets the mark: each value a person kept is
    stated in its Source, or an Assumption records it as inferred."""
    marked = []
    for case_dir in verify_corpus.case_dirs():
        case = load_case(case_dir)
        sources = {source.label: source.text for source in case.sources}
        marked.extend(
            unbased_attributes(RecordGraph.of_projected(case.model, None), sources)
        )

    assert marked == []


def test_the_corpus_reads_in_full_on_a_three_hundredth_of_the_budget():
    """The worst corpus case spends 20,028 source characters, so a budget 300
    times smaller still reads every value the full budget reads."""

    def reads(budget: int) -> int:
        total = 0
        with mock.patch.object(basis, "MAX_SCAN_WORK", budget):
            for case_dir in verify_corpus.case_dirs():
                case = load_case(case_dir)
                sources = {source.label: source.text for source in case.sources}
                total += read_attributes(
                    RecordGraph.of_projected(case.model, None), sources
                )[1]
        return total

    assert reads(basis.MAX_SCAN_WORK // 300) == reads(basis.MAX_SCAN_WORK)
