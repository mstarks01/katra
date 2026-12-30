"""Compare katra's own terms with an external vocabulary layer, offline (#3159).

The figures in ``ontology-alignment.md`` come from this script, except those that
the record names. Run it from the repository root::

    KATRA_OFFLINE=1 uv run python docs/research/probe_ontology_alignment.py

It reads the tracked files beside it and prints the results as JSON.
``--write`` stores them in ``ontology-alignment-results.json``, without the
time and the memory. ``--check`` compares a new run with that file and exits
with 1 on a difference.

``--sources <folder>`` adds the parts that read the public releases themselves:
the checksums, the extracts, the OSCAL schemas, and the matcher with the
definitions of the external terms. ``ontology-alignment-fixtures.json`` names
each file, its address and its SHA-256. The repository holds identifiers of the
standards and none of their text, so these parts need the folder.

**The two arms.** Arm A holds katra's own terms, and direct links from a clause
to a requirement. Arm B holds the same terms, and links to external terms in
place of the direct links. Both read the same graphs through
:class:`~katra.graph_api.RecordGraph`.

This is a probe, not a gate. It makes no model call and writes nothing outside
its results file. No person signed the mappings or the expected answers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
import time
import tomllib
import tracemalloc
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from itertools import combinations
from pathlib import Path
from typing import Any, get_args

from evals.harness.reference import load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra.assertions import (
    REGISTRY,
    Assertion,
    AssertionCatalog,
    Qualifier,
    QualifierKind,
    Subject,
    SubjectType,
    SupportSpan,
    support_span,
)
from katra.capabilities import CAPABILITIES
from katra.graph_api import RELATIONSHIPS, Observation, RecordGraph
from katra.sources import ANSWERS_LABEL, source_texts
from katra.system_model import ElementPrefix, SystemModel, control_from_text

HERE = Path("docs/research")
FIXTURES = HERE / "ontology-alignment-fixtures.json"
CROSSWALK = HERE / "ontology-alignment-crosswalk.json"
MARKS = HERE / "ontology-alignment-marks.json"
RESULTS = HERE / "ontology-alignment-results.json"
LINKS = Path("docs/standards-links.toml")
CORPUS = Path("evals/corpus")

Links = dict[str, set[str]]
#: From the local and the external term of a requirement to other local terms.
Reach = Callable[[str, str], set[str]]
#: The external terms that a table links to one local term, with the fit.
ToExternal = dict[str, dict[str, str]]


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def share(part: int, whole: int) -> dict[str, float | int | None]:
    """A figure with its denominator."""
    return {
        "count": part,
        "of": whole,
        "share": round(part / whole, 3) if whole else None,
    }


# --- The tables -------------------------------------------------------------


def external_links() -> ToExternal:
    """``docs/standards-links.toml`` as ``<prefix>:<term>`` to its fit.

    CycloneDX is left out: the issue does not list it, and its 2.0 release does
    not exist yet.
    """
    table = tomllib.loads(LINKS.read_text(encoding="utf-8"))
    prefixes = {"dpv": "dpv", "d3fend": "d3f"}
    return {
        name: {
            f"{prefixes[standard]}:{term}": fit
            for standard, held in row.items()
            if standard in prefixes
            for fit, term in held.items()
        }
        for name, row in table["predicates"].items()
    }


def accepted(row: Mapping[str, Any], field: str) -> set[str]:
    """The entries of a row that two readers gave: the accepted rows."""
    return {entry["term"] for entry in row[field] if entry["status"] == "accepted"}


def drafts(row: Mapping[str, Any], field: str) -> set[str]:
    return {entry["term"] for entry in row[field]}


# --- Requirement links ------------------------------------------------------


def shared(clauses: Links, pool: Links) -> Links:
    """Each requirement that shares one term or more with a clause."""
    return {
        clause: {unit for unit, held in pool.items() if terms & held}
        for clause, terms in clauses.items()
    }


def joined(*parts: Links) -> Links:
    out: Links = defaultdict(set)
    for part in parts:
        for clause, units in part.items():
            out[clause] |= units
    return dict(out)


def score(found: Links, expected: Links, open_pairs: Links) -> dict[str, Any]:
    """Precision and recall over the pairs that both readers marked alike.

    ``open_pairs`` holds the pairs that one reader marked and the other did
    not. They count for neither figure, and ``unresolved`` reports them.
    """
    hits = given = wanted = unresolved = 0
    for clause, units in expected.items():
        got = found.get(clause, set())
        unresolved += len(got & open_pairs[clause])
        got = got - open_pairs[clause]
        hits += len(got & units)
        given += len(got)
        wanted += len(units)
    return {
        "precision": share(hits, given),
        "recall": share(hits, wanted),
        "false": given - hits,
        "unresolved": unresolved,
    }


def difference(
    first: Links, second: Links, expected: Links, open_pairs: Links
) -> dict[str, list[float]]:
    """The 95% interval of the points that ``second`` gains over ``first``.

    A bootstrap over the clauses, with a fixed seed.
    """
    clauses = sorted(expected)
    draw = random.Random(3159)
    gains: dict[str, list[float]] = {"precision": [], "recall": []}

    def figures(found: Links, sample: list[str]) -> tuple[float, float]:
        hits = given = wanted = 0
        for clause in sample:
            got = found.get(clause, set()) - open_pairs[clause]
            hits += len(got & expected[clause])
            given += len(got)
            wanted += len(expected[clause])
        return hits / given if given else 0.0, hits / wanted if wanted else 0.0

    for _ in range(2000):
        sample = draw.choices(clauses, k=len(clauses))
        before, after = figures(first, sample), figures(second, sample)
        for name, old, new in zip(gains, before, after, strict=True):
            gains[name].append(100 * (new - old))
    return {
        name: [round(sorted(held)[at], 1) for at in (50, 1949)]
        for name, held in gains.items()
    }


def expand(terms: set[str], table: ToExternal, fits: set[str]) -> set[str]:
    """The external terms that ``table`` gives for the local terms."""
    return {
        external
        for term in terms
        for external, fit in table.get(term, {}).items()
        if fit in fits
    }


# --- A matcher that needs no mapping row -------------------------------------

STOP = frozenset(
    "a an and any are as at be before by each for from has have in into is it its"
    " may must no not of on or other so such than that the their them they this to"
    " what where whether which who will with".split()
)


def words(text: str) -> Counter[str]:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    found = re.findall(r"[a-z]{2,}", spaced.lower())
    return Counter(
        re.sub(r"(ing|ed|es|s)$", "", word) for word in found if word not in STOP
    )


class Matcher:
    """The TF-IDF cosine between a clause and the text of each term."""

    def __init__(self, texts: Mapping[str, str]) -> None:
        self.bags = {term: words(text) for term, text in texts.items()}
        seen = Counter(word for bag in self.bags.values() for word in bag)
        self.idf = {
            word: math.log(1 + len(texts) / count) for word, count in seen.items()
        }

    def _vector(self, bag: Counter[str]) -> dict[str, float]:
        vector = {
            word: (1 + math.log(count)) * self.idf[word]
            for word, count in bag.items()
            if word in self.idf
        }
        size = math.sqrt(sum(value * value for value in vector.values())) or 1.0
        return {word: value / size for word, value in vector.items()}

    def matches(self, text: str, floor: float, most: int = 3) -> set[str]:
        clause = self._vector(words(text))
        scored = sorted(
            (
                (
                    sum(clause.get(w, 0.0) * v for w, v in self._vector(bag).items()),
                    term,
                )
                for term, bag in self.bags.items()
            ),
            reverse=True,
        )
        return {term for value, term in scored[:most] if value >= floor}


def local_texts() -> dict[str, str]:
    return {
        name: f"{name.replace('-', ' ')} {row.meaning} {' '.join(sorted(row.terms))}"
        for name, row in REGISTRY.items()
    }


def best_floor(matcher: Matcher, clauses: list[dict], rows: Links) -> float:
    """The floor with the best F1 for the terms of the onboarding standard."""

    def f1(floor: float) -> float:
        hits = given = wanted = 0
        for clause in clauses:
            got = matcher.matches(clause["text"], floor)
            hits += len(got & rows[clause["id"]])
            given += len(got)
            wanted += len(rows[clause["id"]])
        return 2 * hits / (given + wanted) if given + wanted else 0.0

    return max((step / 100 for step in range(5, 61, 5)), key=f1)


# --- The state of one element against one requirement ------------------------


def case_model() -> SystemModel:
    """The one small system that each negative case is about.

    Each attribute is ``unknown``, so a case has only the facts of its catalog.
    """
    unknown = control_from_text("unknown")

    def node(prefix: str, name: str, **more: Any) -> dict[str, Any]:
        return {
            "id": f"{prefix}:{name}",
            "name": name,
            "description": f"The {name}.",
            **more,
        }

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

    def process(name: str) -> dict[str, Any]:
        return node(
            "process",
            name,
            trust_zone="boundary:cloud",
            technology="unknown",
            exposure="unknown",
            interface_kind="unknown",
        )

    return SystemModel.model_validate(
        {
            "external_entities": [
                node("entity", "operator", kind="human", trust_zone="boundary:office")
            ],
            "processes": [process("portal"), process("reports")],
            "data_stores": [
                node(
                    "store",
                    "orders",
                    trust_zone="boundary:cloud",
                    technology="unknown",
                    data_classification="unknown",
                    encryption_at_rest=unknown,
                )
            ],
            "data_flows": [
                flow("entity:operator", "process:portal", "sign-in"),
                flow("entity:operator", "process:reports", "sign-in"),
                flow("process:portal", "store:orders", "write"),
            ],
            "trust_boundaries": [
                node("boundary", name, kind="network") for name in ("office", "cloud")
            ],
        }
    )


def quoted(fact: Mapping[str, Any]) -> SupportSpan:
    """The span of a fact, from the answers Source where an answer states it."""
    label = ANSWERS_LABEL if fact["origin"] == "answer" else "System description"
    span = support_span(fact["value"], label, fact["value"])
    if span is None:
        raise AssertionError(f"no span for {fact}")
    return span


def case_graph(model: SystemModel, facts: list[dict]) -> RecordGraph:
    kinds: dict[str, SubjectType] = {"flow": "interaction", "credential": "credential"}
    names = {fact["subject"] for fact in facts}
    subjects = [
        Subject(id=name, type=kinds.get(name.split(":")[0], "component"), label=name)
        for name in sorted(names)
    ]
    entries = [
        Assertion(
            subject=fact["subject"],
            predicate=fact["predicate"],
            value=fact["value"],
            scope=[Qualifier(kind=k, value=v) for k, v in fact["scope"].items()],
            basis="stated",
            support=[quoted(fact)],
            origin=fact["origin"],
            reason="silent" if fact["value"] == "unknown" else None,
            assessment=fact["assessment"],
            assessor="" if fact["assessment"] == "unchecked" else "reviewer",
        )
        for fact in facts
    ]
    catalog = AssertionCatalog(subjects=subjects, entries=entries)
    return RecordGraph.of_extracted(model, catalog)


def in_scope(found: Observation, environment: str) -> bool:
    """Whether an observation speaks about the environment of the requirement.

    A requirement that names no environment takes a fact that names none. A
    fact about staging never answers for production, nor for the whole system.
    """
    held = dict(found.scope).get("environment", "")
    return held == environment


def part_state(
    graph: RecordGraph,
    subject: str,
    part: Mapping[str, Any],
    terms: set[str],
    environment: str,
) -> str:
    """What the usable facts say about one part of a requirement."""
    rows = [
        found
        for found in graph.observations()
        if found.subject == subject
        and found.predicate in terms
        and in_scope(found, environment)
    ]
    if any(found.disputed for found in rows):
        return "conflicting-evidence"
    usable = [found for found in rows if found.settled and found.value != "unknown"]
    if any(found.states_missing for found in usable):
        return "evidence-against"
    held = [
        found
        for found in usable
        if part["holds"] == ["*"]
        or found.value in part["holds"]
        # A term of another predicate has its own words for "it is there".
        or found.predicate != part["local"]
    ]
    # A requirement that asks for more than the fact states stays open.
    if held and part["fit"] == "equal":
        return "evidence-for"
    return "no-evidence"


def state(case: Mapping[str, Any], graph: RecordGraph, reach: Reach) -> str:
    """The state of one element against one requirement. No state says "satisfied"."""
    rule = case["rule"]
    if rule["outside_graph"]:
        return "not-in-graph"
    if rule["subject"] in case.get("out_of_scope", ()):
        return "out-of-scope"
    for predicate, values in rule["applies_when"].items():
        known = {
            found.value
            for found in graph.observations()
            if (found.subject, found.predicate) == (rule["subject"], predicate)
            and found.settled
            and found.value != "unknown"
        }
        if not known:
            return "applicability-unknown"
        if not known & set(values):
            return "not-applicable"
    states = [
        part_state(
            graph,
            rule["subject"],
            part,
            {part["local"]} | reach(part["local"], part["external"]),
            rule["environment"],
        )
        for part in rule["parts"]
    ]
    if "conflicting-evidence" in states:
        return "conflicting-evidence"
    if rule["mode"] == "any" and "evidence-for" in states:
        return "evidence-for"
    if "evidence-against" in states:
        return (
            "exception-approved"
            if case.get("exception") == "approved"
            else "evidence-against"
        )
    if all(found == "evidence-for" for found in states):
        return "evidence-for"
    return "no-evidence"


def reach_of(table: ToExternal, fits: set[str]) -> dict[str, set[str]]:
    """The local terms that each external term reaches."""
    out: dict[str, set[str]] = defaultdict(set)
    for local, held in table.items():
        for external, fit in held.items():
            if fit in fits:
                out[external].add(local)
    return dict(out)


def reach_by(table: ToExternal, asked: set[str], held: set[str]) -> Reach:
    """The other local terms that a part of a requirement reaches.

    ``asked`` holds the fits that count between the term of the requirement and
    the external term, and ``held`` those between the external term and the
    term of the fact.
    """
    reached = reach_of(table, held)

    def reach(local: str, external: str) -> set[str]:
        fit = table[local].get(external)
        return reached.get(external, set()) if fit in asked else set()

    return reach


FITS = {"exact": {"exact"}, "any": {"exact", "broader", "narrower"}}


def negative_cases(fixtures: dict, marks: dict, table: ToExternal) -> dict[str, Any]:
    model = case_model()
    arms: dict[str, Reach] = {
        "A": lambda local, external: set(),
        "B, exact fits on both sides": reach_by(table, FITS["exact"], FITS["exact"]),
        "B, exact fit of the fact only": reach_by(table, FITS["any"], FITS["exact"]),
        "B, each fit": reach_by(table, FITS["any"], FITS["any"]),
    }
    rows = []
    wrong: dict[str, list[str]] = {arm: [] for arm in arms}
    unsupported: dict[str, list[str]] = {arm: [] for arm in arms}
    for case in fixtures["cases"]:
        graph = case_graph(model, case["facts"])
        before = [repr(found) for found in graph.observations()]
        given = {arm: state(case, graph, reach) for arm, reach in arms.items()}
        if before != [repr(found) for found in graph.observations()]:
            raise AssertionError(f"{case['id']}: an arm changed the graph")
        readers = [reader["cases"][case["id"]] for reader in marks["readers"]]
        expected = readers[0] if readers[0] == readers[1] else None
        rows.append(
            {
                "id": case["id"],
                "readers": readers,
                "author": case["author_expected"],
                "observations_kept": len(before),
                **given,
            }
        )
        for arm, got in given.items():
            if expected and got != expected:
                wrong[arm].append(case["id"])
            if got == "evidence-for" and expected and expected != "evidence-for":
                unsupported[arm].append(case["id"])
    return {
        "cases": rows,
        "marked_alike": share(
            sum(len(set(r["readers"])) == 1 for r in rows), len(rows)
        ),
        "wrong": wrong,
        "unsupported_evidence": unsupported,
    }


def corpus_graphs() -> Iterator[RecordGraph]:
    """The graph of each corpus case that has a reference catalog."""
    for case in load_corpus(CORPUS):
        folder = CORPUS / case.id
        if facts_path(folder).is_file():
            texts = source_texts(case.sources)
            catalog = reference_catalog(load_facts(folder), case.model, texts)
            yield RecordGraph.of_extracted(case.model, catalog)


def corpus_leaks(table: ToExternal) -> dict[str, Any]:
    """The facts of the corpus that an external term gives to another predicate.

    For each settled fact of each case with a catalog, count the other
    predicates that the fact would answer through a shared external term.
    """
    reaches = {name: reach_of(table, fits) for name, fits in FITS.items()}
    facts = 0
    leaks: dict[str, int] = dict.fromkeys(reaches, 0)
    touched: dict[str, int] = dict.fromkeys(reaches, 0)
    for graph in corpus_graphs():
        for found in graph.observations():
            if not found.settled:
                continue
            facts += 1
            for name, reach in reaches.items():
                externals = {
                    external
                    for external, fit in table.get(found.predicate, {}).items()
                    if fit in FITS[name]
                }
                others = {
                    local for external in externals for local in reach.get(external, ())
                } - {found.predicate}
                leaks[name] += len(others)
                touched[name] += bool(others)
    return {
        "settled_facts": facts,
        "facts_with_a_false_target": touched,
        "false_targets": leaks,
    }


# --- One section for each resource -------------------------------------------


def skos(table: ToExternal, fixtures: dict, marks: dict) -> dict[str, Any]:
    """What the SKOS mapping relations entail over the present links."""
    traits = fixtures["extracts"]["skos"]
    relation = {
        "exact": "exactMatch",
        "broader": "broadMatch",
        "narrower": "narrowMatch",
    }
    triples = {
        (local, relation[fit], external)
        for local, held in table.items()
        for external, fit in held.items()
    }
    equal = reach_of(table, FITS["exact"])
    loose = reach_of(table, FITS["any"])
    merged = {pair for held in equal.values() for pair in combinations(sorted(held), 2)}
    related = {
        pair for held in loose.values() for pair in combinations(sorted(held), 2)
    }
    pairs = []
    for pair in fixtures["pairs"]:
        first, second = pair["external"]
        readers = [reader["pairs"][pair["id"]] for reader in marks["readers"]]
        pairs.append(
            {
                "id": pair["id"],
                "readers": readers,
                "a_rule_that_reads_one_concept_as_equal": (
                    "equivalent" if first == second else "not-equivalent"
                ),
            }
        )
    return {
        "relations": dict(Counter(name for _, name, _ in triples)),
        "exactMatch_is_transitive": traits["exactMatch"]["transitive"],
        "closeMatch_is_transitive": traits["closeMatch"]["transitive"],
        "local_pairs_that_exactMatch_makes_equal": sorted(map(list, merged)),
        "local_pairs_that_share_a_term_by_any_fit": len(related),
        "requirement_pairs": pairs,
        "false_equivalences": [
            row["id"]
            for row in pairs
            if set(row["readers"]) == {"not-equivalent"}
            and row["a_rule_that_reads_one_concept_as_equal"] == "equivalent"
        ],
    }


#: Where PROV-O holds each field of an Assertion. Blank: PROV-O has no term.
PROV_FIELDS = {
    "subject": "",
    "predicate": "",
    "value": "value",
    "scope": "",
    "basis": "",
    "origin": "wasGeneratedBy",
    "reason": "",
    "support": "wasQuotedFrom",
    "premises": "wasDerivedFrom",
    "explanation": "",
    "exclusive": "",
    "assessment": "",
    "assessor": "wasAttributedTo",
}


def prov(fixtures: dict) -> dict[str, Any]:
    """Trace a corrected fact in PROV-O terms, and name what the terms lose."""
    if set(PROV_FIELDS) != set(Assertion.model_fields):
        raise AssertionError("PROV_FIELDS does not name each field of an Assertion")
    terms = set(fixtures["extracts"]["prov"])
    used = {term for term in PROV_FIELDS.values() if term} | {
        "Entity",
        "Activity",
        "Agent",
        "wasRevisionOf",
        "wasInvalidatedBy",
    }
    if used - terms:
        raise AssertionError(f"not in PROV-O: {sorted(used - terms)}")
    case = next(c for c in fixtures["cases"] if c["id"] == "N16")
    graph = case_graph(case_model(), case["facts"])
    first, corrected = graph.observations()
    triples = [
        ("source:description", "a", "Entity"),
        (first.id, "wasQuotedFrom", "source:description"),
        (first.id, "wasGeneratedBy", "activity:assertion-pass"),
        (first.id, "value", first.value),
        (corrected.id, "wasRevisionOf", first.id),
        (first.id, "wasInvalidatedBy", "activity:answer"),
        (corrected.id, "wasGeneratedBy", "activity:answer"),
        (corrected.id, "wasAttributedTo", "agent:owner"),
        (corrected.id, "value", corrected.value),
        ("finding:1", "wasDerivedFrom", corrected.id),
    ]
    trail, step = ["finding:1"], {"wasDerivedFrom", "wasRevisionOf", "wasQuotedFrom"}
    while following := [o for s, p, o in triples if s == trail[-1] and p in step]:
        trail.append(following[0])
    return {
        "fields_with_a_term": share(
            sum(map(bool, PROV_FIELDS.values())), len(PROV_FIELDS)
        ),
        "fields_without_a_term": sorted(
            f for f, term in PROV_FIELDS.items() if not term
        ),
        "steps_from_the_finding_to_the_source": len(trail) - 1,
        "trail_reaches_the_source": trail[-1] == "source:description",
        "katra_keeps_both_observations": len(graph.observations()) == 2,
        "katra_says_which_is_usable": [first.settled, corrected.settled],
        "prov_term_for_a_reading_that_no_longer_counts": "wasInvalidatedBy",
        "prov_term_for_disputed": None,
    }


NS = "https://example.org/ns/katra"


def oscal_catalog(standard: Mapping[str, Any]) -> dict[str, Any]:
    """A standard as an OSCAL catalog, with its own fields as properties."""

    def control(clause: Mapping[str, Any]) -> dict[str, Any]:
        unit = clause["id"].lower()
        prose = clause["text"]
        params = []
        for index, held in enumerate(clause["parameters"], 1):
            name = f"{unit}_prm_{index}"
            params.append(
                {"id": name, "label": held["name"], "values": [held["value"]]}
            )
            prose = prose.replace(held["value"], f"{{{{ insert: param, {name} }}}}", 1)
        props = [
            {"name": name, "ns": NS, "value": clause[field]}
            for name, field in (
                ("applies-to", "applies_to"),
                ("exception", "exception"),
            )
            if clause[field]
        ]
        out: dict[str, Any] = {"id": unit, "title": clause["title"]}
        if params:
            out["params"] = params
        out["props"] = [{"name": "label", "value": clause["id"]}, *props]
        out["parts"] = [{"id": f"{unit}_smt", "name": "statement", "prose": prose}]
        return out

    groups: dict[str, list[dict]] = defaultdict(list)
    for clause in standard["clauses"]:
        groups[clause["section"]].append(control(clause))
    return {
        "catalog": {
            "uuid": "00000000-0000-4000-8000-000000000001",
            "metadata": {
                "title": standard["title"],
                "last-modified": "2026-12-30T00:00:00Z",
                "version": standard["version"],
                "oscal-version": "1.2.3",
            },
            "groups": [
                {"id": f"g{index}", "title": title, "controls": held}
                for index, (title, held) in enumerate(groups.items(), 1)
            ],
        }
    }


def oscal_profile(
    catalog: Mapping[str, Any], dropped: str, changed: str, value: str
) -> dict[str, Any]:
    """A profile that leaves out one unit and sets one parameter."""
    units = [c["id"] for g in catalog["catalog"]["groups"] for c in g["controls"]]
    return {
        "profile": {
            "uuid": "00000000-0000-4000-8000-000000000002",
            "metadata": {
                "title": "Tailored",
                "last-modified": "2026-12-30T00:00:00Z",
                "version": "1",
                "oscal-version": "1.2.3",
            },
            "imports": [
                {
                    "href": "catalog.json",
                    "include-controls": [
                        {"with-ids": [u for u in units if u != dropped]}
                    ],
                }
            ],
            "modify": {"set-parameters": [{"param-id": changed, "values": [value]}]},
        }
    }


def oscal_read(
    catalog: Mapping[str, Any], profile: Mapping[str, Any] | None = None
) -> list[dict]:
    """The clauses of a catalog, tailored by a profile where one is given."""
    keep: set[str] | None = None
    settings: dict[str, str] = {}
    if profile:
        body = profile["profile"]
        keep = {
            unit
            for held in body["imports"]
            for chosen in held["include-controls"]
            for unit in chosen["with-ids"]
        }
        settings = {
            held["param-id"]: held["values"][0]
            for held in body["modify"]["set-parameters"]
        }
    out = []
    for group in catalog["catalog"]["groups"]:
        for unit in group["controls"]:
            if keep is not None and unit["id"] not in keep:
                continue
            values = {
                held["id"]: settings.get(held["id"], held["values"][0])
                for held in unit.get("params", [])
            }
            own = {held["name"]: held["value"] for held in unit["props"]}
            prose = re.sub(
                r"\{\{ insert: param, (\S+) \}\}",
                lambda mark: values[mark[1]],
                unit["parts"][0]["prose"],
            )
            out.append(
                {
                    "id": own["label"],
                    "section": group["title"],
                    "title": unit["title"],
                    "text": prose,
                    "applies_to": own.get("applies-to", ""),
                    "exception": own.get("exception", ""),
                    "parameters": [
                        {"name": held["label"], "value": values[held["id"]]}
                        for held in unit.get("params", [])
                    ],
                }
            )
    return out


def oscal(fixtures: dict) -> dict[str, Any]:
    out = {}
    for name in ("onboarding", "heldout"):
        standard = fixtures["standards"][name]
        catalog = oscal_catalog(standard)
        read = oscal_read(catalog)
        with_parameter = next(c for c in standard["clauses"] if c["parameters"])
        dropped = next(c for c in standard["clauses"] if not c["parameters"])
        changed = f"{with_parameter['id'].lower()}_prm_1"
        tailored = oscal_read(
            catalog, oscal_profile(catalog, dropped["id"].lower(), changed, "TAILORED")
        )
        marks = [
            held
            for clause in standard["clauses"]
            for held in clause["parameters"]
            if held["value"] in clause["text"]
        ]
        out[name] = {
            "clauses_equal_after_a_round_trip": share(
                sum(a in read for a in standard["clauses"]), len(standard["clauses"])
            ),
            "order_kept": [c["id"] for c in read]
            == [c["id"] for c in standard["clauses"]],
            "clauses_after_tailoring": len(tailored),
            "changed_values": sum(
                p["value"] == "TAILORED" for c in tailored for p in c["parameters"]
            ),
            "text_follows_the_new_value": sum(
                "TAILORED" in c["text"] for c in tailored
            ),
            "parameters_found_in_the_text": share(
                len(marks), sum(len(c["parameters"]) for c in standard["clauses"])
            ),
            "clauses_with_an_own_property": sum(
                bool(c["applies_to"] or c["exception"]) for c in standard["clauses"]
            ),
        }
    return out


def release_change(
    fixtures: dict, crosswalk: dict, table: ToExternal
) -> dict[str, Any]:
    """Replay the change of a release over the terms that the tables use."""
    old, new = (fixtures["extracts"]["d3fend"][v] for v in ("1.3.0", "1.6.0"))
    used: dict[str, list[str]] = defaultdict(list)
    for local, held in table.items():
        for term in held:
            used[term].append(f"predicate {local}")
    for kind in ("pool", "onboarding", "heldout"):
        for unit, row in crosswalk[kind].items():
            for term in drafts(row, "external"):
                used[term].append(f"{kind} {unit}")
    review = []
    for term in sorted(t for t in used if t.startswith("d3f:")) + [
        "d3f:NetworkService"
    ]:
        name = term.removeprefix("d3f:")
        before, after = old.get(name), new.get(name)
        if before == after:
            continue
        change = (
            "added"
            if before is None
            else "removed"
            if after is None
            else "deprecated"
            if after["deprecated"] and not before["deprecated"]
            else "parents changed"
            if after["parents"] != before["parents"]
            else "label changed"
            if after["label"] != before["label"]
            else "definition changed"
        )
        review.append({"term": term, "change": change, "rows": used.get(term, [])})
    uco = fixtures["extracts"]["uco"]
    return {
        "d3fend_terms_in_use": sum(t.startswith("d3f:") for t in used),
        "to_review": review,
        "rows_to_review": sum(len(row["rows"]) for row in review),
        "d3fend_as_a_whole": fixtures["extracts"]["d3fend_change"],
        "uco_as_a_whole": {
            "added": len(uco["added"]),
            "removed": len(uco["removed"]),
        },
        "uco_terms_in_use_that_changed": sorted(
            term for term, held in uco["used"].items() if held["1.4.0"] != held["1.5.0"]
        ),
    }


# --- Counts of the present interface -----------------------------------------


def inventory(table: ToExternal, crosswalk: dict) -> dict[str, Any]:
    seen: Counter[str] = Counter()
    scoped: Counter[str] = Counter()
    for graph in corpus_graphs():
        for found in graph.observations():
            seen[found.predicate] += 1
            scoped.update(kind for kind, _ in found.scope)
    return {
        "definitions": {
            "element_types": len(get_args(ElementPrefix)),
            "subject_types": len(get_args(SubjectType)),
            "predicates": len(REGISTRY),
            "predicates_by_value": dict(
                Counter(row.value for row in REGISTRY.values())
            ),
            "predicates_that_the_pass_extracts": sum(
                r.extracted for r in REGISTRY.values()
            ),
            # The data flow is the one relationship type outside the table.
            "relationship_types": len(RELATIONSHIPS) + 1,
            "qualifier_kinds": len(get_args(QualifierKind)),
            "capability_keys": len(CAPABILITIES),
        },
        "occurrences_in_the_corpus": {
            "observations": sum(seen.values()),
            "predicates_seen": len(seen),
            "qualifiers": dict(scoped),
        },
        "predicates_with_no_term_in_dpv_or_d3fend": sorted(
            name for name in REGISTRY if not table.get(name)
        ),
        "uco": dict(Counter(row["fit"] for row in crosswalk["uco"])),
        "uco_none": sorted(r["local"] for r in crosswalk["uco"] if r["fit"] == "none"),
    }


# --- The arms ----------------------------------------------------------------


def truth(marks: dict) -> tuple[Links, Links]:
    """The links that both readers gave, and those that one reader gave."""
    first, second = (reader["clauses"] for reader in marks["readers"])
    both = {c: set(first[c]["links"]) & set(second[c]["links"]) for c in first}
    one = {c: set(first[c]["links"]) ^ set(second[c]["links"]) for c in first}
    return both, one


def by_section(
    clauses: Mapping[str, Mapping[str, Any]], expected: Links, arms: Mapping[str, Links]
) -> dict[str, dict[str, int]]:
    """The expected links of each section of the standard, and those found."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for clause, row in clauses.items():
        section = out[row["section"]]
        section["clauses"] += 1
        section["expected"] += len(expected[clause])
        for arm, found in arms.items():
            section[arm] += len(found[clause] & expected[clause])
    return {name: dict(held) for name, held in out.items()}


