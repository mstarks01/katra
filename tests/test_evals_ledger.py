"""The ledger holds the only human judgements this repository has.

So the properties tested here are the ones an auditor would ask about: nothing
is ever overwritten, a correction is visible as a correction, taste cannot move
an analysis number, and a better recogniser needs no re-vote.

Deterministic and free of provider calls, so it gates on every PR.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from evals.harness.fingerprint import Components, fingerprint, version_for
from evals.harness.ledger import (
    DEFAULT_LEDGER_PATH,
    REASON_GLOSS,
    REASONS,
    STYLE_REASONS,
    SUBSTANCE_REASONS,
    FindingIdentity,
    Ledger,
    LedgerError,
    Vote,
    append_vote,
    cast,
    finding_groups,
    load_ledger,
    occurrence,
    rekey,
    write_all,
)
from tests.eval_factories import (
    SAMPLE_CONTENT,
    SAMPLE_PROSE,
    other_content,
    other_prose,
)

#: Every vote below is cast against case ``"01"``, and ``cast`` stamps that as
#: the components' scope. The helper carries it so a test that recomputes an
#: expected key composes the same components ``cast`` stored.
CASE = "01"


def _finding(label, parts, value=None):
    """One finding of an assessment, keyed as ``cast`` keys a vote on it."""
    key = value or fingerprint(
        replace(parts, scope=CASE), version=version_for("stride")
    )
    return occurrence(label, key, parts)


def components(target="process:a", verb="read", scope=CASE):
    return Components(
        "stride", "information-disclosure", (target,), verb=verb, scope=scope
    )


def test_every_reason_has_a_gloss_and_one_home():
    """A reason with no gloss is one two reviewers read two ways."""
    assert set(REASON_GLOSS) == set(REASONS)
    assert not (SUBSTANCE_REASONS & STYLE_REASONS), "a reason in both is undecidable"


def test_a_style_downvote_keeps_the_finding_and_spares_the_score():
    """The whole safeguard against personal preference, as two booleans."""
    style = cast(
        components(),
        "01",
        "down",
        "sam",
        reason="poorly-written",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    assert style.joins_the_pool
    assert not style.counts_against_analysis


def test_a_substance_downvote_does_the_opposite():
    substance = cast(
        components(),
        "01",
        "down",
        "sam",
        reason="not-a-threat",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    assert not substance.joins_the_pool
    assert substance.counts_against_analysis


def test_unsure_and_needs_evidence_move_nothing():
    for verdict in ("unsure", "needs-evidence"):
        vote = cast(
            components(),
            "01",
            verdict,
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )
        assert not vote.joins_the_pool
        assert not vote.counts_against_analysis


def test_an_upvote_joins_the_pool():
    assert cast(
        components(),
        "01",
        "up",
        "sam",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        reason=None,
        claim_text="",
        config="",
        note="",
        sitting="",
    ).joins_the_pool


def test_a_downvote_without_a_reason_is_refused():
    """The reason decides which number moves, so it cannot be optional."""
    with pytest.raises(LedgerError, match="needs a reason"):
        cast(
            components(),
            "01",
            "down",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )


def test_an_anonymous_vote_is_refused():
    """This file is the supply chain of every published number."""
    with pytest.raises(LedgerError, match="never anonymous"):
        cast(
            components(),
            "01",
            "up",
            "   ",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )


def test_an_invented_reason_is_refused():
    with pytest.raises(LedgerError, match="is not a reason code"):
        cast(
            components(),
            "01",
            "down",
            "sam",
            reason="i-just-dont-like-it",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        )


def test_an_invented_verdict_is_refused():
    """Construction is the gate, so no caller can build one and skip a check."""
    with pytest.raises(LedgerError, match="is not a verdict"):
        Vote(
            fingerprint="v1:00",
            components=components(),
            case="01",
            verdict="maybe",
            voter="sam",
            recorded="2026-08-19T00:00:00+00:00",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
        )


def test_a_correction_is_a_new_event_and_the_old_one_survives(tmp_path):
    """Append-only: history stays reconstructible at any past date."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components(),
            "01",
            "down",
            "sam",
            reason="not-a-threat",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )

    ledger = load_ledger(path)
    assert len(ledger) == 2, "the first vote was overwritten"
    value = fingerprint(components(), version=version_for("stride"))
    assert [vote.verdict for vote in ledger.current()] == ["down"]
    assert [vote.verdict for vote in ledger.for_fingerprint(value)] == ["up", "down"]


