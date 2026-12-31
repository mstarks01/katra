"""Each program that takes ``--accept-cost`` has a row in the tests that run it.

:func:`accepting_modules` finds each such program in the source, so a new one
fails here until :data:`~tests.test_accept_cost.PROGRAMS` holds a row for it.
"""

from __future__ import annotations

import ast

import pytest

from tests.source_tree import PYTHON, SHORTEST_REASON, module_name, parse, source_files
from tests.test_accept_cost import ONE_STEP, PROGRAMS

pytestmark = pytest.mark.lint


def accepting_modules() -> set[str]:
    """Each module that the project runs whose source holds the option's name."""
    return {
        module_name(path)
        for path in source_files(*PYTHON)
        if any(
            isinstance(node, ast.Constant) and node.value == "--accept-cost"
            for node in ast.walk(parse(path))
        )
    }


def test_each_program_that_takes_the_option_has_a_row():
    """This check reads source text, because no run can list the programs."""
    assert accepting_modules() == set(PROGRAMS)


def test_each_exemption_names_a_program_and_says_why():
    assert set(ONE_STEP) <= set(PROGRAMS)
    assert all(len(reason) >= SHORTEST_REASON for reason in ONE_STEP.values())
