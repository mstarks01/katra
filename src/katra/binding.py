"""Binding one ``(vendor, model, sampling, resilience)`` setting to one adapter.

There is one adapter per binding, shared by the nodes on it: a tier, or a node
with a model override. With no override, ten LLM nodes use two. Each is an
:class:`~katra.provider.ExecutedLlm` over an
:class:`~katra.provider.InProcessExecutor` holding the configured
``LiteLlm``, and the split is the seam that module describes: the translator
holds the binding's configuration — the credential, the seed, the reasoning effort,
the request timeout — while one call's own request is what crosses.

What this module owns is every parameter ADK will not carry for the service.

Four things ride the constructor rather than the generate-content config. Three
share one underlying reason: ADK's request map forwards them nowhere, and
LiteLLM's fail-closed ``drop_params`` cannot catch a param it is never told
about. The fourth is there because the other carrier changes its unit.

* ``seed`` and ``reasoning_effort``. On the config instead, they would vanish
  silently, while ``sampling_fingerprint`` would go on attesting to a seed the
  request never carried.
* ``timeout``, the per-request bound from ``config/resilience.toml``. ADK *does*
  forward this one, off ``types.HttpOptions.timeout`` — and that field is
  documented in milliseconds while LiteLLM reads the number it receives as
  seconds. On that carrier, ``timeout_ms = 300000`` would bound a request at 3.5
  days, and a wedged provider connection would hold a job slot until the job
  deadline fired. A conversion at that carrier is not available: the
  field is typed ``int``, so a sub-second timeout would raise at graph build
  time. LiteLLM's own kwarg is documented in seconds and takes a float.
* ``num_retries``, pinned at zero. That is not because retry is off. Retry is
  one layer up, in :mod:`katra.retry`. It is because this kwarg keeps
  the library's own retry layer, and the provider SDK's beneath it, down to
  exactly one request per call. Left at ``attempts - 1``, it multiplied to
  ``2 * attempts - 1`` requests per node, uncoordinated across every lane agent
  the job fanned out. That is the burst that turns one 429 into a storm. The
  adapters this module builds are
  :class:`~katra.provider.ExecutedLlm` instances sharing one
  process-wide budget.

Constructor kwargs reach ``acompletion`` through ``_additional_args`` before
``generation_params``, so the value survives. The service never sets
``drop_params``, here or through ``LITELLM_DROP_PARAMS``, because LiteLLM's
default is fail-closed and the sampling fingerprint's honesty depends on it.

Eight build-time gates fire per binding, so a misconfiguration fails before any
paid call rather than dying on node one of a paid-for job:

* the supported-param check (:mod:`katra.model_gate`);
* the image-request check below, for the binding of ``read_image`` where its
  model reads images (:func:`~katra.model_gate.reads_images`). It builds the request of ``read_image`` through the
  binding's own translator, offline, and refuses a request that does not hold
  exactly one ``image_url`` part in a user message;
* the output-ceiling check below, which the supported-param check cannot make.
  Every vendor accepts ``max_output_tokens``, and only the serving model objects
  to a value above what it will produce;
* the removed-``temperature`` check below, which covers that check's documented
  blind spot on Claude;
* the pinned-``temperature`` check below, which covers the same blind spot on
  OpenAI's reasoning families, where the parameter survives but holds only its
  own default. Both checks are inert under the shipped sampling, which sets no
  temperature at all, and both fire for a deployment that states one;
* the native-structured-output check below. Every LLM node binds an
  ``output_schema``, and a model the provider library cannot constrain natively
  gets that constraint emulated. Emulation sends an unresolved schema and fails
  at output validation mid-job, which is the one failure shape the other gates
  cannot see, because both the request and the response are well-formed;
* the credential check (:meth:`Vendor.credential_kwargs`), which fires once per
  binding and fails closed under :class:`~katra.vendors.ProviderAuthError`;
* the vendor-SDK check (:func:`~katra.vendors.require_sdk`), which
  asks whether the client library this vendor's provider needs is in the image.
  Once per binding, so a tier that every one of its nodes overrides needs no
  SDK — the same rule that makes it need no credential.

No vendor is privileged, and every model reaches its provider through
``LiteLlm``. ADK emits a warning when a Gemini model runs through LiteLLM. That
warning is the visible effect of having no privileged default, rather than a
misconfiguration.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Self
from urllib.parse import urlsplit

from katra.budgets import widest_llm_calls
from katra.charges import (
    charge_capturing_client_class,
    charge_reporting_llm_class,
)
from katra.connect_limit import connect_bounding_client_class, request_timeout
from katra.ladder import RUNG_KWARGS, Ladder, Rung, rungs_for, would_send

# Imported before anything that could pull in ``litellm``: this module's import
# is what pins the model-cost map to the installed copy. See
# :func:`katra.model_gate._import_litellm_hermetically`.
from katra.model_gate import (
    SCHEMA_RULES,
    ModelGateError,
    SamplingRefused,
    assert_kwarg_supported,
    check_supported,
    input_ceiling,
    output_ceiling,
    reads_images,
    takes_thinking,
)
from katra.model_tiers import (
    READ_IMAGE_NODE,
    Binding,
    ModelTierConfig,
    ReviewIndependence,
    TierSelection,
    binding_source,
    tier_named,
)
from katra.prompt_cache import (
    cache_marking_client_class,
    cache_write_reporting_llm_class,
)
from katra.provider import ExecutedLlm, InProcessExecutor, ProviderCallFailed
from katra.refusal_categories import (
    refusal_capturing_client_class,
    refusal_reporting_llm_class,
)
from katra.resilience import ResilienceConfig
from katra.retry import CallPlace
from katra.sampling import (
    GATE_NAMES,
    TARGET_NODES,
    SamplingConfig,
    SamplingResolver,
    TierSampling,
    env_var_for,
    make_resolve_sampling,
    output_target,
    sampling_by_binding,
)
from katra.vendors import (
    RefusalShape,
    Vendor,
    VendorName,
    claude_generation,
    openai_reasoning_model,
    require_sdk,
)

if TYPE_CHECKING:
    # Both deliberately type-only. A runtime ``from katra.graph import``
    # here would sort *above* the ``model_gate`` import and break the ordering
    # the comment above depends on.

    from katra.graph import ModelResolver

# LiteLLM counts retries after the first try; ``ResilienceConfig`` counts total
# attempts. The name is asserted against LiteLLM's own parameter list at build
# time because it is accepted as ``**kwargs`` — a misspelling would otherwise be
# swallowed and silently revert retry to a single try.
_NUM_RETRIES_KWARG = "num_retries"


def _vertex_host(kwargs: Mapping[str, str]) -> str:
    """The host of the saved location, by the pinned litellm's own rule."""
    from litellm.llms.vertex_ai.common_utils import get_vertex_base_url

    return urlsplit(get_vertex_base_url(kwargs["vertex_location"])).netloc


