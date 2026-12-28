"""A loader refuses a file that it cannot decode or parse with its own error.

Each loader here reads a file that a person or another process can write. A
file that is not UTF-8 text, and JSON or TOML nested too deep to read, give the
error class of the loader, with a message that names the file, and never a
``UnicodeDecodeError`` or a ``RecursionError``. A loader that reads an object
gives the same error for JSON of another shape.
"""

from __future__ import annotations

import argparse
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from evals import reference_facts, verify_corpus
from evals.adversarial import model, runner
from evals.critic_review.loading import load_fixtures
from evals.harness import (
    assembly,
    audit,
    baseline,
    bundle,
    calibration,
    comparison,
    consent,
    critic_replay,
    descendants,
    envelope,
    fan_in_accounting,
    follow_up_policies,
    gain,
    history,
    lane_replay,
    ledger,
    near_misses,
    panels,
    promotion,
    question_prior,
    reading_set,
    roster,
    rule_applicability,
    run,
    sitting,
    submit,
    withheld,
)
from evals.harness.artifact import load_artifact
from evals.harness.bundle import reports_dir
from evals.harness.certify import promote
from evals.harness.extraction_losses import extracted_model
from evals.harness.modes import EvalRunError
from evals.harness.provenance import ProvenanceError
from evals.harness.reference import CorpusError
from katra.certification import CertificationError
from katra.config_files import read_toml
from katra.early_questions import PriorError, load_prior
from katra.errors import ConfigError
from katra.file_reads import read_json, read_json_object
from katra.framework_config import FrameworkConfigError, load_frameworks
from katra.frameworks import FrameworkPackageError
from katra.frameworks.asvs import applicability, catalog, questions
from tests.test_evals_descendants import archive  # noqa: F401  (fixture)
from tests.test_evals_run_grounds import case  # noqa: F401  (fixture)

NOT_UTF8 = b"\xff\xfe not UTF-8"
DEEP_JSON = b"[" * 100_000
DEEP_TOML = b"a = " + DEEP_JSON
#: JSON that parses and holds no object.
A_LIST = b'["x"]'

#: A report that no loader here reads, because its own file refuses first.
UNREAD: Any = None

#: Each loader of one JSON file: the name of its file under a folder, the read
#: of that folder, and the error class of the loader.
JSON_LOADERS: dict[str, tuple[str, Callable[[Path], Any], type[Exception]]] = {
    "artifact": ("a.json", lambda at: load_artifact(at / "a.json"), ProvenanceError),
    "pairs": (
        "pairs.json",
        lambda at: calibration.load_pairs(at / "pairs.json"),
        calibration.CalibrationError,
    ),
    "report": (
        "x.report.json",
        lambda at: bundle.read_report(at / "x.report.json"),
        bundle.UnreadableReport,
    ),
    "envelope": (
        "sitting.json",
        lambda at: envelope.read(at / "sitting.json"),
        envelope.EnvelopeError,
    ),
    "votes": (
        "votes/ada.jsonl",
        lambda at: ledger.load_ledger(at / "votes"),
        ledger.LedgerError,
    ),
    "experiments": ("A.jsonl", audit.load, audit.ExperimentError),
    "answer file": (
        "x.json",
        lambda at: withheld.load_answer_file(at / "x.json"),
        EvalRunError,
    ),
    "applicability fixture": (
        "x.json",
        rule_applicability.load_applicability_fixtures,
        rule_applicability.FixtureError,
    ),
    "spread": (
        "spread.json",
        lambda at: promotion.read_spread(at / "spread.json", ("recall",)),
        promotion.SpreadError,
    ),
    "assertion sweep": (
        "a.json",
        lambda at: promotion._assert_models(at / "a.json"),
        EvalRunError,
    ),
    "rulings of the prior": (
        "x.rulings.json",
        lambda at: question_prior.replay_findings(at / "x.rulings.json", UNREAD),
        EvalRunError,
    ),
    "rulings of a policy": (
        "x.rulings.json",
        lambda at: follow_up_policies.with_rulings(UNREAD, at / "x.rulings.json"),
        EvalRunError,
    ),
    "prior": ("prior.json", lambda at: load_prior(at / "prior.json"), PriorError),
    "manifest of the table": (
        "baseline.json",
        lambda at: comparison.read_baseline(at, at),
        baseline.BaselineError,
    ),
    "facts": (
        "facts.json",
        reference_facts.load_facts,
        CorpusError,
    ),
    "corpus lint": (
        "case.json",
        lambda at: verify_corpus._load_json(at / "case.json"),
        CorpusError,
    ),
    "call file": (
        "0000-x.json",
        runner.prior_runs,
        EvalRunError,
    ),
    "adversarial case": ("case.json", model.load_case, ValueError),
    "critic fixtures": (
        "cases.json",
        lambda at: load_fixtures(at / "cases.json"),
        ValueError,
    ),
    "requirements": (
        "requirements.json",
        lambda at: catalog._load(at / "requirements.json"),
        FrameworkPackageError,
    ),
    "applicability table": (
        "applicability.json",
        lambda at: applicability._load(at / "applicability.json"),
        FrameworkPackageError,
    ),
    "draft": (
        "ada/01-a-case.json",
        lambda at: sitting.load_draft(at, "ada", "01-a-case"),
        sitting.DraftError,
    ),
}


