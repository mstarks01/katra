"""The emoji set, and the removal of each emoji from an uploaded source.

The app does not accept or show an emoji. :data:`EMOJI` holds each
character with the Unicode property ``Emoji``, each emoji modifier and
U+20E3, the keycap mark, but not a character of :data:`ALLOWED_EMOJI`. The
app needs the characters of that allow list: ``#``, ``*``, the ten digits,
U+00A9 (copyright), U+00AE (registered) and U+2122 (trade mark). An emoji
presentation sequence is an emoji too: a character with the property
``Emoji`` and U+FE0F, which asks for its emoji form, such as U+00A9 U+FE0F.
The properties come from ``emoji-data.txt`` beside this module: the file of
Unicode 15.1.0, unchanged, under the Unicode License v3 (``NOTICE``).
``tests/test_emoji.py`` holds the file to its digest.

The set is the pinned file's set. An emoji that a later version of Unicode
adds, such as U+1FAE9, is not in it, so :func:`without_emoji` keeps it.
The free-text rule refuses it only as an unassigned character (``Cn``),
where the Unicode data of the runtime does not assign it.

Three rules read the set:

* each output that a person reads shows each emoji and each U+FE0F as its
  code point (:func:`~katra.visible_text.visible`);
* the entry rules of a name (:func:`~katra.sources.plain_name`) and of
  model-written text (:func:`~katra.free_text.free_text_fault`) refuse each
  emoji and each U+FE0F, so they refuse each presentation sequence;
* an upload removes each emoji before the store keeps the source
  (:func:`without_emoji`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, get_args

#: The pinned file of the emoji properties.
EMOJI_DATA = Path(__file__).with_name("emoji-data.txt")

#: A data line of the file: a code point or a range, and a property name.
_DATA_LINE = re.compile(r"([0-9A-F]{4,6})(?:\.\.([0-9A-F]{4,6}))?\s*;\s*(\w+)")


def _properties() -> dict[str, frozenset[str]]:
    """The characters of each property that the pinned file lists."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    for line in EMOJI_DATA.read_text(encoding="utf-8").splitlines():
        if match := _DATA_LINE.match(line):
            first, last, name = match.groups()
            codes = range(int(first, 16), int(last or first, 16) + 1)
            found[name].update(map(chr, codes))
    return {name: frozenset(chars) for name, chars in found.items()}


_PROPERTIES = _properties()

#: The five skin-tone modifiers, U+1F3FB to U+1F3FF.
EMOJI_MODIFIERS = _PROPERTIES["Emoji_Modifier"]

#: The keycap mark, which makes a digit, ``#`` or ``*`` a keycap emoji.
KEYCAP = "\u20e3"

#: The emoji presentation selector, VARIATION SELECTOR-16.
_EMOJI_SELECTOR = "\ufe0f"

#: A character with the property ``Emoji`` that the app accepts and shows.
AllowedEmoji = Literal[
    "#",
    "*",
    "0",
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "\u00a9",
    "\u00ae",
    "\u2122",
]
ALLOWED_EMOJI: frozenset[AllowedEmoji] = frozenset(get_args(AllowedEmoji))

#: Each character that the app does not accept or show.
EMOJI = (_PROPERTIES["Emoji"] - ALLOWED_EMOJI) | EMOJI_MODIFIERS | {KEYCAP}


def _char_class(chars: Iterable[str]) -> str:
    """A regular-expression class of ``chars``, as ranges of code points."""
    codes = sorted(map(ord, chars))
    ranges: list[list[int]] = []
    for code in codes:
        if ranges and ranges[-1][1] == code - 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return (
        "[" + "".join(f"\\U{first:08X}-\\U{last:08X}" for first, last in ranges) + "]"
    )


#: A character that an emoji sequence joins: each non-ASCII character with
#: the property ``Emoji``, and each character of :data:`EMOJI`.
_PART = _char_class(
    {char for char in _PROPERTIES["Emoji"] if not char.isascii()} | EMOJI
)
#: The marks that go with a part: the two presentation selectors, the
#: modifiers, the keycap mark and the tag characters of a flag.
_TRAIL = _char_class(
    {"\ufe0e", "\ufe0f", KEYCAP, *EMOJI_MODIFIERS, *map(chr, range(0xE0020, 0xE0080))}
)

#: A flag: a pair of regional indicator symbols.
_FLAG = _char_class(map(chr, range(0x1F1E6, 0x1F200))) * 2

#: An ASCII character with the property ``Emoji`` (a digit, ``#`` or ``*``).
#: It is a part only before U+FE0F or the keycap mark, so plain text with
#: digits makes no run.
_ASCII_PART = (
    _char_class(char for char in _PROPERTIES["Emoji"] if char.isascii())
    + rf"(?=[{_EMOJI_SELECTOR}{KEYCAP}])"
)

#: One part of a run with its marks. A flag is one part.
_UNIT = rf"(?:{_FLAG}|{_PART}|{_ASCII_PART}){_TRAIL}*"

#: A run of parts and their marks, joined by U+200D. The run starts with at
#: most one selector, so one search costs one pass over the text.
_EMOJI_SEQUENCE = re.compile(rf"[\ufe0e\ufe0f]?{_UNIT}(?:\u200d(?:{_UNIT})?)*")

#: An emoji presentation sequence: a character with the property ``Emoji``
#: and U+FE0F.
_PRESENTATION = re.compile(_char_class(_PROPERTIES["Emoji"]) + _EMOJI_SELECTOR)


def without_emoji(text: str) -> tuple[str, int]:
    """``text`` with each emoji removed, and the count of emoji removed.

    **The one reader of the removal.** An emoji goes with the selectors, the
    modifiers, the joiners and the parts of its sequence, and one run counts
    as one emoji. A run that holds no character of :data:`EMOJI` and no
    presentation sequence stays, so a character of :data:`ALLOWED_EMOJI`
    with no U+FE0F, such as ©, stays. The pass is linear in the text; a route
    runs it off the event loop.
    """
    removed = 0

    def drop(match: re.Match[str]) -> str:
        nonlocal removed
        sequence = match.group()
        if EMOJI.isdisjoint(sequence) and not _PRESENTATION.search(sequence):
            return sequence
        removed += 1
        return ""

    return _EMOJI_SEQUENCE.sub(drop, text), removed
