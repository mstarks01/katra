"""What a submission's fact answers may name, and how long a line they may write.

The tests pin three rules: an answer at the documented limit resumes the job,
two spellings of one fact merge to one answer, and the service refuses an
answer to a question it did not ask.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from itertools import pairwise
from types import SimpleNamespace
from typing import get_args
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from katra.answer_forms import answer_choices, answer_form, answer_limit
from katra.answer_sets import NO_ANSWERS, AnswerSet, SentAnswers
from katra.answer_state import question_set
from katra.assertions import (
    GRAPH_BOUND,
    REGISTRY,
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Subject,
    assertion_id,
    catalog_issues,
)
from katra.capabilities import lineage
from katra.claims import _KIND_ORDER, UnknownRef, Verdict
from katra.early_questions import early_questions
from katra.fact_answers import (
    MAX_DETAIL_CHARS,
    FactAnswer,
    FactKind,
    answered_keys,
    composed_answers,
    fact_kind,
    fact_line,
    key_ref,
)
from katra.fact_writes import check_fact_answers
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint, JobRecord
from katra.links import (
    LinkAnswer,
    NoCatalogError,
    apply_answers,
    check_answers,
    merged_facts,
)
from katra.open_facts import open_attribute
from katra.question_kinds import QUESTION_KINDS
from katra.scopes import SCOPE_RULE_VERSION
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    EXCERPT_MAX_CHARS,
    ElementControl,
    SystemModel,
    attribute_names,
)
from tests import test_webapp
from tests.factories import (
    WEB_OWNER,
    refused_projections,
    sample_report,
    sample_selection,
    sample_threat,
    valid_model,
)
from tests.test_api import FailingRunner, RejectingRunner
from tests.test_api import admit as admit_job
from tests.test_contradicted_answers import LOGIN
from tests.test_pause import held, waiting
from tests.test_projection_record import stored
from tests.test_questions import DESCRIPTION, resume
from tests.test_webapp import SAME_ORIGIN
from tests.test_webapp_questions import (
    asking_report,
    ran,
    seeded_client,
    served_questions,
)

#: The shipped tier config, as the webapp tests build it.
tiers = test_webapp.tiers

FLOW = valid_model().data_flows[1].id


def answer(client, run_id: str, body: dict):
    """The web app's answer route, posted as the page posts it."""
    return client.post(f"/answer/{run_id}", json=body, headers=SAME_ORIGIN)


def open_description():
    model = valid_model()
    model.data_flows[1].data_description = "unknown"
    return model


def widest(key, model, *, over=0):
    """The longest answer to ``key`` that the check admits, ``over`` characters
    longer, with the longest detail beside it."""
    value = "x" * (answer_limit(key, RecordGraph.of_projected(model, None)) + over)
    return FactAnswer(key=key, value=value, detail="d" * MAX_DETAIL_CHARS)


@pytest.mark.parametrize(
    "key",
    [
        ("", "", "", "who rotates the signing keys?", "", ""),
        ("", "", "", "s" * 300, "", ""),
        (FLOW, "data_description", "", "", "", ""),
    ],
    ids=["subject", "longest-subject", "attribute"],
)
class TestTheLineAnAnswerWrites:
    def test_the_longest_admitted_line_builds_its_span(self, key):
        """An answer at the limit, with the longest detail, writes the longest
        line that a span quotes, and builds its span.
        """
        model = open_description()
        answer = widest(key, model)
        assert len(fact_line(answer)) == EXCERPT_MAX_CHARS
        check_fact_answers([answer], model, None)
        apply_answers(AssertionCatalog(subjects=[], entries=[]), model, [], [answer])

    def test_one_character_more_is_refused_before_admission(self, key):
        model = open_description()
        with pytest.raises(ValueError, match="may hold"):
            check_fact_answers([widest(key, model, over=1)], model, None)


def _admits_text(model, key):
    try:
        check_fact_answers([FactAnswer(key=key, value="x")], model, None)
    except ValueError:
        return False
    return True


def _free_text_facts():
    """Every attribute of the model that takes an answer in text, opened."""
    for element in valid_model().elements():
        for attribute in attribute_names(element):
            model = valid_model()
            opened = model.get(element.id)
            value = getattr(opened, attribute)
            if isinstance(value, ElementControl):
                setattr(opened, attribute, ElementControl(state="unknown"))
            elif not isinstance(value, str):
                continue
            else:
                try:
                    setattr(opened, attribute, "unknown")
                except ValidationError:
                    # A closed field that takes no "unknown" takes no text.
                    continue
            key = (element.id, attribute, "", "", "", "")
            if not answer_choices(
                key, RecordGraph.of_projected(model, None)
            ) and _admits_text(model, key):
                yield pytest.param(model, key, id=f"{element.id}.{attribute}")
    subject = ("", "", "", "who rotates the signing keys?", "", "")
    yield pytest.param(valid_model(), subject, id="subject")


@pytest.mark.parametrize(("model", "key"), list(_free_text_facts()))
def test_the_limit_a_page_shows_is_the_limit_the_check_admits(model, key):
    """A text box took 1,000 characters where the field held 200 (#1289).

    The page's limit and the admission check are two readers of one bound,
    so each is asked at the limit and one character over it.
    """
    limit = answer_limit(key, RecordGraph.of_projected(model, None))
    check_fact_answers([FactAnswer(key=key, value="x" * limit)], model, None)
    with pytest.raises((ValueError, ValidationError)):
        check_fact_answers([FactAnswer(key=key, value="x" * (limit + 1))], model, None)


@pytest.mark.parametrize(("model", "key"), list(_free_text_facts()))
def test_the_longest_detail_fits_beside_an_answer_at_the_limit(model, key):
    """The limit a page shows leaves room in the line for any detail."""
    limit = answer_limit(key, RecordGraph.of_projected(model, None))
    answer = FactAnswer(key=key, value="x" * limit, detail="d" * MAX_DETAIL_CHARS)
    check_fact_answers([answer], model, None)


def test_a_subject_longer_than_a_reference_holds_is_refused():
    with pytest.raises(ValidationError):
        FactAnswer(key=("", "", "", "s" * 301, ""), value="yes")


class TestOneFactHasOneSpelling:
    @pytest.mark.parametrize(
        ("sent", "kept"),
        [
            (
                (FLOW, "", " ", " ", "code-execution", ""),
                (FLOW, "", "", "", "code-execution", ""),
            ),
            ((FLOW, "exposure", " ", "", "", ""), (FLOW, "exposure", "", "", "", "")),
            (("", "", "", "who?", "", ""), ("", "", "", "who?", "", "")),
            (("", "", " ", "", "", "oauth"), ("", "", "", "", "", "oauth")),
        ],
        ids=["question", "attribute", "subject", "capability"],
    )
    def test_a_part_the_spelling_does_not_read_is_blank(self, sent, kept):
        assert FactAnswer(key=sent, value="yes").key == kept

    def test_two_spellings_of_one_fact_merge_to_one_answer(self):
        """Two spellings of one fact give one answer, so a lane prompt carries
        one line."""
        first = FactAnswer(key=(FLOW, "", "", "", "code-execution", ""), value="yes")
        second = FactAnswer(key=(FLOW, "", " ", "", "code-execution", ""), value="no")
        assert merged_facts([first], [second]) == [second]

    def test_a_later_facet_answer_keeps_the_earlier_facets(self):
        """A size answer in the second save keeps the rate answer of the first
        (#1289, F2)."""
        key = (FLOW, "", "", "", "capacity-limits", "")
        rate = FactAnswer(key=key, facets={"rate": "yes"})
        size = FactAnswer(key=key, facets={"size": "yes"})
        both = FactAnswer(key=key, facets={"rate": "yes", "size": "yes"})

        assert merged_facts([rate], [size]) == [both]
        assert merged_facts([size], [rate]) == [both]
        assert merged_facts([both], [size]) == [both]
        changed = FactAnswer(key=key, facets={"rate": "no"})
        assert merged_facts([both], [changed]) == [
            FactAnswer(key=key, facets={"rate": "no", "size": "yes"})
        ]

    def test_a_key_with_two_spellings_is_still_refused(self):
        answer = FactAnswer(
            key=(FLOW, "exposure", "", "who?", "", ""), value="internal"
        )
        with pytest.raises(ValueError, match="names one fact"):
            check_fact_answers([answer], valid_model(), None)

    @pytest.mark.parametrize(
        "key",
        [
            ("process:api", "exposure", "", "", "", ""),
            ("process:api", "exposure", "  ", "", "", ""),
            ("", "", "assertion:a~b~any~c", "", "", ""),
            ("", "", "", "who signs in?", "", ""),
            ("process:api", "", "", "", "authentication", ""),
            ("", "", "", "", "", "oauth"),
        ],
    )
    def test_the_kind_of_a_fact_is_the_one_spelling_its_key_uses(self, key):
        """``fact_kind`` and ``spellings`` read one rule, blank padding included."""
        assert key_ref(key).spellings == (fact_kind(key),)

    def test_every_kind_of_fact_has_a_place_in_the_order(self):
        assert set(_KIND_ORDER) == set(get_args(FactKind))


