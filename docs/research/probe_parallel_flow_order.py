"""Does the order of parallel data flows change what a lane is told? (#3159)

The figures of check 2 in ``structured-knowledge-checks.md`` come from this
script, except those that the record names. Run it from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_parallel_flow_order.py

``--archive`` adds the archived extraction outputs, which takes some minutes.
``--write`` stores the results in ``parallel-flow-order-results.json``, and
``--check`` compares a new run with that file. It makes no model call.

One system has a gateway in no trust boundary. Two data flows come in to it from
one zone, and two go out of it to another. In the control, the flows of a pair
state the same facts. In each variant, one fact of one flow differs. The script
puts the four flows in each of their 24 orders, and it compares what the lanes of
STRIDE and of ASVS read.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from itertools import permutations
from pathlib import Path
from typing import Any

from evals.harness.artifact import load_artifact
from evals.harness.bundle import extractions_from_reports
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import load_corpus
from katra import analysis, graph_api
from katra.assertions import (
    Assertion,
    AssertionCatalog,
    AssertionRecord,
    Qualifier,
    Subject,
    support_span,
)
from katra.claims import FrameworkName
from katra.graph import preparation_inputs
from katra.graph_state import STATE_BOUNDARY_CROSSINGS
from katra.markdown_loader import MarkdownLoader
from katra.preparation import Preparation, derive_preparation
from katra.system_model import DataFlow, ElementControl, SystemModel
from tests.factories import drawn_model, repo_package_loaders

RESULTS = Path(__file__).resolve().parent / "parallel-flow-order-results.json"
FRAMEWORKS: tuple[FrameworkName, ...] = ("asvs", "stride")
OPTIONS: dict[str, dict[str, object]] = {"asvs": {"level": 2}, "stride": {}}
LOADERS = repo_package_loaders(FRAMEWORKS)
DOMAINS = MarkdownLoader(REPO_ROOT / "domains")

NETWORK = (
    ("Office", "Core"),
    (
        ("Browser", "entity", "Office"),
        ("Gateway", "process", None),
        ("Orders API", "process", "Core"),
    ),
    (
        ("Browser", "Gateway", "place order"),
        ("Browser", "Gateway", "open support chat"),
        ("Gateway", "Orders API", "relay order"),
        ("Gateway", "Orders API", "relay support chat"),
    ),
)
#: The flows that differ, by their place: the second flow in and the second out.
PLACES = {"flow in": 1, "flow out": 3}
MTLS = ElementControl(state="stated", detail="mutual TLS")
TLS = ElementControl(state="stated", detail="TLS 1.3")
SOURCE = "System description"

Change = Callable[[DataFlow], None]
#: The lane, the rule and the elements of a lead.
Lead = tuple[str, str, tuple[str, ...]]


def _set(**fields: Any) -> Change:
    def change(flow: DataFlow) -> None:
        for name, value in fields.items():
            setattr(flow, name, value)

    return change


#: One security-relevant fact each. ``environment`` is a row of the catalog.
CHANGES: Mapping[str, Change] = {
    "authentication absent": _set(authentication=ElementControl(state="absent")),
    "authentication unknown": _set(authentication=ElementControl(state="unknown")),
    "encryption absent": _set(encryption_in_transit=ElementControl(state="absent")),
    "sensitive data, protected": _set(
        assets=["pii"], data_description="customer names and addresses"
    ),
    "environment": _set(),
}


def base() -> SystemModel:
    """The system with each flow authenticated, encrypted and known."""
    model = drawn_model(NETWORK)
    for flow in model.data_flows:
        _set(
            authentication=MTLS,
            encryption_in_transit=TLS,
            protocol="HTTPS",
            operations="write",
            data_description="order lines",
        )(flow)
    return model


def scoped_rows(model: SystemModel, flow_id: str) -> AssertionCatalog:
    """Each flow is encrypted in production, and ``flow_id`` is not in test."""
    rows = [(flow.id, "TLS 1.3", "production") for flow in model.data_flows]
    rows.append((flow_id, "absent", "test"))
    lines = [f"{subject} {value} {where}." for subject, value, where in rows]
    text = "\n".join(lines)
    entries = []
    for (subject, value, where), line in zip(rows, lines, strict=True):
        span = support_span(line, SOURCE, text)
        assert span is not None
        entries.append(
            Assertion(
                subject=subject,
                predicate="transport-encryption",
                value=value,
                scope=[Qualifier(kind="environment", value=where)],
                basis="stated",
                origin="assertion-pass",
                support=[span],
            )
        )
    subjects = [
        Subject(id=f.id, type="interaction", label=f.name) for f in model.data_flows
    ]
    return AssertionCatalog(subjects=subjects, entries=entries)


def prepared(model: SystemModel, catalog: AssertionCatalog | None) -> Preparation:
    record = (
        None
        if catalog is None
        else AssertionRecord(proposed=len(catalog.entries), catalog=catalog)
    )
    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), record)
    return derive_preparation(inputs, OPTIONS, FRAMEWORKS, DOMAINS, LOADERS)


def orders(model: SystemModel) -> Iterator[SystemModel]:
    for flows in permutations(model.data_flows):
        yield model.model_copy(update={"data_flows": list(flows)})


def leads(found: Preparation, framework: FrameworkName | None = None) -> set[Lead]:
    return {
        (lane, lead.rule_id, tuple(sorted(lead.element_ids)))
        for name, lanes in found.lanes.items()
        if framework in (None, name)
        for lane, group in lanes.inputs.candidates.items()
        for lead in group.candidates
    }


def is_path(lead: Lead) -> bool:
    return lead[1].endswith("path-through-unplaced-element")


def measure(
    model: SystemModel, flow_id: str, catalog: AssertionCatalog | None
) -> dict[str, Any]:
    """What the orders of the flows change in what the lanes read of ``flow_id``."""
    seen = [prepared(ordered, catalog) for ordered in orders(model)]
    out: dict[str, Any] = {"orders": len(seen)}
    for framework in FRAMEWORKS:
        own, paths, others, hidden = set(), set(), set(), 0
        for one in seen:
            found = leads(one, framework)
            mine = {rule for _, rule, ids in found if flow_id in ids}
            ruled = {rule for rule in mine if "path-through" not in rule}
            own.add(tuple(sorted(ruled)))
            paths.add(tuple(sorted(filter(is_path, found))))
            others.add(tuple(sorted(lead for lead in found if not is_path(lead))))
            hidden += not mine
        assert len(own) == 1
        out[framework] = {
            "own leads of the flow": list(own.pop()),
            "each lead of another rule is the same": len(others) == 1,
            "sets of path leads": len(paths),
            "path leads": sorted({len(found) for found in paths}),
            "orders where no lead names the flow": hidden,
        }
    out["orders where the crossing shows the flow"] = sum(
        flow_id in one.rendered[STATE_BOUNDARY_CROSSINGS] for one in seen
    )
    out["orders where the model shows the flow"] = sum(
        flow_id in prepared_model_text(one) for one in seen
    )
    out["the set of evidence rows is the same"] = (
        len({frozenset(one.graph.evidence()) for one in seen}) == 1
    )
    texts = [
        {name: sorted(text.splitlines()) for name, text in one.rendered.items()}
        for one in seen
    ]
    out["lane texts with other lines, in any order"] = sorted(
        name for name in texts[0] if any(one[name] != texts[0][name] for one in texts)
    )
    out["evidence rows of the flow"] = sorted(
        {sum(flow_id in key for key in one.graph.evidence()) for one in seen}
    )
    return out


def prepared_model_text(found: Preparation) -> str:
    return " ".join(node.id for node in found.graph.nodes())


def variants() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for place, index in PLACES.items():
        model = base()
        out[f"control, {place}"] = measure(model, model.data_flows[index].id, None)
        for name, change in CHANGES.items():
            model = base()
            flow = model.data_flows[index]
            change(flow)
            catalog = scoped_rows(model, flow.id) if name == "environment" else None
            out[f"{name}, {place}"] = measure(model, flow.id, catalog)
    return out


# --- Two other rules for a Through Path --------------------------------------


def signature(flow: DataFlow) -> tuple[Any, ...]:
    """What a lead can say of a flow, apart from its name."""
    return (
        flow.authentication.state,
        flow.encryption_in_transit.state,
        flow.operations,
        tuple(sorted(flow.assets)),
    )


def enumerated(model: SystemModel, key: Callable[[DataFlow], Any]) -> list[Any]:
    """Each Through Path, with one flow in and one flow out for each ``key``."""
    crossings = analysis.crossings_by_flow(model)
    found = []
    for element in model.zoned_elements():
        if element.trust_zone != "unknown":
            continue
        ins: dict[Any, DataFlow] = {}
        for flow in analysis.inbound_flows(model, element.id):
            ins.setdefault((crossings[flow.id].source_zone, key(flow)), flow)
        outs: dict[Any, DataFlow] = {}
        for flow in analysis.outbound_flows(model, element.id):
            outs.setdefault((crossings[flow.id].destination_zone, key(flow)), flow)
        found += [
            analysis.ThroughPath(
                element.id, into, out, crossings[into.id], crossings[out.id]
            )
            for (start, _), into in ins.items()
            for (end, _), out in outs.items()
            if "unknown" not in (start, end) and start != end
        ]
    return found


RULES: Mapping[str, Callable[[SystemModel], list[Any]]] = {
    "today: the first flow of a pair of zones": analysis.through_paths,
    "one for each different set of facts": lambda model: enumerated(model, signature),
    "one for each flow": lambda model: enumerated(model, lambda flow: flow.id),
}


def with_rule(rule: Callable[[SystemModel], list[Any]], call: Callable[[], Any]) -> Any:
    """``call`` with another rule for a Through Path in the typed graph."""
    kept = graph_api.through_paths
    graph_api.through_paths = rule
    try:
        return call()
    finally:
        graph_api.through_paths = kept


def compared() -> dict[str, Any]:
    """The case that hides a flow from the STRIDE leads, under each rule."""
    out = {}
    for name, rule in RULES.items():
        model, flow = smallest()
        out[name] = with_rule(rule, lambda m=model, f=flow: measure(m, f.id, None))[
            "stride"
        ]
    return out


def smallest() -> tuple[SystemModel, DataFlow]:
    """One flow in and two flows out, of which one carries personal data."""
    model = base()
    model.data_flows = [model.data_flows[index] for index in (0, 2, 3)]
    flow = model.data_flows[2]
    CHANGES["sensitive data, protected"](flow)
    return model, flow


def in_real_models(models: Iterable[tuple[str, SystemModel]]) -> dict[str, Any]:
    """Through Paths with a choice of flow in the models that extraction wrote."""
    count: Counter[str] = Counter()
    count["of those, with a flow that no STRIDE lead names"] = 0
    by_case: dict[str, Counter[str]] = defaultdict(Counter)
    for case, model in models:
        count["models"] += 1
        sizes = {name: len(rule(model)) for name, rule in RULES.items()}
        for name, size in sizes.items():
            count[f"paths, {name}"] += size
        if not sizes["today: the first flow of a pair of zones"]:
            continue
        count["models with a Through Path"] += 1
        if (
            sizes["one for each flow"]
            == sizes["today: the first flow of a pair of zones"]
        ):
            continue
        count["models where a path has a choice of flows"] += 1
        by_case[case]["choice of flows"] += 1
        named = {
            f.id for p in analysis.through_paths(model) for f in (p.in_flow, p.out_flow)
        }
        every = {
            f.id: f
            for p in enumerated(model, lambda flow: flow.id)
            for f in (p.in_flow, p.out_flow)
        }
        if (
            sizes["one for each different set of facts"]
            == sizes["today: the first flow of a pair of zones"]
        ):
            continue
        count["of those, with flows that state different facts"] += 1
        by_case[case]["different facts"] += 1
        own = {
            flow_id
            for lead in leads(prepared(model, None), "stride")
            if not is_path(lead)
            for flow_id in lead[2]
        }
        if set(every) - named - own:
            count["of those, with a flow that no STRIDE lead names"] += 1
            by_case[case]["flow with no STRIDE lead"] += 1
    return {
        "counts": dict(count),
        "cases": {k: dict(v) for k, v in sorted(by_case.items())},
    }


def archived() -> Iterator[tuple[str, SystemModel]]:
    """Each archived extraction output that today's gate accepts."""
    cases = load_corpus(CORPUS_DIR)
    for path in sorted((REPO_ROOT / "evals" / "emissions").rglob("*.json")):
        if path.parent.name.endswith(".reports"):
            continue
        artifact = load_artifact(path)
        if artifact.mode != "extraction":
            continue
        ran = [case for case in cases if case.id in artifact.cases]
        for case, result in extractions_from_reports(artifact, ran).items():
            if result.extracted is not None and not result.issues:
                yield case, result.extracted


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    results: dict[str, Any] = {
        "variants": variants(),
        "the smallest case, under each rule": compared(),
        "corpus": in_real_models(
            (case.id, case.model) for case in load_corpus(CORPUS_DIR)
        ),
    }
    if options.archive:
        results["archive"] = in_real_models(archived())
    text = json.dumps(results, indent=1)
    if options.check:
        stored = json.loads(RESULTS.read_text(encoding="utf-8"))
        if not options.archive:
            stored.pop("archive", None)
        same = stored == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
