"""Measure MITRE D3FEND against this repository's terms and class answers.

The D3FEND numbers in ``framework-relationships.md`` come from this script.
Download the releases into an empty folder, one file for each release, from
``https://d3fend.mitre.org/ontologies/d3fend/<release>/d3fend.ttl``, and name
each file ``d3fend-<release>.ttl``. The record used releases 1.0.0 to 1.6.0.
Then run the script from the repository root::

    uv run --no-project --with rdflib python -I \
        docs/research/probe_framework_d3fend.py <folder>

Add ``--closure`` and ``--with owlrl`` to compute the OWL-RL closure of the
newest release, which takes about two minutes.

The script reads ``framework-relationships-classification.json`` for the 78 corpus
terms and for the answers of the classification test. It makes no model call and no
network call. The repository holds no D3FEND file and no D3FEND definition.

The author of the record chose ``CASE_01_CWE``, ``CASE_01_ARTIFACTS`` and
``THREAT_ARTIFACTS``, and wrote the expected controls and the techniques in
``framework-relationships-800-53-links.json``. No person signed any of them.

This is a probe, not a gate. It asserts nothing and fails no build.
"""

from __future__ import annotations

import json
import re
import resource
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from rdflib import OWL, RDF, RDFS, BNode, Graph, Namespace, URIRef
from rdflib.namespace import SKOS

D3F = Namespace("http://d3fend.mitre.org/ontologies/d3fend.owl#")
LICENSE = URIRef("http://purl.org/dc/terms/license")
CLASSIFICATION = Path("docs/research/framework-relationships-classification.json")
CONTROL_LINKS = Path("docs/research/framework-relationships-800-53-links.json")
NONE = "none-of-these"
NEWEST = "1.6.0"

#: The CWE entries that ``probe_framework_crosswalk.py`` uses for case 01.
CASE_01_CWE = (
    250, 294, 300, 306, 307, 311, 312, 319, 345, 521,
    522, 526, 613, 639, 732, 770, 778, 799, 862,
)  # fmt: skip

#: Artifact classes chosen for the elements and the facts of case 01.
CASE_01_ARTIFACTS = (
    "SessionCookie", "Password", "Credential", "NetworkTraffic", "Database",
    "ServiceAccount", "UserAccount", "EnvironmentVariable", "LogFile",
    "EventLog", "AccessControlConfiguration", "AuthenticationService",
    "AuthorizationService", "RemoteProcedureCall", "RPCNetworkTraffic",
    "AccessToken", "Session", "NetworkSession", "DatabaseQuery",
    "AccessControlList", "Permission", "WebSessionCookie",
)  # fmt: skip

#: The artifact class chosen for each reference threat of case 01, by the
#: position of the threat in ``claims/stride.json``.
THREAT_ARTIFACTS = (
    "SessionCookie", "RemoteProcedureCall", "Password", "NetworkTraffic",
    "Database", "RemoteProcedureCall", "ServiceAccount", "EventLog", "EventLog",
    "EventLog", "Database", "NetworkTraffic", "NetworkTraffic", "Credential",
    "NetworkTraffic", "NetworkTraffic", "Password", "RemoteProcedureCall",
    "AccessControlConfiguration",
)  # fmt: skip

#: The properties that link a NIST control individual to a technique.
CONTROL_LINK_PROPERTIES = ("narrower", "broader", "related", "exactly")

#: The names of the five element types, and other terms of this service.
OWN_TERMS = (
    "external entity", "process", "data store", "data flow", "trust boundary",
    "database", "credential", "user account", "service account", "principal",
    "api key", "access token", "message queue", "object storage",
)  # fmt: skip

#: Words too common to count as a shared word between a term and a label.
COMMON = frozenset(
    {"the", "a", "an", "of", "in", "on", "and", "to", "for", "own", "s"}
    | {"service", "account"}
)


def load(folder: Path, release: str) -> Graph:
    graph = Graph()
    graph.parse(folder / f"d3fend-{release}.ttl", format="turtle")
    return graph


def named_classes(graph: Graph) -> set[URIRef]:
    return {c for c in graph.subjects(RDF.type, OWL.Class) if isinstance(c, URIRef)}


