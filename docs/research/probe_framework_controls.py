"""Measure NIST SP 800-53 in OSCAL, and three ways from a finding to a control.

The 800-53 numbers in ``framework-relationships.md`` come from this script and
from ``probe_framework_d3fend.py``. Put these public files in a folder:

- from ``usnistgov/oscal-content``, path ``nist.gov/SP800-53/rev5/json/``: the
  catalog ``NIST_SP-800-53_rev5_catalog.json`` and the four baseline profiles
  ``NIST_SP-800-53_rev5_<name>-baseline_profile.json``;
- from ``center-for-threat-informed-defense/mappings-explorer``, path
  ``mappings/nist_800_53/attack-16.1/nist_800_53-rev5/enterprise/``: the file
  ``nist_800_53-rev5_attack-16.1-enterprise.json``;
- the ``opencre-CWE.json`` and ``opencre-ASVS.json`` files that
  ``probe_framework_crosswalk.py`` writes.

Then run the script from the repository root::

    uv run python docs/research/probe_framework_controls.py <folder> [<sweep>]

It reads the OpenCRE records of 800-53 from the folder, or asks the public
OpenCRE API for them and writes the file.

``<sweep>`` is a folder of an eval sweep that holds ``*.reports/*.report.json``
files. The record used ``evals/runs/20261024T-sonnet-medium-sweep``. Git does
not track ``evals/runs``, so a reader of the repository cannot run that part.
Without ``<sweep>``, the script skips it.

The author of the record wrote the expected controls and the techniques of
case 01 (``framework-relationships-800-53-links.json``), the table from a
ground to a control (``framework-relationships-control-table.json``) and the
rule ``FITS`` below. No person signed any of the three.

This is a probe, not a gate. It asserts nothing and fails no build. It makes
no model call.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from katra.assertions import REGISTRY

HERE = Path("docs/research")
LINKS = HERE / "framework-relationships-800-53-links.json"
TABLE = HERE / "framework-relationships-control-table.json"
CATALOG = "NIST_SP-800-53_rev5_catalog.json"
PROFILE = "NIST_SP-800-53_rev5_{name}-baseline_profile.json"
CTID = "nist_800_53-rev5_attack-16.1-enterprise.json"
OPENCRE_NAME = "NIST 800-53 v5"
API = "https://www.opencre.org/rest/v1/standard/{standard}?page={page}"
MANUAL = "Linked To"
TECHNICAL_FAMILIES = ("ac", "au", "ia", "sc", "si", "cm")
BY_SOURCE = "BY_SOURCE"

#: The controls that count as a fit for a finding of each STRIDE category. A
#: control fits where its ID starts with one of the strings.
FITS = {
    "spoofing": ("IA-", "SC-23"),
    "tampering": ("SC-8", "SI-7", "SI-10", "AC-3", "AC-6", "IA-9"),
    "repudiation": ("AU-", "IA-2"),
    "information-disclosure": ("SC-8", "SC-28", "AC-3", "AC-6", "IA-5"),
    "denial-of-service": ("SC-5", "SC-6", "SC-7"),
    "elevation-of-privilege": ("AC-3", "AC-6", "IA-"),
}


def base_control(control_id: str) -> str:
    """The base control of an ID such as ``AC-02.1``, written ``AC-2``."""
    return re.sub(r"^([A-Z]{2})-0*(\d+).*$", r"\1-\2", control_id.upper())


def is_withdrawn(control: dict) -> bool:
    return any(
        prop["name"] == "status" and prop["value"] == "withdrawn"
        for prop in control.get("props", [])
    )


def prose(part: dict) -> str:
    inner = " ".join(prose(child) for child in part.get("parts", []))
    return f"{part.get('prose', '')} {inner}"


def catalog(folder: Path) -> dict[str, dict]:
    """Print the size of the catalog; return each control by its ID."""
    content = json.loads((folder / CATALOG).read_text())["catalog"]
    metadata = content["metadata"]
    controls: dict[str, dict] = {}
    enhancements = 0

    def walk(control: dict, depth: int) -> None:
        nonlocal enhancements
        controls[control["id"].upper()] = control
        enhancements += depth > 0
        for child in control.get("controls", []):
            walk(child, depth + 1)

    for group in content["groups"]:
        for control in group.get("controls", []):
            walk(control, 0)
    withdrawn = sum(is_withdrawn(control) for control in controls.values())
    parts = {p["name"] for c in controls.values() for p in c.get("parts", [])}
    print("== 800-53 in OSCAL")
    print(f"version {metadata['version']}, OSCAL {metadata['oscal-version']}")
    print(
        f"families {len(content['groups'])}, controls"
        f" {len(controls) - enhancements}, enhancements {enhancements},"
        f" withdrawn among both {withdrawn}"
    )
    print("part names:", sorted(parts))
    statement = " ".join(
        prose(part) for part in controls["IA-5"]["parts"] if part["name"] == "statement"
    )
    print(
        "IA-5 statement names a parameter beside 'refreshing':",
        bool(re.search(r"refreshing authenticators \{\{ insert: param", statement)),
    )
    for name in ("LOW", "MODERATE", "HIGH", "PRIVACY"):
        profile = json.loads((folder / PROFILE.format(name=name)).read_text())
        ids = [
            control_id
            for imported in profile["profile"]["imports"]
            for included in imported.get("include-controls", [])
            for control_id in included.get("with-ids", [])
        ]
        technical = sum(i.split("-")[0] in TECHNICAL_FAMILIES for i in ids)
        print(f"{name} baseline: {len(ids)} entries, {technical} in AC AU IA SC SI CM")
    return controls


def opencre(folder: Path) -> None:
    """The OpenCRE topics that 800-53 shares with CWE and with ASVS."""
    path = folder / "opencre-NIST-800-53.json"
    if path.exists():
        records = json.loads(path.read_text())
    else:
        records = []
        page, pages = 1, 1
        while page <= pages:
            url = API.format(standard=urllib.parse.quote(OPENCRE_NAME), page=page)
            request = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
            with urllib.request.urlopen(request, timeout=40) as response:
                body = json.load(response)
            records += body["standards"]
            pages = int(body.get("total_pages", 1))
            page += 1
        path.write_text(json.dumps(records))

    def topics(found: list[dict], link_type: str | None) -> set[str]:
        return {
            link["document"]["id"]
            for record in found
            for link in record.get("links", [])
            if link["document"]["doctype"] == "CRE"
            and link_type in (None, link["ltype"])
        }

    types = Counter(link["ltype"] for r in records for link in r.get("links", []))
    own = topics(records, MANUAL)
    cwe = json.loads((folder / "opencre-CWE.json").read_text())
    asvs = json.loads((folder / "opencre-ASVS.json").read_text())
    print("== OpenCRE")
    print(f"800-53 entries {len(records)}, link types {dict(types)}")
    print(
        f"topics with a manual 800-53 link {len(own)}, of which with a manual"
        f" CWE link {len(own & topics(cwe, MANUAL))}, with an ASVS link"
        f" {len(own & topics(asvs, None))}"
    )


def attack_route(folder: Path) -> None:
    """Case 01: from the chosen ATT&CK techniques to 800-53, through CTID."""
    links = json.loads(LINKS.read_text())
    expected = {int(k): set(v) for k, v in links["controls"].items()}
    techniques = {int(k): v for k, v in links["techniques"].items()}
    rows = [
        row
        for row in json.loads((folder / CTID).read_text())["mapping_objects"]
        if row.get("mapping_type") == "mitigates"
    ]
    controls_of: dict[str, set[str]] = defaultdict(set)
    techniques_of: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        control = base_control(row["capability_id"])
        controls_of[row["attack_object_id"]].add(control)
        techniques_of[control].add(row["attack_object_id"])
    widest, count = max(
        ((c, len(found)) for c, found in techniques_of.items()), key=lambda x: x[1]
    )
    given = {
        threat: set().union(*(controls_of[t] for t in chosen))
        for threat, chosen in techniques.items()
    }
    with_control = [threat for threat in expected if given[threat]]
    found = [threat for threat in expected if given[threat] & expected[threat]]
    in_first_three = 0
    for threat in with_control:
        order = sorted(given[threat], key=lambda c: (len(techniques_of[c]), c))
        in_first_three += bool(set(order[:3]) & expected[threat])
    print("== case 01 through the CTID map (expected controls unsigned)")
    print(
        f"mitigates rows {len(rows)}, techniques {len(controls_of)},"
        f" base controls {len(techniques_of)}"
    )
    print(f"{widest} mitigates {count} of {len(controls_of)} techniques")
    print(
        f"threats {len(expected)}, with no technique"
        f" {sum(not chosen for chosen in techniques.values())},"
        f" with a control {len(with_control)}, expected control found"
        f" {len(found)}"
    )
    print(
        f"links {sum(len(given[t]) for t in expected)}, median controls for"
        f" one threat {statistics.median_high(len(given[t]) for t in with_control)}"
    )
    print(
        f"rarest control first: expected control in the first three for"
        f" {in_first_three} of {len(with_control)}"
    )


def table_check(controls: dict[str, dict]) -> dict:
    """Compare the ground table with the registry and with the catalog."""
    table = json.loads(TABLE.read_text())
    predicates = table["predicates"]
    values = [
        *predicates.values(),
        *table["attributes"].values(),
        *table["authentication_by_source"].values(),
    ]
    used = {value for value in values if value not in (None, BY_SOURCE)}
    bad = [c for c in used if c not in controls or is_withdrawn(controls[c])]
    mapped = sum(value is not None for value in predicates.values())
    attributes = sum(value is not None for value in table["attributes"].values())
    print("== ground table (unsigned)")
    print(
        f"predicates in the registry {len(REGISTRY)}, in the table"
        f" {len(predicates)}, same set {set(REGISTRY) == set(predicates)}"
    )
    print(
        f"predicates with a control {mapped}, with none"
        f" {len(predicates) - mapped}; attributes with a control {attributes}"
        f" of {len(table['attributes'])}"
    )
    print(f"distinct controls {len(used)}, absent or withdrawn {bad}")
    return table


def source_kind(model: dict, flow_id: str) -> str:
    """``human`` where the source of the flow is a human external entity."""
    source = next(
        (flow["source"] for flow in model["data_flows"] if flow["id"] == flow_id), None
    )
    human = any(
        entity["id"] == source and entity["kind"] == "human"
        for entity in model["external_entities"]
    )
    return "human" if human else "other"


def control_of(ground: dict, model: dict, table: dict) -> tuple[str | None, str]:
    """The control of one ground, and the state of the ground."""
    kind = ground["kind"]
    if kind in ("absent-attribute", "unknown-attribute"):
        control = table["attributes"].get(ground["attribute"])
        subject = ground["element_id"]
        state = "absent" if kind == "absent-attribute" else "unknown"
    elif kind in ("assertion", "unknown-assertion"):
        match = re.match(r"assertion:([a-z-]+)~([^~]*)~", ground["assertion"])
        control = table["predicates"].get(match.group(1)) if match else None
        subject = match.group(2) if match else ""
        state = "fact" if kind == "assertion" else "unknown"
    else:
        return None, ""
    if control == BY_SOURCE:
        control = table["authentication_by_source"][source_kind(model, subject)]
    return control, state


def replay(sweep: Path, table: dict) -> None:
    """Give each STRIDE finding of a sweep the controls of its grounds."""
    findings = []
    versions = set()
    for path in sorted(sweep.glob("*.reports/*.report.json")):
        report = json.loads(path.read_text())
        report = report.get("report", report)
        versions.add(report["schema_version"])
        for analysis in report["analyses"]:
            if analysis["framework"] != "stride":
                continue
            for claim in analysis["claims"]:
                pairs = [
                    control_of(ground, report["system_model"], table)
                    for ground in claim["grounds"]
                ]
                controls = {control for control, _ in pairs if control}
                states = {state for control, state in pairs if control}
                findings.append((claim["category"], controls, states))
    total = len(findings)
    with_control = sum(bool(controls) for _, controls, _ in findings)
    print("== replay on a local sweep (not in git; fit rule unsigned)")
    print(
        f"report files {len(list(sweep.glob('*.reports/*.report.json')))},"
        f" schema versions {sorted(versions)}, case folders"
        f" {len(list(sweep.glob('*.reports')))}"
    )
    print(f"findings {total}, with a control {with_control}")
    print(
        "controls for one finding:",
        dict(sorted(Counter(len(controls) for _, controls, _ in findings).items())),
    )
    fit_total = 0
    for category, fits in FITS.items():
        rows = [controls for found, controls, _ in findings if found == category]
        fit = sum(any(c.startswith(fits) for c in controls) for controls in rows)
        fit_total += fit
        print(f"  {category}: a fitting control for {fit} of {len(rows)}")
    print(f"  all: {fit_total} of {total}")
    states = Counter(tuple(sorted(found)) for _, _, found in findings)
    print("findings by the states of their grounds:", dict(states))
    print(
        "findings with a ground of each state:",
        dict(Counter(state for _, _, found in findings for state in found)),
    )
    print(
        "controls used:",
        Counter(c for _, controls, _ in findings for c in controls).most_common(),
    )


def main(folder: Path, sweep: Path | None) -> None:
    controls = catalog(folder)
    opencre(folder)
    attack_route(folder)
    table = table_check(controls)
    if sweep is not None:
        replay(sweep, table)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
