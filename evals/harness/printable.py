"""Untrusted text in a form that a terminal, a CI log and an HTML page show as text.

Standard library only: the ``Ledger`` workflow imports this module before any
dependency is installed.
"""

from __future__ import annotations

import re


def printable(text: str) -> str:
    """``text`` with each character a terminal could act on written as its
    escape."""
    return "".join(
        char if char.isprintable() or char == "\n" else ascii(char)[1:-1]
        for char in text
    )


def printable_line(text: str) -> str:
    """:func:`printable` on one line: a line feed is an escape too."""
    return printable(text).replace("\n", r"\n")


def log_line(text: str) -> str:
    """:func:`printable_line` with no mark that GitHub Actions reads as a
    command inside a line. A caller puts its own text first, because a line
    that starts with ``::`` is a command too."""
    return printable_line(text).replace("##[", "## [")


def html_line(text: str) -> str:
    """:func:`printable_line` for the content of an HTML element: each character
    that is not an ASCII letter, a digit or a space is a character reference.

    GitHub decodes the references of a Markdown page before it looks for a
    mention, a link and a formula, so put the text in a ``<pre>`` element, where
    it looks for none of them."""
    return re.sub(
        r"[^A-Za-z0-9 ]", lambda found: f"&#{ord(found[0])};", printable_line(text)
    )
