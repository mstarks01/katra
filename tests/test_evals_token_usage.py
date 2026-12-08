"""``run.py usage``: the mean tokens per case of finished sweeps, by group."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, get_args

from evals.harness import token_usage
from evals.harness.run import main
from katra.report import TokenUsage

TIERS = {
    "base": {"vendor": "anthropic", "model": "claude-haiku-4-5"},
    "strong": {"vendor": "anthropic", "model": "claude-sonnet-5"},
}


def usage(prompt: int, completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": prompt,
        "cached_prompt_tokens": prompt // 2,
        "completion_tokens": completion,
        "reasoning_tokens": completion // 2,
        "total_tokens": prompt + completion,
    }


def sweep(**fields: Any) -> dict[str, Any]:
    record = {
        "mode": "analysis",
        "frameworks": ["stride"],
        "cases": ["01-a", "02-b"],
        "stopped": [],
        "models": {"tiers_config_version": 9, "tiers": TIERS},
        "node_usage": {
            "analyze_stride_spoofing": usage(1000, 200),
            "analyze_stride_tampering": usage(3000, 400),
            "critic_stride": usage(500, 100),
        },
    }
    return record | fields


def write(root: Path, name: str, record: object) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def read(path: Path) -> token_usage.SweepUsage:
    sweep = token_usage.read_sweep(path)
    assert sweep is not None, f"{path} reads as no sweep record"
    return sweep


def run(root: Path, *patterns: str) -> list[str]:
    return [*patterns, "--root", str(root)]


class TestTheReport:
    def test_lane_nodes_collapse_and_the_mean_divides_by_cases(
        self, tmp_path, capsys
    ) -> None:
        write(tmp_path, "a/sweep.json", sweep())

        assert main(["usage", *run(tmp_path)]) == 0

        out = capsys.readouterr().out
        assert "mode analysis | frameworks stride" in out
        assert (
            "models base anthropic/claude-haiku-4-5;"
            " strong anthropic/claude-sonnet-5" in out
        )
        assert "records 1, cases 2," in out
        lanes = next(line for line in out.splitlines() if "analyze_stride_*" in line)
        # Two lanes of 4000 prompt tokens in all, over two cases.
        assert lanes.split()[1:] == ["2,000", "1,000", "300", "150", "2,300"]
        everything = next(line for line in out.splitlines() if "all nodes" in line)
        assert everything.split()[2:] == ["2,250", "1,125", "350", "175", "2,600"]

    def test_two_groups_print_the_newest_last(self, tmp_path, capsys) -> None:
        old = write(tmp_path, "old.json", sweep(mode="extraction"))
        write(tmp_path, "new.json", sweep())
        stamp = old.stat().st_mtime - 10 * 86400
        os.utime(old, (stamp, stamp))

        assert main(["usage", *run(tmp_path)]) == 0

        out = capsys.readouterr().out
        assert out.index("mode extraction") < out.index("mode analysis")

    def test_records_of_one_group_fold(self, tmp_path, capsys) -> None:
        write(tmp_path, "one.json", sweep())
        write(tmp_path, "two.json", sweep(cases=["01-a"]))

        assert main(["usage", *run(tmp_path)]) == 0

        assert "records 2, cases 3," in capsys.readouterr().out

    def test_a_pattern_narrows_the_files(self, tmp_path, capsys) -> None:
        write(tmp_path, "keep/sweep.json", sweep())
        write(tmp_path, "drop/sweep.json", sweep(mode="extraction"))

        assert main(["usage", *run(tmp_path, "keep/*.json")]) == 0

        out = capsys.readouterr().out
        assert "mode analysis" in out
        assert "mode extraction" not in out

    def test_an_absolute_pattern_is_refused_in_one_line(self, tmp_path, capsys) -> None:
        assert main(["usage", *run(tmp_path, "/etc/*.json")]) == 1
        assert capsys.readouterr().err.startswith("cannot read the pattern:")


class TestEachShape:
    def test_a_stopped_case_is_not_counted(self, tmp_path) -> None:
        path = write(tmp_path, "s.json", sweep(stopped=["02-b"]))

        assert read(path).cases == 1

    def test_absent_models_and_tiers_read_as_unrecorded(self, tmp_path) -> None:
        bare = dict(sweep())
        del bare["models"], bare["frameworks"], bare["mode"]
        no_models = write(tmp_path, "m.json", bare)
        no_tiers = write(tmp_path, "t.json", sweep(models={"tiers_config_version": 9}))

        assert read(no_models).key == (
            "unrecorded",
            "unrecorded",
            "unrecorded",
        )
        assert read(no_tiers).key[2] == "tiers unrecorded"

    def test_a_node_override_joins_the_models(self) -> None:
        models = {"tiers": TIERS, "nodes": {"extract": {"vendor": "v", "model": "m"}}}

        assert token_usage.models_label(models).endswith("; node extract v/m")

    def test_files_that_hold_no_usage_are_skipped(self, tmp_path, capsys) -> None:
        bare = dict(sweep())
        del bare["node_usage"]
        write(tmp_path, "no-usage.json", bare)
        write(tmp_path, "empty.json", sweep(node_usage={}))
        write(tmp_path, "no-cases.json", sweep(cases=[]))
        write(tmp_path, "all-stopped.json", sweep(stopped=["01-a", "02-b"]))
        write(tmp_path, "list.json", [1, 2])
        (tmp_path / "broken.json").write_text("{", encoding="utf-8")
        write(tmp_path, "refused.json", sweep(node_usage={"extract": {"cost": 1}}))

        assert main(["usage", *run(tmp_path)]) == 0

        assert capsys.readouterr().out.strip() == (
            "Sweep records read: 0. Other files skipped: 5. Files unreadable: 2."
        )

    def test_a_node_outside_every_framework_keeps_its_name(self) -> None:
        assert token_usage.lane_group("analyze_spoofing") == "analyze_spoofing"
        assert token_usage.lane_group("extract") == "extract"
        assert token_usage.lane_group("analyze_asvs_v5") == "analyze_asvs_*"

    def test_each_column_is_a_usage_field_with_a_heading(self) -> None:
        assert set(token_usage.COLUMNS) <= set(TokenUsage.model_fields)
        assert set(token_usage.HEADINGS) == set(get_args(token_usage.Column))
