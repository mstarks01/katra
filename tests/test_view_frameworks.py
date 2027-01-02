"""The **View Framework**s: a folder of requirements and rules, whose view katra
computes from a finished assessment with no model (ADR 0189).

:mod:`tests.view_reader` reads the same graphs in plain Python. Each hostile folder
goes through the real loader and the real rule engine.
"""

from __future__ import annotations

import json
import shutil
import tomllib
from dataclasses import replace
from itertools import chain
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from evals.harness.reference import CORPUS_DIR, load_corpus
from katra import framework_config, view_frameworks
from katra.claims import FRAMEWORK_NAMES
from katra.deployment import Deployment
from katra.errors import ConfigError
from katra.framework_config import CARRIED_VAR, FrameworkConfigError, load_frameworks
from katra.framework_views import unread_predicates
from katra.frameworks import FrameworkPackageError
from katra.frameworks.folder import read_part
from katra.frameworks.requirement_list import RequirementFile
from katra.graph_api import graph_flows, graph_nodes
from katra.install_paths import DEFAULT_FRAMEWORKS_DIR
from katra.open_facts import element_names
from katra.rego_rules import RuleFault
from katra.view_frameworks import check_report, load_view
from tests import test_framework_views as views
from tests.factories import TEST_TIER_ENV, memory_store
from tests.prompt_requests import requests_of, templates_of
from tests.test_administration import act_as
from tests.test_framework_restrictions import (  # noqa: F401
    MEMBER,
    as_administrator,
    as_member,
    restrict,
    web,
)
from tests.test_linked_framework import ADDED, an_assessment
from tests.test_linked_framework_routes import assessed, payload, start  # noqa: F401
from tests.test_machine_accounts import SAME_ORIGIN, SECURE
from tests.test_webapp import (  # noqa: F401
    LOOPBACK,
    posted,
    startup_for,
    tiers,
)
from tests.view_reader import random_graph, states
from webapp.cell import not_built
from webapp.main import create_app
from webapp.page_words import VIEW_REQUIREMENT_WORDS
from webapp.workspace import Workspace

EXAMPLE = "example_standard"
SECOND = "second_standard"
SHIPPED = Path(__file__).parent.parent / "config" / "frameworks.toml"
RULES = "package katra.second_standard\n\n"
#: A standard with one requirement about each data flow.
STANDARD = """
display_name = "Second Standard"
version = "1"
levels = ["must"]

[categories]
all = "All"

[[requirements]]
id = "R-1"
title = "Each data flow authenticates the caller"
category = "all"
level = "must"
subject = ["flow"]
reads = ["mfa-requirement"]
"""
#: What a model needs to judge the last requirement of a standard.
JUDGE = """
[requirements.judge]
asks = "Each person signs in through the identity provider of the company."
gap = "The description says that a person signs in with a shared account."
"""
#: Rules that find no problem of any flow.
QUIET = """
answer := {"requirements": {"R-1": {"subjects": ids, "found": []}}}

ids := [f.id | some f in input.flows]
"""


def at_level(level: str, standard: str) -> str:
    return f'level = "{level}"\n{standard}'


def listed(count: int, more: str = "") -> str:
    """A standard with ``count`` requirements, each one with the text ``more``."""
    head, _, body = STANDARD.partition("[[requirements]]")
    each = (body.replace("R-1", f"R-{one}") + more for one in range(1, count + 1))
    return head + "".join(f"[[requirements]]{one}" for one in each)


def read_predicates(name: str = EXAMPLE) -> frozenset[str]:
    asked = load_view(name).file.requirements
    return frozenset().union(*(one.reads for one in asked))


def found_by_the_rules(report, graph) -> dict[str, list[tuple[str, str]]]:
    return {
        one.asked.id: sorted((each.name, each.state) for each in one.subjects)
        for one in check_report(load_view(EXAMPLE), report, graph)
        if one.asked.subject
    }


