"""A node's output schema, as each vendor's ``schema_rule`` sends it.

Drives the shipped binding down to the call litellm receives, then runs the
pinned litellm's own transform on what it received. So each assertion reads the
request a provider would get, and not only what this service handed over.

The Bedrock half is the defect #1409 records: AWS documents a 400 error for a
structured-output schema that carries ``minimum``, ``maximum``, ``multipleOf``,
``minLength`` or ``maxLength``, and allows ``minItems`` only at 0 or 1
(Bedrock structured-outputs page, read 2026-10-02). The Converse transform sends
every bound unchanged, so the ``bounds_described`` rule rewrites the schema first.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator, Mapping
from typing import Any

import httpx
import pytest
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.utils._schema_utils import validate_schema
from google.genai import types
from pydantic import BaseModel, ValidationError

from evals.harness.paths import REPO_ROOT
from katra.assertions import CatalogProposal
from katra.binding import build_tier_adapters
from katra.capability_reader import CapabilityReading, CapabilityRow
from katra.claims import REFERENCE_SHAPES
from katra.conformance import REFERENCE_MODELS
from katra.diagram_model import DiagramRows
from katra.frameworks import SCHEMAS, schemas_for
from katra.frameworks.stride.record import ThreatRulings
from katra.graph import EXTRACTION_SCHEMAS
from katra.model_gate import (
    MAX_GEMINI_ENUM_VALUES,
    SCHEMA_RULES,
    _litellm,
    emulates_structured_output,
    schema_support,
)
from katra.provider import GenerationRequest, InProcessExecutor, schema_as_tool
from katra.resilience import load_resilience
from katra.sampling import load_sampling
from katra.system_model import EmittedSystemModel
from katra.vendors import (
    _CLAUDE_FAMILY,
    VENDOR_NAMES,
    VERTEX_LOCATION_VAR,
    CredentialMode,
    VendorName,
    vendor_for,
)
from tests.factories import (
    collected,
    declared_env,
    inject_transport,
    tiers_for,
    translator_of,
)
from tests.test_vendor_neutrality import _model_facing_schemas

#: Every call here ends at a client the test supplies, never at a network.
pytestmark = pytest.mark.usefixtures("supplied_transport")

CONFIG = REPO_ROOT / "config"

#: A real node schema, so the bounds under test are ones the graph sends.
SCHEMA = schemas_for("stride").proposals

#: The keywords AWS documents as refused, and the one it limits.
BEDROCK_REFUSED = {"minimum", "maximum", "multipleOf", "minLength", "maxLength"}
BEDROCK_LIMITED_MIN_ITEMS = {0, 1}

#: The keywords Claude's constrained decoding refuses with a 400 error
#: (Anthropic's structured-outputs page, read 2026-10-02).
CLAUDE_REFUSED = {"minimum", "maximum", "multipleOf", "minLength", "maxLength"}

#: A Claude in each spelling of a vendor that serves Claude. ``openai`` and
#: ``gemini`` serve one provider's own models, and neither is Claude.
CLAUDE_ON: dict[VendorName, str] = {
    "anthropic": "claude-sonnet-5",
    "bedrock": "global.anthropic.claude-sonnet-4-6",
    "openrouter": "anthropic/claude-sonnet-4.6",
    "vertex": "claude-sonnet-4-6",
}

#: A Bedrock Claude that the pinned litellm sends on the native path and that
#: takes a forced tool. The pinned litellm sends Claude 5 on the tool path there,
#: and Opus 5.5 refuses a forced tool, so a test of either path names this one.
BEDROCK_SONNET_4_6 = CLAUDE_ON["bedrock"]

FAKE_ENV = {
    var: value
    for name in VENDOR_NAMES
    for mode in vendor_for(name).credential_modes
    for var, value in declared_env(name, mode).items()
}


class Capturing:
    """A litellm client that records one call and answers with ``message``."""

    def __init__(self, message: dict[str, Any] | None = None) -> None:
        self.kwargs: dict[str, Any] = {}
        self.message = message or {"role": "assistant", "content": "{}"}

    async def acompletion(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return _litellm.ModelResponse(
            choices=[{"index": 0, "message": self.message, "finish_reason": "stop"}],
            model=kwargs["model"],
            usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        )


def drive_strong_tier(
    vendor: VendorName,
    client: Capturing,
    *,
    sampling_env: dict[str, str] | None = None,
    rewrite: bool = True,
    model: str | None = None,
) -> list[Any]:
    """One ``SCHEMA`` call through the built strong-tier adapter, to ``client``.

    ``rewrite=False`` applies ``as_built`` in place of the vendor's rule.
    ``model`` replaces the vendor's reference pair on both tiers.
    """
    adapters = build_tier_adapters(
        tiers_for(vendor, models=None if model is None else (model, model)),
        load_sampling(CONFIG / "sampling.toml", env=sampling_env or {}),
        load_resilience(CONFIG / "resilience.toml", env={}),
        env=FAKE_ENV,
    )
    adapter = adapters["strong"]
    if not rewrite:
        executor = adapter.executor
        assert isinstance(executor, InProcessExecutor)
        executor._rewrite_schema = dict
    translator_of(adapter).llm_client = client
    request = LlmRequest(
        model=adapter.model,
        contents=[types.Content(role="user", parts=[types.Part(text="x")])],
        config=types.GenerateContentConfig(response_schema=SCHEMA),
    )

    return asyncio.run(collected(adapter.generate_content_async(request, False)))


def _response_format(
    vendor: VendorName, *, rewrite: bool = True, model: str | None = None
) -> Any:
    """The ``response_format`` the built adapter hands litellm for ``SCHEMA``."""
    client = Capturing()
    drive_strong_tier(vendor, client, rewrite=rewrite, model=model)
    return client.kwargs["response_format"]


def _mapped(
    vendor: VendorName, response_format: Any, model: str | None = None
) -> dict[str, Any]:
    """What the pinned litellm maps ``response_format`` to for this vendor."""
    model = model or REFERENCE_MODELS[vendor][1]
    return _litellm.utils.get_optional_params(
        model=model,
        custom_llm_provider=vendor_for(vendor).litellm_provider,
        response_format=response_format,
    )


def _nodes(schema: Any) -> Iterator[Mapping[str, Any]]:
    """Every mapping inside a JSON schema, a schema sent as JSON text included."""
    if isinstance(schema, str) and schema.startswith("{"):
        yield from _nodes(json.loads(schema))
    elif isinstance(schema, Mapping):
        yield schema
        for value in schema.values():
            yield from _nodes(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _nodes(value)


def _bedrock_schema(response_format: Any) -> dict[str, Any]:
    mapped = _mapped("bedrock", response_format, BEDROCK_SONNET_4_6)
    text = mapped["outputConfig"]["textFormat"]["structure"]["jsonSchema"]["schema"]
    return json.loads(text)


def test_the_bedrock_test_model_takes_both_paths_under_the_pin():
    """Without this, a test of one path could pass on another."""
    from katra.ladder import _PROBE_TOOL, RUNG_KWARGS, would_send

    forced_tool = {"tools": [_PROBE_TOOL], **RUNG_KWARGS["forced_tool"]}
    bedrock = vendor_for("bedrock")

    assert not emulates_structured_output(bedrock, BEDROCK_SONNET_4_6)
    assert would_send(bedrock, BEDROCK_SONNET_4_6, forced_tool)


def test_the_node_schema_carries_bounds():
    """Without a bound, the tests below would pass on nothing."""
    found = {key for node in _nodes(SCHEMA.model_json_schema()) for key in node}
    assert found & BEDROCK_REFUSED


def test_bedrock_receives_no_bound_it_refuses():
    schema = _bedrock_schema(_response_format("bedrock", model=BEDROCK_SONNET_4_6))

    refused = sorted(
        key for node in _nodes(schema) for key in node if key in BEDROCK_REFUSED
    )
    over_limit = sorted(
        node["minItems"]
        for node in _nodes(schema)
        if node.get("minItems", 0) not in BEDROCK_LIMITED_MIN_ITEMS
    )
    assert refused == []
    assert over_limit == []


def test_bedrock_still_states_each_bound_to_the_model():
    """A bound moves into the field's description; it does not disappear."""
    schema = _bedrock_schema(_response_format("bedrock", model=BEDROCK_SONNET_4_6))

    descriptions = " ".join(
        node["description"]
        for node in _nodes(schema)
        if isinstance(node.get("description"), str)
    )
    assert "maximum length:" in descriptions


