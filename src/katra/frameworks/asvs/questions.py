"""One question line for each requirement of the catalog, in this repo's own words.

The data sits beside this module in ``questions.json``, keyed by requirement
ID. Each line states its scope and the kind of its answer form
(:class:`~katra.question_lines.QuestionLine`). The lines restate no sentence
of the standard, so the file carries the code's licence, and
``test_no_upstream_sentence_appears_in_an_ungoverned_file`` reads it.

The table checks itself at import, as the catalog does: its keys are the
catalog's requirement IDs, and each line fits its scope and passes the
free-text rule and the quote rule that a question's answer line needs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from katra.frameworks import FrameworkPackageError
from katra.frameworks.asvs.catalog import REQUIREMENTS
from katra.free_text import free_text_fault
from katra.question_lines import LINE_FORMS, QUESTION_SCOPES, QuestionLine
from katra.sources import quotable

__all__ = ["QUESTION_LINES"]

_PATH = Path(__file__).with_name("questions.json")


def _line_of(requirement: str, entry: Mapping[str, str]) -> QuestionLine:
    """One entry as a question line, or a raise that names the requirement."""
    if set(entry) != {"scope", "form", "line"}:
        raise FrameworkPackageError(
            f"question line {requirement}: the keys are scope, form and line"
        )
    if entry["scope"] not in QUESTION_SCOPES or entry["form"] not in LINE_FORMS:
        raise FrameworkPackageError(
            f"question line {requirement}: scope or form is not one of"
            f" {QUESTION_SCOPES} and {LINE_FORMS}"
        )
    line = QuestionLine(**entry)  # type: ignore[arg-type]
    fault = line.placeholder_fault() or free_text_fault(line.line)
    if fault is None and not quotable(line.line):
        fault = "a question line sits on one line with no double quote"
    if fault is not None:
        raise FrameworkPackageError(f"question line {requirement}: {fault}")
    return line


def _load() -> Mapping[str, QuestionLine]:
    entries = json.loads(_PATH.read_text(encoding="utf-8"))
    catalog = {requirement.id for requirement in REQUIREMENTS}
    if set(entries) != catalog:
        raise FrameworkPackageError(
            "questions.json names other requirements than the catalog: missing"
            f" {sorted(catalog - set(entries))}, extra"
            f" {sorted(set(entries) - catalog)}"
        )
    return MappingProxyType(
        {key: _line_of(key, entry) for key, entry in entries.items()}
    )


#: Each requirement's question line, by requirement ID.
QUESTION_LINES: Mapping[str, QuestionLine] = _load()