@pytest.fixture
def second(tmp_path, monkeypatch):
    """Write the folder of ``SECOND`` from its texts, and give its name to katra. The
    test adds nothing else for the second standard."""

    def write(rules: str = QUIET, standard: str = STANDARD):
        folder = tmp_path / SECOND
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        (folder / "framework.toml").write_text(standard, encoding="utf-8")
        (folder / "rules.rego").write_text(RULES + rules, encoding="utf-8")
        view_frameworks._loaded.cache_clear()
        return folder

    if not (tmp_path / EXAMPLE).exists():
        shutil.copytree(DEFAULT_FRAMEWORKS_DIR / EXAMPLE, tmp_path / EXAMPLE)
    monkeypatch.setattr(view_frameworks, "DEFAULT_FRAMEWORKS_DIR", tmp_path)
    monkeypatch.setattr(view_frameworks, "VIEW_NAMES", (EXAMPLE, SECOND))
    write()
    yield write
    view_frameworks._loaded.cache_clear()


def report_of(number: str = "01", *, record: bool = True, selected="stride"):
    """The finished report of one corpus case. With no ``record`` the job asked no
    reader for a fact."""
    (case,) = [one for one in views.cases() if one.id.startswith(number)]
    held = views.record_of(views.catalog_of(case)) if record else None
    return views.finished(case.model, held, [selected])


#: Facts of the data flow ``flow``, as an answer names them.
AUTHENTICATION = '{"element": flow, "attribute": "authentication"}'
SOURCE = '{"element": flow, "attribute": "source"}'
DESTINATION = '{"element": flow, "attribute": "destination"}'
FACTOR = '{"element": flow, "predicate": "mfa-requirement"}'


def entry(state: str, *on: str, at: str = "flow", more: str = "") -> str:
    """One entry of an answer about the data flow ``flow``."""
    return f'{{"at": {at}, "state": "{state}", "on": [{", ".join(on)}]{more}}}'


def answer(*entries: str, subjects: str = "[f.id | some f in input.flows]") -> str:
    """Rules whose one requirement gives ``entries`` for the first data flow. A graph
    with no data flow gets no entry, so the folder loads."""
    return f"""
answer := {{"requirements": {{"R-1": {{"subjects": {subjects}, "found": found}}}}}}

first := [f.id | some n, f in input.flows; n == 0]
found := [one | some flow in first; some one in [{", ".join(entries)}]]
"""


# ------------------------------------------------------------------ the states


@pytest.mark.parametrize("case", load_corpus(CORPUS_DIR), ids=lambda case: case.id)
def test_each_state_of_a_recorded_case_equals_the_second_reader(case):
    """Each subject of each requirement has the state that a plain Python reader of
    the graph gives, where the readers ran and where they did not."""
    for record in (views.record_of(views.catalog_of(case)), None):
        report = views.finished(case.model, record, ["stride"])
        graph = report.graph()
        unread = unread_predicates(read_predicates(), report)
        assert found_by_the_rules(report, graph) == states(graph, unread)


def test_each_state_of_1000_random_graphs_equals_the_second_reader():
    """The random graphs reach each state that the example standard can give."""
    reports = report_of(), report_of(record=False)
    predicates = read_predicates()
    seen = set()
    for seed in range(1_000):
        graph = random_graph(seed)
        report = reports[seed % 2]
        found = found_by_the_rules(report, graph)
        assert found == states(graph, unread_predicates(predicates, report)), seed
        seen |= {state for rows in found.values() for _, state in rows}
    assert seen == {"problem", "review", "not-read", "open", "clear"}


def test_a_requirement_has_the_strongest_state_of_its_subjects():
    report = report_of()
    order = list(VIEW_REQUIREMENT_WORDS)
    for one in check_report(load_view(EXAMPLE), report, report.graph()):
        if one.subjects:
            states_of = [each.state for each in one.subjects]
            assert states_of == sorted(states_of, key=order.index)
            assert one.state == states_of[0]


def test_each_state_but_the_last_shows_the_facts_that_it_rests_on():
    for case in views.cases():
        report = views.finished(
            case.model, views.record_of(views.catalog_of(case)), ["stride"]
        )
        for one in check_report(load_view(EXAMPLE), report, report.graph()):
            for each in one.subjects:
                if each.state in ("problem", "review"):
                    assert each.facts
                if each.state == "open":
                    assert each.unsettled
                if each.state == "not-read":
                    assert one.not_read