def link_arms(
    fixtures: dict,
    crosswalk: dict,
    marks: dict,
    table: ToExternal,
    external_text: Mapping[str, str],
) -> dict[str, Any]:
    pool = crosswalk["pool"]
    pool_local = {u: accepted(row, "local") for u, row in pool.items()}
    pool_external = {u: accepted(row, "external") for u, row in pool.items()}
    pool_all = joined(pool_local, pool_external)
    expected, unresolved = truth(marks)
    readings = [reader["clauses"] for reader in marks["readers"]]
    held = {c["id"]: c for c in fixtures["standards"]["heldout"]["clauses"]}
    first = fixtures["standards"]["onboarding"]["clauses"]
    rows = crosswalk["heldout"]
    local = {c: accepted(rows[c], "local") for c in held}
    direct = {c: accepted(rows[c], "direct") for c in held}
    external = {c: accepted(rows[c], "external") for c in held}
    published = {
        clause: {
            unit
            for unit in pool
            for term in external[clause] | expand(local[clause], table, FITS["any"])
            if term in fixtures["extracts"]["d3fend_800_53"].get(unit, ())
        }
        for clause in held
    }

    own = Matcher(local_texts())
    own_floor = best_floor(
        own,
        first,
        {c: accepted(r, "local") for c, r in crosswalk["onboarding"].items()},
    )
    both = Matcher(local_texts() | dict(external_text))
    both_floor = best_floor(
        both,
        first,
        {
            c: accepted(r, "local") | accepted(r, "external")
            for c, r in crosswalk["onboarding"].items()
        },
    )
    names = Matcher(external_text)
    names_floor = best_floor(
        names,
        first,
        {c: accepted(r, "external") for c, r in crosswalk["onboarding"].items()},
    )
    matched_names = {
        c: names.matches(row["text"], names_floor) for c, row in held.items()
    }
    matched_a = {c: own.matches(row["text"], own_floor) for c, row in held.items()}
    matched_b = {c: both.matches(row["text"], both_floor) for c, row in held.items()}

    wide = {c: t | expand(t, table, FITS["any"]) for c, t in local.items()}
    wide_pool = {u: t | expand(t, table, FITS["any"]) for u, t in pool_local.items()}

    def one_resource(prefix: str) -> Links:
        """Arm B with the local rows and the terms of one resource."""

        def chosen(rows_of: Links) -> Links:
            return {
                unit: {term for term in terms if term.startswith(prefix)}
                for unit, terms in rows_of.items()
            }

        return shared(
            joined(local, chosen(external)), joined(pool_local, chosen(pool_external))
        )

    arms = {
        "before: A, words of local terms": shared(matched_a, pool_local),
        "before: B, words of local and external terms": shared(matched_b, pool_all),
        "before: B, three local and three external terms": shared(
            joined(matched_a, matched_names), pool_all
        ),
        "after: local rows only (in both arms)": shared(local, pool_local),
        "after: A, local rows and direct links": joined(
            shared(local, pool_local), direct
        ),
        "after: A, direct links only": direct,
        "after: B, local and external rows": shared(joined(local, external), pool_all),
        "after: B, external rows only": shared(external, pool_external),
        "after: B, D3FEND terms only": one_resource("d3f:"),
        "after: B, DPV terms only": one_resource("dpv:"),
        "after: B, each fit of the links file too": shared(
            joined(wide, external), joined(wide_pool, pool_external)
        ),
        "after: B, the 800-53 links that D3FEND publishes too": joined(
            shared(joined(local, external), pool_all), published
        ),
    }
    # Rows of one reader and refused rows too: how much the second read decides.
    each = {
        field: {c: drafts(rows[c], field) for c in held}
        for field in ("local", "external", "direct")
    }
    each_pool = {
        u: drafts(row, "local") | drafts(row, "external") for u, row in pool.items()
    }
    arms["each proposed row: A"] = joined(
        shared(each["local"], {u: drafts(row, "local") for u, row in pool.items()}),
        each["direct"],
    )
    arms["each proposed row: B"] = shared(
        joined(each["local"], each["external"]), each_pool
    )
    arms["accepted rows and the refused external rows of the clauses: B"] = shared(
        joined(local, each["external"]), pool_all
    )
    design = {
        c
        for c in held
        if all(
            reader["clauses"][c]["kind"] != "organizational"
            for reader in marks["readers"]
        )
    }
    concept = {}
    for name, found in (
        ("rows", local),
        ("A words", matched_a),
        ("B words", {c: t & set(REGISTRY) for c, t in matched_b.items()}),
    ):
        marked = [reader["clauses"] for reader in marks["readers"]]
        agreed = {
            c: set(marked[0][c]["local"]) & set(marked[1][c]["local"]) for c in held
        }
        differ = {
            c: set(marked[0][c]["local"]) ^ set(marked[1][c]["local"]) for c in held
        }
        concept[name] = score(found, agreed, differ)

    def entries(field: str) -> list[dict]:
        return [entry for row in rows.values() for entry in row[field]]

    first_rows = crosswalk["onboarding"]
    return {
        "floors": {"A": own_floor, "B": both_floor, "B, external": names_floor},
        "expected_links": sum(map(len, expected.values())),
        "links_with_the_same_relation": sum(
            readings[0][c]["links"][u] == readings[1][c]["links"][u]
            for c, units in expected.items()
            for u in units
        ),
        "links_that_one_reader_gave": sum(map(len, unresolved.values())),
        "arms": {
            name: score(found, expected, unresolved) for name, found in arms.items()
        },
        "points_of_B_over_A_95": {
            "accepted rows": difference(
                arms["after: A, local rows and direct links"],
                arms["after: B, local and external rows"],
                expected,
                unresolved,
            ),
            "each proposed row": difference(
                arms["each proposed row: A"],
                arms["each proposed row: B"],
                expected,
                unresolved,
            ),
        },
        "by_section": by_section(
            held,
            expected,
            {
                "A": arms["after: A, local rows and direct links"],
                "B": arms["after: B, local and external rows"],
            },
        ),
        "clauses_marked_ambiguous": {
            "by both readers": sum(
                all(reader["clauses"][c]["ambiguous"] for reader in marks["readers"])
                for c in held
            ),
            "by one reader or both": sum(
                any(reader["clauses"][c]["ambiguous"] for reader in marks["readers"])
                for c in held
            ),
        },
        "arms_design_clauses": {
            name: score(
                {c: found.get(c, set()) for c in design},
                {c: expected[c] for c in design},
                unresolved,
            )
            for name, found in arms.items()
        },
        "local_terms": concept,
        "clauses": {"design_or_mixed": len(design), "all": len(held)},
        "effort": {
            field: {
                "written_by_the_author": sum(
                    "".join(e.get("readers", [])) != "second" for e in entries(field)
                ),
                "accepted": sum(e["status"] == "accepted" for e in entries(field)),
                "terms_new_to_the_tables": len(
                    drafts_of(rows, field)
                    - drafts_of(pool, field if field != "direct" else "local")
                    - drafts_of(first_rows, field)
                )
                if field != "direct"
                else None,
            }
            for field in ("local", "external", "direct")
        },
        "clauses_with_no_accepted_local_term": sorted(c for c in held if not local[c]),
        "of_those_with_an_accepted_external_term": sorted(
            c for c in held if not local[c] and external[c]
        ),
        "pool_with_no_accepted_local_term": share(
            sum(not t for t in pool_local.values()), len(pool)
        ),
        "of_those_pool_units_with_an_accepted_external_term": sum(
            not pool_local[u] and bool(pool_external[u]) for u in pool
        ),
        "per_clause": {
            clause: {
                "expected": sorted(expected[clause]),
                "one_reader": sorted(unresolved[clause]),
                "A": sorted(arms["after: A, local rows and direct links"][clause]),
                "B": sorted(arms["after: B, local and external rows"][clause]),
            }
            for clause in held
        },
    }


