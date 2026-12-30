# 133. A typed amount caps a run whose spend is known after each call

- **Status**: accepted
- **Date**: 2026-11-24
- **Effort**: [#764](https://github.com/mstarks01/katra/issues/764)

## Context

The maintainer approves a paid run by a dollar amount. A route through
OpenRouter has no unit price: one slug reaches many endpoints at many rates, and
`evals/harness/prices.py` does not take a price from another vendor's entry. So
the estimate gate labelled such a run `unpriced`, accepted only `unknown`, and
the spend hold then had no amount to compare with. A live run on such a route
had no spend limit.

OpenRouter reports the whole charge of each call after the call, under the
`direct` charge arrangement (`docs/research/openrouter-reported-charge.md`).
`katra.charges.records_reported_charge` is the rule for that.

## Decision

**An unpriced estimate takes a typed amount as a cap where the spend of each
call is known after the call.** The label is `charged` where a route has no price and
each such route reports the whole charge of a call. The label is `capped` where
each route has a price.

- `consent.with_cap_label` makes both labels from an `unpriced` estimate. The
  sweep and each replay call it, over the routes that the run calls.
- The gate takes a number for a `capped` or a `charged` estimate as a cap, and
  says that no estimate exists before the calls. It also takes `unknown`, which
  runs with no cap. It still refuses an infinite, a not-a-number and a negative
  amount, and it still refuses a number for an `unpriced` estimate.
- `consent.spent` counts a node run on a route with no price at its reported
  charge, once for each attempt. Such a run that reports no charge stops the
  run. So does a run on a priced route that reports no token usage, or zero
  tokens.
- A model call can fail or write nothing, and that call reports no usage.
  Under these two labels, the hold counts its step at the dearest step with a
  known spend, and stops the run where no step has one. Under a stated estimate
  the step counts at the calls that reported.
- **Before each step, the hold stops the run when the spend so far plus the
  dearest step so far passes the accepted amount.** A step is a batch of cases
  of a sweep, or one call of a replay. This rule applies to every run, priced
  or charged.
- The first step has no bound, because no charge is known before it. A
  reported charge above `katra.charges.MAX_CALL_CHARGE_USD` is not recorded, so
  the first call then stops the run on its missing charge.

## Considered options

- **Price the route at the dearest endpoint of the slug.** Rejected:
  `prices.py` refuses a third party's rate for a gateway route, and the dearest
  endpoint changes without a sign here.
- **Bound the next step by the mean step so far.** Rejected: a step dearer than
  the mean takes the run past the amount more often. The dearest step so far is
  larger or equal.
- **Compare only the spend so far, after the step.** Rejected: the last step
  then always runs past the amount by up to one step.

## Consequences

A run through OpenRouter can be approved by a dollar amount. A step dearer than
every earlier step can still take the run past the amount, and the first step
always runs. A priced sweep can stop one batch earlier than a comparison of the
spend alone would stop it.

On a route with a price, the count leaves out the output of a failed attempt, and
the higher rate that the price map holds for a long prompt of some models. It
also leaves out a call with no usage inside a node that makes several calls. The
true spend can pass the amount by that too.