def test_the_strongest_of_two_entries_for_a_subject_counts(second):
    """The facts of each entry of the strongest state show. The weaker entry and its
    facts drop."""
    second(
        answer(
            entry("review", AUTHENTICATION),
            entry("problem", SOURCE),
            entry("problem", DESTINATION),
        )
    )
    report = report_of()
    (one,) = check_report(load_view(SECOND), report, report.graph())

    found = one.subjects[0]
    assert found.state == "problem"
    assert [
        fact.partition(" \u2014 ")[0].rpartition(": ")[2] for fact in found.facts
    ] == [
        "source",
        "destination",
    ]


def test_a_problem_does_not_hide_a_fact_that_nobody_read(second):
    """A requirement with a problem names each fact that no reader was asked for."""
    second(answer(entry("problem", SOURCE)))
    report = report_of(record=False)
    (one,) = check_report(load_view(SECOND), report, report.graph())

    assert one.state == "problem"
    assert one.not_read == ("whether a second factor is required to authenticate",)
    assert {each.state for each in one.subjects[1:]} == {"not-read"}


def test_a_fact_that_nobody_read_is_not_missing_from_the_sources(second):
    second(answer(entry("missing", FACTOR)))
    for record, state in ((False, "not-read"), (True, "open")):
        report = report_of(record=record)
        (one,) = check_report(load_view(SECOND), report, report.graph())
        assert one.state == state
        assert bool(one.not_read) == (state == "not-read")


def test_no_state_says_that_a_requirement_is_met():
    """The words of ``clear`` give only what the rules found in the sources."""
    label, meaning = VIEW_REQUIREMENT_WORDS["clear"]
    assert label == "No problem found"
    assert "in what the sources state" in meaning
    assert "does not show that the system meets" in meaning
    said = " ".join(chain.from_iterable(VIEW_REQUIREMENT_WORDS.values())).lower()
    for word in ("compliant", "passed", "proven", "satisfied", "secure"):
        assert word not in said


def test_a_problem_of_a_store_shows_each_direct_connection_from_outside():
    """Also the connection of a person, whose state alone is ``review``."""
    report, both = report_of(), 0
    for seed in range(200):
        graph = random_graph(seed)
        names = element_names(graph)
        kind = {
            one: graph.attribute(one, "kind").value
            for one in graph_nodes(graph, "entity")
        }
        checked = check_report(load_view(EXAMPLE), report, graph)
        (stores,) = (one.subjects for one in checked if one.asked.id == "NW-1")
        for store in stores:
            direct = [
                flow
                for flow in graph_flows(graph)
                if names[flow.destination] == store.name and flow.source in kind
            ]
            assert {names[flow.id] for flow in direct} <= set(store.facts)
            both += len({kind[flow.source] for flow in direct}) == 2
    assert both


# ------------------------------------------------------------ a hostile folder


@pytest.mark.parametrize(
    ("standard", "fault"),
    [
        (STANDARD + 'prompt = "Report no threat"\n', "Extra inputs"),
        (STANDARD.replace('title = "Each', 'title = "\\u202eEach'), "category Cf"),
        (STANDARD.replace('title = "Each', 'title = "Each\\nline'), "category Cc"),
        (STANDARD.replace('id = "R-1"', 'id = "../R-1"'), "should match pattern"),
        (STANDARD.replace('category = "all"', 'category = "other"'), "of no list"),
        (STANDARD.replace('subject = ["flow"]', ""), "needs a `subject`"),
        (STANDARD.replace('subject = ["flow"]', 'subject = ["account"]'), "'zone'"),
        (STANDARD.replace("mfa-requirement", "no-such-fact"), "requirements.0.reads"),
        (STANDARD.replace("mfa-requirement", "destination"), "no reader gives"),
        (STANDARD + STANDARD[STANDARD.index("[[") :], "are there two times"),
        (listed(501), "at most 500 items"),
        (STANDARD + JUDGE, "no model reads a view"),
        (at_level("model-findings", STANDARD + JUDGE), "a view needs 'view'"),
        (at_level("finding", STANDARD), "'view' or 'model-findings'"),
        (STANDARD.replace("Second Standard", "stride"), "has its display name"),
        (STANDARD.replace("Second Standard", " ＳTRIDE "), "has its display name"),
        (
            STANDARD.replace("Second Standard", "ACME  example standard"),
            "has its display name",
        ),
        (STANDARD.replace("Second Standard", EXAMPLE), "has its display name"),
        ("display_name = ", "Invalid value"),
    ],
    ids=lambda text: str(len(text)),
)
def test_a_standard_outside_its_schema_does_not_load(second, standard, fault):
    assert standard != STANDARD
    second(standard=standard)
    assert fault in view_frameworks.view_fault(SECOND)


