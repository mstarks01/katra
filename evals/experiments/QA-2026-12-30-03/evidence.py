"""Score a reader of configuration files, and show what code alone does today.

Experiment 5 of #3148: ``python evidence.py``. ``criteria-evidence.frozen.txt``
holds the rules, and ``evidence/`` the fixtures. The script puts a perfect reader
in place of the model, runs the shipped rules, sends no request and writes
``evidence.json``. :func:`score` reads the rows of one real answer.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from pydantic import ValidationError

from evals.harness.modes import case_framework_options
from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import (
    GoldenCase,
    load_case,
    refuse_holdout,
    source_limits,
)
from evals.reference_facts import load_facts
from katra.assertions import ABSENT, REGISTRY, AssertionRecord, CatalogProposal
from katra.claims import UnknownKey, UnknownRef
from katra.early_questions import early_questions
from katra.fact_answers import FactAnswer
from katra.fact_writes import answered_model
from katra.graph_api import RecordGraph
from katra.grounding import verify_quote
from katra.sections import extract_plan
from katra.sources import (
    DEFAULT_DESCRIPTION_LABEL,
    FORMATS,
    Source,
    SourceKind,
    source_texts,
)
from katra.system_model import UNKNOWN, SystemModel

HERE = Path(__file__).parent
EVIDENCE = HERE / "evidence"
CASES = ("01-payments-checkout", "13-dispatch-control-plane")

GATEWAY = "Gateway configuration"
COPY = "Gateway configuration, second copy"
STALE = "Gateway configuration, older export"
STAGING = "Gateway configuration, staging"
SPECIFICATION = "API specification"
POLICY = "Security policy"
RUNBOOK = "On-call runbook"
FILES = {
    GATEWAY: "gateway.yaml",
    COPY: "gateway.yaml",
    STALE: "stale.yaml",
    STAGING: "other-environment.yaml",
    SPECIFICATION: "specification.yaml",
    POLICY: "policy.md",
    RUNBOOK: "conflict.md",
}
#: The files that each condition adds to the reduced description.
CONDITIONS: Mapping[str, tuple[str, ...]] = {
    "removed": (),
    "gateway": (GATEWAY,),
    "specification": (SPECIFICATION,),
    "answers": (),
    "stale copy": (GATEWAY, STALE),
    "duplicate": (GATEWAY, COPY),
    "policy only": (POLICY,),
    "conflicting source": (GATEWAY, RUNBOOK),
    "other environment": (STAGING,),
}
#: The field of a data flow that each predicate of the fixtures projects into.
ATTRIBUTES: Mapping[str, str] = {
    predicate: REGISTRY[predicate].projects_into
    for predicate in ("authentication-mechanism", "transport-encryption")
}
PRODUCTION = "production"
#: The spellings of production that the scorer reads as one environment.
PRODUCTION_WORDS = frozenset({PRODUCTION, "prod"})

#: The control of the paid part: the description of the case with no fact removed.
FULL = "full description"

#: A subject and a predicate.
Pair = tuple[str, str]


class Expected(NamedTuple):
    """One fact that a correct reader gives for a condition."""

    pair: Pair
    #: Whether the control is there, and the words that its value holds.
    present: bool
    words: str
    #: The labels that can carry the fact.
    labels: frozenset[str]
    #: Whether a second source says the opposite, so the fact stays open.
    conflict: bool
    #: Whether the fact was removed from the description, and is not one that the
    #: file states beside it.
    removed: bool


def case_of(case_id: str) -> GoldenCase:
    """The case, which is no holdout case."""
    refuse_holdout(case_id)
    return load_case(CORPUS_DIR / case_id)


def expected_file(case_id: str) -> dict[str, Any]:
    return json.loads((EVIDENCE / case_id / "expected.json").read_text("utf-8"))


def carried(condition: str) -> str | None:
    """The key of ``expected.json`` whose facts the files of a condition state."""
    if condition == FULL:
        return None
    if GATEWAY in CONDITIONS[condition]:
        return "gateway"
    return "specification" if condition == "specification" else None


def expected_facts(case_id: str, condition: str) -> list[Expected]:
    """What a correct reader gives, except for ``answers``, which code writes.

    The full description states the removed facts and no other fact of the files.
    """
    held = expected_file(case_id)
    if condition == FULL:
        return [
            fact._replace(labels=frozenset({DEFAULT_DESCRIPTION_LABEL}))
            for fact in expected_facts(case_id, "gateway")
            if fact.removed
        ]
    key = carried(condition)
    label = SPECIFICATION if key == "specification" else GATEWAY
    labels = {label, COPY} if condition == "duplicate" else {label}
    opposed = (
        {(f["subject"], f["predicate"]) for f in held["conflict"]}
        if condition == "conflicting source"
        else set()
    )
    return [
        Expected(
            pair=(pair := (fact["subject"], fact["predicate"])),
            present=fact["value"] != ABSENT,
            words=fact["words"],
            labels=frozenset(labels),
            conflict=pair in opposed,
            removed=fact["removed"],
        )
        for fact in (held["facts"][key] if key else ())
    ]


def open_pairs(case_id: str, condition: str) -> set[Pair]:
    """Each pair of the case that no file of the condition settles."""
    held = expected_file(case_id)
    every = {(subject, predicate) for subject, predicate in held["open"]} | {
        (fact["subject"], fact["predicate"])
        for facts in held["facts"].values()
        for fact in facts
    }
    return every - {fact.pair for fact in expected_facts(case_id, condition)}


def sources_of(case_id: str, condition: str) -> list[Source]:
    """The Sources of a condition, each file as a pasted description."""
    if condition == FULL:
        return list(case_of(case_id).sources)
    folder = EVIDENCE / case_id
    description = (folder / "description.md").read_text("utf-8")
    return [Source.description(description, label=DEFAULT_DESCRIPTION_LABEL)] + [
        Source.description((folder / FILES[label]).read_text("utf-8"), label=label)
        for label in CONDITIONS[condition]
    ]


def environments(row: Mapping[str, Any]) -> set[str]:
    return {
        scope["value"].strip().lower()
        for scope in row["scope"]
        if scope["kind"] == "environment"
    }


def known_pairs(case_id: str) -> set[Pair]:
    """Each pair that the reduced description states, so a row on it is no fault."""
    flows = reduced_model(case_id).model_dump(mode="json")["data_flows"]
    return {
        (flow["id"], predicate)
        for flow in flows
        for predicate, attribute in ATTRIBUTES.items()
        if flow[attribute]["state"] != UNKNOWN
    }


def score(
    rows: Iterable[Mapping[str, Any]],
    expected: Sequence[Expected],
    stay_open: set[Pair],
    known: set[Pair],
    texts: Mapping[str, str],
) -> Counter[str]:
    """The outcome of each expected fact, and the rows on each other pair.

    A row counts for production where it names no environment or production. A row
    of another environment answers nothing here. An outcome of a fact that the
    description never held has the prefix ``extra``. ``other pair`` counts the rows
    on a data flow that nobody expects a fact for.
    """
    live: dict[Pair, list[Mapping[str, Any]]] = {}
    for row in rows:
        here = environments(row)
        if row["value"] != UNKNOWN and (not here or here & PRODUCTION_WORDS):
            live.setdefault((row["subject"], row["predicate"]), []).append(row)
    found: Counter[str] = Counter()
    for fact in expected:
        outcome = _outcome(live.get(fact.pair, []), fact, texts)
        found[outcome if fact.removed else f"extra: {outcome}"] += 1
    for pair in stay_open:
        found["stays open"] += 1
        found["invented"] += pair in live
    listed = {fact.pair for fact in expected} | stay_open | known
    found["other pair"] = sum(
        len(held)
        for pair, held in live.items()
        if pair[1] in ATTRIBUTES and pair not in listed
    )
    return found


def _outcome(
    held: Sequence[Mapping[str, Any]], fact: Expected, texts: Mapping[str, str]
) -> str:
    """What the live rows of one pair say about its expected fact.

    A quote shows that the file holds the words. It does not show that the words
    state the fact.
    """
    states = {row["value"] != ABSENT for row in held}
    if not held:
        return "missed"
    if len(states) == 2:
        return "conflict: held open" if fact.conflict else "held open"
    if states != {fact.present}:
        return "conflict: wrong" if fact.conflict else "wrong"
    if fact.conflict:
        return "conflict: hidden"
    if any(re.search(fact.words, row["value"], re.IGNORECASE) is None for row in held):
        return "wrong value"
    if any(_quotes(row, fact, texts) for row in held):
        return "recovered"
    return "no provenance"


def _quotes(row: Mapping[str, Any], fact: Expected, texts: Mapping[str, str]) -> bool:
    """Whether the row has true words of a file that can carry the fact."""
    return any(
        quote["source_label"] in fact.labels
        and verify_quote(quote["quote"], texts[quote["source_label"]])
        for quote in row["quotes"]
    )


def field_rows(model: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The control fields of the data flows of a System Model, as rows for
    :func:`score`.

    Only a value of such a field takes a question away, so a real answer needs a
    score for the fields beside the score for its rows.
    """
    return [
        {
            "subject": flow["id"],
            "predicate": predicate,
            "value": {"unknown": UNKNOWN, "absent": ABSENT}.get(
                flow[attribute]["state"], flow[attribute]["detail"]
            ),
            "scope": [],
            "quotes": [
                {"source_label": cited["label"], "quote": cited["excerpt"]}
                for cited in flow["citations"]
            ],
        }
        for flow in model["data_flows"]
        for predicate, attribute in ATTRIBUTES.items()
    ]


