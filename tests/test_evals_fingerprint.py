"""The fingerprint is the recogniser a vote hangs on, so it is pinned hard.

Three properties, each of which a vote ledger depends on and none of which is
visible from reading a hash: the value is stable across orderings and rewordings,
it is *not* stable across a real difference, and a version bump re-keys by
recomputation rather than by losing the components.

Deterministic and free of provider calls, so it gates on every PR.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from evals.harness import fingerprint as fingerprint_module
from evals.harness.fingerprint import (
    EXTRA_COMPONENT,
    HASHES_PLACE,
    IDENTIFIER_OF,
    SUPPORTED_VERSIONS,
    VERSION_FOR,
    Components,
    FingerprintError,
    components_for,
    fingerprint,
    fingerprint_version,
    identifier_of,
    key_claim,
    lane_field,
    version_for,
)
from evals.harness.reference import ReferenceRequirement, ReferenceThreat
from evals.harness.verbs import VerbError
from katra.frameworks import PACKAGES
from tests.test_parsing import ISDIGIT_TRAPS

FLOWS = {
    "flow:entity:shopper>process:storefront-api>place-order": (
        "entity:shopper",
        "process:storefront-api",
    ),
}


def test_element_order_does_not_change_the_value():
    """``affected_element_ids`` is a list whose order no rule reads."""
    one = Components(
        "stride", "spoofing", ("process:a", "store:b"), verb="read", scope="01"
    )
    other = replace(one, targets=("store:b", "process:a"))
    assert fingerprint(one, version=6) == fingerprint(other, version=6)


def test_a_flow_and_its_endpoints_fingerprint_alike():
    """The corpus carries one finding cited both ways; both must recognise."""
    as_flow = components_for(
        "stride",
        "spoofing",
        ["flow:entity:shopper>process:storefront-api>place-order"],
        FLOWS,
        verb="replay",
        scope="01",
        identifier=None,
        mechanism=(),
    )
    as_endpoints = components_for(
        "stride",
        "spoofing",
        ["entity:shopper", "process:storefront-api"],
        FLOWS,
        verb="replay",
        scope="01",
        identifier=None,
        mechanism=(),
    )
    assert fingerprint(as_flow, version=6) == fingerprint(as_endpoints, version=6)


def test_a_trust_boundary_citation_is_dropped():
    """A zone is the context a claim sits in, not the thing it is about."""
    with_zone = components_for(
        "stride",
        "spoofing",
        ["process:a", "boundary:dmz"],
        FLOWS,
        verb="read",
        scope="01",
        identifier=None,
        mechanism=(),
    )
    without = components_for(
        "stride",
        "spoofing",
        ["process:a"],
        FLOWS,
        verb="read",
        scope="01",
        identifier=None,
        mechanism=(),
    )
    assert fingerprint(with_zone, version=6) == fingerprint(without, version=6)


def test_a_different_lane_target_or_framework_is_a_different_finding():
    base = Components("stride", "spoofing", ("process:a",), verb="read", scope="01")
    assert fingerprint(base, version=6) != fingerprint(
        replace(base, lane="tampering"), version=6
    )
    assert fingerprint(base, version=6) != fingerprint(
        replace(base, targets=("process:b",)), version=6
    )
    assert fingerprint(base, version=6) != fingerprint(
        replace(base, framework="asvs"), version=6
    )
    assert fingerprint(base, version=6) != fingerprint(
        replace(base, verb="alter"), version=6
    ), "the action is what version 6 reads; two actions are two findings"


def test_the_version_table_covers_every_package():
    """A table nobody compares to its registry fails as quietly as an ``if``."""
    assert set(VERSION_FOR) == set(PACKAGES)
    assert all(version in SUPPORTED_VERSIONS for version in VERSION_FOR.values())


def test_every_supported_version_declares_what_it_reads():
    """The table against its registry, both directions.

    A version this build computes and does not appear in ``EXTRA_COMPONENT``
    would raise a ``KeyError`` inside ``key_claim`` rather than compose
    anything; a version declared here and absent from ``SUPPORTED_VERSIONS``
    is a rule nothing can hash. Either way the entry has to be added in both
    places or in neither.
    """
    assert set(EXTRA_COMPONENT) == set(SUPPORTED_VERSIONS)
    assert set(HASHES_PLACE) == set(SUPPORTED_VERSIONS)


@pytest.mark.parametrize("version", SUPPORTED_VERSIONS)
def test_the_table_and_the_hash_agree_about_what_a_version_reads(version):
    """``EXTRA_COMPONENT`` says what ``fingerprint`` refuses to hash without.

    The table decides what ``key_claim`` composes and ``fingerprint`` decides
    what it will not hash. Those are two spellings of one fact, so a version
    whose entry names a component the hash does not require — or omits one it
    does — is the drift this pins.
    """
    without = Components(
        "stride", "spoofing", ("process:a",), scope="01-payments-checkout"
    )
    reads = EXTRA_COMPONENT[version]
    with pytest.raises(FingerprintError):
        fingerprint(without, version=version)
    field = "identifier" if reads == "identifier" else "verb"
    supplied = replace(without, **{field: "read" if field == "verb" else "V6.2.1"})
    assert fingerprint(supplied, version=version)


def test_version_6_keys_two_equivalent_verbs_alike():
    """The matcher and the vote key read "one action" through one table.

    Version 6 reads the canonical verb, so a vote on a `forge` claim answers
    the `inject` draft that the scorer matches to it.
    """
    from evals.harness.verbs import EQUIVALENT

    group = sorted(EQUIVALENT[0])
    left = Components("stride", "tampering", ("process:a",), verb=group[0], scope="01")
    right = replace(left, verb=group[1])
    assert fingerprint(left, version=6) == fingerprint(right, version=6)
    outside = replace(left, verb="flood")
    assert fingerprint(left, version=6) != fingerprint(outside, version=6)


@pytest.mark.parametrize("version", SUPPORTED_VERSIONS)
def test_the_place_table_and_the_hash_agree(version):
    """A change of the targets changes the key exactly where ``HASHES_PLACE``
    says that the version hashes them."""
    here = Components(
        "stride",
        "spoofing",
        ("process:a",),
        verb="read",
        identifier="V6.2.1",
        scope="01",
    )
    there = replace(here, targets=("store:b",))

    moved = fingerprint(here, version=version) != fingerprint(there, version=version)
    assert moved == HASHES_PLACE[version]


@pytest.mark.parametrize("version", SUPPORTED_VERSIONS)
def test_every_version_refuses_an_empty_scope(version):
    """A key without its scope names no System Model."""
    full = Components(
        "stride",
        "spoofing",
        ("process:a",),
        verb="read",
        identifier="V6.2.1",
        scope="01-payments-checkout",
    )
    with pytest.raises(FingerprintError, match="scope"):
        fingerprint(replace(full, scope=""), version=version)
    assert fingerprint(full, version=version)


def test_an_undeclared_framework_raises_rather_than_defaulting():
    """A package quietly keyed under the weaker rule is a ledger nobody can read."""
    with pytest.raises(FingerprintError, match="no fingerprint version"):
        version_for("nothing-declares-this")


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_the_lane_field_is_the_one_the_graph_stamps(framework):
    """The other half of a key, read off the package rather than a copy of it."""
    assert lane_field(framework) == PACKAGES[framework].id_rule.lane_field


def test_a_package_with_no_declared_lane_field_raises():
    """A fallback would key every finding of one package under one lane."""
    with pytest.raises(FingerprintError, match="no lane field"):
        lane_field("nothing-declares-this")


def test_each_package_names_its_lane_in_its_own_terms():
    """STRIDE reaches a claim in a category, ASVS in a chapter."""
    assert (lane_field("stride"), lane_field("asvs")) == ("category", "chapter")


def test_the_declared_versions_follow_from_what_a_claim_carries():
    """STRIDE composes an identity; ASVS's claims name one in a catalog."""
    assert version_for("stride") == 6
    assert version_for("asvs") == 7