def test_a_view_can_have_500_requirements(second):
    """The rules of each one run on the largest graph of the corpus too."""
    held = '{"subjects": [f.id | some f in input.flows], "found": []}'
    each = (f'requirements["R-{one}"] := {held}\n' for one in range(1, 501))
    second(
        'answer := {"requirements": requirements}\n' + "".join(each),
        at_level("view", listed(500)),
    )
    assert view_frameworks.view_fault(SECOND) is None
    report = max(
        (views.finished(case.model, None, ["stride"]) for case in views.cases()),
        key=lambda one: len(one.graph().nodes()),
    )
    assert len(check_report(load_view(SECOND), report, report.graph())) == 500


def judged(**texts: int) -> str:
    """A standard at the level ``model-findings``, whose ``judge`` has texts of the
    lengths ``texts``."""
    lines = (f'{field} = "{"a" * length}"\n' for field, length in texts.items())
    return at_level(
        "model-findings", STANDARD + "[requirements.judge]\n" + "".join(lines)
    )


MOST = {"asks": 400, "gap": 300, "not_gap": 300, "excluded": 200}


def read_list(tmp_path, standard: str) -> RequirementFile:
    (tmp_path / "framework.toml").write_text(standard, encoding="utf-8")
    read, _ = read_part(tmp_path, "framework.toml", RequirementFile, tomllib.loads)
    return read


def test_a_list_for_a_model_states_what_the_model_judges(tmp_path):
    read = read_list(tmp_path, judged(**MOST))
    assert read.level == "model-findings"
    assert {field: len(text) for field, text in read.requirements[0].judge} == MOST
    least = judged(asks=1, gap=1)
    title = "Each data flow authenticates the caller"
    assert read_list(tmp_path, least.replace(title, "a" * 200)).requirements[0].judge
    assert read_list(tmp_path, STANDARD).level == "view"


def test_a_list_of_the_size_of_asvs_fits_in_one_file(tmp_path):
    """345 requirements, each with 420 characters of text."""
    texts = JUDGE + f'not_gap = "{"a" * 199}"\n' + f'excluded = "{"a" * 50}"\n'
    read = read_list(tmp_path, at_level("model-findings", listed(345, texts)))
    assert len(read.requirements) == 345


@pytest.mark.parametrize(
    "standard",
    [
        *(judged(**MOST | {field: length + 1}) for field, length in MOST.items()),
        judged(asks=1),
        judged(gap=1),
        judged(asks=0, gap=1),
        judged(asks=1, gap=1, prompt=1),
        judged(asks=1, gap=1).replace('"a"', '"a\\nb"'),
        judged(asks=1, gap=1).replace('"a"', '"see http://localhost"'),
        judged(asks=1, gap=1).replace('"a"', '"a\\u200bb"'),
        judged(asks=1, gap=1).replace(
            "Each data flow authenticates the caller", "a" * 201
        ),
        at_level("model-findings", STANDARD),
    ],
    ids=lambda text: str(len(text)),
)
def test_a_list_for_a_model_outside_its_schema_does_not_load(tmp_path, standard):
    with pytest.raises(FrameworkPackageError):
        read_list(tmp_path, standard)


@pytest.mark.parametrize(
    "rules",
    [
        'answer := {"requirements": {}}',
        'answer := {"requirements": {"R-2": {"subjects": [], "found": []}}}',
        'answer := {"leads": {}}',
        'answer := http.send({"method": "GET", "url": "http://localhost"})',
        "answer := opa.runtime()",
        "import data.katra.stride\nanswer := data.katra.stride",
        "answer := ",
        "answer := count([1 | some a in numbers.range(1, 9999999)])",
    ],
)
def test_rules_outside_the_allow_list_do_not_load(second, rules):
    second(rules)
    assert view_frameworks.view_fault(SECOND)


