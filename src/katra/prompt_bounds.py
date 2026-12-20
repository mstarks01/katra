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

:func:`check_diagram_size` applies four more checks to diagrams (ADR 0173):

3. **Each diagram node has a name that an ID can name.** A node whose label
   has no ASCII letter or digit can take no element name that the gate
   matches, so the admission refuses its diagram with
   :class:`DiagramNodeUnnamed`. The other checks below follow it.
4. **The diagrams need no more elements than a model holds.** The count is
   the fewest elements that pass the gate
   (:func:`~katra.diagram_model.fewest_elements`), so this check refuses only
   a model that the gate refuses. A refusal is :class:`DiagramElementLimit`.
5. **The diagrams that code models give no more parts than
   :data:`~katra.diagram_model.MAX_DIAGRAM_PARTS`**
   (:func:`~katra.sections.extract_plan`). Nodes, groups and edge
   pairs each count, so a job sends at most
   :data:`~katra.diagram_model.MAX_DIAGRAM_BATCHES` batch calls. A refusal is
   :class:`DiagramPartLimit`.
6. **Each batch prompt of such a job fits its model.** The rendered sources,
   the batch instruction and the rows of the largest batch must fit the input
   limit of the model that ``extract`` runs on.

:func:`check_sections` applies one more check to a job whose text does not
fit one ``extract`` call (ADR 0174):

7. **The text gives no more sections than**
   :data:`~katra.sections.MAX_EXTRACT_SECTIONS`. A refusal is
   :class:`SectionLimit`.

A refusal of any check is an :class:`InputRefused`, before any model runs.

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
from dataclasses import dataclass, replace
from typing import Any

from katra.budgets import tokens_of
from katra.diagram_model import (
    MAX_DIAGRAM_PARTS,
    batch_rows,
    drawn_parts,
    fewest_elements,
)
from katra.diagrams import (
    READ_TIMEOUT_SECONDS,
    DiagramReading,
    DiagramRefusal,
    DiagramStructure,
    node_names,
)
from katra.model_size import MAX_ELEMENTS
from katra.model_tiers import Binding
from katra.sections import (
    MAX_EXTRACT_SECTIONS,
    MAX_TEXT_BYTES,
    SECTION_BYTES,
    reserved_assert_calls,
    reserved_calls,
    text_bytes,
)
from katra.sources import Source, SourceLimits, structure_text
from katra.system_model import slug_or_none

__all__ = [
    "STRUCTURE_ALLOWANCE",
    "DiagramElementLimit",
    "DiagramNodeUnnamed",
    "DiagramPartLimit",
    "InputRefused",
    "InputTooLarge",
    "NodePrompt",
    "PromptBounds",
    "SectionLimit",
    "assert_calls_of",
    "check_diagram_size",
    "check_sections",
    "check_text_bytes",
]


#: The bytes of structure that a diagram may take beside its multiple. A
#: small diagram's structure is mostly the fixed text of its tables, so its
#: ratio says little about its growth: ``a --> b`` gives 145 bytes for 23, and
#: the fan-out ``a & b & c & d --> e & f & g & h`` gives 421 bytes for 47. Both
#: fit in this allowance alone. The 25 x 20 fan-out with a 10-byte label gives
#: 5,352 bytes for 277, and a 1M-token model still refuses it.
STRUCTURE_ALLOWANCE = 1024


class InputRefused(Exception):
    """A job input that the admission refuses before any model runs. It is a
    fault of the input, and the message tells the submitter what to change,
    so a driver may show it."""


class InputTooLarge(InputRefused):
    """A job whose rendered sources do not fit a bound of this module. The
    message names the bound."""


