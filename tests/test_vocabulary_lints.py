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
the labels a rule is graded on, the entries that end in a catalog. Those are
declared in :data:`PARTIAL` with the reason, stated as a property of the subset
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
not asked. Two tables hold the exceptions, each with a reason:

- :data:`OPEN`: a set whose members come from data, a registry or user input,
  or whose source the lint cannot decide, such as a fixed list that filters
  free text, file names, provider errors or corpus data;
- :data:`PARTIAL`: a set that names part of its ``Literal``.

The closed-set sweep leaves out :data:`~tests.source_tree.EXPERIMENTS_LEFT_OUT`.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import re
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from enum import Enum
from pathlib import Path
from types import ModuleType, UnionType
from typing import Literal, Union, get_args, get_origin

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PYTHON,
    SHORTEST_REASON,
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
    ("katra.frameworks.stride.rules", "_PATH_LANES"): (
        "the lanes whose threat can land on a path through an element in no"
        " trust boundary; a path gives reach, and reach alone is not a higher"
        " privilege, so elevation of privilege is not one, and a path gives"
        " denial of service no resource that the flows do not already show"
    ),
    ("katra.graph_api", "RELATIONSHIPS"): (
        "the relationship predicates of ADR 0181: each reference predicate,"
        " authorization-grant and credential-custody; another predicate states"
        " a fact of its subject and connects it to nothing"
    ),
    ("katra.mermaid", "_NODE_SHAPES"): (
        "the node types of the elements that a diagram draws as a node; a data"
        " flow is an edge and a trust boundary is a subgraph"
    ),
    ("katra.host_needs", "DECODER_BUILD_NEEDS"): (
        "the needs of a build of the image decoder; the kernel is a need of"
        " each decoder, and Node and npm are needs of the diagram reader"
    ),
    ("katra.system_model", "ZONED_GROUPS"): (
        "the groups of the elements that a data flow runs between; a data"
        " flow and a trust boundary are no such element"
    ),
    ("katra.merge", "_ROSTER_CLASSES"): (
        "the element types of the join's roster; a flow is in no roster,"
        " because its ID follows its endpoints"
    ),
    ("katra.jobs", "REVIEW_FAILURE_KINDS"): (
        "the run failures of a review, which name a framework and a node; a"
        " deadline names neither"
    ),
    ("katra.claims", "REFERENCE_SHAPES"): (
        "the spellings that a critic writes; no critic names a capability, so"
        " the capability field stays off the schema that a critic receives"
    ),
    ("katra.vendor_access", "_VERTEX_COUNTS"): (
        "the source vendors whose models the Vertex AI row serves; the parity"
        " test holds the keys to the makers of that row"
    ),
    ("webapp.settings_page", "SAMPLING_UNSET"): (
        "the params whose loader schema allows null; a test holds the keys to them"
    ),
    ("katra.sampling", "GATE_NAMES"): (
        "the params that a request carries; the params that choose how the"
        " schema is sent are not request params, and the format ladder checks"
        " them"
    ),
    ("katra.sandbox", "READER_DENIED"): (
        "the system calls that the reader's filter refuses outright; the filter"
        " reads clone, each call of PROCESS_TARGETS, fcntl, ioctl, prctl, open"
        " and openat by an argument"
    ),
    ("katra.sandbox", "_OPEN_FLAGS"): (
        "the system calls that open a file by its path with flags in an"
        " argument that the filter reads; openat2 holds its flags in a struct"
        " that the filter cannot read"
    ),
    ("katra.sandbox", "DECODER_ALLOWED"): (
        "the system calls that the decoder makes, which its filter lets"
        " through; the filter refuses each other call"
    ),
    ("katra.sandbox", "_REFUSED_COMMANDS"): (
        "the system calls whose refused commands act on another process or"
        " change a file; each other call that the filter reads takes no such"
        " command"
    ),
    ("katra.sandbox", "PROCESS_TARGETS"): (
        "the system calls that name the process that they act on by an argument"
        " that the filter reads; each other call that the filter reads makes a"
        " socket, a process, a namespace or a mount, names its target where the"
        " filter cannot read it, sets the owner of a file's signals, or opens,"
        " makes, changes or deletes a file"
    ),
    ("katra.graph", "_SHARED_TIER_NODES"): (
        "the shared nodes that call a model; every other shared node runs code"
        " only and has no tier"
    ),
    ("katra.authorization", "SAME_ORIGIN_EXEMPT"): (
        "the credentials that a provider or a machine client sends and that"
        " a browser does not attach by itself, which leaves out each"
        " credential that a browser page presents"
    ),
    ("webapp.oidc_login", "OIDC_PURPOSES"): (
        "the login purposes that end at the OIDC callback, which leaves out"
        " each purpose that a passkey response or the setup ends"
    ),
    ("katra.jobs", "RESTART_FAILURES"): (
        "the statuses that the restart scan fails, which leaves out each status"
        " that it keeps"
    ),
    ("katra.authorization", "_ADMIN"): (
        "the roles that hold an administrative permission, which leaves out member"
    ),
    ("katra.authorization", "PASSKEY_SOURCE_OFF_ROLES"): (
        "the roles that hold identity_sources.change, which leaves out each"
        " role that cannot change an identity source"
    ),
    ("katra.authorization", "UNRESTRICTED_ROLES"): (
        "the roles that hold framework_restrictions.change, which leaves out"
        " each role that a restriction applies to"
    ),
    ("katra.authorization", "GUARDED_ROLES"): (
        "the roles that hold accounts.role.change, which leaves out each role"
        " that cannot change the role of an account"
    ),
    ("katra.api", "_LINK_ROUTES"): (
        "the limiter rows of a refused token and a refused Link Code, which"
        " leaves out the rows of a login start and of an access refusal"
    ),
    ("katra.authorization", "DEPLOYMENT_FAMILIES"): (
        "the families whose routes need the Deployment, which leaves out each"
        " family whose routes read only the store"
    ),
    ("katra.authorization", "AWAITING_ROUTES"): (
        "the recent-login permissions that no route checks, which"
        " leaves out each permission that a route checks"
    ),
    ("katra.links", "_PAIRED_PREDICATES"): (
        "the predicates of a stated pair whose rows can disagree across"
        " predicates, which leaves out every unpaired predicate"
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
    ("katra.assertions", "_ASKED_SUBJECTS"): (
        "the subject types of the elements an owner is asked about, which are"
        " a component and a flow and never a principal, a credential or a zone"
    ),
    ("katra.assertions", "EXTRACTED"): (
        "the predicates the assertion pass extracts, which leaves out each"
        " predicate whose extraction is off (ADR 0117)"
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
    ("katra.answer_forms", "CONTROL_SUGGESTIONS"): (
        "the control attributes answered in free text, so an attribute with a"
        " closed set of values is absent by construction"
    ),
    ("katra.claims", "ARCHIVED_UNRECONCILED_KINDS"): (
        "the kinds only archived reports carry, which is fewer than the kinds"
        " a live review writes"
    ),
    ("katra.claims", "SETTLED_UNRECONCILED_KINDS"): (
        "the kinds code settles without a re-ask, which is fewer than the kinds"
        " a review writes"
    ),
    ("katra.frameworks.stride.record", "POSITION_OF_VERB"): (
        "the verbs whose definition fixes the attacker position, which is fewer"
        " than the verbs, because most verbs leave it to the agent"
    ),
    ("katra.graph", "CATALOGUING_ENTRIES"): (
        "the entries whose graph ends in a resolved catalog, which is fewer"
        " than the entries that exist"
    ),
    ("katra.graph", "EXTRACTING_ENTRIES"): (
        "the entries that extract a model, which an entry starting after"
        " extraction does not"
    ),
    ("katra.graph", "READING_ENTRIES"): (
        "the entries that extract a model and pass it on, which an entry that"
        " stops at extraction or starts after it does not"
    ),
    ("katra.graph", "PREPARING_ENTRIES"): (
        "the entries that reach the routing half, which an entry stopping"
        " before it does not"
    ),
    ("katra.sources", "KIND_FORMATS"): (
        "the kinds that an upload allows, so a kind that only the page or the"
        " service writes is absent by construction"
    ),
    ("katra.jobs", "TERMINAL_STATUSES"): (
        "the statuses a job stops in, so a status it passes through is absent"
        " by construction"
    ),
    ("katra.jobs", "NON_LOCKING_STATUSES"): (
        "the statuses a resumed job ends in without a report, so every status"
        " that runs or ends in one is absent by construction"
    ),
    ("katra.validation", "DIAGRAM_CODES"): (
        "the codes the rules that read a diagram's structure or a reading"
        " write, which is fewer than the codes every gate rule writes"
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
    ("katra.assertions", "SECTION_ISSUES"): (
        "the codes of the assertion pass of a job in sections, about rows the"
        " catalog does not hold, so a code that refuses a row is absent by"
        " construction"
    ),
    ("katra.assertions", "ANSWER_ISSUES"): (
        "the codes a submitter's answer draws when it places nothing, so a code"
        " that refuses a row, or that a row draws whatever the answers, is"
        " absent by construction"
    ),
    ("katra.assertions", "CATALOG_REFUSALS"): (
        "the codes that refuse a whole catalog, so a code that refuses one row "
        "of it is absent by construction"
    ),
    ("katra.assertions", "GATE_REFUSALS"): (
        "the codes that refuse a row or a whole catalog, so a code whose row"
        " stands, whose row an answer replaces, or that a submitter's answer"
        " draws, is absent by construction"
    ),
    ("katra.basis", "IN_SCOPE"): (
        "the control attributes the diagnostic measures, so an attribute that"
        " is declared out of scope, or not declared, is absent by construction"
    ),
    ("katra.claims", "CONDITIONAL_GROUNDS"): (
        "the ground kinds that say a fact is unstated, so a ground that states "
        "a fact or its absence is absent by construction"
    ),
    ("katra.claims", "ASSERTION_GROUNDS"): (
        "the ground kinds whose reference is a row of the assertion catalog, so"
        " a ground whose reference is not a catalog row is absent by"
        " construction"
    ),
    ("katra.open_facts", "_ATTRIBUTE_QUESTIONS"): (
        "the control attributes whose plain question reads badly, so an "
        "attribute whose plain question reads well is absent by construction"
    ),
    ("katra.frameworks.stride.rules", "ENTERED_ZONE_KINDS"): (
        "the boundary kinds that a crossing enters to transfer authority, so a"
        " kind that is no authority boundary is absent by construction"
    ),
    ("katra.frameworks.stride.rules", "LEFT_ZONE_KINDS"): (
        "the boundary kinds that separate parties rather than authority levels,"
        " so a kind that separates authority levels within one party, or that is"
        " no authority boundary, is absent by construction"
    ),
    ("katra.sampling", "OFFERED_PARAMS"): (
        "the sampling params an environment variable may override, so a "
        "reserved or a forbidden param is absent by construction"
    ),
    ("katra.validation", "CITATION_FIELDS"): (
        "the source fields the gate checks against the job's sources, so a"
        " field that is never gated is absent by construction"
    ),
    ("katra.validation", "RENAMING_CODES"): (
        "the codes whose repair may rename an element, so a code whose repair "
        "keeps the element's ID is absent by construction"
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
    ("katra.assertions", "REJECTING"): (
        "the assessments that set a row aside, so an assessment under which a"
        " row stands is absent by construction"
    ),
    ("katra.assertions", "SETTLING_REASONS"): (
        "the projection reasons under which the catalog answers an attribute, so"
        " a reason that qualifies the value or leaves it is absent by construction"
    ),
    ("katra.assertions", "_QUALIFIED_BECAUSE"): (
        "the projection reasons that qualify an unknown, so a reason that writes"
        " the value or leaves it is absent by construction"
    ),
    ("katra.evidence", "ASSERTION_GLOSSES"): (
        "the ground kinds that cite a catalog row, so a ground that cites no row"
        " is absent by construction"
    ),
    ("katra.graph", "_REFUSALS"): (
        "the precondition results that stop a framework, so the result that"
        " lets it run is absent by construction"
    ),
    ("katra.links", "_LINK_REFUSALS"): (
        "the issue codes raised for a link answer that places nothing, so a"
        " code raised for anything but a link answer is absent by construction"
    ),
    ("katra.system_model", "ENDPOINT_PREFIXES"): (
        "the element types that sit in a zone, so a type that sits in no zone"
        " is absent by construction"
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
    ("katra.assertions", "GRAPH_BOUND"): (
        "the subject types whose ID is an element ID, so a type whose subject is"
        " this layer's own is absent by construction"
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
    """The members a ``Literal``, a union of ``Literal`` types, or an ``Enum``
    declares.

    None for any other type.
    """
    if isinstance(vocabulary, type) and issubclass(vocabulary, Enum):
        return tuple(vocabulary)
    if get_origin(vocabulary) is Literal:
        return get_args(vocabulary)
    parts = get_args(vocabulary) if get_origin(vocabulary) in UNIONS else ()
    if not parts or any(get_origin(part) is not Literal for part in parts):
        return None
    return tuple(member for part in parts for member in get_args(part))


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
        f" constant with get_args({type_name}), or declare the subset in"
        " tests/test_vocabulary_lints.py PARTIAL with the reason it is one."
    )


def test_an_enum_declares_its_members():
    """Positive check on the types, on the shape that got through: a table
    keyed by an ``Enum``, such as ``CREDENTIALS`` by ``CredentialMode``, is
    held to the members of the ``Enum``."""

    class Mode(Enum):
        A = "a"
        B = "b"

    assert _literal_members(Mode) == (Mode.A, Mode.B)
    assert ("katra.gcs_objects", "CREDENTIALS") in ANNOTATED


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


def test_every_declaration_names_a_constant_that_exists():
    """A declaration for a constant nobody discovers is coverage that checks nothing."""
    unknown = sorted(key for key in PARTIAL if key not in ANNOTATED)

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

#: The reason of each open set or table built from the requirement IDs of a
#: catalog file.
_CATALOG_ROW_IDS = (
    "requirement IDs read from the rows of a catalog file, which holds them as"
    " data and not as a type"
)

#: A table that code reads as a set and that is open by design, and why. The
#: reason is a property of the table: it is a fixed list that filters free text,
#: file names, provider errors or corpus data, so no value in the code carries
#: its members as a type. :func:`test_no_open_declaration_outlives_its_table`
#: refuses an entry that names no such table.
OPEN: dict[tuple[str, str], str] = {
    ("katra.sandbox", "_LANDLOCK_STATES"): (
        "errno values of the Landlock version query, which the errno module and"
        " not a Literal of the service states; each value is a NoLandlock"
    ),
    ("katra.retry", "_CONNECT_ERRNOS"): (
        "errno values of the operating system, which the errno module and not"
        " a Literal of the service states"
    ),
    ("webapp.page_words", "FAILURE_WORDS"): (
        "each member of the StrEnum FailureKind, of AnswerFailureKind and of"
        " RunFailureKind; a StrEnum is no Literal, and test_page_words holds"
        " the keys to the three"
    ),
    ("katra.sampling", "OVERRIDE_PARAMS"): (
        "the override variables that env_var_for spells, whose str keys and"
        " not a Literal state them; each value is a SamplingParam"
    ),
    ("webapp.settings_page", "LIMIT_FIELDS"): (
        "the fields of resilience.ENV_OVERRIDES, whose str keys and not a"
        " Literal state them; a test holds LIMIT_FIELDS to that table"
    ),
    ("evals.harness.reading_set", "_UNSTATED"): (
        "the fields that each System Model element class adds, keyed by the"
        " class; pydantic and not a Literal states the field names"
    ),
    ("katra.source_requests", "METADATA_ADDRESSES"): (
        "IP addresses of the cloud metadata services, which a resolver gives"
        " as free text, so no value in the code carries them as a type"
    ),
    ("evals.verify_corpus", "PENDING_REFERENCE_SETS"): (
        "corpus case names, which are directory names under the corpus and not a"
        " type, so a new case that has no reference set adds a member"
    ),
    ("katra.frameworks.asvs.catalog", "DOCUMENTATION_REQUIREMENTS"): (
        "requirement IDs of the catalog the package loads, which the catalog and"
        " not a Literal states; a test holds them to its documentation sections"
    ),
    ("katra.characters", "EMOJI"): (
        "code points read from the pinned emoji-data.txt at import, so the file"
        " and not a Literal states them; ALLOWED_EMOJI is the Literal of the"
        " characters that the set leaves out"
    ),
    ("katra.early_questions", "_ELEMENT_TYPES"): (
        "class names read off the element union at import, so the union of"
        " classes and not a Literal states them"
    ),
    ("katra.frameworks.asvs.applicability", "APPLICABILITY"): (_CATALOG_ROW_IDS),
    ("katra.frameworks.asvs.applicability", "RATIONALES"): (_CATALOG_ROW_IDS),
    ("katra.frameworks.asvs.catalog", "_LEVEL_BY_ID"): _CATALOG_ROW_IDS,
    ("katra.frameworks.asvs.catalog", "_REQUIREMENT_IDS"): (_CATALOG_ROW_IDS),
    ("katra.frameworks.asvs.catalog", "_TEXT_BY_ID"): _CATALOG_ROW_IDS,
    ("katra.frameworks.asvs.catalog", "_NAME_BY_ID"): (
        "chapter and section IDs read from the rows of a catalog file, which"
        " holds them as data and not as a type"
    ),
    ("katra.model_tiers", "NODE_TIERS"): (
        "node names that hold one entry for each role of each framework in the"
        " registry, so a new framework adds a member"
    ),
    ("katra.model_tiers", "VARIABLE_OVERRIDE_NODES"): (
        "the node names of NODE_TIERS that can carry an override, so a new"
        " framework adds a member"
    ),
    ("katra.sql_store", "_ADAPTERS"): (
        "column names read off the table schema at import, so the schema and"
        " not a Literal states them"
    ),
    ("katra.sql_store", "_JSON_FIELDS"): (
        "column names read off the table schema at import, so the schema and"
        " not a Literal states them"
    ),
    ("evals.harness.artifact", "DECLARED_KEYS"): (
        "keys gathered from each instrument in the registry, so a new"
        " instrument adds a member"
    ),
    ("evals.harness.baseline", "_OPTIONAL_RATES"): (
        "field names read off a dataclass's type hints at import, so the"
        " dataclass and not a Literal states them"
    ),
    ("webapp.settings_page", "EXAMPLES"): (
        "setting keys that hold one entry for each tier in the registry, so a"
        " new tier adds a member"
    ),
    ("katra.assertions", "UNIVERSAL_TERMS"): (
        "the spellings of an absent or unknown value that filter each value a"
        " model writes into an assertion row"
    ),
    ("katra.system_model", "NO_ASSET_TAG"): (
        "the spellings of no tag that filter each asset tag a model writes"
    ),
    ("katra.account_model", "TIMEOUT_RANGES"): (
        "variable names, which the lint of one spelling keeps out of a"
        " Literal; the table is the registry that"
        " account_model.session_timeout_variables reads"
    ),
    ("webapp.settings_view", "_FLAG_DEFAULTS"): (
        "variable names, as in PASS_FLAGS, which it extends with the certified switch"
    ),
    ("katra.deployment", "PASS_MOVES_IDENTITY"): (
        "variable names, as in PASS_FLAGS, whose keys a test holds to PASS_FLAGS"
    ),
    ("katra.deployment", "PASS_FLAGS"): (
        "variable names, which the lint of one spelling keeps out of a"
        " Literal; the table is the registry that"
        " deployment.deployment_own_variables reads"
    ),
    ("katra.settings_variables", "RETIRED_EXPERIMENTS"): (
        "variable names of a stored row, which no code of this service states"
        " elsewhere, so no closed set exists to compare them with"
    ),
    ("webapp.settings_page", "_NETWORK_LABELS"): (
        "variable names, which the lint of one spelling keeps out of a"
        " Literal; a settings page test holds the keys to the variables"
        " that network_settings reads"
    ),
    ("katra.grounding", "_NEGATIONS"): (
        "a list of words that filters the tokens of a quoted span of free text"
    ),
    ("katra.grounding", "_TYPOGRAPHIC_FOLDS"): (
        "a list of characters that filters each character of a model's quote"
    ),
    ("katra.retry", "_RATE_LIMIT_CLEARS_WITH_TIME"): (
        "the limit dimensions a provider error names, which a provider can"
        " extend with a word the table has not met"
    ),
    ("katra.sampling", "_BOOL_LITERALS"): (
        "the spellings that filter the free text of an environment variable"
    ),
    ("katra.characters", "FORMATTING_CATEGORIES"): (
        "the Unicode categories that filter each character of free text"
    ),
    ("katra.token_caps", "JOB_VARYING_DIRS"): (
        "directory names that filter the file names under a framework package"
    ),
    ("katra.vendors", "_ENDPOINT_VARIANTS"): (
        "words that filter the parts of a model identifier that a deployment writes"
    ),
    ("katra.vendors", "_FLOATING_WORDS"): (
        "words that filter the parts of a model identifier that a deployment writes"
    ),
    ("katra.characters", "SHOWN_AS_CODE_POINT"): (
        "code points from the Unicode data that filter each character of text"
    ),
    ("evals.build_review_docs", "HAND_WRITTEN"): (
        "case directory names, which the corpus holds as data and not as a type"
    ),
    ("evals.harness.archive", "KIND_NAMES"): (
        "whole file names that filter the files an archive directory holds"
    ),
    ("evals.harness.artifact", "UNGRADED"): (
        "file names that filter the files a case directory holds"
    ),
    ("evals.harness.ledger_isolation", "LEDGER_DIRS"): (
        "directory paths that filter the file paths a change touches"
    ),
    ("evals.harness.promotion", "RECALL_CASES"): (
        "case directory names, which the corpus holds as data and not as a type"
    ),
    ("examples.sync_docs", "FENCE_LANGUAGES"): (
        "file suffixes that filter the paths a document includes"
    ),
}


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


TREES = [
    (module_name(path), parse(path))
    for path in declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)
]
CONSTANTS = _set_constants(TREES)
READ_AS_SETS = _set_reads(TREES, CONSTANTS)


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
    bare = sorted(READ_AS_SETS - ANNOTATED - set(OPEN))

    assert not bare, (
        f"{bare} are read as sets and carry no Literal. Annotate each with the"
        " Literal of its members, such as tuple[Kind, ...] = get_args(Kind) or"
        " dict[Kind, ...], or declare an open table in"
        " tests/test_vocabulary_lints.py OPEN with the reason it is open."
    )


def test_no_open_declaration_outlives_its_table():
    """An entry of :data:`OPEN` names a constant read as a set, with no Literal."""
    stale = sorted(key for key in OPEN if key not in READ_AS_SETS or key in ANNOTATED)
    thin = sorted(key for key, reason in OPEN.items() if len(reason) < SHORTEST_REASON)

    assert not stale, f"{stale} are no open table read as a set; delete each entry"
    assert not thin, f"state a reason for {thin}"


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
