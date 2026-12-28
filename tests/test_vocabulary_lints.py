"""A constant that enumerates a closed vocabulary, against the type that declares it.

## The pair this reads

A module declares a closed set twice. Once as a ``Literal`` or an ``Enum``,
which is what the type checker reads, and once as a constant the code
iterates, because a type is not a value. ``Outcome`` and ``OUTCOMES``,
``Cause`` and ``CAUSES``, ``VerificationOutcome`` and the exit codes keyed by
it. The second spelling is annotated with the first, which is the author
saying *this enumerates that*, and this lint compares them.

A member added to the type and not to the constant is silent. Whatever iterates
the constant then answers for fewer members, and every test of that constant
agrees with it, because each side is tested against its own expectation. That is
the shape ``docs/agents/code-review.md`` calls one rule with two readers, and the
repair it names is to delete a reader: ``tuple(get_args(TheType))`` needs no
lint at all, and several constants here are already written that way.

Where the constant stays spelled out — an order the type does not carry, a
comment per member — this is the fallback the guide allows: the two are tested
against each other rather than each against itself.

## Found, never listed

The pairs come from the annotations, so a constant written tomorrow is read the
day it lands. Listing them here would be the second reader this exists to
remove.

## A subset is legitimate and says why

Some constants name part of a vocabulary on purpose: the terminal job statuses,
the labels a rule is graded on, the entries that end in a catalog. Each one
carries a ``# partial: <reason>`` comment at its definition, at the end of the
first line or on the line above it. The reason is a property of the subset,
never its name, so it answers for a member nobody has added yet. The lint
refuses a part with no comment, a comment with no reason, a comment on a
constant that holds its whole type, and a comment that marks no constant that
the sweep judges.

## A closed set states its Literal

A module-level constant that code reads as a set, by ``in`` or ``not in``, or
a table that code reads by a key that is not a literal, is a closed set when
its value has one of these shapes. The list is complete: :func:`_shape` counts
these shapes and no other.

- a tuple or set display of members and values unpacked with ``*``, which
  holds a member or unpacks a counted value: ``("a", "b")``,
  ``{"a", *OTHER}``, ``(*COUNTED,)``, ``(A_VAR, module.B_VAR)``;
- a dict display whose keys are members and values unpacked with ``**``,
  which holds a member key or unpacks a counted value: ``{"a": 1, **OTHER}``,
  ``{**COUNTED}``, ``{module.A_VAR: 1, Mode.IAM: 2}``;
- a set comprehension or a dict comprehension;
- ``|``, ``-``, ``&``, ``^`` or ``+`` with a counted operand;
- ``get_args(Kind)``;
- ``dict.fromkeys(...)``;
- ``union``, ``intersection``, ``difference`` or ``symmetric_difference`` on a
  counted receiver or with a counted argument, ``copy()`` of a counted value,
  and ``keys()`` of a counted table;
- ``frozenset``, ``set``, ``tuple`` or ``sorted``, with one argument and no
  keyword, around a counted value, a
  list comprehension, a generator expression or a list display of members;
- ``dict`` or ``MappingProxyType``, with one argument and no keyword, around
  a counted value, a list
  comprehension or a generator expression.

A member is a string literal, or a name or an attribute such as
``module.A_VAR`` or ``Mode.IAM``, which reads a constant. A counted operand,
receiver, argument or value is one of these shapes, or a name that reads a
constant of one, in its own module or through an import.

:func:`test_a_closed_set_states_its_literal` asks each closed set for the
annotation that names its ``Literal``, and the pair check above then holds the
members to the type. A table that is only iterated, or read by literal keys, is
not asked. A set that is open on purpose, such as a fixed list that filters
free text, file names, provider errors or corpus data, or a table keyed by data
or by a registry, is annotated with its plain type, such as ``frozenset[str]``,
``Mapping[int, ...]`` or ``Mapping[type[Element], ...]``.
:func:`_declared_open` reads that annotation as the declaration. A comment at
the definition says why the set is open; no check reads the comment.

Both sweeps leave out :data:`~tests.source_tree.EXPERIMENTS_LEFT_OUT`.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import importlib.util
import re
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from enum import Enum
from pathlib import Path
from types import ModuleType, UnionType
from typing import Any, Literal, NamedTuple, Union, get_args, get_origin

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    declared_subset,
    imports,
    marked_lines,
    module_name,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: Container annotations whose first parameter names the vocabulary. A mapping
#: is included because a table keyed by the vocabulary answers for it exactly as
#: a tuple of its members does -- ``EXIT_CODES`` is one, and a verdict with no
#: exit code raises in the command that reports it.
_CONTAINERS = frozenset({"tuple", "frozenset", "set", "list", "dict", "Mapping"})

#: The origins ``get_origin`` gives a union, written with ``|`` or with ``Union``.
UNIONS = (UnionType, Union)

#: The one spelling of the comment that keeps a part of a closed set.
_PARTIAL = "# partial:"

#: The files that both sweeps read, by module name.
_PATHS = {
    module_name(path): path
    for path in declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)
}


class Pair(NamedTuple):
    """A constant, the members it holds, and the members that its type declares."""

    path: Path
    line: int
    constant: str
    type_name: str
    have: frozenset[object]
    want: frozenset[object]

    @property
    def refusal(self) -> str | None:
        """Why the lint refuses the constant, or None. A constant that holds
        its whole type has no partial comment, and one that holds a part has a
        comment with a reason."""
        reason = marked_lines(self.path, _PARTIAL).get(self.line)
        if self.have == self.want:
            return None if reason is None else "the comment is on a whole set"
        if not self.have < self.want:
            return f"it holds {self.have - self.want}, which its type does not"
        if reason is None:
            return f"it misses {self.want - self.have}, and it has no comment"
        return None if reason else "the comment gives no reason"


def _annotated_vocabularies(paths: Iterable[Path]) -> list[tuple[Path, int, str, str]]:
    """Every ``NAME: container[TheType, ...]`` at a module's top level.

    Read off the annotation rather than named, so the pair a module grows
    tomorrow is covered with no edit here.
    """
    found: list[tuple[Path, int, str, str]] = []
    for path in paths:
        try:
            tree = parse(path)
        except SyntaxError:  # pragma: no cover - the tree parses
            continue
        for node in tree.body:
            if not isinstance(node, ast.AnnAssign):
                continue
            if not isinstance(node.target, ast.Name) or node.value is None:
                continue
            annotation = node.annotation
            if not isinstance(annotation, ast.Subscript):
                continue
            if getattr(annotation.value, "id", "") not in _CONTAINERS:
                continue
            inside = annotation.slice
            first = inside.elts[0] if isinstance(inside, ast.Tuple) else inside
            if not isinstance(first, ast.Name | ast.Attribute):
                continue
            name = ast.unparse(first)
            if name.rpartition(".")[2][0].isupper():
                found.append((path, node.lineno, node.target.id, name))
    return found


def _resolved(module: ModuleType, dotted: str) -> object | None:
    """The object that ``dotted``, such as ``sittings.RowState``, names in
    ``module``, or None."""
    found: object | None = module
    for part in dotted.split("."):
        found = getattr(found, part, None)
    return found


def _module(path: Path) -> ModuleType:
    """The module at ``path``. A CI script sits in no package, so it is loaded
    from its file."""
    if not module_name(path).startswith("."):
        return importlib.import_module(module_name(path))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _literal_members(vocabulary: object) -> tuple[object, ...] | None:
    """The members a ``Literal``, an ``Enum``, or a union of them declares.

    None for any other type.
    """
    if isinstance(vocabulary, type) and issubclass(vocabulary, Enum):
        return tuple(vocabulary)
    if get_origin(vocabulary) is Literal:
        return get_args(vocabulary)
    parts = get_args(vocabulary) if get_origin(vocabulary) in UNIONS else ()
    members = [_literal_members(part) for part in parts]
    if not parts or None in members:
        return None
    return tuple(member for one in members if one for member in one)


def _pairs(paths: Iterable[Path]) -> list[Pair]:
    """Each annotated constant beside the members its type declares.

    Resolved by importing, because the type may be declared in another module
    and an alias is still the same vocabulary. A union of ``Literal`` types,
    such as one vocabulary composed from two, declares the members of all of
    them. A pair whose type is neither is not one of these and is dropped here.
    """
    resolved = []
    for path, line, constant, type_name in _annotated_vocabularies(paths):
        module = _module(path)
        vocabulary = _resolved(module, type_name)
        if not hasattr(module, constant) or vocabulary is None:
            continue
        members = _literal_members(vocabulary)
        if members is None:
            continue
        resolved.append(
            Pair(
                path,
                line,
                constant,
                type_name,
                frozenset(getattr(module, constant)),
                frozenset(members),
            )
        )
    return resolved


PAIRS = _pairs(_PATHS.values())

#: Each constant annotated with a vocabulary, by module and name.
ANNOTATED = {(module_name(pair.path), pair.constant) for pair in PAIRS}


def test_the_sweep_finds_something():
    """Guards the guard: an empty discovery reads exactly like a clean tree."""
    assert len(PAIRS) > 20, (
        f"only {len(PAIRS)} annotated vocabularies found, so the check below"
        " is close to vacuous. The annotation shape it reads has probably moved."
    )


@pytest.mark.parametrize(
    "pair", PAIRS, ids=lambda pair: f"{module_name(pair.path)}-{pair.constant}"
)
def test_a_constant_enumerates_the_type_it_is_annotated_with(pair):
    """The constant and its type name the same members, or a partial comment
    says why the constant holds a part."""
    assert not pair.refusal, (
        f"{pair.path}:{pair.line} {pair.constant} is annotated with"
        f" {pair.type_name}: {pair.refusal}. Hold each member, for example with"
        f" get_args({pair.type_name}), and no partial comment. For a part, write"
        " '# partial: <reason>' on the line above the first line of the"
        " definition, or at the end of that line, also where the value is"
        " computed or spans many lines."
    )


def _stray_comments(paths: Iterable[Path], pairs: Iterable[Pair]) -> list[str]:
    """Each line that a partial comment marks and that starts no constant of
    ``pairs``."""
    starts = {(pair.path, pair.line) for pair in pairs}
    return [
        f"{path}:{line}"
        for path in paths
        for line in marked_lines(path, _PARTIAL)
        if (path, line) not in starts
    ]


def test_each_partial_comment_marks_a_constant_that_the_sweep_judges():
    """A partial comment anywhere else states a reason that no check reads."""
    stray = _stray_comments(_PATHS.values(), PAIRS)

    assert not stray, (
        f"a partial comment marks {stray}, where no constant annotated with a"
        " Literal or an Enum starts. Put it on the line above the first line of"
        " the definition, or at the end of that line, or remove it."
    )


def test_an_enum_declares_its_members():
    """Positive check on the types, on the shape that got through: a table
    keyed by an ``Enum``, such as ``CREDENTIALS`` by ``CredentialMode``, or by
    a union of an ``Enum`` and a ``Literal``, such as ``FAILURE_WORDS`` by
    ``JobFailureKind``, is held to the members of each."""

    class Mode(Enum):
        A = "a"
        B = "b"

    assert _literal_members(Mode) == (Mode.A, Mode.B)
    assert _literal_members(Mode | Literal["c"]) == (Mode.A, Mode.B, "c")
    assert ("katra.gcs_objects", "CREDENTIALS") in ANNOTATED
    assert ("webapp.page_words", "FAILURE_WORDS") in ANNOTATED


def _planted(tmp_path: Path, monkeypatch, definition: str) -> tuple[Path, list[Pair]]:
    """A module with a type of two members and ``definition``, and its pairs."""
    monkeypatch.setattr("tests.source_tree.REPO_ROOT", tmp_path)
    path = tmp_path / ".planted" / "planted.py"
    path.parent.mkdir()
    path.write_text(
        "from typing import Literal, get_args\n\n"
        f'Kind = Literal["a", "b"]\n{definition}\n',
        encoding="utf-8",
    )
    return path, _pairs([path])


@pytest.mark.parametrize(
    ("definition", "refusal"),
    [
        ('KINDS: tuple[Kind, ...] = ("a",)', "it has no comment"),
        ('# partial:\nKINDS: tuple[Kind, ...] = ("a",)', "gives no reason"),
        ('KINDS: tuple[Kind, ...] = ("a",)  # partial:  ', "gives no reason"),
        ("# partial: a reason\nKINDS: tuple[Kind, ...] = get_args(Kind)", "whole set"),
        ('# partial: a reason\nKINDS: tuple[Kind, ...] = ("a", "c")', "it holds"),
        ('# partial: a reason\nKINDS: tuple[Kind, ...] = ("a",)', None),
        ('KINDS: tuple[Kind, ...] = (  # partial: a reason\n    "a",\n)', None),
    ],
)
def test_a_planted_part_needs_a_comment_with_a_reason(
    tmp_path, monkeypatch, definition, refusal
):
    """A part passes only with a reason in the comment, a whole set only with
    no comment, and a member from outside the type with neither."""
    path, [pair] = _planted(tmp_path, monkeypatch, definition)

    assert refusal in pair.refusal if refusal else pair.refusal is None
    assert _stray_comments([path], [pair]) == []


@pytest.mark.parametrize(
    "definition",
    [
        '# partial: a reason\n\nKINDS: tuple[Kind, ...] = ("a", "b")',
        'KINDS: tuple[Kind, ...] = (\n    # partial: a reason\n    "a",\n    "b",\n)',
        '# partial: a reason\nWORDS: tuple[str, ...] = ("a",)',
    ],
    ids=["above a blank line", "inside the value", "on a plain type"],
)
def test_a_partial_comment_that_marks_no_judged_constant_is_refused(
    tmp_path, monkeypatch, definition
):
    """A partial comment has to mark the first line of a judged constant."""
    path, pairs = _planted(tmp_path, monkeypatch, definition)

    assert len(_stray_comments([path], pairs)) == 1


# A closed set states its Literal ("The classes that come back in fixes" in
# docs/agents/code-review.md).

#: The calls that build a set from their one argument.
_SET_CALLS = frozenset({"frozenset", "set", "sorted", "tuple"})

#: The set methods that build a set from the receiver and the arguments.
_SET_METHODS = frozenset(
    {"difference", "intersection", "symmetric_difference", "union"}
)

#: The calls that build a table from their one argument.
_TABLE_CALLS = frozenset({"dict", "MappingProxyType"})

#: What a module-level constant built as a closed set is: a ``set`` of members
#: (a tuple, a set, a frozenset or a sorted list), or a ``table`` keyed by them
#: (a dict or a read-only view of one).
Shape = Literal["set", "table"]

#: A module's dotted name and its parsed tree.
ModuleTree = tuple[str, ast.Module]


def _string(node: ast.expr | None) -> bool:
    """Whether ``node`` is a string literal."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _member(node: ast.expr | None) -> bool:
    """Whether ``node`` is a member of a display: a string literal, or a name
    or an attribute that reads a constant."""
    return _string(node) or isinstance(node, ast.Name | ast.Attribute)