def at_or_below(graph: Graph, root: URIRef) -> set[URIRef]:
    """``root`` and each class below it."""
    return set(graph.transitive_subjects(RDFS.subClassOf, root))


def named_parents(graph: Graph, cls: URIRef) -> set[URIRef]:
    return {p for p in graph.objects(cls, RDFS.subClassOf) if isinstance(p, URIRef)}


def relations(graph: Graph, cls: URIRef) -> list[tuple[URIRef, URIRef]]:
    """Each ``(property, class)`` that an existential restriction on ``cls`` names."""
    found = []
    for restriction in graph.objects(cls, RDFS.subClassOf):
        if not isinstance(restriction, BNode):
            continue
        prop = graph.value(restriction, OWL.onProperty)
        target = graph.value(restriction, OWL.someValuesFrom)
        if prop is not None and target is not None:
            found.append((prop, target))
    return found


def short(node: URIRef) -> str:
    return str(node).split("#")[-1]


def size(graph: Graph, seconds: float) -> None:
    print("== size of release", NEWEST)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    properties = set(graph.subjects(RDF.type, OWL.ObjectProperty))
    print(f"parse {seconds:.1f} s, peak {peak} MB, triples {len(graph)}")
    print("named classes:", len(named_classes(graph)))
    print("object properties:", len(properties))
    print("licence:", sorted({str(o) for o in graph.objects(None, LICENSE)}))
    print("version:", [str(o) for o in graph.objects(None, OWL.versionIRI)])
    for root in ("DigitalArtifact", "DefensiveTechnique", "OffensiveTechnique"):
        print(f"classes at or below {root}:", len(at_or_below(graph, D3F[root])))
    cwe = [c for c in named_classes(graph) if short(c).startswith("CWE-")]
    print("classes named for a CWE entry:", len(cwe))


def labels_of(graph: Graph, classes: set[URIRef]) -> dict[str, set[URIRef]]:
    """Each label, alternative label and synonym, in lower case."""
    labels: dict[str, set[URIRef]] = defaultdict(set)
    for cls in classes:
        for prop in (RDFS.label, SKOS.altLabel, D3F.synonym):
            for label in graph.objects(cls, prop):
                labels[str(label).lower().strip()].add(cls)
    return labels


def label_match(graph: Graph, items: list[dict]) -> None:
    print("== labels")
    artifacts = at_or_below(graph, D3F.DigitalArtifact)
    labels = labels_of(graph, named_classes(graph))
    artifact_labels = {
        label for label, classes in labels.items() if classes & artifacts
    }
    for term in OWN_TERMS:
        state = "artifact" if term in artifact_labels else term in labels
        print(f"  {term!r}: {state}")
    print("labels that hold 'unknown':", sum("unknown" in label for label in labels))
    for subset, name in (("tech", "technology values"), ("subj", "fact subjects")):
        terms = [
            item["term"].lower().strip() for item in items if item["set"] == subset
        ]
        exact = sum(term in artifact_labels for term in terms)
        shared = []
        for term in terms:
            if term in artifact_labels:
                continue
            words = [
                word
                for word in re.findall(r"[a-z0-9]+", term)
                if word not in COMMON and len(word) > 2
            ]
            candidates = sum(
                any(re.search(rf"\b{re.escape(word)}\b", label) for word in words)
                for label in artifact_labels
            )
            if candidates:
                shared.append(candidates)
        print(
            f"{name}: {len(terms)} terms, exact artifact label {exact},"
            f" share a word with a label {len(shared)},"
            f" median labels shared {statistics.median_high(shared)}"
        )


def weakness_links(graph: Graph) -> None:
    print("== CWE classes and their relations")
    cwe = [c for c in named_classes(graph) if short(c).startswith("CWE-")]
    linked = {c: relations(graph, c) for c in cwe if relations(graph, c)}
    props = Counter(short(prop) for found in linked.values() for prop, _ in found)
    print(f"with a relation: {len(linked)} of {len(cwe)}, {dict(props)}")
    direct, inherited = 0, 0
    for entry in CASE_01_CWE:
        cls = D3F[f"CWE-{entry}"]
        ancestors = at_or_above(graph, cls)
        direct += cls in linked
        inherited += any(a in linked for a in ancestors if a != cls)
    print(
        f"case 01 entries: {len(CASE_01_CWE)}, with a relation {direct},"
        f" with a relation through a parent {inherited}"
    )


