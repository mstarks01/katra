"""The character policy: the emoji set, checked against the pinned file of
Unicode 15.1.0; the set of characters that a report shows as their code points,
checked against ``unicodedata`` over every code point; the visible form; the
removal of each emoji; and the entry rules of a name, of the characters of
model-written text and of the Brand display name."""

from __future__ import annotations

import hashlib
import sys
import time
import unicodedata
from functools import partial
from timeit import timeit

import pytest

from katra.brand import name_refusal
from katra.characters import (
    ALLOWED_EMOJI,
    COMBINING_GRAPHEME_JOINER,
    EMOJI,
    EMOJI_DATA,
    EMOJI_MODIFIERS,
    HANGUL_FILLERS,
    KEYCAP,
    KHMER_INHERENT_VOWELS,
    PREPENDED_CONCATENATION_MARKS,
    SHOWN_AS_CODE_POINT,
    VARIATION_SELECTORS,
    as_plain_name,
    carries_line_break,
    free_text_character_fault,
    plain_name,
    quotable,
    refused_in_a_name,
    visible,
    visible_values,
    without_emoji,
)
from katra.sources import MAX_SOURCE_BYTES_CEILING

_UNICODE_VERSION = tuple(map(int, unicodedata.unidata_version.split(".")))


#: The SHA-256 of ``emoji-data.txt`` of Unicode 15.1.0, as unicode.org serves
#: it at https://www.unicode.org/Public/15.1.0/ucd/emoji/emoji-data.txt.
PINNED_DIGEST = "d7aef489c8fe4c14f09ea5695200277c6b93ac82ac60845cdd2161b0d6835cc1"


def _listed(name: str) -> set[str]:
    """The characters that the file lists under the property ``name``, read
    by a split on ``;`` and ``#`` and not by the module's pattern."""
    chars: set[str] = set()
    for line in EMOJI_DATA.read_text(encoding="utf-8").splitlines():
        data = line.split("#", 1)[0]
        if ";" not in data:
            continue
        codes, prop = (part.strip() for part in data.split(";"))
        if prop != name:
            continue
        first, _, last = codes.partition("..")
        chars.update(map(chr, range(int(first, 16), int(last or first, 16) + 1)))
    return chars


def test_the_data_file_is_the_pinned_file_of_unicode_15_1():
    data = EMOJI_DATA.read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINNED_DIGEST
    assert b"# Used with Emoji Version 15.1 " in data


def test_the_allow_list_is_ascii_and_three_signs_with_the_property_emoji():
    """The app needs ``#``, ``*``, the digits, \u00a9, \u00ae and \u2122, and
    each of them has the property ``Emoji``. Each ASCII character with the
    property is in the allow list."""
    assert set("#*0123456789\u00a9\u00ae\u2122") == ALLOWED_EMOJI
    assert ALLOWED_EMOJI <= _listed("Emoji")
    assert {char for char in _listed("Emoji") if char.isascii()} <= ALLOWED_EMOJI


def test_the_set_is_each_emoji_but_the_allow_list_the_modifiers_and_the_keycap():
    emoji = _listed("Emoji")
    modifiers = _listed("Emoji_Modifier")

    assert len(emoji) == 1424
    assert len(emoji - _listed("Emoji_Presentation") - ALLOWED_EMOJI) == 204
    assert modifiers == set(map(chr, range(0x1F3FB, 0x1F400))) == EMOJI_MODIFIERS
    assert (emoji - ALLOWED_EMOJI) | modifiers | {KEYCAP} == EMOJI
    assert unicodedata.name(KEYCAP) == "COMBINING ENCLOSING KEYCAP"