def _members(nodes: Sequence[ast.expr | None]) -> bool:
    """Whether ``nodes`` is one member or more."""
    return bool(nodes) and all(_member(node) for node in nodes)


def _is_counted_display(
    members: Sequence[ast.expr], known: Callable[[ast.expr], Shape | None]
) -> bool:
    """Whether ``members`` are the members of a counted display: each a member
    or an unpacked value, and one at least a member or an unpacked counted
    value."""
    unpacked = [member.value for member in members if isinstance(member, ast.Starred)]
    literal = [member for member in members if not isinstance(member, ast.Starred)]
    return all(_member(member) for member in literal) and (
        bool(literal) or any(_operand_shape(one, known) for one in unpacked)
    )


def _shape(value: ast.expr, known: Callable[[ast.expr], Shape | None]) -> Shape | None:
    """The shape of ``value`` when it is one of the shapes the module docstring
    lists, or None. ``known`` gives the shape of a constant a name reads."""
    match value:
        case ast.Dict(keys=keys, values=values) if _is_counted_display(
            [
                key if key else ast.Starred(one)
                for key, one in zip(keys, values, strict=True)
            ],
            known,
        ):
            return "table"
        case ast.Tuple(elts=members) | ast.Set(elts=members) if _is_counted_display(
            members, known
        ):
            return "set"
        case ast.SetComp():
            return "set"
        case ast.DictComp():
            return "table"
        case ast.BinOp(
            left=left,
            op=ast.BitOr() | ast.Sub() | ast.BitAnd() | ast.BitXor() | ast.Add(),
            right=right,
        ):
            return _operand_shape(left, known) or _operand_shape(right, known)
        case ast.Call(func=ast.Name(id="get_args"), args=[_]):
            return "set"
        case ast.Call(func=ast.Attribute(value=ast.Name(id="dict"), attr="fromkeys")):
            return "table"
        case ast.Call(func=ast.Attribute(value=receiver, attr="copy"), args=[]):
            return _operand_shape(receiver, known)
        case ast.Call(func=ast.Attribute(value=receiver, attr="keys"), args=[]) if (
            _operand_shape(receiver, known) == "table"
        ):
            return "set"
        case ast.Call(func=ast.Attribute(value=receiver, attr=method), args=others) if (
            method in _SET_METHODS
            and any(_operand_shape(one, known) for one in (receiver, *others))
        ):
            return "set"
        case ast.Call(func=ast.Name(id=call), args=[member], keywords=[]) if (
            call in _SET_CALLS | _TABLE_CALLS
        ):
            built = _operand_shape(member, known) or (
                isinstance(member, ast.ListComp | ast.GeneratorExp)
                or call in _SET_CALLS
                and isinstance(member, ast.List)
                and _members(member.elts)
            )
            if built:
                return "set" if call in _SET_CALLS else "table"
    return None


