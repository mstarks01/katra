"""One graph node's model call, made outside the graph on the route the graph would use.

A replay runs one node over archived input and pays for one call. The call has
to reach the provider in the shape the graph gives it, or the replay measures
a different request: the adapter of the node's binding, the binding's
sampling, the node's output schema as ``response_schema``, and the instruction
as the system instruction. ADK builds all four from the ``LlmAgent``; this
builds the same four from the deployment, with the binding that
:meth:`~katra.deployment.Deployment.binding_of` gives for the graph node.

The user turn is the caller's, because it differs by node: a lane receives
``prepare``'s output and a critic receives its fan-in's, each through ADK's
``to_user_content``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from evals.harness import consent
from katra.binding import build_adapter, build_tier_adapters
from katra.deployment import Deployment
from katra.error_text import clean_error, clean_error_text
from katra.execution import (
    event_attempts,
    event_reasks,
    event_reported_charge,
    event_usage,
)
from katra.model_tiers import Binding, TierSelection
from katra.provider import ExecutedLlm, answer_text
from katra.report import NodeRun, TokenUsage
from katra.sampling import TierSampling

#: What the work of one replay gives.
T = TypeVar("T")

#: One call: the instruction and the user turn in, the model's raw text out.
NodeCall = Callable[[str, types.Content], Awaitable[str]]


@dataclass(frozen=True)
class NodeRoute:
    """What one graph node's call runs on: its binding, model and sampling."""

    binding: Binding
    selection: TierSelection
    sampling: TierSampling

    def record(self) -> dict[str, Any]:
        """The route as a replay's output file records it beside each call."""
        return {
            "binding": self.binding,
            "route": self.selection.route,
            "sampling": self.sampling.model_dump(mode="json"),
        }


def node_route(deployment: Deployment, graph_node: str) -> NodeRoute:
    """The binding, model and sampling ``graph_node`` runs on in ``deployment``."""
    binding = deployment.binding_of(graph_node)
    return NodeRoute(
        binding,
        deployment.tiers.selection_for(binding),
        deployment.sampling.for_node(
            deployment.tier_nodes[graph_node], deployment.tiers.binding_of
        ),
    )


def node_call(
    deployment: Deployment,
    graph_node: str,
    schema: Any,
    spent: list[float | None] | None,
    seen: list[dict[str, Any]] | None = None,
) -> NodeCall:
    """The call ``graph_node`` makes, on this deployment's route for it.

    ``spent`` receives the charge the provider reported for each call, or
    ``None`` where it reported none, read off the stamp
    :mod:`katra.charges` puts on the response. A replay is a paid
    call, and its caller states what it spent rather than an estimate.
    ``seen`` receives, for each call, the answer text, why the provider
    stopped and the tokens it counted, so a replay that parses to nothing can
    be read without a second paid call. Its ``usage`` is the call's
    :class:`~katra.report.TokenUsage` as :func:`~katra.execution.event_usage`
    reads it, or ``None`` where the provider reported none. Its ``attempts``
    and ``reasks`` are the retry driver's stamps, as
    :func:`~katra.execution.event_attempts` and
    :func:`~katra.execution.event_reasks` read them for a graph run, so a
    caller that prices the call prices each failed attempt too. Its
    ``reported_charge_usd`` is the charge in ``spent``, as
    :func:`~katra.execution.event_reported_charge` reads it for a graph run.
    """
    route = node_route(deployment, graph_node)
    adapter = build_tier_adapters(
        deployment.tiers,
        deployment.sampling,
        deployment.resilience,
        env=deployment.env,
    )[route.binding]
    return adapter_call(adapter, route.sampling, schema, deployment.env, spent, seen)


