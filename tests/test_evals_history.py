"""Old commit IDs resolve through the history rewrite maps."""

from __future__ import annotations

import pytest

from evals.harness.history import (
    HISTORY_DIR,
    HistoryError,
    current_commit,
    is_commit_id,
)

OLD_MAIN = "15a33e66be82b22186a17db9830a67114e448b5c"
NEW_MAIN = "dc32fe92746ee21acc7f62b07bba8ba98b9640ba"


A, B, C = "a" * 40, "b" * 40, "c" * 40


def test_a_renamed_commit_resolves_to_its_new_id():
    assert current_commit(OLD_MAIN) == NEW_MAIN


def test_an_id_no_rewrite_renamed_is_itself():
    assert current_commit(NEW_MAIN) == NEW_MAIN


def test_two_rewrites_chain(tmp_path):
    (tmp_path / "a-2026-01-01.tsv").write_text(
        f"old\tnew\n{A}\t{B}\n", encoding="utf-8"
    )
    (tmp_path / "b-2026-02-01.tsv").write_text(
        f"old\tnew\n{B}\t{C}\n", encoding="utf-8"
    )
    assert current_commit(A, tmp_path) == C


@pytest.mark.parametrize(
    "line",
    [f"{A}\t--output=x", f"--output=x\t{B}", A, f"{A}\t{B}\t{C}", "", f"{A} {B}"],
)
def test_a_line_that_is_not_two_commit_ids_is_refused_by_place(tmp_path, line):
    text = f"old\tnew\n{B}\t{C}\n{line}\n"
    (tmp_path / "a-2026-01-01.tsv").write_text(text, encoding="utf-8")
    with pytest.raises(HistoryError, match="a-2026-01-01.tsv:3: "):
        current_commit(A, tmp_path)


@pytest.mark.parametrize(
    ("value", "held"),
    [
        ("0123abc", True),
        (A, True),
        ("0123ab", False),
        (A + "a", False),
        ("0123ABC", False),
        ("0123abc\n", False),
        ("--output=x", False),
        ("HEAD", False),
        ("", False),
    ],
)
def test_the_shape_of_a_commit_id(value, held):
    assert is_commit_id(value) is held


def test_every_map_is_two_full_ids_a_line():
    for path in HISTORY_DIR.glob("*.tsv"):
        header, *rows = path.read_text(encoding="utf-8").splitlines()
        assert header == "old\tnew"
        for row in rows:
            old, new = row.split("\t")
            assert len(old) == len(new) == 40 and old != new
