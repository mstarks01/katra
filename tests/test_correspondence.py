"""The correspondence of two assessments, held to rules 3 to 6 of ADR 0183.

Each test of a rule builds the occurrences of one example or one table row of
the ADR. ``E`` names an earlier occurrence and ``L`` a later one. Each key is
one unit and the key relation is the equality of the key, unless a test says
otherwise. The property tests at the end permute each input, rename each label,
and check that each occurrence is in exactly one correspondence.
"""

from __future__ import annotations

import itertools
import operator
import random

import pytest

from katra.correspondence import (
    Correspondence,
    CorrespondenceKind,
    Occurrence,
    correspond,
)

UNIT = "V1.2.5"


def occ(
    label: str, *place: str, mechanism: tuple[str, ...] = (), key: str = UNIT
) -> Occurrence[str]:
    return Occurrence(label, key, frozenset(place), frozenset(mechanism))


def run(
    earlier: list[Occurrence[str]], later: list[Occurrence[str]]
) -> frozenset[Correspondence]:
    return correspond(earlier, later, operator.eq)


def group(
    kind: CorrespondenceKind,
    earlier: tuple[str, ...],
    later: tuple[str, ...],
    candidates: tuple[tuple[str, str], ...] = (),
) -> Correspondence:
    return Correspondence(
        kind, frozenset(earlier), frozenset(later), frozenset(candidates)
    )


# Rule 4: compatibility.


def test_a_pair_corresponds_where_the_key_the_mechanism_and_the_place_agree() -> None:
    assert run([occ("E1", "a", "b")], [occ("L1", "b", "c")]) == {
        group("one-to-one", ("E1",), ("L1",))
    }


@pytest.mark.parametrize(
    ("earlier", "later"),
    [
        (occ("E1", "a"), occ("L1", "a", key="V2.1.1")),
        (
            occ("E1", "a", mechanism=("authentication",)),
            occ("L1", "a", mechanism=("encryption_in_transit",)),
        ),
        (occ("E1", "a"), occ("L1", "b")),
    ],
    ids=["key", "mechanism", "place"],
)
def test_a_pair_that_fails_one_test_is_gone_and_new(
    earlier: Occurrence[str], later: Occurrence[str]
) -> None:
    assert run([earlier], [later]) == {
        group("gone", ("E1",), ()),
        group("new", (), ("L1",)),
    }


def test_the_key_relation_of_the_caller_decides_the_key() -> None:
    earlier = [occ("E1", "a", key="V1.2")]
    later = [occ("L1", "a", key="V1.2.5")]
    assert correspond(earlier, later, lambda one, other: other.startswith(one)) == {
        group("one-to-one", ("E1",), ("L1",))
    }


# Rule 4: the single best partner.


def test_the_best_partner_has_the_largest_share_of_common_elements() -> None:
    assert run([occ("E1", "a", "b")], [occ("L1", "a", "b"), occ("L2", "a")]) == {
        group("one-to-one", ("E1",), ("L1",), (("E1", "L2"),)),
        group("new", (), ("L2",), (("E1", "L2"),)),
    }


def test_two_shares_of_one_value_tie() -> None:
    """A share of 1 in 2 and a share of 2 in 4 are one share, so neither later
    occurrence is the single best partner."""
    earlier = [occ("E1", "a", "b")]
    later = [occ("L1", "a"), occ("L2", "a", "b", "c", "d")]
    assert run(earlier, later) == {
        group("split", ("E1",), ("L1", "L2"), (("E1", "L1"), ("E1", "L2"))),
    }


def test_on_a_tie_of_place_the_closest_mechanism_is_the_best_partner() -> None:
    earlier = [occ("E1", "a", mechanism=("flow:f1",))]
    later = [
        occ("L1", "a", mechanism=("flow:f1",)),
        occ("L2", "a", mechanism=("flow:f1", "authentication")),
    ]
    assert run(earlier, later) == {
        group("one-to-one", ("E1",), ("L1",), (("E1", "L2"),)),
        group("new", (), ("L2",), (("E1", "L2"),)),
    }


def test_a_reference_with_no_control_is_closest_to_a_draft_with_no_control() -> None:
    later = [occ("L1", "a"), occ("L2", "a", mechanism=("authentication",))]
    assert run([occ("E1", "a")], later) == {
        group("one-to-one", ("E1",), ("L1",), (("E1", "L2"),)),
        group("new", (), ("L2",), (("E1", "L2"),)),
    }


