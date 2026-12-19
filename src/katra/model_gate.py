"""The build-time supported-param gate: ask LiteLLM, do not mirror it.

An unsupported sampling param must fail the build rather than the first request.
LiteLLM's ``drop_params`` default is fail-closed, so an unsupported param
otherwise raises mid-job, after earlier nodes have already been paid for.

The gate is a call rather than a table. It runs
``litellm.utils.get_optional_params`` for raise or no-raise, and discards its
output. A table cannot express what the answer depends on. Supportedness is a
function of ``(vendor, model)`` rather than of vendor, because ``vertex_ai/`` is
not one provider: LiteLLM dispatches on the model-string prefix to four config
classes, so ``vertex_ai/claude-*`` and ``vertex_ai/gemini-*`` disagree. The
first has no ``seed``, because it subclasses ``AnthropicConfig``, and the second
takes one. Some constraints are on a value instead, such as o-series
``temperature`` having to be exactly ``1``. That entry point runs both
``_check_valid_arg`` and ``_map_openai_params``, so one call catches the value
constraints too. ``get_supported_openai_params`` is merely the gate's input.

Two things the gate cannot do, both handled elsewhere:

* ``top_k`` is absent from its signature entirely, which is why ``top_k`` is not
  part of the sampling config surface at all;
* ``reasoning_effort="banana"`` passes on ``o3``, so the enum's value check is a
  pydantic ``Literal`` in :mod:`katra.sampling`.

It is also not a de-facto existence check. An unrecognised model falls back to
the provider's base config rather than raising. The narrow residual is that a
future o-series under an unrecognised naming pattern would pass the build.

``get_optional_params`` is not a documented public API. This module's tests
exercise it directly, which is what makes a ``litellm`` version bump a change
that must re-run the probe, rather than a silent dependency bump.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from functools import cache
from typing import TYPE_CHECKING, Any, Literal, get_args

import httpx

from katra.errors import ConfigError
from katra.offline import live_call_refusal
from katra.sampling import GATE_NAMES
from katra.vendors import (
    SchemaRule,
    Vendor,
    VendorName,
    claude_generation,
    openai_reasoning_model,
    vendor_for,
)

if TYPE_CHECKING:
    from katra.model_tiers import Binding
    from katra.sampling import SamplingParam

logger = logging.getLogger(__name__)


class ModelGateError(ConfigError):
    """A tier's ``(vendor, model, sampling)`` combination cannot be requested."""


class SamplingRefused(ModelGateError):
    """The model of a binding refuses the binding's sampling.

    ``binding`` names the tier or the node override. ``param`` names the
    sampling value that the model refuses, or is ``None`` where the model
    refuses the request as a whole and no one value. A caller points at the
    setting with the two.
    """

    def __init__(
        self, binding: Binding, param: SamplingParam | None, message: str
    ) -> None:
        super().__init__(message)
        self.binding = binding
        self.param = param


#: Every ``LITELLM_LOCAL_*`` switch litellm defines, set together rather than
#: chosen between. Each one turns off a remote config fetch. One of them guards
#: the Anthropic beta headers, which litellm fetches at request time from its
#: own URL. Whoever serves that JSON chooses the outgoing ``anthropic-beta``
#: header, and the only integrity check is a non-empty dict with a known
#: provider key.
#:
#: Setting a switch for a feature this service does not use does no harm, so
#: no switch is left to a judgement of which ones matter. ``test_model_gate``
#: compares this tuple against litellm's own source, so a bump that adds another
#: fails the offline suite rather than opening a quiet egress.
LITELLM_LOCAL_SWITCHES = (
    "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS",
    "LITELLM_LOCAL_AUTOROUTER_PRESETS",
    "LITELLM_LOCAL_BLOG_POSTS",
    "LITELLM_LOCAL_MODEL_COST_MAP",
    "LITELLM_LOCAL_POLICY_TEMPLATES",
)


