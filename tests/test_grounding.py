"""The pinned quote-verification ladder.

Each rung is a policy decision, so each has a test naming what it forgives and
one naming what it still refuses. The two cases at the bottom are the real
ones: the corpus's single true rejection, and the transcript probe's — both the
same failure mode, an unmarked elision stitched into a sentence the source never
contains.
"""

import random
import time
from collections import Counter
from difflib import SequenceMatcher
from timeit import timeit
from typing import Self

import pytest

from katra import grounding
from katra.grounding import (
    MAX_REPAIR_QUOTE_CHARS,
    REPAIR_THRESHOLD,
    folded_fragments,
    fragments,
    index_source,
    lands_on,
    locate_quote,
    match_normalized,
    meaning_moved,
    normalize,
    placements,
    prepare_source,
    repair_deadline,
    repair_prepared,
    verify_quote,
)

# Hard-wrapped at ~72 characters, the way the corpus sources are. This is what
# makes the whitespace rung carry the entire result: a quote of two consecutive
# words routinely straddles a newline the submitter never sees.
SOURCE = (
    "The ledger service talks to the accounts database with a single\n"
    "shared password out of an environment variable, and that account\n"
    "has full read/write on every table. We rebuild `main` by hand when\n"
    "a deploy goes wrong.\n"
)


class TestWhatTheLadderForgives:
    def test_a_quote_straddling_a_hard_wrap(self):
        """The rung that took 78.2% false rejections to 1.0%."""
        assert verify_quote("with a single shared password", SOURCE)

    def test_smart_quotes_and_dashes_folded_to_ascii(self):
        assert verify_quote("read/write on every table", SOURCE.replace("/", "／"))

    def test_case_is_folded(self):
        assert verify_quote("FULL READ/WRITE ON EVERY TABLE", SOURCE)

    def test_a_dropped_markdown_marker(self):
        """The model dropped a marker the renderer would have dropped too."""
        assert verify_quote("We rebuild main by hand", SOURCE)

    def test_an_elision_marked_with_an_ellipsis(self):
        assert verify_quote("a single shared password … on every table", SOURCE)

    def test_the_three_dot_spelling_of_an_elision(self):
        assert verify_quote("a single shared password ... on every table", SOURCE)


class TestWhatTheLadderStillRefuses:
    def test_an_unmarked_elision_stitched_into_a_new_sentence(self):
        """The one true rejection in 206 measured excerpts.

        Every fragment is present; the *sentence* is manufactured. Requiring
        the marker is what makes the difference detectable.
        """
        assert not verify_quote("a single shared password on every table", SOURCE)

    def test_fragments_out_of_order(self):
        """`…` means "and then", so a reordered pair is not a cut."""
        assert not verify_quote("on every table … a single shared password", SOURCE)

    def test_a_word_the_source_does_not_contain(self):
        assert not verify_quote("a single rotated password", SOURCE)

    def test_punctuation_is_not_blind(self):
        """Refused deliberately: it recovers nothing the markdown rung does not."""
        assert not verify_quote("read write on every table", SOURCE)

    @pytest.mark.parametrize("quote", ["", "   ", "…", "...", " … "])
    def test_a_quote_that_normalizes_away_matches_nothing(self, quote):
        """Otherwise the empty string would be the universal citation."""
        assert not verify_quote(quote, SOURCE)


class TestTheTranscriptShape:
    """Constructed from the measured export shape: ``Speaker: text``, CRLF."""

    TRANSCRIPT = (
        "Priya: we never got round to the MFA piece.\r\n"
        "Sam: so it's just the password today?\r\n"
        "Priya: just the password, yes.\r\n"
    )

    def test_a_quote_within_one_turn(self):
        assert verify_quote("we never got round to the MFA piece", self.TRANSCRIPT)

    def test_a_quote_across_adjoining_turns_keeping_the_labels(self):
        assert verify_quote(
            "Sam: so it's just the password today? Priya: just the password, yes.",
            self.TRANSCRIPT,
        )

    def test_a_quote_that_silently_drops_a_speaker_label(self):
        """Two turns welded into one utterance nobody spoke. Correctly rejected."""
        assert not verify_quote(
            "so it's just the password today? just the password, yes.",
            self.TRANSCRIPT,
        )


