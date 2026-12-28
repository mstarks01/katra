"""A package that a job does not select changes nothing that the job's models read
(ADR 0182, rule 4).

:func:`installed` plants a third package in a copy of ``src/katra``, by the code
edit that a developer makes, because each closed set is read at import. A
subprocess then builds each present selection over that copy, and the tests
compare what each node of :data:`ISOLATED` reads with this tree. A node joins
:data:`ISOLATED` when its input comes from the packages that the job selects.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from katra.claims import AnalysisMarks, FrameworkName, ProposedVerdict, UnknownRef
from katra.critic_round import Accepted, CriticRound, Reask
from katra.frameworks import PACKAGES, SCHEMAS, question_kinds_of
from katra.graph_api import RecordGraph
from katra.provider import sent_schema
from katra.question_kinds import QUESTION_KINDS
from tests.factories import (
    CHECKOUT_ROOT,
    sample_draft,
    sample_ruling,
    scripted_pipeline,
    valid_model,
)

#: Each selection of the present packages.
SELECTIONS: tuple[tuple[FrameworkName, ...], ...] = (
    ("stride",),
    ("asvs",),
    ("asvs", "stride"),
)

#: The nodes whose input an unselected package does not change.
ISOLATED = ("critic_asvs", "critic_stride", "recritic_asvs", "recritic_stride")

#: The question kind of the third package. It has more parts than each
#: present kind, so it also moves the longest ``facets`` list.
PLANTED_KIND = "data-subject-rights"

#: Each part of :data:`PLANTED_KIND`, by the name of its Data Privacy Vocabulary
#: term.
PLANTED_PARTS = (
    "privacy-notice",
    "opting-out-from-process",
    "consent-withdrawn",
    "storage-deletion",
    "pseudonymised-data",
)

#: An extracted predicate of the third package, also a term of that vocabulary.
PLANTED_FACT = "legal-basis"

_NAMES = "".join(f'    "{name}",\n' for name in (PLANTED_FACT, *PLANTED_PARTS))
_FACETS = "".join(f'Facet("{part}", "{part}"), ' for part in PLANTED_PARTS)
_PREDICATES = "".join(
    f'"{part}": _facet("Does it?", "It does.", protects="yes"),\n'
    for part in PLANTED_PARTS
)

#: The third package itself, after the schemas of STRIDE: the ASVS one under
#: another name, which reads each planted value.
THIRD_PACKAGE = f"""

def _third_package():
    from dataclasses import replace

    base = _asvs_package()

    class ThirdRecord(base.record):
        @classmethod
        def capability_keys(cls):
            return frozenset({{"profiling"}})

    read = dict.fromkeys({(PLANTED_FACT, *PLANTED_PARTS)!r}, "required")
    return replace(
        base,
        name="third",
        record=ThirdRecord,
        predicate_classes={{**base.predicate_classes, **read}},
    )


def _third_schemas():
    from dataclasses import replace

    base = _asvs_schemas()

    class ThirdRulings(base.rulings):
        pass

    return replace(base, rulings=ThirdRulings)
