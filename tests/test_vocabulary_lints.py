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

## A part of a closed set is a type

Some constants name part of a vocabulary on purpose: the terminal job statuses,
the labels a rule is graded on, the entries that end in a catalog. Such a
constant is annotated with the ``Literal`` of its part, which sits beside the
whole set, so the pair check holds the constant to its part. Each part is a row of
:data:`PARTS`, and :func:`test_each_part_lies_in_its_set` holds it to its set.
No set is composed of its parts: a member added to such a part would join the
set with no check.

A constant of ``evals`` or ``webapp`` that names part of a vocabulary declares
it in :data:`PARTIAL` with the reason, stated as a property of the subset
rather than as its name. :func:`test_no_declaration_outlives_its_subset` refuses
an entry whose constant has since grown to the whole vocabulary, so the table
cannot rot into coverage it no longer provides.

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

The closed-set sweep leaves out :data:`~tests.source_tree.EXPERIMENTS_LEFT_OUT`.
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
from typing import Any, Literal, Union, get_args, get_origin

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    declared_subset,
    imports,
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

#: A constant that names part of its vocabulary on purpose, and why.
#:
#: **The reason is a property of the subset**, never its name, so it answers for
#: a member nobody has added yet. An entry here is a declaration and not a
#: suppression: the constant still has to stay a subset, which
#: :func:`test_no_declaration_outlives_its_subset` checks.
PARTIAL: dict[tuple[str, str], str] = {
    ("evals.harness.ledger", "JOINING"): (
        "the types of a correspondence in which the earlier occurrences answer"
        " for the later ones; a group that pairs nothing joins nothing"
    ),
    ("webapp.settings_page", "SAMPLING_UNSET"): (
        "the params whose loader schema allows null; a test holds the keys to them"
    ),
    ("webapp.oidc_login", "OIDC_PURPOSES"): (
        "the login purposes that end at the OIDC callback, which leaves out"
        " each purpose that a passkey response or the setup ends"
    ),
    ("evals.harness.delivery", "VALUE_KEEPING_FATES"): (
        "the replay fates that keep the signed value, which leaves out a wrong"
        " value and a rescoped row"
    ),
    ("evals.harness.delivery", "LANE_INPUT"): (
        "the stages that are the lane input itself: the captured shared keys"
        " and candidates, which a place fact reaches after the catalog and the"
        " projected model"
    ),
    ("evals.harness.delivery", "GRAPH_STAGES"): (
        "the stages that read a graph field, which a row that reaches none skips"
    ),
    ("evals.experiments.QA-2026-11-02-05.control_ballot", "CONTROL_CHECKS"): (
        "the checks of the item 4 comparison arm, which has no spoofing runs"
    ),
    ("evals.harness.critic_replay", "NO_VERDICT_SIDES"): (
        "the archived sides that hold no verdict status, which leaves out each"
        " status a replay can agree with"
    ),
    ("evals.harness.replay", "WRONG_STAGES"): (
        "the stages of a wrong fact whose raw value was read, which leaves out"
        " a right fact and a fact with no raw value"
    ),
    ("evals.harness.losses", "SILENT"): (
        "the causes that name no draft and no proposal at the reference's"
        " place, which leaves out each cause that names one"
    ),
    ("evals.harness.bundle", "KEPT_WHEN_FAILED"): (
        "the case files a failed case may carry, which a report and the files"
        " written beside a report are not"
    ),
    ("evals.harness.calibration", "SCORED_LABELS"): (
        "the labels carrying an answer an identity rule can be graded against;"
        " a disposition states why a pair is unscorable and stays out of the"
        " denominator"
    ),
    ("evals.harness.sitting", "DONE_STATES"): (
        "the states a row needs nothing more in, so a state that still waits on"
        " its reader is absent by construction"
    ),
    ("evals.verify_corpus", "UNMEASURED_LANES"): (
        "the packages holding a lane no case exercises, which a package whose"
        " every lane is exercised does not appear in"
    ),
    ("evals.harness.applicability", "APPLIES"): (
        "the verdicts that assert a requirement applies, so the verdict that "
        "rules it out is absent by construction"
    ),
    ("evals.harness.certify", "_FLOAT_PARAMS"): (
        "the sampling params a sweep re-pins as a float, so a param of another "
        "type or outside promotion is absent by construction"
    ),
    ("evals.harness.certify", "_INT_PARAMS"): (
        "the sampling params a sweep re-pins as an integer, so a param of "
        "another type or outside promotion is absent by construction"
    ),
    ("evals.harness.certify", "_STR_PARAMS"): (
        "the sampling params a sweep re-pins as a string, so a param of another "
        "type or outside promotion is absent by construction"
    ),
    ("evals.harness.certify", "_NOT_PROMOTABLE"): (
        "the sampling params that record a property of the deployment, so a "
        "decoding value a sweep can tune is absent by construction"
    ),
    ("evals.harness.modes", "REPORTING_MODES"): (
        "the modes whose graph ends in a report, so a mode that stops at "
        "extraction or at the catalog is absent by construction"
    ),
    ("evals.harness.modes", "EXTRACTING_MODES"): (
        "the modes whose graph runs extract and so keeps an emission, so a mode"
        " whose graph does not run extract is absent by construction"
    ),
    ("evals.harness.modes", "_DEGRADED"): (
        "the projection reasons that degrade a value, so a reason that carries"
        " the catalog's own answer, an absence or an unknown included, is"
        " absent by construction"
    ),
    ("evals.harness.near_misses", "ASKABLE"): (
        "the vote statuses a displaced draft may carry and still be asked "
        "about, so the status of a draft a person refused is absent by "
        "construction"
    ),
    ("evals.harness.replay", "LOSSES"): (
        "the fates a prompt change can aim at, so a fate that found the"
        " reference, or that falls on a zone no producer need draw, is absent"
        " by construction"
    ),
    ("evals.harness.replay", "ROW_LOSSES"): (
        "the row fates a prompt change can aim at, so a fate that keeps the"
        " fact, spells it another way, or records a row no producer should"
        " write is absent by construction"
    ),
    ("evals.harness.replay", "BIND_LOSSES"): (
        "the fates that lose a binding, so a fate that binds the row, falls on"
        " a subject no graph decides, or refuses the row for a reason that is"
        " not a binding is absent by construction"
    ),
    ("evals.harness.replay", "ROUTES_OF"): (
        "the modes a replay can place on an arm, so a mode whose sweep keeps"
        " only a report, which a replay does not read, is absent by"
        " construction"
    ),
    ("evals.harness.applicability", "EVIDENCE_FOR_DISPOSITION"): (
        "the dispositions that ask for a kind of evidence, so a disposition"
        " that asks for no evidence is absent by construction"
    ),
    ("evals.harness.modes", "NAMED_TYPES"): (
        "the element types whose name the submitter's text holds, so a type"
        " whose name the model coins is absent by construction"
    ),
    ("evals.harness.replay", "KEEPS"): (
        "the modes whose sweep keeps an emission or a catalog a replay reads, "
        "so a mode that keeps only reports is absent by construction"
    ),
    ("evals.harness.attribution", "STAGE_FOR_OBSERVED"): (
        "the observation kinds that charge a wrong routing of an applied"
        " requirement to a stage, so a kind the matrix also counts as missed,"
        " or that says nothing, is absent by construction"
    ),
    ("evals.harness.modes", "STATE_REDUCED"): (
        "the scored attributes whose comparison reads a state, so an attribute"
        " compared by its value is absent by construction"
    ),
}


