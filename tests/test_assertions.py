"""The assertion catalog: its registry, its identity rule and its gate.

Three groups. The registry is held to the vocabularies and to the element
schema, so a predicate that names a subject type or a graph field neither
declares fails here. The identity rule is held to what ADR 0034 says it is: a
pure function of four parts, and not a cross-run alignment. The gate has one
test per refusal, plus the three audit probes (#925) this layer answers and the
one it deliberately does not.
"""

import dataclasses
import hashlib
import itertools
import json
import re
from collections.abc import Iterator, Mapping
from typing import Any, get_args
from unittest.mock import Mock

import pytest
from pydantic import BaseModel, ValidationError

from katra import assertions, grounding
from katra.analysis import held_state
from katra.assertions import (
    _QUALIFIED_BECAUSE,
    ABSENT,
    BASIS_RANK,
    CATALOG_REFUSALS,
    EQUIVALENT_FACTS,
    GATE_REFUSALS,
    GRAPH_BOUND,
    MAX_ASSERTIONS,
    MAX_CUT_SHOWN,
    MAX_JOB_ASSERTIONS,
    MAX_SPANS,
    MAX_SUBJECTS,
    PROJECTION_EFFECT,
    PROJECTS_UNDER,
    QUALIFIED_SPELLING,
    REGISTRY,
    REGISTRY_VERSION,
    SUBJECT_PREFIXES,
    UNIVERSAL_TERMS,
    AssertCall,
    Assertion,
    AssertionCatalog,
    AssertionProposal,
    AssertionRecord,
    Assessment,
    Basis,
    CatalogIssue,
    CatalogIssueCode,
    CatalogProposal,
    OwnerQuestion,
    Predicate,
    PredicateName,
    Projection,
    ProjectionReason,
    Qualifier,
    QualifierKind,
    Quarantined,
    QuoteProposal,
    SpanSection,
    Subject,
    SubjectType,
    SupportSpan,
    _element_id_by_name,
    admissible,
    answers_of,
    assertion_id,
    catalog_issues,
    conflicts,
    contradiction_issues,
    contradictions,
    disagree,
    disputed,
    graph_value,
    identity_parts,
    offered,
    place_identity,
    project,
    projected_attribute,
    projection_fields,
    qualified,
    quarantine,
    read_assertion_id,
    referent_type,
    settled,
    span_source,
    spans_for,
    subject_id,
    support_span,
    writes_an_answer,
)
from katra.claims import Ground
from katra.evidence import evidence_catalog, unknown_evidence_ref
from katra.fact_writes import fact_rows
from katra.grounding import normalize
from katra.install_paths import DEFAULT_PROMPTS_DIR
from katra.sections import PlanSection, SectionVoice, Turns
from katra.sources import ANSWERS_LABEL, MAX_SOURCES_CEILING, text_digest
from katra.system_model import (
    ABSENT_WORD,
    CONTROL_VALUE_MAX_CHARS,
    ELEMENT_CLASSES,
    EXCERPT_MAX_CHARS,
    PLAIN_ID_RE,
    UNKNOWN,
    CapabilityStatement,
    DataFlow,
    ElementControl,
    ExternalEntity,
    Process,
    SystemModel,
    all_attribute_names,
    attribute_terms,
    control_text,
)
from katra.validation import validate
from tests.factories import applied_projection

SOURCE_LABEL = "System description"

# The audit's own sentence (#925), hard-wrapped the way a corpus source is.
SOURCE = (
    "Shoppers sign in with email and password and get a session\n"
    "cookie; we have not rolled out MFA for shopper accounts yet.\n"
    "The card processor calls our settlement webhook. Receipts land\n"
    "in a bucket the order service reads over TLS with its own\n"
    "service account.\n"
)
SOURCES = {SOURCE_LABEL: SOURCE}

# A source that states one fact twice, which is what makes a quote of it name
# neither copy. Two sections of one runbook say the same sentence, which is how
# a real submission repeats itself.
REPEATED_LABEL = "Runbook"
REPEATED = (
    "Nightly batch: the order service reads the bucket over TLS.\n"
    "Receipts land in a bucket the order service reads.\n"
    "Failover: the order service reads the bucket over TLS.\n"
)
REPEATED_SOURCES = {REPEATED_LABEL: REPEATED}

FLOW = "flow:entity:shopper>process:storefront-api>place-order"
WEBHOOK = "flow:entity:card-processor>process:settlement-webhook>post-settlement"


def shop_model():
    """The model the fixture flow sits in: a shopper and the storefront API."""
    return SystemModel.model_validate(
        {
            "external_entities": [
                {
                    "id": "entity:shopper",
                    "name": "shopper",
                    "kind": "human",
                    "trust_zone": "boundary:internet",
                }
            ],
            "processes": [
                {
                    "id": "process:storefront-api",
                    "name": "storefront API",
                    "technology": "web",
                    "trust_zone": "boundary:app",
                    "exposure": "internet-facing",
                    "interface_kind": "web",
                }
            ],
            "trust_boundaries": [
                {"id": "boundary:internet", "name": "internet", "kind": "network"},
                {"id": "boundary:app", "name": "app", "kind": "network"},
            ],
            "data_flows": [
                {
                    "id": FLOW,
                    "name": "place order",
                    "source": "entity:shopper",
                    "destination": "process:storefront-api",
                    "protocol": "https",
                    "authentication": {"state": "stated", "detail": "session cookie"},
                    "data_description": "an order",
                    "encryption_in_transit": {"state": "stated", "detail": "TLS"},
                }
            ],
        }
    )


def gate_model():
    """:func:`shop_model` with the card processor's settlement webhook beside it."""
    shop = shop_model()
    return shop.model_copy(
        update={
            "external_entities": [
                *shop.external_entities,
                ExternalEntity(
                    id="entity:card-processor",
                    name="card processor",
                    kind="external-system",
                    trust_zone="boundary:internet",
                ),
            ],
            "processes": [
                *shop.processes,
                Process(
                    id="process:settlement-webhook",
                    name="settlement webhook",
                    technology="web",
                    trust_zone="boundary:app",
                    exposure="internet-facing",
                    interface_kind="web",
                ),
            ],
            "data_flows": [
                *shop.data_flows,
                DataFlow(
                    id=WEBHOOK,
                    name="post settlement",
                    source="entity:card-processor",
                    destination="process:settlement-webhook",
                    protocol="https",
                    authentication=ElementControl(state="unknown"),
                    data_description="a settlement",
                    encryption_in_transit=ElementControl(state="stated", detail="TLS"),
                ),
            ],
        }
    )


def gated(held, **reads):
    """The gate as production runs it, with a model and the job's sources.

    A keyword in ``reads`` replaces the model or the sources for one test.
    """
    reads = {"model": gate_model(), "sources": SOURCES, "sections": (), **reads}
    return [issue for issue, _ in catalog_issues(held, **reads)]


def span_for(quote):
    """The one span ``quote`` occupies in :data:`SOURCE`, refusing an absent one."""
    span = support_span(quote, SOURCE_LABEL, SOURCE)
    assert span is not None, f"the fixture source does not hold {quote!r}"
    return [span]


def repeated_span(quote="the order service reads the bucket over TLS"):
    """The span ``quote`` takes in :data:`REPEATED`, which holds it twice."""
    span = support_span(quote, REPEATED_LABEL, REPEATED)
    assert span is not None, f"the fixture source does not hold {quote!r}"
    return [span]


def subjects(*rows):
    return [Subject(id=row[0], type=row[1], label=row[2]) for row in rows]


def catalog(entries, *, rows=((FLOW, "interaction", "place order"),)):
    return AssertionCatalog(subjects=subjects(*rows), entries=list(entries))


def codes(issues):
    return sorted(issue.code for issue in issues)


#: The fields of a predicate that decide what a row means. A change of one
#: needs a step of ``REGISTRY_VERSION``.
COVERED_FIELDS = (
    "subjects",
    "value",
    "terms",
    "refers_to",
    "requires",
    "stated_only",
    "multiplicity",
    "projects_into",
    "extracted",
)
#: The parts of ``Predicate.asked`` that decide what a row means.
COVERED_ASKED = ("protects", "values")
#: The fields of a predicate that a page or a prompt shows, and no row reads.
WORDING_FIELDS = ("meaning", "question")
#: The parts of ``Predicate.asked`` that a page shows, and no row reads.
WORDING_ASKED = ("question", "statement")
#: The version of the registry and the digest of its covered content.
PINNED_VERSION = 10
PINNED_DIGEST = "ca494930561b016e3b733e089ded299be32950e3a3bcda0aeca93fc16971ba49"


def _plain(value):
    """A set as a sorted list, and a read-only mapping as a dict, for JSON."""
    return sorted(value) if isinstance(value, frozenset) else dict(value)


def registry_digest(
    registry: Mapping[PredicateName, Predicate] = REGISTRY,
    equivalent: tuple[tuple[str, str], ...] = EQUIVALENT_FACTS,
) -> str:
    """The sha256 of the key and the covered fields of each predicate, and of
    each equivalent pair."""
    predicates = {
        name: {field: getattr(predicate, field) for field in COVERED_FIELDS}
        | {
            "asked": None
            if predicate.asked is None
            else {part: getattr(predicate.asked, part) for part in COVERED_ASKED}
        }
        for name, predicate in registry.items()
    }
    content = {"predicates": predicates, "equivalent": sorted(equivalent)}
    text = json.dumps(content, sort_keys=True, default=_plain)
    return hashlib.sha256(text.encode()).hexdigest()


class TestTheRegistryAnswersItsVocabularies:
    """Each entry is held to the enums and to the element schema it names."""

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_predicate_names_declared_subject_types(self, name):
        predicate = REGISTRY[name]
        assert predicate.subjects
        assert predicate.subjects <= set(get_args(SubjectType))
        assert predicate.refers_to <= set(get_args(SubjectType))

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_predicate_scope_requirement_names_declared_kinds(self, name):
        assert set(REGISTRY[name].requires) <= set(get_args(QualifierKind))

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_reference_predicate_points_at_exactly_one_type(self, name):
        """Two would leave the resolver guessing which one a name meant.

        A model writes a name and code builds the subject ID from it, so the
        predicate has to settle the type on its own.
        """
        predicate = REGISTRY[name]
        assert len(predicate.refers_to) <= 1

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_value_kind_brings_what_it_needs(self, name):
        """A ``term`` predicate has a vocabulary and a ``reference`` a referent.

        The other way round too: free text declaring a vocabulary would be a
        vocabulary nothing reads.
        """
        predicate = REGISTRY[name]
        assert bool(predicate.terms) == (predicate.value == "term")
        assert bool(predicate.refers_to) == (predicate.value == "reference")

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_vocabulary_never_respells_a_universal_term(self, name):
        """``absent`` and ``unknown`` are legal everywhere, so no entry repeats them."""
        assert not REGISTRY[name].terms & UNIVERSAL_TERMS

    @pytest.mark.parametrize("name", sorted(REGISTRY))
    def test_a_predicate_carries_its_meaning(self, name):
        assert REGISTRY[name].meaning.strip()

    def test_every_projection_names_a_field_the_schema_declares(self):
        """A predicate cannot be authoritative for a field that does not exist."""
        assert set(projection_fields().values()) <= set(all_attribute_names())

    def test_most_predicates_project_into_nothing(self):
        """ADR 0034's figure, re-derived rather than asserted in its prose.

        It is the whole argument for the catalog: the graph has no field for
        most of what this release scopes. `represented-by` is one of them by
        construction — it says which element a subject *is*, and no element has
        an attribute for that.

        The count moves two ways and the ratio is the claim. A predicate for a
        field the graph already holds joins the projecting side, which
        `data-classification` did; one for a fact the graph has no field for
        joins the other, which `origin-verification`, `credential-lifetime`,
        `credential-revocation`, `record-attribution`, `content-validation`
        and the 32 parts of the question kinds (ADR 0117) did.
        """
        unprojected = len(REGISTRY) - len(projection_fields())

        assert (len(REGISTRY), unprojected) == (55, 48)
        assert unprojected > len(projection_fields())

    def test_two_predicates_can_project_into_one_field(self):
        """A mechanism and the credential it presents share one string today.

        Which is why a projection is loss-aware rather than a copy.
        """
        assert projection_fields()["authentication-mechanism"] == "authentication"
        assert projection_fields()["credential-presented"] == "authentication"

    def test_the_classification_tiers_are_the_extraction_contracts(self):
        """Two readers of one field's vocabulary, held against each other.

        ``extract.md`` lists the tiers the graph field takes and the predicate
        projecting into that field carries its own copy, which the rendered
        ``assert`` table shows. ``unknown`` is universal to every predicate, so
        it is the one tier the registry does not repeat.
        """
        section = (DEFAULT_PROMPTS_DIR / "extract.md").read_text(encoding="utf-8")
        section = section.split("### `data_classification`", 1)[1].split("###", 1)[0]
        tiers = set(re.findall(r"^- `([a-z]+)` —", section, flags=re.MULTILINE))

        assert tiers - {UNKNOWN} == REGISTRY["data-classification"].terms

    def test_a_change_of_the_content_steps_the_version(self):
        """A stored catalog of other content must not pass the version check.

        The pin holds the version and the digest of the covered content.
        """
        digest = registry_digest()
        assert digest == PINNED_DIGEST or REGISTRY_VERSION != PINNED_VERSION, (
            "The content of REGISTRY changed and REGISTRY_VERSION did not."
            f" Step REGISTRY_VERSION, and pin the new version and {digest}."
        )
        assert (REGISTRY_VERSION, digest) == (PINNED_VERSION, PINNED_DIGEST), (
            f"Pin the version {REGISTRY_VERSION} and the digest {digest}."
        )

    def test_each_field_is_covered_or_wording(self):
        """A new field of a predicate or of its question needs a decision."""
        decide = "Put each new field in the covered list or in the wording list."
        assert {field.name for field in dataclasses.fields(Predicate)} == {
            *COVERED_FIELDS,
            *WORDING_FIELDS,
            "asked",
        }, decide
        assert {field.name for field in dataclasses.fields(OwnerQuestion)} == {
            *COVERED_ASKED,
            *WORDING_ASKED,
        }, decide

    def test_the_digest_reads_the_content_and_not_the_wording(self):
        name, predicate = next(
            (name, predicate)
            for name, predicate in REGISTRY.items()
            if predicate.asked is not None
        )

        def digest_with(**changes):
            changed = dataclasses.replace(predicate, **changes)
            return registry_digest({**REGISTRY, name: changed})

        asked = predicate.asked
        reworded = dataclasses.replace(asked, question="?", statement="?")
        revalued = dataclasses.replace(asked, values={})
        assert digest_with(meaning="?", question="?", asked=reworded) == (
            registry_digest()
        )
        assert digest_with(asked=revalued) != registry_digest()
        assert digest_with(extracted=not predicate.extracted) != registry_digest()

    def test_the_digest_reads_the_equivalent_pairs(self):
        assert registry_digest(equivalent=()) != registry_digest()


def equivalence_faults(
    pairs: tuple[tuple[str, PredicateName], ...],
    registry: Mapping[PredicateName, Predicate] = REGISTRY,
) -> list[str]:
    """Each listed pair whose predicate is not a term that projects into the
    attribute, or whose terms and attribute values are not one set."""
    faults = []
    for attribute, name in pairs:
        predicate = registry[name]
        if predicate.value != "term" or predicate.projects_into != attribute:
            faults.append(f"{name} is no term that projects into {attribute}")
            continue
        for prefix, element_class in ELEMENT_CLASSES.items():
            if attribute not in element_class.model_fields:
                continue
            values = set(attribute_terms(prefix, attribute))
            if values != predicate.terms:
                faults.append(
                    f"{name} has the terms {sorted(predicate.terms)}, and"
                    f" {attribute} of a {prefix} the values {sorted(values)}"
                )
    return faults


class TestTheEquivalentPairsShareTheirTerms:
    """A listed pair settles each fact from the other (ADR 0180, section 4), so
    the terms of the predicate and the values of the attribute are one set.
    ``unknown`` is universal to each predicate, so the registry does not repeat
    it, and the comparison leaves it out of the attribute too."""

    def test_each_listed_pair_shares_one_set_of_terms(self):
        assert equivalence_faults(EQUIVALENT_FACTS) == []

    def test_the_list_holds_the_one_pair(self):
        assert EQUIVALENT_FACTS == (("exposure", "internet-exposure"),)

    def test_a_pair_whose_terms_differ_fails(self):
        changed = dataclasses.replace(
            REGISTRY["internet-exposure"], terms=frozenset({"internet-facing"})
        )
        registry = {**REGISTRY, "internet-exposure": changed}

        assert equivalence_faults(EQUIVALENT_FACTS, registry)

    @pytest.mark.parametrize(
        "pair",
        [
            ("authentication", "authentication-mechanism"),
            ("trust_zone", "network-membership"),
            ("exposure", "data-classification"),
        ],
    )
    def test_a_pair_that_is_no_term_of_the_attribute_fails(self, pair):
        assert equivalence_faults((pair,))


