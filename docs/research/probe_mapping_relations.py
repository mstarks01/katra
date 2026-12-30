"""Score the relation of a mapping apart from its pair, offline (#3159).

The figures in ``mapping-relations.md`` come from this script, except those that
the record names. Run it from the repository root::

    uv run python docs/research/probe_mapping_relations.py

It reads the tracked files beside it and prints the results as JSON.
``--write`` stores them in ``mapping-relations-results.json``, and ``--check``
compares a new run with that file. It makes no model call and reads no network
address.

A relation always goes from the clause to the requirement.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

HERE = Path("docs/research")
FIRST = {
    name: HERE / f"ontology-alignment-{name}.json" for name in ("crosswalk", "marks")
}
DATA = HERE / "mapping-relations-data.json"
RESULTS = HERE / "mapping-relations-results.json"

Links = dict[str, set[str]]
Key = tuple[str, str]
MIRROR = {"subset": "superset", "superset": "subset"}
DIRECTED = ("equal", "subset", "superset")

#: What a relation from a clause to a requirement lets a tool conclude.
TRANSFERS = {
    "equal": {"requirement met, so clause met", "requirement broken, so clause broken"},
    "subset": {"requirement met, so clause met"},
    "superset": {"requirement broken, so clause broken"},
}


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def mirrored(relation: str) -> str:
    """The relation from the other side."""
    return MIRROR.get(relation, relation)


def share(part: int, whole: int) -> dict[str, float | int | None]:
    return {
        "count": part,
        "of": whole,
        "share": round(part / whole, 3) if whole else None,
    }


def matrix(pairs: Iterable[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """Rows by the first relation, columns by the second."""
    out: dict[str, dict[str, int]] = {}
    for (first, second), count in sorted(Counter(pairs).items()):
        out.setdefault(first, {})[second] = count
    return out


def agreed(first: Mapping[Key, str], second: Mapping[Key, str]) -> dict[Key, str]:
    return {key: held for key, held in first.items() if second.get(key) == held}


def labels_of(clauses: Mapping[str, Mapping[str, Any]]) -> dict[Key, str]:
    """The relation that one reader gave to each linked pair."""
    return {
        (clause, unit): relation
        for clause, row in clauses.items()
        for unit, relation in row["links"].items()
    }


def against(rows: Mapping[Key, str], labels: Mapping[Key, str]) -> dict[str, Any]:
    """How the relation of each row compares with the label of both readers."""
    both = sorted(set(rows) & set(labels))
    pairs = [(rows[key], labels[key]) for key in both]
    wrong: Counter[str] = Counter()
    given = 0
    for row, label in pairs:
        allowed = TRANSFERS.get(row, set())
        given += len(allowed)
        wrong.update(allowed - TRANSFERS.get(label, set()))
    return {
        "same relation": share(sum(row == label for row, label in pairs), len(pairs)),
        "matrix, row then readers": matrix(pairs),
        "reversed direction": sum(
            row != label and row == mirrored(label) for row, label in pairs
        ),
        "false equal": [
            list(key) for key in both if rows[key] == "equal" != labels[key]
        ],
        "directed rows that both readers confirm": share(
            sum(row == label for row, label in pairs if row in DIRECTED),
            sum(row in DIRECTED for row, _ in pairs),
        ),
        "conclusions that the rows allow": given,
        "of those, not supported by the readers": dict(wrong),
        "pairs with an unsupported conclusion": [
            list(key)
            for key in both
            if TRANSFERS.get(rows[key], set()) - TRANSFERS.get(labels[key], set())
        ],
    }


def directed(readings: tuple[Mapping[Key, str], Mapping[Key, str]]) -> dict[str, Any]:
    """How often the two readers agree where one of them gave subset or superset."""
    first, second = readings
    pairs = [key for key in first if {first[key], second[key]} & set(MIRROR)]
    return share(sum(first[key] == second[key] for key in pairs), len(pairs))


def link_score(
    found: Links, expected: Links, local: Links, one: Links
) -> dict[str, Any]:
    hits = given = wanted = new = 0
    for clause, units in expected.items():
        got = found[clause] - one[clause]
        hits += len(got & units)
        given += len(got)
        wanted += len(units)
        new += len((got & units) - local[clause])
    return {
        "precision": share(hits, given),
        "recall": share(hits, wanted),
        "expected links that the local terms miss": new,
    }


def shared(clauses: Links, pool: Links) -> Links:
    return {
        clause: {unit for unit, held in pool.items() if terms & held}
        for clause, terms in clauses.items()
    }


def joined(*parts: Links) -> Links:
    return {
        clause: set().union(*(part[clause] for part in parts)) for clause in parts[0]
    }


def arms(
    local: Links,
    external: Links,
    direct: Links,
    pool: dict[str, Links],
    marks: list[dict],
) -> dict[str, Any]:
    first, second = (
        {c: set(row["links"]) for c, row in reader.items()} for reader in marks
    )
    both = {c: first[c] & second[c] for c in local}
    one = {c: first[c] ^ second[c] for c in local}
    by_local = shared(local, pool["local"])
    by_external = shared(external, pool["external"])
    found = {
        "local only": by_local,
        "direct only": direct,
        "external only": by_external,
        "local and direct": joined(by_local, direct),
        "local and external": joined(by_local, by_external),
        "all three": joined(by_local, direct, by_external),
    }
    return {
        "expected links": sum(map(len, both.values())),
        "links that one reader gave": sum(map(len, one.values())),
        "arms": {
            name: link_score(links, both, by_local, one)
            for name, links in found.items()
        },
    }


def kept(rows: Mapping[str, Mapping[str, str]], clause: str) -> set[str]:
    """The proposals of a clause that the mapping reader did not refuse."""
    return {
        term for term, relation in rows.get(clause, {}).items() if relation != "none"
    }


def run() -> dict[str, Any]:
    crosswalk, old_marks = load(FIRST["crosswalk"]), load(FIRST["marks"])["readers"]
    data = load(DATA)
    old_rows = {
        (clause, entry["term"]): entry["relation"]
        for clause, row in crosswalk["heldout"].items()
        for entry in row["direct"]
        if entry["status"] == "accepted"
    }

    before = agreed(*(labels_of(reader["clauses"]) for reader in old_marks))
    pairs = [tuple(pair) for pair in data["pairs"]]
    forward, backward = (
        data["pair_readings"]["forward"],
        data["pair_readings"]["reversed"],
    )

    def readings(source: list[dict], field: str, turn: bool) -> dict[Key, str]:
        return {
            key: mirrored(held[field]) if turn else held[field]
            for key, held in zip(pairs, source, strict=True)
        }

    whole = readings(forward, "relation", False), readings(backward, "relation", True)
    parts = (
        readings(forward, "part_relation", False),
        readings(backward, "part_relation", True),
    )
    after, after_parts = agreed(*whole), agreed(*parts)
    pool = {
        "local": {
            unit: {e["term"] for e in row["local"] if e["status"] == "accepted"}
            for unit, row in crosswalk["pool"].items()
        },
        "external": {
            unit: kept(data["mapping_reader"]["external"], unit)
            for unit in crosswalk["pool"]
        },
    }
    real = data["real_rows"]
    second = data["mapping_reader"]
    real_local = {c: set(r["local"]) & set(second["local"][c]) for c, r in real.items()}
    real_direct = {c: kept(second["direct"], c) for c in real}
    real_marks = [reader["clauses"] for reader in data["real_marks"]]
    real_labels = agreed(*map(labels_of, real_marks))
    author = {
        (c, e["term"]): e["relation"] for c, r in real.items() for e in r["direct"]
    }
    reader_rows = {
        (c, unit): relation
        for c, row in second["direct"].items()
        if c in real
        for unit, relation in row.items()
    }
    synthetic = {
        c: {e["term"] for e in row["local"] if e["status"] == "accepted"}
        for c, row in crosswalk["heldout"].items()
    }
    clauses = data["real_standard"]["clauses"]
    return {
        "first round, by the first labels": against(old_rows, before)
        | {
            "pairs that both readers gave": sum(
                all(key in labels_of(reader["clauses"]) for reader in old_marks)
                for key in old_rows
            )
        },
        "common instructions": {
            "pairs": len(pairs),
            "same relation when one reader reads in reverse": share(
                len(after), len(pairs)
            ),
            "matrix, forward then reversed": matrix(
                (whole[0][key], whole[1][key]) for key in pairs
            ),
            "same relation of the closest part": share(len(after_parts), len(pairs)),
            "matrix of the parts": matrix(
                (parts[0][key], parts[1][key]) for key in pairs
            ),
            "pairs where a reader gave a direction": {
                "whole": directed(whole),
                "closest part": directed(parts),
            },
            "pairs where both readers chose the same passages": sum(
                (one["clause_part"], one["requirement_part"])
                == (two["clause_part"], two["requirement_part"])
                for one, two in zip(forward, backward, strict=True)
                if one["clause_part"] and one["requirement_part"]
            ),
            "first rows against the relation of the closest part": against(
                old_rows, after_parts
            )["same relation"],
            "pairs that a reader marked unsure": [
                sum(held["unsure"] for held in source) for source in (forward, backward)
            ],
            "first labels against these labels": matrix(
                (before[key], after[key]) for key in sorted(set(before) & set(after))
            ),
        },
        "first round, by the labels with instructions": against(old_rows, after),
        "real standard": {
            "clauses": len(clauses),
            "kinds": matrix(
                (real_marks[0][c]["kind"], real_marks[1][c]["kind"]) for c in real
            ),
            "clauses marked ambiguous": [
                sum(row["ambiguous"] for row in reader.values())
                for reader in real_marks
            ],
            "clauses with no expected link": sum(
                not (set(real_marks[0][c]["links"]) & set(real_marks[1][c]["links"]))
                for c in real
            ),
            "readers give one relation": share(
                len(real_labels),
                sum(
                    len(set(real_marks[0][c]["links"]) & set(real_marks[1][c]["links"]))
                    for c in real
                ),
            ),
            "relations that both readers gave": dict(Counter(real_labels.values())),
            "relation of the author's rows": against(author, real_labels),
            "relation of the mapping reader's rows": against(
                {k: v for k, v in reader_rows.items() if v != "none"}, real_labels
            ),
            "links": arms(
                real_local,
                {c: kept(second["external"], c) for c in real},
                real_direct,
                pool,
                real_marks,
            ),
            "effort in rows": {
                "local, written and accepted": [
                    sum(len(r["local"]) for r in real.values()),
                    sum(map(len, real_local.values())),
                ],
                "external, written and accepted": [
                    sum(len(r["external"]) for r in real.values()),
                    sum(len(kept(second["external"], c)) for c in real),
                ],
                "direct, written and accepted": [
                    sum(len(r["direct"]) for r in real.values()),
                    sum(map(len, real_direct.values())),
                ],
            },
        },
        "synthetic standard, with one rule for a part in each arm": arms(
            synthetic,
            {c: kept(second["external"], c) for c in synthetic},
            {c: kept(second["direct"], c) for c in synthetic},
            pool,
            [reader["clauses"] for reader in old_marks],
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    text = json.dumps(run(), indent=1, ensure_ascii=False)
    if options.check:
        same = load(RESULTS) == json.loads(text)
        print("the results are the same" if same else "the results DIFFER")
        return 0 if same else 1
    if options.write:
        RESULTS.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
