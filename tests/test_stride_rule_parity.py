"""The STRIDE Candidate rules read the typed graph (ADR 0179).

``tests/fixtures/parity-inputs.json`` holds each parity input, and
``tests/fixtures/stride-rule-parity.json`` holds the digest of its Candidates by
the name of the input. An input is a corpus case without a catalog, a case
with its reference catalog, a stress variant of that case, or a record that
the answer path of the service wrote. A record of the answer path is a change
to its corpus case with the reference catalog. Each list in that change holds
an index into the list of the case for an item that the case holds, and the
item itself for each other item. The kind of such a record names the write that
made it, or its shape. A ``write:paths`` record holds an answer through one write
path of the service, and a ``write:search`` record holds one write of a search
for a write after which the readers of a fact disagree. In ``answer-in-place``
the answer row has the place of the ``unknown`` row that it answers, and in
``answer-at-end`` the ``unknown`` row goes and the answer row is the last row.

The digest is the SHA-256 of the JSON form of the Candidate sets of each lane,
as ``preparation`` fires them on the prepared model. A change to a rule, to a
corpus model or to the reference facts of a case changes a digest on purpose.
After such a change, read the new Candidates, then write each digest again
with ``python -m tests.test_stride_rule_parity --write``.

The fixture also holds the version of the rules
(``FrameworkPackage.candidate_rules_version``) and, for each input, the digest
of the records that the rules read. The writer refuses a new digest of
Candidates for records that did not change, where the version did not change
either. So a rule that changes its leads steps the version. A change that adds,
removes or reorders an item of a corpus case changes what an index of a change
names, so the digest of each such input of the answer path fails too.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra.assertions import (
    REGISTRY,
    UNIVERSAL_TERMS,
    UNKNOWN,
    AssertionCatalog,
    projected_attribute,
)
from katra.candidates import (
    CandidateSet,
    JoinedMatch,
    Match,
    generate_candidates,
)
from katra.evidence import prepared_model
from katra.frameworks import PACKAGES, FrameworkPackage
from katra.graph_api import RecordGraph, SystemGraph
from katra.parsing import table_entry
from katra.sources import source_texts
from katra.system_model import SystemModel
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import FIXTURES, fixture, record_graph

STRIDE = PACKAGES["stride"]
FIXTURES_DIR = Path(__file__).parent / "fixtures"
INPUTS = FIXTURES_DIR / "parity-inputs.json"
PARITY = FIXTURES_DIR / "stride-rule-parity.json"

Record = tuple[SystemModel, AssertionCatalog | None]


def stressed(model: SystemModel, catalog: AssertionCatalog) -> Record:
    """The case with one more row that disagrees with a row of one value, a
    control that its first projected row contradicts, and the first zoned
    element in no zone."""
    entries = list(catalog.entries)
    for entry in catalog.entries:
        predicate = table_entry(REGISTRY, entry.predicate)
        others = sorted(predicate.terms - UNIVERSAL_TERMS - {entry.value})
        one_term = predicate.multiplicity == "one" and predicate.value == "term"
        if one_term and others and entry.value not in UNIVERSAL_TERMS:
            entries.append(entry.model_copy(update={"value": others[0]}))
            break
    dumped = model.model_dump(mode="json")
    controls = ("authentication", "encryption_in_transit", "encryption_at_rest")
    for entry in catalog.entries:
        attribute = projected_attribute(entry.predicate, entry.subject)
        if attribute in controls and entry.value != UNKNOWN and not entry.scope:
            opposite = "TLS 1.3" if entry.value == "absent" else "none"
            for group in ("data_flows", "data_stores"):
                for element in dumped[group]:
                    if element["id"] == entry.subject:
                        element[attribute] = opposite
            break
    for group in ("processes", "data_stores", "external_entities"):
        if dumped[group]:
            dumped[group][0]["trust_zone"] = UNKNOWN
            break
    return (
        SystemModel.model_validate(dumped),
        catalog.model_copy(update={"entries": entries}),
    )


def changed(base: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """``base`` with each key of ``change`` in its place."""
    found = dict(base)
    for key, value in change.items():
        if isinstance(value, list) and isinstance(base.get(key), list):
            found[key] = [
                base[key][item] if isinstance(item, int) else item for item in value
            ]
        else:
            found[key] = value
    return found


@cache
def corpus_records() -> dict[str, Record]:
    """Each corpus case by ``<kind>|<case>``: without a catalog, with its
    reference catalog, and its stress variant."""
    found: dict[str, Record] = {}
    for case in load_corpus(CORPUS_DIR):
        found[f"no-catalog|{case.id}"] = (case.model, None)
        if facts_path(CORPUS_DIR / case.id).is_file():
            catalog = reference_catalog(
                load_facts(CORPUS_DIR / case.id),
                case.model,
                source_texts(case.sources),
            )
            found[f"with-catalog|{case.id}"] = (case.model, catalog)
            found[f"stress|{case.id}"] = stressed(case.model, catalog)
    return found


@cache
def parity() -> list[dict[str, Any]]:
    """The parity inputs that each parity fixture holds a digest for."""
    held: list[dict[str, Any]] = json.loads(INPUTS.read_text())["inputs"]
    return held


@cache
def read_digests(path: Path) -> dict[str, str]:
    """The digest of each parity input by its name, in the fixture at ``path``."""
    held: dict[str, str] = json.loads(path.read_text())["digests"]
    return held


def record(entry: dict[str, Any]) -> Record:
    """The model and the catalog of one parity input."""
    if "change" not in entry:
        return corpus_records()[f"{entry['kind']}|{entry['case']}"]
    model, catalog = corpus_records()[f"with-catalog|{entry['case']}"]
    assert catalog is not None
    return (
        SystemModel.model_validate(
            changed(model.model_dump(mode="json"), entry["change"]["model"])
        ),
        AssertionCatalog.model_validate(
            changed(catalog.model_dump(mode="json"), entry["change"]["catalog"])
        ),
    )


def digest(found: dict[str, CandidateSet]) -> str:
    text = json.dumps(
        {lane: held.model_dump(mode="json") for lane, held in found.items()}
    )
    return hashlib.sha256(text.encode()).hexdigest()


def candidates(
    model: SystemModel, catalog: AssertionCatalog | None, package: FrameworkPackage
) -> str:
    """The digest of the Candidates of ``package`` on the prepared model, as
    ``preparation`` fires the rules."""
    return digest(
        generate_candidates(
            RecordGraph.of_projected(prepared_model(model, catalog), catalog),
            package.lanes,
            package.rules,
        )
    )


def records_read(model: SystemModel, catalog: AssertionCatalog | None) -> str:
    """The digest of the two records that the rules read."""
    held = None if catalog is None else catalog.model_dump(mode="json")
    text = json.dumps([prepared_model(model, catalog).model_dump(mode="json"), held])
    return hashlib.sha256(text.encode()).hexdigest()


def name_of(entry: dict[str, Any]) -> str:
    return f"{entry['kind']}|{entry['case']}|{entry['n']}"


@pytest.mark.parametrize("entry", parity(), ids=name_of)
def test_the_candidates_of_each_parity_input_hold_their_digest(entry):
    assert candidates(*record(entry), STRIDE) == read_digests(PARITY)[name_of(entry)], (
        "the Candidates of this input changed; read them, step"
        " candidate_rules_version of the package if a rule changed, then run"
        " python -m tests.test_stride_rule_parity --write"
    )


@pytest.mark.parametrize("package", PACKAGES.values(), ids=PACKAGES)
def test_the_parity_fixture_is_of_the_version_of_the_rules(package):
    """A step of the version writes the fixture again, and each input of the
    fixture is the one that the rules read."""
    held = json.loads(rule_parity(package).read_text())
    assert held["candidate_rules_version"] == package.candidate_rules_version
    assert held["read"] == {
        name_of(entry): records_read(*record(entry)) for entry in parity()
    }


def test_the_writer_refuses_changed_leads_of_one_version(tmp_path):
    """A rule that gives other leads for the same records steps the version. A
    change of the records alone needs no step."""
    name = name_of(parity()[0])
    held = json.loads(PARITY.read_text())
    held["digests"][name] = "of another rule"
    path = tmp_path / "parity.json"
    path.write_text(json.dumps(held))

    with pytest.raises(SystemExit, match="step candidate_rules_version of stride"):
        write_rule_digests(STRIDE, path)
    assert json.loads(path.read_text()) == held

    stepped = replace(
        STRIDE, candidate_rules_version=STRIDE.candidate_rules_version + 1
    )
    write_rule_digests(stepped, path)
    written = json.loads(path.read_text())
    assert written["digests"] == read_digests(PARITY)
    assert written["candidate_rules_version"] == stepped.candidate_rules_version

    held["read"][name] = "other records"
    path.write_text(json.dumps(held))
    write_rule_digests(STRIDE, path)
    assert path.read_text() == PARITY.read_text()


def write_digests(path: Path, digest_of: Callable[[Record], str]) -> None:
    """Write to the fixture at ``path`` the digest that ``digest_of`` gives on
    each parity input."""
    path.write_text('{"digests": ' + rows_text(digest_of) + "}\n")


def rows_text(digest_of: Callable[[Record], str]) -> str:
    """The digest that ``digest_of`` gives on each parity input, as a JSON
    object with one line for each input."""
    rows = ",\n".join(
        f"{json.dumps(name_of(entry))}:{json.dumps(digest_of(record(entry)))}"
        for entry in parity()
    )
    return "{\n" + rows + "\n}"


def rule_parity(package: FrameworkPackage) -> Path:
    """The parity fixture of the Candidate rules of ``package``."""
    return FIXTURES_DIR / f"{package.name}-rule-parity.json"


def write_rule_digests(package: FrameworkPackage, path: Path) -> None:
    """Write to ``path`` the parity fixture of the rules of ``package``, or
    refuse where a rule changed its leads under one version."""
    held = json.loads(path.read_text())
    version = package.candidate_rules_version
    read = rows_text(lambda each: records_read(*each))
    digests = rows_text(lambda each: candidates(*each, package))
    now_read, now = json.loads(read), json.loads(digests)
    changed_leads = [
        name
        for name, before in held["digests"].items()
        if held["read"].get(name) == now_read.get(name) and before != now[name]
    ]
    if changed_leads and held["candidate_rules_version"] == version:
        raise SystemExit(
            f"step candidate_rules_version of {package.name}: the rules give other"
            f" leads for the same records of {changed_leads[0]} and"
            f" {len(changed_leads) - 1} other inputs"
        )
    path.write_text(
        f'{{"candidate_rules_version": {version},\n"read": {read},\n'
        f'"digests": {digests}}}\n'
    )


@pytest.mark.parametrize(
    "name", ["stride-rule-parity.json", "asvs-rule-parity.json", "diagram-parity.json"]
)
def test_each_parity_fixture_holds_a_digest_for_each_input(name):
    """Each parity fixture names each parity input once, in the order of the
    inputs, and no other input."""
    assert list(read_digests(FIXTURES_DIR / name)) == [
        name_of(entry) for entry in parity()
    ]


def test_the_parity_inputs_hold_each_kind():
    kinds = {entry["kind"] for entry in parity()}

    assert kinds == {
        "no-catalog",
        "with-catalog",
        "stress",
        "write:paths",
        "write:search",
        "answer-in-place",
        "answer-at-end",
    }


def fired(
    graph: SystemGraph, package: FrameworkPackage
) -> list[list[Match | JoinedMatch]]:
    """What each rule of ``package`` finds on ``graph``, in rule order."""
    return [list(rule.find_on_graph(graph)) for rule in package.rules]


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_rules_find_the_same_on_the_second_implementation(name):
    model, catalog = fixture(name)

    assert fired(record_graph(model, catalog), STRIDE) == fired(
        MemoryGraph(memory_record(model, catalog)), STRIDE
    )


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_the_rules_find_the_same_on_the_second_implementation_of_each_case(name):
    model, catalog = corpus_records()[name]

    assert fired(record_graph(model, catalog), STRIDE) == fired(
        MemoryGraph(memory_record(model, catalog)), STRIDE
    )


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.test_stride_rule_parity --write")
    write_rule_digests(STRIDE, PARITY)
