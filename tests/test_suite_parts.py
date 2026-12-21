"""The parts of CI's offline suite run each collected test once: the hash
that picks a test's part (tests/conftest.py) and the check across the parts
(.github/scripts/suite_parts.py)."""

from __future__ import annotations

import importlib.util

import pytest

from evals.harness.paths import REPO_ROOT
from tests.conftest import shard_of

SCRIPT = REPO_ROOT / ".github" / "scripts" / "suite_parts.py"
_spec = importlib.util.spec_from_file_location("suite_parts", SCRIPT)
assert _spec is not None and _spec.loader is not None
suite_parts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(suite_parts)

IDS = [f"tests/test_x.py::test_{number}" for number in range(300)]


def parts_of(ids: list[str], count: int) -> list[dict[str, list[str]]]:
    return [
        {"collected": ids, "kept": [i for i in ids if shard_of(i, count) == part]}
        for part in range(count)
    ]


def test_each_test_id_has_one_part_and_each_part_gets_some():
    parts = parts_of(IDS, 3)
    assert suite_parts.faults(parts) == []
    assert all(part["kept"] for part in parts)


def test_a_part_is_the_same_in_each_process():
    # A sha256 of the ID, not Python's salted hash(): the value is fixed.
    assert shard_of("tests/test_x.py::test_0", 3) == 1


@pytest.mark.parametrize(
    ("change", "fault"),
    [
        (lambda parts: parts[:2], "collected tests ran in no part"),
        (lambda parts: [parts[0], *parts], "tests ran in more than one part"),
        (
            lambda parts: [{**parts[0], "collected": IDS[:-1]}, *parts[1:]],
            "the parts collected different tests",
        ),
        (lambda parts: [], "no part wrote its test IDs"),
    ],
)
def test_the_check_names_each_fault(change, fault):
    found = suite_parts.faults(change(parts_of(IDS, 3)))
    assert any(fault in text for text in found), found