def drafts_of(rows: Mapping[str, Mapping[str, Any]], field: str) -> set[str]:
    return {entry["term"] for row in rows.values() for entry in row.get(field, ())}


def trace(fixtures: dict, crosswalk: dict) -> dict[str, Any]:
    """Whether each accepted row of the held-out standard leads to its wording."""
    clauses = {c["id"]: c for c in fixtures["standards"]["heldout"]["clauses"]}
    entries = [
        (unit, entry)
        for unit, row in crosswalk["heldout"].items()
        for field in ("local", "external", "direct")
        for entry in row[field]
        if entry["status"] == "accepted"
    ]
    kept = sum(
        entry.get("passage", "") in clauses[unit]["text"] and bool(entry.get("passage"))
        for unit, entry in entries
    )
    parts = Counter(
        len({entry["passage"] for u, entry in entries if u == unit}) for unit in clauses
    )
    return {
        "rows_with_the_exact_wording_of_their_parent": share(kept, len(entries)),
        "clauses_by_number_of_obligations_traced": {
            str(k): v for k, v in sorted(parts.items())
        },
    }


def table_counts(crosswalk: dict) -> dict[str, Any]:
    return {
        kind: {
            field: dict(
                Counter(
                    e["status"]
                    for row in crosswalk[kind].values()
                    for e in row.get(field, ())
                )
            )
            for field in ("local", "external", "direct")
        }
        | {
            "relations": dict(
                Counter(
                    e["relation"]
                    for row in crosswalk[kind].values()
                    for field in ("local", "external", "direct")
                    for e in row.get(field, ())
                    if "relation" in e
                )
            )
        }
        for kind in ("pool", "onboarding", "heldout")
    }