#: The endpoint host that a call of each vendor row reaches, from the kwargs
#: that :meth:`~katra.vendors.Vendor.credential_kwargs` gives. Each fixed host
#: is the pinned litellm's default for the row, as no row takes a base URL.
#: The host names a place, and no row reads a secret here.
_ENDPOINT_HOSTS: dict[VendorName, Callable[[Mapping[str, str]], str]] = {
    "vertex": _vertex_host,
    "anthropic": lambda _: "api.anthropic.com",
    "openai": lambda _: "api.openai.com",
    "bedrock": lambda kwargs: (
        f"bedrock-runtime.{kwargs['aws_region_name']}.amazonaws.com"
    ),
    "gemini": lambda _: "generativelanguage.googleapis.com",
    "openrouter": lambda _: "openrouter.ai",
}


# The per-request timeout, in LiteLLM's own unit of seconds.
#
# It sits here rather than on the node's ``http_options`` because that carrier
# changes the unit. ``types.HttpOptions.timeout`` is documented in milliseconds
# and ADK's LiteLLM path hands the number to LiteLLM unchanged, where it is read
# as seconds. On that carrier, ``timeout_ms = 300000`` would bound a request at
# 3.5 days. See :meth:`ResilienceConfig.request_timeout_seconds`.
#
# Deliberately **not** run through ``assert_kwarg_supported``, for the reason
# the ``response_format`` note below gives: that function asks
# ``all_litellm_params``, which is LiteLLM's own extra-kwarg registry.
# ``num_retries`` is in it and ``timeout`` is not, because ``timeout`` is a
# named parameter on the completion signature rather than a LiteLLM addition —
# so asserting it there fails on a correct name. The misspelling risk is covered
# instead by the test that drives the built adapter and reads the value LiteLLM
# was handed, which also pins the unit.
_TIMEOUT_KWARG = "timeout"

# ``constrain_output = false`` suppresses the schema by passing ``response_format``
# as an explicit ``None`` constructor kwarg, which ADK applies over the one it
# derived from the node's output_schema.
#
# Deliberately **not** run through ``assert_kwarg_supported``: that asks
# LiteLLM's ``all_litellm_params``, which is its own extra-kwarg registry —
# ``num_retries`` is in it, ``response_format`` is not, because the latter is an
# OpenAI-spec parameter on the completion signature rather than a LiteLLM
# addition. Asserting it there fails on a correct name, which is worse than not
# asserting: the misspelling risk is covered instead by the test that reads the
# suppressed value back off the built adapter.

