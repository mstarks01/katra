"""Rules that one function reads, and the lints that find a second reader.

Each lint walks the Python the project runs, the named set
:data:`tests.source_tree.PYTHON`, for the expression that applies a rule, and
names each function that holds it. Every function but
the one reader calls that reader (``docs/agents/one-rule-one-reader.md``). A
function that applies the rule for another reason is declared with that
reason, and a second test fails when the declaration stops being live.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import cache, partial
from itertools import pairwise
from pathlib import Path
from typing import Literal, TypeGuard, get_args

import pytest

from evals.harness.critic_replay import UNRULED
from evals.harness.critic_yield import FATES, OMITTED
from evals.harness.paths import REPO_ROOT
from evals.harness.prices import UnitPrices
from katra import graph_state
from katra.analysis import CONTROL_ATTRIBUTES
from katra.authorization import PERMISSIONS
from katra.brand import BRAND_NAME_VAR, LOGO_ROW
from katra.claims import UNKNOWN_KEY_FIELDS, DropCause, Ruling
from katra.config_files import RETIRED_PREFIX, SECRET_FILE_SUFFIX
from katra.framework_config import CARRIED_VAR
from katra.graph_state import PARKED_QUOTES_CHECKED, STATE_SOURCE_TEXTS
from katra.objects import GCS_KEY_FILE_VAR, OBJECT_CREDENTIALS_VAR, S3_KEY_FILES
from katra.offline import OFFLINE_ENV
from katra.secret_key import GENERATED_KEY_NAME
from katra.sql_store import DIGEST_COLUMNS
from katra.system_model import (
    EXCERPT_REPAIRS_FIELD,
    ZONE_ATTRIBUTE,
    ElementSourceField,
)
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    SHORTEST_REASON,
    TESTS,
    declared_subset,
    imports,
    in_scope,
    module_name,
    parse,
    source_file,
    source_files,
)
from tests.test_five_class_read import HELD_ROWS
from webapp.page_words import READ_FROM_AN_IMAGE

pytestmark = pytest.mark.lint

#: A site: the file, relative to the repository root, and the enclosing
#: function, or :data:`MODULE_OWNER`.
Site = tuple[str, str]

#: The function part of a site at the module level of its file.
MODULE_OWNER = "<module>"


#: The files each lint walks.
FILES = declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)


def _sites(
    match: Callable[[ast.AST], bool], files: Iterable[Path] = FILES
) -> list[Site]:
    """Each site in ``files`` that holds a node ``match`` accepts, once."""
    return sorted(
        {
            (path.relative_to(REPO_ROOT).as_posix(), function)
            for path in files
            for node, function in _nodes(path)
            if match(node)
        }
    )


@cache
def _nodes(path: Path) -> tuple[tuple[ast.AST, str], ...]:
    """Each node of the module at ``path`` with the function that holds it,
    walked once per session."""
    return tuple(_walk(parse(path), MODULE_OWNER))


def _walk(node: ast.AST, function: str) -> Iterator[tuple[ast.AST, str]]:
    for child in ast.iter_child_nodes(node):
        inner = function
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            inner = child.name
        yield child, inner
        yield from _walk(child, inner)


def _function_called(node: ast.Call) -> str | None:
    """The name that ``node`` calls, as a function or as a method."""
    match node.func:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
    return None


def _calls(node: ast.AST, name: str) -> TypeGuard[ast.Call]:
    """Whether ``node`` calls ``name``, as a function or as a method."""
    return isinstance(node, ast.Call) and _function_called(node) == name


def _apart_from(
    match: Callable[[ast.AST], bool], mentions: Callable[[ast.AST], Iterable[ast.AST]]
) -> Callable[[ast.AST], bool]:
    """``match`` without each node that ``mentions`` gives for a node of
    :data:`FILES`: a node that names the input of a rule and cannot apply it."""

    @cache
    def left_out() -> frozenset[int]:
        return frozenset(
            id(mention)
            for path in FILES
            for node, _ in _nodes(path)
            for mention in mentions(node)
        )

    return lambda node: match(node) and id(node) not in left_out()


#: The methods of a logger that write one line and give no value.
_LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})


def _logged(node: ast.AST) -> Iterable[ast.AST]:
    """The arguments of a statement that only writes a log line. A call of
    ``logger`` whose result is used gives none."""
    match node:
        case ast.Expr(
            value=ast.Call(
                func=ast.Attribute(value=ast.Name(id="logger"), attr=method), args=args
            )
        ) if method in _LOG_METHODS:
            return args
    return ()


def _defined(node: ast.AST, constant: str, module: str) -> Iterable[ast.AST]:
    """The value of the assignment that defines ``constant`` in ``module``. A
    definition in another module is a second source, so it stays a match."""
    match node:
        case ast.Assign(targets=[ast.Name(id=name)], value=value):
            if name == constant and node in parse(REPO_ROOT / module).body:
                return [value]
    return ()


def _is_name(node: ast.AST, *names: str) -> bool:
    return isinstance(node, ast.Name) and node.id in names


def test_each_store_choice_has_one_reader():
    """Only ``job_store_name`` and ``object_store_name`` choose a store row."""

    def chooses(table: str) -> Callable[[ast.AST], bool]:
        return lambda node: (
            _calls(node, "closed_setting")
            and len(node.args) >= 3
            and _is_name(node.args[2], table)
        )

    assert _sites(chooses("JOB_STORES")) == [
        ("src/katra/store_backends.py", "job_store_name")
    ]
    assert _sites(chooses("OBJECT_STORES")) == [
        ("src/katra/objects.py", "object_store_name")
    ]


def test_a_case_s_requirement_records_have_one_filter():
    """Only ``GoldenCase.requirement_records`` picks a case's catalog-keyed
    records out of its reference set; every other reader calls it."""

    def names_the_record(node: ast.AST) -> bool:
        return _is_name(node, "ReferenceRequirement") or (
            isinstance(node, ast.Attribute) and node.attr == "ReferenceRequirement"
        )

    def picks(node: ast.AST) -> bool:
        if not (_calls(node, "isinstance") and len(node.args) == 2):
            return False
        kinds = node.args[1]
        if isinstance(kinds, ast.Tuple):
            return any(names_the_record(kind) for kind in kinds.elts)
        return names_the_record(kinds)

    assert _sites(picks, (*FILES, *source_files(*TESTS))) == [
        ("evals/harness/reference.py", "requirement_records")
    ]


#: Each entry point that prints a configuration refusal itself, beside
#: ``refuse_entry``, with the reason: it loads no corpus.
CONFIG_REFUSERS: dict[Site, str] = {
    ("evals/critic_review/__main__.py", "main"): "it reads the tiers and no corpus",
    ("src/katra/migrations/__main__.py", "main"): (
        "it reads the database settings and no corpus"
    ),
}


def test_an_entry_point_refusal_has_one_printer():
    """Only ``refuse_entry`` prints the refusal of a corpus that does not
    load. Each entry point that loads the corpus catches ``ENTRY_ERRORS`` and
    returns it, so the pair of refusals is written once."""
    assert _sites(lambda node: _calls(node, "corpus_refusal")) == [
        ("evals/harness/entry_refusal.py", "refuse_entry")
    ]
    assert _sites(lambda node: _calls(node, "config_refusal")) == sorted(
        [("evals/harness/entry_refusal.py", "refuse_entry"), *CONFIG_REFUSERS]
    )


def _variable_definitions(path: Path) -> list[ast.expr]:
    """The value of each module-level ``*_VAR`` assignment in ``path``."""
    found = []
    for node in parse(path).body:
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ) if name.endswith("_VAR"):
                found.append(value)
    return found


def _variable_names() -> set[str]:
    """The value of each module-level ``*_VAR`` constant. The module is
    imported, because a value can be an f-string over a prefix."""
    names = set()
    for path in FILES:
        if not _variable_definitions(path):
            continue
        parts = path.relative_to(REPO_ROOT).with_suffix("").parts
        module = importlib.import_module(
            ".".join(parts[1:] if parts[0] == "src" else parts)
        )
        names |= {
            value
            for name, value in vars(module).items()
            if name.endswith("_VAR") and isinstance(value, str)
        }
    return names


def _docstrings(tree: ast.Module) -> set[int]:
    """The id of each docstring node in ``tree``: prose, which a lint of code
    does not read."""
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }


def test_each_variable_name_is_spelled_once():
    """A string spells the name of an environment variable only in the
    ``*_VAR`` constant that holds it. A message and a table read the constant,
    so a rename moves every site. A docstring is prose and is not read."""
    names = _variable_names()
    assert "KATRA_OBJECT_STORE" in names
    spelled = re.compile(
        r"\b(?:"
        + "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
        + r")\b"
    )
    sites = []
    for path in FILES:
        tree = parse(path)
        skipped = _docstrings(tree) | {id(node) for node in _variable_definitions(path)}
        sites += [
            f"{path.relative_to(REPO_ROOT).as_posix()}:{node.lineno}: {node.value!r}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skipped
            and spelled.search(node.value)
        ]
    assert not sites


#: A string that names an XDG base directory or the home directory default
#: of one: an ``XDG_`` variable, or a ``.config`` or ``.local`` path part.
_XDG_PLACE = re.compile(r"^XDG_|(?:^|[/~])\.(?:config|local)(?:/|$)")


def test_an_xdg_variable_has_one_reader():
    """Only ``XDG_BASES`` names an XDG base directory variable or its default
    in the home directory, and each call of ``xdg_dir`` names a row of it."""
    from katra import config_files

    sites = []
    for path in FILES:
        tree = parse(path)
        skipped = _docstrings(tree)
        if path == Path(config_files.__file__):
            skipped |= {
                id(part)
                for node in ast.walk(tree)
                if isinstance(node, ast.AnnAssign)
                and _is_name(node.target, "XDG_BASES")
                for part in ast.walk(node)
            }
        sites += [
            f"{path.relative_to(REPO_ROOT).as_posix()}:{node.lineno}"
            for node in ast.walk(tree)
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _XDG_PLACE.search(node.value)
                and id(node) not in skipped
            )
            or (
                _calls(node, "xdg_dir")
                and not (
                    len(node.args) == 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in config_files.XDG_BASES
                )
            )
        ]
    assert not sites


def test_the_store_defaults_have_one_merge():
    """Only ``with_store_defaults`` lays an env over the app's store defaults."""

    def merges(node: ast.AST) -> bool:
        return isinstance(node, ast.Dict) and any(
            key is None
            and isinstance(value, ast.Call)
            and _is_name(value.func, "store_defaults")
            for key, value in zip(node.keys, node.values, strict=True)
        )

    assert _sites(merges) == [("webapp/settings_view.py", "with_store_defaults")]


#: Each function that strips ``_FILE`` from a variable that names no key, and
#: why it cannot ask ``refused_var``.
NOT_A_KEY: dict[Site, str] = {
    ("webapp/settings_page.py", "_deployment_settings"): (
        "the label of every store variable, KATRA_DATABASE_CA_FILE among"
        " them, which names a CA certificate and no key"
    ),
}


def _strips_file_suffix(node: ast.AST) -> bool:
    if not (_calls(node, "removesuffix") and len(node.args) == 1):
        return False
    [suffix] = node.args
    return _names_the_key(suffix, "SECRET_FILE_SUFFIX", SECRET_FILE_SUFFIX)


def test_the_file_suffix_of_a_key_variable_has_one_reader():
    """Only ``refused_var`` strips the suffix of a key variable."""
    readers = set(_sites(_strips_file_suffix)) - NOT_A_KEY.keys()
    assert readers == {("src/katra/config_files.py", "refused_var")}


def test_each_declared_site_still_strips():
    assert NOT_A_KEY.keys() <= set(_sites(_strips_file_suffix))


def _held(node: ast.AST, match: Callable[[ast.AST], bool]) -> bool:
    """Whether ``node`` or a node inside it is one that ``match`` accepts."""
    return any(match(inner) for inner in ast.walk(node))


def _is_attribute(node: ast.AST, attr: str, *owners: str) -> TypeGuard[ast.Attribute]:
    """Whether ``node`` reads ``attr``, of a name in ``owners`` where given."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attr
        and (not owners or _is_name(node.value, *owners))
    )


def _operands(test: ast.expr) -> Iterator[ast.expr]:
    """The expressions a test reads for their truth, through ``and`` and ``or``."""
    if isinstance(test, ast.BoolOp):
        for value in test.values:
            yield from _operands(value)
    else:
        yield test


def _tested(node: ast.AST) -> list[ast.expr]:
    """Each expression ``node`` reads only for its truth."""
    match node:
        case ast.If(test=test) | ast.IfExp(test=test) | ast.While(test=test):
            tests = [test]
        case ast.Assert(test=test):
            tests = [test]
        case ast.comprehension(ifs=ifs):
            tests = list(ifs)
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            tests = [operand]
        case ast.Call(func=ast.Name(id="bool"), args=[argument]):
            tests = [argument]
        case _:
            tests = []
    return [operand for test in tests for operand in _operands(test)]


def _tests_truth_of(match: Callable[[ast.AST], bool]) -> Callable[[ast.AST], bool]:
    return lambda node: any(match(operand) for operand in _tested(node))


#: Each function in ``bundle`` that names a case file to write it, or to refuse
#: an out folder that already holds one. Only ``finished_file`` reads one.
CASE_FILE_WRITERS: list[Site] = [
    ("evals/harness/bundle.py", "check_sweep_out"),
    ("evals/harness/bundle.py", "write_assertions"),
    ("evals/harness/bundle.py", "write_extractions"),
    ("evals/harness/bundle.py", "write_failures"),
    ("evals/harness/bundle.py", "write_reports"),
]


def test_a_case_file_is_read_through_finished_file():
    """Only ``finished_file`` reads a case file: a finished case must have it."""
    assert _sites(lambda node: _calls(node, "case_file")) == sorted(
        [*CASE_FILE_WRITERS, ("evals/harness/bundle.py", "finished_file")]
    )


def test_a_claim_matcher_reads_the_flows_flows_by_case_builds():
    """No function builds a ``SubsetVerbIdentity`` beside a ``CaseFlows.of_model`` map.

    ``flows_by_case`` decides which model resolves a cited flow: the blessed
    model, with the run's analysed model filling each gap (#949). A map read
    beside the matcher resolves an end-to-end claim against one model alone.
    """
    matchers = set(_sites(lambda node: _calls(node, "SubsetVerbIdentity")))
    inline = set(_sites(lambda node: _calls(node, "of_model")))
    assert matchers
    assert matchers & inline == set()


#: The primitives the Critic's round is built from. Each builds or checks what
#: a critic reads or returned, and a second caller is a second reader of one
#: draft (#1082): a view with fewer marks, a merge with its own brief, an
#: assembly outside the round's outcome.
CRITIC_PRIMITIVES = ("critic_view", "review", "merge_retry", "assemble_claims")


def test_the_critic_round_is_the_one_caller_of_the_critic_primitives():
    """Only ``critic_round`` calls what builds a view, merges a re-ask or assembles."""
    sites = _sites(lambda node: any(_calls(node, name) for name in CRITIC_PRIMITIVES))
    assert sites
    assert {path for path, _ in sites} == {"src/katra/critic_round.py"}


def test_a_flow_map_names_its_siblings_once():
    """Only a ``CaseFlows`` builder computes which flows are siblings.

    ``channels`` reads ``CaseFlows.siblings`` and nothing else, so a map built
    anywhere else would carry no siblings. ``cited_channels`` is the service's
    own reader of the same question (ADR 0061).
    """
    assert _sites(lambda node: _calls(node, "sibling_flows")) == [
        ("evals/harness/identity.py", "of_graph"),
        ("src/katra/claim_identity.py", "cited_channels"),
    ]


def test_a_failed_case_has_one_reader():
    """Only ``_failed_cases`` reads the keys that mark a case as failed."""
    keys = {"run_failure", "grounds_failure"}

    def reads(node: ast.AST) -> bool:
        match node:
            case ast.Compare(
                left=ast.Constant(value=key), ops=[ast.In() | ast.NotIn()]
            ):
                return key in keys
            case ast.Subscript(slice=ast.Constant(value=key), ctx=ast.Load()):
                return key in keys
            case ast.Call(
                func=ast.Attribute(attr="get"), args=[ast.Constant(value=key), *_]
            ):
                return key in keys
        return False

    assert _sites(reads) == [("evals/harness/artifact.py", "_failed_cases")]


def test_a_sum_of_two_token_usage_records_has_one_reader():
    """Only ``usage_sum`` adds two **TokenUsage** records field by field.

    A second sum that walks the fields skips a field the record gains, or adds
    one that the first sum leaves out. Every other site calls ``usage_sum``.
    """

    def walks_the_fields(node: ast.AST) -> bool:
        return _is_attribute(node, "model_fields", "TokenUsage")

    assert _sites(walks_the_fields) == [("evals/harness/instruments.py", "usage_sum")]


def test_a_zone_has_one_reader():
    """Only ``is_zone`` asks whether an element ID names a Trust Boundary."""

    def names_the_prefix(node: ast.AST) -> bool:
        return _is_attribute(node, "id_prefix", "TrustBoundary") or (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.startswith("boundary:")
        )

    def tests_a_zone(node: ast.AST) -> bool:
        if _calls(node, "startswith"):
            return any(_held(argument, names_the_prefix) for argument in node.args)
        return isinstance(node, ast.Compare) and any(
            names_the_prefix(side) for side in (node.left, *node.comparators)
        )

    assert _sites(tests_a_zone) == [("src/katra/system_model.py", "is_zone")]


def test_kept_text_has_one_reader():
    """Only ``keeps_text`` asks whether text keeps a character under ``normalize``."""
    tests = _tests_truth_of(lambda node: _calls(node, "normalize"))
    assert _sites(tests) == [("src/katra/grounding.py", "keeps_text")]


#: Each site that cuts a text at a separator in ``_NEWLINE_SEPARATORS``, with
#: the reason. A line split of an uploaded text calls
#: :func:`~katra.owner_files.text_lines`.
NEWLINE_SPLITS: dict[Site, str] = {
    (".github/scripts/five_class_read.py", "rendered"): (
        "CommonMark ends a line only at \\n, \\r\\n or \\r, and the body's"
        " \\r\\n and \\r become \\n first"
    ),
    ("src/katra/diagrams.py", "read_diagram"): (
        "console.log in diagram_reader/read.mjs ends each line with \\n, and a"
        " label in the JSON line can hold U+0085 or U+2028"
    ),
    ("src/katra/diagram_model.py", "_excerpt"): (
        "diagram_reader/read.mjs numbers the lines of a diagram on the same"
        " split, so an excerpt quotes the line that the reader names"
    ),
    ("src/katra/evidence.py", "catalog_refs"): (
        "the inverse of the \\n join of render_catalog's rows"
    ),
    ("src/katra/graph.py", "unfence"): ("the inverse of the \\n join of render_fenced"),
    ("src/katra/images.py", "_decoded"): (
        "the image decoder writes one JSON line that ends in \\n and then the"
        " PNG bytes, so a split at another line end would cut the PNG"
    ),
    ("src/katra/sources.py", "diagram_header"): (
        "diagram_reader/read.mjs splits a Mermaid text on the same string, and"
        " tests/test_sources.py runs both on one set of headers"
    ),
}


#: Each separator, or pattern for ``re.split``, that cuts a text at the end
#: of a line and reads no other line ending that ``splitlines`` reads.
_NEWLINE_SEPARATORS = frozenset({"\n", "\r\n", b"\n", b"\r\n", r"\n", r"\r?\n"})

#: The calls that cut a text at a separator.
_SPLIT_CALLS = ("split", "rsplit", "partition", "rpartition")


def _splits_on_newline(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and any(_calls(node, name) for name in _SPLIT_CALLS)
        and any(
            isinstance(arg, ast.Constant) and arg.value in _NEWLINE_SEPARATORS
            for arg in (*node.args, *(keyword.value for keyword in node.keywords))
        )
    )


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ('text.split("\\n")', True),
        ('text.rsplit(sep="\\n", maxsplit=1)', True),
        ('text.partition("\\n")', True),
        ('text.rpartition("\\n")', True),
        ('data.split(b"\\n")', True),
        ('text.split("\\r\\n")', True),
        ('re.split("\\n", text)', True),
        ('re.split(r"\\n", text)', True),
        ('re.split(r"\\r?\\n", text)', True),
        ("text.splitlines()", False),
        ('text.split(",")', False),
        ('"\\n".join(lines)', False),
    ],
)
def test_the_line_split_lint_reads_each_spelling(expression: str, refused: bool):
    found = any(_splits_on_newline(node) for node in ast.walk(ast.parse(expression)))
    assert found is refused


def test_a_text_has_one_line_split():
    r"""A split on ``"\n"`` misses ``"\r"``, U+2028 and U+2029, which an
    uploaded text may hold (``docs/agents/value-shapes.md``)."""
    assert _sites(_splits_on_newline) == sorted(NEWLINE_SPLITS)


#: The fields of :class:`~katra.claims.UnknownRef` that spell a
#: kind of fact.
SPELLING_FIELDS = frozenset(
    {"element_id", "attribute", "subject", "assertion", "question", "capability"}
)

#: Each function that tests two spelling fields in one test, and why the test
#: does not decide a kind.
FIELD_PAIR_READERS: dict[Site, str] = {
    ("src/katra/critic.py", "_unresolved_unknown_ref_issues"): (
        "it runs after the one-spelling check and the ``kind`` route, and asks"
        " whether the entry states any text at all"
    ),
}


def _spelling_field(operand: ast.expr) -> str | None:
    """The spelling field ``operand`` tests, through ``not`` and ``strip``."""
    match operand:
        case ast.UnaryOp(op=ast.Not(), operand=inner):
            return _spelling_field(inner)
        case ast.Call(func=ast.Attribute(attr="strip", value=inner), args=[]):
            return _spelling_field(inner)
        case ast.Attribute(attr=attr) if attr in SPELLING_FIELDS:
            return attr
    return None


def _tests_two_spelling_fields(node: ast.AST) -> bool:
    fields = {_spelling_field(operand) for operand in _tested(node)} - {None}
    return len(fields) > 1


def _tests_a_spelling(node: ast.AST) -> bool:
    return _tests_truth_of(
        lambda operand: (
            _is_attribute(operand, "capability") or _is_attribute(operand, "question")
        )
    )(node)


def test_the_kind_of_an_open_fact_has_one_reader():
    """Only ``UnknownRef.spellings`` tests a spelling field for its truth, and
    ``UnknownRef.kind`` routes on what it returns."""
    assert _sites(_tests_a_spelling) == [("src/katra/claims.py", "spellings")]


def test_the_kind_of_an_open_fact_is_not_read_from_two_fields():
    """No test of two spelling fields decides a kind beside ``UnknownRef.kind``.

    The fields ``element_id``, ``attribute``, ``subject`` and ``assertion``
    have namesakes on other models, so a test of one of them alone is not a
    second reader. A test of two of them at once is how a kind is decided, as
    in ``names_an_element``, which asks ``kind``.
    """
    readers = set(_sites(_tests_two_spelling_fields)) - FIELD_PAIR_READERS.keys()
    assert readers == set()


#: The reason of each validator that reads the parts of a key a caller sent.
_SENT_KEY = (
    "it reads a key before validation, where a part need not hash, so the"
    " cached ``key_ref`` cannot take it"
)

#: Each function beside ``key_ref`` that reads which part of an open fact's
#: key is which, and why. Every other site asks ``key_ref``.
SENT_KEY_READERS: dict[Site, str] = {
    ("src/katra/fact_answers.py", "_facet_value"): _SENT_KEY,
    ("src/katra/fact_answers.py", "_one_spelling"): _SENT_KEY,
}


def _is_a_key(node: ast.AST) -> bool:
    """``x.key`` or ``x["key"]``: an open fact's key on a model or a served row."""
    match node:
        case ast.Attribute(attr="key") | ast.Subscript(slice=ast.Constant(value="key")):
            return True
    return False


def _reads_a_key_by_position(node: ast.AST) -> bool:
    match node:
        case ast.Subscript(value=value, slice=ast.Slice() | ast.Constant(value=int())):
            return _is_a_key(value)
        case ast.Assign(targets=[ast.Tuple(elts=parts) | ast.List(elts=parts)]):
            six = len(parts) == len(UNKNOWN_KEY_FIELDS) or any(
                isinstance(part, ast.Starred) for part in parts
            )
            return _is_a_key(node.value) or (_is_name(node.value, "key") and six)
        case ast.Call(func=ast.Name(id="zip"), args=args):
            return any(_is_name(arg, "UNKNOWN_KEY_FIELDS") for arg in args)
    return False


def test_the_layout_of_an_open_facts_key_has_one_reader():
    """Only ``key_ref`` says which part of a key is which; a caller reads a
    part by name.

    The lint refuses an index or a slice of a key, an unpack of a key, and a
    ``zip`` with :data:`~katra.claims.UNKNOWN_KEY_FIELDS`. A local
    named ``key`` counts where it is unpacked into six names, because other
    keys share the name. The test modules stay out: a test reads a part of a
    key to state what it expects of a fixture, and no running code follows it.
    """
    sites = set(_sites(_reads_a_key_by_position))
    assert SENT_KEY_READERS.keys() <= sites
    assert sites - SENT_KEY_READERS.keys() == {
        ("src/katra/fact_answers.py", "key_ref")
    }, "read a key's parts by key_ref"


def test_the_place_of_a_pydantic_error_has_one_reader():
    """Only ``error_place`` joins the ``loc`` of a pydantic error into a place."""
    readers = set(_sites(_reads_loc)) - LOC_READERS.keys()
    assert readers == {("src/katra/errors.py", "error_place")}


#: The reason of each site that hands a model's own key back to that model.
_MODEL_KEY = (
    "a model wrote the key, and the place names it so that the model can drop"
    " it; no caller input reaches the message"
)

#: The reason of each site that names a key in a file its own reader wrote.
_OWN_FILE = (
    "the reader wrote the file, and the name of a key it invented is the"
    " repair; no route returns the message"
)

#: Each function that reads the ``loc`` of a pydantic error itself, and why it
#: does not ask ``error_place``. ``error_place`` drops the key of an
#: ``extra_forbidden`` error, so that a place never names an extra field.
LOC_READERS: dict[Site, str] = {
    ("src/katra/claims.py", "of"): _MODEL_KEY,
    ("src/katra/provider.py", "schema_errors"): _MODEL_KEY,
    ("src/katra/validation.py", "parse_and_validate"): _MODEL_KEY,
    ("src/katra/config_files.py", "validation_problems"): _OWN_FILE,
    ("evals/harness/reference.py", "_case_refusal"): _OWN_FILE,
    ("src/katra/fact_writes.py", "_check_attribute_values"): (
        "it names the attribute an answer filled, the last part of a place"
        " that the model's own fields make"
    ),
    ("src/katra/sql_store.py", "_unparsed"): (
        "the service wrote the stored row, and the log names its key so that"
        " an operator finds it"
    ),
    ("evals/harness/grounds.py", "_is_ground_mis_shape"): (
        "it asks whether the error sits on one grounds entry, by index, and"
        " makes no place"
    ),
    ("src/katra/answer_bodies.py", "_question_of"): (
        "it finds the fact answer the error sits in, by index, and makes no place"
    ),
    ("src/katra/answer_bodies.py", "over_a_bound"): (
        "it asks whether the error sits on a list of the body itself, and"
        " makes no place"
    ),
    ("webapp/sitting_base.py", "_mark_by_position"): (
        "it names a mark by its position where the place holds the mark's key,"
        " because the key is caller text; ``error_place`` then makes the place"
    ),
}


def _reads_loc(node: ast.AST) -> bool:
    return isinstance(node, ast.Subscript) and (
        isinstance(node.slice, ast.Constant) and node.slice.value == "loc"
    )


#: Each function that renders the entries of ``shown_errors`` itself, and why
#: it does not ask ``refusal_line``.
SHOWN_ERROR_READERS: dict[Site, str] = {
    ("src/katra/api.py", "_invalid_body"): (
        "it returns each place and rule as one object of a problem response,"
        " and makes no line"
    ),
    ("evals/harness/envelope.py", "read"): (
        "it writes one line for each error with the repr of the place, because"
        " the place quotes a key of a file"
    ),
}