class TestTwoSystemsAreTwoPlaces:
    """The reason for the scope, over the two corpus claims that collided.

    ``store:landing-bucket`` is a slug case 03 and case 12 both derive, and both
    cases record a ``read`` disclosure claim about it. Without the scope they
    fingerprint alike, so the review queue shows one and hides the other, and a
    vote on either answers for both — across two systems, two source texts, and
    two tiers.
    """

    PLACE = ("stride", "information-disclosure", ("store:landing-bucket",))

    def test_one_element_slug_in_two_systems_is_two_findings(self):
        pipeline = Components(*self.PLACE, verb="read", scope="03-batch-data-pipeline")
        portal = Components(*self.PLACE, verb="read", scope="12-overclaiming-portal")

        assert fingerprint(pipeline, version=6) != fingerprint(portal, version=6)

    def test_one_claim_keys_the_same_twice(self):
        first = Components(*self.PLACE, verb="read", scope="03-batch-data-pipeline")
        second = Components(*self.PLACE, verb="read", scope="03-batch-data-pipeline")

        assert fingerprint(first, version=6) == fingerprint(second, version=6)


class TestACatalogIdentifierIsHalfTheKey:
    """The key of a catalog Claim holds the requirement it names.

    Without the requirement, two requirements ruled in one chapter would share
    a fingerprint, and one vote would answer for both.
    """

    def test_two_requirements_in_one_chapter_are_two_findings(self):
        place = ("asvs", "authentication", ("process:web-app",))
        first = Components(*place, identifier="V6.2.1", scope="01")
        second = replace(first, identifier="V6.2.2")

        assert fingerprint(first, version=7) != fingerprint(second, version=7)

    def test_the_same_requirement_in_one_place_is_one_finding(self):
        place = ("asvs", "authentication", ("process:web-app",))

        assert fingerprint(
            Components(*place, identifier="V6.2.1", scope="01"), version=7
        ) == fingerprint(Components(*place, identifier="V6.2.1", scope="01"), version=7)

    def test_a_claim_naming_no_requirement_fails_closed(self):
        """Never a key composed over an empty identifier."""
        with pytest.raises(FingerprintError, match="version 7"):
            fingerprint(
                Components("asvs", "authentication", ("process:web-app",), scope="01"),
                version=7,
            )

    def test_the_identifier_comes_out_of_the_package_that_owns_the_catalog(self):
        assert identifier_of("asvs", "v5.0.0-6.2.1") == "V6.2.1"
        assert identifier_of("stride", "S-01") is None

    def test_an_unreadable_claim_id_raises_rather_than_keying_on_nothing(self):
        with pytest.raises(FingerprintError, match="carries none"):
            identifier_of("asvs", "S-01")

    def test_the_identifier_table_covers_every_package(self):
        assert set(IDENTIFIER_OF) == set(PACKAGES)

    def test_a_reference_claim_declares_what_its_package_reads(self):
        """A mark on a corpus claim and a vote on a live finding key alike.

        The reference record answers for its own package, exactly as it answers
        for its lane, so a package that ships a new record type carries its
        identifier here with no table to edit.
        """
        requirement = ReferenceRequirement(
            claim="the session token is replaced on authentication",
            tier="must-find",
            chapter="session-management",
            requirement="V7.2.4",
        )
        assert requirement.identifier == identifier_of("asvs", "v5.0.0-7.2.4")

        threat = ReferenceThreat(
            claim="an attacker replays a captured reading",
            tier="must-find",
            affected_element_ids=("process:web-app",),
            category="spoofing",
            severity={"likelihood": "medium", "impact": "medium"},
        )
        assert threat.identifier is None

    def test_a_package_with_no_declared_reader_raises(self):
        with pytest.raises(FingerprintError, match="no identifier reader"):
            identifier_of("nothing-declares-this", "x")

    def test_the_components_carry_the_identifier_through_the_ledger(self):
        """A vote stores its components, so a re-key has to find it again."""
        components = Components(
            "asvs",
            "authentication",
            ("process:web-app",),
            identifier="V6.2.1",
            scope="01",
        )

        assert Components.from_json(components.to_json()) == components


