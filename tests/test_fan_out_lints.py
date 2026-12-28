"""Nothing outside a package states the fan-out as a fixed number.

A job fans out to one ``strong``-tier request per lane of every framework the
job names: :func:`~katra.frameworks.widest_fan_out`. No bound in the
package is *computed* from a fixed count, so a stale count in prose fails
nothing. But a maintainer reads that prose before turning a knob such as the
retry budget, the jitter policy or the admission cap
([#286](https://github.com/mstarks01/katra/issues/286)).

## Why a lint rather than care

**The fan-out has no correct fixed number**, so outside a package's own tree,
any fixed count of lane agents is wrong on its face and needs no judgement to
reject.

## What the lint reads

The lint reads a count before "lane agents" or "category agents", and a count
after "<package> declares". It does not read a count before "lanes" alone.
Outside a package, a count before "lanes" often states the count of one
package, and that sentence is true: "STRIDE runs six lane analyzers", or a
measurement of a STRIDE run. To tell those sentences from a fan-out claim
needs a reading of each one, so a fan-out claim written as "six lanes of
analysis" passes this lint.

## Two exclusions, and the reason for each

``frameworks/<name>/`` is a package talking about itself, where "six categories"
is a fact rather than a fan-out claim. ``docs/adr/`` is a dated record of what
was decided when it was decided; ADR 0007 carries an amendment note rather than
a rewrite, the way ADRs 0004, 0006, 0008 and 0012 do.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from katra.frameworks import PACKAGES, widest_fan_out
from tests.source_tree import TESTS, WHOLE_TREE, declared_subset, source_files

pytestmark = pytest.mark.lint

#: The suffixes worth reading.
SUFFIXES = (".py", ".toml", ".md")

#: The parts of the tree no fan-out claim is read in, with the reason.
LEFT_OUT: dict[str, str] = {
    TESTS[0]: (
        "a test docstring often states the lane count of the one package its"
        " fixture builds, and telling that from a fixed fan-out claim needs a"
        " reading of each one"
    ),
}

#: Where a fan-out claim can be made: every file of :data:`SUFFIXES`.
SEARCHED = declared_subset(source_files(*WHOLE_TREE, suffixes=SUFFIXES), LEFT_OUT)

#: A fixed count of the agents a job fans out. Words as well as digits, because
#: prose spells a small count in words.
#:
#: **"one" and "two" are left out, and they are the interesting exclusion.** In
#: this codebase they read as quantifiers rather than counts — ``join_drafts``
#: "fails closed if two category agents reuse one ID" says *any two*, and is
#: true whatever the fan-out is. A fan-out claim asserts how many there are, and
#: no package ships a lane count those two words could plausibly state.
FIXED_FAN_OUT = re.compile(
    r"\b(?:three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    r"|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty"
    r"|\d+)\s+(?:category|lane)\s+agents\b",
    re.IGNORECASE,
)

#: A claim about the registry: "STRIDE declares 6". Narrow on purpose. A general
#: "any number near a package name" rule reads ``the other 16 lanes' work`` in
#: ``asvs/record.py`` as a defect, and that sentence is correct — it is about
#: what one failing lane does to the rest, not about how many ship.
DECLARES = re.compile(
    r"\b(" + "|".join(PACKAGES) + r")\s+declares\s+(\d+)\b", re.IGNORECASE
)


def _searched_files() -> list[Path]:
    return [
        path
        for path in SEARCHED
        if not _exempt(f"/{path.relative_to(REPO_ROOT).as_posix()}")
    ]


def _exempt(where: str) -> bool:
    """A package's own files state its own count, and an ADR records a decision."""
    return "/docs/adr/" in where or any(
        f"/frameworks/{name}/" in where for name in PACKAGES
    )


def test_there_are_files_to_search():
    """Guards the guard: an empty file list agrees with anything."""
    assert len(_searched_files()) >= 40


def test_no_fixed_count_of_lane_agents_outside_a_package():
    """The fan-out is a function of the registry, so no prose may fix it.

    Failing here does not mean deleting the sentence. State the rule instead —
    "one request per lane of every framework the job names", or point at
    :func:`~katra.frameworks.widest_fan_out` — because that stays true
    for a package nobody has written yet.
    """
    hits = [
        f"{path.relative_to(REPO_ROOT)}:{number}: {match.group(0)}"
        for path in _searched_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (match := FIXED_FAN_OUT.search(line))
    ]

    assert not hits, (
        "these state the fan-out as a fixed number, which the registry "
        f"decides: {hits}"
    )


def test_every_stated_lane_count_matches_the_registry():
    """A claim about what a package declares has to be what it declares.

    The concurrency ceiling's own comment does the arithmetic in prose because
    the reader turning that knob needs to see it. This test keeps the prose
    and ``PACKAGES`` in agreement, because a comment cannot check itself
    (#199).
    """
    wrong = [
        f"{path.relative_to(REPO_ROOT)}:{number}: says {name} declares {count},"
        f" registry says {len(PACKAGES[name.lower()].lanes)}"
        for path in _searched_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for name, count in DECLARES.findall(line)
        if int(count) != len(PACKAGES[name.lower()].lanes)
    ]

    assert not wrong, wrong


def test_the_widest_fan_out_is_every_packages_lanes():
    """The function, against the registry it reads.

    Sums every package rather than taking the widest one, because a job may name
    them all and the ceiling has to hold for the job a caller may submit.
    """
    assert widest_fan_out() == sum(len(p.lanes) for p in PACKAGES.values())
    assert widest_fan_out() > max(len(p.lanes) for p in PACKAGES.values())


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_no_single_package_accounts_for_the_fan_out(framework):
    """The property that makes a per-package number wrong.

    No single package's lane count is the whole fan-out, so a number sized
    against any single package understates the burst (#199, #286).
    """
    assert len(PACKAGES[framework].lanes) < widest_fan_out()
