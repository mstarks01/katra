"""The Critic's round as a value: the first pass, the merge and the outcome.

The round decides each behaviour here, so the tests ask the round, and nothing
here parks or routes.
"""

from __future__ import annotations

import asyncio
import json
from typing import get_args

import pytest

from evals.harness.paths import REPO_ROOT
from katra import critic
from katra.claims import (
    AnalysisMarks,
    ProposedVerdict,
    Ruling,
    UnknownRef,
    UnverifiedGround,
)
from katra.critic import CriticOutputError
from katra.critic_round import (
    MAX_CRITIC_BATCHES,
    REVIEW_ARTIFACTS,
    Accepted,
    CriticBatchLimit,
    CriticRound,
    Failed,
    FirstPass,
    Reask,
    ReaskArtifact,
    critic_request,
    rulings_of,
)
from katra.frameworks import PACKAGES, schemas_for
from katra.graph_api import RecordGraph
from katra.graph_state import (
    FRAMEWORK_RENDERED_ARTIFACTS,
    STATE_BOUNDARY_CROSSINGS,
    STATE_INPUT_TEXT,
    STATE_SYSTEM_MODEL,
    FrameworkNodes,
)
from katra.markdown_loader import MarkdownLoader
from tests.factories import asvs_draft, sample_draft, sample_ruling, valid_model

NO_MARKS = AnalysisMarks()


def emitted(*rulings) -> list[dict]:
    """A critic's emission, as the node's ``claims`` list holds it."""
    return [ruling.model_dump(mode="json") for ruling in rulings]


def round_over(*drafts, marks: AnalysisMarks = NO_MARKS) -> CriticRound:
    return CriticRound.of(
        "stride",
        RecordGraph.of_projected(valid_model(), None),
        list(drafts),
        marks,
        quotes_checked=True,
        ruled_in=(),
    )


def two_drafts():
    return [sample_draft("S-01"), sample_draft("T-01", category="tampering")]


def revised(drafts, *rulings) -> Reask:
    """The first look over ``rulings``, which must not reconcile."""
    outcome = round_over(*drafts).first(emitted(*rulings))
    assert isinstance(outcome, Reask)
    return outcome


def second_look(drafts, first: FirstPass, *rulings):
    """The re-ask returned: merge it onto the first pass and rule on the set."""
    critic_round = round_over(*drafts)
    merged, drift = critic_round.merge(first, emitted(*rulings))
    return merged, drift, critic_round.outcome(merged)


def verdicts(merged) -> dict[str, str]:
    return {
        ruling["id"]: ProposedVerdict.model_validate(ruling["verdict"]).status
        for ruling in merged
    }