def test_normalization_is_applied_to_both_sides():
    """A rung applied to one side compares two dialects of the same string."""
    assert normalize("  The   `LEDGER`  service ") == "the ledger service"


@pytest.fixture
def scan_work(monkeypatch):
    """The windows the repair scan checks and the comparisons it makes.

    The scan calls ``quick_ratio`` once for each window that it checks and
    ``ratio`` once for each window that the prune keeps. The window that makes
    the budget negative stops the scan before its check, so ``windows`` counts
    the checked windows. Neither count depends on the speed of the machine.
    """
    work = Counter()

    class CountedMatcher(SequenceMatcher):
        def quick_ratio(self):
            work["windows"] += 1
            return super().quick_ratio()

        def ratio(self):
            work["comparisons"] += 1
            return super().ratio()

    monkeypatch.setattr(grounding, "SequenceMatcher", CountedMatcher)
    return work


class TestTheRepairRung:
    """Runs after the ladder refused; hands back the source's own words."""

    def test_a_tidied_quote_is_replaced_by_the_span_it_came_from(self):
        """A changed preposition. The span returned is the submitter's, and the
        ladder accepts it without help."""
        repair = repair_prepared(
            "a single shared password from an environment variable",
            prepare_source(SOURCE),
            deadline=repair_deadline(),
        )

        assert repair is not None
        assert repair.span == "a single shared password out of an environment variable,"
        assert repair.similarity >= REPAIR_THRESHOLD
        assert repair.complete
        assert verify_quote(repair.span, SOURCE)

    def test_a_dropped_word_is_repaired(self):
        """Six characters on forty-six are inside the threshold. The same drop
        on a quote half as long is not — a short quote has less slack."""
        repair = repair_prepared(
            "and that account has full read/write on table",
            prepare_source(SOURCE),
            deadline=repair_deadline(),
        )
        assert repair is not None
        assert repair[0] == "and that account has full read/write on every table."
        assert (
            repair_prepared(
                "has full read/write on table",
                prepare_source(SOURCE),
                deadline=repair_deadline(),
            )
            is None
        )

    def test_the_stitched_sentence_is_still_refused(self):
        """The corpus's one true fabrication. Every fragment is present, and
        the span it was cut from is thirteen words longer than the quote, so
        no candidate window comes near it."""
        assert (
            repair_prepared(
                "a single shared password on every table",
                prepare_source(SOURCE),
                deadline=repair_deadline(),
            )
            is None
        )

    def test_a_quote_marking_a_cut_is_not_repaired(self):
        """Each fragment is its own span; one nearest window for the whole is a
        span the quote never claimed."""
        assert (
            repair_prepared(
                "a single shared … every tables",
                prepare_source(SOURCE),
                deadline=repair_deadline(),
            )
            is None
        )

    def test_a_different_sentence_is_refused(self):
        assert (
            repair_prepared(
                "the accounts database is encrypted at rest",
                prepare_source(SOURCE),
                deadline=repair_deadline(),
            )
            is None
        )

    def test_an_empty_quote_is_refused(self):
        assert (
            repair_prepared("   ", prepare_source(SOURCE), deadline=repair_deadline())
            is None
        )

    def test_a_scan_over_the_bound_stops_rather_than_running(
        self, monkeypatch, scan_work
    ):
        """Both terms come from the submitted text, so the rung's cost is the
        submitter's to set unless something bounds it.

        The quote shares its character multiset with every window and matches
        none of them, so `quick_ratio` prunes nothing and each window pays the
        full comparison. Nothing reaches the threshold, so the answer is the
        one the threshold already gives and the caller leaves the quote
        unverified. The budget here buys exactly five windows, so the scan
        checks and compares five windows and stops before the sixth. A scan
        that charges no comparison compares many more windows.

        The quote must not be a span of the source. The source's own words
        reversed are, for a repeated word, the source's own text, so the scan
        would find an exact match and the test would pass only because the
        budget throws that match away.
        """
        width = 40
        span = " ".join(["word"] * width)
        quote = " ".join(["dorw"] * width)
        window = grounding._PRUNE_COST * len(span) + grounding._COMPARE_COST * len(
            span
        ) * len(normalize(quote))
        monkeypatch.setattr(grounding, "MAX_REPAIR_WORK", 5 * window)

        assert (
            repair_prepared(
                quote,
                prepare_source(" ".join(["word"] * 1000)),
                deadline=repair_deadline(),
            )
            is None
        )
        assert scan_work == {"windows": 5, "comparisons": 5}

    def test_the_deadline_not_the_budget_stops_an_inverted_phase(
        self, monkeypatch, scan_work
    ):
        """Every window of an inverted phase passes the prune, and `difflib`
        recurses on each comparison. One comparison costs about 0.43 s of CPU,
        and the budget charges it like a legitimate comparison of the same size
        that costs 1.5 to 2.3 ms.

        The comparisons here return at once, and the scan has no deadline, so
        the count is what the shipped budget admits. At the measured cost,
        those comparisons take far longer than
        :data:`~katra.grounding._REPAIR_DEADLINE_SECONDS`, so the deadline
        stops the real scan. The test fails if the weights or the budget change
        so that the budget stops this shape first, and then the comments on
        those constants must change too.
        """
        seconds_per_comparison = 0.43
        shipped_deadline = grounding._REPAIR_DEADLINE_SECONDS
        monkeypatch.setattr(SequenceMatcher, "ratio", lambda self: 0.0)
        monkeypatch.setattr(grounding, "_REPAIR_DEADLINE_SECONDS", 3600.0)

        assert (
            repair_prepared(
                " ".join(["ab"] * 133),
                prepare_source(" ".join(["ba"] * 2000)),
                deadline=time.thread_time() + 3600,
            )
            is None
        )
        admitted_seconds = scan_work["comparisons"] * seconds_per_comparison
        assert admitted_seconds > shipped_deadline

    def test_the_bound_leaves_a_median_quote_on_the_largest_source(self):
        """100 KiB of ordinary prose is around 15,000 words, and the corpus
        median quote is 80 characters. The bound has to clear that pair and
        still repair it, or it has turned the rung off rather than bounded it.

        Asked of the rung rather than of the arithmetic. Two predictive metrics
        in a row read the cost of a scan off its inputs and got the order wrong
        -- English prose at 288M metric ran in 0.39 s while a repetitive source
        at 112M ran in 5.95 s -- because what costs the time is how many windows
        survive `quick_ratio`, which no function of the lengths can see.
        """
        source = " ".join(f"the {n} quick brown foxes jumped" for n in range(2500))
        quote = source[9000:9080].strip()

        assert (
            repair_prepared(
                quote.replace("quick", "quikc"),
                prepare_source(source),
                deadline=repair_deadline(),
            )
            is not None
        )

    @pytest.mark.parametrize(
        "kind", ["transposition", "dropped word", "removed punctuation"]
    )
    def test_every_error_the_rung_exists_for_is_still_repaired(self, kind):
        """Three mutations, because one of them alone can hide a regression.

        `autojunk=True` is not the bound. It drops elements appearing in more
        than 1% of a sequence of 200 or more, so on a quote past that length a
        match can only anchor on a rare character. Measured with it, a
        transposition keeps an anchor and loses 0.0% of repairs; a stripped
        comma does not and loses 12.4%. A test with only a transposition
        measures the one mutation that change cannot break.

        `REPAIR_THRESHOLD`'s own docstring names the errors this rung is for:
        a dropped article, a changed preposition, a tidied plural.
        """
        source = " ".join(
            f"the {n} quick, brown foxes jumped over a lazy dog." for n in range(60)
        )
        words = source.split()
        true = " ".join(words[100:140])
        if kind == "transposition":
            quote = true.replace("quick", "quikc", 1)
        elif kind == "dropped word":
            quote = " ".join(words[100:120] + words[121:140])
        else:
            quote = true.replace(",", "").replace(".", "")

        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair[1] >= REPAIR_THRESHOLD

    def test_a_quote_too_long_to_bound_is_refused_rather_than_run(self, scan_work):
        """The bound that works: a cap on the input.

        With `autojunk` off, `SequenceMatcher` recurses on every match it finds,
        and a quote whose phase is inverted against the source makes that cubic.
        A single `difflib` comparison of two 1,000-character strings measured
        6.44 seconds on an inverted phase, and the rung ran 38 seconds on a
        source a hundredth of the size ceiling. No statistic computable from the
        inputs predicts that: the closest candidate was wrong by 200x. A bound
        that counts comparisons does not help either, because the first
        comparison already goes over it. So the input is capped instead, and
        the worst single call is measured: 0.166 s at 300 characters, 0.400 s
        at 400. The quote below is refused before the scan checks one window.

        `MAX_GROUNDS_PER_CLAIM` is 60, and `graph.py` names
        `MAX_REPAIR_SECONDS_PER_BODY` as the reason that a node body stays
        short.

        It costs nothing real. Across 784 spans of all 13 corpus sources the
        normalized quote length runs to a maximum of 305.
        """
        quote = " ".join(["ab"] * 333)
        source = " ".join(["ba"] * 341)

        assert len(quote) > MAX_REPAIR_QUOTE_CHARS
        assert (
            repair_prepared(quote, prepare_source(source), deadline=repair_deadline())
            is None
        )
        assert scan_work == {}

    def test_a_pruned_window_is_charged_for_the_work_it_took_to_prune(
        self, monkeypatch, scan_work
    ):
        """The input that reads zero on a budget charging only survivors.

        `quick_ratio` prunes every window of ordinary English, so a budget that
        charges only the comparisons it does not prune never charges at all.
        The join and the prune are each linear in the span and run on every
        window, so a 333-word quote against a source at the shipped size
        ceiling ran 8.4 seconds having spent 0 of 50,000,000 units.

        The prune refuses each window below, and the budget here buys exactly
        seven of them. The scan prunes seven windows and stops before the
        eighth. A scan that charges only survivors prunes every window of the
        source.
        """
        quote = " ".join(["ab"] * 133)
        span = " ".join(["lazy"] * 133)
        monkeypatch.setattr(
            grounding, "MAX_REPAIR_WORK", 7 * grounding._PRUNE_COST * len(span)
        )

        assert (
            repair_prepared(
                quote,
                prepare_source(" ".join(["lazy"] * 1000)),
                deadline=repair_deadline(),
            )
            is None
        )
        assert scan_work == {"windows": 7}

    def test_a_truncated_scan_returns_the_match_it_already_found(self):
        """The budget bounds the time; it does not throw away the answer.

        A median quote on a source at the size ceiling finds its match after
        about 6,000 units and then needs 113,000,000 more to finish ranking
        every remaining window. Answering `None` there uses the whole budget
        and gains nothing, and it turns the rung off for exactly the largest
        source it is meant to serve.
        """
        source = " ".join(
            f"the {n} quick brown foxes jumped over a lazy dog near"
            for n in range(6000)
        )[:102_400]
        words = source.split()
        quote = " ".join(words[1500:1516]).replace("quick", "quikc")

        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair[1] >= REPAIR_THRESHOLD

    def test_a_match_late_in_a_large_source_still_wins(self):
        """The budget must not truncate before the scan reaches the end.

        A pruned window costs `_PRUNE_COST` characters, so the constant decides
        how much of a large source the scan sees. A match in the last words of
        a source at the size ceiling is the case that pins it.
        """
        source = " ".join(
            f"the {n} quick brown foxes jumped over a lazy dog near"
            for n in range(6000)
        )[:102_400]
        words = source.split()
        quote = " ".join(words[-40:-24]).replace("lazy", "lzay")

        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair[1] >= REPAIR_THRESHOLD

    def test_the_bound_counts_the_quote_in_characters(self):
        """A source of few very long words kept the word figure near zero while
        every window stayed thousands of characters wide, so the scan ran for
        minutes inside a bound reporting thousandths of a percent of its cap.

        Two words of five hundred characters are two words and a thousand
        characters; only the second figure predicts the time.
        """
        long_words = " ".join(["x" * 500] * 200)
        quote = " ".join(["y" * 500] * 2)

        assert (
            repair_prepared(
                quote, prepare_source(long_words), deadline=repair_deadline()
            )
            is None
        )

    def test_a_scan_that_starts_after_the_body_deadline_does_not_scan(self):
        """Every scan of one body shares one deadline, and a scan that begins
        past it answers ``None`` at once rather than running its own four
        seconds: bounded per scan alone, a body of adversarial quotes ran for
        hours after its job settled.
        """
        quote = " ".join(["ab"] * 133)
        source = " ".join(["ba"] * 147)
        prepared = prepare_source(source)

        def scan() -> None:
            past = time.thread_time()
            assert repair_prepared(quote, prepared, deadline=past) is None

        # ``timeit`` stops the garbage collector, so no collection counts.
        assert timeit(scan, timer=time.thread_time, number=1) < 0.1

    def test_the_body_deadline_cuts_a_scan_already_running(self, monkeypatch):
        """The body's deadline binds inside a scan too, not only between scans:
        one quote whose scan would run to its own four-second deadline stops
        at the body's instead, overshooting by at most one comparison.
        """
        monkeypatch.setattr(grounding, "MAX_REPAIR_SECONDS_PER_BODY", 0.5)
        quote = " ".join(["ab"] * 133)
        source = " ".join(["ba"] * 147)
        prepared = prepare_source(source)

        def scan() -> None:
            assert repair_prepared(quote, prepared, repair_deadline()) is None

        assert timeit(scan, timer=time.thread_time, number=1) < 1.5

    def test_folding_a_window_word_by_word_is_folding_it_whole(self):
        """The scan folds each source word once instead of once per window
        covering it. That is only the same comparison because the ladder's
        rungs are per-character and the last one collapses whitespace."""
        words = ["The", "`LEDGER`", "*service*", "runs"]

        assert " ".join(w for w in map(normalize, words) if w) == normalize(
            " ".join(words)
        )


