"""The character policy: which characters the app accepts, shows and removes.

A source and a model can put a character into text that a renderer draws as
something other than what it is. A format character runs no code, but a
renderer applies it without a sign: a right-to-left override can reverse the
visible order of a quoted file name, and tag characters can carry a hidden
sentence. A selector, a filler or a joiner draws no sign of its own, and an
emoji draws a picture. This module answers five questions about such text:

* **Is this valid Unicode text?** :func:`carries_surrogate` finds a surrogate
  code point, which a JSON escape can carry and which no UTF-8 text holds.
  Each entry refuses such a text before any code encodes it.

* **Is this a plain name?** :func:`plain_name` refuses a name that holds a
  line break, a control or format character, or a character of
  :data:`SHOWN_AS_CODE_POINT`. :func:`quotable` asks the same of a phrase
  that sits between double quotes, and refuses a double quote too.
* **Are the characters of model-written text acceptable?**
  :func:`free_text_character_fault` admits a letter, a mark, a digit, a
  punctuation mark, a symbol and the space separator, and refuses each
  character of :data:`SHOWN_AS_CODE_POINT`.
* **What is the visible form of a string?** :func:`visible` writes each
  character of :data:`SHOWN_AS_CODE_POINT` as its code point, for example
  ``<U+202E>`` or ``<U+1F512>``. Each output that a person reads uses it. The
  JSON export and the ``/v1`` answers are data, and keep each character as it
  is.
* **What is the string with each emoji removed?** :func:`without_emoji`
  removes each emoji from an uploaded source before the store keeps it.
  :func:`as_plain_name` takes out each character that :func:`plain_name`
  refuses, so a model's draft of a name reads as a plain name.

Each entry rule refuses each character that :func:`visible` shows as its code
point, so a name or a model-written text never reaches a report in a form that
it shows. ``tests/test_characters.py`` checks this over every code point.
:data:`REFUSED_CHARACTER_KINDS` names the refused kinds in a refusal sentence.

**The emoji set.** The app does not accept or show an emoji. :data:`EMOJI`
holds each character with the Unicode property ``Emoji``, each emoji modifier
and U+20E3, the keycap mark, but not a character of :data:`ALLOWED_EMOJI`.
The app needs the characters of that allow list: ``#``, ``*``, the ten
digits, U+00A9 (copyright), U+00AE (registered) and U+2122 (trade mark). An
emoji presentation sequence is an emoji too: a character with the property
``Emoji`` and U+FE0F, which asks for its emoji form, such as U+00A9 U+FE0F.
The properties come from ``emoji-data.txt`` beside this module: the file of
Unicode 15.1.0, unchanged, under the Unicode License v3 (``NOTICE``).
``tests/test_characters.py`` holds the file to its digest.

The set is the pinned file's set. An emoji that a later version of Unicode
adds, such as U+1FAE9, is not in it, so :func:`without_emoji` keeps it.
The free-text rule refuses it only as an unassigned character (``Cn``),
where the Unicode data of the runtime does not assign it.

**The characters shown as code points.** :data:`SHOWN_AS_CODE_POINT` holds:

* each format character (general category ``Cf``) except the prepended
  concatenation marks, which a renderer draws as a visible sign that spans the
  characters after it;
* each variation selector: VARIATION SELECTOR-1 to -256 and the four
  Mongolian free variation selectors. A run of them after one visible
  character can carry hidden bytes, and U+FE0F asks for the emoji form;
* U+034F, the combining grapheme joiner;
* the four Hangul fillers, which a renderer draws as blank space;
* the two Khmer inherent vowels, U+17B4 and U+17B5, which draw nothing;
* each emoji (:data:`EMOJI`).

:func:`visible` is the one reader of the visible form.
``tests/test_characters.py`` checks the sets against ``unicodedata`` over
every code point.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, get_args

from katra.grounding import normalize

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

#: Each character that the app does not accept or show. The pinned
#: ``emoji-data.txt`` states them at import, and :data:`ALLOWED_EMOJI` holds
#: the characters that the set leaves out.
EMOJI: frozenset[str] = (
    (_PROPERTIES["Emoji"] - ALLOWED_EMOJI) | EMOJI_MODIFIERS | {KEYCAP}
)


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

#: The Khmer inherent vowels AQ and AA, two marks that draw nothing.
KHMER_INHERENT_VOWELS = frozenset("\u17b4\u17b5")

#: Each character that a report output writes as its code point.
SHOWN_AS_CODE_POINT: frozenset[str] = (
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
    | KHMER_INHERENT_VOWELS
    | EMOJI
)

_CODE_POINTS = {ord(char): f"<U+{ord(char):04X}>" for char in SHOWN_AS_CODE_POINT}


def shown_as_code_point(char: str) -> bool:
    """Whether a report output writes ``char`` as its code point.

    The entry rules of a name (:func:`plain_name`), of model-written text
    (:func:`free_text_character_fault`) and of the Brand display name
    (:func:`katra.brand.name_refusal`) refuse each such character, so a name
    never reaches a report in a form that it shows.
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


