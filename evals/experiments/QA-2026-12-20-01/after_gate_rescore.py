# mypy: no-check-untyped-defs
"""Score each archived extraction twice: as parsed, and as the analysis reads it.

The extraction mode scores ``parse_extraction``'s model. The analysis reads
``after_gate(model)``. This counts the wrong attribute checks under each.
"""

import dataclasses
import sys
from collections import Counter
from pathlib import Path

from evals.harness.artifact import load_artifact
from evals.harness.bundle import extractions_from_reports
from evals.harness.modes import score_extraction
from evals.harness.reference import development_cases, load_corpus
from katra.extraction_gate import after_gate


def wrong_checks(case, result):
    return Counter(check.key for check in score_extraction(case, result).differing)


def main(paths):
    cases = development_cases(load_corpus("evals/corpus"))
    parsed_total, gated_total, compared = Counter(), Counter(), Counter()
    for path in paths:
        artifact = load_artifact(Path(path))
        by_id = {case.id: case for case in cases if case.id in artifact.cases}
        results = extractions_from_reports(artifact, list(by_id.values()))
        for case_id, result in results.items():
            if result.extracted is None:
                continue
            case = by_id[case_id]
            gated = dataclasses.replace(result, extracted=after_gate(result.extracted))
            parsed_total += wrong_checks(case, result)
            gated_total += wrong_checks(case, gated)
            compared.update(
                check.key for check in score_extraction(case, gated).attributes
            )
    print(f"{'attribute':32} {'compared':>8} {'parsed':>7} {'after_gate':>10}")
    for key in sorted(set(parsed_total) | set(gated_total)):
        print(f"{key:32} {compared[key]:8} {parsed_total[key]:7} {gated_total[key]:10}")


if __name__ == "__main__":
    main(sys.argv[1:])