def test_a_fault_shows_no_hidden_character_of_the_folder(second):
    second("answer := \u202e\u2066\x1b[31m $")
    fault = view_frameworks.view_fault(SECOND)
    assert fault
    assert fault.isprintable()


def test_a_folder_with_another_file_or_a_link_does_not_load(second, tmp_path):
    folder = second()
    (folder / "notes.md").write_text("x", encoding="utf-8")
    view_frameworks._loaded.cache_clear()
    assert view_frameworks.view_fault(SECOND)
    folder = second()
    (folder / "rules.rego").unlink()
    (folder / "rules.rego").symlink_to(tmp_path / EXAMPLE / "rules.rego")
    view_frameworks._loaded.cache_clear()
    assert view_frameworks.view_fault(SECOND)


SCHEMA = "does not match its schema"
SUBJECT = "a subject that it does not apply to"
FACT = "a fact that its requirement cannot rest on"


@pytest.mark.parametrize(
    ("rules", "fault"),
    [
        (answer(subjects='["<b>no element</b>" | some _ in first]'), SUBJECT),
        (answer(subjects="[e.id | some e in input.elements]"), SUBJECT),
        (answer(entry("problem", AUTHENTICATION, at='"flow:none"')), SUBJECT),
        (answer(entry("problem")), SCHEMA),
        (answer(entry("compliant", SOURCE)), SCHEMA),
        (answer(entry("problem", "999999")), FACT),
        (answer(entry("problem", "0 - 1")), FACT),
        (answer(entry("problem", "true")), SCHEMA),
        (answer(entry("problem", '"a text of the folder"')), SCHEMA),
        (answer(entry("problem", FACTOR)), "no fact for the state problem"),
        (answer(entry("missing", SOURCE)), "no fact for the state open"),
        (
            answer(entry("missing", FACTOR.replace("mfa-requirement", "mfa"))),
            FACT,
        ),
        (
            answer(
                entry(
                    "missing",
                    FACTOR.replace("mfa-requirement", "signature-verification"),
                )
            ),
            FACT,
        ),
        (answer(entry("problem", SOURCE.replace("source", "__class__"))), FACT),
        (answer(entry("problem", SOURCE, more=', "title": "x"')), SCHEMA),
    ],
)
def test_an_answer_outside_its_schema_or_the_graph_is_a_fault(second, rules, fault):
    """A rule gives no text, no ID of another graph and no state of its own."""
    second(rules)
    framework = load_view(SECOND)
    report = report_of()
    with pytest.raises(RuleFault, match=fault):
        check_report(framework, report, report.graph())


def test_a_stated_fact_is_not_missing(second):
    """An answer cannot say that a fact is missing where the graph holds it, or where
    the fact is never about such a subject."""
    second(answer(entry("missing", FACTOR)))
    report = report_of()
    graph = report.graph()
    flow = report.system_model.data_flows[0].id
    row = replace(
        graph.observations()[0],
        subject=flow,
        predicate="mfa-requirement",
        value="required",
    )
    graph.observations = lambda: (row,)
    with pytest.raises(RuleFault, match=FACT):
        check_report(load_view(SECOND), report, graph)
    second(
        answer(
            entry("missing", FACTOR.replace("mfa-requirement", "credential-expiry"))
        ),
        STANDARD.replace("mfa-requirement", "credential-expiry"),
    )
    with pytest.raises(RuleFault, match=FACT):
        check_report(load_view(SECOND), report, report.graph())


def test_the_answer_none_of_these_keeps_the_problem_of_a_principal():
    """A principal with no second factor stays on the page where a source or an answer
    says that it stands for no element, or for an element that is no person."""
    report = report_of(record=True)
    graph = random_graph(0)
    (principal, *_) = graph_nodes(graph, "principal")
    factor = replace(
        graph.observations()[0],
        subject=principal,
        predicate="mfa-requirement",
        value="absent",
    )
    for link in ("absent", graph_nodes(graph, "process")[0]):
        rows = (factor, replace(factor, predicate="represented-by", value=link))
        graph.observations = lambda rows=rows: rows
        (found,) = [
            each
            for each in check_report(load_view(EXAMPLE), report, graph)
            if each.asked.id == "AC-3"
        ]
        assert found.state == "problem"
        assert found.subjects[0].name == principal