def test_bedrock_receives_a_refused_bound_as_built():
    """Under ``as_built``, Bedrock receives a bound it refuses."""
    schema = _bedrock_schema(
        _response_format("bedrock", rewrite=False, model=BEDROCK_SONNET_4_6)
    )

    assert {key for node in _nodes(schema) for key in node} & BEDROCK_REFUSED


def test_the_anthropic_wire_does_not_change():
    """litellm applies the same rule on this path, so the rule is idempotent here."""
    after = _mapped("anthropic", _response_format("anthropic"))
    before = _mapped("anthropic", _response_format("anthropic", rewrite=False))

    assert after == before


@pytest.mark.parametrize("vendor", VENDOR_NAMES)
def test_every_vendor_names_a_rule_the_executor_can_apply(vendor):

    entries = vendor_for(vendor).schema_rules
    assert {entry.rule for entry in entries} <= SCHEMA_RULES.keys()
    assert entries[-1].family.pattern == "", "the last entry answers every model"


@pytest.mark.parametrize("vendor", VENDOR_NAMES)
def test_every_row_that_serves_claude_describes_its_bounds(vendor):
    """``schema_rules`` answers for Claude wherever ``form_rules`` serves it.

    Checked against the other table rather than a list of vendors, so a row
    added tomorrow with a Claude form rule cannot send Claude its bounds.
    """
    row = vendor_for(vendor)
    serves_claude = any(rule.family is _CLAUDE_FAMILY for rule in row.form_rules)

    if not serves_claude:
        pytest.skip(f"{vendor} serves no Claude")
    assert row.schema_rule(CLAUDE_ON.get(vendor, "claude-sonnet-4-6")) == (
        "bounds_described"
    )