class TestPreparingASourceOnce:
    """The split and the per-word folding do not depend on the quote, so a body
    scanning one source for many refused quotes does that work once.
    """

    def test_one_prepared_source_serves_every_quote(self):
        """Reuse across quotes is what the value exists for: the second scan
        over one prepared source answers what its own fresh preparation would.
        """
        prepared = prepare_source(SOURCE)
        quotes = ["with a single shared passwrd", "has full read/write on evry table"]

        assert [
            repair_prepared(quote, prepared, deadline=repair_deadline())
            for quote in quotes
        ] == [
            repair_prepared(quote, prepare_source(SOURCE), deadline=repair_deadline())
            for quote in quotes
        ]


class TestWhatARepairMoved:
    """The mechanical half of "the span says something different" (#675 D15).

    A repair inside the threshold can flip what a quote asserts.
    ``meaning_moved`` names the classes that ``faithful_repair`` refuses
    (ADR 0130), and the load check of a stored repair mark reads it again.
    """

    def test_a_dropped_not_is_a_moved_negation(self):
        source = "The service does not encrypt the backups at rest."
        quote = "The service does encrypt the backups at rest."
        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair.span == source
        assert meaning_moved(quote, repair.span) == ("negation",)

    def test_a_changed_figure_is_a_moved_number(self):
        assert meaning_moved("rotated every 90 days", "rotated every 30 days") == (
            "number",
        )

    def test_a_contraction_counts_as_a_negation(self):
        assert meaning_moved("it doesn't log", "it does log") == ("negation",)

    def test_a_tidy_moves_nothing(self):
        assert (
            meaning_moved(
                "a single shared password from an environment variable",
                "a single shared password out of an environment variable,",
            )
            == ()
        )

    def test_both_classes_are_named_in_a_fixed_order(self):
        assert meaning_moved("not 3 keys", "5 keys") == ("negation", "number")


