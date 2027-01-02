"""A framework that is only data enters by its folder and one name.

:func:`planted` copies the service, and adds the folder ``planted`` with the two
files of :data:`~katra.frameworks.DATA_ONLY_FILES` and the name to ``FrameworkName``.
No code of katra makes a package from such a folder, so the fixture also adds a
builder: the package of ASVS under the planted name, with no Capability to read.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from katra.frameworks import DATA_ONLY, TEXT_PACKAGES
from tests.factories import CHECKOUT_ROOT

#: What the builder of the fixture adds to ``_framework``.
BUILDER = """
    if name == "planted":
        from dataclasses import replace

        package, schemas = _framework("asvs")
        package.record.capability_keys = classmethod(lambda cls: frozenset())
        return replace(package, name=name, display_name="Planted"), schemas
"""

EDITS = (
    ("claims.py", "FrameworkName = Literal[", '"planted", '),
    (
        "frameworks/__init__.py",
        "    from katra.frameworks.threat import threat_framework\n",
        BUILDER,
    ),
)

#: The tests that compare a table with the registry. Each one passes with the
#: planted name and no row for it.
TABLES = (
    "test_capability_reader.py::TestCapabilityKeys",
    "test_control_coverage.py::test_the_draft_table_names_each_package",
    "test_corpus_lints.py",
    "test_early_questions.py::TestThePriorTable",
    "test_evals_calibration.py",
    "test_evals_fan_in_accounting.py::test_every_package_has_a_stored_batch_type",
    "test_evals_fingerprint.py",
    "test_evals_gain.py::test_every_package_has_its_readers",
    "test_evals_instruments.py",
    "test_evals_shared_answers.py",
    "test_evals_triggers.py",
    "test_framework_neutrality.py",
    "test_framework_units.py",
    "test_frameworks_rank.py",
    "test_graph_api.py::test_each_package_options_entry_names_a_package",
    "test_knowledge_lints.py",
    "test_predicate_readers.py",
    "test_prompt_lints.py",
    "test_review_app.py::test_every_package_has_its_own_reviewer_question",
    "test_rule_coverage.py::TestEveryCrossingKeyedRuleNamesItsInference",
    "test_rule_informed_by.py",
    "test_selection.py",
    "test_skill_lints.py",
    "test_structural_readers.py",
    "test_webapp.py::test_the_offline_lanes_tables_cover_the_whole_registry",
)


@pytest.fixture(scope="module")
def planted(tmp_path_factory) -> Path:
    """The root of a copy of the service that carries the planted framework."""
    root = tmp_path_factory.mktemp("planted")
    katra = root / "src" / "katra"
    shutil.copytree(
        CHECKOUT_ROOT / "src" / "katra",
        katra,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copytree(CHECKOUT_ROOT / "frameworks", root / "frameworks")
    shutil.copytree(
        CHECKOUT_ROOT / "frameworks" / "example_standard", root / "frameworks/planted"
    )
    for folder in ("config", "domains", "prompts", "rule_engine"):
        (root / folder).symlink_to(CHECKOUT_ROOT / folder)
    for file, line, added in EDITS:
        text = (katra / file).read_text(encoding="utf-8")
        assert text.count(line) == 1, f"{file} holds {line!r} {text.count(line)} times"
        (katra / file).write_text(text.replace(line, line + added), encoding="utf-8")
    return root


def run(root: Path, *command: str) -> None:
    """Run Python with ``command`` in the copy at ``root``, and refuse a failure."""
    done = subprocess.run(
        [sys.executable, *command],
        cwd=CHECKOUT_ROOT,
        env={
            **os.environ,
            "PYTHONPATH": f"{root / 'src'}{os.pathsep}{CHECKOUT_ROOT}",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]


GATE = """
import sys
from pathlib import Path
from katra.frameworks import (
    DATA_ONLY, PACKAGES, FrameworkPackageError, validate_package, validate_packages,
)
root = Path(sys.argv[1])
assert DATA_ONLY == {"planted"}
validate_packages(tuple(PACKAGES), root, ())
for name, file in (
    ("planted", "skill.md"), ("planted", "critic.md"), ("planted", "run.py"),
    ("stride", "rules.rego"), ("asvs", "rules.rego"), ("asvs", "skill.md"),
):
    stray = root / name / file
    stray.write_text("x")
    try:
        validate_package(PACKAGES[name], root / name)
    except FrameworkPackageError as refusal:
        assert f"unread files under the package root: ['{file}']" in str(refusal)
    else:
        raise SystemExit(f"the gate takes {file} of {name}")
    stray.unlink()
"""


def test_the_gate_takes_the_two_files_and_no_other(planted):
    run(planted, "-c", GATE, str(planted / "frameworks"))


def test_each_table_check_passes_with_no_row_for_it(planted):
    nodes = [f"tests/{node}" for node in TABLES]
    gate = "tests/test_knowledge_lints.py::test_each_package_passes_the_gate"
    run(
        planted,
        *("-m", "pytest", "-q", "--tb=line", "-p", "no:cacheprovider"),
        # The gate test above reads the copied folder, and this one the checkout.
        *("--deselect", gate),
        *nodes,
    )


def test_stride_and_asvs_are_not_only_data():
    """A default row serves a folder with the two files and no other file. STRIDE and
    ASVS hold more, so each table still demands their rows."""
    assert not DATA_ONLY
    assert set(TEXT_PACKAGES) == {"asvs", "stride"}
    for name in TEXT_PACKAGES:
        folder = CHECKOUT_ROOT / "frameworks" / name
        assert (folder / "critic.md").is_file()
        assert not (folder / "rules.rego").exists()


@pytest.mark.parametrize(
    ("file", "row"),
    [
        ("webapp/review.py", '    "asvs": _REQUIREMENT_QUESTION,\n'),
        ("webapp/review.py", '    "stride": {\n        "heading"'),
        ("evals/build_review_docs.py", '    "asvs": asvs_part,\n'),
        ("evals/build_review_docs.py", '    "stride": stride_part,\n'),
        ("evals/harness/shared_answers.py", '    "asvs": {"level": 2},\n'),
        ("evals/harness/shared_answers.py", '    "stride": {},\n'),
    ],
)
def test_a_missing_row_of_stride_or_asvs_stops_the_import(file, row, tmp_path):
    text = (CHECKOUT_ROOT / file).read_text(encoding="utf-8")
    assert text.count(row) == 1
    framework = row.split('"')[1]
    changed = tmp_path / "changed.py"
    changed.write_text(
        text.replace(row, row.replace(f'"{framework}"', f'"no-{framework}"')),
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("changed", changed)
    module = importlib.util.module_from_spec(spec)
    sys.modules["changed"] = module
    try:
        with pytest.raises((SystemExit, KeyError), match=framework):
            spec.loader.exec_module(module)
    finally:
        del sys.modules["changed"]
