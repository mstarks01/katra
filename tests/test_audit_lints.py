"""Only the audit writer adds to ``audit_records``, and only the retention
sweep deletes a row of it (ADR 0145). A database trigger refuses each
``UPDATE``; this lint refuses each other ``UPDATE`` or ``DELETE`` in the
source.

The lint reads the syntax of each statement and does no data-flow analysis.
It resolves a local name that an assignment or a ``:=`` binds to the table,
but not a function parameter: ``def drop(table): delete(table)`` with the
table as its argument is no change that it finds."""

from __future__ import annotations

import ast
import re

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import PYTHON, parse, source_files

pytestmark = pytest.mark.lint

#: Each way to name the table in a statement.
_TABLE = "audit_records"

#: SQL that deletes a row of the table, or updates a row of it: the verb and
#: the table name together, so prose that names the table does not match.
_SQL_CHANGE = re.compile(
    rf"\bDELETE\s+FROM\s+[\"\w.]*{_TABLE.upper()}\b"
    rf"|\bUPDATE\s+[\"\w.]*{_TABLE.upper()}\s+SET\b"
)

#: The one function that may delete a row: the retention sweep, by its
#: module and its qualified name.
SWEEP = ("src/katra/audit_records.py", "AuditRecords.sweep_audit")


def _names_the_table(node: ast.AST, aliases: frozenset[str]) -> bool:
    """``audit_records``, ``<anything>.audit_records``, a local name that
    ``aliases`` holds, ``<anything>["audit_records"]``,
    ``getattr(<anything>, "audit_records")``, ``table("audit_records")``, or
    ``(<name> := <one of these>)``."""
    match node:
        case ast.Name(id=name):
            return name == _TABLE or name in aliases
        case ast.Attribute(attr=name):
            return name == _TABLE
        case ast.Subscript(slice=ast.Constant(value=key)):
            return key == _TABLE
        case ast.Call(
            func=ast.Name(id="getattr"), args=[_, ast.Constant(value=key), *_]
        ):
            return key == _TABLE
        case ast.Call(
            func=ast.Name(id="table" | "Table") | ast.Attribute(attr="table" | "Table"),
            args=[ast.Constant(value=key), *_],
        ):
            return key == _TABLE
        case ast.NamedExpr(value=value):
            return _names_the_table(value, aliases)
    return False


def _bound(target: ast.AST, value: ast.AST) -> set[str]:
    """Each name in ``target`` that ``target = value`` binds to the table,
    with a tuple or a list on each side taken element by element."""
    match target, value:
        case ast.Name(id=name), _ if _names_the_table(value, frozenset()):
            return {name}
        case (
            (ast.Tuple(elts=targets) | ast.List(elts=targets)),
            (ast.Tuple(elts=values) | ast.List(elts=values)),
        ) if len(targets) == len(values):
            return set().union(*map(_bound, targets, values))
    return set()


def _aliases(tree: ast.AST) -> frozenset[str]:
    """Each name that an assignment or a ``:=`` in ``tree`` binds to the
    table, as in ``records = t.audit_records``. A name bound to the table
    anywhere in a module counts as the table in the whole module."""
    found: set[str] = set()
    for node in ast.walk(tree):
        match node:
            case ast.Assign(targets=targets, value=value):
                for target in targets:
                    found |= _bound(target, value)
            case ast.AnnAssign(target=target, value=value) if value is not None:
                found |= _bound(target, value)
            case ast.NamedExpr(target=target, value=value):
                found |= _bound(target, value)
    return frozenset(found)


def _folded(node: ast.AST) -> str | None:
    """The text of a string constant, or of a ``+`` of string constants."""
    match node:
        case ast.Constant(value=str(text)):
            return text
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            head, tail = _folded(left), _folded(right)
            if head is not None and tail is not None:
                return head + tail
    return None


def _sql_changes(text: str | None) -> bool:
    """Whether ``text`` is SQL that deletes a row of the table or updates
    it."""
    if text is None:
        return False
    return _SQL_CHANGE.search(text.upper()) is not None