def _import_litellm_hermetically() -> Any:
    """Import ``litellm`` with its model-cost map pinned to the installed copy.

    ``litellm`` fetches remote config in more than one place, and this pins every
    one of them. The model-cost map is the first: it is fetched from
    ``BerriAI/litellm@main`` **at import**, and
    the map backs the gate's own conditionals — so pinning the package version
    alone pins nothing, and the gate's verdict would depend on a network fetch
    made at process start. Setting ``LITELLM_LOCAL_MODEL_COST_MAP`` first removes
    both the nondeterminism and an unrequested startup egress (OWASP A02/A08).

    The variable only takes effect before the first import, so an already-imported
    ``litellm`` means it arrived too late — that fails closed rather than
    proceeding against a map of unknown provenance.
    """
    if "litellm" in sys.modules:
        raise ModelGateError(
            "litellm was imported before its local model-cost map was pinned;"
            " katra.model_gate must be imported first"
        )
    for switch in LITELLM_LOCAL_SWITCHES:
        os.environ[switch] = "True"
    # The set is plural, and the names do not rhyme. The Anthropic beta
    # headers, for one, come from a different URL behind a different variable,
    # at request time rather than at import. Whoever serves that JSON chooses
    # the outgoing `anthropic-beta` header verbatim, and litellm's only
    # integrity check is that the response is a non-empty dict with a known
    # provider key: no signature and no digest.
    #
    # A version bump must re-check this list against litellm's own source. It
    # is not derivable from the pin, which is the whole reason the pin is not
    # enough.
    import litellm

    # litellm prints banners to stdout, such as a provider list each time a
    # check meets a model name that it cannot route on its own.
    litellm.suppress_debug_info = True
    # litellm adds a handler to its loggers, which writes plain text. Without
    # it, each litellm line goes up to the root handler, which writes JSON
    # (ADR 0145). litellm's DiagnosticProcessingFilter on each of its loggers
    # still removes each secret from the line.
    for name, logger in logging.root.manager.loggerDict.items():
        if name.startswith("LiteLLM") and isinstance(logger, logging.Logger):
            logger.handlers.clear()
            logger.propagate = True
    return litellm


_litellm = _import_litellm_hermetically()


def library_sends_no_native_schema(vendor: Vendor, model: str) -> bool:
    """Whether the pinned library will not put a schema on the wire for this pair.

    **The probe's own answer, with no map lookup in it**, and the one reader of
    it. Two shapes mean the same thing to a caller, and
    :func:`emulates_structured_output` spells them differently:

    * it returns ``True`` where LiteLLM would satisfy the constraint with a
      synthesised tool, so the model is asked to follow the schema and nothing
      makes it;
    * it *raises* where LiteLLM will not map ``response_format`` at all, as
      for Bedrock's Cohere text models. A schema does not reach a model that
      refuses the parameter carrying it.

    **Narrowed, because the set was measured.** Swept over every row of the
    pinned map under a registered prefix, plus an unmapped probe per vendor,
    this call raises ``UnsupportedParamsError`` and nothing else, and
    ``tests/test_model_gate.py`` repeats that sweep. So a different exception
    is a fact nobody here has met, and it propagates rather than being read as
    a refusal. :func:`model_info` narrows the same way, to
    ``ModelNotMappedError``.

    Both are facts about what the installed library does with a request, which
    is why they belong together and why this is what a **gate** reads.
    :func:`native_structured_output` reads it too and then consults the map,
    because a report also has to say "the map does not know". A gate must not
    consult the map: ``supports_response_schema`` is a claim in a data file, and
    #819 measured one that was wrong.
    """
    return schema_support(vendor, model) != "native"


#: How the pinned library would carry a response schema for one pair.
SchemaSupport = Literal["native", "emulated", "refused"]


def schema_support(vendor: Vendor, model: str) -> SchemaSupport:
    """Whether the pinned library sends a schema natively, emulates it, or refuses it.

    The one reader of the probe. ``emulated`` is LiteLLM's synthesised tool;
    ``refused`` is a model that does not take ``response_format`` at all, which
    the call reports by raising ``UnsupportedParamsError``.
    """
    try:
        return "emulated" if emulates_structured_output(vendor, model) else "native"
    except _litellm.exceptions.UnsupportedParamsError:
        return "refused"