def _annotated_vocabularies() -> list[tuple[Path, str, str]]:
    """Every ``NAME: container[TheType, ...]`` at a module's top level.

    Read off the annotation rather than named, so the pair a module grows
    tomorrow is covered with no edit here.
    """
    found: list[tuple[Path, str, str]] = []
    for path in source_files(*PYTHON):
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
                found.append((path, node.target.id, name))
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


def _pairs() -> list[tuple[str, str, str, frozenset[object], frozenset[object]]]:
    """Each annotated constant beside the members its type declares.

    Resolved by importing, because the type may be declared in another module
    and an alias is still the same vocabulary. A union of ``Literal`` types,
    such as one vocabulary composed from two, declares the members of all of
    them. A pair whose type is neither is not one of these and is dropped here.
    """
    resolved = []
    for path, constant, type_name in _annotated_vocabularies():
        dotted = module_name(path)
        module = _module(path)
        vocabulary = _resolved(module, type_name)
        if not hasattr(module, constant) or vocabulary is None:
            continue
        members = _literal_members(vocabulary)
        if members is None:
            continue
        resolved.append(
            (
                dotted,
                constant,
                type_name,
                frozenset(getattr(module, constant)),
                frozenset(members),
            )
        )
    return resolved


PAIRS = _pairs()