# --- The parts that read the public releases ---------------------------------


def with_sources(folder: Path, fixtures: dict) -> tuple[dict[str, Any], dict[str, str]]:
    """Check the pinned files, and read the definitions of the external terms."""
    from jsonschema import Draft7Validator  # type: ignore[import-untyped]

    pinned = {}
    for held in fixtures["sources"]:
        found = hashlib.sha256((folder / held["file"]).read_bytes()).hexdigest()
        pinned[held["file"]] = found == held["sha256"]
    graph = load(folder / "d3fend-1.6.0.json")["@graph"]
    texts = {
        "d3f:"
        + node["@id"].removeprefix(
            "d3f:"
        ): f"{node.get('rdfs:label')} {node.get('d3f:definition', '')}"
        for node in graph
        if node["@id"].startswith("d3f:")
    }
    dpv = (folder / "dpv.ttl").read_text(encoding="utf-8")
    for name, body in re.findall(r"^dpv:(\S+) a (.*?) \.$", dpv, re.M | re.S):
        label = re.search(r'skos:prefLabel "(.*?)"@en', body)
        text = re.search(r'skos:definition "(.*?)"@en', body)
        texts[f"dpv:{name}"] = (
            f"{label[1] if label else name} {text[1] if text else ''}"
        )
    valid = {}
    for name in ("onboarding", "heldout"):
        standard = fixtures["standards"][name]
        catalog = oscal_catalog(standard)
        unit = next(c for c in standard["clauses"] if c["parameters"])["id"].lower()
        profile = oscal_profile(catalog, "", f"{unit}_prm_1", "TAILORED")
        for kind, document in (("catalog", catalog), ("profile", profile)):
            schema = load(folder / f"oscal_{kind}_schema.json")
            skipped = _without_unicode_patterns(schema)
            errors = [
                e.message[:120] for e in Draft7Validator(schema).iter_errors(document)
            ]
            valid[f"{name} {kind}"] = {"errors": errors, "patterns_skipped": skipped}
    return {"checksums_match": pinned, "oscal_schema": valid}, texts


