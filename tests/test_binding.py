"""What the graph binds onto its LLM nodes.

The adapter half of this module is exercised through
``tests/test_deployment.py``, which builds real ``LiteLlm`` adapters and asserts
the per-tier sharing and the build-time gates. What is here is the binding
*value* — the four things an LLM node runs on, two of which are views of one
``SamplingConfig``.
"""

from __future__ import annotations

import dataclasses

import pytest

from evals.harness.paths import REPO_ROOT
from katra.binding import NodeBinding, build_tier_adapters, fit_output_caps
from katra.graph import tier_node_by_graph_node
from katra.model_gate import ModelGateError, SamplingRefused
from katra.model_tiers import ModelConfigError, load_model_tiers
from katra.resilience import load_resilience
from katra.sampling import load_sampling
from tests.factories import DEFAULT_FRAMEWORKS, repo_tiers, secret_env

#: This install's whole selection. The node -> tier map is built per selection,
#: so a test walking "every node" has to say which graph's nodes it means.
CARRIED_FRAMEWORKS = DEFAULT_FRAMEWORKS

DIVERGENT = """\
version = 6
[tiers.base]
temperature = 0.0
seed = 11
max_output_tokens = 16384
[tiers.strong]
temperature = 1.0
seed = 22
"""


@pytest.fixture
def tiers():
    return repo_tiers()


@pytest.fixture
def sampling():
    return load_sampling(REPO_ROOT / "config" / "sampling.toml", env={})


def _resolver(node: str) -> str:
    return f"model-for-{node}"


def test_both_sampling_views_come_from_one_config(tiers, tmp_path):
    """The invariant this type exists for.

    ``resolve_sampling`` is what each node actually runs on; ``tier_sampling``
    is the clear block the report publishes. Sourced separately they could
    describe different generations, and every fingerprint in that report would
    be unverifiable against the block shipped beside it.
    """
    path = tmp_path / "sampling.toml"
    path.write_text(DIVERGENT, encoding="utf-8")
    divergent = load_sampling(path, env={})

    binding = NodeBinding.from_configs(tiers, divergent, _resolver)

    for graph_node, tier_node in tier_node_by_graph_node(CARRIED_FRAMEWORKS).items():
        resolved = binding.resolve_sampling(tier_node)
        tier = tiers.binding_of(tier_node)
        assert resolved == binding.tier_sampling[tier], graph_node


def test_the_tier_map_is_not_re_derived(tiers, sampling):
    """The node -> tier walk comes from the tier config, as everywhere else."""
    binding = NodeBinding.from_configs(tiers, sampling, _resolver)
    fitted = fit_output_caps(sampling, tiers)

    assert binding.resolve_sampling("extract") == fitted.for_binding("base")
    assert binding.resolve_sampling("critic/stride") == fitted.for_binding("strong")
    # recritic shares the critic's tier, so it shares the params by construction.
    assert binding.resolve_sampling("recritic/stride") == binding.resolve_sampling(
        "critic/stride"
    )


def test_an_unknown_node_fails_closed(tiers, sampling):
    binding = NodeBinding.from_configs(tiers, sampling, _resolver)

    with pytest.raises(ModelConfigError, match="unknown LLM node"):
        binding.resolve_sampling("analyze/nonexistent")


def test_resolve_model_stays_the_callers(tiers, sampling):
    """An offline test binds scripted models through it, so it is not derived."""
    binding = NodeBinding.from_configs(tiers, sampling, _resolver)

    assert binding.resolve_model("critic") == "model-for-critic"


def test_the_binding_carries_no_resilience_config(tiers, sampling):
    """The graph reads no operational bound, so the binding carries none.

    The adapter puts the per-request timeout on each call, so no reader in
    ``src/`` needs a resilience field here. A field that nothing reads goes
    stale and no check notices.
    """
    assert "resilience" not in {f.name for f in dataclasses.fields(NodeBinding)}


def test_the_binding_is_frozen(tiers, sampling):
    """One value handed to the graph, not a mutable bag it could edit."""
    binding = NodeBinding.from_configs(tiers, sampling, _resolver)

    with pytest.raises(dataclasses.FrozenInstanceError):
        binding.tier_sampling = {}


