"""The bound on the parts of a JSON body, asked before the parse
(:mod:`katra.json_shape`)."""

from __future__ import annotations

import json
import sys

import pytest

from katra import json_shape
from katra.fact_answers import MAX_FACT_ANSWERS, MAX_HELD_FACTS
from katra.job_controls import ControlScopeEntry
from katra.json_shape import (
    MAX_BODY_KEYS,
    MAX_OBJECT_KEYS,
    TOO_MANY_KEYS,
    TOO_MANY_PARTS,
    excess,
)
from katra.model_size import MAX_ELEMENTS
from webapp import page


@pytest.fixture
def most(monkeypatch) -> int:
    monkeypatch.setattr(json_shape, "MAX_JSON_PARTS", 10)
    return 10


@pytest.mark.parametrize("value", ["{}", "0", '""', "[]", "null", '{"a":0}'])
def test_a_body_over_the_bound_is_refused_for_each_kind_of_value(most, value):
    body = "[" + ",".join([value] * (most + 2)) + "]"
    assert excess(body.encode()) == TOO_MANY_PARTS
    # The parser reads each of these encodings, so the bound does too.
    assert excess(body.encode("utf-16-le")) == TOO_MANY_PARTS
    assert excess(body.encode("utf-32")) == TOO_MANY_PARTS


def test_a_body_at_the_bound_is_read(most):
    # Five strings, four commas and one list.
    assert excess(b'["","","","",""]') is None
    assert excess(b'["","","","","",0]') == TOO_MANY_PARTS


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-32"])
def test_an_object_of_too_many_keys_is_refused_at_each_depth(encoding):
    wide = {f"k{number}": 1.5 for number in range(MAX_OBJECT_KEYS + 1)}
    assert excess(json.dumps([{"a": wide}]).encode(encoding)) == TOO_MANY_KEYS
    del wide["k0"]
    assert excess(json.dumps([{"a": wide}] * 9).encode(encoding)) is None


def test_the_keys_of_the_whole_body_are_bounded():
    pairs = {f"k{number}": 0 for number in range(100)}
    most = MAX_BODY_KEYS // len(pairs)
    assert excess(json.dumps([pairs] * most).encode()) is None
    assert excess(json.dumps([pairs] * (most + 1)).encode()) == TOO_MANY_KEYS


def test_a_repeated_key_counts_each_time():
    pairs = ",".join(['"a":0'] * (MAX_OBJECT_KEYS + 1))
    assert excess(f"{{{pairs}}}".encode()) == TOO_MANY_KEYS


def test_a_body_that_is_not_json_is_left_to_the_parser():
    assert excess(b'{"a":' * 5000) is None
    assert excess(b":" * 5000) is None


@pytest.mark.parametrize("text", ["a, [b] {c} " * 40, '\\"' * 40, "\\\\" * 40, "é,\n"])
def test_the_text_of_a_string_holds_no_part(most, text):
    assert excess(json.dumps({"text": text}).encode()) is None
    assert excess(json.dumps({"text": text}).encode("utf-16")) is None


def test_a_string_with_no_end_is_read_in_one_pass(most):
    """Each of the 200,000 quotes could start a string that has no end, so a
    read that starts again at each one does not finish."""
    assert excess(b'"' + b'\\"' * 200_000) is None


def test_a_body_that_is_not_text_is_left_to_the_parser(most):
    assert excess(b'"' + b"\xff," * 40) is None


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
    assert excess(json.dumps(body).encode()) is None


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
