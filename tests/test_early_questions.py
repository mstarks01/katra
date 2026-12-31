"""The open facts a paused job asks before its analysis (``QA-2026-09-26-03-E13``).

Held against the shared model for what is asked and in which order, against
the answer rules for what an answer to each may be, against the prior table
for a row per framework, and against the questions route for a paused job.
"""

from __future__ import annotations

import pytest

from evals.harness.bundle import stored_model
from evals.harness.paths import CORPUS_DIR
from katra import evidence
from katra.analysis import held_text
from katra.answer_forms import YES_NO, answer_choices, answer_form
from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import EARLY_RULES, passes_floor
from katra.candidates import generate_candidates
from katra.claims import UnknownRef
from katra.early_questions import (
    KIND_REASON,
    PRIOR_REASON,
    QUESTION_PRIOR,
    PriorRow,
    early_questions,
    element_type,
    reads,
)
from katra.fact_answers import FactAnswer, key_ref
from katra.fact_writes import check_fact_answers
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.open_facts import element_names, group_of, subject_labels
from katra.question_kinds import QUESTION_KINDS
from katra.system_model import (
    UNKNOWN,
    ZONE_ATTRIBUTE,
    Assumption,
    SystemModel,
    all_attribute_names,
    attribute_names,
    control_from_text,
)
from tests.factories import WEB_OWNER, valid_model
from tests.test_job_store import completed
from tests.test_open_facts import _graph
from tests.test_pause import held, waiting
from tests.test_webapp_questions import (  # noqa: F401
    seeded_client,
    served_questions,
    tiers,
)

STORE = "store:orders-db"
PROCESS = "process:web-app"


def _words(catalog):
    """The element names and the subject labels that a conflict reads."""
    graph = _graph(catalog)
    return element_names(graph), subject_labels(graph)


def prior_of(rates) -> dict[str, PriorRow]:
    """A STRIDE prior with these rates, and an empty row for every other package."""
    empty = PriorRow(record=None, runs=(), cases=0, rates={})
    return {
        name: PriorRow(record=None, runs=("test",), cases=1, rates=rates)
        if name == "stride"
        else empty
        for name in PACKAGES
    }


def top_band(question) -> int:
    """The band a capability is ordered by: its highest over its frameworks."""
    return max(band for _, band in question.framework_bands)


def keys(rates, model=None):
    asked = early_questions(
        RecordGraph.of_extracted(model or valid_model(), None),
        {"stride": {}},
        prior_of(rates),
    )
    return [question.key for question in asked]


class TestThePriorTable:
    def test_it_has_a_row_for_every_package(self):
        assert set(QUESTION_PRIOR) == set(PACKAGES)

    def test_every_rate_names_an_element_type_and_an_attribute_or_a_kind(self):
        types = {
            element_type(element.id_prefix) for element in valid_model().elements()
        }
        attributes = {
            name
            for element in valid_model().elements()
            for name in attribute_names(element)
        }
        for row in QUESTION_PRIOR.values():
            for kind, fields in row.rates.items():
                assert kind in types
                assert set(fields) <= attributes | set(QUESTION_KINDS)

    def test_a_row_that_counted_a_run_says_which(self):
        for row in QUESTION_PRIOR.values():
            assert bool(row.runs) == bool(row.rates) == bool(row.cases)


class TestWhatIsAsked:
    def test_an_unknown_attribute_is_asked_and_a_stated_one_is_not(self):
        asked = keys({"DataStore": {"encryption_at_rest": 1.0, "technology": 1.0}})
        assert asked == [(STORE, "encryption_at_rest", "", "", "", "")]

    def test_every_kind_the_prior_names_is_asked(self):
        asked = keys({"DataStore": {"audit-evidence": 1.0}})
        assert asked == [(STORE, "", "", "", "audit-evidence", "")]

    def test_a_zone_is_asked_only_where_the_service_inferred_it(self):
        rates = {"DataStore": {ZONE_ATTRIBUTE: 1.0}}
        assert keys(rates) == []
        model = valid_model()
        model.assumptions.append(
            Assumption(
                assumption="the store sits in the internal network",
                element_id=STORE,
                attribute=ZONE_ATTRIBUTE,
                basis="the sources are silent",
            )
        )
        assert keys(rates, model) == [(STORE, ZONE_ATTRIBUTE, "", "", "", "")]

    def test_a_qualified_unknown_is_asked(self):
        """The reading the evidence catalog uses, not an exact match (#1289, Q4)."""
        model = valid_model()
        model.get(STORE).encryption_at_rest = control_from_text(
            "unknown; the sources are silent"
        )
        asked = keys({"DataStore": {"encryption_at_rest": 1.0}}, model)
        assert asked == [(STORE, "encryption_at_rest", "", "", "", "")]

    def test_an_unknown_zone_is_asked_without_an_assumption(self):
        model = valid_model()
        model.get(STORE).trust_zone = "unknown"
        assert keys({"DataStore": {ZONE_ATTRIBUTE: 1.0}}, model) == [
            (STORE, ZONE_ATTRIBUTE, "", "", "", "")
        ]

    def test_a_framework_whose_row_counted_no_run_asks_only_capabilities(self):
        from dataclasses import replace

        empty = replace(QUESTION_PRIOR["asvs"], runs=(), cases=0, rates={})
        prior = {**QUESTION_PRIOR, "asvs": empty}
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"asvs": {"level": 1}}, prior
        )
        assert asked
        assert {question.kind for question in asked} == {"capability"}

    def test_the_asvs_row_asks_attributes_and_no_question_kind(self):
        """Counted from an ASVS sweep older than the question kinds (#1284)."""
        model = valid_model()
        for flow in model.data_flows:
            flow.authentication = control_from_text("unknown")
        asked = early_questions(
            RecordGraph.of_extracted(model, None), {"asvs": {"level": 1}}
        )
        assert QUESTION_PRIOR["asvs"].runs
        assert "attribute" in {question.kind for question in asked}
        assert "question" not in {question.kind for question in asked}