class TestSubjectIdentity:
    def test_every_subject_type_declares_its_prefixes(self):
        assert set(SUBJECT_PREFIXES) == set(get_args(SubjectType))

    def test_every_prefix_fits_the_plain_element_id_pattern(self):
        """A subject ID is a prefix, a colon and a slug.

        A prefix is legal when it and one slug match the pattern of a plain
        Element ID.
        """
        for subject_type, prefixes in SUBJECT_PREFIXES.items():
            for prefix in prefixes:
                assert PLAIN_ID_RE.fullmatch(f"{prefix}:a"), (subject_type, prefix)

    def test_the_graph_bound_types_are_the_three_the_schema_names(self):
        assert GRAPH_BOUND == {"component", "interaction", "zone"}

    def test_a_type_this_layer_owns_declares_exactly_one_prefix(self):
        """``subject_id`` reads the single member rather than choosing.

        It does ``next(iter(prefixes))``, which is the one-of-several shape
        that hides an ambiguity wherever the set can hold two. Here it cannot,
        and this is what says so: a second prefix on one of these types would
        make the built ID depend on set ordering.
        """
        for subject_type, prefixes in SUBJECT_PREFIXES.items():
            if subject_type in GRAPH_BOUND:
                continue
            assert len(prefixes) == 1, subject_type

    def test_a_subject_id_is_deterministic(self):
        assert (
            subject_id("principal", "Shopper accounts") == "principal:shopper-accounts"
        )
        assert (
            subject_id("principal", "shopper  accounts") == "principal:shopper-accounts"
        )

    @pytest.mark.parametrize(
        ("subject_type", "written"),
        [
            ("principal", "principal:sensor-nodes"),
            ("principal", "Principal: sensor nodes"),
            ("credential", "credential:pre-shared-key"),
        ],
    )
    def test_a_name_written_as_its_id_keeps_one_prefix(self, subject_type, written):
        """The ID is a legal way to name a subject, and it names the same one.

        Three signed reference rows wrote a principal or a credential as its
        ID, and each resolved to ``principal:principal-…``, a subject no
        produced row could ever reach.
        """
        expected = {
            "principal": "principal:sensor-nodes",
            "credential": "credential:pre-shared-key",
        }[subject_type]

        assert subject_id(subject_type, written) == expected

    def test_another_types_prefix_stays_in_the_name(self):
        """Only the subject's own prefix is its ID; any other is words."""
        assert subject_id("principal", "credential:x") == "principal:credential-x"

    def test_a_graph_bound_type_has_no_id_to_build(self):
        """Its ID is the element's, so a second spelling of it is refused."""
        with pytest.raises(ValueError, match="graph-bound"):
            subject_id("interaction", "place order")

    def test_an_unknown_subject_type_is_refused(self):
        with pytest.raises(ValueError, match="unknown subject type"):
            subject_id("widget", "anything")

    def test_a_label_is_not_the_identity(self):
        """Renaming the display label leaves every row pointing at the same thing."""
        subject = Subject(
            id="principal:shopper-accounts", type="principal", label="Shoppers"
        )
        renamed = subject.model_copy(update={"label": "Retail customers"})
        assert renamed.id == subject.id

    @pytest.mark.parametrize(
        "label", ["Shop\u202epers", "Shop\u200bpers", "Shop\npers"]
    )
    def test_a_label_is_a_plain_name(self, label):
        """A report page shows the label, so it holds no formatting character."""
        with pytest.raises(ValidationError, match="carries a"):
            Subject(id="principal:shoppers", type="principal", label=label)


class TestAssertionIdentity:
    def stated(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "authentication-mechanism",
            "value": "email and password",
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("sign in with email and password"),
        }
        return Assertion(**{**fields, **overrides})

    def test_it_is_a_pure_function_of_its_four_parts(self):
        assert assertion_id(self.stated()) == assertion_id(self.stated())

    def test_two_sources_for_one_fact_are_one_assertion(self):
        """Different support, same identity: one row carries both spans."""
        other = self.stated(support=span_for("email and password"))
        assert assertion_id(other) == assertion_id(self.stated())

    def test_a_basis_or_an_assessment_never_moves_the_identity(self):
        assert assertion_id(self.stated(basis="derived")) == assertion_id(self.stated())

    def test_the_wording_of_a_text_value_is_folded(self):
        """The citation ladder's own fold, so two spellings are one value."""
        assert assertion_id(self.stated(value="Email and  password")) == assertion_id(
            self.stated()
        )

    def test_a_different_text_value_is_a_different_assertion(self):
        assert assertion_id(self.stated(value="company SSO")) != assertion_id(
            self.stated()
        )

    def test_scope_order_does_not_move_the_identity(self):
        one = self.stated(
            scope=[
                Qualifier(kind="principal", value="shoppers"),
                Qualifier(kind="environment", value="production"),
            ]
        )
        other = self.stated(
            scope=[
                Qualifier(kind="environment", value="production"),
                Qualifier(kind="principal", value="shoppers"),
            ]
        )
        assert assertion_id(one) == assertion_id(other)

    def test_a_scope_narrows_the_identity(self):
        scoped = self.stated(scope=[Qualifier(kind="principal", value="shoppers")])
        assert assertion_id(scoped) != assertion_id(self.stated())

    def test_a_term_value_is_spelled_in_the_identity(self):
        """A term is already canonical, so the ID stays readable where it can."""
        row = Assertion(
            subject=FLOW,
            predicate="mfa-requirement",
            value=ABSENT,
            basis="inferred",
            origin="assertion-pass",
            premises=["assertion:x"],
            explanation="nobody mentioned a second factor",
        )
        assert assertion_id(row).endswith(f"~{ABSENT}")

    @pytest.mark.parametrize("value", ["`", "**", "_ _", "   "])
    def test_a_text_value_with_no_folded_form_is_refused(self, value):
        """``"`"`` and ``"**"`` fold to one empty key, so neither is a value."""
        assert not REGISTRY["authentication-mechanism"].admits(value, ())

    def test_an_unregistered_predicate_has_no_identity(self):
        """The value key depends on the predicate, so the gate reports it first."""
        with pytest.raises(KeyError):
            assertion_id(self.stated(predicate="vibes"))

    def test_an_id_reads_back_to_the_parts_that_composed_it(self):
        """The one decoder agrees with the one encoder on every row shape."""
        for row in (
            self.stated(),
            self.stated(value="unknown"),
            self.stated(scope=[Qualifier(kind="resource", value="orders")]),
        ):
            assert read_assertion_id(assertion_id(row)) == identity_parts(row)

    def test_a_string_of_another_shape_reads_as_no_id(self):
        for text in ("", "evidence:flow:a>b", "assertion:x~y~z", "x~y~z~w"):
            assert read_assertion_id(text) is None

    def test_the_value_is_read_last_and_keeps_its_characters(self):
        assert read_assertion_id("assertion:a~b~c~d~e") == ("a", "b", "c", "d~e")


class TestASpanIsLocatedByCode:
    def test_a_span_names_the_submitter_s_own_words(self):
        span = support_span("we have not rolled out MFA", SOURCE_LABEL, SOURCE)
        assert SOURCE[span.start : span.end] == "we have not rolled out MFA"

    def test_a_span_survives_a_hard_wrap(self):
        """The quote straddles a newline the submitter never sees."""
        span = support_span("get a session cookie", SOURCE_LABEL, SOURCE)
        assert SOURCE[span.start : span.end] == "get a session\ncookie;"

    def test_a_quote_the_source_does_not_hold_yields_no_span(self):
        assert support_span("MFA is enforced everywhere", SOURCE_LABEL, SOURCE) is None

    def test_a_cut_quote_yields_one_span_per_fragment(self):
        prepared = span_source(SOURCE_LABEL, SOURCE)
        spans = spans_for("Shoppers sign in…shopper accounts yet", prepared)
        assert len(spans) == 2
        assert SOURCE[spans[0].start : spans[0].end] == "Shoppers sign in"

    def test_a_source_is_folded_once_for_every_quote_taken_from_it(self):
        """The fold reads every character, so it belongs to the source.

        A body building spans for a whole catalog prepares each source once.
        Folding per quote spends the whole submission once for every row.
        """
        prepared = span_source(SOURCE_LABEL, SOURCE)
        assert spans_for("session", prepared)[0] == support_span(
            "session", SOURCE_LABEL, SOURCE
        )

    def test_a_quote_past_the_bound_takes_no_span(self):
        """Refused rather than cut: a cut quote beside whole offsets is a lie."""
        assert support_span("x" * (EXCERPT_MAX_CHARS + 1), SOURCE_LABEL, SOURCE) is None

    def test_the_digest_pins_the_text_the_span_was_taken_from(self):
        span = support_span("session", SOURCE_LABEL, SOURCE)
        other = support_span("session", SOURCE_LABEL, SOURCE + "and one more line.\n")
        assert span.digest != other.digest


def stated(**overrides):
    """One well-formed stated assertion, which each refusal breaks one way."""
    fields = {
        "subject": FLOW,
        "predicate": "authentication-mechanism",
        "value": "email and password",
        "basis": "stated",
        "origin": "assertion-pass",
        "support": span_for("sign in with email and password"),
    }
    return Assertion(**{**fields, **overrides})


def looping_pair():
    """Two assertions, each the other's premise."""
    first = stated(basis="inferred", support=[], explanation="a")
    second = stated(value="company SSO", basis="inferred", support=[], explanation="b")
    first = first.model_copy(update={"premises": [assertion_id(second)]})
    return [
        first.model_copy(),
        second.model_copy(update={"premises": [assertion_id(first)]}),
    ]


def over_the_cap(cap, make):
    return [make(index) for index in range(cap + 1)]


def moved_span(**overrides):
    return stated(
        support=[
            span_for("sign in with email and password")[0].model_copy(update=overrides)
        ]
    )


def versioned(entries, version):
    held = catalog(entries)
    held.registry_version = version
    return held


#: Every way the gate refuses a catalog, with a fixture that raises it and the
#: reason the refusal exists. **Self-completing against the enum**: a code added
#: to ``CatalogIssueCode`` fails ``test_every_refusal_code_has_a_fixture`` until
#: somebody writes the catalog that raises it. A refusal nobody has seen raised
#: looks exactly like a refusal that cannot fire.
REFUSALS: dict[str, tuple[str, AssertionCatalog, dict]] = {
    "wrong-registry-version": (
        "version 1's rows say nothing version 2 can read",
        versioned([stated()], REGISTRY_VERSION + 1),
        {"sources": SOURCES},
    ),
    "too-many-assertions": (
        "a catalog too large to read cannot be fixed by fixing its rows",
        catalog(
            over_the_cap(MAX_JOB_ASSERTIONS, lambda n: stated(value=f"mechanism {n}"))
        ),
        {},
    ),
    "too-many-subjects": (
        "the same, for what the rows point at",
        AssertionCatalog(
            subjects=[
                Subject(id=f"principal:p{index}", type="principal", label=f"p{index}")
                for index in range(MAX_SUBJECTS + 1)
            ]
        ),
        {},
    ),
    "duplicate-subject": (
        "one ID naming two subjects resolves while pointing nowhere",
        catalog([], rows=((FLOW, "interaction", "one"), (FLOW, "interaction", "two"))),
        {},
    ),
    "duplicate-assertion": (
        "two rows of one identity; one row carries both spans",
        catalog([stated(), stated()]),
        {"sources": SOURCES},
    ),
    "subject-type-mismatch": (
        "a subject typed against the prefix its own ID carries",
        catalog([], rows=(("process:order-service", "principal", "order service"),)),
        {},
    ),
    "dangling-subject": (
        "a row about a subject nothing declares",
        catalog([stated(subject="flow:process:a>process:b>c")]),
        {},
    ),
    "dangling-binding": (
        "a graph-bound subject the model does not hold",
        catalog([stated()]),
        {"model": SystemModel(), "sources": SOURCES},
    ),
    "unknown-predicate": (
        "a predicate the registry does not hold, so nothing decides its values",
        catalog([stated(predicate="vibes")]),
        {},
    ),
    "wrong-subject-type": (
        "a predicate asked of a kind of subject it does not answer for",
        catalog(
            [stated(subject="credential:session-cookie")],
            rows=(("credential:session-cookie", "credential", "session cookie"),),
        ),
        {},
    ),
    "illegal-value": (
        "a term outside the predicate's own vocabulary",
        catalog(
            [
                Assertion(
                    subject=FLOW,
                    predicate="mfa-requirement",
                    value="probably",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("MFA"),
                )
            ]
        ),
        {"sources": SOURCES},
    ),
    "missing-reason": (
        "an unknown that does not say whether anyone asked",
        catalog(
            [
                Assertion(
                    subject=FLOW,
                    predicate="transport-encryption",
                    value=UNKNOWN,
                    basis="stated",
                    origin="assertion-pass",
                )
            ]
        ),
        {},
    ),
    "unwanted-reason": (
        "a reason on a value that is not unknown",
        catalog([stated(reason="silent")]),
        {"sources": SOURCES},
    ),
    "missing-scope": (
        "a grant that names no resource and no operation",
        catalog(
            [
                Assertion(
                    subject="principal:analyst",
                    predicate="authorization-grant",
                    value="reads every column",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("reads over TLS"),
                )
            ],
            rows=(("principal:analyst", "principal", "analyst"),),
        ),
        {"sources": SOURCES},
    ),
    "unsupported-assertion": (
        "the empty-citation bypass, at the assertion layer (#925)",
        catalog([stated(support=[])]),
        {},
    ),
    "missing-premise": (
        "an inferred value that names nothing it rests on",
        catalog([stated(basis="inferred", support=[])]),
        {},
    ),
    "dangling-premise": (
        "a premise that is no assertion here",
        catalog(
            [
                stated(
                    basis="inferred",
                    support=[],
                    premises=["assertion:nowhere"],
                    explanation="from the session cookie",
                )
            ]
        ),
        {},
    ),
    "circular-support": (
        "support that loops reads as justified from every row on the loop",
        catalog(looping_pair()),
        {},
    ),
    "dangling-source": (
        "a span naming a source the job does not carry",
        catalog([stated()]),
        {"sources": {"Other": SOURCE}},
    ),
    "stale-digest": (
        "a source that changed under the offsets taken from it",
        catalog([stated()]),
        {"sources": {SOURCE_LABEL: SOURCE.replace("email and password", "a key")}},
    ),
    "unverifiable-span": (
        "offsets that do not hold the quote beside them",
        catalog([moved_span(start=0, end=8)]),
        {"sources": SOURCES},
    ),
    "ambiguous-span": (
        (
            "a source that states the fact twice holds the quote in both"
            " places, so offsets into the first copy name neither"
        ),
        catalog([stated(support=repeated_span())]),
        {"sources": REPEATED_SOURCES},
    ),
    "exclusive-without-support": (
        (
            "an exclusivity claim closes the world for a predicate, so it needs"
            " a source rather than a basis of its own"
        ),
        catalog(
            [stated(basis="inferred", support=[], explanation="a", exclusive=True)]
        ),
        {},
    ),
    "inference-refused": (
        (
            "an identification this service guessed moves every fact about the"
            " subject onto the wrong element, with nothing to show it moved"
        ),
        catalog(
            [
                Assertion(
                    subject="principal:shoppers",
                    predicate="represented-by",
                    value="entity:shopper",
                    basis="inferred",
                    origin="assertion-pass",
                    explanation="the names look alike",
                )
            ],
            rows=(
                ("principal:shoppers", "principal", "shopper accounts"),
                ("entity:shopper", "component", "shopper"),
            ),
        ),
        {"sources": SOURCES},
    ),
    "unassessed-assessor": (
        "an assessment with nobody behind it is a model judging itself",
        catalog([stated(assessment="supported")]),
        {"sources": SOURCES},
    ),
    "too-many-spans": (
        (
            "a statement resting on more spans than the cap is a summary, and a"
            " row cut to the cap would claim less support than it cited"
        ),
        catalog([stated(support=span_for("Shoppers sign in") * (MAX_SPANS + 1))]),
        {"sources": SOURCES},
    ),
    "superseded-without-answer": (
        (
            "only an answer supersedes a row of a Source, so a superseded row"
            " that no answer supersedes hides a fact of the Source"
        ),
        catalog([]).model_copy(update={"superseded": [stated()]}),
        {"sources": SOURCES},
    ),
}


class TestWhatTheGateRefuses:
    @pytest.mark.parametrize("code", sorted(REFUSALS))
    def test_the_gate_raises_it(self, code):
        why, held, reads = REFUSALS[code]
        assert code in codes(gated(held, **reads)), why

    @pytest.mark.parametrize("value", ["`", "**", "_ _", "   "])
    def test_a_qualifier_with_no_folded_form_is_an_illegal_value(self, value):
        """``"`"`` and ``"**"`` fold to one empty scope key, so neither is a scope."""
        held = catalog([stated(scope=[Qualifier(kind="principal", value=value)])])
        assert "illegal-value" in codes(gated(held))

    def test_every_refusal_code_has_a_fixture(self):
        """The table answers every code the gate raises, with nothing left over.

        ``graph-contradiction`` is outside it and has its own class below: the
        gate refuses rows, and that code refuses none.
        """
        assert set(REFUSALS) == GATE_REFUSALS

    def test_the_codes_outside_the_gate_are_the_ones_that_drop_no_row(self):
        assert set(get_args(CatalogIssueCode)) - GATE_REFUSALS == {
            "graph-contradiction",
            "support-truncated",
            "unmatched-link",
            "unknown-link-element",
            "unmatched-answer",
            "call-over-cap",
            "superseded-by-speaker",
            "catalog-cut",
        }

    @pytest.mark.parametrize(
        "code", ["wrong-registry-version", "too-many-assertions", "too-many-subjects"]
    )
    def test_the_refusals_that_return_alone(self, code):
        """A catalog nobody can read reports that, rather than its rows."""
        _, held, reads = REFUSALS[code]
        assert codes(gated(held, **reads)) == [code]

    def test_a_well_formed_catalog_raises_nothing(self):
        assert gated(catalog([stated()])) == []

    def test_an_issue_names_the_row_it_is_about(self):
        """An issue a reader cannot trace back to a row is a message, not a fault."""
        (issue,) = gated(catalog([stated(support=[])]))
        assert issue.assertion == assertion_id(stated())

    def test_an_unknown_needs_no_span(self):
        """There is nothing to quote when the sources do not answer."""
        row = Assertion(
            subject=FLOW,
            predicate="transport-encryption",
            value=UNKNOWN,
            basis="stated",
            origin="assertion-pass",
            reason="silent",
        )
        assert gated(catalog([row])) == []

    def test_a_binding_goes_unchecked_without_a_model(self):
        """A check that cannot be made is never a check that passed."""
        assert gated(catalog([stated()])) == []