def selection_call(
    deployment: Deployment,
    binding: Binding,
    selection: TierSelection,
    sampling: TierSampling,
    sampling_source: str,
    schema: Any,
    spent: list[float | None] | None,
    seen: list[dict[str, Any]] | None,
) -> NodeCall:
    """One call on a model that no graph node runs on.

    An eval call that no graph node makes, such as the judge of
    ``evals/harness/judge_replay.py``, names its own model and sampling.
    :func:`~katra.binding.build_adapter` checks them as it checks a bound
    tier. ``binding`` names the call in its error messages, and
    ``sampling_source`` names where its sampling is set. ``spent`` and
    ``seen`` are as :func:`node_call` states them.
    """
    adapter = build_adapter(
        binding,
        selection,
        sampling,
        sampling_source,
        deployment.tiers,
        deployment.resilience,
        deployment.env,
    )
    return adapter_call(adapter, sampling, schema, deployment.env, spent, seen)


def adapter_call(
    adapter: ExecutedLlm,
    sampling: TierSampling,
    schema: Any,
    env: Mapping[str, str],
    spent: list[float | None] | None,
    seen: list[dict[str, Any]] | None,
) -> NodeCall:
    """One call through ``adapter``, with ``sampling`` and ``schema`` on the
    request. ``env`` holds the values that no recorded error message may hold."""

    async def call(instruction: str, turn: types.Content) -> str:
        config = sampling.to_generate_content_config()
        config.system_instruction = instruction
        config.response_schema = schema
        request = LlmRequest(model=adapter.model, contents=[turn], config=config)
        chunks = []
        charge = None
        stops: list[dict[str, Any]] = []
        measured = None
        attempts, reasks = 1, 0
        async for response in adapter.generate_content_async(request, False):
            reported = event_reported_charge(response)
            charge = charge if reported is None else reported
            measured = event_usage(response) or measured
            attempts, reasks = event_attempts(response), event_reasks(response)
            chunks.append(answer_text(response.content))
            usage = response.usage_metadata
            stops.append(
                {
                    "finish_reason": None
                    if response.finish_reason is None
                    else str(response.finish_reason),
                    "error_message": None
                    if response.error_message is None
                    else clean_error_text(response.error_message, env),
                    "output_tokens": None
                    if usage is None
                    else usage.candidates_token_count,
                    "thought_tokens": None
                    if usage is None
                    else usage.thoughts_token_count,
                }
            )
        if spent is not None:
            spent.append(charge)
        if seen is not None:
            seen.append(
                {
                    "text": "".join(chunks),
                    "responses": stops,
                    "usage": None if measured is None else measured.model_dump(),
                    "attempts": attempts,
                    "reasks": reasks,
                    "reported_charge_usd": charge,
                }
            )
        return "".join(chunks)

    return call


def measured_run(
    answers: Sequence[Mapping[str, Any]],
    fallback: TokenUsage | None,
    route: str,
    node: str,
) -> NodeRun:
    """One replayed call as a node run that :func:`~evals.harness.consent.hold`
    prices. ``answers`` is what ``seen`` got from the call: one entry, or none
    where the call recorded no answer. The run holds the usage that the provider
    reported, or ``fallback`` where it reported none. The attempts and re-asks the retry
    driver stamped go on the run too, so the hold prices each failed attempt
    as a graph run's node run does. The charge the provider reported goes on
    the run as ``reported_charge_usd``, which the hold counts where the price
    map holds no rate for the route."""
    if not answers:
        reported, attempts, reasks, charge = None, 1, 0, None
    else:
        entry = answers[0]
        usage = entry["usage"]
        reported = None if usage is None else TokenUsage.model_validate(usage)
        attempts, reasks = entry["attempts"], entry["reasks"]
        charge = entry["reported_charge_usd"]
    return NodeRun(
        node=node,
        model=route,
        requested_model=route,
        duration_ms=0,
        usage=consent.reported_usage(reported) or fallback,
        attempts=attempts,
        reasks=reasks,
        reported_charge_usd=charge,
    )