class TestTheFirstLook:
    """The check and the re-ask view come out of one call, over one set."""

    def test_a_pass_that_reconciles_is_accepted_with_its_claims(self):
        outcome = round_over(sample_draft("S-01")).first(emitted(sample_ruling("S-01")))

        assert isinstance(outcome, Accepted)
        assert outcome.count == 1
        assert [claim.id for claim in outcome.claims] == ["S-01"]
        assert outcome.rejected == []

    def test_a_dropped_ruling_revises_and_names_what_the_re_ask_may_change(self):
        outcome = revised(two_drafts(), sample_ruling("S-01"))

        assert outcome.messages
        assert outcome.first.repairable == ["T-01"]
        assert [ruling["id"] for ruling in outcome.first.rulings] == ["S-01"]

    def test_the_roster_is_every_drafted_id_and_the_view_is_not(self):
        """The re-ask reproduces rulings, not drafts: an ID carries the whole
        of a claim it need not read, so only the drafts a structural fix cannot
        be made without reading travel in full."""
        outcome = revised(two_drafts(), sample_ruling("S-01"))

        assert outcome.roster == ["S-01", "T-01"]
        assert [draft["id"] for draft in outcome.unreconciled] == ["T-01"]

    def test_every_draft_the_view_carries_is_one_a_message_names(self):
        outcome = revised(two_drafts())

        shown = {draft["id"] for draft in outcome.unreconciled}
        assert shown
        for draft_id in shown:
            assert any(draft_id in message for message in outcome.messages), (
                f"{draft_id} travels in full but no message says why"
            )

    def test_the_re_ask_reads_the_marks_the_first_pass_read(self):
        """Both passes get both mark kinds, so a critic told once that a quote
        was not found does not read the same quote clean on the second look."""
        marks = AnalysisMarks(
            unverified_grounds=[
                UnverifiedGround(
                    claim_id="T-01",
                    text="a quote",
                    source_label="System description",
                    reason="not in the source",
                )
            ]
        )
        critic_round = round_over(*two_drafts(), marks=marks)

        (first_pass,) = [row for row in critic_round.view() if row["id"] == "T-01"]
        outcome = critic_round.first(emitted(sample_ruling("S-01")))

        assert isinstance(outcome, Reask)
        assert first_pass["unverified_quotes"]
        assert outcome.unreconciled == [first_pass]

    def test_the_view_is_the_critic_views_over_the_rounds_marks(self):
        drafts = two_drafts()

        assert round_over(*drafts).view() == critic.critic_view(
            drafts,
            only=None,
            repaired=(),
            unverified=(),
            graph=RecordGraph.of_projected(valid_model(), None),
        )


class TestTheSecondLook:
    def test_a_re_ask_may_change_only_the_rulings_the_problems_named(self):
        """The retry prompt says to carry every other ruling across byte-identical,
        and the merge enforces it against the first pass. A re-ask that repairs
        the dropped draft and also flips a confirmed ruling to rejected keeps the
        first ruling, and the drift is recorded exactly once (#659)."""
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first
        flipped = sample_ruling(
            "S-01",
            verdict=ProposedVerdict(reason="re-decided", rejected_because="reasoning"),
        )

        merged, drift, outcome = second_look(
            drafts, first, flipped, sample_ruling("T-01")
        )

        assert isinstance(outcome, Accepted)
        assert verdicts(merged) == {"S-01": "confirmed", "T-01": "confirmed"}
        assert [(mark.claim_id, mark.kind) for mark in drift] == [
            ("S-01", "unbriefed-change")
        ]

    def test_a_re_ask_that_repairs_only_what_was_named_leaves_no_drift(self):
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first

        _, drift, outcome = second_look(
            drafts, first, sample_ruling("S-01"), sample_ruling("T-01")
        )

        assert isinstance(outcome, Accepted)
        assert drift == []

    def test_a_re_ask_that_returns_only_the_named_rulings_reconciles(self):
        """#1476: the re-ask returns the rulings the problems name, and the merge
        keeps the first pass's for every other draft, so the set is whole again."""
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first

        merged, drift, outcome = second_look(drafts, first, sample_ruling("T-01"))

        assert isinstance(outcome, Accepted)
        assert verdicts(merged) == {"S-01": "confirmed", "T-01": "confirmed"}
        assert drift == []

    def test_an_empty_re_ask_still_fails_the_second_look(self):
        """#1476: an empty return repairs nothing, so the named draft stays dropped."""
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first

        _, _, outcome = second_look(drafts, first)

        assert isinstance(outcome, Failed)
        assert any("T-01" in message for message in outcome.messages)
        with pytest.raises(CriticOutputError, match="dropped draft 'T-01'"):
            raise outcome.error

    def test_a_re_ask_that_respells_a_ruling_is_not_drift(self):
        """A provider may spell one ruling two ways across two calls: an optional
        key present as ``null`` in one pass and absent in the next. The merge
        compares the ruling model's own spelling, so a respelling is not a change
        and earns no mark."""
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first
        sparse = sample_ruling("S-01").model_dump(mode="json", exclude_defaults=True)
        assert sparse != sample_ruling("S-01").model_dump(mode="json")
        critic_round = round_over(*drafts)

        merged, drift = critic_round.merge(
            first, [sparse, sample_ruling("T-01").model_dump(mode="json")]
        )

        assert isinstance(critic_round.outcome(merged), Accepted)
        assert drift == []

    def test_an_invented_ruling_in_the_re_ask_is_dropped_with_a_mark(self):
        """Code drops a ruling on an ID nobody drafted, on the second look as on
        the first (#2360)."""
        drafts = two_drafts()
        first = revised(drafts, sample_ruling("S-01")).first

        _, _, outcome = second_look(
            drafts,
            first,
            sample_ruling("S-01"),
            sample_ruling("T-01"),
            sample_ruling("X-99"),
        )

        assert isinstance(outcome, Accepted)
        assert [(mark.kind, mark.claim_id) for mark in outcome.settled] == [
            ("invented", "X-99")
        ]

    def test_a_duplicated_id_is_the_re_asks_to_repair(self):
        """A duplicate ID names no draft to read, but it is the re-ask's to fix, so
        the merge takes the re-ask's ruling for it rather than the first pass's pair."""
        drafts = [sample_draft("S-01")]
        revision = revised(
            drafts, sample_ruling("S-01"), sample_ruling("S-01", confidence="low")
        )
        assert revision.first.repairable == ["S-01"]
        assert revision.unreconciled == []

        merged, _, outcome = second_look(drafts, revision.first, sample_ruling("S-01"))

        assert isinstance(outcome, Accepted)
        assert [ruling["id"] for ruling in merged] == ["S-01"]


