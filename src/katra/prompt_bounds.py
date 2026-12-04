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
   A critic and its re-ask also read the evidence text of the job's Controls.

A refusal of either check is :class:`InputTooLarge`, before any model runs.

**Bytes count as tokens through one ratio.** :func:`~katra.budgets.tokens_of`
counts the bytes of a prompt as tokens, at a ratio below the densest prompt
that the corpus measures. The reservation counts through it too.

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

from katra.budgets import tokens_of
from katra.claims import FrameworkName
from katra.diagrams import (
    READ_TIMEOUT_SECONDS,
    DiagramReading,
    DiagramRefusal,
    DiagramStructure,
)
from katra.model_tiers import Binding
from katra.sources import Source, SourceLimits, structure_text

__all__ = [
    "STRUCTURE_ALLOWANCE",
    "InputTooLarge",
    "NodePrompt",
    "PromptBounds",
]


#: The bytes of structure that a diagram may take beside its multiple. A
#: small diagram's structure is mostly the fixed text of its tables, so its
#: ratio says little about its growth: ``a --> b`` gives 145 bytes for 23, and
#: the fan-out ``a & b & c & d --> e & f & g & h`` gives 421 bytes for 47. Both
#: fit in this allowance alone. The 25 x 20 fan-out with a 10-byte label gives
#: 5,352 bytes for 277, and a 1M-token model still refuses it.
STRUCTURE_ALLOWANCE = 1024


class InputTooLarge(Exception):
    """A job whose rendered sources do not fit a bound of this module. The
    message names the bound, so a driver may show it."""


@dataclass(frozen=True)
class NodePrompt:
    """One LLM node as the admission measures it.

    ``binding`` is the model setting the node runs on. ``instruction_bytes`` is
    its composed instruction, with each job value still a placeholder.
    ``input_limit`` is the most input tokens its model reads beside the output
    that the node asks for: litellm's ``max_input_tokens`` less the node's
    ``max_output_tokens``, because a vendor can count both against one window.
    It is ``None`` where litellm's local table does not hold the model.
    ``reads_evidence_of`` is the framework whose Controls' evidence text the
    node reads: a critic's or a re-ask's framework, and ``None`` for each
    other node.
    """

    binding: Binding
    instruction_bytes: int
    input_limit: int | None
    reads_evidence_of: FrameworkName | None


@dataclass(frozen=True)
class PromptBounds:
    """Each LLM node of one graph, by node name, as :class:`NodePrompt`."""

    nodes: Mapping[str, NodePrompt]

    def instruction_bytes(self) -> int:
        """The instruction bytes of every LLM node of the graph."""
        return sum(node.instruction_bytes for node in self.nodes.values())

    def reading_multiple(self, limits: SourceLimits) -> float | None:
        """The most bytes of structure that a diagram's reading may take for
        each byte of the diagram, beside :data:`STRUCTURE_ALLOWANCE`, or
        ``None`` where no node has a known limit.

        A job holds at most ``limits.max_total_bytes`` of sources in at most
        ``limits.max_sources`` sources. With each reading at its bound, the
        rendered sources take at most the source bytes times one plus the
        multiple, plus the allowance for each source, and that must fit beside
        each node's instruction in each node's limit. The count is in tokens,
        through :func:`~katra.budgets.tokens_of`. A limit too small for the
        sources alone gives zero.
        """
        fixed = limits.max_total_bytes + limits.max_sources * STRUCTURE_ALLOWANCE
        rooms = [
            node.input_limit - tokens_of(fixed + node.instruction_bytes)
            for node in self.nodes.values()
            if node.input_limit is not None
        ]
        if not rooms:
            return None
        return max(min(rooms) / tokens_of(limits.max_total_bytes), 0.0)

    def check(
        self,
        sources: Sequence[Source],
        readings: Mapping[str, DiagramReading],
        input_bytes: int,
        *,
        limits: SourceLimits,
        evidence: Mapping[FrameworkName, int],
    ) -> None:
        """Raise :class:`InputTooLarge` where a diagram's reading is over its
        bound, or where ``input_bytes`` of rendered sources, a node's
        instruction and the evidence bytes that the node reads are over the
        node's input limit. ``evidence`` holds the evidence bytes of one
        critic prompt by framework
        (:func:`~katra.job_controls.critic_evidence_bytes`).

        A diagram's bound is the multiple times its bytes, plus
        :data:`STRUCTURE_ALLOWANCE`. A refused diagram is not measured: its
        reading is the reader's reason, which the reader cuts to 500
        characters. A reading that ran out of time is refused, because the
        run reads the diagram again and can read a structure that this check
        did not measure.
        """
        multiple = self.reading_multiple(limits)
        for source in sources:
            reading = readings.get(source.label)
            if isinstance(reading, DiagramRefusal) and reading.cause == "timeout":
                raise InputTooLarge(
                    f"Mermaid's parser took longer than {READ_TIMEOUT_SECONDS} s"
                    f" to read the diagram {source.label!r}. Split the diagram."
                )
            if multiple is None or not isinstance(reading, DiagramStructure):
                continue
            size = len(structure_text(reading).encode())
            bound = math.floor(multiple * source.size_bytes()) + STRUCTURE_ALLOWANCE
            if size <= bound:
                continue
            if not multiple:
                raise InputTooLarge(
                    f"The diagram {source.label!r} expands to {size:,} bytes of"
                    " structure, and the models of this service leave no room for"
                    " a diagram's structure beside the largest analysis it"
                    " accepts. Ask an administrator to lower max_source_bytes."
                )
            raise InputTooLarge(
                f"The diagram {source.label!r} expands to {size:,} bytes of"
                f" structure. This service allows {multiple:.1f} bytes of"
                f" structure for each byte of a diagram, and"
                f" {STRUCTURE_ALLOWANCE} bytes more, so at most {bound:,} bytes"
                " for this one. Split the diagram, or write fewer edges on one"
                " line."
            )
        for node in self.nodes.values():
            if node.input_limit is None:
                continue
            evidence_bytes = 0
            if node.reads_evidence_of is not None:
                evidence_bytes = evidence.get(node.reads_evidence_of, 0)
            total = input_bytes + node.instruction_bytes + evidence_bytes
            if tokens_of(total) > node.input_limit:
                remedy = "Submit less text"
                if evidence_bytes:
                    remedy += ", or fewer Controls"
                raise InputTooLarge(
                    f"The analysis is too large for the model of the"
                    f" {node.binding!r} setting: one of its prompts holds"
                    f" {total:,} bytes, which count as {tokens_of(total):,}"
                    f" tokens, and the model reads at most"
                    f" {node.input_limit:,} tokens. {remedy}."
                )