def native_structured_output(vendor: Vendor, model: str) -> bool | None:
    """Whether a response schema reaches this model natively, or ``None`` if unknown.

    The tri-state a boolean cannot express. ``None``
    means the pinned map carries an entry for this pair and that entry says
    nothing about response schemas, and most of its entries are silent.

    **A report may not turn that silence into a no.** LiteLLM's lookup returns
    ``False`` for a silent entry, so a matrix built on it would print
    ``unsupported`` for ``openrouter/anthropic/claude-3.7-sonnet``. That entry
    says nothing about response schemas, so the true answer is unknown.

    Emulation is checked first and is definitive. Where LiteLLM would satisfy
    the constraint with a synthesised tool, the schema does not reach the model
    natively whatever the map claims, and
    :func:`~katra.ladder.rungs_for` leaves the native rung off that
    tier's ladder on the same fact.

    The map's own key is read rather than LiteLLM's lookup, because the lookup
    is where the two answers were collapsed. An unmapped pair yields ``None``
    here for the same reason :func:`output_ceiling` yields ``None``: nobody
    knows, and saying so is the open-world residual this module reports rather
    than hides.

    **A model that refuses ``response_format`` outright is a third shape, and
    it raises.** Bedrock's Cohere text models do, because
    :func:`emulates_structured_output` asks what LiteLLM would map the param
    to, and for those it maps nothing and raises ``UnsupportedParamsError``.
    That is a definitive ``False``: a schema does not reach a model that will
    not take the parameter carrying it. It is caught here rather than left to
    the caller, because the caller is a *report* and a matrix that raises
    answers nothing at all.
    """
    if library_sends_no_native_schema(vendor, model):
        return False
    info = model_info(vendor, model)
    if info is None:
        return None
    supported = info.get("supports_response_schema")
    return supported if isinstance(supported, bool) else None


# A minimal schema-constrained request, used only to ask LiteLLM *which way* it
# would satisfy the constraint. The schema's shape is deliberately irrelevant:
# the branch is keyed on the model, not on what is being asked for, so a
# two-field object answers the same question the graph's real schemas would and
# keeps this module from importing them.
_SCHEMA_PROBE: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "probe",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
    },
}


def model_info(vendor: Vendor, model: str) -> dict[str, Any] | None:
    """LiteLLM's map entry for this ``(vendor, model)``, or ``None`` if unmapped.

    Here the open-world residual is *observable* rather than merely
    documented. Everything else in this module answers a supportedness question
    by asking LiteLLM and reading the answer, and for an unmapped model LiteLLM
    answers from the provider's base config instead of saying it does not know.
    That fallback is right for a gate — refusing to run a model the map has not
    caught up with is worse than letting it through — and wrong for a *report*,
    which must be able to distinguish "this provider does not support it" from
    "nobody here knows". :mod:`katra.conformance` is that reader.

    Returned whole rather than as a bool, since the only two callers both want a
    field out of it and a second lookup would ask LiteLLM the same question
    twice.

    LiteLLM answers an unmapped model in two shapes. It raises
    ``ModelNotMappedError``, or, where a family rule matches the name, it
    returns an entry built from that rule, with no price and a ``key`` that is
    not in ``litellm.model_cost``. Both are unmapped here, so a report never
    calls a guessed entry known.

    A third shape is an internal LiteLLM error while it builds the entry. It
    raises a bare ``Exception`` that carries the not-mapped message, and that
    error propagates. It is a fault in the map or in LiteLLM, not a model
    nobody knows, so it fails closed rather than reading as unmapped.
    """
    try:
        info = _litellm.get_model_info(
            model=model, custom_llm_provider=vendor.litellm_provider
        )
    except _litellm.exceptions.ModelNotMappedError:
        return None
    return info if info["key"] in _litellm.model_cost else None