class TestATruncatedScanSaysSo:
    """#675 D14: the caller could not tell a cut-short answer from a finished one."""

    def test_a_scan_the_budget_stops_is_marked_incomplete(self, monkeypatch):
        source = " ".join(
            f"the {n} quick brown foxes jumped over a lazy dog near" for n in range(400)
        )
        words = source.split()
        quote = " ".join(words[10:26]).replace("quick", "quikc")
        # Enough work to reach and rank the window at word 10, not enough to
        # rank the thousands after it.
        monkeypatch.setattr("katra.grounding.MAX_REPAIR_WORK", 400_000)

        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair.similarity >= REPAIR_THRESHOLD
        assert not repair.complete

    def test_a_scan_that_ranks_every_window_is_complete(self):
        source = " ".join(
            f"the {n} quick brown foxes jumped over a lazy dog near" for n in range(40)
        )
        words = source.split()
        quote = " ".join(words[-16:]).replace("lazy", "lzay")

        repair = repair_prepared(
            quote, prepare_source(source), deadline=repair_deadline()
        )

        assert repair is not None
        assert repair.complete


class TestLocatingAQuote:
    """The locator and the verifier read one matcher, so they cannot disagree."""

    def test_a_span_hands_back_the_submitter_s_own_words(self):
        indexed = index_source(SOURCE)
        spans = locate_quote("a single shared password", indexed)
        assert [SOURCE[span.start : span.end] for span in spans] == [
            "a single\nshared password"
        ]

    def test_a_span_names_whole_words(self):
        """The ladder compares word by word, so an offset inside one is a lie.

        ``main`` is quoted without the markdown the source wraps it in, and the
        span hands back the marked-up word the submitter wrote.
        """
        indexed = index_source(SOURCE)
        spans = locate_quote("rebuild main by hand", indexed)
        assert [SOURCE[span.start : span.end] for span in spans] == [
            "rebuild `main` by hand"
        ]

    def test_a_cut_quote_gives_one_span_per_fragment(self):
        indexed = index_source(SOURCE)
        spans = locate_quote("The ledger service…full read/write", indexed)
        assert [SOURCE[span.start : span.end] for span in spans] == [
            "The ledger service",
            "full read/write",
        ]

    def test_a_quote_the_ladder_refuses_has_no_span(self):
        indexed = index_source(SOURCE)
        assert locate_quote("a rotated per-service password", indexed) is None

    def test_a_quote_that_normalizes_away_has_no_span(self):
        indexed = index_source(SOURCE)
        assert locate_quote("…", indexed) is None

    @pytest.mark.parametrize(
        "quote",
        [
            "a single shared password",
            "ledger service talks to the accounts database",
            "THE LEDGER SERVICE",
            "rebuild `main` by hand",
            "a rotated per-service password",
            "environment variable, and that account has full",
            "deploy goes wrong",
            "the accounts database…every table",
            "the accounts database…database",
            "",
            "…",
        ],
    )
    def test_the_locator_answers_exactly_when_the_verifier_does(self, quote):
        """Two readers of one rule, tested against each other rather than apart.

        A quote either has a span or is not in the source. A locator that
        refused a quote the ladder accepts would silently drop support, and one
        that accepted a quote the ladder refuses would cite words nobody wrote.
        """
        indexed = index_source(SOURCE)
        assert (locate_quote(quote, indexed) is not None) == verify_quote(quote, SOURCE)


