# 156. The admission measures the rendered sources against each model

- **Status**: accepted
- **Date**: 2026-12-04
- **Relates to**: [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md),
  [ADR 0142](0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md),
  and [#2503](https://github.com/mstarks01/katra/issues/2503)

## Context

Each LLM node reads the job's rendered sources as `{input_text}`. A diagram
Source renders with Mermaid's reading of it (ADR 0121). The reading wrote each
edge's label and the IDs of both ends for each edge. Mermaid makes one edge for
each pair of `a & b --> c & d`, up to 500 edges, so a diagram of 1,267 bytes
gave a reading of 537,382 bytes: 424 times the diagram.

Three facts let this reach every model call:

- The source limit counts the submitted bytes, and no check counted the
  rendered sources.
- `budgets.estimate` reserved the submitted bytes times the calls, so the
  reservation did not see the reading. It also left out the instruction of
  each node, which made it about 318 times short on a small job.
- No check compared a prompt with the input limit of its model. A prompt over
  the limit failed at the vendor, partway through the job, after the earlier
  calls were paid.

## Decision

**The reading writes each label and each diagram ID once.** `labels` holds
each distinct label. `parts` holds each group, node and junction, and a part
names its label and its group by index. Each entry of `edges` holds the edges
of one diagram line that share a label and an arrow, and its `ends` are pairs
of part indexes. The prompt holds the reading with one table row on each line
(`katra.sources.structure_text`). The 52 diagrams under `evals/` measure 0.84
to 1.51 bytes of structure for each byte of diagram, and the 1,267-byte
diagram above measures 5.0.

**The admission renders the sources and measures them** (`JobAnswers.reservation`).
It runs `seed_state`, as the run does, and discards the result. Then it
applies two checks from `katra.prompt_bounds`, and each refusal is a `422` on
both surfaces:

1. A diagram's structure may take at most a multiple of the diagram's bytes.
   The multiple comes from the context windows: the source limit of sources,
   with each reading at the multiple, must fit beside each node's instruction
   in the input limit of the node's model. On a model that reads 1M tokens,
   with the largest shipped instruction and the shipped source limit, the
   multiple is 8.2.
2. The rendered sources and each node's instruction must fit the input limit
   of the node's model. The message names the model setting and its limit.

**The reservation counts what each model reads**: the rendered sources times
the calls, plus the instruction bytes of each LLM node of the job's graph.

**One token for each byte.** The checks and the reservation count a byte as one
token, the unit that `budgets.estimate` already used. No tokenizer that the
service reaches makes more than one token of one byte, so a prompt that fits by
this count fits its model.

The input limit of a model is litellm's `max_input_tokens`, from the local
model table (`model_gate.input_ceiling`). A model that the table does not hold
has no limit, and its nodes are not checked.

## Consequences

- No prompt that the admission measures can go over a known input limit.
- The count leaves out the job values that the graph writes during the run,
  such as the System Model that a lane reads. A prompt can still go over its
  limit at the vendor by those.
- A byte is a larger count than a token of prose, so a small context window
  refuses some jobs that its model could read. On a 200k-token model the
  multiple is below 1 at the shipped source limit, under the 0.84 to 1.51 that
  the corpus diagrams measure, so each diagram that the parser reads is
  refused there. Lower `max_source_bytes` to give such a model a larger
  multiple.
- A job with a diagram runs the diagram reader twice: at the admission and at
  the run.
- The diagram reader becomes a dependency of the admission. Where it is not
  installed, a job with a diagram is refused as the runner is unavailable.
- The live effect of the new reading format on extraction quality is not
  measured.
