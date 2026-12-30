"""The estimate gate: informed, affirmative consent before a sweep spends.

There is no spend ceiling (#334). A contributor may spend any amount. The gate's
job is to make sure they know what they are accepting, know how good that number
is, and accept it in a way a rote hand cannot.

Every estimate carries one of five labels, always.

``recorded``
    A merged Baseline with this exact configuration recorded this actual. It is
    a real number rather than a guess. A sweep whose ``unpriced`` list names a
    model records no actual here, because its ``actual_usd`` leaves out each
    call on that model.
``estimated``
    Price-map arithmetic over another Baseline's token counts, repriced with
    this run's models. It is a best guess.
``capped``
    No number exists before the calls, but each route that the run calls has a
    price. The hold prices each call from the token usage it reports, so a
    typed amount caps the run.
``charged``
    As ``capped``, but at least one route has no price, and each such route
    reports the whole charge of each call after the call
    (:func:`katra.charges.records_reported_charge`).
``unpriced``
    No number exists, and at least one route that the run calls has no price
    and does not report the whole charge of a call. It is never a zero.

No number exists where a tier's model is absent from the price map, or where
its vendor is a gateway in front of many providers and so has no one rate. None
exists either where no merged Baseline can lend its counts, or where the lender
holds no count for a node that this run sends to a model. A replay of one node
states none, because the length of its answer is not known.
:func:`with_cap_label` then chooses between the three labels.

The estimate says which Baseline it read, and what it does not know. A borrowed
number rests on somebody else's token counts, so the lender is chosen for what
it ran rather than for where it sorts; see :data:`COMPARABLE_ON`. Whatever the
lender still does not share with this run is printed beside the figure. Where
the price map now disagrees with what that Baseline recorded, one line names the
model and both prices. That is #331's whole alarm, and the only one, because the
repository pins litellm exactly and a CI check would fail honest history the day
after somebody bumps the pin.

Acceptance is typing the amount back. An enter or a ``y`` never proceeds. The
mechanism is rote-proof because the number changes with the configuration. A
script states its own number with ``--accept-cost <usd>``, and the run refuses
when the estimate exceeds it. ``--accept-cost unknown`` is how a script accepts
a cost nobody can state. The kinds must match: a number does not answer an
unpriced estimate, and ``unknown`` does not answer a stated one. A ``charged``
or ``capped`` estimate takes either: a number is a cap on the spend, and
``unknown`` runs with no cap.

The run holds the contributor to what they accepted. Before each step (a case
or a batch of cases of a sweep, a call of a replay), and never inside one,
:func:`hold` adds the spend so far to the dearest step so far. When the sum
passes the accepted amount, a terminal re-prompts with the new number, and the
run continues on a fresh typed acceptance. Under ``--accept-cost`` no hand is
present, so the run stops. The dearest step so far is the bound for the next
step, because no step's cost is known before it runs. The first step has no
bound, so the gate refuses an acceptance of $0 on each label: no first step
can stay inside it. An amount above $0 lets the first step run. This is not a
ceiling by the back door: the number is the contributor's own, and the stop
only holds them to it.

So the count of the hold can pass the accepted amount by a part of one step. The
first step can pass it by what the step costs above the amount. A later step
can pass it by what the step costs above the dearest step before it. The true
spend can be higher than the counted spend in four ways:

- The price of a call is the base rate of its model. The price map holds a
  higher rate for a long prompt of some models, such as one above 200,000
  tokens on ``vertex_ai/gemini-3.1-pro-preview``.
- On a route with a price, a failed attempt counts its prompt, and not the
  output that it wrote.
- A node that makes several calls has one usage, the sum of what its calls
  reported. A call of it that reported none does not show there.
- A case where a model call failed or wrote nothing gives a floor on its spend
  (:class:`katra.execution.GraphFailed`), because that call has no usage on
  record. Where no estimate was stated, the hold counts such a step at the
  dearest step whose spend is known, or at its own floor where that is more.
  Where no step has a known spend, the run stops. Where an estimate was
  stated, the step counts at its floor.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from evals.harness import baseline
from evals.harness.artifact import EvalArtifact, load_artifact
from evals.harness.modes import MODE_ENTRIES
from evals.harness.prices import (
    UnitPrices,
    location_priced,
    price_calls,
    run_location,
    unit_prices,
)
from evals.harness.rates import mean
from katra.budgets import retried_prompt_tokens
from katra.charges import records_reported_charge
from katra.frameworks import PACKAGES
from katra.graph import model_nodes
from katra.markdown_loader import RESOLVE_ERRORS
from katra.model_tiers import ModelTierConfig, TierSelection
from katra.report import (
    NodeRun,
    TokenUsage,
)

#: The labels that state no amount, and on which a typed amount caps the run.
CapLabel = Literal["charged", "capped"]
CAP_LABELS: tuple[CapLabel, ...] = get_args(CapLabel)

#: The labels that state no amount.
NoAmountLabel = Literal["unpriced", CapLabel]

Label = Literal["recorded", "estimated", NoAmountLabel]

#: What ``ran`` and ``remaining`` count in :func:`hold`: the cases of a sweep, or
#: the calls of a replay.
HoldUnit = Literal["case", "call"]

#: The word that accepts a cost nobody can state, typed or passed.
UNKNOWN_COST = "unknown"


class ConsentRefused(RuntimeError):
    """The gate did not get consent; nothing may be spent."""


@dataclass(frozen=True)
class Estimate:
    """What this run is expected to cost, and how good that number is."""

    label: Label
    amount_usd: float | None
    lines: tuple[str, ...]

    def __post_init__(self) -> None:
        # The invariant the whole gate rests on: an amount exists exactly when
        # one can be stated. A zero standing in for "no idea" is the one
        # outcome #334 forbids outright.
        if (self.amount_usd is None) != (self.label in get_args(NoAmountLabel)):
            raise ValueError(
                f"label {self.label!r} and amount {self.amount_usd!r} disagree"
                " about whether a number exists"
            )

    @property
    def offer(self) -> str:
        """What the contributor must type back to accept."""
        return UNKNOWN_COST if self.amount_usd is None else f"{self.amount_usd:.2f}"


def _calls_of(executions: Sequence[NodeRun]) -> list[tuple[str, str, TokenUsage]]:
    """The billable calls in a set of node runs, ready for pricing.

    **A retried node bills more than its usage says**, and this asks
    :func:`~katra.budgets.retried_prompt_tokens` rather than
    answering for itself. Pricing the failed attempts at nothing while
    `measured_tokens` charges them would offer a contributor $9.75 against a
    $25.35 bill at the shipped `attempts = 3`. The number a person types back to
    accept has to be
    the number they pay.

    The retried prompt is a second call at the same model's prompt rate, with no
    completion, which is what a failed attempt actually was.

    A run is priced at the route of :func:`_called_route`.
    """
    calls = []
    for run in executions:
        served = _called_route(run)
        if run.usage is None or served is None:
            continue
        requested = run.requested_model or served
        calls.append((served, requested, run.usage))
        retried = retried_prompt_tokens(run)
        if retried:
            calls.append(
                (
                    served,
                    requested,
                    TokenUsage(prompt_tokens=retried, total_tokens=retried),
                )
            )
    return calls


def _called_route(run: NodeRun) -> str | None:
    """The route a node run's call went out on, or ``None`` where it made none.

    The served build, or the requested route where the run reports usage or a
    charge but names no build. A run with none of these, such as an idle lane,
    made no call.
    """
    if run.model is not None:
        return run.model
    called = run.usage is not None or run.reported_charge_usd is not None
    return run.requested_model if called else None


def reported_usage(usage: TokenUsage | None) -> TokenUsage | None:
    """``usage``, or ``None`` where it holds no prompt and no completion token.

    LiteLLM writes zeros for a response that holds no usage block
    (:func:`katra.execution.event_usage`), and each call sends a prompt. So
    zero tokens say that nothing was reported, and not that a call was free.
    """
    if usage is None or not (usage.prompt_tokens or usage.completion_tokens):
        return None
    return usage


def spent(executions: Sequence[NodeRun]) -> float:
    """What the run has spent so far.

    A node run on a route the price map holds is priced from its token usage.
    A node run on a route the map does not hold counts its reported charge,
    times its attempts: each failed attempt counts as one more call at the
    answering call's charge, which over-counts as
    :func:`~katra.budgets.retried_prompt_tokens` does. Such a run that
    reports no charge raises :class:`ConsentRefused`, because its spend is not known.
    So does a node run on a priced route that reports no token usage
    (:func:`reported_usage`), which the price map would count at nothing.
    """
    total = price_calls(_calls_of(executions)).total_usd
    for run in executions:
        served = _called_route(run)
        if served is None:
            continue
        requested = run.requested_model or served
        if _priced(served, requested):
            if reported_usage(run.usage) is None:
                raise ConsentRefused(
                    f"stopping: a call on {requested} reported no token usage,"
                    " so the spend so far is not known"
                )
            continue
        if run.reported_charge_usd is None:
            raise ConsentRefused(
                f"stopping: a call on {requested} reported"
                " no charge, and the price map holds no rate for it, so the"
                " spend so far is not known"
            )
        total += run.reported_charge_usd * run.attempts
    return total


def _priced(served: str, requested: str) -> bool:
    """Whether :func:`~evals.harness.prices.price_calls` finds a rate for a
    call: on the served build first, then on the requested route."""
    return not price_calls([(served, requested, TokenUsage())]).unpriced


def with_cap_label(
    estimate: Estimate,
    selections: Sequence[TierSelection],
    tiers: ModelTierConfig,
) -> Estimate:
    """``estimate`` with a label of :data:`CAP_LABELS` where a typed amount can
    cap the run.

    ``selections`` holds the selection of each model that the run calls. An
    ``unpriced`` estimate changes its label where the spend of each call is
    known after the call, as :func:`spent` counts it: the route has a price, or
    its vendor reports the whole charge. The label is ``charged`` where a route
    has no price, and ``capped`` where each route has one. Any other estimate
    comes back unchanged.
    """
    no_price = sorted({s.route for s in selections if unit_prices(s.route) is None})
    known = all(
        records_reported_charge(s.vendor_entry, tiers.charge_mode(s.vendor))
        for s in selections
        if s.route in no_price
    )
    if estimate.label != "unpriced" or not selections or not known:
        return estimate
    priced = sorted({s.route for s in selections} - set(no_price))
    after = []
    if priced:
        after.append(
            f"the hold prices each call on {', '.join(priced)} from the token usage"
            " it reports"
        )
    if no_price:
        after.append(
            f"each call on {', '.join(no_price)} reports its charge after the call"
        )
    note = (
        f"no estimate exists before the calls; {', and '.join(after)}, so an"
        " amount you accept caps the run"
    )
    return Estimate(
        label="charged" if no_price else "capped",
        amount_usd=None,
        lines=(*estimate.lines, note),
    )


def replay_estimate(
    selections: Sequence[TierSelection], tiers: ModelTierConfig
) -> Estimate:
    """What a one-node replay over ``selections`` can state before its calls.

    No amount: the length of each answer is not known before the call.
    :func:`with_cap_label` decides whether a typed amount caps the replay.
    """
    lines = []
    for route in sorted({selection.route for selection in selections}):
        prices = unit_prices(route)
        lines.append(
            f"no price for {route}"
            if prices is None
            else f"{route}: {_rates_text(prices)}"
        )
    return with_cap_label(
        Estimate(label="unpriced", amount_usd=None, lines=tuple(lines)),
        selections,
        tiers,
    )


def _merged_baselines(root: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Each merged Baseline as ``(directory, manifest)``.

    The directory travels with the manifest because borrowing reads the
    sweeps' own artifacts, which sit beside it — the manifest records what a
    sweep cost, never how many tokens bought it.
    """
    directory = root / "evals" / "baselines"
    baselines = []
    for path in sorted(directory.glob("*/baseline.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue  # verify() is what refuses a broken Baseline, not the gate
        if not baseline.manifest_problems(manifest):
            baselines.append((path.parent, manifest))
    return baselines


#: What a Baseline must share with this run for its token counts to mean
#: anything here, in the order a reader should care about.
#:
#: A table rather than a chain of ``if``s, so a sixth identity component is a
#: row. Each entry is a component of the Baseline identity and the sentence
#: that says what differing about it does to the counts.
COMPARABLE_ON: tuple[tuple[str, str], ...] = (
    (
        "frameworks",
        (
            "ran a different framework selection, and a selection decides how"
            " many lane agents each case fires"
        ),
    ),
    (
        "corpus_digest",
        (
            "ran a different corpus, and the corpus decides how many cases run"
            " and how long each one is"
        ),
    ),
    (
        "repo_commit",
        "ran different prompt text, which moves every node's input size",
    ),
)


def _differences(identity: dict[str, Any], lender: dict[str, Any]) -> tuple[str, ...]:
    """Which of :data:`COMPARABLE_ON` this lender does not share with the run."""
    return tuple(
        reason
        for (field, reason), differs in zip(
            COMPARABLE_ON, _mismatches(identity, lender), strict=True
        )
        if differs
    )


def _mismatches(identity: dict[str, Any], lender: dict[str, Any]) -> tuple[bool, ...]:
    """One flag per :data:`COMPARABLE_ON` row, in the table's own order.

    Sorted on directly, so the **order of the table is the precedence**: a
    lender that shares the framework selection beats one that does not,
    whatever else it differs on. Counting the flags instead would make a
    mismatched selection trade against a mismatched commit, and those are not
    worth the same — the selection decides how many agents run, the commit
    only how long their instructions are.
    """
    return tuple(
        _normalised(lender.get(field)) != _normalised(identity.get(field))
        for field, _ in COMPARABLE_ON
    )


def _normalised(value: object) -> object:
    """A list compares as a set: block order is not a difference in workload."""
    return sorted(str(item) for item in value) if isinstance(value, list) else value


@dataclass(frozen=True)
class Borrowed:
    """One lender's repriced counts, and what it did not share with this run."""

    amount_usd: float
    source: str
    differs: tuple[str, ...] = ()
    #: ``(named, lender)`` when this run names a different number of cases
    #: than the lender ran, and the amount is the lender's mean per case over
    #: the named count. A lender that ran one case lends a whole sweep its
    #: mean thirteen times over, and a lender that ran thirteen lends one case
    #: a thirteenth.
    scaled: tuple[int, int] | None = None


@dataclass(frozen=True)
class Unheld:
    """A lender that holds no count for some node that this run sends to a
    model, as :func:`_held` reads the lender."""

    source: str
    differs: tuple[str, ...]
    nodes: tuple[str, ...]


def _recorded_prices(manifest: dict[str, Any]) -> dict[str, UnitPrices]:
    """The unit prices the calibrating Baseline recorded, one entry per model.

    Every sweep of one Baseline priced the same models, so the rows repeat
    once per sweep and keying by model collapses them back.
    """
    return {
        str(entry["model"]): UnitPrices.from_json(entry)
        for sweep in manifest.get("sweeps", [])
        for entry in sweep.get("cost", {}).get("unit_prices", [])
        if entry.get("model")
    }


def _price_drift(manifest: dict[str, Any]) -> tuple[str, ...]:
    """Where today's price differs from what this Baseline recorded, and why.

    Two causes give a difference. A recorded location that is not this run's
    location changes the rate of a model that the location prices, and the
    line names both locations. Otherwise the price map moved: the repo pins
    litellm exactly, so the map moves when somebody bumps the pin and then
    every older Baseline drifts at once. A CI check would fail honest history the
    day after a bump, so the drift is disclosed at the one moment it matters
    — to the person about to accept a number calibrated from that Baseline.

    The repricing already keeps drift out of the arithmetic. What the line
    answers is why the figure differs from the recorded cost sitting in the
    Baseline the contributor can go and read.
    """
    lines = []
    here = run_location(os.environ)
    recorded_at = _recorded_locations(manifest)
    for model, recorded in sorted(_recorded_prices(manifest).items()):
        current = unit_prices(model)
        if current is None or _same_rates(recorded, current):
            continue
        if location_priced([model]) and recorded_at != {here}:
            places = ", ".join(sorted(place or "none" for place in recorded_at))
            lines.append(
                f"{model}: this Baseline recorded {_rates_text(recorded)} at the"
                f" location {places}; this run's location {here or 'none'}"
                f" prices it at {_rates_text(current)}, per million tokens"
            )
            continue
        lines.append(
            f"{model}: this Baseline recorded {_rates_text(recorded)}; the price map"
            f" now says {_rates_text(current)}, per million tokens"
        )
    return tuple(lines)


def _rates_text(prices: UnitPrices) -> str:
    """Every rate :func:`_same_rates` compares, so a line never shows two equal
    pairs."""
    cached = (
        "no cache rate"
        if prices.cache_read_per_token is None
        else f"${prices.cache_read_per_token * 1e6:.2f} cached"
    )
    return (
        f"${prices.input_per_token * 1e6:.2f} in /"
        f" ${prices.output_per_token * 1e6:.2f} out / {cached}"
    )


def _same_rates(one: UnitPrices, other: UnitPrices) -> bool:
    """Whether two price sets agree on every rate, cache-read included."""
    return (
        one.input_per_token == other.input_per_token
        and one.output_per_token == other.output_per_token
        and one.cache_read_per_token == other.cache_read_per_token
    )


def _recorded_actual(manifest: dict[str, Any]) -> float | None:
    """A Baseline's mean recorded actual across its sweeps.

    A sweep whose ``unpriced`` list names a model gives no actual, because
    ``actual_usd`` prices only the calls on priced models.
    """
    # A committed manifest is a contributor's file, so its number gets the same
    # question the flag gets: a non-finite or negative `actual_usd` renders as
    # an acceptable offer and prices the whole estimate off it.
    actuals = [
        value
        for sweep in manifest.get("sweeps", [])
        if (value := baseline.recorded_usd(cost := sweep.get("cost", {}))) is not None
        and not cost.get("unpriced")
    ]
    return mean(actuals)


def _recorded_locations(manifest: dict[str, Any]) -> set[str | None]:
    """Each location that a sweep of a Baseline recorded in its cost."""
    return {
        sweep.get("cost", {}).get("vertex_location")
        for sweep in manifest.get("sweeps", [])
    }


def _recorded_here(manifest: dict[str, Any], routes: Mapping[str, str]) -> bool:
    """Whether a Baseline's recorded actual holds at this run's Vertex location.

    The Baseline identity names no location. So a recorded actual stands only
    where no model of this run changes its rate with the location, or where
    each sweep recorded the location this run has. The models are this run's
    routes and each model that the Baseline priced, which holds its served
    builds. A sweep that recorded no location does not match, and neither does
    a run with no location.
    """
    if not location_priced([*routes.values(), *_recorded_prices(manifest)]):
        return True
    here = run_location(os.environ)
    return here is not None and _recorded_locations(manifest) == {here}


def estimate(
    identity: dict[str, Any],
    routes: dict[str, str],
    node_tiers: Mapping[str, str],
    root: Path,
    cases: int | None = None,
) -> Estimate:
    """Price this sweep before it runs, from the merged Baselines.

    ``identity`` is the five-part Baseline identity this sweep would carry,
    ``routes`` is the requested route per tier, and ``node_tiers`` is the tier
    of each graph node that this run sends to a model. An exact identity match
    is a ``recorded`` number where :func:`_recorded_here` holds, and its
    counts are priced again otherwise; any other Baseline lends its token counts for
    those nodes, repriced with this run's models, for an ``estimated`` one. A
    node that the lender holds no count for makes the estimate ``unpriced``,
    and a line names each such node. The identity names no mode, so a
    ``recorded`` match also needs each sweep of the Baseline to hold a count
    for each node of this run and usage for no other node.

    ``cases`` is how many cases this run names. A lender's counts are a whole
    sweep's over however many cases it ran, so a run that names a different
    number is priced at the lender's mean per case over the named count, in
    either direction, and the line says so (#751). A whole-corpus figure quoted
    for one case asked for consent to four times the spend; a one-case lender
    quoting a whole sweep would ask for a thirteenth. ``None`` prices the whole
    sweep at the lender's own count.
    """
    baselines = _merged_baselines(root)
    lines: list[str] = []
    for directory, manifest in baselines:
        exact = manifest.get("identity") == identity
        if exact and not _recorded_here(manifest, routes):
            lines.append(
                f"{manifest.get('name')} ran this exact configuration at another"
                " location, or recorded none, so its token counts are priced"
                + (
                    " again at this run's location"
                    if run_location(os.environ) is not None
                    else " again with the regional premium, because this run"
                    " sets no location"
                )
            )
            continue
        if exact and _ran_these_nodes(directory, manifest, node_tiers.keys()):
            actual = _recorded_actual(manifest)
            if actual is not None:
                lines.append(
                    f"calibrated from {manifest.get('name')}, which ran this"
                    " exact configuration"
                )
                lines += _price_drift(manifest)
                return Estimate(label="recorded", amount_usd=actual, lines=tuple(lines))

    missing = sorted(
        tier for tier, route in routes.items() if unit_prices(route) is None
    )
    if missing:
        lines.append(
            "no price for " + ", ".join(f"{tier} ({routes[tier]})" for tier in missing)
        )
    for tier, route in sorted(routes.items()):
        prices = unit_prices(route)
        if prices is not None:
            lines.append(
                f"{tier} ({route}): ${prices.input_per_token * 1e6:.2f} in,"
                f" ${prices.output_per_token * 1e6:.2f} out, per million tokens"
            )
    if missing:
        return Estimate(label="unpriced", amount_usd=None, lines=tuple(lines))

    node_routes = {
        node: routes[tier] for node, tier in node_tiers.items() if tier in routes
    }
    borrowed = _borrow(baselines, node_routes, identity, cases)
    if borrowed is None:
        lines.append(
            "no merged Baseline to calibrate token counts from, so no amount"
            " can be stated"
            if not baselines
            else f"no sweep of the {len(baselines)} merged Baselines can be"
            " repriced for this run's nodes and routes, so no amount can be stated"
        )
        return Estimate(label="unpriced", amount_usd=None, lines=tuple(lines))
    lines += [
        f"the closest Baseline is not this configuration: {borrowed.source} {reason}"
        for reason in borrowed.differs
    ]
    if isinstance(borrowed, Unheld):
        lines += [
            f"this run sends {node} to a model, and {borrowed.source} holds no"
            " count for it, so no amount can be stated"
            for node in borrowed.nodes
        ]
        return Estimate(label="unpriced", amount_usd=None, lines=tuple(lines))
    lines.append(
        f"token counts borrowed from {borrowed.source}, each node repriced at"
        " this run's route for its tier"
    )
    if borrowed.scaled is not None:
        named, lender = borrowed.scaled
        lines.append(
            f"scaled to {named} of the lender's {lender} cases at its mean per"
            " case; cases differ in size, so this is a mean and not the named"
            " cases' own counts"
        )
    lines += _price_drift(_manifest_named(baselines, borrowed.source))
    return Estimate(
        label="estimated", amount_usd=borrowed.amount_usd, lines=tuple(lines)
    )


def _manifest_named(
    baselines: Sequence[tuple[Path, dict[str, Any]]], name: str
) -> dict[str, Any]:
    """The manifest the borrowing chose, for the lines that describe it."""
    return next(
        (manifest for _, manifest in baselines if manifest.get("name") == name), {}
    )


def _borrow(
    baselines: Sequence[tuple[Path, dict[str, Any]]],
    node_routes: Mapping[str, str],
    identity: dict[str, Any],
    cases: int | None,
) -> Borrowed | Unheld | None:
    """The most comparable Baseline's recorded token counts, at this run's prices.

    **The counts are borrowed, not the total.** Each of the lender's nodes
    runs on a tier in this run, and that tier has this run's route; so the
    node's recorded usage is priced at that route's rates, whatever tier the
    lender ran it on, and the sweep's cost falls out of
    :func:`~evals.harness.prices.price_calls` — the one costing path the
    recorded actual and CI's re-check already go through.

    **Which Baseline lends is a decision, not the directory order.** Token
    counts are counts of work, so a lender that ran a different framework
    selection or a different corpus did a different amount of it: a selection
    naming fewer packages fires a lane agent for fewer lanes on every case,
    and lending its counts understates by about that ratio. So the candidates
    are ranked by :data:`COMPARABLE_ON` and the best one lends — and whatever
    it still does not share is returned, because a number the contributor
    cannot see the caveat on is a number they cannot weigh.

    Ties break on the Baseline name, so one tree gives one answer.

    The mean across the chosen lender's sweeps, because one sweep is one
    sample and ``TUNING.md`` records what single-run numbers cost this
    project before.

    **A lender lends only when it holds a count for each node this run
    fires.** A lender that does not is passed over whole, so two Baselines
    never lend one figure. Where no lender holds each node, the first lender
    in the ranking comes back as :class:`Unheld`, to name the nodes.
    """
    ranked = sorted(
        baselines,
        key=lambda pair: (
            _mismatches(identity, pair[1].get("identity", {})),
            str(pair[1].get("name")),
        ),
    )
    first_unheld: Unheld | None = None
    for directory, manifest in ranked:
        priced = []
        lender_cases = 0
        source = str(manifest.get("name"))
        lender = manifest.get("identity", {})
        differs = _differences(identity, lender)
        unheld: list[str] = []
        for entry in manifest.get("sweeps", []):
            artifact = _lender_artifact(directory, str(entry.get("artifact", "")))
            if artifact is None:
                continue
            unheld = sorted(
                set(node_routes) - _held(artifact, lender.get("frameworks", []))
            )
            if unheld:
                break
            repriced = _reprice(artifact, node_routes)
            if repriced is not None:
                amount, lender_cases = repriced
                priced.append(amount)
        if unheld:
            first_unheld = first_unheld or Unheld(source, differs, tuple(unheld))
            continue
        average = mean(priced)
        if average is not None:
            scaled = None
            if (
                cases is not None
                and cases > 0
                and lender_cases > 0
                and cases != lender_cases
            ):
                average = average * cases / lender_cases
                scaled = (cases, lender_cases)
            return Borrowed(
                amount_usd=average, source=source, differs=differs, scaled=scaled
            )
    return first_unheld


def _lender_artifact(directory: Path, artifact_name: str) -> EvalArtifact | None:
    """One sweep of a lender, or ``None`` where it will not load.

    The name is joined here rather than by the caller, so the join and the
    check that it stayed inside the directory sit together. ``artifact`` comes
    off a committed manifest, and an absolute value replaces the left side of a
    join rather than extending it — the same shape found in two other places
    this audit round.
    """
    path = directory / artifact_name
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(directory.resolve()):
            return None
        return load_artifact(resolved)
    except RESOLVE_ERRORS:
        return None


def _ran_these_nodes(
    directory: Path, manifest: dict[str, Any], fired: Collection[str]
) -> bool:
    """Whether each sweep of a Baseline holds a count for each node of
    ``fired``, and recorded usage for no other node."""
    frameworks = manifest.get("identity", {}).get("frameworks", [])
    for entry in manifest.get("sweeps", []):
        artifact = _lender_artifact(directory, str(entry.get("artifact", "")))
        if artifact is None:
            return False
        unheld = set(fired) - _held(artifact, frameworks)
        if unheld or not set(baseline.usage_of(artifact)) <= set(fired):
            return False
    return True


def _held(artifact: EvalArtifact, frameworks: Sequence[str]) -> frozenset[str]:
    """Each node that one sweep of a lender holds a count for.

    That is each node with recorded usage, and each model node of the graph
    that the sweep's mode builds for ``frameworks`` with neither pass. A node
    of that graph with no usage fired on no case, so its count is zero. The
    sweep records no pass switch: a pass node holds a count only where the
    sweep recorded its usage. A framework outside :data:`PACKAGES` holds only
    its recorded usage.
    """
    built = model_nodes(
        [name for name in PACKAGES if name in frameworks],
        MODE_ENTRIES[artifact.mode],
        assertions=False,
        capability_reader=False,
    )
    return built | set(baseline.usage_of(artifact))


def _reprice(
    artifact: EvalArtifact, node_routes: Mapping[str, str]
) -> tuple[float, int] | None:
    """One recorded sweep's usage of this run's nodes, as if this run's models
    had served it, and the cases it ran.

    ``node_routes`` is this run's route for each node that it sends to a
    model: the route of the tier that this run gives the node. A node of the
    lender outside it adds nothing. ``None`` rather than a number whenever the
    answer would rest on a guess: a node provenance never recorded, a route the
    price map misses, or no call to price. The caller tries the next Baseline,
    and states ``unpriced`` when none answers — never a zero, which is the one
    outcome #334 forbids outright.
    """
    try:
        ran = len(artifact.ran_cases())
    except RESOLVE_ERRORS:
        return None

    calls: list[tuple[str, str, TokenUsage]] = []
    rates: dict[str, UnitPrices] = {}
    for node, usage in sorted(baseline.usage_of(artifact).items()):
        route = node_routes.get(node)
        if route is None:
            continue
        if not artifact.provenance.node_runs.get(node):
            return None
        prices = unit_prices(route)
        if prices is None:
            return None
        rates[route] = prices
        # The route stands where the served model would: in the hypothetical
        # this prices, the route is what serves the call.
        calls.append((route, route, usage))
    if not calls:
        return None
    return price_calls(calls, rates=rates).total_usd, ran


def _render(estimate: Estimate) -> str:
    headline = (
        f"no amount can be stated [{estimate.label}]"
        if estimate.amount_usd is None
        else f"${estimate.amount_usd:.2f} [{estimate.label}]"
    )
    body = "\n".join(f"  {line}" for line in estimate.lines)
    return f"\nthis run is expected to cost {headline}\n{body}"


def gate(
    estimate: Estimate,
    accept_cost: str | None,
    ask: Callable[[str], str] | None,
) -> float | None:
    """Take consent, or raise :class:`ConsentRefused`. Returns the accepted amount.

    ``None`` comes back when the contributor accepted ``unknown`` — a real
    acceptance of a cost nobody can state, and the one case the mid-run hold
    cannot measure against.
    """
    print(_render(estimate))
    if accept_cost is not None:
        return _accept_from_flag(estimate, accept_cost)
    return _accept_by_typing(estimate, ask or (lambda prompt: input(prompt)))


def _accept_from_flag(estimate: Estimate, accept_cost: str) -> float | None:
    if accept_cost.strip().lower() == UNKNOWN_COST:
        if estimate.amount_usd is not None:
            raise ConsentRefused(
                f"--accept-cost {UNKNOWN_COST} does not answer a stated estimate of"
                f" ${estimate.amount_usd:.2f}; accept the number instead"
            )
        print(f"accepted {UNKNOWN_COST}: no amount could be stated, and you said so")
        return None
    accepted = _above_zero(dollars(accept_cost, f"--accept-cost {accept_cost!r}"))
    if estimate.label in CAP_LABELS:
        return _cap(accepted)
    if estimate.amount_usd is None:
        raise ConsentRefused(
            f"no amount can be stated, so ${accepted:.2f} answers nothing;"
            f" pass --accept-cost {UNKNOWN_COST} to accept a cost nobody can state"
        )
    if estimate.amount_usd > accepted:
        raise ConsentRefused(
            f"the estimate is ${estimate.amount_usd:.2f} and you accepted"
            f" ${accepted:.2f}; raise --accept-cost to proceed"
        )
    print(f"accepted ${accepted:.2f}")
    return accepted


def dollars(text: str, source: str) -> float:
    """``text`` as an amount of dollars, or raise :class:`ConsentRefused`."""
    try:
        amount = float(text)
    except ValueError as exc:
        raise ConsentRefused(
            f"{source} is neither a number of dollars nor the word {UNKNOWN_COST!r}"
        ) from exc
    # `float()` takes "inf" and "nan", and neither is a number of dollars.
    # Both satisfy any stated estimate, because `x > inf` and `x > nan` are
    # False -- so either one turns this gate off and, passed to `hold`, turns
    # it off for every step the run has left. A negative one accepts a spend
    # by claiming to accept less than nothing.
    if not math.isfinite(amount) or amount < 0:
        raise ConsentRefused(
            f"{source} is not an amount of money; state the dollars you accept"
        )
    return amount


def _above_zero(accepted: float) -> float:
    """``accepted``, or raise :class:`ConsentRefused` for an amount of $0.

    The one reader of the refusal of an acceptance of $0, on each label.
    :func:`hold` gives the first step no bound, so no first step can stay
    inside $0.
    """
    if accepted == 0:
        raise ConsentRefused(
            "an acceptance of $0.00 cannot hold the first step, because no"
            " charge is known before it; nothing was spent. State an amount"
            " above $0"
        )
    return accepted


def _cap(accepted: float) -> float:
    """Accept ``accepted`` as a cap on a run with no estimate, and say what it means."""
    print(
        f"accepted ${accepted:.2f} as a cap. No estimate exists before the"
        " calls.\n"
        "  A step is one call of a replay, or one case of a sweep, or N cases with"
        " --cases-in-flight N.\n"
        "  The run stops before a step when the spend so far plus the dearest"
        " step so far pass the cap.\n"
        "  The first step runs with no bound, so it can pass the cap by what it"
        " costs above the cap.\n"
        "  A later step can pass the cap by what it costs above the dearest step"
        " before it.\n"
        "  On a route with a price, the count leaves out the output of a failed"
        " attempt, and the higher rate of a long prompt.\n"
        "  The count leaves out a call that reported no usage inside a node that"
        " makes several calls.\n"
        "  A step with a case where a model call failed or wrote nothing counts at"
        " the dearest step with a known spend, or at what its calls reported where"
        " that is more."
    )
    return accepted


def _accept_by_typing(estimate: Estimate, ask: Callable[[str], str]) -> float | None:
    """Type the amount back. An enter or a ``y`` never proceeds."""
    if estimate.label in CAP_LABELS:
        typed = ask(
            f"\ntype a dollar amount to cap the run, or {UNKNOWN_COST!r} to run with"
            " no cap, or anything else to stop: "
        ).strip()
        if typed == UNKNOWN_COST:
            return None
        return _cap(_above_zero(dollars(typed.lstrip("$"), repr(typed))))
    prompt = (
        f"\ntype {estimate.offer!r} to accept, or anything else to stop: "
        if estimate.amount_usd is None
        else f"\ntype the amount ({estimate.offer}) to accept, or anything"
        " else to stop: "
    )
    typed = ask(prompt).strip()
    if typed.lstrip("$") != estimate.offer:
        raise ConsentRefused(
            f"{typed!r} is not {estimate.offer!r}; nothing was spent."
            " Accepting a cost means typing it, so a habit cannot do it for you"
        )
    if estimate.amount_usd is None:
        return None
    return _above_zero(estimate.amount_usd)


def hold(
    accepted: float | None,
    steps: Sequence[Sequence[NodeRun]],
    remaining: Sequence[str],
    ask: Callable[[str], str] | None,
    *,
    ran: int,
    unit: HoldUnit = "case",
    floors: Collection[int] = (),
) -> float | None:
    """Before the next step: does the spend so far plus a bound for the next
    step stay inside what was accepted?

    ``steps`` holds the node runs of each step that ran: a batch of cases of a
    sweep, or one call of a replay. The bound for the next step is the
    dearest step so far, through :func:`spent`, because no step's cost is
    known before it runs. Before the first step the bound is zero, so the
    first step runs on any accepted amount; :func:`gate` refuses an acceptance
    of $0.

    ``floors`` holds the index of each step whose node runs are a floor on its
    spend, because a model call of a case failed or wrote nothing. Such a
    step counts at the dearest step whose spend is known, or at its floor where that
    is more.
    Where no step has a known spend, :class:`ConsentRefused` stops the run.
    A caller whose estimate states an amount passes no ``floors``.

    Returns the amount now in force — the same one, or a freshly accepted
    larger one. Raises :class:`ConsentRefused` to stop the run, which the caller
    turns into a written artifact rather than a lost one. :func:`spent` raises
    it too, where a call on a route with no price reported no charge, or a
    call on a priced route reported no token usage.

    **The re-prompt offers the whole sweep, never the sunk spend.** Accepting
    what is already spent would put the run over its own figure again on the
    very next case, so a single overrun would become a prompt at every
    remaining step. What the contributor is asked for instead is the
    projection — the spend so far, plus the same per-case rate over the cases
    still to run — so one overrun adds one prompt and the next one means the
    rate moved again. ``ran`` is how many cases or calls ``steps`` holds,
    which is what turns a total into a rate.

    ``unit`` names what ``ran`` and ``remaining`` count in the messages: a case
    for a sweep, a call for a replay, which holds between calls.
    """
    if accepted is None:
        return None  # accepted ``unknown``: there is nothing to measure against
    amounts = [spent(step) for step in steps]
    known = [amount for at, amount in enumerate(amounts) if at not in floors]
    if floors and not known:
        raise ConsentRefused(
            f"stopping: each step so far holds a {unit} where a model call failed or"
            " wrote nothing, so the spend so far is not known"
        )
    bound = max(amounts, default=0.0)
    so_far = sum(
        max(amount, *known) if at in floors else amount
        for at, amount in enumerate(amounts)
    )
    if so_far + bound <= accepted:
        return accepted
    print(
        f"\nspent ${so_far:.2f}, and the next step may cost ${bound:.2f}, the"
        f" dearest step so far. Together they pass the ${accepted:.2f} you"
        f" accepted. {len(remaining)} {unit}(s) have not run:"
        f" {', '.join(remaining)}"
    )
    if ask is None:
        raise ConsentRefused(
            f"stopping: ${so_far:.2f} spent and up to ${bound:.2f} for the next"
            f" step pass ${accepted:.2f} accepted, and --accept-cost leaves no"
            " hand here to accept more"
        )
    projected = so_far + (so_far / ran) * len(remaining) if ran > 0 else so_far
    return _accept_by_typing(
        Estimate(
            label="estimated",
            amount_usd=projected,
            lines=(
                (
                    f"${so_far:.2f} spent over {ran} {unit}(s), and"
                    f" {len(remaining)} to run at the same rate"
                ),
            ),
        ),
        ask,
    )
