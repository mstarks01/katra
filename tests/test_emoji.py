"""The emoji set, checked against the pinned file of Unicode 15.1.0, and the
removal of each emoji from an uploaded source."""

from __future__ import annotations

import hashlib
import time
import unicodedata

import pytest

from katra.emoji import (
    ALLOWED_EMOJI,
    EMOJI,
    EMOJI_DATA,
    EMOJI_MODIFIERS,
    KEYCAP,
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
    back over the run. A ratio, so a loaded machine does not fail it."""

    def seconds(size: int) -> float:
        text = unit * (size // len(unit.encode()))
        started = time.perf_counter()
        without_emoji(text)
        return time.perf_counter() - started

    small = seconds(MAX_SOURCE_BYTES_CEILING // 10)
    large = seconds(MAX_SOURCE_BYTES_CEILING)
    assert large < 30 * small + 0.5
