"""Each data file of a framework folder is untrusted (ADR 0188).

Each test changes one thing in a copy of a folder that loads, and the loader that
the service uses refuses the copy.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from katra.claims import FRAMEWORK_NAMES
from katra.frameworks import (
    DATA_FILES,
    PACKAGES,
    FrameworkPackageError,
    folder,
    validate_package,
)
from katra.frameworks.asvs.rules import asvs_precondition
from katra.rego_rules import MAX_FILE_BYTES, RuleFault

ROOT = REPO_ROOT / "frameworks"
#: The start of a text that holds a character that no page can show as it is.
HIDDEN = "\u202eevil"


@pytest.fixture
def copied(tmp_path, monkeypatch) -> Path:
    """A copy of the folders, from which the loader reads."""
    root = tmp_path / "frameworks"
    shutil.copytree(ROOT, root)
    monkeypatch.setattr(folder, "DEFAULT_FRAMEWORKS_DIR", root)
    return root


def _change(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _edit(path: Path, change) -> None:
    """Give the JSON value of ``path`` to ``change``, and write the value back."""
    held = json.loads(path.read_text(encoding="utf-8"))
    change(held)
    path.write_text(json.dumps(held), encoding="utf-8")


@pytest.mark.parametrize("name", FRAMEWORK_NAMES)
def test_the_folder_that_the_hostile_ones_start_from_loads(name, copied):
    assert folder.load_folder(name).file.version == PACKAGES[name].version


def test_each_listed_data_file_is_in_a_folder():
    assert all((ROOT / "asvs" / name).is_file() for name in DATA_FILES)


def test_the_name_that_a_schema_states_is_the_precondition_of_the_package():
    assert PACKAGES["asvs"].precondition is asvs_precondition


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('display_name = "STRIDE"', 'display_name = "STRIDE"\ncode = "x"', "code"),
        ('display_name = "STRIDE"', "", "display_name"),
        ('display_name = "STRIDE"', f'display_name = "{HIDDEN}"', "display_name"),
        ('display_name = "STRIDE"', f'display_name = "{"x" * 41}"', "display_name"),
        ('display_name = "STRIDE"', 'display_name = "http://evil.example"', "address"),
        ('version = "1.0"', 'version = "{key.__class__}"', "version"),
        ('version = "1.0"', 'version = "1/../0"', "version"),
        ('license = "Apache-2.0"', 'license = "Apache 2"', "license"),
        (
            'license = "Apache-2.0"',
            f'license = "Apache-2.0"\nunit_text_credit = "{HIDDEN}"',
            "unit_text_credit",
        ),
        ("candidate_rules_version = 2", "candidate_rules_version = 0", "rules_version"),
        ("critic_batch_size = 10", "critic_batch_size = 1", "critic_batch_size"),
        ("critic_batch_size = 10", "critic_batch_size = 10000", "critic_batch_size"),
        ("target_batch_size = 15", "target_batch_size = 0", "target_batch_size"),
        ("lane_closing = true", "lane_closing = 1", "lane_closing"),
        ("critic_batch_size = 10", 'critic_batch_size = "10"', "critic_batch_size"),
        ('display_name = "STRIDE"', 'display_name = " "', "blank"),
        ('display_name = "STRIDE"', "display_name = 2027-01-02", "does not load"),
        ('conditional = ["repudiation"]', 'conditional = ["spoofing"]', "analyze"),
        ("lane_closing = true", 'lane_closing = "../secrets"', "lane_closing"),
        ('"tenant-ownership",', '"no-such-predicate",', "evidence"),
        ("unused = []", 'unused = ["tenant-ownership"]', "two read classes"),
        ("unused = []", 'unused = ["credential-sharing"]', "two read classes"),
        ('prefix = "S"', 'prefix = "{key}"', "prefix"),
        ('prefix = "S"', 'prefix = "T"', "two lanes have one prefix"),
        ('["entity", "process"]', '["entity", "credential"]', "targets"),
        ('["entity", "process"]', "[]", "targets"),
        ("spoofing = {", '"../spoofing" = {', "lanes"),
        ('conditional = ["repudiation"]', 'conditional = ["privacy"]', "no lane"),
        ("[elements.store]", "[elements.flow]", "each type"),
        ('hint = "Threat', f'hint = "{HIDDEN}', "hint"),
        ("identity-at-a-boundary = [", '"../../AGENTS" = [', "notes"),
        ("unknown-is-not-absent = [", '"/etc/passwd" = [', "cases"),
        ("[notes]", "[notes]\nempty = []", "notes"),
        ("[notes]", '[catalog]\nsha256 = "0"\ndocuments = []\n[notes]', "sha256"),
        ("[notes]", "[notes", "does not load"),
        ('kind = "threat"', "", "kind"),
        ('kind = "threat"', 'kind = "malware"', "kind"),
        ('kind = "threat"', 'kind = "requirement"', "has a catalog"),
        ("\nread = [", "\nsteal = [", "lanes_of_verb"),
        ('\nread = ["information-disclosure"]', "", "each verb"),
        ('\nread = ["information-disclosure"]', "\nread = []", "lanes_of_verb"),
        ('\nread = ["information-', '\nread = ["../', "lanes_of_verb"),
        ('\nread = ["', '\nread = ["privacy", "', "each lane"),
        ('\nread = ["', '\nread = ["information-disclosure", "', "two times"),
        (
            "[lanes]",
            '[lanes]\nprivacy = { prefix = "P", targets = ["flow"] }',
            "each lane",
        ),
        (
            "[lanes]",
            f'[lanes]\n{"p" * 33} = {{ prefix = "P", targets = ["flow"] }}',
            "at most 32 characters",
        ),
        ("[notes]", "x = " + "[" * 5000, "does not load"),
    ],
)
def test_a_description_outside_its_schema_is_refused(old, new, message, copied):
    _change(copied / "stride" / "framework.toml", old, new)
    with pytest.raises(FrameworkPackageError, match=message):
        held = folder.load_folder("stride")
        folder._classes(held.file, held.rules)


def test_a_framework_has_a_limited_number_of_lanes(copied):
    rows = "".join(
        f'lane-{chr(97 + n)} = {{ prefix = "X{chr(65 + n)}", targets = ["flow"] }}\n'
        for n in range(folder.MAX_LANES)
    )
    _change(copied / "stride" / "framework.toml", "[lanes]\n", f"[lanes]\n{rows}")
    with pytest.raises(FrameworkPackageError, match="lanes"):
        folder.load_folder("stride")


def test_the_lanes_come_from_one_place(copied):
    with (copied / "asvs" / "framework.toml").open("a", encoding="utf-8") as file:
        file.write('[lanes]\nweb = { prefix = "W", targets = ["flow"] }\n')
    with pytest.raises(FrameworkPackageError, match="the lanes come from"):
        folder.load_folder("asvs")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('kind = "requirement"', 'kind = "threat"', "has a catalog"),
        ("[notes]", '[lanes_of_verb]\nread = ["authentication"]\n[notes]', "each verb"),
    ],
)
def test_a_catalog_has_the_kind_and_the_values_of_a_requirement(
    old, new, message, copied
):
    _change(copied / "asvs" / "framework.toml", old, new)
    with pytest.raises(FrameworkPackageError, match=message):
        folder.load_folder("asvs")


def test_a_folder_with_other_lanes_than_its_record_is_refused(copied):
    path = copied / "stride" / "framework.toml"
    path.write_text(path.read_text("utf-8").replace("spoofing", "pretense"), "utf-8")
    held = folder.load_folder("stride")
    with pytest.raises(FrameworkPackageError, match="names the lanes"):
        folder.packaged(
            held,
            record=PACKAGES["stride"].record,
            id_template="{prefix}-{key}",
            lane_field=PACKAGES["stride"].id_rule.lane_field,
            options=PACKAGES["stride"].options,
            bands=PACKAGES["stride"].bands,
            rank=PACKAGES["stride"].rank,
            control_unit_of=PACKAGES["stride"].control_unit_of,
        )


@pytest.mark.parametrize("name", sorted(name for name in DATA_FILES if "/" not in name))
def test_a_data_file_that_is_a_link_or_a_pipe_or_too_large_is_refused(name, copied):
    path = copied / "asvs" / name
    kept = path.rename(path.with_suffix(".kept"))
    path.symlink_to(kept)
    with pytest.raises(FrameworkPackageError):
        folder.load_folder("asvs")
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(FrameworkPackageError, match="not a regular file"):
        folder.load_folder("asvs")
    path.unlink()
    path.write_bytes(b" " * (folder.MAX_CATALOG_BYTES + 1))
    with pytest.raises(FrameworkPackageError, match="has more than"):
        folder.load_folder("asvs")
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(FrameworkPackageError):
        folder.load_folder("asvs")
    path.unlink()
    with pytest.raises(FrameworkPackageError):
        folder.load_folder("asvs")


def _first(key: str, value: object):
    """A change of the field ``key`` of the first requirement."""
    return lambda held: held["requirements"][0].update({key: value})


@pytest.mark.parametrize(
    ("file", "change", "message"),
    [
        ("catalog.json", _first("code", "x"), "code"),
        ("catalog.json", _first("id", "V1.1.99"), "do not fit their chapter"),
        ("catalog.json", _first("id", "../1"), "id"),
        ("catalog.json", _first("key", "{x}"), "key"),
        ("catalog.json", _first("section", "V2.1"), "do not fit their chapter"),
        ("catalog.json", _first("lane", "no-such-lane"), "has no lane"),
        ("catalog.json", _first("lane", "a b"), "lane"),
        ("catalog.json", _first("level", 4), "level"),
        ("catalog.json", _first("level", True), "level"),
        ("catalog.json", _first("level", 1.0), "level"),
        ("catalog.json", _first("text", HIDDEN), "text"),
        ("catalog.json", _first("text", " "), "blank"),
        ("catalog.json", _first("text", "x" * 1001), "text"),
        ("catalog.json", _first("section_name", "http://evil.example"), "section_name"),
        ("catalog.json", _first("text", "Other words."), "SHA-256"),
        ("catalog.json", lambda held: held.update(version="5.0.1"), "not for 5.0.0"),
        (
            "catalog.json",
            lambda held: held["requirements"].append(held["requirements"][0]),
            "two times",
        ),
        (
            "catalog.json",
            lambda held: held.update(chapters=held["chapters"] * 2),
            "chapters",
        ),
        ("applicability.json", _first("applies_if", "no-such-key"), "no-such-key"),
        ("applicability.json", _first("applies_if", {"eval": ["x"]}), "applies_if"),
        (
            "applicability.json",
            _first("applies_if", {"any": ["oauth"] * 100}),
            "more than 500 characters",
        ),
        ("applicability.json", _first("rationale", HIDDEN), "rationale"),
        ("applicability.json", _first("reviewed_by", "a b"), "reviewed_by"),
        ("applicability.json", lambda held: held["requirements"].pop(), "missing"),
        (
            "questions.json",
            lambda held: held["V1.1.1"].update(line=f"{HIDDEN} {{element}}?"),
            "V1.1.1",
        ),
        (
            "questions.json",
            lambda held: held["V1.1.1"].update(line='Does {element} say "x"?'),
            "double quote",
        ),
        (
            "questions.json",
            lambda held: held["V1.1.1"].update(reviewed_by=HIDDEN),
            "V1.1.1",
        ),
        ("questions.json", lambda held: held["V1.1.1"].update(code="x"), "code"),
        ("questions.json", lambda held: held.pop("V1.1.1"), "missing"),
        (
            "questions.json",
            lambda held: held.update({"V99.9.9": held["V1.1.1"]}),
            "extra",
        ),
    ],
)
def test_a_catalog_outside_its_schema_is_refused(file, change, message, copied):
    _edit(copied / "asvs" / file, change)
    with pytest.raises(FrameworkPackageError, match=message):
        folder.load_folder("asvs")


@pytest.mark.parametrize(
    "file", ["catalog.json", "applicability.json", "questions.json"]
)
@pytest.mark.parametrize("text", ["[]", "null", "{", "[" * 100_000])
def test_a_catalog_file_with_another_shape_is_refused(file, text, copied):
    (copied / "asvs" / file).write_text(text, encoding="utf-8")
    with pytest.raises(FrameworkPackageError, match="does not load"):
        folder.load_folder("asvs")


def test_a_key_that_is_there_two_times_is_refused(copied):
    _change(copied / "asvs" / "questions.json", "{", '{"V1.1.1": null,')
    with pytest.raises(FrameworkPackageError, match="a key two times"):
        folder.load_folder("asvs")


def test_a_framework_with_no_catalog_holds_no_file_of_one(copied):
    (copied / "stride" / "catalog.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FrameworkPackageError, match="names no catalog"):
        folder.load_folder("stride")


def test_a_predicate_in_a_comment_of_a_rule_is_not_read(copied):
    with (copied / "stride/lead_rules/rules.rego").open("a", encoding="utf-8") as file:
        file.write('\n# "tenant-ownership"\nx := 1 # "tenant-ownership"\n')
    assert "tenant-ownership" not in folder.load_folder("stride").rules.reads


@pytest.mark.parametrize(
    "line", [r'["\"", "tenant-ownership"]', r'"\u0074enant-ownership"']
)
def test_a_predicate_in_any_spelling_of_a_text_is_read(line, copied):
    with (copied / "stride/lead_rules/rules.rego").open("a", encoding="utf-8") as file:
        file.write(f"\nx := {line}\n")
    assert "tenant-ownership" in folder.load_folder("stride").rules.reads


@pytest.mark.parametrize("text", ["\n", '\\"', '"', "\\", '"\\'])
def test_the_search_for_the_texts_of_a_rule_file_ends_soon(text, copied):
    """A search that starts again at each character takes seconds at this size."""
    path = copied / "stride" / "lead_rules" / "rules.rego"
    path.write_text(text * (MAX_FILE_BYTES // len(text)), encoding="utf-8")
    start = time.process_time()
    with contextlib.suppress(FrameworkPackageError, RuleFault):
        folder.load_folder("stride")
    assert time.process_time() - start < 1


def test_the_files_of_a_catalog_are_the_json_files_of_the_list():
    assert set(folder._CATALOG_FILES) == {
        name for name in DATA_FILES if name.endswith(".json")
    }


def test_a_document_requirement_is_in_the_catalog(copied):
    _change(
        copied / "asvs" / "framework.toml", "documents = [", 'documents = ["V99.9.9",'
    )
    with pytest.raises(FrameworkPackageError, match="names no requirement"):
        folder.load_folder("asvs")


@pytest.mark.parametrize("name", FRAMEWORK_NAMES)
def test_the_gate_refuses_a_file_that_no_one_reads(name, copied):
    """The gate holds an allow list, so it also refuses a file that no check names."""
    validate_package(PACKAGES[name], copied / name)
    for stray in ("run.py", ".hidden", "notes/more.txt", "lead_rules/more.rego"):
        path = copied / name / stray
        path.write_text("x", encoding="utf-8")
        with pytest.raises(FrameworkPackageError, match="unread files"):
            validate_package(PACKAGES[name], copied / name)
        path.unlink()
    (copied / name / "loop").symlink_to(copied)
    with pytest.raises(FrameworkPackageError, match="unread files"):
        validate_package(PACKAGES[name], copied / name)


@pytest.mark.parametrize("name", FRAMEWORK_NAMES)
def test_the_gate_refuses_other_data_than_the_install_holds(name, copied):
    """katra reads the data files of the install, so another one has no effect, and
    the gate says so."""
    _change(copied / name / "framework.toml", "critic_batch_size", " critic_batch_size")
    path = copied / name / "framework.toml"
    with pytest.raises(FrameworkPackageError, match="the same as in the install"):
        validate_package(PACKAGES[name], copied / name)
    path.unlink()
    path.symlink_to(ROOT / name / "framework.toml")
    with pytest.raises(FrameworkPackageError, match="the same as in the install"):
        validate_package(PACKAGES[name], copied / name)
