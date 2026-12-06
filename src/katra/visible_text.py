"""The rule that shows a character as its code point in a report.

A source and a model can put a character into report text that a renderer
draws as something other than what it is. A format character runs no code, but
a renderer applies it without a sign: a right-to-left override can reverse the
visible order of a quoted file name, and tag characters can carry a hidden
sentence. A selector, a filler or a joiner draws no sign of its own, and an
emoji draws a picture. A reviewer then reads a report that differs from its
data. Each output that a person reads writes each character of
:data:`SHOWN_AS_CODE_POINT` as its code point, for example ``<U+202E>`` or
``<U+1F512>``. The JSON export and the ``/v1`` answers are data, and keep each
character as it is.

:data:`SHOWN_AS_CODE_POINT` holds:

* each format character (general category ``Cf``) except the prepended
  concatenation marks, which a renderer draws as a visible sign that spans the
  characters after it;
* each variation selector: VARIATION SELECTOR-1 to -256 and the four
  Mongolian free variation selectors. A run of them after one visible
  character can carry hidden bytes, and U+FE0F asks for the emoji form;
* U+034F, the combining grapheme joiner;
* the four Hangul fillers, which a renderer draws as blank space;
* each emoji (:data:`~katra.emoji.EMOJI`).

:func:`visible` is the one reader of the rule. ``tests/test_visible_text.py``
checks the sets against ``unicodedata`` over every code point.
"""

from __future__ import annotations

from katra.emoji import EMOJI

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

#: Each variation selector: VARIATION SELECTOR-1 to -16 (U+FE00 to U+FE0F),
#: VARIATION SELECTOR-17 to -256 (U+E0100 to U+E01EF) and the four Mongolian
#: free variation selectors.
VARIATION_SELECTORS = frozenset(
    map(
        chr,
        [
            *range(0xFE00, 0xFE10),
            *range(0xE0100, 0xE01F0),
            *range(0x180B, 0x180E),
            0x180F,
        ],
    )
)

#: The combining grapheme joiner.
COMBINING_GRAPHEME_JOINER = "\u034f"

#: The Hangul fillers: the choseong, the jungseong, the compatibility and the
#: halfwidth filler.
HANGUL_FILLERS = frozenset("\u115f\u1160\u3164\uffa0")

#: Each character that a report output writes as its code point.
SHOWN_AS_CODE_POINT = (
    (
        frozenset(
            chr(code)
            for first, last in _FORMAT_RANGES
            for code in range(first, last + 1)
        )
        - PREPENDED_CONCATENATION_MARKS
    )
    | VARIATION_SELECTORS
    | {COMBINING_GRAPHEME_JOINER}
    | HANGUL_FILLERS
    | EMOJI
)

_CODE_POINTS = {ord(char): f"<U+{ord(char):04X}>" for char in SHOWN_AS_CODE_POINT}


def shown_as_code_point(char: str) -> bool:
    """Whether a report output writes ``char`` as its code point.

    The entry rules of a name (:func:`~katra.sources.plain_name`) and of
    model-written text (:func:`~katra.free_text.free_text_fault`) refuse each
    such character, so a name never reaches a report in a form that it shows.
    """
    return char in SHOWN_AS_CODE_POINT


def visible(text: str) -> str:
    """``text`` with each character of :data:`SHOWN_AS_CODE_POINT` written as
    its code point."""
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
