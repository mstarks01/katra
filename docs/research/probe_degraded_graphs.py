"""What a weak extraction takes from a STRIDE lane, and what it can still say (#3159).

The figures of the study's offline part in ``structured-knowledge-checks.md``
come from this script, except those that the record names. Run it from the
repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_degraded_graphs.py

``--write`` stores the results in ``degraded-graphs-results.json``, and
``--check`` compares a new run with that file. It makes no model call, so it
says what a lane is given and what the service accepts. It says nothing about
what a model would find.

It reads the development cases of the corpus and no holdout case.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import GoldenCase, development_cases, load_corpus
from evals.harness.triggers import lead_rules
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra.analysis import joined_text
from katra.assertions import AssertionCatalog, AssertionRecord, assertion_id
from katra.candidates import generate_candidates
from katra.evidence import resolve_proposals
from katra.fan_in import join_drafts
from katra.frameworks import package_for
from katra.frameworks.stride.record import ThreatProposal
from katra.graph import preparation_inputs
from katra.grounding import normalize
from katra.graph_api import RecordGraph
from katra.markdown_loader import MarkdownLoader
from katra.preparation import derive_preparation
from katra.sources import source_texts
from katra.system_model import SystemModel, control_from_text
from katra.validation import validate
from tests.factories import repo_package_loaders

RESULTS = Path(__file__).resolve().parent / "degraded-graphs-results.json"
STRIDE = package_for("stride")


def cases() -> list[GoldenCase]:
    return [
        case
        for case in development_cases(load_corpus(CORPUS_DIR))
        if "stride" in case.references
    ]


def catalog_of(case: GoldenCase) -> AssertionCatalog | None:
    folder = CORPUS_DIR / case.id
    if not facts_path(folder).is_file():
        return None
    return reference_catalog(load_facts(folder), case.model, source_texts(case.sources))


# --- What a lane reads today ------------------------------------------------------


def lane_reads() -> dict[str, Any]:
    """Whether each lane reads each Source in full, and the share of its input."""
    prompt = (REPO_ROOT / "prompts" / "analyze.md").read_text(encoding="utf-8")
    loaders = repo_package_loaders(("stride",))
    domains = MarkdownLoader(REPO_ROOT / "domains")
    source = 0
    parts: Counter[str] = Counter()
    for case in cases():
        catalog = catalog_of(case)
        record = (
            None
            if catalog is None
            else AssertionRecord(proposed=len(catalog.entries), catalog=catalog)
        )
        inputs, *_ = preparation_inputs(case.model.model_dump(mode="json"), record)
        found = derive_preparation(
            inputs, {"stride": {}}, ("stride",), domains, loaders
        )
        source += sum(len(held.text) for held in case.sources)
        for name, text in found.rendered.items():
            parts[name] += len(text)
    return {
        "the prompt of a lane holds the text of the Sources": "{input_text}" in prompt,
        "it tells the lane that topology and identity are the model's": (
            "**Topology and identity are the model's**" in prompt
        ),
        "it tells the lane to add no element": "do not invent elements" in prompt,
        "it asks for a missing element against the nearest real one": (
            "seems missing, say so against the nearest real element" in prompt
        ),
        "it lets a lane take a control from a Source": (
            "until a source sentence states one it does not carry" in prompt
        ),
        "cases": len(cases()),
        "characters of the Sources": source,
        "characters of each other shared part": dict(parts),
    }


# --- What each degradation takes away ------------------------------------------------

Change = Callable[[SystemModel, str], SystemModel | None]


def _without(model: SystemModel, gone: str) -> SystemModel:
    """``model`` without one element and without each flow that ends at it."""
    out = model.model_copy(deep=True)
    out.external_entities = [e for e in out.external_entities if e.id != gone]
    out.processes = [e for e in out.processes if e.id != gone]
    out.data_stores = [e for e in out.data_stores if e.id != gone]
    out.data_flows = [
        f for f in out.data_flows if gone not in (f.id, f.source, f.destination)
    ]
    kept = {element.id for element in out.elements()}
    out.assumptions = [a for a in out.assumptions if a.element_id in kept]
    return out


def removed(model: SystemModel, target: str) -> SystemModel | None:
    return _without(model, target)


def misplaced(model: SystemModel, target: str) -> SystemModel | None:
    """The element, or an end of the flow, in the zone of its neighbour."""
    out = model.model_copy(deep=True)
    zoned = {element.id: element for element in out.zoned_elements()}
    for flow in out.data_flows:
        if target not in (flow.id, flow.source, flow.destination):
            continue
        near, far = flow.destination, flow.source
        if target == flow.source:
            near, far = far, near
        if zoned[near].trust_zone != zoned[far].trust_zone:
            zoned[near].trust_zone = zoned[far].trust_zone
            return out
    return None


def merged(model: SystemModel, target: str) -> SystemModel | None:
    """Two elements of one type read as one: the target goes into the other."""
    for group in (model.external_entities, model.processes, model.data_stores):
        ids = [element.id for element in group]
        if target in ids and len(ids) > 1:
            other = next(name for name in ids if name != target)
            out = _without(model, target)
            moved = []
            for flow in model.data_flows:
                ends = [
                    other if end == target else end
                    for end in (flow.source, flow.destination)
                ]
                if target in (flow.source, flow.destination) and ends[0] != ends[1]:
                    label = flow.id.rsplit(">", 1)[1]
                    name = f"flow:{ends[0]}>{ends[1]}>{label}"
                    if name not in {held.id for held in [*out.data_flows, *moved]}:
                        moved.append(
                            flow.model_copy(
                                update={
                                    "id": name,
                                    "source": ends[0],
                                    "destination": ends[1],
                                }
                            )
                        )
            out.data_flows += moved
            return out
    return None


def forgotten(model: SystemModel, target: str) -> SystemModel | None:
    """Each control of the target that the Sources state reads ``unknown``."""
    out = model.model_copy(deep=True)
    changed = False
    for element in out.elements():
        if element.id != target:
            continue
        for name in ("authentication", "encryption_in_transit", "encryption_at_rest"):
            held = getattr(element, name, None)
            if held is not None and held.state != "unknown":
                setattr(element, name, control_from_text("unknown"))
                changed = True
    return out if changed else None


CHANGES: Mapping[str, Change] = {
    "a component or a flow is missing": removed,
    "a boundary is misplaced": misplaced,
    "two elements are read as one": merged,
    "a stated control reads unknown": forgotten,
}


def effect(
    case: GoldenCase, change: Change, catalog: AssertionCatalog | None
) -> Iterator[tuple[int, str, bool]]:
    """What one change at each target of each must-find takes from its lane.

    The last value says whether an element that a flow joins to a lost element
    stays, where the change takes each element that the reference names.
    """
    before = generate_candidates(
        RecordGraph.of_extracted(case.model, catalog), STRIDE.lanes, STRIDE.rules
    )
    for index, claim in enumerate(case.references["stride"]):
        if claim.tier != "must-find":
            continue
        named = set(claim.affected_element_ids)
        led = bool(lead_rules(before.get(claim.lane), named))
        for target in claim.affected_element_ids:
            made = change(case.model, target)
            if made is None:
                yield index, "the change is not possible here", False
                continue
            if validate(made):
                yield index, "the gate refuses the changed model", False
                continue
            graph = RecordGraph.of_extracted(made, _rows_of(catalog, made))
            ids = {node.id for node in graph.nodes()}
            left = ids & named
            if not left:
                yield index, GONE, bool(_neighbours(case.model, target) & ids)
                continue
            leads = lead_rules(
                generate_candidates(graph, STRIDE.lanes, STRIDE.rules).get(claim.lane),
                left,
            )
            part = "each element stays" if left == named else "one element stays"
            yield index, f"{part}, {LEADS[led, bool(leads)]}", False


GONE = "no element of the reference stays"
#: By whether a lead named an element before the change, and after it.
LEADS = {
    (True, True): "a lead stays",
    (True, False): "the lead is gone",
    (False, False): "no lead before or after",
    (False, True): "a lead appears",
}


def _neighbours(model: SystemModel, target: str) -> set[str]:
    """The other end of each flow of ``target``, or both ends of a flow."""
    return {
        end
        for flow in model.data_flows
        if target in (flow.id, flow.source, flow.destination)
        for end in (flow.source, flow.destination)
    } - {target}


def _rows_of(
    catalog: AssertionCatalog | None, model: SystemModel
) -> AssertionCatalog | None:
    """The rows whose subject and value the changed model still holds."""
    if catalog is None:
        return None
    gone = {
        subject.id
        for subject in catalog.subjects
        if subject.type in ("component", "interaction", "zone")
    } - {element.id for element in model.elements()}
    return catalog.model_copy(
        update={
            "subjects": [s for s in catalog.subjects if s.id not in gone],
            "entries": [
                r
                for r in catalog.entries
                if r.subject not in gone and r.value not in gone
            ],
        }
    )


def degraded() -> dict[str, Any]:
    out: dict[str, Any] = {}
    must = 0
    counts: dict[str, Counter[str]] = {name: Counter() for name in CHANGES}
    worst: dict[str, set[tuple[str, int]]] = {name: set() for name in CHANGES}
    near: Counter[str] = Counter()
    for case in cases():
        catalog = catalog_of(case)
        must += sum(claim.tier == "must-find" for claim in case.references["stride"])
        for name, change in CHANGES.items():
            for index, what, beside in effect(case, change, catalog):
                counts[name][what] += 1
                near[name] += beside
                if what == GONE:
                    worst[name].add((case.id, index))
    out["must-finds"] = must
    out["changes, one at each target of each must-find"] = {
        name: dict(sorted(held.items())) for name, held in counts.items()
    }
    out["must-finds with a target whose loss leaves no element"] = {
        name: len(held) for name, held in worst.items()
    }
    out["of those changes, an element that a flow joins to it stays"] = dict(near)
    out["the Sources still hold the words"] = _words_stay()
    return out


def _words_stay() -> dict[str, int]:
    """A lane reads the Sources, so the words of a removed element stay."""
    held = found = 0
    for case in cases():
        texts = [normalize(source.text) for source in case.sources]
        for element in case.model.elements():
            for citation in element.citations:
                if citation.excerpt:
                    held += 1
                    found += any(normalize(citation.excerpt) in text for text in texts)
    return {"quotes of elements": held, "found in a Source, with spaces folded": found}


# --- What the service does with a finding about the missing part --------------------------


def proposal(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "A caller reads the receipts of another shopper",
        "description": "The source describes the receipt archive.",
        "affected_element_ids": [],
        "verb": "read",
        "attacker_position": "outside",
        "severity": {"likelihood": "medium", "impact": "high", "justification": "x"},
        "mitigations": [],
        "evidence_refs": [],
        "quotes": [],
        "absent_elements": [],
        "candidate_refs": [],
    }
    return base | fields


def fate(
    model: SystemModel,
    catalog: AssertionCatalog | None,
    case: GoldenCase,
    fields: dict[str, Any],
) -> str:
    """What becomes of one finding: its cause of loss, or ``kept``."""
    graph = RecordGraph.of_extracted(model, catalog)
    try:
        made = ThreatProposal.model_validate(proposal(**fields))
    except ValidationError as error:
        return f"refused by the schema: {error.errors()[0]['loc'][0]}"
    text = joined_text(element.name for element in model.elements())
    resolved = resolve_proposals(
        [made], graph.evidence(), STRIDE, "information-disclosure", text
    )
    if not resolved.drafts:
        return "dropped with no evidence"
    joined = join_drafts(
        {"information-disclosure": resolved.drafts},
        STRIDE,
        graph,
        source_texts(case.sources),
    )
    if joined.drafts:
        lost = set(fields["affected_element_ids"]) - set(
            joined.drafts[0].affected_element_ids
        )
        return "kept, and it loses an element" if lost else "kept"
    return f"dropped: {joined.marks.dropped_claims[0].cause}"


def fates() -> dict[str, str]:
    """Findings about a store that the extraction missed, on case 01."""
    case = next(case for case in cases() if case.id == "01-payments-checkout")
    catalog = catalog_of(case)
    store = next(s for s in case.model.data_stores if "archive" in s.id)
    writer = next(f.source for f in case.model.data_flows if f.destination == store.id)
    model = _without(case.model, store.id)
    rows = _rows_of(catalog, model)
    quote = {
        "text": store.citations[0].excerpt,
        "source_label": store.citations[0].label,
    }
    principal = next(
        row
        for row in (rows.entries if rows else [])
        if row.subject.startswith("principal:")
    )
    grant = assertion_id(principal)
    return {
        "it names the missing store and quotes the Source": fate(
            model, rows, case, {"affected_element_ids": [store.id], "quotes": [quote]}
        ),
        "it names the nearest process and quotes the Source": fate(
            model, rows, case, {"affected_element_ids": [writer], "quotes": [quote]}
        ),
        "it names the nearest process, with the store as an absent element": fate(
            model,
            rows,
            case,
            {"affected_element_ids": [writer], "absent_elements": [store.name]},
        ),
        "it names both": fate(
            model,
            rows,
            case,
            {"affected_element_ids": [writer, store.id], "quotes": [quote]},
        ),
        "it names no element and quotes the Source": fate(
            model, rows, case, {"affected_element_ids": [], "quotes": [quote]}
        ),
        "it names the nearest process and rewords the Source": fate(
            model,
            rows,
            case,
            {
                "affected_element_ids": [writer],
                "quotes": [
                    quote | {"text": "Receipts sit somewhere that anybody can open."}
                ],
            },
        ),
        "it names a trust boundary and quotes the Source": fate(
            model,
            rows,
            case,
            {
                "affected_element_ids": [case.model.trust_boundaries[0].id],
                "quotes": [quote],
            },
        ),
        "it names the process and cites a fact about a principal": fate(
            model,
            rows,
            case,
            {"affected_element_ids": [writer], "evidence_refs": [f"{grant}"]},
        ),
        "it names no element and cites a fact about a principal": fate(
            model,
            rows,
            case,
            {"affected_element_ids": [], "evidence_refs": [f"{grant}"]},
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    results = {
        "what a lane reads": lane_reads(),
        "degraded graphs": degraded(),
        "a finding about a missing store": fates(),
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
