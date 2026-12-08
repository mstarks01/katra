"""``run.py usage``: the mean tokens per case of finished sweeps, by group."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, get_args

import pytest

from evals.harness import token_usage
from evals.harness.run import main
from katra.report import TokenUsage
from tests.test_evals_consent import artifact_document

TIERS = {
    "base": {"vendor": "anthropic", "model": "claude-haiku-4-5"},
    "strong": {"vendor": "anthropic", "model": "claude-sonnet-5"},
}

#: Each node's usage summed over two cases, a distinct value in each column.
USAGE = {
    node: dict(zip(token_usage.COLUMNS, counts, strict=True))
    for node, counts in {
        "analyze_stride_spoofing": (1000, 500, 200, 60, 1260),
        "analyze_stride_tampering": (3000, 1500, 400, 140, 3540),
        "critic_stride": (500, 250, 100, 40, 640),
    }.items()
}


def sweep(cases: tuple[str, ...] = ("01-a", "02-b"), **fields: Any) -> dict[str, Any]:
    """One record the loader admits, in analysis mode on the STRIDE package."""
    record = artifact_document({}, cases=cases)
    record |= {
        "node_usage": USAGE,
        "mode": "analysis",
        "models": {"tiers_config_version": 9, "tiers": TIERS},
    }
    return record | fields


def write(root: Path, name: str, record: object) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def read(path: Path) -> token_usage.SweepUsage:
    record = token_usage.read_record(path)
    assert record is not None, f"{path} holds no node_usage"
    sweep = token_usage.sweep_usage(record)
    assert sweep is not None, f"{path} reads as no sweep record"
    return sweep


def usage(root: Path, *patterns: str) -> int:
    return main(["usage", *patterns, "--root", str(root)])


def last_line(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.strip().splitlines()[-1]


class TestTheReport:
    def test_lane_nodes_collapse_and_the_mean_divides_by_cases(
        self, tmp_path, capsys
    ) -> None:
        write(tmp_path, "a/sweep.json", sweep())

        assert usage(tmp_path) == 0

        out = capsys.readouterr().out
        assert "mode analysis | frameworks stride" in out
        assert (
            "models base anthropic/claude-haiku-4-5;"
            " strong anthropic/claude-sonnet-5" in out
        )
        assert "records 1, cases 2," in out
        assert "(UTC file modification times, not run times)" in out
        lanes = next(line for line in out.splitlines() if "analyze_stride_*" in line)
        # Two lanes of 4000 prompt tokens in all, over two cases.
        assert lanes.split()[1:] == ["2,000", "1,000", "300", "100", "2,400"]
        everything = next(line for line in out.splitlines() if "all nodes" in line)
        assert everything.split()[2:] == ["2,250", "1,125", "350", "120", "2,720"]

    def test_two_groups_print_the_newest_last(self, tmp_path, capsys) -> None:
        old = write(tmp_path, "old.json", sweep(mode="extraction"))
        write(tmp_path, "new.json", sweep())
        stamp = old.stat().st_mtime - 10 * 86400
        os.utime(old, (stamp, stamp))

        assert usage(tmp_path) == 0

        out = capsys.readouterr().out
        assert out.index("mode extraction") < out.index("mode analysis")

    def test_records_of_one_group_fold(self, tmp_path, capsys) -> None:
        write(tmp_path, "one.json", sweep())
        write(tmp_path, "two.json", sweep(cases=("01-a",)))

        assert usage(tmp_path) == 0

        assert "records 2, cases 3," in capsys.readouterr().out

    def test_a_pattern_narrows_the_files(self, tmp_path, capsys) -> None:
        write(tmp_path, "keep/sweep.json", sweep())
        write(tmp_path, "drop/sweep.json", sweep(mode="extraction"))

        assert usage(tmp_path, "keep/*.json") == 0

        out = capsys.readouterr().out
        assert "mode analysis" in out
        assert "mode extraction" not in out


class TestTheRootIsTheBound:
    def test_a_parent_pattern_reads_nothing_outside_the_root(
        self, tmp_path, capsys
    ) -> None:
        root = tmp_path / "runs"
        root.mkdir()
        write(tmp_path, "outside.json", sweep())

        assert usage(root, "../*.json") == 0

        assert last_line(capsys).endswith("Matches outside the root refused: 1.")

    def test_a_symlink_out_of_the_root_is_not_read(self, tmp_path, capsys) -> None:
        root = tmp_path / "runs"
        root.mkdir()
        target = write(tmp_path, "outside.json", sweep())
        (root / "link.json").symlink_to(target)

        assert usage(root) == 0

        assert last_line(capsys) == (
            "Sweep records read: 0. Other files skipped: 0."
            " Files refused by the loader: 0. Matches outside the root refused: 1."
        )

    def test_an_absolute_pattern_is_refused_in_one_line(self, tmp_path, capsys) -> None:
        assert usage(tmp_path, "/etc/*.json") == 1
        assert capsys.readouterr().err.startswith("cannot read the pattern:")


class TestEachShape:
    def test_a_case_that_a_framework_selection_skipped_is_not_counted(
        self, tmp_path
    ) -> None:
        record = sweep(mode_output=[{"case": "01-a"}])

        assert read(write(tmp_path, "s.json", record)).cases == 1

    def test_absent_models_frameworks_and_tiers_read_as_unrecorded(
        self, tmp_path
    ) -> None:
        bare = sweep()
        del bare["models"], bare["frameworks"]
        no_models = write(tmp_path, "m.json", bare)
        no_tiers = write(tmp_path, "t.json", sweep(models={"tiers_config_version": 9}))

        assert read(no_models).key == ("analysis", "unrecorded", "unrecorded")
        assert read(no_tiers).key[2] == "tiers unrecorded"

    def test_a_node_override_joins_the_models(self) -> None:
        models = {"tiers": TIERS, "nodes": {"extract": {"vendor": "v", "model": "m"}}}

        assert token_usage.models_label(models).endswith("; node extract v/m")

    def test_a_control_character_prints_as_its_escape(self, tmp_path, capsys) -> None:
        tiers = {"base": {"vendor": "a\x1b[31m", "model": "b\nc"}}
        write(tmp_path, "s.json", sweep(models={"tiers": tiers}))

        assert usage(tmp_path) == 0

        out = capsys.readouterr().out
        assert "models base a\\x1b[31m/b\\nc" in out
        assert "\x1b" not in out

    def test_files_that_are_not_sweep_records_are_skipped(
        self, tmp_path, capsys
    ) -> None:
        bare = sweep()
        del bare["node_usage"]
        write(tmp_path, "no-usage.json", bare)
        write(tmp_path, "empty.json", sweep(node_usage={}))
        write(tmp_path, "no-cases.json", sweep(cases=()))
        write(tmp_path, "list.json", [1, 2])

        assert usage(tmp_path) == 0

        assert last_line(capsys) == (
            "Sweep records read: 0. Other files skipped: 4."
            " Files refused by the loader: 0. Matches outside the root refused: 0."
        )

    @pytest.mark.parametrize(
        "document",
        [
            pytest.param("{", id="not-json"),
            pytest.param(json.dumps({"claims": []}), id="no-version"),
            pytest.param("[" * 100_000 + "]" * 100_000, id="deeply-nested"),
            pytest.param(json.dumps(sweep(mode=None)), id="null-mode"),
            pytest.param(json.dumps(sweep(artifact_version=2)), id="old-version"),
            pytest.param(
                json.dumps(sweep(node_usage={"extract": {"cost": 1}})),
                id="usage-refused",
            ),
            pytest.param(json.dumps(sweep(node_usage=[1])), id="usage-a-list"),
            pytest.param(json.dumps(sweep(mode_output=[{}])), id="entry-no-case"),
            pytest.param(json.dumps(sweep(mode_output=[1])), id="entry-a-number"),
            pytest.param(
                json.dumps({k: v for k, v in sweep().items() if k != "mode_output"}),
                id="no-mode-output",
            ),
        ],
    )
    def test_a_record_the_loader_refuses_is_counted(
        self, tmp_path, capsys, document
    ) -> None:
        (tmp_path / "bad.json").write_text(document, encoding="utf-8")
        write(tmp_path, "good.json", sweep())

        assert usage(tmp_path) == 0

        assert last_line(capsys) == (
            "Sweep records read: 1. Other files skipped: 0."
            " Files refused by the loader: 1. Matches outside the root refused: 0."
        )

    def test_a_node_outside_every_framework_keeps_its_name(self) -> None:
        assert token_usage.lane_group("analyze_spoofing") == "analyze_spoofing"
        assert token_usage.lane_group("extract") == "extract"
        assert token_usage.lane_group("analyze_asvs_v5") == "analyze_asvs_*"

    def test_the_longest_framework_prefix_takes_the_lane(self, monkeypatch) -> None:
        monkeypatch.setattr(token_usage, "PACKAGES", {"asvs": None, "asvs-l2": None})

        assert token_usage.lane_group("analyze_asvs_l2_v5") == "analyze_asvs_l2_*"
        assert token_usage.lane_group("analyze_asvs_v5") == "analyze_asvs_*"

    def test_each_column_is_a_usage_field_with_a_heading(self) -> None:
        assert set(token_usage.COLUMNS) <= set(TokenUsage.model_fields)
        assert set(token_usage.HEADINGS) == set(get_args(token_usage.Column))