class TestConflictsAreDerived:
    def row(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "transport-encryption",
            "value": "TLS",
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("over TLS"),
        }
        return Assertion(**{**fields, **overrides})

    def test_one_value_is_no_conflict(self):
        assert conflicts(catalog([self.row()])) == ()

    def test_two_values_where_one_may_hold(self):
        found = conflicts(catalog([self.row(), self.row(value="no encryption at all")]))
        assert len(found) == 1
        assert found[0].predicate == "transport-encryption"
        assert found[0].values == ("TLS", "no encryption at all")

    def test_two_values_where_several_may_hold(self):
        """Mutual TLS and a bearer token are both true of one connection."""
        mechanism = self.row(predicate="authentication-mechanism")
        both = [mechanism, mechanism.model_copy(update={"value": "a bearer token"})]
        assert conflicts(catalog(both)) == ()

    def test_a_stated_absence_beside_a_stated_mechanism(self):
        mechanism = self.row(predicate="authentication-mechanism")
        found = conflicts(
            catalog([mechanism, mechanism.model_copy(update={"value": ABSENT})])
        )
        assert len(found) == 1

    def test_an_unknown_never_conflicts(self):
        """A row saying nobody stated it answers nothing the other row claims."""
        silent = self.row(value=UNKNOWN, support=[], reason="silent")
        assert conflicts(catalog([self.row(), silent])) == ()

    def test_a_different_scope_is_a_different_question(self):
        scoped = self.row(
            value="no encryption at all",
            scope=[Qualifier(kind="environment", value="staging")],
        )
        assert conflicts(catalog([self.row(), scoped])) == ()


class TestAnAnswerAdjudicatesAConflict:
    """An answer row that can set the value ends a disagreement between the
    Sources (ADR 0163). The answer and each Source row that agrees with it
    are settled; a Source row that disagrees stays in the catalog unsettled."""

    def row(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "transport-encryption",
            "value": "TLS",
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("over TLS"),
        }
        return Assertion(**{**fields, **overrides})

    def answer(self, value="TLS", **overrides):
        span = support_span(value, ANSWERS_LABEL, f"- transport: {value}")
        return self.row(value=value, origin="answer", support=[span], **overrides)

    def test_the_answer_and_the_rows_that_agree_are_settled(self):
        agrees, disagrees, answer = (
            self.row(),
            self.row(value="no encryption at all"),
            self.answer(),
        )
        held = catalog([agrees, disagrees, answer])

        assert conflicts(held) == ()
        assert settled(held) == (agrees, answer)
        assert disputed(held) == ()
        assert held.entries == [agrees, disagrees, answer]

    def test_the_rows_still_disagree_with_each_other(self):
        """A writer reads the rule of disagreement, which no answer changes."""
        disagrees, answer = self.row(value="no encryption at all"), self.answer()
        assert disagree(disagrees, answer)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"scope": [Qualifier(kind="environment", value="staging")]},
            {"assessment": "unsupported", "assessor": "reviewer/1"},
        ],
        ids=["scoped", "set-aside"],
    )
    def test_an_answer_that_cannot_set_the_value_adjudicates_nothing(self, overrides):
        scope = overrides.get("scope", [])
        held = catalog(
            [
                self.row(scope=scope),
                self.row(value="no encryption at all", scope=scope),
                self.answer(**overrides),
            ]
        )
        assert len(conflicts(held)) == 1
        assert not any(entry.origin == "assertion-pass" for entry in settled(held))


#: The text of the answers Source that :func:`answered` quotes.
SAID = "- authentication: company SSO"


def answered(**overrides):
    """A row of a submitter's answer that states ``company SSO``."""
    span = support_span("company SSO", ANSWERS_LABEL, SAID)
    return stated(
        **{"value": "company SSO", "origin": "answer", "support": [span], **overrides}
    )


def inferred(value, *premises, **overrides):
    """An inferred row of ``value`` that rests on each value of ``premises``."""
    fields = {
        "basis": "inferred",
        "support": [],
        "explanation": "from the premises",
        "premises": [assertion_id(stated(value=premise)) for premise in premises],
    }
    return stated(value=value, **{**fields, **overrides})


#: One catalog for each shape of support, with the codes of the rows that the
#: gate refuses, each by the index of its row.
SUPPORT_SHAPES = {
    "a row that is its own premise, beside an answer": (
        [inferred("company SSO", "company SSO"), answered()],
        {0: "circular-support"},
    ),
    "two rows that support each other, beside an answer to one": (
        [
            inferred("company SSO", "a key"),
            inferred("a key", "company SSO"),
            answered(),
        ],
        {0: "circular-support"},
    ),
    "a circle of three rows, beside an answer to one": (
        [
            inferred("company SSO", "a key"),
            inferred("a key", "a badge"),
            inferred("a badge", "company SSO"),
            answered(),
        ],
        {0: "circular-support"},
    ),
    "a circle with no independent support, and a row that rests on it": (
        [
            inferred("a key", "a badge"),
            inferred("a badge", "a key"),
            inferred("a token", "a badge"),
            answered(),
        ],
        dict.fromkeys(range(3), "circular-support"),
    ),
    "a row that rests on a supported row and on a circle": (
        [
            inferred("a key", "a key"),
            inferred("a token", "a key", "company SSO"),
            answered(),
        ],
        dict.fromkeys(range(2), "circular-support"),
    ),
    "two chains of support that meet, with no circle": (
        [
            answered(),
            inferred("a key", "company SSO"),
            inferred("a badge", "company SSO"),
            inferred("a token", "a key", "a badge"),
        ],
        {},
    ),
    "a row with a missing premise, beside an answer": (
        [inferred("company SSO", "a key"), answered()],
        {0: "dangling-premise"},
    ),
    "a row of a Source with a moved span, beside an answer": (
        [
            stated(
                value="company SSO",
                support=[
                    span_for("sign in with email and password")[0].model_copy(
                        update={"start": 0, "end": 8}
                    )
                ],
            ),
            answered(),
        ],
        {0: "unverifiable-span"},
    ),
    "two rows of one origin, beside an answer": (
        [stated(value="company SSO"), stated(value="company SSO"), answered()],
        dict.fromkeys(range(2), "duplicate-assertion"),
    ),
}


class TestTheSupportOfEachObservation:
    """The gate decides the support of each observation, and a refusal removes
    only the observation that it names (issue #3091, finding G05)."""

    def record(self, entries):
        return AssertionRecord.over(
            catalog(entries),
            gate_model(),
            {**SOURCES, ANSWERS_LABEL: SAID},
            proposed=len(entries),
            sections=(),
        )

    @pytest.mark.parametrize("shape", sorted(SUPPORT_SHAPES))
    def test_each_order_of_the_rows_gives_one_result(self, shape):
        entries, refused = SUPPORT_SHAPES[shape]
        kept = [row for index, row in enumerate(entries) if index not in refused]
        lost = sorted(
            (assertion_id(entries[index]), [code]) for index, code in refused.items()
        )
        found = set()

        for order in itertools.permutations(entries):
            record = self.record(order)
            assert record.catalog.entries == [row for row in order if row in kept]
            assert sorted((q.identity, q.codes) for q in record.quarantined) == lost
            found.add(tuple(sorted(i.model_dump_json() for i in record.issues)))

        assert len(found) == 1

    def test_the_order_does_not_matter_where_the_shapes_share_one_catalog(self):
        """A shuffle of one catalog that holds a circle, a chain, a missing
        premise and an answer keeps the issues and the rows."""
        entries = [
            answered(),
            inferred("company SSO", "a key"),
            inferred("a key", "company SSO"),
            inferred("a badge", "a badge"),
            inferred("a token", "a badge"),
            inferred("a card", "a fob"),
        ]
        first = self.record(entries)

        assert [entry.value for entry in first.catalog.entries] == [
            "company SSO",
            "a key",
        ]
        for order in itertools.permutations(entries):
            record = self.record(order)
            assert {i.model_dump_json() for i in record.issues} == {
                i.model_dump_json() for i in first.issues
            }
            assert {e.model_dump_json() for e in record.catalog.entries} == {
                e.model_dump_json() for e in first.catalog.entries
            }

    def test_a_chain_at_the_limit_costs_one_read_and_one_for_each_shared_id(
        self, monkeypatch
    ):
        """The check reads the catalog once for all the IDs with one row, and
        once more for each ID with a second row and a premise."""
        reads = Mock(side_effect=assertions._supported)
        monkeypatch.setattr(assertions, "_supported", reads)
        values = [f"mechanism {index}" for index in range(MAX_JOB_ASSERTIONS)]
        chain = [stated(value=values[0])]
        chain += [inferred(b, a) for a, b in itertools.pairwise(values)]
        spoken = answered(value=values[-1])

        assert codes(gated(catalog([*chain[::-1], spoken]), sources={})) == []
        assert reads.call_count == 2


class TestTheAuditProbes:
    """What this layer answers of #925's probes, and what it still does not."""

    def stated(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "mfa-requirement",
            "value": ABSENT,
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("we have not rolled out MFA"),
        }
        return Assertion(**{**fields, **overrides})

    def test_reversing_a_control_writes_a_different_assertion(self):
        """ "No MFA" into "MFA enforced" is a new row, not an edited string.

        The graph's ``authentication`` field reads both as ``stated``, which is
        the probe no extraction figure reaches. Here the two are separate
        identities, so a comparison against a reference sees a value that is
        absent and a value that is present.
        """
        reversed_row = self.stated(value="required")
        assert assertion_id(reversed_row) != assertion_id(self.stated())

    def test_a_reversal_cannot_read_as_verified(self):
        """Its span verifies, because the words really are in the source.

        Whether they *support* ``required`` is a judgement, and the assessment
        starts at ``unchecked`` with nobody behind it. So a reversal is a
        visible unassessed row rather than an invisible upgrade to a fact.
        """
        reversed_row = self.stated(value="required")
        assert reversed_row.assessment == "unchecked"
        assert gated(catalog([reversed_row])) == []

    def test_a_control_on_one_interaction_leaves_another_alone(self):
        """Borrowing the receipt path's control cannot remove the webhook's row.

        The graph's catalog drops an ``unknown`` entry the moment a control
        reads ``stated``, so a borrowed value silently erased the webhook's
        uncertainty. Here the webhook's own row is a row, and a row about
        another subject does not touch it.
        """
        rows = (
            (FLOW, "interaction", "place order"),
            (WEBHOOK, "interaction", "post settlement"),
        )
        unknown = Assertion(
            subject=WEBHOOK,
            predicate="authentication-mechanism",
            value=UNKNOWN,
            basis="stated",
            origin="assertion-pass",
            reason="silent",
        )
        borrowed = Assertion(
            subject=FLOW,
            predicate="authentication-mechanism",
            value="its own service account",
            basis="stated",
            origin="assertion-pass",
            support=span_for("with its own\nservice account"),
        )
        held = catalog([unknown, borrowed], rows=rows)
        assert gated(held) == []
        assert any(entry.subject == WEBHOOK for entry in held.entries)

    def test_a_blank_citation_cannot_make_a_supported_model(self):
        assert codes(gated(catalog([self.stated(support=[])]))) == [
            "unsupported-assertion"
        ]


class TestWhatAConsumerMayRestOn:
    """The typed query, and the one rule behind "is this row a fact".

    Phase 4's acceptance criteria, each as a probe: a control on one
    interaction must not suppress an unknown on another, a mechanism must not
    imply a second factor, an unsupported or mis-scoped row must not silently
    settle anything, and a conflict stays visible with no side picked.
    """

    def row(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "mfa-requirement",
            "value": ABSENT,
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("we have not rolled out MFA"),
        }
        return Assertion(**{**fields, **overrides})

    def test_a_predicate_nobody_asked_about_is_unasked(self):
        held = catalog([self.row()])

        assert answers_of(held)(FLOW, "credential-rotation").at([]).status == "unasked"
        assert answers_of(held)(WEBHOOK, "mfa-requirement").at([]).status == "unasked"

    def test_a_stated_absence_is_answered_and_held(self):
        held = catalog([self.row()])
        found = answers_of(held)(FLOW, "mfa-requirement")

        assert found.at([]).status == "answered"
        assert found.settled == settled(held) == (self.row(),)

    def test_a_mechanism_never_implies_a_second_factor(self):
        """The registry keys the question, so a stated mechanism on a flow
        leaves every other predicate on that flow unasked."""
        held = catalog([stated()])

        assert answers_of(held)(FLOW, "mfa-requirement").at([]).status == "unasked"
        assert answers_of(held)(FLOW, "authorization-grant").at([]).status == "unasked"

    def test_a_control_on_one_interaction_leaves_anothers_unknown_alone(self):
        rows = (
            (FLOW, "interaction", "place order"),
            (WEBHOOK, "interaction", "post settlement"),
        )
        unknown = Assertion(
            subject=WEBHOOK,
            predicate="mfa-requirement",
            value=UNKNOWN,
            basis="stated",
            origin="assertion-pass",
            reason="silent",
        )
        held = catalog([self.row(value="required"), unknown], rows=rows)

        assert answers_of(held)(FLOW, "mfa-requirement").at([]).status == "answered"
        assert answers_of(held)(WEBHOOK, "mfa-requirement").at([]).status == "unknown"
        assert unknown not in settled(held)

    def test_an_unsupported_row_is_set_aside_rather_than_read_as_a_fact(self):
        judged = self.row(assessment="unsupported", assessor="reviewer/1")
        found = answers_of(catalog([judged]))(FLOW, "mfa-requirement")

        assert found.rows == (judged,)
        assert found.settled == ()
        assert found.at([]).status == "unknown"

    def test_a_conflict_settles_nothing_and_stays_visible(self):
        held = catalog([self.row(), self.row(value="required")])
        found = answers_of(held)(FLOW, "mfa-requirement")

        assert found.at([]).status == "conflicting"
        assert found.settled == ()
        assert len(found.conflicts) == 1
        assert settled(held) == ()

    def test_a_scoped_row_is_settled_for_its_scope_and_nothing_wider(self):
        admins = self.row(
            value="required",
            scope=[Qualifier(kind="principal", value="administrators")],
        )
        held = catalog([self.row(), admins])
        found = answers_of(held)(FLOW, "mfa-requirement")

        assert found.at([]).status == "answered"
        assert found.settled == (self.row(), admins)
        assert found.at([]).settled == (self.row(),)
        assert found.at(admins.scope).settled == (admins,)

    @pytest.mark.parametrize(
        ("open_rows", "status"),
        [
            ([{"value": ABSENT}, {"value": "required"}], "conflicting"),
            ([{"value": UNKNOWN, "reason": "silent", "support": []}], "unknown"),
            (
                [{"assessment": "unsupported", "assessor": "human:test"}],
                "unknown",
            ),
        ],
    )
    def test_a_settled_scope_does_not_hide_an_open_one(self, open_rows, status):
        def at(environment, **fields):
            scope = [Qualifier(kind="environment", value=environment)]
            return self.row(scope=scope, **fields)

        settled_row = at("production", value="required")
        rows = [settled_row, *(at("test", **fields) for fields in open_rows)]
        found = answers_of(catalog(rows))(FLOW, "mfa-requirement")

        assert found.settled == (settled_row,)
        assert found.at(settled_row.scope).status == "answered"
        assert found.at(rows[-1].scope).status == status

    def test_a_scope_that_repeats_a_qualifier_is_the_same_scope(self):
        """The fold of a value gives one qualifier for two spellings."""
        prod, again = (
            Qualifier(kind="environment", value=value) for value in ("prod", "Prod")
        )
        one = self.row(scope=[prod])
        other = self.row(value="required", scope=[prod, again])
        held = catalog([one, other])

        assert place_identity(one) == place_identity(other)
        assert answers_of(held)(FLOW, "mfa-requirement").at([prod]).status == (
            "conflicting"
        )
        assert settled(held) == ()

    def test_a_settled_value_answers_an_unknown_of_its_own_scope(self):
        silent = self.row(value=UNKNOWN, reason="silent", support=[])
        found = answers_of(catalog([silent, self.row()]))(FLOW, "mfa-requirement")

        assert found.at([]).status == "answered"

    def test_an_inference_is_settled_and_labelled_by_its_basis(self):
        inferred = self.row(basis="inferred", support=[], explanation="password only")
        (found,) = answers_of(catalog([inferred]))(FLOW, "mfa-requirement").settled

        assert found.basis == "inferred"

    def test_the_longest_identity_fits_the_ground_that_cites_it(self):
        """The ground's bound is measured off the schema, never guessed.

        Every part of an identity is bounded by a field on the row, so the
        longest one is composable: the longest subject, the longest
        registered predicate, a scoped key and the longest term value.
        """
        longest = Assertion(
            subject="principal:" + "x" * (300 - len("principal:")),
            predicate=max(REGISTRY, key=len),
            value="y" * 200,
            basis="stated",
            origin="assertion-pass",
            scope=[Qualifier(kind="principal", value="z")],
        )
        bound = next(
            meta.max_length
            for meta in Ground.model_fields["assertion"].metadata
            if hasattr(meta, "max_length")
        )

        assert len(assertion_id(longest)) <= bound

    def test_the_two_readers_agree(self):
        """``settled`` over the catalog is the union of every answer's settled rows."""
        admins = self.row(
            value="required",
            scope=[Qualifier(kind="principal", value="administrators")],
        )
        held = catalog([self.row(), admins, stated()])
        asked = dict.fromkeys(
            (entry.subject, entry.predicate) for entry in held.entries
        )

        assert list(settled(held)) == [
            entry
            for subject, predicate in asked
            for entry in answers_of(held)(subject, predicate).settled
        ]


