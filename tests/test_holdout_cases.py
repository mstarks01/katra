"""A holdout case is scored and reported apart, and no diagnosis reads it (#744).

Two halves. The rule has one reader, :func:`~evals.harness.reference.diagnosable`,
and these tests hold what calls it. The lint below finds every site that loads
the corpus or one case by reading the modules, so a diagnosis command added
tomorrow either filters through
:func:`~evals.harness.reference.development_cases` or
:func:`~evals.harness.reference.refuse_holdout`, or says here why it reads a
holdout case.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import importlib
import json
import shutil
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from evals.harness import (
    applicability,
    audit,
    comparison,
    early_policies,
    scorer,
)
from evals.harness.bundle import UnreadableReport
from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import (
    CorpusError,
    development_cases,
    diagnosable,
    load_case,
    load_corpus,
    refuse_holdout,
)
from tests.source_tree import PYTHON, parse, source_files

pytestmark = pytest.mark.lint


#: The functions and modules that read holdout cases, and why. Every other
#: caller of ``load_corpus`` outside the tests filters through
#: ``development_cases``, and every other caller of ``load_case`` calls
#: ``refuse_holdout`` or ``diagnosable`` in the same function, on the same
#: case before it, or around it.
HOLDOUT_READERS = {
    "evals/adversarial/verify.py:paired_issues": (
        "it refuses a paired case whose golden case is a holdout"
    ),
    "evals/adversarial/verify.py:fencing_issues": (
        "it renders the golden source with the injection to check the fence,"
        " and paired_issues refuses a holdout golden case"
    ),
    "evals/harness/run.py:command_run": "a sweep scores every case",
    "evals/harness/run.py:command_score": "scoring reports holdout figures apart",
    "evals/harness/run.py:command_replay": (
        "a rule-change replay re-scores the archive, and the holdout is scored"
    ),
    "evals/harness/run.py:command_calibrate": (
        "calibration pairs measure the identity rule, not a case's losses"
    ),
    "evals/harness/promotion.py": "a promotion gate is what the holdout serves",
    "evals/harness/reference.py:load_corpus": (
        "it is the corpus loader; each caller filters it or has its own row"
    ),
    "evals/critic_review/loading.py:corpus_sources": (
        "it reads the sources of the case that a critic-review fixture names"
    ),
    "evals/harness/critic_replay.py:_from_failure": (
        "its two commands, critic-replay and recritic-replay, call"
        " refuse_holdout on the case first"
    ),
    "evals/harness/judge_replay.py:moved_sources": (
        "it compares the source digest of each case that a sweep scored; it"
        " reads no loss of a case"
    ),
    **dict.fromkeys(
        ("evals/harness/near_misses.py:record", "evals/harness/near_misses.py:_append"),
        "it writes a person's ruling to the case that a returned ballot row"
        " names; command_near_misses issues a ballot of development cases only",
    ),
    "evals/harness/preflight.py:targets_of": (
        "the pre-flight of a corpus addition reads the recorded findings of"
        " each case, as a sitting holds any case"
    ),
    **dict.fromkeys(
        (
            "evals/experiments/QA-2026-10-09-03/summarize.py",
            "evals/experiments/QA-2026-10-22-01/e8_count.py",
            "evals/experiments/QA-2026-10-22-01/e8_read.py",
            "evals/experiments/QA-2026-11-02-03/trace_lane_input.py",
            "evals/experiments/QA-2026-11-02-05/position_ballot.py",
            "evals/experiments/QA-2026-11-02-05/position_rescore.py",
            "evals/experiments/QA-2026-11-02-05/read_ballot.py",
            "evals/experiments/QA-2026-11-03-01/score_stage.py",
            "evals/experiments/QA-2026-11-05-01/request_digest.py",
            "evals/experiments/QA-2026-11-06-02/stated_authentication.py",
            "evals/experiments/QA-2026-11-06-02/zones.py",
            "evals/experiments/QA-2026-11-25-01/build.py",
            "evals/experiments/QA-2026-11-25-01/census.py",
            "evals/experiments/QA-2026-11-25-01/e2/e2_summary.py",
        ),
        "the script of a finished experiment, kept as the record of its ledger"
        " row; no command runs it",
    ),
    "evals/harness/sitting.py": "a person holds a sitting on a holdout case too",
    "evals/harness/envelope.py": "the offline sitting reads every case",
    "evals/review_submission.py": "a sitting on a holdout case is checked too",
    "evals/harness/audit.py:holdout_cases": (
        "it reads which cases the corpus flags, to count the reads of each"
    ),
    "webapp/offline_sitting.py:payload": (
        "the offline sitting page carries every case, as the envelope it is"
        " built from does"
    ),
    "webapp/review.py:build_review_session": (
        "a person votes on the findings of a sweep, and a sweep scores every case"
    ),
}


#: The calls that read a case of the golden corpus: the corpus, or one case.
_READERS = {"load_corpus": load_corpus, "load_case": load_case}
#: A call of one of these guards a later read of the case it takes.
_GUARDS = {"refuse_holdout", "diagnosable"}
#: The namespace of an experiment script that does not import: each call
#: named as a reader counts as a read of a case.
UNRESOLVED = object()


def _loaders() -> set[str]:
    """Every call that reads a case of the golden corpus unfiltered, by site."""
    found = set()
    for path in source_files(*PYTHON):
        tree = parse(path)
        relative = path.relative_to(REPO_ROOT).as_posix()
        module_of = functools.cache(functools.partial(_module, relative))
        found |= _sites(relative, tree, module_of)
    return found


def _sites(
    relative: str, tree: ast.Module, module_of: Callable[[], object]
) -> set[str]:
    """The functions and classes of one module that read a case unfiltered,
    and the module's own path where its top level reads one.

    A ``load_corpus`` call is filtered inside ``development_cases``. A
    ``load_case`` call is filtered by a call of ``refuse_holdout`` or
    ``diagnosable`` in the same function, not in a function or a lambda inside
    it, that comes before it and takes the same case, or that holds the
    ``load_case`` call as its argument. A ``load_case`` call with no
    positional case is guarded only by a guard that holds it as its argument,
    and a guard in a lambda never counts, even around the read. An
    experiment script's top level and class bodies are read by the names of
    their calls alone, because an import of such a script runs them.
    """
    scopes: list[tuple[str, ast.AST]] = [(relative, tree)]
    scopes += [
        (f"{relative}:{node.name}", node)
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    ]
    found = set()
    for site, scope in scopes:
        calls = _own_calls(scope)
        wrapped = {
            id(argument)
            for call in calls
            if _name(call) == "development_cases"
            for argument in call.args
        }
        guards = [
            call
            for call in _own_calls(scope, into_lambdas=False)
            if _name(call) in _GUARDS
        ]
        for call in calls:
            if _name(call) not in _READERS or id(call) in wrapped:
                continue
            if _name(call) == "load_case" and any(
                _guards(guard, call) for guard in guards
            ):
                continue
            by_name = relative.startswith("evals/experiments/") and not isinstance(
                scope, ast.FunctionDef | ast.AsyncFunctionDef
            )
            module = UNRESOLVED if by_name else module_of()
            if module is UNRESOLVED or _resolves_to_the_loader(
                module, call.func, _READERS[_name(call)]
            ):
                found.add(site)
    return found


def _own_calls(scope: ast.AST, *, into_lambdas: bool = True) -> list[ast.Call]:
    """The calls of ``scope`` itself: none inside a function or a class
    within it, which is a scope of its own, and with ``into_lambdas`` false
    none inside a lambda, which may never run."""
    stops: tuple[type[ast.AST], ...] = (
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
    )
    if not into_lambdas:
        stops += (ast.Lambda,)
    calls = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, stops):
            continue
        if isinstance(node, ast.Call):
            calls.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return calls


def _guards(guard: ast.Call, read: ast.Call) -> bool:
    """Whether ``guard`` holds ``read`` as its argument, or comes before it
    and takes its case: the last operand of its path, such as ``case_id`` of
    ``CORPUS / case_id``."""
    if any(argument is read for argument in guard.args):
        return True
    if not guard.args or not read.args:
        return False
    path = read.args[0]
    case = path.right if isinstance(path, ast.BinOp) else path
    before = (guard.lineno, guard.col_offset) < (read.lineno, read.col_offset)
    return before and ast.unparse(guard.args[0]) == ast.unparse(case)


def _module(relative: str) -> object:
    """The module at ``relative``, or :data:`UNRESOLVED` for an experiment
    script that imports a module beside it: such a script runs from its own
    folder, so it does not import from the repository root. Any other module
    that does not import fails the lint."""
    try:
        return importlib.import_module(relative.removesuffix(".py").replace("/", "."))
    except ImportError:
        if not relative.startswith("evals/experiments/"):
            raise
        return UNRESOLVED


def _resolves_to_the_loader(module: object, func: ast.expr, loader: object) -> bool:
    """Whether the called name is ``loader`` of the golden corpus, through any
    alias.

    Resolved on the imported module, not read off the import line, because the
    sitting modules call a re-export.
    """
    target = module
    for part in ast.unparse(func).split("."):
        target = getattr(target, part, None)
    return target is loader


def _name(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _declared(site: str) -> bool:
    module = site.split(":")[0]
    return site in HOLDOUT_READERS or module in HOLDOUT_READERS


def test_every_corpus_loader_filters_the_holdout_or_says_why_not():
    unfiltered = {site for site in _loaders() if not _declared(site)}

    assert not unfiltered, (
        "these load the corpus and read holdout cases; wrap the call in"
        f" development_cases or add the site to HOLDOUT_READERS: {sorted(unfiltered)}"
    )


def test_every_declared_holdout_reader_still_loads_the_corpus():
    sites = _loaders()
    stale = {
        entry
        for entry in HOLDOUT_READERS
        if not any(site == entry or site.startswith(entry + ":") for site in sites)
    }

    assert not stale, f"no longer load the corpus: {sorted(stale)}"


def test_the_lint_sees_an_unfiltered_call_and_passes_a_filtered_one():
    sites = _loaders()

    # Positive checks: a sweep loads every case, and the sitting modules
    # reach the loader through a re-export.
    assert "evals/harness/run.py:command_run" in sites
    assert any(site.startswith("evals/review_submission.py:") for site in sites)
    # A diagnosis command that filters is not reported.
    assert "evals/harness/run.py:command_near_misses" not in sites
    # A read of one case is reported, also from an experiment script that
    # imports a module beside it, and a guarded read is not.
    assert "evals/harness/preflight.py:targets_of" in sites
    assert "evals/experiments/QA-2026-11-25-01/census.py:signed_cases" in sites
    assert "evals/harness/judge_replay.py:case_input" not in sites
    assert "evals/harness/reading_set.py:load_reading" not in sites
    assert "evals/build_reading_exports.py:main" not in sites


@pytest.fixture
def holdout_corpus(tmp_path):
    """The real corpus, with case 01 marked as a holdout."""
    root = tmp_path / "corpus"
    shutil.copytree(CORPUS_DIR, root)
    path = root / "01-payments-checkout" / "case.json"
    case = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**case, "holdout": True}), encoding="utf-8")
    return root


def test_the_holdout_cases_are_the_ones_744_authored():
    assert audit.holdout_cases() == {
        "14-loyalty-oauth-platform",
        "15-multitenant-invoicing",
        "21-partner-export-api",
    }


def test_a_holdout_case_is_loaded_and_left_out_of_tuning(holdout_corpus):
    cases = load_corpus(holdout_corpus)
    development = development_cases(cases)

    assert "01-payments-checkout" in {case.id for case in cases}
    assert "01-payments-checkout" not in {case.id for case in development}
    assert len(development) == sum(diagnosable(case) for case in cases)


def test_a_replay_of_a_holdout_case_is_refused_by_name(holdout_corpus):
    with pytest.raises(CorpusError, match="01-payments-checkout is a holdout"):
        refuse_holdout("01-payments-checkout", holdout_corpus)
    refuse_holdout("02-iot-fleet-telemetry", holdout_corpus)


def test_a_case_without_the_field_fails_to_load(tmp_path):
    root = tmp_path / "case"
    shutil.copytree(CORPUS_DIR / "01-payments-checkout", root)
    path = root / "case.json"
    case = json.loads(path.read_text(encoding="utf-8"))
    del case["holdout"]
    path.write_text(json.dumps(case), encoding="utf-8")

    with pytest.raises(CorpusError, match="holdout"):
        load_case(root)


def _stride(case_id: str, holdout: bool, coverage: float) -> scorer.CaseScore:
    template = scorer.CaseScore(
        case_id=case_id,
        exemplar_proximity="far",
        holdout=holdout,
        produced_ids=(),
        produced_count=0,
        reference_count=4,
        must_find_total=2,
        matched=(),
        missed=(),
        ambiguous=(),
        lane_errors=(),
        unlisted=(),
        foreign=(),
        rulings=(),
    )
    return _with_coverage(template, coverage)


def _with_coverage(score, coverage):
    """A score whose coverage figures read ``coverage``, whatever built it."""

    class Fixed(type(score)):
        reference_coverage = coverage
        must_find_coverage = coverage

    return Fixed(**{f.name: getattr(score, f.name) for f in dataclasses.fields(score)})


def test_the_stride_split_reports_holdout_coverage_apart():
    scores = [
        _stride("a", False, 0.8),
        _stride("b", False, 0.6),
        _stride("c", True, 0.3),
    ]

    split = scorer.holdout_split(scores)

    assert split == {
        "development_coverage": 0.7,
        "holdout_coverage": 0.3,
        "development_must_find_coverage": 0.7,
        "holdout_must_find_coverage": 0.3,
    }
    assert scorer.holdout_split(scores[:2]) is None


def test_the_asvs_split_reports_holdout_recall_apart():
    class Score:
        def __init__(self, case, holdout, recall):
            self.case, self.holdout, self.recall = case, holdout, recall

    scores = [Score("a", False, 0.5), Score("b", False, 1.0), Score("c", True, 0.25)]

    assert applicability.holdout_split(scores) == {
        "development_recall": 0.75,
        "holdout_recall": 0.25,
    }
    assert applicability.holdout_split(scores[:2]) is None


def test_both_packages_carry_the_split_in_their_artifact():
    assert "holdout_split" in scorer.artifact([])
    assert "applicability_holdout_split" in applicability.artifact([])


def test_the_readers_path_is_repo_relative():
    assert all(
        Path(REPO_ROOT / site.split(":")[0]).is_file() for site in HOLDOUT_READERS
    )


#: The case the reclassification tests exhaust. The corpus holds it out, and
#: the tests read only its flag and a synthetic ledger, never its outputs.
EXHAUSTED = "14-loyalty-oauth-platform"


def _reads(case: str, count: int) -> list[audit.Experiment]:
    """``count`` synthetic ledger rows, each reading ``case`` once."""
    return [
        audit.parse(
            {
                "experiment_id": f"T-E{number}",
                "audit_id": "T",
                "recorded": f"2026-10-14T00:00:{number:02d}Z",
                "revision": "0" * 40,
                "signature": "a synthetic holdout read",
                "hypothesis": "none",
                "falsifier": "none",
                "intervention": "none",
                "outcome": "null",
                "scope": "a test",
                "holdout_reads": [case],
            },
            source="test",
        )
        for number in range(count)
    ]


@pytest.fixture
def exhausted(tmp_path, monkeypatch):
    """A ledger that read :data:`EXHAUSTED` the full ``HOLDOUT_READS`` times."""
    ledger = tmp_path / "experiments"
    for row in _reads(EXHAUSTED, audit.HOLDOUT_READS):
        audit.append(row, ledger)
    monkeypatch.setattr(audit, "EXPERIMENTS_DIR", ledger)
    return ledger


class TestTheOneReader:
    """#1093: a case read ``HOLDOUT_READS`` times is development from then on."""

    @pytest.mark.parametrize(
        ("flagged", "reads", "expected"),
        [
            (True, 0, True),
            (True, audit.HOLDOUT_READS - 1, True),
            (True, audit.HOLDOUT_READS, False),
            (True, audit.HOLDOUT_READS + 1, False),
            (False, 0, False),
        ],
    )
    def test_a_case_is_held_out_while_flagged_and_unexhausted(
        self, flagged, reads, expected
    ):
        assert (
            audit.held_out(EXHAUSTED, flagged=flagged, ledger=_reads(EXHAUSTED, reads))
            is expected
        )

    def test_exhaustion_counts_each_case_apart(self):
        ledger = _reads(EXHAUSTED, audit.HOLDOUT_READS)

        assert audit.exhausted(ledger) == {EXHAUSTED: audit.HOLDOUT_READS}
        assert audit.still_held_out(
            {EXHAUSTED, "15-multitenant-invoicing"}, ledger
        ) == {"15-multitenant-invoicing"}