def tool_models(name: VendorName) -> tuple[str, ...]:
    """The chat models that call tools on the vendor ``name``, from the
    pinned map.

    **The one reader of the model list that the Settings page suggests.** A
    name is listed where the map marks it a chat model that calls tools, the
    map files it under the vendor's provider or one of its sub-maps (such as
    ``vertex_ai-anthropic_models``), and :meth:`Vendor.validate_model` passes
    it (:func:`_tool_entries`). The list only suggests: the map lags each new
    model, so a name that it does not hold still runs.
    """
    return tuple(sorted(_tool_entries(name)))


@cache
def _tool_entries(name: VendorName) -> dict[str, bool]:
    """Each model that :func:`tool_models` lists, with whether its entry in
    the pinned map has ``supports_vision``."""
    vendor = vendor_for(name)
    provider = vendor.litellm_provider
    entries = {}
    for key, info in _litellm.model_cost.items():
        filed = info.get("litellm_provider") or ""
        usable = (
            info.get("mode") == "chat"
            and info.get("supports_function_calling")
            and (filed == provider or filed.startswith(f"{provider}-"))
        )
        if not usable:
            continue
        model = key.removeprefix(vendor.prefix)
        try:
            vendor.validate_model(model, "the litellm map")
        except ValueError:
            continue
        entries[model] = bool(info.get("supports_vision"))
    return entries


#: The sampling params that the Settings page shows on a tier only where each
#: model that uses the tier's sampling takes the param. The output cap and the
#: two schema choices are not here: every model takes a cap, and the format
#: ladder checks the schema.
ProbedParam = Literal["temperature", "top_p", "seed", "thinking"]

#: The value that :func:`takes_param` asks about for each param. A
#: temperature and a top p of 0.5 are not the one value that a model can fix,
#: so a model that takes only its own default refuses them.
_PROBES: dict[ProbedParam, float | int | str] = {
    "temperature": 0.5,
    "top_p": 0.5,
    "seed": 1,
    "thinking": "medium",
}

# Claude 4.7 and later take no ``temperature``: the model refuses a request
# that carries the param. ``check_supported`` knows this only for the models
# in the pinned cost map. The library gives a newer Claude the base config of
# its provider, and that config takes a temperature. This floor covers such a
# Claude.
#
# The floor stops a value, not a model. A Claude of any generation runs; the
# build refuses only a temperature that the generation does not take.
#
# The floor is not a support table. The registry holds no sampling set for
# each ``(vendor, model)`` (Decision #12), because a copy of the library's
# answers drifts from the library. When the library's map knows a model, the
# floor gives the same answer as the map. Claude 4.6 takes a temperature, so
# the floor is 4.7.
TEMPERATURE_REMOVED_FROM = (4, 7)

# An OpenAI reasoning family takes a ``temperature`` of 1 alone and refuses
# each other value. The pinned cost map does not know a model that is newer
# than the map, so ``check_supported`` gives it the base config of its
# provider. This rule covers such a model, as the Claude floor does.
REASONING_TEMPERATURE = 1.0

#: How a model-keyed rule limits ``temperature``: ``removed`` takes no value,
#: and ``default_only`` takes :data:`REASONING_TEMPERATURE` alone.
TemperatureRule = Literal["removed", "default_only"]


def temperature_rule(model: str) -> TemperatureRule | None:
    """The rule keyed on the model that limits its ``temperature``, or
    ``None`` where only :func:`check_supported` limits it.

    **The one reader of the model-keyed temperature rules.** The build refuses
    a value by this rule (``katra.binding.check_temperature``), and
    :func:`takes_param` and :func:`only_value` read it for the build and the
    Settings page. It is keyed on the
    model and not on the vendor: Vertex-hosted Claude is the same model under
    the same removal, and a reasoning identifier can arrive through a gateway
    under another vendor.
    """
    generation = claude_generation(model)
    if generation is not None and generation >= TEMPERATURE_REMOVED_FROM:
        return "removed"
    if openai_reasoning_model(model):
        return "default_only"
    return None