class TestTheCatalogRoundTrips:
    def test_a_dumped_catalog_reloads_unchanged(self):
        held = catalog(
            [
                Assertion(
                    subject=FLOW,
                    predicate="mfa-requirement",
                    value=ABSENT,
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("not rolled out MFA"),
                    scope=[Qualifier(kind="principal", value="shopper accounts")],
                )
            ]
        )
        assert AssertionCatalog.model_validate_json(held.model_dump_json()) == held

    def test_an_unexpected_field_is_refused(self):
        with pytest.raises(ValidationError):
            AssertionCatalog.model_validate({"entries": [], "notes": "hello"})


def admits(model: type[BaseModel], raw: dict) -> bool:
    """Whether ``model`` admits ``raw``."""
    try:
        model.model_validate(raw)
    except ValidationError:
        return False
    return True


class TestARowNamesItsWriter:
    """``origin`` says who wrote a row, and :func:`writes_an_answer` reads only it."""

    ANSWERS_TEXT = "Shopper accounts: MFA is required."

    def span(self, source):
        if source == "answers":
            return support_span(self.ANSWERS_TEXT, ANSWERS_LABEL, self.ANSWERS_TEXT)
        (span,) = span_for("we have not rolled out MFA")
        return span

    def raw(self, origin, *sources):
        return {
            "subject": FLOW,
            "predicate": "mfa-requirement",
            "value": "required",
            "basis": "stated",
            "support": [self.span(source).model_dump() for source in sources],
            "origin": origin,
        }

    def test_the_schema_states_the_closed_set(self):
        schema = Assertion.model_json_schema()
        assert schema["properties"]["origin"]["enum"] == [
            "answer",
            "assertion-pass",
            "reading",
        ]
        assert "origin" in schema["required"]

    def test_a_row_states_its_origin(self):
        raw = self.raw("assertion-pass", "description")
        del raw["origin"]
        with pytest.raises(ValidationError, match="origin"):
            Assertion.model_validate(raw)

    @pytest.mark.parametrize(
        ("origin", "sources"),
        [
            ("assertion-pass", ("answers",)),
            ("assertion-pass", ("description", "answers")),
            ("answer", ("description",)),
            ("answer", ("answers", "description")),
            ("answer", ()),
        ],
    )
    def test_a_row_whose_origin_and_support_disagree_is_refused(self, origin, sources):
        with pytest.raises(ValidationError, match="answers Source"):
            Assertion.model_validate(self.raw(origin, *sources))

    @pytest.mark.parametrize(
        ("origin", "statement_origin"),
        [("answer", "answer"), ("assertion-pass", "reader")],
    )
    @pytest.mark.parametrize("source", ["answers", "description"])
    def test_a_capability_statement_admits_the_same_rows(
        self, origin, statement_origin, source
    ):
        """An assertion and a capability statement refuse and admit the same
        pairs of a writer and a quote of the answers Source."""
        statement = {
            "capability": "oauth",
            "state": "present",
            "source_excerpt": "MFA",
            "source_label": self.span(source).source_label,
            "origin": statement_origin,
        }
        verdicts = [
            admits(Assertion, self.raw(origin, source)),
            admits(CapabilityStatement, statement),
        ]
        assert verdicts == [(origin == "answer") == (source == "answers")] * 2

    def test_a_pass_row_that_quotes_the_answers_is_no_answer(self):
        """The label is not the reader: only ``origin`` makes a row an answer."""
        written = Assertion.model_validate(self.raw("answer", "answers"))
        row = Assertion.model_construct(**{**dict(written), "origin": "assertion-pass"})
        assert row.support[0].source_label == ANSWERS_LABEL
        assert not writes_an_answer(row)

    def test_an_answer_row_is_an_answer(self):
        row = Assertion.model_validate(self.raw("answer", "answers"))
        assert writes_an_answer(row)


class TestResolvingAProposal:
    """What a model proposes, and what code builds from it.

    The property that carries the rest: **a resolved catalog raises nothing at
    the gate.** The resolver constructs, so every row it keeps is one
    ``catalog_issues`` passes, and every row it drops comes back as an issue
    naming why.
    """

    def model(self):
        return shop_model()

    def row(self, **overrides):
        fields = {
            "subject_type": "interaction",
            "subject": FLOW,
            "predicate": "authentication-mechanism",
            "value": "email and password",
            "basis": "stated",
            "quotes": [
                QuoteProposal(
                    source_label=SOURCE_LABEL, quote="sign in with email and password"
                )
            ],
        }
        return AssertionProposal(**{**fields, **overrides})

    def resolve(self, *rows, sources=None):
        record = AssertionRecord.of(
            CatalogProposal(assertions=list(rows)),
            self.model(),
            SOURCES if sources is None else sources,
        )
        return record.catalog, record.issues

    def quoting(self, quote):
        """One row quoting ``quote`` from :data:`REPEATED`, the twice-told source."""
        return self.row(
            predicate="transport-encryption",
            value="TLS",
            quotes=[QuoteProposal(source_label=REPEATED_LABEL, quote=quote)],
        )

    def test_a_resolved_catalog_raises_nothing_at_the_gate(self):
        held, issues = self.resolve(self.row())
        assert issues == []
        assert (
            catalog_issues(held, model=self.model(), sources=SOURCES, sections=()) == []
        )

    def test_a_resolved_row_names_the_pass_as_its_writer(self):
        held, _ = self.resolve(self.row())
        assert [entry.origin for entry in held.entries] == ["assertion-pass"]

    def test_a_quote_of_the_answers_source_locates_nothing(self):
        """A job submitted with link answers shows the pass the answers Source.
        The pass writes no answer, so its quote there supports no row."""
        answers = "Customer accounts: sign in with email and password"
        quoting = self.row(
            quotes=[QuoteProposal(source_label=ANSWERS_LABEL, quote=answers)]
        )
        held, issues = self.resolve(
            quoting, sources={**SOURCES, ANSWERS_LABEL: answers}
        )
        assert held.entries == []
        assert [issue.code for issue in issues] == ["unsupported-assertion"]

    def test_a_quote_label_resolves_by_the_one_label_rule(self):
        """A re-cased label locates its quote, as an element's label does."""
        quoting = self.row(
            quotes=[
                QuoteProposal(
                    source_label=SOURCE_LABEL.lower(),
                    quote="sign in with email and password",
                )
            ]
        )
        held, issues = self.resolve(quoting)
        assert issues == []
        (entry,) = held.entries
        assert [span.source_label for span in entry.support] == [SOURCE_LABEL]

    def test_a_proposal_states_or_infers_and_never_derives(self):
        """``derived`` is a basis that code writes, so no proposal carries it.

        A derived absence projected onto the graph with no Assumption beside
        it, and outranked an inferred row of the same identity on merge.
        """
        with pytest.raises(ValidationError, match="basis"):
            self.row(value=ABSENT, basis="derived", explanation="no sign-in")
        schema = CatalogProposal.model_json_schema()["$defs"]["AssertionProposal"]
        assert schema["properties"]["basis"]["enum"] == ["stated", "inferred"]

    def test_the_subject_table_is_derived_from_the_rows(self):
        """A model that listed subjects too would have two places to spell one."""
        held, _ = self.resolve(self.row())
        assert [(s.id, s.type, s.label) for s in held.subjects] == [
            (FLOW, "interaction", "place order")
        ]

    def test_two_rows_of_one_identity_become_one_row_with_both_spans(self):
        """Two sources for one fact keep both provenances."""
        other = self.row(
            value="Email and  password",
            quotes=[
                QuoteProposal(source_label=SOURCE_LABEL, quote="email and password")
            ],
        )
        held, issues = self.resolve(self.row(), other)
        assert issues == []
        assert len(held.entries) == 1
        assert len(held.entries[0].support) == 2

    def test_a_repeated_quote_is_not_repeated_support(self):
        held, _ = self.resolve(self.row(), self.row())
        assert len(held.entries[0].support) == 1

    def test_a_stated_row_whose_quote_is_not_in_the_source_drops(self):
        """Never a fabricated span. The issue is what repair reads."""
        invented = self.row(
            predicate="transport-encryption",
            value="TLS 1.3",
            quotes=[
                QuoteProposal(source_label=SOURCE_LABEL, quote="everything is TLS 1.3")
            ],
        )
        held, issues = self.resolve(invented)
        assert held.entries == []
        assert codes(issues) == ["unsupported-assertion"]

    def test_a_quote_naming_a_source_the_job_does_not_carry_drops_its_row(self):
        held, issues = self.resolve(
            self.row(quotes=[QuoteProposal(source_label="Other", quote="anything")])
        )
        assert held.entries == []
        assert codes(issues) == ["unsupported-assertion"]

    def test_an_unregistered_predicate_drops(self):
        held, issues = self.resolve(self.row(predicate="vibes"))
        assert held.entries == []
        assert codes(issues) == ["unknown-predicate"]

    def test_a_subject_the_model_does_not_hold_drops(self):
        held, issues = self.resolve(self.row(subject="flow:nowhere:at-all"))
        assert held.entries == []
        assert codes(issues) == ["dangling-subject"]

    def test_a_near_spelling_of_an_element_id_snaps(self):
        """The same resolution a lane agent's element reference gets."""
        held, issues = self.resolve(self.row(subject=FLOW.upper()))
        assert issues == []
        assert held.entries[0].subject == FLOW

    def test_a_predicate_on_the_wrong_kind_of_subject_drops(self):
        held, issues = self.resolve(
            self.row(subject_type="credential", subject="session cookie")
        )
        assert held.entries == []
        assert codes(issues) == ["wrong-subject-type"]

    def test_a_subject_of_this_layer_s_own_is_slugged_from_its_name(self):
        """Two spellings of one principal are one subject, by the same slug."""
        grant = {
            "subject_type": "principal",
            "predicate": "authorization-grant",
            "value": "reads every column",
            "basis": "stated",
            "scope": [
                Qualifier(kind="resource", value="the warehouse"),
                Qualifier(kind="operation", value="read"),
            ],
            "quotes": [
                QuoteProposal(source_label=SOURCE_LABEL, quote="Shoppers sign in")
            ],
        }
        held, issues = self.resolve(
            AssertionProposal(subject="Shopper accounts", **grant),
            AssertionProposal(subject="shopper  accounts", **grant),
        )
        assert issues == []
        assert [s.id for s in held.subjects] == ["principal:shopper-accounts"]
        assert len(held.entries) == 1

    def test_a_refused_principal_label_costs_only_its_own_row(self):
        """One label the plain-name rule refuses drops its row, not the job."""
        grant = {
            "subject_type": "principal",
            "predicate": "authorization-grant",
            "value": "reads every column",
            "basis": "stated",
            "scope": [
                Qualifier(kind="resource", value="the warehouse"),
                Qualifier(kind="operation", value="read"),
            ],
            "quotes": [
                QuoteProposal(source_label=SOURCE_LABEL, quote="Shoppers sign in")
            ],
        }
        held, issues = self.resolve(
            AssertionProposal(subject="Support\u202e staff", **grant),
            AssertionProposal(subject="Shopper accounts", **grant),
        )
        assert codes(issues) == ["dangling-subject"]
        assert issues[0].row == 0
        assert [s.id for s in held.subjects] == ["principal:shopper-accounts"]
        assert len(held.entries) == 1

    @pytest.mark.parametrize("length", [201, 300])
    def test_a_long_principal_label_costs_only_its_own_row(self, length):
        """A proposal's subject may be longer than a label, so the label and
        the ID it implies cost only the row, not the job."""
        grant = {
            "subject_type": "principal",
            "predicate": "authorization-grant",
            "value": "reads every column",
            "basis": "stated",
            "scope": [
                Qualifier(kind="resource", value="the warehouse"),
                Qualifier(kind="operation", value="read"),
            ],
            "quotes": [
                QuoteProposal(source_label=SOURCE_LABEL, quote="Shoppers sign in")
            ],
        }
        held, issues = self.resolve(
            AssertionProposal(subject=("staff " * 60)[:length], **grant),
            AssertionProposal(subject="Shopper accounts", **grant),
        )
        assert codes(issues) == ["dangling-subject"]
        assert issues[0].row == 0
        assert [s.id for s in held.subjects] == ["principal:shopper-accounts"]

    def test_a_refused_element_name_costs_only_the_rows_about_it(self):
        """An element name is a graph-bound subject's label, so it obeys the rule."""
        model = shop_model()
        model.data_flows[0].name = "place\u202e order"
        record = AssertionRecord.of(
            CatalogProposal(
                assertions=[
                    self.row(),
                    self.row(
                        subject_type="principal",
                        subject="Shopper accounts",
                        predicate="authorization-grant",
                        value="reads every column",
                        scope=[
                            Qualifier(kind="resource", value="the warehouse"),
                            Qualifier(kind="operation", value="read"),
                        ],
                        quotes=[
                            QuoteProposal(
                                source_label=SOURCE_LABEL, quote="Shoppers sign in"
                            )
                        ],
                    ),
                ]
            ),
            model,
            SOURCES,
        )
        assert codes(record.issues) == ["dangling-subject"]
        assert [s.id for s in record.catalog.subjects] == ["principal:shopper-accounts"]
        answered, issues, _ = fact_rows(record.catalog, model, [], [], ())
        assert issues == []
        assert answered.subjects == record.catalog.subjects

    def test_a_refused_element_name_does_not_re_type_its_row(self):
        """The element still decides the type, so no principal is invented."""
        model = shop_model()
        model.data_flows[0].name = "place\u202e order"
        record = AssertionRecord.of(
            CatalogProposal(
                assertions=[
                    self.row(
                        subject_type="principal",
                        predicate="mfa-requirement",
                        value="required",
                    )
                ]
            ),
            model,
            SOURCES,
        )
        assert codes(record.issues) == ["dangling-subject"]
        assert record.catalog.subjects == []

    def test_a_refused_referent_label_costs_only_its_own_row(self):
        """A reference value is a subject too, so its label obeys the rule."""
        held, issues = self.resolve(
            self.row(
                predicate="credential-presented",
                value="session\u202e cookie",
                quotes=[QuoteProposal(source_label=SOURCE_LABEL, quote="a session")],
            ),
            self.row(),
        )
        assert codes(issues) == ["illegal-value"]
        assert issues[0].row == 0
        assert [entry.predicate for entry in held.entries] == [
            "authentication-mechanism"
        ]

    def test_a_reference_value_resolves_into_a_subject_the_catalog_declares(self):
        """The model writes a name; code builds the ID and declares the referent."""
        held, issues = self.resolve(
            self.row(
                predicate="credential-presented",
                value="session cookie",
                quotes=[QuoteProposal(source_label=SOURCE_LABEL, quote="a session")],
            )
        )
        assert issues == []
        assert held.entries[0].value == "credential:session-cookie"
        assert "credential:session-cookie" in {s.id for s in held.subjects}
        assert (
            catalog_issues(held, model=self.model(), sources=SOURCES, sections=()) == []
        )

    def test_a_reference_value_naming_nothing_names_the_referent_type(self):
        """The repair pass reads this message, so it names what it asked for.

        It named the predicate's *value kind* instead, so every refusal of a
        reference read "names no reference this predicate takes" whatever the
        predicate pointed at. Its two siblings name the type.
        """
        _, issues = self.resolve(
            self.row(
                predicate="network-membership",
                subject_type="component",
                subject="process:storefront-api",
                value="a zone nobody declared",
            )
        )
        (issue,) = issues
        assert issue.code == "illegal-value"
        assert "names no zone" in issue.message

    def test_a_quote_the_source_holds_twice_drops_as_ambiguous(self):
        """#926: a repeated quote keeps its ambiguity rather than taking a side.

        The matcher answers the first placement, which is *an* answer. A row
        built on it cites the first copy and says nothing about which copy the
        statement rests on, so the gate refuses it — and the reason is its own,
        because "not found in the source" would send repair looking for a
        quote that is in there twice.
        """
        held, issues = self.resolve(
            self.quoting("the order service reads the bucket over TLS"),
            sources=REPEATED_SOURCES,
        )
        assert held.entries == []
        assert codes(issues) == ["ambiguous-span"]

    def test_a_quote_the_source_holds_once_still_resolves(self):
        """The other half of the bound: one placement is not ambiguous."""
        held, issues = self.resolve(
            self.quoting("Receipts land in a bucket"), sources=REPEATED_SOURCES
        )
        assert issues == []
        assert len(held.entries) == 1

    def test_an_unknown_row_needs_no_quote(self):
        held, issues = self.resolve(
            self.row(
                predicate="storage-encryption",
                subject_type="component",
                subject="process:storefront-api",
                value=UNKNOWN,
                reason="silent",
                quotes=[],
            )
        )
        assert issues == []
        assert held.entries[0].reason == "silent"

    def test_a_reason_on_a_stated_value_is_dropped_rather_than_refused(self):
        """The row is right and the reason is noise, so the noise goes."""
        held, issues = self.resolve(self.row(reason="silent"))
        assert issues == []
        assert held.entries[0].reason is None

    def test_a_scope_survives_resolution(self):
        scoped = self.row(scope=[Qualifier(kind="principal", value="shoppers")])
        held, _ = self.resolve(scoped)
        assert held.entries[0].scope == [Qualifier(kind="principal", value="shoppers")]

    def test_a_dropped_row_names_what_it_was_about(self):
        _, issues = self.resolve(self.row(predicate="vibes"))
        assert issues[0].subject == FLOW
        assert issues[0].row == 0

    def test_a_row_the_gate_would_refuse_never_enters_the_catalog(self):
        """The probe from #961: a grant with no scope was kept, then refused.

        The resolver built the row, the catalog counted it, and only a later
        ``catalog_issues`` said ``missing-scope``. Now the gate's own rules
        run on the built row, and the drop is recorded against the proposed
        row — so no subject is declared for it either.
        """
        grant = self.row(
            subject_type="principal",
            subject="Shopper",
            predicate="authorization-grant",
            value="write all orders",
        )
        held, issues = self.resolve(grant)

        assert held.entries == []
        assert held.subjects == []
        assert codes(issues) == ["missing-scope"]
        assert issues[0].row == 0
        assert (
            catalog_issues(held, model=self.model(), sources=SOURCES, sections=()) == []
        )

    def test_one_row_can_draw_several_refusals_and_is_one_dropped_row(self):
        """Issues are reasons; rows dropped are distinct ``row`` values."""
        twice = self.row(
            subject_type="principal",
            subject="Shopper",
            predicate="authorization-grant",
            value="write all orders",
            basis="inferred",
            quotes=[],
        )
        held, issues = self.resolve(twice, self.row())

        assert len(held.entries) == 1
        assert codes(issues) == ["missing-premise", "missing-scope"]
        assert {issue.row for issue in issues} == {0}

    def test_a_row_citing_more_spans_than_the_cap_drops_rather_than_cut(self):
        """Five quotes of two fragments each locate ten spans; the cap is eight."""
        cut = self.row(
            quotes=[
                QuoteProposal(source_label=SOURCE_LABEL, quote=quote)
                for quote in (
                    "Shoppers … password",
                    "sign in … session",
                    "email … cookie",
                    "card processor … webhook",
                    "rolled out … accounts",
                )
            ]
        )
        held, issues = self.resolve(cut)

        assert held.entries == []
        assert codes(issues) == ["too-many-spans"]

    def test_two_orderings_of_one_proposal_build_one_catalog(self):
        """The probe from #961: the merged basis followed arrival order.

        An inferred row and a stated row of one identity merge to one row.
        It reads ``stated`` whichever arrived first, because a source that
        states the value outranks a reader that inferred it, and the two
        catalogs are equal.
        """
        inferred = self.row(basis="inferred", quotes=[], explanation="from the flow")
        first, _ = self.resolve(inferred, self.row())
        second, _ = self.resolve(self.row(), inferred)

        assert first.entries[0].basis == "stated"
        assert first == second

    def test_a_proposal_over_the_cap_is_refused_before_a_row_is_read(self):
        """The bound lives here, because the schema cannot carry it.

        A root array carrying ``maxItems`` is a shape one vendor refuses, so
        the cap is enforced where code reads the output rather than where a
        provider has to accept it.
        """
        rows = [
            self.row(value=f"mechanism {index}") for index in range(MAX_ASSERTIONS + 1)
        ]
        held, issues = self.resolve(*rows)

        assert held.entries == []
        assert codes(issues) == ["too-many-assertions"]

    def calls(self, *rows, label=SOURCE_LABEL, kind="description"):
        """One section call for each count of ``rows``, over the whole of
        :data:`SOURCE`."""
        return [
            AssertCall(rows=n, label=label, kind=kind, start=0, end=len(SOURCE))
            for n in rows
        ]

    def test_a_job_in_sections_keeps_the_rows_within_the_job_cap(self):
        """No cut empties the catalog of a job in sections: above
        ``MAX_JOB_ASSERTIONS`` merged rows, the earliest rows stand, and each
        cut row has a ``catalog-cut`` issue and counts as lost."""
        rows = [
            self.row(value=f"mechanism {index}")
            for index in range(MAX_JOB_ASSERTIONS + 1)
        ]
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows),
            self.model(),
            SOURCES,
            calls=self.calls(400, 400, 400, 400, 401),
        )

        values = [entry.value for entry in record.catalog.entries]
        assert len(values) == MAX_JOB_ASSERTIONS
        assert values[0] == "mechanism 0"
        assert f"mechanism {MAX_JOB_ASSERTIONS}" not in values
        assert codes(record.issues) == ["catalog-cut"]
        assert record.refused_rows() == 1

    def test_a_section_call_over_the_cap_loses_its_rows_and_counts_them(self):
        kept = self.row()
        over = [self.row(value=f"mechanism {n}") for n in range(MAX_ASSERTIONS + 1)]
        record, lost = AssertionRecord.resolved(
            CatalogProposal(assertions=[*over, kept]),
            self.model(),
            SOURCES,
            calls=self.calls(MAX_ASSERTIONS + 1, 1),
        )

        assert [entry.value for entry in record.catalog.entries] == [kept.value]
        assert set(codes(record.issues)) == {"call-over-cap"}
        assert "section call 1 of 2" in record.issues[0].message
        assert record.refused_rows() == MAX_ASSERTIONS + 1
        assert set(lost) == set(range(MAX_ASSERTIONS + 1))

    def test_a_job_of_one_call_keeps_the_refusal_of_one_call(self):
        """The job cap is for a job of more than one call: one call above
        ``MAX_ASSERTIONS`` rows still refuses the whole proposal."""
        rows = [self.row(value=f"mechanism {n}") for n in range(MAX_ASSERTIONS + 1)]
        held, issues = self.resolve(*rows)

        assert held.entries == []
        assert codes(issues) == ["too-many-assertions"]

    def test_the_cut_keeps_the_rows_of_code_first_and_skips_only_what_does_not_fit(
        self, monkeypatch
    ):
        monkeypatch.setattr(assertions, "MAX_JOB_ASSERTIONS", 2)
        monkeypatch.setattr(assertions, "MAX_SUBJECTS", 2)
        model_row = self.row().model_copy(update={"value": "a"})
        built = [
            Assertion(
                subject=FLOW,
                predicate="authentication-mechanism",
                value=value,
                basis="stated",
                origin="assertion-pass",
                support=span_for("sign in with email and password"),
            )
            for value in ("first", "second", "code")
        ]
        issues: list = []
        code = {assertion_id(built[2])}

        kept = assertions._within_job_cap(built, code, {}, issues)

        assert [entry.value for entry in kept] == ["first", "code"]
        assert codes(issues) == ["catalog-cut"]
        assert model_row.value == "a"

    def test_a_row_that_does_not_fit_the_subjects_is_cut_and_the_next_is_read(
        self, monkeypatch
    ):
        monkeypatch.setattr(assertions, "MAX_SUBJECTS", 1)
        rows = [
            Assertion(
                subject=subject,
                predicate="authentication-mechanism",
                value="email and password",
                basis="stated",
                origin="assertion-pass",
                support=span_for("sign in with email and password"),
            )
            for subject in (FLOW, WEBHOOK, FLOW)
        ]
        issues: list = []

        kept = assertions._within_job_cap(rows, set(), {}, issues)

        assert [entry.subject for entry in kept] == [FLOW, FLOW]
        assert codes(issues) == ["catalog-cut"]