# The general categories that a name refuses. ``Cc`` is the C0 and C1 control
# characters; ``Cf`` the invisible formatting ones — the bidi overrides and
# isolates, the zero-width space and joiners, the soft hyphen, the BOM.
#
# Both render as something other than what they are, and a name is rendered as
# chrome beside a quote the report attributes to the caller. An administrator of
# the web app reads the jobs of other accounts, and an integrator renders a
# *third party's* submission. For each of them, a name that reorders the text
# around it is UI spoofing — which the viewer's ``textContent`` rule does not
# reach, because nothing here is executing.
#
# Categories rather than an enumerated list of code points: a list is a thing
# that rots as Unicode grows, and the property is what actually matters. The
# one set outside the categories is :data:`SHOWN_AS_CODE_POINT`, which
# :func:`refused_in_a_name` reads.
FORMATTING_CATEGORIES: frozenset[str] = frozenset({"Cc", "Cf"})

#: The kinds of character that each entry rule refuses, as a refusal sentence
#: names them: "with no control, formatting, invisible or emoji character".
REFUSED_CHARACTER_KINDS = "control, formatting, invisible or emoji"

#: Why a rule refuses a text that :func:`carries_surrogate` finds. It names
#: the code points, never the text.
NOT_UNICODE = (
    "holds a surrogate code point (U+D800 to U+DFFF), so it is not valid Unicode"
)


def carries_surrogate(value: str) -> bool:
    """Whether ``value`` holds a surrogate code point, so that it is not
    valid Unicode text and ``value.encode()`` raises.

    **The one rule of valid Unicode text.** Each entry that takes caller text
    asks it before any code encodes the text, and refuses the text; no entry
    replaces the code point. ``tests/test_unicode_text.py`` holds the rule
    against ``str.encode`` over every code point.

    The surrogates, U+D800 to U+DFFF, are the code points that a ``str`` can
    hold and that no UTF-8 text holds. A JSON escape such as ``"\\ud800"``
    decodes to one. Each other code point encodes.
    """
    return not value.isascii() and re.search("[\ud800-\udfff]", value) is not None


def carries_line_break(value: str) -> bool:
    """Whether ``value`` spans lines, by any terminator ``str`` splits on.

    **Asked of the producer rather than of a list.** ``str.splitlines`` splits
    on ten characters — the newline and carriage return, the vertical tab and
    form feed, the three information separators, U+0085, and the two Unicode
    line separators a caller can paste without seeing.

    Comparing the split against the value itself answers for whatever
    ``splitlines`` does, and catches a *trailing* break too — ``"a\n"`` splits
    to one line and is still two. A tab is not a terminator and is not refused
    here; a value that must also carry no control character asks
    :func:`plain_name`, which puts both questions together.
    """
    return bool(value) and value.splitlines() != [value]


def refused_in_a_name(char: str) -> bool:
    """Whether a name refuses ``char``: a control or format character, a
    surrogate code point (:func:`carries_surrogate`), or a character that a
    report shows as its code point (:func:`shown_as_code_point`), such as an
    emoji."""
    return (
        unicodedata.category(char) in FORMATTING_CATEGORIES
        or carries_surrogate(char)
        or shown_as_code_point(char)
    )


