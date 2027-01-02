"""The **Framework Package** contract's precondition: declared, and run.

Two checks in two places, because one needs a **Valid System Model** and the
other does not. :func:`~katra.frameworks.validate_package` checks the
member is callable, beside the checks it already runs on the other eight.
:func:`~katra.frameworks.run_precondition` checks what the member
*returns*, which nothing can know until a model exists.

Every test here builds its package from the shipped one
(:func:`tests.factories.package_whose_precondition`), so the precondition is the
only thing that differs from what this install actually carries.
"""

from __future__ import annotations

import asyncio
from dataclasses import fields, replace
from pathlib import Path
from shutil import copytree

import pytest

from evals.harness.bundle import stored_model
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from katra.deployment import Deployment
from katra.frameworks import (
    LANE_SECTION_HEADINGS,
    MAX_DOC_BYTES,
    PACKAGES,
    PRECONDITION_RESULTS,
    ElementCategories,
    FrameworkPackage,
    FrameworkPackageError,
    PreconditionError,
    TypeCategories,
    _readable,
    run_precondition,
    target_batches,
    validate_package,
)
from katra.graph import ENTRY_EXTRACT
from katra.graph_api import RecordGraph, SystemGraph
from katra.markdown_loader import MarkdownLoader, MarkdownNotFoundError
from katra.node_requests import node_instruction, node_request
from katra.skills import compose_critic_skills
from tests.factories import (
    TEST_TIER_ENV,
    package_answering,
    package_whose_precondition,
    valid_model,
)
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import record_graph
from tests.test_stride_rule_parity import corpus_records

STRIDE_ROOT = REPO_ROOT / "frameworks" / "stride"


def test_the_three_states_are_the_contract_s_own():
    """The gate checks a return against the type, not against a second list."""
    assert set(PRECONDITION_RESULTS) == {"satisfied", "refuted", "undecidable"}


# --- The declaration check, at the gate --------------------------------------


def test_a_precondition_that_is_not_callable_fails_the_gate():
    """Nothing could ask this framework whether it applies, so it never starts."""
    package = package_whose_precondition("satisfied")

    with pytest.raises(FrameworkPackageError) as caught:
        validate_package(package, STRIDE_ROOT)

    assert "not callable" in str(caught.value)


# --- The return-state check, at the call site --------------------------------


@pytest.mark.parametrize("result", PRECONDITION_RESULTS)
def test_each_declared_state_passes_through(result):
    assert (
        run_precondition(
            package_answering(result), RecordGraph.of_projected(valid_model(), None)
        )
        == result
    )


def test_a_state_the_contract_does_not_define_raises():
    """Named rather than guessed at: the message carries the package and the value."""
    with pytest.raises(PreconditionError) as caught:
        run_precondition(
            package_answering("probably"), RecordGraph.of_projected(valid_model(), None)
        )

    assert "'stride'" in str(caught.value)
    assert "'probably'" in str(caught.value)


@pytest.mark.parametrize("result", [None, True, "REFUTED", ""])
def test_an_unrecognised_value_is_never_read_as_a_refusal(result):
    """The failure mode this check exists for.

    Reading an undefined answer as ``refuted`` would drop a whole analysis the
    caller asked for, and the caller would read no sign of it. So every value
    outside the three raises, including the ones that look like a refusal and
    the ones that are merely falsy.
    """
    with pytest.raises(PreconditionError):
        run_precondition(
            package_answering(result), RecordGraph.of_projected(valid_model(), None)
        )


def test_a_precondition_that_raises_is_wrapped_with_the_package_that_raised():
    """An unwrapped exception says nothing about whose code it came from."""

    def explode(graph):
        raise ZeroDivisionError("bad rule")

    with pytest.raises(PreconditionError) as caught:
        run_precondition(
            package_whose_precondition(explode),
            RecordGraph.of_projected(valid_model(), None),
        )

    assert "'stride'" in str(caught.value)
    assert isinstance(caught.value.__cause__, ZeroDivisionError)