def only_value(vendor: Vendor, model: str, param: ProbedParam) -> float | None:
    """The one value of ``param`` that ``model`` takes, or ``None`` where no
    model-keyed rule fixes one value or where the parameter check of the
    build refuses that value too.

    **The one reader of the one accepted value.** The build refuses each other
    value (``katra.binding.check_temperature``), and the Settings page takes
    a saved value equal to this one. Only :func:`temperature_rule` fixes a
    value: ``default_only`` takes :data:`REASONING_TEMPERATURE` alone. Some
    models of that rule take no temperature at all, and
    :func:`check_supported` knows them.
    """
    if param != "temperature" or temperature_rule(model) != "default_only":
        return None
    try:
        check_supported(
            vendor,
            model,
            {GATE_NAMES[param]: REASONING_TEMPERATURE},
            source="only_value",
        )
    except ModelGateError:
        return None
    return REASONING_TEMPERATURE


def takes_param(vendor: Vendor, model: str, param: ProbedParam) -> bool:
    """Whether the pinned library sends ``param`` to this model, at a value
    that the model does not fix.

    **The one reader of the question.** The build refuses a value on a model
    that does not take it, and the Settings page shows the field of ``param``
    only where this says yes. It asks :func:`check_supported`, the parameter
    check of the build, with ``param`` alone at its value in :data:`_PROBES`,
    and for ``temperature`` also :func:`temperature_rule`. The check reads a
    thinking level as a parameter and not as a value, so it cannot tell which
    of the levels a model takes.

    A model that the pinned map does not know falls back to its provider's
    base config, so it takes each param here, and the build stays the final
    check.
    """
    if param == "temperature" and temperature_rule(model) is not None:
        return False
    try:
        check_supported(
            vendor, model, {GATE_NAMES[param]: _PROBES[param]}, source="takes_param"
        )
    except ModelGateError:
        return False
    return True


@cache
def models_without(name: VendorName, param: ProbedParam) -> tuple[str, ...]:
    """The models that :func:`tool_models` suggests for the vendor ``name``
    and that do not take ``param`` (:func:`takes_param`)."""
    vendor = vendor_for(name)
    return tuple(
        model for model in tool_models(name) if not takes_param(vendor, model, param)
    )


#: OpenRouter's public list of models. The read sends no key.
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

#: The bounds of one read of a vendor's list of models: the wait for each
#: network step, the time after which the read stops at its next chunk, and
#: the body. The lookup of the host name has no bound of its own.
MODEL_LIST_TIMEOUT_SECONDS = 5.0
MODEL_LIST_TOTAL_SECONDS = 2 * MODEL_LIST_TIMEOUT_SECONDS
MODEL_LIST_MAX_BYTES = 16 * 1024 * 1024
#: How long a failed read keeps the next question from a new read.
MODEL_LIST_RETRY_SECONDS = 60.0


def _openrouter_image_models() -> frozenset[str]:
    """The models on OpenRouter's list that take an image.

    Each row of ``data`` names its input types in
    ``architecture.input_modalities``. A row without them is not an image
    model here. A body that is not JSON raises :class:`ValueError`, and one
    that is not an object with a ``data`` list raises :class:`TypeError`.
    """
    body = bytearray()
    deadline = time.monotonic() + MODEL_LIST_TOTAL_SECONDS
    with (
        httpx.Client(timeout=MODEL_LIST_TIMEOUT_SECONDS) as client,
        client.stream("GET", OPENROUTER_MODELS_URL) as response,
    ):
        response.raise_for_status()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > MODEL_LIST_MAX_BYTES:
                raise ValueError(
                    f"the list is larger than {MODEL_LIST_MAX_BYTES} bytes"
                )
            if time.monotonic() > deadline:
                raise ValueError(
                    f"the list took longer than {MODEL_LIST_TOTAL_SECONDS} seconds"
                )
    parsed = json.loads(body)
    rows = parsed.get("data") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        raise TypeError("the list holds no data array")
    return frozenset(
        row["id"]
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and "image" in _strings(row.get("architecture"), "input_modalities")
    )


def _strings(table: object, key: str) -> tuple[str, ...]:
    """The strings of the list ``table[key]``: none where either is absent."""
    found = table.get(key) if isinstance(table, dict) else None
    if not isinstance(found, list):
        return ()
    return tuple(item for item in found if isinstance(item, str))


