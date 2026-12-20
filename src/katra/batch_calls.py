"""The calls of one model node that does its work in batches.

A critic node rules on one batch of drafts in each call
(:meth:`~katra.critic_round.CriticRound.batches`), and a lane of a package
with target batches files claims on one target batch in each call
(:meth:`~katra.frameworks.TargetBatches.batches`). So the output of one call
does not grow with the system. The node stays one ADK ``LlmAgent``:
its progress, its report row, its cost and its typed failures keep the name of
the node. A model callback of the node makes the calls of the batches and gives
ADK one answer in place of the call that ADK would make.

:func:`batch_answers` sends one request for each batch, all at once. Each
request is the request of the node, with the instruction rendered over the
session state and the batch's own rendered keys, and the batch's own user turn.
Each call goes through the model adapter of the node, so the retry loop, the
finish-reason check, the share-of-cap warning and the schema re-ask apply to
each call. Each call takes one of the places of its job
(:func:`job_places`). The first call that raises cancels the others, and its
error is the node's error.

:func:`one_answer` is the answer that ADK reads: the joined entries as its
text, metered as all the calls together, by the rule that meters a schema
re-ask (:meth:`~katra.provider.GenerationResult.followed_by`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import partial, reduce
from typing import Any, TypeVar
from weakref import WeakValueDictionary

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.utils._schema_utils import validate_schema
from google.genai import types
from pydantic import BaseModel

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

#: How the caller reads the entries of one call's answer.
AnswerReader = Callable[[LlmResponse], list[Any]]

#: The places for batch calls of each running job, by invocation ID. Each job
#: has :func:`~katra.frameworks.widest_fan_out` places, the burst that the
#: lanes of a job send, shared by the review nodes of all its frameworks. An
#: entry lives while a call of the job holds it, so a finished job leaves none.
_CALL_PLACES: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()


async def batch_answers(
    context: Context,
    llm_request: LlmRequest,
    template: str,
    batches: Sequence[BatchRequest],
    read: AnswerReader,
    schema: type[BaseModel] | None = None,
) -> tuple[list[list[Any]], list[LlmResponse]]:
    """Each batch's entries, as ``read`` gives them, and each call's response,
    in batch order.

    ``template`` is the node's instruction before ADK fills it. Each call
    waits for a place of its job (:func:`job_places`). ``schema`` is the
    schema of a batch call where it is not the node's own, as for ``extract``
    on a diagram job: each request then asks the model for it, and the
    adapter's schema re-ask checks the answer against it.
    """
    agent = _model_node(context)
    state = context.state.to_dict()
    requests = [
        await _batch_request(llm_request, template, state, batch, agent.name, schema)
        for batch in batches
    ]
    places = job_places(context)
    responses = await _all_or_first_error(
        [_answer(agent.canonical_model, request, places) for request in requests]
    )
    return [read(response) for response in responses], responses


def job_places(context: Context) -> asyncio.Semaphore:
    """The places that the lane calls and the batch calls of one job share:
    :func:`~katra.frameworks.widest_fan_out`, across the lanes and the review
    nodes of all its frameworks. Each lane call takes a place, the one call of
    a lane (:func:`placed_answer`) and each target batch call, so a job never
    holds more than that many of these calls at once."""
    return _CALL_PLACES.setdefault(
        context.invocation_id, asyncio.Semaphore(widest_fan_out())
    )


async def placed_answer(context: Context, llm_request: LlmRequest) -> LlmResponse:
    """The answer of the node's own request, sent when a place of its job is
    free (:func:`job_places`).

    The request is the one that ADK built for the node, so the call is the
    call that ADK would make. The node's label is set, as for a batch call.
    """
    agent = _model_node(context)
    request = _labelled(llm_request, agent.name)
    return await _answer(agent.canonical_model, request, job_places(context))


def silent_answer(responses: Sequence[LlmResponse]) -> LlmResponse | None:
    """The node's answer with no text, metered as every call, where a call's
    answer holds no text; else ``None``.

    ADK writes no output key for an answer with no text, so a node whose
    batch call wrote nothing fails as a node whose one call wrote nothing
    does.
    """
    if all(answer_text(response.content).strip() for response in responses):
        return None
    answer = one_answer([], responses)
    answer.content = types.Content(role="model", parts=[])
    return answer


def rulings_reader(output_schema: Any) -> AnswerReader:
    """A reader of the rulings that one call's answer holds, as ADK reads the
    node's own answer.

    A call whose answer holds no text ruled on nothing, so its batch reads as
    an empty list, and the check that follows sends each of its drafts to the
    re-ask. A text that fails ``output_schema`` raises the ``ValidationError``
    that ADK raises for the node's own answer.
    """
    return partial(_rulings, output_schema)


def proposals_reader(output_schema: Any) -> AnswerReader:
    """A reader of the proposals that one lane call's answer holds, each entry
    as the model wrote it.

    The text is checked against ``output_schema`` as for
    :func:`rulings_reader`, and the entries stay raw, so the lane's own schema
    reads the joined answer once and keeps each invalid entry with its fault
    (:class:`~katra.claims.ProposalBatch`). A call with no text filed nothing.
    """
    return partial(_proposals, output_schema)


def answer_reader(output_schema: Any) -> AnswerReader:
    """A reader of one call's whole answer, validated against
    ``output_schema`` as ADK reads the node's own answer: a list of the one
    validated answer, or an empty list where the answer holds no text."""
    return partial(_whole, output_schema)


def one_answer(entries: Sequence[Any], responses: Sequence[LlmResponse]) -> LlmResponse:
    """The node's answer: ``entries`` as its text, metered as every call.

    Token counts and cache writes add, a charge adds only where each call
    reports one, and the attempts and the schema re-asks add. A node answers
    here only where it made a batch call: a critic with no drafts makes no
    call (``merge`` routes around it), and a lane with one target batch makes
    its one call through :func:`placed_answer`, which answers with that
    call's own response. So ``responses`` holds at least one response.
    """
    return answer_of(json.dumps({"claims": list(entries)}), responses)


def answer_of(text: str, responses: Sequence[LlmResponse]) -> LlmResponse:
    """The node's answer: ``text``, metered as every call of ``responses``,
    by the rule of :func:`one_answer`."""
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
    schema: type[BaseModel] | None,
) -> LlmRequest:
    """The node's request, with this batch's instruction and user turn, and
    ``schema`` as its response schema where it is given.

    ADK labels a request with its node only on the path where ADK calls the
    model itself, so the label is set here.
    """
    instruction, turn = await rendered_request(template, state, batch)
    request = _labelled(llm_request, node)
    request.contents = [turn]
    request.config.system_instruction = instruction
    if schema is not None:
        request.config.response_schema = schema
    return request


def _model_node(context: Context) -> LlmAgent:
    """The model node that runs ``context``'s call."""
    agent = context.get_invocation_context().agent
    if not isinstance(agent, LlmAgent):
        raise TypeError(f"a node call runs from a model node, not {agent!r}")
    return agent


def _labelled(llm_request: LlmRequest, node: str) -> LlmRequest:
    """A copy of ``llm_request`` with the label of ``node``."""
    request = llm_request.model_copy(deep=True)
    request.config = request.config or types.GenerateContentConfig()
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
    text = _text_of(response)
    return [] if text is None else claims_of(validate_schema(output_schema, text))


def _proposals(output_schema: Any, response: LlmResponse) -> list[Any]:
    """The entries that one lane call's answer holds, as the model wrote them."""
    text = _text_of(response)
    if text is None:
        return []
    validate_schema(output_schema, text)
    return claims_of(json.loads(text))


def _whole(output_schema: Any, response: LlmResponse) -> list[Any]:
    """One call's whole answer, validated, or nothing for no text."""
    text = _text_of(response)
    return [] if text is None else [validate_schema(output_schema, text)]


def _text_of(response: LlmResponse) -> str | None:
    """The text of one call's answer, or ``None`` where it holds no text."""
    text = answer_text(response.content)
    return text if text.strip() else None


def _stamped(response: LlmResponse, key: str, default: int) -> int:
    """One count that the adapter stamped on ``response``, or ``default``."""
    return (response.custom_metadata or {}).get(key, default)