class TestTheOrder:
    def candidates_on(self, element_id):
        stride = PACKAGES["stride"]
        found = generate_candidates(
            RecordGraph.of_projected(valid_model(), None), stride.lanes, stride.rules
        )
        return [
            candidate
            for group in found.values()
            for candidate in group.candidates
            if element_id in candidate.element_ids
        ]

    def test_every_rule_that_fires_on_an_element_raises_its_score(self):
        """The floor reads the score, so each candidate keeps a question eligible."""
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of({"DataFlow": {"audit-evidence": 1.0}}),
        )
        assert {q.key[0]: q.score for q in asked} == {
            flow.id: 1 + len(self.candidates_on(flow.id))
            for flow in valid_model().data_flows
        }

    def test_only_a_rule_that_reads_the_fact_raises_its_rank(self):
        """A candidate that reads another fact of the element does not move
        the question up (ADR 0115). A rule reads a question kind where it
        names one of the kind's parts (ADR 0117)."""
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of(
                {
                    "DataFlow": {
                        "audit-evidence": 1.0,
                        "data-exposure": 1.0,
                        "authentication": 1.0,
                    }
                }
            ),
        )
        informed = {rule.rule_id: rule.informed_by for rule in PACKAGES["stride"].rules}
        unrelated = 0
        kinds_read = 0
        for question in asked:
            ref = key_ref(question.key)
            field = ref.attribute or ref.question
            assert field, "the prior names no zone, so each key names a field"
            found = self.candidates_on(ref.element_id)
            reading = [c for c in found if reads(c, informed[c.rule_id], field)]
            assert question.relevance == 1 + len(reading)
            unrelated += len(found) - len(reading)
            kinds_read += bool(ref.question and reading)
        assert unrelated, "the fixture holds candidates that read another fact"
        assert kinds_read, "a rule names a part of a kind asked about a flow"
        relevance = [q.relevance / q.decisions for q in asked]
        assert relevance == sorted(relevance, reverse=True)

    def test_a_question_says_which_rules_read_its_fact(self):
        (question,) = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of({"DataStore": {"encryption_at_rest": 1.0}}),
        )
        rules = {
            rule.effect
            for rule in PACKAGES["stride"].rules
            if rule.rule_id == "information-disclosure-store-at-rest-unverified"
        }
        assert set(question.reasons) == rules, "the owner reads the effect"

    def test_a_kind_no_rule_reads_names_what_an_answer_informs(self):
        """A rule that only names the element says nothing about this fact, so
        the kind's own reviewed scope words the reason (#2029 package 8)."""
        (question,) = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of({"DataStore": {"audit-evidence": 1.0}}),
        )
        covers = QUESTION_KINDS["audit-evidence"].covers
        store = valid_model().data_stores[0].name
        assert question.reasons == (KIND_REASON.format(covers=covers, element=store),)

    def test_an_attribute_no_rule_reads_gives_the_prior_as_its_reason(self):
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of({"DataFlow": {"operations": 1.0}}),
        )
        assert (PRIOR_REASON,) in [question.reasons for question in asked]


def test_the_framework_order_changes_no_question():
    """The reasons do not follow the framework selection order (#1289)."""
    model = valid_model()
    forward = early_questions(
        RecordGraph.of_extracted(model, None), {"stride": {}, "asvs": {"level": 2}}
    )
    backward = early_questions(
        RecordGraph.of_extracted(model, None), {"asvs": {"level": 2}, "stride": {}}
    )
    assert forward == backward
    at_rest = next(q for q in forward if q.key[1] == "encryption_at_rest")
    stride = {rule.effect for rule in PACKAGES["stride"].rules}
    assert set(at_rest.reasons) <= stride
    assert at_rest.frameworks == ("stride",)


CORPUS_MODELS = sorted(CORPUS_DIR.glob("*/model.json"))


@pytest.mark.parametrize("level", [1, 2, 3])
def test_an_idle_lane_leads_no_early_question(level):
    """At level 1 the logging and WebRTC lanes hold no requirement, so their
    agents are never called. The early list still scored their candidates and
    gave a logging rule's reason on 14 of 15 corpus models (#1289, B3). A
    reason is a rule's effect sentence, so no effect of an idle lane's rule
    may be one."""
    package = PACKAGES["asvs"]
    options = {"level": level}
    led = 0
    for path in CORPUS_MODELS:
        model = stored_model(path)
        idle = {
            lane
            for lane in package.lanes
            if package.record.idle(RecordGraph.of_projected(model, None), options, lane)
        }
        found = generate_candidates(
            RecordGraph.of_projected(model, None), package.lanes, package.rules
        )
        led += sum(len(found[lane].candidates) for lane in idle)
        idle_effects = {rule.effect for rule in package.rules if rule.lane in idle}
        asked = early_questions(
            RecordGraph.of_extracted(model, None), {"asvs": options}
        )
        assert not [q.key for q in asked if set(q.reasons) & idle_effects], path
    # The reproduction needs an idle lane whose rules fire; above level 1 the
    # corpus has none.
    assert led if level == 1 else led == 0


def test_a_question_names_every_framework_it_serves():
    model = valid_model()
    questions = early_questions(
        RecordGraph.of_extracted(model, None), {"stride": {}, "asvs": {"level": 2}}
    )
    shared = [q for q in questions if q.frameworks == ("asvs", "stride")]
    assert shared
    assert all(q.frameworks for q in questions)


def test_every_early_question_takes_an_answer_the_answer_rules_accept():
    """The early list and the answers route are two readers of one model."""
    model = valid_model()
    for question in early_questions(
        RecordGraph.of_extracted(model, None), {"stride": {}}
    ):
        form = question.form
        if form.facets:
            answer = FactAnswer(key=question.key, facets={form.facets[0].id: "yes"})
        else:
            value = form.choices[0] if form.choices else "stated by them"
            answer = FactAnswer(key=question.key, value=value)
        check_fact_answers([answer], model, None)


