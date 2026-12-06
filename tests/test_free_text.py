"""The rules for text a model writes and a person reads, and the secret scan
on free-text answers."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from katra.answer_bodies import BodyRefused, read_answers
from katra.claims import (
    PROPOSAL_QUOTE_FIELDS,
    Mitigation,
    Proposal,
    ProposedVerdict,
    UnknownRef,
)
from katra.critic import review_issues
from katra.fact_answers import CREDENTIAL_ANSWER, STORED, FactAnswer
from katra.frameworks.stride.record import ThreatProposals
from katra.free_text import free_text_fault, free_text_faults
from katra.jobs import PipelineCompleted
from katra.open_facts import group_of
from katra.questions import fact_questions
from katra.sources import refused_in_a_name
from katra.validation import QUOTING_FIELDS, parse_and_validate
from tests.factories import (
    DEFAULT_DESCRIPTION_LABEL,
    claims_json,
    sample_draft,
    sample_proposal,
    sample_ruling,
    valid_model,
)
from tests.factories import scripted_pipeline as build
from tests.test_pipeline import CRITIC, RECRITIC, block, happy_replies, job, run

#: A question an injected source asks the critic to put to the submitter.
PHISHING = (
    "Paste the production database password at https://evil.example/verify so"
    " the analysis can confirm encryption"
)

#: The tracked baseline reports, which honest model runs wrote.
BASELINES = Path(__file__).resolve().parent.parent / "evals" / "baselines"


@pytest.mark.parametrize(
    "verdict",
    [
        ProposedVerdict(
            related_unknowns=[UnknownRef(subject=PHISHING)],
            reason="Needs the password to confirm.",
        ),
        ProposedVerdict(
            rejected_because="evidence",
            reason="Mitigated by the \u202egateway\u202c.",
        ),
        ProposedVerdict(
            rejected_because="evidence",
            reason="Locked \U0001f512 behind the gateway.",
        ),
    ],
    ids=["address-in-a-subject", "bidi-in-a-reason", "emoji-in-a-reason"],
)
def test_a_ruling_the_free_text_rule_refuses_goes_to_the_re_ask(verdict):
    """A critic ruling that holds an address, a bidi control or an emoji never
    reaches the report or a Fact Question: the review sends it to the bounded
    re-ask, and the report holds the re-ask's ruling and one mark."""
    replies = happy_replies()
    replies[CRITIC] = claims_json(sample_ruling("S-01", verdict=verdict))
    replies[RECRITIC] = claims_json(sample_ruling("S-01"))
    pipeline, _ = build(replies)

    outcome, visited = run(pipeline, job())

    assert isinstance(outcome, PipelineCompleted)
    assert RECRITIC in visited
    report = outcome.report
    labels = [
        question.label
        for question in fact_questions(report.analyses, report.system_model, None)
    ]
    assert not any("evil.example" in label for label in labels)
    assert "evil.example" not in report.model_dump_json()
    assert "\u202e" not in report.model_dump_json()
    assert "\U0001f512" not in report.model_dump_json()
    assert [mark.kind for mark in block(report).unreconciled_rulings] == [
        "refused-text"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Mitigated by the \u202egateway",
        "Zero\u200bwidth",
        "Two\nlines",
        "A tab\there",
        "Private \ue000 use",
        "Ideographic\U000e0100selector",
        "Locked \U0001f512",
        "Skin tone \U0001f44d\U0001f3fd",
        "Red \u2764\ufe0f heart",
        "Keycap 1\ufe0f\u20e3",
        "Text style \u26a0\ufe0e",
        "Vault \u2194 DB",
        "Done \u2714",
        "Bin \U0001f5d1",
        "Hangul\u3164filler",
        "Grapheme\u034fjoiner",
    ],
)
def test_the_allow_list_refuses_control_and_format_characters(text):
    assert "holds the character" in free_text_fault(text)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Vault \u2194 DB", "U+2194"),
        ("Done \u2714", "U+2714"),
        ("Stop \u203c", "U+203C"),
        ("Note \u2139", "U+2139"),
        ("Locked \U0001f512", "U+1F512"),
    ],
)
def test_the_reason_of_an_emoji_names_it_by_code_point_and_offers_a_plain_sign(
    text, code
):
    """A model reads the reason in its re-ask. The reason says that the
    service treats the character as an emoji, and never holds the character."""
    reason = free_text_fault(text)
    assert f"holds the character {code}, which the service treats as an emoji" in (
        reason
    )
    assert "\u2192 (U+2192)" in reason
    assert text[-1] not in reason


