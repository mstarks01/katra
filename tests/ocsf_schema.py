"""The check of an OCSF event against the pinned OCSF 1.10.0 schema.

``tests/fixtures/ocsf-1.10.0-required.json`` is a copy of the required
attributes and the ``at_least_one`` constraints of each class and object
that the ``ocsf`` encoder writes, from the schema that its ``source`` field
names. A child's constraint replaces its parent's. The copy adds one key
that is not a schema field: ``activity_name_required_for`` states the rule
of the dictionary's ``activity_name``, which a line of activity 99 (Other)
must hold.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "ocsf-1.10.0-required.json").read_text()
)


def _faults(value: dict[str, Any], rules: dict[str, Any], path: str) -> list[str]:
    """Each required attribute and ``at_least_one`` set that ``value`` lacks,
    and the faults of each typed object that it holds."""
    held = {key for key, item in value.items() if item is not None}
    faults = [
        f"{path}.{key} is missing" for key in rules["required"] if key not in held
    ]
    faults += [
        f"{path} has none of {names}"
        for names in rules["at_least_one"]
        if held.isdisjoint(names)
    ]
    for key in sorted(held & SCHEMA["types"].keys()):
        kind = SCHEMA["types"][key]
        if kind not in SCHEMA["objects"]:
            continue
        items = value[key] if isinstance(value[key], list) else [value[key]]
        for item in items:
            faults += _faults(item, SCHEMA["objects"][kind], f"{path}.{key}")
    return faults


def ocsf_faults(line: dict[str, Any]) -> list[str]:
    """Each attribute that ``line`` lacks for its class, or the class that the
    schema copy does not hold."""
    rules = SCHEMA["classes"].get(str(line.get("class_uid")))
    if rules is None:
        return [f"class {line.get('class_uid')} is not in the schema copy"]
    path = str(line.get("message"))
    faults = _faults(line, rules, path)
    named = line.get("activity_name") is not None
    if line.get("activity_id") in SCHEMA["activity_name_required_for"] and not named:
        faults.append(f"{path}.activity_name is missing")
    return faults