def test_every_early_question_takes_the_form_of_its_fact():
    """A capability question takes its form from the one builder too."""
    model = valid_model()
    questions = early_questions(
        RecordGraph.of_extracted(model, None), {"stride": {}, "asvs": {"level": 2}}
    )
    assert any(q.kind == "capability" for q in questions), "a positive check"
    for question in questions:
        form = answer_form(question.key, RecordGraph.of_projected(model, None))
        assert question.form == form
        assert question.to_json().items() >= form.to_json().items()


def test_the_shipped_prior_puts_an_unknown_attribute_near_the_top():
    asked = [
        question.key
        for question in early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"stride": {}}
        )
    ]
    assert asked[0][1] or asked[0][4]
    assert (STORE, "encryption_at_rest", "", "", "", "") in asked[:3]
    assert all(
        held_text(getattr(valid_model().get(key[0]), key[1])) == UNKNOWN
        for key in asked
        if key[1] and key[1] != ZONE_ATTRIBUTE
    )


class TestTheWebApp:
    def test_a_waiting_job_ranks_its_open_facts(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        body = client.get(f"/workspace/runs/{job}").json()["questions"]
        listed = early_questions(
            RecordGraph.of_extracted(valid_model(), store_catalog(store, job)),
            {"stride": {}},
        )
        eligible = [
            question
            for question in listed
            if passes_floor(question, listed) and question.kind != "capability"
        ]
        expected = eligible[: EARLY_RULES["field"].limit]
        # The route's row adds each choice's element name and the excerpt.
        assert [q["key"] for q in body["early_questions"]] == [
            list(q.key) for q in expected
        ]
        assert body["early_questions"]

    def test_a_finished_job_asks_nothing_early(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        job = completed(store, WEB_OWNER, ask_questions=True)
        body = served_questions(client, job)
        assert body["early_questions"] == []


def store_catalog(store, job):
    import asyncio

    record = asyncio.run(store.get(job))
    return record.checkpoint.assertions.catalog


class TestTheGroups:
    """A page asks each kind or attribute once, with a row per element (#1289)."""

    def test_every_kind_heading_names_no_element(self):
        for name in QUESTION_KINDS:
            _, heading = group_of(UnknownRef(element_id=PROCESS, question=name))
            assert "{" not in heading
            assert heading.endswith("?")

    def test_an_attribute_groups_by_its_name_and_asks_of_each_part(self):
        ref = UnknownRef(element_id=STORE, attribute="encryption_at_rest")
        assert group_of(ref) == (
            "encryption_at_rest",
            "Is the data in each store encrypted? If so, how?",
        )

    def test_an_attribute_with_no_worded_question_asks_of_each_part(self):
        ref = UnknownRef(element_id=STORE, attribute="trust_zone")
        assert group_of(ref) == (
            "trust_zone",
            "What is the trust boundary for each element?",
        )

    def test_each_question_carries_its_group_and_its_element(self):
        (question,) = early_questions(
            RecordGraph.of_extracted(valid_model(), None),
            {"stride": {}},
            prior_of({"DataStore": {"audit-evidence": 1.0}}),
        )
        assert question.group == "audit-evidence"
        assert question.element == valid_model().get(STORE).name

    def test_a_case_asks_few_groups_however_many_elements_it_holds(self):
        """About 18 groups on every corpus case, where the list held 60-126."""
        groups = {
            q.group
            for q in early_questions(
                RecordGraph.of_extracted(valid_model(), None), {"stride": {}}
            )
        }
        assert len(groups) <= len(QUESTION_KINDS) + len(all_attribute_names())


class TestTheChoiceKinds:
    def test_a_choice_kind_opens_with_a_verb_that_asks_whether(self):
        """The field follows the reviewed wording, so the two cannot drift.

        A kind that asks whether several things hold is answered in facets.
        """
        for name, kind in QUESTION_KINDS.items():
            asks_whether = kind.template.split()[0] in {"Are", "Can", "Does"}
            if kind.answer == "choice":
                assert asks_whether, name
            if asks_whether:
                assert kind.answer in {"choice", "facets"}, name

    def test_a_choice_kind_takes_yes_no_or_unknown(self):
        key = UnknownRef(element_id=STORE, question="stored-copy-integrity").key
        assert (
            answer_choices(key, RecordGraph.of_projected(valid_model(), None)) == YES_NO
        )
        for value in (*YES_NO, "unknown"):
            check_fact_answers([FactAnswer(key=key, value=value)], valid_model(), None)
        with pytest.raises(ValueError, match="not one of"):
            check_fact_answers(
                [FactAnswer(key=key, value="sometimes")], valid_model(), None
            )

    def test_a_faceted_kind_has_no_choices_of_its_own(self):
        key = UnknownRef(element_id=STORE, question="audit-evidence").key
        assert (
            answer_choices(key, RecordGraph.of_projected(valid_model(), None)) is None
        )


class TestCapabilityBands:
    """An ASVS job above level 1 dropped capability questions that settle a
    level 1 requirement, and kept ones that settle only level 2 (#1289)."""

    def question(self, score, band, kind="capability", framework="asvs"):
        from types import SimpleNamespace

        bands = ((framework, band),) if kind == "capability" else ()
        return SimpleNamespace(
            kind=kind, score=score, framework_bands=bands, conflict=None
        )

    def test_another_framework_s_bands_leave_this_one_s_floor_alone(self):
        """One framework's bands never decide another's floor (ADR 0071)."""
        one = self.question(1.0, 0, framework="asvs")
        listed = [
            one,
            self.question(5.0, 0, framework="asvs"),
            self.question(5.0, 0, framework="other"),
            self.question(5.0, -2, framework="other"),
        ]
        assert not passes_floor(one, listed)

    def test_the_top_band_passes_the_floor_where_bands_differ(self):
        top, low = self.question(1.0, 3), self.question(1.0, 2)
        listed = [top, low, self.question(5.0, 2)]
        assert passes_floor(top, listed)
        assert not passes_floor(low, listed)

    def test_one_band_leaves_the_floor_alone(self):
        one = self.question(1.0, 3)
        assert not passes_floor(one, [one, self.question(5.0, 3)])

    def test_a_field_question_is_held_to_its_floor(self):
        field = self.question(0.5, 0, kind="attribute")
        assert not passes_floor(field, [field, self.question(2.0, 0, kind="attribute")])

    def test_a_level_2_job_asks_level_1_capabilities_first(self):
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"asvs": {"level": 2}}
        )
        capabilities = [q for q in asked if q.kind == "capability"]
        roots = [q for q in capabilities if q.parent is None]
        assert {top_band(q) for q in capabilities} == {-1, 0}, (
            "a positive check: two bands"
        )
        assert [top_band(q) for q in roots] == sorted(
            map(top_band, roots), reverse=True
        )

    def test_a_level_1_job_has_one_band(self):
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"asvs": {"level": 1}}
        )
        assert {top_band(q) for q in asked if q.kind == "capability"} == {0}

    @pytest.mark.parametrize("level", [1, 2, 3])
    def test_every_parent_is_asked_before_its_children(self, level):
        asked = early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"asvs": {"level": level}}
        )
        order = [q.key for q in asked if q.kind == "capability"]
        for question in asked:
            if question.parent is not None:
                assert order.index(question.parent) < order.index(question.key)
        assert any(q.parent for q in asked), (
            "a positive check: some question has a parent"
        )


