"""Each ASVS question comes from the requirement's question line.

The critic chooses only the element; where it chooses none, the claim's
elements fill it. Code words the question from the line of the requirement the
draft rules on, and refuses a question about one element that reaches none or
several.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from katra.answer_forms import YES_NO
from katra.claims import SUBJECT_MAX_CHARS, ProposedVerdict, UnknownRef
from katra.critic import assemble_claims, review_issues
from katra.frameworks import FrameworkPackageError, schemas_for
from katra.frameworks.asvs import questions
from katra.frameworks.asvs.catalog import REQUIREMENTS
from katra.frameworks.asvs.questions import QUESTION_LINES, line_of
from katra.frameworks.asvs.record import RequirementRulingProposal
from katra.graph_api import RecordGraph
from katra.question_lines import (
    LINE_CHOICES,
    LINE_MAX_CHARS,
    SYSTEM_WORDS,
)
from katra.questions import question_fallback
from tests.factories import (
    asvs_claim_id,
    asvs_draft,
    sample_draft,
    sample_ruling,
    valid_model,
)

#: Words that only a model wrote, so a question that carries them did not come
#: from a line.
MODEL_WORDS = "Is the moon made of cheese?"

#: One requirement of each scope, by ID: its draft's chapter.
ELEMENT = "V1.2.4"
EITHER = "V1.1.1"
SYSTEM = "V2.1.1"


def _review(requirement: str, *refs: UnknownRef, model=None, elements=()):
    """Review one ruling on a draft of ``requirement`` that affects
    ``elements``."""
    draft = asvs_draft(
        id=asvs_claim_id(requirement),
        chapter=next(r.lane for r in REQUIREMENTS if r.id == requirement),
        affected_element_ids=list(elements),
    )
    ruling = RequirementRulingProposal(
        id=draft.id,
        verdict=ProposedVerdict(reason="rests on it", related_unknowns=list(refs)),
    )
    return review_issues(
        [draft],
        [ruling],
        RecordGraph.of_projected(model or valid_model(), None),
        ruled_in=(),
    )


def _asked(problems) -> list[str]:
    (ruling,) = problems.rulings
    return [ref.subject for ref in ruling.verdict.related_unknowns if ref.subject]


def test_the_scopes_of_the_chosen_requirements():
    scopes = [QUESTION_LINES[key].scope for key in (ELEMENT, EITHER, SYSTEM)]
    assert scopes == ["element", "either", "system"]


def test_a_choice_line_takes_yes_or_no():
    assert LINE_CHOICES == YES_NO


def _entry(**fields):
    return {
        "scope": "either",
        "form": "choice",
        "line": "Does {element} run shell commands?",
        "follow_up": {"question": "How does it quote them?", "opens_on": "yes"},
        "reviewed_by": None,
        **fields,
    }


def test_a_choice_line_with_a_follow_up_loads():
    line = line_of("V1.2.5", _entry())
    assert line.asked_of("Orders API") == (
        "Does Orders API run shell commands? If yes: How does it quote them?"
    )


@pytest.mark.parametrize("form", ["text", "facets"])
def test_the_loader_refuses_a_follow_up_on_a_line_that_is_not_a_choice(form):
    with pytest.raises(FrameworkPackageError, match="only a choice line"):
        line_of("V1.2.5", _entry(form=form))


def test_the_loader_refuses_a_follow_up_that_opens_on_no_choice():
    follow_up = {"question": "How does it quote them?", "opens_on": "maybe"}
    with pytest.raises(FrameworkPackageError, match="opens on one of"):
        line_of("V1.2.5", _entry(follow_up=follow_up))


def test_the_loader_refuses_an_element_in_a_follow_up():
    follow_up = {"question": "How does {element} quote them?", "opens_on": "yes"}
    with pytest.raises(FrameworkPackageError, match="no {element}"):
        line_of("V1.2.5", _entry(follow_up=follow_up))


@pytest.mark.parametrize(
    "line",
    [
        (
            "Which language does {element} use, and if it uses unmanaged code,"
            " which safe string and buffer functions prevent overflows?"
        ),
        "Does {element} accept rich HTML, and if so, which sanitizer cleans it?",
        (
            "Which contexts does {element} write values into, and how does it"
            " encode each one?"
        ),
        "Which hosts does {element} call? How does it check them?",
    ],
)
def test_the_loader_refuses_a_text_line_that_asks_two_questions(line):
    with pytest.raises(FrameworkPackageError, match="asks one question"):
        line_of("V1.2.5", _entry(form="text", line=line, follow_up=None))


def test_the_loader_refuses_a_follow_up_that_asks_two_questions():
    follow_up = {"question": "Which call? How does it quote?", "opens_on": "yes"}
    with pytest.raises(FrameworkPackageError, match="asks one question"):
        line_of("V1.2.5", _entry(follow_up=follow_up))


def test_each_follow_up_opens_on_a_choice_line():
    assert all(
        line.form == "choice" for line in QUESTION_LINES.values() if line.follow_up
    )


def test_the_table_keys_are_the_catalog_requirement_ids():
    assert list(QUESTION_LINES) == [requirement.id for requirement in REQUIREMENTS]


def test_the_maintainer_reviewed_every_line_and_the_table_says_so():
    """Provenance in a field the code reads, never in a sentence."""
    assert {line.reviewed_by for line in QUESTION_LINES.values()} == {"mstarks01"}


def _table(table: object, tmp_path, monkeypatch) -> None:
    """Point the loader at a file that holds ``table``."""
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(table), encoding="utf-8")
    monkeypatch.setattr(questions, "_PATH", path)


def _entries() -> dict[str, object]:
    return json.loads(questions._PATH.read_text(encoding="utf-8"))


def test_the_loader_refuses_a_table_that_misses_a_requirement(tmp_path, monkeypatch):
    entries = _entries()
    del entries[ELEMENT]
    _table(entries, tmp_path, monkeypatch)
    with pytest.raises(FrameworkPackageError, match=rf"missing \['{ELEMENT}'\]"):
        questions._load()


def test_the_loader_refuses_a_table_that_names_an_extra_requirement(
    tmp_path, monkeypatch
):
    entries = _entries()
    entries["V99.9.9"] = entries[ELEMENT]
    _table(entries, tmp_path, monkeypatch)
    with pytest.raises(FrameworkPackageError, match=r"extra \['V99.9.9'\]"):
        questions._load()


def test_the_loader_refuses_a_table_that_is_not_an_object(tmp_path, monkeypatch):
    _table(list(_entries().values()), tmp_path, monkeypatch)
    with pytest.raises(FrameworkPackageError, match="holds no JSON object"):
        questions._load()


def test_a_line_leaves_the_element_words_a_hundred_characters():
    assert SUBJECT_MAX_CHARS - LINE_MAX_CHARS >= 100


@pytest.mark.parametrize("requirement", [EITHER, SYSTEM])
def test_a_subject_the_critic_wrote_never_reaches_the_question(requirement):
    problems = _review(requirement, UnknownRef(subject=MODEL_WORDS))
    assert not problems
    assert _asked(problems) == [QUESTION_LINES[requirement].asked_of(SYSTEM_WORDS)]


def test_an_either_line_without_an_element_asks_about_the_application():
    problems = _review(EITHER, UnknownRef())
    (asked,) = _asked(problems)
    assert SYSTEM_WORDS in asked


def test_an_element_line_names_the_element_the_critic_chose():
    problems = _review(ELEMENT, UnknownRef(element_id="store:orders-db"))
    assert not problems
    assert _asked(problems) == [QUESTION_LINES[ELEMENT].asked_of("Orders DB")]
    (ruling,) = problems.rulings
    assert [ref.element_id for ref in ruling.verdict.related_unknowns] == [""]


def test_the_critic_s_words_beside_an_element_are_dropped():
    ref = UnknownRef(element_id="store:orders-db", subject=MODEL_WORDS)
    problems = _review(ELEMENT, ref)
    assert _asked(problems) == [QUESTION_LINES[ELEMENT].asked_of("Orders DB")]


@pytest.mark.parametrize(
    "ref", [UnknownRef(subject=MODEL_WORDS), UnknownRef()], ids=["subject", "empty"]
)
def test_an_element_question_that_names_no_element_goes_to_the_re_ask(ref):
    problems = _review(ELEMENT, ref)
    assert [problem.kind for problem in problems.problems] == ["unresolved-unknown"]
    assert "names no element" in problems.messages[0]
    assert problems.repairable == {asvs_claim_id(ELEMENT)}


def test_a_name_the_quote_rule_refuses_reads_as_its_id_and_fits_the_subject():
    model = valid_model()
    long_id = "store:" + "a" * 290
    (store,) = [s for s in model.data_stores if s.id == "store:orders-db"]
    renamed = store.model_copy(update={"id": long_id, "name": 'Orders "DB"'})
    model = model.model_copy(
        update={
            "data_stores": [renamed if s is store else s for s in model.data_stores]
        }
    )
    problems = _review(ELEMENT, UnknownRef(element_id=long_id), model=model)
    (asked,) = _asked(problems)
    assert len(asked) <= SUBJECT_MAX_CHARS
    assert "store:aaa" in asked and '"' not in asked


def test_a_claim_id_outside_the_catalog_has_no_line():
    draft = asvs_draft(id="v5.0.0-99.9.9", chapter="authentication")
    assert type(draft).question_line(draft) is None


def test_an_element_the_model_lacks_goes_to_the_re_ask():
    problems = _review(ELEMENT, UnknownRef(element_id="store:nowhere"))
    assert [problem.kind for problem in problems.problems] == ["unresolved-unknown"]
    assert "store:nowhere" in problems.messages[0]


def test_an_attribute_entry_keeps_its_spelling():
    ref = UnknownRef(element_id="store:orders-db", attribute="encryption_at_rest")
    problems = _review(ELEMENT, ref)
    (ruling,) = problems.rulings
    assert ruling.verdict.related_unknowns[0] == ref


def test_a_framework_with_no_lines_keeps_the_critic_s_subject():
    ruling = sample_ruling(
        "S-01",
        verdict=ProposedVerdict(
            reason="rests on it",
            related_unknowns=[UnknownRef(subject=MODEL_WORDS)],
        ),
    )
    problems = review_issues(
        [sample_draft("S-01")],
        [ruling],
        RecordGraph.of_projected(valid_model(), None),
        ruled_in=(),
    )
    assert _asked(problems) == [MODEL_WORDS]


class _Block:
    """A block that holds only its claims, which is all the count reads."""

    def __init__(self, claims: list[Any]) -> None:
        self.claims = claims

    def all_claims(self) -> list[Any]:
        return self.claims


def test_a_line_question_counts_as_typed_and_not_as_free_text():
    draft = asvs_draft(id=asvs_claim_id(EITHER), chapter="encoding-and-sanitization")
    ruling = RequirementRulingProposal(
        id=draft.id,
        verdict=ProposedVerdict(
            reason="rests on it", related_unknowns=[UnknownRef(subject=MODEL_WORDS)]
        ),
    )
    claims, _ = assemble_claims(
        [draft],
        [ruling],
        RecordGraph.of_projected(valid_model(), None),
        schemas_for("asvs"),
        ruled_in=(),
    )
    counted = question_fallback([cast(Any, _Block(claims))])
    assert (counted.typed, counted.free_text) == (1, 0)


CUSTOMER, WEB_APP, ORDERS_DB = "entity:customer", "process:web-app", "store:orders-db"
LOGIN = "flow:entity:customer>process:web-app>login"


def test_the_critic_s_element_wins_over_the_claim_s():
    ref = UnknownRef(element_id=ORDERS_DB)
    problems = _review(ELEMENT, ref, elements=(WEB_APP, CUSTOMER))
    assert not problems
    assert _asked(problems) == [QUESTION_LINES[ELEMENT].asked_of("Orders DB")]


@pytest.mark.parametrize("requirement", [ELEMENT, EITHER])
def test_the_claim_s_one_element_fills_a_question_with_no_element(requirement):
    problems = _review(requirement, UnknownRef(), elements=(ORDERS_DB,))
    assert not problems
    assert _asked(problems) == [QUESTION_LINES[requirement].asked_of("Orders DB")]


@pytest.mark.parametrize(
    ("elements", "words"),
    [
        ((CUSTOMER, WEB_APP), "Customer and Web App"),
        ((CUSTOMER, WEB_APP, ORDERS_DB), "Customer, Web App and Orders DB"),
    ],
)
def test_an_either_line_names_two_or_three_claim_elements_in_order(elements, words):
    problems = _review(EITHER, UnknownRef(), elements=elements)
    assert _asked(problems) == [QUESTION_LINES[EITHER].asked_of(words)]


def test_an_either_line_reads_the_application_past_three_elements():
    elements = (CUSTOMER, WEB_APP, ORDERS_DB, LOGIN)
    problems = _review(EITHER, UnknownRef(), elements=elements)
    assert _asked(problems) == [QUESTION_LINES[EITHER].asked_of(SYSTEM_WORDS)]


def test_an_either_line_reads_the_application_where_the_list_is_too_long():
    model = valid_model()
    long = {
        element.id: element.model_copy(update={"name": element.name + " x" * 60})
        for element in (*model.external_entities, *model.processes)
    }
    model = model.model_copy(
        update={
            "external_entities": [long[e.id] for e in model.external_entities],
            "processes": [long[e.id] for e in model.processes],
        }
    )
    problems = _review(EITHER, UnknownRef(), model=model, elements=(CUSTOMER, WEB_APP))
    assert _asked(problems) == [QUESTION_LINES[EITHER].asked_of(SYSTEM_WORDS)]


def test_an_element_line_on_a_claim_of_several_elements_goes_to_the_re_ask():
    problems = _review(ELEMENT, UnknownRef(), elements=(CUSTOMER, WEB_APP))
    assert [problem.kind for problem in problems.problems] == ["unresolved-unknown"]
    assert "affects several" in problems.messages[0]


def test_a_system_line_ignores_the_claim_s_elements():
    problems = _review(SYSTEM, UnknownRef(), elements=(ORDERS_DB,))
    assert _asked(problems) == [QUESTION_LINES[SYSTEM].worded()]
