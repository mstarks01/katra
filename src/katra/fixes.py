"""The missing controls a framework's confirmed findings rest on, grouped for a reader.

A confirmed finding often rests on a control the description states is not
there: no authentication on a connection, no encryption on a store. Several
findings often rest on the same one, so a report that lists them one by one
hides that one change answers them all. This groups them the other way round:
each missing control once, with the confirmed findings that rest on it.

**Deterministic, and derived from the report alone.** No model is asked. A
control is missing where a finding cites an ``absent-attribute`` ground, or an
``assertion`` ground whose row states the control missing
(:attr:`~katra.graph_api.Observation.states_missing`).
A row's control is read through :func:`~katra.claim_identity.row_controls`,
the one reader of which control a row is about. A finding that rests only on a
quote names no control, so it stays outside every group.

**Each finding is placed once.** A finding that rests on several missing
controls is shown under the one that the most findings rest on. Only a control
that two or more findings rest on is a group: a control one finding rests on
says nothing its card does not.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from katra.assertions import REGISTRY, parse_predicate
from katra.claim_identity import row_controls
from katra.claims import Claim, FrameworkAnalysis
from katra.graph_api import SystemGraph
from katra.open_facts import attribute_words, element_names, place_words
from katra.system_model import SystemModel

#: A missing control: the subject it is missing on, and the control.
MissingControl = tuple[str, str]


@dataclass(frozen=True)
class Fix:
    """One missing control, and the confirmed findings that rest on it."""

    key: MissingControl
    #: What a reader sees: the control to add, and where.
    label: str
    #: Every confirmed finding that rests on this control.
    rests: tuple[str, ...]
    #: The findings shown under this control; each finding is placed once.
    placed: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "key": list(self.key),
            "label": self.label,
            "rests": list(self.rests),
            "placed": list(self.placed),
        }


def missing_rows(graph: SystemGraph) -> Mapping[str, MissingControl]:
    """Each row that states a control missing, by its ID: its subject and control.

    The rows are the observations of the typed graph, a superseded one too.
    The rows of one ID share their subject and their predicate, so an ID is
    here where one of its rows states the control missing.
    """
    controls = row_controls(graph)
    return {
        observation.id: (observation.subject, controls[observation.id])
        for observation in graph.observations()
        if observation.states_missing and observation.id in controls
    }


def missing_controls(
    claim: Claim, rows: Mapping[str, MissingControl]
) -> frozenset[MissingControl]:
    """The controls a claim's grounds state are missing, each with its subject."""
    return frozenset(
        (ground.element_id, ground.attribute)
        for ground in claim.grounds
        if ground.kind == "absent-attribute"
    ) | frozenset(
        rows[ground.assertion]
        for ground in claim.grounds
        if ground.kind == "assertion" and ground.assertion in rows
    )


def control_label(
    key: MissingControl, names: Mapping[str, str], model: SystemModel
) -> str:
    """The control to add, and where (:func:`~katra.open_facts.place_words`).

    A part of a question kind is named by the protection it asks for, because
    its predicate name is no phrase.
    """
    subject, control = key
    where = place_words(subject, names, model)
    name = parse_predicate(control)
    asked = None if name is None else REGISTRY[name].asked
    if asked is not None:
        return f"{where}: {asked.statement}"
    return f"Add {attribute_words(control)} to {where}"


def fixes(
    block: FrameworkAnalysis, model: SystemModel, graph: SystemGraph
) -> tuple[Fix, ...]:
    """Every missing control two or more confirmed findings rest on, most first.

    ``graph`` is the typed graph of the job of ``model``.
    """
    rows = missing_rows(graph)
    rests: dict[MissingControl, list[str]] = defaultdict(list)
    needs: dict[str, frozenset[MissingControl]] = {}
    for claim in block.claims:
        if claim.verdict.status != "confirmed":
            continue
        needs[claim.id] = missing_controls(claim, rows)
        for key in needs[claim.id]:
            rests[key].append(claim.id)
    names = element_names(model)
    labels = {key: control_label(key, names, model) for key in rests}
    order = sorted(
        (key for key, ids in rests.items() if len(ids) > 1),
        key=lambda key: (-len(rests[key]), labels[key]),
    )
    rank = {key: position for position, key in enumerate(order)}
    placed: dict[MissingControl, list[str]] = defaultdict(list)
    for claim_id, keys in needs.items():
        grouped = [key for key in keys if key in rank]
        if grouped:
            placed[min(grouped, key=rank.__getitem__)].append(claim_id)
    return tuple(
        Fix(
            key=key,
            label=labels[key],
            rests=tuple(rests[key]),
            placed=tuple(placed[key]),
        )
        for key in order
        if placed[key]
    )


def fixes_by_framework(
    analyses: Sequence[FrameworkAnalysis],
    model: SystemModel,
    graph: SystemGraph,
) -> dict[str, list[dict[str, object]]]:
    """:func:`fixes` for each block, as the JSON a page is handed."""
    return {
        block.framework: [fix.to_json() for fix in fixes(block, model, graph)]
        for block in analyses
    }