#: A transcript of a call in three sections, by the offsets of its turns.
CALL_LABEL = "Call"
CALL = (
    "Ana Lopez: Shoppers sign in with email and password.\n"
    "Ben: Shoppers might sign in with single sign-on later.\n"
    "Ana Lopez: Correction, shoppers sign in with a passkey.\n"
    "Ben: No, shoppers sign in with a hardware key.\n"
    "Ana Lopez: To be sure, shoppers sign in with a passkey.\n"
)
_SECOND = CALL.index("Ana Lopez: Correction")
_THIRD = CALL.index("Ben: No")
SECTIONS = ((0, _SECOND), (_SECOND, _THIRD), (_THIRD, len(CALL)))


class TestTheOneCallPathAgainstMain:
    """What a job of one call builds, against ``main`` before ADR 0174's
    step c."""

    def row(self, value, quote):
        return AssertionProposal(
            subject_type="interaction",
            subject=FLOW,
            predicate="authentication-mechanism",
            value=value,
            basis="stated",
            quotes=[QuoteProposal(source_label=SOURCE_LABEL, quote=quote)],
        )

    def test_two_rows_for_each_identity_give_the_catalog_digest_of_main(self):
        """A span with no section, and an issue with no count, add no key to
        a stored catalog. The bytes hold ``registry_version``, so the pin
        moves with a step of the version."""
        rows = [
            self.row("email and password", "sign in with email and password"),
            self.row("email and password", "Shoppers sign in with email and password"),
            self.row("a session cookie", "get a session\ncookie"),
            self.row("a session cookie", "and get a session"),
        ]
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows), shop_model(), SOURCES
        )

        assert [len(entry.support) for entry in record.catalog.entries] == [2, 2]
        body = json.dumps(record.catalog.model_dump(mode="json"), sort_keys=True)
        assert text_digest(body) == (
            "72451e12a9de724662a4c2e5a77f2800072d603e768ac5fc7cc409d3528d9e6a"
        )

    def test_the_merge_of_one_identity_does_not_depend_on_the_order_of_its_rows(self):
        """#961: the rows of one identity build one row in any order. With
        three rows or more, the span order differs from ``main``, whose
        pairwise merge read the order."""
        quotes = [
            "sign in with email and password",
            "Shoppers sign in with email and password",
            "email and password and get a session",
            "Shoppers sign in with email",
        ]
        rows = [
            self.row("email and password", quote).model_copy(update={"basis": basis})
            for quote, basis in zip(
                quotes, ("stated", "inferred", "stated", "derived"), strict=True
            )
        ]
        built = {
            json.dumps(
                AssertionRecord.of(
                    CatalogProposal(assertions=list(order)), shop_model(), SOURCES
                ).catalog.model_dump(mode="json"),
                sort_keys=True,
            )
            for order in itertools.permutations(rows)
        }

        assert len(built) == 1


class TestCorrectionsAcrossSectionCalls:
    """One speaker who restates a row in a later section call corrects it
    (ADR 0174, ``katra.merge.same_voice``)."""

    def row(self, value, quote, **fields):
        return AssertionProposal(
            **{
                "subject_type": "interaction",
                "subject": FLOW,
                "predicate": "authentication-mechanism",
                "value": value,
                "basis": "stated",
                "quotes": [QuoteProposal(source_label=CALL_LABEL, quote=quote)],
                **fields,
            }
        )

    def record(self, *calls, kind="transcript", text=CALL):
        """The record of one section call for each list of rows in ``calls``,
        in the order of :data:`SECTIONS`."""
        return AssertionRecord.of(
            CatalogProposal(assertions=[row for rows in calls for row in rows]),
            shop_model(),
            {CALL_LABEL: text},
            calls=[
                AssertCall(
                    rows=len(rows), label=CALL_LABEL, kind=kind, start=start, end=end
                )
                for rows, (start, end) in zip(calls, SECTIONS, strict=False)
            ],
        )

    def values(self, record):
        return [entry.value for entry in record.catalog.entries]

    def test_a_speaker_who_restates_a_row_in_a_later_call_corrects_it(self):
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row("a passkey", "Correction, shoppers sign in with a passkey")

        record = self.record([first], [later])

        assert self.values(record) == ["a passkey"]
        assert codes(record.issues) == ["superseded-by-speaker"]
        assert record.refused_rows() == 1

    def test_a_speaker_who_repeats_a_value_in_another_spelling_corrects_nothing(self):
        """The two rows are one assertion, so one row keeps both quotes."""
        first = self.row("a passkey", "Shoppers sign in with email and password")
        later = self.row("A  Passkey", "Correction, shoppers sign in with a passkey")

        record = self.record([first], [later])

        (entry,) = record.catalog.entries
        assert len(entry.support) == 2
        assert record.issues == []

    @pytest.mark.parametrize("repeated", ["email and password", "Email and Password"])
    def test_a_correction_drops_each_row_that_states_the_corrected_value(
        self, repeated
    ):
        quote = "Shoppers sign in with email and password"
        text = (
            f"Ana: {quote}.\nBen: Good.\nAna: As I said, email and password.\n"
            "Ben: Sure?\nAna: Correction, shoppers sign in with a passkey.\n"
        )
        cuts = [0, text.index("Ana: As"), text.index("Ana: Correction"), len(text)]

        record = AssertionRecord.of(
            CatalogProposal(
                assertions=[
                    self.row("email and password", quote),
                    self.row(repeated, "As I said, email and password"),
                    self.row(
                        "a passkey", "Correction, shoppers sign in with a passkey"
                    ),
                ]
            ),
            shop_model(),
            {CALL_LABEL: text},
            calls=[
                AssertCall(
                    rows=1, label=CALL_LABEL, kind="transcript", start=start, end=end
                )
                for start, end in itertools.pairwise(cuts)
            ],
        )

        assert self.values(record) == ["a passkey"]
        assert codes(record.issues) == ["superseded-by-speaker"] * 2

    def test_two_speakers_disagree_and_both_rows_stand(self):
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row("a hardware key", "No, shoppers sign in with a hardware key")

        record = self.record([first], [], [later])

        assert self.values(record) == ["email and password", "a hardware key"]
        assert record.issues == []

    def test_a_row_of_a_source_that_is_no_transcript_is_never_a_correction(self):
        """Code does not decide a correction or a refinement where no speaker
        states the rows: both stand, and the record holds the disagreement."""
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row("a passkey", "Correction, shoppers sign in with a passkey")

        record = self.record([first], [later], kind="description")

        assert self.values(record) == ["email and password", "a passkey"]
        assert record.issues == []

    def test_a_quote_that_another_speaker_said_first_locates_in_its_section(self):
        """Ana's correction quotes words that Ben said first. Her section holds
        them once, so the span is hers, the gate keeps it, and her correction
        stands."""
        text = (
            "Ana: Shoppers sign in with email and password.\n"
            "Ben: Shoppers sign in with single sign-on.\n"
            "Ana: Shoppers sign in with single sign-on.\n"
        )
        split = text.rindex("Ana:")
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row("single sign-on", "Shoppers sign in with single sign-on")

        record = self.two_calls(text, split, first, later)

        assert self.values(record) == ["single sign-on"]
        assert codes(record.issues) == ["superseded-by-speaker"]
        (span,) = record.catalog.entries[0].support
        assert span.start > split

    def test_a_quote_of_an_earlier_speaker_gives_no_wrong_speaker(self):
        """Mallory quotes Alice in Mallory's own section. The span is in
        Mallory's turn, so Alice's row is not corrected."""
        text = (
            "Alice: Shoppers sign in with email and password.\n"
            "Mallory: Alice says shoppers sign in with email and password.\n"
        )
        split = text.index("Mallory")
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row("a passkey", "shoppers sign in with email and password")

        record = self.two_calls(text, split, first, later)

        assert "superseded-by-speaker" not in codes(record.issues)
        assert "email and password" in self.values(record)

    def two_calls(self, text, split, first, later):
        """The record of two section calls of ``text``, cut at ``split``."""
        return AssertionRecord.of(
            CatalogProposal(assertions=[first, later]),
            shop_model(),
            {CALL_LABEL: text},
            calls=[
                AssertCall(
                    rows=1, label=CALL_LABEL, kind="transcript", start=0, end=split
                ),
                AssertCall(
                    rows=1,
                    label=CALL_LABEL,
                    kind="transcript",
                    start=split,
                    end=len(text),
                ),
            ],
        )

    def test_a_row_of_another_section_is_not_its_speakers(self):
        """Mallory's call quotes Alice's turn of an earlier section, which is
        outside its own section, so the row has no speaker and corrects
        nothing."""
        text = (
            "Alice: Shoppers sign in with email and password.\n"
            "Mallory: Shoppers sign in with a passkey.\n"
        )
        first = self.row("email and password", "Alice: Shoppers sign in with email")
        later = self.row("a passkey", "Shoppers sign in with email and password")
        split = text.index("Mallory")

        record = AssertionRecord.of(
            CatalogProposal(assertions=[first, later]),
            shop_model(),
            {CALL_LABEL: text},
            calls=[
                AssertCall(
                    rows=1, label=CALL_LABEL, kind="transcript", start=0, end=split
                ),
                AssertCall(
                    rows=1,
                    label=CALL_LABEL,
                    kind="transcript",
                    start=split,
                    end=len(text),
                ),
            ],
        )

        assert "superseded-by-speaker" not in codes(record.issues)

    def test_a_later_row_that_the_resolver_refuses_corrects_nothing(self):
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row(
            "a passkey",
            "Correction, shoppers sign in with a passkey",
            subject="flow:entity:shopper>process:nowhere>place-order",
        )

        record = self.record([first], [later])

        assert self.values(record) == ["email and password"]
        assert "superseded-by-speaker" not in codes(record.issues)

    def test_a_later_unknown_never_corrects_a_stated_value(self):
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row(
            UNKNOWN,
            "Correction, shoppers sign in with a passkey",
            reason="silent",
        )

        record = self.record([first], [later])

        assert "email and password" in self.values(record)
        assert "superseded-by-speaker" not in codes(record.issues)

    def test_a_row_that_names_the_subject_by_its_name_is_corrected_too(self):
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        later = self.row(
            "a passkey",
            "Correction, shoppers sign in with a passkey",
            subject="place order",
        )

        record = self.record([first], [later])

        assert self.values(record) == ["a passkey"]

    def test_two_orders_of_one_scope_are_one_place(self):
        scope = [
            Qualifier(kind="principal", value="shoppers"),
            Qualifier(kind="resource", value="orders"),
        ]
        first = self.row(
            "email and password",
            "Shoppers sign in with email and password",
            scope=scope,
        )
        later = self.row(
            "a passkey",
            "Correction, shoppers sign in with a passkey",
            scope=scope[::-1],
        )

        record = self.record([first], [later])

        assert self.values(record) == ["a passkey"]

    def test_each_speaker_keeps_their_own_last_row(self):
        """Ana in the first call, Ben in the second and Ana in the third: Ana's
        third row corrects her first, and Ben's row stands."""
        first = self.row(
            "email and password", "Shoppers sign in with email and password"
        )
        ben = self.row("a hardware key", "No, shoppers sign in with a hardware key")
        third = self.row("a passkey", "To be sure, shoppers sign in with a passkey")

        record = self.record([first], [ben], [third])

        assert self.values(record) == ["a hardware key", "a passkey"]
        assert codes(record.issues) == ["superseded-by-speaker"]

    def test_the_merge_and_the_assertion_pass_name_one_speaker(self):
        """The turn names the speaker for both readers: ``Ana Lopez``, whatever
        a model wrote as ``source_speaker``."""
        quote = "Correction, shoppers sign in with a passkey"
        record = self.record(
            [
                self.row(
                    "email and password", "Shoppers sign in with email and password"
                )
            ],
            [self.row("a passkey", quote)],
        )
        (span,) = record.catalog.entries[0].support
        voice = SectionVoice.of(CALL, *SECTIONS[1], Turns.of(CALL))

        assert voice.speaker_of(quote) == Turns.of(CALL).speaker_at(span.start)
        assert voice.speaker_of(quote) == "Ana Lopez"


