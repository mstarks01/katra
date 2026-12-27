"""What a corpus addition inherits from a ruling nobody made about it.

**A reference claim's identity outlives the claim that holds it.** When a
blessing pass drops a claim its fingerprint is free again, and a later addition
can land on it. A **Case Sitting** mark stores only a key, so
:func:`~evals.harness.sitting.current_marks` re-keys the reader's ruling onto
the new text, and the gate reads as affirmed by a person who never saw it.

**No check over the tree alone can separate that from an earned mark.** The
discriminator is which claims are new, and the tree does not carry it: where
every case is unread, each claim legitimately carrying its own mark looks
identical to one that inherited another claim's. So this reads a base revision
and is a preflight a person runs, rather than a gate CI can make.

**Run it before the addition lands, because the evidence expires.** Once a
sitting covering the addition merges, every claim carries a mark and an
inherited one cannot be told from an earned one.

**A claim that shares its key with another claim of its case is named too.**
:func:`~evals.harness.sitting.mark_targets` groups the two under one key, so a
sitting gives them one mark, and the collision test of
``tests/test_evals_calibration.py`` refuses the pair. The base revision does
not decide this: the tree alone shows the shared key.

Framework-neutral by construction: the identities come from
:func:`~evals.harness.sitting.mark_targets`, which keys each package's claims
through that package's own rule, so a package composing its identity from a
catalog requirement is read here exactly as one composing it from an action.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evals.harness.git_calls import GitError, git, git_bytes
from evals.harness.paths import CORPUS_PATH, REPO_ROOT
from evals.harness.printable import printable_line
from evals.harness.reference import load_case
from evals.harness.sitting import MarkTarget, current_marks, mark_targets, prepare
from evals.review_submission import ReviewSubmissionError, iter_submissions

__all__ = [
    "REPO_ROOT",
    "Inherited",
    "PreflightError",
    "SharedKey",
    "arguments",
    "command_preflight",
    "inherited_rulings",
    "keys_of",
    "shared_keys",
    "targets_of",
]


class PreflightError(RuntimeError):
    """A base revision this command cannot read, naming the path and the reason."""


@dataclass(frozen=True)
class Inherited:
    """One added claim that lands where a ruling already sat, and whose ruling."""

    case: str
    fingerprint: str
    claim: str
    #: The mark a merged sitting recorded against this identity, before this
    #: claim held it. A ruling for the maintainer, never automatically a
    #: duplicate: the reader's reasoning may be about a mechanism this claim
    #: does not use.
    mark: str


@dataclass(frozen=True)
class SharedKey:
    """Two or more claims of one case that share one key, so one mark target."""

    case: str
    fingerprint: str
    claims: tuple[str, ...]


def keys_of(case_dir: Path) -> dict[str, str]:
    """Every recorded finding of one case, as fingerprint to claim sentence.

    Read through :func:`~evals.harness.sitting.mark_targets` rather than off the
    claim files, so this states no rule about which package keys a claim how.
    """
    return _keys(targets_of(case_dir))


def targets_of(case_dir: Path) -> tuple[MarkTarget, ...]:
    """Every mark target of one case, through
    :func:`~evals.harness.sitting.mark_targets`."""
    return mark_targets(load_case(case_dir))


def _keys(targets: Sequence[MarkTarget]) -> dict[str, str]:
    return {target.fingerprint: " || ".join(target.claims) for target in targets}


def shared_keys(case: str, targets: Sequence[MarkTarget]) -> list[SharedKey]:
    """Each mark target of one case that holds two or more claims."""
    return [
        SharedKey(case, target.fingerprint, target.claims)
        for target in targets
        if len(target.claims) > 1
    ]


def inherited_rulings(
    case: str,
    current: Mapping[str, str],
    base: Mapping[str, str],
    marks: Mapping[str, str],
) -> list[Inherited]:
    """The added findings that land on an identity a sitting already marked.

    Added means present now and absent at the base. A claim the base also
    carried is not an addition whatever its text says, because its identity did
    not move — which is what makes a reword lossless here as well as for the
    matcher.
    """
    return [
        Inherited(case, fingerprint, claim, str(marks[fingerprint]))
        for fingerprint, claim in current.items()
        if fingerprint not in base and fingerprint in marks
    ]


def _case_at(revision: str, case: str, root: Path, into: Path) -> Path | None:
    """One case's tree at ``revision``, materialised so a case reader can open it.

    Returns ``None`` where the revision carried no such case, which is the
    answer for a case the change adds outright.

    **A revision this clone cannot read is not that**, and the two have to be
    told apart here, because every claim of a case with no base reads as an
    addition. A mistyped ``--base`` would otherwise report the whole corpus as
    new and name every mark on it, which is the answer this command exists to
    give correctly. ``git ls-tree`` says which it is in its exit code: empty
    output and success is an absent case, and a failure is an unreadable
    revision.
    """
    case_path = (CORPUS_PATH / case).as_posix()
    try:
        listing = git(
            root,
            "ls-tree",
            "-r",
            "--name-only",
            names=[revision],
            paths=[f"{case_path}/"],
        )
    except GitError as exc:
        raise PreflightError(
            f"cannot read {revision!r} in this checkout: {exc}"
        ) from exc
    names = [line for line in listing.splitlines() if line.strip()]
    if not names:
        return None
    case_dir = into / case
    for name in names:
        try:
            blob = git_bytes(root, "show", names=[f"{revision}:{name}"])
        except GitError as exc:
            # `git ls-tree` just listed this path, so a failure here is a
            # broken read rather than an absent file. Skipping it would drop
            # claims out of the base and report every one of them as an
            # addition, which is the answer this command exists to give
            # correctly.
            raise PreflightError(
                f"{revision}:{name} is listed at that revision and cannot be"
                f" read: {exc}"
            ) from exc
        target = case_dir / Path(name).relative_to(case_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    return case_dir


def _merged_marks(root: Path, case_dir: Path) -> dict[str, str]:
    """Every merged sitting's marks on one case, re-keyed to today's identities.

    Read through :func:`~evals.review_submission.iter_submissions`, which is
    the loader every other consumer of these files already uses. A submission
    arrives by pull request, so what a hand-edited one may hold is the
    producer's question rather than the shape the merged files happen to carry:
    a top level that is not a table has no ``cases``, and a ``cases`` entry that
    is not one has no ``marks``. The loader answers for both and refuses with a
    message naming the file, where a second reader spelled here would answer for
    whichever shape its author thought of.
    """
    prepared = prepare(case_dir)
    marks: dict[str, str] = {}
    for _, envelope in iter_submissions(root):
        answers = envelope.cases.get(case_dir.name)
        if answers is not None:
            marks.update(current_marks(prepared, answers.marks))
    return marks


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base",
        required=True,
        help="the revision to read the corpus as it stood before this change",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="the repository root (default: this checkout)",
    )


def command_preflight(args: argparse.Namespace) -> int:
    """Name every addition landing on a marked identity. No credentials.

    A base it cannot read is reported rather than raised, on the rule
    ``run.py``'s own corpus handler states: the message names the revision or
    the file, and a traceback over it names neither.
    """
    root = Path(args.root).resolve()
    corpus = root / CORPUS_PATH
    found: list[Inherited] = []
    shared: list[SharedKey] = []
    added = 0
    try:
        with tempfile.TemporaryDirectory() as raw:
            scratch = Path(raw)
            for case_dir in sorted(p for p in corpus.iterdir() if p.is_dir()):
                targets = targets_of(case_dir)
                shared.extend(shared_keys(case_dir.name, targets))
                current = _keys(targets)
                was = _case_at(args.base, case_dir.name, root, scratch)
                base = keys_of(was) if was is not None else {}
                added += len(set(current) - set(base))
                found.extend(
                    inherited_rulings(
                        case_dir.name, current, base, _merged_marks(root, case_dir)
                    )
                )
    except (PreflightError, ReviewSubmissionError) as error:
        print(
            f"cannot run the preflight: {printable_line(str(error))}", file=sys.stderr
        )
        return 1
    print(f"{added} finding(s) added since {args.base}")
    for one in found:
        print(f"\n{one.case}: {one.fingerprint}")
        print(f"  the claim:  {printable_line(one.claim)}")
        print(f"  a merged sitting already marked this identity: {one.mark!r}")
    if found:
        print(
            f"\n{len(found)} addition(s) land where a ruling already sat. None is"
            " automatically a duplicate — the reader's reasoning may be about a"
            " mechanism the new claim does not use — but each is a ruling for the"
            " maintainer before it lands."
        )
    else:
        print("no addition lands on an identity a merged sitting already marked")
    for key in shared:
        print(f"\n{key.case}: {key.fingerprint}")
        for claim in key.claims:
            print(f"  the claim:  {printable_line(claim)}")
        print(
            f"  these {len(key.claims)} claims share one key: a sitting marks them"
            " as one target (mark_targets), and the collision test of"
            " tests/test_evals_calibration.py refuses the pair"
        )
    return 1 if found or shared else 0
