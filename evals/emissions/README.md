# Archived emissions

What `extract` and `assert` said in sweeps this repository paid for, kept so
that a scorer, a normalizer, a gate or a reference that moves afterwards can be
applied to the same emissions with no second run.

Each sweep is its artifact, `<name>.json`, beside the directory
`<name>.reports/` the sweep wrote. An extraction or end-to-end sweep's
directory holds one `<case>.extraction.json` per case: what the node emitted
under `raw`, the model and gate verdict the sweep scored on the day, and under
`repair` what the repair node returned where one ran. An assertion sweep's holds
one `<case>.assertions.json`: the proposal, and the catalog the resolver built
on the day. The artifact records the commit, whether the tree was clean, the
corpus digest, the models and the instruction digest of the node, so the
replay places each sweep on an arm from the record rather than from its name.

An arm is also the input that the route read. A sweep today records the digest
of each case's rendered Sources in `rendered_sources`, and the replay pools the
sweeps whose digests agree. No sweep in this archive records that block. The
commit does not identify the input either, because one commit ran several
input sets here. So the replay pools none of these sweeps by itself, and it
prints `NOT POOLED` with the names. To pool sweeps that read one input, name
their arm with `--arm LABEL=GLOB`, where the glob matches the artifact file
names. Repeat the option for each arm.

Replay them with:

```sh
python -m evals.harness.run replay evals/emissions/*.json \
  evals/emissions/20260914T201030Z-assert-model-benchmark/*.json --out /tmp/replay.json
```

`tests/test_evals_replay.py` holds every artifact here to the loader, to one
arm, and to a replay that runs.

To add a sweep, copy its artifact and its `.reports/` directory from
`evals/runs/` unchanged. Do not rewrite a file: the bytes are what the sweep
wrote, and `evals/harness/archive.py` names the spelling each kind carries.

## Read an archived file

An archived file holds the schema of the day its sweep ran. Today's model
classes refuse some of its fields. Do not validate an archived file with a
model class directly. Use the reader for its kind. This applies to the files
here and to each Baseline's `.reports/` directory.

| File | Reader |
| --- | --- |
| `<case>.report.json` | `evals.harness.bundle.read_report` |
| a System Model file, or a report's `system_model` | `evals.harness.bundle.stored_model`, which reads the schema only, or `evals.harness.reference.load_model_file`, which also runs the validity gate |
| a corpus case's `model.json` | `evals.harness.reference.load_case`, which runs the validity gate |
| `<case>.drafts.json` | `evals.harness.bundle.runs_from_reports` |
| one lane batch of `<case>.proposals.json` | the table `evals.harness.fan_in_accounting.ARCHIVED_BATCHES`: `katra.frameworks.stride.record.ArchivedThreatProposals` for STRIDE, `katra.frameworks.asvs.record.RequirementProposals` for ASVS |
| `<case>.extraction.json` | `evals.harness.bundle.extractions_from_reports` |
| `<case>.assertions.json` | `evals.harness.bundle.assertions_from_reports`, or `evals.harness.bundle.heads_from_reports` for a head-only sweep |

- `evals.harness.bundle.read_report` and `evals.harness.bundle.stored_model`
  move the quote fields of an element (`source_excerpt`, `source_label`,
  `source_speaker`) into `citations`. `katra.system_model.SystemModel` refuses
  these fields.
- `katra.frameworks.stride.record.ArchivedThreatProposals` reads a claim with
  no `attacker_position` as `None`.
- A stored lane batch holds an `invalid` list. Each batch type of
  `evals.harness.fan_in_accounting.ARCHIVED_BATCHES` reads it from the parsed
  JSON with `model_validate`, and refuses it with `model_validate_json`.
- An archived file can hold a version 1 flow ID, such as
  `flow:colleague-to-identity-broker:sign-in`. The corpus holds version 2,
  such as `flow:entity:colleague>process:identity-broker>sign-in`.
- `evals.harness.bundle.assertions_from_reports` changes each old flow ID as
  it reads. `evals.harness.bundle.extractions_from_reports` derives each ID
  again from the element names. The other readers keep each flow ID as stored.
- To change the flow IDs that the other readers keep, make the table with
  `evals.harness.flow_ids.current_flow_ids` from the archived System Model.
  Then apply the table with `evals.harness.flow_ids.lift_value`.

## What each sweep here is

