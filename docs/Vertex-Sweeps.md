# Gemini sweeps on Vertex AI

How to run the eval corpus through Gemini models on Vertex AI: one STRIDE
**Baseline**, or three stages that choose a model and a thinking level for each
**Model Tier**.

> For **a person with a Google Cloud project**, which pays for each model call.
> [`evals/TUNING.md`](../evals/TUNING.md) holds the method, and
> [`evals/BASELINES.md`](../evals/BASELINES.md) tells how to submit a Baseline.

`tests/test_vertex_sweep_guide.py` runs the commands of this file with no model
call. Run them in `bash`, in one shell and in the order of this file. In a new
shell, go to the clone, then run
[Set the shell](#set-the-shell) and [The tiers file](#the-tiers-file) again.

Replace each value in angle brackets, such as `<project>`, with your own.

## Set up a new machine

The machine needs x86_64 Linux, because the sandbox of the diagram reader runs
on no other host. It also needs git, Python 3.11 or newer,
[uv](https://docs.astral.sh/uv/), the gcloud CLI, and Node 22.13 or newer with
npm. It needs Rust from [rustup](https://rustup.rs) and a C linker, `cc`, to
build the rule engine.

```bash
git clone https://github.com/mstarks01/katra.git
cd katra
uv sync
npm ci --ignore-scripts --prefix diagram_reader
npm run build --prefix diagram_reader
uv run python -m katra.build_rule_engine
mkdir -p evals/runs
gcloud auth application-default login
```

On a server, use a service account and not the last command. See
[Vertex AI with a service account](Configuration.md#vertex-ai-with-a-service-account).

**Use one commit for all sweeps of one comparison, and do not edit the tree.** A
prompt edit or a new LiteLLM changes the configuration, so sweeps from two
commits do not compare. The cost block of `run` says when the tree has
uncommitted edits.

### Set the shell

The first command removes each Katra setting that the shell holds, because such
a setting can change the configuration.

```bash
unset ${!KATRA_@}
export KATRA_VERTEX_PROJECT=<project>
export KATRA_VERTEX_LOCATION=<location>
```

Keep one location, such as `us`, for all sweeps of one comparison. The location
can change the price.

### The tiers file

These two functions select the models and the thinking levels of a sweep.
`tiers_file` writes a tiers file outside the clone and selects it. `thinking`
sets the level of one tier.

```bash
# tiers_file <name> <base model> <strong model>
tiers_file() {
  mkdir -p ~/katra-sweeps/tiers
  export KATRA_TIERS_FILE=~/katra-sweeps/tiers/$1.toml
  cat > "$KATRA_TIERS_FILE" <<EOF
version = 10
review_independence = "shared"

[tiers.base]
vendor = "vertex"
model = "$2"

[tiers.strong]
vendor = "vertex"
model = "$3"
EOF
}

# thinking <BASE or STRONG> <preset, low, medium or high>
thinking() {
  unset "KATRA_SAMPLING_$1_THINKING"
  if [ "$2" != preset ]; then export "KATRA_SAMPLING_$1_THINKING=$2"; fi
}
```

`preset` sets no level, so the model uses its own. There is no `off` level: see
[Sampling](Configuration.md#sampling).

### Check the machine

This check makes no model call and costs nothing. It reads case 22, which has a
diagram source.

```bash
tiers_file check gemini-3.8-flash gemini-3.8-flash
KATRA_OFFLINE=1 uv run python -m evals.harness.run run --mode analysis --framework stride \
  --case 22-multihomed-firewall --accept-cost 1 --out "$(mktemp -d)/check.json" 2>&1 \
  | grep -oE "LiveInferenceRefused|Diagram[A-Za-z]+" | sort -u
```

The machine passes when the check prints only `LiveInferenceRefused`: the diagram
reader read the diagram, and Katra then refused the model call. A name that starts
with `Diagram` means that the diagram reader does not work on this machine. For any
other result, run the command without its last line and read the error.

## How the cost cap works

The cost block that `run` prints before the first call holds a label and the
price of each model. Under the label `capped` there is no estimate, and the
amount after `--accept-cost` caps the sweep.

- Set the cap above the cost that you expect plus the cost of the dearest case.
  The sweep stops before a case when the spend so far plus the dearest case so
  far passes the cap.
- A sweep can pass its cap. The first case runs with no bound, and a later case
  can cost more than each case before it.
- A sweep that stops at its cap cannot become a Baseline, because a Baseline
  needs each case.
- In a loop, each sweep gets the whole cap. The loop can spend about the cap
  times the number of sweeps.

[The money](../evals/TUNING.md#the-money-what-run-asks-before-it-spends) gives
the full rules, and what the count leaves out.

## Before a full sweep

**Check your quota for each model.** All lanes of a framework call the strong
tier at the same time. See
[the fan-out](../evals/TUNING.md#the-fan-out-is-what-a-provider-quota-sees).

**Run one case with each model and thinking level.** This paid check shows
whether Vertex serves the model at your location, whether the model accepts the
level, and what one case costs. Select the models and the levels with
`tiers_file` and `thinking`. Then run the case, with a new `--out` name each
time:

```bash
uv run python -m evals.harness.run run --mode analysis --framework stride \
  --case 01-payments-checkout --accept-cost <cap> \
  --out evals/runs/one-case.json 2>&1 | tee evals/runs/one-case.log
```

**A full sweep reads each Holdout Case that the corpus holds.** Tell the
maintainer, who records the read in the experiment ledger.
`uv run python -m evals.harness.run experiments --holdouts` prints the reads.

**Git ignores `evals/runs/`.** Copy each artifact, its `.reports/` folder, the
tiers files and the sampling file off the machine yourself.

**You can send these files to the maintainer.** Where a call fails, Katra writes
the error of Vertex into the artifact and into the `.reports/` folder, and prints
it. Before that, Katra replaces the value of `KATRA_VERTEX_PROJECT`. It also hides
the project number and the address of a service account, where Vertex writes them in
a known form. The region and the model stay in the text. No rule knows each form,
and Python can print a crash or a warning that Katra does not change. So where a
sweep failed, search its artifact, its `.reports/` folder and its `.log` file for
your project ID and your project number before you send them.

## One STRIDE Baseline

This is one sweep of the whole corpus in `analysis` mode, with one model on both
tiers. It needs none of the three stages.

```bash
tiers_file baseline gemini-3.8-flash gemini-3.8-flash
thinking BASE preset
thinking STRONG preset
uv run python -m evals.harness.run run --mode analysis --framework stride \
  --accept-cost <cap> \
  --out evals/runs/baseline-stride.json 2>&1 | tee evals/runs/baseline-stride.log
```

## The three stages

The stages change one tier at a time. The gate of a stage is the rule that a
configuration must pass. Write it down before the first sweep of the stage,
because a gate that you write later moves to fit the results. Choose on the
development cases only.

### The candidate models

| Model | Role |
| --- | --- |
| `gemini-3.1-flash-lite` | base candidate |
| `gemini-3.5-flash-lite` | base candidate |
| `gemini-3.8-flash` | base candidate, and the configuration that the others compare with in stage 1; strong candidate |
| `gemini-3.8-flash-cyber` | strong candidate, and the first step of stage 2 |

Katra refuses a preview model, so the table holds none. It is possible that Vertex
does not serve `gemini-3.8-flash-cyber` at your location. Then leave it out of
stage 1, and start stage 2 at step 2.

### Stage 1: the base tier

Stage 1 runs each base candidate at each thinking level in `extraction` mode, five
times. It also runs `gemini-3.8-flash-cyber` at `preset`, to show what a more
capable model gains. This mode does not call the strong tier, but the tiers file must
name a strong model. The outer loop repeats the whole set, so a change from day to
day falls on each configuration.

```bash
for run in 1 2 3 4 5; do
  for config in gemini-3.1-flash-lite:{preset,low,medium,high} \
      gemini-3.5-flash-lite:{preset,low,medium,high} \
      gemini-3.8-flash:{preset,low,medium,high} \
      gemini-3.8-flash-cyber:preset; do
    model=${config%:*} level=${config#*:}
    name=base-$model-$level-r$run
    tiers_file "base-$model" "$model" gemini-3.8-flash
    thinking BASE "$level"
    uv run python -m evals.harness.run run --mode extraction --accept-cost <cap> \
      --out "evals/runs/$name.json" 2>&1 | tee "evals/runs/$name.log"
  done
done
```

The winner is the configuration with the lowest cost that passes the gate. If none
passes, keep `gemini-3.8-flash` at `preset`.

### Stage 2: the strong tier

Stage 2 runs in `analysis` mode, which gives each lane the same **System Model**. So a
poor extraction does not change the result. Start at step 1 and go down.

| Step | `strong` | `level` |
| --- | --- | --- |
| 1 | `gemini-3.8-flash-cyber` | `preset` |
| 2 | `gemini-3.8-flash` | `preset` |
| 3 | `gemini-3.8-flash` | `low` |

For each step, set the first line from the table:

```bash
step=1 strong=gemini-3.8-flash-cyber level=preset
tiers_file "strong-$step" <base model> "$strong"
thinking BASE <base level>
thinking STRONG "$level"
for run in 1 2 3 4 5; do
  for framework in stride asvs; do
    name=strong-$step-$framework-r$run
    uv run python -m evals.harness.run run --mode analysis --framework "$framework" \
      --accept-cost <cap> \
      --out "evals/runs/$name.json" 2>&1 | tee "evals/runs/$name.log"
  done
done
```

The gate compares each later step with your first step. Stop at the first step that
fails the gate. The step before it is the winner.

### Stage 3: the two winners together

Stage 3 runs both winners in `end-to-end` mode. A Deployment promotes these
sweeps, so put the thinking levels in a sampling file and not in the shell.
`promote` refuses a value that the sampling file of the Deployment leaves unset,
and the shipped file leaves `thinking` unset.

Make the sampling file:

```bash
cp config/sampling.toml ~/katra-sweeps/sampling-final.toml
```

Where a winner uses a level other than `preset`, set `thinking` in the
`[tiers.base]` or `[tiers.strong]` table of that file. Then run the sweeps:

```bash
tiers_file final <base model> <strong model>
thinking BASE preset
thinking STRONG preset
export KATRA_SAMPLING=~/katra-sweeps/sampling-final.toml
for run in 1 2 3 4 5; do
  for framework in stride asvs; do
    name=final-$framework-r$run
    uv run python -m evals.harness.run run --mode end-to-end --framework "$framework" \
      --accept-cost <cap> \
      --out "evals/runs/$name.json" 2>&1 | tee "evals/runs/$name.log"
  done
done
```

[Promote the winner](../evals/TUNING.md#step-6--promote-the-winner) tells how a
Deployment certifies the result.
