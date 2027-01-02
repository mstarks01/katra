"""The words a page shows for a closed service set live in one Python table.

Each table of :mod:`webapp.page_words` holds every value of its ``Literal``,
each page carries its tables in a JSON island, and no page script holds a copy
of the words.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
from string import Formatter
from typing import cast, get_args

import pytest

from evals.harness.paths import REPO_ROOT
from katra.answer_state import EmptyListReason
from katra.assertions import FACET_ANSWERS
from katra.brand import DEFAULT_BRAND, DEFAULT_NAME
from katra.claims import (
    FrameworkName,
    GroundKind,
    ScopeState,
    SeverityLevel,
    UnitRuling,
    VerdictStatus,
)
from katra.execution import AnswerFailureKind
from katra.fact_answers import FactStatus
from katra.framework_views import UnitState, WaitingState
from katra.frameworks import PACKAGES, PreconditionResult
from katra.job_state import AnalysisState, PageStatus
from katra.jobs import JobFailure, JobFailureKind, RunFailureKind
from katra.newer_answers import AnswerOrder
from katra.report import SourceRef
from katra.report_changes import Change, FindingChange
from katra.retry import FailureKind
from katra.validation import validate
from katra.view_frameworks import RequirementState
from tests.factories import ALONE, TEST_PLACE, report_state, sample_report, valid_model
from tests.test_webapp import _island, page_javascript, viewer_javascript
from webapp import page_words, review
from webapp.report_page import render_report

FORM_TABLES = {
    "PAGE_STATUS_LABELS": PageStatus,
    "GATE_NOTES": PreconditionResult,
    "EMPTY_LIST_REASONS": EmptyListReason,
    "PROGRESS_PANEL_WORDS": page_words.ProgressPanelLine,
    "FRAMEWORK_DISPLAY_NAMES": FrameworkName,
}

REPORT_TABLES = {
    "WHY_OPEN": FactStatus,
    "QUESTION_HISTORY": FactStatus,
    "SCOPE_STATE_WORDS": ScopeState,
    "UNIT_RULING_WORDS": UnitRuling,
    "GROUND_KIND_WORDS": GroundKind,
    "SEVERITY_LABELS": SeverityLevel,
    "RECOMMENDATION_HEADINGS": VerdictStatus,
    "CHANGE_LINES": Change,
    "SOURCE_NOTES": page_words.NotedSourceField,
    "FRAMEWORK_DISPLAY_NAMES": FrameworkName,
    "VIEW_UNIT_WORDS": UnitState,
    "VIEW_FACT_LABELS": WaitingState,
    "VIEW_REQUIREMENT_WORDS": RequirementState,
    "VIEW_GATE_NOTES": PreconditionResult,
    "UNIT_TEXT_CREDITS": FrameworkName,
    "ANALYSIS_STATE_LABELS": AnalysisState,
    "ANSWER_ORDER_WORDS": AnswerOrder,
}


def _held(words: Mapping[str, object]) -> set[int]:
    """The identity of each table an island holds."""
    return {id(table) for table in words.values()}


def _named_table_ids(tables: Mapping[str, object]) -> set[int]:
    """The identity of each table a list of this file names, so a table that
    an island holds and no list names fails a test."""
    return {id(getattr(page_words, name)) for name in tables}


def _texts(table: object) -> Iterator[str]:
    """Every string a table holds, at any depth."""
    if isinstance(table, str):
        yield table
    elif table is None:
        return
    elif isinstance(table, dict):
        for value in table.values():
            yield from _texts(value)
    else:
        for value in table:  # type: ignore[attr-defined]
            yield from _texts(value)


def _copies(words: object, script: str) -> list[str]:
    """The texts of ``words`` that ``script`` spells out.

    A text of several words is read as a substring. A single word is read as a
    quoted string, because a script compares a key that spells the same word.
    """
    return [
        text
        for text in _texts(words)
        if text and (text in script if " " in text else f'"{text}"' in script)
    ]


@pytest.mark.parametrize(("table", "vocabulary"), (REPORT_TABLES | FORM_TABLES).items())
def test_each_table_names_each_member_of_its_set(table, vocabulary):
    """A value the table lacks shows as ``undefined`` on the page."""
    assert set(getattr(page_words, table)) == set(get_args(vocabulary))


def test_the_report_page_reads_each_table_from_its_island():
    report = sample_report()
    page = render_report(
        report,
        report_state(report),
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
    sent = _island(page, "report_words")
    script = viewer_javascript()

    for name, table in page_words.REPORT_WORDS.items():
        assert sent[name] == {
            key: list(words) if isinstance(words, tuple) else words
            for key, words in table.items()
        }
        assert f"WORDS.{name}" in script, name


def test_the_report_words_hold_each_report_table():
    """Each table of this file reaches the page: in the island, or as the
    ``line`` of a change."""
    assert _held(page_words.REPORT_WORDS) == _named_table_ids(REPORT_TABLES) - {
        id(page_words.CHANGE_LINES)
    }


def test_the_form_words_hold_each_form_table():
    assert _held(page_words.FORM_WORDS) == _named_table_ids(FORM_TABLES)


def test_the_style_sheet_names_a_colour_for_each_severity_level():
    """``report_analyses.js`` reads the colour of a level as ``--sev-<level>``."""
    sheet = (REPO_ROOT / "webapp" / "report_view.html").read_text(encoding="utf-8")
    assert set(re.findall(r"--sev-([\w-]+):", sheet)) == set(get_args(SeverityLevel))


@pytest.mark.parametrize(
    ("words", "keys"),
    [
        (page_words.REPORT_WORDS, page_words.ReportTable),
        (page_words.FORM_WORDS, page_words.FormTable),
    ],
)
def test_each_island_names_each_of_its_keys(words, keys):
    """A script reads each table by its key in the island."""
    assert set(words) == set(get_args(keys))


def test_the_report_script_copies_no_word_of_a_table():
    script = viewer_javascript()
    tables = {name: dict(getattr(page_words, name)) for name in REPORT_TABLES}
    # ``new`` and ``unchanged`` spell their own keys, which the script compares.
    del tables["CHANGE_LINES"]["new"], tables["CHANGE_LINES"]["unchanged"]

    assert _copies(tables, script) == []


def test_each_key_of_the_source_notes_is_a_field_of_a_source():
    """``report_view.js`` reads the note of a Source by the field it holds."""
    assert set(get_args(page_words.NotedSourceField)) <= set(SourceRef.model_fields)


def test_a_change_line_carries_the_verdict_labels():
    def change(kind, before, after, merged=False):
        return FindingChange("stride", "T1", "title", kind, before, after, merged)

    assert page_words.change_line(change("new", None, "confirmed")) == "new"
    assert page_words.change_line(change("gone", "confirmed", None)) == (
        "no longer raised"
    )
    assert page_words.change_line(change("changed", "needs-info", "rejected")) == (
        "Needs info → Rejected"
    )
    assert page_words.change_line(change("changed", None, "confirmed", True)) == (
        "merged → Confirmed"
    )
    assert page_words.change_line(change("unchanged", None, "confirmed", True)) == (
        "unchanged"
    )
    assert page_words.change_line(change("ambiguous", None, None)) == "match unclear"


def test_the_report_page_carries_the_facet_answers():
    """The answer editor reads the facet answers on each page that loads it."""
    report = sample_report()
    page = render_report(
        report,
        report_state(report),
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
    assert _island(page, "facet_answers") == list(FACET_ANSWERS)


def test_the_form_scripts_copy_no_word_of_a_table():
    scripts = "".join(
        page_javascript(name)
        for name in ("workspace.js", "first_run.js", "answer_editor.js")
    )
    tables = {name: dict(getattr(page_words, name)) for name in FORM_TABLES}
    sentences = [
        part
        for text in _texts(tables)
        for part in re.split(r"\{\w+\}", text)
        if " " in part.strip()
    ]

    assert _copies(sentences, scripts) == []
    assert _copies([*FACET_ANSWERS], page_javascript("answer_editor.js")) == []


@pytest.mark.parametrize(
    ("table", "vocabulary", "script"),
    [
        (review.REASON_KIND_HEADINGS, review.ReasonKind, "review_finding.js"),
    ],
)
def test_a_table_that_an_answer_carries_names_its_set_and_has_no_copy(
    table, vocabulary, script
):
    """The words of these tables reach the page in the rows of an answer, so
    the script holds no copy of them."""
    assert set(table) == set(get_args(vocabulary))
    assert (
        _copies(
            [text for text in _texts(dict(table)) if " " in text],
            page_javascript(script),
        )
        == []
    )


def test_each_template_holds_only_the_fields_its_script_fills():
    """A script fills ``{name}`` of a gate note, ``{held_back}`` of an
    empty-list reason, and ``{clock}``, ``{complete}`` and ``{count}`` of the
    lines of the progress panel. A field with another name shows as its
    braces."""
    fields = {
        name: set(re.findall(r"\{(\w+)\}", " ".join(_texts(dict(table)))))
        for name, table in page_words.FORM_WORDS.items()
    }
    assert fields == {
        "page_status": set(),
        "gate_notes": {"name"},
        "empty_list": {"held_back"},
        "progress_panel": {"clock", "complete", "count"},
        "framework_names": set(),
    }
    panel = page_javascript("workspace.js")
    assert '["still-working"].replace("{clock}", clock)' in panel
    assert (
        '["stages-complete"].replace("{complete}", progress.value)'
        '.replace("{count}", progress.max)'
    ) in panel
    script = page_javascript("first_run.js")
    assert 'gate_notes[state].replace("{name}", frameworkName(name))' in script
    assert 'empty_list[data.early_stop].replace("{held_back}", heldBack)' in script


#: A failure of each kind that names no place.
_RUN_FAILURES: dict[RunFailureKind, JobFailure] = {
    "deadline": JobFailure(kind="deadline"),
    "critic_unreconciled": JobFailure(
        kind="critic_unreconciled", framework="stride", node="recritic_stride"
    ),
    "critic_batch_limit": JobFailure(
        kind="critic_batch_limit",
        framework="stride",
        node="critic_stride",
        draft_count=201,
    ),
    "join_roster_limit": JobFailure(kind="join_roster_limit"),
    "join_flow_limit": JobFailure(kind="join_flow_limit"),
    "join_input_limit": JobFailure(kind="join_input_limit"),
    "section_answer_invalid": JobFailure(kind="section_answer_invalid"),
    "section_answers_invalid": JobFailure(kind="section_answers_invalid"),
    "join_answer_invalid": JobFailure(kind="join_answer_invalid"),
    "service_restarted": JobFailure(kind="service_restarted"),
    "never_started": JobFailure(kind="never_started"),
    "account_disabled": JobFailure(kind="account_disabled"),
}

#: Each kind of failure that names a place: a failed call or a failed answer.
_PLACED_KINDS = {*FailureKind, *get_args(AnswerFailureKind)}

#: Each kind of failure that a failed job stores.
_JOB_FAILURE_KINDS = {*_PLACED_KINDS, *_RUN_FAILURES}


def _failure(kind: JobFailureKind) -> JobFailure:
    """A failure of ``kind``: a failed call or answer at the test place, or a
    run failure."""
    if kind in _PLACED_KINDS:
        return JobFailure(kind=kind, place=TEST_PLACE)
    return _RUN_FAILURES[cast(RunFailureKind, kind)]


def test_each_kind_of_failure_has_words():
    """A kind of failure that the table lacks raises a ``KeyError`` on the
    page, so a new member of ``FailureKind``, ``AnswerFailureKind`` or
    ``RunFailureKind`` fails here first."""
    assert set(_RUN_FAILURES) == set(get_args(RunFailureKind))
    assert set(page_words.FAILURE_WORDS) == _JOB_FAILURE_KINDS


@pytest.mark.parametrize("kind", sorted(_JOB_FAILURE_KINDS))
def test_the_failure_line_names_the_brand_and_never_the_default_name(kind):
    """The words name the deployment's display name, the vendor's display
    name, the model and the work of the step, and never the default name."""
    failure = _failure(kind)
    line = page_words.failure_line(failure, "Acme Review", "the review of the findings")

    assert DEFAULT_NAME not in line
    assert "{" not in line
    if failure.place is None:
        assert "Acme Review" in line
    else:
        assert "Anthropic" in line
        assert "fake-strong-001" in line
        assert "during the review of the findings" in line


def test_the_critic_line_names_the_framework_and_the_next_step():
    line = page_words.failure_line(_RUN_FAILURES["critic_unreconciled"], "Acme", None)

    assert line == (
        "Acme asked the STRIDE review two times, and the review did not rule on"
        " each finding. Submit the analysis again."
    )


def test_the_batch_limit_line_names_the_framework_the_count_and_the_next_step():
    line = page_words.failure_line(_RUN_FAILURES["critic_batch_limit"], "Acme", None)

    assert line == (
        "The STRIDE analysis found 201 findings, more than Acme reviews in one"
        " analysis. Split the system into smaller parts, and submit each part."
    )


def test_the_truncated_line_names_the_step_and_the_setting():
    line = page_words.failure_line(
        JobFailure(kind="truncated", place=TEST_PLACE), "Acme", "the STRIDE analysis"
    )

    assert line == (
        "Anthropic stopped the answer at the output limit during the STRIDE"
        " analysis (model fake-strong-001). Ask the administrator to raise the"
        " output limit of this tier on the Settings page, or to choose a model"
        " with a higher output limit."
    )


def test_the_line_of_an_input_that_is_too_large_gives_two_ways_out():
    line = page_words.failure_line(
        JobFailure(kind=FailureKind.INPUT_TOO_LARGE, place=TEST_PLACE),
        "Acme",
        "the STRIDE analysis",
    )

    assert line == (
        "This analysis is too large for the model during the STRIDE analysis"
        " (Anthropic, model fake-strong-001). Split the system into smaller parts,"
        " and submit each part, or ask the administrator to choose a model with a"
        " larger input limit for this tier on the Settings page."
    )


def test_a_failure_line_with_no_known_step_names_none():
    line = page_words.failure_line(
        JobFailure(kind=FailureKind.UNAVAILABLE, place=TEST_PLACE), "Acme", None
    )

    assert line.startswith("Anthropic had a server error (model fake-strong-001).")


def test_the_model_not_served_line_names_the_saved_location():
    place = replace(
        TEST_PLACE, vendor="vertex", model="gemini-2.5-flash", location="us"
    )
    line = page_words.failure_line(
        JobFailure(kind=FailureKind.MODEL_NOT_SERVED, place=place),
        "Acme",
        "the mapping of the system",
    )

    assert line == (
        "Vertex AI does not serve the model gemini-2.5-flash at the location us"
        " during the mapping of the system. Ask the administrator to check the"
        " model of this tier and the saved settings of Vertex AI on the Settings"
        " page, then to test the connection."
    )


def test_the_model_not_served_line_of_a_row_with_no_location_names_the_model():
    line = page_words.failure_line(
        JobFailure(kind=FailureKind.MODEL_NOT_SERVED, place=TEST_PLACE), "Acme", None
    )

    assert line == (
        "Anthropic does not serve the model fake-strong-001. Ask the"
        " administrator to check the model of this tier and the saved settings"
        " of Anthropic on the Settings page, then to test the connection."
    )


def test_the_network_line_names_the_host_and_the_next_step():
    place = replace(TEST_PLACE, vendor="vertex", host="aiplatform.googleapis.com")
    line = page_words.failure_line(
        JobFailure(kind="network", place=place), "Acme", "the mapping of the system"
    )

    assert line.startswith(
        "Acme could not connect to aiplatform.googleapis.com during the mapping"
    )
    assert line.endswith("Check the network or the proxy of the server.")


@pytest.mark.parametrize("doc", ["Troubleshooting.md", "HTTP-API.md"])
def test_each_doc_list_of_failure_kinds_names_each_kind(doc):
    """The docs spell the kinds by hand, so a new kind fails here until each
    list names it."""
    text = (REPO_ROOT / "docs" / doc).read_text(encoding="utf-8")
    assert [
        kind for kind in sorted(_JOB_FAILURE_KINDS) if f"`{kind}`" not in text
    ] == []


#: Names that a user can write: each holds a word or a mark that a message of
#: the gate also holds.
_USER_NAMES = (
    "Orders",
    "the trust zone of 'ops'",
    "it's in the trust zone 'x'; put it there",
    'a "part"\nof {zone} \\',
)


@pytest.mark.parametrize(
    ("line", "either"), [("", ""), (" on line 3", " in either direction")]
)
@pytest.mark.parametrize("name", _USER_NAMES)
@pytest.mark.parametrize("template", page_words.ISSUE_WORDS)
def test_a_page_words_a_message_of_the_gate_and_keeps_each_name(
    template, name, line, either
):
    """A page shows the words of the message's row, with each name as the
    message quotes it, whatever text the name holds."""
    fields = {field for _, field, _, _ in Formatter().parse(template) if field}
    values = dict.fromkeys(fields, "") | {
        field: repr(f"{name} {field}") for field in fields - {"field", "line", "either"}
    }
    words = {"field": "source", "line": line, "either": either}
    values |= {field: words[field] for field in fields & words.keys()}

    shown = page_words.issue_line(template.format(**values))

    assert shown == page_words.ISSUE_WORDS[template].format(**values)


def test_a_page_shows_each_other_message_as_it_is():
    message = "element ID 'x' is used by 2 elements"
    assert page_words.issue_line(message) == message


def test_a_message_of_the_gate_names_the_trust_boundary_and_the_flow_on_a_page():
    """The gate gives the message that the repair prompt reads, and
    :func:`~webapp.page_words.issue_line` words it for a page."""
    model = valid_model()
    flow = model.data_flows[0].model_copy(update={"destination": "process:gone"})
    faulty = model.model_copy(update={"data_flows": [flow], "trust_boundaries": []})

    shown = [page_words.issue_line(issue.message) for issue in validate(faulty)]

    assert "the system model holds no trust boundary, and it needs at least one" in (
        shown
    )
    assert (
        "the destination 'process:gone' of a data flow is not an external entity,"
        " a process or a data store of the system model"
    ) in shown


def test_a_view_credits_each_text_that_carries_another_licence():
    """The view of a framework shows the texts of its units on a report of
    another framework, so it names the source and the licence of a text that
    this repository did not write."""
    for name, package in PACKAGES.items():
        licence, credit = package.content_license, package.unit_text_credit
        if licence == "Apache-2.0":
            assert credit is None, name
        else:
            assert credit is not None, name
            assert licence.replace("-", " ") in credit.replace("-", " "), name