@pytest.mark.parametrize(("vendor", "model"), sorted(CLAUDE_ON.items()))
def test_a_claude_sent_a_native_schema_gets_no_bound_it_refuses(vendor, model):
    """Claude refuses these bounds on every vendor that sends it a native schema.

    A vendor that sends Claude no native schema reaches it through a tool,
    which takes the bounds, so this asks only the native ones.
    """
    if schema_support(vendor_for(vendor), model) != "native":
        pytest.skip(f"{vendor} sends {model} no native schema")

    mapped = _mapped(vendor, _response_format(vendor, model=model), model)

    assert {key for node in _nodes(mapped) for key in node} & CLAUDE_REFUSED == set()


def test_openrouter_gpt_wire_does_not_change():
    """The archive's OpenRouter models keep the schema they were measured on."""
    model = "openai/gpt-5.6-terra"

    sent = _response_format("openrouter", model=model)

    assert sent == _response_format("openrouter", model=model, rewrite=False)
    assert {key for node in _nodes(sent) for key in node} & CLAUDE_REFUSED


#: The keywords that the schema rule of the Gemini family drops.
GEMINI_DROPPED = {"pattern", "default", "title"}

#: A Gemini in the spelling of each vendor that serves Gemini.
GEMINI_ON: dict[VendorName, str] = {
    "gemini": "gemini-3.5-flash-lite",
    "openrouter": "google/gemini-3.5-flash-lite",
    "vertex": "gemini-3.5-flash-lite",
}

#: The keys whose value maps a name to a schema. A name there is not a keyword.
_NAMED = {"properties", "$defs", "patternProperties"}


def _keywords(schema: Any) -> set[str]:
    """Each keyword in a JSON schema, at each depth, and no property name."""
    found: set[str] = set()
    if isinstance(schema, Mapping):
        for key, value in schema.items():
            found.add(key)
            named = value.values() if key in _NAMED else [value]
            for item in named:
                found |= _keywords(item)
    elif isinstance(schema, list):
        for item in schema:
            found |= _keywords(item)
    return found


def _gemini_answer(text: str) -> httpx.Response:
    """A Gemini answer whose one part is ``text``."""
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": text}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
            "modelVersion": "gemini-3.5-flash-lite",
        },
    )


def _vertex_exchange(
    monkeypatch: pytest.MonkeyPatch,
    schema: type[BaseModel],
    location: str,
    answer: str,
) -> tuple[list[httpx.Request], list[LlmResponse]]:
    """Each request that the base tier of ``vertex`` sends for ``schema``, and
    each response that the adapter yields.

    The transport gives ``answer`` as the text of each reply.

    The transport answers each request in the process, and the token is a
    fake one, so no request leaves the machine.
    """
    from litellm.llms.vertex_ai.vertex_llm_base import VertexBase

    async def fake_token(*_: Any, **__: Any) -> tuple[str, str]:
        return "not-a-real-token", "placeholder-1"

    monkeypatch.setattr(VertexBase, "_ensure_access_token_async", fake_token)
    env = declared_env("vertex", CredentialMode.IAM) | {VERTEX_LOCATION_VAR: location}
    adapter = build_tier_adapters(
        tiers_for("vertex"),
        load_sampling(CONFIG / "sampling.toml", env={}),
        load_resilience(CONFIG / "resilience.toml", env={}),
        env=env,
    )["base"]
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _gemini_answer(answer)

    inject_transport(adapter, "vertex", handle)
    request = LlmRequest(
        model=adapter.model,
        contents=[types.Content(role="user", parts=[types.Part(text="x")])],
        config=types.GenerateContentConfig(
            response_schema=schema, response_mime_type="application/json"
        ),
    )
    responses = asyncio.run(collected(adapter.generate_content_async(request, False)))
    return sent, responses


