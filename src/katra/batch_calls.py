"""The calls of one model node that rules on its work in batches.

A critic node rules on one batch of drafts in each call
(:meth:`~katra.critic_round.CriticRound.batches`), so the output of one call
does not grow with the number of drafts. The node stays one ADK ``LlmAgent``:
its progress, its report row, its cost and its typed failures keep the name of
the node. A model callback of the node makes the calls of the batches and gives
ADK one answer in place of the call that ADK would make.

:func:`batch_answers` sends one request for each batch, all at once. Each
request is the request of the node, with the instruction rendered over the
session state and the batch's own rendered keys, and the batch's own user turn.
Each call goes through the model adapter of the node, so the retry loop, the
finish-reason check, the share-of-cap warning and the schema re-ask apply to
each call. At most :func:`~katra.frameworks.widest_fan_out` batch calls of one
job run at once, across the review nodes of all its frameworks.
The first call that raises cancels the others, and its error is the node's
error.

:func:`one_answer` is the answer that ADK reads: the joined rulings as its
text, metered as all the calls together, by the rule that meters a schema
re-ask (:meth:`~katra.provider.GenerationResult.followed_by`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Mapping, Sequence
from functools import reduce
from typing import Any, TypeVar
from weakref import WeakValueDictionary

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.utils._schema_utils import validate_schema
from google.genai import types

from katra.critic_round import BatchRequest, claims_of, rendered_request
from katra.frameworks import widest_fan_out
from katra.provider import (
    NODE_LABEL,
    REASKS_METADATA_KEY,
    GenerationResult,
    answer_text,
    stamp_reasks,
)
from katra.retry import ATTEMPTS_METADATA_KEY, stamp_attempt

T = TypeVar("T")

#: The places for batch calls of each running job, by invocation ID. Each job
#: has :func:`~katra.frameworks.widest_fan_out` places, the burst that the
#: lanes of a job send, shared by the review nodes of all its frameworks. An
#: entry lives while a call of the job holds it, so a finished job leaves none.
_CALL_PLACES: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()


async def batch_answers(
    context: Context,
    llm_request: LlmRequest,
    template: str,
    output_schema: Any,
    batches: Sequence[BatchRequest],
) -> tuple[list[list[Any]], list[LlmResponse]]:
    """Each batch's rulings, and each call's response, in batch order.

    ``template`` is the node's instruction before ADK fills it. A call whose
    answer holds no text ruled on nothing, so its batch reads as an empty
    list, and the check that follows sends each of its drafts to the re-ask.
    A text that fails ``output_schema`` raises the ``ValidationError`` that
    ADK raises for the node's own answer.
    """
    agent = context.get_invocation_context().agent
    if not isinstance(agent, LlmAgent):
        raise TypeError(f"a batch call runs from a model node, not {agent!r}")
    state = context.state.to_dict()
    requests = [
        await _batch_request(llm_request, template, state, batch, agent.name)
        for batch in batches
    ]
    places = _CALL_PLACES.setdefault(
        context.invocation_id, asyncio.Semaphore(widest_fan_out())
    )
    responses = await _all_or_first_error(
        [_answer(agent.canonical_model, request, places) for request in requests]
    )
    return [_rulings(output_schema, response) for response in responses], responses


def one_answer(rulings: Sequence[Any], responses: Sequence[LlmResponse]) -> LlmResponse:
    """The node's answer: ``rulings`` as its text, metered as every call.

    Token counts and cache writes add, a charge adds only where each call
    reports one, and the attempts and the schema re-asks add. A node with no
    drafts makes no call and so never answers here (``merge`` routes around
    the critic), so ``responses`` holds at least one response.
    """
    text = json.dumps({"claims": list(rulings)})
    content = types.Content(role="model", parts=[types.Part(text=text)])
    metered = reduce(
        GenerationResult.followed_by, (GenerationResult.of(r) for r in responses)
    )
    answer = metered.into_response()
    answer.content = content
    attempts = sum(_stamped(r, ATTEMPTS_METADATA_KEY, 1) for r in responses)
    reasks = sum(_stamped(r, REASKS_METADATA_KEY, 0) for r in responses)
    (stamped,) = stamp_reasks(stamp_attempt([answer], attempts), reasks)
    return stamped


async def _batch_request(
    llm_request: LlmRequest,
    template: str,
    state: Mapping[str, Any],
    batch: BatchRequest,
    node: str,
) -> LlmRequest:
    """The node's request, with this batch's instruction and user turn.

    ADK labels a request with its node only on the path where ADK calls the
    model itself, so the label is set here.
    """
    instruction, turn = await rendered_request(template, state, batch)
    request = llm_request.model_copy(deep=True)
    request.contents = [turn]
    request.config = request.config or types.GenerateContentConfig()
    request.config.system_instruction = instruction
    request.config.labels = {**(request.config.labels or {}), NODE_LABEL: node}
    return request


async def _answer(
    model: Any, request: LlmRequest, places: asyncio.Semaphore
) -> LlmResponse:
    """The last complete response of one call, sent when ``places`` has one free.

    The node never streams, so the adapter yields its whole answer; the last
    response is the one that ADK would read.
    """
    answer: LlmResponse | None = None
    async with places:
        async for response in model.generate_content_async(request, stream=False):
            if not response.partial:
                answer = response
    if answer is None:
        raise RuntimeError("the model adapter yielded no complete response")
    return answer


async def _all_or_first_error(calls: Sequence[Awaitable[T]]) -> list[T]:
    """Each call's result in order, or the first error, the others cancelled.

    The error stays the call's own and is not wrapped in an
    ``ExceptionGroup``, so the job reads the failed answer of the node.
    """
    tasks = [asyncio.ensure_future(call) for call in calls]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _rulings(output_schema: Any, response: LlmResponse) -> list[Any]:
    """The rulings that one call's answer holds, as ADK reads a node's answer."""
    text = answer_text(response.content)
    if not text.strip():
        return []
    return claims_of(validate_schema(output_schema, text))


def _stamped(response: LlmResponse, key: str, default: int) -> int:
    """One count that the adapter stamped on ``response``, or ``default``."""
    return (response.custom_metadata or {}).get(key, default)