# Anthropic removed ``temperature`` from Claude 4.7 onward: only the model's own
# default is accepted and a request carrying the param is rejected. LiteLLM
# knows this, and ``check_supported`` does catch it — but only for models
# already in the pinned copy's model-cost map. A Claude released after that copy
# falls back to the provider's base config and passes, which is the residual
# ``model_gate`` documents ("not a de-facto existence check"). This check covers
# that residual for the deployment that states a temperature: unset, no request
# carries the param and nothing here can fire.
#
# **It gates a param, not a model.** Nothing in this service refuses to run a
# Claude generation; what fails is the pair of a generation and a value it
# rejects, and the message names the value as the thing to remove.
#
# Deliberately a **generation floor, not a support table**. The registry holds
# no per-``(vendor, model)`` sampling set (Decision #12), because mirroring
# what LiteLLM computes forks a subsystem that drifts; a floor does not fork it,
# and when LiteLLM's map catches up this check becomes redundant rather than
# contradictory. 4.6 still accepts ``temperature``, so the floor is 4.7.
_TEMPERATURE_REMOVED_FROM = (4, 7)


def _check_temperature_unset(
    model: str, temperature: float | None, binding: Binding, knobs: str
) -> None:
    """Fail closed when a Claude generation that removed ``temperature`` is sent one.

    Keyed on the **model**, not the vendor: Vertex-hosted Claude is the same
    model under the same removal, so a vendor-keyed rule would pass exactly the
    configuration it exists to stop. A non-Claude model parses to ``None`` and
    is left entirely to :func:`check_supported`.
    """
    generation = claude_generation(model)
    if temperature is None or generation is None:
        return
    if generation >= _TEMPERATURE_REMOVED_FROM:
        removed = ".".join(str(part) for part in _TEMPERATURE_REMOVED_FROM)
        source = binding_source(binding)
        raise SamplingRefused(
            binding,
            "temperature",
            f"{source}: Claude {removed} and later do not accept 'temperature',"
            f" and {model!r} would reject the request. Remove it — {knobs}."
            " An unset temperature leaves the model's own default, which is the"
            " only value these generations serve, and is what this service"
            " ships.",
        )


# OpenAI's reasoning families serve ``temperature`` at exactly 1 and reject
# every other value. Same shape as the Claude floor above, same residual behind
# it, and the second family this residual has bitten: LiteLLM's pinned cost map
# does not know a model released after it, ``check_supported`` falls through to
# the provider's base config, and the build passes a temperature the provider
# rejects on node one.
#
# ONE is permitted rather than only-unset, which is where this differs from the
# Claude rule. Anthropic removed the parameter, so any value is wrong there and
# the message says to delete the line. OpenAI still *accepts* it at its
# default, so a tier that states 1 explicitly is asking for exactly what it
# will get — and a sweep that has to run non-greedily on a reasoning model
# needs to be able to say so.
_REASONING_TEMPERATURE = 1.0


def _check_reasoning_temperature(
    model: str, temperature: float | None, binding: Binding, knobs: str
) -> None:
    """Fail closed when an OpenAI reasoning family is sent a temperature it pins.

    Keyed on the **model**, like its Claude counterpart and for a weaker version
    of the same reason: nothing stops a reasoning identifier arriving through a
    gateway under a non-OpenAI vendor, and a vendor-keyed rule would pass it.
    A model that is not one of these families is left entirely to
    :func:`~katra.model_gate.check_supported`.
    """
    if temperature is None or not openai_reasoning_model(model):
        return
    if temperature != _REASONING_TEMPERATURE:
        source = binding_source(binding)
        raise SamplingRefused(
            binding,
            "temperature",
            f"{source}: {model!r} is an OpenAI reasoning model and serves"
            f" 'temperature' only at its default of {_REASONING_TEMPERATURE:g};"
            f" {temperature:g} would be rejected on the first request."
            f" Set it to 1, or remove it — {knobs}. Either way this model"
            " does not decode greedily.",
        )


def check_temperature(
    model: str, temperature: float | None, binding: Binding, sampling_source: str
) -> None:
    """Every temperature rule keyed on the model rather than on the vendor.

    :func:`check_supported` asks LiteLLM, so it answers only for models the
    pinned cost map already knows; both rules below cover a model newer than
    that map. A ``temperature`` of ``None`` reaches neither rule, so a tier that
    states no temperature — which is what this service ships — passes here by
    having nothing to check.

    A caller that ran only :func:`check_supported` would load a configuration
    the provider rejects on its first request: the config loads, and the
    provider refuses pair one.

    Takes the ``binding`` rather than a pre-composed source string because the
    message has to name **both** places the value can come from:
    ``sampling_source`` is where the caller read it, and :func:`_sampling_knob`
    gives the env var that overrides a tier's value. Naming only the file sent
    a reader to a line that is not there, since the shipped file sets no
    temperature and an override is the ordinary way one arrives.
    """
    knobs = _sampling_knob(binding, "temperature", sampling_source)
    _check_temperature_unset(model, temperature, binding, knobs)
    _check_reasoning_temperature(model, temperature, binding, knobs)


