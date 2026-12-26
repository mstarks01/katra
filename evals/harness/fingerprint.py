"""A **Claim**'s identity as a value code computes, so two runs agree with no model
call.

A vote is worth collecting once. It is only worth collecting once if the thing
voted on can be recognised again in a later run, whose wording moves and whose
claim IDs are fresh every time. That recogniser is this module: a fingerprint
over the fields a claim carries, never over its prose.

It is versioned, and the version is the point. A fingerprint is a hash, so
improving the recogniser changes every key. That would be fatal if a vote stored
only the hash, so a vote stores its :class:`Components` instead. Re-keying the
whole ledger under a new version is then a pure recompute over stored fields:
offline, with no provider and no re-vote. A model-scored history has the problem
that a new scorer silently re-scores everything, with no way to recompute the
earlier numbers. This module answers it by making the re-score explicit, total and
free.

Every version reads the framework, the lane and the **scope** a claim was
reached in. Versions 4, 5 and 6 also read the endpoint-resolved **Element**
IDs (:data:`HASHES_PLACE`). An element ID is unique inside one **System Model**
and says nothing across two: ``store:landing-bucket`` is a slug two corpus
cases both derive, and without the scope case 03's disclosure claim about
partner extracts keys identically to case 12's about a supplier extract. Each
version refuses an empty scope.

Version 4 reads the action verb as written beside the place, because place
alone has a measured drawback. ``tests/test_evals_identity.py``'s ``endpoint subset``
row prices element agreement alone at 12 false splits of 169, 69 false merges of 92
candidate negatives, and the reference merges the frontier table in
``docs/agents/claim-identity.md`` carries. That table holds the reference
column, so this module does not state it.

The verb takes the candidate merges from 69 to 2.
It takes the false splits from 12 to 15 over 169 labelled pairs, which is the
whole price. Scored against the recorded labels, the verb rule agrees on 244/261.
Element agreement alone agrees on 169/261.

Version 5 reads a catalog identifier instead of an action, beside the
elements the claim names: ASVS's ``V6.2.1``, in the chapter it was ruled in.

Version 6 reads the action through :data:`~evals.harness.verbs.EQUIVALENT`,
so two verbs the labels cannot separate key alike. Version 4 hashes the verb
as written, so it keys ``forge`` and ``inject`` apart while the matcher's
:func:`~evals.harness.verbs.same_action` matches them: under it, a vote on a
``forge`` claim misses an ``inject`` one the scorer matched. The version is in
the value, so a ledger row keyed at 4 re-keys to 6 by recomputation and never
compares across the table change by accident.

Version 7 reads the catalog identifier and no element (rule 2 of ADR 0183).
A catalog identifier identifies the Claim, so the key of a catalog Claim is
its unit. The place of a catalog Claim moves between runs, so the place stays
in :class:`Components`, and :func:`~katra.correspondence.correspond` compares
it beside the key.

Every version stays computable, and that is not a compatibility shim. Which rule
keys a package is :data:`VERSION_FOR`, and the entries follow from what a
package's claims are. A ledger row written under an older rule re-keys by
recomputation rather than by a re-vote.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from evals.harness.content import stored_version
from evals.harness.identity import CaseFlows, endpoint_form
from evals.harness.verbs import canonical_verb, check_verb
from katra.claims import FrameworkName
from katra.frameworks import PACKAGES
from katra.frameworks.asvs.record import requirement_of
from katra.sources import text_digest

#: The version a caller gets when it does not choose. Bumping it is a re-keying
#: event, so it is a reviewed edit rather than a default that drifts — and a
#: cheap one, because :func:`~evals.harness.ledger.rekey` recomputes the whole
#: ledger from stored components with no re-vote and no provider.
#:
#: Which rule keys each framework's findings. **Keyed, never branched**, and
#: checked against ``PACKAGES`` by ``tests/test_evals_fingerprint.py`` — a table
#: nobody compares to its registry fails as quietly as a branch.
#:
#: The entries are not a preference. They follow from what a package's claims
#: are: an open claim set has no identifier behind it, so the action is half of
#: what makes two claims one finding and the rule must read it. A claim carrying
#: a catalog requirement identifier takes its identity from that identifier,
#: composes no verb, and its key holds the identifier and no place.
#:
#: So a package added to ``PACKAGES`` and missing here raises at the first
#: finding it produces, which is the question its author should answer: does
#: this package's claim carry its own identity, or compose one?
VERSION_FOR: dict[FrameworkName, int] = {
    "stride": 6,
    "asvs": 7,
}

#: How a package's claim names its catalog identifier, read off the claim ID.
#: **Keyed, never branched**, and checked against ``PACKAGES`` by
#: ``tests/test_evals_fingerprint.py``.
#:
#: ``None`` is a declaration and not a hole: it says this package's claims carry
#: no identifier, so its findings compose one from an action and a place. The
#: ASVS entry is that package's own parser — the identifier is the standard's,
#: and only the package that owns the catalog can read it out of a claim ID.
IDENTIFIER_OF: dict[FrameworkName, Callable[[str], str] | None] = {
    "stride": None,
    "asvs": requirement_of,
}


#: Every version this module can compute. A key missing here raises rather than
#: falling back — a fingerprint quietly computed under the wrong rule is a vote
#: silently attached to the wrong finding.
SUPPORTED_VERSIONS = (4, 5, 6, 7)

#: Which component each version reads on top of the framework, lane and scope
#: every version hashes.
#:
#: **Keyed, never branched.** An ``if version == 4`` beside an ``if version ==
#: 5`` at every site that composed a claim would be one copy of the table at
#: each site, and a new version would have to find each copy.
#: :func:`key_claim` reads this instead, so a caller offers everything its claim
#: carries and the version decides what is kept.
#:
#: ``test_every_supported_version_declares_what_it_reads`` checks it against
#: :data:`SUPPORTED_VERSIONS` in both directions, because a table nobody
#: compares to its registry fails as quietly as a branch.
#: ``action`` is the verb read through the equivalence table; ``verb`` is the
#: verb as written. Both require a verb on the claim.
EXTRA_COMPONENT: dict[int, str] = {
    4: "verb",
    5: "identifier",
    6: "action",
    7: "identifier",
}

#: For each version, ``True`` where :func:`fingerprint` hashes the folded
#: targets. **Keyed, never branched**, and
#: checked against :data:`SUPPORTED_VERSIONS` by
#: ``tests/test_evals_fingerprint.py``. A version that hashes no targets still
#: keeps them in :class:`Components`, because the correspondence reads the
#: place from them.
HASHES_PLACE: dict[int, bool] = {
    4: True,
    5: True,
    6: True,
    7: False,
}


class FingerprintError(ValueError):
    """The components cannot be fingerprinted under the version asked for."""


@dataclass(frozen=True)
class Components:
    """What a fingerprint is computed from, kept beside every vote.

    Stored rather than derived so that a version bump re-keys the ledger by
    recomputation. ``verb`` is optional because versions 5 and 7 read an
    identifier instead; asking for version 4 or 6 without it is an error rather
    than a fingerprint over a silent empty string.

    ``targets`` arrives already endpoint-resolved — the caller holds the
    **Data Flow** map, and a component that re-resolved on every hash would make
    the value depend on a lookup rather than on itself.
    """

    framework: FrameworkName
    lane: str
    targets: tuple[str, ...]
    verb: str | None = None
    #: The catalog identifier this claim names, for a package whose claims carry
    #: one. ``None`` for a package that composes an identity instead, and
    #: versions 5 and 7 refuse to hash without it.
    identifier: str | None = None
    #: Which system this claim was reached in — the case ID, everywhere a claim
    #: is keyed today. It names the **System Model**, and not a place in it: an
    #: **Element ID** is unique inside one System Model and two models may
    #: derive one slug, so without this a claim about one system keys
    #: identically to a claim about another. Every version refuses an empty one.
    scope: str = ""
    #: The controls the claim's grounds say are unstated or missing, sorted,
    #: from :func:`~katra.claim_identity.grounded_mechanism`. **Not part of
    #: the fingerprint**: it tells apart two findings that share one key, by
    #: :func:`~katra.claim_identity.distinct_mechanisms`, and a vote stored
    #: without it reads as empty, which binds on the key alone (ADR 0060).
    mechanism: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "framework": self.framework,
            "lane": self.lane,
            "targets": list(self.targets),
            "verb": self.verb,
            "identifier": self.identifier,
            "scope": self.scope,
            "mechanism": list(self.mechanism),
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Components:
        try:
            return cls(
                framework=raw["framework"],
                lane=raw["lane"],
                targets=tuple(raw["targets"]),
                verb=raw.get("verb"),
                identifier=raw.get("identifier"),
                scope=raw.get("scope", ""),
                mechanism=tuple(raw.get("mechanism", ())),
            )
        except (KeyError, TypeError) as exc:
            raise FingerprintError(f"malformed components: {exc}") from exc


def identifier_of(framework: FrameworkName, claim_id: str) -> str | None:
    """The catalog identifier inside one claim ID, or ``None``.

    ``None`` where the package declares no parser, which is what a claim set
    with no catalog behind it means. A package that declares one and produces a
    claim ID it cannot read raises here rather than keying the finding under an
    empty identifier, where every unreadable ID would collapse into one.
    """
    try:
        reader = IDENTIFIER_OF[framework]
    except KeyError:
        raise FingerprintError(
            f"no identifier reader is declared for {framework!r};"
            " add it to IDENTIFIER_OF — that package's own parser if its claims"
            " name a catalog requirement, None if they compose an identity"
        ) from None
    if reader is None:
        return None
    identifier = reader(claim_id)
    if not identifier:
        raise FingerprintError(
            f"{framework!r} declares a catalog identifier and {claim_id!r}"
            " carries none; a claim ID its own package cannot read is a defect"
            " in the package, never a finding to key"
        )
    return identifier


def lane_field(framework: FrameworkName) -> str:
    """Which field of this package's claim carries its lane.

    Read off the package's ``id_rule``, which is the field the graph stamps the
    lane into. A package names its lane in its own terms: STRIDE reaches a claim
    in a category, ASVS in a chapter.

    Raises on a package that declares no lane field, for the same reason
    :func:`version_for` raises on an unknown package: a claim whose lane cannot
    be read keys under a constant, so two findings in two lanes at one place
    become one fingerprint and one vote answers for both.
    """
    package = PACKAGES.get(framework)
    field = package.id_rule.lane_field if package else None
    if not field:
        raise FingerprintError(
            f"no lane field is declared for {framework!r}; its package's"
            " id_rule must name the field the graph stamps the lane into"
        )
    return field


def version_for(framework: FrameworkName) -> int:
    """Which fingerprint version keys this framework's findings.

    Raises on a framework the table does not name, rather than falling back to
    a default — a package quietly keyed under another's rule would produce a
    ledger whose rows nobody could tell apart, and the version in the value
    would say the wrong thing. There is no default to fall back to: this table
    is the only answer to which rule keys a package, and a single value standing
    in for it is what made every ASVS vote fail while STRIDE's passed.
    """
    try:
        return VERSION_FOR[framework]
    except KeyError:
        raise FingerprintError(
            f"no fingerprint version is declared for {framework!r};"
            " add it to VERSION_FOR — 6 if its claims compose an identity from"
            " an action and a place, 7 if they name a catalog requirement"
        ) from None


def components_for(
    framework: FrameworkName,
    lane: str,
    element_ids: Iterable[str],
    flows: CaseFlows,
    verb: str | None,
    identifier: str | None,
    scope: str,
    mechanism: Iterable[str] = (),
) -> Components:
    """Build the components for one claim, resolving its elements once.

    ``element_ids`` goes through :func:`~evals.harness.identity.endpoint_form`,
    which replaces a cited **Data Flow** with the two elements it runs between
    and drops a **Trust Boundary**. That is what makes one place in the graph
    spell one way: the corpus carries the same finding cited as a flow by one
    writer and as the process at the end of that flow by another, and without
    this they would fingerprint differently.
    """
    if verb is not None:
        check_verb(verb)
    return Components(
        framework=framework,
        lane=lane,
        targets=tuple(sorted(endpoint_form(element_ids, flows))),
        verb=verb,
        identifier=identifier,
        scope=scope,
        mechanism=tuple(sorted(mechanism)),
    )


def fingerprint(components: Components, version: int) -> str:
    """The identity of a claim, as ``v<version>:<16 hex>``.

    The version rides in the value rather than beside it, so a ledger holding
    two versions cannot silently compare across them: the strings differ in
    their first characters, and nothing has to remember to check a field.

    Sixteen hex characters — 64 bits — because the population is a corpus, not a
    namespace: at ten thousand findings the chance of any collision is about one
    in fifty billion, and a shorter value is one a person can read out loud
    while pointing at a row in the ledger.
    """
    if version not in SUPPORTED_VERSIONS:
        raise FingerprintError(
            f"version {version!r} is not one this build computes"
            f" ({', '.join(str(known) for known in SUPPORTED_VERSIONS)})"
        )
    place = sorted(components.targets) if HASHES_PLACE[version] else []
    parts = [components.framework, components.lane, *place]
    if not components.scope:
        raise FingerprintError(
            f"version {version} reads the scope a claim was reached in and"
            " this claim names none; pass the case ID, whose absence would"
            " key two systems' claims about one element slug alike"
        )
    parts.append(components.scope)
    if EXTRA_COMPONENT[version] in ("verb", "action"):
        if components.verb is None:
            raise FingerprintError(
                f"version {version} reads the action verb and this claim"
                " carries none; assign one from evals.harness.verbs"
            )
        verb = check_verb(components.verb)
        parts.append(
            canonical_verb(verb) if EXTRA_COMPONENT[version] == "action" else verb
        )
    if EXTRA_COMPONENT[version] == "identifier":
        if not components.identifier:
            raise FingerprintError(
                f"version {version} reads a catalog identifier and this claim"
                " names none; key a claim that composes its identity at a"
                " version that reads an action"
            )
        parts.append(components.identifier)
    # NUL joins the parts because it cannot occur in any of them, so no value
    # can impersonate a boundary between two others.
    digest = text_digest("\0".join(parts))
    return f"v{version}:{digest[:16]}"


def key_claim(
    framework: FrameworkName,
    scope: str,
    lane: str,
    element_ids: Iterable[str],
    flows: CaseFlows,
    verb: str | None,
    identifier: str | None = None,
    mechanism: Iterable[str] = (),
) -> tuple[str, Components]:
    """One claim's fingerprint and components, under its own framework's rule.

    The single spelling of "which version keys this package, and which
    component that version reads". Every site that keys a produced claim goes
    through here — the review queue, the scorer, the sitting page, the writing
    instrument and the tests that stand in for them — so an edit to the rule
    here reaches each of them, and none counts a finding under one key while
    another asks about it under a second key.

    ``scope`` is positional and second, beside the framework, because it names
    the **System Model** that an **Element ID** does not carry, and a caller
    that omitted it would key two systems' claims alike. Every caller holds a
    case ID at the point it keys, so there is nothing to default to.

    **Offer everything the claim carries.** ``verb`` and ``identifier`` are
    both taken and :data:`EXTRA_COMPONENT` drops whichever the version does not
    read, rather than each caller deciding. A caller that guessed would compose
    a verb into an ASVS key, and the ledger would hold two spellings of one
    finding with nothing to say which was right.

    Returns the fingerprint first because every caller wants it, and the
    components beside it because the queue stores them on the vote — that is
    what lets :func:`~evals.harness.ledger.rekey` recompute the whole ledger
    under a new version with no re-vote.
    """
    version = version_for(framework)
    reads = EXTRA_COMPONENT[version]
    components = components_for(
        framework,
        lane,
        element_ids,
        flows,
        verb=verb if reads in ("verb", "action") else None,
        identifier=identifier if reads == "identifier" else None,
        scope=scope,
        mechanism=mechanism,
    )
    return fingerprint(components, version=version), components


def fingerprint_version(value: str) -> int:
    """Which version produced this fingerprint, read back off the value by
    :func:`~evals.harness.content.stored_version`."""
    version = stored_version(value, "v")
    if version is None:
        raise FingerprintError(f"{value!r} is not a fingerprint")
    return version
