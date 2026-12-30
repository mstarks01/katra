"""Check what a lane says about the leads that no claim of it answers.

The paid part of experiment 1 of #3148 needs this check. The script sends no
request, and no part of the service reads it. ``accounting.diff`` gives the lane
the field ``dispositions``. :func:`settled` gives each lead one state. An entry
that breaks a rule leaves its lead ``unresolved``, with the reason.
:func:`second_try` writes the last user part of the one bounded second try.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from katra.claims import GroundKind
from katra.grounding import verify_quote

#: The one kind of fact that can dismiss a lead. An open fact settles nothing. A
#: crossing or an absent field of the System Model is a reason for a lead, and no
#: reason against one. A row of the catalog can state an absence too, and code
#: cannot tell if a row or a quote is about the lead. A reader judges both.
SETTLED_KIND: GroundKind = "assertion"


class State(NamedTuple):
    """What the answer says about one lead: ``answered``, ``dismissed``,
    ``subsumed`` or ``unresolved``, and why an entry was refused."""

    state: str
    refused: str = ""


def _refusal(
    entry: Mapping[str, Any],
    leads: Sequence[str],
    evidence: Mapping[str, str],
    sources: Mapping[str, str],
) -> str:
    """Why ``entry`` cannot stand on its own, or ``""``."""
    if entry["state"] not in ("dismissed", "subsumed", "unresolved"):
        return "it has a state that the schema does not hold"
    if entry["state"] == "subsumed":
        target = entry["subsumed_by"]
        if target not in leads:
            return "it names a lead that the request does not hold"
        if target == entry["candidate_ref"]:
            return "it names itself"
        return ""
    if entry["state"] == "unresolved":
        return ""
    if not entry["reason"].strip():
        return "it gives no reason"
    refs, quotes = entry["evidence_refs"], entry["quotes"]
    if any(ref not in evidence for ref in refs):
        return "it cites a fact that the catalog does not hold"
    if any(
        quote["source_label"] not in sources
        or not verify_quote(quote["text"], sources[quote["source_label"]])
        for quote in quotes
    ):
        return "it quotes words that the source does not hold"
    if not quotes and all(evidence[ref] != SETTLED_KIND for ref in refs):
        return "it cites no settled fact"
    return ""


def settled(
    leads: Sequence[str],
    answered: frozenset[str],
    entries: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, str],
    sources: Mapping[str, str],
) -> tuple[dict[str, State], list[str]]:
    """The state of each lead, and each ID that names no lead of the request.

    ``answered`` holds the leads that a claim names, and a claim wins over an
    entry. ``evidence`` maps each ID of the evidence catalog to the kind of its
    ground. A lead is subsumed only where the leads that its entry names, one
    after the other, end at an answered lead. So a circle is refused, and so is a
    chain that ends at a dismissed or an unresolved lead.
    """
    count = Counter(entry["candidate_ref"] for entry in entries)
    states: dict[str, State] = {}
    target: dict[str, str] = {}
    for entry in entries:
        ref = entry["candidate_ref"]
        if ref not in leads:
            continue
        refused = _refusal(entry, leads, evidence, sources)
        if ref in answered:
            continue
        if count[ref] > 1:
            states[ref] = State("unresolved", "it has more than one entry")
        elif refused or entry["state"] == "unresolved":
            states[ref] = State("unresolved", refused)
        elif entry["state"] == "dismissed":
            states[ref] = State("dismissed")
        else:
            target[ref] = entry["subsumed_by"]
    for ref in target:
        states[ref] = _followed(ref, target, answered)
    found = {
        lead: State("answered")
        if lead in answered
        else states.get(lead, State("unresolved"))
        for lead in leads
    }
    return found, sorted(set(count) - set(leads))


def _followed(ref: str, target: Mapping[str, str], answered: frozenset[str]) -> State:
    """``ref`` as subsumed where its chain ends at an answered lead."""
    seen = {ref}
    at = target[ref]
    while at in target and at not in answered:
        if at in seen:
            return State("unresolved", "its chain is a circle")
        seen.add(at)
        at = target[at]
    if at in answered:
        return State("subsumed")
    return State("unresolved", "its chain ends at a lead that no claim answers")


def second_try(
    claims: Sequence[Mapping[str, Any]], unresolved: Sequence[Mapping[str, Any]]
) -> str:
    """The last user part of the second try: the first claims and the open leads.

    An empty text means that no lead is unresolved, so there is no second try.
    """
    if not unresolved:
        return ""
    drafts = [
        {key: claim[key] for key in ("title", "verb", "affected_element_ids")}
        for claim in claims
    ]
    return (
        "You answered this request once. The first block holds the drafts that you"
        " filed. The second block holds the leads that no draft of yours answers and"
        " that you did not settle. Look at these leads only. File a draft for each"
        " one that has a real consequence, as a conditional draft where a fact is"
        " open. Do not file a draft of the first block again. For each lead that"
        " still has no draft, write one entry in `dispositions`.\n\n"
        f"```json\n{json.dumps(drafts, indent=1)}\n```\n\n"
        f"```json\n{json.dumps(list(unresolved), indent=1)}\n```\n"
    )
