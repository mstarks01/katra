"""The scopes of the facts that a rule joins (ADR 0034).

A **chain** takes one fact of each step of a join. :func:`chain_state` says
whether the facts of one chain can hold together, and :func:`join_scopes`
answers for each chain of a join at once, as groups. In a group, any one fact of
each step makes a chain, so a group holds each fact once and lists no chain.

**A missing scope is not "everywhere".** A fact that names no qualifier of a
kind does not say that it holds for each value of the kind. The record cannot
hold a fact that says so, and no rule here reads a missing scope as one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from functools import cached_property
from itertools import chain, product
from types import MappingProxyType
from typing import Literal, NamedTuple, TypeVar, get_args

from katra import graph_api
from katra.assertions import QualifierKind
from katra.graph_api import FactScope, SettledFacts
from katra.grounding import normalize

__all__ = [
    "QUALIFIER_EXCLUDES",
    "SCOPE_RULE_VERSION",
    "ChainState",
    "JoinGroup",
    "OpenComparison",
    "ScopeEvidence",
    "ScopeJoin",
    "ScopeReason",
    "ScopedStep",
    "chain_state",
    "join_scopes",
]

#: The version of the rules of this module, which an assertion record keeps
#: (:attr:`~katra.assertions.AssertionRecord.scope_rule_version`). Step it with
#: each change of what :func:`join_scopes` or :func:`chain_state` gives for the
#: same facts. ``tests/test_scopes.py`` fails where the result changes and the
#: version does not.
SCOPE_RULE_VERSION = 1

#: Whether the facts of a chain can hold together.
ChainState = Literal["compatible", "indeterminate", "incompatible"]

#: Why a chain has its state, from the weakest reason to the strongest.
#:
#: - ``same-scope``: no fact names a scope, or each kind that a fact names is
#:   named by each fact, and the facts share a value of it.
#: - ``scope-on-some-facts``: a fact names a kind, and another fact does not.
#: - ``different-values``: the facts that name a kind share no value of it.
#: - ``different-environments``: the same, for a kind whose values exclude each
#:   other.
ScopeReason = Literal[
    "same-scope",
    "scope-on-some-facts",
    "different-values",
    "different-environments",
]

#: The state that each reason gives a chain.
# test-only: chain_state reads it
_STATE_OF: Mapping[ScopeReason, ChainState] = MappingProxyType(
    {
        "same-scope": "compatible",
        "scope-on-some-facts": "indeterminate",
        "different-values": "indeterminate",
        "different-environments": "incompatible",
    }
)

#: What the chains of a join that no environment rejects are: each one
#: compatible, some of them, or none.
ScopeEvidence = Literal["full", "mixed", "conditional"]

#: Whether two values of a kind exclude each other, for each kind. The values
#: are free text, and only an environment excludes another one: "tenant A" and
#: "administrators" can be one principal (ADR 0034).
QUALIFIER_EXCLUDES: Mapping[QualifierKind, bool] = MappingProxyType(
    {
        "principal": False,
        "operation": False,
        "resource": False,
        "environment": True,
        "condition": False,
    }
)

#: The one kind that rejects a chain. The groups of a join are the groups of
#: its values, so a table with another count of such kinds fails here.
(_EXCLUDING,) = (kind for kind, excludes in QUALIFIER_EXCLUDES.items() if excludes)

#: The facts of a group, by step.
Steps = tuple[tuple[graph_api.Observation, ...], ...]


@dataclass(frozen=True)
class JoinGroup:
    """Facts that share ``scope``, by step. The values of ``scope`` are folded."""

    scope: FactScope
    steps: Steps


class OpenComparison(NamedTuple):
    """One kind of qualifier that leaves a chain of one group indeterminate, and
    why.

    The facts of the group are ``named``, which name its environment, and
    ``unscoped``, which name no environment.
    """

    kind: QualifierKind
    reason: ScopeReason
    unscoped: Steps
    named: Steps

    @property
    def steps(self) -> Steps:
        """The facts of the group, by step."""
        return tuple(
            (*named, *unscoped)
            for named, unscoped in zip(self.named, self.unscoped, strict=True)
        )


@dataclass(frozen=True)
class ScopeJoin:
    """The chains of one join, as groups.

    ``compatible`` holds one group for each scope that a fact of every step
    names in full. ``unscoped`` holds the facts that name no environment, by
    step, and ``environments`` holds the facts that name one, as one group for
    each environment that a chain can hold. Environments that the same facts
    name are one group. The chains that no environment rejects are:

    - each combination of the facts of one group of ``environments`` and the
      ``unscoped`` facts;
    - each combination of the ``unscoped`` facts, where each step has one.

    ``supported`` holds each fact of a compatible chain once, in the order of
    the steps. ``evidence`` is ``None`` where an environment rejects each
    chain, or where a step has no fact. ``open`` holds one comparison for each
    group of the chains that no environment rejects and each kind that leaves a
    chain of the group indeterminate.
    """

    compatible: tuple[JoinGroup, ...]
    unscoped: Steps
    environments: tuple[JoinGroup, ...]
    supported: tuple[graph_api.Observation, ...]
    evidence: ScopeEvidence | None
    open: tuple[OpenComparison, ...]


# test-only: the rule of one chain, which the tests hold the groups of a join against
def chain_state(
    facts: Sequence[graph_api.Observation],
) -> tuple[ChainState, ScopeReason]:
    """The state and the reason of one chain: those of its strongest kind.

    The rule reads the whole chain, because each two of three facts can share a
    value that the third one does not name.
    """
    named = [_named(fact) for fact in facts]
    reason = max(
        (
            _reason(kind, [values.get(kind, _NO_VALUES) for values in named])
            for kind in QUALIFIER_EXCLUDES
        ),
        key=get_args(ScopeReason).index,
    )
    return _STATE_OF[reason], reason


# test-only: chain_state reads it, and the groups of a join apply the same table
def _reason(kind: QualifierKind, held: Sequence[_Values]) -> ScopeReason:
    """The reason that ``kind`` gives a chain, where each fact names the values
    of ``held``."""
    named = [values for values in held if values]
    if named and not frozenset.intersection(*named):
        excludes = QUALIFIER_EXCLUDES[kind]
        return "different-environments" if excludes else "different-values"
    return "scope-on-some-facts" if 0 < len(named) < len(held) else "same-scope"


#: The values of one kind that one fact names, folded.
_Values = frozenset[str]
_NO_VALUES: _Values = frozenset()


def _named(fact: graph_api.Observation) -> dict[QualifierKind, _Values]:
    """The values that ``fact`` names of each kind, folded as the scope key of
    an assertion ID folds them."""
    found: dict[QualifierKind, set[str]] = {}
    for kind, value in fact.scope:
        found.setdefault(kind, set()).add(normalize(value))
    return {kind: frozenset(values) for kind, values in found.items()}


@dataclass(frozen=True, eq=False)
class _Fact:
    """One fact of a step, with the values that it names of each kind."""

    row: graph_api.Observation
    named: Mapping[QualifierKind, _Values]

    def scopes(self) -> Iterator[FactScope]:
        """Each scope with one value of each kind that the fact names."""
        kinds = sorted(self.named)
        for values in product(*(self.named[kind] for kind in kinds)):
            yield tuple(zip(kinds, values, strict=True))


#: A key of :func:`_facts_by`.
_Key = TypeVar("_Key")

#: The facts of a group, by step, before :func:`_rows` gives its observations.
_Facts = tuple[tuple[_Fact, ...], ...]


@dataclass(frozen=True, eq=False)
class ScopedStep:
    """One step of a join, with the scope of each fact read.

    A step that is in many joins is read once: a rule gives this value to each
    :func:`join_scopes`. It shows no facts, as an
    :class:`~katra.graph_api.SettledFacts` shows none, so a rule reads them from
    the join. ``_by_scope`` holds the facts by each full scope, ``_by_value`` by
    each environment, and ``_unscoped`` those that name none.
    """

    _facts: tuple[_Fact, ...]
    _by_scope: Mapping[FactScope, Sequence[_Fact]]
    _by_value: Mapping[str, Sequence[_Fact]]
    _unscoped: tuple[_Fact, ...]

    @classmethod
    def of(cls, step: SettledFacts) -> ScopedStep:
        """``step`` with the scope of each fact folded, once."""
        facts = tuple(_Fact(row, _named(row)) for row in step.each_scope())
        return cls(
            facts,
            _facts_by(facts, _Fact.scopes),
            _facts_by(facts, lambda fact: fact.named.get(_EXCLUDING, _NO_VALUES)),
            tuple(fact for fact in facts if _EXCLUDING not in fact.named),
        )

    @cached_property
    def _loose(self) -> Mapping[QualifierKind, set[_Values]]:
        """The distinct values of each kind that the unscoped facts name."""
        return {
            kind: {fact.named.get(kind, _NO_VALUES) for fact in self._unscoped}
            for kind in QUALIFIER_EXCLUDES
        }

    @cached_property
    def _kinds(self) -> set[QualifierKind]:
        """Each kind that a fact names."""
        return {kind for fact in self._facts for kind in fact.named}


def join_scopes(
    first: SettledFacts | ScopedStep, *rest: SettledFacts | ScopedStep
) -> ScopeJoin:
    """What the scopes of the facts say about each chain of a join.

    The steps are the facts of each lookup of the join, in the order of the
    chain. Any fact of a step can follow any fact of the step before it. A step
    holds settled facts only, so a disputed or an open fact supports no chain.
    :class:`~katra.graph_api.AcrossScopes` is no step.

    The function builds no chain. It folds the scope of each fact once, and a
    group holds a fact once. A fact is in at most one group for each
    combination of its values, and it names at most
    :data:`~katra.assertions.MAX_QUALIFIERS` of them, so the groups grow with
    the sum of the steps and not with their product. Only :func:`_can_differ`
    compares the values of two facts.
    """
    steps = [
        step if isinstance(step, ScopedStep) else ScopedStep.of(step)
        for step in (first, *rest)
    ]
    shared = min((step._by_scope for step in steps), key=len)
    compatible = {
        scope: tuple(tuple(step._by_scope[scope]) for step in steps)
        for scope in sorted(shared)
        if all(scope in step._by_scope for step in steps)
    }
    supported = {
        fact for group in compatible.values() for step in group for fact in step
    }
    environments = _environments(steps)
    groups = [*environments.values()]
    if all(step._unscoped for step in steps):
        # The chains of the facts that name no environment.
        groups.append(tuple(() for _ in steps))
    # Each comparison of a group holds these same tuples, and no copy.
    unscoped = _rows(step._unscoped for step in steps)
    rows_of = [_rows(group) for group in groups]
    comparisons = tuple(
        OpenComparison(kind, reason, unscoped, rows_of[at])
        for kind in QUALIFIER_EXCLUDES
        if any(kind in step._kinds for step in steps)
        for at, reason in _open_groups(kind, steps, groups)
    )
    evidence: ScopeEvidence | None = None
    if compatible:
        evidence = "mixed" if comparisons else "full"
    elif groups:
        evidence = "conditional"
    return ScopeJoin(
        tuple(JoinGroup(scope, _rows(group)) for scope, group in compatible.items()),
        unscoped,
        # The group of the unscoped facts, where there is one, is the last one.
        tuple(map(JoinGroup, environments, rows_of)),
        tuple(
            dict.fromkeys(
                fact.row for step in steps for fact in step._facts if fact in supported
            )
        ),
        evidence,
        comparisons,
    )


def _rows(facts: Iterable[Iterable[_Fact]]) -> Steps:
    """The observations of ``facts``, by step."""
    return tuple(tuple(fact.row for fact in step) for step in facts)


def _facts_by(
    facts: Iterable[_Fact], keys: Callable[[_Fact], Iterable[_Key]]
) -> dict[_Key, list[_Fact]]:
    """``facts`` by each of their ``keys``, in the order of the step."""
    found: dict[_Key, list[_Fact]] = {}
    for fact in facts:
        for key in keys(fact):
            found.setdefault(key, []).append(fact)
    return found


def _environments(steps: Sequence[ScopedStep]) -> dict[FactScope, _Facts]:
    """The facts that name each environment that a chain can hold, by their
    environments.

    A chain can hold an environment where each step has a fact that names it or
    a fact that names no environment.
    """
    # A step with no unscoped fact limits the environments to its own.
    limits = [step._by_value.keys() for step in steps if not step._unscoped]
    possible = (
        set.intersection(*map(set, limits))
        if limits
        else {value for step in steps for value in step._by_value}
    )
    values_of: dict[_Facts, list[str]] = {}
    for value in sorted(possible):
        group = tuple(tuple(step._by_value.get(value, ())) for step in steps)
        values_of.setdefault(group, []).append(value)
    return {
        tuple((_EXCLUDING, value) for value in values): group
        for group, values in values_of.items()
    }


#: The distinct values of one kind that the facts of each step name.
_StepValues = Sequence[AbstractSet[_Values]]
_NO_FACTS: AbstractSet[_Values] = frozenset()


def _open_groups(
    kind: QualifierKind, steps: Sequence[ScopedStep], groups: Sequence[_Facts]
) -> Iterator[tuple[int, ScopeReason]]:
    """The place of each of ``groups`` with a chain that ``kind`` leaves
    indeterminate, and the strongest reason of these chains. The unscoped facts
    of ``steps`` are in each group."""
    loose = [step._loose[kind] for step in steps]
    loose_bare = [_NO_VALUES in held for held in loose]
    loose_named = [any(held) for held in loose]
    named = any(loose_named)
    # The values that each unscoped fact with a value of the kind names.
    common = _common(chain.from_iterable(loose))
    # The facts of one environment share it, so its values never differ here.
    differs = not QUALIFIER_EXCLUDES[kind]
    loose_differ = differs and not common and _can_differ(_first(loose), loose)
    for at, group in enumerate(groups):
        own = [
            {fact.named.get(kind, _NO_VALUES) for fact in step} if step else _NO_FACTS
            for step in group
        ]
        names = [
            held or any(values) for held, values in zip(loose_named, own, strict=True)
        ]
        count = sum(names)
        if loose_differ or (
            differs and count > 1 and _own_differ(own, loose, common, named)
        ):
            yield at, "different-values"
        # A fact that names no value, and a fact of another step that names one.
        elif any(
            (held or _NO_VALUES in values) and count > name
            for held, values, name in zip(loose_bare, own, names, strict=True)
        ):
            yield at, "scope-on-some-facts"


def _own_differ(
    own: _StepValues, loose: _StepValues, common: _Values, named: bool
) -> bool:
    """Whether the sets of some chain with a fact of one environment share no
    value. ``own`` holds the sets of these facts, and ``loose`` those of the
    unscoped facts. ``named`` says whether an unscoped fact names a value, and
    ``common`` holds the values that each of these facts names."""
    if not named:
        return not _common(chain.from_iterable(own)) and _can_differ(_first(own), own)
    # One value that each set holds settles the group with no comparison.
    settled = common and _common([common, *chain.from_iterable(own)])
    return not settled and _can_differ(own, loose)


def _common(found: Iterable[_Values]) -> _Values:
    """The values in each set of ``found`` that holds a value."""
    named = [values for values in found if values]
    return frozenset.intersection(*named) if named else _NO_VALUES


def _first(found: _StepValues) -> _StepValues:
    """The sets of the first step that names a value, and none of another step.

    Where the sets of a chain share no value, a chain with a set of this step
    shares none either, because one more set only makes the shared part
    smaller. So a test of the chains of ``found`` alone starts here only.
    """
    first = next((at for at, held in enumerate(found) if any(held)), None)
    return [held if at == first else _NO_FACTS for at, held in enumerate(found)]


def _can_differ(starts: _StepValues, others: _StepValues) -> bool:
    """Whether the sets of some chain share no value. The chain takes one set
    of ``starts`` or more, and its other sets from either.

    A step whose facts name no value is left out, because it cannot change what
    the other sets share. The work is the count of the starts, times the count
    of the sets, times the smallest parts of one start that the sets leave. A
    set holds at most :data:`~katra.assertions.MAX_QUALIFIERS` values, so these
    parts are few.
    """
    steps = list(zip(starts, others, strict=True))
    for at, held in enumerate(starts):
        rest = [
            pair
            for step, pair in enumerate(steps)
            if step != at and any(map(any, pair))
        ]
        if any(_can_share_none(values, rest) for values in held if values):
            return True
    return False


def _can_share_none(
    values: _Values, steps: Sequence[tuple[AbstractSet[_Values], AbstractSet[_Values]]]
) -> bool:
    """Whether one set of each step can be chosen, so that ``values`` and those
    sets share no value."""
    left = {values}
    for step in steps:
        shared = set()
        for held in filter(None, chain(*step)):
            for each in left:
                common = _shared(each, held)
                if not common:
                    return True
                shared.add(common)
        # A set that holds another one of them never empties before it.
        left = {each for each in shared if not any(other < each for other in shared)}
    return False


def _shared(one: _Values, other: _Values) -> _Values:
    """The values in both sets. ``tests/test_scopes.py`` counts the calls."""
    return one & other
