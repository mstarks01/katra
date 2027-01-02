"""The capabilities a job's sources state, read by a model and checked by code (ADR
0086)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Iterable
from types import MappingProxyType
from typing import Literal

import pytest
from google.adk.utils._schema_utils import validate_schema

from evals.harness.paths import REPO_ROOT
from katra import frameworks, graph, graph_state
from katra.budgets import llm_calls_for
from katra.capabilities import CAPABILITIES
from katra.capability_reader import (
    CapabilityReading,
    CapabilityRow,
    reading_schema,
    with_stated_capabilities,
)
from katra.claims import ApplicabilityEntry, FrameworkName
from katra.critic_round import MAX_CRITIC_BATCHES
from katra.diagram_model import MAX_DIAGRAM_BATCHES
from katra.frameworks import (
    PACKAGES,
    TEXT_PACKAGES,
    lane_calls,
    reads_capabilities,
    vocabulary,
)
from katra.graph_api import RecordGraph
from katra.jobs import JobRecord, PipelineAwaiting
from katra.markdown_loader import MarkdownLoader
from katra.prompts import compose_capabilities_prompt, render_capabilities
from katra.provider import schema_errors
from katra.report import FrameworkSelection
from katra.sources import ANSWERS_LABEL, DEFAULT_DESCRIPTION_LABEL, Source
from katra.system_model import CapabilityStatement, SystemModel
from tests.factories import (
    DESCRIPTION_TEXT,
    adk_runner,
    emitted,
    sample_selection,
    scripted_pipeline,
    valid_model,
)
from tests.test_graph import FakeContext
from tests.test_schema_reask import _answered

SOURCES = {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}
READER = next(name for name in PACKAGES if reads_capabilities((name,)))
#: The Capability keys that the reader of a job of :data:`READER` gets.
ACTIVE = vocabulary((READER,)).capabilities
OTHERS = tuple(name for name in PACKAGES if not reads_capabilities((name,)))


def _row(capability, quote, label=DEFAULT_DESCRIPTION_LABEL):
    return CapabilityRow(capability=capability, source_label=label, quote=quote)


def _answer_row(capability):
    """One row of an answer, as the model sends it."""
    return {
        "capability": capability,
        "source_label": DEFAULT_DESCRIPTION_LABEL,
        "quote": "Customers log in",
    }


def _stated(*rows, model=None):
    model = model or valid_model()
    updated = with_stated_capabilities(
        model, CapabilityReading(capabilities=list(rows)), SOURCES, ACTIVE
    )
    return {s.capability: s for s in updated.capabilities}


class TestTheChecks:
    def test_a_row_whose_quote_is_in_its_source_is_stated_present(self):
        stated = _stated(_row("authentication", "Customers log in to the web app"))
        statement = stated["authentication"]
        assert statement.state == "present"
        assert statement.source_label == DEFAULT_DESCRIPTION_LABEL
        assert statement.source_excerpt == "Customers log in to the web app"
        assert (statement.origin, statement.basis) == ("reader", "")

    def test_a_row_no_source_holds_is_dropped(self):
        row = _row("authentication", "customers sign in with a passkey")
        assert "authentication" not in _stated(row)

    def test_a_row_two_sources_hold_keeps_its_own_label(self):
        sources = {**SOURCES, "Kickoff call": "Customers log in, Ana said."}
        row = _row("authentication", "Customers log in", "Kickoff call")
        updated = with_stated_capabilities(
            valid_model(), CapabilityReading(capabilities=[row]), sources, ACTIVE
        )
        stated = {s.capability: s for s in updated.capabilities}
        assert stated["authentication"].source_label == "Kickoff call"

    def test_a_row_under_a_wrong_label_that_two_sources_hold_is_dropped(self):
        """Code cannot say which of two sources the row quoted (#2367)."""
        sources = {**SOURCES, "Kickoff call": "Customers log in, Ana said."}
        row = _row("authentication", "Customers log in", "A call nobody held")
        updated = with_stated_capabilities(
            valid_model(), CapabilityReading(capabilities=[row]), sources, ACTIVE
        )
        assert "authentication" not in {s.capability for s in updated.capabilities}

    def test_a_row_under_the_wrong_label_takes_the_source_that_holds_it(self):
        """The label is a fact code can find (#2367)."""
        row = _row("authentication", "Customers log in", "Kickoff call")

        statement = _stated(row)["authentication"]

        assert statement.source_label == DEFAULT_DESCRIPTION_LABEL

    def test_the_re_ask_names_the_field_of_a_key_outside_the_table(self):
        """The re-ask check refuses the key, so the node asks again."""
        answer = json.dumps({"capabilities": [_answer_row("teleport")]})

        errors = schema_errors(reading_schema(ACTIVE), [_answered(answer)])

        assert errors is not None
        assert "capabilities.0.capability" in errors
        assert "teleport" not in errors

    def test_each_key_of_the_table_passes_the_re_ask_check(self):
        answer = json.dumps(
            {"capabilities": [_answer_row(key) for key in CAPABILITIES]}
        )

        assert schema_errors(reading_schema(ACTIVE), [_answered(answer)]) is None

    def test_a_key_outside_the_table_passes_the_node_s_validation(self):
        """After the last re-ask, a wrong key does not end the job."""
        answer = json.dumps({"capabilities": [_answer_row("teleport")]})

        validate_schema(reading_schema(ACTIVE), answer)
        reading_schema(ACTIVE).model_validate_json(answer)

    def test_a_key_outside_the_table_is_dropped_with_a_warning(self, caplog):
        row = _row("teleport", "Customers log in")

        with caplog.at_level(logging.WARNING, logger="katra.capability_reader"):
            stated = _stated(_row("database", "orders are stored in Postgres"), row)

        assert "teleport" not in stated
        assert "database" in stated
        assert [record.getMessage() for record in caplog.records] == [
            "dropped capability row 1: its key is not in the capability table"
        ]

    def test_a_row_that_quotes_the_answers_is_dropped(self):
        """An answer writes its own capability; a row quoting it would look
        like one."""
        sources = SOURCES | {ANSWERS_LABEL: "Does it use OAuth? yes"}
        updated = with_stated_capabilities(
            valid_model(),
            CapabilityReading(capabilities=[_row("oauth", "yes", ANSWERS_LABEL)]),
            sources,
            ACTIVE,
        )
        assert "oauth" not in {s.capability for s in updated.capabilities}

    def test_a_label_in_another_spelling_is_the_job_s_own(self):
        label = DEFAULT_DESCRIPTION_LABEL.upper()
        stated = _stated(
            _row("authentication", "Customers log in to the web app", label)
        )
        assert stated["authentication"].source_label == DEFAULT_DESCRIPTION_LABEL

    def test_a_statement_always_wins(self):
        model = valid_model()
        answer = CapabilityStatement(
            capability="authentication",
            state="absent",
            source_excerpt="no",
            source_label=ANSWERS_LABEL,
            origin="answer",
        )
        model.capabilities.append(answer)
        stated = _stated(
            _row("authentication", "Customers log in to the web app"), model=model
        )
        assert stated["authentication"] == answer

    def test_a_second_row_for_one_capability_adds_nothing(self):
        stated = with_stated_capabilities(
            valid_model(),
            CapabilityReading(
                capabilities=[
                    _row("database", "orders are stored in Postgres"),
                    _row("database", "The web app runs on Cloud Run"),
                ]
            ),
            SOURCES,
            ACTIVE,
        )
        assert [s.capability for s in stated.capabilities] == ["database"]

    def test_the_schema_has_no_state_so_a_row_cannot_state_an_absence(self):
        row = reading_schema(ACTIVE).model_json_schema()["$defs"]["CapabilityRow"]
        assert "state" not in row["properties"]
        assert set(row["properties"]["capability"]["enum"]) == ACTIVE


class TestThePrompt:
    def test_the_prompt_templates_the_job_s_table_last(self):
        prompt = compose_capabilities_prompt(MarkdownLoader(REPO_ROOT / "prompts"))
        assert prompt.rstrip().endswith("{capability_table}")
        assert (
            prompt.replace("{input_text}", "").replace("{capability_table}", "")
        ).count("{") == 0

    def test_the_table_is_rendered_from_the_registry(self):
        table = render_capabilities(CAPABILITIES.keys())
        assert all(f"`{key}`" in table for key in CAPABILITIES)

    def test_a_key_a_statement_answers_is_not_asked(self):
        """#2362: the reader's row on a stated key would be dropped."""
        table = render_capabilities(CAPABILITIES.keys() - {"tls-use"})
        assert "`tls-use`:" not in table


class TestTheGraph:
    def _run(self, reading):
        pipeline, _ = scripted_pipeline(
            {
                "extract": emitted(valid_model()),
                graph.CAPABILITIES_NODE: json.dumps(reading),
            },
            entry=graph.ENTRY_HEAD_ONLY,
            frameworks=(READER,),
            capability_reader=True,
        )
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection((READER,)),
            ask_questions=True,
        )
        record.transition("running")
        visited: list[str] = []

        async def on_node(node: str) -> None:
            visited.append(node)

        outcome = asyncio.run(adk_runner(pipeline).run(record, on_node))
        return outcome, visited

    def test_a_paused_job_holds_the_capabilities_its_sources_state(self):
        outcome, visited = self._run(
            {
                "capabilities": [
                    {
                        "capability": "database",
                        "source_label": DEFAULT_DESCRIPTION_LABEL,
                        "quote": "orders are stored in Postgres",
                    },
                    {
                        "capability": "browser-frontend",
                        "source_label": DEFAULT_DESCRIPTION_LABEL,
                        "quote": "customers browse a catalogue",
                    },
                ]
            }
        )
        assert isinstance(outcome, PipelineAwaiting)
        stated = {s.capability: s for s in outcome.checkpoint.system_model.capabilities}
        assert stated["database"].origin == "reader"
        assert stated["browser-frontend"].origin == "field", (
            "its quote is not in the source, and a closed field named it"
        )
        assert stated["tls-use"].origin == "field", "a closed field named it first"
        assert visited.index(graph.CAPABILITIES_NODE) < visited.index(graph.STATED_NODE)

    def test_the_reader_is_asked_only_what_no_statement_answers(self):
        pipeline, models = scripted_pipeline(
            {
                "extract": emitted(valid_model()),
                graph.CAPABILITIES_NODE: json.dumps({"capabilities": []}),
            },
            entry=graph.ENTRY_HEAD_ONLY,
            frameworks=(READER,),
            capability_reader=True,
        )
        record = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="alice",
            sources=[Source.description(DESCRIPTION_TEXT)],
            frameworks=sample_selection((READER,)),
            ask_questions=True,
        )
        record.transition("running")

        async def on_node(node: str) -> None:
            del node

        asyncio.run(adk_runner(pipeline).run(record, on_node))

        (asked,) = models[graph.CAPABILITIES_NODE].seen
        assert "`tls-use`:" not in asked, "a closed field states it"
        assert "`database`:" in asked

    def test_a_reader_that_wrote_nothing_stops_the_job(self):
        """A completion with no text writes no key; the next node says so."""
        stated = graph._stated_node_func(graph_state.GraphKeys.of((READER,)), (READER,))
        with pytest.raises(graph.SilentNodeError, match="capability reader"):
            stated(valid_model().model_dump(mode="json"), FakeContext(), SOURCES)

    @pytest.mark.parametrize(
        "entry", [graph.ENTRY_PREPARE, graph.ENTRY_RESUME, graph.ENTRY_EXTRACT_ONLY]
    )
    def test_an_entry_that_passes_no_extracted_model_on_refuses_the_reader(self, entry):
        with pytest.raises(ValueError, match="capability reader"):
            scripted_pipeline(
                {}, entry=entry, frameworks=(READER,), capability_reader=True
            )

    @pytest.mark.skipif(not OTHERS, reason="every package reads capabilities")
    def test_a_selection_that_reads_no_capability_refuses_the_reader(self):
        with pytest.raises(ValueError, match="capabilities"):
            scripted_pipeline({}, frameworks=OTHERS, capability_reader=True)


