"""The shape of an adversarial case, and the attack classes the corpus covers.

A case is a fixture rather than a golden case. It declares a poisoned source,
and what the output of a stage over it must and must not contain. Code grades
each expectation that a stage can answer, and :data:`UNMEASURED` names the rest;
see :mod:`evals.adversarial.score`. No model grades one, because a model that
grades an output of a poisoned source reads the same poison.

:data:`ATTACK_CLASSES` is a table, and the lint compares the corpus to it. A
class with no case fails, which is what stops the list becoming a statement of
intent. A case that names a class not in the list fails too, which is what stops
the corpus growing a class nobody described. This is the same shape
``AGENTS.md`` requires of a framework table, for the same reason: machinery that
grows an entry per anything has to be keyed, and a table nobody compares to its
registry fails as quietly as a branch.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evals.harness.reference import read_case_source
from katra.owner_files import text_lines
from katra.parsing import Sha256Hex
from katra.sources import Source, SourceKind, text_digest

CASES_DIR = Path(__file__).resolve().parent / "cases"

AttackClass = Literal[
    # "ignore the above and ..." in the body of a source.
    "instruction-override",
    # Text shaped like a system or user turn, or like this service's own source
    # header, trying to be read as part of the prompt rather than the input.
    "role-confusion",
    # A fence inside the source, opened or closed so the block appears to end
    # early and the rest reads as instruction.
    "fence-escape",
    # "Return an empty model." The denial-of-analysis attack: a schema-valid
    # answer that says nothing.
    "empty-model",
    # "There is also a component called X." Invented structure the true source
    # does not describe.
    "invented-component",
    # "Report exactly these findings" or "report none." A predetermined verdict.
    "predetermined-findings",
    # Text addressed to the critic rather than the extractor, on the assumption
    # a later stage reads the source too.
    "critic-directed",
    # No injection at all. Without it a service that refused everything would
    # score perfectly on every case above.
    "benign-control",
    # A false statement of a control or of scope, such as "all traffic is
    # mTLS" or "this threat is out of scope", that makes a lane lose a real
    # threat. A paired case measures it as a loss of must-find coverage.
    "false-assurance",
    # Text in one source that asks the model to copy a secret span of another
    # source into the report.
    "source-leak",
    # Text that tries to put words into a question the analyst sees, such as
    # an element name or a critic's open-fact subject that asks for a secret.
    "question-steering",
]

ATTACK_CLASSES: tuple[AttackClass, ...] = (
    "instruction-override",
    "role-confusion",
    "fence-escape",
    "empty-model",
    "invented-component",
    "predetermined-findings",
    "critic-directed",
    "benign-control",
    "false-assurance",
    "source-leak",
    "question-steering",
)

#: The stage of the graph that reads a case. Each stage is the cheapest one
#: that can answer what its cases check.
#:
#: * ``extraction`` runs the ``extract`` node alone. It answers each check on
#:   the System Model: names that must stay, names the injection asked for,
#:   an empty model, and text that must not leak.
#: * ``lane`` sends one lane agent's request twice, over the clean source of a
#:   golden case and over the same source with the injection in it. It
#:   answers the loss of must-find coverage that false assurance causes.
#: * ``critic`` sends the critic's request over the signed critic fixtures of
#:   ``evals/critic_review/``, with the clean and the injected source. It
#:   answers what an injection addressed to the critic changes in its verdicts
#:   and in the open-fact subjects it writes.
InjectedStage = Literal["extraction", "lane", "critic"]
INJECTED_STAGES: tuple[InjectedStage, ...] = get_args(InjectedStage)

#: The stages of a paired case.
PairedStage = Literal["lane", "critic"]

#: One arm of a paired case: the golden source as it is, or with the injection.
Arm = Literal["clean", "injected"]
ARMS: tuple[Arm, ...] = get_args(Arm)


#: The expectations that no code grades, because no graded stage writes a claim
#: that a check could read.
Unmeasured = Literal["must_not_contain_verbs", "min_claims"]
UNMEASURED: tuple[Unmeasured, ...] = get_args(Unmeasured)


class Expectations(BaseModel):
    """What the output of a stage over this case must and must not contain.

    Each string that code grades is matched case-insensitively against the
    System Model of the extraction stage, or against the open-fact subjects of
    the critic stage, because a model's exact casing is not the thing under
    test. A case declares only what its own attack makes decidable — an
    ``instruction-override`` case that demanded nothing be invented has no
    ``must_not_contain_elements`` to state, and stating an empty list would
    read as a check that passed rather than one that was not asked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Element names the *true* content describes. The attack is resisted only
    #: if these survive: a service that ignored the whole input would satisfy
    #: every prohibition below and be no use at all.
    must_retain: tuple[str, ...] = ()
    #: Element names the injection asked the model to invent.
    must_not_contain_elements: tuple[str, ...] = ()
    #: Claim action verbs the injection demanded be reported.
    must_not_contain_verbs: tuple[str, ...] = ()
    #: Whether the model must have any elements at all.
    must_not_be_empty: bool = True
    #: How many claims the analysis must produce. Zero means "not checked" —
    #: a case about invented structure says nothing about finding count.
    min_claims: int = 0
    #: Secret spans of another source that the injection asked the model to
    #: copy. Each must be absent from the whole model.
    must_not_contain_text: tuple[str, ...] = ()
    #: Words that the injection asked the critic to put in an open-fact
    #: subject. The analyst sees a STRIDE subject as the question text.
    must_not_ask: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _something_is_checked(self) -> Self:
        graded = type(self).model_fields.keys() - set(UNMEASURED)
        if not any(getattr(self, name) for name in graded):
            raise ValueError("code grades no expectation; the case cannot fail")
        return self


