"""What today's code gives the information-disclosure lane on case 05's reference
model."""

from pathlib import Path

from evals.harness.reference import load_case
from evals.harness.replay import signed_reference
from katra.evidence import evidence_catalog, render_catalog
from katra.extraction_gate import after_gate
from katra.graph_api import RecordGraph
from katra.graph_state import FrameworkNodes
from katra.preparation import framework_lane_inputs
from tests.test_prompt_lints import PACKAGE_LOADERS

case = load_case("evals/corpus/05-cookbook-queue-webapp")
reference = signed_reference(Path("evals/corpus"), case)
assert reference is not None, "case 05 has a signed facts file"
held = reference.catalog
model = after_gate(case.model)
inputs = framework_lane_inputs(
    FrameworkNodes("stride"),
    RecordGraph.of_projected(model, held),
    {},
    PACKAGE_LOADERS["stride"],
)
lane = inputs.artifacts["information-disclosure"]
for line in lane["candidates"].splitlines():
    if "config" in line:
        print("LEAD", line.strip()[:300])
print("NOTES", [d for d in inputs.retrieved])
catalog = evidence_catalog(model, held)
text = render_catalog(catalog, RecordGraph.of_projected(model, held))
for line in text.splitlines():
    if "custody" in line or "config" in line and "credential" in line:
        print("EVIDENCE", line[:300])