def test_the_line_of_a_refusal_has_one_maker():
    """Only ``refusal_line`` joins the entries of ``shown_errors`` into a line."""
    readers = set(_sites(lambda node: _calls(node, "shown_errors")))
    assert readers - SHOWN_ERROR_READERS.keys() == {
        ("src/katra/errors.py", "refusal_line")
    }, "make the line of a refusal with refusal_line"


def test_an_archived_report_has_one_reader():
    """Only ``read_report`` parses a report the harness reads from a file.

    A bare parse stops a command with a pydantic traceback on an archive that
    today's :class:`~katra.report.Report` refuses. ``read_report``
    refuses it in one line that names the file and the field.
    """
    readers = set(_sites(_parses_a_report)) - REPORT_PARSERS.keys()
    assert readers == {("evals/harness/bundle.py", "read_report")}


#: Each function that parses a :class:`~katra.report.Report` and
#: does not ask ``read_report``, and why.
REPORT_PARSERS: dict[Site, str] = {
    ("src/katra/sql_store.py", "report"): (
        "the job store reads a report from a job row, and refuses one that"
        " does not parse as UnreadableSchema (ADR 0095)"
    ),
}


def _parses_a_report(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr.startswith("model_validate")
        and _is_name(node.func.value, "Report")
    )


def test_each_declared_site_still_reads_the_rule_itself():
    assert FIELD_PAIR_READERS.keys() <= set(_sites(_tests_two_spelling_fields))
    assert LOC_READERS.keys() <= set(_sites(_reads_loc))
    assert SHOWN_ERROR_READERS.keys() <= set(
        _sites(lambda node: _calls(node, "shown_errors"))
    )
    assert CONFIG_DEFAULT_READERS.keys() <= set(_sites(_reads_a_config_default))
    assert ID_DERIVERS.keys() <= set(_sites(_derives_an_id))
    assert STORED_ANSWER_READERS.keys() <= set(_sites(_validates_an_answer))
    assert REPORT_PARSERS.keys() <= set(_sites(_parses_a_report))


def _states_a_direction(node: ast.AST) -> bool:
    """A field a lane writes a direction in: ``direction_and_kind``, whose type
    holds ``gap``, required in the schema (its only value is ``Field``)."""
    return (
        isinstance(node, ast.AnnAssign)
        and _is_name(node.target, "direction_and_kind")
        and isinstance(node.value, ast.Call)
        and _is_name(node.value.func, "Field")
    )


def _classes_holding(match: Callable[[ast.AST], bool]) -> list[Site]:
    """Each class in :data:`FILES` whose own body holds a statement ``match``
    accepts."""
    return sorted(
        (path.relative_to(REPO_ROOT).as_posix(), node.name)
        for path in FILES
        for node in ast.walk(parse(path))
        if isinstance(node, ast.ClassDef) and any(map(match, node.body))
    )


def test_a_drafts_direction_has_one_field():
    """Only ``RequirementProposal`` asks a lane for a draft's direction, in
    ``direction_and_kind``, which code splits. The claim that the service
    resolves from it carries a copy with a default, for a report with no such
    field, so each direction that code reads comes from this one field."""
    assert _classes_holding(_states_a_direction) == [
        ("src/katra/frameworks/asvs/record.py", "RequirementProposal")
    ]


def test_the_cell_has_one_reader():
    """Only ``Cell.read`` reads the cell for a route that needs a ``Current``.

    ``Cell.error`` serves the Settings page and the reset of the lost
    secrets, which serve while the cell is empty: it reads the cell only to
    choose whether to show the startup error. ``Cell.empty`` tells the
    not-ready answer and ``Cell.shape`` that the cell holds nothing (ADR
    0152). The claim of a free place runs no route, and
    it leaves each job queued while the cell is empty.
    """

    def reads_the_cell(node: ast.AST) -> bool:
        return _is_attribute(node, "current", "cell", "self") and isinstance(
            node.ctx, ast.Load
        )

    sites = _sites(reads_the_cell)
    assert [site for site in sites if site[0].startswith("webapp/")] == [
        ("webapp/cell.py", "empty"),
        ("webapp/cell.py", "error"),
        ("webapp/cell.py", "read"),
        ("webapp/workspace.py", "claim"),
    ]


def test_a_served_report_has_one_reader():
    """Only ``served`` asks the app whether a job's report may be served.

    The event stream asks ``servable`` itself, because its frame names why a
    report is withheld, which ``served`` does not give.
    """
    sites = _sites(lambda node: _calls(node, "servable"))
    assert [site for site in sites if site[0].startswith("webapp/")] == [
        ("webapp/runs.py", "_stream"),
        ("webapp/workspace.py", "served"),
    ]


def _reads_request_state(attr: str) -> Callable[[ast.AST], bool]:
    """Whether a node reads ``attr`` of the state of a request, as an
    attribute (``request.state.caller``) or through ``getattr``."""

    def reads(node: ast.AST) -> bool:
        attribute = (
            isinstance(node, ast.Attribute)
            and node.attr == attr
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "state"
        )
        through_getattr = (
            _calls(node, "getattr")
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "state"
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == attr
        )
        return attribute or through_getattr

    return reads


@pytest.mark.parametrize(
    ("attr", "reader"),
    [
        ("caller", ("src/katra/authorization.py", "caller_of")),
        ("grant", ("src/katra/authorization.py", "granted_owner")),
        ("session", ("webapp/login.py", "session_of")),
    ],
)
def test_each_value_that_a_guard_keeps_on_a_request_has_one_reader(attr, reader):
    """Only one function reads each value that the guard of an app keeps on
    the request: the caller, the grant and the web app's Session. Each guard
    writes it, and each route reads it through that function."""
    assert _sites(_reads_request_state(attr)) == [reader]


def test_a_known_mark_has_one_reader():
    """Only ``unknown_marks`` gathers the keys that name a recorded finding."""

    def gathers_known_keys(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.SetComp)
            and any(
                _is_attribute(generator.iter, "mark_targets")
                for generator in node.generators
            )
            and _held(node, lambda inner: _is_attribute(inner, "fingerprint"))
        )

    assert _sites(gathers_known_keys) == [("evals/harness/sitting.py", "unknown_marks")]


def _config_defaults() -> frozenset[str]:
    """The name of each repo default that ``CONFIG_PATHS`` pairs with a variable."""
    tree = parse(REPO_ROOT / "src/katra/deployment.py")
    [table] = (
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and _is_name(node.target, "CONFIG_PATHS")
    )
    assert isinstance(table, ast.Dict)
    return frozenset(
        row.elts[1].id
        for row in table.values
        if isinstance(row, ast.Tuple) and isinstance(row.elts[1], ast.Name)
    )


#: Each function that reads a repo default of ``CONFIG_PATHS`` without
#: ``config_path``, and why.
CONFIG_DEFAULT_READERS: dict[Site, str] = {
    ("src/katra/deployment.py", MODULE_OWNER): (
        "``CONFIG_PATHS`` pairs each default with its variable here"
    ),
}


def _reads_a_config_default(node: ast.AST) -> bool:
    """Whether ``node`` names a repo default, or unpacks one from ``CONFIG_PATHS``."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        return node.id in _config_defaults()
    match node:
        case (
            ast.comprehension(target=target, iter=source)
            | ast.For(target=target, iter=source)
        ):
            pass
        case ast.Assign(targets=[target], value=source):
            pass
        case _:
            return False
    pairs = [
        inner
        for inner in ast.walk(target)
        if isinstance(inner, ast.Tuple) and len(inner.elts) == 2
    ]
    unpacks = any(not _is_name(pair.elts[1], "_") for pair in pairs)
    return unpacks and _held(source, lambda inner: _is_name(inner, "CONFIG_PATHS"))


def test_a_config_path_has_one_reader():
    """Each function that reads a default of ``CONFIG_PATHS`` asks ``config_path``."""
    readers = set(_sites(_reads_a_config_default)) - CONFIG_DEFAULT_READERS.keys()
    assert readers == {
        ("src/katra/deployment.py", "from_env"),
        ("webapp/settings_view.py", "lookup"),
    }
    callers = set(_sites(lambda node: _calls(node, "config_path")))
    assert readers <= callers


def test_each_refusal_has_one_status_row():
    """No refusal class is a key in two status tables.

    ``JOB_REFUSAL_STATUS`` holds the rows that both drivers share, and each
    driver adds only its own rows.
    """
    rows: dict[str, list[Site]] = {}
    for path in FILES:
        for node, function in _nodes(path):
            if not isinstance(node, ast.Dict):
                continue
            pairs = list(zip(node.keys, node.values, strict=True))
            statuses = pairs and all(
                isinstance(key, ast.Name | ast.Attribute)
                and isinstance(value, ast.Constant)
                and isinstance(value.value, int)
                and 400 <= value.value < 600
                for key, value in pairs
            )
            if statuses:
                site = (path.relative_to(REPO_ROOT).as_posix(), function)
                for key, _ in pairs:
                    rows.setdefault(ast.unparse(key), []).append(site)
    assert rows
    assert {key: sites for key, sites in rows.items() if len(sites) > 1} == {}


def test_a_slug_collision_has_one_reader():
    """Only ``_by_slug_key`` gathers element IDs under a singularised slug."""

    def groups_by_slug(node: ast.AST) -> bool:
        return isinstance(node, ast.Subscript) and _calls(node.slice, "slug_key")

    assert _sites(groups_by_slug) == [("evals/harness/alignment.py", "_by_slug_key")]


#: Each function that builds an element ID from a type and a name without
#: ``derive_element_id``, and why.
ID_DERIVERS: dict[Site, str] = {
    ("evals/harness/alignment.py", "_align_nodes"): (
        "an alias is a name and the type of the element it names, not an"
        " element, and the rule asks for the ID that name derives"
    ),
    ("evals/harness/falsify.py", "_relabelled"): (
        "it builds a flow ID at the identity version of the ID it relabels,"
        " which ``derive_element_id`` does not take"
    ),
    ("src/katra/carried_renames.py", "_renamed_id"): (
        "it builds a carried flow ID again with a renamed endpoint, at the"
        " identity version of the ID it rebuilds, which ``derive_element_id``"
        " does not take, and it holds no element"
    ),
    ("src/katra/reading_origins.py", "_reading_id"): (
        "a reading's item is a name and a type, not an element, and a reading"
        " states no data flow ID; test_reading_origins.py holds the ID against"
        " the one that ``derive_element_id`` gives"
    ),
    ("src/katra/assertions.py", "subject_id"): (
        "a non-graph subject is no element, and its ID takes the derivation an"
        " element ID has from its type prefix and its name"
    ),
    ("src/katra/controls.py", "_scope_id"): (
        "a Control's scope holds a name and aliases of an element type, not an"
        " element, and a match asks for the ID each name derives (ADR 0124)"
    ),
    ("evals/verify_corpus.py", "_check_aliases"): (
        "an alias is a name and the type of the element it names, not an"
        " element, and the corpus check asks for the ID that name derives, a"
        " flow's with the endpoints of the flow it names"
    ),
}


def _derives_an_id(node: ast.AST) -> bool:
    return _calls(node, "make_element_id") or _calls(node, "make_flow_id")


def test_an_element_id_has_one_deriver():
    """Only ``derive_element_id`` derives the ID an element's name implies."""
    derivers = set(_sites(_derives_an_id)) - ID_DERIVERS.keys()
    assert derivers == {("src/katra/system_model.py", "derive_element_id")}


def _slugs_after_a_prefix(node: ast.AST) -> bool:
    """Whether ``node`` is an f-string that puts ``normalize_name`` after a colon."""
    return isinstance(node, ast.JoinedStr) and any(
        isinstance(before, ast.Constant)
        and str(before.value).endswith(":")
        and isinstance(after, ast.FormattedValue)
        and _calls(after.value, "normalize_name")
        for before, after in pairwise(node.values)
    )


def test_an_id_slug_is_spelled_only_in_the_system_model():
    """Only ``system_model`` writes a prefix, a colon and a name's slug.

    ``make_element_id`` writes an element ID and ``_build_v1`` a version 1 flow
    ID. Every other ID of that shape calls one of them, so the two spellings
    cannot part.
    """
    assert _sites(_slugs_after_a_prefix) == [
        ("src/katra/system_model.py", "_build_v1"),
        ("src/katra/system_model.py", "make_element_id"),
    ]


#: Each function that reads a password field, or tests a key for the word
#: ``password``, for another rule than whether a URL holds a password.
NOT_THE_PASSWORD_RULE: dict[Site, str] = {
    ("src/katra/s3_objects.py", "_endpoint"): (
        "the object endpoint refuses any user part, a password among them,"
        " and a path, a query or a fragment"
    ),
    ("src/katra/sql_store.py", "_postgres"): (
        "it calls the password row of the database credentials, which reads"
        " the password file"
    ),
}


def _reads_a_password(node: ast.AST) -> bool:
    return _is_attribute(node, "password") or (
        isinstance(node, ast.Compare)
        and isinstance(node.left, ast.Constant)
        and node.left.value == "password"
    )


def test_a_url_password_has_one_reader():
    """Only ``holds_password`` decides whether a URL holds a password, so the
    Settings page never shows a URL that the startup refuses as one."""
    readers = set(_sites(_reads_a_password)) - NOT_THE_PASSWORD_RULE.keys()
    assert readers == {("src/katra/store_settings.py", "holds_password")}


def test_each_declared_site_still_reads_a_password():
    assert NOT_THE_PASSWORD_RULE.keys() <= set(_sites(_reads_a_password))


def _words_a_connection(node: ast.AST) -> bool:
    """Whether ``node`` spells a flow as a connection between two elements."""
    return isinstance(node, ast.Constant) and any(
        words in str(node.value)
        for words in (
            "connection from",
            "connection initiated by",
            "connection between",
        )
    )


def test_a_flow_as_a_place_has_one_wording():
    """Only ``flow_words`` says how a **Data Flow** reads as a place."""
    assert _sites(_words_a_connection) == [("src/katra/open_facts.py", "flow_words")]


def _words_a_resting_reason(node: ast.AST) -> bool:
    """Whether ``node`` spells the reason code writes for a claim on open facts."""
    return isinstance(node, ast.Constant) and "The claim rests on" in str(node.value)


def test_the_reason_a_claim_rests_on_has_one_writer():
    """Only ``rests_on`` writes the sentence, so every copy keeps its bound."""
    assert _sites(_words_a_resting_reason) == [("src/katra/claims.py", "rests_on")]


#: The names a comparison of an attacker position uses: the parameters of
#: ``scorer.position_fate``, the reader ``losses._holding`` and
#: ``losses._refused`` take, and the loss report's two position readers.
_POSITION_NAMES = frozenset(
    {
        "ruled_position",
        "stated_position",
        "position_of",
        "_draft_position",
        "_proposal_position",
    }
)


def _names_a_position(side: ast.AST) -> bool:
    """Whether ``side`` is a draft's position, a ruled one, or a read of either."""
    if isinstance(side, ast.Attribute):
        return side.attr in {
            "attacker_position",
            "ruled_positions",
        } or _names_a_position(side.value)
    if isinstance(side, ast.Name):
        return side.id in _POSITION_NAMES
    if isinstance(side, ast.Call):
        return _names_a_position(side.func) or any(
            isinstance(arg, ast.Constant) and arg.value == "attacker_position"
            for arg in side.args
        )
    if isinstance(side, ast.Subscript):
        return _names_a_position(side.value)
    return False


def _compares_a_position(node: ast.AST) -> bool:
    """Whether ``node`` compares an attacker position: a draft's
    ``attacker_position``, a value read from ``ruled_positions``, a call to a
    position reader, or a parameter of ``position_fate``. A local name that
    holds a position, or a position reader, under another name is not seen."""
    return isinstance(node, ast.Compare) and any(
        _names_a_position(side) for side in (node.left, *node.comparators)
    )


def _spells_an_assertion_id(node: ast.AST) -> bool:
    """Whether ``node`` writes or reads the ``assertion:`` prefix of an ID."""
    return isinstance(node, ast.Constant) and str(node.value).startswith("assertion:")


def test_an_assertion_id_has_one_encoder_and_one_decoder():
    """Only ``assertion_id`` spells an ID and only ``read_assertion_id`` reads one."""
    assert _sites(_spells_an_assertion_id) == [
        ("src/katra/assertions.py", "assertion_id"),
        ("src/katra/assertions.py", "read_assertion_id"),
    ]


def _declares_a_max_length(node: ast.AST, *names: str) -> TypeGuard[ast.Call]:
    """Whether ``node`` is a ``Field`` call whose ``max_length`` is one of
    ``names``, or any name where ``names`` is empty."""
    return _calls(node, "Field") and any(
        keyword.arg == "max_length"
        and isinstance(keyword.value, ast.Name)
        and (not names or keyword.value.id in names)
        for keyword in node.keywords
    )


#: The modules that declare the /v1 body models: a job's submission, and the
#: answer bodies both drivers read through ``answer_bodies``.
_V1_MODELS = ("src/katra/api.py", "src/katra/answer_bodies.py")

#: Each name a /v1 model declares as a list's ``max_length``: the bounds the
#: web app reads through those models.
_V1_BOUNDS = frozenset(
    keyword.value.id
    for module in _V1_MODELS
    for node in ast.walk(parse(REPO_ROOT / module))
    if _declares_a_max_length(node)
    for keyword in node.keywords
    if keyword.arg == "max_length" and isinstance(keyword.value, ast.Name)
)


def _reads_a_v1_bound(node: ast.AST) -> bool:
    """Whether ``node`` compares a length to a /v1 bound, or declares the bound
    as a ``max_length`` of its own."""
    if isinstance(node, ast.Compare):
        return any(
            _is_name(operand, *_V1_BOUNDS) for operand in (node.left, *node.comparators)
        )
    return _declares_a_max_length(node, *_V1_BOUNDS)


def test_the_answer_bounds_are_read_through_the_v1_models():
    """No route compares a list's length to a /v1 bound itself, and none
    declares a bound of its own. The /v1 models declare each bound as
    ``max_length``, and ``answer_bodies`` reads each answer body through
    them, so the web app and /v1 refuse the same bodies."""
    assert {"MAX_SKIPS", "MAX_HELD_FACTS"} <= _V1_BOUNDS
    assert [
        site for site in _sites(_reads_a_v1_bound) if site[0].startswith("webapp/")
    ] == []


#: The models an answer body is read into, and the two answers inside one.
_ANSWER_MODELS = (
    "AnswersSubmission",
    "AmendmentSubmission",
    "CorrectionsSubmission",
    "LinkAnswer",
    "FactAnswer",
)


def _validates_an_answer(node: ast.AST) -> bool:
    return (
        _calls(node, "model_validate")
        and isinstance(node.func, ast.Attribute)
        and _is_name(node.func.value, *_ANSWER_MODELS)
    )


#: Each site that validates an answer the service itself wrote, and where that
#: answer comes from. No request body reaches one.
STORED_ANSWER_READERS: dict[Site, str] = {
    ("src/katra/graph.py", "_resolve_assertions"): (
        "reads the answers the driver seeded in the graph state, which admission wrote"
    ),
    ("evals/harness/withheld.py", "load_answer_file"): "reads a corpus answer file",
    ("evals/harness/early_rounds.py", "answer"): (
        "builds the answer an offline answerer gives"
    ),
    ("evals/harness/early_rounds.py", "dont_know"): (
        "builds the answer an offline answerer gives"
    ),
}


def test_an_answer_body_has_one_reader():
    """Only ``answer_bodies`` reads an answer out of a request body. The
    ``/v1`` routes and the first-run app both call it, so one site applies
    the keys, shapes and bounds a body meets."""
    assert set(_sites(_validates_an_answer)) == STORED_ANSWER_READERS.keys()
    assert ("src/katra/answer_bodies.py", "_read") in _sites(
        partial(_calls, name="model_validate")
    )


def _reads_a_body_key(node: ast.AST) -> bool:
    """Whether ``node`` reads the ``skip`` or ``presented`` key of a body by
    hand, or builds a type adapter over a body field's type."""
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value in (
            "skip",
            "presented",
        )
    if _calls(node, "get"):
        return (
            bool(node.args)
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in ("skip", "presented")
        )
    return _calls(node, "TypeAdapter") and _held(
        node, lambda inner: _is_name(inner, "SkipKey", "Revision")
    )


def test_no_site_reads_an_answer_body_field_by_hand():
    """The reader's models read each field; no route reads one off the body."""
    assert _sites(_reads_a_body_key) == []


def _spells_a_sampling_key(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.JoinedStr)
        and bool(node.values)
        and isinstance(node.values[0], ast.Constant)
        and str(node.values[0].value).startswith("sampling.")
    )


def test_a_sampling_setting_key_is_spelled_once():
    """Only ``sampling_key`` spells ``sampling.<tier>.<param>``; the page, the
    view and the startup refusal call it."""
    assert _sites(_spells_a_sampling_key) == [
        ("webapp/settings_page.py", "sampling_key")
    ]


def _spells_a_tier_key(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.JoinedStr)
        and bool(node.values)
        and isinstance(node.values[0], ast.Constant)
        and str(node.values[0].value).startswith("tiers.")
    )


def test_a_tier_setting_key_is_spelled_once():
    """Only ``tier_setting_key`` spells the ``tiers.<tier>.<field>`` key of a
    Deployment Setting; the page and the view call it. The loaders under ``src``
    spell the same text as the TOML table path an error names, which is not this
    key."""
    assert [
        site for site in _sites(_spells_a_tier_key) if site[0].startswith("webapp/")
    ] == [("webapp/settings_page.py", "tier_setting_key")]


def _mints_a_job(node: ast.AST) -> bool:
    return (
        _calls(node, "create")
        and isinstance(node.func, ast.Attribute)
        and _is_name(node.func.value, "JobRecord")
    )


def _starts_a_job(node: ast.AST) -> bool:
    return _calls(node, "admit") and any(kw.arg == "start" for kw in node.keywords)


def test_a_new_job_is_created_and_admitted_in_job_answers():
    """Only ``JobAnswers`` creates a job record and admits it with a ``start``.

    A submission, a Resumed Job and an amended job are new jobs, and the three
    operations that make them are the one admission's (ADR 0077). The engine
    builds a record for an in-process run, which no store admits. A claim
    starts a queued job through the same admission (ADR 0153).
    """
    assert _sites(_mints_a_job) == [
        ("src/katra/engine.py", "_build_job"),
        ("src/katra/job_answers.py", "amend"),
        ("src/katra/job_answers.py", "answer"),
        ("src/katra/job_answers.py", "submit"),
    ]
    assert _sites(_starts_a_job) == [
        ("src/katra/job_answers.py", "_start_claimed"),
        ("src/katra/job_answers.py", "amend"),
        ("src/katra/job_answers.py", "answer"),
        ("src/katra/job_answers.py", "submit"),
    ]


#: Each field name that holds one shared bound, and the constant that states
#: the bound. A field of one of these names reads its constant, so no model
#: admits a value that a sibling model refuses.
_SHARED_BOUNDS: dict[str, str] = {
    "source_label": "MAX_LABEL_CHARS",
    "source_excerpt": "EXCERPT_MAX_CHARS",
    "excerpt": "EXCERPT_MAX_CHARS",
    "quote": "EXCERPT_MAX_CHARS",
    "element_id": "ELEMENT_ID_MAX_CHARS",
    "element": "ELEMENT_ID_MAX_CHARS",
    "flow_id": "ELEMENT_ID_MAX_CHARS",
    **dict.fromkeys(CONTROL_ATTRIBUTES, "CONTROL_VALUE_MAX_CHARS"),
}

#: Each field of a :data:`_SHARED_BOUNDS` name that holds another bound, and
#: why.
OTHER_BOUND: dict[tuple[str, str], str] = {
    ("src/katra/claims.py", "element_id"): (
        "an unresolved element mark keeps the reference as the model wrote it,"
        " which names no Element ID; the producer cuts it at"
        " ELEMENT_REF_MAX_CHARS"
    ),
}


def _bound_sites() -> Iterator[tuple[str, str, str | None]]:
    """Each ``Field`` with a ``max_length`` that a :data:`_SHARED_BOUNDS`
    field name or an ``ELEMENT_ID`` pattern asks for: the file, the field and
    the name of the bound it reads, or ``None`` for a literal."""
    for path in FILES:
        for node in ast.walk(parse(path)):
            if not (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.value is not None
                and _calls(node.value, "Field")
            ):
                continue
            keywords = {keyword.arg: keyword.value for keyword in node.value.keywords}
            bound = keywords.get("max_length")
            asked = node.target.id in _SHARED_BOUNDS or _is_name(
                keywords.get("pattern", ast.Constant(None)), "ELEMENT_ID"
            )
            if asked and bound is not None:
                name = bound.id if isinstance(bound, ast.Name) else None
                yield path.relative_to(REPO_ROOT).as_posix(), node.target.id, name


def _expected_bound(field: str) -> str:
    return _SHARED_BOUNDS.get(field, "ELEMENT_ID_MAX_CHARS")


def test_a_shared_bound_is_read_by_its_name():
    """A source label, an excerpt, an Element ID and a control value each have
    one bound, and every field that holds one reads the constant."""
    assert [
        site
        for site in _bound_sites()
        if site[2] != _expected_bound(site[1]) and site[:2] not in OTHER_BOUND
    ] == []


def test_each_declared_field_still_holds_another_bound():
    held = {site[:2] for site in _bound_sites() if site[2] != _expected_bound(site[1])}
    assert OTHER_BOUND.keys() <= held


def _spells_a_digest_shape(node: ast.AST) -> bool:
    """Whether ``node`` is a pattern string that spells a SHA-256 hex digest.
    A string with a space in it is prose that names the shape."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "[0-9a-f]{64}" in node.value
        and " " not in node.value
    )


def test_the_shape_of_a_digest_is_spelled_once():
    """Only ``parsing.Sha256Hex`` spells the shape, and each model field that
    holds a digest reads it."""
    assert _sites(_spells_a_digest_shape) == [("src/katra/parsing.py", MODULE_OWNER)]


def _digests_a_source_text(node: ast.AST) -> bool:
    """Whether ``node`` hashes the ``text`` of a value, as a Source's content
    digest does."""
    return _calls(node, "sha256") and any(
        _is_attribute(child, "text") for arg in node.args for child in ast.walk(arg)
    )


def test_a_source_digest_has_one_writer():
    """Only ``sources.text_digest`` hashes a Source's text, so a report's
    source ref and a support span pin one text to one digest."""
    assert _sites(_digests_a_source_text) == []


def _spells_a_lane_doc(node: ast.AST) -> bool:
    """Whether ``node`` spells the name or the file of a lane's skill or its
    exemplars."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and " " not in node.value
        and (
            node.value in ("skill", "exemplars")
            or node.value.endswith(("/skill", "/exemplars", "skill.md", "exemplars.md"))
        )
    )


#: Each function that spells ``skill`` for another meaning, and the meaning.
NOT_A_LANE_DOC: dict[Site, str] = {
    ("evals/harness/audit.py", MODULE_OWNER): (
        "a finding's owner: the skill text as one of the places a fix belongs"
    ),
}


def test_a_lane_doc_name_is_spelled_once():
    """Only ``frameworks`` spells a lane's two file names; the loader names,
    the package gate and the roster writer read the declarations."""
    assert set(_sites(_spells_a_lane_doc)) - NOT_A_LANE_DOC.keys() == {
        ("src/katra/frameworks/__init__.py", MODULE_OWNER)
    }


def test_each_declared_site_still_spells_skill():
    assert NOT_A_LANE_DOC.keys() <= set(_sites(_spells_a_lane_doc))


def _lists_the_ruling_fields(node: ast.AST) -> bool:
    """Whether ``node`` is a literal collection of the base ruling's fields."""
    return isinstance(node, ast.Tuple | ast.List | ast.Set) and {
        element.value for element in node.elts if isinstance(element, ast.Constant)
    } == set(Ruling.model_fields)


def test_the_base_ruling_fields_are_read_from_the_model():
    """Assembly and its replay read ``Ruling.model_fields``, so a field added
    to the base ruling reaches both."""
    assert _sites(_lists_the_ruling_fields) == []


#: The rate names of a unit price, from the dataclass that declares them.
_RATE_NAMES = frozenset(
    field.name for field in dataclasses.fields(UnitPrices) if field.name != "model"
)