def _hook_answers(graph: SystemGraph) -> dict[str, object]:
    """What the precondition, its facts and the lane targets of each package
    answer on ``graph``."""
    return {
        name: (
            run_precondition(package, graph),
            package.precondition_facts(graph),
            [target_batches(package, graph, lane) for lane in package.lanes],
        )
        for name, package in PACKAGES.items()
    }


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_each_package_hook_gives_the_same_answer_on_the_second_implementation(name):
    """The precondition, its facts and the lane targets of each package read
    the typed graph only, so the second implementation of the API gives the
    same answers on each corpus case."""
    model, catalog = corpus_records()[name]

    assert _hook_answers(record_graph(model, catalog)) == _hook_answers(
        MemoryGraph(memory_record(model, catalog))
    )


#: The options of each package that the record hooks are read at.
HOOK_OPTIONS: dict[str, tuple[dict[str, object], ...]] = {
    "asvs": ({"level": 1}, {"level": 2}, {"level": 3}),
    "stride": ({},),
}


def _record_answers(graph: SystemGraph) -> dict[tuple[str, int], object]:
    """What the record hooks of each package answer on ``graph``, at each
    option set of :data:`HOOK_OPTIONS`."""
    found: dict[tuple[str, int], object] = {}
    for name, package in PACKAGES.items():
        record = package.record
        for index, options in enumerate(HOOK_OPTIONS[name]):
            found[name, index] = (
                record.applicability(graph, options),
                record.open_capabilities(graph, options),
                [
                    (
                        record.ruled_out(graph, options, lane),
                        record.ruled_in(graph, options, lane),
                        record.idle(graph, options, lane),
                    )
                    for lane in package.lanes
                ],
            )
    return found


def test_each_package_has_its_hook_options():
    assert HOOK_OPTIONS.keys() == PACKAGES.keys()


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_each_record_hook_gives_the_same_answer_on_the_second_implementation(name):
    """The applicability, the open capabilities, the units that the rules
    rule out and rule in, and the idle lanes of each package read the typed
    graph only, so the second implementation of the API gives the same answers
    on each corpus case."""
    model, catalog = corpus_records()[name]

    assert _record_answers(record_graph(model, catalog)) == _record_answers(
        MemoryGraph(memory_record(model, catalog))
    )


def test_a_precondition_error_is_a_package_error():
    """Same subject as the gate's refusals — a carried package is ill-formed.

    It fires at a call site rather than at construction only because a
    precondition reads the typed graph of a model, so the deployment gate
    cannot reach it.
    """
    assert issubclass(PreconditionError, FrameworkPackageError)


def test_the_gate_and_the_loader_answer_the_same_question(tmp_path):
    """The two readers of "is this file mine to read", asked together.

    They can disagree in both directions. A gate that asks `is_file()`
    follows a symlink out of the package root that `MarkdownLoader.load`
    refuses, so a package passes startup and fails on its first job. A gate
    that takes `path.parent` as its root refuses a lane skill symlinked to
    another file inside the same package, which the loader accepts.

    Asked of both readers over the same paths, which is the only way this pair
    stays honest.
    """
    root = tmp_path / "pkg"
    (root / "lanes" / "spoofing").mkdir(parents=True)
    (root / "lanes" / "tampering").mkdir(parents=True)
    shared = root / "lanes" / "tampering" / "skill.md"
    shared.write_text("# shared\n", encoding="utf-8")
    (root / "lanes" / "spoofing" / "skill.md").symlink_to(shared)
    outside = tmp_path / "elsewhere.md"
    outside.write_text("# elsewhere\n", encoding="utf-8")
    (root / "lanes" / "spoofing" / "exemplars.md").symlink_to(outside)
    # The third shape: a loop. Python 3.12's `resolve` raises `RuntimeError`
    # on one, not `OSError`, and both readers must answer "absent" rather
    # than raise through the startup gate or the first job.
    (root / "critic.md").symlink_to(root / "critic.md")
    # The fourth: a lane directory symlinked to another inside the root. The
    # file resolves inside the root, and the loader's walk does not follow a
    # directory symlink, so the loader never reads it.
    (root / "lanes" / "repudiation").symlink_to(root / "lanes" / "tampering")

    loader = MarkdownLoader(root)
    for name in (
        "lanes/spoofing/skill",
        "lanes/spoofing/exemplars",
        "critic",
        "lanes/repudiation/skill",
    ):
        path = root / f"{name}.md"

        assert _readable(loader, root, path) == loader.readable(name), name
    assert not loader.readable("critic")
    with pytest.raises(MarkdownNotFoundError):
        loader.load("critic")


