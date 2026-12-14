"""The credential shapes the service knows, and the scan that finds one in a
text.

A submitted answer becomes a line of the answers Source, which a run sends to
the model vendor and the job store keeps. :func:`credential_hit` is the one
scan, and :class:`~katra.fact_answers.FactAnswer` refuses an answer it hits.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from katra.owner_files import text_lines

#: The credential shapes the service knows, by the words a refusal names them
#: with. The service refuses a text that holds one and redacts nothing. The
#: table is a list of shapes: it does not find every credential. An assignment of a
#: name that ends in one of :data:`_CREDENTIAL_NAME` counts only where it sets a
#: literal value: a quoted string that closes, a quoted or an unquoted run of
#: 256 characters, or an unquoted value that holds a digit or a symbol and
#: ends its line or its statement. Such a value ends at optional spaces and
#: then the end of the line, a ``#`` or a ``;``, and after ``=`` at a ``,``
#: too. A comma after a value that follows ``:`` does not end it, because it
#: ends a type, as in ``token: bytes32, n: int``, or a clause of a sentence. A
#: space and then another character does not end it either, so
#: ``Password: 12 characters`` and ``password = pw1 + salt`` pass. The rule
#: has a limit: ``connect(password=pw1, host=h)`` and ``self.token = token1;``
#: count, because ``pw1`` and ``token1`` read as values. A quoted value does
#: not count where it starts with a reference or a space, where it is only a
#: mask of ``*``, or where it joins a name to another string, as
#: ``"token=" + tok + "x"`` does. So a type name, a
#: masked value and a joined log string pass. An empty string does not count
#: either. Each start reads at most 257 characters of a value, so one scan of
#: a line stays linear.
CredentialShape = Literal[
    "a private key block",
    "a cloud access key ID",
    "a vendor token",
    "a password, key, secret or token set to a value",
]
_UNQUOTED = r"[^\s'\"#,;()\[\]{}<>]"
#: The shape of a credential name set to a value, in a line of any file or in
#: a settings file.
_ASSIGNMENT: CredentialShape = "a password, key, secret or token set to a value"
#: The words that end the name of a credential setting.
_CREDENTIAL_NAME = (
    r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|credential)"
)
CREDENTIAL_SHAPES: Mapping[CredentialShape, re.Pattern[str]] = {
    "a private key block": re.compile(
        r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    ),
    "a cloud access key ID": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "a vendor token": re.compile(
        r"(?<![\w-])(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36}"
        r"|github_pat_[A-Za-z0-9_]{22,}|xox[abposr]-[A-Za-z0-9-]{10,}"
        r"|glpat-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|[rs]k_live_[A-Za-z0-9]{20,})"
    ),
    _ASSIGNMENT: re.compile(
        rf"(?i)(?<![\w.-])[\w.-]*{_CREDENTIAL_NAME}[\"']?\s*(?:(?P<equals>=)|:)\s*"
        r"(?:\"(?![$<{%\"\s]|\*+\"|[,)+]\s{0,8}[\w.]{0,64}\s{0,8}(?:[,)+]|\"))"
        r"(?:[^\"\n]{1,256}\"|[^\"\n]{256})"
        r"|'(?![$<{%'\s]|\*+'|[,)+]\s{0,8}[\w.]{0,64}\s{0,8}(?:[,)+]|'))"
        r"(?:[^'\n]{1,256}'|[^'\n]{256})"
        rf"|(?![$<{{%*])(?:(?={_UNQUOTED}{{0,255}}[\d!@^&*+~?/\\|]){_UNQUOTED}{{1,256}}"
        r"\s*(?:$|[#;]|(?(equals),|(?!)))"
        rf"|{_UNQUOTED}{{256}}))"
    ),
}


#: The name ends of a settings file: a file of ``name = value`` lines, where
#: a value is always data and never a type name or a variable. A name that
#: starts with ``.env.``, as ``.env.production`` does, is one too.
SETTINGS_FILE_ENDS = (".env", ".ini", ".properties", ".cfg", ".conf")

#: A setting at the start of a line of a settings file that gives a credential
#: name any value: one that is not empty, a reference, a mask, a quote or a
#: comment. A quoted value is the table's.
_SETTING = re.compile(
    rf"(?i)^\s*(?:export\s+)?[\w.-]*{_CREDENTIAL_NAME}\s*[:=]\s*(?![$<{{%*]){_UNQUOTED}"
)


def settings_file(name: str) -> bool:
    """Whether the file ``name`` is a settings file: its last part ends in one of
    :data:`SETTINGS_FILE_ENDS` or starts with ``.env.``."""
    last = name.lower().rpartition("/")[2]
    return last.endswith(SETTINGS_FILE_ENDS) or last.startswith(".env.")


def credential_hit(text: str, *, name: str) -> tuple[int, CredentialShape] | None:
    """The number of the first line of the file ``name`` with ``text`` that
    holds a credential shape, and the shape, or ``None``. In a settings file,
    a credential name set to any value counts too."""
    settings = settings_file(name)
    for number, line in enumerate(text_lines(text), start=1):
        for shape, pattern in CREDENTIAL_SHAPES.items():
            if pattern.search(line):
                return number, shape
        if settings and _SETTING.search(line):
            return number, _ASSIGNMENT
    return None
