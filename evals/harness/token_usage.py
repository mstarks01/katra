"""``run.py usage``: the tokens one case uses, and the models that use them.

Reads each finished sweep record under a runs root through
:func:`~evals.harness.artifact.load_artifact`, and groups the records by mode,
framework selection and tier models. For each group it prints the mean tokens
per case, in total and per node. A record's ``node_usage`` sums every case the
sweep ran, so the mean divides by the cases in ``mode_output``
(:meth:`~evals.harness.artifact.EvalArtifact.ran_cases`). A sweep record holds
no time, so the date range comes from the file times. It runs no model and
reads no credential.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, get_args

from evals.harness.artifact import (
    EvalArtifact,
    NotAnArtifact,
    UnversionedArtifact,
    load_artifact,
)
from evals.harness.baseline import usage_of
from evals.harness.envelope import printable
from evals.harness.instruments import usage_sum
from evals.harness.provenance import REPO_ROOT
from katra.frameworks import PACKAGES
from katra.graph import Lane
from katra.markdown_loader import RESOLVE_ERRORS, inside
from katra.report import TokenUsage

RUNS_ROOT = REPO_ROOT / "evals" / "runs"
DEFAULT_PATTERN = "**/*.json"

#: The value printed where a record does not hold the field.
UNRECORDED = "unrecorded"

#: What one record can raise from the loader and its block readers: the
#: loader's own refusal, a nesting too deep to parse, and a ``node_usage`` of
#: the wrong shape.
FILE_ERRORS = (*RESOLVE_ERRORS, TypeError, AttributeError)

#: The token counts printed, each a :class:`~katra.report.TokenUsage` field.
Column = Literal[
    "prompt_tokens",
    "cached_prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "total_tokens",
]
COLUMNS: tuple[Column, ...] = get_args(Column)
HEADINGS: Mapping[Column, str] = {
    "prompt_tokens": "prompt",
    "cached_prompt_tokens": "cached",
    "completion_tokens": "completion",
    "reasoning_tokens": "reasoning",
    "total_tokens": "total",
}

#: One group: the mode, the framework selection and the tier models.
GroupKey = tuple[str, str, str]


@dataclass(frozen=True)
class SweepUsage:
    """The usage figures of one sweep record."""

    key: GroupKey
    cases: int
    day: date
    nodes: Mapping[str, TokenUsage]


@dataclass
class Group:
    """The sweep records of one group, folded."""

    records: int = 0
    cases: int = 0
    first: date = date.max
    last: date = date.min
    nodes: dict[str, TokenUsage] = field(default_factory=dict)

    def add(self, sweep: SweepUsage) -> None:
        self.records += 1
        self.cases += sweep.cases
        self.first = min(self.first, sweep.day)
        self.last = max(self.last, sweep.day)
        for node, usage in sweep.nodes.items():
            name = lane_group(node)
            running = self.nodes.get(name)
            self.nodes[name] = usage if running is None else usage_sum(running, usage)


def lane_group(node: str) -> str:
    """``node``, or its framework's lane-agent prefix and ``*`` for a lane agent.

    The longest prefix is tried first, so a framework whose name starts with
    another framework's name keeps its own lanes.
    """
    # The empty lane leaves the prefix that every lane of the framework shares.
    prefixes = sorted(
        (Lane(framework, "").node_name for framework in PACKAGES), key=len, reverse=True
    )
    for prefix in prefixes:
        if node.startswith(prefix):
            return f"{prefix}*"
    return node


def shown(text: str) -> str:
    """``text`` with each control character written as its escape, on one line."""
    return printable(text).replace("\n", r"\n")


def frameworks_label(frameworks: object) -> str:
    """The framework selection a record holds, or :data:`UNRECORDED`."""
    if not isinstance(frameworks, list):
        return UNRECORDED
    return ", ".join(sorted(map(str, frameworks))) or "none"


def _pair(selection: object) -> str:
    if not isinstance(selection, dict):
        return UNRECORDED
    return "/".join(
        str(selection.get(part, UNRECORDED)) for part in ("vendor", "model")
    )


def models_label(models: object) -> str:
    """Each tier's vendor and model, then each node override, from ``models``.

    A record with no ``models`` block, or a block with no ``tiers``, reads as
    :data:`UNRECORDED` in that place.
    """
    if not isinstance(models, dict):
        return UNRECORDED
    tiers = models.get("tiers")
    if isinstance(tiers, dict):
        parts = [f"{tier} {_pair(tiers[tier])}" for tier in sorted(tiers)]
    else:
        parts = [f"tiers {UNRECORDED}"]
    overrides = models.get("nodes")
    if isinstance(overrides, dict):
        parts += [f"node {node} {_pair(overrides[node])}" for node in sorted(overrides)]
    return "; ".join(parts)


@dataclass(frozen=True)
class Record:
    """One sweep record as the loader and its block readers give it."""

    artifact: EvalArtifact
    nodes: Mapping[str, TokenUsage]
    ran: int


def read_record(path: Path) -> Record | None:
    """The sweep record at ``path``, or ``None`` where it holds no ``node_usage``.

    Raises :class:`~evals.harness.artifact.NotAnArtifact` for a JSON value that
    is not an object, :class:`~evals.harness.artifact.UnversionedArtifact` for
    an object with no ``artifact_version``, and an error of :data:`FILE_ERRORS`
    for a record that the
    loader or a block reader refuses.
    """
    artifact = load_artifact(path)
    if not artifact.carries("node_usage"):
        return None
    return Record(artifact, usage_of(artifact), len(artifact.ran_cases()))


def sweep_usage(record: Record) -> SweepUsage | None:
    """The usage figures of ``record``, or ``None`` where it has none or ran no
    case."""
    if not record.nodes or not record.ran:
        return None
    artifact = record.artifact
    frameworks = (
        artifact.block("frameworks") if artifact.carries("frameworks") else None
    )
    models = artifact.block("models") if artifact.carries("models") else None
    return SweepUsage(
        key=(artifact.mode, frameworks_label(frameworks), models_label(models)),
        cases=record.ran,
        day=datetime.fromtimestamp(artifact.path.stat().st_mtime, UTC).date(),
        nodes=record.nodes,
    )


def grouped(sweeps: Iterable[SweepUsage]) -> dict[GroupKey, Group]:
    """The sweeps folded by group, the group with the newest file last."""
    groups: dict[GroupKey, Group] = {}
    for sweep in sweeps:
        groups.setdefault(sweep.key, Group()).add(sweep)
    return dict(sorted(groups.items(), key=lambda item: (item[1].last, item[0])))


def _row(name: str, usage: TokenUsage, cases: int) -> str:
    means = "".join(
        f" {round(getattr(usage, column) / cases):>12,}" for column in COLUMNS
    )
    return f"  {shown(name):28}{means}"


def render_group(key: GroupKey, group: Group) -> list[str]:
    """One group's block: its key, its counts and its mean tokens per case."""
    mode, frameworks, models = map(shown, key)
    total = TokenUsage()
    for usage in group.nodes.values():
        total = usage_sum(total, usage)
    dearest = sorted(group.nodes.items(), key=lambda item: -item[1].total_tokens)
    headings = "".join(f" {HEADINGS[column]:>12}" for column in COLUMNS)
    return [
        f"mode {mode} | frameworks {frameworks}",
        f"models {models}",
        (
            f"records {group.records}, cases {group.cases},"
            f" file dates {group.first} to {group.last}"
            " (UTC file modification times, not run times)"
        ),
        f"  {'mean tokens per case':28}{headings}",
        _row("all nodes", total, group.cases),
        *(_row(node, usage, group.cases) for node, usage in dearest),
    ]


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "patterns",
        nargs="*",
        default=[DEFAULT_PATTERN],
        help=f"file globs under --root to read (default {DEFAULT_PATTERN!r})",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=RUNS_ROOT,
        help="the runs root to read (default: this repository's evals/runs)",
    )


