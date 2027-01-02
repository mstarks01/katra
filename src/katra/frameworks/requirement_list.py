"""The ``framework.toml`` of a framework that is only data: a list of requirements.

``level`` says what katra makes of the list. At ``view``, katra computes what the rules
of the folder find, and no model reads a text of it (ADR 0189). At ``model-findings``,
the list also holds the texts for a model (:class:`Judge`), and katra loads no folder of
this level.

**The folder is untrusted** (ADR 0187). Each text is one line with a limit.
"""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from katra.assertions import EXTRACTED, PredicateName
from katra.frameworks import unprojected_predicates
from katra.frameworks.folder import Closed, Version
from katra.graph_api import NodeType
from katra.rego_rules import Slug, TextLine

__all__ = ["MAX_REQUIREMENTS", "Judge", "ListedRequirement", "RequirementFile"]

MAX_REQUIREMENTS = 500
#: The most characters of a title that a model reads.
MAX_JUDGED_TITLE = 200


class Judge(Closed):
    """What a model needs to judge one requirement: what it asks, what shows a gap,
    what is no gap, and when it does not apply."""

    asks: Annotated[TextLine, Field(max_length=400)]
    gap: Annotated[TextLine, Field(max_length=300)]
    not_gap: Annotated[TextLine, Field(max_length=300)] | None = None
    excluded: Annotated[TextLine, Field(max_length=200)] | None = None


class ListedRequirement(Closed):
    """One requirement. It names what it is about, or why katra does not check it.
    ``reads`` names each predicate that its rule reads, and ``limit`` says what the
    rule cannot see."""

    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,39}$")]
    title: TextLine
    category: Slug
    level: Slug
    subject: frozenset[NodeType] = frozenset()
    reads: frozenset[PredicateName] = frozenset()
    limit: TextLine | None = None
    not_checked: TextLine | None = None
    judge: Judge | None = None

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        if bool(self.subject) == bool(self.not_checked):
            raise ValueError(f"{self.id} needs a `subject` or a `not_checked` reason")
        if unread := self.reads - (EXTRACTED.keys() & unprojected_predicates()):
            raise ValueError(f"{self.id}: no reader gives the facts {sorted(unread)}")
        return self


class RequirementFile(Closed):
    """``framework.toml`` of a framework that is only data. Its ``level`` is a claim of
    the folder, and the closed list that holds its name decides."""

    display_name: Annotated[TextLine, Field(max_length=40)]
    version: Version
    level: Literal["view", "model-findings"] = "view"
    categories: Annotated[dict[Slug, TextLine], Field(max_length=50)]
    levels: Annotated[tuple[Slug, ...], Field(max_length=10)]
    requirements: Annotated[
        tuple[ListedRequirement, ...], Field(min_length=1, max_length=MAX_REQUIREMENTS)
    ]

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        held = Counter(one.id for one in self.requirements)
        if twice := sorted(one for one, count in held.items() if count > 1):
            raise ValueError(f"{twice} are there two times")
        for one in self.requirements:
            if one.category not in self.categories or one.level not in self.levels:
                raise ValueError(f"{one.id} has a category or a level of no list")
            if self.level == "view" and one.judge:
                raise ValueError(f"{one.id} has a `judge`, and no model reads a view")
            if self.level == "model-findings" and len(one.title) > MAX_JUDGED_TITLE:
                raise ValueError(f"the title of {one.id} is too long for a model")
        if self.level == "model-findings" and not any(
            one.judge for one in self.requirements
        ):
            raise ValueError("no requirement has a `judge` for the model")
        return self

    def checked(self) -> dict[str, ListedRequirement]:
        """Each requirement that a rule decides, by its ID."""
        return {one.id: one for one in self.requirements if one.subject}
