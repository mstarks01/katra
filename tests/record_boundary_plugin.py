"""The mypy plugin that holds two boundaries: the stored record of a job (ADR
0179, section 4), and the scopes of the facts that a rule joins (ADR 0034).

**The stored record.** Outside :data:`BOUNDARY`, no code of ``src/katra`` or
``webapp`` reads an attribute of a value of a record class, calls a method on
one, or holds an expression that gives one. Under ``evals/``, only a module of
:data:`HARNESS_READERS` does. A module of :data:`WRITERS` touches a record only
in the functions and the classes that the table names. A function outside the
boundary names no :data:`ADAPTER` in its signature, except a site of
:data:`ADAPTER_SITES`. Each fault fails the ``mypy`` run with the error code
``record-boundary``.

**The scopes.** In ``katra.frameworks``, no code reads the attributes ``scope``
and ``scope_key`` of a fact, or a member of :data:`UNSCOPED_MEMBERS`. Only
a definition of :data:`JOIN_SITES` or of :data:`EACH_SCOPE_SITES` holds an
expression that gives a value of :data:`SCOPED_CLASSES`. So a rule cannot test
the truth value of two such lookups, or match their ``by_value`` keys, in place
of a join. Each site holds the count of lookups that its table gives, so a new
lookup fails until its author changes the table. ``each_scope`` is legal in
:data:`EACH_SCOPE_SITES` only. Each fault fails the run with the error code
``scope-boundary``.

The plugin does not see how a listed site combines its facts, so
``tests/test_rule_joins.py`` runs each join. It does not see these shapes
either: a function that a listed site gives two ``SettledFacts`` and that reads
only their names; the scope in the text of an assertion ID, of a place or of
``graph_scope_text``; the assertion IDs of every scope in the projection of an
attribute; two lookups that each name another scope; one lookup in a loop over
several subjects; and a value of the type ``Any``.

``pyproject.toml`` loads the plugin by its path, so ``uv run mypy`` in CI, in
the pre-push hook and in a worktree loads it. :data:`SCOPE` is relative to the
folder of that file. mypy keeps the errors of a module in its cache, and it
checks a module again when a module that it reads changes. A change of this
file makes the whole cache stale, so the next run checks each module again.
Thus a run on a warm cache gives the same errors as a run on a cold cache, with
one exception: :meth:`RecordBoundary.get_additional_deps` states it.

A module of :data:`HARNESS_READERS` that reads no record fails the run on its
line 1 with ``Unused "type: ignore[record-boundary, record-boundary]"
comment``. Delete the entry: the file holds no such comment, because the plugin
gives it to mypy (:meth:`RecordBoundary._allow_reads`).

The plugin uses the hooks ``get_attribute_hook``, ``get_method_hook``,
``get_function_hook``, ``get_method_signature_hook``,
``get_function_signature_hook`` and ``get_additional_deps`` of mypy 2.3.0, and
``MypyFile.ignored_lines``. mypy uses the first hook that a plugin gives for a
name, so each hook of this plugin also runs the hook of mypy's own
``DefaultPlugin``. Thus where the plugin refuses nothing, the types
that mypy infers do not change. A refusal in a trial of mypy, such as the
inference of a lambda, can bring other errors on the same lines.
A mypy upgrade must check that these hooks and ``DefaultPlugin`` keep their
names and their contexts, and that a run gives the same errors on a warm cache
as on a cold one. A second plugin in the configuration must also run inside
these hooks.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Collection, Sequence
from functools import cache, partial
from pathlib import Path
from typing import Any

from mypy.errorcodes import ErrorCode
from mypy.nodes import Context, MypyFile
from mypy.options import Options
from mypy.plugin import (
    AttributeContext,
    CheckerPluginInterface,
    FunctionContext,
    FunctionSigContext,
    MethodContext,
    MethodSigContext,
    Plugin,
)
from mypy.plugins.default import DefaultPlugin
from mypy.types import (
    FunctionLike,
    Instance,
    TupleType,
    Type,
    TypeAliasType,
    UnionType,
    get_proper_type,
)

#: The record classes. A class whose MRO holds one of them is a record class
#: too, so ``_Element`` gives the five element classes.
RECORD_CLASSES = frozenset(
    {
        "katra.system_model.SystemModel",
        "katra.system_model.ModelIndex",
        "katra.system_model._Element",
        "katra.system_model.Assumption",
        "katra.system_model.CapabilityStatement",
        "katra.system_model.BoundaryCrossing",
        "katra.assertions.AssertionCatalog",
        "katra.assertions.AssertionRecord",
        "katra.assertions.Assertion",
    }
)

#: The modules that read the records by design (ADR 0179, section 4): the
#: record modules, the validity gate, the writers, the stores, the readers
#: that the adapter calls, and the adapter.
BOUNDARY = frozenset(
    {
        "katra.analysis",
        "katra.answer_state",
        "katra.assertions",
        "katra.capability_reader",
        "katra.diagram_model",
        "katra.evidence",
        "katra.extraction_gate",
        "katra.fact_writes",
        "katra.field_capabilities",
        "katra.graph",
        "katra.graph_api",
        "katra.jobs",
        "katra.links",
        "katra.merge",
        "katra.pipeline",
        "katra.protocol_defaults",
        "katra.report",
        "katra.system_model",
        "katra.tag_classification",
        "katra.validation",
    }
)

#: The modules of :data:`BOUNDARY` that only write the record or store it,
#: each with the functions and the classes at its top level that touch a
#: record (ADR 0184, section 1).
WRITERS: dict[str, tuple[str, ...]] = {
    "katra.answer_state": ("AnswerState", "QuestionSet", "question_set"),
    "katra.capability_reader": ("with_stated_capabilities",),
    "katra.graph": (
        "Analysis",
        "_model_marks",
        "_pause",
        "_resolve_assertions",
        "_section_model",
        "_section_models",
        "_session_round",
        "_stated_node_func",
        "assemble_report",
        "extract_callback",
        "fail_review",
        "held_assertions",
        "lane_callback",
        "merge_drafts",
        "park_catalog",
        "paused_at",
        "preparation_inputs",
        "prepare_analysis",
        "route_review",
        "typed_graph",
        "validate_extraction",
    ),
    "katra.jobs": ("Checkpoint",),
    "katra.links": (
        "_applied",
        "_link_issues",
        "_link_rows",
        "_linked",
        "_linked_by_sources",
        "_source_rows",
        "answer_losses",
        "answered_record",
        "apply_answers",
        "tried_losses",
    ),
    "katra.pipeline": ("_paused", "_seeded_state", "answered_state"),
    "katra.protocol_defaults": ("with_protocol_defaults",),
    "katra.report": ("Report",),
    "katra.tag_classification": ("with_tag_classification",),
}

#: The adapter class, which a consumer outside the boundary reads through the
#: protocol ``katra.graph_api.SystemGraph``.
ADAPTER = "katra.graph_api.RecordGraph"

#: Each function outside the boundary whose signature names :data:`ADAPTER`,
#: with the reason that ``SystemGraph`` does not serve it.
ADAPTER_SITES: dict[str, str] = {
    "katra.early_questions.early_questions": (
        "its cache key reads RecordGraph.record_texts, the JSON of the model and"
        " of the catalog, which SystemGraph does not give"
    ),
}

#: The modules under ``evals/`` that may read the record, by reason. Each other
#: module there reads the typed graph. An entry whose module reads no record
#: fails the run, so no entry stays that no read needs.
HARNESS_READERS: dict[str, frozenset[str]] = {
    "checks or scores the record itself, such as before the validity gate": frozenset(
        {
            "evals.adversarial.score",
            "evals.harness.delivery",
            "evals.harness.fact_trace",
            "evals.harness.modes",
            "evals.harness.promotion",
            "evals.harness.replay",
            "evals.harness.structural",
        }
    ),
    "builds or changes a record on purpose": frozenset(
        {
            "evals.bench.deterministic",
            "evals.harness.bundle",
            "evals.harness.early_answerers",
            "evals.harness.falsify",
            "evals.harness.reading_set",
            "evals.harness.rule_applicability",
            "evals.harness.shared_answers",
            "evals.harness.withheld",
            "evals.reference_facts",
        }
    ),
    "builds a record from a stored file": frozenset(
        {
            "evals.bench.load",
            "evals.critic_review.loading",
            "evals.harness.critic_replay",
            "evals.harness.descendants",
            "evals.harness.extraction_losses",
            "evals.harness.lane_replay",
            "evals.harness.reference",
            "evals.harness.stability",
            "evals.verify_corpus",
        }
    ),
    "gives a stored record, or its JSON, to code that takes the record": frozenset(
        {
            "evals.adversarial.runner",
            "evals.build_reading_exports",
            "evals.critic_review.__main__",
            "evals.critic_review.replay",
            "evals.harness.alignment",
            "evals.harness.early_policies",
            "evals.harness.early_rounds",
            "evals.harness.judge_replay",
            "evals.harness.run",
        }
    ),
}

#: Each module of :data:`HARNESS_READERS`.
HARNESS_MODULES = frozenset().union(*HARNESS_READERS.values())

#: The folders of the service, under the folder of the configuration file of
#: the run.
SERVICE = ("src/katra", "webapp")

#: The folders of the code that the rule covers.
SCOPE = (*SERVICE, "evals")

#: The classes that hold the facts of several scopes, or what a join of them
#: gives. The truth value of each one can say that a fact of some scope exists.
SCOPED_CLASSES = frozenset(
    {
        "katra.graph_api.AcrossScopes",
        "katra.graph_api.SettledFacts",
        "katra.scopes.ScopedStep",
        "katra.scopes.ScopeJoin",
        "katra.candidates.JoinedFacts",
    }
)

#: The class of a fact. ``katra.scopes`` decides on its scope, and
#: ``graph_scope_text`` spells it.
FACT = "katra.graph_api.Observation"

#: The classes whose ``facts`` is a lookup.
GRAPHS = frozenset({"katra.graph_api.SystemGraph", ADAPTER})

#: The members of :data:`GRAPHS` that give facts of every scope at once, and
#: not as an ``AcrossScopes``.
UNSCOPED_MEMBERS = frozenset(
    {"conflicts", "contradicted", "evidence", "observations", "relationships"}
)

#: Each definition of a **Framework Package** that reads one fact in each scope
#: through ``each_scope``, with the reason that it joins nothing. It holds one
#: lookup.
EACH_SCOPE_SITES: dict[str, str] = {
    "katra.frameworks.stride.rules._record_names_intermediary": (
        "a lead rests on one fact, the record attribution of one component"
    ),
    "katra.frameworks.stride.rules._stated_on_flow": (
        "a lead rests on one fact, a check that one flow lacks"
    ),
}

#: Each definition of a **Framework Package** that reads the steps of a join or
#: joins them, with the count of its lookups. ``JOINS`` of
#: ``tests/test_rule_joins.py`` holds the chains of each join.
JOIN_SITES: dict[str, int] = {
    "katra.frameworks.stride.rules._identifications": 1,
    "katra.frameworks.stride.rules._presents_a_credential": 2,
    "katra.frameworks.stride.rules._principal_absences": 1,
    "katra.frameworks.stride.rules._second_factor_stated_absent": 1,
}

#: The statements that define a name, as ``tests.source_tree.DEFINITIONS``
#: holds them. mypy loads this file by its path, so it does not import that
#: module, and a test holds the two equal.
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef

RECORD_BOUNDARY = ErrorCode(
    "record-boundary", "Read the stored record only in its boundary", "General"
)

SCOPE_BOUNDARY = ErrorCode(
    "scope-boundary", "Join the facts of several scopes with join_scopes", "General"
)


@cache
def _module_of(path: str, root: Path) -> str | None:
    """The dotted module of the file at ``path``, or ``None`` outside
    :data:`SCOPE` under ``root``."""
    held = Path(path).resolve()
    if not any(held.is_relative_to(root / folder) for folder in SCOPE):
        return None
    parts = held.relative_to(root).with_suffix("").parts
    parts = parts[1:] if parts[0] == "src" else parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


@cache
def _definitions(path: str) -> tuple[Definition, ...]:
    """Each definition at the top level of the file at ``path``."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return tuple(node for node in tree.body if isinstance(node, DEFINITIONS))