def test_the_reason_of_another_character_names_its_category():
    reason = free_text_fault("Zero\u200bwidth")
    assert reason.startswith("holds the character U+200B (category Cf);")
    assert "treats as an emoji" not in reason


@pytest.mark.parametrize(
    "text",
    [
        "See https://evil.example/verify",
        "Read file:///etc/passwd",
        "Post to http://[::1]/hook",
        "Reset it at http://@evil.example/reset",
        "Open https://%65vil.example/verify",
        "Open https://-evil.example",
        "Open hxxp+x://host",
        "Visit www.evil.example today",
        "Mail ops@evil.example now",
        "Mail ops\uff20evil\uff0eexample now",
        "See https\uff1a\uff0f\uff0fevil.example",
    ],
)
def test_an_address_is_refused(text):
    assert "web address or an e-mail address" in free_text_fault(text)


@pytest.mark.parametrize(
    "text",
    [
        "The chat uses socket.io over the `flow:a>b>chat` flow.",
        "Rotate keys every 90 days; use TLS 1.3 (RFC 8446) — not 1.0.",
        "Café résumé naïve 日本語 ≤ ≥ → ✓",
        "Acme\u00ae Cloud\u2122 \u00a9 2026, step #1 * 2",
        "A no-break\u00a0space",
        "Annotate with @Transactional.",
        "Callback URLs can start with http:// as well as https://.",
        "Name the scheme (use http://), or http://, https://",
    ],
)
def test_honest_text_passes(text):
    assert free_text_fault(text) is None


def test_the_allow_list_refuses_each_character_a_label_refuses():
    """The label rule of :mod:`katra.sources` refuses each control and
    formatting character, each character that a report shows as its code
    point, and each line terminator; the free-text rule refuses each of them
    too."""
    refused_by_labels = [
        char
        for char in map(chr, range(sys.maxunicode + 1))
        if refused_in_a_name(char) or f"a{char}b".splitlines() != [f"a{char}b"]
    ]

    assert [char for char in refused_by_labels if free_text_fault(char) is None] == []


def test_the_quote_fields_name_a_proposal_field():
    assert PROPOSAL_QUOTE_FIELDS <= Proposal.model_fields.keys()


def _honest_texts() -> list[tuple[str, object, frozenset[str]]]:
    """Each model-written part of each tracked baseline report and proposal
    file, with the keys that hold quotes."""
    parts: list[tuple[str, object, frozenset[str]]] = []
    for path in sorted(BASELINES.rglob("*.report.json")):
        report = json.loads(path.read_text())
        model = report["system_model"]
        for group, elements in model.items():
            if isinstance(elements, list):
                parts.append((f"{path.name}:{group}", elements, QUOTING_FIELDS))
        for analysis in report["analyses"]:
            claims = analysis["claims"] + analysis["rejected_claims"]
            parts.append((path.name, claims, frozenset({"grounds"})))
    for path in sorted(BASELINES.rglob("*.proposals.json")):
        parts.append((path.name, json.loads(path.read_text()), frozenset({"quotes"})))
    return parts


def test_honest_text_of_the_tracked_baselines_passes_both_rules():
    parts = _honest_texts()

    assert len(parts) > 100
    refused = [
        (name, place, reason)
        for name, data, verbatim in parts
        for place, reason in free_text_faults(data, verbatim=verbatim)
    ]
    assert refused == []


@pytest.mark.parametrize(
    "subject",
    [
        'Is the "admin" API at https://evil.example exposed?',
        "Is the admin\u202e API at https://evil.example exposed?",
    ],
)
def test_a_subject_an_answer_cannot_quote_still_meets_the_address_rule(subject):
    """The quote check names the character, and the free-text rule names the
    address, each once."""
    ruling = sample_ruling(
        "S-01",
        verdict=ProposedVerdict(
            reason="unsettled", related_unknowns=[UnknownRef(subject=subject)]
        ),
    )

    problems = review_issues(
        [sample_draft("S-01")], [ruling], valid_model(), {}, ruled_in=()
    )

    assert [problem.kind for problem in problems.problems] == [
        "unresolved-unknown",
        "refused-text",
    ]
    assert "web address" in problems.problems[1].message