class TestTheLocatorOverTheCorpus:
    """The two properties the locator rests on, measured rather than assumed."""

    def corpus(self):
        from evals import verify_corpus
        from evals.harness.reference import load_case

        for case_dir in verify_corpus.case_dirs():
            case = load_case(case_dir)
            yield case, {source.label: source.text for source in case.sources}

    def test_the_word_by_word_fold_agrees_with_normalize_on_every_source(self):
        """``index_source`` refuses a source whose two folds differ, and none does.

        ``NFKC`` is defined over a string rather than over a character, so
        folding word by word is not the same operation by construction. The
        guard makes a disagreement answer ``None`` instead of handing back
        offsets that name the wrong words, and this says the guard is idle on
        real input rather than hiding one.
        """
        for _, sources in self.corpus():
            for text in sources.values():
                assert index_source(text) is not None

    def test_every_excerpt_the_ladder_accepts_has_a_span(self):
        """Over every element excerpt of the 13 blessed models.

        The claim is an equivalence, so it is measured both ways: a quote the
        ladder accepts has a span, and the span holds the quote back.
        """
        checked = 0
        for case, sources in self.corpus():
            for element in case.model.elements():
                text = sources.get(element.citations[0].label)
                if not element.citations[0].excerpt or text is None:
                    continue
                checked += 1
                spans = locate_quote(element.citations[0].excerpt, index_source(text))
                assert (spans is not None) == verify_quote(
                    element.citations[0].excerpt, text
                )
                if spans is None:
                    continue
                window = text[spans[0].start : spans[-1].end]
                assert verify_quote(element.citations[0].excerpt, window)
        assert checked > 200


