"""Run the paired cases of stage B in three forms, offline (#3159).

The figures of stage B in ``neutral-record.md`` come from this script. Run it
from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_neutral_record_pairs.py

It copies ``src`` to a temporary folder, applies the two patches
``neutral-record-extension*.diff`` there, and runs itself again on that copy.
So the extended registry is real code: the same validity gate, typed graph and
Evidence Catalog read its rows. The repository does not change. The neutral record
holds the same rows, and the same readers read its view.

``--write`` stores the results in ``neutral-record-pairs-results.json``, and
``--check`` compares a new run with that file. This is a probe, not a gate. It
makes no model call.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RESULTS = HERE / "neutral-record-pairs-results.json"
PATCHES = ("neutral-record-extension.diff", "neutral-record-extension-heldout.diff")
sys.path.insert(0, str(HERE))

from neutral_record import diagram, encode  # noqa: E402
from neutral_record_pairs import PAIRS, Pair, Row, Rows  # noqa: E402

from katra.assertions import (  # noqa: E402
    REGISTRY,
    SUBJECT_PREFIXES,
    Assertion,
    AssertionCatalog,
    Qualifier,
    Subject,
    assertion_id,
    catalog_issues,
    support_span,
)
from katra.claims import Claim, Ground  # noqa: E402
from katra.graph_api import RecordGraph  # noqa: E402
from katra.system_model import SystemModel, control_from_text  # noqa: E402

LABEL = "System description"


def system() -> SystemModel:
    """One small diagram that holds the elements that the pairs name."""
    unknown = control_from_text("unknown")

    def node(prefix: str, name: str, **more: Any) -> dict[str, Any]:
        return {"id": f"{prefix}:{name}", "name": name.replace("-", " "), **more}

    def process(name: str) -> dict[str, Any]:
        return node(
            "process",
            name,
            trust_zone="boundary:site",
            technology="unknown",
            exposure="unknown",
            interface_kind="unknown",
        )

    def flow(source: str, target: str, label: str) -> dict[str, Any]:
        return {
            "id": f"flow:{source}>{target}>{label}",
            "name": label,
            "source": source,
            "destination": target,
            "protocol": "unknown",
            "authentication": unknown,
            "data_description": "unknown",
            "encryption_in_transit": unknown,
        }

    transmitter = "entity:pressure-transmitter"
    return SystemModel.model_validate(
        {
            "external_entities": [
                node(
                    "entity",
                    "pressure-transmitter",
                    kind="external-system",
                    trust_zone="boundary:site",
                )
            ],
            "processes": [process("shop"), process("shutdown-controller")],
            "data_stores": [
                node(
                    "store",
                    "orders",
                    trust_zone="boundary:site",
                    technology="unknown",
                    data_classification="unknown",
                    encryption_at_rest=unknown,
                )
            ],
            "data_flows": [
                flow("process:shop", "store:orders", "write"),
                flow(transmitter, "process:shutdown-controller", "pressure"),
            ],
            "trust_boundaries": [node("boundary", "site", kind="network")],
        }
    )


def subject_type(name: str) -> Any:
    prefix = name.split(":")[0]
    return next(kind for kind, held in SUBJECT_PREFIXES.items() if prefix in held)


def rows_catalog(rows: Rows) -> tuple[AssertionCatalog, str]:
    """The catalog of the rows, each with a quote from one Source."""
    sentences = [
        f"{s} {p} {v} is stated in line {i}." for i, (s, p, v, _) in enumerate(rows)
    ]
    text = "\n".join(sentences)
    names = sorted(
        {s for s, *_ in rows}
        | {v for _, p, v, _ in rows if REGISTRY[p].value == "reference"}  # type: ignore[index]
    )
    entries = []
    for (subject, predicate, value, scope), sentence in zip(
        rows, sentences, strict=True
    ):
        span = support_span(sentence, LABEL, text)
        assert span is not None
        entries.append(
            Assertion(
                subject=subject,
                predicate=predicate,
                value=value,
                scope=[Qualifier(kind=k, value=v) for k, v in scope.items()],  # type: ignore[arg-type]
                basis="stated",
                origin="assertion-pass",
                reason="silent" if value == "unknown" else None,
                support=[span],
            )
        )
    subjects = [
        Subject(id=n, type=subject_type(n), label=n.split(":")[-1]) for n in names
    ]
    return AssertionCatalog(subjects=subjects, entries=entries), text


def read(rows: Rows, pair: Pair) -> dict[str, Any]:
    """One variant as rows of the registry that this process holds.

    The rows go through the validity gate and the typed graph. Then they go
    through the neutral record, and the same readers read its view.
    """
    model = system()
    catalog, text = rows_catalog(rows)
    issues = catalog_issues(catalog, model=model, sources={LABEL: text}, sections=())
    graph = RecordGraph.of_extracted(model, catalog)
    found = facts_of(graph)
    cited = {
        ground.assertion for ground in graph.evidence().values() if ground.assertion
    }
    claim = Claim(
        id="claim-1",
        framework="asvs",
        framework_version="0",
        title=pair.rule[:80],
        description=pair.rule,
        grounds=[
            Ground(kind=kind_of(row), assertion=assertion_id(row))
            for row in catalog.entries
        ],
    )
    view, view_rows = diagram(json.loads(json.dumps(encode(model, catalog))))
    return {
        "gate issues": sorted(issue.issue.code for issue in issues),
        "conclusion": pair.decide(found),
        "each row can be cited": all(assertion_id(e) in cited for e in catalog.entries),
        "a claim with no element can cite the rows": len(claim.grounds) == len(rows),
        "disputes": len(graph.conflicts()),
        "neutral record": {
            "gate issues": sorted(
                issue.issue.code
                for issue in catalog_issues(
                    view_rows or AssertionCatalog(),
                    model=view,
                    sources={LABEL: text},
                    sections=(),
                )
            ),
            "conclusion": pair.decide(
                facts_of(RecordGraph.of_extracted(view, view_rows))
            ),
            "the same record": (view, view_rows) == (model, catalog),
        },
    }


def facts_of(graph: RecordGraph) -> list[Row]:
    return [
        (seen.subject, seen.predicate, seen.value, dict(seen.scope))
        for seen in graph.observations()
    ]


def kind_of(row: Assertion) -> Any:
    return "unknown-assertion" if row.value == "unknown" else "assertion"


def run(form: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in PAIRS:
        variants = getattr(pair, form)
        if not any(variants):
            out[pair.id] = {"held": "no"}
            continue
        seen = [read(rows, pair) for rows in variants]
        decided = tuple(one["conclusion"] for one in seen) == pair.conclusions
        out[pair.id] = {
            "held": "decided by code" if decided else "in words only",
            "variants": seen,
        }
    return out


def with_facts_removed() -> dict[str, str]:
    """What each rule says of the extended rows of variant B with no fact, and
    with each value unknown. A rule that answers has promoted a missing fact."""
    out = {}
    for pair in PAIRS:
        unknown = [(s, p, "unknown", scope) for s, p, _, scope in pair.extended[1]]
        answers = {pair.decide([]), pair.decide(unknown)}
        out[pair.id] = ", ".join(sorted(answers))
    return out


def unchecked_neutral_value() -> bool:
    """Whether the neutral form alone takes a date that is no date."""
    record = encode(system(), None)
    record["statements"].append(
        {
            "about": {"type": "banana", "key": "x"},
            "property": "grant-valid-until",
            "scope": [],
            "observations": [{"origin": "extraction", "value": "2027-99-99 whenever"}],
        }
    )
    view, _ = diagram(json.loads(json.dumps(record)))
    return bool(view == system())


def extended() -> dict[str, Any]:
    """The extended form, on a patched copy of the source."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder)
        shutil.copytree(
            ROOT / "src", copy / "src", ignore=shutil.ignore_patterns("__pycache__")
        )
        for item in ROOT.iterdir():
            if item.name not in ("src", ".git") and not (copy / item.name).exists():
                (copy / item.name).symlink_to(item)
        for name in PATCHES:
            subprocess.run(
                ["patch", "-p0", "-s", "-i", str(HERE / name)], cwd=copy, check=True
            )
        paths = os.pathsep.join([str(copy / "src"), str(copy)])
        done = subprocess.run(
            [sys.executable, str(HERE / Path(__file__).name), "--form", "extended"],
            cwd=copy,
            env=os.environ | {"PYTHONPATH": paths, "KATRA_OFFLINE": "1"},
            check=True,
            capture_output=True,
            text=True,
        )
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def added_lines(name: str) -> int:
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    return sum(line.startswith("+") and not line.startswith("+++") for line in lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--form", choices=("extended",))
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    if options.form:
        print(json.dumps(run(options.form)))
        return 0
    results = {
        "today": run("today"),
        "extended": extended(),
        "each rule with no fact, and with unknown facts": with_facts_removed(),
        "the neutral form alone takes a date that is no date": unchecked_neutral_value(),
        "lines that the patches add": {name: added_lines(name) for name in PATCHES},
    }
    text = json.dumps(results, indent=1)
    if options.check:
        same = json.loads(RESULTS.read_text(encoding="utf-8")) == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