class TestEverySiteAsksTheOneReader:
    """Each site that splits development from held-out agrees with ``held_out``.

    Each test drives one site over a ledger that exhausted :data:`EXHAUSTED`, so a
    site that reads the corpus flag alone keeps the case held out and fails.
    """

    def test_the_reader_itself(self, exhausted):
        assert not audit.held_out(EXHAUSTED, flagged=True)

    def test_a_diagnosis_reads_an_exhausted_case(self, exhausted):
        case = load_case(CORPUS_DIR / EXHAUSTED)

        assert diagnosable(case)
        assert EXHAUSTED in {
            one.id for one in development_cases(load_corpus(CORPUS_DIR))
        }
        refuse_holdout(EXHAUSTED)

    def test_a_refusal_reads_the_checkout_from_any_directory(
        self, exhausted, tmp_path, monkeypatch
    ):
        """The default corpus is the one of this checkout, so a diagnosis that
        runs outside it reads the same holdout flag."""
        monkeypatch.chdir(tmp_path)

        refuse_holdout(EXHAUSTED)
        with pytest.raises(CorpusError, match="is a holdout case"):
            refuse_holdout(min(audit.holdout_cases() - {EXHAUSTED}))

    def test_the_corpus_still_names_its_flagged_holdouts(self, exhausted):
        """The flag is the corpus's fact, and the ledger never rewrites it."""
        assert EXHAUSTED in audit.holdout_cases()

    def test_the_stride_split_counts_it_as_development(self, exhausted):
        scores = [
            _stride("a", False, 0.8),
            _stride(EXHAUSTED, True, 0.2),
            _stride("c", True, 0.3),
        ]

        split = scorer.holdout_split(scores)

        assert split is not None
        assert split["development_coverage"] == 0.5
        assert split["holdout_coverage"] == 0.3

    def test_the_asvs_split_counts_it_as_development(self, exhausted):
        class Score:
            def __init__(self, case, holdout, recall):
                self.case, self.holdout, self.recall = case, holdout, recall

        scores = [
            Score("a", False, 0.5),
            Score(EXHAUSTED, True, 1.0),
            Score("c", True, 0.25),
        ]

        assert applicability.holdout_split(scores) == {
            "development_recall": 0.75,
            "holdout_recall": 0.25,
        }

    def test_an_artifact_split_counts_it_as_development(self, exhausted):
        blocks = {
            "scores": [
                {"case": EXHAUSTED, "holdout": True},
                {"case": "c", "holdout": True},
            ]
        }

        assert comparison.held_out_cases(blocks, ledger=audit.load()) == frozenset(
            {"c"}
        )

    def test_a_paired_reading_opens_an_exhausted_case(self, exhausted, tmp_path):
        """``paired`` skips a held-out report unopened; an exhausted one is read."""
        (tmp_path / f"{EXHAUSTED}.report.json").write_text("not JSON")

        with pytest.raises(UnreadableReport, match=EXHAUSTED):
            early_policies.paired(tmp_path)

    def test_the_exposure_listing_says_exhausted(self, exhausted):
        printed = "\n".join(audit.render_exposure({EXHAUSTED}, audit.load()))

        assert f"read {audit.HOLDOUT_READS} of {audit.HOLDOUT_READS} times" in printed
        assert "exhausted" in printed
        assert "development" in printed

    def test_the_scorer_prints_it_as_exhausted(self, exhausted, capsys):
        scorer.render([_stride("a", False, 0.8), _stride(EXHAUSTED, True, 0.2)])

        printed = capsys.readouterr().out
        assert EXHAUSTED in printed
        assert f"read {audit.HOLDOUT_READS} times" in printed