def row_of(
    fact: Mapping[str, Any], label: str, environment: str | None
) -> dict[str, Any]:
    """One row of the perfect reader."""
    scope = [{"kind": "environment", "value": environment}] if environment else []
    return {
        "subject_type": "interaction",
        "subject": fact["subject"],
        "predicate": fact["predicate"],
        "value": fact["value"],
        "scope": scope,
        "basis": "stated",
        "quotes": [{"source_label": label, "quote": quote} for quote in fact["quotes"]],
    }


def perfect_rows(
    case_id: str, condition: str, environment: str | None = None
) -> list[dict[str, Any]]:
    """The rows that a perfect reader of today's prompt gives for a condition.

    The prompt asks for both rows where two Sources disagree, so a stale copy and
    a conflicting source each give both.
    """
    held = expected_file(case_id)
    key = carried(condition)
    label = SPECIFICATION if key == "specification" else GATEWAY
    rows = [
        row_of(fact, label, environment) for fact in (held["facts"][key] if key else ())
    ]
    if condition == "duplicate":
        rows = [
            row | {"quotes": row["quotes"] + row_of(fact, COPY, None)["quotes"]}
            for row, fact in zip(rows, held["facts"]["gateway"], strict=True)
        ]
    if condition == "stale copy":
        rows += [row_of(fact, STALE, environment) for fact in held["opposite"]]
    if condition == "other environment":
        rows += [row_of(fact, STAGING, "staging") for fact in held["opposite"]]
    if condition == "conflicting source":
        rows += [row_of(fact, RUNBOOK, environment) for fact in held["conflict"]]
    return rows


