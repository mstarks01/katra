"""The set of characters that a report shows as their code points, checked
against ``unicodedata`` over every code point, and the visible form of each."""

from __future__ import annotations

import sys
import unicodedata

from katra.emoji import EMOJI
from katra.sources import plain_name, quotable
from katra.visible_text import (
    COMBINING_GRAPHEME_JOINER,
    HANGUL_FILLERS,
    PREPENDED_CONCATENATION_MARKS,
    SHOWN_AS_CODE_POINT,
    VARIATION_SELECTORS,
    visible,
    visible_values,
)

_UNICODE_VERSION = tuple(map(int, unicodedata.unidata_version.split(".")))
_RLO = "\u202e"
_ZWSP = "\u200b"
_EVERY_CHAR = [chr(code) for code in range(sys.maxunicode + 1)]


def _in_category(category: str) -> set[str]:
    return {char for char in _EVERY_CHAR if unicodedata.category(char) == category}


def _named(test) -> set[str]:
    return {char for char in _EVERY_CHAR if test(unicodedata.name(char, ""))}


def test_the_set_is_each_format_character_but_the_prepended_marks():
    """A missing or an extra code point fails. Unicode 15.0.0 and 15.1.0 hold
    the same ``Cf`` code points. An older version of the Unicode data does not
    assign some of them yet (``Cn``), so only there an extra code point can be
    unassigned."""
    shown_formats = _in_category("Cf") - PREPENDED_CONCATENATION_MARKS
    formats_in_set = (
        SHOWN_AS_CODE_POINT
        - VARIATION_SELECTORS
        - {COMBINING_GRAPHEME_JOINER}
        - HANGUL_FILLERS
        - EMOJI
    )
    if _UNICODE_VERSION >= (15, 0, 0):
        assert formats_in_set == shown_formats
    else:
        assert shown_formats <= formats_in_set
        extra = formats_in_set - shown_formats
        assert {unicodedata.category(char) for char in extra} <= {"Cn"}


def test_the_prepended_marks_are_the_property_list_of_unicode_15_1():
    """``unicodedata`` has no lookup for the property, so the expected list
    comes from the file PropList.txt of Unicode 15.1.0."""
    assert PREPENDED_CONCATENATION_MARKS == {
        *map(chr, range(0x0600, 0x0606)),
        "\u06dd",
        "\u070f",
        "\u0890",
        "\u0891",
        "\u08e2",
        "\U000110bd",
        "\U000110cd",
    }
    assert {unicodedata.category(char) for char in PREPENDED_CONCATENATION_MARKS} == {
        "Cf"
    }


def test_the_variation_selectors_are_each_selector_by_name():
    """VARIATION SELECTOR-1 to -256 and the four Mongolian free variation
    selectors, U+FE0E and U+FE0F among them."""
    assert VARIATION_SELECTORS == _named(
        lambda name: name.startswith(
            ("VARIATION SELECTOR-", "MONGOLIAN FREE VARIATION SELECTOR ")
        )
    )
    assert len(VARIATION_SELECTORS) == 256 + 4
    assert {"\ufe0e", "\ufe0f", "\u180f"} <= VARIATION_SELECTORS


def test_the_joiner_and_the_fillers_are_named_by_unicode():
    assert {COMBINING_GRAPHEME_JOINER} == _named(
        lambda name: name == "COMBINING GRAPHEME JOINER"
    )
    assert HANGUL_FILLERS == _named(
        lambda name: name.startswith("HANGUL") and name.endswith("FILLER")
    ) | _named(lambda name: name == "HALFWIDTH HANGUL FILLER")
    assert HANGUL_FILLERS == {"\u115f", "\u1160", "\u3164", "\uffa0"}


def test_the_set_holds_each_part_and_no_other_character():
    """Before Unicode 15.0.0 some format characters are unassigned, so there
    the set only has to hold each part."""
    parts = VARIATION_SELECTORS | {COMBINING_GRAPHEME_JOINER} | HANGUL_FILLERS | EMOJI
    formats = _in_category("Cf") - PREPENDED_CONCATENATION_MARKS
    if _UNICODE_VERSION >= (15, 0, 0):
        assert SHOWN_AS_CODE_POINT == formats | parts
    else:
        assert formats | parts <= SHOWN_AS_CODE_POINT


def test_each_character_of_the_set_shows_as_its_code_point():
    chars = sorted(SHOWN_AS_CODE_POINT)
    assert (
        visible("a" + "b".join(chars) + "c")
        == "a" + "b".join(f"<U+{ord(char):04X}>" for char in chars) + "c"
    )


def test_an_emoji_and_its_selector_show_as_code_points():
    assert visible("Locked \U0001f512, \u2764\ufe0f \u2194 \u00a9\ufe0f") == (
        "Locked <U+1F512>, <U+2764><U+FE0F> <U+2194> \u00a9<U+FE0F>"
    )


def test_other_text_stays_as_it_is():
    """A prepended mark and a sign with no property ``Emoji`` stay: a check
    mark, a cross and an arrow. Each character of the allow list stays."""
    text = (
        "Ünïcode, \u2713 \u2715 \u2192 \u00a9 \u00ae \u2122 #*1,"
        " \u0600\u0661 tabs\tand\nlines, U+202E as words"
    )
    assert visible(text) == text


def test_the_walk_shows_each_key_and_each_string_of_a_json_value():
    value = {f"k{_RLO}": [f"a{_ZWSP}", 1, None, True, {"b": f"c{_RLO}"}]}
    assert visible_values(value) == {
        "k<U+202E>": ["a<U+200B>", 1, None, True, {"b": "c<U+202E>"}]
    }


def test_a_name_refuses_each_character_that_a_report_shows():
    """The entry rule of a name refuses each character of the set, so a report
    never shows the code point of a name that a person or a model gave."""
    accepted = []
    for char in sorted(SHOWN_AS_CODE_POINT):
        try:
            plain_name(f"a{char}b")
        except ValueError:
            continue
        accepted.append(f"U+{ord(char):04X}")

    assert accepted == []
    assert not any(quotable(f"a{char}b") for char in SHOWN_AS_CODE_POINT)