def _vertex_wire(
    monkeypatch: pytest.MonkeyPatch,
    schema: type[BaseModel],
    location: str,
    answer: str = "{}",
) -> httpx.Request:
    """The request that the base tier of ``vertex`` sends for ``schema``.

    ``answer`` must be valid for ``schema``, or the node asks again.
    """
    (only,), _ = _vertex_exchange(monkeypatch, schema, location, answer)
    return only


def _enum_array_bounds(schema: Any) -> list[int]:
    """Each ``maxItems`` on an array whose ``items`` holds an ``enum``."""
    return [
        node["maxItems"]
        for node in _nodes(schema)
        if "maxItems" in node and "enum" in node.get("items", {})
    ]


def _wire_schema(wire: httpx.Request) -> Any:
    return json.loads(wire.content)["generationConfig"]["response_json_schema"]


def test_the_vertex_extract_body_holds_no_dropped_keyword(monkeypatch):
    """The extract schema reaches Vertex Gemini without a dropped keyword.

    The body is the one the pinned litellm puts on the wire, so the check
    reads what Google receives. The five ``assets`` arrays lose ``maxItems``.
    """
    schema = EmittedSystemModel
    built = schema.model_json_schema()
    assert _keywords(built) & GEMINI_DROPPED == GEMINI_DROPPED
    assert len(_enum_array_bounds(built)) == 5

    sent = _wire_schema(_vertex_wire(monkeypatch, schema, "global"))

    assert _keywords(sent) & GEMINI_DROPPED == set()
    assert _enum_array_bounds(sent) == []
    assert "$defs" in sent


def test_a_gemini_keeps_max_items_on_an_array_without_an_enum(monkeypatch):
    """Each ``maxItems`` of a lane schema reaches Vertex Gemini unchanged.

    No array of the lane schema holds ``enum`` items, so the rule drops none.
    """
    schema = schemas_for("stride").lane_proposals("spoofing")
    built = [
        node["maxItems"]
        for node in _nodes(schema.model_json_schema())
        if "maxItems" in node and "enum" not in node.get("items", {})
    ]
    assert built, "the lane schema holds no maxItems"

    wire = _vertex_wire(monkeypatch, schema, "global", answer='{"claims": []}')

    sent = [
        node["maxItems"] for node in _nodes(_wire_schema(wire)) if "maxItems" in node
    ]
    assert sorted(sent) == sorted(built)


def test_a_property_named_like_a_dropped_keyword_stays():
    """A claim's ``title`` property is a name, not a keyword, so it stays."""

    built = schemas_for("stride").lane_proposals("spoofing").model_json_schema()
    named = [
        definition
        for definition in built["$defs"].values()
        if "title" in definition.get("properties", {})
    ]
    assert named, "no schema names a property title"

    sent = SCHEMA_RULES["keywords_dropped"](built)

    for name, definition in built["$defs"].items():
        kept = sent["$defs"][name]
        assert set(kept.get("properties", {})) == set(definition.get("properties", {}))
        assert kept.get("required") == definition.get("required")


@pytest.mark.parametrize(("vendor", "model"), sorted(GEMINI_ON.items()))
def test_every_row_that_serves_gemini_drops_the_keywords(vendor, model):
    assert vendor_for(vendor).schema_rule(model) == "keywords_dropped"


@pytest.mark.parametrize(("vendor", "model"), sorted(CLAUDE_ON.items()))
def test_no_claude_takes_the_gemini_rule(vendor, model):
    assert vendor_for(vendor).schema_rule(model) != "keywords_dropped"


def _patterns(schema: Any) -> set[str]:
    """Each ``pattern`` value in a JSON schema or in a pydantic core schema."""
    found: set[str] = set()
    if isinstance(schema, Mapping):
        for key, value in schema.items():
            if key == "pattern" and isinstance(value, str):
                found.add(value)
            else:
                found |= _patterns(value)
    elif isinstance(schema, list | tuple):
        for item in schema:
            found |= _patterns(item)
    return found