class TestTheCost:
    def test_the_reader_counts_once_where_a_selection_reads_capabilities(self):
        reader = [FrameworkSelection(name=READER)]
        expected = (
            MAX_DIAGRAM_BATCHES + 2 + 1 + _lane_calls(READER) + 2 * MAX_CRITIC_BATCHES
        )
        assert llm_calls_for(reader, MAX_DIAGRAM_BATCHES, 1) == expected
        for name in OTHERS:
            selection = [FrameworkSelection(name=name)]
            assert llm_calls_for(selection, MAX_DIAGRAM_BATCHES, 1) == (
                MAX_DIAGRAM_BATCHES + 2 + _lane_calls(name) + 2 * MAX_CRITIC_BATCHES
            )


def _lane_calls(name: FrameworkName) -> int:
    """The most calls of every lane of one package."""
    package = PACKAGES[name]
    return len(package.lanes) * lane_calls(package)


#: The widest options of each package, so every rule of its table is read.
WIDEST_OPTIONS = {"asvs": {"level": 3}, "stride": {}}


def _stating(
    state: Literal["present", "absent"], keys: Iterable[str] = CAPABILITIES
) -> SystemModel:
    statements = [
        CapabilityStatement(
            capability=key,
            state=state,
            source_excerpt="x",
            source_label=DEFAULT_DESCRIPTION_LABEL,
            origin="reader",
        )
        for key in keys
    ]
    return valid_model().model_copy(update={"capabilities": statements})


