"""The set of bidirectional controls and zero-width characters, checked
against the Unicode properties, and the visible form of each (#2562)."""

from __future__ import annotations

import sys
import unicodedata

import pytest

from katra.visible_text import BIDI_CONTROLS, ZERO_WIDTH, visible, visible_values

#: The Bidi_Class of each explicit embedding, override and isolate.
_EXPLICIT_CLASSES = frozenset(
    {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
)
#: The names of the three implicit direction marks.
_MARK_NAMES = ("LEFT-TO-RIGHT MARK", "RIGHT-TO-LEFT MARK", "ARABIC LETTER MARK")

_RLO = "\u202e"
_ZWSP = "\u200b"


def test_the_bidi_controls_are_each_explicit_class_and_the_three_marks():
    explicit = {
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if unicodedata.bidirectional(char) in _EXPLICIT_CLASSES
    }
    marks = {
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if unicodedata.category(char) == "Cf"
        and unicodedata.name(char, "").endswith(_MARK_NAMES)
    }
    assert BIDI_CONTROLS == explicit | marks


def test_the_zero_width_set_is_each_zero_width_character_and_the_word_joiner():
    named = {
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if "ZERO WIDTH" in unicodedata.name(char, "")
    }
    assert ZERO_WIDTH == named | {"\N{WORD JOINER}"}
    assert {unicodedata.bidirectional(char) for char in ZERO_WIDTH} == {"BN"}


@pytest.mark.parametrize("char", sorted(BIDI_CONTROLS | ZERO_WIDTH))
def test_each_listed_character_shows_as_its_code_point(char):
    assert visible(f"a{char}b") == f"a<U+{ord(char):04X}>b"


def test_other_text_stays_as_it_is():
    text = "Ünïcode, emoji 🙂, tabs\tand\nlines, U+202E as words"
    assert visible(text) == text


def test_the_walk_shows_each_key_and_each_string_of_a_json_value():
    value = {f"k{_RLO}": [f"a{_ZWSP}", 1, None, True, {"b": f"c{_RLO}"}]}
    assert visible_values(value) == {
        "k<U+202E>": ["a<U+200B>", 1, None, True, {"b": "c<U+202E>"}]
    }