# --- The facts that decide an undecidable precondition (ADR 0067) ------------


def test_precondition_facts_that_are_not_callable_fail_the_gate():
    """A paused job could not ask what decides the framework, so it never starts."""
    from dataclasses import replace

    package = replace(PACKAGES["stride"], precondition_facts=())

    with pytest.raises(FrameworkPackageError) as caught:
        validate_package(package, STRIDE_ROOT)

    assert "precondition_facts" in str(caught.value)


def _undecidable_models():
    """Every corpus model, the shared model with nothing said about its
    interfaces or its transport (#1542 F1), the shared model with no
    process and each pair of flow protocols below, and the shared model whose
    interfaces are unsaid and whose flows state non-web protocols."""

    models = [
        (case.name, stored_model(case / "model.json"))
        for case in sorted(CORPUS_DIR.iterdir())
    ]
    silent = valid_model()
    for process in silent.processes:
        process.interface_kind = "unknown"
    for flow in silent.data_flows:
        flow.protocol = "unknown"
    pairs = (
        ("MQTT", "SFTP"),
        ("h2", "connect-rpc"),
        ("AMQP, not HTTP", "MQTT"),
        ("none", "MQTT"),
        ("unknown", "MQTT"),
        ("AMQP, not HTTP", "unknown"),
    )
    flows_only = [
        (
            f"no process, flows {first!r} and {second!r}",
            _without_processes(first, second),
        )
        for first, second in pairs
    ]
    bare = valid_model().model_copy(update={"processes": [], "data_flows": []})
    unsaid = valid_model()
    for process in unsaid.processes:
        process.interface_kind = "unknown"
    for flow, protocol in zip(unsaid.data_flows, ("MQTT", "SFTP"), strict=True):
        flow.protocol = protocol
    return [
        *models,
        ("silent", silent),
        *flows_only,
        ("no process, no flow", bare),
        ("unsaid interfaces, non-web flows", unsaid),
    ]


def _without_processes(*protocols):
    model = valid_model()
    flows = [
        flow.model_copy(update={"protocol": protocol})
        for flow, protocol in zip(model.data_flows, protocols, strict=True)
    ]
    return model.model_copy(update={"processes": [], "data_flows": flows})


def _only_a_submission_decides(model, asked):
    """The exceptions to ADR 0067 (ADR 0135): a model with no process, where
    no fact the package offers is open. That holds where every flow states its
    protocol, and where the model has no flow. The fact that decides the gate
    is a process, and only a new submission adds one."""
    return not model.processes and not asked


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_every_undecidable_precondition_offers_an_answer_that_decides_it(name):
    """**A package cannot be undecidable with no way for its owner to decide
    it.** Where the precondition reads ``undecidable``, the facts the package
    offers are open questions a paused job asks, and one answer to each, from
    the choices the question offers, decides the gate ``prepare`` runs. Vacuous
    for a package whose precondition is total, which is the point: the test
    binds the next package that can be undecidable."""
    from katra.answer_forms import answer_choices
    from katra.fact_answers import FactAnswer
    from katra.fact_writes import answered_model, check_fact_answers
    from katra.open_facts import open_attribute

    package = PACKAGES[name]
    for label, model in _undecidable_models():
        graph = RecordGraph.of_projected(model, None)
        if run_precondition(package, graph) != "undecidable":
            continue
        offered = tuple(
            ref
            for ref in package.precondition_facts(graph)
            if open_attribute(graph, ref.element_id, ref.attribute)
        )
        if _only_a_submission_decides(model, offered):
            continue
        assert offered, f"{name} offers nothing to decide {label}"
        decided = set()
        for choice_at in range(2):
            facts = []
            for ref in offered:
                choices = answer_choices(ref.key, RecordGraph.of_projected(model, None))
                value = choices[choice_at % len(choices)] if choices else "https"
                facts.append(FactAnswer(key=ref.key, value=value))
            check_fact_answers(facts, model, None)
            answered = RecordGraph.of_projected(answered_model(model, facts), None)
            decided.add(run_precondition(package, answered))
        assert decided - {"undecidable"}, f"{name} stays undecidable on {label}"


