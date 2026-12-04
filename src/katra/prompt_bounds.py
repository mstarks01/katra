"""What a job puts in front of each model, measured before the admission
(ADR 0156).

Every LLM node of a graph reads the job's rendered sources as ``{input_text}``,
beside its own instruction. A diagram Source renders with Mermaid's reading of
it, so the rendered sources can be larger than what the caller sent. The
admission therefore renders the sources first, and then applies two checks:

1. **A diagram's reading stays within a multiple of the diagram.** The
   multiple comes from the context windows: the largest input that the source
   limit admits, with each reading at the multiple, must fit the input limit
   of each node's model.
2. **Each prompt fits its model.** The rendered sources and a node's
   instruction must fit the input limit of the model that the node runs on.

A refusal of either check is :class:`InputTooLarge`, before any model runs.

**One token for each byte.** A byte is the unit that
:func:`~katra.budgets.estimate` counts in, and no tokenizer that the service
reaches makes more than one token of one byte. So a prompt that fits by this
count fits every model, and the count refuses some prompts that a model could
read.

**What the count leaves out.** A node's instruction also holds job values
that the graph writes during the run, such as the System Model that a lane
reads. Their size is not known at the admission, so a prompt can still go over
its model's limit at the vendor.

A model that litellm's local table does not hold has no input limit here,
and its nodes are not checked: the same open-world residual as
:func:`~katra.model_gate.output_ceiling`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from katra.diagrams import DiagramReading, DiagramStructure
from katra.model_tiers import Binding
from katra.sources import Source, structure_text

__all__ = [
    "InputTooLarge",
    "NodePrompt",
    "PromptBounds",
]


class InputTooLarge(Exception):
    """A job whose rendered sources do not fit a bound of this module. The
    message names the bound, so a driver may show it."""


@dataclass(frozen=True)
class NodePrompt:
    """One LLM node as the admission measures it.

    ``binding`` is the model setting the node runs on. ``instruction_bytes`` is
    its composed instruction, with each job value still a placeholder.
    ``input_limit`` is the most input tokens its model reads, from litellm's
    local table, and ``None`` where the table does not hold the model.
    """

    binding: Binding
    instruction_bytes: int
    input_limit: int | None


@dataclass(frozen=True)
class PromptBounds:
    """Each LLM node of one graph, by node name, as :class:`NodePrompt`."""

    nodes: Mapping[str, NodePrompt]

    def instruction_bytes(self) -> int:
        """The instruction bytes of every LLM node of the graph."""
        return sum(node.instruction_bytes for node in self.nodes.values())

    def reading_multiple(self, max_source_bytes: int) -> float | None:
        """The most bytes of structure that a diagram's reading may take for
        each byte of the diagram, or ``None`` where no node has a known limit.

        A job holds at most ``max_source_bytes`` of sources. With each reading
        at the multiple, its rendered sources take at most ``max_source_bytes``
        times one plus the multiple, and that must fit beside each node's
        instruction in each node's limit. A limit too small for the sources
        alone gives zero.
        """
        rooms = [
            node.input_limit - node.instruction_bytes
            for node in self.nodes.values()
            if node.input_limit is not None
        ]
        if not rooms:
            return None
        return max(min(rooms) / max_source_bytes - 1, 0.0)

    def check(
        self,
        sources: Sequence[Source],
        readings: Mapping[str, DiagramReading],
        input_bytes: int,
        *,
        max_source_bytes: int,
    ) -> None:
        """Raise :class:`InputTooLarge` where a diagram's reading is over the
        multiple, or where ``input_bytes`` of rendered sources and a node's
        instruction are over the node's input limit.

        A refused diagram is not measured: its reading is the reader's reason,
        which the reader cuts to 500 characters.
        """
        multiple = self.reading_multiple(max_source_bytes)
        if multiple is not None:
            for source in sources:
                reading = readings.get(source.label)
                if not isinstance(reading, DiagramStructure):
                    continue
                size = len(structure_text(reading).encode())
                bound = math.floor(multiple * source.size_bytes())
                if size > bound:
                    raise InputTooLarge(
                        f"The diagram {source.label!r} expands to {size:,} bytes of"
                        f" structure. This service allows {multiple:.1f} bytes of"
                        f" structure for each byte of a diagram, so at most"
                        f" {bound:,} bytes for this one. Split the diagram, or"
                        " write fewer edges on one line."
                    )
        for node in self.nodes.values():
            if node.input_limit is None:
                continue
            total = input_bytes + node.instruction_bytes
            if total > node.input_limit:
                raise InputTooLarge(
                    f"The analysis is too large for the model of the"
                    f" {node.binding!r} setting: one of its prompts holds"
                    f" {total:,} bytes, which count as {total:,} tokens, and the"
                    f" model reads at most {node.input_limit:,} tokens. Submit"
                    " less text."
                )