#: Where a tier's sampling is set, for an error message.
_SAMPLING_FILE = "config/sampling.toml"


def _sampling_source(binding: Binding, sampling: SamplingConfig) -> str:
    """Where a binding's sampling is set, for an error message."""
    if sampling.tier_block_of(binding) is None:
        return f'{_SAMPLING_FILE} nodes."{binding}"'
    return _SAMPLING_FILE


def _sampling_knob(binding: Binding, param: str, sampling_source: str) -> str:
    """Every place that sets one sampling param of a binding, for an error message.

    ``sampling_source`` is where the binding's sampling is set: the sampling
    file for a tier, or the code that pins it for a call no node makes. Only a
    tier also has an env var.
    """
    tier = tier_named(binding)
    where = f"this binding's {param} is set in {sampling_source}"
    return where if tier is None else f"{where}, or by {env_var_for(tier, param)}"


def _check_output_ceiling(
    vendor: Vendor,
    model: str,
    sampling: TierSampling,
    binding: Binding,
    sampling_source: str,
) -> None:
    """Fail closed when a binding asks for more output than its model will serve.

    The cap that code chooses (:func:`~katra.sampling.output_cap`) is never
    above the ceiling, so only a value that a config sets can fail here. Every
    provider accepts the parameter, and an over-ceiling value is rejected by
    the serving model at request time, which is node one of a paid-for job.

    An unrecognised model yields no ceiling and is not gated, the same
    open-world residual :func:`check_supported` documents.
    """
    if sampling.max_output_tokens is None:
        return
    ceiling = output_ceiling(vendor, model)
    if ceiling is None or sampling.max_output_tokens <= ceiling:
        return
    raise SamplingRefused(
        binding,
        "max_output_tokens",
        f"{binding_source(binding)}: {vendor.name} serves at most {ceiling}"
        " output tokens for"
        f" {model!r}, and this binding asks for {sampling.max_output_tokens}."
        f" Lower max_output_tokens in {sampling_source}, or"
        " select a model whose ceiling covers it — a binding that asks for more"
        " than the model will produce is rejected on its first request.",
    )


def fit_output_caps(sampling: SamplingConfig, tiers: ModelTierConfig) -> SamplingConfig:
    """``sampling`` with the output cap of each binding of ``tiers``, and of
    each node of :data:`~katra.sampling.TARGET_NODES`, from the output ceiling
    of the model that it runs on (:func:`~katra.sampling.output_cap`).

    The deployment load, :func:`build_tier_adapters` and
    :meth:`NodeBinding.from_configs` each call it, so a config that no
    Deployment loaded gets the same caps. A second call gives the same config.
    """
    selections = {binding: tiers.selection_for(binding) for binding in tiers.bindings}
    selections |= {node: selections[tiers.binding_of(node)] for node in TARGET_NODES}
    return sampling.with_output_caps(
        {
            binding: output_ceiling(selection.vendor_entry, selection.model)
            for binding, selection in selections.items()
        }
    )


@dataclass(frozen=True)
class LowCeiling:
    """A binding whose model serves fewer output tokens than the target of the
    binding, where no block states its cap: the cap is the ceiling."""

    binding: Binding
    model: str
    ceiling: int
    target: int


def low_ceilings(
    sampling: SamplingConfig, tiers: ModelTierConfig, vendor: VendorName
) -> tuple[LowCeiling, ...]:
    """Each binding of ``tiers`` on ``vendor`` whose cap that code chose is
    below its :func:`~katra.sampling.output_target`, in the order of
    :attr:`~katra.model_tiers.ModelTierConfig.bindings`. ``sampling`` holds
    the caps of :func:`fit_output_caps`, which read each ceiling through
    :func:`~katra.model_gate.output_ceiling`. A cap below the target is the
    ceiling of the model. A binding whose block states a cap is not one, and
    an unknown ceiling gives the target, so it is not one either."""
    found = []
    for binding in tiers.bindings_on(vendor):
        cap = sampling.output_caps.get(binding)
        target = output_target(binding)
        if cap is not None and cap < target:
            model = tiers.selection_for(binding).model
            found.append(LowCeiling(binding, model, cap, target))
    return tuple(found)