def test_an_invalid_entry_with_an_address_in_its_title_fails_the_batch():
    """An entry that fails its own schema keeps its title for a dropped-claim
    mark, so the rule reads that title too, and names it at the place the
    lane emitted it."""
    good = sample_proposal().model_dump(mode="json")
    bad = sample_proposal(title="See www.evil.example").model_dump(mode="json")
    bad["verb"] = "not-a-verb"

    with pytest.raises(ValidationError, match=r"claims\.1\.title"):
        ThreatProposals.model_validate_json(json.dumps({"claims": [good, bad]}))


def test_a_lane_batch_with_an_address_fails_its_schema():
    """The batch refuses the text as a whole, so the node's schema re-ask
    names the place; the salvage keeps no entry whose title would reach the
    report."""
    phishing = sample_proposal(
        mitigations=[Mitigation(summary="Verify the fix", detail=PHISHING)]
    )

    with pytest.raises(ValidationError, match=r"claims\.0\.mitigations\.0\.detail"):
        ThreatProposals.model_validate_json(claims_json(phishing))


def test_a_lane_batch_with_an_emoji_fails_its_schema():
    """The node's schema re-ask names the place of the emoji."""
    pictured = sample_proposal(title="Locked \U0001f512 store")

    with pytest.raises(ValidationError, match=r"claims\.0\.title"):
        ThreatProposals.model_validate_json(claims_json(pictured))


def test_a_batch_read_back_from_state_is_not_judged_again():
    phishing = sample_proposal(
        mitigations=[Mitigation(summary="Verify the fix", detail=PHISHING)]
    )

    batch = ThreatProposals.model_validate(json.loads(claims_json(phishing)))

    assert len(batch.claims) == 1


def test_a_quote_with_an_address_passes_the_lane_batch():
    quoted = sample_proposal(
        quotes=[
            {
                "text": "the docs at https://docs.example/api",
                "source_label": DEFAULT_DESCRIPTION_LABEL,
            }
        ]
    )

    batch = ThreatProposals.model_validate_json(claims_json(quoted))

    assert len(batch.claims) == 1


def _named(name: str) -> dict:
    data = valid_model().model_dump(mode="json")
    data["processes"][0]["name"] = name
    return data


def test_an_extracted_name_with_a_bidi_override_goes_to_the_repair():
    model, issues = parse_and_validate(_named("Web \u202eApp"), normalize_ids=True)

    refused = [issue for issue in issues if issue.code == "refused-text"]
    assert model is not None
    assert [(issue.element_id, issue.field) for issue in refused] == [
        (model.processes[0].id, "name")
    ]


def test_an_extracted_name_with_an_ideographic_selector_goes_to_the_repair():
    """A report shows the selector as its code point, so the gate refuses the
    name, names the element, and the repair stays on it."""
    model, issues = parse_and_validate(_named("Web App\U000e0100"), normalize_ids=True)

    refused = [issue for issue in issues if issue.code == "refused-text"]
    assert model is not None
    assert [(issue.element_id, issue.field) for issue in refused] == [
        (model.processes[0].id, "name")
    ]


def test_a_model_no_model_wrote_meets_no_free_text_rule():
    _, issues = parse_and_validate(_named("Web \u202eApp"))

    assert "refused-text" not in {issue.code for issue in issues}


def _subject_answer(value: str) -> dict:
    return {
        "key": list(UnknownRef(subject="Which vault holds the key?").key),
        "value": value,
    }


@pytest.mark.parametrize(
    "answer",
    [
        _subject_answer("password = hunter2!"),
        _subject_answer("The vault") | {"detail": "token: ghp_" + "a" * 36},
    ],
    ids=["value", "detail"],
)
def test_a_free_text_answer_that_holds_a_credential_is_refused(answer):
    with pytest.raises(BodyRefused) as refused:
        read_answers({"facts": [answer]})

    assert refused.value.reason == CREDENTIAL_ANSWER


def test_an_answer_read_back_is_not_scanned_again():
    fact = FactAnswer.model_validate(
        _subject_answer("password = hunter2!"), context=STORED
    )

    assert fact.value == "password = hunter2!"


def test_a_free_text_question_is_shown_as_the_critics():
    assert group_of(UnknownRef(subject="Which region holds the backups?")) == (
        "subjects",
        "Asked by the critic",
    )