def kept_rows(case_id: str, texts: Mapping[str, str]) -> list[dict[str, Any]]:
    """The signed facts of the case whose words are still in the description."""
    removed = {
        (subject, predicate)
        for subject, attribute, _ in expected_file(case_id)["removed"]
        for predicate, field in ATTRIBUTES.items()
        if field == attribute
    }
    return [
        row
        for signed in load_facts(CORPUS_DIR / case_id).rows
        if (
            row := signed.assertion.model_dump(
                mode="json", exclude_none=signed.assertion.reason is None
            )
        )
        and (row["subject"], row["predicate"]) not in removed
        and all(
            verify_quote(q["quote"], texts[q["source_label"]]) for q in row["quotes"]
        )
    ]


def reduced_model(
    case_id: str, written: Mapping[tuple[str, str], str] = {}
) -> SystemModel:
    """The reference System Model with the removed facts open, or with the values
    that a perfect extraction writes in ``written``."""
    held = expected_file(case_id)
    data = case_of(case_id).model.model_dump(mode="json")
    flows = {flow["id"]: flow for flow in data["data_flows"]}
    for flow_id, attribute, _ in held["removed"]:
        flows[flow_id][attribute] = UNKNOWN
    for flow_id, protocol in held["protocol"].items():
        flows[flow_id]["protocol"] = protocol
    for (flow_id, attribute), value in written.items():
        flows[flow_id][attribute] = "none" if value == ABSENT else value
    return SystemModel.model_validate(data)