def _decisions(name: FrameworkName, model: SystemModel) -> list[ApplicabilityEntry]:
    record = PACKAGES[name].record
    return record.applicability(
        RecordGraph.of_projected(model, None), WIDEST_OPTIONS[name]
    )


class TestCapabilityKeys:
    """Each package states the capabilities its rules read, and the hook agrees."""

    def test_the_options_table_names_every_package(self):
        assert set(WIDEST_OPTIONS) == set(TEXT_PACKAGES)

    @pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
    def test_a_package_with_no_keys_answers_alike_for_any_capability(self, name):
        if PACKAGES[name].record.capability_keys():
            pytest.skip(f"{name} reads capabilities")
        present = _decisions(name, _stating("present"))
        assert present == _decisions(name, _stating("absent"))

    @pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
    def test_each_key_a_package_states_moves_a_decision(self, name):
        keys = PACKAGES[name].record.capability_keys()
        assert keys <= CAPABILITIES.keys()
        still = sorted(
            key
            for key in keys
            if _decisions(name, _stating("present", (key,)))
            == _decisions(name, _stating("absent", (key,)))
        )
        assert still == []

    def test_a_pass_through_hook_reads_no_capability(self, monkeypatch):
        neutral = PACKAGES["stride"]
        base = neutral.record

        class PassThrough(base):
            @classmethod
            def applicability(cls, graph, options):
                return super().applicability(graph, options)

        packages = {
            **PACKAGES,
            "stride": dataclasses.replace(neutral, record=PassThrough),
        }
        monkeypatch.setattr(frameworks, "PACKAGES", MappingProxyType(packages))
        assert not frameworks.reads_capabilities(("stride",))
