"""One question line for each requirement of the catalog, in this repo's own words.

The data sits beside this module in ``questions.json``, keyed by requirement
ID. Each line states its scope and the kind of its answer form
(:class:`~katra.question_lines.QuestionLine`). The lines restate no sentence
of the standard, so the file carries the code's licence, and
``test_no_upstream_sentence_appears_in_an_ungoverned_file`` reads it.

The table checks itself at import, as the catalog does: its keys are the
catalog's requirement IDs, and each line fits its scope and passes the
free-text rule and the quote rule, because an answer quotes its question.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from katra.frameworks import FrameworkPackageError
from katra.frameworks.asvs.catalog import REQUIREMENTS
from katra.free_text import free_text_fault
from katra.parsing import member
from katra.question_lines import LINE_FORMS, QUESTION_SCOPES, QuestionLine
from katra.sources import quotable

__all__ = ["QUESTION_LINES"]

_PATH = Path(__file__).with_name("questions.json")


def _line_of(requirement: str, entry: object) -> QuestionLine:
    """One entry as a question line, or a raise that names the requirement."""
    fields = {field.name for field in dataclasses.fields(QuestionLine)}
    if not isinstance(entry, dict) or set(entry) != fields:
        raise FrameworkPackageError(
            f"question line {requirement}: an object with the keys {sorted(fields)}"
        )
    scope = member(entry["scope"], QUESTION_SCOPES)
    form = member(entry["form"], LINE_FORMS)
    text, reviewed_by = entry["line"], entry["reviewed_by"]
    if (
        scope is None
        or form is None
        or not isinstance(text, str)
        or not isinstance(reviewed_by, str | None)
    ):
        raise FrameworkPackageError(
            f"question line {requirement}: the scope is one of {QUESTION_SCOPES},"
            f" the form one of {LINE_FORMS}, the line a string and reviewed_by"
            " a string or null"
        )
    line = QuestionLine(scope=scope, form=form, line=text, reviewed_by=reviewed_by)
    fault = line.shape_fault() or free_text_fault(text)
    if fault is None and not quotable(text):
        fault = "the line holds a line break or a double quote"
    if fault is not None:
        raise FrameworkPackageError(f"question line {requirement}: {fault}")
    return line


def _load() -> Mapping[str, QuestionLine]:
    entries = json.loads(_PATH.read_text(encoding="utf-8"))
    if not isinstance(entries, dict):
        raise FrameworkPackageError("questions.json holds one object")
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
