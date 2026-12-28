"""Reading the fixture set and the corpus model its drafts are written against.

One home for both, because the CLI, the lints and the replay tests all need
them and three copies of "where the fixtures live" is three places to miss when
one moves.
"""

from __future__ import annotations

from pathlib import Path

from evals.critic_review.model import CriticFixture
from evals.harness.bundle import stored_model
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import load_case
from katra.file_reads import read_json
from katra.sources import Source
from katra.system_model import SystemModel

CASES_FILE = REPO_ROOT / "evals" / "critic_review" / "cases.json"


def load_fixtures(path: Path = CASES_FILE) -> list[CriticFixture]:
    """Every fixture in declared order, validated."""
    raw = read_json(path, ValueError)
    if not isinstance(raw, list):
        raise ValueError(f"{path}: holds no JSON list")  # noqa: TRY004 - the handlers of a loader catch a ValueError
    return [CriticFixture.model_validate(entry) for entry in raw]


def corpus_model(case_id: str) -> SystemModel:
    """The blessed model a fixture's ``case`` names.

    Read from the corpus rather than copied beside the fixtures, so a draft
    cannot quietly go on describing a system the corpus no longer holds.
    """
    path = CORPUS_DIR / case_id / "model.json"
    return stored_model(path)


def corpus_sources(case_id: str) -> tuple[Source, ...]:
    """The sources a fixture's case submits, as a job would carry them."""
    return load_case(CORPUS_DIR / case_id).sources


def source_text(case_id: str) -> str:
    """The submitted text a fixture's quotes must be found in."""
    return (CORPUS_DIR / case_id / "source.md").read_text(encoding="utf-8")
