"""Per-owner and global consumption budgets over a rolling window.

The concurrency ceiling bounds how many jobs a caller may run at once. It is
self-clearing by design, because finishing a job buys the next one, and that is
why it bounds no spend at all. A caller who submits serially, and lets each job
finish before sending the next, stays inside the ceiling for ever while running
an unbounded number of paid jobs. That is the unbounded-consumption half of
OWASP LLM10, and ADR 0007 named it as the integrator's to close. This module is
where the service closes it instead.

There are two bounds over one window. An owner gets a job count and a token
budget per rolling window, and the deployment gets a token budget of its own
across every owner. The count stops a burst of trivial submissions. The token
budget stops one large submission doing the same damage in a single job. Neither
substitutes for the other. The global bound is not the sum of the per-owner
ones: it is the provider quota's share, which a deployment with ten owners
divides rather than multiplies.

The bounds are in tokens rather than dollars, and the difference is not a
shortcut. A price is vendor data with an expiry date. ``evals/`` carries a price
table because a sweep reports what it spent, after the fact, and can be re-priced
when the table moves. A gate that refuses a submission cannot be re-priced after
it has refused one, so pinning prices in the service would put a number that
drifts into a decision that is final. Tokens are what this service can count
exactly. A deployment that wants a dollar bound converts once, at the knob,
where it can see the rate it used. The provider's own spend limit is the
backstop behind both, and ``docs/Configuration.md`` says so.

The estimate counts what the job puts in front of each model, before anything
is spent. :func:`estimate` multiplies the rendered sources by every LLM call
the selection implies, and adds the instruction of each node of the graph. The
rendered sources hold each diagram's reading, which can be larger than the
diagram (ADR 0156). The estimate leaves out the job values that the graph
writes during the run, such as the System Model that a lane reads. The service
replaces the reservation with the measured usage the moment the job reaches a
terminal state, so a window's accounting converges on what happened rather
than on what was feared.

A job that nothing measured keeps its reservation, and that is the direction
that matters. A completed run settles from its report, and a rejected one
settles from the nodes that ran before the validity gate refused their output. A
job that failed part-way through the graph returned no measurement. It is also
the one case where getting this wrong is unbounded: it had already paid for
every node it reached, so freeing its estimate would make this whole module a
bound that any failing job clears, and a caller whose submissions outrun the
deadline would spend without limit while their window read empty.

Reconciliation is a scan rather than a ledger. :func:`spent_tokens` reads the
records: a terminal job contributes what it measured, and a live one, or one
nothing measured, contributes what it reserved. That is the same choice the
concurrency count makes, and for the same reason. A maintained counter is a
second copy of the truth, and the path that forgets to decrement leaks budget
until the process restarts. It also makes double credit and negative credit
unrepresentable rather than merely tested for, because nothing is ever added to
or subtracted from anything.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field

from katra.critic_round import MAX_CRITIC_BATCHES
from katra.frameworks import (
    PACKAGES,
    FrameworkPackage,
    lane_calls,
    reads_capabilities,
)
from katra.report import (
    FrameworkSelection,
    NodeRun,
)

# Calls a job makes whatever it selects, beside its extraction and its
# assertion pass: the repair that may follow the extraction, counted whether
# or not it runs, because a bound has to hold for the job that needs it. The
# calls of the extraction and of the assertion pass depend on the job (ADRs
# 0173 and 0174), so each caller gives them.
_REPAIR_CALLS = 1

# Calls one framework adds beyond its lanes: its critic and the bounded re-ask,
# each one call for each batch of drafts, at most MAX_CRITIC_BATCHES each.
_PER_FRAMEWORK_REVIEW_CALLS = 2 * MAX_CRITIC_BATCHES

# The capability reader, which a job makes once where any selected framework
# reads capabilities (ADR 0086), counted whether or not it runs.
_READER_CALLS = 1


def llm_calls_for(
    frameworks: Sequence[FrameworkSelection], extract_calls: int, assert_calls: int
) -> int:
    """How many LLM calls a selection implies, at most, where ``extract`` makes
    at most ``extract_calls`` calls and ``assert`` at most ``assert_calls``.

    Derived from ``PACKAGES`` rather than written down, for the reason
    :func:`~katra.frameworks.widest_fan_out` exists: a lane count in
    prose goes stale when a package changes the fan-out. A package registered
    tomorrow moves this number with no edit here.
    """
    reader = reads_capabilities(selection.name for selection in frameworks)
    return (
        extract_calls
        + assert_calls
        + _REPAIR_CALLS
        + (_READER_CALLS if reader else 0)
        + sum(_framework_calls(PACKAGES[selection.name]) for selection in frameworks)
    )


def _framework_calls(package: FrameworkPackage) -> int:
    """The calls of one framework: each lane at its most target batches
    (:func:`~katra.frameworks.lane_calls`), its critic and its re-ask."""
    return len(package.lanes) * lane_calls(package) + _PER_FRAMEWORK_REVIEW_CALLS


def widest_llm_calls(extract_calls: int, assert_calls: int) -> int:
    """The LLM calls of a job that selects every framework in ``PACKAGES``,
    where ``extract`` makes at most ``extract_calls`` calls and ``assert`` at
    most ``assert_calls``."""
    return llm_calls_for(
        [FrameworkSelection(name=name) for name in PACKAGES],
        extract_calls,
        assert_calls,
    )


#: The fewest UTF-8 bytes of a prompt that one token covers, set cautiously
#: (ADR 0156). Measured offline over the 651 prompts of the 21 corpus cases,
#: each node's instruction with the case's rendered sources and corpus diagram,
#: with three local tokenizers (o200k, cl100k and litellm's Anthropic file):
#: 3.84 to 4.62 bytes for each token. The densest part of a prompt, a
#: diagram's structure text alone, measures 2.29 at its densest. This value is
#: 48% below the densest prompt and 13% below the densest structure text.
BYTES_PER_TOKEN = 2.0


def tokens_of(size: int) -> int:
    """The tokens that ``size`` bytes of a prompt count as, rounded up.

    **The one reader of :data:`BYTES_PER_TOKEN`.** The reservation, the
    checks against each model's input limit (:mod:`katra.prompt_bounds`) and
    the size of a refused request (:func:`~katra.retry.sized`) count through
    it.
    """
    return math.ceil(size / BYTES_PER_TOKEN)


def estimate(
    input_bytes: int,
    frameworks: Sequence[FrameworkSelection],
    instruction_bytes: int,
    extract_calls: int,
    assert_calls: int,
) -> int:
    """The tokens a submission reserves before anything is spent.

    ``input_bytes`` is the size of the job's rendered sources, which every
    call reads. ``instruction_bytes`` is the size of the instructions of every
    LLM node of the job's graph, with the rows that the batch calls of a
    diagram job send (ADR 0173). The result is the rendered sources times
    every call the selection implies, plus the instructions, counted in
    tokens by :func:`tokens_of`. ``extract_calls`` is the most calls of
    ``extract`` for the job, which its prompt bounds give
    (:meth:`~katra.prompt_bounds.PromptBounds.calls_of`), and
    ``assert_calls`` the most calls of ``assert`` for the job.

    A byte count is the base because a word count would read a 100 KiB
    base64 blob as two tokens. :data:`BYTES_PER_TOKEN` is below every prompt
    that the corpus measures, but a caller can write text that a tokenizer
    makes denser, down to one byte for each token, and such a job reserves
    less than it spends until it settles (ADR 0156).

    The rendered sources hold each diagram's reading, so a diagram that
    Mermaid expands reserves what it expands to, and not only what the caller
    sent (ADR 0156). The instructions come from the built graph, so they are
    composed from ``PACKAGES`` and the prompt files as each node reads them.
    """
    return tokens_of(
        input_bytes * llm_calls_for(frameworks, extract_calls, assert_calls)
        + instruction_bytes
    )


#: The most jobs that a Limit Override lets the web app keep for one account.
MAX_KEPT_JOBS = 1000


class BudgetPolicy(BaseModel):
    """What one deployment allows per rolling window.

    ``window_seconds`` is the width of the window every bound here is measured
    over. It is rolling rather than aligned to a clock boundary: a fixed hourly
    window lets a caller spend a full allowance at 10:59 and another at 11:00,
    which is the burst the bound exists to stop.

    Every value is required and none may be zero. A budget nobody has chosen is
    the state this module exists to end, and a deployment that admits no jobs
    should not be running — the same argument ``max_active_jobs`` already makes
    from both directions.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    window_seconds: int = Field(gt=0)
    max_jobs_per_window: int = Field(ge=1)
    max_tokens_per_window: int = Field(ge=1)
    #: Across every owner, not the sum of their allowances. This is the
    #: provider quota's share, which a deployment with ten owners divides
    #: rather than multiplies.
    global_max_tokens_per_window: int = Field(ge=1)

    def window_start(self) -> datetime:
        """The oldest instant still inside the window."""
        return datetime.now(UTC) - timedelta(seconds=self.window_seconds)


