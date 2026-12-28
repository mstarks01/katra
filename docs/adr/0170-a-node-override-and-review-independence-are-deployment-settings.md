# 170. A node override and review independence are Deployment Settings

- **Status**: accepted
- **Date**: 2026-12-10
- **Effort**: [#2669](https://github.com/mstarks01/katra/issues/2669), map
  [#2665](https://github.com/mstarks01/katra/issues/2665)
- **Amends**: [ADR 0136](0136-a-node-may-name-its-own-model.md), which gives
  an override no variable, and
  [ADR 0169](0169-the-settings-page-changes-each-sampling-value.md), which
  keeps review independence shown only, as
  [ADR 0098](0098-the-settings-page-changes-each-tier-s-thinking-level.md) does
- **Relates to**: [ADR 0091](0091-the-settings-page-reads-the-loaders-own-rules.md),
  [ADR 0132](0132-independence-compares-the-source-vendor-of-each-model.md),
  [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md)
- **Evidence**: `tests/test_model_tiers.py` (`TestNodeVariables`),
  `tests/test_settings_save.py` (`TestReviewIndependence`),
  `tests/test_settings_page.py`
  (`test_each_node_but_a_re_ask_has_an_override_vendor_and_model`),
  `tests/test_browser.py`
  (`test_the_settings_page_sets_a_node_override_and_shows_a_breach`)

## Context

ADR 0136 lets a node run on its own `(vendor, model)` pair, an override. Only a
`[nodes."<node>"]` table in `config/model_tiers.toml` sets one, because a node
key holds a `/`. Only the same file sets `review_independence`.

A policy other than `shared` needs a critic override for each framework. So an
administrator who wants an independent critic must edit a file and restart,
while the Settings page changes each other model setting. The `/` in a key is
a gap in the code, not a reason to keep the setting out of the page.

## Decision

**Each node that can carry an override, except a lane key, has two Deployment
Settings: a vendor and a model.** The variables are
`KATRA_MODEL_NODE_<NODE>_VENDOR` and `KATRA_MODEL_NODE_<NODE>_MODEL`. `<NODE>`
is the node key in capitals, with `_` for `/`: `critic/stride` gives
`KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR`. `katra.model_tiers.node_env_vars_for`
is the one spelling. The nodes are `VARIABLE_OVERRIDE_NODES`: each LLM node
that `is_override_key` accepts, from `LLM_NODES` and so from the framework
registry. A test holds the variables distinct. Code decides each of these
facts.

**A lane key stays file-only.** The packages import `katra.model_tiers`, so
the loader cannot list the lanes of a package (`framework_of_lane_key`). The
list of variables must be closed: the loader refuses each other
`KATRA_MODEL_*` variable, and the page has one entry for each variable of
`deployment_variables()`. A lane name also holds a `-`, which a variable name
cannot hold. The page shows a lane override from the file and does not change
it.

**Review independence is a Deployment Setting:
`KATRA_MODEL_REVIEW_INDEPENDENCE`.** Its value is one of the closed set of the
`ReviewIndependence` Literal: `shared`, `distinct_model` or
`distinct_source_vendor`. Pydantic refuses each other value, and the page
offers the set as a choice. `KATRA_MODEL_REVIEW_VENDOR` and
`KATRA_MODEL_REVIEW_MODEL` keep the message that names the critic override.

**The settings have priority over the model tier file, in the order of the
tier settings.** The process environment wins, then a row that the Settings page
saved, then the file. The loader folds a node pair into `[nodes."<node>"]`
through the same function that folds a tier pair into `[tiers.<tier>]`
(`_apply_pair`). A vendor with no model is refused. A model alone changes the
model of an override that the file sets, and with no vendor from any source
the loader refuses the table.

**`recritic/<framework>` has no setting.** It follows `critic/<framework>`
through `setting_node`, as ADR 0136 decides. The page shows "Follows
critic/<framework>" and no control.

**The loader's check stays the one reader of review independence.** A save
builds the Deployment, so it runs the loader. Where the check refuses the
critic of a framework and no other rule refuses the load, the loader raises
`IndependenceBreach`, which holds each breach as data: the framework, the
analysis node, the critic and what the two share. The save puts the breaches
on the row of review independence, and the page writes one line for each
framework from the fields. The page holds no copy of the rule. Code decides the
breach; no model decides any part of this change.

**The page shows the choice in "Advanced: node overrides".** Each node has
"Runs on": its tier or "An override". "An override" starts on the pair of the
tier where the tier has one, and shows a vendor choice and a model field. A
node runs on an override where its vendor row has a value, as the loader
reads it. A choice of the tier resets both rows. The page cannot remove an override that the process environment or
the file sets, so it changes only the vendor and the model of such an
override. The vendor of an override counts as a vendor that the page shows
under Vendor access.

## Consequences

- An administrator can set an independent critic on the Settings page, and
  a deployment can set one from its environment, with no file edit.
- A change to an override makes each run uncertified until a sweep measures
  it, because the override changes the requested route of its node. A change
  to the policy does not, because review independence is outside the
  **Execution Identity**.
- The sampling block of an override stays file-only, in `config/sampling.toml`.
  An override with no block uses its tier's block, so an override on a model
  with a lower output ceiling than the tier's block asks for is refused by the
  build, for the whole save.
- A file override stays an override on the page. To run such a node on its
  tier, remove the table from the file.