def _sites_in(source: str, module: object) -> set[str]:
    """The sites the lint reports in ``source``, with ``module`` as the
    namespace its names resolve in."""
    return _sites("x.py", ast.parse(source), lambda: module)


_IMPORTED = types.SimpleNamespace(load_case=load_case, refuse_holdout=refuse_holdout)


@pytest.mark.parametrize(
    ("body", "reported"),
    [
        ("refuse_holdout(case_id)\n    load_case(CORPUS / case_id)", False),
        ("refuse_holdout(a)\n    load_case(CORPUS / b)", True),
        ("load_case(CORPUS / case_id)\n    refuse_holdout(case_id)", True),
        ("refuse_holdout(entry.case)\n    load_case(CORPUS / entry.case)", False),
        ("diagnosable(load_case(CORPUS / case_id))", False),
        ("refuse_holdout(case_id)\n    load_case(case_dir=CORPUS / case_id)", True),
        (
            (
                "def check():\n        refuse_holdout(case_id)\n"
                "    load_case(CORPUS / case_id)"
            ),
            True,
        ),
        (
            "check = lambda: refuse_holdout(case_id)\n    load_case(CORPUS / case_id)",
            True,
        ),
    ],
)
def test_a_guard_binds_only_before_the_read_and_on_its_case(body, reported):
    """A ``load_case`` call is guarded only by a guard call in the same
    function, not in an inner function or a lambda, before it and on the same
    case, or around it. A read with no positional case is guarded only by a
    guard around it."""
    sites = _sites_in(f"def read(case_id, a, b, entry):\n    {body}\n", _IMPORTED)
    assert (sites == {"x.py:read"}) is reported


