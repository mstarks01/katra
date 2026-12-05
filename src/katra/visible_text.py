"""The rule that shows an invisible character in a report.

A source and a model can put a format character into report text. Such a
character runs no code, but a renderer applies it without a sign: a
right-to-left override can reverse the visible order of a quoted file name,
and tag characters can carry a hidden sentence. A reviewer then reads a report
that differs from its data. Each output that a person reads writes each
character of :data:`INVISIBLE` as its code point, for example ``<U+202E>``.
The JSON export and the ``/v1`` answers are data, and keep each character as
it is.

:data:`INVISIBLE` holds each format character (general category ``Cf``) except
the prepended concatenation marks, which a renderer draws as a visible sign
that spans the characters after it. It also holds the ideographic variation selectors
U+E0100 to U+E01EF (category ``Mn``): text outside a CJK ideograph sequence
does not use them, and their 240 values let a run of them after one visible
character carry hidden bytes. The variation selectors U+FE00 to U+FE0F stay as
they are: U+FE0E and U+FE0F select the text or the emoji form of a character
in normal text, and U+FE00 to U+FE0D select standard forms of math symbols and
other characters.

:func:`visible` is the one reader of the rule. ``tests/test_visible_text.py``
checks the sets against ``unicodedata`` over every code point.
"""

from __future__ import annotations

#: The first and the last code point of each range of format characters
#: (category ``Cf``) in Unicode 15.1.0, from the file UnicodeData.txt of the
#: Unicode Character Database.
_FORMAT_RANGES = (
    (0x00AD, 0x00AD),
    (0x0600, 0x0605),
    (0x061C, 0x061C),
    (0x06DD, 0x06DD),
    (0x070F, 0x070F),
    (0x0890, 0x0891),
    (0x08E2, 0x08E2),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x206F),
    (0xFEFF, 0xFEFF),
    (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD),
    (0x110CD, 0x110CD),
    (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001),
    (0xE0020, 0xE007F),
)

#: The code points with the property Prepended_Concatenation_Mark in Unicode
#: 15.1.0, from the file PropList.txt of the Unicode Character Database.
PREPENDED_CONCATENATION_MARKS = frozenset(
    map(
        chr,
        [
            *range(0x0600, 0x0606),
            0x06DD,
            0x070F,
            0x0890,
            0x0891,
            0x08E2,
            0x110BD,
            0x110CD,
        ],
    )
)

#: The ideographic variation selectors, VARIATION SELECTOR-17 to -256.
IDEOGRAPHIC_VARIATION_SELECTORS = frozenset(map(chr, range(0xE0100, 0xE01F0)))

#: Each character that a report output writes as its code point.
INVISIBLE = (
    frozenset(
        chr(code) for first, last in _FORMAT_RANGES for code in range(first, last + 1)
    )
    - PREPENDED_CONCATENATION_MARKS
) | IDEOGRAPHIC_VARIATION_SELECTORS

_CODE_POINTS = {ord(char): f"<U+{ord(char):04X}>" for char in INVISIBLE}


def invisible(char: str) -> bool:
    """Whether a report output writes ``char`` as its code point.

    The entry rules of a name (:func:`~katra.sources.plain_name`) and of
    model-written text (:func:`~katra.free_text.free_text_fault`) refuse each
    such character, so a name never reaches a report in a form that it shows.
    """
    return char in INVISIBLE


def visible(text: str) -> str:
    """``text`` with each character of :data:`INVISIBLE` written as its code
    point."""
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