class TestACatalogClaimIsKeyedByItsUnit:
    """Version 7: the framework, the lane, the identifier and the scope.

    The fingerprint of a catalog Claim holds no place (rule 2 of ADR 0183).
    The correspondence compares the place beside the key, so ``Components``
    keeps the targets.
    """

    UNIT = ("asvs", "authentication")

    def test_two_places_of_one_unit_have_one_key(self):
        here = Components(
            *self.UNIT, ("process:web-app",), identifier="V6.2.1", scope="01"
        )
        there = replace(here, targets=("store:users",))

        assert fingerprint(here, version=7) == fingerprint(there, version=7)

    def test_two_scopes_of_one_unit_have_two_keys(self):
        """The scope names the System Model that the Claim was reached in."""
        first = Components(
            *self.UNIT, ("process:web-app",), identifier="V6.2.1", scope="01"
        )
        second = replace(first, scope="12-overclaiming-supplier-portal")

        assert fingerprint(first, version=7) != fingerprint(second, version=7)

    def test_two_units_have_two_keys(self):
        first = Components(*self.UNIT, (), identifier="V6.2.1", scope="01")

        assert fingerprint(first, version=7) != fingerprint(
            replace(first, identifier="V6.2.2"), version=7
        )

    def test_the_components_keep_the_place(self):
        """The correspondence reads the place from the stored components."""
        _, components = key_claim(
            "asvs", "01", "authentication", ["process:web-app"], FLOWS, None, "V6.2.1"
        )

        assert components.targets == ("process:web-app",)


