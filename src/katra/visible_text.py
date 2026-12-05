"""The rule that shows an invisible direction or join character in a report.

A source and a model can put a bidirectional control or a zero-width
character into report text. Such a character runs no code, but a renderer
applies it without showing it: a right-to-left override can reverse the
visible order of a quoted file name, so a reviewer reads a report that differs
from its data. Each output that a person reads writes each such character as
its code point, for example ``<U+202E>``. The JSON export and the ``/v1``
answers are data, and keep each character as it is.

:func:`visible` is the one reader of the rule. ``tests/test_visible_text.py``
checks the two sets against the Unicode properties.
"""

from __future__ import annotations

#: The bidirectional controls: the explicit embeddings, overrides and isolates
#: (U+202A to U+202E, U+2066 to U+2069) and the three implicit direction marks.
BIDI_CONTROLS = frozenset(
    map(chr, [*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C])
)

#: The zero-width characters: the zero-width space, non-joiner and joiner, the
#: word joiner and the zero-width no-break space.
ZERO_WIDTH = frozenset(map(chr, [0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF]))

_CODE_POINTS = {
    ord(char): f"<U+{ord(char):04X}>" for char in BIDI_CONTROLS | ZERO_WIDTH
}


def visible(text: str) -> str:
    """``text`` with each bidirectional control and zero-width character
    written as its code point."""
    return text.translate(_CODE_POINTS)


def visible_values(value: object) -> object:
    """The JSON value ``value`` with :func:`visible` applied to each key and
    each string."""
    match value:
        case str():
            return visible(value)
        case dict():
            return {
                visible_values(key): visible_values(item) for key, item in value.items()
            }
        case list() | tuple():
            return [visible_values(item) for item in value]
    return value
