# 169. The Settings page changes each sampling value

- **Status**: accepted
- **Date**: 2026-12-10
- **Effort**: [#2668](https://github.com/mstarks01/katra/issues/2668), map
  [#2665](https://github.com/mstarks01/katra/issues/2665)
- **Amends**: [ADR 0098](0098-the-settings-page-changes-each-tier-s-thinking-level.md)
- **Amended by**: [ADR 0170](0170-a-node-override-and-review-independence-are-deployment-settings.md),
  which makes review independence editable
- **Relates to**: [ADR 0091](0091-the-settings-page-reads-the-loaders-own-rules.md)
- **Evidence**: `tests/test_settings_page.py`
  (`test_each_sampling_value_changes_with_a_note`),
  `tests/test_settings_save.py`
  (`test_a_sampling_value_its_loader_refuses_is_refused_on_its_row`)

## Context

ADR 0098 let the page change the thinking level of each tier and kept the
other sampling fields shown only. The reason was that a change makes each run
uncertified until a sweep measures it. That reason applies to the thinking
level too, and the page already changes it. So the reason does not stop an
edit; it is a fact that the administrator needs to see.

## Decision

The page changes each offered sampling param of each tier: temperature, top p,
seed, max output tokens, constrain output and structured output. The control
of each param comes from the schema of the sampling loader: a choice of a
closed set, a switch for a boolean, or a number with its kind and its range.
A save checks each value with the loader's own parse and model, and a refused
value shows on its row.

Each row states that a change makes each run uncertified. While "Require a
certified configuration" is on, the panel also warns that each run then
withholds its report.

Review independence stays shown only.

## Consequences

An administrator can tune the sampling of a tier without a variable in the
command that starts the app. A run on a changed value has the
**Certification** `uncertified`, and under "Require a certified
configuration" its report is withheld until a sweep blesses the new
fingerprint. A value that depends on the model, such as a temperature on a
Claude generation that refuses one, is still refused by the build, for the
whole save.
