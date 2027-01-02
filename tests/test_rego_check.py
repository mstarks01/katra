"""The check of Rego rules for their authors (``tests/rego_check.py``).

It needs the OPA program, whose path is ``OPA`` or on ``PATH``. Each test skips
with no program, except where ``REQUIRE_OPA=1``, as in CI, where it fails.
"""

from __future__ import annotations

import os
import re

import pytest

from tests.rego_check import OPA, RuleCheck, RuleRefused
from tests.source_tree import WHOLE_TREE, source_files

pytestmark = [
    pytest.mark.lint,
    pytest.mark.skipif(
        OPA is None and os.environ.get("REQUIRE_OPA") != "1", reason="no OPA program"
    ),
]

RULE_FILES = source_files(*WHOLE_TREE, suffixes=(".rego",))

HEAD = """package katra.stride
element[e.id] := e if some e in input.elements
# kinds: stated(f: Flow)
stated(f) if f.authentication.state == "stated"
# kinds: state_of(f: Flow)
state_of(f) := f.authentication.state
"""
#: A helper with a mistake of its own, for the one body that calls it.
HIDDEN = """# kinds: hidden(e: Entity|Process|Store)
hidden(e) if e.exposure == "internal"
"""
F, E = "some f in input.flows; x := f.id", "some e in input.elements; x := e.id"
P = f'{E}; e.type == "process"'

#: Each mistake of an author, by what it is: the body of a rule on the ID ``x``.
MISTAKES = {
    "a misspelt field": f'{F}; f.authentcation.state != "stated"',
    "a field of another type": f'{F}; f.exposure == "internal"',
    "a misspelt value": f'{P}; e.exposure == "internet-faceing"',
    "a misspelt value with !=": f'{P}; e.exposure != "internet-faceing"',
    "a misspelt value in a list": f'{P}; e.exposure in ["internal", "web"]',
    "a value of another list": f'{F}; f.operations in ["write", "internal"]',
    "a misspelt predicate": f'{F}; some r in input.facts[f.id]["orign-verification"]',
    "a misspelt value of a fact": f"{F}; some r in"
    ' input.facts[f.id]["origin-verification"]; r.value == "absnt"',
    "a value of another fact": f"{F}; some r in"
    ' input.facts[f.id]["content-validation"]; r.value != "rotated"',
    "a fact of another subject": f"{F};"
    ' count(input.facts[f.id]["record-attribution"]) > 0',
    "an unknown function": f"{F}; reaches(f.id)",
    "a wrong number of arguments": f"{F}; count(f.sensitive_assets, 1) > 0",
    "a wrong type for a helper": f"{F}; stated(f.id)",
    "a text for a yes or no": f'{F}; f.crossing; f.crossing.decided == "maybe"',
    "a text against a number": f'{F}; count(f.sensitive_assets) > "1"',
    "a text as a test": f"{F}; f.operations",
    "broken syntax": f"{F}; f.crossing &&",
    "a field inside a value": f'{P}; e.exposure.exposure == "x"',
    "a misspelt field of a joined record": f"{F};"
    ' element[f.source].exposur == "internal"',
    "a join on an ID of another table": f'{F}; element[f.id].type == "store"',
    "a field that one record does not have": f"{F};"
    ' element[f.source].exposure == "internal"',
    "the same with a negation": f'{F}; not element[f.source].exposure == "internal"',
    "a name that nothing gives in a negation": f'{E}; not f.source == "x"',
    "a name that nothing gives": f"{F}; limit > 1",
    "two values for one field": f'{P}; e.exposure == "internal";'
    ' e.exposure == "internet-facing"',
    "another list through a second name": f"{F};"
    ' v := f.authentication.state; v != "internal"',
    "another list through a helper": f'{F}; state_of(f) != "internal"',
    "a whole list of another kind": f"{F};"
    ' bad := ["internal"]; not f.operations in bad',
    "a record where an ID belongs": f"{F}; f in [f.id, f.source]",
    "the text of an ID": f'{F}; f.source == "entity:custmer"',
    "a misspelt asset": f'{F}; "pi" in f.sensitive_assets',
    "a missing field through a second name": f"{F};"
    ' s := element[f.source]; not s.exposure == "internal"',
    "a missing field inside a helper": f"{E}; not hidden(e)",
    "a test for the wrong type": f'{E}; e.type == "store";'
    ' not e.exposure == "internal"',
    "a test of the type after the field": f'{E}; not e.exposure == "internal";'
    ' e.type == "process"',
    "the length of a text": f"{F}; count(f.id) > 3",
    "two fields of different lists": f"{F}; f.authentication.state != f.operations",
    "another list in a test of all": f"{E}; every f in input.flows"
    ' { f.operations != "internal" }',
    "a text above a number": f"{F}; f.protocol > 5",
    "a crossing that nothing tests": f"{F}; not f.crossing.decided",
    "another list removed from a list": f"{F};"
    ' left := {f.operations} - {"internal"}; count(left) > 0',
    "an ID against the ID of a fact": f"{F};"
    ' some r in input.facts[f.id]["origin-verification"]; r.id == f.id',
}

LEADS = {
    "elements that are no list": '{"elements": x}',
    "a misspelt key": '{"elemnts": [x]}',
    "an invented element": '{"elements": ["made-up"]}',
}


def _module(body: str, lead: str = '{"elements": [x]}') -> str:
    helper = HIDDEN if "hidden(" in body else ""
    return f'{HEAD}{helper}leads["r"] := [{lead} | {body}]\n'


@pytest.mark.parametrize(
    "path", RULE_FILES, ids=lambda path: path.relative_to(path.parents[2]).as_posix()
)
def test_the_rules_of_each_framework_pass(path, tmp_path):
    RuleCheck(path.read_text(encoding="utf-8"), tmp_path)


def test_each_framework_with_rules_in_rego_is_read():
    assert RULE_FILES


def test_the_rule_that_the_mistakes_start_from_passes(tmp_path):
    for body in (F, E, P):
        RuleCheck(_module(body), tmp_path)


@pytest.mark.parametrize("name", MISTAKES)
def test_each_mistake_of_a_condition_is_refused(name, tmp_path):
    with pytest.raises(RuleRefused):
        RuleCheck(_module(MISTAKES[name]), tmp_path)


@pytest.mark.parametrize("name", LEADS)
def test_each_mistake_of_a_lead_is_refused(name, tmp_path):
    with pytest.raises(RuleRefused):
        RuleCheck(_module(F, LEADS[name]), tmp_path)


def _swaps(text: str) -> list[str]:
    """``text`` with one literal of a comparison changed to a value that no set
    of its field holds, for each comparison."""
    found = re.finditer(r'(?<=[!=]= )"[a-z-]+"', text)
    return [f'{text[: one.start()]}"swapped"{text[one.end() :]}' for one in found]


def test_each_literal_of_a_shipped_comparison_is_checked(tmp_path):
    for path in RULE_FILES:
        swaps = _swaps(path.read_text(encoding="utf-8"))
        assert swaps
        for text in swaps:
            with pytest.raises(RuleRefused):
                RuleCheck(text, tmp_path)