def _operand_shape(
    value: ast.expr, known: Callable[[ast.expr], Shape | None]
) -> Shape | None:
    """The shape of an operand of an operator, a method or a call: a listed
    shape, or a name that reads a constant of one."""
    if isinstance(value, ast.Name | ast.Attribute):
        return known(value)
    return _shape(value, known)


def _set_constants(modules: Sequence[ModuleTree]) -> dict[tuple[str, str], Shape]:
    """Every module-level constant built as a closed set, by module and name.

    A constant built from another, in its own module or through an import, is
    found on the pass after that one, so the sweep repeats until a pass adds
    nothing.
    """
    found: dict[tuple[str, str], Shape] = {}
    grown = True
    while grown:
        grown = False
        for module, tree in modules:
            bound = imports(tree)

            def known(node: ast.expr) -> Shape | None:
                key = _referent(node, module, bound, found)  # noqa: B023
                return found.get(key) if key else None

            for node in tree.body:
                match node:
                    case (
                        ast.Assign(targets=[ast.Name(id=name)], value=value)
                        | ast.AnnAssign(
                            target=ast.Name(id=name), value=ast.expr() as value
                        )
                    ) if (module, name) not in found:
                        if shape := _shape(value, known):
                            found[(module, name)] = shape
                            grown = True
    return found


