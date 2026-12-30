"""The scopes of the facts that a rule joins (:mod:`katra.scopes`, ADR 0034).

``chain_state`` states the rule of one chain. The tests hold each group of
``join_scopes`` against a walk over each chain.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import product
from typing import get_args

import pytest

import katra.scopes
from katra import graph_api
from katra.assertions import MAX_JOB_ASSERTIONS, MAX_QUALIFIERS, QualifierKind
from katra.graph_api import AcrossScopes, FactScope, SettledFacts
from katra.grounding import normalize
from katra.scopes import (
    QUALIFIER_EXCLUDES,
    SCOPE_RULE_VERSION,
    ChainState,
    KnownEnvironment,
    ScopedStep,
    ScopeEvidence,
    ScopeJoin,
    ScopeReason,
    Steps,
    chain_state,
    join_scopes,
)

#: The version of the scope rules and the digest of what they give for each
#: join of :func:`random_joins`. A change of the rules changes the digest: step
#: ``SCOPE_RULE_VERSION``, then write both here.
PINNED_RULE = (2, "db696b31c9b0ff232cfd644e327e0c363495b83335c62c1b8bf1aade0663e5bb")
JOINS = 4000


def fact(name: object, *scope: tuple[QualifierKind, str]) -> graph_api.Observation:
    """One settled observation that ``name`` tells from each other one."""
    return graph_api.Observation(
        id=f"assertion:{name}",
        place="",
        subject=f"credential:{name}",
        predicate="credential-rotation",
        scope=scope,
        scope_key="",
        support=(),
        value="not-rotated",
        basis="stated",
        origin="assertion-pass",
        assessment="unchecked",
        assessor="",
        reason=None,
        settled=True,
        disputed=False,
        attribute=None,
        states_missing=False,
    )


def join_of(steps: Iterable[Sequence[graph_api.Observation]]) -> ScopeJoin:
    return join_scopes(*(SettledFacts(tuple(step)) for step in steps))


def named(kind: QualifierKind, *values: str) -> FactScope:
    return tuple((kind, value) for value in values)


@pytest.mark.parametrize("kind", get_args(QualifierKind))
@pytest.mark.parametrize(
    ("scopes", "reason"),
    [
        ([(), (), ()], "same-scope"),
        ([("a",), ("a",)], "same-scope"),
        ([(" A ",), ("a",)], "same-scope"),
        ([("a", "b"), ("b", "c"), ("b",)], "same-scope"),
        ([("a",), ()], "scope-on-some-facts"),
        ([("a", "b"), (), ("b",)], "scope-on-some-facts"),
        ([("a",), ("b",)], "different-values"),
        ([("prod",), ("production",)], "different-values"),
        ([("a",), (), ("b",)], "different-values"),
        ([("a", "b"), ("b", "c"), ("c", "a")], "different-values"),
    ],
    ids=[
        "no-fact-names-it",
        "each-fact-shares-it",
        "the-values-fold",
        "one-of-several",
        "one-names-none",
        "the-middle-names-none",
        "no-shared-value",
        "two-spellings",
        "no-shared-value-and-one-names-none",
        "each-pair-shares-one-and-the-chain-none",
    ],
)
def test_each_cell_of_the_table(kind, scopes, reason):
    """One kind of qualifier in one chain, for each kind. No name here is a known
    environment, so an environment follows the rule of the other kinds."""
    chain = [fact(at, *named(kind, *scope)) for at, scope in enumerate(scopes)]
    state = {"same-scope": "compatible"}.get(reason, "indeterminate")

    assert_state(chain, state, reason)


@pytest.mark.parametrize(
    ("scopes", "state", "reason"),
    [
        ([("production",), ("staging",)], "incompatible", "different-environments"),
        ([(" Production",), ("TEST",)], "incompatible", "different-environments"),
        ([("production",), ("prod",)], "indeterminate", "different-values"),
        ([("staging",), ("eu-1",)], "indeterminate", "different-values"),
        ([("eu-1",), ("blue",)], "indeterminate", "different-values"),
        ([("production",), ("Production",)], "compatible", "same-scope"),
        ([("eu-1",), ("eu-1",)], "compatible", "same-scope"),
        ([("production",), ()], "indeterminate", "scope-on-some-facts"),
        ([("eu-1",), ()], "indeterminate", "scope-on-some-facts"),
        (
            [("production",), (), ("staging",)],
            "incompatible",
            "different-environments",
        ),
        (
            [("production",), ("eu-1",), ("staging",)],
            "incompatible",
            "different-environments",
        ),
        (
            [("production", "test"), ("development", "staging")],
            "incompatible",
            "different-environments",
        ),
        (
            [
                ("production", "test"),
                ("test", "staging"),
                ("staging", "production"),
            ],
            "incompatible",
            "different-environments",
        ),
        ([("production", "test"), ("test",)], "compatible", "same-scope"),
        ([("production", "eu-1"), ("staging",)], "indeterminate", "different-values"),
    ],
    ids=[
        "two-known",
        "two-known-folded",
        "a-known-one-and-its-short-name",
        "a-known-one-and-another",
        "two-others",
        "one-known-twice",
        "one-other-twice",
        "a-known-one-and-none",
        "another-and-none",
        "two-known-and-none-between",
        "two-known-and-another-between",
        "two-known-each",
        "each-pair-shares-a-known-one-and-the-chain-none",
        "one-of-two-known",
        "one-of-two-is-another",
    ],
)
def test_only_known_environments_reject_a_chain(scopes, state, reason):
    """Two known environments reject a chain where they differ. Each other
    difference leaves the chain open, and no name is an alias of another one."""
    chain = [fact(at, *named("environment", *scope)) for at, scope in enumerate(scopes)]
    assert_state(chain, state, reason)


def test_the_known_environments_are_folded():
    """The rule compares folded values, so a value that is not folded excludes
    nothing."""
    assert KNOWN == ("production", "staging", "development", "test")
    for values in QUALIFIER_EXCLUDES.values():
        assert values == {normalize(value) for value in values}


def assert_state(
    chain: Sequence[graph_api.Observation], state: ChainState, reason: ScopeReason
) -> None:
    """The state and the reason of ``chain``, and those of its join."""
    assert chain_state(chain) == (state, reason)
    evidence: dict[str, ScopeEvidence | None] = {
        "compatible": "full",
        "indeterminate": "conditional",
        "incompatible": None,
    }
    found = join_of([each] for each in chain)
    assert found.evidence == evidence[state]
    assert [each.reason for each in found.open] == (
        [reason] if state == "indeterminate" else []
    )


def test_the_strongest_kind_decides_the_chain():
    scoped = fact("a", ("resource", "x"), ("principal", "p"), ("environment", "test"))
    other = fact("b", ("resource", "y"), ("environment", "test"))

    assert chain_state([scoped, other]) == ("indeterminate", "different-values")
    apart = fact("c", ("resource", "x"), ("environment", "staging"))
    assert chain_state([scoped, apart]) == ("incompatible", "different-environments")


def test_each_kind_of_qualifier_has_a_rule():
    assert set(QUALIFIER_EXCLUDES) == set(get_args(QualifierKind))


def test_a_presentation_joins_one_rotation_and_leaves_another_open():
    """A presentation of production joins the rotation of production. The
    rotation that names no environment stays open for both presentations."""
    production, staging = (
        named("environment", "production"),
        named("environment", "staging"),
    )
    p1, p2 = fact("P1", *production), fact("P2", *staging)
    r1, r2 = fact("R1", *production), fact("R2")

    found = join_of([[p1, p2], [r1, r2]])

    assert found.evidence == "mixed"
    assert found.supported == (p1, r1)
    assert [group.steps for group in found.compatible] == [((p1,), (r1,))]
    assert [(each.kind, each.reason, each.steps) for each in found.open] == [
        ("environment", "scope-on-some-facts", ((p1,), (r1, r2))),
        ("environment", "scope-on-some-facts", ((p2,), (r2,))),
    ]


def test_environments_that_the_same_facts_name_are_one_group():
    both = fact("P", *named("environment", "production", "staging"))
    found = join_of([[both], [fact("R")]])

    assert [group.scope for group in found.environments] == [
        named("environment", "production", "staging")
    ]
    assert len(found.open) == 1


def test_a_join_with_an_empty_step_has_no_chain():
    found = join_of([[fact("P")], []])
    assert (found.evidence, found.supported, found.open) == (None, (), ())


def test_a_join_of_one_step_settles_each_fact():
    """One fact is no pair, so its scope leaves nothing open."""
    rows = (fact("P", *named("environment", "p")), fact("Q", *named("resource", "r")))
    found = join_of([rows])
    assert (found.evidence, found.supported, found.open) == ("full", rows, ())


def unsettled(name: str, disputed: bool) -> graph_api.Observation:
    """One disputed or one open observation."""
    return replace(fact(name), settled=False, disputed=disputed)


@pytest.mark.parametrize("disputed", [True, False])
def test_a_join_refuses_a_step_that_can_hold_an_unsettled_fact(disputed: bool) -> None:
    """``mypy`` refuses the raw observations of a lookup as a step, and so does
    a run. No ``SettledFacts`` holds an unsettled observation."""
    held = unsettled("b", disputed)
    raw = AcrossScopes((held,))

    with pytest.raises(AttributeError, match="AcrossScopes"):
        join_scopes(SettledFacts((fact("a"),)), raw)  # type: ignore[arg-type]
    with pytest.raises(AttributeError, match="AcrossScopes"):
        ScopedStep.of(raw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="settled observation"):
        SettledFacts((fact("a"), held))
    # An inspection compares the scopes of unsettled facts too.
    assert chain_state([fact("a"), held]) == ("compatible", "same-scope")


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("disputed", [True, False])
def test_an_unsettled_middle_step_supports_no_chain(
    disputed: bool, prepared: bool
) -> None:
    """Each step is the settled part of a lookup. A middle step with no settled
    fact leaves no chain, and a settled alternative gives the join that it gives
    alone."""
    first, valid, last = fact("a"), fact("valid"), fact("c")
    held = unsettled("b", disputed)

    def join(*middle: graph_api.Observation) -> ScopeJoin:
        steps = [AcrossScopes(rows).settled for rows in ((first,), middle, (last,))]
        return join_scopes(*(map(ScopedStep.of, steps) if prepared else steps))

    assert (join(held).evidence, join(held).supported) == (None, ())
    assert join(held, valid) == join(valid, held) == join(valid)
    assert (join(valid).evidence, join(valid).supported) == (
        "full",
        (first, valid, last),
    )


KNOWN = get_args(KnownEnvironment)

#: The environments that the facts of one random join name: known ones only, or
#: known ones and others.
ENVIRONMENTS = (KNOWN, ("production", "staging", "eu-1", "blue"))

#: The kinds that the facts of one random join name.
KINDS: tuple[tuple[QualifierKind, ...], ...] = (
    ("environment",),
    ("resource",),
    ("environment", "resource", "principal"),
)


def random_joins(seed: int, count: int) -> Iterable[list[list[graph_api.Observation]]]:
    """``count`` joins of one to four steps of one to three facts."""
    rng = random.Random(seed)
    for _ in range(count):
        kinds, environments = rng.choice(KINDS), rng.choice(ENVIRONMENTS)
        sizes = rng.choice([[1, 2], [0, 1, 2], [0, 0, 1, 3]])
        yield [
            [
                fact(
                    f"{step}-{at}",
                    *(
                        (
                            kind,
                            rng.choice(
                                environments if kind == "environment" else "abcd"
                            ),
                        )
                        for kind in rng.choices(kinds, k=rng.choice(sizes))
                    ),
                )
                for at in range(rng.randint(1, 3))
            ]
            for step in range(rng.randint(1, 4))
        ]


def kind_only(
    chain: Iterable[graph_api.Observation], kind: QualifierKind
) -> list[graph_api.Observation]:
    return [
        fact(row.id, *((each, value) for each, value in row.scope if each == kind))
        for row in chain
    ]


def as_sets(steps: Steps) -> tuple[frozenset[graph_api.Observation], ...]:
    return tuple(map(frozenset, steps))


def test_the_groups_are_those_of_a_walk_over_each_chain():
    """The compatible chains, the chains that no environment rejects, the
    evidence and each open comparison agree with full enumeration."""
    seen: Counter[ScopeEvidence | None] = Counter()
    for steps in random_joins(7, JOINS):
        found = join_of(steps)
        states = {chain: chain_state(chain)[0] for chain in product(*steps)}
        held = {chain for chain, state in states.items() if state != "incompatible"}
        compatible = {c for c, state in states.items() if state == "compatible"}
        # The groups of the chains that no environment rejects.
        groups = [
            tuple(a + b for a, b in zip(group.steps, found.unbound, strict=True))
            for group in found.environments
        ]
        if all(found.unbound):
            groups.append(found.unbound)

        assert compatible == {
            chain for group in found.compatible for chain in product(*group.steps)
        }
        assert held == {chain for group in groups for chain in product(*group)}
        assert set(found.supported) == {row for chain in compatible for row in chain}
        assert found.evidence == (
            None
            if not held
            else "full"
            if held == compatible
            else "mixed"
            if compatible
            else "conditional"
        )
        expected = []
        for group, kind in product(groups, QUALIFIER_EXCLUDES):
            reasons = {
                chain_state(kind_only(chain, kind))[1] for chain in product(*group)
            }
            order = get_args(ScopeReason)
            if (reason := max(reasons, key=order.index)) != "same-scope":
                expected.append((kind, reason, as_sets(group)))
        shown = [(each.kind, each.reason, as_sets(each.steps)) for each in found.open]
        assert Counter(shown) == Counter(expected)
        seen[found.evidence] += 1
    assert min(seen[each] for each in (*get_args(ScopeEvidence), None)) > 100


def test_the_order_of_the_rows_changes_no_group():
    rng = random.Random(11)
    for steps in random_joins(8, 500):
        mixed = [rng.sample(step, len(step)) for step in steps]
        first, second = join_of(steps), join_of(mixed)
        assert first.evidence == second.evidence
        for name in ("compatible", "environments"):
            assert [
                (group.scope, as_sets(group.steps)) for group in getattr(first, name)
            ] == [
                (group.scope, as_sets(group.steps)) for group in getattr(second, name)
            ]
        assert Counter((o.kind, o.reason, as_sets(o.steps)) for o in first.open) == (
            Counter((o.kind, o.reason, as_sets(o.steps)) for o in second.open)
        )


def test_a_change_of_the_rules_steps_the_version():
    """The digest of what the rules give is that of ``SCOPE_RULE_VERSION``."""
    given = [
        [
            found.evidence,
            [[group.scope, names(group.steps)] for group in found.compatible],
            [[each.kind, each.reason, names(each.steps)] for each in found.open],
        ]
        for found in map(join_of, random_joins(9, 500))
    ]
    digest = hashlib.sha256(json.dumps(given).encode()).hexdigest()
    assert (SCOPE_RULE_VERSION, digest) == PINNED_RULE, (
        "the scope rules give another result: step SCOPE_RULE_VERSION, then"
        " write the version and the digest in PINNED_RULE"
    )


def names(steps: Steps) -> list[list[str]]:
    return [[row.id for row in step] for step in steps]


#: The scopes of the facts of each step, by the step and the place of a fact.
SPARSE = {
    "no-scope": lambda step, at: (),
    "one-environment-each": lambda step, at: named("environment", f"{at}"),
    "one-known-environment-each": lambda step, at: named("environment", KNOWN[at % 4]),
    "three-known-environments-each": lambda step, at: named(
        "environment", *(KNOWN[(at + k) % 4] for k in range(3))
    ),
    "known-and-other-environments": lambda step, at: named(
        "environment", KNOWN[at // 2 % 4] if at % 2 else f"{at}"
    ),
    "one-resource-each": lambda step, at: named("resource", f"{at}"),
    # Many combinations, and no chain that an environment holds.
    "no-match": lambda step, at: named("environment", KNOWN[step % 4]),
    # Many combinations, and each chain is open.
    "own-environment": lambda step, at: named("environment", f"{step}-{at}"),
    "half-open": lambda step, at: named("environment", f"{at}") if at % 2 else (),
    "six-environments-each": lambda step, at: running_values("environment", at),
    "six-resources-each": lambda step, at: running_values("resource", at),
}
#: The shapes where the values of a fact are also those of its near neighbours.
OVERLAPPING = ("six-environments-each", "six-resources-each")


def running_values(kind: QualifierKind, at: int) -> FactScope:
    """The most values that a fact can name, the first of them ``at``."""
    return named(kind, *(f"{at + k}" for k in range(MAX_QUALIFIERS)))


class Work:
    """The scopes that a join folds, the values that it compares in pairs, and
    the facts that its groups hold."""

    def __init__(self, monkeypatch, steps):
        self.folded = self.compared = 0
        fold, share = katra.scopes.normalize, katra.scopes._shared

        def folds(text):
            self.folded += 1
            return fold(text)

        def shares(one, other):
            self.compared += 1
            return share(one, other)

        with monkeypatch.context() as patched:
            patched.setattr(katra.scopes, "normalize", folds)
            patched.setattr(katra.scopes, "_shared", shares)
            self.join = join_of(steps)
        self.held = sum(
            len(step)
            for group in (*self.join.compatible, *self.join.environments)
            for step in group.steps
        )


def steps_of(scope_of, length: int, rows: int) -> list[list[graph_api.Observation]]:
    return [
        [fact(f"{step}-{at}", *scope_of(step, at)) for at in range(rows // length)]
        for step in range(length)
    ]


@pytest.mark.parametrize("length", [2, 3, 6])
@pytest.mark.parametrize("shape", SPARSE)
def test_the_work_grows_with_the_rows_and_not_with_the_chains(
    monkeypatch, shape, length
):
    """At the most rows of one job, and at a quarter of them."""
    for rows in (MAX_JOB_ASSERTIONS // 4, MAX_JOB_ASSERTIONS):
        steps = steps_of(SPARSE[shape], length, rows)
        work = Work(monkeypatch, steps)
        count = sum(map(len, steps))
        assert work.folded == sum(len(row.scope) for step in steps for row in step)
        # One set of a step that shares no value with one of the next ends it.
        # In an overlapping shape, a set shares a value with fewer than
        # 2 * MAX_QUALIFIERS sets of the next step, for any count of rows.
        overlap = 2 * MAX_QUALIFIERS if shape in OVERLAPPING else 0
        assert work.compared <= length + overlap
        assert work.held <= 2 * MAX_QUALIFIERS * count


@pytest.mark.parametrize(
    "environments", ["no-fact", "each-fact", "half-of-them", "the-dense-kind"]
)
@pytest.mark.parametrize("length", [2, 3, 4])
def test_a_dense_join_compares_pairs_and_no_chain(monkeypatch, length, environments):
    """Each fact names all but one of ``length + 1`` resources, or environments
    that are not known, so each chain shares one, and no value is in each fact.
    Three steps have about 300 million chains, and four steps have about 60
    billion."""
    core = "abcde"[: length + 1]

    def scope_of(step: int, at: int) -> FactScope:
        in_one = {"no-fact": False, "each-fact": True}.get(environments, at % 2 > 0)
        kept = core.replace(core[at // 2 % len(core)], "")
        own = f"only {step}-{at}"
        if environments == "the-dense-kind":
            return named("environment", *kept, own)
        held = named("environment", *["test"] * in_one)
        return (*held, *named("resource", *kept, own))

    work = Work(monkeypatch, steps_of(scope_of, length, MAX_JOB_ASSERTIONS))

    assert {each.kind for each in work.join.open} == (
        {"environment"} if environments == "half-of-them" else set()
    )
    assert work.compared <= 2 * MAX_JOB_ASSERTIONS**2


def test_the_comparisons_of_a_join_hold_one_copy_of_a_fact():
    """Each comparison refers to the unbound facts of the join, and to the
    facts of its group."""
    many = steps_of(
        lambda step, at: named("environment", KNOWN[at // 2 % 4]) if at % 2 else (),
        2,
        80,
    )
    found = join_of(many)

    assert len(found.open) == len(KNOWN)
    assert {id(each.unbound) for each in found.open} == {id(found.unbound)}
    bound = {id(group.steps) for group in found.environments}
    assert {id(each.bound) for each in found.open} <= bound


def test_a_value_in_each_fact_needs_no_comparison(monkeypatch):
    steps = steps_of(
        lambda step, at: named("resource", "shared", f"{step}-{at}"),
        3,
        MAX_JOB_ASSERTIONS,
    )
    work = Work(monkeypatch, steps)

    assert (work.join.evidence, work.compared) == ("full", 0)


@pytest.mark.parametrize("known", [1, 3])
def test_the_values_of_two_kinds_at_the_bounds(monkeypatch, known):
    """Each pair of facts shares a value and no value is in each fact, so the
    test for different values compares each pair of facts, and no chain. It does
    so once for each of the ``known`` environments of a fact."""
    half = MAX_JOB_ASSERTIONS // 2
    steps = [
        [
            fact(
                f"P{at}",
                *named("environment", *(KNOWN[(at + k) % 4] for k in range(known))),
                *named("resource", "x", "y", f"only {at}"),
            )
            for at in range(half)
        ],
        [
            fact(f"R{at}", *named("resource", "xy"[at % 2], f"unique {at}"))
            for at in range(half)
        ],
    ]
    work = Work(monkeypatch, steps)

    assert work.join.evidence == "conditional"
    assert {each.reason for each in work.join.open} == {"scope-on-some-facts"}
    assert known * half**2 <= work.compared <= 1.1 * known * half**2
