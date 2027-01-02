"""ASVS, a published standard, as a package.

The folder ``frameworks/asvs/`` describes it (:mod:`katra.frameworks.folder`). This
module holds what reads its record: how a claim ranks, and the requirement that it
rules on.

One lane is one chapter, and one lane is one **Model Tier** call, so a job runs a
``strong``-tier call for each chapter.

The package reports no pass. ASVS verification needs source code, configuration and the
development team, and a job carries prose. :mod:`katra.frameworks.asvs.record` says
what each **Verdict** state carries instead, and ``disclaimer.md`` tells the reader of
the report.
"""

from __future__ import annotations

from katra.bands import Band
from katra.claims import Claim
from katra.frameworks.asvs.catalog import (
    FOLDER,
    REQUIREMENT_BANDS,
    requirement_band,
)
from katra.frameworks.asvs.record import (
    ASVS_ID_FORMAT,
    AsvsOptions,
    DraftRequirementRuling,
    requirement_of,
)
from katra.frameworks.folder import packaged

__all__ = ["ASVS", "AsvsOptions"]


def _rank(claim: Claim) -> Band:
    """The level of the requirement that a claim rules on, level 1 first."""
    return requirement_band(requirement_of(claim.id))


def _control_unit_of(claim: Claim) -> str:
    """The requirement that a claim rules on: the finest grain of the catalog."""
    return DraftRequirementRuling.unit_of(claim)


ASVS = packaged(
    FOLDER,
    record=DraftRequirementRuling,
    id_template=ASVS_ID_FORMAT,
    lane_field="chapter",
    options=AsvsOptions,
    bands=REQUIREMENT_BANDS,
    rank=_rank,
    control_unit_of=_control_unit_of,
)
