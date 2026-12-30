"""Experiment 2 of #3148, the identity of a fact and the checkout case:
``python evals/experiments/QA-2026-12-30-02/checkout.py``.

It builds small reports for the identity checks (R5), counts the three sets of
facts of the checkout case (R6), and saves answers for that report through
:meth:`katra.answer_state.AnswerState.answer`, which the answer service calls. No
model runs. It writes ``checkout.json``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from typing import Any

from evals.harness.bundle import read_report
from katra.answer_sets import AnswerSet, SentAnswers
from katra.answer_state import Answers, AnswerState, SavedDraft
from katra.assertions import Assertion, AssertionCatalog, assertion_id
from katra.claims import UnknownRef, Verdict
from katra.fact_answers import FactAnswer
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint
from katra.questions import fact_questions, follow_up_needs
from katra.report import Report
from katra.system_model import ElementControl
from tests.factories import (
    sample_analysis,
    sample_threat,
    valid_model,
)
from tests.test_asvs import _block, sample_asvs_claim

HERE = Path(__file__).parent
REPORT = Path(
    "evals/baselines/2198870-gpt-5.6-terra-6cd39a95/mstarks01-e5d71171.reports"
    "/01-payments-checkout.report.json"
)
WEBHOOK = "flow:card-processor-to-storefront-api:settlement-webhook"
PLACE = "flow:shopper-to-storefront-api:place-order"
SUBMIT = "flow:storefront-api-to-order-service:submit-order"


def attribute(element: str, name: str) -> UnknownRef:
    return UnknownRef(element_id=element, attribute=name)


def waits(threat_id: str, *refs: UnknownRef) -> Any:
    """A threat that waits on ``refs``."""
    return sample_threat(
        threat_id=threat_id,
        verdict=Verdict(
            status="needs-info", reason="open", related_unknowns=list(refs)
        ),
    )


def identity() -> dict[str, Any]:
    """The checks of R5, each as the questions that the shipped list asks."""
    model = valid_model()
    flow = model.data_flows[1]
    flow.authentication = ElementControl(state="unknown")
    graph = RecordGraph.of_projected(model, None)
    ref = attribute(flow.id, "authentication")
    verdict = Verdict(status="needs-info", reason="open", related_unknowns=[ref])
    ruled = _block(1, [sample_asvs_claim().model_copy(update={"verdict": verdict})])
    both = fact_questions([sample_analysis([waits("S-01", ref)]), ruled], graph)

    rows = [
        Assertion(
            subject=flow.id,
            predicate="transport-encryption",
            value="unknown",
            reason="silent",
            scope=[{"kind": "environment", "value": name}],
            basis="stated",
            origin="assertion-pass",
        )
        for name in ("production", "staging")
    ]
    catalog = AssertionCatalog(subjects=[], entries=rows)
    scoped = fact_questions(
        [
            sample_analysis(
                [
                    waits(f"S-0{at}", UnknownRef(assertion=assertion_id(row)))
                    for at, row in enumerate(rows, 1)
                ]
            )
        ],
        RecordGraph.of_projected(model, catalog),
    )
    subject = UnknownRef(subject="Is the queue encrypted?")
    free = fact_questions(
        [sample_analysis([waits("S-01", subject), waits("S-02", subject)])], graph
    )
    parts = [
        UnknownRef(
            element_id="process:web-app", question="capacity-limits", facets=[part]
        )
        for part in ("rate", "size")
    ]
    faceted = fact_questions(
        [sample_analysis([waits(f"S-0{at}", ref) for at, ref in enumerate(parts, 1)])],
        graph,
    )
    return {
        "one question kind, two facets": [
            {"findings": list(each.findings), "asks": list(each.asks)}
            for each in faceted
        ],
        "one fact, STRIDE and ASVS": [list(each.findings) for each in both],
        "one fact, production and staging": [
            [each.label, list(each.findings)] for each in scoped
        ],
        "one free text, two findings": [list(each.findings) for each in free],
    }


def sets(report: Report) -> dict[str, dict[str, int]]:
    """How many findings each set of three facts covers, by the text of the
    verdict and by the shipped reader."""
    webhook = attribute(WEBHOOK, "authentication")
    others = [
        attribute(WEBHOOK, "encryption_in_transit"),
        attribute(PLACE, "encryption_in_transit"),
        attribute(SUBMIT, "encryption_in_transit"),
    ]
    by_text = [
        {ref.key for ref in claim.verdict.related_unknowns}
        for claim in report.analyses[0].claims
        if claim.verdict.status == "needs-info"
    ]
    by_reader = follow_up_needs(report.analyses, report.graph()).waiting.values()
    found = {}
    for pair in combinations(others, 2):
        keys = {ref.key for ref in (webhook, *pair)}
        name = " + ".join(
            f"{ref.element_id.split(':')[-1]} {ref.attribute}"
            for ref in (webhook, *pair)
        )
        found[name] = {
            "by text": sum(one <= keys for one in by_text),
            "by reader": sum(one <= keys for one in by_reader),
            "of": len(by_text),
        }
    return found


class Desk:
    """One finished checkout report, and what a person saves for it."""

    def __init__(self, report: Report) -> None:
        self.report = report
        self.state = AnswerState(
            checkpoint=Checkpoint.of_report(report),
            frameworks={one.name: one.options for one in report.job.frameworks},
            analyses=report.analyses,
            asks=True,
            waiting=False,
            final=False,
            sources=(),
            answers=AnswerSet(),
            shown=(),
            skipped=(),
            corrections=(),
            revision=0,
            resumed_by=None,
        )

    def save(
        self, *facts: tuple[UnknownRef, str], skips: tuple[UnknownRef, ...] = ()
    ) -> dict[str, Any]:
        """Save ``facts`` as a draft, then read the questions."""
        given = tuple(FactAnswer(key=ref.key, value=value) for ref, value in facts)
        try:
            saved = self.state.answer(
                Answers(
                    given=SentAnswers(facts=given),
                    save=True,
                    skips=[ref.key for ref in skips],
                    revision=self.state.revision,
                ),
                limits=None,
            )
        except ValueError as refusal:
            return {"refused": str(refusal), **self.read()}
        assert isinstance(saved, SavedDraft)
        self.state = replace(
            self.state, draft=saved.draft, revision=self.state.revision + 1
        )
        return self.read()

    def covered(self) -> int:
        """The findings whose facts the saved answers settle, one and all."""
        known = {fact.key for fact in self.state.draft.facts if fact.settles}
        needs = follow_up_needs(self.report.analyses, self.report.graph())
        return sum(keys <= known for keys in needs.waiting.values())

    def read(self) -> dict[str, Any]:
        asked = self.state.questions.facts
        return {
            "questions": len(asked),
            "first": asked[0].label,
            "saved": [fact.value for fact in self.state.draft.facts],
            "covered by the draft": self.covered(),
        }


def replays(report: Report) -> dict[str, Any]:
    webhook = attribute(WEBHOOK, "authentication")
    place = attribute(PLACE, "encryption_in_transit")
    submit = attribute(SUBMIT, "encryption_in_transit")
    known = [(webhook, "signed payload"), (place, "TLS"), (submit, "none")]
    stated = attribute(PLACE, "authentication")
    return {
        "before": Desk(report).read(),
        "three known answers": Desk(report).save(*known),
        "I don't know": Desk(report).save((webhook, "unknown")),
        "a skip alone": Desk(report).save(skips=(webhook,)),
        "one known answer and a skip": Desk(report).save(
            (place, "TLS"), skips=(webhook,)
        ),
        "two answers to one fact": Desk(report).save(
            (webhook, "signed payload"), (webhook, "none")
        ),
        "an answer to a stated attribute": Desk(report).save((stated, "none")),
        "a second save replaces the first": _twice(Desk(report), webhook),
    }


def _twice(desk: Desk, ref: UnknownRef) -> list[dict[str, Any]]:
    return [desk.save((ref, "signed payload")), desk.save((ref, "none"))]


def main() -> None:
    report = read_report(REPORT)
    found = {
        "identity": identity(),
        "sets": sets(report),
        "service": replays(report),
    }
    (HERE / "checkout.json").write_text(
        json.dumps(found, indent=1) + "\n", encoding="utf-8"
    )
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main()