def test_the_set_holds_signs_with_a_text_default():
    """Seven samples with a text default are emoji: an arrow, a triangle, a
    warning sign, a heart, a heavy check mark, the information source sign and
    a wastebasket. A check mark, a cross and a
    plain arrow have no property ``Emoji``, so each stays text, as does each
    character of the allow list."""
    assert set("\u2194\u25b6\u26a0\u2764\u2714\u2139\U0001f5d1") <= EMOJI
    assert EMOJI.isdisjoint("\u2713\u2715\u2192")
    assert EMOJI.isdisjoint(ALLOWED_EMOJI)


def test_each_emoji_is_assigned():
    """Most emoji are symbols. U+2139 is a letter (``Ll``), U+203C, U+2049 and
    U+303D are punctuation (``Po``), U+3030 is a dash (``Pd``) and U+20E3 is
    an enclosing mark (``Me``). Unicode 15.1.0 assigns each emoji. An older
    version of the Unicode data does not assign some of them yet (``Cn``)."""
    categories = {unicodedata.category(char) for char in EMOJI}
    expected = {"So", "Sk", "Sm", "Ll", "Po", "Pd", "Me"}
    if _UNICODE_VERSION >= (15, 1, 0):
        assert categories == expected
    else:
        assert categories <= expected | {"Cn"}


@pytest.mark.parametrize(
    ("text", "kept", "count"),
    [
        ("No emoji here.", "No emoji here.", 0),
        ("Locked \U0001f512.", "Locked .", 1),
        ("Up \U0001f44d\U0001f3fd \U0001f44d\U0001f44d", "Up  ", 3),
        ("Family \U0001f468\u200d\U0001f469\u200d\U0001f467!", "Family !", 1),
        ("Flags \U0001f1fa\U0001f1f8\U0001f1ec\U0001f1e7.", "Flags .", 2),
        ("Flag \U0001f3f3\ufe0f\u200d\U0001f308.", "Flag .", 1),
        ("Runner \U0001f3c3\u200d\u2640\ufe0f.", "Runner .", 1),
        ("Key 1\ufe0f\u20e3 and #\u20e3.", "Key  and .", 2),
        (
            "Wales \U0001f3f4\U000e0067\U000e0062\U000e0077\U000e006c\U000e0073\U000e007f.",
            "Wales .",
            1,
        ),
        ("Heart \u2764\ufe0f goes.", "Heart  goes.", 1),
        ("Digit 1\ufe0f goes.", "Digit  goes.", 1),
        ("Hash #\ufe0f and star *\ufe0f go.", "Hash  and star  go.", 2),
        ("Fire \u2764\ufe0f\u200d\U0001f525 goes.", "Fire  goes.", 1),
        ("Hearts \u2764\ufe0f\u2764\ufe0f.", "Hearts .", 2),
        ("Text \u2764 \u2764\ufe0e \u26a0\ufe0e go.", "Text    go.", 3),
        ("Vault \u2194 DB \U0001f5d1 \u25b6 \u2714.", "Vault  DB   .", 4),
        (
            "Text 1\ufe0e # \u00a9 \u00ae \u2122\ufe0e stay.",
            "Text 1\ufe0e # \u00a9 \u00ae \u2122\ufe0e stay.",
            0,
        ),
        ("Signed \u00a9\ufe0f \u2122\ufe0f \u00ae\u20e3 go.", "Signed    go.", 3),
        (
            "Signs \u2713 \u2715 \u2192 \u00a9 stay.",
            "Signs \u2713 \u2715 \u2192 \u00a9 stay.",
            0,
        ),
        ("Joiner a\u200db stays.", "Joiner a\u200db stays.", 0),
    ],
)
def test_the_removal_takes_each_emoji_with_its_sequence(text, kept, count):
    assert without_emoji(text) == (kept, count)