def _referent(
    node: ast.expr,
    module: str,
    bound: Mapping[str, str],
    constants: Container[tuple[str, str]],
) -> tuple[str, str] | None:
    """The module and the name of the constant ``node`` reads, or None."""
    match node:
        case ast.Name(id=name) if (module, name) in constants:
            return (module, name)
        case ast.Name(id=name) if name in bound:
            source, _, constant = bound[name].rpartition(".")
            return (source, constant)
        case ast.Attribute(value=ast.Name(id=name), attr=constant) if name in bound:
            return (bound[name], constant)
    return None


def _set_reads(
    modules: Iterable[ModuleTree], constants: Mapping[tuple[str, str], Shape]
) -> set[tuple[str, str]]:
    """Each constant of ``constants`` that code reads as a set: by ``in`` or
    ``not in``, or a table by a key that is not a literal."""
    read: set[tuple[str, str]] = set()
    for module, tree in modules:
        bound = imports(tree)
        for node in ast.walk(tree):
            match node:
                case ast.Compare(ops=ops, comparators=rights):
                    asked = [
                        right
                        for op, right in zip(ops, rights, strict=True)
                        if isinstance(op, ast.In | ast.NotIn)
                    ]
                    shapes: tuple[Shape, ...] = ("set", "table")
                case ast.Subscript(value=table, slice=key) if not isinstance(
                    key, ast.Constant
                ):
                    asked, shapes = [table], ("table",)
                case ast.Call(
                    func=ast.Attribute(value=table, attr="get"), args=[key, *_]
                ) if not isinstance(key, ast.Constant):
                    asked, shapes = [table], ("table",)
                case _:
                    continue
            for one in asked:
                found = _referent(one, module, bound, constants)
                if found and constants.get(found) in shapes:
                    read.add(found)
    return read


