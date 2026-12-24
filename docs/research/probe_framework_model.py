"""Count what the System Model, the assertion layer and the packages hold today.

Every repository number in ``framework-relationships.md`` comes from this
script. Run it from the repository root::

    uv run python docs/research/probe_framework_model.py

It reads the code under ``src/katra``, the corpus under ``evals/corpus`` and
the tracked file list of git. It makes no network call and no model call.

This is a probe, not a gate. It asserts nothing and fails no build.
"""

from __future__ import annotations

import ast
import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import get_args

from katra import actions, assertions, capabilities, model_gate, report, system_model
from katra.critic_round import MAX_CRITIC_BATCHES
from katra.frameworks import PACKAGES, NoRule, lane_calls, reads_capabilities
from katra.frameworks.stride import record as stride_record

CORPUS = Path("evals/corpus")
LINKS = Path("docs/research/framework-relationships-case-01-links.json")
OWN_SUBJECT_TYPES = frozenset(get_args(assertions.SubjectType)) - assertions.GRAPH_BOUND


def assertion_layer() -> None:
    """The registry: value kinds, references, projections and subject types."""
    registry = assertions.REGISTRY
    projected = {
        name: predicate.projects_into
        for name, predicate in registry.items()
        if predicate.projects_into
    }
    print("== assertion layer")
    print("predicates:", len(registry), "| extracted:", len(assertions.EXTRACTED))
    print("value kinds:", dict(Counter(p.value for p in registry.values())))
    print(
        "project into a field:",
        len(projected),
        "predicates,",
        len(set(projected.values())),
        "fields",
    )
    for name, predicate in registry.items():
        if predicate.value == "reference":
            subjects = ", ".join(sorted(predicate.subjects))
            referent = ", ".join(sorted(predicate.refers_to))
            print(f"  reference {name}: {subjects} -> {referent}")
    own = [n for n, p in registry.items() if p.subjects & OWN_SUBJECT_TYPES]
    print("subject types outside the graph:", sorted(OWN_SUBJECT_TYPES))
    print("predicates that admit one of them:", len(own))
    grant = registry["authorization-grant"]
    print("authorization-grant:", grant.value, "value, qualifiers", grant.requires)


def corpus_facts() -> None:
    """The corpus fact files: subjects outside the graph, and grant resources."""
    files = sorted(CORPUS.glob("*/facts.json"))
    rows = [
        row["assertion"]
        for path in files
        for row in json.loads(path.read_text())["rows"]
    ]
    own = [row for row in rows if row["subject_type"] in OWN_SUBJECT_TYPES]
    typed = [row for row in own if row["subject"].split(":")[0] in OWN_SUBJECT_TYPES]
    grants = [row for row in rows if row["predicate"] == "authorization-grant"]
    resources = [
        qualifier["value"]
        for row in grants
        for qualifier in row["scope"]
        if qualifier["kind"] == "resource"
    ]
    element_ids = [r for r in resources if system_model.element_prefix(r)]
    references = Counter(
        row["predicate"]
        for row in rows
        if assertions.REGISTRY[row["predicate"]].value == "reference"
    )
    print("== corpus facts")
    print("fact files:", len(files), "| facts:", len(rows))
    print(
        "subject outside the graph:",
        len(own),
        dict(Counter(row["subject_type"] for row in own)),
    )
    print("  written as a typed ID:", len(typed), "| as words:", len(own) - len(typed))
    print(
        "authorization-grant rows:",
        len(grants),
        "| resources:",
        len(resources),
        "| resources that are an Element ID:",
        len(element_ids),
    )
    print("reference rows by predicate:", dict(references))