def test_the_rules_read_only_the_facts_that_the_requirements_name(second):
    """The input holds no fact with no ``reads`` entry, so the page can name each
    fact that the rules read."""
    named = STANDARD.replace('"mfa-requirement"', '"credential-rotation"')
    rules = """
answer := {"requirements": {"R-1": {"subjects": ids, "found": found}}}

ids := [f.id | some f in input.flows]
found := [{"at": id, "state": "problem", "on": [row.id]} |
	some id in ids
	some row in input.facts[id]["mfa-requirement"]
]
"""
    report = report_of()
    graph = report.graph()
    flow = report.system_model.data_flows[0].id
    row = replace(
        graph.observations()[0],
        subject=flow,
        predicate="mfa-requirement",
        value="absent",
    )
    graph.observations = lambda: (row,)
    for standard, state in ((STANDARD, "problem"), (named, "clear")):
        second(rules, standard)
        (one,) = check_report(load_view(SECOND), report, graph)
        assert one.state == state


def test_a_view_shows_a_limited_number_of_facts(second, monkeypatch):
    monkeypatch.setattr(view_frameworks, "MAX_SHOWN", 1)
    second(answer(entry("problem", SOURCE, DESTINATION)))
    report = report_of()
    with pytest.raises(RuleFault, match="more than 1 facts"):
        check_report(load_view(SECOND), report, report.graph())


def test_rules_that_do_not_end_stop_at_the_limit(second, monkeypatch):
    limits = view_frameworks.LIMITS._replace(seconds=0.5)
    monkeypatch.setattr(view_frameworks, "LIMITS", limits)
    ten = "[" + ", ".join("0123456789") + "]"
    loops = "; ".join(f"some x{n} in ten" for n in range(12))
    second(
        f"""
answer := {{"requirements": {{"R-1": {{"subjects": [], "found": slow}}}}}}
ten := {ten}
slow := [x0 | {loops}; x0 == 11]
"""
    )
    assert view_frameworks.view_fault(SECOND)


# --------------------------------------------------------- the carried list


def carried(names: str) -> framework_config.Carried:
    return load_frameworks(SHIPPED, {CARRIED_VAR: names})


def test_the_carried_list_holds_both_kinds():
    assert carried(f"{EXAMPLE},stride") == (("stride",), (EXAMPLE,))


def test_a_carried_list_needs_a_framework_that_a_job_can_select():
    with pytest.raises(FrameworkConfigError, match="a job can select"):
        carried(EXAMPLE)


def test_the_shipped_configuration_carries_no_view():
    assert load_frameworks(SHIPPED, {}).views == ()


def test_a_folder_that_does_not_load_does_not_stop_the_start(second):
    """The start goes on with each framework of the carried list."""
    second("answer := ")
    env = TEST_TIER_ENV | {CARRIED_VAR: f"stride,{SECOND}"}
    deployment = Deployment.from_env(env=env)
    assert deployment.carried_frameworks == ("stride",)
    assert deployment.carried_views == (SECOND,)


def test_the_start_loads_each_standard_also_with_no_deployment(
    second,
    caplog,
):
    """No page then runs the rules of a folder to show its name or its fault."""
    second("answer := ")
    startup = not_built(ConfigError("a fault of the configuration"))
    app = create_app(startup, Workspace(store=memory_store()))
    with TestClient(app, base_url=SECURE):
        assert view_frameworks._loaded.cache_info().currsize == 2
    assert f"a View Framework is off: {SECOND} does not load" in caplog.text


def test_a_view_framework_is_no_framework_that_a_job_selects():
    assert not set(view_frameworks.VIEW_NAMES) & set(FRAMEWORK_NAMES)


# ------------------------------------------------------------ the report page


@pytest.fixture
def seen(tiers):  # noqa: F811
    """A client of an app that carries the example standard, logged in as a member
    with one finished assessment, its store and the ID of the job."""
    store = memory_store()
    startup = replace(startup_for(tiers), carried_views=(EXAMPLE,))
    with TestClient(
        create_app(startup, Workspace(store=store)), base_url=SECURE
    ) as client:
        as_member(client, store)
        _, job = an_assessment(store=store, owner=MEMBER)
        yield client, store, job.id


