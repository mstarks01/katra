# Module shape

These rules say how to divide a function or a module, and when to leave it
whole. They apply to new code, to a review and to an architecture review. An
ADR that decides one module goes before them.

## Keep computation apart from effects

An effect is a write to a session, a store or a file, a change of a deadline, a
call to another service, or a route. Where a function computes a result and also
has effects, and the two change for different reasons, divide it:

- One function takes plain values and returns one typed result. It has no
  session, no clock and no route.
- The caller reads its input, calls that function, and does the effects in an
  order that the reader can see.

The reason is that a change of the result then does not touch the order of the
effects, and a change of the effects does not touch the result. A test that
needs no session is a gain, and it is not a sufficient reason by itself.

| Computes | Holds the effects |
| --- | --- |
| `katra.preparation.derive_preparation` | `katra.graph.prepare_analysis` |
| `katra.extraction_gate.judge_extraction` | `katra.graph.validate_extraction` |

Prefer the module that owns the subject to a new module. `judge_extraction` is
in the module of the gate that it runs.

**Compare the two forms.** Before a division, record the state, the output, the
order of the writes and the text of each prompt. Compare them after it, also
where a step raises. A write that moves behind the computation is absent from
the state of a run that fails in between.

## Leave these whole

- **A transaction.** The checks and the writes must see one state, as in
  `katra.machine_accounts.MachineAccounts.link_machine`.
- **A function whose subject is the order of its steps**, such as
  `katra.jobs.execute_job`.
- **A function that already calls another module for its result**, and only
  reads, writes and routes.
- **A long function with one subject.** The length alone is not a reason.
- **Parts that change together.** A division puts one edit in two files.

Do not add a layer that only passes values on.

## Keep the type of a value

A value that goes from one step to the next keeps a type that `mypy` checks. Use
typed fields or a typed key, and not `Any` or `dict[str, Any]`.
`katra.graph_state.StateKey` is the form for the session: `of` and `required`
read a value, `SessionState.put` writes one from a node, and `entry` seeds one
before a run.

Data from outside the process has no type until code validates it. Validate it
where it comes in, with the model that already holds its rules. Do not add a
second set of validation rules to give it a type.

## Joining and dividing in an architecture review

The design rule of an architecture review is a deep module: much behaviour
behind a small interface. That rule and this guide agree, because a function
that returns a typed result has a small interface.

- **To join a computation and its effects**, show from the history that most
  changes edit both. A short function, or one caller, is not sufficient.
- **To divide a function**, name the two reasons to change and a change that
  each one made.
- **Keep the guards that list exact locations.** Their purpose is to find a
  second reader. A list edit after a move is the accepted cost. See
  `docs/agents/one-rule-one-reader.md`.
