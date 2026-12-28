"""Which row of a Source an answer to an attribute supersedes (ADR 0180, section 5).

The answer supersedes a row behind the attribute where one side states
presence and the other states absence, or where the predicate of the row holds
one value that is a reference or a term and the two stated values differ. It
supersedes no other row.
"""

from __future__ import annotations

import pytest

from katra.assertions import (
    ABSENT,
    UNKNOWN,
    Assertion,
    Subject,
    attribute_answer_supersedes,
)
from tests.test_contradicted_answers import CREDENTIAL, LOGIN, MECHANISM, SUBJECTS

WEB_APP = "process:web-app"
ORDERS = "store:orders"
DMZ = "boundary:dmz"
CORE = "boundary:core"
ZONES = [
    Subject(id=WEB_APP, type="component", label="web app"),
    Subject(id=ORDERS, type="component", label="orders"),
    Subject(id=DMZ, type="zone", label="dmz"),
    Subject(id=CORE, type="zone", label="core"),
]
OAUTH = MECHANISM.model_copy(update={"value": "OAuth"})
TLS_13 = MECHANISM.model_copy(
    update={"predicate": "transport-encryption", "value": "TLS 1.3"}
)


def component_row(predicate: str, value: str) -> Assertion:
    """A row about the web app, or about the orders store for a
    classification, which only a store holds."""
    return Assertion(
        subject=ORDERS if predicate == "data-classification" else WEB_APP,
        predicate=predicate,
        value=value,
        basis="inferred",
        origin="assertion-pass",
        explanation="the notes describe the element",
    )


#: The subjects of the catalog of each row here, by ID.
KNOWN = {subject.id: subject for subject in (*SUBJECTS, *ZONES)}


def supersedes(entry: Assertion, attribute: str, value: str) -> bool:
    """Whether an answer ``value`` to ``attribute`` of the subject of
    ``entry`` supersedes it."""
    return attribute_answer_supersedes(entry, (entry.subject, attribute), value, KNOWN)


class TestTheExamplesOfTheAdr:
    def test_no_authentication_supersedes_an_oauth_row(self):
        assert supersedes(OAUTH, "authentication", "none")

    def test_mutual_tls_keeps_an_oauth_row(self):
        """``authentication-mechanism`` holds several values."""
        assert not supersedes(OAUTH, "authentication", "mutual TLS")

    def test_a_trust_boundary_supersedes_a_row_of_another_one(self):
        row = component_row("network-membership", CORE)

        assert supersedes(row, "trust_zone", DMZ)

    def test_tls_1_2_keeps_a_row_of_tls_1_3(self):
        """The value is free text, so code does not compare two spellings."""
        assert not supersedes(TLS_13, "encryption_in_transit", "TLS 1.2")


class TestPresenceAndAbsence:
    def test_no_authentication_supersedes_a_presented_credential(self):
        assert supersedes(CREDENTIAL, "authentication", "none")

    def test_a_mechanism_supersedes_a_row_that_states_none(self):
        assert supersedes(
            MECHANISM.model_copy(update={"value": ABSENT}), "authentication", "OAuth"
        )

    def test_no_encryption_supersedes_a_row_of_tls(self):
        assert supersedes(TLS_13, "encryption_in_transit", "none")

    def test_a_row_that_states_no_value_takes_no_side(self):
        row = MECHANISM.model_copy(update={"value": UNKNOWN})

        assert not supersedes(row, "authentication", "none")
        assert not supersedes(row, "authentication", "OAuth")

    def test_an_answer_that_states_no_value_takes_no_side(self):
        assert not supersedes(OAUTH, "authentication", UNKNOWN)
        assert not supersedes(
            MECHANISM.model_copy(update={"value": ABSENT}), "authentication", UNKNOWN
        )


class TestOneValueOfAReferenceOrATerm:
    @pytest.mark.parametrize(
        ("predicate", "attribute", "row", "answer"),
        [
            ("internet-exposure", "exposure", "internet-facing", "internal"),
            ("data-classification", "data_classification", "public", "confidential"),
        ],
    )
    def test_another_term_is_superseded(self, predicate, attribute, row, answer):
        assert supersedes(component_row(predicate, row), attribute, answer)

    @pytest.mark.parametrize(
        ("predicate", "attribute", "value"),
        [
            ("internet-exposure", "exposure", "internal"),
            ("data-classification", "data_classification", "public"),
            ("network-membership", "trust_zone", DMZ),
        ],
    )
    def test_the_same_value_supersedes_nothing(self, predicate, attribute, value):
        """The answer and the row are two observations of one assertion."""
        assert not supersedes(component_row(predicate, value), attribute, value)

    def test_a_row_set_aside_is_superseded_only_where_its_value_differs(self):
        """``exposure`` and ``internet-exposure`` are equivalent, so the answer
        is at the place of the row. A row that repeats it is a second
        observation of the assertion."""
        row = component_row("internet-exposure", "internal").model_copy(
            update={"assessment": "unsupported", "assessor": "a reviewer"}
        )

        assert not supersedes(row, "exposure", "internal")
        assert supersedes(row, "exposure", "internet-facing")

    def test_a_reference_of_many_values_is_kept(self):
        assert not supersedes(CREDENTIAL, "authentication", "a hardware token")


class TestTheRowsThatNoAttributeAnswerReaches:
    def test_a_scoped_row_is_kept(self):
        row = OAUTH.model_copy(
            update={"scope": [{"kind": "operation", "value": "export"}]}
        )

        assert not supersedes(row, "authentication", "none")

    def test_an_answer_row_is_kept(self):
        row = OAUTH.model_copy(update={"origin": "answer", "basis": "stated"})

        assert not supersedes(row, "authentication", "none")

    def test_a_row_of_another_attribute_is_kept(self):
        assert not supersedes(OAUTH, "encryption_in_transit", "none")

    def test_a_row_of_another_subject_is_kept(self):
        logout = LOGIN.replace("login", "logout")
        place = (logout, "authentication")

        assert not attribute_answer_supersedes(OAUTH, place, "none", KNOWN)