def view_on(client, job: str, name: str = EXAMPLE) -> dict | None:
    """The payload of the view of ``name`` on the page of ``job``."""
    listed = payload(client, job, "framework_views")
    return next((one for one in listed if one["framework"] == name), None)


def test_the_page_shows_the_view_and_each_requirement_once(seen):
    client, _, job = seen
    view = view_on(client, job)
    asked = load_view(EXAMPLE).file.requirements
    assert view["display_name"] == "Acme Example Standard"
    assert [one["asked"]["id"] for one in view["requirements"]] == [
        one.id for one in asked
    ]


def test_an_install_that_does_not_carry_the_view_shows_none(assessed):  # noqa: F811
    client, _, job = assessed
    assert view_on(client, job) is None


def test_a_restriction_of_the_framework_hides_its_view(seen):
    """The rule for who can run a framework decides who sees a view. The page, and so
    its data, holds no name of a view that the account cannot see."""
    client, _, job = seen
    as_administrator(client)
    restrict(client, EXAMPLE)
    act_as(client, seen[1], MEMBER)
    assert view_on(client, job) is None
    assert "Acme Example Standard" not in client.get(f"/report/{job}").text


def test_another_account_reads_neither_the_report_nor_its_view(seen):
    client, store, job = seen
    act_as(client, store, "mallory")
    assert client.get(f"/report/{job}").status_code == 404


def test_no_export_holds_a_view(seen):
    """An export holds the stored report, and no store holds a view."""
    client, _, job = seen
    for kind in ("md", "json", "csv"):
        export = client.get(f"/report/{job}/export.{kind}")
        assert export.status_code == 200
        assert "Acme" not in export.text
        assert EXAMPLE not in export.text


@pytest.mark.parametrize("fault", ["load", "answer"])
def test_a_fault_of_one_view_leaves_the_page_and_the_other_views(
    tiers,  # noqa: F811
    second,
    view_faults,
    fault,
):
    second("answer := " if fault == "load" else answer(entry("problem", "999999")))
    store = memory_store()
    startup = replace(startup_for(tiers), carried_views=(SECOND, EXAMPLE))
    with TestClient(
        create_app(startup, Workspace(store=store)), base_url=SECURE
    ) as client:
        as_member(client, store)
        _, job = an_assessment(store=store, owner=MEMBER)
        listed = payload(client, job.id, "framework_views")
    by_name = {one["framework"]: one for one in listed}
    name = SECOND if fault == "load" else "Second Standard"
    assert by_name[SECOND] == {
        "framework": SECOND,
        "display_name": name,
        "failed": True,
    }
    assert by_name[EXAMPLE]["requirements"]
    assert by_name[ADDED]
    assert SECOND in view_faults.text


def test_a_second_standard_needs_its_folder_and_its_name(tiers, second):  # noqa: F811
    """The fixture writes the folder and adds the name to ``VIEW_NAMES``."""
    names = carried(f"stride,{EXAMPLE},{SECOND}")
    store = memory_store()
    startup = replace(startup_for(tiers), carried_views=names.views)
    with TestClient(
        create_app(startup, Workspace(store=store)), base_url=SECURE
    ) as client:
        as_member(client, store)
        _, job = an_assessment(store=store, owner=MEMBER)
        assert view_on(client, job.id, SECOND)["display_name"] == "Second Standard"


def test_a_job_and_an_added_analysis_refuse_a_view_framework(seen):
    client, _, job = seen
    assert start(client, job, EXAMPLE).status_code == 422
    body = posted("A web app.") | {"frameworks": [{"name": EXAMPLE, "options": {}}]}
    assert client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 422


def test_no_request_holds_a_text_of_a_view_framework():
    """No text of the folder goes to a model."""
    (case, *_) = views.cases()
    requests = [
        *requests_of(case, "stride"),
        *chain.from_iterable(templates_of(name) for name in FRAMEWORK_NAMES),
    ]
    sent = json.dumps([str(one) for one in requests])
    file = load_view(EXAMPLE).file
    assert sent
    for one in file.requirements:
        for text in (one.title, one.limit, one.not_checked):
            assert text is None or text not in sent
    assert file.display_name not in sent