def test_the_function_repeats_after_each_accepted_pair() -> None:
    earlier = [occ("E1", "a", "b"), occ("E2", "a", "b", "c")]
    later = [occ("L1", "a", "b"), occ("L2", "c")]
    assert run(earlier, later) == {
        group("one-to-one", ("E1",), ("L1",), (("E2", "L1"),)),
        group("one-to-one", ("E2",), ("L2",)),
    }


def test_a_tie_on_place_and_mechanism_accepts_no_pair() -> None:
    assert run([occ("E1", "a"), occ("E2", "a")], [occ("L1", "a")]) == {
        group("merge", ("E1", "E2"), ("L1",), (("E1", "L1"), ("E2", "L1"))),
    }


# Rule 5: the type of each group that remains.


def test_one_earlier_occurrence_alone_is_gone() -> None:
    assert run([occ("E1", "a")], []) == {group("gone", ("E1",), ())}


def test_one_later_occurrence_alone_is_new() -> None:
    assert run([], [occ("L1", "a")]) == {group("new", (), ("L1",))}


def test_one_earlier_and_two_later_occurrences_are_a_split() -> None:
    assert run([occ("E1", "a", "b")], [occ("L1", "a"), occ("L2", "b")]) == {
        group("split", ("E1",), ("L1", "L2"), (("E1", "L1"), ("E1", "L2"))),
    }


def test_two_earlier_and_one_later_occurrences_are_a_merge() -> None:
    assert run([occ("E1", "a"), occ("E2", "b")], [occ("L1", "a", "b")]) == {
        group("merge", ("E1", "E2"), ("L1",), (("E1", "L1"), ("E2", "L1"))),
    }


def test_two_earlier_and_two_later_occurrences_are_ambiguous() -> None:
    earlier = [occ("E1", "a", "b"), occ("E2", "a", "b")]
    later = [occ("L1", "a", "b"), occ("L2", "a", "b")]
    pairs = tuple(itertools.product(("E1", "E2"), ("L1", "L2")))
    assert run(earlier, later) == {
        group("ambiguous", ("E1", "E2"), ("L1", "L2"), pairs),
    }


def test_a_group_that_no_rule_types_is_ambiguous() -> None:
    # E1 has one candidate, L1, but L1 has a second candidate, E2, so rule 6
    # accepts no pair. E2 and L2 are an accepted pair. E1 and L1 remain as a
    # group of one earlier and one later occurrence with an empty place, and
    # no row of rule 5 and no sentence of rule 6 types that group.
    earlier = [occ("E1", mechanism=("authentication",)), occ("E2", "a", "b")]
    later = [
        occ("L1", "a", mechanism=("authentication",)),
        occ("L2", "a", "b", mechanism=("encryption_in_transit",)),
    ]
    assert run(earlier, later) == {
        group("one-to-one", ("E2",), ("L2",), (("E2", "L1"),)),
        group("ambiguous", ("E1",), ("L1",), (("E1", "L1"), ("E2", "L1"))),
    }


# Rule 6: a finding with an empty place.


def test_an_empty_place_corresponds_to_its_one_candidate() -> None:
    assert run([occ("E1")], [occ("L1", "a")]) == {group("one-to-one", ("E1",), ("L1",))}


def test_two_empty_places_correspond_where_each_is_the_one_candidate() -> None:
    assert run([occ("E1")], [occ("L1")]) == {group("one-to-one", ("E1",), ("L1",))}


def test_an_empty_place_needs_the_mechanism_test() -> None:
    earlier = [occ("E1", mechanism=("authentication",))]
    later = [occ("L1", "a", mechanism=("encryption_in_transit",))]
    assert run(earlier, later) == {
        group("gone", ("E1",), ()),
        group("new", (), ("L1",)),
    }


def test_row_1_a_stated_place_wins_over_an_empty_place() -> None:
    assert run([occ("E1"), occ("E2", "a")], [occ("L1", "a")]) == {
        group("one-to-one", ("E2",), ("L1",), (("E1", "L1"),)),
        group("gone", ("E1",), (), (("E1", "L1"),)),
    }


@pytest.mark.parametrize("place", [(), ("a",)], ids=["empty", "stated"])
def test_row_2_two_empty_places_on_one_side_are_ambiguous(
    place: tuple[str, ...],
) -> None:
    assert run([occ("E1"), occ("E3")], [occ("L1", *place)]) == {
        group("ambiguous", ("E1", "E3"), ("L1",), (("E1", "L1"), ("E3", "L1"))),
    }


