# Research records

Evidence for decisions taken elsewhere. Each file answers one ticket's question,
records what a probe returned, and rules nothing.

**Read these as evidence, not as current behaviour.** Each file is frozen at its
date. Where one describes a dependency, check the pin it was probed against
before you rely on it — `pyproject.toml` holds what this repo runs today.

**Do not edit a file here to bring it up to date.** Its value is being the
record that a decision cites. Supersede it with a new file and a new ticket. The
`probe_*.py` scripts are excluded from `ruff` in `pyproject.toml` for the
same reason, so a lint cannot rewrite an artifact an ADR points at.

## What is here

| File | Ticket | Date | Probed against |
| --- | --- | --- | --- |
| `adk-nongemini-adapters.md` | #4 | 2026-07-26 | `google-adk==2.5.0` |
| `litellm-sole-adapter.md` | #8 | 2026-07-27 | `google-adk==2.5.0`, `litellm==1.93.0` |
| `vendor-sampling-support.md` | #12 | 2026-07-27 | `google-adk==2.5.0` |
| `litellm-buildtime-gate.md` + `probe_litellm_buildtime_gate.py` | #13 | 2026-07-28 | `litellm==1.93.0` |
| `litellm-reasoning-surface.md` + two `probe_litellm_reasoning_*.py` | #15 | 2026-07-28 | `litellm==1.93.0` |
| `transcript-exports.md` | #51 | 2026-07-31 | — |
| `asvs-representation.md` + `asvs-l1-subjects.csv` | #160 | 2026-08-12 | — |
| `system-model-evolution.md` + `probe_model_vocabulary.py` | #483 | 2026-09-04 | repo `c901d7e`, CycloneDX 1.7 |
| `repository-evidence.md` | #484 | 2026-09-08 | repo `a7553a1`, SARIF 2.1.0 errata 01, GitHub REST 2022-11-28 |
| `openrouter-served-model.md` + `probe_openrouter_served_model.py` | #806 | 2026-09-11 | `litellm==1.97.0`, repo `b9c9be8`, OpenRouter live API |
| `openrouter-pricing.md` + `probe_openrouter_pricing.py` | #822 | 2026-09-11 | `litellm==1.97.0`, repo `d7cfe17`, OpenRouter live catalogue |
| `openrouter-reported-charge.md` + `probe_openrouter_reported_charge.py` | #822 | 2026-09-11 | `litellm==1.97.0`, ADK 2.5.0, OpenRouter live API |
| `assertion-readers.md` + `probe_assertion_facts.py` | #926 | 2026-09-14 | repo `f86ca62` |
| `structured-output-shapes.md` + `probe_structured_output_shapes.py` | #942 | 2026-09-14 | `litellm==1.97.0`, repo `bf5fc4d`, Google AI Studio via OpenRouter |
| `system-model-bottleneck.md` + `evals/harness/bottleneck.py` | #1033 | 2026-09-18 | repo `756b065`, the archived arm sweep of #1003 |
| `undecidable-crossings.md` + `undecidable-crossings.csv` | #1052 | 2026-09-18 | repo `2e08836`, the thirteen signed corpus cases |
| `framework-relationships.md` + five `probe_framework_*.py` + five `framework-relationships-*.json` | #2913 | 2026-12-24 | repo `7cf2bf8`, OpenCRE live API, D3FEND 1.0.0 to 1.6.0, NIST SP 800-53 Rev 5.2.0 in OSCAL 1.2.3, CTID mappings for ATT&CK 16.1, Vertex AI `gemini-3.8-flash` |
| `ontology-for-katra.md` | #3159 | 2026-12-10 | Published sources, as served on 2026-12-10 |
| `ontology-alignment.md` + `probe_ontology_alignment.py` + four `ontology-alignment-*.json` | #3159 | 2026-12-30 | repo `6bec2d253`, D3FEND 1.3.0 and 1.6.0, UCO 1.4.0 and 1.5.0, PROV-O, SKOS, DPV 2.3, OSCAL 1.2.3, NIST SP 800-53 Rev 5.2.0 |
| `mapping-relations.md` + `probe_mapping_relations.py` + two `mapping-relations-*.json` | #3159 | 2026-12-30 | repo `4864bf5fb`, `ministryofjustice/security-guidance` `61feff31c`, ASVS 5.0.0, NIST SP 800-53 Rev 5.2.0 |
| `neutral-record.md` + `neutral_record.py` + `neutral_record_pairs.py` + two `probe_neutral_record*.py` + three `neutral-record-*.json` + two `neutral-record-*.diff` | #3159 | 2026-12-30 | repo `4864bf5fb` |
| `structured-knowledge-checks.md` + five `probe_*.py` (`excluded_outputs`, `parallel_flow_order`, `grants`, `degraded_graphs`, `procedural_pairs`) + five `*-results.json` + `procedural-pairs.json` + `grant-extension.diff` | #3159 | 2026-12-30 | repo `4ffaf6bb6` |

## The one staleness you must know about

The four LiteLLM files ran against `litellm==1.93.0`. This repo pins
`litellm==1.97.0`, and one difference between those two is recorded in
`pyproject.toml`: 1.93.0 picked the native `response_format` path from a
hardcoded set of model-name substrings, and 1.97.0 reads a model-map capability
flag instead. That is why `claude-opus-5` is selectable at all.

So treat any structured-output finding in those files as a 1.93.0 observation.
The findings those files were written to settle — the served-build readback, the
fail-closed `drop_params`, and `get_optional_params` as the gate — are not
affected by that change, and `tests/test_model_gate.py` re-probes the gate
against whatever `litellm` the lockfile installs.

## Why these files are on `main`

[ADR 0015](../adr/0015-adk-and-litellm-are-one-substrate.md) accepts
`google-adk` and `litellm` as one substrate that this service cannot swap, and
cites the first five files as the reason. Until 2026-08-21 none of them was
reachable from `origin`: the commits existed in one working copy, on no branch.
A hard pin whose argument lives in one clone is a pin nobody can re-examine.