#: The loaders of :data:`JSON_LOADERS` that read an object and name the file
#: where it holds another value.
OBJECT_LOADERS = (
    "adversarial case",
    "answer file",
    "applicability fixture",
    "applicability table",
    "artifact",
    "assertion sweep",
    "call file",
    "manifest of the table",
    "prior",
    "requirements",
    "rulings of a policy",
    "rulings of the prior",
    "spread",
)

#: A sweep in git whose reports are in git too.
SWEEP = "evals/baselines/6bff717-gpt-5.6-terra-24dda4db/mstarks01-e32ad9c5.json"

#: A command that lets the error of a loader pass to the command line: the
#: name of the file it reads, and its arguments for that file. The first word
#: of a key is the command.
COMMAND_FILES: dict[str, tuple[str, Callable[[Path], list[str]]]] = {
    "comparison": ("evals/baselines/x/baseline.json", lambda path: []),
    "question-prior": (
        "prior.json",
        lambda path: [SWEEP, "--framework", "stride", "--out", str(path)],
    ),
    "question-prior of an experiment ledger": (
        "experiments/A.jsonl",
        lambda path: [SWEEP, "--framework", "stride"],
    ),
    "rule-applicability": (
        "x.json",
        lambda path: ["--fixtures", str(path.parent)],
    ),
    "agreement": ("ada.jsonl", lambda path: ["--ledger", str(path.parent)]),
    "agreement of a roster": (
        "roster.toml",
        lambda path: ["--ledger", str(path.parent), "--roster", str(path)],
    ),
    "scorecard": ("ada.jsonl", lambda path: [SWEEP, "--ledger", str(path.parent)]),
    "rekey": ("ada.jsonl", lambda path: ["--ledger", str(path.parent)]),
    "price-verbs": ("pairs.json", lambda path: ["--pairs", str(path)]),
}


def _write(folder: Path, name: str, content: bytes) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "cannot be read"),
        (NOT_UTF8, "is not UTF-8 text"),
        (DEEP_JSON, "nested too deep"),
        (b"9" * 5000, "invalid JSON"),
        (b"{", "invalid JSON"),
    ],
    ids=["missing", "not-utf8", "deep", "digits", "cut"],
)
def test_the_shared_reader_names_the_file_and_the_fault(content, message, tmp_path):
    path = tmp_path / "x.json"
    if content is not None:
        path.write_bytes(content)

    with pytest.raises(CorpusError, match=f"x.json: .*{message}"):
        read_json(path, CorpusError)


@pytest.mark.parametrize("content", [NOT_UTF8, DEEP_JSON], ids=["not-utf8", "deep"])
@pytest.mark.parametrize("loader", sorted(JSON_LOADERS))
def test_an_unreadable_json_file_is_the_error_of_its_loader(loader, content, tmp_path):
    name, load, error = JSON_LOADERS[loader]
    _write(tmp_path, name, content)

    with pytest.raises(error, match=Path(name).stem):
        load(tmp_path)


@pytest.mark.parametrize("content", [b"[]", b"null", b"1", b'"x"'])
def test_the_shared_reader_of_an_object_refuses_each_other_value(content, tmp_path):
    path = _write(tmp_path, "x.json", content)

    with pytest.raises(CorpusError, match="x.json: holds no JSON object"):
        read_json_object(path, CorpusError)


@pytest.mark.parametrize("loader", OBJECT_LOADERS)
def test_a_list_is_the_error_of_a_loader_that_reads_an_object(loader, tmp_path):
    name, load, error = JSON_LOADERS[loader]
    _write(tmp_path, name, A_LIST)

    with pytest.raises(error, match=Path(name).stem):
        load(tmp_path)


def test_an_object_is_the_error_of_the_loader_of_the_critic_fixtures(tmp_path):
    path = _write(tmp_path, "cases.json", b"{}")

    with pytest.raises(ValueError, match="cases.json: holds no JSON list"):
        load_fixtures(path)