def _plain(node: ast.expr, module: ModuleType | None) -> bool:
    """Whether ``node`` names a plain type: a class that is no ``Enum``, no
    ``object`` and no ``Any``, such as ``str``, ``int`` or
    ``ipaddress.IPv4Address``, the ``type`` of a class, or a union of plain
    types. ``module`` resolves a name that is no builtin."""
    match node:
        case ast.BinOp(left=left, op=ast.BitOr(), right=right):
            return _plain(left, module) and _plain(right, module)
        case ast.Subscript(value=ast.Name(id="type"), slice=inside):
            return _plain(inside, module)
        case ast.Name(id=name) if hasattr(builtins, name):
            kind = getattr(builtins, name)
        case ast.Name() | ast.Attribute() if module is not None:
            kind = _resolved(module, ast.unparse(node))
        case _:
            return False
    return _plain_kind(kind)


def _plain_kind(kind: object) -> bool:
    """Whether ``kind`` is a class that is no ``Enum``, no ``object`` and no
    ``Any``, or a union of such classes."""
    if get_origin(kind) in UNIONS:
        return all(_plain_kind(part) for part in get_args(kind))
    return (
        isinstance(kind, type)
        and not issubclass(kind, Enum)
        and kind not in (object, Any)
    )


def _declared_open(
    modules: Iterable[ModuleTree], load: Callable[[str], ModuleType | None]
) -> set[tuple[str, str]]:
    """Each module-level constant annotated as a container of a plain type,
    such as ``frozenset[str]``: a set that is open on purpose. ``load`` gives
    the module that resolves a name of the annotation."""
    found: set[tuple[str, str]] = set()
    for module, tree in modules:
        for node in tree.body:
            match node:
                case ast.AnnAssign(
                    target=ast.Name(id=name),
                    annotation=ast.Subscript(
                        value=ast.Name(id=container), slice=inside
                    ),
                ) if container in _CONTAINERS:
                    first = inside.elts[0] if isinstance(inside, ast.Tuple) else inside
                    if _plain(first, load(module)):
                        found.add((module, name))
    return found