def _node_schemas() -> list[type[BaseModel]]:
    """Each output schema that an LLM node of the graph sends."""
    from katra.frameworks import PACKAGES

    schemas: list[type[BaseModel]] = [
        *EXTRACTION_SCHEMAS.values(),
        CatalogProposal,
        CapabilityReading,
        DiagramRows,
    ]
    for name, package in PACKAGES.items():
        framework = schemas_for(name)
        schemas += [framework.lane_proposals(lane) for lane in package.lanes]
        schemas.append(framework.rulings)
    return schemas


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_the_validator_holds_each_pattern_that_the_rule_drops(schema):
    """Each ``pattern`` in a node schema is also a pydantic constraint.

    The node validates its answer against the pydantic model (ADK's
    ``validate_schema``, and :func:`~katra.provider.schema_errors` before
    a re-ask), so a pattern that the wire schema leaves out still applies.
    """
    sent = _patterns(schema.model_json_schema())

    assert sent <= _patterns(schema.__pydantic_core_schema__)


def test_a_dropped_pattern_still_refuses_an_answer():
    """An element ID off its pattern fails the validation that the node runs."""
    bad = {"external_entities": [{"id": "not an id!", "name": "User"}]}

    with pytest.raises(ValidationError) as refused:
        validate_schema(EmittedSystemModel, json.dumps(bad))

    assert ("external_entities", 0, "id") in {
        error["loc"] for error in refused.value.errors()
    }


def _max_items(schema: Any) -> list[int]:
    """Each ``maxItems`` value in a JSON schema, or each list ``max_length``
    in a pydantic core schema."""
    found: list[int] = []
    if isinstance(schema, Mapping):
        for key, value in schema.items():
            is_bound = key == "maxItems" or (
                key == "max_length" and schema.get("type") == "list"
            )
            if is_bound and isinstance(value, int):
                found.append(value)
            else:
                found += _max_items(value)
    elif isinstance(schema, list | tuple):
        for item in schema:
            found += _max_items(item)
    return found


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_the_validator_holds_each_max_items_that_the_rule_drops(schema):
    """Each ``maxItems`` in a node schema is also a pydantic list bound."""
    sent = set(_max_items(schema.model_json_schema()))

    assert sent <= set(_max_items(schema.__pydantic_core_schema__))


def test_a_dropped_max_items_still_refuses_an_answer():
    """An ``assets`` list over its bound fails the validation that the node runs."""
    from katra.system_model import CORE_ASSET_TAGS

    tag = min(CORE_ASSET_TAGS)
    over = [tag] * (len(CORE_ASSET_TAGS) * 4 + 1)
    bad = {"external_entities": [{"id": "user", "name": "User", "assets": over}]}

    with pytest.raises(ValidationError) as refused:
        validate_schema(EmittedSystemModel, json.dumps(bad))

    assert ("external_entities", 0, "assets") in {
        error["loc"] for error in refused.value.errors()
    }


def _ref_name(node: Mapping[str, Any]) -> str:
    """The name in ``$defs`` that the ``$ref`` of ``node`` points to, or ``""``."""
    return node.get("$ref", "").rsplit("/")[-1]


def _hides_an_enum(items: Any, definitions: Mapping[str, Any]) -> bool:
    """Whether ``items`` holds an ``enum`` behind a ``$ref``, ``anyOf`` or ``oneOf``."""
    if not isinstance(items, Mapping):
        return False
    target = definitions.get(_ref_name(items), {})
    members = [*items.get("anyOf", []), *items.get("oneOf", [])]
    return "enum" in target or any(
        "enum" in member or _hides_an_enum(member, definitions) for member in members
    )


def test_a_hidden_enum_is_found():
    """Without this, the test below would pass on nothing."""
    definitions = {"Tag": {"enum": ["a"]}}

    assert _hides_an_enum({"$ref": "#/$defs/Tag"}, definitions)
    assert _hides_an_enum({"anyOf": [{"enum": ["a"]}, {"type": "null"}]}, {})
    assert _hides_an_enum({"oneOf": [{"$ref": "#/$defs/Tag"}]}, definitions)
    assert not _hides_an_enum({"enum": ["a"]}, definitions)


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_no_bounded_array_hides_its_enum_from_the_rule(schema):
    """The rule reads an ``enum`` on ``items`` itself. So no bounded array
    holds its ``enum`` behind a ``$ref``, an ``anyOf`` or a ``oneOf``."""
    built = schema.model_json_schema()
    definitions = built.get("$defs", {})

    hidden = [
        node["maxItems"]
        for node in _nodes(built)
        if "maxItems" in node and _hides_an_enum(node.get("items"), definitions)
    ]

    assert hidden == []


def _enums(schema: Any) -> list[list[Any]]:
    """Each ``enum`` list in a JSON schema, in the order of the schema."""
    return [node["enum"] for node in _nodes(schema) if "enum" in node]


