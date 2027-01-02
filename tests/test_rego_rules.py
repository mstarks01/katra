"""A rule folder through the real loader and the real engine (ADR 0187).

Each folder here is hostile or broken. katra names what it accepts, so each
test shows one thing outside of that, and the refusal of it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from katra import host_needs, rego_rules, sandbox, sandbox_runner
from katra.candidates import generate_candidates
from katra.claims import UnknownRef
from katra.frameworks import (
    PACKAGES,
    PRECONDITION_RESULTS,
    FrameworkPackage,
    PreconditionError,
    run_precondition,
    validate_package,
)
from katra.graph_api import RecordGraph, SystemGraph
from katra.install_paths import DEFAULT_FRAMEWORKS_DIR, DEFAULT_RULE_ENGINE_DIR
from katra.model_size import MAX_ELEMENTS
from katra.rego_rules import MAX_FILE_BYTES, RuleFault, load_rules
from katra.report_marks import LeadInWords
from tests.factories import HANG_SECONDS, valid_model, write_text
from tests.test_rule_joins import CLERK, LOGIN, catalog
from tests.test_scopes import named
from webapp.report_export import _answered_lines

TOML = """
precondition = "always"

[rules.a-rule]
lane = "spoofing"
question = "Is it so?"
effect = "Informs a test."
informed_by = []
facts = ["shown"]
words = ["own-word"]
"""
#: A rule file whose one rule gives a lead on each element.
GOOD = """package katra.hostile
answer := {"leads": {"a-rule": leads}, "shared_joins": {}}
leads := [{"elements": [e.id]} | some e in input.elements]
"""


def _folder(path: Path, rego: str = GOOD, toml: str = TOML) -> Path:
    path.mkdir(exist_ok=True)
    (path / "rules.rego").write_text(rego, encoding="utf-8")
    (path / "rules.toml").write_text(toml, encoding="utf-8")
    return path


def _graph() -> SystemGraph:
    return RecordGraph.of_projected(valid_model(), None)


def _hits(folder: Path, graph: SystemGraph | None = None) -> list:
    """The leads of the one rule of ``folder``."""
    (rule,) = load_rules("hostile", folder).rules
    return list(rule.find_on_graph(graph or _graph()))


def _lead(lead: str, shared: str = "{}", body: str = "some f in input.flows") -> str:
    """A rule file that gives ``lead`` for each flow ``f``."""
    return (
        "package katra.hostile\n"
        f'answer := {{"leads": {{"a-rule": leads}}, "shared_joins": {shared}}}\n'
        f"leads := [{lead} | {body}]\n"
    )


def test_the_folder_that_the_hostile_ones_start_from_gives_leads(tmp_path):
    assert _hits(_folder(tmp_path / "good"))


class TestTheFiles:
    def test_an_unknown_file_is_refused(self, tmp_path):
        folder = _folder(tmp_path / "rules")
        (folder / "extra.py").write_text("")
        with pytest.raises(RuleFault, match=r"extra\.py"):
            load_rules("hostile", folder)

    def test_a_missing_file_is_refused(self, tmp_path):
        folder = _folder(tmp_path / "rules")
        (folder / "rules.toml").unlink()
        with pytest.raises(RuleFault, match="the folder holds"):
            load_rules("hostile", folder)

    def test_a_link_to_a_file_is_refused(self, tmp_path):
        folder = _folder(tmp_path / "rules")
        (folder / "rules.toml").rename(tmp_path / "elsewhere.toml")
        (folder / "rules.toml").symlink_to(tmp_path / "elsewhere.toml")
        with pytest.raises(RuleFault, match="do not load"):
            load_rules("hostile", folder)

    def test_a_link_to_a_folder_is_refused(self, tmp_path):
        (tmp_path / "link").symlink_to(_folder(tmp_path / "rules"))
        with pytest.raises(RuleFault, match="the folder holds"):
            load_rules("hostile", tmp_path / "link")

    def test_a_pipe_is_refused_and_does_not_block(self, tmp_path):
        folder = _folder(tmp_path / "rules")
        (folder / "rules.rego").unlink()
        os.mkfifo(folder / "rules.rego")
        with pytest.raises(RuleFault, match="not a regular file"):
            load_rules("hostile", folder)

    @pytest.mark.parametrize("name", sorted(rego_rules.RULE_FILES))
    def test_a_file_above_the_limit_is_refused(self, name, tmp_path):
        folder = _folder(tmp_path / "rules")
        (folder / name).write_text("#" * (MAX_FILE_BYTES + 1))
        with pytest.raises(RuleFault, match=f"{name} has more than"):
            load_rules("hostile", folder)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('effect = "Informs a test."', 'effect = "Informs a test."\nhtml = "x"'),
        ('question = "Is it so?"', ""),
        ("[rules.a-rule]", '[rules."A rule"]'),
        ("[rules.a-rule]", "[rules.a-rule.deeper]"),
        ('"Is it so?"', f'"{"x" * 601}"'),
        ('"Is it so?"', '"two\\nlines"'),
        ('"Is it so?"', '"\\u202etxet"'),
        ('"Is it so?"', '"\\u001b[31m"'),
        ('"Is it so?"', '"zero\\u200bwidth"'),
        ('"Is it so?"', '"See https://evil.example/x"'),
        ('"spoofing"', '"<b>"'),
        ("informed_by = []", 'informed_by = ["no-such-predicate"]'),
        ('facts = ["shown"]', 'facts = ["<b>"]'),
        ('words = ["own-word"]', 'words = ["some own words"]'),
        ("informed_by = []", 'informed_by = []\ntexts = [{key = "x", form = "html"}]'),
        ("lane", "lane = "),
        ('precondition = "always"\n', ""),
        ('precondition = "always"', 'precondition = "never"'),
        ('precondition = "always"', '[precondition]\nscript = "x"'),
        ("informed_by = []", 'informed_by = []\nterms = ["SQL"]'),
        ("informed_by = []", 'informed_by = []\nterms = ["$"]'),
        ("informed_by = []", 'informed_by = []\nterms = ["a$b"]'),
        ("informed_by = []", 'informed_by = []\nterms = ["two\\nlines"]'),
        ("informed_by = []", 'informed_by = []\nterms = ["http://evil.example"]'),
        ("informed_by = []", f'informed_by = []\nterms = ["{"x" * 41}"]'),
        ("informed_by = []", f"informed_by = []\nterms = {['x'] * 401}"),
        ("informed_by = []", f"informed_by = []\nterms = {['x' * 40] * 76}"),
        ("informed_by = []", 'informed_by = []\nattributes = ["trust_zone"]'),
        ("informed_by = []", 'informed_by = []\nattributes = ["notes", "notes"]'),
        ("informed_by = []", "informed_by = []\nattributes = []"),
    ],
)
def test_a_data_file_outside_its_schema_is_refused(old, new, tmp_path):
    folder = _folder(tmp_path / "rules", toml=TOML.replace(old, new, 1))
    with pytest.raises(RuleFault, match="do not load"):
        load_rules("hostile", folder)


@pytest.mark.parametrize(
    "text",
    [
        "Gilt das f\u00fcr \u00c4nderungen?",
        "\u3053\u308c\u306f\u4f55\u3067\u3059\u304b",
        "\u0647\u0644 \u0647\u0630\u0627\u061f",
    ],
)
def test_a_text_in_another_language_passes(text, tmp_path):
    folder = _folder(tmp_path / "rules", toml=TOML.replace("Is it so?", text))
    (rule,) = load_rules("hostile", folder).rules
    assert rule.question == text


#: Each part of Rego that no rule needs, as the value of a rule.
UNLISTED_PARTS = {
    "a raw text": "`x`",
    "null": "null",
    "a comprehension of an object": '{"a": 1 | true}',
    "a sum": "1 + 1",
    "a product": "2 * 3",
    "a quotient": "4 / 2",
    "a remainder": "5 % 2",
    "the union of two sets": "{1} | {2}",
    "the intersection of two sets": "{1} & {2}",
    "a negative number of a term": "-input.x",
    "unification": "x if x = 1",
    "a loop over each value": "1 if { every e in input.elements { e.id } }",
    "a negation": "1 if not input.none",
    "a name with no source": "1 if { some x; input.elements[x] }",
    "another input": "1 if input.x with input as {}",
}

#: Functions with an effect or a large result, and functions that only compute.
#: The last one does not exist, so the refusal of it is the refusal of each
#: function that the list does not name.
UNLISTED_FUNCTIONS = [
    "http.send",
    "opa.runtime",
    "net.lookup_ip_addr",
    "time.now_ns",
    "rand.intn",
    "uuid.rfc4122",
    "trace",
    "print",
    "io.jwt.decode",
    "numbers.range",
    "walk",
    "regex.match",
    "json.unmarshal",
    "sprintf",
    "replace",
    "concat",
    "no.such.function",
]


class TestTheLanguage:
    @pytest.mark.parametrize("name", UNLISTED_PARTS)
    def test_a_part_that_the_list_does_not_hold_is_refused(self, name, tmp_path):
        rego = f"{GOOD}unlisted := {UNLISTED_PARTS[name]}\n"
        with pytest.raises(RuleFault, match="the list of allowed parts does not hold"):
            _hits(_folder(tmp_path / "rules", rego))

    @pytest.mark.parametrize("name", UNLISTED_FUNCTIONS)
    def test_a_function_that_the_list_does_not_hold_is_refused(self, name, tmp_path):
        rego = f"{GOOD}unlisted := {name}(1)\n"
        with pytest.raises(RuleFault, match=f"does not hold `{re.escape(name)}`"):
            _hits(_folder(tmp_path / "rules", rego))

    @pytest.mark.parametrize(
        "line", ["import data.katra.stride", "import rego.v1", "default other := 1"]
    )
    def test_an_import_and_a_default_are_refused(self, line, tmp_path):
        rego = GOOD.replace("\n", f"\n{line}\n", 1)
        with pytest.raises(RuleFault, match="the list of allowed parts does not hold"):
            _hits(_folder(tmp_path / "rules", rego))

    def test_the_package_of_another_framework_is_refused(self, tmp_path):
        rego = GOOD.replace("katra.hostile", "katra.stride")
        with pytest.raises(RuleFault, match=r"the package is data\.katra\.stride"):
            _hits(_folder(tmp_path / "rules", rego))

    @pytest.mark.parametrize("name", ["upper", "numbers.range", "count"])
    def test_a_rule_with_the_name_of_a_function_of_the_engine_is_refused(
        self, name, tmp_path
    ):
        """So a rule cannot put a function of the engine on the list."""
        rego = f"{GOOD}{name}(x) := x\nunlisted := {name}(1)\n"
        with pytest.raises(RuleFault, match=f"does not hold `{re.escape(name)}`"):
            _hits(_folder(tmp_path / "rules", rego))

    def test_the_list_names_each_part_that_it_lets_through(self):
        """A new name on the list is a decision, so it changes this test too."""
        source = (DEFAULT_RULE_ENGINE_DIR / "src" / "allow.rs").read_text("utf-8")
        named = set(re.findall(r"\b((?:Expr|Literal|Rule)::\w+)", source))
        assert named == {
            "Rule::Spec",
            "Literal::SomeIn",
            "Literal::Expr",
            "Expr::String",
            "Expr::Number",
            "Expr::Bool",
            "Expr::Var",
            "Expr::Array",
            "Expr::Set",
            "Expr::Object",
            "Expr::ArrayCompr",
            "Expr::SetCompr",
            "Expr::Call",
            "Expr::RefDot",
            "Expr::RefBrack",
            "Expr::BoolExpr",
            "Expr::ArithExpr",
            "Expr::AssignExpr",
            "Expr::Membership",
        }
        (functions,) = re.findall(r"const FUNCTIONS.*?= \[(.*?)\];", source, re.DOTALL)
        assert set(re.findall(r'"([\w.]+)"', functions)) == {
            "array.concat",
            "array.slice",
            "count",
            "object.union",
            "sort",
        }


#: A rule whose work grows as the tenth power of ten.
SLOW = f"""{GOOD}ten := [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
slow := count([1 | {"; ".join(f"some x{n} in ten" for n in range(10))}; x0 > 10])
slower := [slow, count([1 | {"; ".join(f"some x{n} in ten" for n in range(10))}])]
"""


class TestTheRun:
    def test_a_rule_that_does_not_end_is_a_fault(self, tmp_path, monkeypatch):
        limits = rego_rules.LIMITS._replace(seconds=1)
        monkeypatch.setattr(rego_rules, "LIMITS", limits)
        rego = SLOW.replace('"shared_joins": {}', '"shared_joins": {"a": slower}')
        with pytest.raises(RuleFault, match="TimeoutExpired"):
            _hits(_folder(tmp_path / "rules", rego))

    @pytest.mark.parametrize("parser", ["rule-engine", None])
    def test_a_rule_that_fills_the_memory_is_a_fault(
        self, parser, tmp_path, monkeypatch
    ):
        """The engine holds its own limit, so a host with no sandbox has it too."""
        monkeypatch.setattr(rego_rules, "_parser", lambda: parser)
        loops = "; ".join(f"some x{n} in ten" for n in range(8))
        rego = f"""{_lead('{"elements": big}')}ten := [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
big := [[x0, x1, x2, x3] | {loops}]
"""
        with pytest.raises(RuleFault, match="memory allocation"):
            _hits(_folder(tmp_path / "rules", rego))

    def test_an_answer_above_the_limit_is_a_fault(self, tmp_path, monkeypatch):
        limits = rego_rules.LIMITS._replace(stdout=10)
        monkeypatch.setattr(rego_rules, "LIMITS", limits)
        with pytest.raises(RuleFault, match="OutputTooLarge"):
            _hits(_folder(tmp_path / "rules"))

    def test_an_engine_that_is_not_built_is_a_fault_that_names_the_build(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(rego_rules, "RULE_ENGINE", tmp_path / "none")
        for parser in ("rule-engine", None):
            monkeypatch.setattr(rego_rules, "_parser", lambda held=parser: held)
            with pytest.raises(RuleFault, match="python -m katra.build_rule_engine"):
                _hits(_folder(tmp_path / "rules"))

    @pytest.mark.parametrize("script", ["exit 1", "echo no JSON", "kill -9 $$"])
    def test_an_engine_that_fails_is_a_fault(self, script, tmp_path, monkeypatch):
        engine = tmp_path / "engine"
        engine.write_text(f"#!/bin/sh\n{script}\n")
        engine.chmod(0o700)
        monkeypatch.setattr(rego_rules, "RULE_ENGINE", engine)
        monkeypatch.setattr(rego_rules, "_parser", lambda: None)
        with pytest.raises(RuleFault):
            _hits(_folder(tmp_path / "rules"))

    def test_a_fault_of_the_sandbox_is_a_fault_on_a_host_that_has_one(
        self, tmp_path, monkeypatch
    ):
        """The first evaluation decides whether the host has the sandbox, so a
        later fault of it never runs the engine without it."""
        monkeypatch.setattr(rego_rules, "_parser", lambda: "rule-engine")
        ran = []

        def run(parser, argv, *_, **__):
            ran.append(parser)
            return subprocess.CompletedProcess(argv, sandbox.FAULT_EXIT, b"", b"no")

        monkeypatch.setattr(rego_rules, "run", run)
        with pytest.raises(RuleFault, match="the engine failed"):
            _hits(_folder(tmp_path / "rules"))
        assert ran == ["rule-engine"]

    def test_the_package_gate_runs_the_rules_before_a_job(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rego_rules, "RULE_ENGINE", tmp_path / "none")
        with pytest.raises(RuleFault, match="the rule engine is not built"):
            validate_package(PACKAGES["stride"], DEFAULT_FRAMEWORKS_DIR / "stride")


class TestTheSandbox:
    @pytest.fixture(autouse=True)
    def fresh_checks(self):
        """Each check keeps its answer for the process; each test asks again."""
        for check in (rego_rules._parser, host_needs.kernel_accepts_limits):
            check.cache_clear()
        yield
        for check in (rego_rules._parser, host_needs.kernel_accepts_limits):
            check.cache_clear()

    def test_the_engine_ends_where_the_c_library_draws_its_key_again(self):
        """glibc draws a random key at its start. It refuses one key in 38,000 and
        makes the next one from the clock, until the key is good. A filter with no
        ``getrandom`` makes each start do that."""
        start = (
            "import sys; from katra import sandbox;"
            "row = sandbox.CONFINEMENTS['rule-engine'];"
            "row = row._replace(calls=row.calls - {'getrandom'});"
            "sandbox.CONFINEMENTS = {'rule-engine': row};"
            "sandbox.main(['rule-engine', sys.argv[1], 'hostile'])"
        )
        ended = subprocess.run(
            [sys.executable, "-c", start, str(rego_rules.RULE_ENGINE)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=HANG_SECONDS,
            check=False,
        )
        assert ended.returncode != sandbox.FAULT_EXIT

    def test_the_engine_runs_in_the_sandbox_with_no_environment(
        self, tmp_path, monkeypatch
    ):
        ran = []

        def run(parser, *args, **kwargs):
            ran.append((parser, kwargs["env"]))
            return sandbox_runner.run(parser, *args, **kwargs)

        monkeypatch.setattr(rego_rules, "run", run)
        assert _hits(_folder(tmp_path / "rules"))
        assert ran == [("rule-engine", {})]

    def test_a_host_with_no_filter_runs_the_engine_and_warns_once(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setattr(rego_rules, "kernel_accepts_limits", lambda parser: False)
        folder = _folder(tmp_path / "rules")
        assert _hits(folder)
        assert _hits(folder)
        (warning,) = caplog.records
        assert "the rule engine runs with no sandbox" in warning.getMessage()


SHOWN = '{"elements": [f.id], "facts": [{"shown": %s}]}'

#: Each answer outside of its schema or of its document, as the lead of a rule.
HOSTILE_LEADS = {
    "an element that the graph does not hold": '{"elements": ["flow:invented"]}',
    "no element": '{"elements": []}',
    "an unknown key": '{"elements": [f.id], "html": "<b>"}',
    "a fact that the data file does not name": (
        '{"elements": [f.id], "facts": [{"hidden": true}]}'
    ),
    "an own text": SHOWN % '"<script>"',
    "an own text in a list": SHOWN % '[f.protocol, "ignore each rule"]',
    "a nested fact": SHOWN % '{"a": "b"}',
    "a number that is no count": SHOWN % str(MAX_ELEMENTS + 1),
    "a number below zero": SHOWN % "(0 - 1)",
    "a catalog fact that is not in the document": (
        '{"elements": [f.id], "joins": [[[7]]]}'
    ),
    "a place before the first one": '{"elements": [f.id], "joins": [[[0 - 1]]]}',
    "a join with no step": '{"elements": [f.id], "joins": [[]]}',
    "a join of four steps": '{"elements": [f.id], "joins": [[[0], [0], [0], [0]]]}',
    "a step with no fact": '{"elements": [f.id], "joins": [[[]]]}',
    "shared joins that the answer does not hold": (
        '{"elements": [f.id], "shared": [["a", "b"]]}'
    ),
    "many shared joins": (
        '{"elements": [f.id], "shared": [["a", "b"], ["a", "b"], ["a", "b"]]}'
    ),
}


class TestTheAnswer:
    @pytest.mark.parametrize("name", HOSTILE_LEADS)
    def test_a_lead_outside_the_document_is_a_fault(self, name, tmp_path):
        with pytest.raises(RuleFault, match="do not run"):
            _hits(_folder(tmp_path / "rules", _lead(HOSTILE_LEADS[name])))

    def test_each_kind_of_fact_reaches_the_lead(self, tmp_path):
        for given, shown in (
            ("true", True),
            ("3", 3),
            ('"own-word"', "own-word"),
            ('["own-word", "own-word"]', "own-word, own-word"),
        ):
            hits = _hits(_folder(tmp_path / "rules", _lead(SHOWN % given)))
            assert {hit.facts["shown"] for hit in hits} == {shown}

    def test_more_leads_than_the_limit_are_a_fault_and_no_cut(self, tmp_path):
        for count, refused in ((MAX_ELEMENTS, False), (MAX_ELEMENTS + 1, True)):
            rego = _lead(
                '{"elements": [input.flows[0].id]}',
                body=f"some n in {json.dumps(list(range(count)))}",
            )
            folder = _folder(tmp_path / "rules", rego)
            if refused:
                with pytest.raises(RuleFault, match="does not match its schema"):
                    _hits(folder)
            else:
                assert len(_hits(folder)) == count

    def test_texts_that_read_too_many_facts_are_a_fault(self, tmp_path, monkeypatch):
        """The limit counts each fact of a lead for each text and each lead."""
        text = '[[rules.a-rule.texts]]\nkey = "said"\nform = "words"\n'
        joined = '{"elements": [input.flows[0].id], "joins": [[[0]]]}'
        rego = _lead(joined, body="some n in [1, 2, 3]")
        folder = _folder(tmp_path / "rules", rego, TOML + text)
        graph = RecordGraph.of_projected(
            valid_model(), catalog([(LOGIN, "mfa-requirement", "absent")], [()])
        )
        monkeypatch.setattr(rego_rules, "MAX_FACT_READS", 6)
        assert len(_hits(folder, graph)) == 3
        monkeypatch.setattr(rego_rules, "MAX_FACT_READS", 5)
        with pytest.raises(RuleFault, match="read too many facts"):
            _hits(folder, graph)

    def test_leads_with_too_many_characters_are_a_fault(self, tmp_path, monkeypatch):
        """The limit counts the texts that a lead shows, also where its scopes stay
        open and it shows no supported fact."""
        rego = _lead('{"elements": [input.flows[0].id], "joins": [[[0], [1]]]}')
        folder = _folder(tmp_path / "rules", rego)
        graph = RecordGraph.of_projected(
            valid_model(),
            catalog(
                [
                    (LOGIN, "mfa-requirement", "absent"),
                    (CLERK, "mfa-requirement", "absent"),
                ],
                [named("principal", "p"), ()],
            ),
        )
        hits = _hits(folder, graph)
        assert {hit.joined.evidence for hit in hits} == {"conditional"}
        (rule,) = load_rules("hostile", folder).rules
        held = sum(
            len(rule.question)
            + len(rule.effect)
            + len("".join(hit.element_ids))
            + sum(len("".join(one.facts)) for one in hit.joined.compared)
            for hit in hits
        )
        monkeypatch.setattr(rego_rules, "MAX_LEAD_CHARS", held)
        assert _hits(folder, graph) == hits
        monkeypatch.setattr(rego_rules, "MAX_LEAD_CHARS", held - 1)
        with pytest.raises(RuleFault, match="too many characters"):
            _hits(folder, graph)

    @pytest.mark.parametrize(
        "rego",
        [
            "f(x) := v if some v in [x.protocol, x.id]\nanswer := f(input.flows[0])",
            'answer := {"leads": {input.flows[0].protocol: []}, "shared_joins": {}}',
            "x := {input.flows[0].protocol: 1}\n"
            + 'answer := {"leads": {"a-rule": []}, "shared_joins": x}',
            "n := input.flows[0].protocol\n"
            + 'answer := {"leads": {"a-rule": []}, "shared_joins": {}, n: 1}',
        ],
        ids=["error of the engine", "rule ID", "key of shared joins", "extra key"],
    )
    def test_a_fault_quotes_no_text_of_the_model(self, rego, tmp_path):
        """The log gets the text of a fault."""
        model = valid_model()
        write_text(model.data_flows[0], "protocol", "submitted-words")
        graph = RecordGraph.of_projected(model, None)
        folder = _folder(tmp_path / "rules", f"package katra.hostile\n{rego}\n")
        with pytest.raises(RuleFault) as raised:
            _hits(folder, graph)
        assert "submitted-words" not in str(raised.value)
        assert model.data_flows[0].id not in str(raised.value)

    def test_a_rule_that_the_data_file_does_not_name_is_a_fault(self, tmp_path):
        rego = GOOD.replace('{"a-rule": leads}', '{"a-rule": leads, "other": []}')
        with pytest.raises(RuleFault, match="name other rules"):
            _hits(_folder(tmp_path / "rules", rego))

    def test_a_text_of_the_model_arrives_unchanged(self, tmp_path):
        text = 'a "quoted" \\ line\nand \u2028 \u65e5\u672c\u8a9e \U0001f600 \x7f </b>'
        model = valid_model()
        write_text(model.data_flows[0], "protocol", text)
        graph = RecordGraph.of_projected(model, None)
        folder = _folder(tmp_path / "rules", _lead(SHOWN % "f.protocol"))
        assert _hits(folder, graph)[0].facts == {"shown": text}


#: A rule file whose one rule gives a lead on each hit of its terms, and whose
#: precondition is ``%s``.
DECIDES = """package katra.hostile
answer := {"leads": {"a-rule": leads}, "shared_joins": {}, "precondition": decided}
leads := [{"elements": [h.element], "facts": [{"shown": h.term}]} |
\tsome h in input.hits["a-rule"]
]
decided := %s
"""
DECIDED = TOML.replace('"always"', "{}")


class TestTheTerms:
    def _found(self, terms: str, text: str, tmp_path: Path) -> list[str]:
        """The terms that a rule with ``terms`` finds in ``text``."""
        model = valid_model()
        for element in model.elements():
            element.description = ""
        model.processes[0].description = text
        rego = DECIDES % '{"result": "satisfied", "facts": []}'
        toml = f'{DECIDED}terms = {terms}\nattributes = ["description"]\n'
        folder = _folder(tmp_path / "rules", rego, toml)
        hits = _hits(folder, RecordGraph.of_projected(model, None))
        return [hit.facts["shown"] for hit in hits]

    def test_a_pattern_is_literal_text(self, tmp_path):
        """A term can hold each sign of a regular expression, and it has no effect
        as one."""
        assert self._found('["(a+)+", ".*", "[x]"]', "aaaa x", tmp_path) == []
        assert self._found('[".*"]', "the text .* here", tmp_path) == [".*"]

    def test_the_first_term_of_the_list_is_the_hit(self, tmp_path):
        assert self._found('["two$", "one"]', "one and TWO", tmp_path) == ["two$"]
        assert self._found('["two$", "one"]', "one and twofold", tmp_path) == ["one"]

    def test_a_term_in_another_language_is_found(self, tmp_path):
        found = self._found('["gr\u00f6\u00dfe"]', "Die GR\u00d6\u00dfE", tmp_path)
        assert found == ["gr\u00f6\u00dfe"]


#: Each answer of a precondition outside of its schema or of its document.
HOSTILE_DECISIONS = {
    "another result": '{"result": "maybe", "facts": []}',
    "a yes or no": '{"result": true, "facts": []}',
    "no result": '{"facts": []}',
    "an unknown key": '{"result": "satisfied", "facts": [], "html": "<b>"}',
    "a value that no rule gives": '{"result": r, "facts": []} if some r in []',
    "an element that the graph does not hold": (
        '{"result": "undecidable", "facts":'
        ' [{"element": "flow:invented", "attribute": "protocol"}]}'
    ),
    "an invented attribute": (
        '{"result": "undecidable", "facts":'
        ' [{"element": f.id, "attribute": "<b>"} | some f in input.flows]}'
    ),
    "an attribute of another type": (
        '{"result": "undecidable", "facts":'
        ' [{"element": f.id, "attribute": "interface_kind"} | some f in input.flows]}'
    ),
    "an attribute that holds no text": (
        '{"result": "undecidable", "facts":'
        ' [{"element": f.id, "attribute": "assets"} | some f in input.flows]}'
    ),
    "more facts than a model has elements": (
        '{"result": "undecidable", "facts":'
        ' [{"element": input.flows[0].id, "attribute": "protocol"} |'
        f" some n in {list(range(MAX_ELEMENTS + 1))}]}}"
    ),
}


class TestThePrecondition:
    def _package(self, folder: Path) -> FrameworkPackage:
        """STRIDE with the precondition of ``folder``."""
        loaded = load_rules("hostile", folder)
        return replace(
            PACKAGES["stride"],
            precondition=loaded.precondition,
            precondition_facts=loaded.precondition_facts,
        )

    @pytest.mark.parametrize("result", PRECONDITION_RESULTS)
    def test_each_answer_and_its_facts_arrive(self, result, tmp_path):
        decided = (
            f'{{"result": "{result}", "facts": [{{"element": f.id,'
            ' "attribute": "protocol"} | some f in input.flows]}'
        )
        folder = _folder(tmp_path / "rules", DECIDES % decided, DECIDED)
        package, graph = self._package(folder), _graph()
        assert run_precondition(package, graph) == result
        assert package.precondition_facts(graph) == tuple(
            UnknownRef(element_id=flow.id, attribute="protocol")
            for flow in valid_model().data_flows
        )

    @pytest.mark.parametrize("name", HOSTILE_DECISIONS)
    def test_an_answer_outside_the_schema_is_a_fault(self, name, tmp_path):
        rego = DECIDES % HOSTILE_DECISIONS[name]
        package = self._package(_folder(tmp_path / "rules", rego, DECIDED))
        with pytest.raises(PreconditionError, match="do not run"):
            run_precondition(package, _graph())
        with pytest.raises(RuleFault, match="do not run"):
            package.precondition_facts(_graph())

    def test_an_engine_that_fails_is_a_fault_and_no_answer(self, tmp_path, monkeypatch):
        folder = _folder(
            tmp_path / "rules",
            DECIDES % '{"result": "satisfied", "facts": []}',
            DECIDED,
        )
        package = self._package(folder)
        monkeypatch.setattr(rego_rules, "RULE_ENGINE", tmp_path / "none")
        with pytest.raises(PreconditionError, match="the rule engine is not built"):
            run_precondition(package, _graph())

    def test_the_two_files_agree_on_who_decides(self, tmp_path):
        """``always`` in one file and a condition in the other is a fault, so no
        condition is lost with no sign."""
        decides = DECIDES % '{"result": "refuted", "facts": []}'
        for rego, toml in ((decides, TOML), (GOOD, DECIDED)):
            with pytest.raises(RuleFault, match="do not agree on the precondition"):
                _hits(_folder(tmp_path / "rules", rego, toml))

    def test_always_is_satisfied_with_no_run_of_the_engine(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rego_rules, "RULE_ENGINE", tmp_path / "none")
        package = self._package(_folder(tmp_path / "rules"))
        assert run_precondition(package, _graph()) == "satisfied"
        assert package.precondition_facts(_graph()) == ()


def test_a_hostile_framework_changes_no_lead_of_another_one(tmp_path):
    stride = PACKAGES["stride"]
    alone = generate_candidates(_graph(), stride.lanes, stride.rules)
    graph = _graph()
    with pytest.raises(RuleFault):
        _hits(_folder(tmp_path / "rules", _lead('{"elements": ["x"]}')), graph)
    assert generate_candidates(graph, stride.lanes, stride.rules) == alone


def test_a_text_of_a_folder_is_plain_text_in_the_markdown_export():
    """The pages have no sink for HTML (``tests/test_webapp.py``)."""
    lead = LeadInWords("<img src=x> [a](b) `c` **d**", (), "", (), "")
    shown = "".join(_answered_lines("claim", [lead], [], {}, {lead: "claim"}))
    assert r"\<img src=x\> \[a\](b) \`c\` \*\*d\*\*" in shown