#: Each vendor's reader of its own list of the models that read images, for a
#: model that the pinned map does not hold (ADR 0166). ``None`` where the
#: vendor publishes no list that names the input types of each model.
IMAGE_MODEL_LISTS: dict[VendorName, Callable[[], frozenset[str]] | None] = {
    "vertex": None,
    "anthropic": None,
    "openai": None,
    "bedrock": None,
    "gemini": None,
    "openrouter": _openrouter_image_models,
}

#: The lists that a read found, by vendor.
_listed: dict[str, frozenset[str]] = {}
#: The last failed read of each vendor's list: its time and its reason.
_failures: dict[str, tuple[float, str]] = {}


def listed_image_models(name: VendorName) -> frozenset[str]:
    """The models that the vendor ``name``'s own list marks as image models.

    Empty where the vendor has no such list, where
    :func:`~katra.offline.live_call_refusal` refuses the read (offline mode or
    a retired setting), and where the read fails, so the check fails closed. A failure logs its
    reason and keeps it for :func:`list_failure`, and no new read starts for
    :data:`MODEL_LIST_RETRY_SECONDS`.
    """
    reader = IMAGE_MODEL_LISTS[name]
    if reader is None or live_call_refusal(f"the model list of {name}") is not None:
        return frozenset()
    if name in _listed:
        return _listed[name]
    failed = _failures.get(name)
    if failed is not None and time.monotonic() - failed[0] < MODEL_LIST_RETRY_SECONDS:
        return frozenset()
    try:
        _listed[name] = reader()
    except (httpx.HTTPError, ValueError, TypeError, RecursionError) as exc:
        logger.warning("the model list of %s could not be read: %s", name, exc)
        _failures[name] = (time.monotonic(), str(exc) or type(exc).__name__)
        return frozenset()
    _failures.pop(name, None)
    return _listed[name]


def list_failure(name: VendorName) -> str | None:
    """Why the last read of the vendor ``name``'s list failed, or ``None``
    where no read failed since the last read that passed."""
    failed = _failures.get(name)
    return None if failed is None else failed[1]


def reads_images(vendor: Vendor, model: str) -> bool:
    """Whether the model reads an image (ADR 0166).

    **The one reader of the question.** The build, the image pages and the
    Settings page ask it. The pinned map answers first. For a model that the
    map does not mark, the vendor's own list answers, where
    :data:`IMAGE_MODEL_LISTS` has a reader for the vendor.
    """
    info = model_info(vendor, model)
    if info is not None and info.get("supports_vision"):
        return True
    return model in listed_image_models(vendor.name)


def image_models(name: VendorName, *, read_list: bool) -> tuple[str, ...]:
    """The models that the Settings page suggests for the row that
    ``read_image`` runs on: each one that :func:`reads_images` passes, from
    :func:`tool_models` and, where ``read_list`` is true, from the vendor's
    own list."""
    vendor = vendor_for(name)
    names = {model for model, vision in _tool_entries(name).items() if vision}
    for model in listed_image_models(name) if read_list else ():
        try:
            vendor.validate_model(model, f"the model list of {name}")
        except ValueError:
            continue
        names.add(model)
    return tuple(sorted(names))


#: A keyword that the ``keywords_dropped`` rule removes.
DroppedKeyword = Literal["pattern", "default", "title"]
_DROPPED_KEYWORDS: frozenset[DroppedKeyword] = frozenset(get_args(DroppedKeyword))

#: A keyword whose value maps a name to a schema. Each name is data, so a
#: property called ``title`` stays.
NamedSchemaKeyword = Literal["properties", "$defs", "patternProperties"]
_NAMED_SCHEMAS: frozenset[NamedSchemaKeyword] = frozenset(get_args(NamedSchemaKeyword))

#: A keyword whose value is data and holds no schema.
LiteralKeyword = Literal["enum", "const", "examples", "required"]
_LITERAL_KEYWORDS: frozenset[LiteralKeyword] = frozenset(get_args(LiteralKeyword))