TREES = [(module, parse(path)) for module, path in _PATHS.items()]
CONSTANTS = _set_constants(TREES)
READ_AS_SETS = _set_reads(TREES, CONSTANTS)
#: The modules of each constant read as a set that no Literal annotates.
_UNPAIRED = {module for module, _ in READ_AS_SETS - ANNOTATED}
#: Each constant annotated as an open set, in those modules.
DECLARED_OPEN = _declared_open(
    [(module, tree) for module, tree in TREES if module in _UNPAIRED],
    lambda module: _module(_PATHS[module]),
)


def test_the_closed_set_sweep_finds_something():
    """Guards the guard: an empty discovery reads exactly like a clean tree."""
    assert len(READ_AS_SETS) > 50, (
        f"only {len(READ_AS_SETS)} constants read as sets found, so the check"
        " below is close to vacuous. The shape it reads has probably moved."
    )


def test_a_closed_set_states_its_literal():
    """Each constant that code reads as a set is annotated with its Literal.

    A set that code reads by membership or by a key is a vocabulary, and the
    ``Literal`` lets the type checker refuse a member it does not hold. The
    annotation is the claim
    :func:`test_a_constant_enumerates_the_type_it_is_annotated_with` holds
    to the members.
    """
    bare = sorted(READ_AS_SETS - ANNOTATED - DECLARED_OPEN)

    assert not bare, (
        f"{bare} are read as sets and carry no Literal. Annotate each with the"
        " Literal of its members, such as tuple[Kind, ...] = get_args(Kind) or"
        " dict[Kind, ...], or, for a set that is open on purpose, with its plain"
        " type, such as frozenset[str], and say why at the definition."
    )


def _literal_sets(modules: Iterable[ModuleTree]) -> list[frozenset[object]]:
    """The members of each vocabulary that ``modules`` define at module level:
    each ``Literal``, ``Enum`` and union of them that :func:`_literal_members`
    reads. An ``Enum`` member counts by its value too."""
    found: list[frozenset[object]] = []
    for module, tree in modules:
        names = []
        for node in tree.body:
            match node:
                case (
                    ast.ClassDef(name=name)
                    | ast.Assign(
                        targets=[ast.Name(id=name)], value=ast.Subscript() | ast.BinOp()
                    )
                ):
                    names.append(name)
        if names:
            loaded = _module(_PATHS[module])
            for name in names:
                members = _literal_members(getattr(loaded, name, None))
                if members:
                    found.append(
                        frozenset(getattr(one, "value", one) for one in members)
                        | frozenset(members)
                    )
    return found


def test_an_open_set_is_no_part_of_a_literal():
    """A set that code reads by membership and that is annotated as open holds
    a member that no ``Literal``, ``Enum`` or union of them in the tree holds
    with the others. A set that one of them holds whole is closed, and states
    its type."""
    literals = _literal_sets(TREES)
    closed = sorted(
        (module, name)
        for module, name in READ_AS_SETS & DECLARED_OPEN
        if any(
            frozenset(getattr(_module(_PATHS[module]), name)) <= one for one in literals
        )
    )

    assert not closed, (
        f"{closed} are annotated as open, and one Literal, Enum or union of them"
        " holds each"
    )


_OPEN = """
WORDS = frozenset({"a", "b"})
OPEN_WORDS: frozenset[str] = frozenset({"a", "b"})
ANY_WORDS: frozenset[Any] = frozenset({"a", "b"})
ANY_TYPES: frozenset[type[Any]] = frozenset({int})
OBJECT_WORDS: frozenset[object] = frozenset({"a", "b"})


def use(name):
    return (
        name in WORDS,
        name in OPEN_WORDS,
        name in ANY_WORDS,
        name in ANY_TYPES,
        name in OBJECT_WORDS,
    )
"""