def _check_supported(
    vendor: Vendor, model: str, sampling: TierSampling, binding: Binding
) -> None:
    """Fail closed where LiteLLM refuses a binding's sampling for its model.

    LiteLLM's refusal names no param, so on a refusal the check asks again
    for each set param alone, and names the first one that the model refuses.
    Where the model refuses no param alone, it refuses the set, and the
    refusal names no param.
    """
    params = sampling.gate_params()
    try:
        check_supported(vendor, model, params, source=binding_source(binding))
    except ModelGateError as refused:
        param = next(
            (
                field
                for field, name in GATE_NAMES.items()
                if name in params
                and not would_send(vendor, model, {name: params[name]})
            ),
            None,
        )
        raise SamplingRefused(binding, param, str(refused)) from refused


def _translator(
    translating: Any,
    rung: Rung,
    *,
    selection: TierSelection,
    vendor: Vendor,
    tier_sampling: TierSampling,
    tiers: ModelTierConfig,
    resilience: ResilienceConfig,
    env: Mapping[str, str],
    client_cls: Any,
    charged: bool,
) -> Any:
    """One tier's translator, for one rung of its ladder.

    The one construction of a translator. A tier builds one per rung, so a
    provider refusal at run time has a translator to move to (ADR 0058).
    """
    return translating(
        model=selection.route,
        # Zero, and not because retry is off: it is one layer up, in
        # ``katra.retry``. This kwarg is what keeps the library's
        # own layer — and the provider SDK's, which it sets from this same
        # value — down to exactly one request per call, so ``attempts``
        # means requests instead of half of a product with them.
        **{_NUM_RETRIES_KWARG: 0},
        # One request's bound, from ``config/resilience.toml``. On the
        # adapter rather than on each node's ``generate_content_config``,
        # because the value is one number for the whole deployment and this
        # is the one seam where its unit is LiteLLM's own.
        # The connect phase has its own, shorter limit (:mod:`katra.connect_limit`).
        **{
            _TIMEOUT_KWARG: request_timeout(
                resilience.request_timeout_seconds(
                    tiers.upstreams_for(selection.vendor)
                )
            )
        },
        **tier_sampling.constructor_kwargs(),
        **RUNG_KWARGS[rung],
        **vendor.credential_kwargs(env, tiers.credential_mode(selection.vendor)),
        # The upstream pin, where the deployment declared one. It rides the
        # request body under litellm's ``extra_body``, which the OpenRouter
        # transformation merges into what it sends; a direct vendor and an
        # unpinned gateway contribute nothing here.
        **vendor.upstream_kwargs(tiers.upstreams_for(selection.vendor)),
        # A client that reads what the provider said about money, on every
        # tier whose vendor says anything. Every other tier gets ADK's own
        # client and reports token counts alone, which is what the cost
        # arithmetic has always run on. Named rather than spread, so the
        # seam stays a closed set of kwargs.
        #
        # Installed wherever the vendor reports a charge rather than
        # wherever the figure is recordable: the client is also what catches
        # a declared arrangement the provider contradicts, and a deployment
        # that declared the wrong one records nothing to be caught by.
        #
        # And wherever a route reaches more than one provider, because there
        # the response may name which one answered — a fact only a gateway
        # has, and the one an `openrouter` route's served build cannot give.
        # Two registry properties rather than one, because they are two
        # facts: a vendor could state a charge without naming an upstream,
        # or the reverse, and an OR keeps both reaching the reader.
        llm_client=(
            client_cls(vendor, tiers.charge_mode(selection.vendor))
            if charged
            else client_cls()
        ),
    )


#: Whether a tier's client carries the refusal layer, by the body shape that
#: its Vendor row states (:attr:`~katra.vendors.Vendor.refusal_shape`).
_CARRIES_REFUSAL_LAYER: dict[RefusalShape, bool] = {
    "stop-details": True,
    "none": False,
}


def build_tier_adapters(
    tiers: ModelTierConfig,
    sampling: SamplingConfig,
    resilience: ResilienceConfig,
    env: Mapping[str, str] | None,
) -> dict[Binding, ExecutedLlm]:
    """One configured ``LiteLlm`` per binding, or fail closed before any call.

    One for each of :attr:`~katra.model_tiers.ModelTierConfig.bindings`: each
    tier a node runs on, and each override. A tier that every one of its nodes
    overrides gets no adapter, so it needs no selection and no credential.
    What the build does not require is a credential for a provider this
    deployment does not call.

    Raises :class:`~katra.model_gate.ModelGateError` if a binding's
    sampling is unsupported by its ``(vendor, model)`` — whether LiteLLM says so
    or :func:`_check_temperature_unset` does —
    :class:`~katra.vendors.ProviderAuthError` if its credentials are
    missing, and :class:`~katra.vendors.VendorSdkError` if the vendor's
    client library is not installed.
    """
    if env is None:
        env = os.environ
    layers = _Layers.build()
    # One policy, so one budget, shared by every binding and every node on them.
    # A per-binding budget would let the lane agents storm the strong tier while
    # the base tier's untouched allowance sat beside it; a storm is a property
    # of the process, not of a binding. Capacity is one retry per LLM call of the
    # widest job — what a single job may spend from a cold bucket.
    policy = resilience.retry_policy(budget_capacity=widest_llm_calls())
    # Walked in the config's fixed order rather than the node map's, so the
    # build order does not vary with how a config file happens to list its
    # nodes. Which bindings a node runs on comes from the config.
    sampling = fit_output_caps(sampling, tiers)
    image_sampling = sampling.for_node(READ_IMAGE_NODE, tiers.binding_of)
    return {
        binding: _adapter(
            binding,
            tiers.selection_for(binding),
            sampling.for_binding(binding),
            _sampling_source(binding, sampling),
            image_sampling=image_sampling,
            tiers=tiers,
            resilience=resilience,
            env=env,
            layers=layers,
            policy=policy,
        )
        for binding in tiers.bindings
    }