def at_or_above(graph: Graph, cls: URIRef) -> set[URIRef]:
    """``cls`` and each named class above it."""
    return {
        a
        for a in graph.transitive_objects(cls, RDFS.subClassOf)
        if isinstance(a, URIRef)
    }


def defence_links(graph: Graph) -> None:
    print("== defensive techniques of the chosen artifacts")
    defensive = at_or_below(graph, D3F.DefensiveTechnique)
    by_artifact: dict[URIRef, set[URIRef]] = defaultdict(set)
    for technique in defensive:
        for _, target in relations(graph, technique):
            by_artifact[target].add(technique)
    present = [n for n in CASE_01_ARTIFACTS if D3F[n] in named_classes(graph)]
    pairs = 0
    techniques: set[URIRef] = set()
    for name in present:
        reached = set()
        for ancestor in at_or_above(graph, D3F[name]):
            reached |= by_artifact.get(ancestor, set())
        pairs += len(reached)
        techniques |= reached
    print(
        f"classes that exist: {len(present)} of {len(CASE_01_ARTIFACTS)},"
        f" artifact and technique pairs {pairs},"
        f" distinct techniques {len(techniques)}"
    )


def base_control(individual: URIRef) -> str:
    """The base control of a NIST control individual, such as ``AC-2``."""
    control_id = str(individual).split("R5_")[-1].replace("_", "-").upper()
    return re.sub(r"^([A-Z]{2})-0*(\d+).*$", r"\1-\2", control_id)


def nist_controls(graph: Graph) -> None:
    """Case 01: from an artifact, and from a technique, to an 800-53 control."""
    links = json.loads(CONTROL_LINKS.read_text())
    expected = {int(k): set(v) for k, v in links["controls"].items()}
    chosen = {int(k): v for k, v in links["techniques"].items()}
    individuals = set(graph.subjects(RDF.type, D3F.NISTControl))
    controls_of: dict[URIRef, set[str]] = defaultdict(set)
    for individual in individuals:
        for prop in CONTROL_LINK_PROPERTIES:
            for technique in graph.objects(individual, D3F[prop]):
                controls_of[technique].add(base_control(individual))
    defences_of: dict[URIRef, set[URIRef]] = defaultdict(set)
    for technique in at_or_below(graph, D3F.DefensiveTechnique):
        for _, target in relations(graph, technique):
            defences_of[target].add(technique)

    def controls_for(artifacts: set[URIRef]) -> set[str]:
        defences = {
            defence
            for artifact in artifacts
            for ancestor in at_or_above(graph, artifact)
            for defence in defences_of.get(ancestor, set())
        }
        return {
            control
            for defence in defences
            for ancestor in at_or_above(graph, defence)
            for control in controls_of.get(ancestor, set())
        }

    offensive = {
        str(attack_id): technique
        for technique in at_or_below(graph, D3F.OffensiveTechnique)
        for attack_id in graph.objects(technique, D3F["attack-id"])
    }
    from_artifact = {
        threat: controls_for({D3F[name]})
        for threat, name in enumerate(THREAT_ARTIFACTS)
    }
    from_technique = {}
    for threat, ids in chosen.items():
        artifacts = {
            target
            for attack_id in ids
            if attack_id in offensive
            for ancestor in at_or_above(graph, offensive[attack_id])
            for _, target in relations(graph, ancestor)
        }
        from_technique[threat] = controls_for(artifacts)
    known = sum(attack_id in offensive for ids in chosen.values() for attack_id in ids)
    print("== NIST SP 800-53 controls, case 01 (expected controls unsigned)")
    print(
        f"control individuals {len(individuals)}, techniques with a control"
        f" {len(controls_of)}, base controls"
        f" {len(set().union(*controls_of.values()))}"
    )
    print(f"chosen ATT&CK IDs found: {known} of {sum(map(len, chosen.values()))}")
    for name, given in (("artifact", from_artifact), ("technique", from_technique)):
        found = sum(bool(given[threat] & expected[threat]) for threat in expected)
        some = sum(bool(given[threat]) for threat in expected)
        print(
            f"from the {name}: threats with a control {some} of {len(expected)},"
            f" expected control found for {found}"
        )


