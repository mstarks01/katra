"""Check that the parts of CI's offline suite ran each collected test once.

Each part writes the test IDs that it collected and the IDs that it kept
(tests/conftest.py, ``KATRA_TEST_SHARD_IDS``). The parts must collect the
same tests, keep disjoint sets, and keep every collected test between them.
Usage: ``python suite_parts.py PART_FILE...``; the exit code is 1 on a fault.
"""

import json
import sys


def faults(parts: list[dict[str, list[str]]]) -> list[str]:
    """Each way in which ``parts`` do not run each collected test once."""
    if not parts:
        return ["no part wrote its test IDs"]
    found = []
    collected = parts[0]["collected"]
    if any(part["collected"] != collected for part in parts):
        found.append("the parts collected different tests")
    kept = [test for part in parts for test in part["kept"]]
    if len(kept) != len(set(kept)):
        found.append(f"{len(kept) - len(set(kept))} tests ran in more than one part")
    missing = set(collected) - set(kept)
    if missing:
        found.append(f"{len(missing)} collected tests ran in no part")
    return found


def main(paths: list[str]) -> int:
    parts = []
    for path in paths:
        with open(path, encoding="utf-8") as part:
            parts.append(json.load(part))
    found = faults(parts)
    for fault in found:
        print(f"fault: {fault}")
    counts = ", ".join(str(len(part["kept"])) for part in parts)
    total = len(parts[0]["collected"]) if parts else 0
    print(f"{len(parts)} parts kept {counts} of {total} collected tests")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
