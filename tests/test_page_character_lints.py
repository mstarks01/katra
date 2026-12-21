"""The app's own pages hold no emoji."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterator

import pytest

from evals.harness.paths import REPO_ROOT
from katra.characters import EMOJI
from tests.source_tree import PYTHON, source_files

pytestmark = pytest.mark.lint

#: Each character that a page file does not hold: each emoji, the warning sign
#: U+26A0 among them, and the emoji presentation selector. A page draws a
#: warning as an icon.
_HELD_OUT = EMOJI | {"\ufe0f"}

#: The escapes of one character in Python, JavaScript and an inline script:
#: a surrogate pair, ``\uXXXX``, ``\u{X}`` and ``\UXXXXXXXX``.
_CODE_ESCAPE = re.compile(
    r"\\u(?P<high>[dD][89abAB][0-9a-fA-F]{2})\\u(?P<low>[dD][c-fC-F][0-9a-fA-F]{2})"
    r"|\\u\{(?P<braced>[0-9a-fA-F]+)\}"
    r"|\\u(?P<four>[0-9a-fA-F]{4})"
    r"|\\U(?P<eight>[0-9a-fA-F]{8})"
)

#: A Python escape by name, ``\N{WARNING SIGN}``.
_NAME_ESCAPE = re.compile(r"\\N\{([^}]+)\}")

#: An HTML character reference: a decimal, a hexadecimal or a named one.
_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")

#: A CSS escape: a backslash and one to six hexadecimal digits.
_CSS_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})")

#: A CSS escape that a script or a Python module writes in a string literal:
#: the backslash is doubled, as in ``el.style.content = '"\\26A0"'``.
_SCRIPT_CSS_ESCAPE = re.compile(r"\\\\([0-9a-fA-F]{1,6})")

#: The character that CSS reads for an escape past U+10FFFF.
_CSS_REPLACEMENT = 0xFFFD

#: The escape forms that each kind of file can write.
_FORMS_BY_SUFFIX = {
    ".py": ("code", "name", "entity", "script-css"),
    ".js": ("code", "entity", "script-css"),
    ".html": ("code", "entity", "css"),
    ".css": ("css",),
}

#: The module that names the set writes its marks as escapes, and writes no
#: page text.
_SET_MODULE = REPO_ROOT / "src" / "katra" / "characters.py"


def _code_points(text: str, suffix: str) -> Iterator[int | str]:
    """The code point of each escape in ``text`` that a file of ``suffix``
    can write, or the escape itself where it names no character."""
    forms = _FORMS_BY_SUFFIX[suffix]
    if "code" in forms:
        for match in _CODE_ESCAPE.finditer(text):
            if match["high"]:
                pair = (match["high"] + match["low"]).lower()
                yield ord(bytes.fromhex(pair).decode("utf-16-be"))
            else:
                yield int(match["braced"] or match["four"] or match["eight"], 16)
    if "name" in forms:
        for match in _NAME_ESCAPE.finditer(text):
            try:
                yield ord(unicodedata.lookup(match[1]))
            except KeyError:
                yield match.group()
    if "entity" in forms:
        for match in _ENTITY.finditer(text):
            decoded = html.unescape(match.group())
            if decoded == match.group():
                continue
            yield from map(ord, decoded)
    css = [_CSS_ESCAPE] * ("css" in forms) + [_SCRIPT_CSS_ESCAPE] * (
        "script-css" in forms
    )
    for pattern in css:
        for match in pattern.finditer(text):
            code = int(match[1], 16)
            yield _CSS_REPLACEMENT if code > 0x10FFFF else code


def _escaped_findings(text: str, suffix: str) -> set[str]:
    """Each escape in ``text`` that writes a character of :data:`_HELD_OUT`,
    as its code point, and each escape that names no character."""
    findings: set[str] = set()
    for code in _code_points(text, suffix):
        if isinstance(code, str):
            findings.add(f"an escape that names no character: {code}")
        elif code > 0x10FFFF:
            findings.add(f"an escape past U+10FFFF: {code:X}")
        elif chr(code) in _HELD_OUT:
            findings.add(f"U+{code:04X}")
    return findings


def test_the_app_s_own_pages_hold_no_emoji():
    """Each page file (``.html``, ``.js``, ``.css``) and each Python file
    under the source roots holds no raw emoji and no raw U+FE0F, and no
    escape of one. The lint reads every Python file, and not only the ones
    that write page text, so no module can hide an emoji. A path in a string,
    such as ``C:\\\\Users\\\\2600``, reads as a CSS escape and fails the lint."""
    held: dict[str, list[str]] = {}
    for path in source_files(*PYTHON, suffixes=tuple(_FORMS_BY_SUFFIX)):
        text = path.read_text(encoding="utf-8")
        findings = {f"U+{ord(char):04X}" for char in set(text) & _HELD_OUT}
        if path != _SET_MODULE:
            findings |= _escaped_findings(text, path.suffix)
        if findings:
            held[str(path.relative_to(REPO_ROOT))] = sorted(findings)

    assert held == {}


@pytest.mark.parametrize(
    ("text", "suffix", "found"),
    [
        (r'"\u26A0"', ".js", {"U+26A0"}),
        (r'"\uD83D\uDDD1"', ".js", {"U+1F5D1"}),
        (r'"\u{1F5D1}"', ".js", {"U+1F5D1"}),
        (r'"\U0001f512"', ".py", {"U+1F512"}),
        (r'"\N{WARNING SIGN}"', ".py", {"U+26A0"}),
        ("&#x1F5D1; &#9888; &hearts;", ".html", {"U+1F5D1", "U+26A0", "U+2665"}),
        (r'content: "\26A0";', ".css", {"U+26A0"}),
        (r'content: "\FFFFFF";', ".css", set()),
        (r"<p>C:\data\26A0abc</p>", ".html", set()),
        (r"""el.style.content = '"\\26A0"';""", ".js", {"U+26A0"}),
        (r"const digits = /\\d+/; const path = 'C:\\data\\26A0abc';", ".js", set()),
        (r'style = "content: \\26A0"', ".py", {"U+26A0"}),
        (r'"\u2192 &rarr; \2192 \N{CHECK MARK}"', ".py", set()),
        (r'"\u{110000}"', ".js", {"an escape past U+10FFFF: 110000"}),
        (r'"\UFFFFFFFF"', ".py", {"an escape past U+10FFFF: FFFFFFFF"}),
        (
            r'"\N{NO SUCH SIGN}"',
            ".py",
            {r"an escape that names no character: \N{NO SUCH SIGN}"},
        ),
    ],
    ids=[
        "four",
        "surrogate-pair",
        "braced",
        "eight",
        "python-name",
        "html-entity",
        "css",
        "css-past-range",
        "css-path-in-html",
        "css-in-a-script-string",
        "script-regex-and-path",
        "css-in-a-python-string",
        "plain-signs",
        "braced-past-range",
        "eight-past-range",
        "unknown-name",
    ],
)
def test_the_lint_reads_each_form_of_an_escape(text, suffix, found):
    assert _escaped_findings(text, suffix) == found
