"""Follow a public crosswalk from the STRIDE threats of case 01 to ASVS.

The crosswalk numbers in ``framework-relationships.md`` come from this script.
Run it from the repository root, with a folder that holds the downloads::

    python3 docs/research/probe_framework_crosswalk.py <folder>

The folder holds ``mapping_v4.0.3_to_v5.0.0.yml``, the file that the OWASP
ASVS repository publishes for its 5.0.0 release. The script reads the OpenCRE
records of three standards from ``<folder>/opencre-<standard>.json``. Where a
file is absent, it asks the public OpenCRE API for the records and writes the
file, so a second run reads the same records.

Two chains go from a threat to ASVS 5.0.0 requirements:

- from the verb of the threat, through the CAPEC patterns of ``VERB_CAPEC``;
- from the threat, through the CWE entries of ``THREAT_CWE``.

Each chain then goes from an OpenCRE topic to ASVS 4.0.3, and from there to
ASVS 5.0.0 through the mapping file. The script compares each chain with the
expected links in ``framework-relationships-case-01-links.json``.

The author of the record chose both tables, and wrote ``THREAT_CWE`` with the
expected links in view. No person signed the tables or the expected links.

This is a probe, not a gate. It asserts nothing and fails no build. It uses
the standard library only, and it prints requirement IDs and no requirement
text.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

CASE = Path("evals/corpus/01-payments-checkout/claims")
CATALOG = Path("src/katra/frameworks/asvs/catalog.json")
LINKS = Path("docs/research/framework-relationships-case-01-links.json")
MAPPING = "mapping_v4.0.3_to_v5.0.0.yml"
API = "https://www.opencre.org/rest/v1/standard/{standard}?page={page}"
MANUAL = "Linked To"
RELEASE = re.compile(r"v\d+\.\d+\.\d+")

#: The CAPEC patterns chosen for each verb, by the name of the pattern.
VERB_CAPEC = {
    "read": [545, 150, 116],
    "intercept": [157, 158, 651, 117],
    "elicit": [54, 116, 664],
    "recover-credential": [37, 545, 150],
    "guess-credential": [49, 600, 112, 16, 70],
    "use-credential": [560, 555, 653],
    "alter": [165, 75],
    "alter-in-transit": [94, 384, 272, 594],
    "inject": [66, 676, 88, 137, 242, 248, 63, 250, 136],
    "plant": [17, 185, 441, 23, 253],
    "delete": [268, 165],
    "impersonate": [151, 195],
    "forge": [196, 473, 194],
    "replay": [60, 593],
    "ride-session": [62, 103],
    "flood": [125, 488, 482, 469],
    "exhaust-resources": [130, 492, 227, 197],
    "disable": [607, 582, 578],
    "escalate": [233, 1, 180, 87],
    "abuse-grant": [122, 212],
    "unattributable": [268, 571],
}

#: The CWE entries chosen for each reference threat of case 01, by the
#: position of the threat in ``claims/stride.json``.
THREAT_CWE = {
    0: [613, 294],
    1: [345, 306],
    2: [522, 250],
    3: [319, 300],
    4: [250],
    5: [294, 345],
    6: [250, 732],
    7: [778],
    8: [778, 345],
    9: [778],
    10: [311, 312],
    11: [319],
    12: [319],
    13: [526, 522],
    14: [770, 799],
    15: [770],
    16: [307, 521],
    17: [306],
    18: [639, 862],
}

Pairs = set[tuple[int, str]]


def records(folder: Path, standard: str) -> list[dict]:
    """The OpenCRE records of one standard, from the folder or from the API."""
    path = folder / f"opencre-{standard}.json"
    if path.exists():
        return json.loads(path.read_text())
    found: list[dict] = []
    page, pages = 1, 1
    while page <= pages:
        url = API.format(standard=standard, page=page)
        request = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
        with urllib.request.urlopen(request, timeout=40) as response:
            body = json.load(response)
        found += body["standards"]
        pages = int(body["total_pages"])
        page += 1
    path.write_text(json.dumps(found))
    return found


def topics(record: dict, link_types: tuple[str, ...] | None = None) -> set[str]:
    """The OpenCRE topics that one record links to, by ID."""
    return {
        link["document"]["id"]
        for link in record.get("links", [])
        if link["document"]["doctype"] == "CRE"
        and (link_types is None or link["ltype"] in link_types)
    }


def number(section_id: str) -> int:
    """The number in a CAPEC or CWE section ID."""
    return int(re.sub(r"\D", "", section_id))


def old_to_new(folder: Path, catalog: set[str]) -> dict[str, set[str]]:
    """The 5.0.0 requirements that the mapping file gives for each 4.0.3 one."""
    mapping: dict[str, set[str]] = {}
    old = None
    for line in (folder / MAPPING).read_text().splitlines():
        if line.startswith("v4"):
            old = line.strip().rstrip(":").split("-")[1]
            mapping.setdefault(old, set())
        elif old is not None:
            mapping[old] |= set(re.findall(r"v5\.0\.0-([\d.]+\d)", line)) & catalog
    return mapping


def score(name: str, given: Pairs, expected: Pairs) -> None:
    right = given & expected
    print(
        f"{name}: links given {len(given)}, correct {len(right)},"
        f" expected links found {len(right)} of {len(expected)}"
    )


def main(folder: Path) -> None:
    catalog = {
        requirement["id"].lstrip("V")
        for requirement in json.loads(CATALOG.read_text())["requirements"]
    }
    mapping = old_to_new(folder, catalog)
    asvs = records(folder, "ASVS")
    capec = records(folder, "CAPEC")
    cwe = records(folder, "CWE")

    old_of_topic: dict[str, set[str]] = defaultdict(set)
    for record in asvs:
        for topic in topics(record):
            old_of_topic[topic].add(record["sectionID"].lstrip("V"))
    old_ids = set().union(*old_of_topic.values())
    with_target = sum(bool(mapping.get(old)) for old in old_ids)

    def new_of(found: set[str]) -> set[str]:
        return {
            new
            for t in found
            for old in old_of_topic[t]
            for new in mapping.get(old, ())
        }

    print("== OpenCRE records")
    releases = Counter(
        match.group(0) if (match := RELEASE.search(record["hyperlink"])) else "none"
        for record in asvs
    )
    print("ASVS records by the release in the link:", dict(releases))
    print("ASVS 4.0.3 entries with a topic:", len(old_ids))
    print("  with a 5.0.0 requirement in the mapping file:", with_target)
    for name, found in (("CAPEC", capec), ("CWE", cwe)):
        types = Counter(link["ltype"] for r in found for link in r.get("links", []))
        print(f"{name} link types:", dict(types))

    threats = json.loads((CASE / "stride.json").read_text())
    rulings = json.loads((CASE / "asvs.json").read_text())
    requirements = [ruling["requirement"].lstrip("V") for ruling in rulings]
    expected = {
        (threat["threat"], requirement)
        for threat in json.loads(LINKS.read_text())["threats"]
        for requirement in threat["requirements"]
    }
    same_element = {
        (index, ruling["requirement"].lstrip("V"))
        for index, threat in enumerate(threats)
        for ruling in rulings
        if set(threat["affected_element_ids"]) & set(ruling["affected_element_ids"])
    }
    print("== case 01")
    print(
        f"threats {len(threats)}, requirements {len(requirements)},"
        f" pairs {len(threats) * len(requirements)}, expected links {len(expected)}"
    )
    score("same element alone", same_element, expected)

    capec_topics: dict[int, set[str]] = defaultdict(set)
    for record in capec:
        capec_topics[number(record["sectionID"])] |= topics(record)
    verb_reach = {
        verb: new_of({t for pattern in patterns for t in capec_topics[pattern]})
        for verb, patterns in VERB_CAPEC.items()
    }
    chain = {
        (index, requirement)
        for index, threat in enumerate(threats)
        for requirement in requirements
        if requirement in verb_reach[threat["verb"]]
    }
    score("CAPEC chain", chain, expected)
    score("CAPEC chain and same element", chain & same_element, expected)

    used = {entry for entries in THREAT_CWE.values() for entry in entries}
    for name, link_types in (("manual links", (MANUAL,)), ("all links", None)):
        cwe_topics: dict[int, set[str]] = defaultdict(set)
        for record in cwe:
            cwe_topics[number(record["sectionID"])] |= topics(record, link_types)
        chain = {
            (index, requirement)
            for index, entries in THREAT_CWE.items()
            for requirement in requirements
            if requirement in new_of({t for e in entries for t in cwe_topics[e]})
        }
        with_topic = sum(bool(cwe_topics[entry]) for entry in used)
        print(f"CWE entries with a topic, {name}: {with_topic} of {len(used)}")
        score(f"CWE chain, {name}", chain, expected)
        score(f"CWE chain, {name}, and same element", chain & same_element, expected)
        print("  wrong:", sorted(chain - expected))
        print("  missed:", sorted(expected - chain))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