def test_the_pool_is_derived_from_the_live_verdicts(tmp_path):
    """Never stored, so it cannot disagree with the ledger it came from."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            components("process:a"),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components("process:b"),
            "01",
            "down",
            "sam",
            reason="too-vague",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components("process:c"),
            "01",
            "down",
            "sam",
            reason="not-a-threat",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )

    pool = {value for value, _ in load_ledger(path).pool()}
    assert fingerprint(components("process:a"), version=version_for("stride")) in pool
    assert (
        fingerprint(components("process:b"), version=version_for("stride")) in pool
    ), "style down left the pool"
    assert (
        fingerprint(components("process:c"), version=version_for("stride")) not in pool
    )


def test_a_retracted_upvote_leaves_the_pool(tmp_path):
    path = tmp_path / "votes"
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    assert load_ledger(path).pool()

    append_vote(
        cast(
            components(),
            "01",
            "down",
            "sam",
            reason="not-a-threat",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    assert not load_ledger(path).pool()


def test_double_voted_findings_are_the_agreement_sample(tmp_path):
    path = tmp_path / "votes"
    append_vote(
        cast(
            components("process:a"),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components("process:a"),
            "01",
            "down",
            "ada",
            reason="not-a-threat",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components("process:b"),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )

    ledger = load_ledger(path)
    assert ledger.double_voted() == (
        (
            fingerprint(components("process:a"), version=version_for("stride")),
            ((("process:a",), ()),),
        ),
    )
    assert ledger.voters() == ("ada", "sam")


def test_a_rekey_needs_no_revote(tmp_path):
    """The property that stops this ledger expiring when the rule changes.

    Cast at version 7 and re-keyed to STRIDE's current version: the components
    were stored, so the new key is a recomputation rather than a re-vote.
    """
    path = tmp_path / "votes"
    append_vote(
        cast(
            replace(components(), identifier="V6.2.1"),
            "01",
            "up",
            "sam",
            version=7,
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    original = load_ledger(path)
    assert original.votes[0].fingerprint.startswith("v7:")

    moved = rekey(original.votes)
    assert [vote.fingerprint for vote in moved] != [
        vote.fingerprint for vote in original.votes
    ]
    assert all(
        vote.fingerprint.startswith(f"v{version_for('stride')}:") for vote in moved
    )
    assert [vote.verdict for vote in moved] == [vote.verdict for vote in original.votes]

    write_all(moved, path)
    assert len(load_ledger(path)) == 1


def test_a_missing_ledger_is_empty_rather_than_an_error(tmp_path):
    """Before the first sitting there are no votes; that is a start, not a fault."""
    ledger = load_ledger(tmp_path / "nothing-here")
    assert len(ledger) == 0
    assert ledger.pool() == frozenset()


def test_a_malformed_row_fails_closed_and_names_its_line(tmp_path):
    """A row nobody can read is worse than a missing one: it counts in a denominator."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    with (path / "sam.jsonl").open("a", encoding="utf-8") as handle:
        handle.write('{"fingerprint": "v1:aa"}\n')

    with pytest.raises(LedgerError, match=r":2: malformed vote"):
        load_ledger(path)


def test_a_row_that_is_not_json_names_its_line(tmp_path):
    path = tmp_path / "votes"
    path.mkdir()
    (path / "sam.jsonl").write_text("not json at all\n", encoding="utf-8")
    with pytest.raises(LedgerError, match=r":1: invalid JSON"):
        load_ledger(path)


