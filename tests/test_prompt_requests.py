"""The command that writes the requests of the graph (:mod:`tests.prompt_requests`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import load_case
from katra.frameworks import LANE_CLOSING_DOC, PACKAGES
from tests import prompt_requests
from tests.factories import scripted_pipeline
from tests.prompt_requests import SentRequest, holders, requests_of, texts_of

#: A case with a text, and the case whose input is a diagram.
CASES = ("12-overclaiming-supplier-portal", "22-multihomed-firewall")


@pytest.fixture(scope="module")
def requests() -> dict[str, list[SentRequest]]:
    return {
        case: [
            request
            for framework in PACKAGES
            for request in requests_of(load_case(CORPUS_DIR / case), framework)
        ]
        for case in CASES
    }


def test_each_model_node_of_the_graph_sends_a_request(requests):
    """The STRIDE lanes always run. An idle lane of another framework sends
    nothing, so this counts the nodes of one framework."""
    _, models = scripted_pipeline({}, frameworks=["stride"], assertions=True)
    sent = {
        request.node
        for request in requests["12-overclaiming-supplier-portal"]
        if request.framework == "stride"
    }
    assert sent == set(models)


def test_a_case_with_a_diagram_sends_the_requests_after_the_extraction(requests):
    nodes = {request.node for request in requests["22-multihomed-firewall"]}
    assert {"extract", "critic_stride", "recritic_asvs"} <= nodes


def test_a_file_is_held_by_the_requests_that_carry_its_text(requests):
    sent = requests["12-overclaiming-supplier-portal"]
    closing = f"frameworks/stride/{LANE_CLOSING_DOC['stride']}.md"
    lanes = {node for node in map(_key, sent) if node.startswith("stride/analyze_")}

    assert set(holders(REPO_ROOT / closing, sent)) == lanes
    assert set(
        holders(REPO_ROOT / "src/katra/frameworks/stride/lead_rules/rules.toml", sent)
    ) >= {"stride/analyze_stride_tampering"}
    assert not holders(REPO_ROOT / "frameworks/stride/disclaimer.md", sent)


def _key(request: SentRequest) -> str:
    return f"{request.framework}/{request.node}"


def test_a_text_is_a_line_with_no_placeholder(tmp_path):
    source = tmp_path / "text.py"
    source.write_text(
        'A = "The first line of the text\\nand {size} elements of the target batch"\n'
        'B = "short"\nC = "a-long-name-with-no-space-in-it"\n',
        encoding="utf-8",
    )
    assert texts_of(source) == {
        "The first line of the text",
        "elements of the target batch",
    }


def test_the_command_writes_one_file_for_each_request(tmp_path: Path, capsys):
    folder = tmp_path / "requests"
    held = str(REPO_ROOT / "prompts/recritic.md")
    prompt_requests.main(
        [str(folder), "--case", "01-payments-checkout", "--holds", held]
    )

    lane = folder / "stride" / "analyze_stride_tampering" / "01-payments-checkout.txt"
    assert "===== USER TURN =====" in lane.read_text(encoding="utf-8")
    assert (folder / "stride" / "extract" / "template-join.txt").is_file()
    assert "stride/recritic_stride: 1 requests" in capsys.readouterr().out