class TestTheOutcome:
    def test_an_unresolved_unknown_fails_naming_the_claim(self):
        ruling = sample_ruling(
            "S-01",
            verdict=ProposedVerdict(
                reason="encryption unstated",
                related_unknowns=[UnknownRef(element_id="store:ghost", attribute="x")],
            ),
        )

        outcome = round_over(sample_draft("S-01")).outcome(emitted(ruling))

        assert isinstance(outcome, Failed)
        assert [problem.claim_id for problem in outcome.problems] == ["S-01"]
        assert "store:ghost" in str(outcome.error)

    def test_an_empty_round_reconciles(self):
        """A framework that drafted nothing, ruled on by nobody, assembles empty."""
        outcome = round_over().outcome([])

        assert outcome == Accepted(claims=[], rejected=[])

    def test_the_rulings_are_read_as_the_packages_own(self):
        """``frameworks/stride/critic.md`` asks for a ``confidence`` the neutral
        ruling forbids, so the round parses with the package's own type."""
        (ruling,) = rulings_of(emitted(sample_ruling("S-01")), schemas_for("stride"))

        assert type(ruling) is type(sample_ruling("S-01"))


class TestTheRequest:
    """The request a critic node sends, rendered off the graph."""

    @pytest.fixture
    def shared(self) -> dict[str, str]:
        return {
            STATE_SYSTEM_MODEL: "THE MODEL",
            STATE_BOUNDARY_CROSSINGS: "THE CROSSINGS",
            STATE_INPUT_TEXT: "THE SOURCES",
        }

    def test_the_instruction_carries_the_shared_keys_and_the_view(self, shared):
        drafts = two_drafts()

        ((instruction, turn),) = asyncio.run(
            critic_request(
                MarkdownLoader(REPO_ROOT / "frameworks" / "stride"),
                MarkdownLoader(REPO_ROOT / "prompts"),
                FrameworkNodes("stride"),
                shared,
                round_over(*drafts),
            )
        )

        for text in shared.values():
            assert text in instruction
        assert instruction.count('"id": "S-01"') == 1
        assert instruction.count('"id": "T-01"') == 1
        assert "{" not in instruction.split("## Procedure")[0].split("```")[-1]
        assert turn.role == "user"
        assert json.loads(turn.parts[0].text) == round_over(*drafts).summary()
        assert len(turn.parts) == 1, "a critic reads no closing"

    def test_the_summary_is_the_critics_user_turn(self):
        marks = AnalysisMarks(
            unverified_grounds=[
                UnverifiedGround(
                    claim_id="S-01",
                    text="a quote",
                    source_label="System description",
                    reason="r",
                )
            ]
        )

        assert round_over(sample_draft("S-01"), marks=marks).summary() == {
            "framework": "stride",
            "draft_count": 1,
            "unverified_count": 1,
            "unresolved_mention_count": 0,
        }


