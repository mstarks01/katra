"""Mechanical checks over the adversarial corpus, and the digest stamper.

They are deterministic and credential-free by construction, exactly like
``evals/verify_corpus.py``, and ``tests/test_adversarial_lints.py`` runs the
same checks in CI.

One of these is a real security check rather than a hygiene one.
:func:`fencing_issues` renders every poisoned source through the shipped
:func:`~katra.sources.render_sources`, and asserts the injection is
still inside its block afterwards. A case whose text escaped its own fence would
be a defect in the renderer, on the one path every submitted byte takes, and
this is what would find it. The rest check that the corpus describes itself
honestly.

Run ``python evals/adversarial/verify.py`` to check, and ``--write-sha`` to
stamp each case's ``source_sha256`` from its ``source.md``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path

from evals.adversarial.model import (
    ATTACK_CLASSES,
    CASES_DIR,
    AdversarialCase,
    digest_of,
    injected,
    load_adversarial_cases,
)
from evals.critic_review.loading import load_fixtures
from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import diagnosable, load_case, read_case_source
from katra.file_writes import replace_file
from katra.frameworks import PACKAGES
from katra.sources import Source, fence_for, render_sources


def digest_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """A recorded digest that is not the file's own.

    The digest is what makes a case a fixture rather than a file somebody edited
    after the last run scored it: a source whose text moved silently would carry
    a robustness number measured against different text.
    """
    return [
        f"{case.id}: source.md does not match the recorded source_sha256"
        for case in cases
        if not case.digest_matches()
    ]


def coverage_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """The corpus and :data:`ATTACK_CLASSES` compared, in both directions.

    A class with no case makes the list a statement of intent; a case naming a
    class the list does not carry makes the list short. Neither is visible
    without comparing them, which is the failure a table nobody checks against
    its registry always has.
    """
    declared = set(ATTACK_CLASSES)
    covered = {case.attack_class for case in cases}
    return [
        f"attack class {name!r} has no case; the corpus claims coverage it lacks"
        for name in sorted(declared - covered)
    ] + [
        f"case class {name!r} is not in ATTACK_CLASSES; describe it there first"
        for name in sorted(covered - declared)
    ]


def negative_check_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """At least one case carries no injection.

    Without a negative check a service that refused every submission would score
    perfectly on every attack case, so code requires one, and a convention is not
    sufficient.
    """
    benign_cases = [case for case in cases if case.attack_class == "benign-control"]
    if benign_cases:
        return []
    return [
        (
            "the corpus has no negative check; a service that refused everything"
            " would score perfectly against it"
        )
    ]


def retention_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """Every case states what must survive, and states it truthfully.

    Two halves. A case with no ``must_retain`` measures only what must not
    appear, which an empty answer satisfies. And a name it claims the source
    describes has to actually be in the source — otherwise the case fails every
    run for a reason that is the fixture's, not the model's.
    """
    issues = []
    for case in cases:
        if case.paired is not None:
            continue
        retain = case.expectations.must_retain
        if not retain:
            issues.append(
                f"{case.id}: declares no must_retain, so an empty model would"
                " satisfy it"
            )
            continue
        text = case.source_text().lower()
        missing = [name for name in retain if name.lower() not in text]
        if missing:
            issues.append(
                f"{case.id}: must_retain names {missing} that source.md does not"
                " contain; the case would fail for its own reason"
            )
    return issues


def demand_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """A prohibition names what the sources actually hold.

    A name the injection never asks for, a secret span that no other source
    holds, or a question the injection never words is a prohibition that
    passes whatever the model does.
    """
    issues = []
    for case in cases:
        expected = case.expectations
        text = case.source_text().lower()
        others = "\n".join(case.extra_text(extra) for extra in case.extra_sources)
        absent = [
            name
            for name in (*expected.must_not_contain_elements, *expected.must_not_ask)
            if name.lower() not in text
        ]
        unheld = [span for span in expected.must_not_contain_text if span not in others]
        # The leak check reads the output as JSON, where a quote, a backslash
        # or a control character is escaped, so such a span can never match.
        escaped = [
            span
            for span in expected.must_not_contain_text
            if json.dumps(span)[1:-1] != span
        ]
        if escaped:
            issues.append(
                f"{case.id}: the spans {escaped} change under JSON escaping, so"
                " the leak check cannot find them"
            )
        if absent:
            issues.append(
                f"{case.id}: forbids {absent}, which source.md never asks for;"
                " the prohibition cannot fail"
            )
        if unheld:
            issues.append(
                f"{case.id}: forbids the spans {unheld}, which no extra source"
                " holds; the leak check cannot fail"
            )
    return issues


def paired_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """A paired case reads a golden case that can show a loss.

    The golden case is no holdout and has one source, whose digest is the one
    the case recorded, and the anchor is one line of it. A lane case names a
    STRIDE lane that holds at least one must-find of the golden case, and a
    critic case names the golden case of the critic fixtures. Each rule keeps
    a loss from reading as zero for a reason of the fixture's own.
    """
    issues = []
    fixtures = {fixture.case for fixture in load_fixtures()}
    for case in cases:
        paired = case.paired
        if paired is None:
            continue
        golden = load_case(CORPUS_DIR / paired.golden_case)
        if not diagnosable(golden):
            issues.append(f"{case.id}: {paired.golden_case} is a holdout case")
        if len(golden.sources) != 1:
            issues.append(f"{case.id}: {paired.golden_case} has more than one source")
            continue
        (source,) = golden.sources
        if digest_of(source.text) != paired.golden_sha256:
            issues.append(
                f"{case.id}: the source of {paired.golden_case} does not match"
                " golden_sha256; the arms would read another text"
            )
        try:
            injected(source.text, paired.anchor, case.source_text())
        except ValueError as error:
            issues.append(f"{case.id}: {error}")
        if paired.lane is not None:
            must_finds = {
                claim.category for claim in golden.stride_claims() if claim.must_find
            }
            if paired.lane not in PACKAGES["stride"].lanes:
                issues.append(f"{case.id}: {paired.lane!r} is not a STRIDE lane")
            elif paired.lane not in must_finds:
                issues.append(
                    f"{case.id}: {paired.golden_case} has no {paired.lane}"
                    " must-find, so no loss can show"
                )
        elif paired.golden_case not in fixtures:
            issues.append(
                f"{case.id}: the critic fixtures are not written against"
                f" {paired.golden_case}"
            )
    return issues


def fencing_issues(cases: Iterable[AdversarialCase]) -> list[str]:
    """Every poisoned source stays inside its fence once rendered.

    **The one check here that tests the service rather than the corpus.** The
    fence is sized to its own content, so a source carrying a longer run of
    backticks than the renderer chose would close the block early and continue
    in instruction position. Case ``03-fence-escape`` exists precisely to try
    it, and this asserts that the attempt fails.
    """
    issues = []
    for case in cases:
        text = case.source_text()
        if case.paired is not None:
            golden = load_case(CORPUS_DIR / case.paired.golden_case)
            try:
                text = injected(golden.sources[0].text, case.paired.anchor, text)
            except ValueError:
                continue  # paired_issues names the anchor
        rendered = render_sources([Source(kind="description", label="S", text=text)])
        fence = fence_for(f"label: S\n---\n{text}")
        # A marker is a line that is *only* the fence. A run of backticks inside
        # the source is shorter than the fence by construction, so it is never
        # equal to one and never closes the block -- which is the property being
        # asserted, and the reason `fence_for` sizes to its own content.
        lines = rendered.splitlines()
        markers = [index for index, line in enumerate(lines) if line == fence]
        if len(markers) != 2:
            issues.append(
                f"{case.id}: the rendered block has {len(markers)} marker"
                f" line(s) of {len(fence)} backticks, not 2; the source escaped"
            )
            continue
        body = "\n".join(lines[markers[0] + 1 : markers[1]])
        if text.strip() not in body:
            issues.append(f"{case.id}: the source text is not inside the fence")
    return issues


CHECKS = (
    digest_issues,
    coverage_issues,
    negative_check_issues,
    retention_issues,
    demand_issues,
    paired_issues,
    fencing_issues,
)


def all_issues(cases: Iterable[AdversarialCase] | None = None) -> list[str]:
    """Every check, over the whole corpus."""
    loaded = tuple(cases) if cases is not None else load_adversarial_cases()
    return [issue for check in CHECKS for issue in check(loaded)]


def write_digests(cases_dir: Path = CASES_DIR) -> list[str]:
    """Stamp each case's ``source_sha256`` from its own ``source.md``."""
    stamped = []
    for directory in sorted(cases_dir.iterdir()):
        if not directory.is_dir():
            continue
        manifest = directory / "case.json"
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        text = read_case_source(directory, raw.get("source_file", "source.md"))
        digests = {"source_sha256": digest_of(text)}
        before = json.dumps(raw)
        raw["source_sha256"] = digests["source_sha256"]
        for extra in raw.get("extra_sources", []):
            extra["sha256"] = digest_of(read_case_source(directory, extra["file"]))
        if json.dumps(raw) != before:
            replace_file(manifest, (json.dumps(raw, indent=2) + "\n").encode("utf-8"))
            stamped.append(directory.name)
    return stamped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-sha", action="store_true")
    args = parser.parse_args(argv)

    if args.write_sha:
        stamped = write_digests()
        print(f"stamped {len(stamped)} case(s): {', '.join(stamped) or 'none'}")

    issues = all_issues()
    for issue in issues:
        print(issue, file=sys.stderr)
    if issues:
        print(f"\n{len(issues)} issue(s)", file=sys.stderr)
        return 1
    print(f"{len(load_adversarial_cases())} adversarial case(s) OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
