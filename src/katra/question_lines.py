"""A question line: the one question a framework asks for one unit of its catalog.

A framework whose claims carry a catalog unit can hold one fixed question per
unit. A ``needs-info`` ruling on such a claim then asks that question about one
element, or about the whole application, and the critic chooses only which.
Code writes the words, so no model text reaches the person who answers
(:meth:`~katra.claims.Claim.question_line`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

#: What a question line asks about. ``element`` needs one element of the
#: model, ``system`` names none, and ``either`` takes one or none.
QuestionScope = Literal["element", "system", "either"]
#: How a page takes the answer to a question line: yes or no, the parts of a
#: fixed list, or free text. Each is a kind of
#: :data:`~katra.answer_forms.FormKind`, and a test holds the two together.
LineForm = Literal["choice", "facets", "text"]

#: The answers a ``choice`` line takes. A person can also answer "I don't
#: know" to any question, which is not a choice
#: (:attr:`~katra.fact_answers.FactAnswer.known`). A test holds this set equal
#: to :data:`~katra.answer_forms.YES_NO`.
LineChoice = Literal["yes", "no"]

QUESTION_SCOPES: tuple[QuestionScope, ...] = get_args(QuestionScope)
LINE_FORMS: tuple[LineForm, ...] = get_args(LineForm)
LINE_CHOICES: tuple[LineChoice, ...] = get_args(LineChoice)

#: Where an ``element`` or ``either`` line puts the element's words.
PLACEHOLDER = "{element}"
#: The longest line, with its follow-up (:meth:`QuestionLine.worded`). It
#: leaves the element's words at least 100 characters
#: of :data:`~katra.claims.SUBJECT_MAX_CHARS`, and a test holds the two.
LINE_MAX_CHARS = 200
#: The words an ``either`` line puts at its placeholder when it names no
#: element.
SYSTEM_WORDS = "the application"


@dataclass(frozen=True)
class FollowUp:
    """The text question that a ``choice`` line asks next, on one choice.

    It names no element: it reads "it" for the element its line names.
    """

    question: str
    opens_on: LineChoice


@dataclass(frozen=True)
class QuestionLine:
    """One unit's question, its scope and the kind of its answer form."""

    scope: QuestionScope
    form: LineForm
    line: str
    #: Who accepted the line's wording, its scope and its form; ``None``
    #: until the maintainer reads it.
    reviewed_by: str | None
    #: The question that a ``choice`` answer opens, or ``None``.
    follow_up: FollowUp | None

    def worded(self) -> str:
        """The line, with its follow-up after it where it has one.

        The answer page takes free text for every line, so one text asks
        both questions until the page reads the follow-up.
        """
        if self.follow_up is None:
            return self.line
        return f"{self.line} If {self.follow_up.opens_on}: {self.follow_up.question}"

    def shape_fault(self) -> str | None:
        """Why the line does not fit its scope, its form or its length, or
        ``None``.

        A ``system`` line holds no placeholder; an ``element`` or ``either``
        line holds one, and a follow-up holds none. Only a ``choice`` line has
        a follow-up. No line with its follow-up is longer than
        :data:`LINE_MAX_CHARS`.
        """
        holes = self.line.count(PLACEHOLDER)
        wanted = 0 if self.scope == "system" else 1
        if holes != wanted:
            return f"a {self.scope} line holds {wanted} {PLACEHOLDER}, not {holes}"
        if self.follow_up is not None:
            if self.form != "choice":
                return (
                    f"a {self.form} line has no follow-up; only a choice line has one"
                )
            if PLACEHOLDER in self.follow_up.question:
                return f"a follow-up holds no {PLACEHOLDER}"
        if len(self.worded()) > LINE_MAX_CHARS:
            return f"the line is longer than {LINE_MAX_CHARS} characters"
        return None

    def asked_of(self, place: str) -> str | None:
        """The question about ``place``, an element's words, or ``""`` for none.

        ``None`` where the line is about one element and ``place`` names none.
        A ``system`` line names no element, so it ignores ``place``.
        """
        if self.scope == "system":
            return self.worded()
        if not place and self.scope == "element":
            return None
        return self.worded().replace(PLACEHOLDER, place or SYSTEM_WORDS)
