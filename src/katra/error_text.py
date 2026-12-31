"""The text of a provider error, with no private value of the deployment in it.

A provider library can repeat the request that failed, and a provider can name
the account that it served. Such a text goes into files that a person sends to
another person: a CI job summary, a sweep artifact, the output of a replay.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import NamedTuple
from urllib.parse import quote, quote_plus

from katra.credentials import CREDENTIAL_SHAPES, CredentialShape
from katra.vendors import VENDORS

# partial: the shapes that end with the credential, so the rest of the text survives
_WHOLE_CREDENTIALS: tuple[CredentialShape, ...] = (
    "a cloud access key ID",
    "a vendor token",
)


class _Span(NamedTuple):
    """A part of a text to hide, and what takes its place."""

    start: int
    end: int
    shown: str


def clean_error_text(text: str, env: Mapping[str, str]) -> str:
    """``text`` with no credential and no account address of a vendor in ``env``.

    Two rules, over the row of every vendor, because a gateway repeats the error
    of another vendor. The value of each variable that
    :meth:`~katra.vendors.Vendor.private_values` gives becomes the name of the
    variable, as written, percent-encoded or escaped, in any letter case. Each
    shape of :attr:`~katra.vendors.Vendor.private_shapes` hides a value that no
    variable holds, such as the number of a project. Each rule reads the text as
    the vendor wrote it, so no rule changes what another one finds.

    The region stays, because a wrong region is a fault that the text must show.
    The rules have a limit: an account address that no variable holds, in words
    that no shape names, stays in the text.
    """
    shown: list[str] = []
    at = 0
    for span in _joined(sorted(_spans(text, env))):
        shown += [text[at : span.start], span.shown]
        at = span.end
    return "".join([*shown, text[at:]])


def _spans(text: str, env: Mapping[str, str]) -> Iterator[_Span]:
    """Each part of ``text`` that a rule hides. Two parts can overlap."""
    for shape in _WHOLE_CREDENTIALS:
        for match in CREDENTIAL_SHAPES[shape].finditer(text):
            yield _Span(*match.span(), "<credential>")
    for vendor in VENDORS.values():
        for var, value in vendor.private_values(env).items():
            spelled = "|".join(map(re.escape, _spellings(value)))
            for match in re.finditer(spelled, text, re.IGNORECASE):
                yield _Span(*match.span(), f"${{{var}}}")
        for pattern in vendor.private_shapes:
            for match in pattern.finditer(text):
                assert match.lastgroup is not None
                yield _Span(*match.span(match.lastgroup), f"<{match.lastgroup}>")


def _joined(spans: Iterable[_Span]) -> list[_Span]:
    """``spans`` in order, with each overlap as one span. The name of a variable
    says more than the name of a shape, so it stays."""
    joined: list[_Span] = []
    for span in spans:
        if joined and span.start < joined[-1].end:
            last = joined.pop()
            shown = span.shown if span.shown.startswith("$") else last.shown
            span = _Span(last.start, max(last.end, span.end), shown)
        joined.append(span)
    return joined


def clean_error(error: BaseException, env: Mapping[str, str]) -> str:
    """The type and the clean message of ``error``."""
    return clean_error_text(f"{type(error).__name__}: {error}", env)


def _spellings(value: str) -> list[str]:
    """Each way that a request, a URL or a quoted message writes ``value``, the
    longest first."""
    spelled = {
        value,
        quote(value),
        quote(value, safe=""),
        quote_plus(value),
        repr(value)[1:-1],
        json.dumps(value)[1:-1],
    }
    return sorted(spelled, key=len, reverse=True)