@pytest.mark.parametrize(
    "unit",
    [
        "\U0001f512",
        "\ufe0f",
        "\u00a9\u200d",
        "\U0001f3f3\ufe0f\u200d",
        "\u200d",
        "\u2764\ufe0f",
        "1\ufe0e",
        "\u2194",
        "\u00a9",
    ],
    ids=[
        "emoji",
        "selector",
        "joined-sign",
        "joined-flag",
        "joiner",
        "presentation",
        "text-digit",
        "text-default",
        "allowed",
    ],
)
def test_the_removal_is_linear_up_to_the_ceiling_of_a_source(unit):
    """A run of one repeated unit at the ceiling of one source takes about
    ten times the time of a tenth of it: one pass, and no search that goes
    back over the run. A ratio of the CPU time of this thread, with the garbage
    collector stopped by ``timeit``, so a loaded machine and a collection do
    not fail it."""

    def seconds(size: int) -> float:
        text = unit * (size // len(unit.encode()))
        return timeit(partial(without_emoji, text), timer=time.thread_time, number=1)

    small = seconds(MAX_SOURCE_BYTES_CEILING // 10)
    large = seconds(MAX_SOURCE_BYTES_CEILING)
    assert large < 30 * small + 0.5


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
        - KHMER_INHERENT_VOWELS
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


def test_the_khmer_inherent_vowels_are_named_by_unicode():
    assert KHMER_INHERENT_VOWELS == _named(
        lambda name: name.startswith("KHMER VOWEL INHERENT")
    )
    assert KHMER_INHERENT_VOWELS == {"\u17b4", "\u17b5"}


def test_the_set_holds_each_part_and_no_other_character():
    """Before Unicode 15.0.0 some format characters are unassigned, so there
    the set only has to hold each part."""
    parts = (
        VARIATION_SELECTORS
        | {COMBINING_GRAPHEME_JOINER}
        | HANGUL_FILLERS
        | KHMER_INHERENT_VOWELS
        | EMOJI
    )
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


def test_a_khmer_inherent_vowel_shows_as_its_code_point():
    assert visible("\u1780\u17b4\u1781\u17b5") == "\u1780<U+17B4>\u1781<U+17B5>"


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


@pytest.mark.parametrize("break_char", ["\n", "\r", "\u2028", "\u2029"])
def test_a_name_spanning_lines_is_refused(break_char):
    with pytest.raises(ValueError, match="line break"):
        plain_name(f"Doc{break_char}v2")


@pytest.mark.parametrize(
    ("name", "char"),
    [
        ("C0 control", "\x07"),
        ("tab", "\t"),
        ("C1 control", "\x85"),
        ("delete", "\x7f"),
        ("bidi override", "\u202e"),
        ("bidi isolate", "\u2066"),
        ("zero-width space", "\u200b"),
        ("zero-width joiner", "\u200d"),
        ("word joiner", "\u2060"),
        ("soft hyphen", "\xad"),
        ("BOM", "\ufeff"),
        ("Khmer inherent vowel AQ", "\u17b4"),
        ("Khmer inherent vowel AA", "\u17b5"),
    ],
)
def test_a_name_carrying_an_invisible_or_control_character_is_refused(name, char):
    """#78 decision 3, at the input boundary rather than at each renderer.

    A name is chrome rendered beside a quote the report attributes to the
    caller, so a character that renders as something other than what it is
    spoofs the UI. That is not XSS, so the viewer's textContent rule does
    not reach it — nothing here is executing.
    """
    with pytest.raises(ValueError):
        plain_name(f"Contract{char}v2")


@pytest.mark.parametrize(
    "name",
    [
        "Kickoff call — 2026-07-14",
        "Réunion d'équipe",
        "契約書 v2",
        "مواصفات النظام",
        "Spec (v1.2) [draft] #3 · 50% done",
    ],
)
def test_an_ordinary_name_is_accepted(name):
    """The rule refuses a property, not a script. Accents, non-Latin scripts
    and punctuation are all ordinary in a name and must survive it —
    including right-to-left text, which needs no override character to
    render correctly."""
    assert plain_name(name) == name


@pytest.mark.parametrize(
    "text",
    [
        "Mitigated by the \u202egateway",
        "Zero\u200bwidth",
        "Two\nlines",
        "A tab\there",
        "Private \ue000 use",
        "Ideographic\U000e0100selector",
        "Locked \U0001f512",
        "Skin tone \U0001f44d\U0001f3fd",
        "Red \u2764\ufe0f heart",
        "Keycap 1\ufe0f\u20e3",
        "Text style \u26a0\ufe0e",
        "Vault \u2194 DB",
        "Done \u2714",
        "Bin \U0001f5d1",
        "Hangul\u3164filler",
        "Grapheme\u034fjoiner",
        "Khmer\u17b4vowel",
        "Khmer\u17b5vowel",
    ],
)
def test_the_free_text_rule_refuses_control_and_format_characters(text):
    assert "holds the character" in free_text_character_fault(text)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Vault \u2194 DB", "U+2194"),
        ("Done \u2714", "U+2714"),
        ("Stop \u203c", "U+203C"),
        ("Note \u2139", "U+2139"),
        ("Locked \U0001f512", "U+1F512"),
    ],
)
def test_the_reason_of_an_emoji_names_it_by_code_point_and_offers_a_plain_sign(
    text, code
):
    """A model reads the reason in its re-ask. The reason says that the
    service treats the character as an emoji, and never holds the character."""
    reason = free_text_character_fault(text)
    assert f"holds the character {code}, which the service treats as an emoji" in (
        reason
    )
    assert "\u2192 (U+2192)" in reason
    assert text[-1] not in reason