def test_a_script_that_does_not_import_fails_on_any_read_of_a_case():
    """An experiment script whose names do not resolve is reported for each
    unguarded call named ``load_case``, whatever module it reaches it
    through."""
    source = "def read(case_id):\n    helpers.load_case(CORPUS / case_id)\n"
    assert _sites_in(source, UNRESOLVED) == {"x.py:read"}


def test_a_read_at_module_level_is_reported_under_the_module():
    """A read outside every function is reported under the module's path,
    and in an experiment script by its name alone, with no import."""
    source = "CASE = helpers.load_case(CORPUS / '21-partner-export-api')\n"
    assert _sites_in(source, UNRESOLVED) == {"x.py"}
    assert _sites("evals/experiments/x.py", ast.parse(source), _no_import) == {
        "evals/experiments/x.py"
    }


def _no_import() -> object:
    raise AssertionError("an experiment script is read by name, never imported")


def test_a_read_in_a_class_body_is_reported_under_the_class():
    """A read in a class body is reported under the class, and in an
    experiment script by its name alone, with no import."""
    source = "class Fixture:\n    CASE = load_case(CORPUS / '01-payments-checkout')\n"
    assert _sites_in(source, _IMPORTED) == {"x.py:Fixture"}
    assert _sites("evals/experiments/x.py", ast.parse(source), _no_import) == {
        "evals/experiments/x.py:Fixture"
    }