class TestCountingWhereAQuoteCanSit:
    """``placements`` answers how many copies of a quote a source holds.

    The matcher takes the first copy, which is an answer rather than the
    answer. A span built on it cites the first copy of a sentence a submission
    repeats, and says nothing about which copy the statement rests on (#926).
    """

    TWICE = normalize(
        "Nightly batch: the order service reads over TLS.\n"
        "Receipts land in a bucket.\n"
        "Failover: the order service reads over TLS.\n"
    )

    def test_a_quote_the_source_holds_once(self):
        assert placements("Receipts land in a bucket", self.TWICE) == 1

    def test_a_quote_the_source_holds_twice(self):
        assert placements("the order service reads over TLS", self.TWICE) == 2

    def test_a_quote_the_source_does_not_hold(self):
        assert placements("nothing like this", self.TWICE) == 0

    def test_the_count_stops_at_its_limit(self):
        """A line repeated a thousand times costs the limit, not a thousand scans."""
        many = normalize("the same line\n" * 1000)
        assert placements("the same line", many) == 2
        assert placements("the same line", many, limit=5) == 5

    @pytest.mark.parametrize(
        "quote",
        [
            "Receipts land in a bucket",
            "the order service reads over TLS",
            "Nightly batch … over TLS",
            "nothing like this",
        ],
    )
    def test_it_counts_only_placements_the_matcher_accepts(self, quote):
        """One reader: a placement counted is a placement ``match_normalized`` takes.

        Counting with a search of its own is how the two would come to
        disagree about a quote that marks a cut.
        """
        counted = placements(quote, self.TWICE)
        assert (counted > 0) == (match_normalized(quote, self.TWICE) is not None)

    def test_a_cut_quote_counts_where_its_first_fragment_opens(self):
        """A span asks where these words begin, so that is what is counted."""
        assert placements("the order service … over TLS", self.TWICE) == 2


