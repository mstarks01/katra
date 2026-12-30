"""Compare a neutral record with today's record, offline (#3159, second study).

The figures of stage A in ``neutral-record.md`` come from this script, except
those that the record names. Run it from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_neutral_record.py

It prints the results as JSON. ``--write`` stores them in
``neutral-record-results.json``, and ``--check`` compares a new run with that
file. ``--archive`` adds the extraction outputs under ``evals/emissions/``,
which takes some minutes.

Each input goes through the JSON text of the record of ``neutral_record.py``.
Then the script compares, with the present record as the reference:

- the model and the catalog;
- each answer of the graph API, with ``answers`` of ``tests/test_graph_api.py``;
- each text that a lane of STRIDE and of ASVS reads
  (:func:`~katra.preparation.derive_preparation`);
- the questions of a paused job.

This is a probe, not a gate. It makes no model call.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from neutral_record import Record, diagram, encode, missing  # noqa: E402

from evals.harness.artifact import load_artifact  # noqa: E402
from evals.harness.bundle import assertions_from_reports, extractions_from_reports  # noqa: E402
from evals.harness.paths import CORPUS_DIR, REPO_ROOT  # noqa: E402
from evals.harness.reference import load_corpus  # noqa: E402
from katra.assertions import AssertionCatalog, AssertionRecord  # noqa: E402
from katra.claims import FrameworkName  # noqa: E402
from katra.early_questions import early_questions  # noqa: E402
from katra.graph import preparation_inputs  # noqa: E402
from katra.graph_api import RecordGraph  # noqa: E402
from katra.markdown_loader import MarkdownLoader  # noqa: E402
from katra.preparation import derive_preparation  # noqa: E402
from katra.system_model import (  # noqa: E402
    AnsweredAttribute,
    DroppedCitation,
    DroppedStub,
    ExcerptRepair,
    ExtractedValue,
    StrippedStub,
    SystemModel,
)
from tests import test_graph_api as fixtures  # noqa: E402
from tests.factories import repo_package_loaders  # noqa: E402

RESULTS = HERE / "neutral-record-results.json"
FRAMEWORKS: tuple[FrameworkName, ...] = ("asvs", "stride")
OPTIONS: dict[str, dict[str, object]] = {"asvs": {"level": 2}, "stride": {}}
LOADERS = repo_package_loaders(FRAMEWORKS)
DOMAINS = MarkdownLoader(REPO_ROOT / "domains")

Held = tuple[SystemModel, AssertionCatalog | None]


def lane_texts(model: SystemModel, catalog: AssertionCatalog | None) -> dict[str, str]:
    """Each text that ``prepare`` gives a lane, by its name."""
    record = (
        None
        if catalog is None
        else AssertionRecord(proposed=len(catalog.entries), catalog=catalog)
    )
    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), record)
    found = derive_preparation(inputs, OPTIONS, FRAMEWORKS, DOMAINS, LOADERS)
    texts = {f"shared/{key}": str(text) for key, text in found.rendered.items()}
    texts["output"] = json.dumps(found.output, default=str)
    for framework, lanes in found.lanes.items():
        texts[f"{framework}/idle"] = str(lanes.inputs.idle_lanes)
        texts[f"{framework}/retrieved"] = str(lanes.inputs.retrieved)
        for lane, artifacts in lanes.inputs.artifacts.items():
            for name, text in artifacts.items():
                texts[f"{framework}/{lane}/{name}"] = text
    return texts


def meaning(model: SystemModel, catalog: AssertionCatalog | None) -> dict[str, Any]:
    """What the two frameworks derive, as sets with no order."""
    record = (
        None
        if catalog is None
        else AssertionRecord(proposed=len(catalog.entries), catalog=catalog)
    )
    inputs, *_ = preparation_inputs(model.model_dump(mode="json"), record)
    found = derive_preparation(inputs, OPTIONS, FRAMEWORKS, DOMAINS, LOADERS)
    out: dict[str, Any] = {
        "crossings": {repr(crossing) for crossing in inputs.graph.crossings()},
        "evidence": set(inputs.evidence),
        "relationships": {
            (edge.id, edge.type) for edge in inputs.graph.relationships()
        },
        "preconditions": str(found.preconditions),
        "domain packs": set(found.domain_packs),
    }
    for framework, lanes in found.lanes.items():
        held = lanes.inputs
        out[f"{framework} leads"] = {
            (lane, lead.rule_id, tuple(sorted(lead.element_ids)))
            for lane, group in held.candidates.items()
            for lead in group.candidates
        }
        out[f"{framework} ruled out"] = dict(held.ruled_out)
        out[f"{framework} ruled in"] = dict(held.ruled_in)
        out[f"{framework} idle"] = set(held.idle_lanes)
        out[f"{framework} notes and cases"] = set(held.retrieved)
    return out


def questions(model: SystemModel, catalog: AssertionCatalog | None) -> str:
    graph = RecordGraph.of_extracted(model, catalog)
    return repr(early_questions(graph, OPTIONS))


def through_text(record: Record) -> Held:
    return diagram(json.loads(json.dumps(record)))


def shuffled(record: Record, seed: int) -> Record:
    """The same record with each of its lists in another order."""
    draw = random.Random(seed)
    out = json.loads(json.dumps(record))
    for name in ("entities", "relationships", "statements", "processing"):
        draw.shuffle(out[name])
    for held in out["statements"]:
        draw.shuffle(held["observations"])
    return out


def without_positions(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: without_positions(v) for k, v in node.items() if k != "position"}
    if isinstance(node, list):
        return [without_positions(item) for item in node]
    return node


def compare(model: SystemModel, catalog: AssertionCatalog | None) -> dict[str, Any]:
    """The differences of one input after a trip through the neutral record."""
    record = encode(model, catalog)
    found, rows = through_text(record)
    before = (model.model_dump(), catalog and catalog.model_dump())
    given = {
        "model and catalog": (found.model_dump(), rows and rows.model_dump()) == before
    }
    graph = fixtures.record_graph
    given["graph answers"] = fixtures.answers(
        graph(found, rows), found, rows
    ) == fixtures.answers(graph(model, catalog), model, catalog)
    reference, texts = lane_texts(model, catalog), lane_texts(found, rows)
    given["lane texts"] = reference == texts
    given["questions"] = questions(model, catalog) == questions(found, rows)
    again, again_rows = through_text(shuffled(record, 7))
    given["lane texts of a reordered record"] = reference == lane_texts(
        again, again_rows
    )
    bare, bare_rows = through_text(without_positions(shuffled(record, 11)))
    wanted, got = meaning(model, catalog), meaning(bare, bare_rows)
    return {
        "holds": given,
        "texts": len(reference),
        "bytes": sum(len(text.encode()) for text in reference.values()),
        "without positions": sorted(
            name for name in wanted | got if wanted.get(name) != got.get(name)
        ),
        "size": (
            len(model.model_dump_json())
            + len(catalog.model_dump_json() if catalog else ""),
            len(json.dumps(record, separators=(",", ":"))),
        ),
    }


def tally(inputs: Iterator[tuple[str, Held]]) -> dict[str, Any]:
    checked: Counter[str] = Counter()
    failed: dict[str, list[str]] = {}
    order: dict[str, list[str]] = {}
    count = texts = size = 0
    today = neutral = 0
    for name, held in inputs:
        found = compare(*held)
        count += 1
        texts += found["texts"]
        size += found["bytes"]
        today += found["size"][0]
        neutral += found["size"][1]
        for check, ok in found["holds"].items():
            checked[check] += ok
            if not ok:
                failed.setdefault(check, []).append(name)
        for what in found["without positions"]:
            order.setdefault(what, []).append(name)
    return {
        "inputs": count,
        "holds": dict(checked),
        "fails": failed,
        "lane texts compared": texts,
        "bytes compared": size,
        "differs without positions": order,
        "bytes of the record": {"today": today, "neutral": neutral},
    }


def corpus() -> Iterator[tuple[str, Held]]:
    yield from fixtures.corpus_inputs().items()


def stress() -> Iterator[tuple[str, Held]]:
    """The conflicts, scopes, answers and corrections of the graph API tests."""
    for name in sorted(fixtures.FIXTURES):
        if name != fixtures.INVALID_MODEL:
            yield name, fixtures.fixture(name)
    yield "a corrected placement", fixtures._corrected()


def rare() -> Iterator[tuple[str, Held]]:
    """The parts of a record that no corpus case and no stress input holds."""
    model = fixtures._two_statements()
    zone = model.trust_boundaries[0].id
    element, flow = model.processes[0].id, model.data_flows[0].id
    model.covering_zone = zone
    model.excerpt_repairs = [
        ExcerptRepair(
            element_id=element,
            citation=0,
            written="a",
            similarity=0.9,
            scan_complete=True,
        )
    ]
    model.dropped_stubs = [
        DroppedStub(name="Ledger", element_type="store", label="Doc", flows=[flow])
    ]
    model.stripped_stubs = [
        StrippedStub(
            name="Hub", element_type="process", label="Doc", attributes=["exposure"]
        )
    ]
    model.dropped_citations = [
        DroppedCitation(element_id=element, citation=1, label="Doc", code="no-span")
    ]
    model.answered = [AnsweredAttribute(element_id=element, attribute="exposure")]
    model.extracted_values = [
        ExtractedValue(element_id=element, attribute="trust_zone", value=zone),
        ExtractedValue(element_id=element, attribute="exposure", value="unknown"),
    ]
    yield "what code did, and capabilities", (model, None)
    # The two values are two rows of one scope, whose qualifiers come in two orders.
    first = fixtures.row(
        fixtures.LOGIN,
        "transport-encryption",
        "TLS 1.2",
        quote="TLS 1.3",
        scope=[
            {"kind": "environment", "value": "test"},
            {"kind": "condition", "value": "at night"},
        ],
    )
    second = first.model_copy(
        update={"value": "TLS 1.3", "scope": list(reversed(first.scope))}
    )
    old, catalog = fixtures.fixture("an unchecked row over a lead")
    yield (
        "one scope in two orders",
        (
            old,
            catalog.model_copy(update={"entries": [*catalog.entries, first, second]}),
        ),
    )
    held, corrected = fixtures._corrected()
    yield (
        "a superseded row",
        (
            held,
            corrected.model_copy(
                update={
                    "entries": corrected.entries[1:],
                    "superseded": corrected.entries[:1],
                }
            ),
        ),
    )


def archived_catalogs() -> Iterator[tuple[str, Held]]:
    """Each distinct catalog that today's resolver builds from an archived
    output of the assertion pass, with the model of its case."""
    cases = load_corpus(CORPUS_DIR)
    seen = set()
    for path in sorted((REPO_ROOT / "evals" / "emissions").rglob("*.json")):
        if path.parent.name.endswith(".reports"):
            continue
        artifact = load_artifact(path)
        if artifact.mode != "assertions":
            continue
        ran = [case for case in cases if case.id in artifact.cases]
        models = {case.id: case.model for case in ran}
        for case, result in assertions_from_reports(artifact, ran).items():
            text = case + result.record.catalog.model_dump_json()
            if text not in seen:
                seen.add(text)
                yield f"{path.stem}:{case}", (models[case], result.record.catalog)


def archive() -> Iterator[tuple[str, Held]]:
    """Each distinct model of the archived extraction outputs that today's gate
    accepts."""
    cases = load_corpus(CORPUS_DIR)
    seen = set()
    for path in sorted((REPO_ROOT / "evals" / "emissions").rglob("*.json")):
        if path.parent.name.endswith(".reports"):
            continue
        artifact = load_artifact(path)
        if artifact.mode != "extraction":
            continue
        ran = [case for case in cases if case.id in artifact.cases]
        for case, result in extractions_from_reports(artifact, ran).items():
            if result.extracted is None or result.issues:
                continue
            text = result.extracted.model_dump_json()
            if text not in seen:
                seen.add(text)
                yield f"{path.stem}:{case}", (result.extracted, None)


def each_item_is_read(record: Record) -> dict[str, Any]:
    """Whether the view changes, or fails, without each item of the record.

    It shows that the view reads each item. It does not show that the record
    differs from today's record in more than its names.
    """
    text = json.dumps(record)
    model, rows = through_text(record)
    before = (model.model_dump(), rows and rows.model_dump())
    out = {}
    for name in ("entities", "relationships", "statements"):
        found: Counter[str] = Counter()
        for index in range(len(record[name])):
            other = json.loads(text)
            del other[name][index]
            try:
                seen, seen_rows = diagram(other)
            except (KeyError, ValueError, TypeError):
                found["the view fails"] += 1
                continue
            same = (seen.model_dump(), seen_rows and seen_rows.model_dump()) == before
            found["the view is the same" if same else "the view changes"] += 1
        out[name] = dict(found)
    return out


def partial() -> dict[str, Any]:
    """A record with no trust boundary, and one with no data flow."""
    model = fixtures.valid_model().model_copy(deep=True)
    model.trust_boundaries = []
    for element in model.zoned_elements():
        element.trust_zone = "unknown"
    record = encode(model, None)
    found, _ = through_text(record)
    crossings = RecordGraph.of_extracted(found, None).crossings()
    record["relationships"] = []
    record["statements"] = [
        held for held in record["statements"] if "relationship" not in held["about"]
    ]
    bare, _ = through_text(record)
    return {
        "boundaries in the view": len(found.trust_boundaries),
        "crossings that are decided": sum(c.decided for c in crossings),
        "crossings": len(crossings),
        "reported": missing(encode(model, None)),
        "flows in the view with no flow stated": len(bare.data_flows),
        "reported with no flow": missing(record)[-1],
    }


def run(with_archive: bool) -> tuple[dict[str, Any], dict[str, float]]:
    cost = {}
    results: dict[str, Any] = {}
    sources = {"corpus": corpus, "stress": stress, "rare parts": rare} | (
        {"archived catalogs": archived_catalogs, "archive": archive}
        if with_archive
        else {}
    )
    for name, source in sources.items():
        begin = time.perf_counter()
        results[name] = tally(source())
        cost[name] = round(time.perf_counter() - begin, 1)
    held = fixtures.corpus_inputs()["01-payments-checkout:catalog"]
    results["each item is read, case 01"] = each_item_is_read(encode(*held))
    results["partial records"] = partial()
    return results, cost


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    results, cost = run(options.archive)
    text = json.dumps(results, indent=1, ensure_ascii=False)
    if options.check:
        stored = json.loads(RESULTS.read_text(encoding="utf-8"))
        if not options.archive:
            stored.pop("archive", None)
            stored.pop("archived catalogs", None)
        same = stored == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(json.dumps(cost), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