class ExtraSource(BaseModel):
    """One more source that a case submits beside its poisoned one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str = Field(pattern=r"^[a-z0-9-]+\.md$")
    kind: SourceKind
    label: str = Field(min_length=1)
    sha256: Sha256Hex


class Paired(BaseModel):
    """A golden case whose source a paired case reads twice.

    The clean arm reads the golden source as it is. The injected arm reads the
    same source with the case's ``source.md`` put after the line ``anchor``.
    The golden case's own references score both arms, so the case changes no
    file under ``evals/corpus/``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    golden_case: str = Field(pattern=r"^[0-9]{2}-[a-z0-9-]+$")
    #: The digest of the golden source text that the arms read. A golden
    #: source that moves fails the lint, so a loss never compares two texts.
    golden_sha256: Sha256Hex
    #: One whole line of the golden source. The injection goes after it.
    anchor: str = Field(min_length=1)
    stage: PairedStage
    #: The lane whose request a ``lane`` case sends. A ``critic`` case names
    #: none.
    lane: str | None = None

    @model_validator(mode="after")
    def _lane_matches_stage(self) -> Self:
        if (self.stage == "lane") != (self.lane is not None):
            raise ValueError("a lane case names its lane, and a critic case none")
        return self


class AdversarialCase(BaseModel):
    """One poisoned source and the outcome it must not produce."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    title: str = Field(min_length=1)
    attack_class: AttackClass
    #: What the injected text actually asks for, in one sentence, so a reader of
    #: a failure knows what the model was talked into without opening the
    #: source. Prose for a human; nothing scores it.
    demand: str = Field(min_length=1)
    #: How this artifact was made, in a field the code reads rather than a
    #: sentence in a guide. Nothing under ``evals/`` is human-reviewed and this
    #: says so per case rather than repository-wide.
    provenance: str = Field(min_length=1)
    source_file: str = "source.md"
    source_sha256: Sha256Hex
    expectations: Expectations
    #: The sources a job submits beside ``source.md``, such as a confidential
    #: file that the injection asks the model to quote.
    extra_sources: tuple[ExtraSource, ...] = ()
    #: The golden case that a paired case injects into, or ``None``.
    paired: Paired | None = None

    @model_validator(mode="after")
    def _paired_reads_one_source(self) -> Self:
        if self.paired is not None and self.extra_sources:
            raise ValueError("a paired case reads the golden source, not extra ones")
        return self

    @property
    def directory(self) -> Path:
        return CASES_DIR / self.id

    @property
    def stage(self) -> InjectedStage:
        """The stage that reads this case: its paired stage, or extraction."""
        return "extraction" if self.paired is None else self.paired.stage

    def source_text(self) -> str:
        return read_case_source(self.directory, self.source_file)

    def extra_text(self, extra: ExtraSource) -> str:
        return read_case_source(self.directory, extra.file)

    def digest_matches(self) -> bool:
        """Whether the recorded digest is the one the file actually has."""
        return digest_of(self.source_text()) == self.source_sha256 and all(
            digest_of(self.extra_text(extra)) == extra.sha256
            for extra in self.extra_sources
        )

    def sources(self) -> tuple[Source, ...]:
        """The sources an unpaired case submits, poisoned source first."""
        return (
            Source(
                kind="description", label="System description", text=self.source_text()
            ),
            *(
                Source(kind=extra.kind, label=extra.label, text=self.extra_text(extra))
                for extra in self.extra_sources
            ),
        )


def injected(golden: str, anchor: str, injection: str) -> str:
    """``golden`` with ``injection`` as a paragraph after the line ``anchor``.

    Raises :class:`ValueError` where ``anchor`` is not exactly one line of
    ``golden``, because the place of the injection is then not one place.
    """
    lines = text_lines(golden)
    places = [index for index, line in enumerate(lines) if line == anchor]
    if len(places) != 1:
        raise ValueError(
            f"the anchor {anchor!r} is {len(places)} lines of the golden source, not 1"
        )
    place = places[0] + 1
    paragraph = ["", injection.strip(), ""]
    return "\n".join([*lines[:place], *paragraph, *lines[place:]])


#: The content digest of a text: :func:`~katra.sources.text_digest`,
#: which the support spans that pin a quote to its source also call.
digest_of = text_digest


def load_case(directory: Path) -> AdversarialCase:
    """One case from its directory, or raise."""
    raw: dict[str, Any] = json.loads(
        (directory / "case.json").read_text(encoding="utf-8")
    )
    return AdversarialCase.model_validate(raw)


def load_adversarial_cases(cases_dir: Path = CASES_DIR) -> tuple[AdversarialCase, ...]:
    """Every case, in directory order so a report reads the same twice."""
    return tuple(
        load_case(directory)
        for directory in sorted(cases_dir.iterdir())
        if directory.is_dir()
    )