def command_usage(args: argparse.Namespace) -> int:
    """Print the mean tokens per case of each group. It runs no model."""
    root: Path = args.root
    patterns: Sequence[str] = args.patterns
    try:
        matches = {path for pattern in patterns for path in root.glob(pattern)}
    except (NotImplementedError, ValueError) as error:
        print(f"cannot read the pattern: {error}", file=sys.stderr)
        return 1
    paths = sorted(path for path in matches if inside(root, path))
    outside = sum(1 for path in matches if path.is_file() and not inside(root, path))
    sweeps: list[SweepUsage] = []
    other = 0
    refused = 0
    for path in paths:
        try:
            record = read_record(path)
        except (NotAnArtifact, UnversionedArtifact):
            other += 1
            continue
        except FILE_ERRORS:
            refused += 1
            continue
        sweep = None if record is None else sweep_usage(record)
        if sweep is None:
            other += 1
        else:
            sweeps.append(sweep)
    lines: list[str] = []
    for key, group in grouped(sweeps).items():
        lines += [*render_group(key, group), ""]
    lines.append(
        f"Sweep records read: {len(sweeps)}. Other files skipped: {other}."
        f" Files refused by the loader: {refused}."
        f" Matches outside the root refused: {outside}."
    )
    print("\n".join(lines))
    return 0
