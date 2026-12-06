"""The emoji set, checked against the pinned file of Unicode 15.1.0, and the
removal of each emoji from an uploaded source."""

from __future__ import annotations

import hashlib
import time
import unicodedata

import pytest

from katra.emoji import EMOJI, EMOJI_DATA, EMOJI_MODIFIERS, KEYCAP, without_emoji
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


def test_the_set_is_emoji_presentation_the_modifiers_and_the_keycap_mark():
    presentation = _listed("Emoji_Presentation")
    modifiers = _listed("Emoji_Modifier")

    assert len(presentation) == 1205
    assert modifiers == set(map(chr, range(0x1F3FB, 0x1F400))) == EMOJI_MODIFIERS
    assert presentation | modifiers | {KEYCAP} == EMOJI
    assert unicodedata.name(KEYCAP) == "COMBINING ENCLOSING KEYCAP"


def test_the_set_holds_no_sign_that_fonts_draw_as_text():
    """A check mark, a cross, an arrow, a triangle, a warning sign and a
    copyright sign have no emoji presentation, so each stays text."""
    assert EMOJI.isdisjoint("\u2713\u2715\u2192\u25b6\u26a0\u00a9#1")


def test_each_emoji_is_a_symbol_or_the_keycap_mark():
    """Unicode 15.1.0 assigns each emoji. An older version of the Unicode data
    does not assign some of them yet (``Cn``)."""
    categories = {unicodedata.category(char) for char in EMOJI}
    if _UNICODE_VERSION >= (15, 1, 0):
        assert categories == {"So", "Sk", "Sm", "Me"}
    else:
        assert categories <= {"So", "Sk", "Sm", "Me", "Cn"}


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
        (
            "Text \u2764 \u2764\ufe0e \u26a0\ufe0e 1\ufe0e # stay.",
            "Text \u2764 \u2764\ufe0e \u26a0\ufe0e 1\ufe0e # stay.",
            0,
        ),
        (
            "Signs \u2713 \u2192 \u25b6 \u26a0 \u00a9 stay.",
            "Signs \u2713 \u2192 \u25b6 \u26a0 \u00a9 stay.",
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
    ],
    ids=[
        "emoji",
        "selector",
        "joined-sign",
        "joined-flag",
        "joiner",
        "presentation",
        "text-digit",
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