def _definition_at(path: str, line: int) -> Definition | None:
    """The definition at the top level of the file at ``path`` that holds
    ``line``. A nested function, a lambda and a method are in the lines of the
    definition that holds them."""
    return next(
        (
            node
            for node in _definitions(path)
            if node.lineno <= line <= (node.end_lineno or node.lineno)
        ),
        None,
    )


def lookups(definition: ast.AST) -> int:
    """The count of the attributes with the name ``facts`` in ``definition``.
    The lookup of a graph has this name. The ``facts`` of a Candidate counts
    too, and no listed definition reads one."""
    return sum(
        isinstance(node, ast.Attribute) and node.attr == "facts"
        for node in ast.walk(definition)
    )


def _held_class(type_: Type, classes: Collection[str]) -> str | None:
    """The class of ``type_`` whose MRO holds a class of ``classes``, or
    ``None``. The search goes into each member of a union, each item of a
    tuple, and each type argument, such as the ``SystemModel`` of
    ``list[SystemModel]``. It does not expand a type alias inside them."""
    proper = get_proper_type(type_)
    if isinstance(proper, UnionType | TupleType):
        parts: Sequence[Type] = proper.items
    elif isinstance(proper, Instance):
        if any(info.fullname in classes for info in proper.type.mro):
            return proper.type.fullname
        parts = proper.args
    else:
        parts = []
    found = (
        _held_class(part, classes)
        for part in parts
        if not isinstance(part, TypeAliasType)
    )
    return next(filter(None, found), None)