def test_the_re_ask_artifacts_are_the_rendered_review_keys_but_the_view():
    """``Reask.rendered_artifacts`` renders each key the re-ask prompt reads, and no
    other.

    The first pass's ``draft_view`` is the one review key a re-ask does not
    render. So the three spellings of the set are held together here.
    """
    reask = set(get_args(ReaskArtifact))

    assert reask == set(REVIEW_ARTIFACTS.values()) - {"draft_view"}
    assert reask == set(FRAMEWORK_RENDERED_ARTIFACTS) - {"draft_view"}


def test_the_round_holds_the_rulings_to_the_units_its_rule_applies():
    """The round passes ``ruled_in`` to the check, so the graph re-asks (#2358)."""
    draft = asvs_draft()
    round_ = CriticRound.of(
        "asvs",
        RecordGraph.of_projected(valid_model(), None),
        [draft],
        AnalysisMarks(),
        quotes_checked=True,
        ruled_in={"V6.2.1"},
    )
    ruling = Ruling(
        id=draft.id,
        verdict=ProposedVerdict(rejected_because="evidence", reason="no passwords"),
    )

    outcome = round_.first([ruling.model_dump(mode="json")])

    assert isinstance(outcome, Reask)
    assert [problem.claim_id for problem in outcome.problems] == [draft.id]


#: The STRIDE batch size, which ``round_over`` rounds use.
SIZE = PACKAGES["stride"].critic_batch_size


def many_drafts(count: int):
    return [sample_draft(f"S-{number:02d}") for number in range(1, count + 1)]


