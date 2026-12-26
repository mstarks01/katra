"""What the extraction read from the sources, as a person reviews it at the pause.

A paused job asks about the facts its model leaves open. The facts the model
states are the other half: a wrong one is fixed by an amendment (ADR 0072),
and a person can see it only where a page lists it. :func:`detected_facts`
lists each element with the attributes it states, the words of the source it
was read from, and which values were inferred rather than read.

**Read-only.** Nothing here writes a fact. A stated value that is wrong is
corrected through an amendment, which reads the sources again.

**Only what is stated.** An attribute the model holds as ``unknown``, or
leaves empty, is an open fact and is asked, so it is not listed here.
"""

from __future__ import annotations

from katra.graph_api import SystemGraph, graph_element_nodes
from katra.open_facts import attribute_words, element_names
from katra.system_model import UNKNOWN

__all__ = ["detected_facts"]


def _shown(value: str | tuple[str, ...], names: dict[str, str]) -> str:
    """A stated value as a person reads it: an element's name for its ID, and
    a list joined."""
    if isinstance(value, tuple):
        return ", ".join(_shown(each, names) for each in value)
    return names.get(value, value)


def detected_facts(graph: SystemGraph) -> list[dict[str, object]]:
    """Each element with the facts the model states about it, in model order.

    A fact is an attribute whose value is neither ``unknown`` nor empty, and
    the element's assets. ``label`` is the attribute as a page names it
    (:func:`~katra.open_facts.attribute_words`). ``type`` is the element's
    :data:`~katra.system_model.ElementPrefix`. ``inferred`` holds
    the basis where the model records the value as an assumption, by
    extraction or by code after the gate, and is empty where a source states
    it.
    """
    names = dict(element_names(graph))
    basis = {
        (entry.element_id, entry.attribute): entry.basis
        for entry in graph.assumed_values()
    }
    listed: list[dict[str, object]] = []
    for node in graph_element_nodes(graph):
        facts: list[dict[str, str]] = []
        if assets := graph.held_assets(node.id):
            facts.append(
                {
                    "attribute": "assets",
                    "label": attribute_words("assets"),
                    "value": _shown(assets, names),
                    "inferred": "",
                }
            )
        for attribute in graph.attribute_names(node.id):
            value = graph.attribute(node.id, attribute).value
            if value in ("", UNKNOWN):
                continue
            facts.append(
                {
                    "attribute": attribute,
                    "label": attribute_words(attribute),
                    "value": _shown(value, names),
                    "inferred": basis.get((node.id, attribute), ""),
                }
            )
        listed.append(
            {
                "element": node.id,
                "name": names.get(node.id, node.label),
                "type": node.type,
                "citations": [
                    {"excerpt": excerpt, "label": label}
                    for label, excerpt in graph.quoted_citations(node.id)
                ],
                "facts": facts,
            }
        )
    return listed