def outside_boundary(dotted: str) -> bool:
    """Whether the module, or the name in a module, ``dotted`` is in a
    package of :data:`SERVICE` and outside :data:`BOUNDARY`."""
    packages = {Path(folder).name for folder in SERVICE}
    return dotted.partition(".")[0] in packages and not any(
        dotted == module or dotted.startswith(f"{module}.") for module in BOUNDARY
    )


def _refuse(api: CheckerPluginInterface, context: Context, fault: str) -> None:
    api.fail(
        f"{fault} outside the boundary of the stored record (ADR 0179, section"
        " 4). Read the typed graph API, katra.graph_api.SystemGraph, instead",
        context,
        code=RECORD_BOUNDARY,
    )


def _holds(type_: Type | None, classes: Collection[str]) -> bool:
    return type_ is not None and _held_class(type_, classes) is not None


def _scope_fault(
    site: str, count: int, receiver: Type | None, name: str, result: Type
) -> str | None:
    """The fault of the read ``name`` of ``receiver``, or of the call of the
    function ``name`` where there is no receiver, in the definition ``site`` of
    a **Framework Package** that holds ``count`` lookups."""
    of_scoped = _holds(receiver, SCOPED_CLASSES)
    gives_scoped = _holds(result, SCOPED_CLASSES)
    if name in ("scope", "scope_key") and _holds(receiver, {FACT}):
        return f'A read of "{name}" of a fact'
    if name in UNSCOPED_MEMBERS and _holds(receiver, GRAPHS):
        return f'A read of "{name}", which gives facts of every scope'
    if of_scoped and name.startswith("_") and not name.startswith("__"):
        return f'A read of the private name "{name}"'
    if of_scoped and name == "each_scope" and site not in EACH_SCOPE_SITES:
        return f'"each_scope" in {site}, which is not in EACH_SCOPE_SITES'
    if not (of_scoped or gives_scoped):
        return None
    if site not in EACH_SCOPE_SITES and site not in JOIN_SITES:
        return (
            f'"{name}" handles facts of several scopes in {site}, which no table names'
        )
    if site in EACH_SCOPE_SITES and receiver is None:
        return f'"{name}" gives a second fact to {site}, which joins nothing'
    allowed = JOIN_SITES.get(site, 1)
    if _holds(receiver, GRAPHS) and count != allowed:
        return f"{site} holds {count} lookups, and its table gives {allowed}"
    return None


