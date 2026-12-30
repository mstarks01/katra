"""Experiment 2 of #3148, the identity of a fact and the checkout case:
``python evals/experiments/QA-2026-12-30-02/checkout.py``.

It builds small reports for the identity checks (R5), counts the three sets of
facts of the checkout case (R6), and saves answers for that report through the
answer service of the web app. No model runs. It writes ``checkout.json``.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from itertools import combinations
from pathlib import Path
from typing import Any

from evals.harness.bundle import read_report
from katra.answer_bodies import BodyRefused, read_answers
from katra.answer_sets import AnswerSet
from katra.assertions import Assertion, AssertionCatalog, assertion_id
from katra.claims import UnknownRef, Verdict
from katra.deployment import Deployment
from katra.fact_answers import FactAnswer
from katra.graph_api import RecordGraph
from katra.job_answers import Refused
from katra.jobs import JobRecord
from katra.questions import fact_questions, follow_up_needs
from katra.report import Report
from katra.system_model import ElementControl
from tests.factories import (
    TEST_CREDENTIAL_ENV,
    TEST_TIER_ENV,
    WEB_OWNER,
    sample_analysis,
    sample_threat,
    valid_model,
)
from tests.test_api import admit
from tests.test_asvs import _block, sample_asvs_claim
from tests.test_questions import DESCRIPTION
from tests.test_webapp_questions import seeded_client, served_questions
from webapp.cell import LoadedTiers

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


def finished(store: Any, report: Report) -> str:
    """The report as a finished job of the caller."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=False,
        ask_questions=True,
        owner_id=WEB_OWNER,
        sources=[DESCRIPTION],
        frameworks=list(report.job.frameworks),
        answers=AnswerSet(),
    )
    record.transition("running")
    record.report = report
    record.transition("completed")
    asyncio.run(admit(store, record))
    return record.id


class Desk:
    """One finished checkout report in the web app, and what a person saves."""

    def __init__(self, report: Report) -> None:
        tiers = LoadedTiers.of(Deployment.from_env(env=TEST_TIER_ENV))
        self.client, store = seeded_client(tiers)
        self.answers = self.client.app.state.cell.current.answers
        self.report = report
        self.job = finished(store, report)
        self.revision = 0

    def save(self, *facts: tuple[UnknownRef, str], **body: Any) -> dict[str, Any]:
        """Save ``facts`` as the answer route does, then read the questions."""
        sent = {
            "facts": [{"key": list(ref.key), "value": value} for ref, value in facts],
            "save": True,
            "revision": self.revision,
            **body,
        }
        try:
            asyncio.run(
                self.answers.answer(
                    self.job,
                    WEB_OWNER,
                    read_answers(sent),
                    start=lambda record, runner: None,
                    caller_role="member",
                )
            )
        except (BodyRefused, Refused) as refusal:
            return {"refused": str(refusal)[:300], **self.read()}
        self.revision += 1
        return self.read()

    def covered(self, facts: list[dict[str, Any]]) -> int:
        """The findings whose facts the saved answers settle, one and all."""
        said = [FactAnswer.model_validate(fact) for fact in facts]
        known = {fact.key for fact in said if fact.settles}
        needs = follow_up_needs(self.report.analyses, self.report.graph())
        return sum(keys <= known for keys in needs.waiting.values())

    def read(self) -> dict[str, Any]:
        served = served_questions(self.client, self.job)
        return {
            "questions": len(served["fact_questions"]),
            "first": served["fact_questions"][0]["label"],
            "saved": [fact["value"] for fact in served["draft_facts"]],
            "covered by the draft": self.covered(served["draft_facts"]),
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
        "a skip alone": Desk(report).save(skip=[list(webhook.key)]),
        "one known answer and a skip": Desk(report).save(
            (place, "TLS"), skip=[list(webhook.key)]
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
    # The settings that the tests give the web app: no real key, a new folder.
    os.environ.update(TEST_TIER_ENV | TEST_CREDENTIAL_ENV)
    os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp()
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