def test_row_3_an_empty_place_with_two_candidates_is_ambiguous() -> None:
    assert run([occ("E1")], [occ("L1"), occ("L2", "a")]) == {
        group("ambiguous", ("E1",), ("L1", "L2"), (("E1", "L1"), ("E1", "L2"))),
    }


def test_row_4_a_lone_empty_place_whose_candidates_are_paired_is_gone() -> None:
    earlier = [occ("E1"), occ("E2", "a"), occ("E3", "b")]
    later = [occ("L1", "a"), occ("L2", "b")]
    assert run(earlier, later) == {
        group("one-to-one", ("E2",), ("L1",), (("E1", "L1"),)),
        group("one-to-one", ("E3",), ("L2",), (("E1", "L2"),)),
        group("gone", ("E1",), (), (("E1", "L1"), ("E1", "L2"))),
    }


def test_row_4_mirrored_a_lone_empty_place_whose_candidates_are_paired_is_new() -> None:
    earlier = [occ("E1", "a"), occ("E2", "b")]
    later = [occ("L1"), occ("L2", "a"), occ("L3", "b")]
    assert run(earlier, later) == {
        group("one-to-one", ("E1",), ("L2",), (("E1", "L1"),)),
        group("one-to-one", ("E2",), ("L3",), (("E2", "L1"),)),
        group("new", (), ("L1",), (("E1", "L1"), ("E2", "L1"))),
    }


def test_row_5_an_empty_place_counts_its_candidates_before_any_pair() -> None:
    earlier = [occ("E1"), occ("E2", "a", "b")]
    later = [occ("L1", "a"), occ("L2", "a", "b")]
    assert run(earlier, later) == {
        group("one-to-one", ("E2",), ("L2",), (("E1", "L2"), ("E2", "L1"))),
        group(
            "ambiguous",
            ("E1",),
            ("L1",),
            (("E1", "L1"), ("E1", "L2"), ("E2", "L1")),
        ),
    }


def test_the_longer_example_reports_the_candidates_of_the_empty_place() -> None:
    earlier = [occ("E1"), occ("E2", "a")]
    later = [occ("L1", "a"), occ("L2", "b")]
    assert run(earlier, later) == {
        group("one-to-one", ("E2",), ("L1",), (("E1", "L1"),)),
        group("ambiguous", ("E1",), ("L2",), (("E1", "L1"), ("E1", "L2"))),
    }


def test_200_ties_on_each_side_are_one_ambiguous_group() -> None:
    # 200 occurrences on each side at one place give 40,000 compatible pairs
    # and no single best partner, so one group holds them all.
    labels = [f"{n:03}" for n in range(200)]
    earlier = [occ(f"E{label}", "a") for label in labels]
    later = [occ(f"L{label}", "a") for label in labels]
    (only,) = run(earlier, later)
    assert only.kind == "ambiguous"
    assert len(only.candidates) == 200 * 200


# Rule 3: the inputs are two sets.


def test_two_occurrences_with_one_label_on_one_side_are_refused() -> None:
    with pytest.raises(ValueError, match="E1"):
        run([occ("E1", "a"), occ("E1", "b")], [])


#: The synthetic cases of experiment 33 on #2913, as fixtures of this tree.
_GW, _REP, _DB = "process:api-gateway", "process:reporting", "store:db"
_STRIDE_PLACE = ("process:api",)


def _open(label: str, *mechanism: str) -> Occurrence[str]:
    return occ(label, *_STRIDE_PLACE, mechanism=mechanism, key="stride")