#: The most values that the ``keywords_dropped`` rule leaves in one ``enum``.
#: Google publishes no limit. A measurement on Vertex AI gives a 400 error for
#: an ``enum`` of 128 values and a 200 for one of 120, so the limit sits below
#: that pass.
MAX_GEMINI_ENUM_VALUES = 100


def _keywords_dropped(schema: Any) -> Any:
    """``schema`` with each keyword in :data:`_DROPPED_KEYWORDS` removed, at
    each depth. A property name and a literal value do not change.

    ``maxItems`` goes only from an array whose ``items`` holds an ``enum``.
    Vertex AI refuses that pair with a 400 error, and Gemini applies each other
    ``maxItems``. An ``enum`` of more than :data:`MAX_GEMINI_ENUM_VALUES` values
    goes, and its field stays a plain string.
    """
    if isinstance(schema, list):
        return [_keywords_dropped(item) for item in schema]
    if not isinstance(schema, Mapping):
        return schema
    items = schema.get("items")
    enum_items = isinstance(items, Mapping) and "enum" in items
    large_enum = len(schema.get("enum", ())) > MAX_GEMINI_ENUM_VALUES
    kept: dict[str, Any] = {}
    for key, value in schema.items():
        if (
            key in _DROPPED_KEYWORDS
            or (key == "maxItems" and enum_items)
            or (key == "enum" and large_enum)
        ):
            continue
        if key in _LITERAL_KEYWORDS:
            kept[key] = value
        elif key in _NAMED_SCHEMAS and isinstance(value, Mapping):
            kept[key] = {name: _keywords_dropped(item) for name, item in value.items()}
        else:
            kept[key] = _keywords_dropped(value)
    return kept


#: Each :data:`~katra.vendors.SchemaRule`, as the function that
#: applies it.
#:
#: ``bounds_described`` is the pinned litellm's own rule for Claude's
#: constrained decoding, which litellm applies on the direct Anthropic path. One
#: function for every vendor that serves Claude keeps the bound text identical,
#: and no second copy of its labels exists here. It is idempotent, so the direct
#: path, where litellm applies it again, sends what it sent before.
SCHEMA_RULES: dict[SchemaRule, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "as_built": dict,
    "bounds_described": _litellm.AnthropicConfig.filter_anthropic_output_schema,
    "keywords_dropped": _keywords_dropped,
}


def output_ceiling(vendor: Vendor, model: str) -> int | None:
    """The most output tokens this ``(vendor, model)`` will serve, if known.

    Asked of LiteLLM's model-cost map rather than mirrored in a table here, for
    the reason :mod:`katra.sampling`'s raw tier gives for not bounding
    ``max_output_tokens`` at load time: the ceiling is a per-``(vendor, model)``
    fact, and a copy of it drifts against the provider actually serving the
    request.

    Deliberately **not** part of :func:`check_supported`. That gate is a
    raise/no-raise question about whether a param can be *sent*, and
    ``max_output_tokens`` above the ceiling sends perfectly well — every vendor
    accepts the parameter, and only the serving model objects, at request time,
    on node one of a paid-for job.

    ``None`` where the map has no entry, which is the same open-world residual
    :func:`check_supported` carries: an unrecognised model is not gated, because
    the alternative is refusing to run a model the map has not caught up with.
    """
    return _ceiling(vendor, model, "max_output_tokens")


def input_ceiling(vendor: Vendor, model: str) -> int | None:
    """The most input tokens this ``(vendor, model)`` reads, if known.

    Asked of LiteLLM's local model table for the reason :func:`output_ceiling`
    gives. The admission reads it, so a prompt over it is refused before any
    model call (ADR 0156). ``None`` where the table has no entry: the
    open-world residual of :func:`output_ceiling`.
    """
    return _ceiling(vendor, model, "max_input_tokens")