def _changes_the_table(node: ast.AST, aliases: frozenset[str]) -> bool:
    """``update(audit_records)``, ``delete(t.audit_records)``,
    ``delete(table=audit_records)``, ``audit_records.update()`` or
    ``audit_records.delete()``, each with any form that
    :func:`_names_the_table` reads, and SQL text, also a ``+`` of strings,
    that deletes or updates a row of the table. A ``+`` counts only where no
    one part counts, so one statement counts once."""
    match node:
        case ast.Call(
            func=ast.Name(id="update" | "delete")
            | ast.Attribute(attr="update" | "delete"),
            args=args,
            keywords=keywords,
        ) if any(
            _names_the_table(argument, aliases)
            for argument in [*args[:1], *(keyword.value for keyword in keywords)]
        ):
            return True
        case ast.Call(func=ast.Attribute(attr="update" | "delete", value=table)) if (
            _names_the_table(table, aliases)
        ):
            return True
        case ast.Constant():
            return _sql_changes(_folded(node))
        case ast.BinOp(left=left, right=right):
            return _sql_changes(_folded(node)) and not (
                _sql_changes(_folded(left)) or _sql_changes(_folded(right))
            )
    return False


def changes(text: str) -> list[int]:
    """The line of each statement in ``text`` that changes the table."""
    tree = ast.parse(text)
    aliases = _aliases(tree)
    return [
        getattr(node, "lineno", 0)
        for node in ast.walk(tree)
        if _changes_the_table(node, aliases)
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
        "delete(getattr(t, 'audit_records'))",
        "update(METADATA.tables['audit_records'])",
        "delete(table=t.audit_records)",
        "delete(r := t.audit_records)",
        "text('DELETE FROM ' + 'audit_records')",
        "connection.execute(text('WITH x AS (SELECT 1) UPDATE audit_records SET a=1'))",
        "sa.table('audit_records').delete()",
        "delete(getattr(t, 'audit_records', None))",
        "connection.exec_driver_sql('delete from main.audit_records where seq < 3')",
    ],
)
def test_the_lint_finds_each_form(statement):
    assert changes(statement) == [1]


@pytest.mark.parametrize(
    "statement",
    [
        "records = t.audit_records\ndelete(records)",
        "records = audit_records\nrecords.update()",
        "a = b = sql_store.audit_records\nupdate(b)",
        "r, j = t.audit_records, t.jobs\ndelete(r)",
        "(r := t.audit_records)\nr.delete()",
    ],
)
def test_the_lint_finds_a_change_through_a_local_name(statement):
    assert changes(statement) == [2]


@pytest.mark.parametrize(
    "statement",
    [
        "records = t.jobs\ndelete(records)",
        "r, j = t.audit_records, t.jobs\ndelete(j)",
        "CREATE = 'CREATE TRIGGER x BEFORE UPDATE ON audit_records'",
        "raise ValueError('cannot update audit_records here')",
        "log('the sweep may DELETE FROM the audit_records table')",
        "q = 'DELETE FROM jobs WHERE id IN (SELECT seq FROM audit_records)'",
    ],
)
def test_a_name_of_another_table_is_no_change(statement):
    assert changes(statement) == []


def _changes_by_function(tree: ast.Module) -> list[tuple[str, int]]:
    """The qualified name of the function around each statement of ``tree``
    that changes the table, with its line."""
    found: list[tuple[str, int]] = []
    aliases = _aliases(tree)

    def visit(node: ast.AST, names: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = (*names, node.name)
        if _changes_the_table(node, aliases):
            found.append((".".join(names), getattr(node, "lineno", 0)))
        for child in ast.iter_child_nodes(node):
            visit(child, names)

    visit(tree, ())
    return found


def test_the_sweep_is_the_one_delete():
    """The sweep holds a delete, so the exemption names a live statement."""
    path, function = SWEEP
    held = _changes_by_function(parse(REPO_ROOT / path))
    assert [name for name, _ in held] == [function]


@pytest.mark.per_file
def test_no_code_updates_or_deletes_an_audit_record():
    """The trigger's own SQL names ``UPDATE ON audit_records`` and starts with
    ``CREATE``, so it is no change of a row. The retention sweep is the one
    delete (:data:`SWEEP`)."""
    found = [
        f"{relative}:{line}"
        for path in source_files(*PYTHON)
        for relative in [str(path.relative_to(REPO_ROOT))]
        for function, line in _changes_by_function(parse(path))
        if (relative, function) != SWEEP
    ]
    assert found == []