def test_the_two_readers_of_a_catalog_key_agree():
    """``finding_key`` and ``key_claim`` key a catalog Claim by its unit.

    Two catalog Claims have one fingerprint exactly where they have one
    ``finding_key``, one lane and one scope. The place is in neither key.
    """
    from itertools import product

    from katra.claim_identity import finding_key
    from tests.test_asvs import sample_asvs_claim

    claims = [
        sample_asvs_claim(claim_id, chapter).model_copy(
            update={"affected_element_ids": list(place)}
        )
        for (claim_id, chapter), place in product(
            [
                ("v5.0.0-6.2.1", "authentication"),
                ("v5.0.0-6.2.2", "authentication"),
                ("v5.0.0-7.2.4", "session-management"),
            ],
            [(), ("process:web-app",), ("entity:customer",)],
        )
    ]
    keyed = [
        (
            claim,
            scope,
            key_claim(
                "asvs",
                scope,
                claim.chapter,
                claim.affected_element_ids,
                FLOWS,
                None,
                identifier_of("asvs", claim.id),
            )[0],
        )
        for claim, scope in product(claims, ["01", "02"])
    ]

    for (one, one_scope, one_key), (other, other_scope, other_key) in product(
        keyed, repeat=2
    ):
        same = (
            finding_key(one, FLOWS) == finding_key(other, FLOWS)
            and one.chapter == other.chapter
            and one_scope == other_scope
        )
        assert (one_key == other_key) == same, (one.id, other.id)


def test_the_version_is_readable_off_the_value():
    """A ledger holding two versions cannot silently compare across them."""
    value = fingerprint(
        Components("stride", "spoofing", ("process:a",), verb="read", scope="01"),
        version=6,
    )
    assert value.startswith("v6:")
    assert fingerprint_version(value) == 6
    with pytest.raises(FingerprintError, match="is not a fingerprint"):
        fingerprint_version("deadbeef")


def test_version_six_without_a_verb_fails_closed():
    """Never a hash over a silent empty string, which would collide widely."""
    with pytest.raises(FingerprintError, match="carries none"):
        fingerprint(
            Components("stride", "spoofing", ("process:a",), scope="01"), version=6
        )