| Sweep | Mode | What it measures |
| --- | --- | --- |
| `20260914T2200Z-extract-preflight-01`, `20260914T2205Z-extract-sweep`, `20260914T2230Z-extract-before-r*`, `20260914T2300Z-extract-after-r*` | extraction | the `extract.md` edit of #925, five runs each side |
| `20260914T201030Z-assert-model-benchmark` | assertions | three models on the `assert` node, #926 |
| `20260916T-assert-step6` | assertions | the `assert` edit of #978 that lists principals and credentials as subjects, case 01, five runs on the after side in `luna-after-r*`, and five runs each side in `terra-before-r*` and `terra-after-r*`; `RECALL_RUNS` in `evals/harness/promotion.py` reads `luna-after-r*` |
| `20260916T-assert-holdouts` | assertions | the same edit on the holdout cases 04, 09, 11 and 13, five runs each side on luna (#985); `RECALL_RUNS` reads `luna-after-r*` |
| `20260917T-arms-luna-pro` | heads | the head over 13 cases, one repeat, on luna-pro |
| `20260918T-placement-rule` | extraction | the placement rule of #1068, five runs each side |
| `20260919T-naming-rule` | extraction | the `extract.md` edits of #1076 and #1078, three runs |
| `20261005T-revert` | extraction | `extract.md` and the extraction schema head as they stand since #1474, all 15 cases, five runs (QA-2026-10-05-01-E1) |
| `20261012T-assets-rule6` | extraction | the rule 6 asset definitions of #1629, all 16 cases, five runs (QA-2026-10-12-01-E10); `20261005T-revert` is its before side |
| `20261015T-rule4-app-process` | extraction | the rule 4 reword of #1735 (an app is a Process where the text gives it behaviour), all 16 cases, five runs (QA-2026-10-15-02-E3); `20261012T-assets-rule6` replayed on the main corpus is its before side |
| `20261015T-rule6-bcd` | extraction | the rule 6 narrowing of #1734 (`business-critical-data` is the operating records no other tag names), all 16 cases, five runs (QA-2026-10-15-02-E4); `20261012T-assets-rule6` is its before side |
| `20261015T-rulings-refuted` | extraction | three ruled conventions as sentences on top of #1734 and #1735, all 16 cases, five runs (QA-2026-10-15-03-E1, refuted, never merged); `20261015T-rule4-app-process` is its before side for losses and `20261015T-rule6-bcd` for the tag |
| `20261016T-rulings-two-sentences` | extraction | two corrected sentences for the console and the third-party rulings on top of #1749, all 16 cases, three runs and a case 14 pre-flight on luna through OpenAI (QA-2026-10-15-03-E2, refuted, never merged); `20261015T-rule4-app-process` is its before side, on another route |
| `20261016T-rulings-exclusion` | extraction | the two corrected sentences plus the exclusion for a hosted service that is the described system, all 16 cases, five runs and a case 12 pre-flight on luna through OpenRouter flex (QA-2026-10-15-03-E3, null, never merged); `20261015T-rule4-app-process` is its before side for losses, on the same route, and `20261015T-rule6-bcd` for the tag |
| `20261017T-1813-name-rule` | extraction | the rule 3 sentence of #1813 (a `name` needs a Latin letter or digit, and the text's own spelling goes in `notes`), all 16 cases, five runs on each side on luna through OpenRouter flex: `before-r*` at `bbe33ef8`, `after-r*` at `7cc94c19` (QA-2026-10-17-01-E1, inconclusive) |
| `20261031T-diagram-input` | extraction | a `diagram` source against the description, all 16 cases, four sweeps on each side and a case 01 pre-flight on luna through OpenRouter at `ab7dc98d`: `description-r*` over `evals/corpus`, `diagram-r*` over the corpus `QA-2026-10-31-03/build_corpus.py` writes (QA-2026-10-31-03-E1, supported) |
| `20261031T-diagram-shape` | extraction | the shape-states-type register sentence (candidate `98ac260b`, not merged): `clean-after-r*` over the export diagrams at the candidate, `drawn-before-r*` at `47e995b4` and `drawn-after-r*` at the candidate over the drawn set in `QA-2026-10-31-04/drawn`, all 16 cases, four and three sweeps, and a drawn pre-flight on case 01 (QA-2026-10-31-04-E1, refuted); `20261031T-diagram-input/diagram-r*` is the clean before side |
| `20261031T-diagram-narrow` | extraction | two narrower register candidates, neither merged: `cylinder-*` at `07134ed8` (a cylinder states a data store) and `note-*` at `2c703c76` (the export states its shape convention in a comment), each over the clean diagrams and the drawn set, all 16 cases, and an E2 pre-flight on case 10 (QA-2026-10-31-05-E1 refuted, E2 inconclusive) |
| `20261101T-diagram-structure` | extraction | the structure reader of ADR 0121: `arch-*` over the architecture set and `drawn-*` over `QA-2026-10-31-04/drawn`, four runs each side, before at `480ef2c3` and after at `8c0f11a4` (QA-2026-11-01-01-E1, refuted); `e2-drawn-*` over the drawn set, four runs each side, before at `480ef2c3` and after at `efc0087b` (QA-2026-11-01-01-E2, supported) |
| `20261101T-diagram-note-confirm` | extraction | the shape-convention comment (candidate `2c703c76`): `note-clean-r4` completes the four clean sweeps begun in `20261031T-diagram-narrow`, and `drawn-before-r*` at `f921e691` and `drawn-after-r*` at the candidate ran in turn, five each, over `QA-2026-10-31-04/drawn` (QA-2026-10-31-06-E1, supported) |
| `20261205T-2542-assumption-rule` | extraction | the rule 8 sentence of #2542 (a `technology` or `protocol` that no source names is an inference), candidate `8c8b359e`, not merged: `before-r*` at `a9f2383d` and `after-r*` at `d1920c5a`, which adds the candidate's diff to it, all 21 cases, five sweeps a side on luna through OpenRouter flex; both arms carry the corpus edit of #2548 (QA-2026-12-05-01-E1, refuted) |
| `20261220T-2804-extract-thinking` | extraction | `thinking = "low"` on the `extract` node, with no code change: `<case>-default-r*` and `<case>-low-r*` at `365f5703`, cases 01, 14 and 16, five runs an arm in turn, on gemini-3.8-flash through Vertex AI at location `us` (QA-2026-12-20-02-E1, inconclusive) |

`20261017T-1813-name-rule/after-r*` ran `extract.md` as it stands at `7cc94c19`.
To price a later `extract.md` change, replay that arm as the before side if the
prompt has not moved since, and say so in the experiment row:

```sh
python -m evals.harness.run replay evals/emissions/20261017T-1813-name-rule/after-r*.json \
  --arm 'after=after-r*'
```

The heads sweep reads through `extract` and `assert` and keeps the catalog its
own run gated, so `replay` grades it against the signed reference without
re-resolving against the blessed model.

The naming sweeps are one side. `r1..r3` ran on `d42e8f6` with rule 3's naming
exception from #1076 and the shorter asset vocabulary from #1078; **the other
side is `20260918T-placement-rule/after-r1..r5`**, which ran on `fcf08fb`
before either. They sit apart because they measure different edits on different
commits, and the arm a reader wants is the one the record names rather than the
one the directory does. The corpus moved between them, so replay both sides
rather than reading a recorded figure off either:

```sh
python -m evals.harness.run replay evals/emissions/20260919T-naming-rule/r*.json --arm 'naming=r*'
python -m evals.harness.run replay evals/emissions/20260918T-placement-rule/after-r*.json \
  --arm 'placement=after-r*'
```

Read on 2026-09-19, `found` per sweep goes 114.8 to 128.3, which is 6.6 sd on
the before arm's own spread; `endpoint_unaligned` falls 8.6 to 1.3 and
`respelled` 4.0 to 0.3, and those two carry 11 of the 13.5. A flow ID derives
from its endpoints, so a flow the aligner could not match counted as lost.
`renamed` does not move, so the rule made names resolvable rather than more
numerous. Three runs rather than five: run 3 gated a Tier 1 failure on
07-cicd-store-deploy, where a model wrote a sentence into an assumption's
`attribute` field — the defect #1080 answers — and the operator's `set -e`
ended the loop.

The placement sweeps are the two sides of one `extract.md` edit on one commit
range. `before-r1..r5` ran on `fcf08fb`, where ADR 0039 had freed `trust_zone`
and the prompt said only not to choose a zone to fill the field; `after-r1..r5`
ran with the rule that names the three patterns a placement must not come from.
Score them with `docs/research/probe_placements.py`, which reads each case's
signed `network-membership` rows and charges every emitted component against
them.
