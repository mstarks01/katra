"""Only the audit writer adds to ``audit_records``, and no code changes a row
of it (ADR 0145). A database trigger refuses each ``UPDATE``; this lint
refuses an ``UPDATE`` or a ``DELETE`` in the source."""

from __future__ import annotations

import ast

import pytest

from tests.source_tree import PYTHON, REPO_ROOT, parse, source_files

pytestmark = pytest.mark.lint

#: Each way to name the table in a statement.
_TABLE = "audit_records"


def _names_the_table(node: ast.AST) -> bool:
    """``audit_records`` or ``<anything>.audit_records``."""
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name == _TABLE
    return False


def _changes_the_table(node: ast.AST) -> bool:
    """``update(audit_records)``, ``delete(t.audit_records)``,
    ``audit_records.update()`` or ``audit_records.delete()``, and SQL text
    that updates or deletes a row of the table."""
    match node:
        case ast.Call(
            func=ast.Name(id="update" | "delete")
            | ast.Attribute(attr="update" | "delete"),
            args=[first, *_],
        ) if _names_the_table(first):
            return True
        case ast.Call(func=ast.Attribute(attr="update" | "delete", value=table)) if (
            _names_the_table(table)
        ):
            return True
        case ast.Constant(value=str(text)):
            upper = text.upper()
            return _TABLE.upper() in upper and (
                "DELETE FROM" in upper or upper.lstrip().startswith("UPDATE")
            )
    return False


def changes(text: str) -> list[int]:
    """The line of each statement in ``text`` that changes the table."""
    return [
        getattr(node, "lineno", 0)
        for node in ast.walk(ast.parse(text))
        if _changes_the_table(node)
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "update(audit_records)",
        "delete(t.audit_records)",
        "sa.delete(sql_store.audit_records)",
        "audit_records.update()",
        "t.audit_records.delete()",
        "connection.exec_driver_sql('UPDATE audit_records SET event = 1')",
        "connection.exec_driver_sql('DELETE FROM audit_records')",
    ],
)
def test_the_lint_finds_each_form(statement):
    assert changes(statement) == [1]


def test_no_code_updates_or_deletes_an_audit_record():
    """The trigger's own SQL names ``UPDATE ON audit_records`` and starts with
    ``CREATE``, so it is no change of a row."""
    found = [
        f"{path.relative_to(REPO_ROOT)}:{line}"
        for path in source_files(*PYTHON)
        for line in (
            getattr(node, "lineno", 0)
            for node in ast.walk(parse(path))
            if _changes_the_table(node)
        )
    ]
    assert found == []