def _carries_a_refused_character(value: str) -> bool:
    """Whether ``value`` holds a character that :func:`refused_in_a_name`
    refuses."""
    return any(map(refused_in_a_name, value))


def plain_name(value: str) -> str:
    """A caller-supplied name with nothing a renderer reads as structure.

    A value carried into a report somebody reads must not hold a line break or a
    bidirectional override: either changes what they see without changing what
    they are told they are seeing. It must not hold a character that a report
    shows as its code point either (:func:`refused_in_a_name`), or a surrogate
    code point (:func:`carries_surrogate`).

    Call this at each entry point that takes from a caller a name that a person
    will see. The Brand display name has a narrower rule of its own,
    :func:`katra.brand.name_refusal`.
    """
    if carries_surrogate(value):
        raise ValueError(NOT_UNICODE)
    if carries_line_break(value):
        raise ValueError("carries a line break")
    if _carries_a_refused_character(value):
        raise ValueError(f"carries a {REFUSED_CHARACTER_KINDS} character")
    return value


def as_plain_name(text: str) -> str:
    """``text`` with each character that :func:`plain_name` refuses taken out.

    **The one reader of the removal.** Each line break and each tab becomes a
    space, so two words stay two words. Each other character that
    :func:`refused_in_a_name` refuses goes. The rest of ``text`` stays as it
    is, a run of spaces among it. A caller that removes emoji first, with
    :func:`without_emoji`, takes each emoji sequence whole.
    """
    return "".join(
        char
        for char in " ".join(text.splitlines()).replace("\t", " ")
        if not refused_in_a_name(char)
    )


def quotable(value: str) -> bool:
    """Whether ``value`` can sit between double quotes in one line.

    **The one rule of a quoted phrase.** A line of the answers Source quotes
    a question, and a lane quotes that line with the submitter's authority. A
    phrase that holds a line break, a control, formatting, invisible or emoji
    character, or a character that the grounding ladder reads as a double
    quote could close its quote and add a sentence that nobody wrote.
    """
    return (
        '"' not in normalize(value)
        and not carries_line_break(value)
        and not _carries_a_refused_character(value)
    )


#: The major Unicode general categories of a character that the free-text rule
#: admits: a letter, a mark, a digit, a punctuation mark and a symbol. The one
#: other category it admits is :data:`SPACE_CATEGORY`.
MajorCategory = Literal["L", "M", "N", "P", "S"]
ALLOWED_MAJOR_CATEGORIES: frozenset[MajorCategory] = frozenset(get_args(MajorCategory))
#: The space separator, which holds the space and the no-break spaces.
SPACE_CATEGORY = "Zs"


def free_text_character_fault(text: str) -> str | None:
    """Why the character part of the free-text rule refuses ``text``, or
    ``None`` where it admits each character.

    Each character must be a letter, a mark, a digit, a punctuation mark, a
    symbol or the space separator, by Unicode general category. So the rule
    refuses each control and formatting character: a line break, a bidi
    override or isolate, a zero-width character, and a private-use or
    unassigned code point. It also refuses each character of
    :data:`SHOWN_AS_CODE_POINT`: a variation selector, a Hangul filler, a
    Khmer inherent vowel and an emoji among them.

    The reason names the character by its code point, and never repeats the
    text. An emoji can be a symbol, a punctuation mark or a letter by its
    category, so its reason says that the service treats it as an emoji.
    """
    for char in dict.fromkeys(text):  # Each distinct character, in text order.
        category = unicodedata.category(char)
        allowed = category[0] in ALLOWED_MAJOR_CATEGORIES or category == SPACE_CATEGORY
        if char in EMOJI:
            return (
                f"holds the character U+{ord(char):04X}, which the service"
                " treats as an emoji; write it in words, or use a plain sign"
                " such as \u2192 (U+2192)"
            )
        if not allowed or shown_as_code_point(char):
            return (
                f"holds the character U+{ord(char):04X} (category {category});"
                " write letters, digits, punctuation, symbols and spaces only,"
                " with no emoji, on one line"
            )
    return None