def _spells_a_rate_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in _RATE_NAMES


def test_a_unit_price_rate_name_is_spelled_only_where_it_is_declared():
    """The Baseline shape check reads the rates from ``UnitPrices``, so a rate
    added there is a rate the check asks for."""
    assert {path for path, _ in _sites(_spells_a_rate_name)} == {
        "evals/harness/prices.py"
    }


#: Each name that GLOSSARY.md defines, or that one module owns, and the one
#: module that declares it. A second module that declares the name gives one
#: name two meanings.
_ONE_MEANING: dict[str, str] = {
    "Candidate": "src/katra/candidates.py",
    "Capability": "src/katra/capabilities.py",
    "Disposition": "",
    "Revision": "src/katra/answer_state.py",
    "Report": "src/katra/report.py",
    "Source": "src/katra/sources.py",
    "Standing": "evals/harness/roster.py",
    "Verdict": "src/katra/claims.py",
    "fold": "src/katra/references.py",
}


def _module_names(tree: ast.Module) -> Iterator[str]:
    """Each name a module's own top level declares."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            yield node.name
        elif isinstance(node, ast.Assign):
            yield from (
                target.id for target in node.targets if isinstance(target, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id


def test_a_defined_name_has_one_declaration():
    """A glossary term names one type, so a reader of the name reads one
    meaning. ``Disposition`` names ``reference.AsvsDisposition``, so no module
    declares the bare name."""
    declared: dict[str, set[str]] = {name: set() for name in _ONE_MEANING}
    for path in FILES:
        for name in _module_names(parse(path)):
            if name in declared:
                declared[name].add(path.relative_to(REPO_ROOT).as_posix())
    assert declared == {
        name: {owner} if owner else set() for name, owner in _ONE_MEANING.items()
    }


def _reads_an_object_digest_off_a_row(node: ast.AST) -> bool:
    """Whether ``node`` reads a digest column of :data:`DIGEST_COLUMNS` as an
    attribute of a row, and not as a column of the table."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr in DIGEST_COLUMNS.values()
        and not _is_attribute(node.value, "c", "jobs")
    )


def test_an_object_digest_is_read_through_its_column_table():
    """The object reader and ``_row_names_object`` read the digest of an object through
    ``DIGEST_COLUMNS``. A save hands ``check_job_save`` the report digest it
    compares the stored digest with. Other models hold a field of the same
    name, so the lint reads the store's module."""
    store = [REPO_ROOT / "src/katra/sql_store.py"]
    assert _sites(_reads_an_object_digest_off_a_row, store) == [
        ("src/katra/sql_store.py", "save")
    ]


def _reads_a_secret_file(node: ast.AST) -> bool:
    """Whether ``node`` opens a private file under the rule of a secret file,
    or may: a ``secret`` that is not the constant ``False`` counts, and so
    does a ``**`` argument, so that a name does not hide a read."""
    return (_calls(node, "read_private") or _calls(node, "private_fd")) and any(
        keyword.arg is None
        or keyword.arg == "secret"
        and not (
            isinstance(keyword.value, ast.Constant) and keyword.value.value is False
        )
        for keyword in node.keywords
    )


def test_a_secret_file_has_one_reader():
    """Each loader of a key or a password asks ``read_secret`` or, for the
    JSON key of the ``gcs`` row and the key of the app's own TLS,
    ``read_secret_file`` with its own error class, so the mode rule of a
    secret file has one reader."""
    assert _sites(_reads_a_secret_file) == [
        ("src/katra/config_files.py", "read_secret_file")
    ]


#: A module path under the service package, and a prompt path: the two halves
#: of a pairing that only ``.github/scripts/prompt_outcomes.toml`` states.
_MODULE_PATH = re.compile(r"^src/katra/")
_PROMPT_PATH = re.compile(r"^(?:prompts|frameworks)/.*\.md$")


def _spells(node: ast.AST, pattern: re.Pattern[str]) -> bool:
    """Whether a string constant under ``node`` matches ``pattern``."""
    return any(
        isinstance(child, ast.Constant)
        and isinstance(child.value, str)
        and bool(pattern.match(child.value))
        for child in ast.walk(node)
    )


def _pairs_a_module_with_a_prompt(node: ast.AST) -> bool:
    """A dict that maps a module path to a prompt path, or a pair of the two."""
    if isinstance(node, ast.Dict):
        return any(
            key is not None
            and _spells(key, _MODULE_PATH)
            and _spells(value, _PROMPT_PATH)
            for key, value in zip(node.keys, node.values, strict=True)
        )
    if isinstance(node, ast.Tuple | ast.List) and len(node.elts) == 2:
        module, prompt = node.elts
        return _spells(module, _MODULE_PATH) and _spells(prompt, _PROMPT_PATH)
    return False


def test_a_module_to_prompt_pairing_is_written_only_in_the_table():
    """The prompt read's map derives from the table, and the outcome tests read
    the same rows, so no Python holds a second copy of a pair."""
    assert _sites(_pairs_a_module_with_a_prompt, (*FILES, *source_files(*TESTS))) == []


def _spells_a_held_phrase(node: ast.AST) -> bool:
    """Whether ``node`` is a string constant that holds a phrase of a row of
    ``.github/scripts/held_wording.toml``."""
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(row["phrase"] in node.value for row in HELD_ROWS)
    )


def test_a_held_phrase_is_written_only_in_its_own_file():
    """The wording lints and the prompt read take each held phrase from the
    table, so no Python but the file that holds the wording spells one."""
    own = {row["file"] for row in HELD_ROWS}
    sites = _sites(_spells_a_held_phrase, (*FILES, *source_files(*TESTS)))

    assert [site for site in sites if site[0] not in own] == []


def _splits_on_a_dot(node: ast.AST) -> bool:
    """A call ``<name>.split(".")``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "split"
        and [ast.unparse(part) for part in node.args] == ["'.'"]
    )


def _resolves_a_dotted_module(node: ast.AST) -> bool:
    """An expression that builds a path from a dotted module name, in each of
    its three shapes: ``root.joinpath(*name.split("."))``,
    ``name.replace(".", "/")`` and ``f"{name.split('.')[1]}.py"``."""
    if isinstance(node, ast.Call):
        starred = any(
            isinstance(arg, ast.Starred) and _splits_on_a_dot(arg.value)
            for arg in node.args
        )
        slashed = (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "replace"
            and [ast.unparse(part) for part in node.args] == ["'.'", "'/'"]
        )
        return starred or slashed
    return (
        isinstance(node, ast.JoinedStr)
        and bool(node.values)
        and isinstance(node.values[-1], ast.Constant)
        and str(node.values[-1].value).endswith(".py")
        and any(_splits_on_a_dot(inner) for inner in ast.walk(node))
    )


def test_a_dotted_module_name_reaches_its_file_through_module_file():
    """``tests.source_tree.module_file`` builds the file of a dotted module, and
    ``import_closure`` walks the imports of a path filter through it. So no
    other function builds a module file from a dotted name."""
    sites = _sites(_resolves_a_dotted_module, (*FILES, *source_files(*TESTS)))

    assert sites == [
        ("tests/source_tree.py", "module_file"),
        # It names the folder of a package, to list the modules in it, and
        # follows no import.
        ("tests/test_vendor_neutrality.py", "_shipped_modules"),
    ]


def test_each_source_file_is_the_file_of_its_module_name():
    """``source_file`` and ``module_name`` state the place of a module in two
    directions, so each one gives back what the other takes."""
    paths = declared_subset(
        source_files(*PYTHON),
        {".github/scripts": "a script here runs by its path, and no import names it"},
    )

    assert [path for path in paths if source_file(module_name(path)) != path] == []


_PATH_PARSE = re.compile(r"location\.pathname\??\.(?:split|match)\(")


def test_a_page_parses_its_own_path_once():
    """``RUN`` in ``report_view.js`` reads the run ID from the page's path.

    Each other site reads ``RUN``, so a route change is one edit.
    """
    sites = [
        (script.relative_to(REPO_ROOT).as_posix(), number)
        for script in source_files(*PYTHON, suffixes=(".js",))
        for number, line in enumerate(
            script.read_text(encoding="utf-8").splitlines(), 1
        )
        if _PATH_PARSE.search(line)
    ]
    assert [name for name, _ in sites] == ["webapp/static/report_view.js"], sites


# The facets a need names: a need that names none of a kind's facets, or a
# finding absent from a question's ``needs``, needs every facet (ADR 0112).

#: The calls whose value is every facet of a question kind, or their count.
_EVERY_FACET = ("answer_facets", "choices_of")


def _falls_back_to_every_facet(node: ast.AST) -> bool:
    """Whether ``node`` is a function with an ``or`` that falls back to every
    facet of a kind: a later operand that is a call holding a call of
    :data:`_EVERY_FACET`, or names a variable the function binds from one. A
    comparison with every facet, as in ``answered_keys``, is not a value."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False

    def every(value: ast.AST) -> bool:
        return any(
            _calls(inner, name) for inner in ast.walk(value) for name in _EVERY_FACET
        )

    bound = {
        target.id
        for inner in ast.walk(node)
        if isinstance(inner, ast.Assign) and every(inner.value)
        for target in inner.targets
        if isinstance(target, ast.Name)
    }
    return any(
        (isinstance(operand, ast.Call) and every(operand))
        or (isinstance(operand, ast.Name) and operand.id in bound)
        for inner in ast.walk(node)
        if isinstance(inner, ast.BoolOp) and isinstance(inner.op, ast.Or)
        for operand in inner.values[1:]
    )


def test_a_need_that_names_no_facet_has_one_reader():
    """Only ``needed_facets`` turns a need that names no facet into every facet.

    ``asked_facets`` and the order's count of a finding's choices once applied
    the rule again, each to a finding absent from a question's ``needs``.
    """
    assert _sites(_falls_back_to_every_facet) == [
        ("src/katra/fact_answers.py", "needed_facets")
    ]


def _reads_a_request_body(node: ast.AST) -> bool:
    """Whether ``node`` reads a request's body or its media type by hand."""
    body_read = isinstance(node, ast.Call) and any(
        _is_attribute(node.func, method, "request")
        for method in ("json", "body", "stream", "form")
    )
    media_type = (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.lower() == "content-type"
    )
    return body_read or media_type


def test_a_request_body_has_one_reader():
    """Only ``read_body`` reads a write route's body, so each route has the
    size cap and the media-type check. ``json_body`` and ``form_body`` call
    it."""
    assert _sites(_reads_a_request_body) == [("webapp/page.py", "read_body")]


def test_a_dropped_claim_is_built_only_by_its_constructor():
    """``DroppedClaim(...)`` past :meth:`~katra.claims.DroppedClaim.of`
    is the second reader of the bounds that ``of`` cuts each agent-written value
    to. A producer that raises on a long value costs the job the report the
    mark exists to preserve."""
    assert _sites(lambda node: _calls(node, "DroppedClaim")) == []


def test_each_cause_of_a_dropped_claim_has_one_producer():
    """Each :data:`~katra.claims.DropCause` is the literal ``cause`` of one
    ``DroppedClaim.of`` call of the code that the project runs, so a reader
    of the cause reads which producer dropped the claim."""
    causes = [
        next(
            (
                keyword.value.value
                for keyword in node.keywords
                if keyword.arg == "cause" and isinstance(keyword.value, ast.Constant)
            ),
            None,
        )
        for path in FILES
        for node in ast.walk(parse(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "of"
        and _is_name(node.func.value, "DroppedClaim")
    ]
    assert sorted(causes, key=str) == sorted(get_args(DropCause))


def _applies_the_body_slack(node: ast.AST) -> bool:
    """Whether ``node`` reads ``_BODY_SLACK`` or scales a byte budget. A string
    repeated to the budget's length is a body, not a bound."""
    slack = (
        isinstance(node, ast.Name)
        and node.id == "_BODY_SLACK"
        and isinstance(node.ctx, ast.Load)
    )
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult)):
        return slack
    sides = (node.left, node.right)
    budget = any(
        isinstance(side, ast.Attribute) and side.attr == "max_total_bytes"
        for side in sides
    )
    text = any(
        isinstance(side, ast.Constant) and isinstance(side.value, str | bytes)
        for side in sides
    )
    return budget and not text


def test_the_raw_body_guard_has_one_reader():
    """Only ``max_body_bytes`` derives the raw-body guard from the byte
    budget, and only the ``/v1`` app and the web app's job routes ask it, so
    the two drivers refuse one body size."""
    searched = (*FILES, *source_files(*TESTS))

    assert _sites(_applies_the_body_slack, searched) == [
        ("src/katra/api.py", "max_body_bytes")
    ]
    assert _sites(lambda node: _calls(node, "max_body_bytes")) == [
        ("src/katra/api.py", "create_app"),
        ("src/katra/api.py", "max_control_body_bytes"),
        ("webapp/cell.py", "body_limit"),
    ]
    assert _sites(lambda node: _calls(node, "max_control_body_bytes")) == [
        ("webapp/controls_page.py", "control_body"),
    ]


def test_the_body_time_limit_has_one_reader():
    """Only ``body_seconds`` reads the rate and the grace of a body read, and
    only the ``/v1`` body guard and the web app's ``read_body`` ask it, so
    the two apps wait the same time for a body of one size."""
    assert _sites(
        lambda node: _loads(node, "BODY_MIN_RATE") or _loads(node, "BODY_GRACE_SECONDS")
    ) == [("src/katra/api.py", "body_seconds")]
    assert _sites(lambda node: _calls(node, "body_seconds")) == [
        ("src/katra/api.py", "__call__"),
        ("webapp/page.py", "read_body"),
    ]


# The rules a docstring calls "the one reader" of, each with its own match.


def _loads(node: ast.AST, name: str) -> bool:
    """Whether ``node`` reads the name ``name``."""
    return (
        isinstance(node, ast.Name)
        and node.id == name
        and isinstance(node.ctx, ast.Load)
    )


#: The quote fields of a model's answer, which a dumped element holds no more.
_QUOTE_FIELD_NAMES = frozenset(get_args(ElementSourceField))


def _reads_a_quote_field(node: ast.AST) -> bool:
    """Whether ``node`` reads the table of the quote fields, or reads one quote
    field off a mapping by its name: ``element["source_label"]`` or
    ``element.get("source_label")``."""
    keyed = (
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value in _QUOTE_FIELD_NAMES
    )
    got = (
        _calls(node, "get")
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value in _QUOTE_FIELD_NAMES
    )
    return keyed or got or _loads(node, "_CITATION_FIELDS")


def _loads_attribute(node: ast.AST, attr: str) -> TypeGuard[ast.Attribute]:
    """Whether ``node`` reads an attribute named ``attr``."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attr
        and isinstance(node.ctx, ast.Load)
    )


def _is_constant(node: ast.AST, value: object) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _names_the_key(node: ast.AST, constant: str, text: str) -> bool:
    """Whether ``node`` is the key ``text``: a read of the name ``constant``,
    a read of it as an attribute of its module, or the text."""
    return (
        _loads(node, constant)
        or _loads_attribute(node, constant)
        or _is_constant(node, text)
    )


def _key_read(node: ast.AST) -> ast.expr | None:
    """The key at which ``node`` reads a mapping: a subscript, a ``get``, a
    ``pop`` or a ``getenv`` with the key as its first argument, or
    ``key.of(state)`` or ``key.required(state)``, the typed reads of a
    structured state key."""
    if isinstance(node, ast.Subscript):
        return node.slice if isinstance(node.ctx, ast.Load) else None
    if not isinstance(node, ast.Call):
        return None
    typed = _calls(node, "of") or _calls(node, "required")
    if typed and isinstance(node.func, ast.Attribute):
        return node.func.value
    if any(_calls(node, call) for call in ("get", "pop", "getenv")) and node.args:
        return node.args[0]
    return None


def _reads_the_key(node: ast.AST, constant: str, text: str) -> bool:
    """Whether ``node`` reads a value at the key ``text`` (:func:`_key_read`),
    in each spelling of :func:`_names_the_key`."""
    key = _key_read(node)
    return key is not None and _names_the_key(key, constant, text)


def _reads_the_verdict_rule(node: ast.AST) -> bool:
    """Whether ``node`` reads the verdict rule.

    It reads the verdict statuses, or tests a fate for membership in a set of
    critic fates.
    """
    if _loads(node, "VERDICT_STATUSES") or _loads_attribute(node, "VERDICT_STATUSES"):
        return True
    return isinstance(node, ast.Compare) and any(
        isinstance(op, (ast.In, ast.NotIn)) and _holds_the_fates(right)
        for op, right in zip(node.ops, node.comparators, strict=True)
    )


#: The constants that each name one critic fate or side, and their values.
_ONE_FATE_CONSTANTS = {"OMITTED": OMITTED, "UNRULED": UNRULED}

#: Every critic fate and archived side a literal collection can spell.
_FATE_VALUES = frozenset({*FATES, UNRULED})


def _holds_the_fates(node: ast.AST) -> bool:
    """Whether ``node`` names a set of critic fates.

    Anywhere inside it, it reads a constant of the rule, calls ``get_args`` of
    a fate type, or holds a literal collection of two or more critic fates.
    """
    return any(_names_the_fates(part) for part in ast.walk(node))


def _names_the_fates(node: ast.AST) -> bool:
    """Whether one node of a membership test names a set of critic fates."""
    names = ("NO_VERDICT_FATES", "NO_VERDICT_SIDES")
    if any(_loads(node, name) or _loads_attribute(node, name) for name in names):
        return True
    if _calls(node, "get_args") and node.args:
        return any(
            _loads(node.args[0], kind) or _loads_attribute(node.args[0], kind)
            for kind in ("VerdictStatus", "NoVerdictFate")
        )
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return False
    members = [_fate_value(element) for element in node.elts]
    return len(members) > 1 and all(member in _FATE_VALUES for member in members)


def _fate_value(node: ast.AST) -> object:
    """The value a collection member spells: a constant, or a fate constant's value."""
    if isinstance(node, ast.Constant):
        return node.value
    return next(
        (
            value
            for name, value in _ONE_FATE_CONSTANTS.items()
            if _loads(node, name) or _loads_attribute(node, name)
        ),
        None,
    )


def _parses_a_version_segment(node: ast.AST) -> bool:
    return _calls(node, "ascii_int") and isinstance(node.args[0], ast.Subscript)


def _reads_an_answer_status(node: ast.AST) -> bool:
    """Whether ``node`` reads the answered statuses, or an unanswered count,
    or adds the two unanswered counts."""
    if _loads(node, "_ANSWERED"):
        return True
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.Add) and {
            getattr(node.left, "attr", ""),
            getattr(node.right, "attr", ""),
        } == {
            "unvoted_count",
            "stale_count",
        }
    if isinstance(node, ast.Subscript):
        key = node.slice
    elif _calls(node, "get") and node.args:
        key = node.args[0]
    else:
        return False
    return _is_constant(key, "unvoted") or _is_constant(key, "stale")


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ("score.unvoted_count + score.stale_count", True),
        ("score.stale_count + score.unvoted_count", True),
        ('counts["unvoted"]', True),
        ('counts.get("stale", 0)', True),
        ("score.unvoted_count - score.stale_count", False),
        ("score.unvoted_count + score.flagged_count", False),
        ("score.stale_count", False),
    ],
)
def test_the_answer_status_lint_reads_each_spelling(expression: str, refused: bool):
    found = any(
        _reads_an_answer_status(node) for node in ast.walk(ast.parse(expression))
    )
    assert found is refused


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ("fate in VERDICT_STATUSES", True),
        ("fate in critic_yield.VERDICT_STATUSES", True),
        ("fate not in NO_VERDICT_FATES", True),
        ("row.archived not in NO_VERDICT_SIDES", True),
        ("fate in frozenset(NO_VERDICT_FATES)", True),
        ("fate in {*NO_VERDICT_FATES}", True),
        ('fate in (OMITTED, "returned")', True),
        ('fate in ("omitted", "returned", "unruled")', True),
        ("fate in frozenset(get_args(NoVerdictFate))", True),
        ('fate in frozenset(("omitted", "returned"))', True),
        ('fate in ("OMITTED", "rejected")', False),
        ('fate in ("returned", "omitted")', True),
        ('fate in {"confirmed", "needs-info", "rejected"}', True),
        ("fate in get_args(VerdictStatus)", True),
        ("fate in get_args(NoVerdictFate)", True),
        ("fate in get_args(claims.VerdictStatus)", True),
        ("fate in critic_yield.NO_VERDICT_FATES", True),
        ('fate in ("rejected",)', False),
        ('fate in ("omitted",)', False),
        ('fate in ("omitted", "wrong_value")', False),
        ("has_verdict(fate)", False),
        ("{*NO_VERDICT_FATES, UNRULED}", False),
        ("no_verdict_line(apart, NO_VERDICT_FATES)", False),
    ],
)
def test_the_verdict_rule_lint_reads_each_spelling(expression: str, refused: bool):
    found = any(
        _reads_the_verdict_rule(node) for node in ast.walk(ast.parse(expression))
    )
    assert found is refused


def _reads_a_flow_label(node: ast.AST) -> bool:
    return _loads_attribute(node, "label") and _calls(node.value, "parse_flow_id")


#: The score fields that hold an extraction's endpoint keys.
_ENDPOINT_FIELDS = frozenset({"endpoint_missing", "missing", "matched"})


def _splits_the_zones_of_a_score(node: ast.AST) -> bool:
    """A comprehension over a score's endpoint keys that keeps the zones."""
    if not isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp):
        return False
    over_keys = any(
        isinstance(sub, ast.Attribute) and sub.attr in _ENDPOINT_FIELDS
        for generator in node.generators
        for sub in ast.walk(generator.iter)
    )
    keeps_zones = any(
        _calls(sub, "is_zone")
        for generator in node.generators
        for test in generator.ifs
        for sub in ast.walk(test)
    )
    return over_keys and keeps_zones


def _scores_an_assertion_run(node: ast.AST) -> bool:
    """A function that takes a signed reference and an assertion run."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    annotations = {
        ast.unparse(argument.annotation)
        for argument in (*node.args.args, *node.args.kwonlyargs)
        if argument.annotation is not None
    }
    return {"SignedReference", "AssertionResult"} <= annotations


def _keys_a_crossing(node: ast.AST) -> bool:
    return (
        _calls(node, "_endpoint_key")
        and bool(node.args)
        and _loads_attribute(node.args[0], "flow_id")
    )


def _counts_spellings(node: ast.AST) -> bool:
    """A count of a reference's spellings: ``len`` of them anywhere, or a
    comparison of them with a literal tuple."""
    if isinstance(node, ast.Call) and _calls(node, "len") and node.args:
        return _loads_attribute(node.args[0], "spellings")
    if not isinstance(node, ast.Compare):
        return False
    sides = (node.left, *node.comparators)
    return any(_loads_attribute(side, "spellings") for side in sides) and any(
        isinstance(side, ast.Tuple) for side in sides
    )


def _finds_an_assumed_zone(node: ast.AST) -> bool:
    if not isinstance(node, ast.Compare):
        return False
    sides = (node.left, *node.comparators)
    return any(_loads_attribute(side, "attribute") for side in sides) and any(
        _names_the_key(side, "ZONE_ATTRIBUTE", ZONE_ATTRIBUTE) for side in sides
    )


def _places_a_field_question(node: ast.AST) -> bool:
    return isinstance(node, ast.Subscript) and _calls(node.value, "group_of")


def _counts_a_charge(node: ast.AST) -> bool:
    return (
        _calls(node, "get")
        and isinstance(node.func, ast.Attribute)
        and _loads(node.func.value, "charged")
    )


def _renames_the_carried_answers(node: ast.AST) -> bool:
    return (
        _calls(node, "renamed")
        and bool(node.args)
        and _loads_attribute(node.args[0], "carried")
    )


def _walks_the_scoped_controls(node: ast.AST) -> bool:
    return isinstance(node, ast.For) and _loads(node.iter, "IN_SCOPE")


def _reads_a_unit_text(node: ast.AST) -> bool:
    return (
        _calls(node, "requirement_text")
        or _calls(node, "published_text")
        or _loads(node, "_TEXT_BY_ID")
        or _loads(node, "_NAME_BY_ID")
    )


def _marks_a_read_back(node: ast.AST) -> bool:
    return _is_constant(node, "stored") or (
        _loads_attribute(node, "context") and _loads(node.value, "info")
    )


def _opens_an_answered_row(node: ast.AST) -> bool:
    if not _calls(node, "model_copy"):
        return False
    return any(
        keyword.arg == "update"
        and isinstance(keyword.value, ast.Dict)
        and any(
            _is_constant(key, "value") and _loads(value, "UNKNOWN")
            for key, value in zip(keyword.value.keys, keyword.value.values)
            if key is not None
        )
        for keyword in node.keywords
    )


def _reads_a_requirement_level(node: ast.AST) -> bool:
    return _calls(node, "requirement_level") or _loads(node, "_LEVEL_BY_ID")


#: The admission bounds a job is held to.
_ADMISSION_BOUNDS = frozenset(
    {"max_jobs_per_window", "max_tokens_per_window", "global_max_tokens_per_window"}
)


def _compares_an_admission_bound(node: ast.AST) -> bool:
    return isinstance(node, ast.Compare) and any(
        isinstance(side, ast.Attribute) and side.attr in _ADMISSION_BOUNDS
        for side in (node.left, *node.comparators)
    )


def _finds_a_stated_protocol(node: ast.AST) -> bool:
    if isinstance(node, ast.Tuple):
        return len(node.elts) == 2 and _is_constant(node.elts[1], "protocol")
    if not isinstance(node, ast.Compare):
        return False
    sides = (node.left, *node.comparators)
    return any(_is_constant(side, "protocol") for side in sides) and any(
        _loads_attribute(side, "attribute") for side in sides
    )


def _names_the_stated_attributes(node: ast.AST) -> Iterable[ast.AST]:
    """The pair in the ``Literal`` that defines the ``StatedAttribute`` type. A
    pair in any other ``Literal`` stays a match."""
    return [
        value.slice
        for value in _defined(node, "StatedAttribute", "src/katra/basis.py")
        if isinstance(value, ast.Subscript) and _is_name(value.value, "Literal")
    ]


def _counts_element_ids(node: ast.AST) -> bool:
    if not (_calls(node, "Counter") and node.args):
        return False
    counted = node.args[0]
    return (
        isinstance(counted, ast.ListComp | ast.GeneratorExp)
        and _loads_attribute(counted.elt, "id")
        and _loads(counted.elt.value, "element")
    )


def _compares_a_slug(node: ast.AST) -> bool:
    """A comparison with the slug of an ID. Each site reads the slug through
    ``id_slug``: the row "the slug half of an element ID" holds that."""
    return isinstance(node, ast.Compare) and any(
        _calls(side, "id_slug") for side in (node.left, *node.comparators)
    )


def _reads_a_cache_rule(node: ast.AST) -> bool:
    return _loads_attribute(node, "prompt_cache") or _calls(node, "accepts")


def _calls_each(node: ast.AST, *names: str) -> bool:
    """Whether ``node`` holds a call of each of ``names``."""
    return all(any(_calls(part, name) for part in ast.walk(node)) for name in names)


def _joins(node: ast.AST, *names: str) -> bool:
    """A boolean expression that calls each of ``names``."""
    return isinstance(node, ast.BoolOp) and _calls_each(node, *names)


def _compares_an_origin(node: ast.AST) -> bool:
    return _compares_with(node, "answer") and any(
        _loads_attribute(part, "origin") for part in (node.left, *node.comparators)
    )


def _compares_a_value_with_absent(node: ast.AST) -> bool:
    """A comparison of a row's ``value`` with ``ABSENT`` or ``"absent"``, also
    as a member of a tuple or a set, or a test for ``ABSENT`` among values."""
    if not isinstance(node, ast.Compare):
        return False
    if _loads(node.left, "ABSENT") and isinstance(node.ops[0], ast.In | ast.NotIn):
        return True
    parts = [node.left, *node.comparators]
    members = [
        member
        for part in parts
        if isinstance(part, ast.Tuple | ast.Set)
        for member in part.elts
    ]
    return any(
        _loads(part, "ABSENT") or _is_constant(part, "absent")
        for part in parts + members
    ) and any(_loads_attribute(part, "value") for part in parts)


def _reads_a_no_answer(node: ast.AST) -> bool:
    """A read of the value that an answer of "no" writes."""
    if isinstance(node, ast.Subscript):
        return _loads_attribute(node.value, "values") and _is_constant(node.slice, "no")
    return (
        _calls(node, "get")
        and isinstance(node.func, ast.Attribute)
        and _loads_attribute(node.func.value, "values")
        and bool(node.args)
        and _is_constant(node.args[0], "no")
    )


def _ends_a_job(node: ast.AST) -> bool:
    """A boolean expression that asks both halves of an ended job."""
    return _joins(node, "readable") and any(
        _loads(part, "TERMINAL_STATUSES") for part in ast.walk(node)
    )


def _folds_a_quote(node: ast.AST) -> bool:
    """A fold of the quote of a span, or a fold of each span of the support of
    an observation, which holds each span as its Source label and its quote."""
    of_a_span = (
        _calls(node, "normalize")
        and bool(node.args)
        and _loads_attribute(node.args[0], "quote")
    )
    of_a_support = (
        isinstance(node, ast.GeneratorExp | ast.ListComp | ast.SetComp)
        and any(_loads_attribute(each.iter, "support") for each in node.generators)
        and _calls(node.elt, "normalize")
    )
    return of_a_span or of_a_support


def _opens_an_attribute(node: ast.AST) -> bool:
    """A function that asks both ways an attribute stays open: the reading of
    its value, and the zone an Assumption names, of a model or of the typed
    graph."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    of_a_model = _calls_each(node, "held_state", "assumed_zone_elements")
    of_the_graph = _calls_each(node, "assumed_zones") and any(
        _loads_attribute(part, "reading") for part in ast.walk(node)
    )
    return of_a_model or of_the_graph


