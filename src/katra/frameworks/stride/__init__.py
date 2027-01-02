"""STRIDE, this repository's original analysis, as a package.

The folder ``frameworks/stride/`` describes it (:mod:`katra.frameworks.folder`). This
module holds what reads its record: how a threat ranks, and the unit that it sits in.
"""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, ConfigDict

from katra.bands import Band, band_of
from katra.claims import SEVERITY_ORDER, Claim, derive_severity_level
from katra.frameworks import lane_of
from katra.frameworks.folder import load_folder, packaged
from katra.frameworks.stride.record import ID_FORMAT, DraftThreat

__all__ = ["STRIDE", "StrideOptions"]


class StrideOptions(BaseModel):
    """The job-level values STRIDE needs, of which there are none.

    A declared empty model rather than an absent member. Every package declares
    its options, so a caller submitting ``{"name": "stride"}`` is submitting a
    complete selection rather than relying on an omission, and ``extra="forbid"``
    means an option a caller invented for STRIDE is refused on the input ladder
    instead of being ignored.
    """

    model_config = ConfigDict(extra="forbid")


def _rank(claim: Claim) -> Band:
    """A threat's severity band: a critical threat first."""
    severity = cast(DraftThreat, claim).severity
    level = derive_severity_level(severity.likelihood, severity.impact)
    return band_of(SEVERITY_ORDER, level)


def _control_unit_of(claim: Claim) -> str:
    """A threat's lane, which is the finest unit a method with no catalog offers."""
    return lane_of(claim) or ""


STRIDE = packaged(
    load_folder("stride"),
    record=DraftThreat,
    id_template=ID_FORMAT,
    lane_field="category",
    options=StrideOptions,
    bands=SEVERITY_ORDER,
    rank=_rank,
    control_unit_of=_control_unit_of,
)
