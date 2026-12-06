"""The app's own pages hold no emoji."""

from __future__ import annotations

import re

import pytest

from katra.emoji import EMOJI
from tests.source_tree import PYTHON, REPO_ROOT, source_files

pytestmark = pytest.mark.lint

#: Each character that a page file does not hold: each emoji, the warning sign
#: U+26A0 among them, and the emoji presentation selector. A page draws a
#: warning as an icon.
_HELD_OUT = EMOJI | {"\ufe0f"}

#: An escape of one character, in the forms that Python and a script write.
_ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]+)\}|\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})")

#: The module that names the set writes its marks as escapes, and writes no
#: page text.
_SET_MODULE = REPO_ROOT / "src" / "katra" / "emoji.py"


def _escaped(text: str) -> set[str]:
    """The characters that ``text`` writes as an escape."""
    return {
        chr(int(next(code for code in match.groups() if code), 16))
        for match in _ESCAPE.finditer(text)
    }


def test_the_app_s_own_pages_hold_no_emoji():
    """A page file, and each Python file that writes page text, holds no raw
    emoji and no raw U+FE0F, and no escape of one."""
    held: dict[str, list[str]] = {}
    for path in source_files(*PYTHON, suffixes=(".html", ".js", ".css", ".py")):
        text = path.read_text(encoding="utf-8")
        chars = set(text) & _HELD_OUT
        if path != _SET_MODULE:
            chars |= _escaped(text) & _HELD_OUT
        if chars:
            held[str(path.relative_to(REPO_ROOT))] = sorted(
                f"U+{ord(char):04X}" for char in chars
            )

    assert held == {}


def test_the_lint_reads_each_form_of_an_escape():
    assert _escaped(r"a \u26A0 b \u{1F5D1} c \U0001f512 d \u2192") == {
        "\u26a0",
        "\U0001f5d1",
        "\U0001f512",
        "\u2192",
    }
