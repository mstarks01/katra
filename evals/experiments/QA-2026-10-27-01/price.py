"""QA-2026-10-27-01-E1: which must-finds four insider lead rules newly lead.

Run from the repository root with the directory of a sweep's re-scored
artifacts::

    KATRA_OFFLINE=1 python evals/experiments/QA-2026-10-27-01/price.py <dir>

A must-find is newly led when no shipped rule in its lane names one of its
elements and a trial rule does, which is the overlap
:mod:`evals.harness.triggers` reads. Each row also says whether the sweep
missed that must-find, because a lead adds nothing where the lane already
found it.
"""

import json
import sys
from collections.abc import Iterator
from pathlib import Path

from evals.harness.reference import MUST_FIND, development_cases, load_corpus
from katra.candidates import Match, Rule, generate_candidates
from katra.frameworks import package_for
from katra.graph_api import RecordGraph, SystemGraph, graph_flows, graph_nodes


def _operations(graph: SystemGraph, flow: str) -> str:
    return graph.attribute(flow, "operations").value


def _writes(graph: SystemGraph) -> Iterator[tuple[str, str]]:
    for flow in graph_flows(graph):
        if _operations(graph, flow.id) != "read":
            yield flow.source, flow.destination


def writer_of_store(graph: SystemGraph) -> Iterator[Match]:
    """Every element that writes a store: the legitimate writer turned hostile."""
    stores = set(graph_nodes(graph, "store"))
    for flow in graph_flows(graph):
        if flow.destination in stores and _operations(graph, flow.id) != "read":
            yield (flow.id, flow.destination, flow.source), {}


def wide_writer(graph: SystemGraph) -> Iterator[Match]:
    """A process that writes two or more targets: one compromise, every target."""
    for process in graph_nodes(graph, "process"):
        targets = sorted({dst for src, dst in _writes(graph) if src == process})
        if len(targets) >= 2:
            yield (process, *targets), {}


def shared_entry(graph: SystemGraph) -> Iterator[Match]:
    """A process two callers reach: can one caller send what the other sends?"""
    for process in graph_nodes(graph, "process"):
        callers = sorted(
            {flow.source for flow in graph_flows(graph) if flow.destination == process}
        )
        if len(callers) >= 2:
            yield (process, *callers), {}


def principal_through_process(graph: SystemGraph) -> Iterator[Match]:
    """A non-process caller of a process that writes a store."""
    processes = set(graph_nodes(graph, "process"))
    stores = set(graph_nodes(graph, "store"))
    for inbound in graph_flows(graph):
        if inbound.destination not in processes or inbound.source in processes:
            continue
        for src, dst in _writes(graph):
            if src == inbound.destination and dst in stores:
                yield (inbound.source, inbound.destination, dst), {}


TRIAL_RULES = (
    Rule("trial-writer-of-store", "tampering", "", writer_of_store),
    Rule("trial-wide-writer", "elevation-of-privilege", "", wide_writer),
    Rule("trial-shared-entry", "elevation-of-privilege", "", shared_entry),
    Rule(
        "trial-through-process", "elevation-of-privilege", "", principal_through_process
    ),
)


def missed_must_finds(scores: Path) -> dict[tuple[str, int], str]:
    """(case, reference index) to loss cause, for every must-find the sweep missed."""
    missed = {}
    for path in scores.glob("*.json"):
        for case in json.loads(path.read_text())["losses"]:
            for loss in case["losses"]:
                if loss["must_find"]:
                    missed[case["case"], loss["reference_index"]] = loss["cause"]
    return missed


def main(scores: Path) -> None:
    missed = missed_must_finds(scores)
    package = package_for("stride")
    for rule in TRIAL_RULES:
        fired_total = 0
        rows = []
        for case in development_cases(load_corpus("evals/corpus")):
            graph = RecordGraph.of_projected(case.model, None)
            shipped = generate_candidates(graph, package.lanes, package.rules)
            fired = rule.fire(graph)
            fired_total += len(fired)
            for index, reference in enumerate(case.references.get("stride") or ()):
                if reference.tier != MUST_FIND or reference.lane != rule.lane:
                    continue
                targets = set(reference.affected_element_ids)
                led = any(
                    targets & set(candidate.element_ids)
                    for candidate in shipped[rule.lane].candidates
                )
                hits = [c for c in fired if targets & set(c.element_ids)]
                if led or not hits:
                    continue
                covers = any(targets <= set(c.element_ids) for c in hits)
                sweep = missed.get((case.id, index), "found or not run")
                rows.append(
                    f"  {case.id} ref {index} {reference.verb}"
                    f" {'covers' if covers else 'overlaps'} | sweep: {sweep}"
                )
        print(f"{rule.rule_id}: {fired_total} candidates, {len(rows)} newly led")
        print("\n".join(rows))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
