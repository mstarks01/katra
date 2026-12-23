"""The first gate of an extraction: what a model emitted, or what code merged,
against a validated :class:`~katra.system_model.SystemModel`.

The graph's validity gate and the eval harness call this module rather than
:func:`~katra.validation.parse_and_validate`, so an eval grades an extraction
against the gate that production runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from katra.diagrams import DiagramReading
from katra.system_model import SystemModel
from katra.validation import ValidationIssue, parse_and_validate


def parse_extraction(
    payload: object,
    *,
    sources: Mapping[str, str],
    diagrams: Mapping[str, DiagramReading],
    archived: bool,
) -> tuple[SystemModel | None, list[ValidationIssue]]:
    """The one reader of what extraction emitted.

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