"""

#: The third package's code edit: each file of ``katra``, the line that opens a
#: closed set or a table, and what the edit adds after that line.
EDITS: tuple[tuple[str, str, str], ...] = (
    ("assertions.py", "PredicateName = Literal[\n", _NAMES),
    (
        "assertions.py",
        "REGISTRY: Mapping[PredicateName, Predicate] = MappingProxyType(\n    {\n",
        (
            f'"{PLANTED_FACT}": Predicate(extracted=True, meaning="why it may use the'
            ' data", question="Why may {subject} use the data?",'
            f' subjects=frozenset({{"component"}}), value="text"),\n{_PREDICATES}'
        ),
    ),
    ("question_kinds.py", "QuestionKindName = Literal[\n", f'    "{PLANTED_KIND}",\n'),
    (
        "question_kinds.py",
        (
            "QUESTION_KINDS: Mapping[QuestionKindName, QuestionKind] ="
            " MappingProxyType(\n    {\n"
        ),
        (
            f'"{PLANTED_KIND}": QuestionKind(template="What can a person ask of'
            ' {element}?", covers="the rights of a person", topic="Privacy",'
            f' reviewed_by=None, answer="facets", predicate=None, facets=({_FACETS})),\n'
        ),
    ),
    ("capabilities.py", "CapabilityKey = Literal[\n", '    "profiling",\n'),
    (
        "capabilities.py",
        "CAPABILITIES: Mapping[CapabilityKey, Capability] = MappingProxyType(\n    {\n",
        (
            '"profiling": _row("the application profiles people", "Does it profile'
            ' people?", reviewed_by=None),\n'
        ),
    ),
    *(
        (
            f"frameworks/{package}/rules.py",
            "PREDICATE_CLASSES: Mapping[str, ReadClass] = MappingProxyType(\n    {\n",
            "".join(f'"{n}": "unused",\n' for n in (PLANTED_FACT, *PLANTED_PARTS)),
        )
        for package in sorted(PACKAGES)
    ),
    ("claims.py", "FrameworkName = Literal[", '"third", '),
    (
        "frameworks/__init__.py",
        (
            "LANE_CLOSING_DOC: Mapping[FrameworkName, str | None] = MappingProxyType(\n"
            "    {"
        ),
        '"third": None, ',
    ),
    (
        "frameworks/__init__.py",
        "CONTENT_LICENSE: Mapping[FrameworkName, str] = MappingProxyType(\n    {",
        '"third": "Apache-2.0", ',
    ),
    (
        "frameworks/__init__.py",
        "PACKAGES: Mapping[FrameworkName, FrameworkPackage] = MappingProxyType(\n    {",
        '"third": _third_package(), ',
    ),
    (
        "frameworks/__init__.py",
        "SCHEMAS: Mapping[FrameworkName, FrameworkSchemas] = MappingProxyType(\n    {",
        '"third": _third_schemas(), ',
    ),
    (
        "frameworks/__init__.py",
        "        lane_proposals=lambda lane: ThreatProposals,\n    )\n",
        THIRD_PACKAGE,
    ),
)


def _add_after(path: Path, line: str, added: str) -> None:
    """Write ``added`` after ``line``, which ``path`` holds once."""
    text = path.read_text(encoding="utf-8")
    assert text.count(line) == 1, f"{path.name} holds {line!r} {text.count(line)} times"
    path.write_text(text.replace(line, line + added), encoding="utf-8")


def model_inputs() -> dict[str, dict[str, str]]:
    """The instruction and the schemas of each node, by selection and node. Each
    schema is its JSON text, because a vendor gets the keys in that order."""

    def read(agent: Any) -> str:
        schema = agent.output_schema
        return json.dumps(
            [str(agent.instruction), schema.model_json_schema(), sent_schema(schema)]
        )

    return {
        "+".join(selection): {
            name: read(agent)
            for name, agent in scripted_pipeline({}, frameworks=selection)[0]
            .model_agents()
            .items()
        }
        for selection in SELECTIONS
    }


@pytest.fixture(scope="module")
def installed(tmp_path_factory) -> dict[str, Any]:
    """What a build that carries the third package shows its models."""
    root = tmp_path_factory.mktemp("third")
    source = root / "src" / "katra"
    shutil.copytree(
        CHECKOUT_ROOT / "src" / "katra",
        source,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for folder in ("config", "domains", "frameworks", "prompts"):
        (root / folder).symlink_to(CHECKOUT_ROOT / folder)
    for file, line, added in EDITS:
        _add_after(source / file, line, added)
    done = subprocess.run(
        [sys.executable, "-c", _REPORT],
        cwd=CHECKOUT_ROOT,
        env={**os.environ, "PYTHONPATH": f"{root / 'src'}{os.pathsep}{CHECKOUT_ROOT}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


#: What the subprocess of :func:`installed` runs.
_REPORT = """
import json
from katra.frameworks import SCHEMAS
from tests.test_job_vocabulary import model_inputs
kinds = {name: list(held.rulings.question_kinds) for name, held in SCHEMAS.items()}
print(json.dumps({"kinds": kinds, "inputs": model_inputs()}))
"""


def test_only_the_package_that_reads_a_kind_gives_it_to_its_critic(installed):
    """The planted kind reaches the critic of the package that reads it, so the
    isolation test below compares builds that differ."""
    given = {
        name for name, kinds in installed["kinds"].items() if PLANTED_KIND in kinds
    }

    assert given == {"third"}


@pytest.mark.parametrize("node", ISOLATED)
def test_an_unselected_package_changes_no_model_input(installed, node):
    present = {s: nodes[node] for s, nodes in model_inputs().items() if node in nodes}

    assert present
    assert present == {s: installed["inputs"][s][node] for s in present}


def test_each_package_has_its_own_rulings_class():
    """The class holds the kinds, so a shared one holds the kinds of one package."""
    assert len({held.rulings for held in SCHEMAS.values()}) == len(SCHEMAS)


@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_each_present_critic_gets_each_kind(framework):
    assert SCHEMAS[framework].rulings.question_kinds == tuple(QUESTION_KINDS)


#: A kind that the package of :func:`without_a_kind` classes as unused.
UNUSED_KIND = "capacity-limits"


@pytest.fixture
def without_a_kind(monkeypatch):
    """The STRIDE critic of a package that reads no part of :data:`UNUSED_KIND`."""
    unused = {predicate: "unused" for _, predicate in QUESTION_KINDS[UNUSED_KIND].parts}
    stride = PACKAGES["stride"]
    package = replace(stride, predicate_classes={**stride.predicate_classes, **unused})
    rulings = SCHEMAS["stride"].rulings
    monkeypatch.setattr(rulings, "question_kinds", question_kinds_of(package))
    return rulings


def _first_look(question: str):
    """The round's first look at one ruling that waits on ``question``."""
    draft = sample_draft("S-01")
    ref = UnknownRef(element_id=draft.affected_element_ids[0], question=question)
    ruling = sample_ruling(
        draft.id, verdict=ProposedVerdict(reason="rests on it", related_unknowns=[ref])
    )
    critic_round = CriticRound.of(
        "stride",
        RecordGraph.of_projected(valid_model(), None),
        [draft],
        AnalysisMarks(),
        quotes_checked=True,
        ruled_in=(),
    )
    return critic_round.first([ruling.model_dump(mode="json")])


def test_the_gate_sends_a_kind_outside_the_critics_kinds_to_the_re_ask(without_a_kind):
    """The gate checks the kind again, because a vendor can drop an enum."""
    refused = _first_look(UNUSED_KIND)

    assert isinstance(refused, Reask)
    assert [problem.kind for problem in refused.problems] == ["unresolved-unknown"]
    assert isinstance(_first_look("audit-evidence"), Accepted)


def test_a_critic_is_shown_only_its_own_kinds(without_a_kind):
    """The prompt and the schema of both review nodes leave out the kind and
    the parts that only it has."""
    pipeline, _ = scripted_pipeline({}, frameworks=("stride",))
    agents = pipeline.model_agents()
    parts = {facet.id for facet in QUESTION_KINDS[UNUSED_KIND].facets}

    for node in ("critic_stride", "recritic_stride"):
        assert UNUSED_KIND not in str(agents[node].instruction)
        shapes = sent_schema(agents[node].output_schema)["$defs"]["UnknownRef"]["anyOf"]
        fields = next(s["properties"] for s in shapes if "question" in s["properties"])
        assert UNUSED_KIND not in json.dumps(fields["question"])
        assert not parts & set(fields["facets"]["items"]["enum"])