class TestOnlyAnAskedFactTakesAnAnswer:
    """The service refuses an answer to an element and kind pair that it did
    not ask, so an invented subject cannot reach a lane prompt."""

    def asked(self):
        checkpoint = held()
        return question_set(
            checkpoint.system_model,
            checkpoint.assertions.catalog,
            {"stride": {}},
            [],
            asks=True,
            waiting=True,
            answered=AnswerSet(),
            final=False,
            shown=[],
        ).asked

    def unasked_kind(self):
        asked = self.asked()
        for element in valid_model().elements():
            for name, kind in QUESTION_KINDS.items():
                key = (element.id, "", "", "", name, "")
                if key not in asked and kind.answer == "choice":
                    return key
        pytest.fail("every choice kind is asked of every element")

    def test_the_route_serves_exactly_the_facts_the_check_admits(self, tiers):
        """Two readers of "what did this job ask", held against each other."""
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        body = client.get(f"/workspace/runs/{job}").json()["questions"]
        # Each element of the model takes a hue for its tag.
        assert body["element_hues"]
        served = {
            tuple(question["key"])
            for question in (
                *body["early_questions"],
                *body["early_held_back"],
                *body["early_below_floor"],
                *body["fact_questions"],
            )
        }
        assert served == self.asked()
        assert served, "a positive check: the waiting job asks something"

    @pytest.mark.parametrize(
        "key", ["unasked-kind", ("", "", "", "an invented question", "", "")]
    )
    def test_an_unasked_fact_is_refused_at_the_route(self, key, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        key = self.unasked_kind() if key == "unasked-kind" else key
        response = answer(
            client,
            job,
            {"links": [], "facts": [{"key": list(key), "value": "yes"}], "revision": 0},
        )
        assert response.status_code == 400
        assert "asked no question" in response.json()["message"]

    def test_an_asked_fact_is_admitted_at_the_route(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        question = served_questions(client, job)["early_questions"][0]
        response = answer(
            client,
            job,
            {
                "links": [],
                "facts": [{"key": question["key"], "value": "unknown"}],
                "revision": 0,
            },
        )
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert [list(fact.key) for fact in child.answers.facts] == [question["key"]]

    def test_an_earlier_answer_may_be_answered_again(self):
        """A stated attribute is no longer asked, and the save that stated it
        may change it."""
        checkpoint = held()
        earlier = FactAnswer(key=(FLOW, "", "", "", "code-execution", ""), value="yes")
        again = FactAnswer(key=earlier.key, value="no")
        check_answers(
            [],
            [again],
            checkpoint.system_model,
            checkpoint.assertions.catalog,
            frozenset(),
            [earlier],
            asked_links=(),
            earlier_links=(),
            reopen=False,
        )


def asked_of(catalog, *, waiting):
    return question_set(
        valid_model(),
        catalog,
        {"stride": {}},
        [],
        asks=True,
        waiting=waiting,
        answered=AnswerSet(),
        final=False,
        shown=[],
    )


def admit(questions, links=(), facts=(), save=False, skips=(), presented=None):
    """One submission. The page presents every listed row unless the test
    says otherwise."""
    if presented is None:
        presented = [question.key for question in questions.early]
    return questions.admit(
        sources=[],
        earlier=NO_ANSWERS,
        given=SentAnswers(links=tuple(links), facts=tuple(facts)),
        save=save,
        skips=skips,
        presented=presented,
    )


class TestOneSaveHasOneAdmissionRule:
    """The HTTP route, the first-run app and the engine each kept their own
    copy of these two rules, and two of the copies disagreed."""

    def test_a_waiting_job_continues_without_answers(self):
        admitted = admit(asked_of(held().assertions.catalog, waiting=True))
        assert admitted.answers.empty

    def test_a_finished_job_has_nothing_to_continue(self):
        with pytest.raises(ValueError, match="no answers were sent"):
            admit(asked_of(held().assertions.catalog, waiting=False))

    def test_a_link_answer_without_a_catalog_is_refused(self):
        link = LinkAnswer(principal="customer", element="entity:customer")
        with pytest.raises(NoCatalogError):
            admit(asked_of(None, waiting=True), links=[link])


def _asked_after(answered, *, waiting=True, final=False, shown=(), skipped=()):
    checkpoint = held()
    return question_set(
        checkpoint.system_model,
        checkpoint.assertions.catalog,
        {"stride": {}},
        [],
        asks=True,
        waiting=waiting,
        answered=AnswerSet(facts=tuple(answered)),
        final=final,
        shown=shown,
        skipped=skipped,
    )


CAPACITY = ("process:web-app", "", "", "", "capacity-limits", "")


def _known_answer(question: dict) -> dict:
    """An answer that states something, in the form the question takes."""
    if question["form"] == "facets":
        return {"key": question["key"], "facets": {question["facets"][0]["id"]: "yes"}}
    if question["choices"]:
        # An early question's choice is ``{id, name}``; a fact question's is
        # the value itself.
        first = question["choices"][0]
        value = first["id"] if isinstance(first, dict) else first
        return {"key": question["key"], "value": value}
    value = "none" if question["form"] == "control" else "the admins"
    return {"key": question["key"], "value": value}


class TestTheListEnds:
    """A later list does not ask an "I don't know" fact again, and the
    final report asks nothing."""

    def test_i_do_not_know_is_not_asked_again(self):
        first = _asked_after([]).early[0].key
        again = _asked_after([FactAnswer(key=first, value="unknown")])
        assert first not in {question.key for question in again.early}

    def test_a_facet_left_out_is_asked_again(self):
        partial = FactAnswer(key=CAPACITY, facets={"rate": "yes"})
        assert CAPACITY in {q.key for q in _asked_after([partial]).early}

    def test_every_facet_answered_is_not_asked_again(self):
        facets = {"rate": "yes", "size": "unknown", "concurrency": "no", "quota": "no"}
        full = FactAnswer(key=CAPACITY, facets=facets)
        assert CAPACITY not in {q.key for q in _asked_after([full]).early}

    def test_a_final_report_asks_nothing_and_admits_nothing(self):
        final = _asked_after([], waiting=False, final=True)
        assert (final.early, final.facts, final.links) == ((), (), ())
        assert final.to_json()["final"] is True
        with pytest.raises(ValueError, match="this report is final"):
            admit(final, facts=[FactAnswer(key=CAPACITY, value="unknown")])

    def test_a_submitter_who_never_knows_reaches_the_end(self):
        """Every save at the pause answers every question "I don't know"."""
        answered: list[FactAnswer] = []
        for _ in range(20):
            asked = _asked_after(answered)
            if not asked.early:
                break
            given = [FactAnswer(key=q.key, value="unknown") for q in asked.early]
            answered = merged_facts(answered, given)
        assert not asked.early

    def test_the_pause_carries_what_it_showed_and_the_report_says_so(self):
        asked = _asked_after([])
        admitted = admit(asked)
        assert set(admitted.shown) == {q.key for q in asked.early}

    def test_the_route_marks_a_report_s_follow_up_and_its_report_is_final(self, tiers):
        client, store = seeded_client(tiers)
        waited = waiting(store, owner=WEB_OWNER)
        response = answer(client, waited, {"links": [], "revision": 0})
        assert response.status_code == 200, response.text
        started = asyncio.run(store.get(response.json()["run"]))
        assert started.resumption.follow_up is False
        assert ran(client, started.id) == "completed"

        finished = asking_report(client)
        body = served_questions(client, finished)
        assert body["final"] is False
        facts = [_known_answer(body["fact_questions"][0])]
        response = answer(client, finished, {"links": [], "facts": facts})
        assert response.status_code == 200, response.text
        follow_up = asyncio.run(store.get(response.json()["run"]))
        assert follow_up.resumption.follow_up is True
        assert ran(client, follow_up.id) == "completed"
        assert served_questions(client, follow_up.id)["final"] is True


class TestTheAdaptiveList:
    """A waiting job asks one adaptive list (ADR 0078)."""

    def test_the_list_holds_each_kind_up_to_its_limit_above_the_floor(self):
        from katra.answer_state import EARLY_RULES, passes_floor
        from katra.early_questions import early_questions

        asked = _asked_after([])
        checkpoint = held()
        listed = early_questions(
            RecordGraph.of_extracted(asked.model, checkpoint.assertions.catalog),
            {"stride": {}},
        )
        for kind in EARLY_RULES:
            shown = [
                q
                for q in asked.early
                if (q.kind == "capability") == (kind == "capability")
            ]
            limit = EARLY_RULES[kind].limit
            assert limit is None or len(shown) <= limit
            assert all(passes_floor(q, listed) for q in shown)
        assert asked.early, "a positive check: the waiting job asks something"
        assert asked.to_json()["policy_version"] == "adaptive-1"

    def test_a_question_counts_as_one_whatever_its_facets(self):
        from katra.answer_state import recommended

        wide = SimpleNamespace(
            key=CAPACITY,
            kind="question",
            score=5.0,
            decisions=11,
            parent=None,
            frameworks=("stride",),
            gates=(),
            framework_bands=(),
            conflict=None,
            group="capacity-limits",
        )
        shown, blocked, held_back = recommended([wide], frozenset(), {}, {})
        assert (shown, blocked, held_back) == ((wide,), (), ())

    def test_a_saved_answer_leaves_the_list_and_is_listed_with_its_answer(self):
        first = _asked_after([]).early[0]
        answer = FactAnswer(key=first.key, value="unknown")
        after = _asked_after([answer])
        assert first.key not in {q.key for q in after.early}
        assert [(q.key, a) for q, a in after.answered_early] == [(first.key, answer)]

    def test_field_questions_have_no_limit(self):
        """However many places saved field answers take, every field question
        above the floor is listed (ADR 0088)."""
        from katra.answer_state import recommended

        listed = _asked_after([]).early
        answered_for = {
            ("", "", "", f"subject {n}", "", ""): ("stride",) for n in range(30)
        }
        shown, _, withheld = recommended(
            listed, frozenset(answered_for), answered_for, {}
        )
        fields = [q for q in listed if q.kind != "capability"]
        assert fields
        assert [q for q in shown if q.kind != "capability"] == fields
        assert not withheld

    @staticmethod
    def _field(element, attribute, framework, decisions=1):
        return SimpleNamespace(
            key=(f"process:{element}", attribute, "", "", "", ""),
            kind="attribute",
            score=5.0,
            decisions=decisions,
            parent=None,
            frameworks=(framework,),
            gates=(),
            framework_bands=(),
            conflict=None,
            group=attribute,
        )

    def test_a_second_framework_takes_no_place_from_the_first(self, monkeypatch):
        """Each framework has its own limit, so a joint pause asks STRIDE what
        it asks alone (QA-2026-10-09-01-E1). A limit counts groups (ADR 0081)."""
        from katra import answer_state
        from katra.answer_state import EarlyRule, recommended

        monkeypatch.setitem(answer_state.EARLY_RULES, "field", EarlyRule(1.0, 2))
        field = self._field
        stride = [
            field(f"s{n}", attribute, "stride")
            for n in range(3)
            for attribute in ("authentication", "encryption_in_transit")
        ]
        asvs = [field(f"a{n}", "protocol", "asvs") for n in range(2)]
        shown, _, withheld = recommended([*stride, *asvs], frozenset(), {}, {})
        assert len(shown) == len(stride) + len(asvs)
        assert withheld == ()

        answered = {question.key: ("stride",) for question in stride}
        rest = [field(f"s{n}", "protocol", "stride") for n in range(3)]
        shown, _, withheld = recommended(
            [*rest, *asvs], frozenset(answered), answered, {}
        )
        assert [q.key for q in shown] == [q.key for q in asvs]
        assert [q.key for q in withheld] == [q.key for q in rest]

    def test_a_group_answered_in_part_keeps_its_one_place(self, monkeypatch):
        """A group with a partial answer stays listed and takes one place, so a
        new row of it is listed too, while a new group waits for a place
        (#1289, B3; ADR 0081)."""
        from katra import answer_state
        from katra.answer_state import EarlyRule, recommended

        monkeypatch.setitem(answer_state.EARLY_RULES, "field", EarlyRule(1.0, 1))
        facets = QUESTION_KINDS["capacity-limits"].facets

        def capacity_of(n):
            return SimpleNamespace(
                key=(f"process:p{n}", "", "", "", "capacity-limits", ""),
                kind="question",
                score=5.0,
                facets=facets,
                decisions=4,
                parent=None,
                frameworks=("stride",),
                gates=(),
                framework_bands=(),
                conflict=None,
                group="capacity-limits",
            )

        started, joining = capacity_of(0), capacity_of(1)
        other = self._field("p2", "authentication", "stride")
        answers = [FactAnswer(key=started.key, facets={"rate": "yes"})]
        shown, _, withheld = recommended(
            [started, joining, other],
            answered_keys(answers),
            {started.key: started.frameworks},
            {},
        )
        assert [q.key for q in shown] == [started.key, joining.key]
        assert [q.key for q in withheld] == [other.key]

    def test_a_question_answered_in_part_is_charged_to_its_framework_once(self):
        """The saved answers charge each framework, and so does a question's
        place in the list. A question answered in part is charged once, so
        its framework's turn is not passed over for it twice."""
        from katra.answer_state import recommended

        def field(name, framework, facets=()):
            return SimpleNamespace(
                key=(f"process:{name}", "", "", "", "capacity-limits", ""),
                kind="question",
                score=5.0,
                facets=facets,
                decisions=len(facets) or 1,
                parent=None,
                frameworks=(framework,),
                gates=(),
                framework_bands=(),
                conflict=None,
                group="capacity-limits",
            )

        part = field("part", "stride", QUESTION_KINDS["capacity-limits"].facets)
        stride = field("s", "stride")
        asvs = [field("a1", "asvs"), field("a2", "asvs")]
        shown, _, _ = recommended(
            [part, stride, *asvs], frozenset(), {part.key: part.frameworks}, {}
        )
        assert [q.key for q in shown] == [
            q.key for q in (asvs[0], part, asvs[1], stride)
        ]

    def test_a_stop_says_whether_the_limits_held_questions_back(self):
        asked = _asked_after([])
        assert asked.empty_list_reason is None
        ended = replace(asked, early=(), links=(), held_back=(), below_floor=())
        assert ended.empty_list_reason == "nothing-left"
        low = replace(ended, below_floor=asked.early[:2])
        assert low.empty_list_reason == "below-floor"
        held_back = replace(low, held_back=asked.early[:3])
        assert held_back.empty_list_reason == "budget-exhausted"
        assert held_back.to_json()["early_stop"] == "budget-exhausted"
        assert len(held_back.to_json()["early_held_back"]) == 3
        assert {row["reason"] for row in held_back.to_json()["early_held_back"]} == {
            "answer-limit"
        }

    def test_a_submitter_who_answers_one_facet_a_save_reaches_the_end(self):
        answered: list[FactAnswer] = []
        for _ in range(40):
            asked = _asked_after(answered)
            if not asked.early:
                break
            given = []
            for question in asked.early:
                if not question.form.facets:
                    given.append(FactAnswer(key=question.key, value="unknown"))
                    continue
                before = next((a for a in answered if a.key == question.key), None)
                said = before.facets if before else {}
                facet = next(f.id for f in question.form.facets if f.id not in said)
                given.append(FactAnswer(key=question.key, facets={facet: "unknown"}))
            answered = merged_facts(answered, given)
        assert not asked.early
        assert asked.links, "a positive check: the link questions still stand"
        assert asked.empty_list_reason is None, (
            "a job that still asks a link has not stopped"
        )

    def test_a_save_must_answer_something_and_a_final_report_saves_nothing(
        self,
    ):
        with pytest.raises(
            ValueError, match="answers, skips or takes back at least one"
        ):
            admit(_asked_after([]), facts=[], save=True)
        final = _asked_after([], waiting=False, final=True)
        answer = FactAnswer(key=CAPACITY, value="unknown")
        with pytest.raises(ValueError, match="this report is final"):
            admit(final, facts=[answer], save=True)

    def test_the_route_saves_every_list_and_only_a_continue_starts(self, tiers):
        """The last save started the analysis by itself (#1289, item 7). Each
        save answers with the next list."""
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        body = served_questions(client, job)
        for _ in range(20):
            if body["early_stop"] is not None:
                break
            facts = [
                {"key": q["key"], "value": "unknown"} for q in body["early_questions"]
            ]
            links = [
                {"principal": q["principal"], "element": "none"}
                for q in body["link_questions"]
            ]
            response = answer(
                client,
                job,
                {
                    "facts": facts,
                    "links": links,
                    "save": True,
                    "presented": [q["key"] for q in body["early_questions"]],
                    "revision": body["revision"],
                },
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["run"] == job
            assert asyncio.run(store.get(job)).checkpoint is not None
        else:
            pytest.fail("the list never ended")
        # Every answer was "I don't know", so the questions under the floor
        # are what is left, and the empty-list reason says so.
        assert body["early_stop"] == "below-floor"
        assert body["early_below_floor"] and not body["early_held_back"]

        response = answer(client, job, {"links": [], "revision": body["revision"]})
        assert response.status_code == 200, response.text
        child = asyncio.run(store.get(response.json()["run"]))
        assert child.resumption.follow_up is False
        assert child.answers.facts, "the saved answers reach the analysis"
        assert child.shown_early, "the report can say what the pause showed"


class TestSkipForNow:
    """A skipped question leaves the list, and a wholly blank list can be
    saved, so a submitter who cannot answer can go on (#1289)."""

    def test_a_skipped_question_leaves_the_list_and_is_listed(self):
        first = _asked_after([]).early[0]
        admitted = admit(_asked_after([]), save=True, skips=[first.key])
        after = _asked_after([], skipped=admitted.skipped)
        assert admitted.skipped == (first.key,)
        assert first.key not in {q.key for q in after.early}
        assert [q.key for q in after.skipped] == [first.key]
        assert after.to_json()["skipped_early"][0]["key"] == list(first.key)

    def test_a_skip_writes_no_answer_and_leaves_one_question_fewer(self):
        before = _asked_after([])
        after = _asked_after([], skipped=[before.early[0].key])
        admitted = admit(after, save=True, skips=[after.early[0].key])
        assert admitted.answers.facts == ()
        assert len(after.early) + len(after.held_back) == (
            len(before.early) + len(before.held_back) - 1
        )

    def test_a_skipped_question_can_still_be_answered_and_leaves_the_list(self):
        first = _asked_after([]).early[0]
        after = _asked_after([], skipped=[first.key])
        answer = FactAnswer(key=first.key, value="unknown")
        admitted = admit(after, facts=[answer], save=True)
        assert admitted.skipped == ()
        assert admitted.answers.facts == (answer,)

    def test_a_submitter_who_skips_every_list_reaches_the_end(self):
        skipped: tuple = ()
        for _ in range(40):
            asked = _asked_after([], skipped=skipped)
            if not asked.early:
                break
            skipped = admit(
                asked, save=True, skips=[q.key for q in asked.early]
            ).skipped
        assert not asked.early
        assert len(asked.skipped) == len(skipped)

    @pytest.mark.parametrize(
        ("save", "which", "answer", "refusal"),
        [
            (False, "shown", False, "only a save skips"),
            (True, "unshown", False, "only a question the page presented"),
            (True, "shown", True, "answered or skipped, not both"),
        ],
    )
    def test_a_skip_is_refused(self, save, which, answer, refusal):
        asked = _asked_after([])
        key = asked.early[0].key if which == "shown" else CAPACITY[:4] + ("x", "")
        facts = [FactAnswer(key=key, value="unknown")] if answer else []
        with pytest.raises(ValueError, match=refusal):
            admit(asked, facts=facts, save=save, skips=[key])

    def test_a_link_only_list_is_saved_as_a_skip_and_places_nothing(self):
        """The "Skip the rest" button sent an empty save for a link list (#1289, A2)."""
        asked = _asked_after([])
        (link,) = asked.links
        admitted = admit(asked, save=True, skips=[link.key])
        assert admitted.answers.empty
        after = _asked_after([], skipped=admitted.skipped)
        assert after.links == ()
        assert after.skipped_links == (link,)
        assert after.to_json()["skipped_links"][0]["key"] == link.key

    def test_a_skipped_link_can_still_be_answered_and_leaves_the_list(self):
        (link,) = _asked_after([]).links
        after = _asked_after([], skipped=[link.key])
        answer = LinkAnswer(principal=link.principal, element="none")
        admitted = admit(after, links=[answer], save=True)
        assert admitted.skipped == ()
        assert admitted.answers.links == (answer,)

    def test_a_link_is_answered_or_skipped_not_both(self):
        asked = _asked_after([])
        (link,) = asked.links
        answer = LinkAnswer(principal=link.principal, element="none")
        with pytest.raises(ValueError, match="answered or skipped, not both"):
            admit(asked, links=[answer], save=True, skips=[link.key])

    def test_the_route_keeps_a_link_skip_on_the_job(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        key = served_questions(client, job)["link_questions"][0]["key"]
        response = answer(
            client, job, {"links": [], "save": True, "skip": [key], "revision": 0}
        )
        assert response.status_code == 200, response.text
        after = served_questions(client, job)
        assert after["link_questions"] == []
        assert [q["key"] for q in after["skipped_links"]] == [key]

    def test_the_route_keeps_a_skip_on_the_job(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        key = served_questions(client, job)["early_questions"][0]["key"]
        unreported = answer(
            client, job, {"links": [], "save": True, "skip": [key], "revision": 0}
        )
        assert unreported.status_code == 400, "a skip is of a presented question"
        response = answer(
            client,
            job,
            {
                "links": [],
                "save": True,
                "skip": [key],
                "presented": [key],
                "revision": 0,
            },
        )
        assert response.status_code == 200, response.text
        after = served_questions(client, job)
        assert [q["key"] for q in after["skipped_early"]] == [key]
        assert key not in [q["key"] for q in after["early_questions"]]
        assert asyncio.run(store.get(job)).skipped_early == [tuple(key)]


class TestTheRevision:
    """A page left open on an earlier revision saved over a later one (#1289)."""

    def post(self, client, job, **body):
        return answer(client, job, {"links": []} | body)

    def test_of_two_saves_that_read_one_revision_only_the_first_lands(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        body = served_questions(client, job)
        first, second = (q["key"] for q in body["early_questions"][:2])
        landed = self.post(
            client, job, save=True, skip=[first], presented=[first], revision=0
        )
        stale = self.post(
            client, job, save=True, skip=[second], presented=[second], revision=0
        )
        assert landed.status_code == 200, landed.text
        assert stale.status_code == 409
        after = served_questions(client, job)
        assert after["revision"] == 1
        assert [q["key"] for q in after["skipped_early"]] == [first]

    def test_a_stale_continue_is_refused(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        key = served_questions(client, job)["early_questions"][0]["key"]
        self.post(client, job, save=True, skip=[key], presented=[key], revision=0)
        assert self.post(client, job, links=[], revision=0).status_code == 409

    def test_a_waiting_job_requires_a_revision(self, tiers):
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        assert self.post(client, job, links=[]).status_code == 400


class TestTakingAnAnswerBack:
    """A guessed answer could be changed to anything but "I don't know" (#1289)."""

    def attribute_question(self):
        asked = _asked_after([])
        question = next((q for q in asked.early if q.kind == "attribute"), None)
        if question is None:
            pytest.skip("the test model asks no attribute early")
        return question

    def known(self, question):
        value = question.form.choices[0] if question.form.choices else "TLS 1.3"
        return FactAnswer(key=question.key, value=value)

    def test_the_pause_takes_an_answer_back_and_the_fact_is_open_again(self):
        question = self.attribute_question()
        earlier = [self.known(question)]
        back = FactAnswer(key=question.key, value="unknown")
        admitted = _asked_after(earlier).admit(
            sources=[],
            earlier=AnswerSet(facts=tuple(earlier)),
            given=SentAnswers(facts=(back,)),
            save=True,
        )
        assert admitted.answers.facts == (back,)
        after = _asked_after(admitted.answers.facts)
        element_id, attribute = question.key[:2]
        graph = RecordGraph.of_projected(after.model, after.catalog)
        assert open_attribute(graph, element_id, attribute)
        assert [a for q, a in after.answered_early if q.key == question.key] == [back]

    def test_the_pause_takes_a_facet_answer_back(self):
        earlier = [
            FactAnswer(
                key=CAPACITY,
                facets=dict.fromkeys(("rate", "size", "concurrency", "quota"), "yes"),
            )
        ]
        back = FactAnswer(
            key=CAPACITY,
            facets={
                "rate": "unknown",
                "size": "unknown",
                "concurrency": "unknown",
                "quota": "unknown",
            },
        )
        check_fact_answers([back], valid_model(), None, earlier, reopen=True)
        with pytest.raises(ValueError, match="earlier answer settled"):
            check_fact_answers([back], valid_model(), None, earlier)

    def test_a_report_s_follow_up_still_refuses_it(self):
        question = self.attribute_question()
        earlier = [self.known(question)]
        finished = _asked_after(earlier, waiting=False)
        with pytest.raises(ValueError, match="earlier answer settled"):
            finished.admit(
                sources=[],
                earlier=AnswerSet(facts=tuple(earlier)),
                given=SentAnswers(
                    facts=(FactAnswer(key=question.key, value="unknown"),)
                ),
            )


def _facets(facets: dict[str, str]) -> FactAnswer:
    return FactAnswer.model_validate({"key": CAPACITY, "facets": facets})


class TestAFollowUpMustAddSomething:
    """An all-"I don't know" follow-up used the report's only rerun (#1289)."""

    FACT = (FLOW, "data_description", "", "", "", "")
    LINK = LinkAnswer(principal="customer", element="entity:customer")

    @pytest.mark.parametrize(
        ("earlier", "sent", "adds"),
        [
            ([], [FactAnswer(key=FACT, value="unknown")], False),
            (
                [FactAnswer(key=FACT, value="orders")],
                [FactAnswer(key=FACT, value="orders")],
                False,
            ),
            (
                [FactAnswer(key=FACT, value="orders")],
                [FactAnswer(key=FACT, value="refunds")],
                True,
            ),
            (
                [],
                [
                    FactAnswer(key=FACT, value="unknown"),
                    _facets({"rate": "no"}),
                ],
                True,
            ),
            (
                [_facets({"rate": "yes"})],
                [_facets({"size": "unknown"})],
                False,
            ),
            (
                [_facets({"rate": "yes"})],
                [_facets({"size": "no"})],
                True,
            ),
        ],
        ids=[
            "unknown",
            "repeat",
            "changed",
            "one-known",
            "facet-unknown",
            "facet-known",
        ],
    )
    def test_only_known_content_that_changes_is_information(self, earlier, sent, adds):
        from katra.answer_state import _adds_information

        assert (
            _adds_information(
                AnswerSet(facts=tuple(earlier)), AnswerSet(facts=tuple(sent))
            )
            is adds
        )

    @pytest.mark.parametrize(("earlier", "adds"), [([], True), ([LINK], False)])
    def test_a_link_is_information_where_it_places_anew(self, earlier, adds):
        from katra.answer_state import _adds_information

        assert (
            _adds_information(
                AnswerSet(links=tuple(earlier)), AnswerSet(links=(self.LINK,))
            )
            is adds
        )

    def test_the_route_refuses_it_and_keeps_the_follow_up(self, tiers):
        client, _ = seeded_client(tiers)
        finished = asking_report(client)
        question = served_questions(client, finished)["fact_questions"][0]
        unknown = answer(
            client,
            finished,
            {"links": [], "facts": [{"key": question["key"], "value": "unknown"}]},
        )
        assert unknown.status_code == 400
        assert "still available" in unknown.json()["message"]
        known = answer(
            client, finished, {"links": [], "facts": [_known_answer(question)]}
        )
        assert known.status_code == 200, known.text


class TestSkippingAPartAnswer:
    """A question answered in part could not be skipped, and stayed first in
    the list (#1289)."""

    def capacity(self, asked):
        question = next((q for q in asked.early if q.key == CAPACITY), None)
        if question is None:
            pytest.skip("the test model asks no capacity question early")
        return question

    def test_a_part_answer_and_a_skip_of_the_rest_land_together(self):
        asked = _asked_after([])
        self.capacity(asked)
        part = _facets({"rate": "yes"})
        admitted = admit(asked, facts=[part], save=True, skips=[CAPACITY])
        assert admitted.answers.facts == (part,)
        assert admitted.skipped == (CAPACITY,)
        after = _asked_after(admitted.answers.facts, skipped=admitted.skipped)
        assert CAPACITY not in {q.key for q in after.early}

    def test_a_full_answer_is_still_not_skipped(self):
        asked = _asked_after([])
        self.capacity(asked)
        full = _facets(dict.fromkeys(("rate", "size", "concurrency", "quota"), "no"))
        with pytest.raises(ValueError, match="answered or skipped, not both"):
            admit(asked, facts=[full], save=True, skips=[CAPACITY])


class TestARefusalNamesItsFactByLabel:
    """A refusal names a fact the job holds by its label, which a page shows (#1289)."""

    def assert_readable(self, excinfo, label):
        message = str(excinfo.value)
        assert f'"{label}"' in message
        assert "('" not in message, message

    def test_a_line_too_long(self):
        from katra.fact_answers import fact_label

        key = (FLOW, "data_description", "", "", "", "")
        model = open_description()
        with pytest.raises(ValueError, match="may hold") as excinfo:
            check_fact_answers([widest(key, model, over=1)], model, None)
        graph = RecordGraph.of_projected(open_description(), None)
        self.assert_readable(excinfo, fact_label(key, graph))

    def test_a_skip_of_a_question_not_shown_and_of_an_answered_one(self):
        from katra.fact_answers import fact_label

        asked = _asked_after([])
        shown = asked.early[0].key
        unshown = CAPACITY[:4] + ("x", "")
        with pytest.raises(ValueError, match=r"skip\[0\]: only a question the page"):
            admit(asked, save=True, skips=[unshown])
        with pytest.raises(ValueError, match="not both") as excinfo:
            admit(
                asked,
                facts=[FactAnswer(key=shown, value="unknown")],
                save=True,
                skips=[shown],
            )
        graph = RecordGraph.of_projected(asked.model, None)
        self.assert_readable(excinfo, fact_label(shown, graph))

    def test_an_unasked_fact_is_named_by_its_position(self):
        """A key the job did not ask is the caller's, so the refusal repeats none of
        it."""
        key = (FLOW, "data_description", "", "", "", "")
        model = open_description()
        with pytest.raises(
            ValueError, match=r"facts\[0\]: this job asked no"
        ) as excinfo:
            check_answers(
                [],
                [FactAnswer(key=key, value="orders")],
                model,
                None,
                frozenset(),
                earlier=(),
                asked_links=(),
                earlier_links=(),
                reopen=False,
            )
        assert FLOW not in str(excinfo.value)


class TestOneResumedJob:
    """A job's answers started any number of resumed jobs, so one report took
    many follow-ups (#1289, ADR 0054)."""

    def test_a_report_takes_one_follow_up(self, tiers):
        client, _ = seeded_client(tiers)
        finished = asking_report(client)
        question = served_questions(client, finished)["fact_questions"][0]
        facts = {"links": [], "facts": [_known_answer(question)]}

        assert answer(client, finished, facts).status_code == 200
        again = answer(client, finished, facts)

        assert again.status_code == 409
        assert "already started an analysis" in again.json()["message"]

    def test_a_waiting_job_starts_one_analysis(self, tiers):
        client, store = seeded_client(tiers)
        waited = waiting(store, owner=WEB_OWNER)
        body = {"links": [], "revision": 0}

        assert answer(client, waited, body).status_code == 200
        assert answer(client, waited, body).status_code == 409

    @pytest.mark.parametrize(
        ("status", "runner"),
        [("failed", FailingRunner), ("rejected", RejectingRunner)],
        ids=["failed", "rejected"],
    )
    def test_a_resumed_job_that_read_nothing_frees_its_parent(
        self, status, runner, tiers
    ):
        client, store = seeded_client(tiers, runner())
        waited = waiting(store, owner=WEB_OWNER)
        body = {"links": [], "revision": 0}
        first = answer(client, waited, body).json()["run"]
        assert ran(client, first) == status
        assert asyncio.run(store.get(first)).status == status

        assert answer(client, waited, body).status_code == 200


def test_a_save_after_the_start_is_refused(tiers):
    """The service refuses a save after the start, because no job reads it."""
    client, store = seeded_client(tiers)
    waited = waiting(store, owner=WEB_OWNER)
    question = served_questions(client, waited)["early_questions"][0]
    started = answer(client, waited, {"links": [], "revision": 0})
    assert started.status_code == 200

    saved = answer(
        client,
        waited,
        {
            "links": [],
            "facts": [_known_answer(question)],
            "save": True,
            "revision": 0,
        },
    )

    assert saved.status_code == 409


@pytest.mark.parametrize(
    "odd", [{"revision": True}, {"revision": "0"}, {"save": "yes"}, {"save": 1}]
)
def test_the_answer_route_refuses_odd_fields(odd, tiers):
    """The answer route refuses ``revision: true`` and ``save: "yes"``, and
    never reads them as 1 or as a save."""
    from tests.test_webapp_questions import (
        PausingRunner,
        client_for,
        shown_list,
        start,
    )

    app = client_for(tiers, PausingRunner(catalog=False), catalog=False)
    paused = start(app, questions=True)
    shown_list(app, paused)
    body = {"links": [], "facts": [], "revision": 0} | odd

    assert answer(app, paused, body).status_code == 400


@pytest.mark.parametrize("save", [True, False], ids=["save", "start"])
def test_answers_that_break_the_input_limits_are_refused_at_once(save, tiers):
    """The service refuses a save over the input limits at once, so a later
    start cannot fail on it."""
    from katra.sources import SourceLimits, total_bytes

    client, store = seeded_client(tiers)
    waited = waiting(store, owner=WEB_OWNER)
    record = asyncio.run(store.get(waited))
    cell = client.app.state.cell
    limits = SourceLimits(
        max_total_bytes=total_bytes(record.sources) + 10, max_sources=10
    )
    cell.current = replace(
        cell.current, answers=replace(cell.current.answers, limits=limits)
    )
    facts = [_known_answer(served_questions(client, waited)["early_questions"][0])]

    sent = answer(
        client, waited, {"links": [], "facts": facts, "save": save, "revision": 0}
    )

    assert sent.status_code == 400, sent.text
    assert asyncio.run(store.get(waited)).answers.empty


LEVEL_2 = {"asvs": {"level": 2}}


def _question_set_after(answers=()):
    return question_set(
        valid_model(),
        None,
        LEVEL_2,
        [],
        asks=True,
        waiting=True,
        answered=AnswerSet(facts=tuple(answers)),
        final=False,
        shown=[],
    )


class TestTheListRanksByBandAndUnitsThenByWhatAnAnswerSettles:
    """Within a framework's turn, a capability ranks by its band and its units
    (ADR 0055). Where two tie, the one whose answer proves the most other
    questions settled or unnecessary comes first (ADR 0078)."""

    def test_the_list_s_order_holds_and_the_effects_break_a_tie(self):
        """Band and units first (ADR 0055); where two capabilities tie on
        both, the one whose answer settles more comes first (ADR 0078)."""
        asked = _question_set_after()
        fresh = [q for q in asked.early if q.kind == "capability"]
        keys = [(-max(b for _, b in q.framework_bands), -q.score) for q in fresh]
        assert keys == sorted(keys)
        ties = 0
        for before, after in pairwise(fresh):
            if (
                before.score == after.score
                and before.framework_bands == after.framework_bands
            ):
                ties += 1
                assert (
                    asked.effects[before.key].potential
                    >= asked.effects[after.key].potential
                )
        assert ties, "a positive check: the model has capabilities that tie"

    def test_the_row_publishes_each_answer_s_effect(self):
        asked = _question_set_after()
        row = asked.to_json()["early_questions"][0]
        assert row["kind"] == "capability" and row["reason"] is None
        assert set(row["rank"]) == {"settles_at_most", "settles_at_least", "answers"}
        assert set(row["rank"]["answers"]) == {"yes", "no"}

    def test_a_no_removes_what_the_effect_said_it_settles(self):
        """The parts an absent parent rules out are listed as unnecessary,
        with the rule that removed them; a part that waits on the parent is
        listed as blocked, with no rule of the page's own."""
        asked = _question_set_after()
        parent = next(
            q for q in asked.early if asked.effects[q.key].answers["no"].settles
        )
        waiting = {q.key for q, reason in asked.blocked if q.parent == parent.key}
        assert waiting, "a positive check: a part waits on the parent"
        assert {reason for _, reason in asked.blocked} == {"parent-undecided"}
        after = _question_set_after([FactAnswer(key=parent.key, value="no")])
        moot = {q.key: reason for q, reason in after.unnecessary}
        assert len(moot) == asked.effects[parent.key].answers["no"].settles
        assert all(moot[key] == "parent-absent" for key in waiting)
        assert after.summary.unnecessary == len(moot)

    def test_a_yes_lists_the_parts_the_effect_said_it_unlocks(self):
        """The list can grow, and the effect said by how much. A part is found
        by the table's lineage: once the parent is "yes", the parent is settled,
        so a part it unlocks waits on no question."""
        asked = _question_set_after()
        parent = next(
            q for q in asked.early if asked.effects[q.key].answers["yes"].unlocks
        )
        after = _question_set_after([FactAnswer(key=parent.key, value="yes")])
        listed = (*after.early, *after.held_back, *after.below_floor)
        capability = key_ref(parent.key).capability
        parts = [
            q
            for q in listed
            if q.kind == "capability"
            and q.parent is None
            and capability in lineage(key_ref(q.key).capability)
        ]
        assert len(parts) == asked.effects[parent.key].answers["yes"].unlocks
        assert after.summary.recommended_choices > 0

    def test_a_field_question_keeps_the_prior_s_order(self):
        """No rule proves that a field answer removes another question, so a
        field question has no effect and keeps its place."""
        asked = _asked_after([])
        assert asked.early and all(q.kind != "capability" for q in asked.early)
        assert asked.effects == {}
        listed = early_questions(
            RecordGraph.of_extracted(asked.model, held().assertions.catalog),
            {"stride": {}},
        )
        order = [q.key for q in listed if q.key in {e.key for e in asked.early}]
        assert [q.key for q in asked.early] == order

    def test_the_same_inputs_give_the_same_list(self):
        assert _question_set_after().early == _question_set_after().early
        assert _question_set_after().to_json() == _question_set_after().to_json()


class TestAJobItsAnswersResumed:
    """After a job's answers start a job, the questions route names the job
    that holds them (#1369, checkpoint round over reviewed/2026-09-30)."""

    def test_its_questions_name_the_job_that_holds_it(self, tiers):
        client, _ = seeded_client(tiers)
        finished = asking_report(client)
        question = served_questions(client, finished)["fact_questions"][0]
        facts = {"links": [], "facts": [_known_answer(question)]}
        child = answer(client, finished, facts).json()["run"]

        held = served_questions(client, finished)

        assert held["resumed_by"] == child
        assert (held["fact_questions"], held["link_questions"]) == ([], [])

    def test_a_failed_resumed_job_gives_its_questions_back(self, tiers):
        client, store = seeded_client(tiers, FailingRunner())
        waited = waiting(store, owner=WEB_OWNER)
        child = answer(client, waited, {"links": [], "revision": 0}).json()["run"]
        assert ran(client, child) == "failed"
        assert asyncio.run(store.get(child)).status == "failed"

        body = served_questions(client, waited)

        assert body["resumed_by"] is None
        assert body["early_questions"]


BOTH = {"stride": {}, "asvs": {"level": 2}}


class TestTheFrameworksTakeTurns:
    """With ASVS and STRIDE selected, the frameworks take turns in the list. So
    a submitter who stops after ten choices still completes a STRIDE finding
    (#1289, QA-2026-09-26-03-E29)."""

    def list_of(self, frameworks):
        return question_set(
            valid_model(),
            None,
            frameworks,
            [],
            asks=True,
            waiting=True,
            answered=AnswerSet(),
            final=False,
            shown=[],
        ).early

    def test_the_first_choices_serve_every_selected_framework(self):
        shown = self.list_of(BOTH)
        first, choices = [], 0
        for question in shown:
            if choices >= 10:
                break
            first.append(question)
            choices += question.decisions
        assert {name for q in first for name in q.frameworks} == set(BOTH)

    def test_a_part_still_follows_its_parent(self):
        """The merged list puts each parent before its parts. The shown list
        holds no part beside its parent, since a part waits until its parent
        is answered, so this reads the list the merge returns."""
        listed = early_questions(RecordGraph.of_extracted(valid_model(), None), BOTH)
        place = {question.key: at for at, question in enumerate(listed)}
        pairs = [
            (place[question.parent], at)
            for at, question in enumerate(listed)
            if question.parent in place
        ]
        assert pairs, "a positive check: the merged list holds a part and its parent"
        assert all(parent < part for parent, part in pairs)

    def test_the_selection_order_changes_nothing(self):
        backward = dict(reversed(BOTH.items()))
        assert self.list_of(BOTH) == self.list_of(backward)

    def test_the_turns_carry_over_the_saved_answers(self):
        """A submitter who answers the first question and saves meets the other
        framework's question next: the list's turns start from what the saved
        answers charged, not from zero (QA-2026-10-12-02-E2)."""
        first = self.list_of(BOTH)[0]
        assert first.frameworks == ("asvs",), "the first question is asvs's"
        after = question_set(
            valid_model(),
            None,
            BOTH,
            [],
            asks=True,
            waiting=True,
            answered=AnswerSet(facts=(FactAnswer(key=first.key, value="yes"),)),
            final=False,
            shown=[],
        ).early
        assert "stride" in after[0].frameworks
        served = []
        for question in after[:6]:
            served.append(set(question.frameworks))
        assert any("asvs" in names for names in served) and any(
            "stride" in names for names in served
        )

    def test_one_framework_shows_the_list_s_order(self):
        shown = self.list_of({"stride": {}})
        listed = [
            q
            for q in early_questions(
                RecordGraph.of_extracted(valid_model(), None), {"stride": {}}
            )
            if q.key in {s.key for s in shown}
        ]
        assert [q.key for q in shown] == [q.key for q in listed]

    def test_a_gate_question_comes_first(self):
        from katra.answer_state import recommended

        def question(key, gates=()):
            return SimpleNamespace(
                key=(f"process:{key}", "authentication", "", "", "", ""),
                kind="attribute",
                score=5.0,
                decisions=1,
                parent=None,
                frameworks=("asvs",),
                gates=gates,
                conflict=None,
                group=key,
            )

        field = question("f")
        gate = question("g", gates=("asvs",))
        shown, _, _ = recommended([field, gate], frozenset(), {}, {})
        assert [q.key for q in shown] == [gate.key, field.key]

    def test_each_question_kind_is_listed_once_at_its_first_row(self):
        """A kind's rows follow its first row; a capability keeps its place,
        because every capability shares one group (ADR 0080)."""
        from katra.answer_state import grouped
        from katra.open_facts import CAPABILITY_GROUP

        def question(key, group):
            return SimpleNamespace(key=(key,), group=group)

        listed = [
            question("cap-1", CAPABILITY_GROUP),
            question("a-1", "authorization-scope"),
            question("b-1", "capacity-limits"),
            question("cap-2", CAPABILITY_GROUP),
            question("a-2", "authorization-scope"),
            question("b-2", "capacity-limits"),
        ]
        assert [q.key[0] for q in grouped(listed)] == [
            "cap-1",
            "a-1",
            "a-2",
            "b-1",
            "b-2",
            "cap-2",
        ]

    def test_a_shared_question_is_charged_to_each_framework_it_serves(self):
        from katra.answer_state import by_turn

        def question(key, *frameworks):
            return SimpleNamespace(
                key=(key,),
                frameworks=frameworks,
                decisions=1,
                parent=None,
                conflict=None,
            )

        shared = question("shared", "asvs", "stride")
        asvs, stride = question("a", "asvs"), question("s", "stride")
        assert [q.key for q in by_turn([shared, asvs, stride], None)] == [
            ("shared",),
            ("a",),
            ("s",),
        ]
        assert [q.key for q in by_turn([asvs, stride, shared], None)] == [
            ("a",),
            ("s",),
            ("shared",),
        ]


AUDIT = (valid_model().data_stores[0].id, "", "", "", "audit-evidence", "")


@pytest.mark.parametrize(
    ("before", "after", "refused"),
    [
        # A known facet sent back to "I don't know", alone or beside a known one.
        (
            {"records-actor": "yes", "record-protected": "no"},
            dict.fromkeys(("records-actor", "record-protected"), "unknown"),
            True,
        ),
        (
            {"records-actor": "yes", "record-protected": "no"},
            {"records-actor": "unknown", "record-protected": "yes"},
            True,
        ),
        ({"records-actor": "yes"}, {"records-actor": "unknown"}, True),
        # "I don't know" for a facet no earlier answer made known.
        ({"records-actor": "yes"}, {"record-protected": "unknown"}, False),
        (
            {"records-actor": "yes", "record-protected": "unknown"},
            {"record-protected": "unknown"},
            False,
        ),
        # A known answer, whatever was before.
        (
            {"records-actor": "yes", "record-protected": "no"},
            {"records-actor": "no"},
            False,
        ),
        (
            dict.fromkeys(("records-actor", "record-protected"), "unknown"),
            {"records-actor": "yes", "record-protected": "not applicable"},
            False,
        ),
        ({"records-actor": "yes"}, {"record-protected": "no"}, False),
    ],
)
def test_a_follow_up_refuses_to_reopen_each_known_facet(before, after, refused):
    """The follow-up refused an all-"I don't know" facet answer and took a
    mixed one that reopened a facet (#1289, F2a)."""
    earlier = [FactAnswer(key=AUDIT, facets=before)]
    answer = FactAnswer(key=AUDIT, facets=after)
    check_fact_answers([answer], valid_model(), None, earlier, reopen=True)
    if refused:
        with pytest.raises(ValueError, match="earlier answer settled '"):
            check_fact_answers([answer], valid_model(), None, earlier)
    else:
        check_fact_answers([answer], valid_model(), None, earlier)


#: Each predicate whose value names a subject of the catalog, by whether an
#: element of the model is a subject of that type.
REFERENCES = {
    bound: sorted(
        name
        for name, predicate in REGISTRY.items()
        if predicate.value == "reference"
        and bool(predicate.refers_to & GRAPH_BOUND) == bound
    )
    for bound in (True, False)
}
#: The subject that an open row of each subject type is about.
SUBJECTS = {
    "component": Subject(id="process:web-app", type="component", label="Web App"),
    "interaction": Subject(id=LOGIN, type="interaction", label="login"),
    "principal": Subject(id="principal:clerk", type="principal", label="clerk"),
}


def open_reference(predicate):
    """A catalog of one open row of ``predicate``, which holds no subject that
    an answer can name, and the key of its place."""
    subject = SUBJECTS[min(REGISTRY[predicate].subjects & SUBJECTS.keys())]
    row = Assertion(
        subject=subject.id,
        predicate=predicate,
        value="unknown",
        basis="stated",
        origin="assertion-pass",
        reason="silent",
    )
    catalog = AssertionCatalog(subjects=[subject], entries=[row])
    return catalog, ("", "", assertion_id(row), "", "", "")


class TestAnAnswerThatCanNameNothing:
    """An answer to a reference predicate names a subject of the catalog, or an
    element of the model where the catalog holds no subject of the type. Where
    the model holds none too, the question takes "I don't know" only."""

    @pytest.mark.parametrize("predicate", REFERENCES[True])
    def test_an_element_of_the_model_is_a_choice(self, predicate):
        """Each choice passes the gate, and text does not reach it."""
        catalog, key = open_reference(predicate)
        model = valid_model()

        form = answer_form(key, RecordGraph.of_extracted(model, catalog))

        assert form.kind == "choice"
        assert form.choices
        for choice in form.choices:
            fact = FactAnswer(key=key, value=choice)
            check_fact_answers([fact], model, catalog)
            written, issues = apply_answers(catalog, model, [], [fact])
            text = {ANSWERS_LABEL: composed_answers((), [fact], ())[0]}
            assert issues == []
            assert catalog_issues(written, model=model, sources=text, sections=()) == []
            assert [row.value for row in written.entries] == [choice]
        with pytest.raises(ValueError, match="is not one of"):
            check_fact_answers([FactAnswer(key=key, value="the DMZ")], model, catalog)

    def test_the_forms_of_a_page_build_each_observation_once(self, monkeypatch):
        catalog, key = open_reference("represented-by")
        graph = RecordGraph.of_extracted(valid_model(), catalog)
        built = Mock(wraps=graph._observation)
        monkeypatch.setattr(graph, "_observation", built)

        for _ in range(3):
            assert answer_form(key, graph).choices

        assert built.call_count == len(catalog.entries)

    @pytest.mark.parametrize("predicate", REFERENCES[True])
    def test_an_answer_can_change_to_each_other_element(self, predicate):
        """An answer adds its element to the catalog, and so does the row of a
        Question Kind. The choices stay."""
        catalog, key = open_reference(predicate)
        model = valid_model()
        first = answer_choices(key, RecordGraph.of_extracted(model, catalog))
        kind = FactAnswer(
            key=("process:web-app", "", "", "", "code-execution", ""), value="yes"
        )
        given = [FactAnswer(key=key, value=first[0]), kind]

        written, _ = apply_answers(catalog, model, [], given)

        assert answer_choices(key, RecordGraph.of_extracted(model, written)) == first
        again = [FactAnswer(key=key, value=value) for value in first[1:]]
        assert again
        for answer_again in again:
            check_fact_answers([answer_again], model, written, given)

    def test_an_element_whose_name_is_no_label_is_no_choice(self):
        """The writer makes no subject of it, so the gate would refuse the row."""
        catalog, key = open_reference("represented-by")
        model = valid_model()
        customer = model.external_entities[0]
        customer.name = "Custo\u202emer"

        choices = answer_choices(key, RecordGraph.of_extracted(model, catalog))

        assert choices
        assert customer.id not in choices

    @pytest.mark.parametrize("predicate", REFERENCES[False])
    def test_only_i_dont_know_is_admitted(self, predicate):
        catalog, key = open_reference(predicate)
        model = valid_model()

        form = answer_form(key, RecordGraph.of_extracted(model, catalog))

        assert (form.kind, form.choices) == ("choice", ())
        dont_know = FactAnswer(key=key, value="unknown", detail="a session cookie")
        check_fact_answers([dont_know], model, catalog)
        with pytest.raises(ValueError, match="names nothing that the model holds"):
            check_fact_answers(
                [FactAnswer(key=key, value="a session cookie")], model, catalog
            )

    def test_a_zone_of_a_model_with_no_zone_takes_no_text(self):
        model = SystemModel(processes=valid_model().processes)
        model.processes[0].trust_zone = "unknown"
        key = (model.processes[0].id, "trust_zone", "", "", "", "")

        form = answer_form(key, RecordGraph.of_projected(model, None))

        assert (form.kind, form.choices) == ("choice", ())
        with pytest.raises(ValueError, match="names nothing that the model holds"):
            check_fact_answers([FactAnswer(key=key, value="the DMZ")], model, None)

    def test_a_report_lists_the_question_and_its_follow_up_refuses_text(self, tiers):
        """The answer "I don't know" with a detail starts the follow-up, and
        the detail reaches the answers Source."""
        catalog, key = open_reference("credential-presented")
        client, store = seeded_client(tiers)
        job = finished_asking(store, catalog, key)

        (question,) = served_questions(client, job)["fact_questions"]
        fact = {"key": question["key"], "value": "a session cookie"}
        refused = answer(client, job, {"links": [], "facts": [fact]})
        fact = {**fact, "value": "unknown", "detail": "a session cookie"}
        admitted = answer(client, job, {"links": [], "facts": [fact]})

        assert question["key"] == list(key)
        assert (question["form"], question["choices"]) == ("choice", [])
        assert refused.status_code == 400
        assert "takes only" in refused.json()["message"]
        assert admitted.status_code == 200, admitted.text
        child = asyncio.run(store.get(admitted.json()["run"]))
        assert "a session cookie" in child.sources[-1].text


def finished_asking(store, catalog, key) -> str:
    """A finished job whose report holds ``catalog`` and waits on ``key``."""
    claim = sample_threat(
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not name the credential.",
            related_unknowns=[UnknownRef(assertion=key[2])],
        )
    )
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        ask_questions=True,
        owner_id=WEB_OWNER,
        sources=[DESCRIPTION],
        frameworks=sample_selection(),
    )
    record.transition("running")
    record.report = sample_report([claim]).model_copy(
        update={
            "assertions": refused_projections(
                AssertionRecord(
                    scope_rule_version=SCOPE_RULE_VERSION,
                    proposed=len(catalog.entries),
                    catalog=catalog,
                )
            )
        }
    )
    record.transition("completed")
    asyncio.run(admit_job(store, record))
    return record.id


CREDENTIALS = ("credential:api-key", "credential:session-token")


def with_credentials(count):
    """The catalog of an open ``credential-presented`` row, with ``count``
    credentials that another row of the Sources is about, and its key."""
    catalog, key = open_reference("credential-presented")
    held = [
        Subject(id=name, type="credential", label=name) for name in CREDENTIALS[:count]
    ]
    rows = [
        Assertion(
            subject=subject.id,
            predicate="credential-rotation",
            value="unknown",
            basis="stated",
            origin="assertion-pass",
            reason="silent",
        )
        for subject in held
    ]
    return (
        AssertionCatalog(
            subjects=[*held, SUBJECTS["principal"], *catalog.subjects],
            entries=[*catalog.entries, *rows],
        ),
        key,
    )


#: A missing ID, a subject of another type, an element, and text.
NO_CREDENTIALS = ("credential:gone", "principal:clerk", "process:web-app", "a cookie")


@pytest.mark.parametrize("targets", [0, 1, 2])
class TestTheEvidenceStays:
    """No answer to a reference removes the open row of the Source with
    nothing in its place."""

    @pytest.mark.parametrize("value", NO_CREDENTIALS)
    def test_a_refused_answer_changes_nothing_that_the_store_holds(
        self, targets, value, tiers
    ):
        """A save and a start refuse it, and the draft of the earlier save
        stays."""
        catalog, key = with_credentials(targets)
        client, store = seeded_client(tiers)
        job = finished_asking(store, catalog, key)
        before = [*CREDENTIALS[:targets], "unknown"][0]
        kept = {"key": list(key), "value": before, "detail": "from the owner"}
        body = {"links": [], "facts": [kept], "save": True, "revision": 0}
        saved = answer(client, job, body)
        assert saved.status_code == 200, saved.text

        def held():
            record = asyncio.run(store.get(job))
            report = asyncio.run(store.report(job, WEB_OWNER))
            return record.model_dump_json(), report.model_dump_json()

        state = held()
        assert "from the owner" in state[0]
        assert catalog.entries[0].model_dump_json() in state[1]

        fact = {"key": list(key), "value": value}
        for save in (True, False):
            sent = {"links": [], "facts": [fact], "save": save, "revision": 1}
            refused = answer(client, job, sent)
            assert refused.status_code == 400, refused.text
            assert "names nothing" in refused.text or "not one of" in refused.text

        assert held() == state

    def test_each_admitted_answer_keeps_the_row_through_a_resume_and_a_reload(
        self, targets
    ):
        """The open row is live beside "I don't know", and superseded beside
        a credential. A follow-up that names another credential keeps it."""
        catalog, key = with_credentials(targets)
        (row, *_) = catalog.entries
        model = valid_model()
        paused = Checkpoint(
            system_model=model,
            assertions=AssertionRecord(
                scope_rule_version=SCOPE_RULE_VERSION,
                proposed=len(catalog.entries),
                catalog=catalog,
            ),
        )
        choices = answer_choices(key, paused.graph())
        assert choices == CREDENTIALS[:targets]
        presented = (LOGIN, "credential-presented")

        unknown = stored(resume(paused, [FactAnswer(key=key, value="unknown")]))
        assert row in unknown.assertions.catalog.entries
        assert unknown.graph().facts(*presented, scope=()).state == "unknown"

        held, earlier = paused, []
        for value in choices:
            fact = FactAnswer(key=key, value=value)
            report = stored(resume(held, [fact], earlier=earlier))
            facts = report.graph().facts(*presented, scope=())
            assert facts.state == "answered"
            assert [found.value for found in facts.observations] == [value]
            assert report.assertions.catalog.superseded == [row]
            assert report.assertions.quarantined == []
            held, earlier = Checkpoint.of_report(report), [fact]


MECHANISM = Assertion(
    subject=LOGIN,
    predicate="authentication-mechanism",
    value="unknown",
    basis="stated",
    origin="assertion-pass",
    reason="silent",
)


@pytest.mark.parametrize("value", ["``", "**", "_", "  "])
@pytest.mark.parametrize(
    "key",
    [
        ("", "", assertion_id(MECHANISM), "", "", ""),
        (LOGIN, "data_description", "", "", "", ""),
        (LOGIN, "authentication", "", "", "", ""),
        ("", "", "", "who rotates the keys?", "", ""),
    ],
    ids=["assertion", "attribute", "control", "subject"],
)
def test_an_answer_that_is_only_markup_is_refused(key, value):
    """It states nothing, and the gate would remove the row that it writes."""
    model = valid_model()
    (login,) = (flow for flow in model.data_flows if flow.id == LOGIN)
    login.data_description = "unknown"
    login.authentication = ElementControl(state="unknown")
    catalog = AssertionCatalog(subjects=[SUBJECTS["interaction"]], entries=[MECHANISM])

    check_fact_answers([FactAnswer(key=key, value="a token")], model, catalog)
    with pytest.raises(ValueError, match="only markup|is empty"):
        check_fact_answers([FactAnswer(key=key, value=value)], model, catalog)


def test_a_draft_that_names_nothing_is_refused_at_the_start(tiers):
    """The answer "I don't know" replaces it."""
    catalog, key = open_reference("credential-presented")
    client, store = seeded_client(tiers)
    job = finished_asking(store, catalog, key)
    stale = FactAnswer(key=key, value="a session cookie")
    asyncio.run(
        store.save_draft(job, WEB_OWNER, SentAnswers(facts=(stale,)), revision=0)
    )
    said = {"key": list(key), "value": "unknown", "detail": "a session cookie"}

    refused = answer(client, job, {"links": [], "facts": [], "revision": 1})
    started = answer(client, job, {"links": [], "facts": [said], "revision": 1})

    assert refused.status_code == 400
    assert "takes only" in refused.json()["message"]
    assert started.status_code == 200, started.text