def _merges_the_shared_tier_nodes(node: ast.AST) -> bool:
    """A dict display that unpacks ``_SHARED_TIER_NODES``, or a ``dict`` call
    that copies it."""
    unpacked = isinstance(node, ast.Dict) and any(
        key is None and _loads(value, "_SHARED_TIER_NODES")
        for key, value in zip(node.keys, node.values, strict=True)
    )
    copied = _calls(node, "dict") and any(
        _loads(inner, "_SHARED_TIER_NODES") for inner in ast.walk(node)
    )
    return unpacked or copied


def _spells_an_unknown_key(node: ast.AST) -> bool:
    """A tuple of each field of an open fact's key, in the key's order."""
    return (
        isinstance(node, ast.Tuple)
        and len(node.elts) == len(UNKNOWN_KEY_FIELDS)
        and all(
            _loads_attribute(part, field)
            for part, field in zip(node.elts, UNKNOWN_KEY_FIELDS, strict=True)
        )
    )


def _digests(node: ast.AST, read: str) -> bool:
    """A sha256 over the value of a ``read`` call: ``encode`` for a text,
    ``read_bytes`` for a file."""
    return _calls(node, "sha256") and bool(node.args) and _calls(node.args[0], read)


#: The two digest functions of a produced claim.
_CLAIM_DIGESTS = frozenset(
    {"evals.harness.content.structural", "evals.harness.content.prose"}
)


@cache
def _digest_names() -> tuple[frozenset[str], frozenset[str]]:
    """The local names that an import in :data:`FILES` binds to a digest
    function, and to the module that holds the digest functions."""
    bound = [imports(parse(path)).items() for path in FILES]
    functions = {
        local for pairs in bound for local, dotted in pairs if dotted in _CLAIM_DIGESTS
    }
    modules = {
        local
        for pairs in bound
        for local, dotted in pairs
        if dotted == "evals.harness.content"
    }
    return frozenset(functions), frozenset(modules)


def _digests_a_claim(node: ast.AST) -> bool:
    """A call of a digest function of a produced claim, through any import."""
    if not isinstance(node, ast.Call):
        return False
    functions, modules = _digest_names()
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in functions
    return (
        isinstance(func, ast.Attribute)
        and f"evals.harness.content.{func.attr}" in _CLAIM_DIGESTS
        and _is_name(func.value, *modules)
    )


def _lists_a_store(node: ast.AST) -> bool:
    """A ``.list()`` call with no argument: the keys of an object store."""
    return (
        isinstance(node, ast.Call)
        and _loads_attribute(node.func, "list")
        and not node.args
        and not node.keywords
    )


def _folds_each_fragment(node: ast.AST) -> bool:
    """Whether ``node`` is a loop or a comprehension over ``fragments(...)``
    that calls ``normalize``."""
    iters: list[ast.expr]
    if isinstance(node, ast.For):
        iters = [node.iter]
    elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        iters = [each.iter for each in node.generators]
    else:
        return False
    return any(_calls(each, "fragments") for each in iters) and any(
        _calls(inner, "normalize") for inner in ast.walk(node)
    )


def _gates_a_projected_model(node: ast.AST) -> bool:
    """A function that calls ``validate`` and ``_projected_model``: it puts a
    projected model through the validity gate."""
    return isinstance(node, ast.FunctionDef) and _calls_each(
        node, "validate", "_projected_model"
    )


@dataclasses.dataclass(frozen=True)
class _OneReader:
    """A rule that one function reads.

    ``match`` finds each node that applies the rule, ``reader`` is the site
    that reads it, and ``others`` keys each other site that ``match`` finds
    to the reason it is no second reader. ``within`` is the path prefix of the
    sites the rule covers, or several prefixes.
    """

    match: Callable[[ast.AST], bool]
    reader: Site
    others: dict[Site, str]
    within: str | tuple[str, ...]


def _compares_an_accepted_amount_with_zero(node: ast.AST) -> bool:
    """A comparison of a cap or an accepted amount with ``0``: the rule that
    refuses an acceptance of $0."""
    if not (isinstance(node, ast.Compare) and len(node.comparators) == 1):
        return False
    pair = (node.left, node.comparators[0])
    zero = [
        isinstance(side, ast.Constant)
        and type(side.value) in (int, float)
        and side.value == 0
        for side in pair
    ]
    named = [
        any(word in ast.unparse(side).lower() for word in ("cap", "accepted"))
        for side in pair
    ]
    return (zero[0] and named[1]) or (zero[1] and named[0])


def _cuts_the_slug_of_an_id(node: ast.AST) -> bool:
    """``<ID>.partition(":")[2]``, or the last item of a split at the first
    colon: the slug half of an ID."""
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
    ):
        return False
    cut = ast.unparse(node)
    owner = ast.unparse(node.value.func.value)
    return cut.removeprefix(owner) in {
        ".partition(':')[2]",
        ".partition(':')[-1]",
        ".split(':', 1)[1]",
        ".split(':', 1)[-1]",
        ".split(':', maxsplit=1)[1]",
        ".split(':', maxsplit=1)[-1]",
    }


def _builds_a_section_key(node: ast.AST) -> bool:
    """A tuple of a label, a start and an end, or a
    :class:`~katra.sections.PlanSection`:
    the key of a section, built again."""
    if _calls(node, "PlanSection"):
        return True
    if not isinstance(node, ast.Tuple) or len(node.elts) != 3:
        return False
    names = []
    for element in node.elts:
        if isinstance(element, ast.Attribute):
            names.append(element.attr)
        elif (
            isinstance(element, ast.Subscript)
            and isinstance(element.slice, ast.Constant)
            and isinstance(element.slice.value, str)
        ):
            names.append(element.slice.value)
        else:
            return False
    return names == ["label", "start", "end"]


def _compares_speakers(node: ast.AST) -> bool:
    """A comparison of the ``speaker`` of two statements: the rule of a
    correction, written again."""
    return isinstance(node, ast.Compare) and any(
        isinstance(side, ast.Attribute) and side.attr == "speaker"
        for side in (node.left, *node.comparators)
    )


def _catches_a_slug_fault(node: ast.AST) -> bool:
    """A ``try`` that calls ``normalize_name`` and catches ``ValueError``:
    the gate's name key, written again."""
    return (
        isinstance(node, ast.Try)
        and any(
            _calls(inner, "normalize_name")
            for statement in node.body
            for inner in ast.walk(statement)
        )
        and any(
            handler.type is not None
            and any(_is_name(caught, "ValueError") for caught in ast.walk(handler.type))
            for handler in node.handlers
        )
    )


def _names_the_file_of_an_audit(node: ast.AST) -> bool:
    """An f-string that puts ``.jsonl`` after an audit ID."""
    return isinstance(node, ast.JoinedStr) and "audit_id}.jsonl" in ast.unparse(node)


def _joins_the_claim_arrays(node: ast.AST) -> bool:
    """A tuple or list that unpacks ``claims``, ``mitigated_claims`` and
    ``rejected_claims``: :meth:`~katra.claims.FrameworkAnalysis.all_claims`,
    written again."""
    if not isinstance(node, ast.Tuple | ast.List):
        return False
    unpacked = {
        element.value.attr
        for element in node.elts
        if isinstance(element, ast.Starred) and isinstance(element.value, ast.Attribute)
    }
    return unpacked >= {"claims", "mitigated_claims", "rejected_claims"}


def _cuts_into_batches(node: ast.AST) -> bool:
    """A ``range(0, len(...), size)``: the start of each batch of one size,
    which :func:`~katra.sequences.batched` gives."""
    return (
        _calls(node, "range")
        and len(node.args) == 3
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == 0
        and _calls(node.args[1], "len")
    )


def _tests_a_role_of_a_permission_row(node: ast.AST) -> bool:
    """A membership test on the roles of one row of ``PERMISSIONS``, such as
    ``role in PERMISSIONS[permission].roles``."""
    return (
        isinstance(node, ast.Compare)
        and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)
        and any(
            _is_attribute(compared, "roles")
            and isinstance(compared.value, ast.Subscript)
            and _is_name(compared.value.value, "PERMISSIONS")
            for compared in node.comparators
        )
    )


def _tests_a_nodes_table(node: ast.AST) -> bool:
    """A membership test on a ``nodes`` attribute of any owner, such as
    ``binding in sampling.nodes``."""
    return (
        isinstance(node, ast.Compare)
        and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)
        and any(_is_attribute(compared, "nodes") for compared in node.comparators)
    )


def _divides(node: ast.AST) -> bool:
    """Whether ``node`` holds a division. A ``/`` whose result reads a file, as
    in ``(root / name).read_text()``, joins a path."""
    joins = {
        id(inner.value)
        for inner in ast.walk(node)
        if isinstance(inner, ast.Attribute) and inner.attr == "read_text"
    }
    return any(
        isinstance(inner, ast.BinOp)
        and isinstance(inner.op, ast.Div)
        and id(inner) not in joins
        for inner in ast.walk(node)
    )


def _divides_under_a_guard(node: ast.AST) -> bool:
    """A guard on a division: ``a / b if b else ...``, either way round, or
    ``if not b: return 0.0`` before the division."""
    if isinstance(node, ast.IfExp):
        return _divides(node.body) or _divides(node.orelse)
    return (
        isinstance(node, ast.If)
        and len(node.body) == 1
        and isinstance(node.body[0], ast.Return)
        and isinstance(node.body[0].value, ast.Constant)
        and node.body[0].value.value in (0.0, 1.0)
        and isinstance(node.body[0].value.value, float)
    )


def _spells_the_silent_causes(node: ast.AST) -> bool:
    """Whether ``node`` is a literal collection of exactly ``place`` and ``unled``."""
    return isinstance(node, (ast.Tuple, ast.List, ast.Set)) and {
        element.value for element in node.elts if isinstance(element, ast.Constant)
    } == {"place", "unled"}


def _maps_label_to_text(node: ast.AST) -> bool:
    """Whether ``node`` builds a mapping of each source's label to its text."""
    return (
        isinstance(node, ast.DictComp)
        and _is_attribute(node.key, "label")
        and _is_attribute(node.value, "text")
    )


def _keys_quotes_checked(node: ast.AST) -> bool:
    """``nodes.parked(PARKED_QUOTES_CHECKED)`` or ``nodes.key("quotes_checked")``,
    with the artifact in each spelling of :func:`_names_the_key`."""
    return (
        isinstance(node, ast.Call)
        and (_calls(node, "parked") or _calls(node, "key"))
        and any(
            _names_the_key(arg, "PARKED_QUOTES_CHECKED", PARKED_QUOTES_CHECKED)
            for arg in node.args
        )
    )


def _gets_parked_quotes_checked(node: ast.AST) -> bool:
    """A read of the parked key (:func:`_key_read`)."""
    key = _key_read(node)
    return key is not None and _keys_quotes_checked(key)


def _is_quotes_checked(node: ast.AST) -> bool:
    return _is_name(node, "quotes_checked") or (
        isinstance(node, ast.Attribute) and node.attr == "quotes_checked"
    )


def _tests(node: ast.AST) -> list[ast.AST]:
    """The expressions ``node`` reads for their truth or compares."""
    match node:
        case ast.Compare(left=left, comparators=comparators):
            return [left, *comparators]
        case ast.If(test=test) | ast.IfExp(test=test) | ast.While(test=test):
            return [test]
        case ast.BoolOp(values=values):
            return list(values)
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            return [operand]
        case ast.Call(func=ast.Name(id="bool"), args=args):
            return list(args)
    return []


def _reads_quotes_checked(node: ast.AST) -> bool:
    """``quotes_checked`` compared or read for its truth, on a name or an
    attribute: ``is``, ``==``, ``if``, ``... if ... else``, ``and``, ``or``,
    ``not`` and ``bool()``."""
    return any(_is_quotes_checked(part) for part in _tests(node))


def _reads_absent_source_texts(node: ast.AST) -> bool:
    """A read that answers for a missing map of source texts.

    ``source_texts`` compared, read for its truth or put first in an ``or``,
    ``STATE_SOURCE_TEXTS.of(state) or ...``,
    ``state.get(STATE_SOURCE_TEXTS) or ...`` and
    ``state.get(STATE_SOURCE_TEXTS, default)``.
    """
    match node:
        case ast.BoolOp(op=ast.Or(), values=[first, *_]) if _reads_the_key(
            first, "STATE_SOURCE_TEXTS", STATE_SOURCE_TEXTS
        ):
            return True
        case ast.Call(func=ast.Attribute(attr="get"), args=[key, _]):
            return _names_the_key(key, "STATE_SOURCE_TEXTS", STATE_SOURCE_TEXTS)
    return any(_is_name(part, "source_texts") for part in _tests(node))


def test_a_job_s_source_texts_are_mapped_once():
    """Only ``source_texts`` maps a job's sources to their texts; the service
    and the harness call it."""
    assert _sites(_maps_label_to_text) == [("src/katra/execution.py", "source_texts")]


def test_only_the_run_origin_reads_what_a_run_does_first():
    """Only ``run_origin`` calls ``run_start_of``, so a page reads what a run
    does first from the one read and never picks the job it starts from."""
    assert _sites(lambda node: _calls(node, "run_start_of")) == [
        ("src/katra/job_state.py", "run_origin")
    ]


def test_the_silent_causes_are_spelled_once():
    """Only ``losses.SILENT`` spells the causes that name nothing at the place;
    every other site reads that constant."""
    assert _sites(_spells_the_silent_causes) == [
        ("evals/harness/losses.py", MODULE_OWNER)
    ]


def _reads_the_lanes_of_a_capture(node: ast.AST) -> bool:
    """``material["lanes"]`` or ``material.get("lanes")``."""
    match node:
        case ast.Subscript(slice=ast.Constant(value="lanes"), ctx=ast.Load()):
            return True
    return (
        _calls(node, "get") and bool(node.args) and _is_constant(node.args[0], "lanes")
    )


def _reads_the_evidence_routes(node: ast.AST) -> bool:
    """``DISPOSITION_FOR_EVIDENCE.values()``: the dispositions that are routes."""
    match node:
        case ast.Call(
            func=ast.Attribute(
                value=ast.Name(id="DISPOSITION_FOR_EVIDENCE"), attr="values"
            )
        ):
            return True
    return False


def _counts_a_refused_attempt(node: ast.AST) -> bool:
    """``limiter.refused(...)``: the count of a refused attempt of an address."""
    match node:
        case ast.Call(func=ast.Attribute(attr="refused")):
            return True
    return False


def _compares_an_account_kind(node: ast.AST) -> bool:
    """A compare with the kind ``"machine"`` or ``"person"`` on one side."""
    return _compares_with(node, "machine") or _compares_with(node, "person")


def _seals_with_aes_gcm(verb: str) -> Callable[[ast.AST], bool]:
    """A ``verb`` call on an ``AESGCM`` object: ``AESGCM(key).encrypt(...)``
    or ``AESGCM(key).decrypt(...)``."""

    def match(node: ast.AST) -> bool:
        match node:
            case ast.Call(
                func=ast.Attribute(
                    value=ast.Call(func=ast.Name(id="AESGCM")), attr=name
                )
            ):
                return name == verb
        return False

    return match


def _reads_the_client_address(node: ast.AST) -> bool:
    """A read of a connection's TCP peer, ``connection.client.host``, or the
    name of the ``X-Forwarded-For`` header."""
    match node:
        case ast.Attribute(value=ast.Attribute(attr="client"), attr="host"):
            return True
        case ast.Constant(value=str(text)):
            return text.lower() == "x-forwarded-for"
    return False


def _makes_an_http_client(node: ast.AST) -> bool:
    """A construction of an ``httpx`` client or of Authlib's ``httpx``
    OAuth 2 client."""
    match node:
        case ast.Call(
            func=ast.Attribute(
                value=ast.Name(id="httpx"), attr="Client" | "AsyncClient"
            )
        ):
            return True
        case ast.Call(func=ast.Name(id="OAuth2Client" | "AsyncOAuth2Client")):
            return True
    return False


def _decodes_a_checked_token(node: ast.AST) -> bool:
    """A ``jwt.decode`` or ``jwt.decode_complete`` that checks the signature:
    each call that does not pass ``"verify_signature": False``."""
    match node:
        case ast.Call(
            func=ast.Attribute(
                value=ast.Name(id="jwt"), attr="decode" | "decode_complete"
            )
        ):
            return not any(
                isinstance(part, ast.Dict)
                and any(
                    _is_constant(key, "verify_signature") and _is_constant(value, False)
                    for key, value in zip(part.keys, part.values, strict=True)
                    if key is not None
                )
                for part in ast.walk(node)
            )
    return False


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("httpx.Client(transport=t)", True),
        ("httpx.AsyncClient()", True),
        ("OAuth2Client(client_id=c)", True),
        ("oidc.Client(client_id, secret)", False),
        ("jwt.decode(token, key, algorithms=['RS256'])", True),
        ("jwt.decode_complete(token, key)", True),
        ("jwt.decode(token, options={'verify_signature': False})", False),
        ("base64.decode(text)", False),
    ],
)
def test_the_client_and_token_lints_read_each_spelling(expression, found):
    tree = ast.parse(expression)
    matches = (_makes_an_http_client, _decodes_a_checked_token)
    assert any(match(node) for node in ast.walk(tree) for match in matches) is found


def _names_the_generated_key(node: ast.AST) -> bool:
    """A spelling of the path of ``secret.key``, or a read of a key file
    under a hand-made environment."""
    return _names_the_key(node, "GENERATED_KEY_NAME", GENERATED_KEY_NAME) or (
        _calls(node, "read_secret_file")
        and any(isinstance(arg, ast.Dict) for arg in node.args)
    )


def test_secret_key_has_one_reader():
    """Only ``load_keys`` finds ``secret.key`` and only ``_read_generated``
    reads it under the rules of the file that ``KATRA_SECRET_KEY_FILE``
    names, so the start and a save read the file one way."""
    found = [
        site
        for site in _sites(
            _apart_from(
                _names_the_generated_key,
                partial(
                    _defined,
                    constant="GENERATED_KEY_NAME",
                    module="src/katra/secret_key.py",
                ),
            )
        )
        if not site[0].startswith("tests/")
    ]
    assert found == [
        ("src/katra/secret_key.py", "_read_generated"),
        ("src/katra/secret_key.py", "load_keys"),
    ]


def test_only_the_secret_key_module_holds_the_cipher():
    """Only ``encrypt`` and ``decrypt`` name ``AESGCM``, so no other code
    writes or reads a stored secret around their form."""
    assert _sites(lambda node: _is_name(node, "AESGCM")) == [
        ("src/katra/secret_key.py", "decrypt"),
        ("src/katra/secret_key.py", "encrypt"),
    ]


def _builds_an_html_response(node: ast.AST) -> bool:
    """Whether ``node`` builds an ``HTMLResponse``, or a response whose
    ``media_type`` names ``text/html``."""
    return _calls(node, "HTMLResponse") or (
        isinstance(node, ast.Call)
        and any(
            keyword.arg == "media_type"
            and isinstance(keyword.value, ast.Constant)
            and "text/html" in str(keyword.value.value)
            for keyword in node.keywords
        )
    )


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("HTMLResponse(page)", True),
        ("fastapi.responses.HTMLResponse(page, status_code=400)", True),
        ("Response(page, media_type='text/html; charset=utf-8')", True),
        ("Response(rows, media_type='text/csv')", False),
        ("JSONResponse(body)", False),
    ],
)
def test_the_html_response_lint_reads_each_spelling(expression, found):
    tree = ast.parse(expression)
    assert any(_builds_an_html_response(node) for node in ast.walk(tree)) is found


def test_only_the_page_response_builds_an_html_response():
    """``webapp.page.response`` adds the Content-Security-Policy with
    ``frame-ancestors 'none'`` (ADR 0141), so no other site builds an HTML
    response and serves a page without it."""
    assert _sites(_builds_an_html_response) == [("webapp/page.py", "response")]


def _reads_the_same_origin_rule(node: ast.AST) -> bool:
    """Whether ``node`` loads ``SAME_ORIGIN_EXEMPT`` or ``WRITE_METHODS``, by
    its bare name or as an attribute of a module."""
    names = ("SAME_ORIGIN_EXEMPT", "WRITE_METHODS")
    named = _is_name(node, *names) or (
        isinstance(node, ast.Attribute) and node.attr in names
    )
    return named and isinstance(getattr(node, "ctx", None), ast.Load)


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("method in WRITE_METHODS", True),
        ("row.credential in SAME_ORIGIN_EXEMPT", True),
        ("method in authorization.WRITE_METHODS", True),
        ("row.credential in authorization.SAME_ORIGIN_EXEMPT", True),
        ("row.needs_same_origin(method)", False),
    ],
)
def test_the_same_origin_lint_reads_each_spelling(expression, found):
    tree = ast.parse(expression)
    assert any(_reads_the_same_origin_rule(node) for node in ast.walk(tree)) is found


def test_only_needs_same_origin_reads_the_same_origin_rule():
    """``RouteRow.needs_same_origin`` is the one reader of which request needs
    ``Sec-Fetch-Site: same-origin`` (ADR 0141), so no guard rebuilds the rule
    from the write methods and the exemption table."""
    assert _sites(_reads_the_same_origin_rule) == [
        ("src/katra/authorization.py", "needs_same_origin")
    ]


#: The calls that read a request's JSON body.
_BODY_READS = ("json_body", "_job_body")

#: The calls that validate a pydantic model.
_MODEL_CHECKS = ("model_validate", "validate_python", "validate_json")


def _own_nodes(function: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Each node of ``function``'s body, and none of a function inside it."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))


def _validates_a_body_it_reads(node: ast.AST) -> bool:
    """Whether ``node`` is a function that reads a request's JSON body and
    validates a model in its own body.

    A route that takes one key out of a body and validates only that key, as
    the ``/answer`` route takes ``control_scopes``, reads no body model: the
    rest of the body goes to :mod:`katra.answer_bodies`, whose refusal names
    the refused question.
    """
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    own = list(_own_nodes(node))
    reads = any(_calls(one, name) for one in own for name in _BODY_READS)
    checks = any(_calls(one, name) for one in own for name in _MODEL_CHECKS)
    return reads and checks


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("async def f(r):\n    return M.model_validate(await json_body(r, 1))", True),
        (
            "async def f(r):\n    raw = await _job_body(r, a)\n    M.model_validate(raw)",
            True,
        ),
        ("async def f(r):\n    return await model_body(r, M, 1, 'no')", False),
        (
            (
                "async def f(r):\n    raw = await json_body(r, 1)\n"
                "    def g():\n        M.model_validate(raw)"
            ),
            False,
        ),
    ],
)
def test_the_body_model_lint_reads_each_spelling(source, found):
    tree = ast.parse(source)
    assert any(_validates_a_body_it_reads(node) for node in ast.walk(tree)) is found


def _builds_a_caller_from_a_session(node: ast.AST) -> bool:
    """A read of the MFA fact of a Session or a caller, other than the
    caller's own, a ``Caller`` built field by field, or a ``replace`` of a
    caller's Account that keeps the rest of the caller."""
    reads_mfa = (
        isinstance(node, ast.Attribute)
        and node.attr == "mfa_met"
        and not _is_name(node.value, "self")
    )
    keeps_the_caller = (
        _calls(node, "replace")
        and bool(node.args)
        and _is_name(node.args[0], "caller")
        and any(keyword.arg == "account" for keyword in node.keywords)
    )
    return reads_mfa or keeps_the_caller or _calls(node, "Caller")


#: The sets and tables of :mod:`katra.characters` that only its reader reads.
_VISIBLE_FORM_TABLES = (
    "SHOWN_AS_CODE_POINT",
    "PREPENDED_CONCATENATION_MARKS",
    "VARIATION_SELECTORS",
    "COMBINING_GRAPHEME_JOINER",
    "HANGUL_FILLERS",
    "KHMER_INHERENT_VOWELS",
    "_FORMAT_RANGES",
    "_CODE_POINTS",
)


def _shows_a_code_point(node: ast.AST) -> bool:
    """Whether ``node`` spells the visible form ``<U+`` of a code point, or
    reads a set, a range table or the table of :mod:`katra.characters`, by
    its bare name or as an attribute."""
    spells = (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "<U+" in node.value
    )
    return spells or any(
        _loads(node, name) or _loads_attribute(node, name)
        for name in _VISIBLE_FORM_TABLES
    )


def _asks_of_one_param(node: ast.AST) -> bool:
    """A parameter check of the build with one param alone, such as
    ``check_supported(vendor, model, {name: value}, source=...)``: the
    question whether a model takes that param."""
    asks = _calls(node, "check_supported") or _calls(node, "would_send")
    if not asks or not isinstance(node, ast.Call):
        return False
    keyword = next((k.value for k in node.keywords if k.arg == "params"), None)
    params = node.args[2] if len(node.args) >= 3 else keyword
    return (
        isinstance(params, ast.Dict)
        and len(params.keys) == 1
        and params.keys[0] is not None
    )


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("hits / total if total else 0.0", True),
        ("(hits / total).hex() if total else None", True),
        ("(root / name).read_text() if name else None", False),
    ],
)
def test_a_path_join_is_no_share(expression: str, found: bool):
    """The lint of a share leaves out a ``/`` whose result reads a file, and
    finds each other division under a guard."""
    nodes = ast.walk(ast.parse(expression))
    assert any(map(_divides_under_a_guard, nodes)) is found


@pytest.mark.parametrize(
    ("statement", "left_out"),
    [
        ('logger.error("no logo in %s", LOGO_ROW)', True),
        ("return logger.get(LOGO_ROW)", False),
        ("logger.pop(LOGO_ROW)", False),
        ("written = logger.error(LOGO_ROW)", False),
        ('logger.error("no logo", extra=rows[LOGO_ROW])', False),
        ('logger.error("no logo in %s", rows[LOGO_ROW])', False),
    ],
)
def test_only_the_words_of_a_log_line_are_left_out(statement: str, left_out: bool):
    """``_logged`` gives a name that a log statement only writes. It gives no
    name that a call reads, and no call whose result is used."""
    words = [word for node in ast.walk(ast.parse(statement)) for word in _logged(node)]
    assert any(_is_name(word, "LOGO_ROW") for word in words) is left_out


