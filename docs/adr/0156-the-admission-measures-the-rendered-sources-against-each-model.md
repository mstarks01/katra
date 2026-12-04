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

1. A diagram's structure may take at most a multiple of the diagram's bytes,
   plus a fixed allowance of 1,024 bytes. A small diagram's structure is
   mostly the fixed text of its tables, and the allowance holds it. The
   multiple comes from the context windows: the source limit of sources, with
   each reading at its bound, must fit beside each node's instruction in the
   input limit of the node's model. On a model that reads 1M tokens, with a
   64,000-token output, the largest shipped instruction and the shipped
   source limits, the multiple is 7.5.
   A reading that runs out of time is refused too, because the run reads the
   diagram again and can read a structure that the check did not measure.
2. The rendered sources and each node's instruction must fit the input limit
   of the node's model. The message names the model setting and its limit.

**The reservation counts what each model reads**: the rendered sources times
the calls, plus the instruction bytes of each LLM node of the job's graph.

**One token for each byte.** The checks and the reservation count a byte as one
token, the unit that `budgets.estimate` already used. No tokenizer that the
service reaches makes more than one token of one byte, so a prompt that fits by
this count fits its model.

The input limit of a node is litellm's `max_input_tokens` for its model, from
the local model table (`model_gate.input_ceiling`), less the node's
`max_output_tokens`, because a vendor can count both against one context
window. A model that the table does not hold has no limit, and its nodes are
not checked.

## Consequences

- No prompt that the admission measures can go over a known input limit.
- The count leaves out the job values that the graph writes during the run,
  such as the System Model that a lane reads. A prompt can still go over its
  limit at the vendor by those.
- A byte is a larger count than a token of prose, so a small context window
  refuses some jobs that its model could read. On a 200k-token model the
  multiple is 0 at the shipped source limit, so a diagram passes there only
  where its structure fits the 1,024-byte allowance. None of the corpus
  diagrams does. Lower `max_source_bytes` to give such a model a multiple.
- A diagram whose reading runs out of time at the admission gets a `422`.
  The time limit depends on the load of the machine, so one diagram near the
  limit can pass at one time and be refused at another. Before, such a
  diagram reached extraction as text.
- A node with no `max_output_tokens` subtracts no output from its limit, so
  the vendor's own output default still counts against the window.
- A job with a diagram runs the diagram reader twice: at the admission and at
  the run. The admission read runs before the store checks the account's
  limits, so a job that the limits refuse still costs a read. A job with no
  diagram takes no reader slot.
- The diagram reader becomes a dependency of the admission. Where it is not
  installed, a job with a diagram is refused as the runner is unavailable.
- The live effect of the new reading format on extraction quality is not
  measured.
