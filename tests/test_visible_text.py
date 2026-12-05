"""The set of invisible characters, checked against ``unicodedata`` over every
code point, and the visible form of each."""

from __future__ import annotations

import sys
import unicodedata

from katra.sources import plain_name, quotable
from katra.visible_text import (
    IDEOGRAPHIC_VARIATION_SELECTORS,
    INVISIBLE,
    PREPENDED_CONCATENATION_MARKS,
    visible,
    visible_values,
)

_UNICODE_VERSION = tuple(map(int, unicodedata.unidata_version.split(".")))
_RLO = "\u202e"
_ZWSP = "\u200b"


def _in_category(category: str) -> set[str]:
    return {
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if unicodedata.category(char) == category
    }


def test_the_set_is_each_format_character_but_the_prepended_marks():
    """A missing or an extra code point fails. Unicode 15.0.0 and 15.1.0 hold
    the same ``Cf`` code points. An older version of the Unicode data does not
    assign some of them yet (``Cn``), so only there an extra code point can be
    unassigned."""
    shown_formats = _in_category("Cf") - PREPENDED_CONCATENATION_MARKS
    formats_in_set = INVISIBLE - IDEOGRAPHIC_VARIATION_SELECTORS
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


def test_a_name_refuses_each_character_that_a_report_shows():
    """The entry rule of a name refuses each character of the set, so a report
    never shows the code point of a name that a person or a model gave."""
    accepted = []
    for char in sorted(INVISIBLE):
        try:
            plain_name(f"a{char}b")
        except ValueError:
            continue
        accepted.append(f"U+{ord(char):04X}")

    assert accepted == []
    assert not any(quotable(f"a{char}b") for char in INVISIBLE)