class LimitOverride(BaseModel):
    """The **Limit Override** of one Account: each value replaces the install
    value of its limit for the work of that account, and ``None`` keeps the
    install value. The token bound across every owner has no override.

    Each range is the range of the Deployment Setting it replaces, and
    ``tests/test_budgets.py`` holds the two together. ``max_running_jobs``
    replaces ``max_active_jobs``, and ``max_kept_jobs`` replaces the number of
    jobs that the web app keeps for each account.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    max_jobs_per_window: int | None = Field(default=None, ge=1, le=100_000)
    max_tokens_per_window: int | None = Field(default=None, ge=1, le=10**12)
    max_running_jobs: int | None = Field(default=None, ge=1, le=100)
    max_kept_jobs: int | None = Field(default=None, ge=1, le=MAX_KEPT_JOBS)

    def ceiling(self, install: int) -> int:
        """The running-job limit of the account, where the install's is
        ``install``."""
        return install if self.max_running_jobs is None else self.max_running_jobs

    def budget(self, install: BudgetPolicy) -> BudgetPolicy:
        """The window bounds of the account, where the install's are
        ``install``. The global bound stays the install's."""
        replaced = {
            "max_jobs_per_window": self.max_jobs_per_window,
            "max_tokens_per_window": self.max_tokens_per_window,
        }
        return install.model_copy(
            update={
                name: value for name, value in replaced.items() if value is not None
            }
        )

    def kept(self, install: int) -> int:
        """How many jobs the web app keeps for the account, where the
        install keeps ``install``."""
        return install if self.max_kept_jobs is None else self.max_kept_jobs