def depth(graph: Graph, cls: URIRef, seen: tuple[URIRef, ...] = ()) -> int | None:
    """The shortest path from ``cls`` up to DigitalArtifact."""
    if cls == D3F.DigitalArtifact:
        return 0
    above = [
        depth(graph, parent, (*seen, cls))
        for parent in named_parents(graph, cls)
        if parent not in seen
    ]
    known = [d for d in above if d is not None]
    return 1 + min(known) if known else None


def class_answers(graph: Graph, data: dict) -> set[str]:
    """Check the class answers against the release; return the classes used."""
    print("== class answers, arm A")
    by_label = {
        str(graph.value(cls, RDFS.label)): cls
        for cls in at_or_below(graph, D3F.DigitalArtifact)
    }
    runs = [
        call["answers"]
        for call in data["calls"]
        if call["call"].startswith("A") and call["answers"] is not None
    ]
    answers = [answer for run in runs for answer in run.values()]
    outside = [a for a in answers if a != NONE and a not in by_label]
    used = set(answers) - {NONE}

    def group(label: str) -> str:
        cls = by_label.get(label)
        if cls is None:
            return label
        for ancestor in graph.transitive_objects(cls, RDFS.subClassOf):
            if isinstance(ancestor, URIRef) and depth(graph, ancestor) == 2:
                return str(graph.value(ancestor, RDFS.label))
        return label

    agree = sum(
        len({group(run[str(item["n"])]) for run in runs}) == 1 for item in data["items"]
    )
    print("labels offered:", len(by_label) - 1)
    print(f"answers {len(answers)}, outside the list {len(outside)}")
    print(f"distinct classes used: {len(used)}")
    print(
        f"grouped at depth 2: all runs agree on {agree} of {len(data['items'])},"
        f" groups used {len({group(a) for a in answers} - {NONE})}"
    )
    return used


def stability(folder: Path, newest: Graph, used: set[str]) -> None:
    print("== releases")
    label_class = {
        str(newest.value(cls, RDFS.label)): cls for cls in named_classes(newest)
    }
    releases = sorted(
        path.stem.removeprefix("d3fend-") for path in folder.glob("d3fend-*.ttl")
    )
    for release in releases:
        graph = load(folder, release)
        classes = named_classes(graph)
        artifacts = at_or_below(graph, D3F.DigitalArtifact)
        same = sum(
            label_class[label] in classes
            and str(graph.value(label_class[label], RDFS.label)) == label
            and named_parents(graph, label_class[label])
            == named_parents(newest, label_class[label])
            for label in used
        )
        gone = {short(c) for c in classes} - {short(c) for c in named_classes(newest)}
        left = {short(c) for c in artifacts} - {
            short(c) for c in at_or_below(newest, D3F.DigitalArtifact)
        }
        deprecated = len(set(graph.subjects(OWL.deprecated, None)))
        print(
            f"{release}: named classes {len(classes)}, artifacts"
            f" {len(artifacts) - 1}, deprecated marks {deprecated},"
            f" class names not in {NEWEST}: {len(gone)},"
            f" artifact names not artifacts in {NEWEST}: {len(left)};"
            f" of the {len(used)} classes used, same ID, label and parents: {same}"
        )
        if left and len(left) <= 8:
            print("   ", sorted(left))


def closure(graph: Graph) -> None:
    import owlrl

    before = len(graph)
    start = time.time()
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(graph)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    print("== OWL-RL closure")
    print(
        f"{before} -> {len(graph)} triples in {time.time() - start:.0f} s,"
        f" peak {peak} MB"
    )


def main(folder: Path, with_closure: bool) -> None:
    data = json.loads(CLASSIFICATION.read_text())
    start = time.time()
    newest = load(folder, NEWEST)
    size(newest, time.time() - start)
    label_match(newest, data["items"])
    weakness_links(newest)
    defence_links(newest)
    nist_controls(newest)
    used = class_answers(newest, data)
    stability(folder, newest, used)
    if with_closure:
        closure(newest)


if __name__ == "__main__":
    main(Path(sys.argv[1]), "--closure" in sys.argv)