def test_a_field_question_ranks_by_its_relevance_per_choice():
    """Ranked by score alone, a STRIDE-only pause opened with facet tables, and
    ten choices completed 517 findings on the archive; per choice, 1,488
    (QA-2026-09-26-03-E33)."""
    fields = [
        q
        for q in early_questions(
            RecordGraph.of_extracted(valid_model(), None), {"stride": {}}
        )
        if q.kind != "capability"
    ]
    per_choice = [q.relevance / q.decisions for q in fields]
    assert per_choice == sorted(per_choice, reverse=True)
    assert len({q.decisions for q in fields}) > 1, "the fixture mixes costs"


def _with_interfaces(kind, *, protocols=None):
    """The shared model with every process presenting ``kind``, and every
    flow carrying ``protocols`` where it is given."""
    model = valid_model()
    for process in model.processes:
        process.interface_kind = kind
    if protocols is not None:
        for flow in model.data_flows:
            flow.protocol = protocols
    return model


def _paused(model, selection, answers=()):
    from katra.answer_state import question_set

    return question_set(
        model,
        None,
        selection,
        (),
        asks=True,
        waiting=True,
        answered=AnswerSet(facts=tuple(answers)),
        final=False,
        shown=(),
    )


LEVEL_2 = {"asvs": {"level": 2}}