def test_the_vertex_capability_body_holds_no_enum_over_the_limit(monkeypatch):
    """The capability key reaches Vertex Gemini as a plain string.

    Vertex AI refuses the 166 keys of the table in one ``enum`` with a 400
    error.
    """
    built = CapabilityReading.model_json_schema()
    assert max(map(len, _enums(built))) > MAX_GEMINI_ENUM_VALUES

    wire = _vertex_wire(
        monkeypatch, CapabilityReading, "global", answer='{"capabilities": []}'
    )

    sent = _wire_schema(wire)
    assert all(len(values) <= MAX_GEMINI_ENUM_VALUES for values in _enums(sent))
    capability = sent["$defs"]["CapabilityRow"]["properties"]["capability"]
    assert capability["type"] == "string"
    assert "enum" not in capability


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_a_gemini_keeps_each_enum_within_the_limit(schema):
    """The rule drops only an ``enum`` over the limit, and keeps each other one."""
    built = schema.model_json_schema()
    kept = [values for values in _enums(built) if len(values) <= MAX_GEMINI_ENUM_VALUES]

    sent = SCHEMA_RULES["keywords_dropped"](built)

    assert _enums(sent) == kept


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_no_large_enum_loses_its_type_or_hides_in_a_union(schema):
    """The rule reads the ``enum`` of one node. So an ``enum`` over the limit
    has a ``type`` beside it, which stays, and no ``anyOf`` or ``oneOf`` holds
    more values than the limit across its members: Vertex AI counts the values
    of a field together."""
    for node in _nodes(schema.model_json_schema()):
        if len(node.get("enum", ())) > MAX_GEMINI_ENUM_VALUES:
            assert "type" in node
        members = [*node.get("anyOf", []), *node.get("oneOf", [])]
        total = sum(len(member.get("enum", ())) for member in members)
        assert total <= MAX_GEMINI_ENUM_VALUES


def _reached_enums(
    schema: Any, definitions: Mapping[str, Any], seen: frozenset[str] = frozenset()
) -> list[list[Any]]:
    """Each ``enum`` list in ``schema`` at each depth, behind a ``$ref`` too.

    A definition already on the path is not read again, so a ref cycle ends.
    """
    found: list[list[Any]] = []
    for node in _nodes(schema):
        if "enum" in node:
            found.append(node["enum"])
        name = _ref_name(node)
        if name in definitions and name not in seen:
            found += _reached_enums(definitions[name], definitions, seen | {name})
    return found


def _member_enums(
    node: Mapping[str, Any], definitions: Mapping[str, Any]
) -> dict[str, list[Any]]:
    """The values of each ``enum`` inside the object members of the ``anyOf``
    or ``oneOf`` of ``node``, at each depth and behind each ``$ref``, by the
    property that holds it."""
    found: dict[str, list[Any]] = {}
    for member in [*node.get("anyOf", []), *node.get("oneOf", [])]:
        member = definitions.get(_ref_name(member), member)
        for name, field in member.get("properties", {}).items():
            for values in _reached_enums(field, definitions):
                found.setdefault(name, []).extend(values)
    return found


def test_an_enum_in_an_object_member_of_a_union_is_found():
    """Without this, the test below would pass on nothing."""
    sent = _schema_request(ThreatRulings).output_schema or {}
    definitions = sent["$defs"]

    found = _member_enums(definitions["UnknownRef"], definitions)

    assert {"attribute", "question", "facets"} <= found.keys()


def test_an_enum_behind_a_ref_in_a_union_member_is_counted():
    """An enum class goes as a ``$ref`` to ``$defs``, and a ref cycle ends."""
    definitions = {
        "Tag": {"enum": ["a", "b"], "type": "string"},
        "Node": {
            "type": "object",
            "properties": {"tag": {"$ref": "#/$defs/Tag"}},
        },
        "Loop": {
            "type": "object",
            "properties": {"next": {"$ref": "#/$defs/Loop"}},
        },
    }
    union = {
        "anyOf": [
            {"type": "object", "properties": {"tag": {"$ref": "#/$defs/Tag"}}},
            {"$ref": "#/$defs/Node"},
            {"$ref": "#/$defs/Loop"},
        ]
    }

    found = _member_enums(union, definitions)

    assert found == {"tag": ["a", "b", "a", "b"]}


