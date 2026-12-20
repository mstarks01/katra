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

from katra import graph
from katra.provider import sent_schema
from katra.system_model import (
    CITATIONS_FIELD,
    ELEMENT_GROUPS,
    QUOTE_FIELDS,
    Citation,
    EmittedSystemModel,
    Process,
    SystemModel,
    emitted_element,
    emitted_model,
)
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
    process = Process.model_validate(ANSWERED)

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

    assert Process.model_validate(quoteless).citations == [Citation()]


def test_an_element_that_states_its_quote_twice_is_refused():
    with pytest.raises(ValidationError, match="never both"):
        Process.model_validate(ANSWERED | {CITATIONS_FIELD: [{"excerpt": "x"}]})


@pytest.mark.parametrize("count", [0, 2])
def test_an_element_holds_exactly_one_citation(count):
    quoteless = {
        key: value for key, value in ANSWERED.items() if key not in QUOTE_FIELDS
    }

    with pytest.raises(ValidationError):
        Process.model_validate(quoteless | {CITATIONS_FIELD: [{}] * count})


def test_an_element_reads_back_in_the_shape_a_model_writes():
    process = Process.model_validate(ANSWERED)

    answer = emitted_element(process.model_dump(mode="json"))

    assert {field: answer[field] for field in QUOTE_FIELDS} == {
        field: ANSWERED[field] for field in QUOTE_FIELDS
    }
    assert CITATIONS_FIELD not in answer
    assert Process.model_validate(answer) == process


def test_an_element_with_no_one_citation_has_no_shape_of_an_answer():
    dumped = Process.model_validate(ANSWERED).model_dump(mode="json")

    with pytest.raises(ValueError, match="holds one citation"):
        emitted_element(dumped | {CITATIONS_FIELD: []})


def test_a_dumped_model_reads_back_as_the_answer_it_came_from():
    """The shape a model writes passes the schema of a model's answer, and it
    validates back as the System Model it came from."""
    model = valid_model()

    answer = emitted_model(model.model_dump(mode="json"))

    assert EmittedSystemModel.model_validate(answer)
    assert SystemModel.model_validate(answer) == model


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