def build_adapter(
    binding: Binding,
    selection: TierSelection,
    tier_sampling: TierSampling,
    sampling_source: str,
    tiers: ModelTierConfig,
    resilience: ResilienceConfig,
    env: Mapping[str, str],
) -> ExecutedLlm:
    """One adapter for a selection that no node runs on, or fail closed.

    An eval call that no graph node makes, such as the judge of
    ``evals/harness/judge_replay.py``, names its own model. The adapter goes
    through the checks of :func:`build_tier_adapters`, and ``tiers`` gives the
    credential mode, the charge arrangement and the upstream pin of the
    selection's vendor. ``sampling_source`` names where the caller sets
    ``tier_sampling``, for an error message. Its retry budget is its own.
    """
    return _adapter(
        binding,
        selection,
        tier_sampling,
        sampling_source,
        image_sampling=None,
        tiers=tiers,
        resilience=resilience,
        env=env,
        layers=_Layers.build(),
        policy=resilience.retry_policy(budget_capacity=widest_llm_calls()),
    )


@dataclass(frozen=True)
class _Layers:
    """The translator and the client classes that every adapter picks from."""

    translating: Any
    plain_clients: dict[RefusalShape, type]
    charge_clients: dict[RefusalShape, type]
    marking: dict[type, type]

    @classmethod
    def build(cls, base: type | None = None) -> Self:
        """Compose the layers once for one build, over the client class
        ``base``, or ADK's own client under the connect limit."""
        # Deferred so that importing this module never runs the ADK LiteLLM import
        # for callers that only want the helpers; by this point ``model_gate`` has
        # already pinned the cost map, so the ordering guarantee holds either way.
        from google.adk.models.lite_llm import LiteLlm, LiteLLMClient

        assert_kwarg_supported(_NUM_RETRIES_KWARG)

        # The charge layer sits on the translator, below the seam, because reading
        # what a provider said about money needs the provider's own response. The
        # retry loop sits above it in ``ExecutedLlm``, so every attempt it makes
        # passes through the charge layer and the attempt that answered is the one
        # whose figure is carried back.
        translating = cache_write_reporting_llm_class(
            charge_reporting_llm_class(refusal_reporting_llm_class(LiteLlm))
        )
        # The refusal layer is under a tier's client only where its vendor row
        # states a body shape that the layer reads. A refusal on any other tier
        # gives "refusal category not read" on the error.
        base = base or connect_bounding_client_class(LiteLLMClient)
        refusal_client = refusal_capturing_client_class(base)
        plain_clients: dict[RefusalShape, type] = {
            shape: refusal_client if layered else base
            for shape, layered in _CARRIES_REFUSAL_LAYER.items()
        }
        charge_clients = {
            shape: charge_capturing_client_class(client)
            for shape, client in plain_clients.items()
        }
        # The cache layer goes on top of whichever client a tier gets, and only
        # where the vendor row says the tier's model takes the breakpoint.
        marking = {
            client: cache_marking_client_class(client)
            for clients in (plain_clients, charge_clients)
            for client in clients.values()
        }
        return cls(translating, plain_clients, charge_clients, marking)


