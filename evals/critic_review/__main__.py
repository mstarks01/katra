"""Run the signed fixture set against a live critic and print both halves.

    python -m evals.critic_review --accept-cost <usd>

One model call for each batch of drafts, and the set of nine drafts fits one
batch. A critic reads a batch together, which is also how it reads a real job —
so this costs about what one critic node of one case costs, and is the narrowest
instrument that can see the review change. The command takes consent through
:func:`~evals.harness.consent.gate`, and :func:`~evals.harness.consent.hold` runs
before each call.

It prints the three measures and never one. A critic that rejects every draft
removes every unsupported finding and destroys the report, and the preserved
half is what says so. A rejection that engages with none of the anchors the
reader named is counted apart, because on fate alone it is indistinguishable
from having read the argument.

The third measure is the advice: whether the critic read each surviving
threat's recommendation the way the reader ruled it, and which it did not read
at all. Validity and advice are separate outcomes, so a critic never rejects a
claim for its recommendation and this number never moves the other two.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from evals.critic_review.loading import (
    CASES_FILE,
    corpus_model,
    corpus_sources,
    load_fixtures,
)
from evals.critic_review.model import CriticFixture
from evals.critic_review.replay import critic_round, replay_critic
from evals.harness import consent
from evals.harness.artifact import ProvenanceError, corpus_digest
from evals.harness.bundle import check_out
from evals.harness.clean_lines import log_clean_lines
from evals.harness.modes import EvalRunError
from evals.harness.node_call import (
    HeldCalls,
    answers_file,
    batch_names,
    node_call,
    node_route,
    run_held,
    spent_line,
    write_stopped,
)
from evals.harness.paths import REPO_ROOT
from evals.harness.run_record import loaded, run_record_for
from katra.deployment import Deployment
from katra.errors import ConfigError, config_refusal
from katra.frameworks import PACKAGES, FrameworkName, schemas_for
from katra.graph_state import CRITIC_ROLE, FrameworkNodes
from katra.markdown_loader import MarkdownLoader


def _one_framework(fixtures: list[CriticFixture]) -> FrameworkName:
    """The package this run grades, refusing a mixed file rather than guessing.

    One call reads one package's drafts under that package's own critic skills,
    so a file naming two would compose a prompt for one and score both.
    """
    named = {fixture.framework for fixture in fixtures}
    if len(named) != 1:
        raise SystemExit(f"fixtures name {sorted(named)}; run one package at a time")
    return named.pop()


def _one_case(fixtures: list[CriticFixture]) -> str:
    """The model every draft is written against, refused the same way."""
    named = {fixture.case for fixture in fixtures}
    if len(named) != 1:
        raise SystemExit(f"fixtures name {sorted(named)}; run one case at a time")
    return named.pop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.critic_review", description=__doc__)
    parser.add_argument(
        "--accept-cost",
        required=True,
        help="required: the dollars you accept as a cap on the calls, one for"
        " each batch of drafts, above $0, or 'unknown' to run with no cap",
    )
    parser.add_argument(
        "--out",
        help="write the run record, each answer and the full per-fixture record here",
    )
    args = parser.parse_args(argv)
    log_clean_lines()
    try:
        check_out(args.out)
    except EvalRunError as refusal:
        print(refusal, file=sys.stderr)
        return 1

    fixtures = load_fixtures()
    unsigned = [entry.id for entry in fixtures if entry.reviewed_by is None]
    if unsigned:
        # Not refused: running an unsigned set is how a reader sees what they
        # are being asked to sign. What it may not do is print as though the
        # numbers settled anything.
        print(
            f"WARNING: {len(unsigned)} fixture(s) are unsigned, so this run says"
            " what a critic did with what an agent proposed. It is not evidence"
            f" about the review change. Unsigned: {unsigned}",
            file=sys.stderr,
        )

    framework = _one_framework(fixtures)
    package = PACKAGES[framework]
    case_id = _one_case(fixtures)
    package_loader = MarkdownLoader(REPO_ROOT / "frameworks" / framework)
    prompt_loader = MarkdownLoader(REPO_ROOT / "prompts")
    try:
        record = run_record_for(
            [args.out],
            "critic-review",
            {"framework": framework, "case": case_id, "corpus_digest": corpus_digest()},
            {CASES_FILE: {}, **loaded((package_loader, prompt_loader))},
        )
    except ProvenanceError as error:
        print(error, file=sys.stderr)
        return 1
    model = corpus_model(case_id)
    spent: list[float | None] = []
    seen: list[dict[str, Any]] = []
    try:
        # The node's own route, sampling and output schema, through the one
        # helper every replay uses. The request it sends is the graph's,
        # instruction and user turn, rendered by the critic's round.
        deployment = Deployment.from_env()
        node = FrameworkNodes(framework).node(CRITIC_ROLE)
        route = node_route(deployment, node)
        accepted = consent.gate(
            consent.replay_estimate([route.selection], deployment.tiers),
            args.accept_cost,
            None,
        )
        paid = node_call(deployment, node, schemas_for(framework).rulings, spent, seen)
    except ConfigError as error:
        print(config_refusal(error), file=sys.stderr)
        return 1
    except consent.ConsentRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    batches = critic_round(fixtures, model, package).batches()
    held = HeldCalls(accepted, batch_names(len(batches)), deployment.env)
    call = held.wrap(paid, seen, route.selection.route, node)
    result, stopped = run_held(
        held,
        lambda: replay_critic(
            fixtures,
            model,
            corpus_sources(case_id),
            package,
            package_loader,
            prompt_loader,
            call,
        ),
    )
    out = Path(args.out) if args.out else None
    if result is None:
        assert stopped is not None
        return write_stopped(out, record, route, seen, spent, stopped)
    score, problems = result

    removed, of_removed = score.unsupported_removed
    preserved, of_preserved = score.valid_preserved
    agreed, of_read = score.recommendation_agreed
    print(f"unsupported removed : {removed}/{of_removed}")
    print(f"valid preserved     : {preserved}/{of_preserved}")
    print(f"recommendation read : {agreed}/{of_read} agree with the reader")
    if not score.recommendation_informative:
        why = (
            "the critic rejected the fixture whose advice the reader ruled"
            " unsound, so no surviving draft disagrees with the rest"
            if score.set_carries_both_answers
            else "no fixture survives while carrying advice the reader ruled unsound"
        )
        print(
            f"  WARNING: {why}. Every draft this critic kept expects the same"
            " answer, so one that never opened the block scores full marks"
            " here. This number says nothing about this run.",
            file=sys.stderr,
        )
    if score.recommendation_unread:
        print(
            "  survived with the advice unread: "
            + ", ".join(o.fixture_id for o in score.recommendation_unread)
        )
    if score.unknown_not_dismissed:
        # Printed, never scored. A draft that rests on the fact it cites
        # deserves a needs-info dismissing nothing, so a correct critic appears
        # here. What a reader checks is the row whose unknown the reader ruled
        # immaterial: an empty dismissal there is a critic that never answered
        # "does this claim depend on it".
        print(
            "  survived citing an unknown, none set aside: "
            + ", ".join(o.fixture_id for o in score.unknown_not_dismissed)
        )
    if score.rejected_without_engaging:
        print(
            "rejected without engaging the reader's anchors: "
            + ", ".join(o.fixture_id for o in score.rejected_without_engaging)
        )
    for outcome in score.outcomes:
        mark = "pass" if outcome.passes else "FAIL"
        print(f"  [{mark}] {outcome.fixture_id}: {outcome.status} — {outcome.reason}")
        if outcome.recommendation_read is False:
            # The words behind the verdict on the advice. Printed only where
            # the critic called it unsound, because that is the reading a
            # person has to check: whether it found the flaw the reader meant
            # or some other one.
            note = outcome.recommendation_note or "(no note)"
            print(f"           advice ruled unsound: {note}")
    for problem in problems:
        print(f"REVIEW PROBLEM: {problem}", file=sys.stderr)

    if out is not None:
        out.write_text(
            answers_file(record, route, seen, score.to_json()), encoding="utf-8"
        )
        print(f"record written to {out}")
    print(spent_line(spent))
    return 0 if all(outcome.passes for outcome in score.outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
