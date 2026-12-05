# 159. A stated technology or protocol that no source states gets a mark

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: [#2542](https://github.com/mstarks01/katra/issues/2542)
- **Amends**: [ADR 0157](0157-code-refuses-what-it-can-prove-wrong-and-marks-the-rest.md),
  which left this source check for its own decision

## Context

ADR 0157 marks a stated control that no word of its cited Source states. It
left the same check for the other stated attributes open, because the first
count was not rare: 149 of 1,549 stated `technology` and `protocol` values in
the archived reports share no word with the excerpt of the Source they cite.

The #2542 work sorted those values into four classes:

- a synonym or a short form, such as "Postgres" for "PostgreSQL";
- an inferred value with an Assumption;
- an inferred value with no Assumption, such as "HTTPS" on a flow whose Source
  names no transport;
- a value that no Source supports.

Only the last two are a fact that the report states and that no Source
states. Extraction rule 8 already asks for an Assumption on each inferred
value.

## Decision

**The validity gate reads each stated `technology` and `protocol` against the
Source its element cites, and marks a value that shares no word with it.**
The check follows ADR 0157 in each other respect.

- **The rule.** A value is marked where its cited Source holds none of its
  content tokens and none of their equivalent names, and no Assumption covers
  that element and that attribute. The check reads the whole cited Source,
  not the excerpt. `katra.basis.read_attributes` is the one reader. A value
  that `held_state` does not read as `stated`, such as `unknown`, a hedge that
  starts with it, or `none`, is not read.
- **The table of equivalent names.** `ATTRIBUTE_EQUIVALENTS` is a closed table
  keyed by the two attributes. A row is a general kind name or a short form
  that a writer uses for the same product, and each row has its reverse. An
  encryption word is not a row for an application protocol: "TLS" does not
  state "HTTPS" (row 7 of `evals/corpus/01-payments-checkout/corrections.md`).
- **The mark.** The report carries each flag in `unbased_attributes`, beside
  the attribute, as "No source states this value", with the words the check
  searched for. The page, the Markdown export, the JSON export and `/v1` show
  it. A flag rides a pause and a resume in the job's checkpoint. The report
  keeps a flag only where its model still states the value with no
  Assumption, and its load check refuses any other flag.
- **The bound.** The check spends its own `MAX_SCAN_WORK`, so the two source
  checks of one job read at most twice that budget. The worst corpus case
  spends 20,028 source characters, about 1,000 times under the budget. A value
  that the stopped scan reaches is neither read nor marked.
- **The rate.** Each job writes one log line with two counts: the values the
  check read and the values it marked. The line holds no value, no element
  name and no source text.

**The measured rate.** Over 5 fresh extraction sweeps of the 21 corpus cases
(QA-2026-12-05-01, the before arm), the check marks 2 of 342 values (0.6%). On
the blessed corpus models it marks none of 75 values, and a test holds that.
The #2542 script read the archived reports with the same table and the same
Assumption rule, and marked 129 of 1,549 values (8.3%); most of those reports
ran on earlier extraction prompts. The live rate on submitted
descriptions is unmeasured, and the log line measures it.

## Consequences

- A reader sees a stated `technology` or `protocol` that no Source states,
  and the words the check searched for.
- A prompt sentence that asks extraction to record such a value as an
  Assumption cost three extraction scores more than half a standard deviation
  (QA-2026-12-05-01-E1), so the mark, not the prompt, carries this check.
- Schema version 4.3 adds `unbased_attributes`. A route that parses a stored
  4.2 job record answers `409`.