class TestTheFrameworkGates:
    """A paused job reads each framework's precondition before it asks for it
    (#1542 F1, ADR 0067). A model whose processes are all ``non-web``
    refutes ASVS, so a pause asks no ASVS question. A model whose interfaces
    and protocols are unknown leaves ASVS undecidable, so a pause asks only
    what decides it, an ``interface_kind`` among them."""

    def test_a_refuted_framework_asks_nothing(self):
        asked = _paused(_with_interfaces("non-web"), LEVEL_2)
        assert dict(asked.gates) == {"asvs": "refuted"}
        assert asked.early == () and asked.held_back == ()
        assert asked.to_json()["framework_gates"] == {"asvs": "refuted"}

    def test_a_refuted_framework_leaves_the_other_frameworks_questions_as_they_are(
        self,
    ):
        model = _with_interfaces("non-web")
        both = _paused(model, {**LEVEL_2, "stride": {}})
        alone = _paused(model, {"stride": {}})
        assert [q.key for q in both.early] == [q.key for q in alone.early]
        assert all(q.frameworks == ("stride",) for q in both.early)
        assert dict(both.gates) == {"asvs": "refuted", "stride": "satisfied"}

    def test_an_undecidable_framework_asks_only_what_decides_it(self):
        model = _with_interfaces("unknown", protocols="unknown")
        asked = _paused(model, LEVEL_2)
        assert dict(asked.gates) == {"asvs": "undecidable"}
        assert [(q.key, q.gates) for q in asked.early] == [
            (
                UnknownRef(element_id=process.id, attribute="interface_kind").key,
                ("asvs",),
            )
            for process in model.processes
        ]
        [gate] = asked.early
        assert gate.form.choices == ("web", "non-web")
        asvs = PACKAGES["asvs"].display_name
        assert gate.reasons == (
            f"Whether the {asvs} analysis runs depends on this fact.",
        )

    def test_the_questions_that_decide_a_framework_come_before_the_others(self):
        model = _with_interfaces("unknown", protocols="unknown")
        asked = _paused(model, {**LEVEL_2, "stride": {}})
        gated = [bool(q.gates) for q in asked.early]
        assert gated[0] and not any(gated[1:]), (
            "the gate question comes first, and stride asks after it"
        )

    @pytest.mark.parametrize(
        ("answer", "state"), [("web", "satisfied"), ("non-web", "refuted")]
    )
    def test_the_offered_question_decides_the_gate_prepare_reads(self, answer, state):
        """The answer is written where the precondition reads, as the resumed
        job's ``prepare`` reads it: through the one writer of answers into a
        run, and the gate it runs."""
        from katra.frameworks import PACKAGES, run_precondition
        from katra.graph_state import STATE_VALID_MODEL
        from katra.pipeline import answered_state

        model = _with_interfaces("unknown", protocols="unknown")
        asked = _paused(model, LEVEL_2)
        facts = [FactAnswer(key=q.key, value=answer) for q in asked.early]
        admitted = asked.admit(
            sources=(),
            earlier=NO_ANSWERS,
            given=SentAnswers(facts=tuple(facts)),
            save=True,
        )
        after = _paused(model, LEVEL_2, admitted.answers.facts)
        seeded = SystemModel.model_validate(
            answered_state(model, [], admitted.answers.facts)[STATE_VALID_MODEL]
        )
        assert (
            run_precondition(PACKAGES["asvs"], RecordGraph.of_projected(seeded, None))
            == state
        )
        assert dict(after.gates) == {"asvs": state}
        capabilities = [q for q in after.early if q.kind == "capability"]
        assert bool(capabilities) == (state == "satisfied")
        assert [q.key for q, _ in after.answered_early] == [q.key for q in asked.early]

    def test_an_undecidable_framework_lists_what_it_would_ask_as_waiting_on_the_gate(
        self,
    ):
        """The gate question is the list; the framework's own questions wait
        under ``gate-undecided``, at or above the floor, so a page can say
        what a gate answer unlocks (ADR 0078)."""
        from katra.answer_state import passes_floor

        model = _with_interfaces("unknown", protocols="unknown")
        asked = _paused(model, LEVEL_2)
        assert [q.gates for q in asked.early] == [("asvs",)]
        waiting = [q for q, reason in asked.blocked if reason == "gate-undecided"]
        assert waiting and len(waiting) == len(asked.blocked)
        assert all(q.frameworks == ("asvs",) and not q.gates for q in waiting)
        would = early_questions(
            RecordGraph.of_extracted(model, None), LEVEL_2, assume=["asvs"]
        )
        assert all(passes_floor(q, would) for q in waiting)
        assert asked.summary.blocked == len(waiting)
        assert asked.to_json()["early_blocked"][0]["reason"] == "gate-undecided"
        # Once an answer satisfies the gate, the same questions are listed.
        web = _paused(
            model, LEVEL_2, [FactAnswer(key=q.key, value="web") for q in asked.early]
        )
        listed = {q.key for q in (*web.early, *web.held_back)} | {
            q.key for q, _ in web.blocked
        }
        assert {q.key for q in waiting} <= listed

    def test_an_unknown_answer_leaves_the_framework_undecidable_and_asks_no_more(
        self,
    ):
        model = _with_interfaces("unknown", protocols="unknown")
        asked = _paused(model, LEVEL_2)
        unknown = [FactAnswer(key=q.key, value="unknown") for q in asked.early]
        after = _paused(model, LEVEL_2, unknown)
        assert dict(after.gates) == {"asvs": "undecidable"}
        assert after.early == () and after.done

    def test_a_gate_answer_counts_toward_no_kinds_limit(self, monkeypatch):
        """Once an answer satisfies the gate, the list holds the questions a
        model that stated the interface would hold. Under a field limit of two,
        one earlier field answer leaves one place, which a counted gate answer
        would take."""
        from katra import answer_state
        from katra.answer_state import EarlyRule

        monkeypatch.setitem(answer_state.EARLY_RULES, "field", EarlyRule(1.0, 2))
        selection = {**LEVEL_2, "stride": {}}
        model = _with_interfaces("unknown", protocols="unknown")
        filler = [FactAnswer(key=("", "", "", "subject 0", "", ""), value="unknown")]
        gates = [
            FactAnswer(key=q.key, value="web")
            for q in _paused(model, selection).early
            if q.gates
        ]
        after = _paused(model, selection, [*filler, *gates])
        stated = _paused(
            _with_interfaces("web", protocols="unknown"), selection, filler
        )
        fields = [q for q in after.early if q.kind != "capability"]
        assert len(fields) == 1, "a positive check: one place is left"
        assert [q.key for q in after.early] == [q.key for q in stated.early]

    def test_a_framework_whose_precondition_is_total_asks_no_gate_question(self):
        for case in sorted(CORPUS_DIR.iterdir()):
            model = stored_model(case / "model.json")
            asked = early_questions(
                RecordGraph.of_extracted(model, None), {"stride": {}}
            )
            assert not any(q.gates for q in asked), case.name

    def test_a_model_with_no_process_asks_each_flow_that_states_no_protocol(self):
        from katra.frameworks.asvs.rules import asvs_precondition_facts

        model = valid_model()
        flows = model.model_copy(update={"processes": []})
        for flow in flows.data_flows:
            flow.protocol = "unknown"
        assert asvs_precondition_facts(RecordGraph.of_projected(flows, None)) == tuple(
            UnknownRef(element_id=flow.id, attribute="protocol")
            for flow in flows.data_flows
        )


class TestTheListIsKept:
    """A list is built once for its content, and a changed answer builds a new
    one (ADR 0078)."""

    def test_the_same_content_gives_the_same_list_object(self):
        first = early_questions(RecordGraph.of_extracted(valid_model(), None), LEVEL_2)
        assert (
            early_questions(RecordGraph.of_extracted(valid_model(), None), LEVEL_2)
            is first
        )
        assert (
            early_questions(
                RecordGraph.of_extracted(valid_model(), None), {"asvs": {"level": 1}}
            )
            is not first
        )

    def test_an_answer_written_in_gives_a_new_list(self):
        from katra.fact_writes import answered_model

        before = early_questions(RecordGraph.of_extracted(valid_model(), None), LEVEL_2)
        capability = next(q for q in before if q.kind == "capability")
        answered = answered_model(
            valid_model(), [FactAnswer(key=capability.key, value="no")]
        )
        after = early_questions(RecordGraph.of_extracted(answered, None), LEVEL_2)
        assert after is not before
        assert capability.key not in {q.key for q in after}

    def test_a_kept_list_reads_no_projection(self, monkeypatch):
        """A list kept for the record of a graph reads no projection, so a
        read of a waiting job that changes no answer projects nothing for it."""
        checkpoint = held()
        early_questions(checkpoint.graph(), LEVEL_2)
        projected = []
        project = evidence.prepared_view
        monkeypatch.setattr(
            evidence,
            "prepared_view",
            lambda *given: projected.append(given) or project(*given),
        )

        early_questions(checkpoint.graph(), LEVEL_2)

        assert projected == []

    def test_a_graph_of_another_model_than_the_extracted_record_is_refused(self):
        """The key holds the texts of the record, which decide the list only
        for a graph that ``RecordGraph.of_extracted`` gives."""
        checkpoint = held()
        given = RecordGraph.of_projected(
            checkpoint.system_model, checkpoint.assertion_catalog
        )

        with pytest.raises(ValueError, match="extracted record"):
            early_questions(given, LEVEL_2)