@dataclass(frozen=True)
class NodePrompt:
    """One LLM node as the admission measures it.

    ``binding`` is the model setting the node runs on. ``instruction_bytes`` is
    its composed instruction, with each job value still a placeholder.
    ``calls`` is the most calls the node sends that instruction in: one, or
    the most batches of a node in batches, which sends it once for each batch
    (:func:`~katra.graph.batched_nodes`): a review node, a lane of a
    package with target batches, and ``extract`` on the ``full`` transport.
    ``batch_instruction_bytes`` is the instruction that each batch call of a
    node sends in place of its own, the longest where it has several, or 0
    where the node has none: ``extract``, whose diagram batches (ADR 0173),
    sections and join (ADR 0174) each send their own, and whose own
    instruction goes in the one call of a job that fits one call.
    ``input_limit`` is the most input tokens its model reads beside the output
    that the node asks for: litellm's ``max_input_tokens`` less the node's
    ``max_output_tokens``, because a vendor can count both against one window.
    It is ``None`` where litellm's local table does not hold the model.
    """

    binding: Binding
    instruction_bytes: int
    batch_instruction_bytes: int
    input_limit: int | None
    calls: int

    def prompt_bytes(self) -> int:
        """The instruction bytes of the largest one prompt of the node."""
        return max(self.instruction_bytes, self.batch_instruction_bytes)

    def all_bytes(self) -> int:
        """The instruction bytes of every call of the node in one job: its
        instruction once for each call, or, for a node with a batch
        instruction, its own instruction once or the batch instruction once
        for each call, whichever is larger."""
        if self.batch_instruction_bytes:
            return max(
                self.instruction_bytes, self.batch_instruction_bytes * self.calls
            )
        return self.instruction_bytes * self.calls