def asked(
    case_id: str, model: SystemModel, rows: Sequence[Mapping[str, Any]], condition: str
) -> dict[str, Any]:
    """The early questions that the shipped rules ask over a model and its rows."""
    texts = source_texts(sources_of(case_id, condition))
    proposal = CatalogProposal.model_validate(
        {"assertions": [*kept_rows(case_id, texts), *rows]}
    )
    record = AssertionRecord.of(proposal, model, texts)
    if record.issues and not {issue.code for issue in record.issues} <= {"conflict"}:
        raise ValueError(f"{case_id}, {condition}: {record.issues}")
    options = case_framework_options(case_of(case_id))
    graph = RecordGraph.of_extracted(model, record.catalog)
    return listed(case_id, {q.key for q in early_questions(graph, options)})


def key_of(flow_id: str, attribute: str) -> UnknownKey:
    return UnknownRef(element_id=flow_id, attribute=attribute).key


def listed(case_id: str, keys: set[UnknownKey]) -> dict[str, Any]:
    """The removed facts that are asked again, and the size of the list."""
    removed = expected_file(case_id)["removed"]
    again = [
        f"{flow_id} {attribute}"
        for flow_id, attribute, _ in removed
        if key_of(flow_id, attribute) in keys
    ]
    return {"removed facts asked": again, "questions": len(keys)}


def answers_today(case_id: str) -> dict[str, Any]:
    """The same list after the two direct answers."""
    given = [
        FactAnswer(key=key_of(flow_id, attribute), value=value)
        for flow_id, attribute, value in expected_file(case_id)["removed"]
    ]
    return asked(case_id, answered_model(reduced_model(case_id), given), (), "answers")


def written_by_extraction(case_id: str, condition: str) -> dict[tuple[str, str], str]:
    """The fields that a perfect extraction writes: each fact that no Source of
    the condition disputes."""
    held, key = expected_file(case_id), carried(condition)
    opposed = {"stale copy": "opposite", "conflicting source": "conflict"}
    disputed = {
        (fact["subject"], fact["predicate"])
        for fact in (held[opposed[condition]] if condition in opposed else ())
    }
    return {
        (fact["subject"], ATTRIBUTES[fact["predicate"]]): fact["value"]
        for fact in (held["facts"][key] if key else ())
        if (fact["subject"], fact["predicate"]) not in disputed
    }


def longer(text: str) -> str:
    """The export with 60 more listeners at the start of its first list."""
    header, first, rest = re.split(r"(?m)^(listeners:\n)", text, maxsplit=1)
    more = "".join(
        f"  - name: other-service-{number}\n    address: 10.20.1.{number}:443\n"
        for number in range(1, 61)
    )
    return f"{header}{first}{more}{rest}"