def said(found):
    """Each value of a conflict as its label and its Sources with their quotes."""
    return [
        (each.label, [(statement.source, statement.quote) for statement in each.said])
        for each in found.values
    ]


def value_ids(found):
    return tuple(each.value for each in found.values)


class TestAConflictIsAskedFirst:
    """A field that two Sources state differently is asked with each value, its
    Source and its quote, before each field question with no conflict
    (ADR 0163)."""

    def asked(self, rates):
        from tests.test_reading_rows import WEB_APP, membership, record

        model = valid_model()
        model.get(PROCESS).trust_zone = UNKNOWN
        catalog = record(
            membership(PROCESS, "Internet", "Description", WEB_APP)
        ).catalog
        return early_questions(
            RecordGraph.of_extracted(model, catalog),
            {"stride": {}},
            prior_of(rates),
            readings={"Whiteboard"},
        )

    def zone(self, asked):
        key = UnknownRef(element_id=PROCESS, attribute=ZONE_ATTRIBUTE).key
        return next(question for question in asked if question.key == key)

    def test_the_question_carries_each_value_its_source_and_its_quote(self):
        question = self.zone(self.asked({"Process": {"trust_zone": 1.0}}))

        assert question.conflict is not None
        assert question.conflict.to_json() == {
            "lead": "Your sources state this differently.",
            "question": "Which trust boundary does Web App run in?",
            "values": [
                {
                    "value": "boundary:internal-network",
                    "label": "Internal Network",
                    "said": [{"source": "Whiteboard", "quote": None}],
                },
                {
                    "value": "boundary:internet",
                    "label": "Internet",
                    "said": [
                        {
                            "source": "Description",
                            "quote": "The web app runs in the internet zone.",
                        }
                    ],
                },
            ],
            "reading_words": "the confirmed diagram reading",
            "note": None,
            "compared": True,
        }

    def test_the_values_come_first_among_the_choices(self):
        question = self.zone(self.asked({"Process": {"trust_zone": 1.0}}))

        assert question.form.choices == (
            "boundary:internal-network",
            "boundary:internet",
        )

    def test_a_conflict_question_comes_before_a_more_relevant_field(self):
        asked = self.asked(
            {"Process": {"trust_zone": 0.01}, "DataStore": {"encryption_at_rest": 5.0}}
        )
        fields = [question.key for question in asked if question.kind == "attribute"]

        assert fields[0] == self.zone(asked).key
        assert len(fields) > 1

    def test_an_answer_settles_the_zone_and_the_list_asks_it_no_more(self):
        from katra.assertions import disputed
        from katra.fact_writes import answered_model
        from katra.links import apply_answers
        from tests.test_reading_rows import WEB_APP, membership, record

        model = valid_model()
        model.get(PROCESS).trust_zone = UNKNOWN
        key = UnknownRef(element_id=PROCESS, attribute=ZONE_ATTRIBUTE).key
        answer = FactAnswer(key=key, value="boundary:internet")
        view = answered_model(model, [answer])
        catalog, _ = apply_answers(
            record(membership(PROCESS, "Internet", "Description", WEB_APP)).catalog,
            view,
            [],
            [answer],
        )
        rates = prior_of({"Process": {"trust_zone": 1.0}})

        assert view.get(PROCESS).trust_zone == "boundary:internet"
        assert disputed(catalog) == ()
        assert key not in [
            question.key
            for question in early_questions(
                RecordGraph.of_extracted(view, catalog), {"stride": {}}, rates
            )
        ]

    def test_a_pass_row_that_quotes_the_reading_shows_its_quote(self):
        """Only a row of the ``origin`` ``reading`` shows the reading's words in
        place of its quote, whatever Source a pass row quotes."""
        from katra.assertions import AssertionProposal, QuoteProposal
        from katra.early_questions import source_conflicts
        from tests.test_reading_rows import ORDERS_DB, record

        def classified(value, label, quote):
            return AssertionProposal(
                subject_type="component",
                subject=STORE,
                predicate="data-classification",
                value=value,
                basis="stated",
                quotes=[QuoteProposal(source_label=label, quote=quote)],
            )

        catalog = record(
            classified("confidential", "Whiteboard", 'n2[("Orders DB")]'),
            classified("public", "Description", ORDERS_DB),
        ).catalog
        key = UnknownRef(element_id=STORE, attribute="data_classification").key
        found = source_conflicts(_graph(catalog), *_words(catalog), {"Whiteboard"})[key]

        assert said(found) == [
            ("confidential", [("Whiteboard", 'n2[("Orders DB")]')]),
            ("public", [("Description", ORDERS_DB)]),
        ]

    def test_each_reading_that_agrees_shows_the_reading_words(self):
        from katra.assertions import AssertionRecord, CatalogProposal
        from katra.early_questions import source_conflicts
        from tests.factories import reading_source
        from tests.test_reading_rows import DESCRIPTION, WEB_APP, membership

        drawn = [reading_source("Whiteboard"), reading_source("Photo")]
        catalog = AssertionRecord.of(
            CatalogProposal(
                assertions=[membership(PROCESS, "Internet", "Description", WEB_APP)]
            ),
            valid_model(),
            {"Description": DESCRIPTION} | {each.label: each.text for each in drawn},
            readings={each.label: each.reading.dfd for each in drawn if each.reading},
        ).catalog
        key = UnknownRef(element_id=PROCESS, attribute=ZONE_ATTRIBUTE).key
        found = source_conflicts(
            _graph(catalog), *_words(catalog), {"Whiteboard", "Photo"}
        )[key]

        assert said(found) == [
            ("Internal Network", [("Photo", None), ("Whiteboard", None)]),
            ("Internet", [("Description", WEB_APP)]),
        ]

    def cross(self, *values):
        """A flow whose sign-in rows disagree: ``authentication-mechanism`` at
        each of ``values``, and a presented session cookie."""
        from katra.assertions import AssertionCatalog
        from tests.test_assertions import FLOW, TestTheProjection, subjects

        rows = TestTheProjection()
        return AssertionCatalog(
            subjects=subjects(
                (FLOW, "interaction", "place order"),
                ("credential:session-cookie", "credential", "session cookie"),
            ),
            entries=[
                *(
                    rows.row(predicate="authentication-mechanism", value=value)
                    for value in values
                ),
                rows.row(
                    predicate="credential-presented",
                    value="credential:session-cookie",
                ),
            ],
        )

    def test_a_cross_conflict_lists_the_value_of_each_predicate(self):
        """Both sides of a ``CROSS_CONFLICTS`` pair reach one field, so the
        field lists a value of each, and a credential reads as its label."""
        from katra.assertions import ABSENT
        from katra.early_questions import source_conflicts
        from tests.test_assertions import SOURCE_LABEL

        catalog = self.cross(ABSENT)
        (found,) = source_conflicts(
            _graph(catalog), {}, _words(catalog)[1], ()
        ).values()

        assert value_ids(found) == (ABSENT, "credential:session-cookie")
        assert said(found) == [
            (ABSENT, [(SOURCE_LABEL, "Shoppers sign in")]),
            ("session cookie", [(SOURCE_LABEL, "Shoppers sign in")]),
        ]

    def test_a_field_lists_each_value_that_its_conflicts_dispute(self):
        """A cross conflict and a plain conflict that reach one field give one
        field, with every disputed value."""
        from katra.assertions import ABSENT
        from katra.early_questions import source_conflicts

        catalog = self.cross(ABSENT, "password")
        (found,) = source_conflicts(
            _graph(catalog), {}, _words(catalog)[1], ()
        ).values()

        assert value_ids(found) == (ABSENT, "credential:session-cookie", "password")
        assert [label for label, _ in said(found)] == [
            ABSENT,
            "session cookie",
            "password",
        ]

    def test_two_spellings_of_one_value_are_one_value_of_the_field(self):
        """The field lists the value once, in the text of its first row, with
        the quote of each row."""
        from katra.assertions import ABSENT
        from katra.early_questions import source_conflicts

        catalog = self.cross(ABSENT, "Password", "password")
        (found,) = source_conflicts(
            _graph(catalog), {}, _words(catalog)[1], ()
        ).values()

        assert value_ids(found) == ("Password", ABSENT, "credential:session-cookie")
        assert len(found.values[0].said) == 2

    def test_a_repaired_boundary_carries_the_reading_zone_to_the_question(self):
        """A model that adds the trust boundary the reading names, and leaves
        the element ``unknown`` for a conflict, passes the gate, and the zone
        of the reading reaches the question beside the other Source's zone."""
        from katra.assertions import AssertionRecord, CatalogProposal
        from katra.validation import validate
        from tests.factories import reading_source
        from tests.test_reading_rows import membership

        customer = "entity:customer"
        said_inside = "The customer connects from the internal network."
        drawn = reading_source("Whiteboard")
        assert drawn.reading is not None
        model = valid_model()
        model.get(customer).trust_zone = UNKNOWN
        sources = {"Description": said_inside, drawn.label: drawn.text}
        readings = {drawn.label: drawn.reading.dfd}
        issues = validate(model, sources=sources, diagrams=readings)
        assert [issue for issue in issues if issue.is_diagram] == []
        catalog = AssertionRecord.of(
            CatalogProposal(
                assertions=[
                    membership(customer, "Internal Network", "Description", said_inside)
                ]
            ),
            model,
            sources,
            readings=readings,
        ).catalog
        asked = early_questions(
            RecordGraph.of_extracted(model, catalog),
            {"stride": {}},
            readings={"Whiteboard"},
        )
        key = UnknownRef(element_id=customer, attribute=ZONE_ATTRIBUTE).key
        (question,) = [question for question in asked if question.key == key]

        assert question.conflict is not None
        assert value_ids(question.conflict) == (
            "boundary:internal-network",
            "boundary:internet",
        )

    def test_a_conflict_needs_no_prior_rate_and_passes_the_floor(self):
        """The prior names no zone here, and a conflict is asked all the same,
        for each framework the job runs, over the floor."""
        question = self.zone(self.asked({}))

        assert question.frameworks == ("stride",)
        assert passes_floor(question, [question])

    @pytest.mark.parametrize(
        ("frameworks", "element"),
        [
            ({"asvs": {"level": 1}}, STORE),
            ({"stride": {}}, STORE),
            ({"stride": {}, "asvs": {"level": 1}}, PROCESS),
            ({"stride": {}, "asvs": {"level": 1}}, STORE),
        ],
        ids=["asvs-store", "stride-store", "both-process", "both-store"],
    )
    def test_a_conflict_is_asked_for_each_framework_the_job_runs(
        self, frameworks, element
    ):
        """With the shipped prior, a zone conflict is asked for each framework
        the job runs, whether a prior rate names the zone or not, and it passes
        the floor."""
        from tests.test_reading_rows import ORDERS_DB, WEB_APP, membership, record

        model = valid_model()
        model.get(element).trust_zone = UNKNOWN
        quote = WEB_APP if element == PROCESS else ORDERS_DB
        catalog = record(membership(element, "Internet", "Description", quote)).catalog
        asked = early_questions(
            RecordGraph.of_extracted(model, catalog),
            frameworks,
            readings={"Whiteboard"},
        )
        key = UnknownRef(element_id=element, attribute=ZONE_ATTRIBUTE).key
        (question,) = [question for question in asked if question.key == key]

        assert question.conflict is not None
        assert question.frameworks == tuple(sorted(frameworks))
        assert question.reasons
        assert passes_floor(question, asked)

    @pytest.mark.parametrize(
        ("frameworks", "unread"),
        [({"stride": {}}, False), ({"asvs": {"level": 1}}, True)],
    )
    def test_a_conflict_with_no_rate_gives_the_effects_of_the_rules_that_read_it(
        self, frameworks, unread
    ):
        """No prior rate names a data store's zone. Where a rule reads the
        zone, the question gives that rule's effect; where none does, it gives
        :data:`~katra.early_questions.CONFLICT_REASON`."""
        from katra.early_questions import CONFLICT_REASON
        from tests.test_reading_rows import ORDERS_DB, membership, record

        model = valid_model()
        model.get(STORE).trust_zone = UNKNOWN
        catalog = record(
            membership(STORE, "Internet", "Description", ORDERS_DB)
        ).catalog
        asked = early_questions(
            RecordGraph.of_extracted(model, catalog),
            frameworks,
            readings={"Whiteboard"},
        )
        key = UnknownRef(element_id=STORE, attribute=ZONE_ATTRIBUTE).key
        (question,) = [question for question in asked if question.key == key]

        rules = {rule.rule_id: rule for rule in PACKAGES["stride"].rules}
        read_by = (
            "tampering-unprotected-transit-crossing",
            "elevation-of-privilege-inbound-from-exposed-process",
        )
        expected = (
            (CONFLICT_REASON,)
            if unread
            else tuple(rules[rule_id].effect for rule_id in read_by)
        )
        assert question.reasons == expected

    def test_a_conflict_under_the_floor_rate_passes_the_floor(self):
        asked = self.asked({"Process": {"trust_zone": 0.01}})
        question = self.zone(asked)

        assert question.score < EARLY_RULES["field"].floor
        assert passes_floor(question, asked)

    @pytest.mark.parametrize("value", ["none", "password"])
    def test_an_answer_settles_both_sides_of_a_cross_conflict(self, value):
        """Both predicates of this pair project into the field, so an answer to
        the field supersedes the row that disagrees with it, on either side, and
        the conflict does not come back. A pair with a predicate that is not
        behind the field keeps its conflict:
        ``tests/test_cross_predicate_conflicts.py`` holds that."""
        from katra.assertions import ABSENT, conflicts, disputed
        from katra.fact_writes import answered_model
        from katra.links import apply_answers
        from tests.test_assertions import FLOW, gate_model

        model = gate_model()
        answer = FactAnswer(
            key=UnknownRef(element_id=FLOW, attribute="authentication").key,
            value=value,
        )
        view = answered_model(model, [answer])
        catalog, _ = apply_answers(self.cross(ABSENT), view, [], [answer])

        assert conflicts(catalog) == ()
        assert disputed(catalog) == ()

    def test_a_field_with_no_conflict_carries_none(self):
        asked = self.asked(
            {"Process": {"trust_zone": 1.0}, "DataStore": {"encryption_at_rest": 5.0}}
        )
        assert [
            question.conflict for question in asked if question.key[0] == STORE
        ] == [None]


