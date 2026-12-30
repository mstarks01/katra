"""Can a finding about a procedure pass the pipeline? (#3159, question 5)

The figures on the procedural pairs in ``structured-knowledge-checks.md`` come
from this script. Run it from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_procedural_pairs.py

``--write`` stores the results in ``procedural-pairs-results.json``, and
``--check`` compares a new run with that file. It makes no model call.

``procedural-pairs.json`` holds six pairs. Each has one system document, one
sentence of a second document that differs, and the finding that a reviewer
expects. The script writes that finding as a lane would, and it runs the
service's own resolver and fan-in. So it shows what the service accepts. It does
not show that a lane would write the finding, or what the critic would rule.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from katra.analysis import joined_text
from katra.evidence import resolve_proposals
from katra.fan_in import join_drafts
from katra.frameworks import package_for
from katra.frameworks.stride.record import ThreatProposal
from katra.graph_api import RecordGraph
from katra.system_model import SystemModel
from tests.factories import drawn_model

HERE = Path(__file__).resolve().parent
PAIRS = HERE / "procedural-pairs.json"
RESULTS = HERE / "procedural-pairs-results.json"
STRIDE = package_for("stride")

#: The one diagram of each pair.
NETWORK = (
    ("Office", "Core", "Partner network"),
    (
        ("Staff", "entity", "Office"),
        ("Partner", "entity", "Partner network"),
        ("Identity service", "process", "Core"),
        ("Admin console", "process", "Core"),
        ("Deploy service", "process", "Core"),
        ("Export job", "process", "Core"),
        ("Records database", "store", "Core"),
        ("Audit log", "store", "Core"),
    ),
    (
        ("Staff", "Admin console", "manage records"),
        ("Admin console", "Identity service", "sign in"),
        ("Admin console", "Records database", "read and change records"),
        ("Admin console", "Audit log", "write change"),
        ("Deploy service", "Admin console", "deploy version"),
        ("Export job", "Records database", "read records"),
        ("Export job", "Partner", "send monthly file"),
    ),
)


def fate(
    model: SystemModel,
    sources: dict[str, str],
    pair: dict[str, Any],
    targets: list[str],
    quote: str,
) -> str:
    graph = RecordGraph.of_extracted(model, None)
    try:
        made = ThreatProposal.model_validate(
            {
                "title": pair["title"],
                "description": pair["expected"]["weak"],
                "affected_element_ids": targets,
                "verb": pair["verb"],
                "attacker_position": pair["attacker_position"],
                "severity": {
                    "likelihood": "medium",
                    "impact": "high",
                    "justification": "x",
                },
                "quotes": [{"text": quote, "source_label": "Operations handbook"}],
            }
        )
    except ValidationError:
        return "refused by the schema"
    text = joined_text(element.name for element in model.elements())
    resolved = resolve_proposals([made], graph.evidence(), STRIDE, pair["lane"], text)
    joined = join_drafts({pair["lane"]: resolved.drafts}, STRIDE, graph, sources)
    if joined.drafts:
        return "reaches the critic"
    return f"dropped: {joined.marks.dropped_claims[0].cause}"


def run() -> dict[str, Any]:
    held = json.loads(PAIRS.read_text(encoding="utf-8"))
    model = drawn_model(NETWORK)
    known = {element.id for element in model.elements()}
    counts: dict[str, Counter[str]] = {}

    def count(name: str, what: str) -> None:
        counts.setdefault(name, Counter())[what] += 1

    for pair in held["pairs"]:
        assert pair["target"] in known, pair["target"]
        weak = pair["variants"]["weak"]
        for variant, sentence in pair["variants"].items():
            sources = {
                "System description": held["documents"]["system"]["text"],
                "Operations handbook": sentence,
            }
            count(
                f"{variant}: the expected finding quotes the weak sentence",
                fate(model, sources, pair, [pair["target"]], weak),
            )
            if variant != "weak":
                count(
                    f"{variant}: the same finding quotes the sentence that is there",
                    fate(model, sources, pair, [pair["target"]], sentence),
                )
        sources["Operations handbook"] = weak
        count(
            "weak: the finding names no element",
            fate(model, sources, pair, [], weak),
        )
        count(
            "weak: the finding names a subject for the procedure",
            fate(model, sources, pair, [f"duty:{pair['id'].lower()}"], weak),
        )
    return {
        "pairs": len(held["pairs"]),
        "fates": {k: dict(v) for k, v in counts.items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    text = json.dumps(run(), indent=1)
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
