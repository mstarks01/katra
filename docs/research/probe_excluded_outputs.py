"""Why the replay of the neutral record left out 1,165 archived outputs (#3159).

The figures of check 1 in ``structured-knowledge-checks.md`` come from this
script, except those that the record names. Run it from the root of a clone
that holds the full history::

    KATRA_OFFLINE=1 uv run python docs/research/probe_excluded_outputs.py

``--replay`` also puts each recovered output, and each output that only a rule of
today refuses, through the neutral record. It takes about 20 minutes. ``--write`` stores the results in
``excluded-outputs-results.json``, and ``--check`` compares a new run with that
file. It makes no model call.

**The one adapter.** A sweep read the Sources of its own commit, and some sweeps
read a diagram in their place. The script gives each output the Sources that its
own sweep read, and it changes no value that a model wrote. Then today's gate
reads the output again.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from evals.harness.artifact import load_artifact  # noqa: E402
from evals.harness.bundle import extractions_from_reports  # noqa: E402
from evals.harness.paths import CORPUS_DIR, REPO_ROOT  # noqa: E402
from evals.harness.reference import GoldenCase, load_corpus  # noqa: E402
from katra.sources import Source  # noqa: E402
from katra.system_model import SystemModel  # noqa: E402

RESULTS = HERE / "excluded-outputs-results.json"
EMISSIONS = REPO_ROOT / "evals" / "emissions"
EXPERIMENTS = REPO_ROOT / "evals" / "experiments"
#: The diagram sets that a sweep read from a tracked folder.
FOLDERS = {
    "architecture diagram": EXPERIMENTS / "QA-2026-11-01-01" / "architecture",
    "drawn diagram": EXPERIMENTS / "QA-2026-10-31-04" / "drawn",
}

#: The primary reasons, in the order in which the script asks them.
ACCEPTED = "accepted by the first replay"
OTHER_INPUT = "the first replay gave it another input"
REFUSED_THEN = "refused on the day of its sweep"
NEWER_RULE = "accepted on its day, refused by a rule of today"


@cache
def shown(commit: str, path: str) -> str:
    done = subprocess.run(
        ["git", "show", f"{commit}:{path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    return done.stdout


def input_set(path: Path) -> str:
    """Which Sources a sweep read, as ``evals/emissions/README.md`` states it."""
    if "diagram" not in path.parent.name or "description" in path.stem:
        return "description"
    if "arch" in path.stem:
        return "architecture diagram"
    return "drawn diagram" if "drawn" in path.stem else "exported diagram"


def own_sources(case: GoldenCase, path: Path, commit: str) -> tuple[Source, ...]:
    name = input_set(path)
    if name == "description":
        folder = f"evals/corpus/{case.id}"
        meta = json.loads(shown(commit, f"{folder}/case.json"))
        return tuple(
            Source(
                kind=held["kind"],
                label=held["label"],
                text=shown(commit, f"{folder}/{held['file']}"),
            )
            for held in meta["sources"]
        )
    text = (
        (FOLDERS[name] / f"{case.id}.mmd").read_text(encoding="utf-8")
        if name in FOLDERS
        else shown(commit, f"evals/diagrams/{case.id}.mmd")
    )
    return (Source(kind="diagram", label="System diagram", text=text),)


@dataclasses.dataclass(frozen=True)
class Output:
    sweep: str
    case: str
    input_set: str
    reason: str
    #: The codes of the first replay, of today with the own input, and of the day.
    first: tuple[str, ...]
    now: tuple[str, ...]
    then: tuple[str, ...]
    elements: int
    flows: int
    unknown: int
    repaired: bool
    model: SystemModel | None


def codes(issues: Any) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                i["code"] if isinstance(i, dict) else getattr(i, "code", str(i))
                for i in issues
            }
        )
    )


def reason(first: tuple[str, ...], now: tuple[str, ...], then: tuple[str, ...]) -> str:
    if not first:
        return ACCEPTED
    if not now:
        return OTHER_INPUT
    return REFUSED_THEN if then else NEWER_RULE


def outputs() -> list[Output]:
    cases = load_corpus(CORPUS_DIR)
    found = []
    for path in sorted(EMISSIONS.rglob("*.json")):
        if path.parent.name.endswith(".reports"):
            continue
        artifact = load_artifact(path)
        if artifact.mode != "extraction":
            continue
        ran = [case for case in cases if case.id in artifact.cases]
        commit = artifact.commit.commit
        restored = [
            dataclasses.replace(case, sources=own_sources(case, path, commit))
            for case in ran
        ]
        first = extractions_from_reports(artifact, ran)
        again = extractions_from_reports(artifact, restored)
        for case, result in again.items():
            written = json.loads(
                (
                    path.parent / f"{path.stem}.reports" / f"{case}.extraction.json"
                ).read_text(encoding="utf-8")
            )
            held = (
                codes(first[case].issues),
                codes(result.issues),
                codes(written["issues"]),
            )
            model = result.extracted
            text = "" if model is None else model.model_dump_json()
            found.append(
                Output(
                    sweep=path.relative_to(EMISSIONS).as_posix(),
                    case=case,
                    input_set=input_set(path),
                    reason=reason(*held),
                    first=held[0],
                    now=held[1],
                    then=held[2],
                    elements=0 if model is None else len(model.elements()),
                    flows=0 if model is None else len(model.data_flows),
                    unknown=text.count('"unknown"'),
                    repaired=written.get("repair") is not None,
                    model=model,
                )
            )
    return found


def table(rows: list[Output], key: str) -> dict[str, dict[str, int]]:
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for row in rows:
        out[getattr(row, key)][row.reason] += 1
    return {name: dict(sorted(held.items())) for name, held in sorted(out.items())}


def complexity(rows: list[Output]) -> dict[str, Any]:
    """The median size of an output by its reason, inside one input set."""
    groups: dict[tuple[str, str], list[Output]] = defaultdict(list)
    for row in rows:
        kept = "passes today" if not row.now else "refused today"
        groups[row.input_set, kept].append(row)
    return {
        f"{name}, {kept}": {
            "outputs": len(held),
            "elements": statistics.median(row.elements for row in held),
            "flows": statistics.median(row.flows for row in held),
            "unknown values": statistics.median(row.unknown for row in held),
        }
        for (name, kept), held in sorted(groups.items())
    }


def within_cases(rows: list[Output]) -> dict[str, dict[str, int]]:
    """How far the median size of the refused outputs lies from the accepted, by case."""
    groups: dict[tuple[str, str], dict[bool, list[int]]] = defaultdict(
        lambda: {True: [], False: []}
    )
    for row in rows:
        groups[row.input_set, row.case][bool(row.now)].append(row.elements)
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for (name, _), held in sorted(groups.items()):
        if held[True] and held[False]:
            gap = statistics.median(held[True]) - statistics.median(held[False])
            out[name][f"{gap:+g}"] += 1
    return {name: dict(sorted(held.items())) for name, held in out.items()}


def replayed(rows: list[Output], wanted: str) -> dict[str, Any]:
    from probe_neutral_record import tally

    found = tally(
        (f"{row.sweep}:{row.case}", (row.model, None))
        for row in rows
        if row.reason == wanted and row.model is not None
    )
    return {
        name: found[name]
        for name in ("inputs", "holds", "fails", "lane texts compared")
    } | {
        "differs without positions": {
            k: len(v) for k, v in found["differs without positions"].items()
        }
    }


def run(replay: bool) -> dict[str, Any]:
    rows = outputs()
    refused = [row for row in rows if row.now]
    results: dict[str, Any] = {
        "outputs": len(rows),
        "primary reason": dict(Counter(row.reason for row in rows)),
        "left out by the first replay": sum(bool(row.first) for row in rows),
        "an object beside the issues, for each output that the gate refuses": all(
            row.model is not None for row in refused
        ),
        "codes today of the outputs that a newer rule refuses": _codes(
            row.now for row in rows if row.reason == NEWER_RULE
        ),
        "codes on the day of the outputs refused then": _codes(
            row.then for row in rows if row.reason == REFUSED_THEN
        ),
        "of those refused then, a repair ran": sum(
            row.repaired for row in rows if row.reason == REFUSED_THEN
        ),
        "accepted today and refused on the day": _codes(
            row.then for row in rows if not row.now and row.then
        ),
        "by input set": table(rows, "input_set"),
        "by case": table(rows, "case"),
        "by sweep": table(
            [dataclasses.replace(row, sweep=row.sweep.split("/")[0]) for row in rows],
            "sweep",
        ),
        "codes of the first replay, for the outputs with another input": _codes(
            row.first for row in rows if row.reason == OTHER_INPUT
        ),
        "median size, inside one input set": complexity(rows),
        "cases by the median elements refused minus accepted": within_cases(rows),
        "each refused output": [
            {
                "sweep": row.sweep,
                "case": row.case,
                "reason": row.reason,
                "today": row.now,
                "day": row.then,
            }
            for row in refused
        ],
    }
    if replay:
        results["replay of the recovered outputs"] = replayed(rows, OTHER_INPUT)
        results["replay of the outputs that a newer rule refuses"] = replayed(
            rows, NEWER_RULE
        )
    return results


def _codes(groups: Any) -> dict[str, int]:
    return dict(Counter(", ".join(group) for group in groups).most_common())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    text = json.dumps(run(options.replay), indent=1)
    if options.check:
        stored = json.loads(RESULTS.read_text(encoding="utf-8"))
        if not options.replay:
            stored.pop("replay of the recovered outputs", None)
        same = stored == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
