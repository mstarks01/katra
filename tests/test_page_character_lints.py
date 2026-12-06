"""The app's own pages hold no emoji and no warning character."""

from __future__ import annotations

import pytest

from katra.emoji import EMOJI
from tests.source_tree import PYTHON, REPO_ROOT, source_files

pytestmark = pytest.mark.lint

#: The warning sign and the emoji presentation selector. Some fonts draw the
#: warning sign as an emoji, so a page draws a warning as an icon.
_HELD_OUT = "\u26a0\ufe0f"


def test_the_app_s_own_pages_hold_no_emoji_and_no_warning_character():
    """A page file, and each Python file that writes page text, holds no raw
    emoji, no raw U+26A0 and no raw U+FE0F, and no escape of U+26A0 in the
    form that a script writes."""
    held: dict[str, list[str]] = {}
    for path in source_files(*PYTHON, suffixes=(".html", ".js", ".css", ".py")):
        text = path.read_text(encoding="utf-8")
        chars = {
            f"U+{ord(char):04X}"
            for char in set(text)
            if char in EMOJI or char in _HELD_OUT
        }
        if "\\u26a0" in text.lower():
            chars.add("an escape of U+26A0")
        if chars:
            held[str(path.relative_to(REPO_ROOT))] = sorted(chars)

    assert held == {}
