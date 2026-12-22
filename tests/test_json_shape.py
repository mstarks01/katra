"""The bound on the parts of a JSON body, asked before the parse
(:mod:`katra.json_shape`)."""

from __future__ import annotations

import json
import sys

import pytest

from katra import json_shape
from katra.fact_answers import MAX_FACT_ANSWERS, MAX_HELD_FACTS
from katra.job_controls import ControlScopeEntry
from katra.json_shape import holds_too_many_parts
from katra.model_size import MAX_ELEMENTS
from webapp import page


@pytest.fixture
def most(monkeypatch) -> int:
    monkeypatch.setattr(json_shape, "MAX_JSON_PARTS", 10)
    return 10


@pytest.mark.parametrize("value", ["{}", "0", '""', "[]", "null", '{"a":0}'])
def test_a_body_over_the_bound_is_refused_for_each_kind_of_value(most, value):
    body = "[" + ",".join([value] * (most + 2)) + "]"
    assert holds_too_many_parts(body.encode())
    # The parser reads each of these encodings, so the bound does too.
    assert holds_too_many_parts(body.encode("utf-16-le"))
    assert holds_too_many_parts(body.encode("utf-32"))


def test_a_body_at_the_bound_is_read(most):
    # Five strings, four commas and one list.
    assert not holds_too_many_parts(b'["","","","",""]')
    assert holds_too_many_parts(b'["","","","","",0]')


@pytest.mark.parametrize("text", ["a, [b] {c} " * 40, '\\"' * 40, "\\\\" * 40, "é,\n"])
def test_the_text_of_a_string_holds_no_part(most, text):
    assert not holds_too_many_parts(json.dumps({"text": text}).encode())
    assert not holds_too_many_parts(json.dumps({"text": text}).encode("utf-16"))


def test_a_string_with_no_end_is_read_in_one_pass(most):
    """Each of the 200,000 quotes could start a string that has no end, so a
    read that starts again at each one does not finish."""
    assert not holds_too_many_parts(b'"' + b'\\"' * 200_000)


def test_a_body_that_is_not_text_is_left_to_the_parser(most):
    assert not holds_too_many_parts(b'"' + b"\xff," * 40)


def test_the_bound_leaves_room_for_the_largest_answer():
    """One save of a paused job with each list at its limit."""
    key = ["process:web-app", "exposure", "", "", "", ""]
    facts = [{"key": key, "value": "x", "detail": "y"}] * MAX_FACT_ANSWERS
    scope = ControlScopeEntry(
        control="control-" + "a" * 32,
        element="boundary:zone",
        ticked=["process:web-app"] * MAX_ELEMENTS,
    )
    body = {
        "facts": facts,
        "presented": [key] * MAX_HELD_FACTS,
        "control_scopes": [scope.model_dump()] * 50,
    }
    assert not holds_too_many_parts(json.dumps(body).encode())


def test_the_parse_of_each_number_gives_the_loop_a_turn():
    """The interpreter changes threads at a Python call, and the C call of a
    parse has none. So the parse calls a Python function for each number,
    because long numbers are slow to convert and count as no part."""
    calls = []

    def record(frame, event, _):
        if event == "call" and frame.f_back.f_code.co_name == "raw_decode":
            calls.append(frame.f_code)

    sys.setprofile(record)
    try:
        parsed = page._parsed(b"[12, 2.5, -3e4]")
    finally:
        sys.setprofile(None)

    assert parsed == [12, 2.5, -3e4]
    assert len(calls) == 3
