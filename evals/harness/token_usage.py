"""``run.py usage``: the tokens one case uses, and the models that use them.

Reads each finished sweep record under a runs root and groups the records by
mode, framework selection and tier models. For each group it prints the mean
tokens per case, in total and per node. A record's ``node_usage`` sums every
case the sweep ran, so the mean divides by the cases the sweep ran: the
``cases`` list less the ``stopped`` list. A sweep record holds no time, so the
date range comes from the file times. It runs no model and reads no
credential.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, get_args

from pydantic import ValidationError

from evals.harness.instruments import usage_sum
from evals.harness.provenance import REPO_ROOT
from katra.frameworks import PACKAGES
from katra.graph import Lane
from katra.report import TokenUsage

RUNS_ROOT = REPO_ROOT / "evals" / "runs"
DEFAULT_PATTERN = "**/*.json"

#: The value printed where a record does not hold the field.
UNRECORDED = "unrecorded"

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
    """``node``, or its framework's lane-agent prefix and ``*`` for a lane agent."""
    for framework in PACKAGES:
        # The empty lane leaves the prefix that every lane of the framework shares.
        prefix = Lane(framework, "").node_name
        if node.startswith(prefix):
            return f"{prefix}*"
    return node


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


def read_sweep(path: Path) -> SweepUsage | None:
    """The usage of the sweep record at ``path``, or ``None`` for another file.

    ``None`` where the file is not a JSON object, holds no ``node_usage`` or an
    empty one, or ran no case. Raises :class:`OSError` or :class:`ValueError`
    for a file it cannot read, and :class:`~pydantic.ValidationError` for a
    usage record that :class:`~katra.report.TokenUsage` refuses.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    node_usage = raw.get("node_usage")
    cases = raw.get("cases")
    if not isinstance(node_usage, dict) or not node_usage:
        return None
    if not isinstance(cases, list):
        return None
    ran = len(set(cases) - set(raw.get("stopped") or ()))
    if not ran:
        return None
    return SweepUsage(
        key=(
            str(raw.get("mode", UNRECORDED)),
            frameworks_label(raw.get("frameworks")),
            models_label(raw.get("models")),
        ),
        cases=ran,
        day=datetime.fromtimestamp(path.stat().st_mtime, UTC).date(),
        nodes={
            node: TokenUsage.model_validate(fields)
            for node, fields in node_usage.items()
        },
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
    return f"  {name:28}{means}"


def render_group(key: GroupKey, group: Group) -> list[str]:
    """One group's block: its key, its counts and its mean tokens per case."""
    mode, frameworks, models = key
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
            f" file dates {group.first} to {group.last} (UTC)"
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
        paths = sorted(
            {
                path
                for pattern in patterns
                for path in root.glob(pattern)
                if path.is_file()
            }
        )
    except (NotImplementedError, ValueError) as error:
        print(f"cannot read the pattern: {error}", file=sys.stderr)
        return 1
    sweeps: list[SweepUsage] = []
    other = 0
    unreadable = 0
    for path in paths:
        try:
            sweep = read_sweep(path)
        except (OSError, ValueError, ValidationError):
            unreadable += 1
            continue
        if sweep is None:
            other += 1
        else:
            sweeps.append(sweep)
    lines: list[str] = []
    for key, group in grouped(sweeps).items():
        lines += [*render_group(key, group), ""]
    lines.append(
        f"Sweep records read: {len(sweeps)}. Other files skipped: {other}."
        f" Files unreadable: {unreadable}."
    )
    print("\n".join(lines))
    return 0
