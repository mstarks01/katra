# mypy: no-check-untyped-defs
"""List each data_classification check that after_gate moves, per case and store."""

import dataclasses
import sys
from collections import Counter
from pathlib import Path

from evals.harness.artifact import load_artifact
from evals.harness.bundle import extractions_from_reports
from evals.harness.modes import score_extraction
from evals.harness.reference import development_cases, load_corpus
from katra.extraction_gate import after_gate

ATTRIBUTE = "store.data_classification"


def checks(case, result):
    return {
        check.element_id: check
        for check in score_extraction(case, result).attributes
        if check.key == ATTRIBUTE
    }


def main(paths):
    cases = development_cases(load_corpus("evals/corpus"))
    moves = Counter()
    for path in paths:
        artifact = load_artifact(Path(path))
        by_id = {case.id: case for case in cases if case.id in artifact.cases}
        for case_id, result in extractions_from_reports(
            artifact, list(by_id.values())
        ).items():
            if result.extracted is None:
                continue
            case = by_id[case_id]
            gated = dataclasses.replace(result, extracted=after_gate(result.extracted))
            before, after = checks(case, result), checks(case, gated)
            for element_id, old in before.items():
                new = after[element_id]
                if old.extracted != new.extracted:
                    moves[
                        (case_id, element_id, old.blessed, old.extracted, new.extracted)
                    ] += 1
    for (case_id, element_id, blessed, old, new), count in sorted(moves.items()):
        verdict = (
            "fixed"
            if new == blessed
            else ("broke" if old == blessed else "still wrong")
        )
        print(
            f"{count:3}  {verdict:11} {case_id:30} {element_id:40} blessed={blessed} {old}->{new}"
        )


if __name__ == "__main__":
    main(sys.argv[1:])