@dataclass(frozen=True)
class PromptBounds:
    """Each LLM node of one graph, by node name, as :class:`NodePrompt`."""

    nodes: Mapping[str, NodePrompt]

    def batches_extract(self) -> bool:
        """Whether ``extract`` makes several calls on this graph's transport:
        whether a node holds a batch instruction, which only ``extract`` on
        the ``full`` transport holds (:func:`~katra.graph.batch_instructions`)."""
        return any(node.batch_instruction_bytes for node in self.nodes.values())

    def with_calls(self, name: str, calls: int) -> PromptBounds:
        """These bounds, with ``calls`` as the most calls of the node ``name``:
        the calls of one job, where the graph's bound is the widest job's."""
        node = self.nodes.get(name)
        if node is None:
            return self
        return PromptBounds({**self.nodes, name: replace(node, calls=calls)})

    def calls_of(self, name: str) -> int:
        """The most calls of the node ``name``: those that
        :func:`~katra.graph.batched_nodes` gives the graph's transport, or one
        for a node that the graph holds in no batch, or does not hold."""
        node = self.nodes.get(name)
        return 1 if node is None else node.calls

    def instruction_bytes(self) -> int:
        """The instruction bytes of every call of every LLM node of the graph."""
        return sum(node.all_bytes() for node in self.nodes.values())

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
            node.input_limit - tokens_of(fixed + node.prompt_bytes())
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
    ) -> None:
        """Raise :class:`InputTooLarge` where a diagram's reading is over its
        bound, or where ``input_bytes`` of rendered sources and a node's
        instruction are over the node's input limit.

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
            total = input_bytes + node.prompt_bytes()
            if tokens_of(total) > node.input_limit:
                raise InputTooLarge(
                    f"The analysis is too large for the model of the"
                    f" {node.binding!r} setting: one of its prompts holds"
                    f" {total:,} bytes, which count as {tokens_of(total):,}"
                    f" tokens, and the model reads at most"
                    f" {node.input_limit:,} tokens. Submit less text."
                )


class DiagramNodeUnnamed(InputRefused):
    """A diagram node whose label gives no name with an ASCII letter or digit,
    so no element can take the name that the gate requires of it."""


class DiagramElementLimit(InputTooLarge):
    """Diagrams that need more elements than a System Model holds."""


class SectionLimit(InputTooLarge):
    """A job whose text gives more sections than
    :data:`~katra.sections.MAX_EXTRACT_SECTIONS` (ADR 0174)."""


def assert_calls_of(plan: Mapping[str, Any] | None) -> int:
    """The most calls of ``assert`` for the job of ``plan``
    (:func:`~katra.sections.reserved_assert_calls`)."""
    if plan is None:
        return 1
    return reserved_assert_calls(len(plan["texts"]), bool(plan["drawn"]))


def check_text_bytes(sources: Sequence[Source]) -> None:
    """The cheap half of check 7, before the split: raise
    :class:`SectionLimit` where the text of the job holds more than
    :data:`~katra.sections.MAX_TEXT_BYTES`, which no :data:`MAX_EXTRACT_SECTIONS`
    sections hold."""
    held = text_bytes(sources)
    if held > MAX_TEXT_BYTES:
        raise SectionLimit(
            f"The text of the analysis holds {held:,} bytes, and this service reads"
            f" at most {MAX_TEXT_BYTES:,} in one analysis ({MAX_EXTRACT_SECTIONS:,}"
            f" sections of at most {SECTION_BYTES:,} bytes). Submit less text, or"
            " split the system."
        )


def check_sections(plan: Mapping[str, Any] | None) -> int:
    """Apply check 7 of this module to the plan of a job's ``extract`` calls
    (:func:`~katra.sections.plan_state`), and give the most calls of
    ``extract`` for the job: one for each batch of its diagrams, one for
    each section, one join for a job with text, and the re-asks of the
    sections (:func:`~katra.sections.reserved_calls`). The join and the
    re-asks are skipped where they are not needed, so the count is an upper
    bound. A job
    of one call (``plan`` is ``None``) gives one."""
    if plan is None:
        return 1
    sections = len(plan["texts"])
    if sections > MAX_EXTRACT_SECTIONS:
        raise SectionLimit(
            f"The text of the analysis gives {sections:,} sections of at"
            f" most {SECTION_BYTES:,} bytes, and this service reads at most"
            f" {MAX_EXTRACT_SECTIONS:,} in one analysis. Submit less text, or"
            " split the system."
        )
    return reserved_calls(plan["diagram_batches"], sections)


class DiagramPartLimit(InputTooLarge):
    """A job whose sources are diagrams and that gives more parts than
    :data:`~katra.diagram_model.MAX_DIAGRAM_PARTS`."""


def check_diagram_size(
    sources: Sequence[Source],
    readings: Mapping[str, DiagramReading],
    input_bytes: int,
    bounds: PromptBounds,
    plan: Mapping[str, Any] | None,
) -> int:
    """Apply checks 3 to 6 of this module to the diagrams of a job, and give
    the bytes of the rows that its batch calls send, or 0 for a job that
    makes no batch call.

    ``plan`` is the plan of the job's ``extract`` calls
    (:func:`~katra.sections.plan_state`), which names the diagrams that code
    models. ``input_bytes`` is the size of the rendered sources. Each batch call sends
    them, its node's batch instruction and the rows of its batch, so the
    reservation counts the rows of each batch once, beside the instructions.
    """
    for label, reading in readings.items():
        if isinstance(reading, DiagramStructure):
            _check_node_names(label, reading)
    structures = [r for r in readings.values() if isinstance(r, DiagramStructure)]
    fewest = fewest_elements(structures)
    if fewest > MAX_ELEMENTS:
        raise DiagramElementLimit(
            f"The diagrams draw nodes and edges that need at least {fewest:,}"
            f" elements, and a System Model holds at most {MAX_ELEMENTS:,}."
            " Split the system."
        )
    if plan is None or not plan["drawn"]:
        return 0
    drawn = {
        label: reading
        for label in plan["drawn"]
        if isinstance(reading := readings[label], DiagramStructure)
    }
    parts = drawn_parts(drawn)
    if len(parts) > MAX_DIAGRAM_PARTS:
        raise DiagramPartLimit(
            f"The diagrams give {len(parts):,} nodes, groups and edges, and this"
            f" service reads at most {MAX_DIAGRAM_PARTS:,} of them in one"
            " analysis. Split the system."
        )
    rows = [len(text.encode()) for text in batch_rows(parts)]
    for node in bounds.nodes.values():
        if node.input_limit is None or not node.batch_instruction_bytes:
            continue
        total = input_bytes + node.batch_instruction_bytes + max(rows)
        if tokens_of(total) > node.input_limit:
            raise InputTooLarge(
                f"The diagrams are too large for the model of the"
                f" {node.binding!r} setting: one batch prompt holds {total:,}"
                f" bytes, which count as {tokens_of(total):,} tokens, and the"
                f" model reads at most {node.input_limit:,} tokens. Split the"
                " system."
            )
    return sum(rows)


def _check_node_names(label: str, structure: DiagramStructure) -> None:
    """Raise :class:`DiagramNodeUnnamed` for the first node of the diagram
    ``label`` whose :func:`~katra.diagrams.node_names` each have no slug.

    The gate requires an element named by one of those names for each node,
    and an element name needs an ASCII letter or digit, so no model of the
    diagram can pass the gate, on any path.
    """
    for index, part in enumerate(structure.parts):
        if part.type != "node":
            continue
        names = node_names(structure.name(index))
        if all(slug_or_none(name) is None for name in names):
            raise DiagramNodeUnnamed(
                f"The node {part.id!r} of the diagram {label!r} has the label"
                f" {structure.name(index)!r}, which has no ASCII letter or digit."
                " Give the node a label that holds a name in ASCII letters or"
                " digits, such as an English name beside the label."
            )