def _without_unicode_patterns(node: Any) -> int:
    """Drop the patterns that Python's ``re`` cannot read, and count them."""
    if isinstance(node, dict):
        dropped = int(isinstance(node.get("pattern"), str) and "\\p" in node["pattern"])
        if dropped:
            del node["pattern"]
        return dropped + sum(map(_without_unicode_patterns, node.values()))
    if isinstance(node, list):
        return sum(map(_without_unicode_patterns, node))
    return 0


def label_texts(terms: Iterable[str]) -> dict[str, str]:
    return {term: term.split(":")[1] for term in terms}


def run(sources: Path | None) -> tuple[dict[str, Any], dict[str, Any]]:
    fixtures, crosswalk, marks = load(FIXTURES), load(CROSSWALK), load(MARKS)
    table = external_links()
    terms = {t for held in table.values() for t in held} | drafts_of(
        crosswalk["pool"], "external"
    )
    cost: dict[str, Any] = {}

    def timed(name: str, call: Any) -> Any:
        tracemalloc.start()
        begin = time.perf_counter()
        found = call()
        cost[name] = {
            "seconds": round(time.perf_counter() - begin, 3),
            "peak_mb": round(tracemalloc.get_traced_memory()[1] / 1e6, 1),
        }
        tracemalloc.stop()
        return found

    results = {
        "inventory": inventory(table, crosswalk),
        "rows": table_counts(crosswalk),
        "links": timed(
            "links",
            lambda: link_arms(fixtures, crosswalk, marks, table, label_texts(terms)),
        ),
        "trace": trace(fixtures, crosswalk),
        "negative_cases": timed(
            "cases", lambda: negative_cases(fixtures, marks, table)
        ),
        "corpus_leaks": corpus_leaks(table),
        "skos": skos(table, fixtures, marks),
        "prov": prov(fixtures),
        "oscal": oscal(fixtures),
        "release_change": release_change(fixtures, crosswalk, table),
    }
    if sources:
        checked, texts = timed("sources", lambda: with_sources(sources, fixtures))
        used = {term: texts[term] for term in terms}
        found = link_arms(fixtures, crosswalk, marks, table, used)
        before = [name for name in found["arms"] if name.startswith("before: B")]
        results["with_sources"] = checked | {
            "matcher_with_definitions": {n: found["arms"][n] for n in before},
            "floors": found["floors"],
        }
    return results, cost


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    results, cost = run(options.sources)
    if options.check:
        stored = load(RESULTS)
        if not options.sources:
            stored.pop("with_sources", None)
        same = stored == json.loads(json.dumps(results))
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    text = json.dumps(results, indent=1, ensure_ascii=False)
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(json.dumps(cost), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