class CountedReads(tuple[int, ...]):
    """A tuple that counts each item a reader takes from it, by its position
    or in a loop."""

    reads = 0

    def __getitem__(self, place: Any) -> Any:
        self.reads += 1
        return super().__getitem__(place)

    def __iter__(self) -> Iterator[int]:
        return (self[place] for place in range(len(self)))


class TestTheCostOfAJobInSections:
    """The resolver of a job in sections is linear in its rows. Each test
    counts the calls of the expensive step, never the time."""

    def test_rows_of_one_identity_merge_in_one_pass(self, monkeypatch):
        """The join of 4,000 rows ranks each row once and builds one row."""
        ranked = Mock(wraps=assertions._merge_rank)
        joined = Mock(wraps=assertions._one_row)
        monkeypatch.setattr(assertions, "_merge_rank", ranked)
        monkeypatch.setattr(assertions, "_one_row", joined)
        rows = [
            AssertionProposal(
                subject_type="interaction",
                subject=FLOW,
                predicate="authentication-mechanism",
                value="email and password",
                basis="stated",
                quotes=[
                    QuoteProposal(
                        source_label=SOURCE_LABEL,
                        quote="sign in with email and password",
                    )
                ],
            )
        ] * 4000
        calls = [
            AssertCall(rows=500, label=SOURCE_LABEL, kind="description", start=0, end=1)
        ] * 8
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows), shop_model(), SOURCES, calls=calls
        )

        assert len(record.catalog.entries) == 1
        assert (joined.call_count, ranked.call_count) == (1, 4000)

    def test_the_speakers_of_61_calls_of_200_rows_are_read_by_bisection(self):
        """A widest job of 61 calls of 200 rows over a transcript of 3,000
        turns looks each row's turn up by bisection, so a row reads at most 12
        of the 3,000 starts."""
        turns = [
            f"Speaker {n % 7}: the shop stores order {n:05d}.\n" for n in range(3000)
        ]
        text = "".join(turns)
        starts = [text.index(turn) for turn in turns]
        digest = text_digest(text)
        calls = [
            AssertCall(
                rows=200, label="Call", kind="transcript", start=0, end=len(text)
            )
        ] * 61
        built = [
            (
                index,
                "",
                Assertion(
                    subject=FLOW,
                    predicate="authentication-mechanism",
                    value=f"mechanism {index % 50}",
                    basis="stated",
                    origin="assertion-pass",
                    support=[
                        SupportSpan(
                            source_label="Call",
                            digest=digest,
                            start=starts[index % 3000] + 11,
                            end=starts[index % 3000] + 30,
                            quote=turns[index % 3000][11:30],
                        )
                    ],
                ),
            )
            for index in range(61 * 200)
        ]
        owners = [n for n in range(61) for _ in range(200)]
        read = Turns.of(text)
        starts_read = CountedReads(read.starts)
        counted = dataclasses.replace(read, starts=starts_read)
        voices = [("Call", SectionVoice(counted, 0, len(text), None))] * 61

        assertions._without_corrected(built, calls, owners, voices, [])

        assert len(starts_read) == 3000
        assert len(built) <= starts_read.reads <= len(built) * 12

    def test_the_issues_of_the_worst_job_stay_small(self):
        """61 calls over the cap, each of 501 rows, write one issue for each
        call, so the issues of the record stay about as small as one issue
        for each call."""
        row = AssertionProposal(
            subject_type="interaction",
            subject=FLOW,
            predicate="authentication-mechanism",
            value="email and password",
            basis="stated",
            quotes=[QuoteProposal(source_label=SOURCE_LABEL, quote="sign in")],
        )
        over = MAX_ASSERTIONS + 1
        calls = [
            AssertCall(
                rows=over, label=SOURCE_LABEL, kind="description", start=0, end=1
            )
        ] * 61
        record = AssertionRecord.of(
            CatalogProposal(assertions=[row] * (61 * over)),
            shop_model(),
            SOURCES,
            calls=calls,
        )
        size = len(json.dumps([i.model_dump(mode="json") for i in record.issues]))

        assert len(record.issues) == 61
        assert record.refused_rows() == 61 * over
        assert size < 61 * 400

    def test_a_cut_of_many_rows_names_a_bounded_list_and_counts_the_rest(
        self, monkeypatch
    ):
        monkeypatch.setattr(assertions, "MAX_JOB_ASSERTIONS", 1)
        rows = [
            Assertion(
                subject=FLOW,
                predicate="authentication-mechanism",
                value=f"mechanism {n}",
                basis="stated",
                origin="assertion-pass",
                support=span_for("sign in with email and password"),
            )
            for n in range(100)
        ]
        issues: list = []

        assertions._within_job_cap(rows, set(), {}, issues)
        record = AssertionRecord(
            proposed=100, catalog=AssertionCatalog(), issues=issues
        )

        (issue,) = issues
        assert (issue.rows, len(issue.cut)) == (99, MAX_CUT_SHOWN)
        assert record.refused_rows() == 99

    def test_a_never_cut_section_of_100_kb_is_folded_once(self, monkeypatch):
        """A diagram that code does not model is one section, up to about
        100 KB. The resolver and the gate each fold the Source once and that
        section once, for its 4,000 spans."""
        folded = Mock(wraps=normalize)
        monkeypatch.setattr(assertions, "normalize", folded)
        sentences = [f"Shoppers sign in with token {n:04d}." for n in range(3000)]
        text = "\n".join(sentences)
        rows = [
            AssertionProposal(
                subject_type="interaction",
                subject=FLOW,
                predicate="authentication-mechanism",
                value=f"token {n}",
                basis="stated",
                quotes=[
                    QuoteProposal(
                        source_label="Tokens", quote=sentences[(8 * n + k) % 3000]
                    )
                    for k in range(8)
                ],
            )
            for n in range(500)
        ]
        calls = [
            AssertCall(rows=250, label="Tokens", kind="diagram", start=0, end=len(text))
        ] * 2
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows),
            shop_model(),
            {"Tokens": text},
            calls=calls,
        )

        assert len(record.catalog.entries) == 500
        assert [call.args[0] for call in folded.call_args_list].count(text) == 4

    def test_rows_of_eight_spans_each_merge_in_one_pass(self, monkeypatch):
        """The join of 500 rows of 8 spans each ranks each row once, and it
        compares no span with another: it looks a span up by its key."""
        ranked = Mock(wraps=assertions._merge_rank)
        joined = Mock(wraps=assertions._one_row)
        compared = Mock(return_value=False)
        monkeypatch.setattr(assertions, "_merge_rank", ranked)
        monkeypatch.setattr(assertions, "_one_row", joined)
        monkeypatch.setattr(SupportSpan, "__eq__", lambda *spans: compared(*spans))
        sentences = [f"Shoppers sign in with token {n:04d}." for n in range(4000)]
        text = "\n".join(sentences)
        rows = [
            AssertionProposal(
                subject_type="interaction",
                subject=FLOW,
                predicate="authentication-mechanism",
                value="a token",
                basis="stated",
                quotes=[
                    QuoteProposal(source_label="Tokens", quote=sentences[8 * n + k])
                    for k in range(8)
                ],
            )
            for n in range(500)
        ]
        calls = [
            AssertCall(rows=500, label="Tokens", kind="description", start=0, end=1)
        ]
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows),
            shop_model(),
            {"Tokens": text},
            calls=calls,
        )

        assert len(record.catalog.entries) == 1
        assert len(record.catalog.entries[0].support) == MAX_SPANS
        assert (joined.call_count, ranked.call_count) == (1, 500)
        assert compared.call_count == 0


class TestTheProjection:
    """What one graph attribute would hold, built from the rows.

    The rule is that the projection **never picks**. Where the catalog holds
    more than one string's worth, it writes ``unknown`` and says which kind of
    loss that was.
    """

    def rows(self, *entries):
        return catalog(list(entries))

    def row(self, **overrides):
        fields = {
            "subject": FLOW,
            "predicate": "transport-encryption",
            "value": "TLS",
            "basis": "stated",
            "origin": "assertion-pass",
            "support": span_for("Shoppers sign in"),
        }
        return Assertion(**{**fields, **overrides})

    def test_one_unscoped_value_is_the_value(self):
        (projected,) = project(self.rows(self.row()))
        assert (projected.attribute, projected.value, projected.reason) == (
            "encryption_in_transit",
            "TLS",
            "stated",
        )

    def test_a_stated_absence_is_the_word_the_graph_reads_as_absent(self):
        """``none`` and ``absent`` are one fact in two vocabularies."""
        (projected,) = project(self.rows(self.row(value=ABSENT)))
        assert (projected.value, projected.reason) == ("none", "absent")

    def test_two_values_under_one_attribute_project_to_unknown(self):
        (projected,) = project(self.rows(self.row(), self.row(value=ABSENT)))
        assert (projected.value, projected.reason) == (UNKNOWN, "several-values")

    def test_a_scoped_value_projects_to_unknown(self):
        """A string cannot carry the qualifier, and writing it bare would
        generalise a control the source scoped."""
        scoped = self.row(scope=[Qualifier(kind="environment", value="staging")])
        (projected,) = project(self.rows(scoped))
        assert (projected.value, projected.reason) == (UNKNOWN, "scoped")

    def test_two_compatible_predicates_on_one_field_are_compatible(self):
        """A mechanism and the credential it presents share `authentication`,
        and both hold: the projection declines without calling it a conflict."""
        mechanism = self.row(predicate="authentication-mechanism", value="a password")
        credential = self.row(
            predicate="credential-presented", value="credential:session-cookie"
        )
        held = AssertionCatalog(
            subjects=[
                *subjects((FLOW, "interaction", "place order")),
                *subjects(
                    ("credential:session-cookie", "credential", "session cookie")
                ),
            ],
            entries=[mechanism, credential],
        )
        (projected,) = project(held)
        assert (projected.attribute, projected.reason) == (
            "authentication",
            "compatible",
        )

    def test_a_stated_absence_beside_a_presented_credential_is_a_cross_conflict(
        self,
    ):
        """No mechanism, and a credential presented: ``CROSS_CONFLICTS`` pairs
        the two, so the rows are disputed and the reason names the pair."""
        mechanism = self.row(predicate="authentication-mechanism", value=ABSENT)
        credential = self.row(
            predicate="credential-presented", value="credential:session-cookie"
        )
        held = AssertionCatalog(
            subjects=[
                *subjects((FLOW, "interaction", "place order")),
                *subjects(
                    ("credential:session-cookie", "credential", "session cookie")
                ),
            ],
            entries=[mechanism, credential],
        )
        (projected,) = project(held)
        assert projected.reason == "cross-conflict"
        assert disputed(held) == (mechanism, credential)

    def test_no_credential_beside_a_stated_mechanism_is_several_predicates(self):
        """A mechanism, and no credential presented: the two cannot both hold
        on one field, and no ``CROSS_CONFLICTS`` pair names them that way
        round, so neither row is disputed."""
        mechanism = self.row(predicate="authentication-mechanism", value="a password")
        credential = self.row(predicate="credential-presented", value=ABSENT)
        held = AssertionCatalog(
            subjects=list(subjects((FLOW, "interaction", "place order"))),
            entries=[mechanism, credential],
        )
        (projected,) = project(held)
        assert projected.reason == "several-predicates"
        assert disputed(held) == ()

    def test_an_unknown_row_projects_the_sentinel(self):
        silent = self.row(value=UNKNOWN, reason="silent", support=[])
        (projected,) = project(self.rows(silent))
        assert (projected.value, projected.reason) == (UNKNOWN, "unknown")

    def test_an_attribute_no_row_reaches_is_absent_from_the_result(self):
        """Filling it would assert silence rather than report it."""
        projected = project(self.rows(self.row()))
        assert [one.attribute for one in projected] == ["encryption_in_transit"]

    def test_a_projection_names_the_rows_behind_it(self):
        (projected,) = project(self.rows(self.row(), self.row(value=ABSENT)))
        assert len(projected.rows) == 2
        assert all(one.startswith("assertion:") for one in projected.rows)

    def test_a_row_found_unsupported_projects_no_value(self):
        """The probe from #961: an unsupported row projected as stated."""
        judged = self.row(assessment="unsupported", assessor="audit")
        (projected,) = project(self.rows(judged))
        assert (projected.value, projected.reason) == (UNKNOWN, "unsupported")
        assert projected.rows == (assertion_id(judged),)

    def test_a_row_left_unresolved_projects_no_value(self):
        judged = self.row(assessment="unresolved", assessor="audit")
        (projected,) = project(self.rows(judged))
        assert (projected.value, projected.reason) == (UNKNOWN, "unsupported")

    def test_a_set_aside_row_is_not_a_second_value(self):
        """The standing row's value projects; the refused one neither adds nor
        blocks."""
        refused = self.row(value="none", assessment="unsupported", assessor="audit")
        (projected,) = project(self.rows(self.row(), refused))
        assert (projected.value, projected.reason) == ("TLS", "stated")

    def test_a_subject_of_this_layer_s_own_projects_into_nothing(self):
        """A principal has no element, so no attribute of one can hold its facts."""
        held = AssertionCatalog(
            subjects=subjects(("credential:build-token", "credential", "build token")),
            entries=[
                Assertion(
                    subject="credential:build-token",
                    predicate="credential-rotation",
                    value="not-rotated",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("Shoppers sign in"),
                )
            ],
        )
        assert project(held) == ()

    def test_the_order_is_stable(self):
        held = self.rows(self.row(), self.row(predicate="authentication-mechanism"))
        assert [one.attribute for one in project(held)] == [
            "authentication",
            "encryption_in_transit",
        ]


class TestWhatAProjectionWillNotReach:
    """The two ways a legal row has no attribute to land in."""

    def test_a_predicate_whose_field_belongs_to_another_element_type(self):
        """``authentication-mechanism`` takes a component; only a flow has the field.

        Without this the projection named an attribute the element does not
        declare, and the comparison beside it read the absent field as
        ``unknown``.
        """
        held = AssertionCatalog(
            subjects=subjects(("process:order-service", "component", "order service")),
            entries=[
                Assertion(
                    subject="process:order-service",
                    predicate="authentication-mechanism",
                    value="a service account",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("Shoppers sign in"),
                )
            ],
        )
        assert project(held) == ()

    def test_a_store_predicate_on_a_store_does_reach_its_field(self):
        """The positive check: the same predicate family, on the type that has it."""
        held = AssertionCatalog(
            subjects=subjects(("store:receipts", "component", "receipts")),
            entries=[
                Assertion(
                    subject="store:receipts",
                    predicate="storage-encryption",
                    value="a customer-managed key",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("Shoppers sign in"),
                )
            ],
        )
        (projected,) = project(held)
        assert projected.attribute == "encryption_at_rest"

    def test_a_subject_the_catalog_does_not_type_reaches_nothing(self):
        """Graph-bound is the subject table's answer, not a prefix's."""
        held = AssertionCatalog(
            subjects=[],
            entries=[
                Assertion(
                    subject=FLOW,
                    predicate="transport-encryption",
                    value="TLS",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("Shoppers sign in"),
                )
            ],
        )
        assert project(held) == ()


PROJECTIONS: dict[str, str] = {
    "stated": "one unscoped value is the value it holds",
    "absent": "a stated absence is the word the graph reads as absent",
    "unknown": "only unknown rows, none of them a hedge, leave it unsettled",
    "hedged": "only unknown rows, and a speaker voiced the doubt",
    "scoped": "a string cannot carry the qualifier the source attached",
    "several-values": "picking between two values would drop one",
    "several-predicates": "two predicates' facts on one field cannot both hold",
    "cross-conflict": "a row of a stated predicate pair disputes the row here",
    "compatible": "several values that all hold, which one string cannot carry",
    "unsupported": "a row found unsupported, or left unresolved, states nothing",
}


def test_every_assessment_says_whether_it_projects():
    """``PROJECTS_UNDER`` answers ``Assessment``, with nothing left over."""
    assert set(PROJECTS_UNDER) == set(get_args(Assessment))


def test_every_basis_has_a_merge_rank():
    """``BASIS_RANK`` answers ``Basis``, with nothing left over."""
    assert set(BASIS_RANK) == set(get_args(Basis))


def test_every_projection_reason_is_explained():
    """The table answers ``ProjectionReason``, with nothing left over.

    A reason added to the enum fails here until somebody says what it means,
    which is the same guard ``REFUSALS`` puts on the gate's codes.
    """
    assert set(PROJECTIONS) == set(get_args(ProjectionReason))


