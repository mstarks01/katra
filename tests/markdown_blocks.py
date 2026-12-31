"""The fenced code blocks of a Markdown text, for each test that reads them."""

from __future__ import annotations

import re
import textwrap


def code_blocks(text: str, language: str) -> list[str]:
    """Each code block of ``language`` in ``text``, without its indent."""
    found = re.findall(
        rf"^( *)```{language}\n(.*?)^\1```", text, re.DOTALL | re.MULTILINE
    )
    return [textwrap.dedent(body) for _, body in found]
