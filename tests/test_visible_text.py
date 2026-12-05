"""The set of invisible characters, checked against ``unicodedata`` over every
code point, and the visible form of each."""

from __future__ import annotations

import sys
import unicodedata

from katra.visible_text import (
    IDEOGRAPHIC_VARIATION_SELECTORS,
    INVISIBLE,
    PREPENDED_CONCATENATION_MARKS,
    visible,
    visible_values,
)

_RLO = "\u202e"
_ZWSP = "\u200b"


def _in_category(category: str) -> set[str]:
    return {
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if unicodedata.category(char) == category
    }


def test_the_set_is_each_format_character_but_the_prepended_marks():
    """A code point that the set lacks fails, and so does one that the
    Unicode data of this Python gives another category. A code point that
    this Python does not assign yet (``Cn``) can be in the set."""
    shown_formats = _in_category("Cf") - PREPENDED_CONCATENATION_MARKS
    assert shown_formats <= INVISIBLE
    extra = INVISIBLE - IDEOGRAPHIC_VARIATION_SELECTORS - shown_formats
    assert {unicodedata.category(char) for char in extra} <= {"Cn"}
    assert not INVISIBLE & PREPENDED_CONCATENATION_MARKS


def test_each_prepended_mark_is_a_format_character():
    assert {unicodedata.category(char) for char in PREPENDED_CONCATENATION_MARKS} == {
        "Cf"
    }


def test_the_ideographic_selectors_are_variation_selectors_17_to_256():
    assert IDEOGRAPHIC_VARIATION_SELECTORS == {
        char
        for char in _in_category("Mn")
        if unicodedata.name(char).startswith("VARIATION SELECTOR-")
        and int(unicodedata.name(char).removeprefix("VARIATION SELECTOR-")) > 16
    }
    assert IDEOGRAPHIC_VARIATION_SELECTORS <= INVISIBLE


def test_each_character_of_the_set_shows_as_its_code_point():
    chars = sorted(INVISIBLE)
    assert (
        visible("a" + "b".join(chars) + "c")
        == "a" + "b".join(f"<U+{ord(char):04X}>" for char in chars) + "c"
    )


def test_other_text_stays_as_it_is():
    """A prepended mark, an emoji with its presentation selector and a
    standard variation selector have a visible sign, so each stays."""
    text = (
        "Ünïcode, emoji 🙂 \u2764\ufe0f \u2764\ufe0e, \u2229\ufe00,"
        " \u0600\u0661 tabs\tand\nlines, U+202E as words"
    )
    assert visible(text) == text


def test_the_walk_shows_each_key_and_each_string_of_a_json_value():
    value = {f"k{_RLO}": [f"a{_ZWSP}", 1, None, True, {"b": f"c{_RLO}"}]}
    assert visible_values(value) == {
        "k<U+202E>": ["a<U+200B>", 1, None, True, {"b": "c<U+202E>"}]
    }