#: No override: each limit is the install's.
NO_OVERRIDE = LimitOverride()


def spent_tokens(charges: Iterable[tuple[int, int | None]]) -> int:
    """What a set of jobs has committed: measured where known, reserved where not.

    Each entry is one job's ``(reserved, measured)``. A terminal job contributes
    what it measured — the reconciliation — and a live one contributes what it
    reserved. Nothing accumulates, so a window's total cannot double-count a job
    or fall below zero however a job ended.

    The ``sql`` store sums the tokens of the other owners by the same rule in
    SQL (:func:`katra.sql_store._other_tokens`), and
    ``tests/test_job_store.py::TestTheTokenBounds::test_the_tokens_of_the_other_owners_are_spent_tokens_of_their_jobs``
    holds the two together.
    """
    return sum(
        reserved if measured is None else measured for reserved, measured in charges
    )


def retried_prompt_tokens(node: NodeRun) -> int:
    """The prompt tokens a node's *failed* attempts sent, and nobody metered.

    One reader for a rule two callers need. `measured_tokens` charges these to
    a window; `evals.harness.consent` prices them into the figure a contributor
    is asked to accept. Both callers read this function, so the window charge
    and the consent price agree.

    Only the calls that answered are metered: one, or two where the node took a
    schema re-ask. Every attempt that failed before them sent a prompt no larger
    than theirs together. `katra.retry` stamps the count for exactly
    this (OWASP LLM10). This over-counts an attempt the provider refused before
    reading the prompt, which is the direction a settlement should err in.
    """
    unmetered = node.attempts - 1 - node.reasks
    return 0 if node.usage is None else node.usage.prompt_tokens * unmetered


def measured_tokens(nodes: Iterable[NodeRun]) -> int:
    """What a finished job's node runs actually cost, or 0 if nothing metered.

    Zero and not ``None`` for an unmetered run, because this is the number that
    *replaces* a reservation: leaving the reservation standing would charge a
    caller for a job whose cost nobody knows, and forever, since a terminal job
    never reports again. Under-charging a run the provider declined to meter is
    the safer error, and the unmetered call is visible in the report either way.

    A retried node cost more than its usage says. Only the attempt that answered
    is metered, and each failed attempt before it sent the same prompt, so every
    attempt past the first is charged the answering call's prompt tokens. That
    over-counts an attempt the provider refused before reading the prompt, which
    is the direction a settlement should err in.

    Typed against :class:`~katra.report.NodeRun` rather than read off
    any object that happens to carry the attributes. A ``getattr`` with a zero
    default answers 0 for a usage record whose field was renamed, which silently
    undercharges every window and no type checker can see — the number that
    decides a budget must not have a quiet default behind it.
    """
    return sum(
        node.usage.total_tokens + retried_prompt_tokens(node)
        for node in nodes
        if node.usage is not None
    )