#: Each constant annotated with a vocabulary, by module and name.
ANNOTATED = {(module, constant) for module, constant, *_ in PAIRS}


def test_the_sweep_finds_something():
    """Guards the guard: an empty discovery reads exactly like a clean tree."""
    assert len(PAIRS) > 20, (
        f"only {len(PAIRS)} annotated vocabularies found, so the check below"
        " is close to vacuous. The annotation shape it reads has probably moved."
    )


@pytest.mark.parametrize(
    "module,constant,type_name,have,want",
    PAIRS,
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_constant_enumerates_the_type_it_is_annotated_with(
    module, constant, type_name, have, want
):
    """The constant and its type name the same members, or the subset says why."""
    if have == want:
        return

    reason = PARTIAL.get((module, constant))
    assert reason and have < want, (
        f"{module}.{constant} is annotated with {type_name} and does not"
        f" enumerate it: missing {sorted(want - have)},"
        f" extra {sorted(have - want)}. Either add the member, derive the"
        f" constant with get_args({type_name}), or annotate it with the Literal"
        " of its part beside its set and add a row of PARTS. A constant of"
        " evals or webapp may declare the subset in PARTIAL with its reason."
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


def test_no_declaration_outlives_its_subset():
    """A declared subset that has grown to the whole vocabulary answers nothing.

    The reason it carries is what a later reader trusts, and a constant that now
    enumerates its type has stopped being the thing that reason describes.
    """
    whole = {
        (module, constant) for module, constant, _, have, want in PAIRS if have == want
    }
    stale = sorted(key for key in PARTIAL if key in whole)

    assert not stale, (
        f"these are declared partial and now enumerate their whole type:"
        f" {stale}. Delete the PARTIAL entry."
    )


#: Each part of a closed set, which sits beside its set: the set, its parts,
#: and whether the parts split the set. No set is composed of its parts, so a
#: member added to a part that its set does not hold fails here.
PARTS: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("katra.account_model.Role", ("katra.account_model.AdminRole",), False),
    ("katra.actions.ActionVerb", ("katra.actions.OnPathVerb",), False),
    (
        "katra.analysis.ControlAttribute",
        ("katra.analysis.MechanismAttribute", "katra.analysis.EncryptionAttribute"),
        False,
    ),
    ("katra.assertions.Assessment", ("katra.assertions.RejectingAssessment",), False),
    (
        "katra.assertions.CatalogIssueCode",
        (
            "katra.assertions.CatalogRefusal",
            "katra.assertions.GateRefusal",
            "katra.assertions.LinkRefusal",
            "katra.assertions.AnswerIssue",
            "katra.assertions.SectionIssue",
        ),
        False,
    ),
    (
        "katra.assertions.PredicateName",
        (
            "katra.assertions.ExtractedPredicate",
            "katra.assertions.PairedPredicate",
            "katra.assertions.RelationshipPredicate",
        ),
        False,
    ),
    (
        "katra.assertions.ProjectionReason",
        ("katra.assertions.SettlingReason", "katra.assertions.QualifyingReason"),
        False,
    ),
    (
        "katra.assertions.SubjectType",
        ("katra.assertions.AskedSubjectType", "katra.assertions.ElementSubjectType"),
        False,
    ),
    ("katra.authorization.Family", ("katra.authorization.DeploymentFamily",), False),
    (
        "katra.authorization.PresentedCredential",
        ("katra.authorization.ExemptCredential",),
        False,
    ),
    (
        "katra.claims.GroundKind",
        ("katra.claims.AssertionGround", "katra.claims.ConditionalGround"),
        False,
    ),
    ("katra.claims.Spelling", ("katra.claims.CriticSpelling",), False),
    ("katra.claims.UnreconciledKind", ("katra.claims.SettledKind",), False),
    (
        "katra.frameworks.PreconditionResult",
        ("katra.frameworks.StoppingResult",),
        False,
    ),
    (
        "katra.frameworks.stride.record.StrideCategory",
        ("katra.frameworks.stride.record.PathCategory",),
        False,
    ),
    (
        "katra.graph.Entry",
        (
            "katra.graph.CataloguingEntry",
            "katra.graph.ExtractingEntry",
            "katra.graph.ReadingEntry",
        ),
        False,
    ),
    ("katra.graph.SharedNode", ("katra.graph.ModelNode",), False),
    ("katra.host_needs.Need", ("katra.host_needs.DecoderBuildNeed",), False),
    (
        "katra.jobs.JobStatus",
        ("katra.jobs.InFlightStatus", "katra.jobs.TerminalStatus"),
        True,
    ),
    ("katra.jobs.TerminalStatus", ("katra.jobs.NoResultStatus",), False),
    ("katra.jobs.RunFailureKind", ("katra.jobs.ReviewFailureKind",), False),
    ("katra.rate_limit.LimitedRoute", ("katra.rate_limit.CredentialRoute",), False),
    (
        "katra.sampling.SamplingParam",
        ("katra.sampling.RequestParam", "katra.sampling.FormatParam"),
        True,
    ),
    ("katra.sampling.SamplingParam", ("katra.sampling.OfferedParam",), False),
    ("katra.sampling.RequestParam", ("katra.sampling.OfferedRequestParam",), False),
    (
        "katra.sandbox.SystemCall",
        (
            "katra.sandbox.AllowedCall",
            "katra.sandbox.DeniedCall",
            "katra.sandbox.TargetCall",
            "katra.sandbox.CommandCall",
            "katra.sandbox.OpenCall",
        ),
        False,
    ),
    ("katra.sources.SourceKind", ("katra.sources.UploadKind",), False),
    (
        "katra.system_model.BoundaryKind",
        (
            "katra.system_model.AuthorityBoundaryKind",
            "katra.system_model.PartyBoundaryKind",
        ),
        False,
    ),
    ("katra.system_model.ElementGroup", ("katra.system_model.ZonedGroup",), False),
    (
        "katra.system_model.ElementPrefix",
        ("katra.system_model.ZonedPrefix", "katra.system_model.RosterPrefix"),
        False,
    ),
    (
        "katra.system_model.ElementSourceField",
        ("katra.system_model.CheckedQuoteField",),
        False,
    ),
    (
        "katra.validation.IssueCode",
        ("katra.validation.DiagramCode", "katra.validation.RenamingCode"),
        False,
    ),
    ("katra.vendors.SourceVendor", ("katra.vendors.VertexPublisher",), False),
    ("katra.claims.RejectionStep", ("katra.claims.UnitRuling",), False),
    ("katra.assertions.ProjectionReason", ("katra.assertions.UniversalTerm",), False),
    ("katra.claims.SeverityLevel", ("katra.claims.Rating",), False),
    ("katra.merge.OwnRuleField", ("katra.merge.ProseField",), False),
    (
        "evals.harness.falsify.ProbeName",
        ("evals.harness.falsify.CriticalProbe",),
        False,
    ),
    (
        "evals.harness.reading_set.ReadingKind",
        ("evals.harness.reading_set.GatedKind",),
        False,
    ),
    ("evals.harness.replay.RowFate", ("evals.harness.replay.AnsweredFate",), False),
)


def _alias(dotted: str) -> tuple[object, ast.expr]:
    """The ``Literal`` that ``dotted``, such as ``katra.jobs.JobStatus``,
    names, and the expression of its definition."""
    module, _, name = dotted.rpartition(".")
    loaded = importlib.import_module(module)
    for node in parse(Path(str(loaded.__file__))).body:
        match node:
            case ast.Assign(targets=[ast.Name(id=found)], value=value) if found == name:
                return getattr(loaded, name), value
    raise LookupError(dotted)


def _composed_of(dotted: str) -> set[str]:
    """The names that the definition of ``dotted`` reads, through each alias
    of its own module that it reads in turn, by their last part."""
    module = dotted.rpartition(".")[0]
    read: set[str] = set()
    waiting = [dotted]
    while waiting:
        try:
            _, definition = _alias(waiting.pop())
        except LookupError:
            continue
        for one in ast.walk(definition):
            name = one.id if isinstance(one, ast.Name) else getattr(one, "attr", None)
            if name and name not in read:
                read.add(name)
                waiting.append(f"{module}.{name}")
    return read


def test_each_part_lies_in_its_set():
    """Each part names fewer members than its set, and none outside it, and
    the definition of the set does not name it. Parts that split their set
    name each member of it once."""
    wrong = []
    for whole, parts, split in PARTS:
        kind, _ = _alias(whole)
        members = sorted(_literal_members(kind) or ())
        names = _composed_of(whole)
        named = []
        for part in parts:
            one = list(_literal_members(_alias(part)[0]) or ())
            named.append(one)
            if not one or not set(one) < set(members):
                wrong.append((part, sorted(set(one) - set(members)) or "no part"))
            if part.rpartition(".")[2] in names:
                wrong.append((part, f"composes {whole}"))
        if split and sorted(member for one in named for member in one) != members:
            wrong.append((parts, "no split of the set"))

    assert not wrong, f"these parts do not lie in their set: {wrong}"


def _literal_aliases(
    module: str, tree: ast.Module
) -> dict[str, tuple[frozenset[object], set[str]]]:
    """The members of each module-level ``Literal`` alias of ``tree``, and
    the names that its definition reads through the aliases of its module, by
    its name."""
    found = [
        node.targets[0].id
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Subscript)
        and ast.unparse(node.value.value) == "Literal"
    ]
    loaded = importlib.import_module(module) if found else None
    return {
        name: (
            frozenset(get_args(getattr(loaded, name))),
            _composed_of(f"{module}.{name}"),
        )
        for name in found
    }