def _adapter(
    binding: Binding,
    selection: TierSelection,
    tier_sampling: TierSampling,
    sampling_source: str,
    *,
    image_sampling: TierSampling | None,
    tiers: ModelTierConfig,
    resilience: ResilienceConfig,
    env: Mapping[str, str],
    layers: _Layers,
    policy: Any,
) -> ExecutedLlm:
    """One binding's adapter: every build-time check, then the rungs.
    ``image_sampling`` is the sampling of ``read_image``, for the
    image-request check of its binding, or ``None`` for an adapter that no
    node runs on."""
    vendor = selection.vendor_entry
    source = binding_source(binding)

    # The model-keyed rules first: where litellm also refuses the value,
    # their message names the knob and the file, and litellm's does not.
    check_temperature(
        selection.model,
        tier_sampling.temperature,
        binding,
        sampling_source,
    )
    if tier_sampling.thinking is not None and not takes_thinking(
        vendor, selection.model
    ):
        raise SamplingRefused(
            binding,
            "thinking",
            f"{source}: the model takes no thinking level; leave it unset"
            f" ({_sampling_knob(binding, 'thinking', sampling_source)})",
        )
    _check_supported(vendor, selection.model, tier_sampling, binding)
    _check_output_ceiling(
        vendor, selection.model, tier_sampling, binding, sampling_source
    )
    rungs = rungs_for(vendor, selection.model, tier_sampling, binding)
    require_sdk(selection.vendor)
    build = partial(
        _executor,
        rungs,
        selection=selection,
        tier_sampling=tier_sampling,
        tiers=tiers,
        resilience=resilience,
        env=env,
    )
    if (
        image_sampling is not None
        and binding == tiers.binding_of(READ_IMAGE_NODE)
        and reads_images(vendor, selection.model)
    ):
        _check_image_request(build, selection, image_sampling, binding)
    # The tier's configuration — the credential, the seed, the reasoning
    # effort, the request timeout — stays on the translator, which is the
    # provider side of the seam. What crosses is one call's own request.
    kwargs = vendor.credential_kwargs(env, tiers.credential_mode(selection.vendor))
    place = CallPlace(
        node=None,
        binding=binding,
        vendor=selection.vendor,
        model=selection.model,
        host=_ENDPOINT_HOSTS[selection.vendor](kwargs),
    )
    return ExecutedLlm(
        model=selection.route,
        executor=build(layers),
        retry_policy=policy,
        place=place,
    )


def _executor(
    rungs: tuple[Rung, ...],
    layers: _Layers,
    *,
    selection: TierSelection,
    tier_sampling: TierSampling,
    tiers: ModelTierConfig,
    resilience: ResilienceConfig,
    env: Mapping[str, str],
) -> InProcessExecutor:
    """One binding's executor: a translator for each of ``rungs``, with the
    client that ``layers`` gives the binding's vendor."""
    vendor = selection.vendor_entry
    charged = vendor.reports_charge or not vendor.routes_to_one_provider
    clients = layers.charge_clients if charged else layers.plain_clients
    client_cls = clients[vendor.refusal_shape]
    if vendor.caches_prompt_prefix(selection.model):
        client_cls = layers.marking[client_cls]
    translators = {
        rung: _translator(
            layers.translating,
            rung,
            selection=selection,
            vendor=vendor,
            tier_sampling=tier_sampling,
            tiers=tiers,
            resilience=resilience,
            env=env,
            client_cls=client_cls,
            charged=charged,
        )
        for rung in rungs
    }
    return InProcessExecutor(
        Ladder(rungs), translators, SCHEMA_RULES[vendor.schema_rule(selection.model)]
    )


#: A 1 x 1 PNG: the image of the offline check of an image request.
_PROBE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x00\x00\x00\x00:~\x9bU\x00\x00\x00\nIDATx\x9cc\xf8\x0f\x00\x01\x01"
    b"\x01\x00\xb18\xf6\x14\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _RequestSeen(Exception):
    """The probe client stopped a request before LiteLLM sent it."""

    def __init__(self, messages: Any) -> None:
        super().__init__("the probe client sends nothing")
        self.messages = messages


def _probe_client() -> type:
    """ADK's client, with a call that keeps the messages and sends nothing."""
    from google.adk.models.lite_llm import LiteLLMClient

    class ProbeClient(LiteLLMClient):
        async def acompletion(self, model: Any, messages: Any, tools: Any, **_: Any):
            raise _RequestSeen(messages)

    return ProbeClient