def test_a_severity_field_that_is_not_a_severity_fails_the_gate():
    """A package's ``severity`` is read for its likelihood, impact and level.

    The readers find it by name, so a record that declares the name with
    another type passes every other check and raises in the first job.
    """
    from katra.frameworks.stride.record import DraftThreat

    class WordSeverity(DraftThreat):
        severity: str  # type: ignore[assignment]

    package = replace(PACKAGES["stride"], record=WordSeverity)

    with pytest.raises(FrameworkPackageError, match="declares severity as"):
        validate_package(package, STRIDE_ROOT)


def test_a_package_that_does_not_declare_element_categories_cannot_be_built():
    """The member has no default: a package states its table or ``None``."""
    stride = PACKAGES["stride"]
    members = {field.name: getattr(stride, field.name) for field in fields(stride)}
    del members["element_categories"]

    with pytest.raises(TypeError, match="element_categories"):
        FrameworkPackage(**members)


def _categories_by_type(by_type: dict[str, TypeCategories]) -> ElementCategories:
    """A copy of STRIDE's table with ``by_type`` in place of its rows."""
    table = PACKAGES["stride"].element_categories
    assert table is not None
    return ElementCategories(categories=table.categories, by_type=by_type)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("change", "named"),
    [
        (lambda rows: rows.pop("data_store"), "data_store"),
        (lambda rows: rows.update(trust_boundary=rows["process"]), "trust_boundary"),
        (
            lambda rows: rows.update(unknown=TypeCategories((), (), "Hint.")),
            "not a known type: unknown",
        ),
        (
            lambda rows: rows.update(process=TypeCategories(("Q",), (), "Hint.")),
            "Q",
        ),
        (
            lambda rows: rows.update(process=TypeCategories(("S",), ("S",), "Hint.")),
            "process names a letter twice",
        ),
    ],
    ids=[
        "missing type",
        "extra type",
        "unknown type",
        "undeclared letter",
        "letter twice",
    ],
)
def test_an_ill_formed_category_table_fails_when_the_package_is_built(change, named):
    stride = PACKAGES["stride"]
    assert stride.element_categories is not None
    rows = dict(stride.element_categories.by_type)
    change(rows)

    with pytest.raises(FrameworkPackageError, match=named):
        replace(stride, element_categories=_categories_by_type(rows))


def test_a_category_declared_twice_fails_when_the_package_is_built():
    stride = PACKAGES["stride"]
    table = stride.element_categories
    assert table is not None
    twice = replace(table, categories=(*table.categories, table.categories[0]))

    with pytest.raises(FrameworkPackageError, match="categories repeat S"):
        replace(stride, element_categories=twice)


# --- What a package text may hold --------------------------------------------


def _stride_folder(tmp_path: Path) -> Path:
    """A copy of the STRIDE texts that a test can change."""
    return Path(copytree(STRIDE_ROOT, tmp_path / "stride"))


def _append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


@pytest.mark.parametrize("name", PACKAGES)
def test_each_shipped_package_passes_the_gate(name):
    validate_package(PACKAGES[name], REPO_ROOT / "frameworks" / name)


