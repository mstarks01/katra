"""The parts of a Mermaid flowchart that the model diagram and the reading
diagram share: the shape convention, the quoted labels and the head of a
flowchart.

:mod:`katra.mermaid` draws a System Model with them, and
:mod:`katra.readings` draws a Reading. The module reads no record.
:func:`~katra.readings.shaped_node` gives the shape of each element type,
because :mod:`katra.readings` holds the element types.

**Every name is submitted text.** A name reaches Mermaid only inside a quoted
label, and each character that Mermaid or HTML reads as syntax is written as a
Mermaid entity code. A node takes an ID from its position (``n0``, ``z0``),
never from its element ID or its name, so nothing submitted is ever a Mermaid
identifier or keyword.
"""

from __future__ import annotations

from katra.characters import visible

__all__ = [
    "SHAPE_CONVENTION",
    "UNKNOWN_DETAIL",
    "flowchart_head",
    "mermaid_label",
    "with_detail",
]

#: The characters a label writes as an entity code: the quote that closes the
#: label, the start of an entity code, the edge label delimiter, the backtick
#: that opens a Markdown string, the percent sign that opens a directive, and
#: the characters HTML reads.
_ENCODED = frozenset('"#%&<>`|')

#: The comment that states which shape names which element type.
SHAPE_CONVENTION = (
    "%% Shapes: id[name] is an external entity, id(name) a process,"
    " id[(name)] a data store."
)

#: The detail value that :func:`with_detail` leaves out, in addition to the
#: empty string: the ``unknown`` sentinel of :data:`katra.system_model.UNKNOWN`.
#: The module cannot import that sentinel, because :mod:`katra.system_model`
#: imports a module that imports :mod:`katra.readings`.
UNKNOWN_DETAIL = "unknown"


def mermaid_label(text: str) -> str:
    """``text`` in its visible form (:func:`~katra.characters.visible`), as a
    quoted Mermaid label on one line."""
    flat = " ".join(visible(text).split())
    return '"{}"'.format(
        "".join(f"#{ord(char)};" if char in _ENCODED else char for char in flat)
    )


def with_detail(text: str, detail: str) -> str:
    """``text`` with ``detail`` in brackets, where a value is stated."""
    if detail in ("", UNKNOWN_DETAIL):
        return text
    return f"{text} ({detail})"


def flowchart_head(
    shape_line: str, zones: list[tuple[int, str, list[str]]], loose: list[str]
) -> list[str]:
    """The head of a flowchart: the shape line, a subgraph for each zone that
    holds a node, by its position, its name and its nodes, then each node
    outside every zone."""
    lines = ["flowchart LR", f"    {shape_line}"]
    for at, name, members in zones:
        if not members:
            continue
        lines.append(f"    subgraph z{at}[{mermaid_label(f'Trust zone: {name}')}]")
        lines.extend(f"        {member}" for member in members)
        lines.append("    end")
    lines.extend(f"    {each}" for each in loose)
    return lines