class TestWhatTheFirstLiveRunFound:
    """Two defects a $0.002 pre-flight found that no fixture had.

    Both are about the second spelling of one thing: a model writing a name
    where code wanted an identifier, and code writing an identifier where a
    field holds prose.
    """

    def model(self):
        return TestResolvingAProposal().model()

    def resolve(self, *rows):
        record = AssertionRecord.of(
            CatalogProposal(assertions=list(rows)), self.model(), SOURCES
        )
        return record.catalog, record.issues

    def test_a_reference_written_as_a_name_resolves(self):
        """The live run wrote ``core services`` where the zone is ``boundary:...``.

        An **Element ID** is the slug of the element's name, so comparing the
        slugs asks the question the ID derivation already answers.
        """
        held, issues = self.resolve(
            AssertionProposal(
                subject_type="component",
                subject="storefront API",
                predicate="network-membership",
                value="app",
                basis="stated",
                quotes=[
                    QuoteProposal(source_label=SOURCE_LABEL, quote="Shoppers sign in")
                ],
            )
        )

        assert issues == []
        assert held.entries[0].subject == "process:storefront-api"
        assert held.entries[0].value == "boundary:app"

    def test_an_ambiguous_name_resolves_to_nothing(self):
        """Guessing which element a word meant is the thing this must not do."""
        labels = {"a:one": "shopper", "b:two": "Shopper"}
        assert _element_id_by_name("shopper", labels, {"a", "b"}) == ""
        assert _element_id_by_name("!!!", {"a:one": "shopper"}, {"a"}) == ""

    def test_a_name_is_ambiguous_only_among_the_types_asked_for(self):
        """A zone named after the entity inside it is ordinary (#961).

        Asked for the *zone* ``card processor``, the entity of that name is
        not a candidate, so the one boundary resolves. Asked across both
        types, the same word is ambiguous and resolves to nothing.
        """
        labels = {
            "entity:card-processor": "card processor",
            "boundary:card-processor": "card processor",
        }
        assert _element_id_by_name("card processor", labels, {"boundary"}) == (
            "boundary:card-processor"
        )
        assert (
            _element_id_by_name("card processor", labels, {"entity", "boundary"}) == ""
        )

    def test_a_credential_reference_projects_its_label(self):
        """``authentication`` holds prose, so an ID there is a value nobody writes."""
        held, _ = self.resolve(
            AssertionProposal(
                subject_type="interaction",
                subject=FLOW,
                predicate="credential-presented",
                value="session cookie",
                basis="stated",
                quotes=[QuoteProposal(source_label=SOURCE_LABEL, quote="a session")],
            )
        )

        (projected,) = project(held)
        assert (projected.attribute, projected.value) == (
            "authentication",
            "session cookie",
        )

    def test_a_zone_reference_projects_its_identifier(self):
        """``trust_zone`` holds an Element ID by the validity gate's own rule."""
        held, _ = self.resolve(
            AssertionProposal(
                subject_type="component",
                subject="process:storefront-api",
                predicate="network-membership",
                value="boundary:app",
                basis="stated",
                quotes=[
                    QuoteProposal(source_label=SOURCE_LABEL, quote="Shoppers sign in")
                ],
            )
        )

        (projected,) = project(held)
        assert (projected.attribute, projected.value) == ("trust_zone", "boundary:app")


class TestTheOneReaderOfAReferentType:
    """``referent_type`` answers for every predicate, not only a referring one.

    Three sites read "which subject type does this reference point at": this
    function, ``prompts._value_form`` and ``evals.harness.replay``. The last
    two call this one. The spelling ``next(iter(predicate.refers_to))`` has no
    answer for the 12 predicates that refer to nothing.
    """

    def test_a_referring_predicate_names_its_one_type(self):
        assert referent_type(REGISTRY["credential-presented"]) == "credential"
        assert referent_type(REGISTRY["network-membership"]) == "zone"

    def test_a_predicate_that_refers_to_nothing_answers_none(self):
        """The shape that ``next(iter(...))`` has no answer for."""
        assert referent_type(REGISTRY["mfa-requirement"]) is None
        assert referent_type(REGISTRY["credential-custody"]) is None

    def test_every_registered_predicate_has_an_answer(self):
        """No predicate makes this raise."""
        for name, predicate in REGISTRY.items():
            found = referent_type(predicate)
            assert (found is not None) == bool(predicate.refers_to), name

    def test_a_term_predicate_with_a_bad_term_draws_illegal_value(self):
        """Why the None matters: this row reaches the replay's referent branch.

        ``illegal-value`` is not a reference predicate's code alone, so a
        reader keyed on it has to answer for a predicate that refers to
        nothing.
        """
        row = Assertion(
            subject=FLOW,
            predicate="mfa-requirement",
            value="sometimes",
            basis="inferred",
            origin="assertion-pass",
            explanation="x",
        )
        assert codes(gated(catalog([row]))) == ["illegal-value"]
        assert referent_type(REGISTRY[row.predicate]) is None


#: The control the contradiction fixture's flow states unless a test says other.
SESSION_COOKIE = ElementControl(state="stated", detail="session cookie")


class TestAGraphAttributeAndItsRowsStatingOpposites:
    """The audit's own defect: an explicit absence standing in the graph as a control.

    ``contradictions`` is the one reader, and what it must *not* do matters as
    much as what it must: two wordings of one mechanism are one answer spelled
    twice, and reporting those would put a finding on every run.
    """

    def model(self, authentication: ElementControl = SESSION_COOKIE):
        return SystemModel.model_validate(
            {
                "external_entities": [
                    {
                        "id": "entity:shopper",
                        "name": "shopper",
                        "kind": "human",
                        "trust_zone": "boundary:internet",
                    }
                ],
                "processes": [
                    {
                        "id": "process:storefront-api",
                        "name": "storefront API",
                        "technology": "web",
                        "trust_zone": "boundary:app",
                        "exposure": "internet-facing",
                        "interface_kind": "web",
                    }
                ],
                "trust_boundaries": [
                    {"id": "boundary:internet", "name": "internet", "kind": "network"},
                    {"id": "boundary:app", "name": "app", "kind": "network"},
                ],
                "data_flows": [
                    {
                        "id": FLOW,
                        "name": "place order",
                        "source": "entity:shopper",
                        "destination": "process:storefront-api",
                        "protocol": "https",
                        "authentication": authentication,
                        "data_description": "an order",
                        "encryption_in_transit": {"state": "stated", "detail": "TLS"},
                    }
                ],
            }
        )

    def test_a_stated_absence_under_a_graph_control_is_reported(self):
        """A stated absence under a graph control shows in the report (#926)."""
        held = catalog([stated(value=ABSENT)])
        found = contradictions(held, self.model())
        assert [(entry.attribute, entry.carried) for entry in found] == [
            ("authentication", "session cookie")
        ]

    def test_a_graph_absence_under_a_stated_row_is_reported_too(self):
        """The mirror, because either side can be the wrong one."""
        found = contradictions(
            catalog([stated()]),
            self.model(authentication=ElementControl(state="absent")),
        )
        assert len(found) == 1 and found[0].values == ("email and password",)

    def test_two_wordings_of_one_mechanism_are_not_a_contradiction(self):
        """Otherwise every run reports one, and the finding means nothing."""
        assert contradictions(catalog([stated()]), self.model()) == ()

    def test_silence_on_either_side_is_not_an_opposite(self):
        """A graph attribute nobody stated is the projection doing its job."""
        assert (
            contradictions(
                catalog([stated()]), self.model(ElementControl(state="unknown"))
            )
            == ()
        )

    def test_an_issue_names_both_values_so_a_reader_can_see_the_pair(self):
        """Which of the two is wrong is not decidable here.

        The projected half is spelled ``"none"`` rather than ``absent``: a
        projection writes the word the **System Model** uses, which is what
        :func:`~katra.analysis.control_state` reads as an absence.
        The two spellings of one fact are why this is asserted rather than
        assumed.
        """
        issues = contradiction_issues(catalog([stated(value=ABSENT)]), self.model())
        assert codes(issues) == ["graph-contradiction"]
        assert "'session cookie'" in issues[0].message
        assert f"'{ABSENT_WORD}'" in issues[0].message

    def test_the_row_stays_settled_because_it_is_not_a_refused_row(self):
        """A contradiction makes a fact visible; it never drops one.

        The row stays in the catalog and in :func:`settled`; the evidence
        catalog offers it as an open question (``tests/test_evidence_states.py``).
        """
        held = catalog([stated(value=ABSENT)])
        assert len(settled(held)) == 1
        assert all(
            issue.row is None for issue in contradiction_issues(held, self.model())
        )


class TestTheProjectionBecomesTheGraphsValue:
    """ADR 0034's migration, applied where the catalog answers and nowhere else.

    What it must *not* do carries the weight. A projection with nothing to add —
    rows all unknown, values that all hold — leaves
    what extraction wrote. One whose rows say the attribute is *not settled* —
    a conflict, a scope, a row set aside — writes a qualified ``unknown``
    rather than leave a definite value authoritative over them (#926).
    """

    def catalog_of(
        self, value, *, basis="stated", predicate="authentication-mechanism"
    ):
        return catalog(
            [
                Assertion(
                    subject=FLOW,
                    predicate=predicate,
                    value=value,
                    basis=basis,
                    origin="assertion-pass",
                    explanation="" if basis == "stated" else "no login step is named",
                    support=span_for("sign in with email and password")
                    if basis == "stated"
                    else [],
                )
            ]
        )

    def model(self):
        return SystemModel.model_validate(
            {
                "external_entities": [
                    {
                        "id": "entity:shopper",
                        "name": "shopper",
                        "kind": "human",
                        "trust_zone": "boundary:internet",
                    }
                ],
                "processes": [
                    {
                        "id": "process:storefront-api",
                        "name": "storefront API",
                        "technology": "web",
                        "trust_zone": "boundary:app",
                        "exposure": "internet-facing",
                        "interface_kind": "web",
                    }
                ],
                "trust_boundaries": [
                    {"id": "boundary:internet", "name": "internet", "kind": "network"},
                    {"id": "boundary:app", "name": "app", "kind": "network"},
                ],
                "data_flows": [
                    {
                        "id": FLOW,
                        "name": "place order",
                        "source": "entity:shopper",
                        "destination": "process:storefront-api",
                        "protocol": "https",
                        "authentication": {
                            "state": "stated",
                            "detail": "session cookie",
                        },
                        "data_description": "an order",
                        "encryption_in_transit": {"state": "stated", "detail": "TLS"},
                    }
                ],
            }
        )

    def _flow(self, model):
        return model.data_flows[0]

    def test_a_stated_absence_replaces_a_vague_graph_value(self):
        """The 7 corrections: the graph hid an absence the sources stated."""
        updated, applied = applied_projection(self.model(), self.catalog_of(ABSENT))

        assert control_text(self._flow(updated).authentication) == ABSENT_WORD
        assert [entry.reason for entry in applied] == ["absent"]

    @pytest.mark.parametrize(
        ("value", "state", "detail"),
        [
            (
                "none; accepted by network position",
                "absent",
                "accepted by network position",
            ),
            ("None", "absent", ""),
            ("Unknown", "unknown", ""),
            ("unknown; not sure", "unknown", "not sure"),
        ],
    )
    def test_a_row_value_reaches_a_control_by_the_first_word_rule(
        self, value, state, detail
    ):
        """The projection reads a row's text through ``control_from_text``, as
        an answer and an archived field are read, so a sentinel with a reason
        or in capitals is never a stated mechanism."""
        assert graph_value("authentication", value) == ElementControl(
            state=state, detail=detail
        )
        updated, _ = applied_projection(self.model(), self.catalog_of(value))

        assert held_state(self._flow(updated).authentication) != "stated"
        assert graph_value("exposure", value) == value

    def test_a_compatible_projection_leaves_the_attribute_alone(self):
        """Two predicates on one attribute that both hold: one string cannot
        carry both, and the graph's own value contradicts neither."""
        held = catalog(
            [
                stated(),
                Assertion(
                    subject=FLOW,
                    predicate="credential-presented",
                    value="credential:api-key",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("sign in with email and password"),
                ),
            ],
            rows=(
                (FLOW, "interaction", "place order"),
                ("credential:api-key", "credential", "api key"),
            ),
        )
        updated, applied = applied_projection(self.model(), held)

        assert control_text(self._flow(updated).authentication) == "session cookie"
        assert applied == ()

    def test_an_empty_catalog_returns_the_model_unchanged(self):
        updated, applied = applied_projection(self.model(), AssertionCatalog())

        assert updated == self.model() and applied == ()

    def test_an_inferred_projection_records_an_assumption(self):
        """A value this service inferred into a graph attribute needs its record."""
        updated, _ = applied_projection(
            self.model(), self.catalog_of(ABSENT, basis="inferred")
        )

        assert [(a.element_id, a.attribute) for a in updated.assumptions] == [
            (FLOW, "authentication")
        ]

    def test_a_stated_projection_records_no_assumption(self):
        """The sources said it, so this service inferred nothing."""
        updated, _ = applied_projection(self.model(), self.catalog_of(ABSENT))

        assert updated.assumptions == []

    def test_a_projection_the_gate_refuses_leaves_only_its_own_attribute(self):
        """Fail closed on the one projection: a zone reference that names no
        boundary would dangle, so the zone keeps what extraction wrote. The
        accepted answer beside it applies."""
        held = catalog(
            [
                Assertion(
                    subject="process:storefront-api",
                    predicate="network-membership",
                    value="boundary:nowhere",
                    basis="stated",
                    origin="assertion-pass",
                    support=span_for("sign in with email and password"),
                ),
                Assertion(
                    subject=FLOW,
                    predicate="authentication-mechanism",
                    value=ABSENT,
                    basis="stated",
                    origin="answer",
                    support=[support_span(ABSENT, ANSWERS_LABEL, f"- login: {ABSENT}")],
                ),
            ],
            rows=(
                (FLOW, "interaction", "place order"),
                ("process:storefront-api", "component", "storefront API"),
            ),
        )
        updated, applied = applied_projection(self.model(), held)

        assert updated.processes[0].trust_zone == "boundary:app"
        assert control_text(self._flow(updated).authentication) == ABSENT_WORD
        assert [(entry.element_id, entry.attribute) for entry in applied] == [
            (FLOW, "authentication")
        ]
        assert validate(updated) == []


def test_every_projection_reason_has_an_effect():
    """``PROJECTION_EFFECT`` answers ``ProjectionReason``, with nothing left over."""
    assert set(PROJECTION_EFFECT) == set(get_args(ProjectionReason))


def test_every_qualifying_reason_says_what_happened():
    """A reason that qualifies, with no words for the qualification, would
    raise at the first projection that reached it."""
    assert set(_QUALIFIED_BECAUSE) == {
        reason for reason, effect in PROJECTION_EFFECT.items() if effect == "qualify"
    }


def test_every_projected_field_says_how_a_qualified_unknown_is_spelled():
    """A field a predicate projects into, with no spelling, would raise at the
    first conflict on it rather than here."""
    assert set(QUALIFIED_SPELLING) == set(projection_fields().values())


