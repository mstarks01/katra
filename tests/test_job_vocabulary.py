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
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from katra import frameworks, graph
from katra.assertions import (
    EXTRACTED,
    REGISTRY,
    AssertionProposal,
    AssertionRecord,
    CatalogProposal,
    proposal_schema,
)
from katra.capability_reader import CapabilityReading, CapabilityRow
from katra.claims import AnalysisMarks, FrameworkName, ProposedVerdict, UnknownRef
from katra.critic_round import Accepted, CriticRound, Reask
from katra.extraction_gate import after_gate
from katra.frameworks import (
    PACKAGES,
    SCHEMAS,
    question_kinds_of,
    reads_capabilities,
    vocabulary,
)
from katra.frameworks.asvs.applicability import applicability_for
from katra.graph_api import RecordGraph
from katra.graph_state import (
    STATE_ASSERTION_CATALOG,
    STATE_ASSERTION_PROPOSAL,
    STATE_CAPABILITY_READING,
    STATE_CAPABILITY_TABLE,
    STATE_SOURCE_TEXTS,
    STATE_SYSTEM_MODEL,
    STATE_VALID_MODEL,
    GraphKeys,
)
from katra.markdown_loader import MarkdownLoader
from katra.provider import sent_schema
from katra.question_kinds import QUESTION_KINDS
from katra.sources import DEFAULT_DESCRIPTION_LABEL
from katra.system_model import SystemModel, emitted_model
from tests.factories import (
    CHECKOUT_ROOT,
    DESCRIPTION_TEXT,
    repo_package_loaders,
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
ISOLATED = (
    "assert",
    "capabilities",
    "critic_asvs",
    "critic_stride",
    "recritic_asvs",
    "recritic_stride",
)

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

#: The Capability key of the third package. Its parent is a key that ASVS reads.
PLANTED_KEY = "profiling"

#: The parent of :data:`PLANTED_KEY`. The shared model does not state it.
PARENT_KEY = "file-download"

#: The third package itself, after the schemas of STRIDE: the ASVS one under
#: another name, which reads each planted value.
THIRD_PACKAGE = f"""

def _third_package():
    from dataclasses import replace

    base = _asvs_package()

    class ThirdRecord(base.record):
        @classmethod
        def capability_keys(cls):
            return frozenset({{{PLANTED_KEY!r}}})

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
    ("capabilities.py", "CapabilityKey = Literal[\n", f'    "{PLANTED_KEY}",\n'),
    (
        "capabilities.py",
        "CAPABILITIES: Mapping[CapabilityKey, Capability] = MappingProxyType(\n    {\n",
        (
            f'"{PLANTED_KEY}": _row("the application profiles people", "Does it'
            f' profile people?", parent="{PARENT_KEY}", reviewed_by=None),\n'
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


def reader_run() -> dict[str, Any]:
    """What an ASVS job makes of a reader row that names :data:`PLANTED_KEY`: the
    table that the reader gets, the keys that the model then states, and the
    applicability of each requirement."""
    selection: tuple[FrameworkName, ...] = ("asvs",)
    keys = GraphKeys.of(selection)
    sources = {DEFAULT_DESCRIPTION_LABEL: DESCRIPTION_TEXT}
    ctx = SimpleNamespace(state={})
    payload = emitted_model(valid_model().model_dump(mode="json"))
    graph.validate_extraction(ctx, keys, selection, payload, sources)
    row = CapabilityRow(
        capability=PLANTED_KEY,
        source_label=DEFAULT_DESCRIPTION_LABEL,
        quote="Customers log in",
    )
    reading = CapabilityReading(capabilities=[row])
    ctx.state[STATE_CAPABILITY_READING] = reading.model_dump(mode="json")
    stated = graph._stated_node_func(keys, selection)
    stated(ctx.state[STATE_VALID_MODEL], ctx, sources)
    model = SystemModel.model_validate(ctx.state[STATE_VALID_MODEL])
    decisions = applicability_for(3, model.capability_facts())
    return {
        "table": ctx.state[STATE_CAPABILITY_TABLE],
        "stated": sorted(statement.capability for statement in model.capabilities),
        "applicability": {key: held.state for key, held in decisions.items()},
    }


def _with_each_pass(selection: tuple[FrameworkName, ...]) -> graph.Pipeline:
    """The graph of ``selection`` with each pass that it can carry."""
    pipeline, _ = scripted_pipeline(
        {},
        frameworks=selection,
        assertions=True,
        capability_reader=reads_capabilities(selection),
    )
    return pipeline


def digests() -> dict[str, str]:
    """The instruction digest of each selection."""
    return {
        "+".join(selection): _with_each_pass(selection).instruction_sha256
        for selection in SELECTIONS
    }


def model_inputs() -> dict[str, dict[str, str]]:
    """The instructions and the schemas of each node, by selection and node. Each
    schema is its JSON text, because a vendor gets the keys in that order."""
    prompts = MarkdownLoader(CHECKOUT_ROOT / "prompts")
    inputs = {}
    for selection in SELECTIONS:
        agents: dict[str, Any] = _with_each_pass(selection).model_agents()
        batches = graph.batch_instructions(prompts, list(agents.values()), selection)
        inputs["+".join(selection)] = {
            name: json.dumps(
                [
                    str(agent.instruction),
                    batches.get(name),
                    agent.output_schema.model_json_schema(),
                    sent_schema(agent.output_schema),
                ]
            )
            for name, agent in agents.items()
        }
    return inputs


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
        env={
            **os.environ,
            "PYTHONPATH": f"{root / 'src'}{os.pathsep}{CHECKOUT_ROOT}",
            # Another hash seed than this process, so the order of a set shows.
            "PYTHONHASHSEED": "1",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


#: What the subprocess of :func:`installed` runs.
_REPORT = """
import json
from katra.assertions import EXTRACTED
from katra.frameworks import SCHEMAS, vocabulary
from tests.test_job_vocabulary import digests, model_inputs, reader_run
kinds = {name: list(held.rulings.question_kinds) for name, held in SCHEMAS.items()}
read = {name: sorted(vocabulary([name]).predicates & set(EXTRACTED)) for name in SCHEMAS}
keys = {name: sorted(vocabulary([name]).capabilities) for name in SCHEMAS}
print(json.dumps({"kinds": kinds, "read": read, "keys": keys,
                  "inputs": model_inputs(), "digests": digests(),
                  "run": reader_run()}))
"""


def test_only_the_package_that_reads_a_kind_gives_it_to_its_critic(installed):
    """The planted kind reaches the critic of the package that reads it, so the
    isolation test below compares builds that differ."""
    given = {
        name for name, kinds in installed["kinds"].items() if PLANTED_KIND in kinds
    }

    assert given == {"third"}


def test_only_the_package_that_reads_a_predicate_makes_it_active(installed):
    """The planted fact is extracted and active for its own package, so the
    isolation test below compares builds that differ."""
    active = {name for name, read in installed["read"].items() if PLANTED_FACT in read}

    assert active == {"third"}


@pytest.mark.parametrize("node", ISOLATED)
def test_an_unselected_package_changes_no_model_input(installed, node):
    present = {s: nodes[node] for s, nodes in model_inputs().items() if node in nodes}

    assert present
    assert present == {s: installed["inputs"][s][node] for s in present}


def test_an_unselected_package_moves_no_instruction_digest(installed):
    assert installed["digests"] == digests()


def test_only_the_package_that_reads_a_key_makes_it_active(installed):
    """The planted key is active for its own package, so the tests of the reader
    compare builds that differ."""
    active = {name for name, keys in installed["keys"].items() if PLANTED_KEY in keys}

    assert active == {"third"}


def test_a_reader_row_of_an_unselected_package_changes_nothing(installed):
    """The table leaves the planted key out, and the row that names it is
    dropped. So the parent stays unstated, and each ASVS requirement keeps its
    applicability."""
    run = reader_run()

    assert PARENT_KEY not in run["stated"]
    assert installed["run"] == run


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


@pytest.mark.parametrize("selection", SELECTIONS)
def test_each_present_selection_reads_each_predicate(selection):
    assert vocabulary(selection).predicates == set(REGISTRY)


#: An extracted predicate that the package of :func:`without_a_fact` classes as
#: unused.
UNUSED_FACT = "mfa-requirement"


@pytest.fixture
def without_a_fact(monkeypatch):
    """A build whose STRIDE package does not read :data:`UNUSED_FACT`. The ASVS
    package still reads it."""
    stride = PACKAGES["stride"]
    package = replace(
        stride, predicate_classes={**stride.predicate_classes, UNUSED_FACT: "unused"}
    )
    monkeypatch.setattr(
        frameworks, "PACKAGES", MappingProxyType({**PACKAGES, "stride": package})
    )


@pytest.mark.parametrize("selection", SELECTIONS)
def test_the_assertion_pass_is_shown_only_what_the_selection_reads(
    without_a_fact, selection
):
    """The prompt of one call, the prompt of a section call and the schema leave
    out a predicate that no selected package reads."""
    pipeline, _ = scripted_pipeline({}, frameworks=selection, assertions=True)
    agent = pipeline.model_agents()[graph.ASSERT_NODE]
    batches = graph.batch_instructions(
        MarkdownLoader(CHECKOUT_ROOT / "prompts"), [agent], selection
    )
    row = sent_schema(agent.output_schema)["$defs"]["AssertionProposal"]
    shown = {
        f"`{UNUSED_FACT}`" in str(agent.instruction),
        f"`{UNUSED_FACT}`" in batches[graph.ASSERT_NODE]["section"],
        UNUSED_FACT in row["properties"]["predicate"]["enum"],
    }

    assert shown == {"asvs" in selection}


def test_the_schema_lists_the_subject_types_of_its_predicates():
    """A subject type outside the list still parses, so it refuses one row and
    not the whole answer."""
    schema = proposal_schema(frozenset({UNUSED_FACT}))
    row = schema.model_json_schema()["$defs"]["AssertionProposal"]["properties"]
    outside = {**_proposed(UNUSED_FACT), "subject_type": "zone"}

    assert set(row["subject_type"]["enum"]) == EXTRACTED[UNUSED_FACT].subjects
    assert schema.model_validate({"assertions": [outside]})


def _proposed(predicate: str) -> dict[str, Any]:
    """One inferred absence of ``predicate`` for a principal."""
    return AssertionProposal(
        subject_type="principal",
        subject="shopper accounts",
        predicate=predicate,
        value="absent",
        basis="inferred",
        explanation="the description names password login and nothing else",
    ).model_dump(mode="json")


def _prepare(ctx: SimpleNamespace, assertions: bool = True) -> None:
    graph.prepare_analysis(
        ctx.state.get(STATE_VALID_MODEL, valid_model().model_dump(mode="json")),
        ctx,
        GraphKeys.of(("stride",)),
        ("stride",),
        MarkdownLoader(CHECKOUT_ROOT / "domains"),
        repo_package_loaders(("stride",)),
        assertions=assertions,
    )


def _park(ctx: SimpleNamespace) -> None:
    graph.park_catalog(
        ctx,
        GraphKeys.of(("stride",)),
        valid_model().model_dump(mode="json"),
        ("stride",),
    )


@pytest.mark.parametrize("node", [_prepare, _park])
def test_the_gate_drops_a_row_that_no_selected_package_reads(without_a_fact, node):
    """The gate checks the predicate again, because a vendor can drop an enum. The
    other row of the answer stays."""
    kept = "administrative-authority"
    rows = [_proposed(UNUSED_FACT), _proposed(kept)]
    ctx = SimpleNamespace(
        state=STATE_ASSERTION_PROPOSAL.entry(
            CatalogProposal(assertions=rows).model_dump(mode="json")
        )
        | STATE_SOURCE_TEXTS.entry({})
    )

    node(ctx)

    record = AssertionRecord.model_validate(ctx.state[STATE_ASSERTION_CATALOG])
    assert [entry.predicate for entry in record.catalog.entries] == [kept]
    assert [(issue.code, issue.row) for issue in record.issues] == [
        ("unknown-predicate", 0)
    ]


def test_a_stride_job_keeps_each_field_capability_and_gets_no_table():
    """STRIDE reads no key, and its lanes still read each Capability that code
    writes from a closed field."""
    keys, payload = GraphKeys.of(("stride",)), valid_model().model_dump(mode="json")
    ctx = SimpleNamespace(state=STATE_SOURCE_TEXTS.entry({}))
    graph.validate_extraction(ctx, keys, ("stride",), emitted_model(payload), {})
    written = {
        statement.capability for statement in after_gate(valid_model()).capabilities
    }

    _prepare(ctx, assertions=False)

    assert vocabulary(("stride",)).capabilities == frozenset()
    assert STATE_CAPABILITY_TABLE not in ctx.state
    assert written
    assert all(f'"{key}"' in ctx.state[STATE_SYSTEM_MODEL] for key in written)
