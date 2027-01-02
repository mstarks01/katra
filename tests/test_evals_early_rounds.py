"""The early-rounds replay ends, and its figures agree with each other."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.harness import early_rounds
from evals.harness.early_rounds import ROUND_ANSWERERS, replay_rounds
from evals.harness.paths import CORPUS_DIR
from katra.frameworks.folder import RequirementLevel
from katra.graph_api import RecordGraph
from katra.system_model import SystemModel, control_from_text
from tests.factories import FrameworkSelection, sample_report, valid_model
from tests.test_asvs import _block

STRIDE: dict = {"stride": {}}
ASVS: dict = {"asvs": {"level": 1}}
BOTH: dict = STRIDE | ASVS


def blessed():
    """The typed graph of the blessed model, which the answerers read."""
    return RecordGraph.of_projected(valid_model(), None)


def open_controls():
    model = valid_model()
    for flow in model.data_flows:
        flow.authentication = control_from_text("unknown")
        flow.encryption_in_transit = control_from_text("unknown")
    return model


@pytest.mark.parametrize("name", sorted(ROUND_ANSWERERS))
@pytest.mark.parametrize(
    "frameworks", [STRIDE, ASVS, BOTH], ids=["stride", "asvs", "both"]
)
def test_every_answerer_reaches_the_end(name, frameworks):
    found = replay_rounds("case", open_controls(), blessed(), frameworks, name)

    assert found.ended
    assert found.above_floor, "a positive check: the model has questions at the floor"
    assert found.asked <= found.above_floor + found.added


def test_a_blessed_zone_that_the_model_does_not_hold_is_no_answer():
    """The extracted model holds no zone, so the service admits none."""
    model = SystemModel(processes=valid_model().processes)
    model.processes[0].trust_zone = "unknown"

    found = replay_rounds("case", model, blessed(), STRIDE, "capability-yes")

    assert found.ended


def test_a_stated_control_closes_leads_and_takes_questions_away():
    """Naming a mechanism for every control lowers later scores (E20)."""
    none = replay_rounds("case", open_controls(), blessed(), STRIDE, "controls-none")
    stated = replay_rounds(
        "case", open_controls(), blessed(), STRIDE, "controls-stated"
    )
    assert stated.asked <= none.asked


def test_an_owner_who_skips_everything_is_asked_each_question_once():
    found = replay_rounds("case", open_controls(), blessed(), STRIDE, "skip-all")
    assert found.repeats == 0
    assert found.skipped == found.asked
    # The skipped questions leave the ones under the floor (ADR 0068).
    assert found.stop == "below-floor"


def test_an_owner_who_answers_in_part_and_skips_the_rest_is_not_asked_again():
    """Answering one facet and saving asked the same question fifty saves
    over, before "Skip the rest" could set it aside (#1289)."""
    found = replay_rounds("case", open_controls(), blessed(), STRIDE, "facets-partial")
    assert found.ended
    assert found.repeats == 0


def test_a_replay_records_what_its_stop_leaves_open():
    """The workload replay reports the stop's summary (#1542 B, ADR 0068):
    the questions under a floor and held back, and each framework's units by
    band and state."""
    found = replay_rounds(
        "case", valid_model(), blessed(), {"asvs": {"level": 2}}, "capability-yes"
    )
    assert found.stop in {"budget-exhausted", "below-floor", "nothing-left"}
    bands = found.units["asvs"]
    assert set(bands) == {"level 1", "level 2"}
    assert all("unaskable" in states for states in bands.values())
    assert found.held_back + found.below_floor > 0, (
        "a positive check: something stays out"
    )
    stride = replay_rounds("case", valid_model(), blessed(), STRIDE, "capability-yes")
    assert stride.units == {}


def test_a_replay_counts_each_package_apart():
    """Each selected package gets its own asked, held-back and below-floor
    counts, so the replay shows when one package starves another (#1562)."""
    both = replay_rounds("case", open_controls(), blessed(), BOTH, "capability-yes")
    assert set(both.packages) == {"stride", "asvs"}
    asked = [figures["asked"] for figures in both.packages.values()]
    assert max(asked) <= both.asked <= sum(asked)
    assert sum(f["held_back"] for f in both.packages.values()) >= both.held_back
    alone = replay_rounds("case", open_controls(), blessed(), STRIDE, "capability-yes")
    assert alone.packages == {
        "stride": {
            "asked": alone.asked,
            "held_back": alone.held_back,
            "below_floor": alone.below_floor,
        }
    }


def _archived(root: Path, case: str, report) -> None:
    """Write ``report`` where the replay finds an archived report of ``case``."""
    folder = root / case
    folder.mkdir()
    (folder / f"{case}.report.json").write_text(report.model_dump_json())


def _asvs_report(level: RequirementLevel):
    report = sample_report(analyses=[_block(level)])
    selection = FrameworkSelection(name="asvs", options={"level": level})
    return report.model_copy(
        update={"job": report.job.model_copy(update={"frameworks": [selection]})}
    )


def test_a_joint_replay_keeps_the_options_the_report_chose(tmp_path, monkeypatch):
    """A joint replay of an ASVS level 1 report asks at level 1, though an
    archived job at level 2 comes first (#1562)."""
    _archived(tmp_path, "01-payments-checkout", _asvs_report(2))
    _archived(tmp_path, "13-dispatch-control-plane", _asvs_report(1))
    _archived(tmp_path, "05-cookbook-queue-webapp", sample_report())
    calls = []
    monkeypatch.setattr(
        early_rounds,
        "replay_rounds",
        lambda case, extracted, blessed, frameworks, name: calls.append(
            (case, dict(frameworks), name)
        ),
    )

    early_rounds.replays(tmp_path, CORPUS_DIR)

    joint = {case: frameworks for case, frameworks, _ in calls if len(frameworks) > 1}
    assert joint["13-dispatch-control-plane"]["asvs"] == {"level": 1}
    assert joint["01-payments-checkout"]["asvs"] == {"level": 2}


def test_a_replay_names_each_file_it_read(tmp_path, monkeypatch):
    """The run record reads each report with the selections replayed on it,
    and each blessed model with none (#2029)."""
    _archived(tmp_path, "01-payments-checkout", _asvs_report(2))
    _archived(tmp_path, "05-cookbook-queue-webapp", sample_report())
    monkeypatch.setattr(early_rounds, "replay_rounds", lambda *args: None)

    _, inputs = early_rounds.replays(tmp_path, CORPUS_DIR)

    asvs = tmp_path / "01-payments-checkout" / "01-payments-checkout.report.json"
    assert inputs[asvs] == {
        "alone": {"asvs": {"level": 2}},
        "all": {"stride": {}, "asvs": {"level": 2}},
    }
    assert inputs[CORPUS_DIR / "01-payments-checkout" / "model.json"] == {}
    assert len(inputs) == 4