class TestReasoningTemperatureFloor:
    """The build-time gate for OpenAI families that pin ``temperature``.

    The residual it covers: the shipped sampling pins ``temperature = 0.0``,
    LiteLLM's cost map does not know a model released after the pinned copy,
    ``check_supported`` falls through to the provider's base config, and the
    build passes a configuration the provider rejects on the first request.
    """

    def _binding(self, model: str, sampling_toml: str, tmp_path):
        config = tmp_path / "sampling.toml"
        config.write_text(sampling_toml)
        tiers = load_model_tiers(
            REPO_ROOT / "config" / "model_tiers.toml",
            env={
                "KATRA_MODEL_BASE_VENDOR": "openai",
                "KATRA_MODEL_BASE_MODEL": model,
                "KATRA_MODEL_STRONG_VENDOR": "openai",
                "KATRA_MODEL_STRONG_MODEL": model,
            },
        )
        # ``build_tier_adapters`` rather than ``NodeBinding.from_configs``: the
        # gates fire where the adapters are actually built, and ``from_configs``
        # deliberately short-circuits that by taking a resolver instead.
        return build_tier_adapters(
            tiers,
            load_sampling(config, env={}),
            load_resilience(REPO_ROOT / "config" / "resilience.toml"),
            env=secret_env("KATRA_OPENAI_API_KEY_FILE", "sk-test-not-a-real-key"),
        )

    def test_greedy_decoding_on_a_reasoning_model_fails_the_build(self, tmp_path):
        with pytest.raises(ModelGateError, match="only at its default"):
            self._binding("gpt-5.6-terra", DIVERGENT.replace("1.0", "0.0"), tmp_path)

    def test_the_message_names_the_knob_and_the_cost(self, tmp_path):
        """Two things ops needs: which line to change, and that changing it
        gives up reproducibility."""
        with pytest.raises(ModelGateError) as excinfo:
            self._binding("gpt-5.6-terra", DIVERGENT.replace("1.0", "0.0"), tmp_path)

        message = str(excinfo.value)
        assert "config/sampling.toml" in message
        assert "greedily" in message

    def test_the_default_value_is_permitted(self, tmp_path):
        """Where this differs from the Claude rule: the parameter still exists
        on these models, so stating it at 1 asks for what it will get."""
        assert self._binding("gpt-5.6-terra", DIVERGENT.replace("0.0", "1.0"), tmp_path)

    def test_a_non_reasoning_openai_model_is_untouched(self, tmp_path):
        assert self._binding("gpt-4o", DIVERGENT.replace("1.0", "0.0"), tmp_path)


class TestAThinkingLevelOnAModelThatTakesNone:
    """A level on such a model fails the build with a message of this service's
    own, which names the variable and not the model, and gives no library advice."""

    def _binding(self, model: str):
        tiers = load_model_tiers(
            REPO_ROOT / "config" / "model_tiers.toml",
            env={
                "KATRA_MODEL_BASE_VENDOR": "openai",
                "KATRA_MODEL_BASE_MODEL": model,
                "KATRA_MODEL_STRONG_VENDOR": "openai",
                "KATRA_MODEL_STRONG_MODEL": model,
            },
        )
        return build_tier_adapters(
            tiers,
            load_sampling(
                REPO_ROOT / "config" / "sampling.toml",
                env={"KATRA_SAMPLING_STRONG_THINKING": "high"},
            ),
            load_resilience(REPO_ROOT / "config" / "resilience.toml"),
            env=secret_env("KATRA_OPENAI_API_KEY_FILE", "sk-test-not-a-real-key"),
        )

    def test_the_build_refuses_it_and_names_the_tier_and_the_variable(self):
        with pytest.raises(SamplingRefused) as refused:
            self._binding("gpt-4o")

        message = str(refused.value)
        assert (refused.value.binding, refused.value.param) == ("strong", "thinking")
        assert "KATRA_SAMPLING_STRONG_THINKING" in message
        assert "gpt-4o" not in message
        assert "drop_params" not in message

    def test_a_model_that_takes_one_builds(self):
        assert self._binding("gpt-5.6-terra")