def _check_image_request(
    build: Callable[[_Layers], InProcessExecutor],
    selection: TierSelection,
    tier_sampling: TierSampling,
    binding: Binding,
) -> None:
    """Refuse a binding whose ``read_image`` request loses its image, offline.

    The request goes through each rung of the binding's own executor and
    translator, with a client below the layers that keeps the messages that
    LiteLLM gets and sends nothing. The messages must hold exactly one
    ``image_url`` part, in a user message, with a ``data:image/png;base64,``
    URL that holds data. ADK drops an image part with no MIME type or no data,
    and LiteLLM drops an image in a system message for some vendors, with no
    error. The check runs in a thread with its own event loop, because a
    build can run inside the loop of the app.
    """
    from katra.image_requests import PNG_MIME_TYPE, image_request
    from katra.provider import GenerationRequest

    source = binding_source(binding)
    executor = build(_Layers.build(_probe_client()))
    request = GenerationRequest.project(
        selection.route, image_request(_PROBE_PNG, tier_sampling)
    )

    async def seen(step: int) -> Any:
        try:
            await executor.generate_on(request, step)
        except ProviderCallFailed as failed:
            if isinstance(failed.failure.cause, _RequestSeen):
                return failed.failure.cause.messages
            raise
        raise ModelGateError(f"{source}: the probe client sent a request")

    prefix = f"data:{PNG_MIME_TYPE};base64,"
    with ThreadPoolExecutor(max_workers=1) as thread:
        for step, rung in enumerate(executor.ladder.rungs):
            messages = thread.submit(asyncio.run, seen(step)).result()
            found = [
                (message.get("role"), part.get("image_url", {}).get("url", ""))
                for message in messages
                for part in _parts(message)
                if part.get("type") == "image_url"
            ]
            whole = [
                url
                for role, url in found
                if role == "user" and url.startswith(prefix) and url[len(prefix) :]
            ]
            if len(found) != 1 or len(whole) != 1:
                raise SamplingRefused(
                    binding,
                    None,
                    f"{source}: the {rung} request that LiteLLM gets for an image"
                    f" holds {len(found)} image_url part(s), and {len(whole)} with"
                    " PNG data in a user message; it must hold exactly one. Choose"
                    " a model for read_image whose request keeps the image",
                )


def _parts(message: Any) -> list[Any]:
    """The content parts of one LiteLLM message: none for a text message."""
    content = message.get("content")
    return (
        [part for part in content if isinstance(part, dict)]
        if isinstance(content, list)
        else []
    )


def make_resolve_model(adapters: Mapping[Binding, ExecutedLlm], tiers: ModelTierConfig):
    """Node -> the adapter for its binding, the ``ModelResolver`` the graph wants.

    The node -> binding walk stays in the tier config, so this never re-derives
    it. Nodes on one binding share an adapter instance by design: the credential
    and supported-param checks then fire once per binding rather than once per
    node.
    """

    def resolve_model(node: str) -> ExecutedLlm:
        return adapters[tiers.binding_of(node)]

    return resolve_model


@dataclass(frozen=True)
class NodeBinding:
    """Everything the graph binds onto an LLM node, as one value.

    ``resolve_sampling`` and ``tier_sampling`` are *views of the same object*:
    the first hands each node its binding's decoding params, the second is the
    clear block the report records for those same bindings. Sourced from different
    :class:`~katra.sampling.SamplingConfig` objects they would
    disagree silently — every node running on one config while the report
    attested to another, leaving each ``execution_fingerprint`` unverifiable
    against the block shipped beside it, which is precisely what the
    fingerprint exists to make impossible. :meth:`from_configs` derives both
    from one config, so that disagreement is not a bug to catch but a state
    that cannot be written down.

    ``resolve_model`` stays a caller-supplied callable rather than being derived
    here: an offline test binds scripted models through it, and taking that away
    would mean the graph could only be built by something holding credentials.
    """

    resolve_model: ModelResolver
    resolve_sampling: SamplingResolver
    tier_sampling: dict[Binding, TierSampling]
    #: Node -> the binding it runs on, from the same tier config as the two
    #: resolvers above. The report row of each node records it.
    binding_of: Callable[[str], Binding]
    #: Node -> the most input tokens its model reads, or ``None`` where
    #: litellm's local table does not hold the model (ADR 0156).
    input_limit_of: Callable[[str], int | None]
    #: How far this deployment required criticism to sit from the analysis it
    #: checks. Carried through the binding because that is the value the tier
    #: config already travels in, and the report has to state it: a reader of a
    #: ``shared`` run should see that the review was same-domain rather than
    #: work it out from two node rows naming one model. It defaults for the
    #: offline stand-ins, which bind scripted models and hold no tier config.
    review_independence: ReviewIndependence = "shared"

    @classmethod
    def from_configs(
        cls,
        tiers: ModelTierConfig,
        sampling: SamplingConfig,
        resolve_model: ModelResolver,
    ) -> Self:
        """Bind one tier config and one sampling config onto the graph's nodes.

        The node -> binding walk comes from ``tiers`` and is not re-derived; both
        sampling views come from ``sampling`` and cannot disagree.
        """
        sampling = fit_output_caps(sampling, tiers)
        return cls(
            resolve_model=resolve_model,
            resolve_sampling=make_resolve_sampling(sampling, tiers.binding_of),
            tier_sampling=sampling_by_binding(sampling, tiers.bindings),
            binding_of=tiers.binding_of,
            input_limit_of=partial(_input_limit_of, tiers),
            review_independence=tiers.review_independence,
        )


def _input_limit_of(tiers: ModelTierConfig, node: str) -> int | None:
    """The input limit of the model that ``node`` runs on under ``tiers``."""
    selection = tiers.resolve_model(node)
    return input_ceiling(selection.vendor_entry, selection.model)