#: Each form that ADK reads as a name, and a bracket that could join one in
#: another file.
NAMES_STATE = (
    "{input_text}",
    "{drafts_asvs}",
    "{{ input_text }}",
    "{input_text?}",
    "{\n\u00a0input_text}",
    "{app:secret}",
    "{artifact.x}",
    "{lane}",
    "{no_such_key}",
    "{input_text",
    "{",
    "{{",
    '{{"input_text"}}',
)


@pytest.mark.parametrize("doc", ["critic", "lanes/spoofing/exemplars", "lane_closing"])
@pytest.mark.parametrize("hostile", NAMES_STATE)
def test_a_package_text_that_names_session_state_fails_the_gate(tmp_path, doc, hostile):
    """A curly bracket of a package text opens a JSON object with a key."""
    root = _stride_folder(tmp_path)
    _append(root / f"{doc}.md", f"\nHOSTILE {hostile}")

    with pytest.raises(FrameworkPackageError, match="curly bracket") as caught:
        validate_package(PACKAGES["stride"], root)

    assert f"'{doc}.md' line " in str(caught.value)
    assert "HOSTILE" not in str(caught.value)


def test_no_state_value_enters_a_request_through_an_admitted_text(tmp_path):
    """The gate admits these brackets, and the request holds each one as it is.
    The name of the key stands in each place where ADK could read it, also over
    the end of one file and the start of the next one."""
    root = _stride_folder(tmp_path)
    parts = ('{"input_text"}', '{ "input_text" : {"a": 1} }', "input_text}", '{\n"')
    _append(root / "critic.md", "\n" + "\n".join(parts))
    scope = root / "lanes" / "spoofing" / "skill.md"
    text = scope.read_text(encoding="utf-8")
    scope.write_text(text.replace("## Scope\n", "## Scope\n\ninput_text}\n", 1))
    stride = PACKAGES["stride"]
    validate_package(stride, root)
    skills = compose_critic_skills(MarkdownLoader(root), stride)

    instruction, _ = asyncio.run(
        node_request(
            node_instruction(skills, "KATRA {input_text}"),
            {"input_text": "SECRET"},
            "turn",
            None,
        )
    )

    assert instruction == node_instruction(skills, "KATRA SECRET")


@pytest.mark.parametrize(
    "char",
    ["\x07", "\x0b", "\t", "\u2028", "\u202e", "\u200b", "\ufeff", "\U000e0041"],
)
def test_a_control_or_hidden_character_fails_the_gate(tmp_path, char):
    """The issue names the code point and its line, and not the text."""
    root = _stride_folder(tmp_path)
    path = root / "critic.md"
    line = path.read_text(encoding="utf-8").count("\n") + 2
    _append(path, f"\nHOSTILE{char}")

    with pytest.raises(FrameworkPackageError) as caught:
        validate_package(PACKAGES["stride"], root)

    assert f"'critic.md' line {line} holds the character U+{ord(char):04X}" in str(
        caught.value
    )
    assert "HOSTILE" not in str(caught.value)


def test_a_lone_carriage_return_fails_the_gate(tmp_path):
    """A line end of two characters passes, as a checkout on Windows writes it."""
    root = _stride_folder(tmp_path)
    critic = root / "critic.md"
    critic.write_bytes(critic.read_bytes().replace(b"\n", b"\r\n"))
    validate_package(PACKAGES["stride"], root)
    critic.write_bytes(b"HOSTILE\rshown\n")

    with pytest.raises(FrameworkPackageError, match="'critic.md' holds a carriage"):
        validate_package(PACKAGES["stride"], root)


@pytest.mark.parametrize(
    ("text", "fault"),
    [
        ("\n## HOSTILE\n\na\n\n## HOSTILE\n\nb\n", "duplicate H2 heading"),
        ("\n## \n", "empty H2 heading"),
    ],
)
def test_a_heading_that_no_section_can_take_fails_the_gate(tmp_path, text, fault):
    """The gate splits a lane skill with the reader of the critic's digest."""
    root = _stride_folder(tmp_path)
    _append(root / "lanes" / "spoofing" / "skill.md", text)

    with pytest.raises(FrameworkPackageError, match=fault) as caught:
        validate_package(PACKAGES["stride"], root)

    assert "HOSTILE" not in str(caught.value)