@pytest.mark.parametrize(
    ("constant", "module"),
    [
        ("LOGO_ROW", "src/katra/brand.py"),
        ("RETIRED_PREFIX", "src/katra/config_files.py"),
        ("GENERATED_KEY_NAME", "src/katra/secret_key.py"),
        ("StatedAttribute", "src/katra/basis.py"),
    ],
)
def test_only_the_definition_in_its_own_module_is_left_out(constant: str, module: str):
    """``_defined`` gives one value, in the module that defines the constant. An
    equal assignment in another module is a second source, and gives none."""
    tree = parse(REPO_ROOT / module)
    values = [
        value for node in ast.walk(tree) for value in _defined(node, constant, module)
    ]
    assert len(values) == 1
    [copy] = ast.parse(f"{constant} = {ast.unparse(values[0])}").body
    assert _defined(copy, constant, module) == ()


def _filters_node_types(node: ast.AST, sets: frozenset[str]) -> bool:
    """Whether ``node`` tests the ``type`` of a node for membership of one of
    ``sets``, by the source text of the set."""
    return (
        isinstance(node, ast.Compare)
        and len(node.ops) == 1
        and isinstance(node.ops[0], ast.In)
        and _loads_attribute(node.left, "type")
        and ast.unparse(node.comparators[0]) in sets
    )


