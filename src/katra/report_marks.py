"""What a report shows beside a judgement that code cannot prove, and the
words of each mark.

Code refuses only what it can prove wrong: a fact that does not exist, or a
quote that its check does not find. Every other judgement that a model makes
and that code cannot prove keeps its place in the report, with a mark and
the evidence for the mark (ADR 0157). No mark here is a warning.

This module computes the Sources each claim rests on, and writes the words
of each mark once. The report page and the Markdown and CSV exports read
these words, so the three views of one report say the same thing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from katra.assertions import AssertionCatalog, assertion_id
from katra.basis import UnbasedAttribute, UnbasedControl
from katra.claims import (
    ASSERTION_GROUNDS,
    Claim,
    ClaimSources,
    FrameworkAnalysis,
    UnverifiedGround,
)
from katra.evidence import ground_places
from katra.system_model import ModelIndex, SystemModel

__all__ = [
    "NO_EVIDENCE_LINE",
    "UNBASED_ATTRIBUTE",
    "UNBASED_CONTROL",
    "claim_sources",
    "refused_count_line",
    "rest_only_lines",
    "sources_by_claim",
    "sources_line",
    "unbased_attribute_line",
    "unbased_line",
    "unverified_by_claim",
    "unverified_line",
]

#: The mark beside a ruling that applies a Control where its reason quotes
#: no line of the Control's evidence, only the Control's name.
#: :func:`~katra.job_controls.quotes_control` lets such a ruling through, so the
#: reader sees that the ruling rests on the name alone.
NO_EVIDENCE_LINE = "No evidence line quoted"

#: The mark beside a stated control whose cited Source shares no word with
#: it (:func:`~katra.basis.unbased_controls`).
UNBASED_CONTROL = "No source states this control"


def unbased_line(flag: UnbasedControl) -> str:
    """The mark of ``flag``, with the words the check searched for."""
    return (
        f"{UNBASED_CONTROL}: none of {', '.join(flag.tokens)} appears in"
        f" {flag.source_label}."
    )


#: The mark beside a stated ``technology`` or ``protocol`` whose cited Source
#: shares no word with it and that no Assumption covers
#: (:func:`~katra.basis.read_attributes`).
UNBASED_ATTRIBUTE = "No source states this value"


def unbased_attribute_line(flag: UnbasedAttribute) -> str:
    """The mark of ``flag``, with the words the check searched for."""
    return (
        f"{UNBASED_ATTRIBUTE}: none of {', '.join(flag.tokens)} appears in"
        f" {flag.source_label}."
    )


def unverified_line(mark: UnverifiedGround) -> str:
    """The mark of a quote that its check did not find, with the quote."""
    return f"Quote removed from the grounds ({mark.reason}): {mark.text}"


def unverified_by_claim(block: FrameworkAnalysis) -> dict[str, list[str]]:
    """The mark of each quote that left a claim's grounds, by claim ID."""
    found: dict[str, list[str]] = {}
    for mark in block.unverified_grounds:
        found.setdefault(mark.claim_id, []).append(unverified_line(mark))
    return found


def refused_count_line(count: int) -> str:
    """The line that counts the quotes of one block that left their grounds."""
    quotes = "quote" if count == 1 else "quotes"
    return (
        f"{count} {quotes} not found in the named source, so removed from the"
        " grounds; each sits under its finding"
    )


def claim_sources(
    claims: Iterable[Claim], model: SystemModel, assertions: AssertionCatalog | None
) -> list[ClaimSources]:
    """Which Sources each of ``claims`` rests on, as its grounds say.

    **The one reader of a claim's Sources.** A ``quote`` ground names its
    Source, and an assertion ground names the Sources of its row's support
    spans: both are ``quoted``. Every other ground that names a part of the
    model (:func:`~katra.evidence.ground_places`) reaches the Source that
    the part's excerpt quotes: that is ``cited``, less each Source already
    ``quoted``. An ``absent-element`` ground names no part, so it adds no
    Source. Each list keeps the order of first citation.
    """
    index = ModelIndex.of(model)
    rows = (
        {}
        if assertions is None
        else {assertion_id(row): row for row in assertions.entries}
    )
    found = []
    for claim in claims:
        quoted: dict[str, None] = {}
        cited: dict[str, None] = {}
        for ground in claim.grounds:
            if ground.kind == "quote":
                quoted[ground.source_label] = None
            if ground.kind in ASSERTION_GROUNDS and ground.assertion in rows:
                quoted.update(
                    dict.fromkeys(
                        span.source_label for span in rows[ground.assertion].support
                    )
                )
            for place in ground_places(ground, assertions):
                element = index.get(place)
                if element is not None and element.source_label:
                    cited[element.source_label] = None
        found.append(
            ClaimSources(
                claim_id=claim.id,
                quoted=list(quoted),
                cited=[label for label in cited if label not in quoted],
            )
        )
    return found


def sources_by_claim(
    block: FrameworkAnalysis,
    model: SystemModel,
    assertions: AssertionCatalog | None,
) -> dict[str, ClaimSources]:
    """The Sources of each claim of ``block``, by claim ID: the ones the
    block carries, or, for a block written before schema 4.2, the ones
    :func:`claim_sources` gives."""
    found = block.claim_sources
    if found is None:
        found = claim_sources(block.all_claims(), model, assertions)
    return {entry.claim_id: entry for entry in found}


def sources_line(sources: ClaimSources) -> str:
    """The "Based on" line of one claim."""
    parts = []
    if sources.quoted:
        parts.append(", ".join(sources.quoted))
    if sources.cited:
        parts.append(f"element cited from {', '.join(sources.cited)}")
    return f"Based on: {'; '.join(parts) or 'no quote and no cited element'}"


def rest_only_lines(
    findings: Iterable[Claim], sources: Sequence[ClaimSources]
) -> list[str]:
    """One line for each Source that some of ``findings`` rest on alone, as
    "N findings rest only on <Source>", in order of the Source's first
    finding."""
    by_claim = {entry.claim_id: entry for entry in sources}
    alone: Counter[str] = Counter()
    for finding in findings:
        entry = by_claim.get(finding.id)
        if entry is None:
            continue
        labels = {*entry.quoted, *entry.cited}
        if len(labels) == 1:
            alone.update(labels)
    return [
        f"{count} {'finding rests' if count == 1 else 'findings rest'} only on {label}"
        for label, count in alone.items()
    ]