@dataclass
class HeldCalls:
    """The calls of one replay under one accepted amount.

    ``accepted`` is what :func:`~evals.harness.consent.gate` returned, and
    ``names`` names each call that the replay sends, in order. ``steps`` holds
    the node run of each call that ran, and ``raised`` says that the last of
    them raised, which ends the replay. ``env`` is the environment of the
    deployment, whose private values the reason of a stop leaves out.
    """

    accepted: float | None
    names: Sequence[str]
    env: Mapping[str, str]
    steps: list[list[NodeRun]] = field(default_factory=list)
    raised: bool = False

    def wrap(
        self, paid: NodeCall, seen: list[dict[str, Any]], route: str, node: str
    ) -> NodeCall:
        """``paid`` with :func:`~evals.harness.consent.hold` before each call.

        ``seen`` is the list that ``paid`` records its answers in. A call that
        raises counts too, with no usage. No hand is here to accept more, so a
        hold that does not pass raises :class:`~evals.harness.consent.ConsentRefused`.
        """

        async def call(instruction: str, turn: types.Content) -> str:
            ran = len(self.steps)
            consent.hold(
                self.accepted, self.steps, self.names[ran:], None, ran=ran, unit="call"
            )
            answered = len(seen)
            try:
                return await paid(instruction, turn)
            except Exception:
                self.raised = True
                raise
            finally:
                run = measured_run(seen[answered:], None, route, node)
                self.steps.append([run])

        return call

    def stopped(self, refusal: consent.ConsentRefused) -> str:
        """Why the replay stopped, with the name of the call that did not run."""
        return f"before {self.names[len(self.steps)]}: {refusal}"

    def failed(self, error: Exception) -> str:
        """Why the replay stopped on ``error``, with the name of the last call
        where one ran: the call that raised, or the call before the fault."""
        text = clean_error(error, self.env)
        if not self.steps:
            return text
        last = self.names[len(self.steps) - 1]
        return f"{last} failed: {text}" if self.raised else f"after {last}: {text}"


def batch_names(count: int) -> list[str]:
    """The name of each call of a critic that sends ``count`` batches of drafts."""
    return [f"call {number} of {count}" for number in range(1, count + 1)]


def run_held(
    held: HeldCalls, work: Callable[[], Coroutine[Any, Any, T]]
) -> tuple[T, None] | tuple[None, str]:
    """What ``work`` gives, or why it stopped, so that the caller can write the
    paid answers: the hold, offline mode, a failed call or an answer that does
    not parse."""
    try:
        return asyncio.run(work()), None
    except consent.ConsentRefused as refusal:
        return None, held.stopped(refusal)
    except Exception as error:  # noqa: BLE001 - keep the paid answers so far
        return None, held.failed(error)


def write_stopped(
    out: Path | None,
    record: Mapping[str, Any] | None,
    route: NodeRoute,
    seen: Sequence[Mapping[str, Any]],
    spent: list[float | None],
    stopped: str,
) -> int:
    """Write the paid answers and the reason to ``out``, print the spend and the
    reason, and return the exit code of a stopped run."""
    if out is not None:
        out.write_text(
            answers_file(record, route, seen, {"stopped": stopped}), encoding="utf-8"
        )
    print(spent_line(spent))
    print(f"stopped {stopped}", file=sys.stderr)
    return 1


def answers_file(
    record: Mapping[str, Any] | None,
    route: NodeRoute,
    seen: Sequence[Mapping[str, Any]],
    result: Mapping[str, Any],
) -> str:
    """The text of a replay's output file: its record, its route, the answer of
    each of its calls (``answers``, one entry for each call), and ``result``:
    what the answers gave, or why the replay stopped."""
    written = {
        "record": record,
        "call": {**route.record(), "answers": list(seen)},
        **result,
    }
    return json.dumps(written, indent=2) + "\n"


def spent_line(spent: list[float | None]) -> str:
    """The line a replay prints of what its calls cost, as the provider reported."""
    charged = [charge for charge in spent if charge is not None]
    missing = "" if len(charged) == len(spent) else "; the provider reported no charge"
    return f"spent: ${sum(charged):.4f} reported{missing}"
