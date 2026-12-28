"""Each figure that a guide states once, recomputed from the code that makes it.

## Three kinds of number

A number in a guide is one of three kinds, and each kind has one place.

- A **figure that supports a decision** has one statement, in the guide that
  owns the subject. Each other guide points to that statement and quotes no
  number. This module recomputes each such statement from its source, offline
  and with no provider call. ``docs/agents/claim-identity.md`` owns the
  identity figures.
- A **count that reports the present state** of the corpus or of the code is
  not in the prose. Where a reader needs it, the guide names the command that
  prints it.
- ``BOUND_COPIES`` in ``tests/test_doc_copy_lints.py`` holds each **constant
  of the code** that a guide copies. This module does not.

An ADR keeps its figures, because an ADR records the evidence of its date. A
**recorded observation**, such as the result of one live run, is a record too.
It stays true when the code changes, so nothing here checks it.

A module docstring is prose too, so a claim can name a ``.py`` file.

## A figure that a sitting moves

A merged **Case Sitting** adds one file under ``evals/review/submissions/``,
and ``verify_pull_request`` refuses a review pull request that changes any
other file. No commit of a sitting can change a sentence, so a figure that a
sitting moves cannot be in prose. ``webapp/sitting.py --list`` prints the cases
that wait for a sitting, and the guides point to that command.

## What a failure means

The number changed and the sentence did not. Read the recomputed value in the
message, find the claim, and decide which one is correct. Sometimes the fix is
in the code, so this test reports the pair and does not change the prose.

This test checks that a stated figure is current. It does not check that the
sentence around it draws the correct conclusion.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from evals.harness.calibration import (
    load_pairs,
    measure_agreement,
    measure_direction,
    measure_merges,
)
from evals.harness.identity import MechanicalIdentity, SubsetVerbIdentity
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import flows_by_case, load_corpus
from katra.assertions import EXTRACTED, REGISTRY

pytestmark = pytest.mark.lint


@dataclass(frozen=True)
class Figure:
    """One recomputable figure, and each sentence that states it.

    ``compute`` returns the named values that a claim's template can use, so a
    figure with two halves, such as a ratio and its percentage, is one entry.

    Each claim is a document and a template, and the document states the
    template exactly once. A second statement in the same document fails, so a
    stale copy cannot hide beside a current one. A template spans the whole
    sentence that states the figure: a template that starts in the middle of a
    sentence leaves the numbers in front of it unchecked.
    """

    name: str
    compute: Callable[[], Mapping[str, object]]
    claims: tuple[tuple[str, str], ...]


def _calibration() -> Mapping[str, object]:
    """The agreement ratio of the shipped rule and of element equality."""
    matcher = SubsetVerbIdentity(flows_by_case(load_corpus(CORPUS_DIR)))
    pairs = load_pairs()
    result = measure_agreement(matcher, pairs)
    floor = measure_agreement(MechanicalIdentity(), pairs)
    assert result.agreement is not None and floor.agreement is not None
    return {
        "agreed": result.agreements,
        "total": result.total,
        "percent": f"{result.agreement * 100:.1f}",
        "floor_agreed": floor.agreements,
        "floor_total": floor.total,
        "floor_percent": f"{floor.agreement * 100:.1f}",
    }


def _error_directions() -> Mapping[str, object]:
    """Each way the shipped rule fails, over three different populations."""
    corpus = load_corpus(CORPUS_DIR)
    matcher = SubsetVerbIdentity(flows_by_case(corpus))
    pairs = [pair for pair in load_pairs() if pair.is_scored]
    result = measure_agreement(matcher, pairs)
    merges = measure_merges(corpus, "stride", flows_by_case(corpus))
    positives = sum(1 for pair in pairs if pair.label_match)
    return {
        "splits": len(result.false_non_matches),
        "split_of": positives,
        "cand_merges": len(result.false_matches),
        "cand_of": result.total - positives,
        "merges": len(merges.merges),
        "merge_of": merges.within_lane_pairs,
    }


def _direction() -> Mapping[str, object]:
    """What a direction across the boundary would cost, which #652 asked.

    One figure, because the guide states the coverage and the price as one
    argument: the corpus cannot give a direction for many claims, and that is
    why both readings of an absent direction fail.
    """
    corpus = load_corpus(CORPUS_DIR)
    flows = flows_by_case(corpus)
    result = measure_direction(corpus, load_pairs(), flows, SubsetVerbIdentity(flows))
    return {
        "claims": result.claims,
        "one_flow": result.directed_claims,
        "several_flows": result.ambiguous_claims,
        "no_flow": result.undirected_claims,
        "merged": result.merged,
        "candidate_merges": result.candidate_merges,
        "mismatch_splits": result.as_a_mismatch[0],
        "mismatch_recovered": result.as_a_mismatch[1],
        "wildcard_splits": result.as_a_wildcard[0],
        "wildcard_recovered": result.as_a_wildcard[1],
    }


def _dispositions() -> Mapping[str, object]:
    """The fixtures that a label sets aside before identity scoring."""
    labels = Counter(pair.label for pair in load_pairs())
    scored = labels["match"] + labels["no-match"]
    return {
        "aside": sum(labels.values()) - scored,
        "unsupported": labels["unsupported"],
        "unclear": labels["unclear"],
        "invalid": labels["invalid-claim"],
    }


def _frontier() -> Mapping[str, object]:
    """Each row of the frontier, as ``tests/test_evals_identity.py`` pins it.

    Read off that module and not measured again here. It asserts ``FRONTIER``
    against a live measurement, so the chain runs from the guide to
    ``FRONTIER`` to the corpus with one reader at each step.
    """
    from tests.test_evals_identity import FRONTIER

    values: dict[str, object] = {}
    for name, row in FRONTIER.items():
        key = name.replace(" + ", "_").replace(" ", "_")
        values[f"{key}_splits"] = row["splits"]
        values[f"{key}_cand"] = row["candidate_merges"]
        values[f"{key}_ref"] = row["reference_merges"]
    return values


def _collisions() -> Mapping[str, object]:
    """Each package's collision count, and the pairs ASVS's chapter removes first."""
    corpus = load_corpus(CORPUS_DIR)
    flows = flows_by_case(corpus)
    stride = measure_merges(corpus, "stride", flows)
    asvs = measure_merges(corpus, "asvs", flows)
    within_case = sum(
        len(case.references.get("asvs", ()))
        * (len(case.references.get("asvs", ())) - 1)
        for case in corpus
    )
    return {
        "stride_pairs": stride.within_lane_pairs,
        "stride_merges": len(stride.merges),
        "asvs_pairs": asvs.within_lane_pairs,
        "asvs_merges": len(asvs.merges),
        "asvs_within_case": within_case // 2,
    }


def _unprojected() -> Mapping[str, object]:
    """How many predicates project into no graph field, of all and of extracted."""
    return {
        "registered": len(REGISTRY),
        "unprojected": sum(not p.projects_into for p in REGISTRY.values()),
        "extracted": len(EXTRACTED),
        "extracted_unprojected": sum(not p.projects_into for p in EXTRACTED.values()),
    }


#: The guide that owns the identity figures.
CLAIM_IDENTITY = "docs/agents/claim-identity.md"

FIGURES: tuple[Figure, ...] = (
    Figure(
        name="the package collision counts",
        compute=_collisions,
        claims=(
            (CLAIM_IDENTITY, "| `stride` | {stride_pairs} | {stride_merges} |"),
            (CLAIM_IDENTITY, "| `asvs` | {asvs_pairs} | {asvs_merges} |"),
            (
                CLAIM_IDENTITY,
                (
                    "first: {asvs_within_case} within-case pairs, of which"
                    " {asvs_pairs} share a chapter."
                ),
            ),
        ),
    ),
    Figure(
        name="the predicates with no graph field",
        compute=_unprojected,
        claims=(
            (
                "GLOSSARY.md",
                (
                    "{unprojected} of the {registered} registered predicates project"
                    " into no graph field at all. Of the {extracted} that the"
                    " assertion pass extracts, {extracted_unprojected} project into no"
                    " graph field"
                ),
            ),
        ),
    ),
    Figure(
        name="the identity rule's two error directions",
        compute=_error_directions,
        claims=(
            (
                CLAIM_IDENTITY,
                (
                    "| Rule | False splits (of {split_of}) | Candidate merges (of"
                    " {cand_of}) | Reference merges (of {merge_of}) |"
                ),
            ),
            (
                CLAIM_IDENTITY,
                (
                    "| **endpoint subset + verb** | **{splits}** |"
                    " **{cand_merges}** | **{merges}** |"
                ),
            ),
        ),
    ),
    Figure(
        name="what a direction across the boundary would cost",
        compute=_direction,
        claims=(
            (
                CLAIM_IDENTITY,
                (
                    "{one_flow} of the {claims} corpus claims name\nexactly one"
                    " flow; {several_flows} name several and {no_flow} name none"
                ),
            ),
            (
                CLAIM_IDENTITY,
                (
                    "| New false splits, of the {merged} merged correctly |"
                    " Candidate merges recovered, of {candidate_merges} |"
                ),
            ),
            (
                CLAIM_IDENTITY,
                "| a mismatch | {mismatch_splits} | {mismatch_recovered} |",
            ),
            (
                CLAIM_IDENTITY,
                "| a wildcard | {wildcard_splits} | {wildcard_recovered} |",
            ),
        ),
    ),
    Figure(
        name="the identity rule's agreement with the labels",
        compute=_calibration,
        claims=(
            (
                CLAIM_IDENTITY,
                "| `SubsetVerbIdentity` | **{agreed}/{total} = {percent}%** |",
            ),
            (
                CLAIM_IDENTITY,
                (
                    "| `MechanicalIdentity` (element equality) |"
                    " {floor_agreed}/{floor_total} = {floor_percent}% |"
                ),
            ),
        ),
    ),
    Figure(
        name="the fixtures held out of identity scoring",
        compute=_dispositions,
        claims=(
            (
                CLAIM_IDENTITY,
                (
                    "**The labels set {aside} fixtures aside, and these are not on"
                    " this axis at all:**\n{unsupported} `unsupported`, {unclear}"
                    " `unclear` and {invalid} `invalid-claim`."
                ),
            ),
        ),
    ),
    Figure(
        name="every row of the identity frontier",
        compute=_frontier,
        claims=(
            (
                CLAIM_IDENTITY,
                "| equality | {equality_splits} | {equality_cand} | {equality_ref} |",
            ),
            (
                CLAIM_IDENTITY,
                (
                    "| endpoint subset | {endpoint_subset_splits} |"
                    " {endpoint_subset_cand} | {endpoint_subset_ref} |"
                ),
            ),
            (
                CLAIM_IDENTITY,
                "| overlap | {overlap_splits} | {overlap_cand} | {overlap_ref} |",
            ),
            (
                CLAIM_IDENTITY,
                (
                    "| endpoint overlap | {endpoint_overlap_splits} |"
                    " {endpoint_overlap_cand} | {endpoint_overlap_ref} |"
                ),
            ),
        ),
    ),
)

CASES = [
    pytest.param(
        figure, document, template, id=f"{figure.name}::{document}::{template}"
    )
    for figure in FIGURES
    for document, template in figure.claims
]


@pytest.mark.parametrize(("figure", "document", "template"), CASES)
def test_the_prose_states_the_current_figure(figure, document, template):
    """The document states this figure once, with the number the code produces."""
    values = figure.compute()
    expected = template.format(**values)
    found = (REPO_ROOT / document).read_text(encoding="utf-8").count(expected)

    assert found == 1, (
        f"{document} states {expected!r} {found} time(s), and a figure has one"
        f" statement. The computed values for {figure.name} are {dict(values)}."
        " Either the statement is stale, or a second statement landed."
    )


@pytest.fixture(scope="module")
def figure_reads():
    """What each figure actually read, from ``tests/audit_figure_reads.py``.

    One subprocess for the whole module: the script installs an audit hook, and
    a hook cannot be removed once added.
    """
    script = Path(__file__).with_name("audit_figure_reads.py")
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert done.returncode == 0, (
        f"{script.name} failed with {done.returncode}. Its stderr:\n{done.stderr}"
    )
    return json.loads(done.stdout)


def test_the_read_audit_observes_something(figure_reads):
    """Guards the guard below, which is silent when the hook sees nothing.

    A broken audit hook reports every figure clean, and that reads exactly like
    a clean tree. So the script runs
    :func:`evals.review_submission.unreviewed_cases` as a positive check, which reads
    the submissions by construction, and an empty positive check means the observation
    failed rather than that nothing was observed.
    """
    assert figure_reads["control"], (
        "the read audit observed no submission read even from"
        " unreviewed_cases, so it observed nothing at all. Every result below"
        " is vacuous until audit_figure_reads.py reports the positive check."
    )


@pytest.mark.parametrize("figure", FIGURES, ids=lambda figure: figure.name)
def test_no_figure_moves_when_a_sitting_merges(figure, figure_reads):
    """A figure one merge moves cannot be stated in prose, so none is here.

    :func:`evals.review_submission.verify_pull_request` refuses a review pull
    request that changes anything but its one JSON file. A figure that a merged
    sitting moves and that prose states would then fail this module on every
    sitting, with no green path.

    Such a count is worth reading, not *writing*: ``webapp/sitting.py --list``
    prints it from the same reader the gate uses, and the guides point at that.

    **Observed rather than named.** The test reads what a ``compute`` opens,
    not which readers it names, because a name is the wrong question: an alias
    import, a helper three deep, a direct ``glob`` of the directory and a
    ``functools.partial`` all pass a name check. A sitting adds one file under
    ``evals/review/submissions/``, so a figure that never reads that directory
    cannot move when one merges, whatever it is written like.
    """
    read = figure_reads["figures"].get(figure.name)

    assert read is not None, (
        f"{figure.name} is not in the read audit's output. Its figures are"
        f" {sorted(figure_reads['figures'])}, so the script and this table"
        " disagree about which figures exist."
    )
    assert not read, (
        f"{figure.name} reads {read}, so a merged sitting moves it and the"
        " prose stating it goes stale on merge. A sitting carries one JSON file"
        " and no commit that could restate a guide. Print this figure from a"
        " reader instead of writing it into a sentence."
    )


def test_every_figure_is_claimed_somewhere():
    """Guards the guard: a figure with no claim checks nothing."""
    unclaimed = sorted(figure.name for figure in FIGURES if not figure.claims)

    assert not unclaimed, f"these figures state no claim to check: {unclaimed}"