class TestAJobWithNoRowsComparesNoSources:
    """With ``KATRA_ASSERTIONS`` off, no rows exist, so a zone that a reading
    places is an ordinary open-fact question, and the page says the
    deployment does not compare sources (ADR 0162)."""

    def listed(self, readings):
        from katra.answer_state import question_set
        from tests.factories import valid_reading

        model = valid_model()
        model.get(PROCESS).trust_zone = UNKNOWN
        asked = question_set(
            model,
            None,
            {"stride": {}},
            [],
            asks=True,
            waiting=True,
            answered=AnswerSet(),
            final=False,
            shown=[],
            readings={"Whiteboard": valid_reading()} if readings else {},
        )
        key = UnknownRef(element_id=PROCESS, attribute=ZONE_ATTRIBUTE).key
        served = asked.to_json()
        return next(
            row
            for name in ("early_questions", "early_below_floor")
            for row in served[name]
            if tuple(row["key"]) == key
        )

    def test_a_zone_a_reading_places_says_so(self):
        assert self.listed(readings=True)["conflict"] == {
            "lead": None,
            "question": "Which trust boundary does Web App run in?",
            "values": [],
            "reading_words": "the confirmed diagram reading",
            "note": (
                "This deployment does not compare sources, so their values are"
                " not shown."
            ),
            "compared": False,
        }

    def test_a_job_with_no_reading_says_nothing(self):
        assert self.listed(readings=False)["conflict"] is None


def test_the_zone_that_a_path_lead_reads_counts_for_its_question():
    """A lead about a path through an element with no trust boundary reads the
    trust boundary of that element, so the question about it comes first where
    each such lead reads it."""
    model = stored_model(CORPUS_DIR / "22-multihomed-firewall" / "model.json")
    graph = RecordGraph.of_extracted(model, None)
    first, *_ = early_questions(graph, {"stride": {}})
    ref = key_ref(first.key)
    assert (ref.element_id, ref.attribute) == ("process:firewall", "trust_zone")