@pytest.mark.parametrize("content", [NOT_UTF8, DEEP_TOML], ids=["not-utf8", "deep"])
@pytest.mark.parametrize(
    ("load", "error"),
    [
        (roster.load_roster, roster.RosterError),
        (lambda path: read_toml(path, ConfigError), ConfigError),
        (lambda path: load_frameworks(path, {}), FrameworkConfigError),
    ],
    ids=["roster", "config", "frameworks"],
)
def test_an_unreadable_toml_file_is_the_error_of_its_loader(
    load, error, content, tmp_path
):
    path = _write(tmp_path, "file.toml", content)

    with pytest.raises(error, match="file.toml"):
        load(path)


@pytest.mark.parametrize(
    ("load", "error"),
    [
        (lambda path: history._renames(path.parent), history.HistoryError),
        (lambda path: panels.capability_panel(path, None), EvalRunError),
        (
            lambda path: audit.load_grants("x", path.parent.parent),
            audit.ExperimentError,
        ),
        (audit.record, audit.ExperimentError),
        (near_misses.read_rows, ValueError),
        (lane_replay.read_plan, EvalRunError),
    ],
    ids=["renames", "ballot", "grants", "experiment", "near misses", "plan"],
)
def test_a_text_file_that_is_not_utf8_is_the_error_of_its_reader(load, error, tmp_path):
    folder = audit._grants_dir(tmp_path)
    for name in ("x.tsv", "x.jsonl"):
        path = _write(folder, name, NOT_UTF8)

    with pytest.raises(error, match=r"x\.(tsv|jsonl)"):
        load(path)


@pytest.mark.parametrize(
    "content", [NOT_UTF8, DEEP_JSON, A_LIST], ids=["not-utf8", "deep", "list"]
)
@pytest.mark.parametrize(
    ("kind", "replay"),
    [
        ("drafts", lambda sweep, golden: bundle.runs_from_reports(sweep, [golden])),
        ("proposals", lambda sweep, golden: bundle.runs_from_reports(sweep, [golden])),
        (
            "proposals",
            lambda sweep, golden: bundle._case_files(sweep, [golden], "proposals"),
        ),
        ("drafts", lambda sweep, golden: assembly.replay_artifact(sweep, [golden])),
        (
            "proposals",
            lambda sweep, golden: descendants.replay_artifact(sweep, [golden], {}),
        ),
        (
            "drafts",
            lambda sweep, golden: critic_replay.load_critic_call(
                sweep, golden.id, "stride"
            ),
        ),
    ],
    ids=[
        "runs-drafts",
        "runs-proposals",
        "case-files",
        "assembly",
        "descendants",
        "critic",
    ],
)
def test_an_unreadable_file_of_a_case_is_an_eval_run_error(
    kind,
    replay,
    content,
    archive,  # noqa: F811
    case,  # noqa: F811
):
    _write(reports_dir(archive), f"{case.id}.{kind}.json", content)

    with pytest.raises(EvalRunError, match=f"{case.id}.{kind}.json"):
        replay(load_artifact(archive), case)


def test_a_report_nested_too_deep_is_a_provenance_error(archive, case):  # noqa: F811
    _write(reports_dir(archive), f"{case.id}.report.json", DEEP_JSON)

    with pytest.raises(ProvenanceError, match=f"{case.id}.report.json"):
        extracted_model(load_artifact(archive), case.id)


@pytest.mark.parametrize(
    "content", [NOT_UTF8, DEEP_JSON, A_LIST], ids=["not-utf8", "deep", "list"]
)
def test_an_unreadable_failure_dump_is_an_eval_run_error(
    content,
    monkeypatch,
    case,  # noqa: F811
    tmp_path,
):
    out = _write(tmp_path, "sweep.json", b"{}")
    dump = _write(reports_dir(out), f"{case.id}.failure.json", content)
    monkeypatch.setattr(
        critic_replay,
        "finished_file",
        lambda artifact, case_id, kind: dump if kind == "failure" else None,
    )

    with pytest.raises(EvalRunError, match=f"{case.id}.failure.json"):
        critic_replay.load_critic_call(None, case.id, "stride")


@pytest.mark.parametrize(
    "content", [NOT_UTF8, DEEP_JSON, A_LIST], ids=["not-utf8", "deep", "list"]
)
def test_an_unreadable_capture_is_a_fault_of_its_case(
    content,
    archive,  # noqa: F811
    case,  # noqa: F811
):
    _write(reports_dir(archive), f"{case.id}.proposals.json", content)

    sweep = fan_in_accounting.replay_artifact(load_artifact(archive), [case])

    [line] = sweep.capture_faults
    assert line.startswith(f"{case.id}: ")
    assert f"{case.id}.proposals.json" in line