def test_blank_lines_are_tolerated(tmp_path):
    path = tmp_path / "votes"
    path.mkdir()
    vote = cast(
        components(),
        "01",
        "up",
        "sam",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        reason=None,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    (path / "sam.jsonl").write_text(
        "\n" + json.dumps(vote.to_json(), sort_keys=True) + "\n\n", encoding="utf-8"
    )
    assert len(load_ledger(path)) == 1


def test_a_row_in_the_wrong_voters_file_fails_closed(tmp_path):
    """The filename is the binding: one voter's history lives in one file."""
    path = tmp_path / "votes"
    path.mkdir()
    vote = cast(
        components(),
        "01",
        "up",
        "ada",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        reason=None,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    (path / "sam.jsonl").write_text(
        json.dumps(vote.to_json(), sort_keys=True) + "\n", encoding="utf-8"
    )
    with pytest.raises(LedgerError, match="one voter's history lives in one file"):
        load_ledger(path)


def test_a_single_file_ledger_is_refused(tmp_path):
    """The one-file shape is dropped, and reading it as empty would eat votes."""
    path = tmp_path / "votes.jsonl"
    vote = cast(
        components(),
        "01",
        "up",
        "sam",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        reason=None,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    path.write_text(json.dumps(vote.to_json(), sort_keys=True) + "\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="not a shape this loader reads"):
        load_ledger(path)


def test_files_load_in_filename_order(tmp_path):
    """Order between voters carries no meaning, so it must at least be stable."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    assert [vote.voter for vote in load_ledger(path)] == ["ada", "sam"]


def test_a_voter_that_is_not_a_login_is_refused():
    """The voter names this voter's file, so a voter must never carry a path."""
    for voter in ("../sam", "sam smith", "sam/", "-sam", "sam--i-am"):
        with pytest.raises(LedgerError, match="is not a GitHub login"):
            cast(
                components(),
                "01",
                "up",
                voter,
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
                reason=None,
                claim_text="",
                config="",
                note="",
                sitting="",
            )


def test_an_empty_ledger_answers_every_question(tmp_path):
    """No branch may assume a vote exists; a first sitting starts here."""
    ledger = Ledger()
    assert ledger.current() == ()
    assert ledger.verdicts_for([]) == {}
    assert ledger.pool() == frozenset()
    assert ledger.voters() == ()
    assert ledger.double_voted() == ()


def test_every_package_keys_its_own_votes(tmp_path):
    """``cast`` takes each package's version from the table, never a default.

    A default is a single rule for a table that holds one row per package. It
    would key an ASVS claim under STRIDE's rule, which reads an action verb an
    ASVS claim does not carry, so every ASVS vote would raise. Checked against
    the registry rather than a fixed pair: a package added to ``VERSION_FOR`` is
    covered here the day it is added.
    """
    from evals.harness.fingerprint import VERSION_FOR

    for framework, version in VERSION_FOR.items():
        recorded = cast(
            _components_for(framework),
            "01-payments-checkout",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )
        assert recorded.fingerprint.startswith(f"v{version}:"), (
            f"{framework} keyed under the wrong rule"
        )


def _components_for(framework):
    """One package's claim components, each satisfying its own version."""
    if framework == "asvs":
        return Components("asvs", "V6", ("process:a",), identifier="6.2.1", scope=CASE)
    return Components("stride", "spoofing", ("process:a",), verb="read", scope=CASE)


def test_a_rekey_moves_each_row_under_its_own_frameworks_rule(tmp_path):
    """One version for the file stopped being a coherent request when the table
    grew its second row: either value raised on the other package's rows."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            _components_for("stride"),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    append_vote(
        cast(
            _components_for("asvs"),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )

    moved = rekey(load_ledger(path).votes)

    assert sorted(vote.fingerprint.split(":")[0] for vote in moved) == sorted(
        [f"v{version_for('stride')}", f"v{version_for('asvs')}"]
    )


def test_two_places_of_one_catalog_unit_share_a_key_and_no_vote():
    """A catalog key holds no place, and the correspondence keeps the places apart.

    Two findings of one requirement at two disjoint places have one
    fingerprint. A vote on the finding at one place answers that finding only.
    """
    here = _components_for("asvs")
    there = replace(here, targets=("store:b",))
    vote = cast(
        here,
        CASE,
        "up",
        "ada",
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        reason=None,
        claim_text="",
        config="",
        note="",
        sitting="",
    )
    version = version_for("asvs")

    assert fingerprint(here, version=version) == fingerprint(there, version=version)
    answered = Ledger([vote]).verdicts_for(
        [
            occurrence("here", vote.fingerprint, here),
            occurrence("there", vote.fingerprint, there),
        ]
    )
    assert answered == {"here": {"ada": vote}}


class TestTheScopeIsTheCase:
    """A row states its system twice, so the two spellings are held together.

    ``case`` is what a reviewer reads and ``components.scope`` is what the key
    is made of. Left to drift, a vote would be filed under one system and
    answer for a finding in another. The scope in the key closes that
    collision, and a drift of the two spellings opens it again.
    """

    def test_cast_stamps_the_scope_from_the_case(self):
        recorded = cast(
            components(scope=""),
            "03-batch-data-pipeline",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )

        assert recorded.components.scope == "03-batch-data-pipeline"

    def test_two_cases_casting_one_place_are_two_findings(self):
        pipeline = cast(
            components(scope=""),
            "03-batch-data-pipeline",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )
        portal = cast(
            components(scope=""),
            "12-overclaiming-portal",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )

        assert pipeline.fingerprint != portal.fingerprint

    def test_a_row_scoped_to_another_case_is_refused(self):
        honest = cast(
            components(scope=""),
            "03-batch-data-pipeline",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )
        elsewhere = replace(honest.components, scope="12-overclaiming-portal")

        with pytest.raises(LedgerError, match="the scope is the case"):
            replace(
                honest,
                components=elsewhere,
                fingerprint=fingerprint(elsewhere, version=version_for("stride")),
            )

    def test_a_row_with_an_empty_scope_is_refused(self):
        """Each supported fingerprint version reads the scope, so a row keyed
        with no scope answers for no finding."""
        honest = cast(
            components(),
            "03-batch-data-pipeline",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )

        with pytest.raises(LedgerError, match="the scope is the case"):
            replace(honest, components=replace(honest.components, scope=""))


class TestTheKeyIsComputedNeverStated:
    """A row arrives from a contributor's pull request, so the ledger
    recomputes its fingerprint.

    If the stored string were taken on the row's word, with `components` --
    the fields the key is made of -- unread, a row could describe one finding
    and key another. Every reader keys on the string: `pool`,
    `_vote_status`, `agreement`. A maintainer cannot catch it by reading: a roster
    edit says `standing = "maintainer"` in a diff, and this says sixteen hex
    characters.
    """

    def test_a_row_whose_key_names_another_finding_is_refused(self):
        mine = _components_for("stride")
        theirs = Components(
            "stride", "tampering", ("store:victim",), verb="alter", scope=CASE
        )
        honest = cast(
            mine,
            "01",
            "down",
            "ada",
            reason="not-a-threat",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            claim_text="",
            config="",
            note="",
            sitting="",
        )

        with pytest.raises(LedgerError, match="computed, never stated"):
            replace(
                honest, fingerprint=fingerprint(theirs, version=version_for("stride"))
            )

    def test_an_honest_row_is_untouched(self):
        recorded = cast(
            _components_for("stride"),
            "01",
            "up",
            "ada",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        )

        assert recorded.fingerprint.startswith(f"v{version_for('stride')}:")

    def test_a_framework_no_rule_keys_is_refused_at_the_row(self):
        """The refusal names the row, not a later re-key over everybody's data
        with a message that names no file and no row."""
        with pytest.raises(LedgerError):
            Vote(
                fingerprint="v2:0000000000000000",
                components=Components(
                    "bogus-pkg", "lane", ("process:a",), verb="read", scope="01"
                ),
                case="01",
                verdict="up",
                voter="ada",
                recorded="2026-09-03T00:00:00+00:00",
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
            )

    def test_a_target_that_is_not_a_string_is_refused_at_the_row(self):
        """A string in place of a list would split per character into ('a','b','c')."""
        with pytest.raises(LedgerError):
            Vote(
                fingerprint="v2:0000000000000000",
                components=Components(
                    "stride", "spoofing", (1, 2), verb="read", scope="01"
                ),
                case="01",
                verdict="up",
                voter="ada",
                recorded="2026-09-03T00:00:00+00:00",
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
            )


class TestTheVoteRecordsWhatItJudged:
    """The fingerprint names the topic; two digests name what was judged.

    The 2026-09-09 audit rewrote every retained case 01 title and explanation to
    assert the opposite of the finding, and no fingerprint moved. So a row that
    stored the key alone could not say whether a person had read what it is now
    attached to. ADR 0029 decided the two values.
    """

    def _vote(self, **kwargs):
        kwargs.setdefault("content", SAMPLE_CONTENT)
        kwargs.setdefault("prose", SAMPLE_PROSE)
        kwargs.setdefault("reason", None)
        for name in ("claim_text", "config", "note", "sitting"):
            kwargs.setdefault(name, "")
        return cast(components(), CASE, "up", "sam", **kwargs)

    def test_a_substance_vote_answers_for_the_argument_it_judged(self):
        vote = self._vote()

        assert vote.answers_for(SAMPLE_CONTENT)
        assert not vote.answers_for(other_content())

    def test_a_style_vote_answers_for_the_words_it_judged(self):
        vote = self._vote()

        assert vote.reviewed_prose(SAMPLE_PROSE)
        assert not vote.reviewed_prose(other_prose())

    def test_the_two_questions_stay_apart(self):
        """A re-argued claim with the same words, and reworded words on the
        same argument. Folding the two would answer both wrong."""
        reargued = self._vote(content=other_content())
        reworded = self._vote(prose=other_prose())

        assert reargued.reviewed_prose(SAMPLE_PROSE)
        assert not reargued.answers_for(SAMPLE_CONTENT)
        assert reworded.answers_for(SAMPLE_CONTENT)
        assert not reworded.reviewed_prose(SAMPLE_PROSE)

    def test_an_empty_digest_reads_live(self):
        """Recording nothing is truthful, and it is what a row with no
        captured claim says (ADR 0029). No row here carries one."""
        vote = self._vote(content="", prose="")

        assert vote.answers_for(other_content())
        assert vote.reviewed_prose(other_prose())

    def test_a_digest_that_is_not_one_is_refused(self):
        with pytest.raises(LedgerError, match="not a 's' digest"):
            self._vote(content="v6:0123456789abcdef")

    def test_the_two_digests_cannot_be_swapped(self):
        """A prose digest in the structural field would read live against every
        claim, and no eye tells one sixteen-character hash from another."""
        with pytest.raises(LedgerError, match="not a 's' digest"):
            self._vote(content=SAMPLE_PROSE)
        with pytest.raises(LedgerError, match="not a 'p' digest"):
            self._vote(prose=SAMPLE_CONTENT)

    def test_they_survive_the_round_trip(self):
        vote = self._vote()
        back = Vote.from_json(vote.to_json())

        assert (back.content, back.prose) == (SAMPLE_CONTENT, SAMPLE_PROSE)

    def test_a_row_without_the_keys_is_refused_rather_than_defaulted(self):
        """No shim: a file with no such keys does not load as though it
        carried them."""
        raw = self._vote().to_json()
        del raw["prose"]

        with pytest.raises(LedgerError, match="malformed vote"):
            Vote.from_json(raw)

    @pytest.mark.parametrize(
        ("field", "value"), [("sitting", ["s1"]), ("voter", 7), ("note", None)]
    )
    def test_a_field_that_is_not_a_string_is_refused_by_name(self, field, value):
        """A list ``sitting`` drops the vote from the queue without a word."""
        raw = {**self._vote().to_json(), field: value}

        with pytest.raises(LedgerError, match=field):
            Vote.from_json(raw)

    def test_a_rekey_leaves_them_alone(self, tmp_path):
        """A version move re-keys the topic. What a person judged is not a key
        and never recomputes."""
        path = tmp_path / "votes"
        append_vote(self._vote(), path)

        moved = rekey(load_ledger(path))

        assert [(vote.content, vote.prose) for vote in moved] == [
            (SAMPLE_CONTENT, SAMPLE_PROSE)
        ]

    def test_a_vote_on_an_earlier_argument_stays_in_the_ledger(self, tmp_path):
        """Nothing here is retired. It keeps its place in the topic's history
        and stays readable."""
        path = tmp_path / "votes"
        append_vote(self._vote(), path)
        ledger = load_ledger(path)

        assert len(ledger.for_fingerprint(ledger.votes[0].fingerprint)) == 1


def test_a_vote_on_a_distinct_mechanism_keeps_the_other_live(tmp_path):
    """Two findings under one fingerprint keep a voter's two answers (ADR 0060).

    A fake server rests on ``encryption_in_transit`` and a fake caller on
    ``authentication``; a vote on one leaves the voter's vote on the other live.
    """
    from dataclasses import replace

    path = tmp_path / "votes"
    server = replace(components(), mechanism=("encryption_in_transit",))
    caller = replace(components(), mechanism=("authentication",))
    for parts, verdict in ((server, "up"), (caller, "down")):
        append_vote(
            cast(
                parts,
                "01",
                verdict,
                "sam",
                reason="not-a-threat" if verdict == "down" else None,
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
                claim_text="",
                config="",
                note="",
                sitting="",
            ),
            path,
        )
    ledger = load_ledger(path)

    assert len(ledger.current()) == 2
    answers = ledger.verdicts_for(
        [_finding("server", server), _finding("caller", caller)]
    )
    assert answers["server"]["sam"].verdict == "up"
    assert answers["caller"]["sam"].verdict == "down"
    # A finding citing both controls merges the two votes, and the later
    # answer holds.
    both = replace(components(), mechanism=("authentication", "encryption_in_transit"))
    assert (
        ledger.verdicts_for([_finding("both", both)])["both"]["sam"].verdict == "down"
    )


def test_a_vote_stored_without_a_mechanism_still_binds(tmp_path):
    """An archived vote carries no mechanism, and an empty set binds by the rule."""
    path = tmp_path / "votes"
    append_vote(
        cast(
            components(),
            "01",
            "up",
            "sam",
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )
    ledger = load_ledger(path)
    finding = replace(components(), mechanism=("authentication",))

    assert ledger.verdicts_for([_finding("f", finding)])


def _two_findings_under_one_key(path, verdicts, voters):
    """Votes on a fake server and a fake caller, which share one fingerprint."""
    from dataclasses import replace

    server = replace(components(), mechanism=("encryption_in_transit",))
    caller = replace(components(), mechanism=("authentication",))
    for parts, verdict, voter in zip((server, caller), verdicts, voters):
        append_vote(
            cast(
                parts,
                "01",
                verdict,
                voter,
                reason="not-a-threat" if verdict == "down" else None,
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
                claim_text="",
                config="",
                note="",
                sitting="",
            ),
            path,
        )
    return load_ledger(path)


def test_the_pool_counts_two_findings_under_one_key_as_two(tmp_path):
    ledger = _two_findings_under_one_key(
        tmp_path / "votes", ("up", "up"), ("sam", "sam")
    )

    assert len(ledger.pool()) == 2


def test_two_voters_on_two_findings_under_one_key_are_no_double_vote(tmp_path):
    """Two people who answered two different findings did not answer one twice."""
    ledger = _two_findings_under_one_key(
        tmp_path / "votes", ("up", "up"), ("sam", "ada")
    )

    assert ledger.double_voted() == ()


def test_a_rekey_preview_finds_the_pool_unmoved_across_a_version(tmp_path, capsys):
    """A version change moves every key and none of the findings the pool holds."""
    import argparse

    from evals.harness.ledger import command_rekey

    path = tmp_path / "votes"
    append_vote(
        cast(
            replace(components(), identifier="V6.2.1"),
            "01",
            "up",
            "sam",
            version=7,
            content=SAMPLE_CONTENT,
            prose=SAMPLE_PROSE,
            reason=None,
            claim_text="",
            config="",
            note="",
            sitting="",
        ),
        path,
    )

    assert command_rekey(argparse.Namespace(ledger=str(path), yes=False)) == 0
    assert "POOL MOVED" not in capsys.readouterr().out


def test_a_rekey_preview_names_a_rule_that_splits_a_finding(tmp_path, capsys):
    """The positive check: version 6 splits two votes that version 7 joins.

    Two votes on one requirement with two verbs are one finding under
    version 7, which reads no verb, and two under STRIDE's version 6, so the
    pool's votes move.
    """
    import argparse

    from evals.harness.ledger import command_rekey

    path = tmp_path / "votes"
    for verb, voter in (("read", "sam"), ("alter", "ada")):
        append_vote(
            cast(
                replace(components(verb=verb), identifier="V6.2.1"),
                "01",
                "up",
                voter,
                version=7,
                content=SAMPLE_CONTENT,
                prose=SAMPLE_PROSE,
                reason=None,
                claim_text="",
                config="",
                note="",
                sitting="",
            ),
            path,
        )

    command_rekey(argparse.Namespace(ledger=str(path), yes=False))
    assert "POOL MOVED: 1 findings before, 2 after" in capsys.readouterr().out


def test_the_pool_groups_each_archived_vote_where_verdicts_for_finds_it():
    """``pool_members`` groups the live votes of one voter through
    ``finding_groups``, and ``verdicts_for`` is the one reader of which vote
    answers a finding. Each member of a pool finding, as a finding, gets an
    answer from a vote of that finding; the archived ledger is put to both."""
    ledger = load_ledger(DEFAULT_LEDGER_PATH)
    live = ledger.current()

    for identity, held in ledger.pool_members().items():
        findings = [
            _finding(str(index), parts, identity[0])
            for index, parts in enumerate(sorted(held, key=repr))
        ]
        answers = ledger.verdicts_for(findings, live)
        for found in findings:
            assert found.label in answers, identity[0]
            assert {v.components for v in answers[found.label].values()} <= held


def _on(mechanism, verdict="up", voter="sam"):
    """One vote at the shared key of ``components()``, with ``mechanism``."""
    return cast(
        replace(components(), mechanism=mechanism),
        CASE,
        verdict,
        voter,
        reason="not-a-threat" if verdict == "down" else None,
        content=SAMPLE_CONTENT,
        prose=SAMPLE_PROSE,
        claim_text="",
        config="",
        note="",
        sitting="",
    )


def _at(label, mechanism):
    return _finding(label, replace(components(), mechanism=mechanism))


class TestWhichFindingAVoteAnswers:
    """Rule 9 of ADR 0183: the correspondence function decides it."""

    def test_no_order_of_the_findings_changes_an_answer(self):
        """Each permutation of the findings gives the same answers and groups."""
        from itertools import permutations

        ledger = Ledger(votes=[_on(("a",)), _on(("b",), "down")])
        findings = [_at("one", ("a",)), _at("two", ("b",)), _at("both", ("a", "b"))]
        results = {
            repr(
                sorted(
                    (label, sorted((voter, v.verdict) for voter, v in held.items()))
                    for label, held in ledger.verdicts_for(order).items()
                )
            )
            for order in permutations(findings)
        }
        # "y" overlaps "x" and "z", and "x" and "z" are distinct: one group in
        # each order.
        groups = {
            frozenset(frozenset(group) for group in finding_groups([list(order)]))
            for order in permutations(
                [_at("x", ("a",)), _at("y", ()), _at("z", ("b",))]
            )
        }

        assert len(results) == 1
        assert results == {repr([("one", [("sam", "up")]), ("two", [("sam", "down")])])}
        assert len(groups) == 1

    def test_an_ambiguous_finding_gets_no_vote(self):
        """Two votes and two findings tie on each pair, so no vote answers."""
        ledger = Ledger(votes=[_on(("a",)), _on(("b",))])

        assert (
            ledger.verdicts_for([_at("one", ("a", "b")), _at("two", ("a", "b"))]) == {}
        )

    def test_the_later_vote_of_one_voter_answers_after_a_correction(self):
        ledger = Ledger(votes=[_on(()), _on(("authentication",), "down")])

        assert [vote.verdict for vote in ledger.current()] == ["down"]
        assert ledger.verdicts_for([_at("f", ())])["f"]["sam"].verdict == "down"

    def test_a_vote_answers_each_finding_of_a_split(self):
        ledger = Ledger(votes=[_on(())])
        answers = ledger.verdicts_for(
            [
                _at("caller", ("authentication",)),
                _at("server", ("encryption_in_transit",)),
            ]
        )

        assert set(answers) == {"caller", "server"}

    def test_the_vote_of_one_voter_never_takes_a_finding_from_another(self):
        """A closer vote of Ada leaves Sam's vote on the finding."""
        ledger = Ledger(votes=[_on(("a",), voter="ada"), _on((), voter="sam")])

        assert set(ledger.verdicts_for([_at("f", ("a",))])["f"]) == {"ada", "sam"}

    def test_two_voters_on_one_finding_are_one_pool_finding_and_a_double_vote(self):
        ledger = Ledger(votes=[_on(("a",), voter="ada"), _on(("a",), voter="sam")])

        assert len(ledger.pool()) == 1
        assert len(ledger.double_voted()) == 1

    def test_an_ambiguous_correspondence_between_voters_joins_nothing(self):
        """Sam's two votes and Ada's two votes tie on each pair.

        Ada's two votes cite two sibling flows, so they are distinct from each
        other, and each overlaps both of Sam's controls.
        """
        ledger = Ledger(
            votes=[
                _on(("a",)),
                _on(("b",)),
                _on(("a", "b", "flow:one"), voter="ada"),
                _on(("a", "b", "flow:two"), voter="ada"),
            ]
        )
        pool: frozenset[FindingIdentity] = ledger.pool()

        assert len(ledger.current()) == 4
        assert len(pool) == 4
        assert ledger.double_voted() == ()