def _ceiling(vendor: Vendor, model: str, key: str) -> int | None:
    """The integer ``key`` of litellm's entry for this ``(vendor, model)``,
    or ``None`` where the model is unmapped or the entry holds no positive
    integer. The map gives 0 for a model whose limit it does not know."""
    info = model_info(vendor, model)
    if info is None:
        return None
    ceiling = info.get(key)
    return ceiling if isinstance(ceiling, int) and ceiling > 0 else None


def emulates_structured_output(vendor: Vendor, model: str) -> bool:
    """Whether schema constraint reaches this model *emulated*, not natively.

    Some providers constrain output to a schema directly; where a model is not
    known to support that, LiteLLM falls back to synthesising a single tool
    whose input schema is the response schema and forcing a call to it. The two
    are not equivalent, and the difference is silent at build time. The native
    path constrains decoding, so the response matches the schema. The emulated
    path only asks: the model usually follows the tool's input schema, and
    nothing makes it. A response that does not match fails the node's own
    output validation after the call is paid for.

    ``$defs`` is not the difference. Under the pinned litellm, the direct
    Anthropic path resolves ``$ref``/``$defs`` before it sends, but the Bedrock
    native path sends them as-is, and Bedrock documents internal references as
    supported. The emulated path sends them as-is too. How often a model
    breaks the schema on the emulated path is not measured here; the gate
    refuses it because no guarantee exists.

    Asked as a **call**, like :func:`check_supported`, and detected by its
    signature rather than by mirroring which models are on which path: the
    presence of LiteLLM's own internal response-format tool in the mapped
    params. A table of supported models here would be the thing this module
    exists not to be, and would drift the moment a model is added upstream.

    Deliberately **not** the question "is a schema honoured at all", which
    litellm's own ``supports_response_schema`` answers. That one says ``True``
    for models on both paths, so it cannot see this difference — and it says
    ``False`` for a silent map entry too, which is why nothing in this service
    reads it directly.
    """
    params = _litellm.utils.get_optional_params(
        model=model,
        custom_llm_provider=vendor.litellm_provider,
        response_format=_SCHEMA_PROBE,
    )
    tools = params.get("tools") or []
    return any(
        _tool_name(tool) == _litellm.constants.RESPONSE_FORMAT_TOOL_NAME
        for tool in tools
    )


def _tool_name(tool: Any) -> str | None:
    """A tool's name under either wire shape LiteLLM emits.

    Anthropic-shaped tools carry ``name`` at the top level; OpenAI-shaped ones
    nest it under ``function``. Reading both keeps the check provider-neutral.
    """
    if not isinstance(tool, dict):
        return None
    nested = tool.get("function")
    if isinstance(nested, dict) and "name" in nested:
        return nested["name"]
    return tool.get("name")


def assert_kwarg_supported(name: str) -> None:
    """Fail closed if LiteLLM does not recognise a constructor kwarg by that name.

    ADK's ``LiteLlm`` takes ``**kwargs`` and forwards them verbatim, so a
    misspelled parameter is not an error anywhere — it is simply carried along
    and ignored. For ``num_retries`` that would silently revert retry to a
    single try, and nothing downstream would show it.
    """
    if name not in _litellm.utils.all_litellm_params:
        raise ModelGateError(
            f"{name!r} is not a litellm parameter; it would be forwarded and"
            " ignored rather than taking effect"
        )


def check_supported(
    vendor: Vendor, model: str, params: dict[str, Any], source: str
) -> None:
    """Raise if this provider would reject these sampling params for this model.

    ``source`` names the tier whose config is being checked so the error points
    at the knob to turn. The return value of the underlying call is deliberately
    discarded: the gate is the raise, not the mapped parameter set.

    Only ``UnsupportedParamsError`` is a refusal. Any other error is a fault in
    LiteLLM, and it propagates, so no caller reads it as a refusal.
    """
    try:
        _litellm.utils.get_optional_params(
            model=model,
            custom_llm_provider=vendor.litellm_provider,
            **params,
        )
    except _litellm.exceptions.UnsupportedParamsError as exc:
        raise ModelGateError(
            f"{source}: {vendor.name} cannot serve {model!r} with the configured"
            f" sampling — {exc}"
        ) from exc