@pytest.mark.parametrize("content", [NOT_UTF8, DEEP_JSON], ids=["not-utf8", "deep"])
def test_an_unreadable_manifest_is_a_problem_of_its_baseline(content, tmp_path):
    """The verifier states the problem, and the estimate reads no such Baseline."""
    folder = tmp_path / "evals" / "baselines" / "one"
    _write(folder, "baseline.json", content)

    [problem] = baseline.verify_baseline(folder, tmp_path, submit.BASE_REF)

    assert "baseline.json: cannot be read" in problem
    assert consent._merged_baselines(tmp_path) == []


@pytest.mark.parametrize("content", [NOT_UTF8, DEEP_JSON], ids=["not-utf8", "deep"])
def test_an_unreadable_manifest_is_a_submit_error(content, tmp_path):
    _write(tmp_path, "evals/baselines/one/baseline.json", content)

    with pytest.raises(submit.SubmitError, match="one/baseline.json: cannot be read"):
        submit.added_sweeps(tmp_path, "one")


@pytest.mark.parametrize(
    "content", [NOT_UTF8, DEEP_JSON, A_LIST], ids=["not-utf8", "deep", "list"]
)
def test_an_unreadable_gain_file_refuses_the_command(content, tmp_path, capsys):
    path = _write(tmp_path, "sweep.json", content)

    args = argparse.Namespace(baseline=path, candidate=path, spread=None)
    assert gain.command_gain(args) == 1
    assert "cannot read: " in capsys.readouterr().err


@pytest.mark.parametrize(
    "content", [NOT_UTF8, DEEP_JSON, A_LIST], ids=["not-utf8", "deep", "list"]
)
def test_an_unreadable_injection_refuses_the_command(content, tmp_path, capsys):
    path = _write(tmp_path, "inject.json", content)

    assert descendants.command_descendants(argparse.Namespace(inject=path)) == 1
    assert "inject.json" in capsys.readouterr().err


@pytest.mark.parametrize("content", [NOT_UTF8, DEEP_JSON], ids=["not-utf8", "deep"])
@pytest.mark.parametrize("command", COMMAND_FILES)
def test_an_unreadable_file_ends_its_command_in_one_line(
    command, content, tmp_path, monkeypatch, capsys
):
    """The command line prints the error of the loader, which names the file,
    and gives exit status 1."""
    name, arguments = COMMAND_FILES[command]
    path = _write(tmp_path, name, content)
    monkeypatch.setattr(comparison, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(audit, "EXPERIMENTS_DIR", tmp_path / "experiments")

    assert run.main([command.split()[0], *arguments(path)]) == 1
    (line,) = capsys.readouterr().err.splitlines()
    assert path.name in line


@pytest.mark.parametrize(
    "error",
    [CertificationError, history.HistoryError, roster.RosterError],
    ids=lambda error: error.__name__,
)
def test_the_error_of_a_loader_ends_each_command_in_one_line(
    error, monkeypatch, capsys
):
    """The command line prints the error for a command that does not catch
    it."""

    def refuse(args):
        raise error("a.toml: is not UTF-8 text")

    phases = dataclasses.replace(run.COMMANDS["phases"], run=refuse)
    monkeypatch.setitem(run.COMMANDS, "phases", phases)

    assert run.main(["phases"]) == 1
    assert capsys.readouterr().err == "a.toml: is not UTF-8 text\n"


def test_a_reading_entry_that_is_not_utf8_is_a_reading_set_error(tmp_path):
    folder = tmp_path / "01-a-photo"
    _write(folder, reading_set.ENTRY_FILE, NOT_UTF8)

    with pytest.raises(reading_set.ReadingSetError, match="01-a-photo"):
        reading_set.load_reading(folder, tmp_path)


def test_a_missing_requirement_catalog_is_a_package_error(tmp_path):
    with pytest.raises(FrameworkPackageError, match="x.json: cannot be read"):
        catalog._load(tmp_path / "x.json")


def test_unreadable_question_lines_are_a_package_error(tmp_path, monkeypatch):
    path = _write(tmp_path, "questions.json", NOT_UTF8)
    monkeypatch.setattr(questions, "_PATH", path)

    with pytest.raises(FrameworkPackageError, match="questions.json"):
        questions._load()


def test_a_captured_model_nested_too_deep_is_refused():
    """The captured System Model is JSON inside the JSON of the lanes file."""
    material = {"shared": {"system_model": DEEP_JSON.decode()}}

    with pytest.raises(EvalRunError, match="holds no elements a lane read"):
        lane_replay.captured_model(material)
    assert "system_model" in lane_replay.captured_shared(material).refused


def test_a_sampling_file_that_is_not_utf8_stops_the_promotion(tmp_path):
    path = _write(tmp_path, "sampling.toml", NOT_UTF8)

    with pytest.raises(CertificationError, match="sampling.toml"):
        promote(None, {}, build={}, sampling_path=path, manifest_path=tmp_path / "m")
