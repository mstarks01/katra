# examples/

Runnable code for embedding `Engine` in your own application, a walkthrough of
the graph that needs no credentials, and the sample system description the web
app and the docs both use.

The two `embed` examples run from a clone with provider credentials configured —
see [docs/First-Run.md](../docs/First-Run.md) steps 1 and 2. Nothing in this
directory ships in the wheel.

| File | What it is |
| --- | --- |
| [`orders.md`](orders.md) | The sample system description. The web app's **Load example** button loads this exact file, and the description block in [Integration-Guide](../docs/Integration-Guide.md) is generated from it. |
| [`embed.py`](embed.py) | Route step 5: embedding the engine, handling all three outcomes. The shape to copy. |
| [`embed_sync.py`](embed_sync.py) | The same thing from synchronous code, via `analyze_sync`. |
| [`walkthrough_offline.py`](walkthrough_offline.py) | One job through the real graph with scripted model answers, one of them wrong. It calls no model and costs nothing. See [the walkthrough](#the-offline-walkthrough). |
| [`sync_docs.py`](sync_docs.py) | Tooling, not an example — regenerates the docs' code blocks from the files above. |

Run either `embed` example against the sample:

```bash
uv run python examples/embed.py
uv run python examples/embed_sync.py
```

Both call live models and cost real money — roughly one analysis each. If you
have not set up credentials yet, [First-Run](../docs/First-Run.md) step 2 is the
place to start; a missing variable fails closed before any model runs.

## The offline walkthrough

```bash
KATRA_OFFLINE=1 uv run --locked python examples/walkthrough_offline.py
```

It prints each stage that ran, the function or the prompt that owns the stage,
and what some of the stages gave. The first scripted answer sends the sign-in
flow to an element that does not exist. The validity gate refuses it, `repair`
answers one time, and the report holds the corrected flow.

The scripted answers say nothing about a live model. This is a way to read the
graph and not a way to embed it: for that, copy `embed.py`.

**The reading map.** `katra.graph.build_pipeline` defines the topology, and this
table follows a job through it. Where a stage of code names two places, the
first one reads and writes the session, and the second one computes and has no
effect.

| Stage | Read next | Input and result | Effects |
| --- | --- | --- | --- |
| `extract` | `prompts/extract.md`, `katra.graph.extract_callback` | The rendered sources, to a model of the system | One model call, or more for a large text or a diagram. Where code merges the parts, it writes the merged model to the session |
| `validate`, `revalidate` | `katra.graph.validate_extraction`, `katra.extraction_gate.judge_extraction` | The answer, to a passed model or a refused one with its issues | Writes the session and routes. `validate` also keeps the first answer |
| `repair` | `prompts/repair.md` | The refused model and its issues, to the named elements again, or to the whole model where an issue names no element | One model call. Runs only after the first refusal |
| `reject` | `katra.graph.reject_model` | The issues of the second refusal | Runs only after `revalidate` refuses. Writes the rejection, and the job ends with no report |
| `prepare` | `katra.graph.prepare_analysis`, `katra.preparation.derive_preparation` | The valid model, to what each lane reads | Moves the deadline of the job, writes the session and routes each framework. A framework whose precondition does not hold skips its lanes and its critic |
| `analyze_…` | `prompts/analyze.md`, `katra.graph.lane_callback` | What one lane reads, to proposed claims | The model calls of the lanes, in parallel. A lane in batches writes the proposals that it dropped |
| `merge_…` | `katra.graph.merge_drafts`, `katra.fan_in.fan_in` | The proposals of each lane, to checked drafts | Writes the session and routes. With no draft, no critic runs |
| `critic_…` | `prompts/critic.md`, `katra.graph.critic_callback` | The drafts, to one ruling for each | One model call for each batch of drafts. Writes a mark for a ruling on a draft of another batch |
| `router_…`, `rereview_…` | `katra.graph.route_review`, `katra.critic_round.CriticRound` | The rulings, to accepted or not | Writes the session and routes |
| `recritic_…` | `prompts/recritic.md`, `katra.graph.recritic_callback` | The rulings that did not reconcile, to new ones | Model calls. Runs only after the first look refuses |
| `critic_failed_…` | `katra.graph.fail_review` | The rulings of the second look | Runs only after the second look refuses. Raises, and the job fails |
| `assemble` | `katra.graph.assemble_report` | The parked results of each framework, to the report body | Writes the report body, after the last framework ends |

Two passes are off in the walkthrough, to keep it short: the capability reader
and the assertion pass. [Architecture](../docs/Architecture.md#the-pipeline)
shows where they run.

## Why `embed.py` handles all three outcomes

`analyze` has three: it returns a report, it returns a rejection carrying
validation issues, or it raises. A caller that tests only for the report and
falls through silently on a rejection is a real bug, and it is the one this
directory exists to stop being copied out of the docs. Both `embed` examples
branch on all three, and the offline test suite walks every branch.

## How these stay honest

Examples rot faster than prose, because nothing reads them. Three checks stop
that here, and they answer different questions:

- **The docs show this code, byte for byte.** Every code block in the prose is
  generated from a named region of a file in this directory by `sync_docs.py`,
  and CI re-runs it in `--check` mode on every pull request. A block edited in
  the Markdown instead of here fails the build. This is why the docs carry no
  hand-written engine code at all.
- **The examples' own logic runs, on every pull request that changes more than
  research records.** The suite runs the
  walkthrough as a user does, with each network connection refused. Each `embed`
  file exposes
  `async def main(engine)` rather than building its own engine, so the offline
  suite calls it with a stub runner and drives all three outcomes — no
  credentials, no models, no cost. That is what catches an example that imports
  cleanly but mishandles a rejection.
- **The models answer only when someone asks.** Neither check above runs a
  model, so neither can tell you the sample still extracts well or that the
  category agents still return threats for it. A live run of `embed.py` over
  `orders.md` does, and it is a step in
  [`evals-live.yml`](../.github/workflows/evals-live.yml), which runs on a
  push to `main` that changes the agentic surface and on manual dispatch, and
  on nothing else. It skips each push until its federation is configured.

  **Nothing here runs on a timer.** That workflow's push trigger is
  path-filtered to the agentic surface — prompts, skills, config, and the
  graph — and `examples/**` is *not* in the list. So a merge that
  changes only `orders.md` fires no live run, and a sample that has quietly
  become hard to extract sits undetected until someone dispatches a run by
  hand.

  The narrow gap is deliberate: a wider filter would spend live model budget
  on every documentation edit, and the offline lane covers everything
  decidable without a model. The workflow has no schedule because Workload
  Identity Federation is not configured, so a weekly run would fail every week
  rather than sweep anything. Federation and a `schedule:` block would close
  the gap.