@pytest.mark.parametrize("schema", _node_schemas(), ids=lambda schema: schema.__name__)
def test_no_object_member_of_a_union_holds_an_enum_over_the_limit(schema):
    """The rule reads the ``enum`` of one node, so an object member of an
    ``anyOf`` or a ``oneOf`` holds no ``enum`` over the limit. The values of
    one property count together across the members, as Vertex AI counts the
    values of a field together."""
    sent = _schema_request(schema).output_schema or {}
    definitions = sent.get("$defs", {})

    for node in _nodes(sent):
        for name, values in _member_enums(node, definitions).items():
            assert len(values) <= MAX_GEMINI_ENUM_VALUES, name


def test_only_the_capability_key_has_an_enum_over_the_limit():
    """The capability key checks its value in a validator. A new ``enum`` over
    the limit fails here, so its field gets such a check before Gemini loses
    the ``enum``."""
    over = {
        tuple(values)
        for schema in _node_schemas()
        for values in _enums(schema.model_json_schema())
        if len(values) > MAX_GEMINI_ENUM_VALUES
    }

    capability = CapabilityRow.model_json_schema()["properties"]["capability"]
    assert over == {tuple(capability["enum"])}


def test_a_gemini_asks_again_for_a_key_outside_the_table(monkeypatch):
    """A wrong key gets one re-ask. A wrong key in the last answer still passes
    the validation that ADK runs, so the node does not fail."""
    answer = json.dumps(
        {
            "capabilities": [
                {"capability": "teleport", "source_label": "a", "quote": "b"}
            ]
        }
    )

    sent, responses = _vertex_exchange(monkeypatch, CapabilityReading, "global", answer)

    assert len(sent) == 2
    assert "capabilities.0.capability" in sent[1].content.decode()
    text = "".join(part.text or "" for part in responses[-1].content.parts)
    validate_schema(CapabilityReading, text)


#: The root lists of each extraction schema. A model that may leave them out
#: answers with an almost empty system model.
ROOT_LISTS = {
    "external_entities",
    "processes",
    "data_stores",
    "data_flows",
    "trust_boundaries",
    "assumptions",
}


def _schema_request(schema: type[BaseModel]) -> GenerationRequest:
    """The projection of one request that binds ``schema``."""
    request = LlmRequest(
        model="m",
        contents=[types.Content(role="user", parts=[types.Part(text="x")])],
        config=types.GenerateContentConfig(response_schema=schema),
    )
    return GenerationRequest.project("m", request)


@pytest.mark.parametrize(
    "schema", EXTRACTION_SCHEMAS.values(), ids=lambda schema: schema.__name__
)
def test_the_vertex_extract_body_requires_each_root_list(monkeypatch, schema):
    """Vertex Gemini receives the schema with no change to ``required``, so
    the root lists must be required in the schema that the service sends."""
    assert set(schema.model_json_schema()["properties"]) == ROOT_LISTS

    sent = _wire_schema(_vertex_wire(monkeypatch, schema, "global"))

    assert set(sent["required"]) == ROOT_LISTS


@pytest.mark.parametrize(
    "schema", EXTRACTION_SCHEMAS.values(), ids=lambda schema: schema.__name__
)
def test_the_tool_rung_requires_each_root_list(schema):
    """The tool rung sends the schema as the tool's parameters, on each vendor."""
    tooled = schema_as_tool(_schema_request(schema).into_llm_request())

    assert tooled.config is not None
    (tool,) = tooled.config.tools or ()
    (declaration,) = tool.function_declarations or ()
    assert set((declaration.parameters_json_schema or {})["required"]) == ROOT_LISTS


@pytest.mark.parametrize(
    "schema",
    _model_facing_schemas().values(),
    ids=lambda schema: schema.__name__,
)
def test_each_node_schema_sends_each_root_key_as_required(schema):
    """No model may leave a top-level key out of its answer. A new top-level
    key with a default reaches the model as required too; the model still
    decides what the key holds, an empty list included."""
    sent = _schema_request(schema).output_schema

    assert sent is not None
    assert sent["required"] == list(sent["properties"])


#: The rulings schema of each framework whose claims hold no question line, so
#: its references go as the closed shapes of ``REFERENCE_SHAPES``.
SHAPED_RULINGS = [
    schemas.rulings
    for schemas in SCHEMAS.values()
    if not schemas.ruled_record.QUESTION_LINES
]