def test_each_part_beside_its_set_has_a_row():
    """A ``Literal`` that annotates a paired constant and whose members lie in
    another ``Literal`` of its own module is a part, and a row of
    :data:`PARTS` names it, unless that other ``Literal`` is composed of it."""
    annotating = {type_name.rpartition(".")[2] for *_, type_name, _, _ in PAIRS}
    rowed = {part for _, parts, _ in PARTS for part in parts}
    unrowed = []
    for module, tree in TREES:
        if module.startswith(".") or not any(
            isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", None) in annotating
            for node in tree.body
        ):
            continue
        aliases = _literal_aliases(module, tree)
        unrowed += [
            f"{module}.{name}"
            for name, (members, _) in aliases.items()
            if name in annotating
            and f"{module}.{name}" not in rowed
            and any(
                members < others and name not in reads
                for others, reads in aliases.values()
            )
        ]

    assert not unrowed, (
        f"{sorted(unrowed)} are parts of a set and no PARTS row names them"
    )


def test_every_declaration_names_a_constant_that_exists():
    """A declaration for a constant nobody discovers is coverage that checks
    nothing, and a constant of ``src/katra`` states its part as a type."""
    unknown = sorted(key for key in PARTIAL if key not in ANNOTATED)
    typed = sorted(key for key in PARTIAL if key[0].startswith("katra."))

    assert not typed, f"{typed} are in src/katra; state each part as a type in PARTS"

    assert not unknown, (
        f"PARTIAL names {unknown}, which this sweep does not find. The constant"
        " was renamed, moved, or lost its annotation."
    )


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


_PATHS = {
    module_name(path): path
    for path in declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)
}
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