def corpus_terms() -> None:
    """The distinct technology values and the distinct subjects outside the graph."""
    technology = set()
    for path in sorted(CORPUS.glob("*/model.json")):
        model = json.loads(path.read_text())
        for group in ("processes", "data_stores"):
            for element in model[group]:
                if element["technology"] != system_model.UNKNOWN:
                    technology.add(element["technology"])
    subjects = set()
    for path in sorted(CORPUS.glob("*/facts.json")):
        for row in json.loads(path.read_text())["rows"]:
            fact = row["assertion"]
            if fact["subject_type"] in OWN_SUBJECT_TYPES:
                subjects.add(fact["subject"].split(":", 1)[-1].replace("-", " "))
    print("== corpus terms")
    print("corpus models:", len(list(CORPUS.glob("*/model.json"))))
    print("distinct technology values:", len(technology))
    print("distinct subjects outside the graph:", len(subjects))


def packages() -> None:
    """What each package reads, and the most calls it adds to a job."""
    print("== packages")
    print("capability table:", len(capabilities.CAPABILITIES), "keys")
    print("verbs:", len(actions.ACTION_VERBS))
    print("attacker positions:", get_args(stride_record.AttackerPosition))
    print("critic batches at most:", MAX_CRITIC_BATCHES)
    for name, package in PACKAGES.items():
        readers = package.predicate_readers
        ruled = [p for p, reader in readers.items() if not isinstance(reader, NoRule)]
        lanes = len(package.lanes)
        calls = lanes * lane_calls(package) + 2 * MAX_CRITIC_BATCHES
        verb = package.record.model_fields["verb"]
        print(
            f"{name}: lanes {lanes}, calls for each lane at most "
            f"{lane_calls(package)}, calls at most {calls}, rules "
            f"{len(package.rules)}, units {len(package.units)}"
        )
        print(
            f"  capability keys read: {len(package.record.capability_keys())}"
            f" (reader runs: {reads_capabilities([name])})"
        )
        print(
            f"  predicates with no field that a rule reads: {len(ruled)}"
            f" of {len(readers)}"
        )
        print(f"  verb required: {verb.is_required()}")


def case_01_links() -> None:
    """How many reference threats of case 01 have an expected requirement."""
    threats = json.loads(LINKS.read_text())["threats"]
    linked = [threat for threat in threats if threat["requirements"]]
    links = sum(len(threat["requirements"]) for threat in threats)
    print("== case 01 expected links (unsigned)")
    print("threats:", len(threats), "| with a link:", len(linked), "| links:", links)


def _imports_system_model(path: str) -> bool:
    tree = ast.parse(Path(path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "katra.system_model":
                return True
            names = {alias.name for alias in node.names}
            if node.module == "katra" and "system_model" in names:
                return True
        if isinstance(node, ast.Import):
            if any(alias.name == "katra.system_model" for alias in node.names):
                return True
    return False


def _tracked(pattern: str) -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", pattern], capture_output=True, text=True, check=True
    )
    return listing.stdout.split()


def dependence() -> None:
    """Which files import the System Model module, and which files store a model."""
    print("== dependence on katra.system_model")
    skipped = ("evals/runs/", "evals/experiments/")
    for folder in ("src", "webapp", "evals", "tests"):
        files = [
            path for path in _tracked(f"{folder}/*.py") if not path.startswith(skipped)
        ]
        importers = sum(_imports_system_model(path) for path in files)
        print(f"{folder}: {importers} of {len(files)} Python files import it")
    baselines = [p for p in _tracked("evals/baselines/*") if p.endswith(".json")]
    print("JSON files under evals/baselines:", len(baselines))
    print("report schema version:", report.SCHEMA_VERSION)
    print("flow ID versions:", get_args(system_model.FlowIdVersion))
    print("largest enum a Gemini row keeps:", model_gate.MAX_GEMINI_ENUM_VALUES)
    lock = Path("uv.lock").read_text()
    rdf = [
        name for name in ("rdflib", "owlrl", "owlready2") if f'name = "{name}"' in lock
    ]
    print("RDF libraries in uv.lock:", rdf or "none")


def main() -> None:
    assertion_layer()
    corpus_facts()
    corpus_terms()
    packages()
    case_01_links()
    dependence()


if __name__ == "__main__":
    main()
