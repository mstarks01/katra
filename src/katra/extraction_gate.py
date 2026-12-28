"""The gates of an extraction: what a model emitted, or what code merged,
against a validated :class:`~katra.system_model.SystemModel`.

The graph's validity gate and the eval harness call this module rather than
:func:`~katra.validation.parse_and_validate`, so an eval grades an extraction
against the gate that production runs.

:func:`judge_extraction` is what the graph's two validate nodes compute, on the
answer of ``extract`` and on the answer of ``repair``. Nothing here takes a
session or names a route: ``validate_extraction`` in :mod:`katra.graph` holds
those effects (ADR 0178). This module imports nothing from :mod:`katra.graph`.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from katra.basis import (
    UnbasedAttribute,
    UnbasedControl,
    read_attributes,
    unbased_controls,
)
from katra.diagrams import DiagramReading
from katra.field_capabilities import with_field_capabilities
from katra.graph_api import RecordGraph
from katra.graph_state import RepairBaseline
from katra.preparation import without_code_records
from katra.prompts import render_capabilities
from katra.protocol_defaults import with_protocol_defaults
from katra.report import ModelRepair
from katra.sources import render_fenced
from katra.system_model import DroppedCitation, SystemModel, emitted_model
from katra.tag_classification import with_tag_classification
from katra.validation import (
    ValidationIssue,
    citation_faults,
    follow_new_ids,
    overlay_repair,
    parse_and_validate,
    repair_scope,
    shown_citations,
    with_old_ids,
)


def parse_extraction(
    payload: object,
    *,
    sources: Mapping[str, str],
    diagrams: Mapping[str, DiagramReading],
    archived: bool,
) -> tuple[SystemModel | None, list[ValidationIssue]]:
    """The model that extraction emitted, parsed and validated.

    The emission is a model's answer, so its IDs are derived again from its
    names, and an element that holds ``citations`` is refused. ``archived`` is
    true only for a recorded emission that a replay reads, and lets a control
    field written as a string through the archive reader. Returns
    ``(model, issues)`` on :func:`~katra.validation.parse_and_validate`'s
    contract.
    """
    return parse_and_validate(
        payload,
        normalize_ids=True,
        sources=sources,
        diagrams=diagrams,
        archived=archived,
        answer=True,
    )


def gate_extraction(
    payload: object,
    merged: Mapping[str, Any] | None,
    *,
    sources: Mapping[str, str],
    diagrams: Mapping[str, DiagramReading],
    archived: bool,
) -> tuple[SystemModel | None, list[ValidationIssue]]:
    """The first gate of an extraction: the model that code merged from the
    calls of ``extract`` (:data:`~katra.graph_state.STATE_MERGED_MODEL`), or else
    what extraction emitted (:func:`parse_extraction`).

    The graph's validity gate, the eval harness's extraction mode and its
    replay call it.
    A merged model is code's model and not a model's answer, so its elements
    hold ``citations``.
    """
    if merged is None:
        return parse_extraction(
            payload, sources=sources, diagrams=diagrams, archived=archived
        )
    return parse_and_validate(
        merged,
        normalize_ids=True,
        sources=sources,
        diagrams=diagrams,
        archived=archived,
    )


def after_gate(model: SystemModel) -> SystemModel:
    """The model the analysis reads: the one the gate passed, with what its
    own fields prove written where the sources are silent.

    **The one composition of the writers after the gate.** What a stated
    protocol guarantees by definition (ADR 0082), the tier a store's asset
    tags settle (:mod:`katra.tag_classification`), then each capability a
    closed field proves (ADR 0085). None writes into what extraction read.
    """
    return with_field_capabilities(
        with_tag_classification(with_protocol_defaults(model))
    )


@dataclass(frozen=True)
class PassedExtraction:
    """A model that the gate passed, and what the job keeps about it."""

    #: The model the analysis reads (:func:`after_gate`).
    model: SystemModel
    unbased_controls: list[UnbasedControl]
    unbased_attributes: list[UnbasedAttribute]
    #: How many stated values the source check of the attributes read.
    attributes_read: int
    #: The active capabilities that the model does not state, as the prompt of
    #: the capability reader shows them.
    capability_table: str
    #: What the repair pass changed, or ``None`` where no repair ran.
    repair: ModelRepair | None


@dataclass(frozen=True)
class RefusedExtraction:
    """What the gate refused, as the repair prompt reads it, and what the next
    gate lays the repair over."""

    issue_count: int
    previous_model: str
    validation_issues: str
    repair_scope: str
    baseline: RepairBaseline
    #: What the repair pass changed, or ``None`` where no repair ran or its
    #: answer did not parse.
    repair: ModelRepair | None


def judge_extraction(
    payload: dict[str, Any],
    merged: Mapping[str, Any] | None,
    baseline: RepairBaseline | None,
    *,
    sources: Mapping[str, str],
    diagrams: Mapping[str, DiagramReading],
    capabilities: Collection[str],
) -> PassedExtraction | RefusedExtraction:
    """What the validity gate makes of one answer.

    It returns the model that passed with its marks, or what it refused with
    the text that the repair prompt reads. An answer that does not parse as a
    model is a refusal and not an exception. It has no effect:
    :func:`~katra.graph.validate_extraction` writes the result and routes.

    ``baseline`` is what the first gate held, and ``None`` on the first gate.
    With it, ``payload`` is the answer of ``repair``: every element the repair
    may not change is put back as it was, then the whole is validated again, so a
    "while I'm here" edit never reaches the report and the repair prompt's rule
    is enforced rather than asked for. Only a parsed model can be overlaid; a
    repair that fails the schema outright is refused as it stands.

    Element IDs are derived here rather than demanded of the model (ticket
    037), so ``repair``'s one pass never goes to reconcile an ID with its
    own name.

    ``capabilities`` holds the active Capability keys of the job, which the
    table of the capability reader takes its rows from.
    """
    model, issues = gate_extraction(
        payload, merged, sources=sources, diagrams=diagrams, archived=False
    )
    repair = None
    if baseline is not None and model is not None:
        overlaid, repair = _repaired(baseline, model)
        model, issues = parse_and_validate(
            overlaid, normalize_ids=True, sources=sources, diagrams=diagrams
        )
    if issues or model is None:
        return _refused(payload, model, issues, repair)
    # A mark and never a route, read after the gate has passed the model and
    # before any writer after the gate: a control the source does not echo
    # rides to the report beside its attribute. See :mod:`katra.basis` for
    # why token overlap cannot gate. The checks read the typed graph of the
    # model that passed the gate, with no catalog. They mark values and
    # decide no validity.
    passed = RecordGraph.of_projected(model, None)
    controls = unbased_controls(passed, sources)
    attributes, attributes_read = read_attributes(passed, sources)
    model = after_gate(model)
    return PassedExtraction(
        model=model,
        unbased_controls=controls,
        unbased_attributes=attributes,
        attributes_read=attributes_read,
        capability_table=render_capabilities(
            set(capabilities) - model.capability_facts().keys()
        ),
        repair=repair,
    )


def _repaired(
    baseline: RepairBaseline, model: SystemModel
) -> tuple[dict[str, Any], ModelRepair]:
    """``model``, the answer of ``repair``, laid over what the first gate held,
    with the record of the repair.

    One overlay, on either scope: the elements the repair may not change, the
    citations the repair did not read, and what code wrote come back as the
    first gate held them. Where the repair gave an element a new ID, the
    overlay reads the ID that the first gate held, and ``restored`` names the
    new one.
    """
    scope, previous = baseline["scope"], baseline["model"]
    repaired = model.model_dump(mode="json")
    old_ids, free = follow_new_ids(previous, repaired, baseline["implicated"])
    implicated = sorted({*baseline["implicated"], *free})
    overlaid, restored = overlay_repair(
        previous,
        with_old_ids(repaired, old_ids),
        scope,
        implicated,
        baseline["shown"],
        {
            element_id: [DroppedCitation.model_validate(fault) for fault in faults]
            for element_id, faults in baseline["refused"].items()
        },
    )
    new_ids = {old: new for new, old in old_ids.items()}
    return overlaid, ModelRepair(
        scope=scope,
        implicated=implicated,
        restored=sorted(new_ids.get(element_id, element_id) for element_id in restored),
    )


def _refused(
    payload: dict[str, Any],
    model: SystemModel | None,
    issues: Sequence[ValidationIssue],
    repair: ModelRepair | None,
) -> RefusedExtraction:
    """The refused answer, as the repair prompt reads it.

    What the prompt shows is the *normalized* model whenever there is one,
    because that is the artifact the issues were computed against — handing
    repair the pre-normalization IDs would cite elements it cannot find.
    Each text is fenced for the same reason as the agents' copy: it is built
    from caller words, handed straight back to a model.
    """
    parked = payload if model is None else model.model_dump(mode="json")
    # An element with several citations shows the one that an issue names, and
    # the overlay puts the others back.
    shown = shown_citations(issues)
    # A parsed model is shown without the records that code writes, which the
    # repair schema does not carry: they stay on the baseline for the overlay.
    view = (
        parked
        if model is None
        else without_code_records(parked) | emitted_model(parked, shown)
    )
    scope, implicated = repair_scope(issues)
    return RefusedExtraction(
        issue_count=len(issues),
        previous_model=render_fenced(view),
        validation_issues=render_fenced(
            [issue.model_dump(mode="json", exclude={"citation"}) for issue in issues]
        ),
        # The scope decides what ``repair`` emits: the listed elements, or the
        # whole model.
        repair_scope=f"`{scope}`"
        + (f"\n\n{render_fenced(implicated)}" if scope == "elements" else ""),
        baseline=RepairBaseline(
            # An answer that did not parse gives no element to put back.
            model={} if model is None else parked,
            scope=scope,
            implicated=implicated,
            shown=shown,
            refused={
                element_id: [fault.model_dump(mode="json") for fault in faults]
                for element_id, faults in citation_faults(issues, parked).items()
            },
        ),
        repair=repair,
    )
