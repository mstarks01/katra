# 156. The admission measures the rendered sources against each model

- **Status**: accepted
- **Date**: 2026-12-04
- **Relates to**: [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md),
  [ADR 0142](0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md),
  and [#2503](https://github.com/mstarks01/katra/issues/2503)
- **Amended by**: [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md),
  which removes the evidence bytes of a critic prompt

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
   source limits, the multiple is 16.6. On a 200k-token model it is 0.97.
   A reading that runs out of time is refused too, because the run reads the
   diagram again and can read a structure that the check did not measure.
2. The rendered sources and each node's instruction must fit the input limit
   of the node's model. The message names the model setting and its limit.

**The reservation counts what each model reads**: the rendered sources times
the calls, plus the instruction bytes of each LLM node of the job's graph.

> **Amended by [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md).**
> A Control holds no evidence file, so no check and no reservation counts
> evidence bytes for a critic.

**Two bytes for each token.** The checks and the reservation count the bytes
of a prompt as tokens through `budgets.tokens_of`, at `BYTES_PER_TOKEN` = 2.0.
The value is measured offline, with no network and no paid call. Each prompt
is one LLM node's composed instruction with a corpus case's rendered sources,
and the case's corpus diagram where one exists: 21 cases and 31 nodes give 651
prompts. Three local tokenizers count them: o200k and cl100k (litellm's bundled
tiktoken files) and litellm's bundled Anthropic tokenizer.

| Text | Prompts | Min bytes per token | Median | Max |
|---|---|---|---|---|
| Whole prompt, all three tokenizers | 651 | 3.84 | 4.42 | 4.62 |
| Whole prompt, o200k | 651 | 4.01 | 4.45 | 4.62 |
| Whole prompt, Anthropic | 651 | 3.84 | 4.26 | 4.47 |
| A diagram's structure text alone | 20 diagrams | 2.29 | 2.71 | |

The densest whole prompt is the capability reader's on case 09. The structure
text is the densest part of a prompt, and a job of diagrams can be mostly
structure text. So the ratio is 2.0: 48% below the densest prompt and 13% below
the densest structure text. `tests/test_prompt_bounds.py` holds it below the
structure text of each corpus diagram with each tokenizer.

The caller chooses the text, and a tokenizer makes some text denser than the
ratio. Measured offline with o200k and cl100k: digits with
spaces 1.0 bytes for each token, symbols 1.1 to 1.2, base64 1.4 to 1.5, CJK
1.3 to 1.6, hex 1.8 and emoji 1.4 to 1.8. A job of such text reserves down to
half of what it spends until it settles, and its prompt can pass the check
and still go over its model's limit at the vendor, after the earlier calls
are paid. This residual is the cost of the ratio, which lets a 200k-token
model take the corpus diagrams.

The input limit of a node is litellm's `max_input_tokens` for its model, from
the local model table (`model_gate.input_ceiling`), less the node's
`max_output_tokens`, because a vendor can count both against one context
window. A model that the table does not hold has no limit, and its nodes are
not checked.

## Consequences

- No prompt that the admission measures can go over a known input limit.
- The count leaves out the job values that the graph writes during the run,
  such as the System Model that a lane reads, and the draft view around the
  evidence text in a critic prompt. A prompt can still go over its
  limit at the vendor by those.
- The evidence room of a critic is calculated, not measured: its model's
  input limit, less a 64,000-token output, counted as bytes, less the
  largest rendered sources and the critic's instruction. The largest rendered
  sources are taken as 112,640 bytes: the source limit and the diagram
  allowance of each of ten sources. A diagram structure over its allowance
  makes the rendered sources larger and leaves less room. The check counts
  the real rendered sources of each job. The critic with the
  largest instruction (35,889 bytes) has about 1,720,000 bytes of room on a
  1M-token model and about 123,000 bytes on a 200k-token model. One evidence file can hold
  `max_source_bytes`, so a job of many Controls can get a `422` that names
  the critic's model setting.
- A lane on a 200k-token model admits each corpus diagram at the shipped
  limits (multiple 0.97); a test holds this.
- A lane on a 128k-token model, with its 64,000-token output, has a multiple
  of 0, so a diagram passes there only within the 1,024-byte allowance, and a
  job is refused where its rendered sources pass about 68,000 bytes. A node
  with a 16,384-token output on that model has a multiple of 0.49. Lower
  `max_source_bytes` to give such a model a larger multiple.
- All diagrams of one job have 30 s together for their readings
  (`READ_TIMEOUT_SECONDS`). A job whose diagrams take longer gets a `422` at
  the admission, which names the diagram that took the most time. The time
  depends on the load of the machine, so a job near the limit can pass at one
  time and be refused at another.
- A node with no `max_output_tokens` subtracts no output from its limit, so
  the vendor's own output default still counts against the window.
- A job with a diagram runs the diagram reader twice: at the admission and at
  the run. A job takes a reader slot only where Mermaid's parser reads one of
  its Sources: a job with no diagram takes none, and a confirmed image reading
  takes none (ADR 0162).
- **One account holds one reader slot at most.** The process has two slots.
  Each admission and each run takes the slot of its owner first, so the reads
  of one account wait behind each other and not in front of the reads of
  another. The admission does not count a refused read against the account,
  because the slot of the owner and the time limit bound what it can hold.
- **The limits come before the read.** Before it reads a job's diagrams, the
  admission asks the store's `quota`, which runs `check_bounds` over the jobs
  that `reserve` counts, with no tokens for the new job and no insert. An
  account already at its ceiling, over its rate or over a token budget is
  refused there and takes no reader slot. `reserve` then checks the bounds
  again, under its lock, with the job's tokens, and alone admits the job.
- The diagram reader becomes a dependency of the admission. Where it is not
  installed, a job with a diagram is refused as the runner is unavailable.
- The live effect of the new reading format on extraction quality is not
  measured.