class RecordBoundary(Plugin):
    """Each hook runs the hook of mypy's ``DefaultPlugin`` for the name, and
    then checks the site."""

    def __init__(self, options: Options) -> None:
        super().__init__(options)
        self._default = DefaultPlugin(options)
        self._root = Path(options.config_file or ".").resolve().parent

    def set_modules(self, modules: dict[str, MypyFile]) -> None:
        super().set_modules(modules)
        self._default.set_modules(modules)

    def _allow_reads(self, file: MypyFile) -> None:
        """Give a module of :data:`HARNESS_READERS` an ignore of
        ``record-boundary`` on line 1, where :meth:`_check_read` puts each
        refusal of the module. Thus the reads of the module pass, and
        ``warn_unused_ignores`` refuses the ignore of a module that has no
        read. mypy names the code in that error only where the ignore holds
        more than one, so the ignore holds the code two times."""
        held = file.ignored_lines.get(1, [])
        if file.fullname in HARNESS_MODULES and RECORD_BOUNDARY.code not in held:
            file.ignored_lines[1] = [*held, *[RECORD_BOUNDARY.code] * 2]

    def get_additional_deps(self, file: MypyFile) -> list[tuple[int, str, int]]:
        """mypy calls this hook for each file that is new or changed. For a
        cached module whose import changed, it parses the file again and does
        not call the hook, so :meth:`_check_read` gives the ignore too. Such a
        run does not refuse the stale entry of a module that holds no attribute
        read and no call. A run on a cold cache, as in CI, refuses it."""
        self._allow_reads(file)
        return self._default.get_additional_deps(file)

    def _covers(self, api: CheckerPluginInterface, context: Context) -> bool:
        """Whether the rule covers the site ``context``: each module under
        ``evals/``, a module of :data:`SERVICE` outside the boundary, or a
        module of :data:`WRITERS` outside the definitions that the table
        names."""
        module = _module_of(api.path, self._root)
        if module in WRITERS:
            held = _definition_at(api.path, context.line)
            return held is None or held.name not in WRITERS[module]
        return module is not None and (
            module.partition(".")[0] == "evals" or outside_boundary(module)
        )

    def _check_read(
        self,
        api: CheckerPluginInterface,
        context: Context,
        receiver: Type | None,
        name: str,
        result: Type,
    ) -> None:
        """Refuse the read ``name`` of ``receiver`` where ``receiver`` is a
        record, or where the read gives the record ``result``. Refuse it too
        where :func:`_scope_fault` finds a fault in a **Framework Package**."""
        self._check_scopes(api, context, receiver, name, result)
        if not self._covers(api, context):
            return
        module = _module_of(api.path, self._root)
        file = (self._modules or {}).get(module or "")
        if file and module in HARNESS_MODULES:
            self._allow_reads(file)
            context = Context(line=1)
        if receiver is not None and (held := _held_class(receiver, RECORD_CLASSES)):
            _refuse(api, context, f'A read of "{name}" of a {held}')
        elif held := _held_class(result, RECORD_CLASSES):
            _refuse(api, context, f'"{name}" gives a {held}')

    def _check_scopes(
        self,
        api: CheckerPluginInterface,
        context: Context,
        receiver: Type | None,
        name: str,
        result: Type,
    ) -> None:
        module = _module_of(api.path, self._root)
        if module is None or not f"{module}.".startswith("katra.frameworks."):
            return
        held = _definition_at(api.path, context.line)
        site = f"{module}.{held.name}" if held else module
        count = lookups(held) if held else 0
        if fault := _scope_fault(site, count, receiver, name, result):
            api.fail(
                f"{fault}. Join facts with katra.scopes.join_scopes. A new join"
                " needs a row in JOIN_SITES of tests/record_boundary_plugin.py and"
                " in JOINS of tests/test_rule_joins.py (ADR 0034)",
                context,
                code=SCOPE_BOUNDARY,
            )

    def get_attribute_hook(
        self, fullname: str
    ) -> Callable[[AttributeContext], Type] | None:
        default = self._default.get_attribute_hook(fullname)
        name = fullname.rpartition(".")[2]

        def hook(ctx: AttributeContext) -> Type:
            result = default(ctx) if default else ctx.default_attr_type
            self._check_read(ctx.api, ctx.context, ctx.type, name, result)
            return result

        return hook

    def get_method_hook(self, fullname: str) -> Callable[[MethodContext], Type] | None:
        default = self._default.get_method_hook(fullname)
        name = fullname.rpartition(".")[2]

        def hook(ctx: MethodContext) -> Type:
            result = default(ctx) if default else ctx.default_return_type
            self._check_read(ctx.api, ctx.context, ctx.type, name, result)
            return result

        return hook

    def get_function_hook(
        self, fullname: str
    ) -> Callable[[FunctionContext], Type] | None:
        default = self._default.get_function_hook(fullname)

        def hook(ctx: FunctionContext) -> Type:
            result = default(ctx) if default else ctx.default_return_type
            self._check_read(ctx.api, ctx.context, None, fullname, result)
            return result

        return hook

    def get_method_signature_hook(
        self, fullname: str
    ) -> Callable[[MethodSigContext], FunctionLike] | None:
        default = self._default.get_method_signature_hook(fullname)
        if not outside_boundary(fullname):
            return default
        return partial(_check_signature, fullname, default)

    def get_function_signature_hook(
        self, fullname: str
    ) -> Callable[[FunctionSigContext], FunctionLike] | None:
        default = self._default.get_function_signature_hook(fullname)
        if not outside_boundary(fullname):
            return default
        return partial(_check_signature, fullname, default)


def _check_signature(
    fullname: str,
    default: Callable[[Any], FunctionLike] | None,
    ctx: MethodSigContext | FunctionSigContext,
) -> FunctionLike:
    """Refuse a call of the consumer ``fullname`` whose signature names
    :data:`ADAPTER`, except a site of :data:`ADAPTER_SITES`. The refusal is at
    the call, in the file of the caller."""
    signature = default(ctx) if default else ctx.default_signature
    types = [
        type_ for item in signature.items for type_ in (*item.arg_types, item.ret_type)
    ]
    if fullname not in ADAPTER_SITES and any(
        _held_class(type_, {ADAPTER}) for type_ in types
    ):
        _refuse(ctx.api, ctx.context, f'"{fullname}" names {ADAPTER} in its signature')
    return signature


def plugin(version: str) -> type[Plugin]:
    """The entry point that mypy calls."""
    return RecordBoundary
