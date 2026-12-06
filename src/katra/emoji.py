"""The emoji set, and the removal of each emoji from an uploaded source.

The app does not accept or show an emoji. :data:`EMOJI` holds each character
with the Unicode property ``Emoji_Presentation``, each emoji modifier and
U+20E3, the keycap mark. The properties come from ``emoji-data.txt`` beside
this module: the file of Unicode 15.1.0, unchanged, under the Unicode License
v3 (``NOTICE``). ``tests/test_emoji.py`` holds the file to its digest.

Three rules read the set:

* each output that a person reads shows each emoji as its code point
  (:func:`~katra.visible_text.visible`);
* the entry rules of a name (:func:`~katra.sources.plain_name`) and of
  model-written text (:func:`~katra.free_text.free_text_fault`) refuse each
  emoji;
* an upload removes each emoji before the store keeps the source
  (:func:`without_emoji`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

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

#: Each character that the app does not accept or show.
EMOJI = _PROPERTIES["Emoji_Presentation"] | EMOJI_MODIFIERS | {KEYCAP}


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

#: A run of parts and their marks, joined by U+200D. A flag is one part. The
#: run starts with at most one selector, so one search costs one pass over
#: the text.
_EMOJI_SEQUENCE = re.compile(
    rf"[\ufe0e\ufe0f]?(?:{_FLAG}|{_PART}){_TRAIL}*"
    rf"(?:\u200d(?:(?:{_FLAG}|{_PART}){_TRAIL}*)?)*"
)


def without_emoji(text: str) -> tuple[str, int]:
    """``text`` with each emoji removed, and the count of emoji removed.

    **The one reader of the removal.** An emoji goes with the selectors, the
    modifiers, the joiners and the parts of its sequence. A run that holds no
    character of :data:`EMOJI` stays, so a text-style sign such as © stays.
    The pass is linear in the text; a route runs it off the event loop.
    """
    removed = 0

    def drop(match: re.Match[str]) -> str:
        nonlocal removed
        sequence = match.group()
        if EMOJI.isdisjoint(sequence):
            return sequence
        removed += 1
        return ""

    return _EMOJI_SEQUENCE.sub(drop, text), removed
