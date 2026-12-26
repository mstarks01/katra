"""The shapes of an open-fact reference in the schema that a critic receives.

Where the claims of a framework hold no question line, the sent schema states
each reference as one of :data:`~katra.claims.REFERENCE_SHAPES`, so a
reference that names no open fact does not fit. Where they hold one, a
reference that names only an element, or nothing, asks the claim's line, and
the flat shape stays. The class validation does not change on either side.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from katra.claims import REFERENCE_SHAPES, ProposedVerdict, UnknownRef, Verdict
from katra.critic import review_issues
from katra.frameworks import SCHEMAS
from katra.frameworks.stride.record import ThreatRulings
from katra.graph_api import RecordGraph
from katra.provider import sent_schema
from katra.question_kinds import QUESTION_KINDS
from katra.system_model import attribute_names
from tests.factories import sample_draft, sample_ruling, valid_model

#: Each framework whose claims hold no question line, and each that holds one.
NO_LINE = sorted(
    name for name, s in SCHEMAS.items() if not s.ruled_record.QUESTION_LINES
)
LINED = sorted(name for name, s in SCHEMAS.items() if s.ruled_record.QUESTION_LINES)

#: An element of the sample model, one of its attributes, a question kind with
#: facets and one of its facets: each value the review accepts.
MODEL = valid_model()
ELEMENT = next(element for element in MODEL.elements() if attribute_names(element))
ATTRIBUTE = attribute_names(ELEMENT)[0]
KIND, FACET = next(
    (name, kind.facets[0].id) for name, kind in QUESTION_KINDS.items() if kind.facets
)

#: The references that name no open fact. The first is the one a Gemini critic
#: wrote on Vertex AI (#2799).
EMPTY = [
    {"element_id": ELEMENT.id, "facets": [], "question": "", "subject": ""},
    {},
    {"element_id": ELEMENT.id},
    {"element_id": ELEMENT.id, "attribute": ""},
    {"element_id": ELEMENT.id, "question": "", "facets": []},
    {"element_id": "", "question": KIND, "facets": []},
    {"subject": ""},
    {"assertion": ""},
]

#: One reference of each shape.
SOUND = {
    "question": {"element_id": ELEMENT.id, "question": KIND, "facets": [FACET]},
    "attribute": {"element_id": ELEMENT.id, "attribute": ATTRIBUTE},
    "subject": {"subject": "Is the admin API exposed?"},
    "assertion": {"assertion": "authentication-required:process:api"},
}


def _validator(framework: str) -> Draft202012Validator:
    """A validator of one reference against the sent rulings schema."""
    sent = sent_schema(SCHEMAS[framework].rulings)  # type: ignore[index]
    definitions = sent["$defs"]
    return Draft202012Validator({"$defs": definitions, **definitions["UnknownRef"]})


def test_the_sample_values_are_ones_the_review_accepts():
    """Without this, the agreement test below would pass on nothing."""
    assert NO_LINE, "no framework sends the shapes"
    assert set(SOUND) == set(REFERENCE_SHAPES)


@pytest.mark.parametrize("framework", sorted(SCHEMAS))
def test_the_shapes_follow_the_question_line_of_the_claims(framework):
    """A framework sends the shapes where its claims hold no question line."""
    schemas = SCHEMAS[framework]
    ref = sent_schema(schemas.rulings)["$defs"]["UnknownRef"]

    assert ("anyOf" in ref) == (not schemas.ruled_record.QUESTION_LINES)


@pytest.mark.parametrize("framework", NO_LINE)
@pytest.mark.parametrize("ref", EMPTY, ids=range(len(EMPTY)))
def test_a_reference_that_names_no_open_fact_does_not_fit(framework, ref):
    assert not _validator(framework).is_valid(ref)


@pytest.mark.parametrize("framework", NO_LINE)
@pytest.mark.parametrize("shape", sorted(SOUND))
def test_each_shape_fits(framework, shape):
    _validator(framework).validate(SOUND[shape])


@pytest.mark.parametrize("framework", NO_LINE)
def test_a_mixed_reference_does_not_fit(framework):
    """A closed shape holds one spelling, as :attr:`UnknownRef.sound` asks."""
    mixed = {**SOUND["question"], "subject": "Is the admin API exposed?"}

    assert not _validator(framework).is_valid(mixed)


def _review_accepts(ref: UnknownRef) -> bool:
    """Whether the review accepts ``ref`` as a sound reference on a draft of a
    framework whose claims hold no question line."""
    ruling = sample_ruling(
        "S-01",
        verdict=ProposedVerdict(reason="unsettled", related_unknowns=[ref]),
    )
    review = review_issues(
        [sample_draft("S-01")],
        [ruling],
        RecordGraph.of_projected(MODEL, None),
        ruled_in=(),
    )
    unresolved = [p for p in review.problems if p.kind == "unresolved-unknown"]
    return ref.sound and not unresolved


#: Each field of a reference, empty and with a value the review accepts.
_CHOICES: dict[str, tuple[Any, Any]] = {
    "element_id": ("", ELEMENT.id),
    "attribute": ("", ATTRIBUTE),
    "question": ("", KIND),
    "facets": ([], [FACET]),
    "subject": ("", "Is the admin API exposed?"),
    "assertion": ("", "authentication-required:process:api"),
}


@pytest.mark.parametrize(
    "values",
    list(itertools.product(*_CHOICES.values())),
    ids=lambda values: "-".join(str(int(bool(value))) for value in values),
)
def test_the_schema_and_the_review_hold_one_rule(values):
    """Each mix of empty and filled fields fits the schema exactly where the
    review accepts it as sound.

    The review also reads the system model and the quote rule, which no
    schema holds, so each filled value here passes both.
    """
    fields = dict(zip(_CHOICES, values, strict=True))
    sent = {name: value for name, value in fields.items() if value}

    fits = _validator(NO_LINE[0]).is_valid(sent)

    assert fits == _review_accepts(UnknownRef(**fields))


@pytest.mark.parametrize("framework", LINED)
@pytest.mark.parametrize("ref", [{}, {"element_id": ELEMENT.id}])
def test_a_framework_with_a_question_line_keeps_the_line_reference(framework, ref):
    """A reference that names only an element, or nothing, asks the line."""
    _validator(framework).validate(ref)


@pytest.mark.parametrize("ref", EMPTY, ids=range(len(EMPTY)))
def test_a_stored_reference_of_any_shape_still_loads(ref):
    """The shapes are a fact of the sent schema, not of validation."""
    verdict = Verdict.model_validate(
        {"status": "needs-info", "reason": "open", "related_unknowns": [ref]}
    )
    rulings = ThreatRulings.model_validate(
        {
            "claims": [
                sample_ruling(
                    verdict=ProposedVerdict(related_unknowns=[UnknownRef(**ref)])
                ).model_dump(mode="json")
            ]
        }
    )

    assert verdict.related_unknowns == [UnknownRef(**ref)]
    assert rulings.claims[0].verdict.related_unknowns == [UnknownRef(**ref)]