EXPERIMENT_33 = {
    "overlapping": ([occ("A", _GW, _REP)], [occ("B", _REP, _DB)]),
    "disjoint": ([occ("A", _GW)], [occ("B", _REP)]),
    "equal": ([occ("A", _GW, _REP)], [occ("B", _GW, _REP)]),
    "one side empty": ([occ("A")], [occ("B", _GW)]),
    "both empty": ([occ("A")], [occ("B")]),
    "empty hub": ([occ("A")], [occ("B", _GW), occ("C", _REP)]),
    "split": ([occ("A", _GW, _REP)], [occ("B", _GW), occ("C", _REP)]),
    "merge": ([occ("A", _GW), occ("C", _REP)], [occ("B", _GW, _REP)]),
    "chain": (
        [occ("A", _GW), occ("C", _REP)],
        [occ("B", _GW, _REP), occ("D", _REP, _DB)],
    ),
    "many-to-many block": (
        [occ("A1", _GW, _REP), occ("A2", _REP, _DB)],
        [occ("B1", _GW, _REP), occ("B2", _REP, _DB)],
    ),
    "duplicate on one side": ([occ("X1", _GW), occ("X2", _GW)], [occ("Y", _GW)]),
    "unit on one side only": ([occ("A", _GW)], [occ("B", _GW, key="V2.2.2")]),
    "open: equal mechanism": ([_open("A", "auth")], [_open("B", "auth")]),
    "open: disjoint mechanism": ([_open("A", "auth")], [_open("B", "tls")]),
    "open: split by mechanism": (
        [_open("A", "auth", "tls")],
        [_open("B", "auth"), _open("C", "tls")],
    ),
    "open: merge by mechanism": (
        [_open("A", "auth"), _open("C", "tls")],
        [_open("B", "auth", "tls")],
    ),
    "open: empty mechanism hub": (
        [_open("A")],
        [_open("B", "auth"), _open("C", "tls")],
    ),
    "open: two apart, two apart": (
        [_open("A1", "auth"), _open("A2", "tls")],
        [_open("B1", "auth"), _open("B2", "tls")],
    ),
    "open: duplicate on one side": (
        [_open("X1", "auth"), _open("X2", "auth")],
        [_open("Y", "auth")],
    ),
}


def _random_case(
    rng: random.Random,
) -> tuple[list[Occurrence[str]], list[Occurrence[str]]]:
    elements = ("a", "b", "c", "d")
    mechanisms = ("authentication", "encryption_in_transit", "flow:f1", "flow:f2")

    def draw(prefix: str) -> list[Occurrence[str]]:
        return [
            occ(
                f"{prefix}{n}",
                *rng.sample(elements, rng.randint(0, 3)),
                mechanism=tuple(rng.sample(mechanisms, rng.randint(0, 2))),
                key=rng.choice(("V1.1.1", "V1.1.2")),
            )
            for n in range(rng.randint(0, 5))
        ]

    return draw("E"), draw("L")


CASES = list(EXPERIMENT_33.values()) + [
    _random_case(random.Random(seed)) for seed in range(200)
]


def _orders(
    occurrences: list[Occurrence[str]], rng: random.Random
) -> list[list[Occurrence[str]]]:
    if len(occurrences) <= 3:
        return [list(order) for order in itertools.permutations(occurrences)]
    return [rng.sample(occurrences, len(occurrences)) for _ in range(6)]


@pytest.mark.parametrize(("earlier", "later"), CASES)
def test_each_permutation_of_each_input_gives_one_result(
    earlier: list[Occurrence[str]], later: list[Occurrence[str]]
) -> None:
    rng = random.Random(33)
    results = {
        run(one, other)
        for one in _orders(earlier, rng)
        for other in _orders(later, rng)
    }
    assert len(results) == 1


@pytest.mark.parametrize(("earlier", "later"), CASES)
def test_each_occurrence_is_in_exactly_one_correspondence(
    earlier: list[Occurrence[str]], later: list[Occurrence[str]]
) -> None:
    result = run(earlier, later)
    for side, occurrences in (("earlier", earlier), ("later", later)):
        held = [label for item in result for label in getattr(item, side)]
        assert sorted(held) == sorted(o.label for o in occurrences)
    for item in result:
        sizes = (len(item.earlier), len(item.later))
        assert item.kind != "one-to-one" or sizes == (1, 1)


@pytest.mark.parametrize(("earlier", "later"), CASES)
def test_a_label_never_chooses_a_pair(
    earlier: list[Occurrence[str]], later: list[Occurrence[str]]
) -> None:
    rename = {o.label: f"R{index}" for index, o in enumerate(reversed(earlier + later))}

    def relabel(o: Occurrence[str]) -> Occurrence[str]:
        return Occurrence(rename[o.label], o.key, o.place, o.mechanism)

    renamed = {
        Correspondence(
            item.kind,
            frozenset(rename[label] for label in item.earlier),
            frozenset(rename[label] for label in item.later),
            frozenset((rename[e], rename[l]) for e, l in item.candidates),
        )
        for item in run(earlier, later)
    }
    assert run([relabel(o) for o in earlier], [relabel(o) for o in later]) == renamed