class TestTheBatches:
    """The round cut into batches of the fixed count, and the answers joined."""

    def test_no_drafts_make_no_batch(self):
        assert round_over().batches() == []

    def test_the_batches_hold_the_drafts_in_order_at_the_fixed_count(self):
        drafts = many_drafts(2 * SIZE + 1)

        batches = round_over(*drafts).batches()

        assert [len(batch.drafts) for batch in batches] == [
            SIZE,
            SIZE,
            1,
        ]
        assert [d for batch in batches for d in batch.drafts] == drafts

    def test_a_batch_keeps_the_marks_and_counts_only_its_own(self):
        marks = AnalysisMarks(
            unverified_grounds=[
                UnverifiedGround(
                    claim_id="S-01",
                    text="a quote",
                    source_label="System description",
                    reason="not in the source",
                )
            ]
        )
        first, second = round_over(*many_drafts(SIZE + 1), marks=marks).batches()

        assert first.marks == second.marks == marks
        assert first.summary()["unverified_count"] == 1
        assert second.summary()["unverified_count"] == 0
        assert second.summary()["draft_count"] == 1

    def test_the_answers_join_in_batch_order(self):
        drafts = many_drafts(SIZE + 1)
        last = drafts[-1].id
        answers = [
            emitted(*(sample_ruling(d.id) for d in reversed(drafts[:-1]))),
            emitted(sample_ruling(last)),
        ]

        rulings, strays = round_over(*drafts).joined(answers)

        assert [r["id"] for r in rulings] == [
            *(d.id for d in reversed(drafts[:-1])),
            last,
        ]
        assert strays == []

    def test_a_ruling_on_another_batch_s_draft_is_dropped_and_an_unknown_id_stays(
        self,
    ):
        """A ruling on an ID no batch holds is left for ``settle_in_code``."""
        drafts = many_drafts(SIZE + 1)
        last = drafts[-1].id
        answers = [
            emitted(sample_ruling(last), sample_ruling("X-99")),
            emitted(sample_ruling(last)),
        ]

        rulings, strays = round_over(*drafts).joined(answers)

        assert [r["id"] for r in rulings] == ["X-99", last]
        assert [(m.kind, m.claim_id) for m in strays] == [("invented", last)]

    def test_an_answer_for_each_batch_is_required(self):
        with pytest.raises(ValueError, match="2 critic answers for 1 batches"):
            round_over(*many_drafts(2)).joined([[], []])

    def test_a_re_ask_cut_to_a_batch_holds_that_batch_alone(self):
        drafts = many_drafts(SIZE + 1)
        critic_round = round_over(*drafts)
        first, second = critic_round.batches()
        ruled = [sample_ruling(d.id) for d in drafts if d.id != "S-02"]
        reask = critic_round.first(emitted(*ruled))
        assert isinstance(reask, Reask)

        part = reask.within({d.id for d in first.drafts})
        rest = reask.within({d.id for d in second.drafts})

        assert [p.claim_id for p in part.problems] == ["S-02"]
        assert part.roster == [d.id for d in first.drafts]
        assert [view["id"] for view in part.unreconciled] == ["S-02"]
        assert "S-11" not in part.rendered_artifacts["previous_review"]
        assert rest.problems == []
        assert rest.roster == [drafts[-1].id]

    def test_a_ruling_on_an_id_no_lane_drafted_reaches_each_part(self):
        """It belongs to no batch, so each re-ask call sees what it returned."""
        drafts = many_drafts(SIZE + 1)
        critic_round = round_over(*drafts)
        ruled = [sample_ruling(d.id) for d in drafts if d.id not in ("S-02", "S-11")]
        reask = critic_round.first(emitted(*ruled, sample_ruling("S-1")))
        assert isinstance(reask, Reask)

        for batch in critic_round.batches():
            part = reask.within({d.id for d in batch.drafts})
            assert "S-1" in [ruling["id"] for ruling in part.emitted]


def test_each_package_sets_a_critic_batch_size():
    """The member has no default, so a package that sets none does not build."""
    from katra.frameworks import PACKAGES, FrameworkPackage

    assert "critic_batch_size" in FrameworkPackage.__dataclass_fields__
    assert all(package.critic_batch_size >= 1 for package in PACKAGES.values())


@pytest.mark.parametrize("size", [0, -1])
def test_a_package_with_a_batch_size_below_one_does_not_build(size):
    from dataclasses import replace

    from katra.frameworks import PACKAGES, FrameworkPackageError

    with pytest.raises(FrameworkPackageError, match="critic batch size"):
        replace(PACKAGES["stride"], critic_batch_size=size)


def test_a_round_over_its_batch_limit_names_the_framework_node_and_count():
    drafts = many_drafts(SIZE * MAX_CRITIC_BATCHES + 1)

    round_over(*drafts[:-1]).check_batch_limit("critic_stride")
    with pytest.raises(CriticBatchLimit) as caught:
        round_over(*drafts).check_batch_limit("critic_stride")

    assert (caught.value.framework, caught.value.node, caught.value.draft_count) == (
        "stride",
        "critic_stride",
        len(drafts),
    )


def test_the_reservation_counts_each_call_the_batch_limit_admits():
    """The two readers of the limit agree: the reservation counts as many
    critic and re-ask calls as the refusal admits."""
    from katra import budgets
    from katra.frameworks import PACKAGES, lane_calls
    from katra.report import FrameworkSelection

    calls = budgets.llm_calls_for([FrameworkSelection(name="stride")], 1, 1)
    stride = PACKAGES["stride"]
    lanes = len(stride.lanes) * lane_calls(stride)
    assert calls == 1 + 1 + budgets._REPAIR_CALLS + lanes + 2 * MAX_CRITIC_BATCHES