class _SearchedLine(str):
    """A line that counts the searches made of it and refuses one past ``limit``.

    The refusal ends a search for each placement early, so a slow ``lands_on``
    fails at once and does not run for minutes.
    """

    limit: int
    searches: int

    def __new__(cls, text: str, limit: int) -> Self:
        line = super().__new__(cls, text)
        line.limit = limit
        line.searches = 0
        return line

    def _search(self) -> None:
        self.searches += 1
        assert self.searches <= self.limit, f"more than {self.limit} searches"

    def find(self, *args) -> int:
        self._search()
        return super().find(*args)

    def rfind(self, *args) -> int:
        self._search()
        return super().rfind(*args)


class TestAQuoteThatLandsOnASpan:
    """``lands_on`` asks whether some placement of a quote puts a fragment over a
    span."""

    LINE = normalize('The tls of edge is "tls 1.3". From the Control "tls 1.3 edge".')
    VALUE = (LINE.index('1.3"') - 4, LINE.index('1.3"') + 3)

    @pytest.mark.parametrize(
        "quote",
        ["tls 1.3", '"tls 1.3".', "The tls of edge is … 1.3", 'is "tls 1.3'],
    )
    def test_a_quote_of_the_value(self, quote):
        assert lands_on(folded_fragments(quote), self.LINE, (self.VALUE,))

    @pytest.mark.parametrize(
        "quote",
        ['".', "The tls of edge is", 'From the Control "tls 1.3 edge".', "nothing"],
    )
    def test_a_quote_beside_the_value(self, quote):
        assert not lands_on(folded_fragments(quote), self.LINE, (self.VALUE,))

    def test_a_later_placement_of_a_fragment(self):
        """The first ``tls`` is the attribute's name; a cut lands on the value."""
        assert lands_on(folded_fragments("The … tls … From"), self.LINE, (self.VALUE,))

    def test_an_empty_span_holds_no_words(self):
        """A value that normalizes to nothing leaves an empty span."""
        line = normalize('The v of e is "**".')
        empty = (line.index('""') + 1,) * 2
        assert not lands_on(folded_fragments('""'), line, (empty,))
        assert not lands_on(folded_fragments('is "".'), line, (empty,))

    def test_no_span_is_covered_by_nothing(self):
        assert not lands_on(folded_fragments("tls 1.3"), self.LINE, ())

    def test_each_fragment_takes_one_search_for_each_span(self):
        """Each fragment takes one search per span, whatever places it can sit.

        The quote holds 301 fragments, and the fragment ``a`` sits at 1,300
        places in the line. The placement from the front and the search from
        the back each search once for each fragment. The span loop searches
        once for each fragment and each span. A version that fits the other
        fragments at each place of a fragment searches hundreds of times for
        each place.
        """
        line = normalize(
            f'The v of e is "{"a" * 1000}". From the Control "zz {"a" * 300}".'
        )
        start = line.index('"a') + 1
        quote = "zz … " + " … ".join(["a"] * 300)
        spans = ((start, start + 1000),)
        limit = len(fragments(quote)) * (2 + len(spans))
        searched = _SearchedLine(line, limit)
        assert not lands_on(folded_fragments(quote), searched, spans)
        assert searched.searches == limit

    @pytest.mark.parametrize("seed", range(20))
    def test_it_agrees_with_every_placement(self, seed):
        """Held against a search of every placement of every fragment."""
        rng = random.Random(seed)
        for _ in range(200):
            line = "".join(rng.choice("ab ") for _ in range(rng.randint(1, 14))).strip()
            parts = [
                "".join(rng.choice("ab") for _ in range(rng.randint(1, 2)))
                for _ in range(rng.randint(1, 3))
            ]
            begin = rng.randint(0, len(line))
            span = (begin, rng.randint(begin, len(line)))
            assert lands_on(
                folded_fragments(" … ".join(parts)), line, (span,)
            ) == _any_placement(parts, line, span)


def _any_placement(parts, line, span, cursor=0, landed=False):
    """Whether ``parts`` sit in order in ``line`` from ``cursor`` with one over
    ``span``."""
    if not parts:
        return landed
    head, *rest = parts
    found = line.find(head, cursor)
    while found >= 0:
        end = found + len(head)
        over = span[0] < span[1] and found < span[1] and span[0] < end
        if _any_placement(rest, line, span, end, landed or over):
            return True
        found = line.find(head, found + 1)
    return False