@pytest.mark.parametrize("version", [4, 5])
def test_a_version_before_6_is_not_computed(version):
    """Each mark and each vote has a key at version 6 or 7, so the code computes
    no older rule."""
    full = Components(
        "stride",
        "spoofing",
        ("process:a",),
        verb="read",
        identifier="V6.2.1",
        scope="01",
    )
    with pytest.raises(FingerprintError, match="not one this build computes"):
        fingerprint(full, version=version)


def test_an_unknown_version_raises_rather_than_falling_back():
    with pytest.raises(FingerprintError, match="not one this build computes"):
        fingerprint(
            Components("stride", "spoofing", ("process:a",), scope="01"), version=99
        )


def test_an_unknown_verb_fails_where_the_claim_is_built():
    with pytest.raises(VerbError):
        components_for(
            "stride",
            "spoofing",
            ["process:a"],
            FLOWS,
            verb="exfiltrate",
            identifier=None,
            scope="01",
            mechanism=(),
        )


def test_components_round_trip_so_a_version_bump_is_a_recompute():
    """The property the ledger rests on: re-keying needs no re-vote."""
    original = Components(
        "stride", "spoofing", ("process:a", "store:b"), verb="read", scope="01"
    )
    restored = Components.from_json(original.to_json())

    assert restored == original
    assert fingerprint(restored, version=6) == fingerprint(original, version=6)


def test_malformed_components_are_refused_by_name():
    with pytest.raises(FingerprintError, match="malformed components"):
        Components.from_json({"framework": "stride", "lane": "spoofing"})


def test_components_without_a_scope_are_refused_by_name():
    """Each supported version reads the scope, so stored components hold one."""
    stored = Components(
        "stride", "spoofing", ("process:a",), verb="read", scope="01"
    ).to_json()
    del stored["scope"]

    with pytest.raises(FingerprintError, match="malformed components: 'scope'"):
        Components.from_json(stored)


def test_no_entry_point_defaults_the_version_a_package_is_keyed_under():
    """The rule that keys a package is a table, so nothing may stand in for it.

    `VERSION_FOR` is a complete table, checked against `PACKAGES`. A caller
    that takes its version from a constant instead of the table still fails
    every ASVS vote. A complete table that a caller can bypass is the same
    defect as an `if`, one level down, and a default is how a caller bypasses
    one silently: the call site that forgets looks exactly like the call site
    that meant it.

    So a version parameter has no default anywhere. A caller that omits it fails
    at the call, which is where somebody can see it.
    """
    import inspect

    from evals.harness import ledger

    defaulted = []
    for module in (fingerprint_module, ledger):
        for name, function in vars(module).items():
            if not inspect.isfunction(function):
                continue
            parameter = inspect.signature(function).parameters.get("version")
            if (
                parameter is not None
                and parameter.default is not inspect.Parameter.empty
            ):
                if parameter.default is None:
                    continue  # an explicit "ask the table for me"
                defaulted.append(f"{module.__name__}.{name}")

    assert not defaulted, (
        f"{defaulted} default the fingerprint version. Which rule keys a package"
        " is VERSION_FOR's answer, and a default is a single rule standing in"
        " for a table with one row per package."
    )


class TestReadingAVersionBackOffAValue:
    """``fingerprint_version`` refuses by name; it must not raise on the way there."""

    def test_a_version_reads_as_itself(self):
        assert fingerprint_version("v3:abcdef") == 3

    @pytest.mark.parametrize("head", ISDIGIT_TRAPS)
    def test_a_shape_isdigit_gets_wrong_is_not_a_fingerprint(self, head):
        """``str.isdigit`` is the wrong guard, in two ways.

        It passes ``"²"``, which ``int`` refuses with a ``ValueError``, and a
        string past 4300 digits, which ``int`` also refuses, so a preflight
        that means to name a malformed value would raise a traceback instead.
        It also passes a fullwidth digit that ``int`` *accepts*, which would
        give one version two spellings.
        """
        assert head.isdigit(), "this case only means something while isdigit passes it"
        with pytest.raises(FingerprintError, match="is not a fingerprint"):
            fingerprint_version(f"v{head}:abcdef")
