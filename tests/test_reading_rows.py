"""The ``network-membership`` rows of a confirmed reading (ADRs 0162, 0163).

Code writes a row with the ``origin`` ``reading`` for each zone that a
confirmed reading places, and quotes the element's line in the Mermaid text.
The assertion pass's ``network-membership`` proposals from that Source drop.
"""

from __future__ import annotations

from katra.assertions import (
    AssertionProposal,
    AssertionRecord,
    CatalogProposal,
    QuoteProposal,
    conflicts,
)
from tests.factories import reading_source, valid_model

WEB_APP = "The web app runs in the internet zone."
ORDERS_DB = "The orders database sits in the internal network."
DESCRIPTION = f"{WEB_APP} {ORDERS_DB}"


def membership(subject: str, zone: str, label: str, quote: str) -> AssertionProposal:
    return AssertionProposal(
        subject_type="component",
        subject=subject,
        predicate="network-membership",
        value=zone,
        basis="stated",
        quotes=[QuoteProposal(source_label=label, quote=quote)],
    )


def record(*rows: AssertionProposal) -> AssertionRecord:
    reading = reading_source()
    assert reading.reading is not None
    return AssertionRecord.of(
        CatalogProposal(assertions=list(rows)),
        valid_model(),
        {"Description": DESCRIPTION, reading.label: reading.text},
        readings={reading.label: reading.reading.dfd},
    )


def zones(held: AssertionRecord) -> dict[tuple[str, str], tuple[str, ...]]:
    return {
        (row.subject, row.value): tuple(
            f"{span.source_label}: {span.quote}" for span in row.support
        )
        for row in held.catalog.entries
        if row.predicate == "network-membership" and row.origin == "reading"
    }


def test_a_reading_writes_a_row_for_each_zone_it_places():
    held = record()

    assert zones(held) == {
        ("entity:customer", "boundary:internet"): ('Whiteboard: n0["Customer"]',),
        ("process:web-app", "boundary:internal-network"): (
            'Whiteboard: n1("Web App (Cloud Run)")',
        ),
        ("store:orders-db", "boundary:internal-network"): (
            'Whiteboard: n2[("Orders DB")]',
        ),
    }
    assert held.issues == []


def test_the_pass_proposals_of_a_zone_from_the_reading_drop():
    held = record(
        membership("process:web-app", "Internet", "Whiteboard", 'n0["Customer"]'),
    )

    assert [row.origin for row in held.catalog.entries] == ["reading"] * 3
    assert held.issues == []


def test_a_zone_another_source_states_differently_is_a_conflict():
    held = record(
        membership("process:web-app", "Internet", "Description", WEB_APP),
    )

    (found,) = conflicts(held.catalog)
    assert (found.subject, found.predicate) == ("process:web-app", "network-membership")
    assert found.values == ("boundary:internal-network", "boundary:internet")


def test_a_source_that_agrees_joins_the_reading_row():
    held = record(
        membership("store:orders-db", "Internal Network", "Description", ORDERS_DB),
    )

    assert zones(held)[("store:orders-db", "boundary:internal-network")] == (
        'Whiteboard: n2[("Orders DB")]',
        f"Description: {ORDERS_DB}",
    )


def test_a_zone_quote_of_the_reading_drops_and_the_other_quote_stays():
    proposal = membership("process:web-app", "Internet", "Description", WEB_APP)
    both = proposal.model_copy(
        update={
            "quotes": [
                *proposal.quotes,
                QuoteProposal(source_label="Whiteboard", quote='n0["Customer"]'),
            ]
        }
    )
    held = record(both)

    (row,) = [
        row
        for row in held.catalog.entries
        if row.origin == "assertion-pass" and row.subject == "process:web-app"
    ]
    assert [span.source_label for span in row.support] == ["Description"]
    assert held.issues == []


def test_a_source_that_states_the_set_complete_keeps_it_on_the_join():
    """A pass row that joins the reading row keeps its ``exclusive`` claim."""
    complete = membership(
        "store:orders-db", "Internal Network", "Description", ORDERS_DB
    ).model_copy(update={"exclusive": True})
    held = record(complete)

    (row,) = [
        row
        for row in held.catalog.entries
        if (row.subject, row.origin) == ("store:orders-db", "reading")
    ]
    assert row.exclusive


def test_an_element_of_another_type_with_the_drawn_name_gets_no_row():
    """A Data Store that shares its name with the drawn Process takes none of
    the Process's zone."""
    reading = reading_source()
    assert reading.reading is not None
    model = valid_model().model_copy(deep=True)
    model.data_stores.append(
        model.data_stores[0].model_copy(
            update={
                "name": "Web App",
                "id": "store:web-app",
                "trust_zone": "boundary:internet",
            }
        )
    )
    held = AssertionRecord.of(
        CatalogProposal(assertions=[]),
        model,
        {"Description": DESCRIPTION, reading.label: reading.text},
        readings={reading.label: reading.reading.dfd},
    )

    assert sorted(subject for subject, _ in zones(held)) == [
        "entity:customer",
        "process:web-app",
        "store:orders-db",
    ]
