"""Each package declares how it reads each predicate with no graph field.

A fact of such a predicate reaches a lane only as an evidence row. Each
**Framework Package** declares a read class for each one (ADR 0182, rule 3),
and a candidate rule turns a row into a lead where ``READERS`` names one. The
parts: the gate refuses a table that does not answer for the registry; the
classes agree with the code of each package; the derived readers come from the
classes; a rule that ``READERS`` names fires on its predicate; and the edges of
each rule, where a lead that fires on the wrong row means nothing.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from types import MappingProxyType

import pytest

import katra.scopes
from evals.harness.paths import REPO_ROOT
from katra import rego_rules
from katra.assertions import (
    ABSENT,
    MAX_ASSERTIONS,
    Assertion,
    AssertionCatalog,
    Qualifier,
    Subject,
    SupportSpan,
)
from katra.candidates import (
    MAX_FACT_CHARS,
    generate_candidates,
)
from katra.capabilities import CAPABILITIES
from katra.claims import FrameworkName
from katra.frameworks import (
    PACKAGES,
    TEXT_PACKAGES,
    FrameworkPackageError,
    ReadClass,
    readers_of_capabilities,
    readers_of_predicates,
    unprojected_predicates,
    validate_package,
)
from katra.graph_api import RecordGraph
from katra.sources import text_digest
from katra.system_model import CONTROL_VALUE_MAX_CHARS, UNKNOWN
from tests.factories import valid_model

STRIDE = PACKAGES["stride"]
STRIDE_ROOT = REPO_ROOT / "frameworks" / "stride"

#: For each predicate a rule may be named against: whether the row sits on the
#: flow itself, on a credential the flow presents or on the component the flow
#: enters, and the value that leads.
#: A package naming a rule for a predicate missing here fails with a KeyError,
#: so a new reader cannot be declared without a fixture that fires it.
LEADS: dict[str, tuple[str, str]] = {
    "mfa-requirement": ("flow", ABSENT),
    "origin-verification": ("flow", ABSENT),
    "signature-verification": ("flow", ABSENT),
    "destination-verification": ("flow", ABSENT),
    "credential-sharing": ("credential", "shared"),
    "credential-rotation": ("credential", "not-rotated"),
    "credential-expiry": ("credential", "does-not-expire"),
    "credential-revocation": ("credential", ABSENT),
    "content-validation": ("flow", ABSENT),
    "record-attribution": ("component", "intermediary"),
}

CREDENTIAL = "credential:api-key"
PRINCIPAL = "principal:customers"
SOURCE_LABEL = "Notes"
SOURCE = "Customers sign in with a shared API key."


@pytest.fixture
def model():
    return valid_model()


@pytest.fixture
def flow(model):
    return model.data_flows[0]


def fired(model, rule_id, catalog, package=STRIDE):
    return [
        candidate
        for candidate_set in generate_candidates(
            RecordGraph.of_projected(model, catalog), package.lanes, package.rules
        ).values()
        for candidate in candidate_set.candidates
        if candidate.rule_id == rule_id
    ]


def row(subject, predicate, value, **fields):
    fields.setdefault("basis", "stated")
    fields.setdefault("origin", "assertion-pass")
    if value == UNKNOWN:
        fields.setdefault("reason", "silent")
    else:
        fields.setdefault("explanation", "the sources say so")
    return Assertion(subject=subject, predicate=predicate, value=value, **fields)


def catalog_on(flow, predicate, value, *, presented=True):
    """A catalog stating ``predicate`` about ``flow``, or what it presents or enters."""
    where, _ = LEADS[predicate]
    subjects = [Subject(id=flow.id, type="interaction", label=flow.name)]
    entries = []
    if where == "flow":
        entries.append(row(flow.id, predicate, value))
    elif where == "component":
        subjects.append(Subject(id=flow.destination, type="component", label="it"))
        entries.append(row(flow.destination, predicate, value))
    else:
        subjects.append(Subject(id=CREDENTIAL, type="credential", label="API key"))
        entries.append(row(CREDENTIAL, predicate, value))
        if presented:
            entries.append(row(flow.id, "credential-presented", CREDENTIAL))
    return AssertionCatalog(subjects=subjects, entries=entries)


def on_a_principal(flow, *entries, environments=()):
    """A catalog of ``entries``, where the source of ``flow`` stands for the
    principal in ``environments``."""
    span = SupportSpan(
        source_label=SOURCE_LABEL,
        digest=text_digest(SOURCE),
        start=0,
        end=len("Customers"),
        quote="Customers",
    )
    identified = row(
        PRINCIPAL,
        "represented-by",
        flow.source,
        support=[span],
        scope=within(*environments),
    )
    return AssertionCatalog(
        subjects=[
            Subject(id=PRINCIPAL, type="principal", label="customers"),
            Subject(id=flow.source, type="component", label="Customer"),
            Subject(id=CREDENTIAL, type="credential", label="API key"),
        ],
        entries=[identified, *entries],
    )


def within(*environments):
    """A scope that names each of ``environments``."""
    return [Qualifier(kind="environment", value=value) for value in environments]


def counted(monkeypatch, module, name):
    """A list that gets one entry for each call of the function ``name`` of
    ``module``."""
    calls = []
    function = getattr(module, name)
    monkeypatch.setattr(
        module, name, lambda given: calls.append(given) or function(given)
    )
    return calls


def shown_facts(hit):
    """Each text of the facts of ``hit``, and of its open comparisons."""
    compared = hit.scope_open.comparisons if hit.scope_open else ()
    texts = [text for each in compared for text in each.facts]
    return "; ".join([*map(str, hit.facts.values()), *texts])


#: The rule of each package that gives a lead on a row of each predicate. The file
#: ``rules.rego`` of a package holds the same pair, and the tests below fire it.
READERS: dict[FrameworkName, dict[str, str]] = {
    "stride": {
        "mfa-requirement": "spoofing-second-factor-stated-absent",
        "origin-verification": "spoofing-origin-stated-unverified",
        "signature-verification": "tampering-signature-stated-unverified",
        "destination-verification": "information-disclosure-destination-stated-unverified",
        "credential-sharing": "repudiation-shared-credential",
        "record-attribution": "repudiation-record-names-intermediary",
        "content-validation": "tampering-content-stated-unvalidated",
        "credential-rotation": "spoofing-standing-credential",
        "credential-expiry": "spoofing-standing-credential",
        "credential-revocation": "spoofing-standing-credential",
    },
    "asvs": {},
}


def named_readers():
    return [
        pytest.param(PACKAGES[name], predicate, reader, id=f"{name}-{predicate}")
        for name, readers in READERS.items()
        for predicate, reader in readers.items()
    ]


# --- The gate -----------------------------------------------------------------


def test_every_package_classes_every_predicate_with_no_graph_field():
    for package in PACKAGES.values():
        assert set(package.predicate_classes) == unprojected_predicates()


def with_classes(**changes):
    """STRIDE with entries of its class table set or removed.

    A key spells a predicate with underscores, and ``None`` removes the entry.
    """
    held = dict(STRIDE.predicate_classes)
    for key, value in changes.items():
        predicate = key.replace("_", "-")
        if value is None:
            del held[predicate]
        else:
            held[predicate] = value
    return dataclasses.replace(STRIDE, predicate_classes=MappingProxyType(held))


@pytest.mark.parametrize(
    ("package", "message"),
    [
        (with_classes(credential_sharing=None), "omits predicates"),
        (
            with_classes(transport_encryption="evidence"),
            "classes predicates that are projected",
        ),
        (with_classes(credential_sharing="read"), "not a read class"),
    ],
    ids=["omitted", "projected-class", "unknown-class"],
)
def test_the_gate_refuses_a_table_that_does_not_answer(package, message):
    with pytest.raises(FrameworkPackageError) as caught:
        validate_package(package, STRIDE_ROOT)
    assert message in str(caught.value)


# --- The classes agree with the code of each package ----------------------------

#: The count of each read class in each package (ADR 0182, rule 3).
CLASS_COUNTS: dict[FrameworkName, dict[ReadClass, int]] = {
    "stride": {"required": 43, "evidence": 5, "unused": 0},
    "asvs": {"required": 27, "evidence": 21, "unused": 0},
}


def test_the_class_counts_of_each_package():
    assert CLASS_COUNTS.keys() == TEXT_PACKAGES.keys()
    for name, package in TEXT_PACKAGES.items():
        counted = Counter(package.predicate_classes.values())
        assert {kind: counted[kind] for kind in CLASS_COUNTS[name]} == CLASS_COUNTS[
            name
        ], name


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_a_predicate_that_a_rule_is_informed_by_is_required(name):
    """The code that ranks questions reads each such predicate.

    A projected predicate in ``informed_by`` has no class, so the check leaves
    it out.
    """
    package = PACKAGES[name]
    informed = set().union(*(rule.informed_by for rule in package.rules))
    not_required = sorted(
        predicate
        for predicate in informed & unprojected_predicates()
        if package.predicate_classes[predicate] != "required"
    )
    assert not_required == []


@pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
def test_a_predicate_that_a_rule_reads_is_required(name):
    classes = PACKAGES[name].predicate_classes
    assert {classes[predicate] for predicate in READERS[name]} <= {"required"}


# --- The derived readers ---------------------------------------------------------


def test_each_package_reads_each_predicate_with_no_graph_field():
    assert readers_of_predicates() == {
        predicate: frozenset(PACKAGES) for predicate in unprojected_predicates()
    }


#: Whether the applicability rules of each package read **Capabilities**.
READS_CAPABILITIES: dict[FrameworkName, bool] = {"stride": False, "asvs": True}


def test_a_package_whose_rules_read_capabilities_reads_each_key():
    """A key reaches its readers with each of its parents."""
    assert READS_CAPABILITIES.keys() == TEXT_PACKAGES.keys()
    readers = frozenset(name for name, reads in READS_CAPABILITIES.items() if reads)
    assert readers_of_capabilities() == {key: readers for key in CAPABILITIES}


# --- A named rule fires on the predicate it is named against -----------------


@pytest.mark.parametrize(("package", "predicate", "rule_id"), named_readers())
def test_a_named_rule_fires_on_its_predicate(model, flow, package, predicate, rule_id):
    where, value = LEADS[predicate]
    hits = fired(model, rule_id, catalog_on(flow, predicate, value), package)
    lands_on = flow.destination if where == "component" else flow.id
    assert [hit.element_ids[0] for hit in hits] == [lands_on]


@pytest.mark.parametrize(("package", "predicate", "rule_id"), named_readers())
def test_an_unknown_row_fires_nothing(model, flow, package, predicate, rule_id):
    """Silence about a control is a question, never a lead."""
    assert fired(model, rule_id, catalog_on(flow, predicate, UNKNOWN), package) == []


# --- The edges of the new rules ------------------------------------------------


class TestACredentialReachesAFlow:
    """A credential rule places its lead through who presents the credential."""

    def test_a_credential_no_flow_presents_leads_nowhere(self, model, flow):
        held = catalog_on(flow, "credential-sharing", "shared", presented=False)
        assert fired(model, "repudiation-shared-credential", held) == []

    def test_a_per_principal_credential_does_not_lead(self, model, flow):
        held = catalog_on(flow, "credential-sharing", "per-principal")
        assert fired(model, "repudiation-shared-credential", held) == []

    def test_an_expiring_credential_does_not_lead(self, model, flow):
        held = catalog_on(flow, "credential-expiry", "expires")
        assert fired(model, "spoofing-standing-credential", held) == []

    def test_a_principal_presents_on_the_flows_its_element_originates(
        self, model, flow
    ):
        """The path the sources usually take: who holds a key, not which call."""
        held = on_a_principal(
            flow,
            row(PRINCIPAL, "credential-presented", CREDENTIAL),
            row(CREDENTIAL, "credential-sharing", "shared"),
        )
        hits = fired(model, "repudiation-shared-credential", held)
        assert [hit.element_ids[0] for hit in hits] == [flow.id]

    def test_a_principal_with_no_identification_reaches_nothing(self, model, flow):
        """Without ``represented-by``, a principal is not an element."""
        held = AssertionCatalog(
            subjects=[
                Subject(id=PRINCIPAL, type="principal", label="customers"),
                Subject(id=CREDENTIAL, type="credential", label="API key"),
            ],
            entries=[
                row(PRINCIPAL, "credential-presented", CREDENTIAL),
                row(CREDENTIAL, "credential-sharing", "shared"),
            ],
        )
        assert fired(model, "repudiation-shared-credential", held) == []


class TestAJoinHoldsInOneEnvironment:
    """A rule joins two facts only where one environment can hold both.

    Two known environments that differ reject the join. A fact that names no
    environment leaves it open, and so does each other difference of names, of an
    environment or of another kind of qualifier. The lead is then conditional.
    """

    STANDING = "spoofing-standing-credential"
    SECOND_FACTOR = "spoofing-second-factor-stated-absent"

    def on_the_flow(self, flow, presented, weak):
        """The flow presents the credential in the scope ``presented``, and the
        credential is not rotated in the scope ``weak``."""
        return AssertionCatalog(
            subjects=[
                Subject(id=flow.id, type="interaction", label=flow.name),
                Subject(id=CREDENTIAL, type="credential", label="API key"),
            ],
            entries=[
                row(flow.id, "credential-presented", CREDENTIAL, scope=presented),
                row(CREDENTIAL, "credential-rotation", "not-rotated", scope=weak),
            ],
        )

    @pytest.mark.parametrize(
        ("presented", "weak", "leads"),
        [
            (["production"], ["production"], True),
            (["Production "], ["production"], True),
            (["production"], ["test"], False),
            (["production", "test"], ["test"], True),
            ([], ["test"], True),
            (["production"], [], True),
            ([], [], True),
        ],
        ids=[
            "same",
            "same-folded",
            "different",
            "one-of-two",
            "presentation-names-none",
            "weakness-names-none",
            "neither-names-one",
        ],
    )
    def test_a_presentation_and_a_weakness(self, model, flow, presented, weak, leads):
        held = self.on_the_flow(flow, within(*presented), within(*weak))
        hits = fired(model, self.STANDING, held)
        assert [hit.element_ids[0] for hit in hits] == ([flow.id] if leads else [])

    def test_a_lead_shows_the_presentation_and_each_scope(self, model, flow):
        held = self.on_the_flow(flow, within("production"), within("production"))
        (hit,) = fired(model, self.STANDING, held)
        assert hit.facts == {
            "stated": (
                f"{CREDENTIAL} credential-rotation not-rotated,"
                " where environment is production"
            ),
            "basis": "stated",
            "presented": (
                f"{flow.id} credential-presented {CREDENTIAL},"
                " where environment is production"
            ),
            "presented_basis": "stated",
        }

    @pytest.mark.parametrize(
        ("kind", "one", "two"),
        [
            *(
                (kind, "one", "two")
                for kind in ("principal", "operation", "resource", "condition")
            ),
            ("environment", "production", "prod"),
            ("environment", "eu-1", "blue"),
        ],
    )
    def test_an_open_difference_gives_a_conditional_lead(
        self, model, flow, kind, one, two
    ):
        """No rule says that the two values exclude each other, so the lead
        stays, and it states neither fact as settled."""
        held = self.on_the_flow(
            flow,
            [Qualifier(kind=kind, value=one)],
            [Qualifier(kind=kind, value=two)],
        )
        (hit,) = fired(model, self.STANDING, held)
        assert (hit.facts, hit.scope_evidence) == ({}, "conditional")
        (each,) = hit.scope_open.comparisons
        assert (each.kind, each.reason) == (kind, "different-values")
        stated = [
            f"{flow.id} credential-presented {CREDENTIAL}, where {kind} is {one}",
            f"{CREDENTIAL} credential-rotation not-rotated, where {kind} is {two}",
        ]
        assert list(each.facts) == [
            f"{text} (stated, assertion-pass)" for text in stated
        ]

    def test_a_lead_shows_only_the_presentation_that_joins(self, model, flow):
        """The same credential in two environments, and a weakness in one."""
        held = self.on_the_flow(flow, within("production"), within("test"))
        entries = [
            *held.entries,
            row(flow.id, "credential-presented", CREDENTIAL, scope=within("test")),
        ]
        (hit,) = fired(
            model, self.STANDING, held.model_copy(update={"entries": entries})
        )
        assert "where environment is test" in hit.facts["presented"]
        assert "production" not in hit.facts["presented"]

    @pytest.mark.parametrize(
        ("identified", "presented", "weak", "leads"),
        [
            (["production"], ["production"], ["production"], True),
            (["production"], [], [], True),
            (["production"], [], ["test"], False),
            (["production"], ["test"], ["test"], False),
            (["production", "test"], ["test", "staging"], ["staging"], False),
            (
                ["production", "test"],
                ["test", "staging"],
                ["production", "staging"],
                False,
            ),
            (["production", "test"], ["test", "staging"], ["test"], True),
        ],
        ids=[
            "one-environment",
            "only-the-identification",
            "the-ends-differ",
            "the-first-pair-differs",
            "the-first-and-last-differ",
            "each-pair-shares-one-and-the-chain-none",
            "the-chain-shares-one",
        ],
    )
    def test_the_whole_chain_through_a_principal(
        self, model, flow, identified, presented, weak, leads
    ):
        held = on_a_principal(
            flow,
            row(
                PRINCIPAL, "credential-presented", CREDENTIAL, scope=within(*presented)
            ),
            row(CREDENTIAL, "credential-rotation", "not-rotated", scope=within(*weak)),
            environments=identified,
        )
        hits = fired(model, self.STANDING, held)
        assert [hit.element_ids[0] for hit in hits] == ([flow.id] if leads else [])
        for hit in hits:
            shown = shown_facts(hit)
            assert f"{PRINCIPAL} represented-by {flow.source}" in shown
            assert f"{PRINCIPAL} credential-presented" in shown

    @pytest.mark.parametrize(
        ("identified", "absent", "leads"),
        [
            (["production"], ["production"], True),
            (["production"], ["test"], False),
            ([], ["test"], True),
            (["production"], [], True),
            ([], [], True),
        ],
        ids=["same", "different", "one-names-none", "other-names-none", "neither"],
    )
    def test_a_principal_with_no_second_factor(
        self, model, flow, identified, absent, leads
    ):
        held = on_a_principal(
            flow,
            row(PRINCIPAL, "mfa-requirement", ABSENT, scope=within(*absent)),
            environments=identified,
        )
        hits = fired(model, self.SECOND_FACTOR, held)
        assert [hit.element_ids[0] for hit in hits] == ([flow.id] if leads else [])
        for hit in hits:
            settled = identified == absent
            assert hit.scope_evidence == ("full" if settled else "conditional")
            assert ("second_factor" in hit.facts) == settled
            assert "authentication" in hit.facts
            shown = shown_facts(hit)
            for value in (*identified, *absent):
                assert f"where environment is {value}" in shown

    def test_a_flow_with_no_second_factor_shows_its_scope(self, model, flow):
        held = AssertionCatalog(
            subjects=[Subject(id=flow.id, type="interaction", label=flow.name)],
            entries=[row(flow.id, "mfa-requirement", ABSENT, scope=within("test"))],
        )
        (hit,) = fired(model, self.SECOND_FACTOR, held)
        assert hit.facts["second_factor_stated"] == (
            f"{flow.id} mfa-requirement absent, where environment is test"
        )

    def test_a_flow_and_its_principal_each_show_their_absence(self, model, flow):
        """A row on the flow for one environment hides no row on the principal."""
        held = on_a_principal(
            flow,
            row(PRINCIPAL, "mfa-requirement", ABSENT, scope=within("production")),
            row(flow.id, "mfa-requirement", ABSENT, scope=within("test")),
            environments=["production"],
        )
        (hit,) = fired(model, self.SECOND_FACTOR, held)
        assert hit.facts["second_factor_subject"] == "interaction, principal"
        assert "where environment is production" in hit.facts["second_factor_stated"]
        assert "where environment is test" in hit.facts["second_factor_stated"]

    @pytest.mark.parametrize("rule_id", [STANDING, SECOND_FACTOR])
    def test_the_work_is_the_sum_of_the_steps(self, model, flow, monkeypatch, rule_id):
        """At the most rows of one pass, each scope is folded once for a source
        element, for any count of flows from it."""
        steps = {
            self.STANDING: [
                (PRINCIPAL, "represented-by", flow.source),
                (PRINCIPAL, "credential-presented", CREDENTIAL),
                (CREDENTIAL, "credential-rotation", "not-rotated"),
            ],
            self.SECOND_FACTOR: [
                (PRINCIPAL, "represented-by", flow.source),
                (PRINCIPAL, "mfa-requirement", ABSENT),
            ],
        }[rule_id]
        each = MAX_ASSERTIONS // len(steps)
        held = self.in_many_environments(flow, steps, each)
        folded = counted(monkeypatch, katra.scopes, "normalize")
        assert len(self.over_two_flows(model, flow, held, rule_id)) == 2
        assert len(folded) == len(steps) * each

    @pytest.mark.parametrize("many", ["principals", "credentials"])
    def test_a_lead_spells_each_row_once(self, model, flow, monkeypatch, many):
        """A row that joins through each principal or each credential is one row
        of the lead."""
        count = 20
        pairs = [
            (f"{PRINCIPAL}-{n}", CREDENTIAL)
            if many == "principals"
            else (PRINCIPAL, f"{CREDENTIAL}-{n}")
            for n in range(count)
        ]
        steps = dict.fromkeys(
            step
            for principal, credential in pairs
            for step in (
                (principal, "represented-by", flow.source),
                (principal, "credential-presented", credential),
                (credential, "credential-rotation", "not-rotated"),
            )
        )
        held = self.in_many_environments(flow, steps, 3)
        spelled = counted(monkeypatch, rego_rules, "fact_text")
        assert len(self.over_two_flows(model, flow, held, self.STANDING)) == 2
        assert len(spelled) == 2 * len(held.entries)

    def test_a_step_of_many_joins_is_read_once(self, model, flow, monkeypatch):
        """Many principals present one credential, and the scope of each fact of
        the credential is folded once and not once for each principal."""
        steps = [
            *(
                step
                for n in range(50)
                for step in (
                    (f"{PRINCIPAL}-{n}", "represented-by", flow.source),
                    (f"{PRINCIPAL}-{n}", "credential-presented", CREDENTIAL),
                )
            ),
            (CREDENTIAL, "credential-rotation", "not-rotated"),
        ]
        held = self.in_many_environments(flow, steps, 5)
        folded = counted(monkeypatch, katra.scopes, "normalize")
        assert len(self.over_two_flows(model, flow, held, self.STANDING)) == 2
        assert len(folded) == len(held.entries)

    def in_many_environments(self, flow, steps, count):
        """One row of each step in each of ``count`` environments."""
        base = on_a_principal(flow)
        (identified,) = base.entries
        subjects = {
            subject: Subject(id=subject, type=subject.split(":")[0], label=subject)
            for subject, _, _ in steps
        }
        return AssertionCatalog(
            subjects=[*subjects.values(), base.subjects[1]],
            entries=[
                identified.model_copy(
                    update={
                        "subject": subject,
                        "predicate": predicate,
                        "value": value,
                        "scope": within(f"environment {n}"),
                    }
                )
                for subject, predicate, value in steps
                for n in range(count)
            ],
        )

    def over_two_flows(self, model, flow, held, rule_id):
        """What the rule fires where two flows leave the source of ``flow``."""
        again = flow.model_copy(update={"id": f"{flow.id}-again"})
        more = model.model_copy(update={"data_flows": [*model.data_flows, again]})
        graph = RecordGraph.of_projected(more, held)
        (rule,) = [each for each in STRIDE.rules if each.rule_id == rule_id]
        return rule.fire(graph)


@pytest.mark.parametrize(
    ("predicate", "rule_id"),
    [
        (predicate, rule_id)
        for predicate, rule_id in READERS["stride"].items()
        if LEADS[predicate][0] != "credential" and predicate != "mfa-requirement"
    ],
)
def test_a_lead_on_one_row_shows_its_scope(model, flow, predicate, rule_id):
    held = catalog_on(flow, predicate, LEADS[predicate][1])
    scoped = [
        entry.model_copy(update={"scope": within("test")}) for entry in held.entries
    ]
    (hit,) = fired(model, rule_id, held.model_copy(update={"entries": scoped}))
    assert hit.facts["stated"].endswith(", where environment is test")


def test_a_fact_that_does_not_fit_shows_the_cut(model, flow):
    """A scope that the cut removes is never read as a fact with no scope."""
    held = AssertionCatalog(
        subjects=[Subject(id=flow.id, type="interaction", label=flow.name)],
        entries=[
            row(
                flow.id,
                "origin-verification",
                ABSENT,
                scope=[
                    Qualifier(kind="condition", value=c * CONTROL_VALUE_MAX_CHARS)
                    for c in "abc"
                ],
            )
        ],
    )
    (hit,) = fired(model, "spoofing-origin-stated-unverified", held)
    assert len(hit.facts["stated"]) == MAX_FACT_CHARS
    assert hit.facts["stated"].endswith("…")


def test_a_lead_carries_the_fact_and_its_basis(model, flow):
    """An inferred absence is a weaker lead, and the agent sees which it has."""
    held = AssertionCatalog(
        subjects=[Subject(id=flow.id, type="interaction", label=flow.name)],
        entries=[row(flow.id, "origin-verification", ABSENT, basis="inferred")],
    )
    (hit,) = fired(model, "spoofing-origin-stated-unverified", held)
    assert hit.facts["basis"] == "inferred"
    assert "origin-verification absent" in hit.facts["stated"]


def test_a_verified_check_does_not_lead(model, flow):
    held = AssertionCatalog(
        subjects=[Subject(id=flow.id, type="interaction", label=flow.name)],
        entries=[row(flow.id, "signature-verification", "verified")],
    )
    assert fired(model, "tampering-signature-stated-unverified", held) == []


class TestARecordThatNamesNoPrincipal:
    """`record-attribution`: a record naming the conduit, or no record at all."""

    RULE = "repudiation-record-names-intermediary"

    def test_no_record_at_all_leads(self, model, flow):
        held = catalog_on(flow, "record-attribution", ABSENT)
        assert [hit.element_ids[0] for hit in fired(model, self.RULE, held)] == [
            flow.destination
        ]

    def test_a_record_naming_the_principal_does_not_lead(self, model, flow):
        held = catalog_on(flow, "record-attribution", "principal")
        assert fired(model, self.RULE, held) == []

    def test_the_lead_covers_the_flows_that_write_into_it(self, model, flow):
        """The principal the record loses is at the far end of one of them."""
        (hit,) = fired(
            model, self.RULE, catalog_on(flow, "record-attribution", "intermediary")
        )
        assert flow.id in hit.element_ids


def test_a_validated_content_check_does_not_lead(model, flow):
    held = AssertionCatalog(
        subjects=[Subject(id=flow.id, type="interaction", label=flow.name)],
        entries=[row(flow.id, "content-validation", "validated")],
    )
    assert fired(model, "tampering-content-stated-unvalidated", held) == []