def _shapes(schema: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The members of the reference ``anyOf`` in a sent rulings schema."""
    return schema["$defs"]["UnknownRef"]["anyOf"]


def _required_values(shape: Mapping[str, Any]) -> dict[str, Any]:
    """Each required string field of one shape, against what refuses ``""``
    there: ``minLength``, or an ``enum`` without ``""``."""
    properties = shape["properties"]
    return {
        name: properties[name].get("minLength", properties[name].get("enum"))
        for name in shape["required"]
        if properties[name]["type"] == "string"
    }


@pytest.mark.parametrize("rule", sorted(SCHEMA_RULES))
@pytest.mark.parametrize("schema", SHAPED_RULINGS, ids=lambda schema: schema.__name__)
def test_each_rule_keeps_the_reference_shapes(rule, schema):
    """Each rule keeps the closed shapes and their required fields. An enum
    keeps its refusal of ``""`` on each rule. Only ``bounds_described`` moves
    ``minLength`` into the description, as Claude refuses it."""
    sent = SCHEMA_RULES[rule](_schema_request(schema).output_schema or {})

    shapes = _shapes(sent)
    assert [set(shape["properties"]) for shape in shapes] == [
        set(fields) for fields in REFERENCE_SHAPES.values()
    ]
    for shape in shapes:
        assert shape["additionalProperties"] is False
        for name, refusal in _required_values(shape).items():
            if isinstance(refusal, list):
                assert refusal and "" not in refusal, name
            elif rule == "bounds_described":
                assert refusal is None
                assert "minimum length: 1" in shape["properties"][name]["description"]
            else:
                assert refusal == 1, name


@pytest.mark.parametrize("schema", SHAPED_RULINGS, ids=lambda schema: schema.__name__)
def test_the_strict_openai_transform_keeps_the_reference_shapes(schema):
    """ADK's strict transform requires each property of each shape and keeps
    each shape closed, so ``facets`` becomes required there and nothing else
    changes."""
    from google.adk.models.lite_llm import _to_litellm_response_format

    sent = _schema_request(schema).output_schema or {}
    strict = _to_litellm_response_format(dict(sent), "openai/gpt-5.6-terra")

    assert strict is not None
    shapes = _shapes(strict["json_schema"]["schema"])
    assert [shape["required"] for shape in shapes] == [
        sorted(fields) for fields in REFERENCE_SHAPES.values()
    ]
    assert all(shape["additionalProperties"] is False for shape in shapes)


def test_the_vertex_rulings_body_holds_the_reference_shapes(monkeypatch):
    """The shapes reach Vertex Gemini as the ``anyOf`` of the sent schema."""
    wire = _vertex_wire(monkeypatch, ThreatRulings, "global", answer='{"claims": []}')

    shapes = _shapes(_wire_schema(wire))

    assert [shape["required"] for shape in shapes] == [
        [name for name in fields if name != "facets"]
        for fields in REFERENCE_SHAPES.values()
    ]


#: The three row kinds of a diagram batch's answer (ADR 0173).
DIAGRAM_ROW_KINDS = ("NodeRow", "GroupRow", "EdgeRow")


@pytest.mark.parametrize("rule", sorted(SCHEMA_RULES))
def test_each_rule_keeps_the_diagram_rows_schema(rule):
    """Each rule of the vendor table sends the three row lists and keeps each
    row closed, with its enums."""
    sent = SCHEMA_RULES[rule](_schema_request(DiagramRows).output_schema or {})

    assert set(sent["properties"]) == {"nodes", "groups", "edges"}
    for kind in DIAGRAM_ROW_KINDS:
        row = sent["$defs"][kind]
        assert row["additionalProperties"] is False
    assert sent["$defs"]["NodeRow"]["properties"]["type"]["enum"] == [
        "external_entity",
        "process",
        "data_store",
    ]


def test_the_strict_openai_transform_requires_each_diagram_row_field():
    """ADK's strict transform requires each property of each row, so a field
    with a default, such as an edge's ``name``, reaches the model as required.
    The prompt says to write an empty string there."""
    from google.adk.models.lite_llm import _to_litellm_response_format

    sent = _schema_request(DiagramRows).output_schema or {}
    strict = _to_litellm_response_format(dict(sent), "openai/gpt-5.6-terra")

    assert strict is not None
    defs = strict["json_schema"]["schema"]["$defs"]
    for kind in DIAGRAM_ROW_KINDS:
        assert sorted(defs[kind]["required"]) == sorted(defs[kind]["properties"])
        assert defs[kind]["additionalProperties"] is False


def test_the_vertex_diagram_rows_body_holds_no_dropped_keyword(monkeypatch):
    """The rows schema reaches Vertex Gemini with no keyword that its subset
    drops, and an answer of the schema reads back."""
    wire = _vertex_wire(
        monkeypatch,
        DiagramRows,
        "global",
        answer='{"nodes": [], "groups": [], "edges": []}',
    )

    sent = _wire_schema(wire)
    assert _keywords(sent) & GEMINI_DROPPED == set()
    assert set(sent["properties"]) == {"nodes", "groups", "edges"}