#: Each rule a docstring calls "the one reader" of, by the rule's name.
ONE_READERS: dict[str, _OneReader] = {
    "the refusal of an acceptance of $0": _OneReader(
        _compares_an_accepted_amount_with_zero,
        ("evals/harness/consent.py", "_above_zero"),
        {},
        "evals/",
    ),
    "the severity bands from the most severe": _OneReader(
        lambda node: (
            _calls(node, "get_args")
            and any(_is_name(arg, "SeverityLevel") for arg in node.args)
        ),
        ("src/katra/claims.py", MODULE_OWNER),
        {},
        ("src/", "webapp/", "evals/"),
    ),
    "the file of one audit": _OneReader(
        _names_the_file_of_an_audit,
        ("evals/harness/audit.py", "_audit_file"),
        {},
        "",
    ),
    "whether a model takes a sampling param": _OneReader(
        _asks_of_one_param,
        ("src/katra/model_gate.py", "takes_param"),
        {
            ("src/katra/binding.py", "_check_supported"): (
                "the build asks of each param alone only to name the param of a"
                " set that the check already refused"
            ),
            ("src/katra/conformance.py", "_probe_param"): (
                "the conformance matrix reports a param at the value its caller"
                " gives, and decides no field of the Settings page"
            ),
            ("src/katra/model_gate.py", "only_value"): (
                "the one accepted value asks the check at that value alone, after"
                " takes_param said that the model does not take the param"
            ),
        },
        "",
    ),
    "the one accepted value": _OneReader(
        lambda node: _loads(node, "REASONING_TEMPERATURE"),
        ("src/katra/model_gate.py", "only_value"),
        {},
        "",
    ),
    "the model-keyed temperature rules": _OneReader(
        lambda node: (
            _calls(node, "openai_reasoning_model")
            or _loads(node, "TEMPERATURE_REMOVED_FROM")
        ),
        ("src/katra/model_gate.py", "temperature_rule"),
        {
            ("src/katra/binding.py", "_check_temperature_unset"): (
                "the message names the floor, and the rule decides the refusal"
            ),
        },
        "src/",
    ),
    "the count of drafts in one critic call (#2804)": _OneReader(
        lambda node: _loads_attribute(node, "critic_batch_size"),
        ("src/katra/critic_round.py", "batches"),
        {
            ("src/katra/graph.py", "batched_nodes"): (
                "the table gives each size to the digest and cuts no batch"
            ),
            ("src/katra/frameworks/__init__.py", "__post_init__"): (
                "the package refuses a size below one and cuts no batch"
            ),
        },
        "src/",
    ),
    "the target batches of a package (#2804)": _OneReader(
        lambda node: _loads_attribute(node, "target_batches"),
        ("src/katra/frameworks/__init__.py", "_target_batches"),
        {
            ("src/katra/frameworks/__init__.py", "__post_init__"): (
                "the package refuses a size below one and cuts no lane"
            ),
        },
        "src/",
    ),
    "the name key of the gate (ADR 0173)": _OneReader(
        _catches_a_slug_fault,
        ("src/katra/system_model.py", "slug_or_none"),
        {},
        "",
    ),
    "the three claim arrays of a block": _OneReader(
        _joins_the_claim_arrays,
        ("src/katra/claims.py", "all_claims"),
        {},
        "",
    ),
    "the cut of a sequence into batches of one size": _OneReader(
        _cuts_into_batches,
        ("src/katra/sequences.py", "batched"),
        {},
        "",
    ),
    "the count of parts in one diagram call (ADR 0173)": _OneReader(
        lambda node: (
            _loads(node, "DIAGRAM_BATCH_PARTS")
            or _loads_attribute(node, "DIAGRAM_BATCH_PARTS")
        ),
        ("src/katra/diagram_model.py", "batches"),
        {
            ("src/katra/diagram_model.py", "<module>"): (
                "the most batches of a job divides the element limit by the"
                " size and cuts no batch"
            ),
            ("src/katra/graph.py", "batched_nodes"): (
                "the table gives the size to the digest and cuts no batch"
            ),
        },
        "src/",
    ),
    "the most calls of one lane (#2804)": _OneReader(
        lambda node: _loads_attribute(node, "most_calls"),
        ("src/katra/frameworks/__init__.py", "lane_calls"),
        {},
        "src/",
    ),
    "the excerpt repairs that survive a repair (#2804)": _OneReader(
        partial(
            _reads_the_key, constant="EXCERPT_REPAIRS_FIELD", text=EXCERPT_REPAIRS_FIELD
        ),
        ("src/katra/validation.py", "kept_excerpt_repairs"),
        {},
        ("src/", "evals/"),
    ),
    "the quote fields of an element (#2804)": _OneReader(
        _reads_a_quote_field,
        ("src/katra/system_model.py", "cited_element"),
        {
            ("src/katra/system_model.py", "emitted_element"): (
                "it writes one citation back as the three fields of a model's"
                " answer, the inverse of the reader"
            ),
            ("src/katra/system_model.py", "quote_field"): (
                "it reads the table to copy each field's bound from Citation"
                " for the answer classes, and maps no"
                " element"
            ),
            ("src/katra/claims.py", "_lifted"): (
                "it reads the label of an archived ground, which keeps its own"
                " quote fields, and no element"
            ),
        },
        ("src/", "evals/"),
    ),
    "the share of the output cap that warns (#2804)": _OneReader(
        lambda node: _loads(node, "CAP_WARNING_SHARE"),
        ("src/katra/retry.py", "log_answer"),
        {},
        "src/",
    ),
    "the bytes that one token counts (ADR 0156)": _OneReader(
        lambda node: _loads(node, "BYTES_PER_TOKEN"),
        ("src/katra/budgets.py", "tokens_of"),
        {},
        "src/",
    ),
    "the render of a diagram's structure (ADR 0156)": _OneReader(
        lambda node: _calls(node, "structure_text"),
        ("src/katra/sources.py", "reading_block"),
        {
            ("src/katra/prompt_bounds.py", "check"): (
                "it measures the render that the prompt holds, and renders no prompt"
            ),
        },
        "src/",
    ),
    "the measure of a job's sources before it runs (ADR 0156)": _OneReader(
        lambda node: _calls(node, "seed_off_the_loop"),
        ("src/katra/execution.py", "measured_input"),
        {
            ("src/katra/execution.py", "run"): (
                "the run renders the sources that it sends, after the measure"
            ),
        },
        "src/",
    ),
    "the Sources a claim rests on (ADR 0157)": _OneReader(
        lambda node: _calls(node, "ClaimSources"),
        ("src/katra/report_marks.py", "claim_sources_of"),
        {},
        "",
    ),
    "a route's body model": _OneReader(
        _validates_a_body_it_reads,
        ("webapp/page.py", "model_body"),
        {},
        "webapp/",
    ),
    "whether a bind is loopback (ADR 0141)": _OneReader(
        lambda node: _is_attribute(node, "is_loopback"),
        ("src/katra/network.py", "_is_loopback"),
        {},
        "",
    ),
    "the states that each start of a reading reads from (ADR 0164)": _OneReader(
        lambda node: (
            _is_name(node, "START_READS")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/reading_lifecycle.py", "starts"),
        {},
        "",
    ),
    "whether a failed reading may read again (ADR 0164)": _OneReader(
        lambda node: (
            _is_name(node, "RETRY_CAN_SUCCEED")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/readings.py", "retry"),
        {},
        "",
    ),
    "whether a change warns that runs become uncertified (#2706)": _OneReader(
        lambda node: _calls(node, "certified_bindings") or _loads(node, "SCOPES"),
        ("webapp/settings_page.py", "warned_keys"),
        {},
        "webapp/",
    ),
    "the recent-login window (ADR 0139)": _OneReader(
        lambda node: (
            _is_name(node, "RECENT_LOGIN")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/authorization.py", "recent_login_left"),
        {
            ("webapp/login.py", "recent_login_fields"): (
                "it sends the window in minutes for the words of a page; the"
                " check and the prompt read recent_login_left"
            ),
        },
        "",
    ),
    "the recent-login rule of a permission (#2510)": _OneReader(
        lambda node: (
            _loads_attribute(node, "own_login")
            or (
                isinstance(node, ast.Compare)
                and any(
                    _loads(side, "_EVERY_ROLE")
                    for side in (node.left, *node.comparators)
                )
            )
        ),
        ("src/katra/authorization.py", "recent_login"),
        {},
        "",
    ),
    "the free-text rule of model-written text (#2506)": _OneReader(
        lambda node: (
            _is_name(node, "ADDRESS_PATTERN")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/free_text.py", "free_text_fault"),
        {},
        "",
    ),
    "the character part of the free-text rule (#2506)": _OneReader(
        lambda node: (
            _is_name(node, "ALLOWED_MAJOR_CATEGORIES", "SPACE_CATEGORY")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/characters.py", "free_text_character_fault"),
        {},
        "",
    ),
    "the cap of the event streams of an account (#2504)": _OneReader(
        lambda node: (
            _is_name(node, "MAX_EVENT_STREAMS_PER_ACCOUNT")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/api.py", "stream"),
        {},
        "",
    ),
    "whether this process refuses a live call to a provider": _OneReader(
        lambda node: (
            _reads_the_key(node, "OFFLINE_ENV", OFFLINE_ENV)
            or (
                _calls(node, "env_flag")
                and any(
                    _names_the_key(arg, "OFFLINE_ENV", OFFLINE_ENV) for arg in node.args
                )
            )
        ),
        ("src/katra/offline.py", "live_call_refusal"),
        {},
        "",
    ),
    "the client of a request to an identity source (ADR 0140)": _OneReader(
        _makes_an_http_client,
        ("src/katra/source_requests.py", "client"),
        {
            ("webapp/oidc.py", "_oauth"): (
                "it builds Authlib's client with SourceRequests.client_options,"
                " so each request goes through the one source transport"
            ),
            ("src/katra/model_gate.py", "_openrouter_image_models"): (
                "it reads a vendor's list of models at a fixed address in the"
                " code, not an identity source at an address an operator types,"
                " and the list can be larger than the source transport reads"
                " (ADR 0166)"
            ),
            ("webapp/deployment_settings.py", "test_vendor_access"): (
                "it sends the access test of a vendor to a fixed address in the"
                " code, not an identity source at an address an operator types,"
                " with the vendor's saved key (#2680)"
            ),
        },
        "",
    ),
    "whether a source waits for a test login (ADR 0144)": _OneReader(
        lambda node: (
            isinstance(node, ast.Attribute)
            and node.attr == "confirmed_at"
            and isinstance(node.ctx, ast.Load)
        ),
        ("src/katra/account_model.py", "waits_for_test_login"),
        {
            ("src/katra/identity_sources.py", "confirm_source"): (
                "it writes the time of the first test login in SQL and keeps"
                " that time at a later test login; it decides no wait"
            ),
            ("src/katra/identity_sources.py", "source_rows"): (
                "it copies the column into the SourceRow whose property is the"
                " one reader"
            ),
            ("src/katra/readings.py", "_the_row_is_whole"): (
                "it reads the time a person confirmed a reading (ADR 0164),"
                " another field of the same name; it decides no wait"
            ),
            ("src/katra/readings.py", "source_reading"): (
                "it copies the time a person confirmed a reading into the"
                " Source's field (ADR 0164); it decides no wait"
            ),
            ("src/katra/sql_store.py", "_reading_values"): (
                "it writes the time a person confirmed a reading into its"
                " column (ADR 0164); it decides no wait"
            ),
        },
        "",
    ),
    "the signature check of a token (ADR 0140)": _OneReader(
        _decodes_a_checked_token,
        ("src/katra/auth.py", "verified_claims"),
        {},
        "",
    ),
    "the client address of a request, behind a trusted proxy or not": _OneReader(
        _reads_the_client_address,
        ("src/katra/rate_limit.py", "client_address"),
        {},
        "",
    ),
    "the form of a stored secret's ciphertext, as written": _OneReader(
        _seals_with_aes_gcm("encrypt"),
        ("src/katra/secret_key.py", "encrypt"),
        {},
        "",
    ),
    "the form of a stored secret's ciphertext, as read": _OneReader(
        _seals_with_aes_gcm("decrypt"),
        ("src/katra/secret_key.py", "decrypt"),
        {},
        "",
    ),
    "which alternate routes an ASVS reference record may name": _OneReader(
        _reads_the_evidence_routes,
        ("evals/harness/reference.py", "route_issues"),
        {},
        "",
    ),
    "how the parked quotes_checked key reads, absence included": _OneReader(
        _gets_parked_quotes_checked,
        ("src/katra/graph_state.py", "parked_quotes_checked"),
        {},
        "",
    ),
    "how a block's quotes_checked reads, null included": _OneReader(
        _reads_quotes_checked,
        ("src/katra/claims.py", "quote_check_ran"),
        {
            ("src/katra/fan_in.py", "join_drafts"): (
                "it computes the value from the source map and branches on the"
                " bool it computed; no None reaches it"
            ),
            ("src/katra/critic_round.py", "summary"): (
                "it reads CriticRound.quotes_checked, a bool every builder sets"
                " by keyword; no None reaches it"
            ),
            ("evals/harness/grounds.py", "unchecked_quote_count"): (
                "it reads a bool, CaseGrounds.quotes_checked or"
                " FanIn.quotes_checked; no None reaches it"
            ),
        },
        "",
    ),
    "a session state that holds no map of source texts": _OneReader(
        _reads_absent_source_texts,
        ("src/katra/graph_state.py", "seeded_source_texts"),
        {},
        "",
    ),
    "a lane's artifacts in a lane capture": _OneReader(
        _reads_the_lanes_of_a_capture,
        ("evals/harness/lane_replay.py", "captured_lane"),
        {
            ("evals/harness/lane_replay.py", "fresh_leads"): (
                "copies the capture's lanes to write one lane's rebuilt"
                " artifacts into the copy; it reads no lane's artifacts"
            ),
        },
        "evals/harness/",
    ),
    "whether an account may make an Invitation or a Link Code now (#2766)": _OneReader(
        _tests_a_role_of_a_permission_row,
        ("src/katra/code_revokes.py", "may_make"),
        {},
        "src/",
    ),
    "the Audit Record of an Invitation revoke (#2514)": _OneReader(
        lambda node: _is_constant(node, "invitation_revoked"),
        ("src/katra/code_revokes.py", "revoke_invitations"),
        {
            ("src/katra/audit.py", "<module>"): (
                "names the event in the closed set of events and in the OCSF"
                " table; it writes no record"
            ),
            (
                "src/katra/migrations/scripts/versions/r0001_create_the_job_tables.py",
                "<module>",
            ): (
                "lists the event in the check constraint of the audit_records"
                " table; it writes no record"
            ),
        },
        "src/",
    ),
    "the Audit Record of a Link Code revoke (#2514)": _OneReader(
        lambda node: _is_constant(node, "link_code_revoked"),
        ("src/katra/code_revokes.py", "revoke_link_codes"),
        {
            ("src/katra/audit.py", "<module>"): (
                "names the event in the closed set of events and in the OCSF"
                " table; it writes no record"
            ),
            (
                "src/katra/migrations/scripts/versions/r0001_create_the_job_tables.py",
                "<module>",
            ): (
                "lists the event in the check constraint of the audit_records"
                " table; it writes no record"
            ),
        },
        "src/",
    ),
    "the refusal category a response body states": _OneReader(
        lambda node: isinstance(node, ast.Constant) and node.value == "stop_details",
        ("src/katra/refusal_categories.py", "refusal_category_of"),
        {},
        "src/",
    ),
    "whether a refused quote may take the source's span": _OneReader(
        lambda node: _calls(node, "repair_prepared"),
        ("src/katra/grounding.py", "faithful_repair"),
        {},
        "",
    ),
    "a share over an empty denominator": _OneReader(
        _divides_under_a_guard,
        ("evals/harness/rates.py", "ratio"),
        {
            ("evals/harness/consent.py", "hold"): (
                "it projects a cost from the cases run so far, not a share"
            ),
            ("evals/harness/rates.py", "jaccard"): (
                "two empty sets agree completely, so their Jaccard is 1.0 by"
                " definition and not a gap"
            ),
        },
        "evals/harness/",
    ),
    "the join of a page's scripts": _OneReader(
        lambda node: _calls(node, "client_script"),
        ("webapp/page.py", "client_scripts"),
        {
            ("webapp/page.py", MODULE_OWNER): (
                "it reads the one theme script, which each page carries by itself"
            ),
        },
        "webapp/",
    ),
    "which reading a loss stage charges": _OneReader(
        lambda node: _calls(node, "_holding"),
        ("evals/harness/losses.py", "_answered_reading"),
        {},
        "evals/",
    ),
    "the position rule": _OneReader(
        _compares_a_position,
        ("evals/harness/scorer.py", "position_fate"),
        {},
        "",
    ),
    "a version segment": _OneReader(
        _parses_a_version_segment,
        ("evals/harness/content.py", "stored_version"),
        {},
        "",
    ),
    "a rejection's steps in an eval instrument": _OneReader(
        lambda node: _loads_attribute(node, "rejected_because"),
        ("evals/harness/critic_yield.py", "rejection_steps"),
        {
            ("evals/harness/attribution.py", "_charge_miss"): (
                "the loss attribution charges a miss to the critic, a separate"
                " instrument with a rule of its own"
            ),
        },
        "evals/",
    ),
    "whether a critic fate holds a verdict": _OneReader(
        _reads_the_verdict_rule,
        ("evals/harness/critic_yield.py", "has_verdict"),
        {},
        "evals/",
    ),
    "which statuses answer a finding": _OneReader(
        _reads_an_answer_status,
        ("evals/harness/scorer.py", "review_coverage"),
        {
            ("evals/harness/scorer.py", "unvoted_count"): (
                "counts the findings nobody voted on at all, which a sweep"
                " prints for each case, and claims nothing about what was answered"
            ),
            ("evals/harness/scorer.py", "stale_count"): (
                "counts the findings whose votes judged an earlier argument, which"
                " a sweep prints beside the unvoted count, and claims no total"
            ),
        },
        "evals/",
    ),
    "a flow's label": _OneReader(
        _reads_a_flow_label,
        ("src/katra/system_model.py", "flow_label"),
        {},
        "",
    ),
    "the trust zones of an extraction score": _OneReader(
        _splits_the_zones_of_a_score, ("evals/harness/modes.py", "_zones"), {}, ""
    ),
    "an assertion run against its signed reference": _OneReader(
        _scores_an_assertion_run,
        ("evals/harness/replay.py", "replay_assertions"),
        {
            ("evals/harness/replay.py", "aligned_rows"): (
                "the row alignment that replay_assertions calls, and nothing else"
                " calls it"
            ),
        },
        "",
    ),
    "a decided crossing's endpoint key": _OneReader(
        _keys_a_crossing, ("evals/harness/modes.py", "_crossing_keys"), {}, ""
    ),
    "how many spellings a fact reference uses": _OneReader(
        _counts_spellings,
        ("src/katra/claims.py", "sound"),
        {
            ("src/katra/claims.py", "mixed"): (
                "the other count of the same spellings: more than one"
            ),
            ("src/katra/critic.py", "_unresolved_unknown_ref_issues"): (
                "the refusal of a mixed entry says how many spellings it uses"
            ),
        },
        "",
    ),
    "which model element and trust boundary a reading's element is": _OneReader(
        lambda node: _loads_attribute(node, "trust_boundary"),
        ("src/katra/validation.py", "drawn_elements"),
        {
            ("src/katra/readings.py", "reading_mermaid"): (
                "draws each element in the subgraph of its own zone name, and"
                " reads no model"
            ),
            ("src/katra/reading_origins.py", "_drawn_flows"): (
                "lists the elements of a draft in one of its own trust"
                " boundaries, and reads no model"
            ),
            ("src/katra/readings.py", "_each_reference_names_one_item"): (
                "checks that the zone a reading names is one of its own trust"
                " boundaries, and reads no model"
            ),
            ("src/katra/readings.py", "members"): (
                "lists the elements of a reading in one of its own trust"
                " boundaries, and reads no model"
            ),
            ("src/katra/validation.py", "_reading_issues"): (
                "names the zone in the issue and tests whether the reading"
                " places the element; drawn_elements gives the trust boundary"
            ),
        },
        "src/",
    ),
    "an assumed trust zone": _OneReader(
        _finds_an_assumed_zone,
        ("src/katra/system_model.py", "assumed_zone_elements"),
        {},
        "",
    ),
    "the place a question's limit counts": _OneReader(
        _places_a_field_question,
        ("src/katra/answer_state.py", "limit_place"),
        {},
        "",
    ),
    "the turn rule": _OneReader(
        _counts_a_charge,
        ("src/katra/answer_state.py", "whose_turn"),
        {},
        "",
    ),
    "what a job's Controls resolve to": _OneReader(
        lambda node: _calls(node, "default_resolution"),
        ("src/katra/job_controls.py", "resolutions"),
        {},
        "",
    ),
    "which finding a Control row covers": _OneReader(
        lambda node: _calls(node, "reaches") or _calls(node, "control_unit_of"),
        ("src/katra/job_controls.py", "covering_rows"),
        {
            ("src/katra/job_controls.py", "_block_index"): (
                "it lists the units a finding sits on, for the outcome of a"
                " row that covers none of them"
            ),
        },
        "",
    ),
    "which leads a control value may not open with": _OneReader(
        lambda node: (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in {"AMBIGUOUS_CONTROL_LEADS", "UNCERTAIN_CONTROL_LEADS"}
        ),
        ("src/katra/validation.py", "ambiguous_lead"),
        {},
        "",
    ),
    "the outcome of a Control row": _OneReader(
        lambda node: (
            isinstance(node, ast.Return)
            and any(
                isinstance(part, ast.Constant) and part.value == "no-finding"
                for part in ast.walk(node)
            )
        ),
        ("src/katra/job_controls.py", "row_outcome"),
        {},
        "",
    ),
    "what a job's Controls write": _OneReader(
        lambda node: _calls(node, "_stated_value"),
        ("src/katra/job_controls.py", "control_facts"),
        {},
        "",
    ),
    "the rung of a held answer": _OneReader(
        lambda node: _calls(node, "FactOrigin"),
        ("src/katra/answer_state.py", "_origins"),
        {},
        "",
    ),
    "what a new analysis carries": _OneReader(
        _renames_the_carried_answers,
        ("src/katra/jobs.py", "held_answers"),
        {},
        "",
    ),
    "whether a quote names where it sits": _OneReader(
        lambda node: _calls(node, "placements"),
        ("src/katra/grounding.py", "ambiguous_quote"),
        {},
        "",
    ),
    "which values the control diagnostic measures": _OneReader(
        _walks_the_scoped_controls,
        ("src/katra/basis.py", "control_measurability"),
        {},
        "",
    ),
    "a framework's own text of a unit": _OneReader(
        _reads_a_unit_text,
        ("src/katra/frameworks/asvs/record.py", "text_of_unit"),
        {
            ("src/katra/frameworks/asvs/catalog.py", "requirement_text"): (
                "the package's catalog reader, which text_of_unit calls"
            ),
            ("src/katra/frameworks/asvs/catalog.py", "published_text"): (
                "the package's catalog reader of each grain, which text_of_unit calls"
            ),
            ("evals/build_review_docs.py", "_standard"): (
                "the review documents of one package's corpus read that"
                " package's catalog, and the neutral seam serves a ruling"
            ),
        },
        "",
    ),
    "a bare secret beside its file variable": _OneReader(
        lambda node: _calls(node, "refused_var"),
        ("src/katra/config_files.py", "refuse_bare_secret"),
        {
            ("webapp/settings_page.py", "_credential_settings"): (
                "it names a key's setting on the page from the variable, and it"
                " refuses nothing"
            ),
        },
        "",
    ),
    "when a part waits on its parent": _OneReader(
        lambda node: _calls(node, "asked_parent"),
        ("src/katra/early_questions.py", "waiting_parts"),
        {
            ("src/katra/early_questions.py", "capability_questions"): (
                "it orders the capability questions under their parents, and"
                " decides no wait"
            ),
            ("src/katra/early_questions.py", "depth"): (
                "it counts a question's depth for the order, and decides no wait"
            ),
        },
        "",
    ),
    "a submission or a read-back": _OneReader(
        _marks_a_read_back,
        ("src/katra/fact_answers.py", "read_back"),
        {
            ("src/katra/capability_reader.py", "_table_key"): (
                "the context the re-ask check passes, under which a capability"
                " key outside the table is refused; it says nothing of a"
                " read-back"
            ),
            ("src/katra/fact_answers.py", MODULE_OWNER): (
                "the context a read-back passes, which the stores write"
            ),
            ("src/katra/system_model.py", "_control_field"): (
                "the context a model's output passes, under which a control"
                " field refuses a string; it says nothing of a read-back"
            ),
            ("src/katra/controls.py", "_a_carried_unit"): (
                "the context a Controls save passes, under which a new row"
                " names a framework that the caller can run; it says nothing"
                " of a read-back, and the row asks read_back first"
            ),
        },
        "",
    ),
    "a place's identity": _OneReader(
        _opens_an_answered_row,
        ("src/katra/assertions.py", "place_identity"),
        {},
        "",
    ),
    "a fact's history": _OneReader(
        lambda node: _is_constant(node, "unanswered"),
        ("src/katra/fact_answers.py", "fact_status"),
        {
            ("src/katra/fact_answers.py", MODULE_OWNER): (
                "the FactStatus type that declares the set of histories"
            ),
            ("webapp/page_words.py", MODULE_OWNER): (
                "the word tables of the report page, keyed by FactStatus and held"
                " to it by tests/test_page_words.py"
            ),
        },
        "",
    ),
    "how a published catalog ranks a requirement": _OneReader(
        _reads_a_requirement_level,
        ("src/katra/frameworks/asvs/catalog.py", "requirement_band"),
        {
            ("src/katra/frameworks/asvs/catalog.py", "requirement_level"): (
                "the level lookup that requirement_band calls"
            ),
        },
        "",
    ),
    "a web protocol for a web precondition": _OneReader(
        lambda node: _loads(node, "WEB_PROTOCOL_TERMS"),
        ("src/katra/frameworks/asvs/rules.py", "_speaks_web"),
        {},
        "",
    ),
    "whether a resumed job locks its parent": _OneReader(
        lambda node: _loads(node, "NON_LOCKING_STATUSES"),
        ("src/katra/jobs.py", "locks_its_parent"),
        {},
        "",
    ),
    "the admission bounds": _OneReader(
        _compares_an_admission_bound,
        ("src/katra/jobs.py", "check_bounds"),
        {
            ("src/katra/jobs.py", "check_tokens"): (
                "the token half of check_bounds, which check_bounds calls; the"
                " reservation of an image reading calls it alone (ADR 0164)"
            ),
        },
        "",
    ),
    "whether two routes share a source vendor": _OneReader(
        lambda node: _calls(node, "source_vendor_for_route"),
        ("src/katra/model_tiers.py", "source_vendor_breach"),
        {},
        "",
    ),
    "a model's family past its gateways": _OneReader(
        lambda node: _loads(node, "_GATEWAY_PREFIX"),
        ("src/katra/vendors.py", "family_identifier"),
        {},
        "",
    ),
    "the equivalent names of a stated attribute": _OneReader(
        lambda node: _loads(node, "ATTRIBUTE_EQUIVALENTS"),
        ("src/katra/basis.py", "read_attributes"),
        {},
        "",
    ),
    "whether a flow's protocol is a basis": _OneReader(
        _apart_from(_finds_a_stated_protocol, _names_the_stated_attributes),
        ("src/katra/system_model.py", "stated_protocol_flows"),
        {},
        "",
    ),
    "the bound a pinned upstream takes": _OneReader(
        lambda node: _loads_attribute(node, "bounds_by_upstream"),
        ("src/katra/resilience.py", "_pinned"),
        {
            ("src/katra/resilience.py", "_check_upstream_keys"): (
                "it checks the table's keys when the file loads, and reads no bound"
            ),
        },
        "",
    ),
    "whether an element ID is unique": _OneReader(
        _counts_element_ids,
        ("src/katra/system_model.py", "duplicate_ids"),
        {},
        "",
    ),
    "an endpoint that follows a slug": _OneReader(
        _compares_a_slug,
        ("src/katra/system_model.py", "follow_by_slug"),
        {
            ("evals/harness/alignment.py", "retyped"): (
                "it finds a missed reference node under another type, for the"
                " eval replay and the reading score, and resolves no endpoint"
            ),
        },
        "",
    ),
    "whether a model takes the cache breakpoint": _OneReader(
        _reads_a_cache_rule,
        ("src/katra/vendors.py", "caches_prompt_prefix"),
        {},
        "",
    ),
    "a cloud resource identifier": _OneReader(
        lambda node: _loads(node, "_RESOURCE_FORMS"),
        ("src/katra/vendors.py", "_resource_form"),
        {},
        "",
    ),
    "a text's digest": _OneReader(
        partial(_digests, read="encode"),
        ("src/katra/sources.py", "text_digest"),
        {},
        "",
    ),
    "a read file's digest": _OneReader(
        partial(_digests, read="read_bytes"),
        ("evals/harness/reference.py", "read_digest"),
        {
            ("evals/harness/artifact.py", "corpus_digest"): (
                "it folds each corpus file and its path into one digest of the"
                " corpus, and pins no read"
            ),
            ("evals/harness/baseline.py", "_file_digests"): (
                "it seals the files of a Baseline, and the same function"
                " recomputes the seal"
            ),
            ("evals/harness/run_record.py", "run_record"): (
                "it records each input file of one command in its run record,"
                " and pins no read"
            ),
        },
        "",
    ),
    "the settings a credential mode reads": _OneReader(
        lambda node: _loads_attribute(node, "mode_reads"),
        ("src/katra/objects.py", "reads_in"),
        {},
        "",
    ),
    "the object credential mode": _OneReader(
        lambda node: (
            _reads_the_key(node, "OBJECT_CREDENTIALS_VAR", OBJECT_CREDENTIALS_VAR)
            or (
                _calls(node, "closed_setting")
                and len(node.args) >= 3
                and _names_the_key(
                    node.args[1], "OBJECT_CREDENTIALS_VAR", OBJECT_CREDENTIALS_VAR
                )
            )
        ),
        ("src/katra/objects.py", "_named_mode"),
        {},
        "",
    ),
    "which process migrates a database": _OneReader(
        lambda node: _loads_attribute(node, "first_run_migrates"),
        ("src/katra/sql_store.py", "migrator"),
        {},
        "",
    ),
    "a key file of the s3 store": _OneReader(
        lambda node: any(
            _names_the_key(node, "S3_KEY_FILES", var) for var in S3_KEY_FILES.values()
        ),
        ("src/katra/s3_objects.py", "_key_pair"),
        {
            ("src/katra/objects.py", MODULE_OWNER): (
                "the s3 row names the key files as settings it reads, and the"
                " settings that only the api_key mode reads"
            ),
            ("src/katra/s3_objects.py", "_credential_mode"): (
                "it refuses a key set by its own name beside each key file, and"
                " leaves a key file of another mode to refuse_unread"
            ),
            ("src/katra/settings_variables.py", "secret_vars"): (
                "it lists the key files among the settings that hold a secret,"
                " and refuses nothing"
            ),
        },
        "",
    ),
    "the retired prefix of a setting": _OneReader(
        _apart_from(
            partial(_names_the_key, constant="RETIRED_PREFIX", text=RETIRED_PREFIX),
            partial(
                _defined,
                constant="RETIRED_PREFIX",
                module="src/katra/config_files.py",
            ),
        ),
        ("src/katra/config_files.py", "retired_settings"),
        {},
        "",
    ),
    "a key file of the gcs store": _OneReader(
        partial(_names_the_key, constant="GCS_KEY_FILE_VAR", text=GCS_KEY_FILE_VAR),
        ("src/katra/gcs_objects.py", "_service_account"),
        {
            ("src/katra/objects.py", MODULE_OWNER): (
                "the gcs row names the key file as a setting it reads, and as the"
                " setting that only the api_key mode reads"
            ),
            ("src/katra/gcs_objects.py", "from_env"): (
                "it refuses a key set by its own name beside the key file, and"
                " leaves the key file in the iam mode to refuse_unread"
            ),
            ("src/katra/settings_variables.py", "secret_vars"): (
                "it lists the key file among the settings that hold a secret,"
                " and refuses nothing"
            ),
        },
        "",
    ),
    "a case directory": _OneReader(
        lambda node: _loads(node, "CASE_FILES"),
        ("evals/harness/reference.py", "missing_case_files"),
        {},
        "",
    ),
    "whether a catalog passes": _OneReader(
        lambda node: _calls(node, "catalog_issues"),
        ("src/katra/assertions.py", "over"),
        {},
        "",
    ),
    "which rows a record loses": _OneReader(
        lambda node: _loads(node, "GATE_REFUSALS"),
        ("src/katra/assertions.py", "refusals"),
        {},
        "",
    ),
    "which proposed row a record loses": _OneReader(
        lambda node: _loads_attribute(node, "proposed_row"),
        ("src/katra/assertions.py", "resolved"),
        {},
        "",
    ),
    "which catalog rows an answer superseded": _OneReader(
        lambda node: _loads_attribute(node, "superseded"),
        ("src/katra/assertions.py", "unsuperseded"),
        {
            ("src/katra/assertions.py", "_supersession_issues"): (
                "it refuses a mark that no answer can have set, and skips no row"
            ),
            ("src/katra/graph.py", "assertion_disclosure"): (
                "it reads the mark of an observation, which the typed graph"
                " gives, and counts each observation that no answer superseded;"
                " a test holds the count equal to the count of unsuperseded"
            ),
            ("src/katra/graph_api.py", "_observation"): (
                "it copies the mark into the observation that the typed graph"
                " gives, and skips no row"
            ),
            ("src/katra/open_facts.py", "fact_routes"): (
                "it reads the mark of an observation, which the typed graph"
                " gives, so a superseded unknown row opens no attribute; it"
                " routes each row"
            ),
        },
        # The eval harness reads a field of an experiment with this name.
        "src/",
    ),
    "which attribute an answer settled": _OneReader(
        lambda node: _loads_attribute(node, "answered"),
        ("src/katra/system_model.py", "answered_places"),
        {
            ("src/katra/validation.py", "validate"): (
                "it checks that each pair names an element of the model and an"
                " attribute of its type, and decides nothing about a projection"
            ),
            ("src/katra/call_metrics.py", "_on_response"): (
                "it calls a method of a clock with the same name, and reads no model"
            ),
        },
        "src/",
    ),
    "whether a catalog row is an answer": _OneReader(
        _compares_an_origin,
        ("src/katra/assertions.py", "writes_an_answer"),
        {
            ("src/katra/validation.py", "_citation_issues"): (
                "it reads whether an answer stated a capability statement, and"
                " reads no catalog row"
            ),
        },
        "",
    ),
    "which held-open value does this entry name": _OneReader(
        lambda node: _calls(node, "_held_open_value"),
        ("src/katra/evidence.py", "held_value"),
        {},
        "",
    ),
    "which value says a control is not there": _OneReader(
        _reads_a_no_answer,
        ("src/katra/assertions.py", "missing_value"),
        {},
        "",
    ),
    "is this control missing": _OneReader(
        _compares_a_value_with_absent,
        ("src/katra/assertions.py", "states_missing"),
        {
            ("src/katra/evidence.py", "_open_question_gloss"): (
                "it spells the value a lane reads, and decides no missing control"
            ),
            ("src/katra/evidence.py", "_assertion_gloss"): (
                "it spells the value a lane reads, and decides no missing control"
            ),
        },
        "",
    ),
    "which settled rows the Evidence Catalog carries": _OneReader(
        lambda node: _loads(node, "SETTLING_REASONS"),
        ("src/katra/assertions.py", "offered"),
        {
            ("evals/harness/delivery.py", "trace_fact"): (
                "it asks whether the signed rows settle a graph field, to say"
                " whether a lane can read a place fact there, and chooses no"
                " row. Where offered reads a field as carrying a signed row,"
                " field_reading reads that field present, and"
                " test_a_field_offered_reads_as_carrying_a_row_reads_present"
                " in tests/test_evals_delivery.py holds the pair. Both read"
                " a field as carrying a value only where it holds that text"
            ),
        },
        "",
    ),
    "the band-and-units order": _OneReader(
        lambda node: _loads_attribute(node, "framework_bands"),
        ("src/katra/early_questions.py", "standing"),
        {
            ("src/katra/answer_state.py", "passes_floor"): (
                "it lets a question past the floor of its kind by its band, and"
                " orders nothing"
            ),
        },
        "",
    ),
    "the facts a candidate reads": _OneReader(
        lambda node: (
            _loads(node, "ZONE_FACTS") or _loads_attribute(node, "informed_by")
        ),
        ("src/katra/early_questions.py", "reads"),
        {
            ("src/katra/early_questions.py", "_add_effects"): (
                "it passes each rule's informed_by to reads, and tests no part"
            ),
            ("src/katra/early_questions.py", "_early_questions"): (
                "it passes each rule's informed_by to reads, and tests no part"
            ),
        },
        "",
    ),
    "whether a selection reads capabilities": _OneReader(
        lambda node: _calls(node, "capability_keys"),
        ("src/katra/frameworks/__init__.py", "reads_capabilities"),
        {
            ("src/katra/frameworks/__init__.py", "readers_of_capabilities"): (
                "it lists the packages that read each key, and answers no"
                " question about a selection"
            ),
        },
        "",
    ),
    "a requirement's decision": _OneReader(
        lambda node: _calls(node, "applicability_for"),
        ("src/katra/frameworks/asvs/record.py", "applicability"),
        {
            ("src/katra/frameworks/asvs/record.py", "open_capabilities"): (
                "it lists the capabilities whose answer would change a decision,"
                " and decides no requirement"
            ),
        },
        "",
    ),
    "the pieces of a cut quote": _OneReader(
        lambda node: _loads(node, "_ELLIPSIS"),
        ("src/katra/grounding.py", "fragments"),
        {
            ("src/katra/grounding.py", "_needle_of"): (
                "it refuses a cut quote as the needle of a repair, and splits no quote"
            ),
        },
        "",
    ),
    "the fold of a quote's fragments": _OneReader(
        _folds_each_fragment,
        ("src/katra/grounding.py", "folded_fragments"),
        {},
        "",
    ),
    "the fold of an answer row's quotes": _OneReader(
        _folds_a_quote,
        ("src/katra/fact_answers.py", "answer_quotes"),
        {},
        "",
    ),
    "which kind a fact is": _OneReader(
        lambda node: _loads(node, "_KIND_ORDER"),
        ("src/katra/claims.py", "kind"),
        {},
        "",
    ),
    "the schema rule a model takes": _OneReader(
        lambda node: _loads_attribute(node, "schema_rules"),
        ("src/katra/vendors.py", "schema_rule"),
        {},
        "",
    ),
    "a stray store setting": _OneReader(
        lambda node: (
            _calls(node, "startswith")
            and bool(node.args)
            and _loads(node.args[0], "prefixes")
        ),
        ("src/katra/store_settings.py", "refuse_unread"),
        {},
        "",
    ),
    "the frameworks a job names": _OneReader(
        lambda node: _calls(node, "NotCarried"),
        ("src/katra/selection.py", "resolve_names"),
        {},
        "",
    ),
    "a claim's channels": _OneReader(
        lambda node: _loads_attribute(node, "siblings") and _loads(node.value, "flows"),
        ("evals/harness/identity.py", "channels"),
        {},
        "",
    ),
    "what an extraction loss lacked": _OneReader(
        lambda node: _loads_attribute(node, "extraction_read"),
        ("evals/harness/extraction_losses.py", "lacked"),
        {
            ("evals/harness/extraction_losses.py", "extraction_contributed"): (
                "it reads a downstream loss, which lacked does not read, and"
                " charges extraction beside the lanes"
            ),
        },
        "",
    ),
    "whether a model reads images (ADR 0166)": _OneReader(
        lambda node: isinstance(node, ast.Constant) and node.value == "supports_vision",
        ("src/katra/model_gate.py", "reads_images"),
        {
            ("src/katra/model_gate.py", "_tool_entries"): (
                "it reads the flag of each map entry that the Settings list"
                " offers, and a test holds each listed model to reads_images"
            ),
        },
        "",
    ),
    "the sampling block of each binding": _OneReader(
        _tests_a_nodes_table,
        ("src/katra/sampling.py", "tier_block_of"),
        {
            ("evals/harness/audit.py", "phase_of"): (
                "it tests the node set of an audit phase in PHASES, which"
                " attributes a node to a phase and reads no config"
            ),
            ("src/katra/model_tiers.py", "binding_of"): (
                "it tests the override table of the model tier config, which"
                " says whether a node runs on its own binding, not which"
                " sampling block that binding uses"
            ),
            ("src/katra/model_tiers.py", "selection_for"): (
                "it tests the override table of the model tier config for the"
                " vendor and model of a binding, not its sampling block"
            ),
        },
        "",
    ),
    "the binding of each node": _OneReader(
        lambda node: _calls(node, "tier_of_node"),
        ("src/katra/model_tiers.py", "binding_of"),
        {
            ("src/katra/sampling.py", "tier_block_of"): (
                "it picks the tier block for an override that has no block of"
                " its own, and binding_of has already given it that binding"
            ),
            ("src/katra/sampling.py", "output_target"): (
                "it picks the output target of an override from the tier of its"
                " node, and binding_of has already given it that binding"
            ),
            ("src/katra/model_tiers.py", "nodes_on_tiers"): (
                "it reads the raw override table before validation, and a test"
                " holds its answer equal to the bindings that binding_of gives"
            ),
            ("webapp/settings_view.py", "_node_row"): (
                "it names the tier rows and the override rows of a node; the"
                " page picks one with the unsaved changes, which no loaded"
                " config holds yet, and a browser test holds the page's"
                " answer equal to binding_of"
            ),
        },
        "",
    ),
    "the output target of each binding": _OneReader(
        lambda node: (
            isinstance(node, ast.Name)
            and node.id == "OUTPUT_TARGETS"
            and isinstance(node.ctx, ast.Load)
        ),
        ("src/katra/sampling.py", "output_target"),
        {},
        "",
    ),
    "the sampling of each node": _OneReader(
        lambda node: (
            _calls(node, "for_binding")
            and bool(node.args)
            and _calls(node.args[0], "binding_of")
        ),
        ("src/katra/sampling.py", "for_node"),
        {},
        "",
    ),
    "the shape of a lane name": _OneReader(
        lambda node: _calls(node, "isalnum"),
        ("src/katra/model_tiers.py", "is_lane_slug"),
        {},
        "",
    ),
    "the re-ask follows its critic": _OneReader(
        lambda node: (
            _calls(node, "tier_key")
            and bool(node.args)
            and _is_constant(node.args[0], "recritic")
        ),
        ("src/katra/model_tiers.py", "setting_node"),
        {},
        "",
    ),
    "the tier a node belongs to": _OneReader(
        lambda node: (
            isinstance(node, ast.Subscript) and _is_name(node.value, "NODE_TIERS")
        ),
        ("src/katra/model_tiers.py", "tier_of_node"),
        {},
        "",
    ),
    "the tier of each graph node": _OneReader(
        _merges_the_shared_tier_nodes,
        ("src/katra/graph.py", "tier_node_by_graph_node"),
        {},
        "",
    ),
    "whether a case is read": _OneReader(
        _tests_truth_of(lambda node: _calls(node, "waiting")),
        ("evals/review_submission.py", "unreviewed_cases"),
        {},
        "",
    ),
    "what a job asks about": _OneReader(
        lambda node: _calls(node, "checkpoint"),
        ("src/katra/job_answers.py", "answerable"),
        {},
        "",
    ),
    "whether a job has ended": _OneReader(
        _ends_a_job, ("src/katra/jobs.py", "ended"), {}, ""
    ),
    "whether an attribute is open": _OneReader(
        _opens_an_attribute,
        ("src/katra/open_facts.py", "open_attribute"),
        {},
        "",
    ),
    "which listed question a list may rank": _OneReader(
        lambda node: _joins(node, "_open", "passes_floor"),
        ("src/katra/answer_state.py", "_rankable"),
        {
            ("src/katra/answer_state.py", "question_set"): (
                "it holds back the questions an undecided gate would ask, and"
                " the open questions below the floor, which no list ranks"
            ),
        },
        "",
    ),
    "what a proposal comes to": _OneReader(
        lambda node: _calls(node, "_resolve"),
        ("src/katra/assertions.py", "resolved"),
        {},
        "",
    ),
    "the limits of an audit": _OneReader(
        lambda node: (
            isinstance(node, ast.Compare)
            and any(_loads_attribute(part, "budget_usd") for part in ast.walk(node))
        ),
        ("evals/harness/audit.py", "admit"),
        {},
        "",
    ),
    "whether two references are the same": _OneReader(
        _spells_an_unknown_key,
        ("src/katra/claims.py", "key"),
        {},
        "",
    ),
    "why a part of an owned job is missing": _OneReader(
        lambda node: _calls(node, "JobDataMissing"),
        ("src/katra/job_answers.py", "missing"),
        {},
        "",
    ),
    "which subjects a catalog names": _OneReader(
        lambda node: (
            isinstance(node, ast.AugAssign)
            and isinstance(node.op, ast.Sub)
            and _loads(node.value, "UNIVERSAL_TERMS")
        ),
        ("src/katra/assertions.py", "subjects_of"),
        {},
        "",
    ),
    "a config path": _OneReader(
        lambda node: (
            _calls(node, "Path") and bool(node.args) and _calls(node.args[0], "strip")
        ),
        ("src/katra/deployment.py", "config_path"),
        {},
        "",
    ),
    "a Report's rows": _OneReader(
        lambda node: _calls(node, "row_controls"),
        ("src/katra/claim_identity.py", "report_rows"),
        {
            ("src/katra/fixes.py", "missing_rows"): (
                "it holds a typed graph and no Report, so it reads the row"
                " controls of the graph itself"
            ),
        },
        "",
    ),
    "which control a row is about": _OneReader(
        lambda node: (
            isinstance(node, ast.DictComp)
            and (_calls(node.key, "assertion_id") or _loads_attribute(node.key, "id"))
            and (
                _calls_each(node, "parse_predicate")
                or _calls_each(node, "projection_fields")
                or _loads_attribute(node.value, "attribute")
                or any(_loads(part, "REGISTRY") for part in ast.walk(node))
            )
        ),
        ("src/katra/claim_identity.py", "row_controls"),
        {},
        "",
    ),
    "whether a report may be served": _OneReader(
        lambda node: _calls(node, "NotCompleted"),
        ("src/katra/job_answers.py", "servable"),
        {},
        "",
    ),
    "a closed setting": _OneReader(
        lambda node: (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "unknown value for " in node.value
        ),
        ("src/katra/config_files.py", "closed_setting"),
        {},
        "",
    ),
    "the app's store defaults": _OneReader(
        lambda node: _calls(node, "_default_database"),
        ("webapp/settings_view.py", "store_defaults"),
        {
            ("webapp/settings_view.py", "build_app_store"): (
                "it asks whether the store sits at the default database, to make"
                " its directory, and sets no default"
            ),
        },
        "",
    ),
    "how a Baseline's models read": _OneReader(
        lambda node: _is_constant(node, " unpinned"),
        ("evals/harness/comparison.py", "models_phrase"),
        {},
        "",
    ),
    "why a finding is still conditional": _OneReader(
        lambda node: _calls(node, "fact_record"),
        ("src/katra/report_conditions.py", "conditions"),
        {
            ("src/katra/report_conditions.py", "rests_on"): (
                "it asks whether a claim rests on a corrected fact, and writes"
                " no condition"
            ),
            ("src/katra/questions.py", "follow_up_needs"): (
                "it lists the open facts a draft waits on as questions to ask,"
                " and writes no condition"
            ),
        },
        "",
    ),
    "the facts a finding waits on": _OneReader(
        lambda node: _calls(node, "waits_on"),
        ("src/katra/fact_answers.py", "fact_record"),
        {
            ("evals/harness/filler.py", "rows"): (
                "it counts the attributes an archived finding waits on, and"
                " joins no ground"
            ),
            ("evals/harness/question_prior.py", "report_findings"): (
                "it counts the facts an archived finding waits on for the"
                " early-question prior, and joins no ground"
            ),
        },
        "",
    ),
    "what a queue item shows": _OneReader(
        lambda node: _calls(node, "Finding"),
        ("evals/harness/queue.py", "from_claim"),
        {},
        "",
    ),
    "the digests a queue item carries": _OneReader(
        _digests_a_claim,
        ("evals/harness/queue.py", "from_claim"),
        {
            ("evals/harness/scorer.py", "_status_of_unmatched"): (
                "it digests a produced threat to ask whether a vote on it is"
                " still live, and builds no queue item"
            ),
            ("evals/harness/writing.py", "measure_case"): (
                "it digests a claim's prose to ask whether a vote judged these"
                " words, and builds no queue item"
            ),
        },
        "",
    ),
    "the keys of an object store": _OneReader(
        _lists_a_store,
        ("src/katra/sql_store.py", "sweep_orphans"),
        {},
        "",
    ),
    "the input bounds an eval run reads from the environment": _OneReader(
        lambda node: _calls(node, "load_resilience"),
        ("evals/harness/reference.py", "source_limits"),
        {},
        "evals/",
    ),
    "the carried frameworks variable": _OneReader(
        partial(_reads_the_key, constant="CARRIED_VAR", text=CARRIED_VAR),
        ("src/katra/framework_config.py", "load_frameworks"),
        {},
        "",
    ),
    "the capabilities the sources state": _OneReader(
        lambda node: _calls(node, "with_stated_capabilities"),
        ("src/katra/graph.py", "stated"),
        {},
        "",
    ),
    "the slug half of an element ID": _OneReader(
        _cuts_the_slug_of_an_id,
        ("src/katra/system_model.py", "id_slug"),
        {
            ("src/katra/system_model.py", "_build_v1"): (
                "flow ID version 1 keeps an endpoint with no colon whole"
            ),
        },
        "",
    ),
    "the sections of a job (#2804)": _OneReader(
        _builds_a_section_key,
        ("src/katra/sections.py", "plan_sections"),
        {},
        "src/",
    ),
    "a speaker who corrects their own statement (#2804)": _OneReader(
        _compares_speakers,
        ("src/katra/merge.py", "same_voice"),
        {},
        "",
    ),
    "the split of a lane's proposals into kept and deferred": _OneReader(
        lambda node: _calls(node, "partition_proposals"),
        ("src/katra/fan_in.py", "fan_in"),
        {},
        "",
    ),
    "the render of a job's sources": _OneReader(
        lambda node: _calls(node, "render_sources"),
        ("src/katra/execution.py", "seed_state"),
        {
            ("evals/adversarial/verify.py", "fencing_issues"): (
                "it renders sources to check the fence around them, and it"
                " drives no graph and shows no job to a model"
            ),
            ("src/katra/sections.py", "plan_state"): (
                "it renders the parts of the job's sources that each call of"
                " extract reads, and seed_state is its one caller"
            ),
        },
        "",
    ),
    "the predicate a part of a question kind writes": _OneReader(
        lambda node: _is_attribute(node, "predicate", "facet", "kind"),
        ("src/katra/question_kinds.py", "parts"),
        {},
        "",
    ),
    "the predicates the assertion pass extracts": _OneReader(
        lambda node: _is_attribute(node, "extracted"),
        ("src/katra/assertions.py", MODULE_OWNER),
        {},
        "src/katra/",
    ),
    "the partial form of a file name (ADR 0155)": _OneReader(
        lambda node: (
            _is_name(node, "_PARTIAL")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/file_writes.py", "is_partial"),
        {},
        "src/katra/",
    ),
    "the role of a login that fails the MFA rule (ADR 0139)": _OneReader(
        lambda node: (
            _is_name(node, "ROLE_WITHOUT_MFA")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/account_model.py", "login_role"),
        {},
        "",
    ),
    "whether the MFA rule lowers a login (ADR 0139)": _OneReader(
        lambda node: _calls(node, "login_role"),
        ("src/katra/account_model.py", "mfa_lowers"),
        {
            ("src/katra/authorization.py", "role"): (
                "it gives the role that the check of a session acts with; it"
                " decides no refusal and no new login"
            ),
        },
        "",
    ),
    "the frameworks that an account can run": _OneReader(
        lambda node: _calls(node, "framework_access") or _calls(node, "opens_to"),
        ("src/katra/authorization.py", "runnable_frameworks"),
        {},
        "",
    ),
    "the count of a refused attempt, and the summary it writes": _OneReader(
        _counts_a_refused_attempt,
        ("src/katra/authorization.py", "refused_attempt"),
        {},
        "",
    ),
    "the rule of an account name": _OneReader(
        lambda node: (
            _is_name(node, "MAX_ACCOUNT_NAME_CHARS")
            and isinstance(getattr(node, "ctx", None), ast.Load)
        ),
        ("src/katra/account_model.py", "account_name"),
        {
            ("webapp/accounts_page.py", "account_list"): (
                "it sends the bound to the Accounts and Teams page, which sets"
                " the maxlength of each name field; the model still checks the"
                " name"
            ),
            ("webapp/accounts_page.py", "make_machine"): (
                "it words the one message for each body that the model"
                " refuses, an extra key included, with the bound of a name"
            ),
            ("webapp/login.py", "<module>"): (
                "it sets the maxlength of the name field of the setup and"
                " Invitation pages; the model still checks the name"
            ),
            ("webapp/audiences_page.py", "<module>"): (
                "it words the one message for each Team body that the model"
                " refuses, with the bound of a name; a Team name takes the rule"
            ),
        },
        "",
    ),
    "which surface an account's kind serves": _OneReader(
        _compares_an_account_kind,
        ("src/katra/account_model.py", "web_login"),
        {
            ("src/katra/machine_accounts.py", "issue_api_key"): (
                "it reads the kind column under the row lock of the issuer's"
                " transaction, where no Account exists yet, to refuse a key"
                " to a person"
            ),
            ("src/katra/account_rows.py", "link_code_serves"): (
                "it is a SQL condition on the accounts row, where no Account"
                " exists, that lets a Link Code serve a Machine Account"
            ),
            ("src/katra/machine_accounts.py", "link_machine"): (
                "it reads the kind column in the query that locks the Link"
                " Code's row, where no Account exists yet, to bind only a"
                " Machine Account"
            ),
        },
        "",
    ),
    "whether a recovery opened the Setup Code (ADR 0138)": _OneReader(
        lambda node: _is_attribute(node, "setup_by_recovery"),
        ("src/katra/install_setup.py", "_live_code_digest"),
        {
            ("src/katra/install_setup.py", "finish_setup"): (
                "it marks the account that a recovery made, after"
                " _live_code_digest accepted the code"
            ),
        },
        "",
    ),
    "the expiry of a Setup Code (ADR 0138)": _OneReader(
        lambda node: (
            isinstance(node, ast.Compare)
            and any(
                _is_attribute(part, "setup_expires_at")
                for part in (node.left, *node.comparators)
            )
        ),
        ("src/katra/install_setup.py", "_live_code_digest"),
        {},
        "",
    ),
    "a Session for a caller (ADR 0139)": _OneReader(
        _builds_a_caller_from_a_session,
        ("src/katra/authorization.py", "of_session"),
        {
            ("src/katra/api.py", "caller_now"): (
                "a /v1 credential has no MFA rule, and the credential read"
                " gives the Account as the store holds it now"
            ),
            ("src/katra/api.py", "_caller"): (
                "a /v1 credential has no MFA rule, so its caller keeps the"
                " default that the rule is met"
            ),
        },
        "",
    ),
    "the listed paths that the image deletes (ADR 0161)": _OneReader(
        lambda node: _is_constant(node, "image-cuts"),
        ("src/image_cuts.py", "read_cuts"),
        {},
        "",
    ),
    "the visible form of a character that a report shows as its code point (#2562, #2565, #2600)": (
        _OneReader(
            _shows_a_code_point,
            ("src/katra/characters.py", "visible"),
            {
                ("src/katra/characters.py", MODULE_OWNER): (
                    "the module builds the table of code points once, and only"
                    " the reader reads it"
                ),
                ("src/katra/characters.py", "shown_as_code_point"): (
                    "the entry rules of a name, of model-written text and of"
                    " the Brand display name refuse each character that the"
                    " reader shows, and write no visible form"
                ),
            },
            "",
        )
    ),
    "whether a cell holds a new install": _OneReader(
        lambda node: (
            _calls(node, "isinstance")
            and len(node.args) == 2
            and _is_name(node.args[1], "NoVendorSelected")
        ),
        ("webapp/cell.py", "shape"),
        {},
        "",
    ),
    "the removal of each emoji from an uploaded source (#2600)": _OneReader(
        lambda node: (
            _loads(node, "_EMOJI_SEQUENCE") or _loads_attribute(node, "_EMOJI_SEQUENCE")
        ),
        ("src/katra/characters.py", "without_emoji"),
        {},
        "",
    ),
    "the removal of each character that a plain name refuses": _OneReader(
        lambda node: (
            isinstance(node, ast.comprehension)
            and any(
                isinstance(test, ast.UnaryOp)
                and isinstance(test.op, ast.Not)
                and any(
                    _calls(test.operand, name)
                    for name in ("refused_in_a_name", "shown_as_code_point")
                )
                for test in node.ifs
            )
        ),
        ("src/katra/characters.py", "as_plain_name"),
        {},
        "",
    ),
    "the price premium of a Vertex location (#2818)": _OneReader(
        lambda node: _is_constant(node, "regional_endpoint_uplift_multiplier"),
        ("evals/harness/prices.py", "_premium"),
        {},
        "",
    ),
    "the table that lifts an archived flow ID to the current one": _OneReader(
        partial(_calls, name="table_between"),
        ("evals/harness/flow_ids.py", "current_flow_ids"),
        {},
        "",
    ),
    "which projections fail the validity gate (#2918)": _OneReader(
        _gates_a_projected_model,
        ("src/katra/assertions.py", "projection_rejections"),
        {},
        "src/",
    ),
    "which node of the typed graph is an element (#2938)": _OneReader(
        lambda node: _filters_node_types(
            node, frozenset({"_ELEMENT_TYPES", "get_args(ElementPrefix)"})
        ),
        ("src/katra/graph_api.py", "graph_element_nodes"),
        {},
        "src/",
    ),
    "which node of the typed graph is an endpoint (#2938)": _OneReader(
        lambda node: _filters_node_types(node, frozenset({"ENDPOINT_PREFIXES"})),
        ("src/katra/graph_api.py", "graph_endpoint_nodes"),
        {},
        "src/",
    ),
}


@pytest.mark.parametrize("rule", sorted(ONE_READERS))
@pytest.mark.per_file
def test_a_rule_with_one_reader_has_no_second(rule):
    """Each rule a docstring calls "the one reader" of is applied at its
    reader, and at each other site only for the reason the row gives."""
    row = ONE_READERS[rule]
    found = [site for site in _sites(row.match) if site[0].startswith(row.within)]

    declared = [site for site in (row.reader, *row.others) if in_scope(site[0])]
    assert found == sorted(declared)


@pytest.mark.parametrize(
    ("rule", "reason"),
    [
        (rule, reason)
        for rule, row in ONE_READERS.items()
        for reason in row.others.values()
    ],
)
def test_each_other_site_of_a_rule_says_why(rule, reason):
    assert len(reason) >= SHORTEST_REASON, rule


def _compares_with(node: ast.AST, value: str) -> TypeGuard[ast.Compare]:
    """Whether ``node`` compares something with the constant ``value``."""
    return isinstance(node, ast.Compare) and any(
        _is_constant(part, value) for part in (node.left, *node.comparators)
    )


def test_the_through_paths_of_a_model_have_one_reader():
    """Only one site pairs the data flows in to an element with the data flows
    out of it: the reader of a through path."""
    into = set(_sites(lambda node: _calls(node, "inbound_flows")))
    out = set(_sites(lambda node: _calls(node, "outbound_flows")))

    assert sorted(into & out) == [("src/katra/analysis.py", "through_paths")]


def test_which_verdict_waits_has_one_rule():
    """Only the validator of ``Verdict`` reads ``related_unknowns`` beside a
    test of the ``needs-info`` status. Each other site reads the field, which
    the validator keeps empty on every other status."""
    compared = set(_sites(lambda node: _compares_with(node, "needs-info")))
    read = set(_sites(lambda node: _loads_attribute(node, "related_unknowns")))

    assert sorted(compared & read) == [("src/katra/claims.py", "_check_shape")]


def test_the_gate_and_done_tests_of_a_question_have_one_reader():
    """Only ``_open`` asks whether a question is not a gate."""

    def not_a_gate(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.Not)
            and _loads_attribute(node.operand, "gates")
        )

    assert _sites(not_a_gate) == [("src/katra/answer_state.py", "_open")]


def test_an_expected_requirement_has_one_reader():
    """Only ``applies`` compares a record's disposition with
    ``not-applicable``, and only ``rules_out`` names the answers that rule a
    requirement out."""

    def compares_a_disposition(node: ast.AST) -> bool:
        return _compares_with(node, "not-applicable") and any(
            _loads_attribute(part, "disposition")
            or _loads_attribute(part, "expected")
            or _loads(part, "disposition")
            for part in (node.left, *node.comparators)
        )

    def names_the_ruled_out_answers(node: ast.AST) -> bool:
        return isinstance(node, ast.Set) and all(
            any(_is_constant(item, kind) for item in node.elts)
            for kind in ("rejected", "not-applicable")
        )

    assert _sites(compares_a_disposition) == [
        ("evals/harness/applicability.py", "applies")
    ]
    assert _sites(names_the_ruled_out_answers) == [
        ("evals/harness/applicability.py", "rules_out")
    ]


#: Each site that writes a catalog's subjects table past ``subjects_of``,
#: with the reason.
OWN_SUBJECT_TABLES: dict[Site, str] = {
    ("evals/harness/bundle.py", "redrawn"): (
        "it moves each subject of the table to its derived ID, and every row to"
        " the moved ID, so the table names what the rows name"
    ),
    **{
        ("evals/harness/falsify.py", function): (
            "a falsification probe builds a catalog that breaks a rule on purpose"
        )
        for function in ("consume_probe", "reading", "run_probe")
    },
}


def test_a_subjects_table_has_one_reader():
    """Each catalog writer derives its subjects table with ``subjects_of``."""

    def writes_a_table(node: ast.AST) -> bool:
        if _calls(node, "AssertionCatalog"):
            values = [k.value for k in node.keywords if k.arg == "subjects"]
        elif _calls(node, "model_copy"):
            values = [
                value
                for k in node.keywords
                if k.arg == "update" and isinstance(k.value, ast.Dict)
                for key, value in zip(k.value.keys, k.value.values, strict=True)
                if key is not None and _is_constant(key, "subjects")
            ]
        else:
            return False
        return any(not _calls(value, "subjects_of") for value in values)

    assert _sites(writes_a_table) == sorted(OWN_SUBJECT_TABLES)


def test_the_job_state_is_the_one_reader_of_whether_a_run_stops_to_ask():
    """An envelope holds no resumption, so ``pauses_to_ask`` on it is wrong for
    a Resumed Job. :func:`~katra.job_state.job_state` is the
    reader. ``waits_for_answers`` reads only a job that waits for answers,
    which holds no resumption."""
    assert _sites(lambda node: _calls(node, "pauses_to_ask")) == [
        ("src/katra/job_state.py", "job_state"),
        ("src/katra/job_state.py", "waits_for_answers"),
    ]


def test_a_graph_contradiction_is_read_in_the_assertion_layer():
    """Only the assertion layer asks ``contradictions``: the report's issue
    and the rows the evidence catalog holds open both come from it.
    ``test_each_caller_of_settled_has_a_reason`` holds the callers of
    ``settled``."""
    assert _sites(lambda node: _calls(node, "contradictions")) == [
        ("src/katra/assertions.py", "_contradicted_ids"),
        ("src/katra/assertions.py", "contradicted_attributes"),
        ("src/katra/assertions.py", "contradiction_issues"),
    ]


def test_the_attributes_the_rows_hold_open_have_one_reader():
    """``held_open_attributes`` decides which absences the evidence catalog
    drops, ``open_attribute`` reads the same set as the attributes that take
    an answer, and ``fact_routes`` asks each row there as that attribute, so a
    field the catalog does not offer as a fact is one question a submitter
    may answer. The typed graph gives the set to the two readers of
    ``open_facts`` and to the ground check of the fan-in."""
    assert _sites(lambda node: _calls(node, "held_open_attributes")) == [
        ("src/katra/evidence.py", "_held_open_attributes"),
        ("src/katra/evidence.py", "graph_ground_issues"),
        ("src/katra/graph_api.py", "_held_open"),
        ("src/katra/open_facts.py", "fact_routes"),
        ("src/katra/open_facts.py", "open_attribute"),
    ]


def test_a_row_value_has_one_graph_spelling():
    """``_graph_spelling`` is the one reader of how a graph field spells a
    row's value, so the projection, its qualification and the graph
    comparison spell one value the same way."""
    assert _sites(lambda node: _calls(node, "_written")) == [
        ("src/katra/assertions.py", "_graph_spelling"),
    ]


def test_the_rows_that_make_a_value_have_one_reader():
    """``_value_rows`` names the rows that make an attribute's value, so the
    projection and the graph comparison read the same rows."""
    assert _sites(lambda node: _calls(node, "_value_rows")) == [
        ("src/katra/assertions.py", "_projected"),
        ("src/katra/assertions.py", "contradictions"),
    ]


#: Each caller of ``settled``, and why it reads the catalog alone. A reader
#: that holds a model and asks which rows are facts against it reads
#: ``uncontradicted`` instead.
SETTLED_CALLERS: dict[tuple[str, str], str] = {
    ("src/katra/assertions.py", "answers_of"): (
        "the typed query over the catalog, which holds no model"
    ),
    ("src/katra/assertions.py", "contradicted"): (
        "builds the model-aware rule from the catalog rule"
    ),
    ("src/katra/assertions.py", "uncontradicted"): (
        "builds the model-aware rule from the catalog rule"
    ),
    ("src/katra/graph_api.py", "_settled"): (
        "gives each observation the result of the settle rules of the catalog;"
        " the effective value of an attribute is a member of its own"
    ),
}


def test_each_caller_of_settled_has_a_reason():
    """``settled`` reads the catalog alone, so a new direct caller must state
    why it does not read ``uncontradicted``. The callers of
    ``answers_of(...)`` read ``Answer.settled`` through the ``answers_of``
    row; this test does not reach them."""
    assert _sites(_calls_settled) == sorted(SETTLED_CALLERS)


def _calls_settled(node: ast.AST) -> bool:
    """Whether ``node`` calls the assertion layer's ``settled`` by its bare name.

    A method of another object that shares the name, such as a workspace's
    ``settled``, is not this rule.
    """
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "settled"
    )


#: Each reader of a claim's open facts that does not route them, and why. A
#: reader that asks which fact an answer settles reads ``routed`` instead.
UNROUTED_FACT_READERS: dict[tuple[str, str], str] = {
    ("evals/critic_review/replay.py", "score"): (
        "counts whether a draft cites an open fact, which asks no question"
    ),
    ("src/katra/claims.py", "settled_by_grounds"): (
        "builds the ruling from the draft's grounds, which name rows by identity"
    ),
    ("src/katra/critic.py", "complete_rulings"): (
        "fills the ruling from the draft's grounds, which name rows by identity"
    ),
}


#: Each site that routes open facts it reads from no claim, and where they
#: come from.
ROUTED_RECORDED_FACTS: dict[tuple[str, str], str] = {
    ("evals/harness/question_prior.py", "replay_findings"): (
        "routes the open facts a critic replay wrote to a JSON file"
    ),
}


def test_each_reader_of_waiting_facts_reads_them_as_asked():
    """A reader of the facts a finding waits on reads them through
    ``open_facts.routed``, or through ``fact_answers.routed_facts``, which
    calls it, so a contradicted or disputed row is the fact an answer settles
    at every seam (the maintainer's ruling of 2026-11-18 on #2270).
    ``UNROUTED_FACT_READERS`` gives each other reader its reason, and
    ``ROUTED_RECORDED_FACTS`` each router that reads no claim."""
    readers = {
        *_sites(lambda node: _calls(node, "waits_on")),
        *_sites(lambda node: _calls(node, "unknown_grounds")),
    }
    routers = {
        *_sites(lambda node: _calls(node, "routed")),
        *_sites(lambda node: _calls(node, "routed_facts")),
    } - {("src/katra/fact_answers.py", "routed_facts")}
    assert sorted(
        (readers - set(UNROUTED_FACT_READERS)) | set(ROUTED_RECORDED_FACTS)
    ) == sorted(routers)
    assert _sites(lambda node: _calls(node, "fact_routes")) == [
        ("evals/harness/filler.py", "rows"),
        ("evals/harness/question_prior.py", "replay_findings"),
        ("evals/harness/question_prior.py", "report_findings"),
        ("src/katra/questions.py", "follow_up_needs"),
        ("src/katra/report_conditions.py", "conditions"),
        ("src/katra/report_conditions.py", "corrected_findings"),
    ]


def test_only_the_record_of_facts_joins_the_grounds_with_the_waited_facts():
    """``fact_answers.fact_record`` is the one reader that joins the grounds of
    a Claim with the facts that it waits on (ADR 0180, section 7). Every other
    function that reads :meth:`~katra.claims.RuledClaim.waits_on` reads no
    ground: it calls no ``unknown_grounds`` and reads no ``grounds``."""
    grounds = {
        *_sites(lambda node: _calls(node, "unknown_grounds")),
        *_sites(lambda node: _loads_attribute(node, "grounds")),
    }
    joins = set(_sites(lambda node: _calls(node, "waits_on"))) & grounds
    assert joins == {("src/katra/fact_answers.py", "fact_record")}


def _conflicts_of_a_built_catalog(node: ast.AST) -> bool:
    """Whether ``node`` calls ``conflicts``, or the rule it filters
    (``_disagreements``), on a catalog it builds in place."""
    return (_calls(node, "conflicts") or _calls(node, "_disagreements")) and any(
        _calls(argument, "AssertionCatalog") for argument in node.args
    )


def test_only_disagree_asks_whether_two_rows_conflict():
    """``assertions.disagree`` is the one reader of whether one row
    contradicts another, so the writer and the answer check remove and refuse
    the rows ``conflicts`` disputes."""
    assert _sites(_conflicts_of_a_built_catalog) == [
        ("src/katra/assertions.py", "disagree"),
    ]


def test_the_row_an_answer_settles_has_one_reader():
    """Only ``answered_row`` matches a key against a row's place, so the
    admission check, the answer forms and the writer find one row."""
    assert _sites(_compares_a_place) == [
        ("src/katra/fact_answers.py", "answered_row"),
    ]


def _compares_a_place(node: ast.AST) -> bool:
    """Whether ``node`` compares a row's ``place_identity``, or the ``place`` of
    an observation, with something other than a constant."""
    if not isinstance(node, ast.Compare):
        return False
    sides = (node.left, *node.comparators)
    of_an_observation = (
        len(sides) == 2
        and any(_loads_attribute(side, "place") for side in sides)
        and not any(isinstance(side, ast.Constant) for side in sides)
    )
    return of_an_observation or any(
        _calls(part, "place_identity") for part in ast.walk(node)
    )


def _reads_a_session_end_rule(node: ast.AST) -> bool:
    """A compare with the ``idle`` or the ``lifetime`` of a
    :class:`~katra.account_model.SessionTimeouts` on one side."""
    return isinstance(node, ast.Compare) and any(
        isinstance(part, ast.Attribute) and part.attr in ("idle", "lifetime")
        for part in (node.left, *node.comparators)
    )


def test_the_session_end_rules_have_one_reader():
    """Only ``_end_cause`` reads the idle timeout and the lifetime, so the
    guard, the event stream of both apps and the Sessions page end a Session
    by one rule (ADR 0139)."""
    assert _sites(_reads_a_session_end_rule) == [
        ("src/katra/sessions.py", "_end_cause")
    ]


def _compares_an_expiry(node: ast.AST) -> bool:
    """A compare with ``expires_at``, as a name or an attribute, on one side."""
    return isinstance(node, ast.Compare) and any(
        _is_name(part, "expires_at")
        or (isinstance(part, ast.Attribute) and part.attr == "expires_at")
        for part in (node.left, *node.comparators)
    )


def test_a_key_s_expiry_has_one_reader():
    """Only ``key_expired`` decides whether an API Key expired, so the ``/v1``
    check, the check of an open event stream and the Accounts and Teams page read one
    rule (ADR 0151). ``KeyView.expiring`` compares the expiry with the
    warning time after it asks ``key_expired``. Each login record site reads
    the expiry of a login record, ``invitation_open`` the expiry of an
    Invitation (ADR 0137) and ``link_code_open`` the expiry of a Link Code
    (ADR 0144): each is another rule."""
    assert _sites(_compares_an_expiry) == [
        ("src/katra/account_model.py", "expiring"),
        ("src/katra/account_model.py", "key_expired"),
        ("src/katra/account_rows.py", "invitation_open"),
        ("src/katra/account_rows.py", "link_code_open"),
        ("src/katra/login_records.py", "add_login_record"),
        ("src/katra/login_records.py", "take_login_record"),
    ]


def _applies_the_sign_count_rule(node: ast.AST) -> bool:
    """A compare that reads a ``sign_count`` attribute, or a call of
    ``_sign_count_refused``."""
    compares = isinstance(node, ast.Compare) and any(
        _is_attribute(part, "sign_count") for part in (node.left, *node.comparators)
    )
    return compares or _calls(node, "_sign_count_refused")


def test_the_sign_count_rule_has_one_reader():
    """Only the login write of the store applies the sign count rule of
    ADR 0151, to the count that it reads under the lock of the ``install``
    row. A compare of a count that an earlier read gave passes two logins
    at once (#2464)."""
    assert _sites(_applies_the_sign_count_rule) == [("src/katra/passkeys.py", "log_in")]


def _compares_a_source_kind_with_passkey(node: ast.AST) -> bool:
    """A compare of a ``kind`` or a ``source_kind`` with ``"passkey"``."""
    return (
        isinstance(node, ast.Compare)
        and (
            _is_attribute(node.left, "kind") or _is_attribute(node.left, "source_kind")
        )
        and any(
            isinstance(part, ast.Constant) and part.value == "passkey"
            for part in node.comparators
        )
    )


def test_sql_reads_the_passkey_source_rule_through_one_helper():
    """Only ``is_passkey_source`` decides in SQL whether a source row is the
    passkey source, so the passkey registration, the passkey login, the way
    in and the session reader read one rule (ADR 0151, #2464). Each other
    site reads the ``kind`` of a loaded ``SourceRow``."""
    assert _sites(_compares_a_source_kind_with_passkey) == [
        ("src/katra/account_model.py", "for_people"),
        ("src/katra/account_rows.py", "is_passkey_source"),
        ("src/katra/invitations.py", "_invitation_target"),
        ("src/katra/invitations.py", "_passkey_accepts"),
        ("webapp/accounts_page.py", "account_list"),
        ("webapp/oidc_login.py", "invitation_start"),
    ]


def _reads_the_stored_sign_count(node: ast.AST) -> bool:
    """A read of ``passkeys.c.sign_count``."""
    return (
        _is_attribute(node, "sign_count")
        and _is_attribute(node.value, "c")
        and _is_attribute(node.value.value, "passkeys")
    )


def test_the_stored_sign_count_has_one_reader():
    """Only ``_passkey_holders`` reads the stored sign count, so the holder
    read and the login write read one query, and the login write compares
    the count that it reads under its lock (ADR 0151, #2464). The lint finds
    ``<table>.passkeys.c.sign_count``; a read through a name that holds
    ``passkeys.c`` passes it, and the compare lint of the sign count rule
    then finds each compare."""
    assert _sites(_reads_the_stored_sign_count) == [
        ("src/katra/passkeys.py", "_passkey_holders")
    ]


def _filters_an_enabled_source(node: ast.AST) -> bool:
    """A SQL filter ``<...>.enabled.is_(True)``."""
    return (
        _calls(node, "is_")
        and isinstance(node.func, ast.Attribute)
        and _is_attribute(node.func.value, "enabled")
    )


def test_an_enabled_source_has_three_sql_readers():
    """Three rules read in SQL whether a source is on, and each other site
    calls one of them. ``way_in`` is the way in of a Principal (ADR 0143).
    ``_principal_credentials`` is the ``/v1`` credential of a Principal: a
    new request and an open event stream read it (ADR 0154, #2464).
    ``link_machine`` finds the source that checks the token of a Link Code
    (ADR 0146)."""
    assert _sites(_filters_an_enabled_source) == [
        ("src/katra/account_rows.py", "way_in"),
        ("src/katra/machine_accounts.py", "_principal_credentials"),
        ("src/katra/machine_accounts.py", "link_machine"),
    ]


def _reads_the_host(node: ast.AST) -> bool:
    """A read of ``passkeys.c.rp_id``, of the table as a name or an attribute."""
    return (
        _is_attribute(node, "rp_id")
        and _is_attribute(node.value, "c")
        and (
            _is_attribute(node.value.value, "passkeys")
            or _is_name(node.value.value, "passkeys")
        )
    )


def test_the_host_of_a_stored_passkey_has_one_reader():
    """Only ``passkey_of_host`` reads the ``rp_id`` column of ``passkeys``, so
    the passkey login and the guard of ADR 0143 count the passkeys of one
    host (ADR 0154)."""
    assert _sites(_reads_the_host) == [("src/katra/account_rows.py", "passkey_of_host")]


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("t.passkeys.c.rp_id == rp_id", True),
        ("passkeys.c.rp_id == rp_id", True),
        ("t.sessions.c.rp_id == rp_id", False),
        ("passkeys.c.id == passkey_id", False),
    ],
)
def test_the_host_lint_reads_each_spelling(expression: str, found: bool):
    """The host lint finds ``passkeys.c.rp_id`` with the table as a name or an
    attribute, and finds no other column or table."""
    nodes = ast.walk(ast.parse(expression))
    assert any(_reads_the_host(node) for node in nodes) is found


def test_only_the_issuer_makes_an_api_key():
    """Only ``issue_api_key`` calls ``new_api_key``, so each key gets its
    digest, its hint and its bound in one transaction (ADR 0151)."""
    assert _sites(lambda node: _calls(node, "new_api_key")) == [
        ("src/katra/machine_accounts.py", "issue_api_key")
    ]


def test_the_rows_of_a_refused_known_caller_have_one_bound():
    """Only ``bounded_record`` reads the ``access`` row of the limiter, so the
    refusal records of both apps share one bound (ADR 0145)."""

    def reads_the_bound(node: ast.AST) -> bool:
        return (
            _calls(node, "retry_after")
            and bool(node.args)
            and _is_constant(node.args[0], "access")
        )

    assert _sites(reads_the_bound) == [("src/katra/authorization.py", "bounded_record")]


def _names_a_scope(node: ast.AST) -> bool:
    """Whether ``node`` spells the ``_own`` or the ``_any`` scope, or a
    permission of the ``_own`` scope."""
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    own_permission = node.value.endswith("_own") and node.value in PERMISSIONS
    return node.value in ("_own", "_any") or own_permission


#: Each site that spells a scope and chooses none, with what it does.
NOT_A_SCOPE_CHOICE: dict[Site, str] = {
    ("src/katra/authorization.py", MODULE_OWNER): "the table of permissions",
    ("src/katra/authorization.py", "_install_permission"): (
        "the install form of a route with no target"
    ),
    ("src/katra/authorization.py", "_permission"): (
        "the type of the scope that it takes"
    ),
    ("src/katra/authorization.py", "permissions"): (
        "the forms that a route row can check"
    ),
}


def test_the_scope_of_a_permission_has_one_reader():
    """Only ``scoped_permission`` chooses the ``_own`` or the ``_any`` form
    of a permission, and every other site calls it."""
    found = set(_sites(_names_a_scope)) - NOT_A_SCOPE_CHOICE.keys()
    assert found == {("src/katra/authorization.py", "scoped_permission")}


def test_each_declared_spelling_of_a_scope_is_still_one():
    assert NOT_A_SCOPE_CHOICE.keys() <= set(_sites(_names_a_scope))


def _compares_with_the_caller_s_account(node: ast.AST) -> bool:
    """Whether ``node`` compares a value with ``<x>.account.owner_id``."""
    if not isinstance(node, ast.Compare):
        return False
    return any(
        isinstance(side, ast.Attribute)
        and side.attr == "owner_id"
        and isinstance(side.value, ast.Attribute)
        and side.value.attr == "account"
        for side in (node.left, *node.comparators)
    )


#: Each site that compares an account with ``<x>.account.owner_id`` for a
#: rule other than ownership, with the rule.
NOT_OWNERSHIP: dict[Site, str] = {
    ("webapp/login.py", "_log_in"): (
        "a passkey confirms only the account of the Session that asked for it"
    ),
    ("webapp/oidc_login.py", "_person_login"): (
        "an OIDC login confirms only the account of the Session that asked for it"
    ),
}


def test_ownership_has_one_reader():
    """Only ``owns`` compares an owner with the caller's account; every
    other comparison of an owner with the caller's account calls it."""
    found = set(_sites(_compares_with_the_caller_s_account)) - NOT_OWNERSHIP.keys()
    assert found == {("src/katra/authorization.py", "owns")}


def test_each_declared_comparison_of_an_account_is_still_one():
    assert NOT_OWNERSHIP.keys() <= set(_sites(_compares_with_the_caller_s_account))


def test_only_the_page_words_spell_the_note_of_a_reading():
    """ "Files used" and the report's Source line read the note of a reading
    from :data:`webapp.page_words.READ_FROM_AN_IMAGE`. No other module, page
    or script of the service spells it."""
    spelled = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in source_files(*PYTHON, suffixes=(".py", ".js", ".html"))
        if READ_FROM_AN_IMAGE in path.read_text(encoding="utf-8")
    ]
    assert spelled == ["webapp/page_words.py"]


@pytest.mark.parametrize(
    ("expression", "found"),
    [
        ("env.get(BRAND_NAME_VAR)", True),
        ("env[brand.BRAND_NAME_VAR]", True),
        ('env.pop("KATRA_BRAND_NAME", "")', True),
        ("os.getenv(BRAND_NAME_VAR)", True),
        ("BRAND_NAME_VAR.of(state)", True),
        ("brand.BRAND_NAME_VAR.of(state)", True),
        ("BRAND_NAME_VAR.required(state)", True),
        ("KATRA_OTHER.of(BRAND_NAME_VAR)", False),
        ('env.get("KATRA_OTHER", BRAND_NAME_VAR)', False),
        ('env[BRAND_NAME_VAR] = "Acme"', False),
    ],
)
def test_the_key_lint_reads_each_spelling(expression: str, found: bool):
    """The lint finds the key as the constant, as an attribute of its module
    and as its text, in a mapping, in ``getenv``, in ``key.of(state)`` or in
    ``key.required(state)``. It finds no other key and no write."""
    reads = partial(_reads_the_key, constant="BRAND_NAME_VAR", text=BRAND_NAME_VAR)
    assert any(map(reads, ast.walk(ast.parse(expression)))) is found


def test_the_brand_has_one_reader():
    """Only ``_stated_name``, under ``read_brand`` and ``brand_name``, reads
    the display name from the settings, and only ``read_logo`` decodes the
    logo row (#2723). The other two calls of ``b64decode`` decode an upload.
    The lint leaves out the definition of ``LOGO_ROW`` and each log line. Each
    other use compares its key or makes the page row. Each other site that
    reads the stored row hands it to one of the two readers or compares it.
    Each reader of the name or the logo reads the ``Brand`` of the cell."""
    assert _sites(
        partial(_reads_the_key, constant="BRAND_NAME_VAR", text=BRAND_NAME_VAR)
    ) == [("src/katra/brand.py", "_stated_name")]
    assert _sites(lambda node: _calls(node, "b64decode")) == [
        ("src/katra/brand.py", "read_logo"),
        ("webapp/image_files.py", "_image_bytes"),
        ("webapp/settings_save.py", "_logo_change"),
    ]
    names_the_logo_row = _apart_from(
        partial(_names_the_key, constant="LOGO_ROW", text=LOGO_ROW),
        lambda node: (
            *_logged(node),
            *_defined(node, "LOGO_ROW", "src/katra/brand.py"),
        ),
    )
    assert _sites(names_the_logo_row) == [
        ("src/katra/settings_rows.py", "read"),
        ("webapp/settings_page.py", MODULE_OWNER),
    ]
    assert _sites(lambda node: _is_attribute(node, "logo", "stored")) == [
        ("src/katra/settings_variables.py", "build_revision"),
        ("webapp/deployment_settings.py", "load"),
        ("webapp/settings_save.py", "_check"),
        ("webapp/settings_save.py", "apply_save"),
        ("webapp/settings_view.py", "_logo_page_row"),
    ]


#: The product name that page text never spells: each page reads the display
#: name of the **Brand** (#2724).
_PRODUCT_NAME = re.compile(r"\bKatra\b")

#: Each string of the service's Python that spells the product name and is not
#: page text, by its site: the file and the function, or the constant that a
#: module-level assignment names. The reason says why it is not page text.
PRODUCT_NAME_SITES: dict[Site, str] = {
    ("src/katra/brand.py", "DEFAULT_NAME"): (
        "the display name where the deployment sets none, which each page"
        " reads through the Brand"
    ),
}


def _string_owners(tree: ast.Module) -> Iterator[tuple[ast.Constant, str]]:
    """Each string constant of ``tree`` that is not a docstring, with its
    owner: the function around it, else the constant that a module-level
    assignment names, else :data:`MODULE_OWNER`."""
    skipped = _docstrings(tree)
    for statement in tree.body:
        owner = MODULE_OWNER
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            owner = statement.name
        elif isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            owner = getattr(statement.targets[0], "id", MODULE_OWNER)
        elif isinstance(statement, ast.AnnAssign):
            owner = getattr(statement.target, "id", MODULE_OWNER)
        for node, function in [(statement, owner), *_walk(statement, owner)]:
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in skipped
            ):
                yield node, function


def _page_lines(path: Path) -> list[str]:
    """The lines of the page file ``path`` with no comment: an HTML template
    without its ``<!-- -->`` comments, a page script without its ``//``
    comment lines."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".html":
        return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).splitlines()
    return [
        "" if line.lstrip().startswith("//") else line for line in text.splitlines()
    ]


def test_no_page_text_spells_the_product_name():
    """No page of the web app spells the product name: each page, title,
    message and help text reads the display name of the Brand. An HTML
    template writes ``<!--brand-->`` (:data:`webapp.page.BRAND_PLACEHOLDER`),
    and a page script calls ``brandName()``. The lint reads the HTML templates
    and the page scripts without their comments, and each string of the
    Python that is not a docstring, because a refusal of the service reaches a
    page too. So a log message cannot spell the name either: each log line
    names the Brand in its ``service`` field (#2726). Each site of
    :data:`PRODUCT_NAME_SITES` holds a string that is not page text."""
    python = {
        (path.relative_to(REPO_ROOT).as_posix(), owner)
        for path in FILES
        for node, owner in _string_owners(parse(path))
        if _PRODUCT_NAME.search(node.value)
    }
    assert python == PRODUCT_NAME_SITES.keys()
    pages = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{number}"
        for path in source_files(*PYTHON, suffixes=(".html", ".js"))
        for number, line in enumerate(_page_lines(path), start=1)
        if _PRODUCT_NAME.search(line)
    ]
    assert not pages


def test_only_event_label_reads_the_event_labels():
    """Only ``event_label`` reads ``EVENT_LABELS``, so each label gets the
    display name in its ``{brand}`` field."""
    assert _sites(lambda node: _is_name(node, "EVENT_LABELS")) == [
        ("webapp/audit_page.py", MODULE_OWNER),
        ("webapp/audit_page.py", "event_label"),
    ]


def _names(node: ast.expr | None, *names: str) -> bool:
    """Whether the type of an ``except`` clause names one of ``names``."""
    if isinstance(node, ast.Tuple):
        return any(_is_name(kind, *names) for kind in node.elts)
    return node is not None and _is_name(node, *names)


def _asks_unicode_validity(node: ast.AST) -> bool:
    """Whether ``node`` asks whether a text is valid Unicode: an ``except``
    clause that catches ``UnicodeEncodeError`` or its base ``UnicodeError``,
    the general category ``"Cs"``, a string that holds a surrogate code point,
    or an int from 0xD800 to 0xDFFF."""
    if isinstance(node, ast.ExceptHandler):
        return _names(node.type, "UnicodeEncodeError", "UnicodeError")
    if not isinstance(node, ast.Constant):
        return False
    value = node.value
    if isinstance(value, str):
        return value == "Cs" or any("\ud800" <= char <= "\udfff" for char in value)
    return type(value) is int and 0xD800 <= value <= 0xDFFF


@pytest.mark.parametrize(
    ("source", "refused"),
    [
        ("try:\n    t.encode()\nexcept UnicodeEncodeError:\n    pass", True),
        ("try:\n    t.encode()\nexcept (ValueError, UnicodeError):\n    pass", True),
        ("try:\n    t.encode()\nexcept ValueError:\n    pass", False),
        ('re.search("[\\ud800-\\udfff]", text)', True),
        ('unicodedata.category(char) == "Cs"', True),
        ("0xD800 <= ord(char) <= 0xDFFF", True),
        ("ord(char) == 57343", True),
        ("ord(char) < 0xD7FF", False),
        ('unicodedata.category(char) == "Cc"', False),
    ],
)
def test_the_unicode_validity_lint_reads_each_form(source: str, refused: bool):
    found = any(_asks_unicode_validity(node) for node in ast.walk(ast.parse(source)))
    assert found is refused


def test_valid_unicode_text_has_one_reader():
    """Only ``carries_surrogate`` asks whether a text is valid Unicode."""
    assert _sites(_asks_unicode_validity) == [
        ("src/katra/characters.py", "carries_surrogate")
    ]


#: The callables that open a path, or that make one, from a text.
_PATH_READERS = (
    "Path",
    "PurePosixPath",
    "glob",
    "load_case",
    "load_corpus",
    "open",
    "rglob",
)

#: What each name of a directory of the checkout adds before a path under it.
_CHECKOUT_NAMES = {"REPO_ROOT": "", "CHECKOUT_ROOT": "", "EVALS_ROOT": "evals/"}


def _starts_at_the_corpus(path: str) -> bool:
    return f"{path}/".startswith("evals/corpus/")


def _leading_text(node: ast.AST) -> str:
    """The text at the start of a string or an f-string, else ``""``."""
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _under_the_checkout(node: ast.AST) -> str:
    """The path that a chain of ``/`` on a name of :data:`_CHECKOUT_NAMES`,
    or on a ``Path`` of texts, spells, up to its first part that is
    no text, else ``""``."""
    parts: list[ast.expr] = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts.append(node.right)
        node = node.left
    texts = [_leading_text(part) for part in reversed(parts)]
    if _calls(node, "Path"):
        return "/".join([*map(_leading_text, node.args), *texts])
    if not isinstance(node, ast.Name) or node.id not in _CHECKOUT_NAMES:
        return ""
    return _CHECKOUT_NAMES[node.id] + "/".join(texts)


def _spells_the_corpus(node: ast.AST) -> bool:
    """Whether ``node`` spells the corpus directory of this checkout: a chain
    on a directory of the checkout, or a text path that a call opens, which
    starts at the working directory. It does not follow a local name for a
    directory, such as ``root = REPO_ROOT``, or a name inside ``Path()``."""
    if isinstance(node, ast.BinOp):
        return _starts_at_the_corpus(_under_the_checkout(node))
    if _calls(node, "joinpath") and isinstance(node.func, ast.Attribute):
        root = getattr(node.func.value, "id", "")
        under = "/".join(map(_leading_text, node.args))
        return root in _CHECKOUT_NAMES and _starts_at_the_corpus(
            _CHECKOUT_NAMES[root] + under
        )
    if any(_calls(node, name) for name in _PATH_READERS):
        assert isinstance(node, ast.Call)
        return _starts_at_the_corpus("/".join(map(_leading_text, node.args)))
    return False


@pytest.mark.parametrize(
    ("expression", "refused"),
    [
        ('REPO_ROOT / "evals" / "corpus"', True),
        ('REPO_ROOT / "evals/corpus" / case / "model.json"', True),
        ('EVALS_ROOT / "corpus"', True),
        ('Path("evals", "corpus")', True),
        ('load_corpus("evals/corpus")', True),
        ('load_case(f"evals/corpus/{case}")', True),
        ('REPO_ROOT.glob("evals/corpus/*/case.json")', True),
        ('REPO_ROOT.joinpath("evals", "corpus")', True),
        ('EVALS_ROOT.joinpath("corpus")', True),
        ('tree.joinpath("evals", "corpus")', False),
        ('Path("evals") / "corpus" / case', True),
        ('open("evals/corpus/01-payments-checkout/source.md")', True),
        ('tree / "evals" / "corpus" / case', False),
        ('REPO_ROOT / "evals" / "corpus_notes.md"', False),
        ('CORPUS_DIR / "01-payments-checkout"', False),
    ],
)
def test_the_corpus_path_lint_reads_each_form(expression: str, refused: bool):
    found = any(_spells_the_corpus(node) for node in ast.walk(ast.parse(expression)))
    assert found is refused


def test_the_corpus_directory_is_spelled_once():
    """Only :mod:`evals.harness.paths` spells the corpus directory of the
    checkout; every other site reads ``CORPUS_DIR`` or ``CORPUS_PATH``. A path
    under a temporary tree is another directory, so it is no copy."""
    files = [*FILES, *source_files(*TESTS)]
    assert _sites(_spells_the_corpus, files) == [
        ("evals/harness/paths.py", MODULE_OWNER)
    ]


def test_a_text_that_starts_at_the_corpus_is_no_path_of_the_code():
    """The code that the project runs spells no text that starts at
    ``evals/corpus``, such as the path of a git command. The one site is the
    table of the paths that an audit seals, whose keys are prefixes."""
    found = {
        (path.relative_to(REPO_ROOT).as_posix(), owner)
        for path in FILES
        for node, owner in _string_owners(parse(path))
        if _starts_at_the_corpus(node.value.removesuffix("/"))
        or node.value.startswith("evals/corpus/")
    }
    assert found == {("evals/harness/audit.py", "PROTECTED")}


def _names_another_corpus(node: ast.AST) -> bool:
    """Whether ``node`` adds a ``--corpus`` option whose default is not the
    corpus of this checkout."""
    if not (_calls(node, "add_argument") and _leading_text(node.args[0]) == "--corpus"):
        return False
    (default,) = [key.value for key in node.keywords if key.arg == "default"]
    if _calls(default, "str"):
        default = default.args[0]
    return not _is_name(default, "CORPUS_DIR", "DEFAULT_CORPUS")


def test_each_corpus_option_defaults_to_the_corpus_of_the_checkout():
    """A command that names no corpus reads the corpus of this checkout, from
    any working directory."""
    assert _sites(_names_another_corpus) == []


#: The name of each structured state key and of each structured artifact.
STRUCTURED_KEYS = frozenset(
    name
    for name, value in vars(graph_state).items()
    if isinstance(value, graph_state.StateKey)
)


def _is_structured_key(node: ast.expr) -> bool:
    """Whether ``node`` is a structured state key: a constant of
    ``katra.graph_state``, a key property of a lane, or a call of ``parked``."""
    name = ast.unparse(node).rpartition(".")[2]
    return _calls(node, "parked") or (
        name in {*STRUCTURED_KEYS, "drafts_key", "strays_key"}
    )


def _passes_the_type(node: ast.AST) -> bool:
    """Whether ``node`` uses a structured state key past its type: an untyped
    read by the key (:func:`_key_read`), a store at the key, a dict display
    with the key, or a call of ``key`` with a structured artifact, which makes
    a key with no type."""
    if isinstance(node, ast.Dict):
        return any(key is not None and _is_structured_key(key) for key in node.keys)
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
        return _is_structured_key(node.slice)
    if _calls(node, "of") or _calls(node, "required"):
        return False
    if _calls(node, "key"):
        return any(
            _is_structured_key(artifact)
            or isinstance(artifact, ast.Constant)
            and artifact.value in graph_state.FRAMEWORK_STRUCTURED_ARTIFACTS
            for artifact in node.args
        )
    key = _key_read(node)
    return key is not None and _is_structured_key(key)


@pytest.mark.per_file
def test_each_use_of_a_structured_state_key_has_its_type():
    """A read that names a structured state key goes through ``StateKey.of`` or
    ``StateKey.required``, and a write into a plain mapping goes through
    ``StateKey.entry``, so ``mypy`` checks the type of the value. The lint does
    not see a key written as text, or a key held in a local name, a loop
    variable or a comprehension. It also does not see a ``setdefault``, a
    ``dict.fromkeys``, a ``__setitem__``, or a list of pairs in ``dict(...)``
    or ``update(...)``."""
    assert _sites(_passes_the_type) == []


@pytest.mark.parametrize(
    ("code", "raw"),
    [
        ("state[STATE_VALID_MODEL]", True),
        ("run.final_state[graph_state.STATE_VALID_MODEL]", True),
        ("state.get(STATE_VALID_MODEL, {})", True),
        ("state[lane.drafts_key]", True),
        ("state.get(nodes.parked(PARKED_MARKS))", True),
        ('key = nodes.key("drafts")', True),
        ("state[nodes.key(PARKED_DRAFTS)]", True),
        ("state[nodes.key(graph_state.PARKED_DRAFTS)]", True),
        ("state[STATE_VALID_MODEL] = value", True),
        ("state[graph_state.STATE_VALID_MODEL] = value", True),
        ("run({STATE_VALID_MODEL: value})", True),
        ("{**held, nodes.parked(PARKED_MARKS): value}", True),
        ("state |= STATE_VALID_MODEL.entry(value)", False),
        ("{**held, STATE_SYSTEM_MODEL: text}", False),
        ("STATE_VALID_MODEL in state", False),
        ("STATE_VALID_MODEL.of(state)", False),
        ("STATE_VALID_MODEL.required(state)", False),
        ("state[STATE_SYSTEM_MODEL]", False),
        ('nodes.key("draft_view")', False),
    ],
)
def test_the_typed_key_lint_finds_each_form(code: str, raw: bool):
    """The lint finds a subscript, a ``get``, a dict display and an untyped
    key. It passes a test for presence, a typed read or write and a use of a
    rendered key."""
    assert any(map(_passes_the_type, ast.walk(ast.parse(code)))) is raw


# --- Each reader of the rows of a catalog ------------------------------------

#: What a reader of the rows of a catalog does with a row that an answer
#: superseded (ADR 0180, section 5).
RowUse = Literal[
    "skips each superseded row", "reads each row by design", "reads only answer rows"
]
SKIPS: RowUse = "skips each superseded row"
EACH_ROW: RowUse = "reads each row by design"
ANSWER_ROWS: RowUse = "reads only answer rows"

#: The folder whose readers of the rows the lint declares.
_ROWS_WITHIN = "src/katra/"

#: Each function of ``src/katra`` that reads the rows of an assertion catalog
#: (``.entries``) or the observations of the typed graph (``observations()``),
#: with what it does with a superseded row and the reason. A read in a private
#: function counts at each function of its module that calls it
#: (:func:`_row_readers`).
CATALOG_ROW_READERS: dict[Site, tuple[RowUse, str]] = {
    ("src/katra/assertions.py", "unsuperseded"): (
        SKIPS,
        "it is the filter: it gives the catalog without each superseded row",
    ),
    **{
        ("src/katra/assertions.py", function): (
            SKIPS,
            (
                "it reads the catalog that unsuperseded gives, also in each private"
                " helper that it calls, so no settle rule, conflict or projection"
                " reads a superseded row"
            ),
        )
        for function in (
            "answers_of",
            "apply_projection",
            "conflicts",
            "contradictions",
            "disputed",
            "project",
            "settled",
        )
    },
    ("src/katra/assertions.py", "rows_by_assertion"): (
        EACH_ROW,
        (
            "it groups each row by its assertion ID, a marked row too, for the"
            " gate, the ground check, the projected model and the typed graph"
        ),
    ),
    ("src/katra/assertions.py", "projection_rejections"): (
        EACH_ROW,
        (
            "its helper _projected_model reads the rows of each ID behind a"
            " projection of project, which skips each superseded row, and the"
            " rows of one ID are marked all or none"
        ),
    ),
    ("src/katra/assertions.py", "quarantine"): (
        EACH_ROW,
        "the gate keeps or drops each row by its issues, a marked row too",
    ),
    ("src/katra/assertions.py", "without"): (
        EACH_ROW,
        (
            "it retracts the rows of the IDs that the caller names, and keeps each"
            " other row with its mark"
        ),
    ),
    ("src/katra/assertions.py", "catalog_issues"): (
        EACH_ROW,
        "the gate checks each row, and refuses a mark that no answer can set",
    ),
    ("src/katra/assertions.py", "disagree"): (
        EACH_ROW,
        (
            "it compares the two rows that its caller gives, in a catalog that it"
            " builds, and reads no stored catalog"
        ),
    ),
    **{
        ("src/katra/assertions.py", function): (
            ANSWER_ROWS,
            (
                "its helper _contradicted_ids reads the answer rows of the catalog,"
                " and the rows that it gives come from settled"
            ),
        )
        for function in ("contradicted", "uncontradicted")
    },
    ("src/katra/evidence.py", "evidence_catalog"): (
        SKIPS,
        (
            "it reads the catalog that unsuperseded gives, so no lane can cite a"
            " superseded row"
        ),
    ),
    **{
        ("src/katra/evidence.py", function): (
            EACH_ROW,
            (
                "it reads the rows of an assertion ID that a ground cites; the rows"
                " of one ID are marked all or none, and the Evidence Catalog offers"
                " no superseded ID"
            ),
        )
        for function in ("graph_ground_places", "ground_gloss", "render_catalog")
    },
    **{
        ("src/katra/evidence.py", function): (
            EACH_ROW,
            (
                "it reads the rows of an assertion ID that a ground or the"
                " Evidence Catalog names; the rows of one ID are marked all or"
                " none, and that catalog offers no superseded ID"
            ),
        )
        for function in ("ground_places", "lead_topics")
    },
    ("src/katra/validation.py", "self_contained_issues"): (
        EACH_ROW,
        (
            "its helper _record_source_facts reads the Sources of the rows of an"
            " ID that a Claim cites, and the ground check refuses a Claim that"
            " cites a superseded row"
        ),
    ),
    ("src/katra/fact_writes.py", "fact_rows"): (
        EACH_ROW,
        (
            "the writer clears each mark and sets its own, all or none for each"
            " assertion ID"
        ),
    ),
    ("src/katra/fact_writes.py", "check_fact_answers"): (
        EACH_ROW,
        (
            "it finds the row that a question names, and a superseded row gives"
            " only its predicate and its place"
        ),
    ),
    ("src/katra/fact_writes.py", "refuse_disagreeing_facts"): (
        ANSWER_ROWS,
        (
            "its helper _disagreeing_keys reads the rows that the answers write,"
            " by their quotes, to refuse two answers that disagree"
        ),
    ),
    ("src/katra/answer_forms.py", "answer_choices"): (
        EACH_ROW,
        (
            "it finds the row that a question names to give its choices, and a"
            " superseded row gives only its predicate and its place"
        ),
    ),
    ("src/katra/claim_identity.py", "row_controls"): (
        EACH_ROW,
        (
            "it looks up the rows of the IDs that a Claim cites, and the ground"
            " check refuses a Claim that cites a superseded row"
        ),
    ),
    ("src/katra/fixes.py", "missing_rows"): (
        EACH_ROW,
        (
            "it looks up the rows of the IDs that a Claim cites, and the ground"
            " check refuses a Claim that cites a superseded row"
        ),
    ),
    ("src/katra/early_questions.py", "source_conflicts"): (
        SKIPS,
        ("it reads only disputed observations, and disputed skips each superseded row"),
    ),
    ("src/katra/links.py", "link_questions"): (
        SKIPS,
        ("it counts only settled observations, and settled skips each superseded row"),
    ),
    **{
        ("src/katra/links.py", function): (
            EACH_ROW,
            (
                "its helper _link_rows writes the represented-by rows of a link"
                " answer, and keeps each other row with its mark"
            ),
        )
        for function in ("apply_answers", "check_answers")
    },
    ("src/katra/open_facts.py", "fact_routes"): (
        EACH_ROW,
        (
            "its first steps skip a superseded row; its last step routes each"
            " observation by its ID, a superseded one too, because the rows of"
            " one ID take one route"
        ),
    ),
    ("src/katra/open_facts.py", "assertion_label"): (
        EACH_ROW,
        (
            "it words a question from the first observation at a place, and a"
            " superseded row gives the same predicate, subject and scope"
        ),
    ),
    ("src/katra/open_facts.py", "reference_labels"): (
        EACH_ROW,
        (
            "its helper _assertion_statement words the first row of an ID that the"
            " Evidence Catalog offers, and that catalog offers no superseded ID"
        ),
    ),
    ("src/katra/report_conditions.py", "corrected_findings"): (
        ANSWER_ROWS,
        (
            "its helper _answer_row_ids reads the rows that an answer wrote, by"
            " their quotes, a superseded answer row too"
        ),
    ),
    ("src/katra/report_marks.py", "supported"): (
        EACH_ROW,
        (
            "it reads the Sources of the rows of an ID that a Claim cites, and the"
            " ground check refuses a Claim that cites a superseded row"
        ),
    ),
    ("src/katra/assertion_use.py", "assertion_use"): (
        EACH_ROW,
        ("it counts each row for a measurement, and gives no fact to a lane or a rule"),
    ),
    ("src/katra/graph.py", "park_catalog"): (
        EACH_ROW,
        (
            "it counts each observation for a log line, and gives no fact to a"
            " lane or a rule"
        ),
    ),
    ("src/katra/graph.py", "preparation_inputs"): (
        SKIPS,
        (
            "it counts the rows that unsuperseded gives for the user turn of each"
            " lane, as the disclosure of a Report counts them"
        ),
    ),
    ("src/katra/graph.py", "assertion_disclosure"): (
        SKIPS,
        (
            "it counts the observations that no answer superseded for the"
            " disclosure of a Report"
        ),
    ),
    ("src/katra/graph_api.py", "observations"): (
        EACH_ROW,
        (
            "the typed graph gives each observation with its mark, and each"
            " consumer reads the mark"
        ),
    ),
    ("src/katra/graph_api.py", "_by_assertion"): (
        EACH_ROW,
        (
            "it gives the rows of each ID to observations, which gives each"
            " observation with its mark"
        ),
    ),
    ("src/katra/graph_api.py", "_relationships"): (
        EACH_ROW,
        (
            "the typed graph keeps a superseded relationship row as the"
            " specification states, and only Data Flows reach a rule"
        ),
    ),
}


def _reads_rows(node: ast.AST) -> bool:
    """Whether ``node`` reads the rows of a catalog, the observations of the
    typed graph, or the rows of each assertion ID (``rows_by_assertion``)."""
    return (
        _loads_attribute(node, "entries")
        or _calls(node, "observations")
        or _calls(node, "rows_by_assertion")
    )


def _private_function(function: str) -> bool:
    return function.startswith("_") and not function.startswith("__")


def _row_readers(
    nodes: Sequence[tuple[ast.AST, str]], imported: frozenset[str]
) -> set[str]:
    """The functions of one module that read the rows of a catalog.

    A read in a private function counts at each function of the module that
    calls it, through each private function between, and stops at the first
    function that is not private. A private function counts at its own name
    where no other function of the module calls it, or where a module imports
    its name. The lint cannot see a private function that a caller passes as
    a value and does not call.
    """
    callers: dict[str, set[str]] = {}
    for node, function in nodes:
        if isinstance(node, ast.Call):
            name = _function_called(node)
            if name is not None and _private_function(name) and name != function:
                callers.setdefault(name, set()).add(function)

    def lifted(function: str, seen: frozenset[str]) -> set[str]:
        if (
            not _private_function(function)
            or function in imported
            or not callers.get(function)
        ):
            return {function}
        found = {
            site
            for caller in callers[function] - seen
            for site in lifted(caller, seen | {function})
        }
        return found or {function}

    direct = {function for node, function in nodes if _reads_rows(node)}
    return {site for function in direct for site in lifted(function, frozenset())}


def _row_reader_sites(
    modules: Mapping[str, Sequence[tuple[ast.AST, str]]],
) -> list[Site]:
    """Each site of ``modules``, by file, that reads the rows of a catalog."""
    imported = frozenset(
        alias.name
        for nodes in modules.values()
        for node, _ in nodes
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    )
    return sorted(
        (name, function)
        for name, nodes in modules.items()
        for function in _row_readers(nodes, imported)
    )


def _katra_modules() -> dict[str, tuple[tuple[ast.AST, str], ...]]:
    return {
        name: _nodes(path)
        for path in FILES
        if (name := path.relative_to(REPO_ROOT).as_posix()).startswith(_ROWS_WITHIN)
    }


def test_each_reader_of_the_catalog_rows_is_declared():
    """Each function of ``src/katra`` that reads the rows of a catalog or the
    observations of the typed graph is in :data:`CATALOG_ROW_READERS`, and each
    entry names such a function."""
    assert _row_reader_sites(_katra_modules()) == sorted(CATALOG_ROW_READERS)


def _names_the_skip(node: ast.AST) -> bool:
    """Whether ``node`` calls ``unsuperseded``, or reads the mark of a row or a
    flag of an observation that only an unsuperseded row can hold."""
    return _calls(node, "unsuperseded") or any(
        _loads_attribute(node, name) for name in ("superseded", "settled", "disputed")
    )


def test_each_reader_that_skips_a_superseded_row_names_the_skip():
    """A reader declared to skip each superseded row calls ``unsuperseded`` or
    reads ``superseded``, ``settled`` or ``disputed`` in its own body. The lint
    sees the name, and not that each row that the function reads passes the
    filter."""
    skipping = set(_sites(_names_the_skip))
    claimed = [site for site, (use, _) in CATALOG_ROW_READERS.items() if use == SKIPS]
    assert [site for site in claimed if site not in skipping] == []


@pytest.mark.parametrize("site", sorted(CATALOG_ROW_READERS))
def test_each_reader_of_the_catalog_rows_says_why(site):
    use, reason = CATALOG_ROW_READERS[site]
    assert use in get_args(RowUse)
    assert len(reason) >= SHORTEST_REASON, site


_UNDECLARED_READERS = """
from katra.other import _imported


def lane(catalog):
    return [row.value for row in catalog.entries]


def _rows(catalog):
    return catalog.entries


def _between(catalog):
    return _rows(catalog)


def rule(catalog):
    return _between(catalog)


def _alone(graph):
    return graph.observations()


def _imported(catalog):
    return catalog.entries


def caller(catalog):
    return _imported(catalog)
"""


def test_the_row_reader_lint_finds_each_undeclared_reader():
    """The lint names a reader that is not declared. A read in a private
    function counts at the first function that is not private among its
    callers, or at its own name where nothing calls it or a module imports
    it."""
    nodes = tuple(_walk(ast.parse(_UNDECLARED_READERS), MODULE_OWNER))

    found = _row_reader_sites({"src/katra/fixture.py": nodes})

    assert found == [
        ("src/katra/fixture.py", function)
        for function in ("_alone", "_imported", "lane", "rule")
    ]
    assert not set(found) & set(CATALOG_ROW_READERS)