def test_an_annotation_of_a_plain_type_declares_a_set_open():
    """A set of words read by ``in`` and annotated ``frozenset[str]`` is open,
    and one with no annotation, or annotated with ``Any`` or ``object``, is
    not."""
    trees = [("control", ast.parse(_OPEN))]
    read = _set_reads(trees, _set_constants(trees))
    typing_module = importlib.import_module("typing")

    assert read - _declared_open(trees, lambda module: typing_module) == {
        ("control", "WORDS"),
        ("control", "ANY_WORDS"),
        ("control", "ANY_TYPES"),
        ("control", "OBJECT_WORDS"),
    }


_CONTROL = """
from typing import Literal, get_args

Kind = Literal["a", "b"]
KINDS: tuple[Kind, ...] = get_args(Kind)
CHECKED = frozenset({"a", "b"})
KEYED = {"a": 1, "b": 2}
ITERATED = ("a", "b")
BY_LITERAL = {"a": 1}
NUMBERS = frozenset({1, 2})


def use(name, index):
    for one in ITERATED:
        pass
    return name in CHECKED, KEYED[name], BY_LITERAL["a"], ITERATED[index], 1 in NUMBERS
"""

_IMPORTER = """
import control
from control import BY_LITERAL, ITERATED


def use(name):
    return name not in ITERATED, BY_LITERAL.get(name), control.KEYED.get(name)
"""


def test_the_sweep_reads_membership_and_variable_keys_only():
    """A set read by ``in``, and a table read by a variable key, are found. A
    set only iterated or indexed, a table read by a literal key, and a set of
    numbers are not."""
    trees = [("control", ast.parse(_CONTROL))]

    assert _set_reads(trees, _set_constants(trees)) == {
        ("control", "CHECKED"),
        ("control", "KEYED"),
    }


def test_the_sweep_follows_an_import():
    """A read in another module, through either form of import, is found."""
    trees = [("control", ast.parse(_CONTROL)), ("user", ast.parse(_IMPORTER))]

    assert _set_reads(trees, _set_constants(trees)) == {
        ("control", "CHECKED"),
        ("control", "KEYED"),
        ("control", "ITERATED"),
        ("control", "BY_LITERAL"),
    }


_SHAPES = """
from types import MappingProxyType
from typing import Literal, get_args

from control import CHECKED

Kind = Literal["a", "b"]
BASE = frozenset({"a"})
TABLE = {"a": 1}
SET_COMPREHENSION = {kind for kind in get_args(Kind)}
DICT_COMPREHENSION = {kind: 1 for kind in get_args(Kind)}
FROM_A_LIST = tuple([kind for kind in get_args(Kind)])
FROM_A_GENERATOR = frozenset(kind for kind in get_args(Kind))
UNION = BASE | {"b"}
DIFFERENCE = BASE - CHECKED
INTERSECTION = BASE & CHECKED
SYMMETRIC = BASE ^ CHECKED
JOINED = ("a",) + ("b",)
PROXY = MappingProxyType(TABLE)
PROXY_OF_A_COMPREHENSION = MappingProxyType({kind: 1 for kind in get_args(Kind)})
TABLE_COPY = dict(TABLE)
IMPORTED_COPY = frozenset(CHECKED)
ARGS = get_args(Kind)
SET_OF_ARGS = frozenset(get_args(Kind))
METHOD = BASE.union(CHECKED)
COPY = BASE.copy()
KEYS = frozenset(TABLE.keys())
STARRED = (*BASE, "c")
UNPACKED = {**TABLE, "c": 2}
SORTED = sorted(BASE)
FROM_KEYS = dict.fromkeys(BASE)
NUMBERS = 1 | 2
UNION_TYPE = str | None
SUM = 1 + 2
ALIAS = BASE
SORTED_CALL = sorted(load())
FROZEN_CALL = frozenset(load())
UNPACKED_CALL = (*load(),)
UNPACKED_TABLE_CALL = {**load()}
LITERAL_AND_CALL = ("a", *load())
UNPACKED_ONLY = (*BASE,)
UNPACKED_TABLE_ONLY = {**TABLE}
SET_CALL = set(BASE)
DIFFERENCE_METHOD = BASE.difference(CHECKED)
INTERSECTION_METHOD = BASE.intersection(CHECKED)
SYMMETRIC_METHOD = BASE.symmetric_difference(CHECKED)
SORTED_LIST = sorted(["b", "a"])
TABLE_OF_A_LIST_COMPREHENSION = dict([(kind, 1) for kind in get_args(Kind)])
TABLE_OF_A_GENERATOR = dict((kind, 1) for kind in get_args(Kind))
SORTED_WITH_A_KEYWORD = sorted(BASE, reverse=True)
MIXED_LITERALS = ("a", 1)
NAME_KEYED = {NAME: 1}
ATTRIBUTE_KEYED = {module.A_VAR: 1, Mode.IAM: 2}
NAME_SET = (A_VAR, module.B_VAR)
NAME_LIST = sorted([A_VAR, "b"])
CALL_KEYED = {load(): 1}
EMPTY = ()
KEYS_OF_A_SET = frozenset(BASE.keys())
UNION_OF_AN_UNKNOWN = load().union(BASE)
TABLE_OF_A_LIST = dict(["a", "b"])
"""


