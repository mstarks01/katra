"""Each output of a report shows an invisible character as its code point,
and the JSON export keeps it as data."""

from __future__ import annotations

import asyncio
import csv
import io
import json

import pytest

from katra import Report
from katra.brand import DEFAULT_BRAND
from katra.claims import Ground
from katra.fact_answers import FactAnswer
from katra.graph_api import RecordGraph
from katra.jobs import JobRecord
from katra.mermaid import model_mermaid
from katra.sources import Source
from tests import test_webapp
from tests.factories import (
    ALONE,
    DESCRIPTION_TEXT,
    WEB_OWNER,
    asking_threat,
    report_state,
    sample_report,
    sample_selection,
    sample_threat,
)
from tests.test_api import admit
from tests.test_report_page import ASKED, payloads_of, run_report_page
from tests.test_webapp_questions import seeded_client
from webapp.report_page import render_report

tiers = test_webapp.tiers

_RLO = "\u202e"
_ZWSP = "\u200b"
_TAG_A = "\N{TAG LATIN CAPITAL LETTER A}"


def _spoofed_report() -> Report:
    """A report whose claim title, description and quote, and an element
    name, each hold a right-to-left override and a zero-width space. The
    title, the quote and the element name also hold a tag character."""
    threat = sample_threat(
        title=f"Session{_RLO} theft{_ZWSP}{_TAG_A}",
        description=f"Stolen{_RLO} cookies{_ZWSP}.",
        grounds=[
            Ground(
                kind="quote",
                text=f"Customers log in{_RLO} to the web app{_ZWSP}{_TAG_A}",
                source_label="System description",
            )
        ],
    )
    report = sample_report([threat])
    model = report.system_model.model_copy(deep=True)
    model.external_entities[0].name = f"Cust{_RLO}omer{_ZWSP}{_TAG_A}"
    return Report.model_validate(
        report.model_copy(update={"system_model": model}).model_dump(mode="json")
    )


def _assert_shown(text: str) -> None:
    assert _RLO not in text
    assert _ZWSP not in text
    assert _TAG_A not in text
    assert "<U+202E>" in text
    assert "<U+200B>" in text
    assert "<U+E0041>" in text


@pytest.fixture
def spoofed(tiers):
    """The web app, and a finished job of its caller whose report is
    :func:`_spoofed_report`."""
    client, store = seeded_client(tiers, catalog=False)
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=False,
        owner_id=WEB_OWNER,
        sources=[Source.description(DESCRIPTION_TEXT)],
        frameworks=sample_selection(),
    )
    record.transition("running")
    record.report = _spoofed_report()
    record.transition("completed")
    asyncio.run(admit(store, record))
    return client, record.id


def test_the_report_page_shows_each_character(spoofed):
    client, job = spoofed
    page = client.get(f"/report/{job}")
    assert page.status_code == 200, page.text
    text = "".join(run_report_page(page.text).values())
    _assert_shown(text)
    assert "Session<U+202E> theft<U+200B><U+E0041>" in text
    assert "web app<U+200B><U+E0041>" in text


def test_the_markdown_export_shows_each_character(spoofed):
    client, job = spoofed
    text = client.get(f"/report/{job}/export.md").text
    _assert_shown(text.replace("\\<", "<").replace("\\>", ">"))
    assert "Session\\<U+202E\\> theft\\<U+200B\\>\\<U+E0041\\>" in text


def test_the_csv_export_shows_each_character(spoofed):
    client, job = spoofed
    text = client.get(f"/report/{job}/export.csv").text.removeprefix("\ufeff")
    rows = list(csv.reader(io.StringIO(text)))
    _assert_shown("".join(cell for row in rows for cell in row))
    assert rows[1][2] == "Session<U+202E> theft<U+200B><U+E0041>"


def test_the_json_export_keeps_each_character_as_data(spoofed):
    """The JSON export is the report's data, so it carries each character
    unescaped and unchanged."""
    client, job = spoofed
    exported = client.get(f"/report/{job}/export.json")
    assert _RLO in exported.text
    assert _TAG_A in exported.text
    assert "<U+" not in exported.text
    assert exported.json()["report"] == _spoofed_report().model_dump(mode="json")


def test_the_mermaid_download_shows_each_character():
    text = model_mermaid(RecordGraph.of_projected(_spoofed_report().system_model, None))
    assert _RLO not in text
    assert _TAG_A not in text
    assert "Cust#60;U+202E#62;omer#60;U+200B#62;#60;U+E0041#62;" in text


def test_the_report_page_keeps_each_answer_it_posts_back_exact():
    """The page posts the values of its questions and answers back to the
    answer and correction routes, so those payloads keep each character
    exact."""
    report = sample_report([asking_threat(ASKED)])
    # No route admits such a value today, so the answer skips validation.
    answer = FactAnswer.model_construct(
        key=ASKED.key, value=f"TLS{_ZWSP}{_TAG_A} 1.2", detail=""
    )
    html = render_report(
        report,
        report_state(report, answered=[answer]),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    ).html
    earlier = json.loads(payloads_of(html)["earlier"])
    assert f"TLS{_ZWSP}{_TAG_A} 1.2" in json.dumps(earlier, ensure_ascii=False)
