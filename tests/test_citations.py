"""An element of the System Model holds its quotes as ``citations`` (#2804).

A model writes the quote of an element as three fields, and code holds them as
one :class:`~katra.system_model.Citation`. The schema that a model fills does
not change, and each element holds exactly one citation.
"""

from __future__ import annotations

import json
from typing import get_args

import pytest
from pydantic import ValidationError

from evals.harness.bundle import UnreadableReport, read_report, stored_model
from katra import graph
from katra.compact import FULL_FORMAT, parse_extraction
from katra.provider import sent_schema
from katra.system_model import (
    CITATIONS_FIELD,
    CODE_RECORD_FIELDS,
    ELEMENT_GROUPS,
    QUOTE_FIELDS,
    Citation,
    EmittedSystemModel,
    Process,
    SystemModel,
    cited_element,
    cited_model,
    emitted_element,
    emitted_model,
)
from katra.validation import parse_and_validate, refused_text_issues, repair_excerpts
from tests.factories import valid_model

ANSWERED = {
    "id": "process:web-app",
    "name": "Web App",
    "technology": "unknown",
    "trust_zone": "unknown",
    "exposure": "unknown",
    "interface_kind": "unknown",
    "source_excerpt": "the web app runs on Cloud Run",
    "source_label": "System description",
    "source_speaker": "Ana",
}


def test_the_quote_of_an_answer_is_one_citation():
    process = Process.model_validate(cited_element(ANSWERED))

    assert process.citations == [
        Citation(
            excerpt="the web app runs on Cloud Run",
            label="System description",
            speaker="Ana",
        )
    ]


def test_an_element_with_no_quote_holds_one_empty_citation():
    quoteless = {
        key: value for key, value in ANSWERED.items() if key not in QUOTE_FIELDS
    }

    assert Process.model_validate(cited_element(quoteless)).citations == [Citation()]


def test_an_element_that_states_its_quote_twice_is_refused():
    with pytest.raises(ValueError, match="never both"):
        cited_element(ANSWERED | {CITATIONS_FIELD: [{"excerpt": "x"}]})


def test_an_element_of_the_domain_refuses_the_quote_fields_of_an_answer():
    """Only the one reader maps the three quote fields: the domain element
    takes ``citations`` alone."""
    with pytest.raises(ValidationError, match="source_excerpt"):
        Process.model_validate(ANSWERED)


def test_an_element_holds_one_citation_at_least():
    quoteless = {
        key: value for key, value in ANSWERED.items() if key not in QUOTE_FIELDS
    }

    with pytest.raises(ValidationError):
        Process.model_validate(cited_element(quoteless | {CITATIONS_FIELD: []}))
    held = Process.model_validate(
        cited_element(
            quoteless | {CITATIONS_FIELD: [{"excerpt": "a"}, {"excerpt": "b"}]}
        )
    )
    assert [citation.excerpt for citation in held.citations] == ["a", "b"]


def test_an_element_reads_back_in_the_shape_a_model_writes():
    process = Process.model_validate(cited_element(ANSWERED))

    answer = emitted_element(process.model_dump(mode="json"), 0)

    assert {field: answer[field] for field in QUOTE_FIELDS} == {
        field: ANSWERED[field] for field in QUOTE_FIELDS
    }
    assert CITATIONS_FIELD not in answer
    assert Process.model_validate(cited_element(answer)) == process


def test_an_element_shows_one_of_its_citations_in_the_shape_of_an_answer():
    """A model's answer holds one quote, so an element with several shows the
    one that the caller names, and an element shows no citation it lacks."""
    dumped = Process.model_validate(cited_element(ANSWERED)).model_dump(mode="json")
    two = dumped | {
        CITATIONS_FIELD: [
            *dumped[CITATIONS_FIELD],
            {**dumped[CITATIONS_FIELD][0], "excerpt": "b"},
        ]
    }

    assert emitted_element(two, 1)["source_excerpt"] == "b"
    with pytest.raises(ValueError, match="shows citation 0"):
        emitted_element(dumped | {CITATIONS_FIELD: []}, 0)


def test_a_dumped_model_reads_back_as_the_answer_it_came_from():
    """The shape a model writes passes the schema of a model's answer, and it
    validates back as the System Model it came from."""
    model = valid_model()

    answer = emitted_model(model.model_dump(mode="json"))

    assert EmittedSystemModel.model_validate(answer)
    assert SystemModel.model_validate(cited_model(answer)) == model