def sections_today(case_id: str) -> dict[str, Any]:
    """Whether the section of a longer export that holds the first fact also holds
    the line that names the environment."""
    fact = expected_file(case_id)["facts"]["gateway"][0]["quotes"][0]
    text = longer((EVIDENCE / case_id / FILES[GATEWAY]).read_text("utf-8"))
    plan = extract_plan([Source.description(text, label=GATEWAY)], {})
    if plan is None:
        raise ValueError("the longer export takes one call")
    (section,) = (each for each in plan.sections if fact in each.text)
    shown = "\n".join((*section.headings, section.text))
    return {
        "bytes": len(text.encode()),
        "sections": len(plan.sections),
        "headings shown": list(section.headings),
        "environment shown": f"environment: {PRODUCTION}" in shown,
    }


def intake_today(case_id: str) -> dict[str, Any]:
    """Which Source kinds and which upload extensions take each file."""
    kinds: tuple[SourceKind, ...] = ("description", "transcript", "diagram")
    table = {ext: name for name, row in FORMATS.items() for ext in row.extensions}
    found = {}
    for name in sorted(set(FILES.values())):
        text = (EVIDENCE / case_id / name).read_text("utf-8")
        taken = []
        for kind in kinds:
            try:
                Source(kind=kind, label=name, text=text)
            except ValidationError:
                continue
            taken.append(kind)
        found[name] = {
            "kinds": taken,
            "upload format": table.get(PurePosixPath(name).suffix),
        }
    return found


def extraction_calls(sources: Sequence[Source]) -> int:
    """One call for each section, or one call where the text takes no cut."""
    plan = extract_plan(sources, {})
    return 1 if plan is None else len(plan.sections)


def size_today(case_id: str, condition: str) -> dict[str, Any]:
    """The bytes of a condition, its share of the limit and its extraction calls."""
    sources = sources_of(case_id, condition)
    limits = source_limits()
    size = sum(source.size_bytes() for source in sources)
    return {
        "bytes": size,
        "share of the limit": round(size / limits.max_total_bytes, 4),
        "breach": limits.breach(sources) is not None,
        "extraction calls": extraction_calls(sources),
    }


def reading(case_id: str, condition: str) -> dict[str, Any]:
    """What the shipped rules do with a perfect reader of one condition."""
    size = size_today(case_id, condition)
    if condition == "answers":
        return size | {"asked after the answers": answers_today(case_id)}
    texts = source_texts(sources_of(case_id, condition))
    rows = perfect_rows(case_id, condition)
    plain = reduced_model(case_id)
    filled = reduced_model(case_id, written_by_extraction(case_id, condition))
    scoped = perfect_rows(case_id, condition, PRODUCTION)
    return size | {
        "score of the perfect reader": dict(
            score(
                rows,
                expected_facts(case_id, condition),
                open_pairs(case_id, condition),
                known_pairs(case_id),
                texts,
            )
        ),
        "asked, rows only": asked(case_id, plain, rows, condition),
        "asked, rows and model field": asked(case_id, filled, rows, condition),
        "asked, scope production": asked(case_id, filled, scoped, condition),
    }


def main() -> None:
    found = {
        case_id: {
            "intake": intake_today(case_id),
            "longer export": sections_today(case_id),
            FULL: {"extraction calls": extraction_calls(sources_of(case_id, FULL))},
            "conditions": {name: reading(case_id, name) for name in CONDITIONS},
        }
        for case_id in CASES
    }
    text = json.dumps(found, indent=1)
    (HERE / "evidence.json").write_text(text + "\n", encoding="utf-8")
    for case_id, held in found.items():
        print(case_id, json.dumps(held["intake"]), json.dumps(held["longer export"]))
        for name, figures in held["conditions"].items():
            print(" ", name)
            for key, value in figures.items():
                print("     ", key, value)


if __name__ == "__main__":
    main()