def test_the_reason_of_another_character_names_its_category():
    reason = free_text_character_fault("Zero\u200bwidth")
    assert reason.startswith("holds the character U+200B (category Cf);")
    assert "treats as an emoji" not in reason


def test_each_entry_refuses_each_character_that_a_report_shows():
    """One pass over every code point. The name rule, the quote rule, the
    display name rule and the character part of the free-text rule refuse each
    character that a report shows as its code point, so a report never shows
    the code point of a name or a text that a person or a model gave. The
    free-text rule also refuses each character that a name refuses, and each
    line terminator."""
    admitted = []
    for char in map(chr, range(sys.maxunicode + 1)):
        text = f"a{char}b"
        try:
            plain_name(text)
        except ValueError:
            name_refuses = True
        else:
            name_refuses = False
        refused_by_a_name = refused_in_a_name(char) or carries_line_break(text)
        if char in SHOWN_AS_CODE_POINT and (not name_refuses or quotable(text)):
            admitted.append(("name", f"U+{ord(char):04X}"))
        if char in SHOWN_AS_CODE_POINT and name_refusal(text) is None:
            admitted.append(("display name", f"U+{ord(char):04X}"))
        if refused_by_a_name and free_text_character_fault(char) is None:
            admitted.append(("free text", f"U+{ord(char):04X}"))

    assert admitted == []


def test_the_removal_leaves_a_plain_name_of_every_code_point():
    """Each code point between two letters: the text with the refused
    characters taken out is a plain name, and it keeps each character that a
    plain name admits."""
    for char in map(chr, range(sys.maxunicode + 1)):
        text = f"a{char}b"
        plain = as_plain_name(text)
        assert plain_name(plain) == plain
        if not (refused_in_a_name(char) or carries_line_break(text)):
            assert plain == text


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("Key\tvault", "Key vault"),
        ("keys\nand\r\nsecrets", "keys and secrets"),
        ("Doc\u2028v2\u2029", "Doc v2"),
        ("Vault\ufe0f", "Vault"),
        ("Va\u202eult\u200b\x01", "Vault"),
        ("Postgres  16 \u00a9", "Postgres  16 \u00a9"),
    ],
    ids=["tab", "newlines", "separators", "stray-selector", "format", "plain"],
)
def test_the_removal_spaces_each_break_and_tab_and_drops_the_rest(text, plain):
    assert as_plain_name(text) == plain