def test_the_schema_a_model_fills_asks_for_one_quote_on_each_element():
    """The element of a model's answer has the three quote fields in place of
    ``citations``, in the place that ``citations`` holds."""
    schema = sent_schema(EmittedSystemModel)
    for group in ELEMENT_GROUPS:
        domain = get_args(SystemModel.model_fields[group].annotation)[0]
        emitted = schema["$defs"][domain.__name__]["properties"]
        fields = list(domain.model_fields)
        at = fields.index(CITATIONS_FIELD)
        assert list(emitted) == [*fields[:at], *QUOTE_FIELDS, *fields[at + 1 :]]
    assert CITATIONS_FIELD not in json.dumps(schema)


def test_the_repair_node_reads_the_model_in_the_shape_it_writes():
    """The model that ``repair`` reads holds the three quote fields and no
    ``citations``, as the schema that it writes does."""
    model = valid_model().model_dump(mode="json")
    model["processes"][0]["name"] = "!!!"
    ctx = _Context()

    graph.validate_extraction(
        ctx, graph.GraphKeys.of([]), emitted_model(model), {}, "full"
    )

    shown = ctx.state[graph.STATE_PREVIOUS_MODEL]
    assert '"source_excerpt"' in shown
    assert CITATIONS_FIELD not in shown


class _Context:
    """A node context with a plain state."""

    def __init__(self) -> None:
        self.state: dict = {}


def test_the_free_text_rule_does_not_read_a_citation():
    """A quote may hold an address, as its source can: the rule reads every
    field of a domain element but its ``citations``."""
    model = valid_model()
    quoted = model.processes[0].model_copy(
        update={
            "citations": [
                Citation(
                    excerpt="the web app runs at https://shop.example.com",
                    label="System description",
                    speaker="ops@example.com",
                )
            ]
        }
    )
    model.processes[0] = quoted

    assert refused_text_issues(model) == []


def test_a_model_answer_that_holds_citations_is_refused():
    """A model's answer fills the schema of three quote fields, so an answer
    element that holds ``citations`` is a schema issue, and the model is not
    built. A stored model in the new shape still reads."""
    stored = _without_code_records(valid_model().model_dump(mode="json"))

    model, issues = parse_and_validate(stored, normalize_ids=True, answer=True)

    assert model is None
    assert [issue.code for issue in issues] == ["schema"]
    assert CITATIONS_FIELD in issues[0].message
    assert parse_and_validate(stored, normalize_ids=True)[0] == valid_model()


@pytest.mark.parametrize("read", [read_report, stored_model])
def test_a_stored_element_that_states_its_quote_twice_is_unreadable(read, tmp_path):
    """Each reader of a stored file names the file and the element in an
    :class:`~evals.harness.bundle.UnreadableReport`, never a traceback."""
    model = valid_model().model_dump(mode="json")
    element = model["processes"][0]
    element |= emitted_element(element, 0) | {CITATIONS_FIELD: element[CITATIONS_FIELD]}
    data = {"system_model": model} if read is read_report else model
    path = tmp_path / "stored.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(UnreadableReport, match=f"{path}: element .*never both"):
        read(path)


def test_the_extraction_gate_refuses_an_answer_that_holds_citations():
    """The production path of a model's answer, ``parse_extraction``, refuses
    an answer in the domain shape: the schema that a model fills holds the
    three quote fields and no ``citations``."""
    domain = _without_code_records(valid_model().model_dump(mode="json"))

    model, issues = parse_extraction(
        domain, FULL_FORMAT, sources={}, diagrams={}, archived=False
    )

    assert model is None
    assert [issue.code for issue in issues] == ["schema"]
    assert "'citations'" in issues[0].message


def test_an_excerpt_repair_names_the_citation_it_repaired():
    source = "The web app runs on Cloud Run, and orders are stored in Postgres."
    model = valid_model("Doc")
    process = model.processes[0]
    process.citations = [
        process.citations[0],
        Citation(excerpt="orders are stored in Postgress", label="Doc"),
    ]

    repaired = repair_excerpts(model, {"Doc": source})

    (record,) = repaired.excerpt_repairs
    assert (record.element_id, record.citation) == ("process:web-app", 1)
    assert (
        repaired.processes[0]
        .citations[1]
        .excerpt.startswith("orders are stored in Postgres")
    )


def _without_code_records(dumped: dict) -> dict:
    """A dumped System Model without the keys that code writes, which an
    answer refuses first (:data:`~katra.system_model.CODE_RECORD_FIELDS`)."""
    return {
        key: value for key, value in dumped.items() if key not in CODE_RECORD_FIELDS
    }