def test_the_sweep_counts_every_listed_shape_and_no_other():
    """Each shape the module docstring lists is found, with its shape. An
    integer or type operator, a bare name, a call or a display around an
    unknown value, ``dict`` around a list display, a call with a keyword, a
    display with a literal that is no string or a key that is a call, an
    empty display and ``keys()`` of a set are not. A name or an attribute
    member counts, as a string literal does. ``shapes`` comes first, so a
    name it imports is found on the second pass."""
    trees = [("shapes", ast.parse(_SHAPES)), ("control", ast.parse(_CONTROL))]
    found = {
        name: shape
        for (module, name), shape in _set_constants(trees).items()
        if module == "shapes"
    }

    tables = {"TABLE", "DICT_COMPREHENSION", "PROXY", "PROXY_OF_A_COMPREHENSION"}
    tables |= {"TABLE_COPY", "UNPACKED", "FROM_KEYS", "UNPACKED_TABLE_ONLY"}
    tables |= {"TABLE_OF_A_LIST_COMPREHENSION", "TABLE_OF_A_GENERATOR"}
    tables |= {"NAME_KEYED", "ATTRIBUTE_KEYED"}
    sets = {"BASE", "SET_COMPREHENSION", "FROM_A_LIST", "FROM_A_GENERATOR"}
    sets |= {"UNION", "DIFFERENCE", "INTERSECTION", "SYMMETRIC", "JOINED"}
    sets |= {"IMPORTED_COPY", "ARGS", "SET_OF_ARGS", "METHOD", "COPY", "KEYS"}
    sets |= {"STARRED", "SORTED", "LITERAL_AND_CALL", "UNPACKED_ONLY", "SET_CALL"}
    sets |= {"DIFFERENCE_METHOD", "INTERSECTION_METHOD", "SYMMETRIC_METHOD"}
    sets |= {"SORTED_LIST", "UNION_OF_AN_UNKNOWN", "NAME_SET", "NAME_LIST"}
    assert found == dict.fromkeys(tables, "table") | dict.fromkeys(sets, "set")


# A claim of review needs the field that records it (docs/agents/provenance.md).

#: A sentence that says the maintainer reviews, or reviewed, a text.
_REVIEW_CLAIM = re.compile(r"\bthe maintainer review(?:s|ed)\b", re.IGNORECASE)

#: The names of a field that records who reviewed a row.
_REVIEW_FIELDS = frozenset({"reviewed_by", "REVIEWED_BY"})


def _defines_a_review_field(tree: ast.Module) -> bool:
    """Whether ``tree`` declares a field or a constant named in
    :data:`_REVIEW_FIELDS`."""
    return any(
        (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name))
        and node.target.id in _REVIEW_FIELDS
        or isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id in _REVIEW_FIELDS
            for target in node.targets
        )
        for node in ast.walk(tree)
    )


def test_a_review_claim_sits_beside_the_field_that_records_it():
    """A file that says the maintainer reviews its text defines ``reviewed_by``.

    A sentence is true only while somebody remembers it; a field that names
    the reviewer, or ``None``, is a value the code can count.
    """
    claims = [
        path
        for path in source_files(*PYTHON)
        if _REVIEW_CLAIM.search(path.read_text(encoding="utf-8"))
    ]
    assert claims, "no review claim found; the sentence shape has probably moved"
    unrecorded = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in claims
        if not _defines_a_review_field(parse(path))
    )
    assert not unrecorded, (
        f"{unrecorded} say the maintainer reviews a text and define no"
        " reviewed_by or REVIEWED_BY field; record the review in a field, or"
        " remove the sentence"
    )