def test_the_refusal_layer_sits_only_under_a_row_whose_body_states_a_category():
    """A tier gets the refusal layer where its vendor row states the
    ``stop-details`` shape, and no other tier gets it."""
    from katra.vendors import VENDORS
    from tests.factories import translator_of

    tiers = load_model_tiers(
        REPO_ROOT / "config" / "model_tiers.toml",
        env={
            "KATRA_MODEL_BASE_VENDOR": "anthropic",
            "KATRA_MODEL_BASE_MODEL": "claude-opus-5",
            "KATRA_MODEL_STRONG_VENDOR": "openai",
            "KATRA_MODEL_STRONG_MODEL": "gpt-5.6-terra",
        },
    )
    adapters = build_tier_adapters(
        tiers,
        load_sampling(REPO_ROOT / "config" / "sampling.toml", env={}),
        load_resilience(REPO_ROOT / "config" / "resilience.toml"),
        env=secret_env("KATRA_OPENAI_API_KEY_FILE", "sk-test-not-a-real-key")
        | secret_env("KATRA_ANTHROPIC_API_KEY_FILE", "sk-test-not-a-real-key"),
    )

    layered = {
        tier: any(
            cls.__name__ == "RefusalCapturingClient"
            for cls in type(translator_of(adapter).llm_client).__mro__
        )
        for tier, adapter in adapters.items()
    }
    expected = {
        tier: VENDORS[tiers.tiers[tier].vendor].refusal_shape == "stop-details"
        for tier in adapters
    }
    assert layered == expected
    assert set(layered.values()) == {True, False}


#: The model and the kwargs of one call of each vendor row with a fixed host.
_HOST_CALLS = {
    "anthropic": ("claude-x", {"api_key": "k"}),
    "openai": ("gpt-x", {"api_key": "k"}),
    "gemini": ("gemini-x", {"api_key": "k"}),
    "openrouter": ("author/model", {"api_key": "k"}),
    "bedrock": (
        "anthropic.claude-x",
        {
            "aws_region_name": "us-east-2",
            "aws_access_key_id": "A",
            "aws_secret_access_key": "B",
        },
    ),
}


def test_each_vendor_row_but_vertex_has_a_host_call():
    """Vertex AI reads its host from litellm's own rule, and each other row
    has a call above."""
    from katra.vendors import VENDORS

    assert set(_HOST_CALLS) == set(VENDORS) - {"vertex"}


@pytest.mark.parametrize("vendor", sorted(_HOST_CALLS))
def test_each_fixed_endpoint_host_is_the_host_that_litellm_calls(monkeypatch, vendor):
    """Each fixed host of ``_ENDPOINT_HOSTS`` is the host that the pinned
    litellm sends the call of the row to. The transport stops each request
    before it leaves the process."""
    import httpx
    import litellm
    import openai

    from katra.binding import _ENDPOINT_HOSTS
    from katra.vendors import VENDORS

    sent: list[str] = []

    class Stopped(Exception):
        pass

    def stop(self, request, *args, **kwargs):
        sent.append(request.url.host)
        raise Stopped

    async def stop_async(self, request, *args, **kwargs):
        stop(self, request)

    monkeypatch.setattr(httpx.Client, "send", stop)
    monkeypatch.setattr(httpx.AsyncClient, "send", stop_async)
    for variable in ("ANTHROPIC_API_BASE", "OPENAI_API_BASE", "OPENROUTER_API_BASE"):
        monkeypatch.delenv(variable, raising=False)
    model, kwargs = _HOST_CALLS[vendor]

    # litellm wraps the stop in one of its error classes.
    with pytest.raises(openai.APIError):
        litellm.completion(
            model=VENDORS[vendor].route(model),
            messages=[{"role": "user", "content": "x"}],
            num_retries=0,
            **kwargs,
        )

    assert set(sent) == {_ENDPOINT_HOSTS[vendor](kwargs)}