class TestTheImplementationAudit:
    """The seven defects #926's implementation audit reproduced, one class each.

    Each test is the audit's own reproduction, kept as the regression test: a
    row the gate refused still reached the graph, a row the projection could not
    fit left a definite value standing over it, a legal row reached no reader,
    and a bound was crossed in silence.
    """

    model = TestTheProjectionBecomesTheGraphsValue.model

    def _flow(self, model):
        return model.data_flows[0]

    def _cites(self, model, held, row):
        return assertion_id(row) in evidence_catalog(model, held)

    # --- 2: a projection that does not settle leaves no definite value ---

    @pytest.mark.parametrize(
        ("entries", "reason"),
        [
            ([stated(), stated(value=ABSENT)], "several-values"),
            ([stated(scope=[Qualifier(kind="principal", value="admins")])], "scoped"),
            ([stated(assessment="unsupported", assessor="human:test")], "unsupported"),
        ],
        ids=["conflict", "scoped", "unsupported"],
    )
    def test_an_unsettled_projection_writes_a_qualified_unknown(self, entries, reason):
        updated, applied = applied_projection(self.model(), catalog(entries))

        (projection,) = applied
        assert projection.reason == reason
        written = control_text(self._flow(updated).authentication)
        assert written.startswith(f"{UNKNOWN}; ")
        assert unknown_evidence_ref(FLOW, "authentication") in evidence_catalog(
            updated, catalog(entries)
        )

    def test_a_qualified_unknown_names_what_the_rows_state(self):
        scoped = stated(scope=[Qualifier(kind="principal", value="admins")])
        updated, _ = applied_projection(self.model(), catalog([scoped]))

        assert "email and password (principal admins)" in (
            control_text(self._flow(updated).authentication)
        )

    def test_a_scoped_row_is_cited_as_itself(self):
        """The attribute cannot carry it, so the table does."""
        scoped = stated(scope=[Qualifier(kind="principal", value="admins")])
        held = catalog([scoped])
        updated, _ = applied_projection(self.model(), held)

        assert self._cites(updated, held, scoped)

    def test_a_bare_field_qualifies_to_the_sentinel_alone(self):
        """``trust_zone`` holds an Element ID, so nothing may follow the word."""
        rows = (("process:storefront-api", "component", "storefront API"),)
        held = catalog(
            [
                stated(
                    subject="process:storefront-api",
                    predicate="network-membership",
                    value=zone,
                )
                for zone in ("boundary:app", "boundary:internet")
            ],
            rows=(
                *rows,
                ("boundary:app", "zone", "app"),
                ("boundary:internet", "zone", "internet"),
            ),
        )
        updated, applied = applied_projection(self.model(), held)

        assert [p.reason for p in applied] == ["several-values"]
        assert updated.processes[0].trust_zone == UNKNOWN

    # --- A hedge is not silence (#926 review of this branch) ---

    def hedge(self, **overrides):
        return stated(
            **{
                "value": UNKNOWN,
                "reason": "hedged",
                "support": span_for("we have not rolled out MFA"),
                **overrides,
            }
        )

    def test_a_hedge_qualifies_a_definite_value(self):
        """The sources said they are unsure; extraction's value does not stand."""
        held = catalog([self.hedge()])
        updated, applied = applied_projection(self.model(), held)

        assert [p.reason for p in applied] == ["hedged"]
        written = control_text(self._flow(updated).authentication)
        assert written.startswith(f"{UNKNOWN}; the sources voice uncertainty")
        assert '"we have not rolled out MFA"' in written
        assert unknown_evidence_ref(FLOW, "authentication") in evidence_catalog(
            updated, held
        )

    def test_a_hedge_without_words_still_qualifies(self):
        updated, _ = applied_projection(self.model(), catalog([self.hedge(support=[])]))

        assert control_text(self._flow(updated).authentication) == (
            f"{UNKNOWN}; the sources voice uncertainty about this"
        )

    @pytest.mark.parametrize("reason", ["silent", "unmeasured", "truncated"])
    def test_silence_leaves_the_attribute(self, reason):
        """The pass not finding an answer is not the sources giving none."""
        held = catalog([self.hedge(reason=reason, support=[])])
        updated, applied = applied_projection(self.model(), held)

        assert [p.reason for p in project(held)] == ["unknown"]
        assert applied == ()
        assert control_text(self._flow(updated).authentication) == "session cookie"

    def test_one_hedge_among_silent_rows_is_a_hedge(self):
        held = catalog(
            [
                self.hedge(),
                self.hedge(
                    reason="silent",
                    support=[],
                    scope=[Qualifier(kind="principal", value="admins")],
                ),
            ]
        )
        assert [p.reason for p in project(held)] == ["hedged"]

    def test_a_stated_value_outranks_a_hedge(self):
        """A value beside a doubt is the ordinary stated projection."""
        held = catalog([stated(), self.hedge()])
        assert [p.reason for p in project(held)] == ["stated"]

    @pytest.mark.parametrize("basis", sorted(get_args(Basis)))
    @pytest.mark.parametrize("assessment", sorted(get_args(Assessment)))
    def test_the_projection_and_settled_agree_on_which_rows_count(
        self, basis, assessment
    ):
        """One eligibility rule, asked by both, over every basis and assessment."""
        row = stated(
            basis=basis,
            assessment=assessment,
            assessor="" if assessment == "unchecked" else "human:test",
            support=stated().support,
            explanation="" if basis == "stated" else "because",
        )
        (projection,) = project(catalog([row]))

        assert (
            (projection.reason == "stated")
            == admissible(row)
            == bool(settled(catalog([row])))
        )

    def test_a_rejected_row_does_not_dispute_the_row_that_stands(self):
        """A row that supports nothing cannot keep another from settling."""
        absent = stated(value=ABSENT)
        rejected = stated(assessment="unsupported", assessor="human:test")
        assert not settled(catalog([absent, stated()]))

        held = catalog([absent, rejected])

        assert conflicts(held) == ()
        assert settled(held) == (absent,)

    # --- 3: a refusal quarantines the row before any reader sees it ---

    def test_a_stale_row_is_not_projected_or_cited(self):
        moved = {label: text + " changed" for label, text in SOURCES.items()}
        record = AssertionRecord.over(
            catalog([stated()]), self.model(), moved, proposed=1, sections=()
        )

        assert codes(record.issues) == ["stale-digest"]
        assert record.catalog.entries == []
        assert record.refused_rows() == 1
        assert applied_projection(self.model(), record.catalog)[1] == ()

    def test_a_dropped_premise_strands_the_inference_on_it(self):
        """Quarantine runs to a fixed point: a row resting on a refused one goes."""
        premise = stated(support=[])
        inference = stated(
            value="company SSO",
            basis="inferred",
            support=[],
            explanation="rests on the first",
            premises=[assertion_id(premise)],
        )
        record = AssertionRecord.over(
            catalog([premise, inference]),
            self.model(),
            SOURCES,
            proposed=2,
            sections=(),
        )

        assert record.catalog.entries == []
        assert set(codes(record.issues)) == {
            "unsupported-assertion",
            "dangling-premise",
        }

    @pytest.mark.parametrize("code", sorted(CATALOG_REFUSALS))
    def test_a_refused_catalog_keeps_nothing(self, code):
        _, held, _ = REFUSALS[code]
        refusals = catalog_issues(
            held, model=gate_model(), sources=SOURCES, sections=()
        )
        kept, _ = quarantine(held, refusals)
        assert kept.entries == []

    def test_a_refused_subject_counts_every_row_it_takes(self):
        """One ``dangling-binding`` names a subject, and both rows about it go."""
        ghost = "flow:entity:shopper>process:storefront-api>ghost"
        held = catalog(
            [stated(subject=ghost), stated(subject=ghost, value="company SSO")],
            rows=((ghost, "interaction", "ghost"),),
        )
        record = AssertionRecord.over(
            held, self.model(), SOURCES, proposed=2, sections=()
        )

        assert record.catalog.entries == []
        assert record.refused_rows() == 2
        assert [row.identity for row in record.quarantined] == [
            assertion_id(entry) for entry in held.entries
        ]
        assert {tuple(row.codes) for row in record.quarantined} == {
            ("dangling-binding",)
        }
        assert [row.identity for row in record.refusals()] == [
            assertion_id(entry) for entry in held.entries
        ]

    def test_a_graph_contradiction_quarantines_nothing(self):
        record = AssertionRecord.over(
            catalog([stated(value=ABSENT)]),
            self.model(),
            SOURCES,
            proposed=1,
            sections=(),
        )

        assert codes(record.issues) == ["graph-contradiction"]
        assert len(record.catalog.entries) == 1
        assert record.refused_rows() == 0

    # --- 4: a legal row reaches a reader whether or not its field exists ---

    def test_a_mechanism_on_a_component_is_cited_as_itself(self):
        row = stated(subject="process:storefront-api")
        held = catalog(
            [row], rows=(("process:storefront-api", "component", "storefront API"),)
        )

        assert (
            catalog_issues(held, model=self.model(), sources=SOURCES, sections=()) == []
        )
        assert projected_attribute(row.predicate, row.subject) == ""
        assert project(held) == ()
        assert self._cites(self.model(), held, row)

    def test_a_projected_row_the_graph_holds_is_not_cited_twice(self):
        held = catalog([stated()])
        updated, _ = applied_projection(self.model(), held)

        assert control_text(self._flow(updated).authentication) == "email and password"
        assert offered(held, updated) == ()

    def test_a_projected_row_the_graph_does_not_hold_is_cited(self):
        """A projection the gate refuses leaves its rows with no other reader."""
        held = catalog([stated()])

        assert offered(held, self.model()) == (stated(),)

    def test_compatible_rows_are_cited_as_themselves(self):
        mechanism = stated()
        credential = stated(
            predicate="credential-presented", value="credential:session-cookie"
        )
        held = catalog(
            [mechanism, credential],
            rows=(
                (FLOW, "interaction", "place order"),
                ("credential:session-cookie", "credential", "session cookie"),
            ),
        )
        updated, _ = applied_projection(self.model(), held)

        assert control_text(self._flow(updated).authentication) == "session cookie"
        assert offered(held, updated) == (mechanism, credential)

    # --- 6: a merge that crosses the span bound says so ---

    def test_a_merge_past_the_span_bound_is_recorded(self):
        passages = [
            f"Segment {index} says password authentication applies."
            for index in range(MAX_SPANS + 1)
        ]
        rows = [
            AssertionProposal(
                subject_type="interaction",
                subject=FLOW,
                predicate="authentication-mechanism",
                value="password",
                basis="stated",
                quotes=[QuoteProposal(source_label="test", quote=passage)],
            )
            for passage in passages
        ]
        record = AssertionRecord.of(
            CatalogProposal(assertions=rows), self.model(), {"test": " ".join(passages)}
        )

        (entry,) = record.catalog.entries
        assert len(entry.support) == MAX_SPANS
        assert codes(record.issues) == ["support-truncated"]
        assert record.refused_rows() == 0


@pytest.mark.parametrize("reason", ["unmeasured", "truncated"])
def test_a_proposal_may_not_claim_a_reason_only_code_writes(reason):
    """``unmeasured`` and ``truncated`` describe the work, not the source."""
    row = {
        "subject_type": "component",
        "subject": "process:web-app",
        "predicate": "data-classification",
        "value": "unknown",
        "reason": reason,
        "basis": "stated",
    }
    with pytest.raises(ValidationError):
        AssertionProposal.model_validate(row)
    assert (
        AssertionProposal.model_validate({**row, "reason": "silent"}).reason == "silent"
    )


class TestCodeReadsTheSubjectType:
    """The subject type comes from the subject where code can tell (#2357)."""

    def resolve(self, row):
        return TestResolvingAProposal().resolve(row)

    def row(self, **overrides):
        return TestResolvingAProposal().row(**overrides)

    def test_a_flow_written_as_a_component_binds_as_an_interaction(self):
        held, issues = self.resolve(self.row(subject_type="component"))

        assert issues == []
        assert held.entries[0].subject == FLOW

    def test_a_name_off_the_graph_takes_the_one_type_the_predicate_accepts(self):
        held, issues = self.resolve(
            self.row(
                subject_type="component",
                subject="support engineers",
                predicate="authorization-grant",
                value="read every order",
                scope=[
                    Qualifier(kind="resource", value="the orders"),
                    Qualifier(kind="operation", value="read"),
                ],
            )
        )

        assert issues == []
        assert [subject.type for subject in held.subjects] == ["principal"]

    def test_a_dangling_subject_of_an_accepted_type_stays_dangling(self):
        """Code never turns a misnamed component into an invented principal."""
        _, issues = self.resolve(
            self.row(subject_type="interaction", subject="flow:no-such-flow")
        )

        assert [issue.code for issue in issues] == ["dangling-subject"]


def test_a_row_quote_under_the_wrong_label_takes_the_source_that_holds_it():
    """The label is a fact code can find (#2367)."""
    proposing = TestResolvingAProposal()
    row = proposing.row(
        quotes=[
            QuoteProposal(
                source_label="A call nobody held",
                quote="sign in with email and password",
            )
        ]
    )

    held, issues = proposing.resolve(row)

    assert issues == []
    [entry] = held.entries
    assert {span.source_label for span in entry.support} == {SOURCE_LABEL}


def test_a_row_quote_two_sources_hold_finds_no_span_under_a_wrong_label():
    """Where several sources hold the quote, code cannot say which one."""
    proposing = TestResolvingAProposal()
    row = proposing.row(
        quotes=[
            QuoteProposal(
                source_label="A call nobody held",
                quote="sign in with email and password",
            )
        ]
    )
    sources = {**SOURCES, "Second copy": SOURCE}

    record = AssertionRecord.of(
        CatalogProposal(assertions=[row]), proposing.model(), sources
    )

    assert record.catalog.entries == []


def test_the_search_for_the_source_that_holds_a_quote_folds_the_quote_once(
    monkeypatch,
):
    """A row quote under the wrong label is searched for in every source. The
    quote is folded a fixed number of times, whatever the count of sources,
    so the work grows with the quotes times the source bytes only. A proposal
    holds at most ``MAX_ASSERTIONS`` rows of ``MAX_SPANS`` quotes."""
    quote = QuoteProposal(source_label="A call nobody held", quote="absent words")

    def folds(sources):
        prepared = assertions._prepare(
            {f"source {at}": "sign in with email" for at in range(sources)}
        )
        counted = Mock(wraps=normalize)
        with monkeypatch.context() as patched:
            patched.setattr(grounding, "normalize", counted)
            assert assertions._spans(quote, prepared) == ()
        return counted.call_count

    assert folds(MAX_SOURCES_CEILING) == folds(1)


@pytest.mark.parametrize("attribute", ["authentication", "data_classification"])
def test_a_qualified_unknown_fills_its_own_bound(attribute):
    """A control's reason is its ``detail``, so the bound cuts the reason, and a
    text field's bound cuts the sentinel and the reason together."""
    projection = Projection(
        element_id=FLOW,
        attribute=attribute,
        value=UNKNOWN,
        reason="unsupported",
        rows=(),
    )
    written = qualified(projection, [], {}, because="x" * 300)

    text = written.detail if isinstance(written, ElementControl) else written
    assert len(text) == CONTROL_VALUE_MAX_CHARS
    assert text.endswith("…")
    assert isinstance(written, ElementControl) == (attribute == "authentication")


def test_a_held_span_that_names_no_section_of_the_plan_is_refused():
    """A checkpoint whose span names a narrowed section around a quote that
    the Source holds twice: the plan holds no such section, so the gate
    refuses the span."""
    text = "Ana: Tokens expire.\nBen: Tokens expire.\n"
    start = text.index("Ben: ")
    span = support_span("Tokens expire", "Call", text)
    assert span is not None
    narrowed = span.model_copy(
        update={
            "start": start + 5,
            "end": start + 18,
            "section": SpanSection(start=start, end=len(text)),
        }
    )
    held = catalog(
        [
            Assertion(
                subject=FLOW,
                predicate="authentication-mechanism",
                value="tokens",
                basis="stated",
                origin="assertion-pass",
                support=[narrowed],
            )
        ]
    )

    refused = catalog_issues(
        held,
        model=shop_model(),
        sources={"Call": text},
        sections=[PlanSection("Call", "transcript", 0, len(text))],
    )
    kept = catalog_issues(
        held,
        model=shop_model(),
        sources={"Call": text},
        sections=[PlanSection("Call", "transcript", start, len(text))],
    )

    assert "unverifiable-span" in {issue.code for issue, _ in refused}
    assert kept == []


def test_a_set_section_field_and_a_set_count_dump_and_read_back():
    """The fields that a job in sections sets are in the dump, and read back
    to the same values; unset, they are left out."""
    span = SupportSpan(
        source_label="Call",
        digest="0" * 64,
        start=12,
        end=20,
        quote="sign in",
        section=SpanSection(start=10, end=40),
    )
    issue = CatalogIssue(
        code="catalog-cut", message="cut", rows=3, cut=["assertion:a", "assertion:b"]
    )

    assert span.model_dump(mode="json") == {
        "source_label": "Call",
        "digest": "0" * 64,
        "start": 12,
        "end": 20,
        "quote": "sign in",
        "section": {"start": 10, "end": 40},
    }
    assert issue.model_dump(mode="json") == {
        "code": "catalog-cut",
        "message": "cut",
        "subject": None,
        "assertion": None,
        "row": None,
        "rows": 3,
        "cut": ["assertion:a", "assertion:b"],
    }
    assert SupportSpan.model_validate_json(span.model_dump_json()) == span
    assert CatalogIssue.model_validate_json(issue.model_dump_json()) == issue
    assert "section" not in span.model_copy(update={"section": None}).model_dump()
    assert {"rows", "cut"}.isdisjoint(
        CatalogIssue(code="catalog-cut", message="m").model_dump()
    )


class TestSameNamedSubjects:
    """Two things the sources name alike share one subject ID (the owner's
    decision of 2026-09-24 keeps identity as type and name). These hold what
    that identity still keeps apart, and record where it stops."""

    ADMINS = Subject(id="principal:admin-accounts", type="principal", label="admins")

    def mfa(self, value: str, environment: str = "") -> Assertion:
        scope = (
            [Qualifier(kind="environment", value=environment)] if environment else []
        )
        return Assertion(
            subject=self.ADMINS.id,
            predicate="mfa-requirement",
            value=value,
            scope=scope,
            basis="inferred",
            origin="assertion-pass",
            explanation="fixture",
        )

    def catalog(self, *rows: Assertion) -> AssertionCatalog:
        return AssertionCatalog(subjects=[self.ADMINS], entries=list(rows))

    def test_a_scope_keeps_two_environments_apart(self) -> None:
        staging, production = (
            self.mfa(ABSENT, "staging"),
            self.mfa("required", "production"),
        )
        held = self.catalog(staging, production)

        assert assertion_id(staging) != assertion_id(production)
        assert conflicts(held) == ()
        assert settled(held) == (staging, production)

    def test_unscoped_rows_that_disagree_are_a_question_a_lane_sees(self) -> None:
        """Merged under one ID, the two facts disagree, and the disagreement
        reaches the lanes rather than either value."""
        absent, required = self.mfa(ABSENT), self.mfa("required")
        held = self.catalog(absent, required)
        evidence = evidence_catalog(shop_model(), held)

        assert settled(held) == ()
        for side in (absent, required):
            assert evidence[assertion_id(side)].kind == "unknown-assertion"

    def test_unscoped_rows_about_two_facts_share_one_subject(self) -> None:
        """The recorded limit: nothing in the rows tells the two apart, so
        both facts attach to one subject and no reader can see that they
        described two. The extraction prompt names such things apart instead."""
        grant = Assertion(
            subject=self.ADMINS.id,
            predicate="authorization-grant",
            value="change prices",
            scope=[
                Qualifier(kind="resource", value="price list"),
                Qualifier(kind="operation", value="write"),
            ],
            basis="inferred",
            origin="assertion-pass",
            explanation="fixture",
        )
        held = self.catalog(self.mfa(ABSENT), grant)

        assert {entry.subject for entry in settled(held)} == {self.ADMINS.id}


class TestWhichRowsARecordLoses:
    """``AssertionRecord.refusals`` gives one entry for each lost row."""

    def test_a_row_with_two_issues_is_one_entry_with_both_codes(self):
        issues = [
            CatalogIssue(code="unverifiable-span", message="", row=3),
            CatalogIssue(code="missing-scope", message="", row=3),
            CatalogIssue(code="graph-contradiction", message=""),
        ]
        record = AssertionRecord(proposed=4, catalog=AssertionCatalog(), issues=issues)

        (refused,) = record.refusals()
        assert refused.proposed_row == 3
        assert refused.codes == ("missing-scope", "unverifiable-span")

    def test_a_refused_catalog_loses_every_proposed_row(self):
        """Three proposed rows merged into two, then the gate refused the
        catalog: all three are lost, not the two it built."""
        record = AssertionRecord(
            proposed=3,
            catalog=AssertionCatalog(),
            issues=[CatalogIssue(code="too-many-subjects", message="")],
            quarantined=[
                Quarantined(identity=identity, codes=["too-many-subjects"])
                for identity in ("assertion:a", "assertion:b")
            ],
        )

        refused = record.refusals()
        assert [row.proposed_row for row in refused] == [0, 1, 2]
        assert {row.codes for row in refused} == {("too-many-subjects",)}