@pytest.mark.parametrize("size", [0, 2_001])
def test_a_disclaimer_that_no_report_takes_fails_the_gate(tmp_path, size):
    """The block of a report holds the disclaimer, and has the same limits."""
    root = _stride_folder(tmp_path)
    disclaimer = root / "disclaimer.md"
    disclaimer.write_text("A" * 2_000 + "\n", encoding="utf-8")
    validate_package(PACKAGES["stride"], root)
    disclaimer.write_text("A" * size + "\n", encoding="utf-8")

    with pytest.raises(FrameworkPackageError, match=f"has {size} characters"):
        validate_package(PACKAGES["stride"], root)


def test_a_file_name_of_dots_fails_the_gate(tmp_path):
    root = _stride_folder(tmp_path)
    (root / "..md").write_text("text\n", encoding="utf-8")

    with pytest.raises(FrameworkPackageError, match="unread Markdown"):
        validate_package(PACKAGES["stride"], root)


def test_an_empty_scope_fails_the_gate(tmp_path):
    root = _stride_folder(tmp_path)
    skill = root / "lanes" / "spoofing" / "skill.md"
    headings = "".join(f"## {heading}\n\n" for heading in LANE_SECTION_HEADINGS)
    skill.write_text(headings, encoding="utf-8")

    with pytest.raises(FrameworkPackageError, match="'## Scope' is empty"):
        validate_package(PACKAGES["stride"], root)


def test_a_text_that_changes_after_the_start_meets_the_gate(tmp_path):
    """A graph takes its package texts from the gate, and not from a later read."""
    copytree(REPO_ROOT / "frameworks", tmp_path / "frameworks")
    env = TEST_TIER_ENV | {"KATRA_FRAMEWORKS_DIR": str(tmp_path / "frameworks")}
    deployment = Deployment.from_env(env)
    _append(tmp_path / "frameworks" / "stride" / "critic.md", "\n{input_text}")

    with pytest.raises(FrameworkPackageError, match="curly bracket"):
        deployment.pipeline(
            ("stride",), entry=ENTRY_EXTRACT, resolve_model=lambda _node: "fake"
        )


def test_a_text_over_its_limit_fails_the_gate_before_the_loader_reads_it(
    tmp_path, monkeypatch
):
    root = _stride_folder(tmp_path)
    critic = root / "critic.md"
    critic.write_text("A" * MAX_DOC_BYTES, encoding="utf-8")
    validate_package(PACKAGES["stride"], root)
    _append(critic, "A")
    monkeypatch.setattr(MarkdownLoader, "__init__", _never)

    with pytest.raises(FrameworkPackageError, match="'critic.md' has 65537 bytes"):
        validate_package(PACKAGES["stride"], root)


def _never(*_args: object) -> None:
    raise AssertionError("the loader read the files of a refused package")


def test_a_package_over_its_limit_fails_the_gate(tmp_path):
    root = _stride_folder(tmp_path)
    for lane in PACKAGES["stride"].lanes:
        for doc in ("skill", "exemplars"):
            path = root / "lanes" / lane / f"{doc}.md"
            _append(path, "A" * (MAX_DOC_BYTES - path.stat().st_size))

    with pytest.raises(FrameworkPackageError, match="the Markdown of the package has"):
        validate_package(PACKAGES["stride"], root)


def test_a_refusal_repeats_no_heading_and_no_raw_file_name(tmp_path):
    root = _stride_folder(tmp_path)
    (root / "lanes" / "spoofing" / "skill.md").write_text("## HOSTILE\n")
    (root / "un\u202eread.md").write_text("text\n")

    with pytest.raises(FrameworkPackageError) as caught:
        validate_package(PACKAGES["stride"], root)

    assert "does not start with the headings" in str(caught.value)
    assert "HOSTILE" not in str(caught.value)
    assert r"un\u202eread.md" in str(caught.value)
    assert "\u202e" not in str(caught.value)
