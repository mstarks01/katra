"""What a follow-up report changed, finding by finding, against the report before it.

A report's follow-up runs again on the owner's answers (ADR 0054). Its reader
needs to know what those answers did: which findings the run confirmed,
which it ruled out, which are new and which it no longer raised (#561).

Each claim of a report is one :class:`~katra.correspondence.Occurrence`: its
:func:`~katra.claim_identity.finding_key`, its endpoint targets and its
mechanism. :func:`~katra.correspondence.correspond` pairs the occurrences of
the two reports under the equality of the key (ADR 0183), and each of its
correspondences gives the rows of rule 7 of that ADR. The comparison reads no
prose and makes no model call. Rejected drafts take part on both sides,
because a draft the earlier report rejected and the follow-up confirmed is a
change a reader has to see.

The follow-up drafts again, so a finding it writes at another place or with
another verb reads as one new finding and one that is gone. On the
withheld-sentence runs of 2026-09-28, each pair of reports held 4 to 7 such
lost findings beside 12 to 16 that stayed. The match says which identities
moved, never that two differently keyed claims are the same finding.
"""

from __future__ import annotations

import operator
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from katra.claim_identity import (
    FindingKey,
    endpoint_targets,
    finding_key,
    mechanism_of,
    report_rows,
)
from katra.claims import FrameworkName, RuledClaim, VerdictStatus
from katra.correspondence import Correspondence, Occurrence, correspond
from katra.graph_api import RecordGraph, SystemGraph, graph_flows
from katra.report import Report

#: How one finding moved between the two reports.
Change = Literal["new", "unchanged", "changed", "gone", "ambiguous"]


@dataclass(frozen=True)
class FindingChange:
    """One finding of either report, and how it moved.

    The shapes, by ``change``:

    - ``new``: no ``before``, an ``after``;
    - ``unchanged`` and ``changed``: a ``before`` and an ``after``, equal for
      ``unchanged``; or, where ``merged`` is true, no ``before`` and an
      ``after``;
    - ``gone``: a ``before`` that is not ``rejected``, no ``after``;
    - ``ambiguous``: no ``before`` and no ``after``.
    """

    framework: FrameworkName
    #: The follow-up's claim ID, or the earlier report's for a finding that is
    #: gone.
    claim_id: str
    title: str
    change: Change
    #: The verdict in the earlier report, or ``None`` where no single earlier
    #: finding answers for this one.
    before: VerdictStatus | None
    #: The verdict in the follow-up, or ``None`` for a finding that is gone or
    #: whose match is ambiguous.
    after: VerdictStatus | None
    #: True where two or more earlier findings merge into this one.
    merged: bool

    def to_json(self) -> dict[str, str | bool | None]:
        return {
            "framework": self.framework,
            "claim_id": self.claim_id,
            "title": self.title,
            "change": self.change,
            "before": self.before,
            "after": self.after,
            "merged": self.merged,
        }


def _label(claim: RuledClaim) -> str:
    """The label of a claim: a claim ID is unique only in its framework."""
    return f"{claim.framework}/{claim.id}"


def _claims(
    report: Report, graph: SystemGraph
) -> list[tuple[Occurrence[FindingKey], RuledClaim]]:
    """Each claim of ``report`` with its occurrence, in report order.

    ``graph`` is the typed graph of ``report``."""
    flows = {flow.id: (flow.source, flow.destination) for flow in graph_flows(graph)}
    rows = report_rows(report)
    return [
        (
            Occurrence(
                label=_label(claim),
                key=finding_key(claim, flows),
                place=endpoint_targets(claim.affected_element_ids, flows),
                mechanism=mechanism_of(claim, flows, rows),
            ),
            claim,
        )
        for block in report.analyses
        for claim in block.all_claims()
    ]


def _row(
    claim: RuledClaim,
    change: Change,
    before: VerdictStatus | None,
    after: VerdictStatus | None,
    merged: bool = False,
) -> FindingChange:
    return FindingChange(
        claim.framework, claim.id, claim.title, change, before, after, merged
    )


def _rows(
    group: Correspondence,
    before: dict[str, RuledClaim],
    after: dict[str, RuledClaim],
) -> Iterator[FindingChange]:
    """The rows of one correspondence, by rule 7 of ADR 0183."""
    earlier = [before[label].verdict.status for label in group.earlier]
    for label in group.later:
        claim = after[label]
        status = claim.verdict.status
        if group.kind == "ambiguous":
            yield _row(claim, "ambiguous", None, None)
        elif group.kind == "new":
            yield _row(claim, "new", None, status)
        elif group.kind == "merge":
            moved = any(was != status for was in earlier)
            yield _row(claim, "changed" if moved else "unchanged", None, status, True)
        else:
            (was,) = earlier
            yield _row(claim, "unchanged" if was == status else "changed", was, status)
    if group.kind == "gone":
        (label,) = group.earlier
        claim = before[label]
        if claim.verdict.status != "rejected":
            yield _row(claim, "gone", claim.verdict.status, None)


def report_changes(
    before: Report, after: Report, graph: SystemGraph
) -> tuple[FindingChange, ...]:
    """Every finding of ``after`` against ``before``, then every one ``after`` lost.

    ``graph`` is the typed graph of ``after``. The rows follow the order of
    the claims in each report. Which rows there are does not depend on that
    order. Raises :class:`ValueError` where two claims of one block have one
    ID.
    """
    earlier = _claims(
        before, RecordGraph.of_projected(before.system_model, before.assertion_catalog)
    )
    later = _claims(after, graph)
    groups = correspond((o for o, _ in earlier), (o for o, _ in later), operator.eq)
    claims = (
        {o.label: c for o, c in earlier},
        {o.label: c for o, c in later},
    )
    changes = [change for group in groups for change in _rows(group, *claims)]
    rank = [
        {(c.framework, c.id): i for i, (_, c) in enumerate(side)}
        for side in (later, earlier)
    ]
    return tuple(
        sorted(
            changes,
            key=lambda c: (
                c.change == "gone",
                rank[c.change == "gone"][(c.framework, c.claim_id)],
            ),
        )
    )
