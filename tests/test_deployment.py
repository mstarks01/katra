"""Resolving one installation's configuration, once.

One module resolves the configuration every caller shares, so these assert what
that single resolved object guarantees: that each file is read once, that the
gate the report route enforces is the gate the runner certified with, and that
a redirected path is honoured everywhere rather than only on the service side.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient

from evals.harness.paths import REPO_ROOT
from katra import graph
from katra.api import create_app
from katra.binding import LowCeiling, low_ceilings
from katra.budgets import widest_llm_calls
from katra.certification import MANIFEST_VERSION
from katra.compact import (
    COMPACT_FORMAT,
    FULL_FORMAT,
    CompactSystemModel,
)
from katra.deployment import (
    ASSERTIONS_VAR,
    BLESSED_FINGERPRINTS_VAR,
    CAPABILITY_READER_VAR,
    COMPACT_EXTRACTION_VAR,
    MODEL_TIERS_VAR,
    PASS_FLAGS,
    PASS_MOVES_IDENTITY,
    RESILIENCE_VAR,
    SAMPLING_VAR,
    ConfigPaths,
    Deployment,
)
from katra.errors import ConfigError
from katra.framework_config import CARRIED_VAR, FrameworkConfigError
from katra.frameworks import PACKAGES, reads_capabilities
from katra.graph import FrameworkNodes
from katra.image_reading import ImageModel, reading_tokens
from katra.image_requests import reserved_tokens
from katra.images import LARGEST_SENT
from katra.ladder import OUTPUT_TOOL_NAME
from katra.model_gate import (
    ModelGateError,
    emulates_structured_output,
    output_ceiling,
)
from katra.model_tiers import SUPPORTED_VERSION as TIERS_SUPPORTED_VERSION
from katra.model_tiers import ModelConfigError, TierName
from katra.sampling import output_target
from katra.sections import assert_calls, extract_calls
from katra.system_model import EmittedSystemModel
from katra.vendors import VENDORS, ProviderAuthError, VendorName, vendor_for
from tests.factories import (
    DEFAULT_FRAMEWORKS,
    TOKENS,
    declared_env,
    memory_store,
    rungs_of,
    secret_env,
    translator_of,
)
from tests.source_tree import held_files
from webapp import cell
from webapp.settings_page import low_ceiling_warning

# This install's one package's critic nodes. Named per framework, because two
# packages each bring their own critic and its bounded re-ask.
_STRIDE = FrameworkNodes("stride")
CRITIC_NODE = _STRIDE.node(graph.CRITIC_ROLE)
#: This graph's node -> tier map, built for the selection above. Not a module
#: constant: which nodes exist depends on the frameworks the graph is built
#: for.
TIER_NODES = graph.tier_node_by_graph_node(DEFAULT_FRAMEWORKS)
RECRITIC_NODE = _STRIDE.node(graph.RECRITIC_ROLE)

# The shipped config selects nothing, so every resolution here has to choose a
# vendor first. Vertex on both tiers, because this module's subject is
# credential resolution and Vertex's platform-identity mode is the case where
# no credential material is passed at all — the one where getting the set wrong
# is worth catching.
VERTEX_TIERS = {
    "KATRA_MODEL_BASE_VENDOR": "vertex",
    "KATRA_MODEL_BASE_MODEL": "gemini-2.5-flash",
    "KATRA_MODEL_STRONG_VENDOR": "vertex",
    "KATRA_MODEL_STRONG_MODEL": "gemini-2.5-pro",
}

# Building adapters for that selection needs these two present. They address the
# deployment; neither is a credential, and no credentials file is named —
# Vertex resolves its identity from the platform.
VERTEX_ENV = VERTEX_TIERS | {
    "KATRA_VERTEX_PROJECT": "test-project",
    "KATRA_VERTEX_LOCATION": "us-central1",
}


# --- Resolution -------------------------------------------------------------


def test_from_env_resolves_the_repo_configs_without_credentials():
    """Reading config is cheap and credential-free; that is why it is eager."""
    deployment = Deployment.from_env(env=VERTEX_TIERS)

    assert deployment.tiers.version == TIERS_SUPPORTED_VERSION
    assert set(deployment.sampling.tiers) == {"base", "strong"}
    assert deployment.resilience.attempts >= 1
    assert deployment.manifest.version == MANIFEST_VERSION
    assert deployment.paths.model_tiers == REPO_ROOT / "config/model_tiers.toml"


def test_each_config_file_is_read_exactly_once(monkeypatch):
    """Each config file, model_tiers.toml among them, is read once."""
    from katra import deployment as module

    reads: list[str] = []
    for name in ("load_model_tiers", "load_sampling", "load_resilience"):
        original = getattr(module, name)

        def counted(path, *args, _name=name, _original=original, **kwargs):
            reads.append(_name)
            return _original(path, *args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    Deployment.from_env(env=VERTEX_TIERS)

    assert sorted(reads) == ["load_model_tiers", "load_resilience", "load_sampling"]


def test_a_path_variable_picks_the_file_and_never_layers_a_second(tmp_path):
    """#10: exactly one file is read; the variable only chooses which."""
    custom = tmp_path / "sampling.toml"
    custom.write_text(
        "version = 6\n[tiers.base]\ntemperature = 0.25\n[tiers.strong]\n",
        encoding="utf-8",
    )

    deployment = Deployment.from_env(env=VERTEX_TIERS | {SAMPLING_VAR: str(custom)})

    assert deployment.sampling.for_tier("base").temperature == 0.25
    # Not merged with the repo file: the strong tier is what the chosen file says.
    assert deployment.sampling.for_tier("strong").temperature is None
    assert deployment.paths.sampling == custom


def test_a_sampling_block_for_a_node_with_no_model_override_stops_the_load(
    tmp_path,
):
    """An override's sampling block sets values for that override only, so a
    block whose node runs on its tier is refused (ADR 0136)."""
    custom = tmp_path / "sampling.toml"
    custom.write_text(
        "version = 6\n[tiers.base]\n[tiers.strong]\n"
        '[nodes."critic/stride"]\nmax_output_tokens = 100\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="no model override"):
        Deployment.from_env(env=VERTEX_TIERS | {SAMPLING_VAR: str(custom)})


@pytest.mark.parametrize(
    "key", ["critic/asvs", "analyze/asvs", "analyze/asvs/encoding-and-sanitization"]
)
def test_an_override_on_a_framework_the_install_does_not_carry_stops_the_load(
    tmp_path, key
):
    """No adapter and no credential for a node that never runs: the load stops
    and names the framework (ADR 0136)."""
    tiers = tmp_path / "model_tiers.toml"
    tiers.write_text(
        (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
        + f'\n[nodes."{key}"]\nvendor = "vertex"\nmodel = "gemini-2.5-flash"\n',
        encoding="utf-8",
    )
    env = VERTEX_TIERS | {MODEL_TIERS_VAR: str(tiers), CARRIED_VAR: "stride"}

    with pytest.raises(ConfigError, match="does not") as refused:
        Deployment.from_env(env=env)
    assert key in str(refused.value)
    assert "stride" in str(refused.value)


def test_an_override_with_its_own_sampling_block_runs_on_it(tmp_path):
    tiers = tmp_path / "model_tiers.toml"
    tiers.write_text(
        (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
        + '\n[nodes."critic/stride"]\nvendor = "vertex"\nmodel = "gemini-2.5-flash"\n',
        encoding="utf-8",
    )
    custom = tmp_path / "sampling.toml"
    custom.write_text(
        "version = 6\n[tiers.base]\n[tiers.strong]\n"
        '[nodes."critic/stride"]\nmax_output_tokens = 100\n',
        encoding="utf-8",
    )

    deployment = Deployment.from_env(
        env=VERTEX_TIERS | {SAMPLING_VAR: str(custom), MODEL_TIERS_VAR: str(tiers)}
    )

    assert deployment.binding_of(CRITIC_NODE) == "critic/stride"
    assert deployment.binding_of(RECRITIC_NODE) == "critic/stride"
    assert deployment.sampling.for_binding("critic/stride").max_output_tokens == 100


def test_default_dir_prefers_the_bundled_copy_when_present(tmp_path, monkeypatch):
    """A wheel install bundles the text roots under katra/_bundled/."""
    from katra import install_paths as module

    bundled_domains = tmp_path / "domains"
    bundled_domains.mkdir()
    monkeypatch.setattr(module, "_BUNDLED_DIR", tmp_path)

    assert module._default_dir("domains") == bundled_domains


def test_default_dir_falls_back_to_the_repo_copy_when_unbundled(tmp_path, monkeypatch):
    """The package in ``src/`` has no _bundled/, and each other test relies on it."""
    from katra import install_paths as module

    monkeypatch.setattr(module, "_BUNDLED_DIR", tmp_path / "does-not-exist")

    assert module._default_dir("domains") == module._REPO_ROOT / "domains"


def test_every_bundled_root_the_wheel_force_includes_exists():
    """``force-include`` copies each named directory or file into
    ``_bundled/``, and hatchling raises ``FileNotFoundError`` on one that is not
    there. That fault stops a build, and a test run on an installed environment
    builds nothing, so this test reads the names from ``pyproject.toml``."""
    manifest = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    included = manifest["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]

    missing = [root for root in included if not (REPO_ROOT / root).exists()]

    assert not missing, (
        f"pyproject.toml force-includes roots that do not exist: {missing}"
    )


def test_every_bundled_root_is_one_the_service_reads():
    """The other direction: a root bundled into every wheel and read by nothing
    is dead weight in the distribution, and the pair of these two tests is what
    keeps ``force-include`` and ``_default_dir`` describing one layout."""
    from katra import install_paths as module

    manifest = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    included = {
        target.removeprefix("katra/_bundled/").partition("/")[0]
        for target in manifest["tool"]["hatch"]["build"]["targets"]["wheel"][
            "force-include"
        ].values()
    }
    read = {
        module.DEFAULT_PROMPTS_DIR.name,
        module.DEFAULT_DOMAINS_DIR.name,
        module.DEFAULT_FRAMEWORKS_DIR.name,
        module.DEFAULT_DIAGRAM_READER_DIR.name,
        module.DEFAULT_SAMPLING_PATH.parent.name,
    }

    assert included == read


def test_the_wheel_names_each_file_of_the_diagram_reader():
    """hatchling copies a named directory whole, with the files that git
    ignores, so a directory row puts ``node_modules`` in each build of a
    checkout. The wheel names each file that the install and the build of the
    reader read. A dotfile serves git and CI alone."""
    manifest = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    included = manifest["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    held = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in held_files("diagram_reader")
        if not path.name.startswith(".")
    }

    rows = {
        source: target
        for source, target in included.items()
        if source.startswith("diagram_reader")
    }

    assert rows == {source: f"katra/_bundled/{source}" for source in held}


def test_default_config_path_prefers_the_bundled_copy_when_present(
    tmp_path, monkeypatch
):
    from katra import install_paths as module

    bundled_config = tmp_path / "config"
    bundled_config.mkdir()
    bundled_file = bundled_config / "sampling.toml"
    bundled_file.write_text("version = 5\n", encoding="utf-8")
    monkeypatch.setattr(module, "_BUNDLED_DIR", tmp_path)

    assert module._default_config_path("sampling.toml") == bundled_file


def test_default_config_path_falls_back_to_the_repo_copy_when_unbundled(
    tmp_path, monkeypatch
):
    from katra import install_paths as module

    monkeypatch.setattr(module, "_BUNDLED_DIR", tmp_path / "does-not-exist")

    assert (
        module._default_config_path("sampling.toml")
        == module._REPO_ROOT / "config" / "sampling.toml"
    )


@pytest.mark.parametrize(
    "var", [MODEL_TIERS_VAR, SAMPLING_VAR, RESILIENCE_VAR, BLESSED_FINGERPRINTS_VAR]
)
def test_a_set_but_empty_path_variable_fails_closed(var):
    """A deploy mistake, not a fallback: reading the repo file would be silent."""
    with pytest.raises(ConfigError, match=f"{var} is set but empty"):
        Deployment.from_env(env={var: "   "})


def test_a_setting_with_the_retired_prefix_stops_the_startup():
    """A deployment that sets the offline switch under a name that no code
    reads must not start as if the switch were off."""
    env = VERTEX_TIERS | {"ANALYSIS_OFFLINE": "hunter2", "ANALYSIS_A": "1"}
    with pytest.raises(ConfigError) as refused:
        Deployment.from_env(env=env)
    message = str(refused.value)
    assert "ANALYSIS_A, ANALYSIS_OFFLINE" in message
    assert "KATRA_" in message
    assert "hunter2" not in message


def test_from_env_fails_closed_on_a_missing_tier_config(tmp_path):
    with pytest.raises(ModelConfigError, match="cannot be read"):
        Deployment.from_env(env={MODEL_TIERS_VAR: str(tmp_path / "gone.toml")})


def test_from_env_fails_closed_on_a_missing_resilience_config(tmp_path):
    with pytest.raises(Exception, match="cannot be read"):
        Deployment.from_env(
            env=VERTEX_TIERS | {RESILIENCE_VAR: str(tmp_path / "gone.toml")}
        )


def test_the_environment_stays_out_of_repr_and_equality():
    """OWASP A09: a deployment in a log or a traceback must not carry a key."""
    deployment = Deployment.from_env(
        env=VERTEX_ENV | secret_env("KATRA_ANTHROPIC_API_KEY_FILE", "sk-secret")
    )

    assert "sk-secret" not in repr(deployment)
    assert deployment == Deployment.from_env(env=VERTEX_TIERS)


def test_binding_of_walks_graph_node_to_binding():
    """The one place this two-step walk is written."""
    deployment = Deployment.from_env(env=VERTEX_TIERS)

    assert deployment.binding_of(graph.EXTRACT_NODE) == "base"
    assert deployment.binding_of(CRITIC_NODE) == "strong"
    assert deployment.binding_of(RECRITIC_NODE) == "strong"


# --- Building ---------------------------------------------------------------


def test_the_pipeline_binds_the_pinned_models_from_config():
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[graph.EXTRACT_NODE] == "vertex_ai/gemini-2.5-flash"
    assert pipeline.node_models[CRITIC_NODE] == "vertex_ai/gemini-2.5-pro"
    # Every node this graph built has a tier key. A subset rather than an
    # equality, because the correspondence names every node any *entry* of this
    # build can build, and the production entry builds its own: the assertion
    # graph's node is in the map and in no graph of this shape.
    assert set(pipeline.node_models) <= set(TIER_NODES)
    assert pipeline.node_models[graph.ASSERT_NODE] == "vertex_ai/gemini-2.5-flash"


# --- The extraction transport -----------------------------------------------
#
# One variable selects which wire form ``extract`` writes in, and one restart is
# the whole rollback (#938). What these check is that the choice reaches both
# halves of the node — the schema and the prompt — and that leaving the variable
# unset changes nothing at all.


def test_the_full_route_is_what_an_install_that_sets_nothing_runs():
    deployment = Deployment.from_env(env=VERTEX_ENV)
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert deployment.extraction_format == FULL_FORMAT
    assert pipeline.extraction_format == FULL_FORMAT
    assert nodes[graph.EXTRACT_NODE].output_schema is EmittedSystemModel


def test_the_flag_selects_the_compact_schema_and_the_prompt_that_describes_it():
    """Both halves, because a schema described by the wrong prompt is a dead job."""
    env = VERTEX_ENV | {COMPACT_EXTRACTION_VAR: "true"}
    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert pipeline.extraction_format == COMPACT_FORMAT
    assert nodes[graph.EXTRACT_NODE].output_schema is CompactSystemModel
    assert "compact-v4" in nodes[graph.EXTRACT_NODE].instruction


def test_the_repair_node_writes_the_full_route_s_model_on_either_route():
    """The repair schema is the full route's, so its one pass is never a conversion."""
    env = VERTEX_ENV | {COMPACT_EXTRACTION_VAR: "true"}
    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert nodes[graph.REPAIR_NODE].output_schema is EmittedSystemModel
    assert "compact-v4" not in nodes[graph.REPAIR_NODE].instruction


def test_an_entry_that_extracts_nothing_records_no_transport():
    """A graph seeded a model states no wire form, rather than the default one."""
    env = VERTEX_ENV | {COMPACT_EXTRACTION_VAR: "true"}
    deployment = Deployment.from_env(env=env)

    seeded = deployment.pipeline(DEFAULT_FRAMEWORKS, entry=graph.ENTRY_PREPARE)
    extracting = deployment.pipeline(DEFAULT_FRAMEWORKS, entry=graph.ENTRY_EXTRACT_ONLY)

    assert seeded.extraction_format is None
    assert extracting.extraction_format == COMPACT_FORMAT


# --- The optional passes ----------------------------------------------------

#: What each optional pass sets on a Deployment.
PASS_READS = {
    ASSERTIONS_VAR: lambda deployment: deployment.assertions,
    CAPABILITY_READER_VAR: lambda deployment: deployment.capability_reader,
    COMPACT_EXTRACTION_VAR: (
        lambda deployment: deployment.extraction_format == COMPACT_FORMAT
    ),
}


def test_each_optional_pass_takes_its_default_from_pass_flags(monkeypatch):
    assert set(PASS_READS) == set(PASS_FLAGS)
    for var, read in PASS_READS.items():
        assert read(Deployment.from_env(env=VERTEX_ENV)) is PASS_FLAGS[var]
        monkeypatch.setitem(PASS_FLAGS, var, not PASS_FLAGS[var])
        assert read(Deployment.from_env(env=VERTEX_ENV)) is PASS_FLAGS[var]


def test_the_optional_passes_table_states_each_pass_and_its_default():
    """The "Optional passes" table of ``Configuration.md`` agrees with
    :data:`PASS_FLAGS`: one row for each pass, and "On by default" only in the
    row of a pass that is on by default."""
    doc = REPO_ROOT / "docs" / "Configuration.md"
    section = doc.read_text(encoding="utf-8").split("### Optional passes\n", 1)[1]
    section = section.split("\n#", 1)[0]
    row = re.compile(r"^\| `(KATRA_[A-Z_]+)` \|[^|]*\|(.*)\|$", re.MULTILINE)
    rows = dict(row.findall(section))
    assert set(rows) == set(PASS_FLAGS)
    for var, text in rows.items():
        assert ("On by default" in text) is PASS_FLAGS[var], var


@pytest.mark.parametrize("var", sorted(PASS_FLAGS))
@pytest.mark.parametrize("framework", sorted(PACKAGES))
def test_a_pass_moves_the_identity_where_its_table_says(var, framework):
    """A change to a pass switch gives a production run of each package a
    different instruction digest, which is a part of each Execution Identity,
    exactly where :data:`PASS_MOVES_IDENTITY` says so."""
    assert set(PASS_MOVES_IDENTITY) == set(PASS_FLAGS)
    digests = {
        Deployment.from_env(env=VERTEX_ENV | {var: value})
        .pipeline((framework,))
        .instruction_sha256
        for value in ("true", "false")
    }

    assert (len(digests) == 2) == PASS_MOVES_IDENTITY[var]((framework,))


# --- The assertion pass -----------------------------------------------------


def test_an_install_that_sets_nothing_runs_the_assertion_pass():
    deployment = Deployment.from_env(env=VERTEX_ENV)
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)

    assert deployment.assertions is True
    assert graph.ASSERT_NODE in pipeline.node_models


@pytest.mark.parametrize("value", ["false", "0", "off", "no"])
def test_a_negative_value_turns_the_assertion_pass_off(value):
    deployment = Deployment.from_env(env=VERTEX_ENV | {ASSERTIONS_VAR: value})
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)

    assert deployment.assertions is False
    assert graph.ASSERT_NODE not in pipeline.node_models


def test_an_empty_value_keeps_the_assertion_pass_on():
    deployment = Deployment.from_env(env=VERTEX_ENV | {ASSERTIONS_VAR: ""})

    assert deployment.assertions is True


def test_the_flag_puts_the_pass_into_every_graph_that_prepares():
    env = VERTEX_ENV | {ASSERTIONS_VAR: "true"}
    deployment = Deployment.from_env(env=env)

    production = deployment.pipeline(DEFAULT_FRAMEWORKS)
    seeded = deployment.pipeline(DEFAULT_FRAMEWORKS, entry=graph.ENTRY_PREPARE)
    extracting = deployment.pipeline(DEFAULT_FRAMEWORKS, entry=graph.ENTRY_EXTRACT_ONLY)

    assert deployment.assertions is True
    assert graph.ASSERT_NODE in production.node_models
    assert graph.ASSERT_NODE in seeded.node_models
    assert graph.ASSERT_NODE not in extracting.node_models
    assert (
        production.node_models[graph.ASSERT_NODE]
        == (production.node_models[graph.EXTRACT_NODE])
    ), "the pass runs on the base tier beside extraction"


def test_an_install_that_sets_nothing_runs_the_capability_reader():
    """On by default once its promotion gate passed (ADR 0087)."""
    reader = next(name for name in PACKAGES if reads_capabilities((name,)))
    deployment = Deployment.from_env(env=VERTEX_ENV)

    assert deployment.capability_reader is True
    assert graph.CAPABILITIES_NODE in deployment.pipeline((reader,)).node_models


@pytest.mark.parametrize("value", ["false", "0", "off", "no"])
def test_a_negative_value_turns_the_capability_reader_off(value):
    reader = next(name for name in PACKAGES if reads_capabilities((name,)))
    deployment = Deployment.from_env(env=VERTEX_ENV | {CAPABILITY_READER_VAR: value})

    assert deployment.capability_reader is False
    assert graph.CAPABILITIES_NODE not in deployment.pipeline((reader,)).node_models


def test_the_flag_puts_the_reader_into_every_graph_that_extracts_for_a_reader():
    reader = next(name for name in PACKAGES if reads_capabilities((name,)))
    others = tuple(name for name in PACKAGES if not reads_capabilities((name,)))
    deployment = Deployment.from_env(env=VERTEX_ENV | {CAPABILITY_READER_VAR: "true"})

    production = deployment.pipeline((reader,))
    head = deployment.pipeline((reader,), entry=graph.ENTRY_HEAD_ONLY)
    seeded = deployment.pipeline((reader,), entry=graph.ENTRY_PREPARE)

    assert graph.CAPABILITIES_NODE in production.node_models
    assert graph.CAPABILITIES_NODE in head.node_models
    assert graph.CAPABILITIES_NODE not in seeded.node_models
    assert (
        production.node_models[graph.CAPABILITIES_NODE]
        == production.node_models[graph.EXTRACT_NODE]
    ), "the reader runs on the base tier beside extraction"
    if others:
        assert graph.CAPABILITIES_NODE not in deployment.pipeline(others).node_models


def test_the_llm_nodes_share_two_adapters_one_per_tier():
    """#6: the binding is per tier, so the build-time checks fire twice, not ten
    times."""
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    adapters = {id(nodes[name].model) for name in pipeline.node_models}
    assert len(pipeline.node_models) == 11
    assert len(adapters) == 2


def test_every_llm_node_carries_the_retry_loop():
    """The wiring, without which every retry test still passes and nothing retries."""
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    for name in pipeline.node_models:
        policy = getattr(nodes[name].model, "retry_policy", None)
        assert policy is not None, f"{name} has no retry loop"
        assert policy.attempts == 3


def test_both_tiers_draw_on_one_shared_retry_budget():
    """A storm is a property of the process, not of a tier.

    Two budgets would let the six category agents exhaust the strong tier's allowance
    while the base tier's sat untouched beside it — and both are pointed at the
    same provider quota.
    """
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    budgets = {
        id(nodes[name].model.retry_policy.budget) for name in pipeline.node_models
    }
    assert len(budgets) == 1
    # Capacity is one retry per LLM call of the widest job: what one job may
    # spend from a cold bucket.
    budget = nodes[CRITIC_NODE].model.retry_policy.budget
    assert budget.capacity == widest_llm_calls(
        extract_calls(FULL_FORMAT), assert_calls(FULL_FORMAT)
    )
    assert budget.ratio == 0.1


def test_the_pipeline_binds_retry_and_timeout():
    """Every LLM node carries the retry policy and the per-request timeout.

    Both ride the adapter. The timeout is read in seconds here because that is
    LiteLLM's unit and the adapter kwarg is the last hop before it — asserting
    the file's milliseconds against something ADK hands on unchanged would let
    the bound mean 3.5 days.
    """
    from google.adk.models.lite_llm import LiteLlm

    deployment = Deployment.from_env(env=VERTEX_ENV)
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)
    critic = {node.name: node for node in pipeline.workflow.graph.nodes}[CRITIC_NODE]

    assert isinstance(translator_of(critic.model), LiteLlm)
    # Zero on purpose: the library's retry layer is off so it cannot set the
    # provider SDK's max_retries from it, and the loop runs one level up in
    # katra.retry, where a shared budget can bound it.
    assert translator_of(critic.model)._additional_args["num_retries"] == 0
    assert translator_of(critic.model)._additional_args["timeout"].read == 300.0
    assert translator_of(critic.model)._additional_args[
        "timeout"
    ].read == deployment.resilience.request_timeout_seconds(upstreams=())


OPENROUTER_ENV = {
    tier: "openrouter"
    for tier in (
        "KATRA_MODEL_BASE_VENDOR",
        "KATRA_MODEL_STRONG_VENDOR",
    )
} | {
    "KATRA_MODEL_BASE_MODEL": "anthropic/claude-sonnet-4.6",
    "KATRA_MODEL_STRONG_MODEL": "anthropic/claude-opus-4.7",
    "KATRA_MODEL_CHARGES_OPENROUTER": "direct",
    **secret_env("KATRA_OPENROUTER_API_KEY_FILE", "sk-or-test"),
}


def test_a_declared_upstream_rides_the_adapter_as_the_request_body_pin():
    """The pin crosses the seam as ``extra_body``, which litellm merges into the
    body."""
    env = OPENROUTER_ENV | {"KATRA_MODEL_UPSTREAMS_OPENROUTER": "openai"}
    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert translator_of(nodes[CRITIC_NODE].model)._additional_args["extra_body"] == {
        "provider": {"only": ["openai"], "allow_fallbacks": False}
    }


def test_a_pin_on_a_slow_upstream_reads_that_upstream_bounds():
    """The flex row in ``config/resilience.toml``, read through the pin."""
    env = OPENROUTER_ENV | {"KATRA_MODEL_UPSTREAMS_OPENROUTER": "openai/flex"}
    deployment = Deployment.from_env(env=env)
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert (
        translator_of(nodes[CRITIC_NODE].model)._additional_args["timeout"].read
        == 1800.0
    )
    assert deployment.job_deadline_seconds() == 1800.0
    assert deployment.tiers.pinned_upstreams() == ("openai/flex",)


def test_a_pin_on_an_upstream_with_no_row_reads_the_base_timeout():
    env = OPENROUTER_ENV | {"KATRA_MODEL_UPSTREAMS_OPENROUTER": "openai"}
    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert (
        translator_of(nodes[CRITIC_NODE].model)._additional_args["timeout"].read
        == 300.0
    )
    assert Deployment.from_env(env=env).job_deadline_seconds() == 900.0


def test_an_unpinned_gateway_and_a_direct_vendor_send_no_pin():
    for env in (OPENROUTER_ENV, VERTEX_ENV):
        pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
        nodes = {node.name: node for node in pipeline.workflow.graph.nodes}
        assert (
            "extra_body" not in translator_of(nodes[CRITIC_NODE].model)._additional_args
        )


def test_drop_params_is_never_set_so_litellm_stays_fail_closed():
    """The sampling fingerprint's honesty depends on it (map Notes, #8)."""
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert "drop_params" not in translator_of(nodes[CRITIC_NODE].model)._additional_args


def test_a_variable_set_after_construction_belongs_to_the_next_deployment():
    """#675 D24: the deployment held the caller's live mapping."""
    env = dict(VERTEX_TIERS)
    deployment = Deployment.from_env(env=env)
    env["SOMETHING_NEW"] = "set later"

    assert "SOMETHING_NEW" not in deployment.env
    with pytest.raises(TypeError):
        deployment.env["SOMETHING_NEW"] = "set later"


def test_env_overrides_the_retry_attempts_without_touching_the_model():
    deployment = Deployment.from_env(env=VERTEX_ENV | {"KATRA_RETRY_ATTEMPTS": "5"})
    pipeline = deployment.pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    # The override reaches the retry policy, not the adapter: the library's
    # layer stays off whatever attempts says.
    assert translator_of(nodes[CRITIC_NODE].model)._additional_args["num_retries"] == 0
    assert deployment.resilience.attempts == 5
    assert pipeline.node_models[CRITIC_NODE] == "vertex_ai/gemini-2.5-pro"


def test_building_the_pipeline_fails_closed_without_provider_credentials():
    """The credential check is a build-time gate, not a first-request surprise.

    It fires when the adapters are built, not when the config is read — which is
    what lets the first-run app report this failure while still naming the
    vendor the config selected.
    """
    deployment = Deployment.from_env(env=VERTEX_TIERS)

    with pytest.raises(ProviderAuthError, match="KATRA_VERTEX_PROJECT"):
        deployment.pipeline(DEFAULT_FRAMEWORKS)


def test_a_credential_error_never_echoes_the_secret():
    # OWASP A09: a key echoed into a log or an error has leaked.
    env = VERTEX_ENV | {
        "KATRA_MODEL_BASE_VENDOR": "anthropic",
        "KATRA_MODEL_BASE_MODEL": "claude-sonnet-4-6",
    }
    with pytest.raises(ProviderAuthError) as excinfo:
        Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert "KATRA_ANTHROPIC_API_KEY_FILE" in str(excinfo.value)


def test_an_offline_resolver_short_circuits_the_credential_check():
    """What the eval harness and every offline test rely on."""
    pipeline = Deployment.from_env(env=VERTEX_TIERS).pipeline(
        DEFAULT_FRAMEWORKS, resolve_model=lambda tier_node: "scripted"
    )

    assert pipeline.node_models[graph.EXTRACT_NODE] == "scripted"


def test_every_carried_package_builds_from_its_bare_name():
    """The harness names a package, never its options, and a job record looks
    its runner up the same way. A package whose options require a field — an
    ASVS level — has to build from the name alone, because the options ride
    on the job and not on the graph. #690 read the full selection rule here
    and refused every such package on every job, and no test built one."""
    deployment = Deployment.from_env(env=VERTEX_TIERS)
    carried = tuple(deployment.carried_frameworks)

    assert deployment.selection(carried) == carried
    pipeline = deployment.pipeline(carried, resolve_model=lambda tier_node: "scripted")

    assert pipeline.frameworks == carried


# --- The removed-temperature gate -------------------------------------------

# Anthropic removed `temperature` from Claude 4.7 onward. The pinned LiteLLM
# knows `claude-opus-5` and rejects `temperature=0.0` for it itself — but it
# accepts `temperature=1`, which Anthropic does not, so the value under test
# below is 1 rather than 0. That is what keeps this a test of *our* rule: at 0
# the first gate fires and this one is never reached.
CLAUDE_5 = "claude-opus-5"

# The pair the pinned LiteLLM sends down its *emulated* structured-output path:
# a Claude reached through **Vertex**. The same model reached through Anthropic
# takes the native path, so what decides this is the vendor rather than the
# model — `supports_native_structured_output` is absent from every
# `vertex_ai/claude-*` entry in the library's map, while the `anthropic` entry
# carries it.
#
# Chosen for that reason. A per-model gap closes when the library learns one
# model, and the fixture then stops exercising the gate without anything
# saying so; this one closes only when the library learns the whole
# Vertex-hosted Claude family. `test_the_emulated_fixture_still_emulates`
# below asserts the property outright, so neither kind of fix can pass quietly.
#
# It is also a real refusal a reader can hit: `docs/First-Run.md` documents
# this exact pair as one the build declines.
EMULATED_MODEL = "claude-opus-5"

# A Claude that clears *every* gate: generation >= 4.7 so the temperature floor
# still applies to it, and on the pinned litellm's native structured-output
# path so the schema check passes. The two rules need different models to be
# demonstrated independently.
CLAUDE_NATIVE = "claude-opus-4-7"

ANTHROPIC_ENV = {
    "KATRA_MODEL_BASE_VENDOR": "anthropic",
    "KATRA_MODEL_BASE_MODEL": CLAUDE_5,
    "KATRA_MODEL_STRONG_VENDOR": "anthropic",
    "KATRA_MODEL_STRONG_MODEL": CLAUDE_5,
    # A placeholder: the loader checks a variable is declared, never that it
    # authenticates, and nothing here reaches a provider.
    **secret_env("KATRA_ANTHROPIC_API_KEY_FILE", "sk-ant-not-a-real-key"),
}

NO_TEMPERATURE = """\
version = 6
[tiers.base]
max_output_tokens = 8192
[tiers.strong]
max_output_tokens = 8192
"""

# A stated temperature, which the shipped file does not carry. The gate is
# about a *param*, so nothing it does is reachable until a deployment sets one,
# and the env override is the ordinary way that happens. The value is 1: the
# provider library rejects 0 on these models by itself, so 1 is the value that
# reaches our rule and proves it is load-bearing rather than redundant.
BASE_TEMPERATURE_VAR = "KATRA_SAMPLING_BASE_TEMPERATURE"
STATED_BASE = {BASE_TEMPERATURE_VAR: "1"}

#: Every tier asks for native structured output and refuses the tool path.
NATIVE_ONLY = NO_TEMPERATURE.replace(
    "max_output_tokens = 8192\n",
    'max_output_tokens = 8192\nstructured_output = "native"\n',
)

#: Every tier sends its schema as a forced tool call.
TOOL_ONLY = NO_TEMPERATURE.replace(
    "max_output_tokens = 8192\n",
    'max_output_tokens = 8192\nstructured_output = "tool"\n',
)

EMULATED_ENV = VERTEX_ENV | {
    "KATRA_MODEL_BASE_MODEL": EMULATED_MODEL,
    "KATRA_MODEL_STRONG_MODEL": EMULATED_MODEL,
}


def test_a_claude_that_removed_temperature_fails_the_build():
    """A deployment that states a temperature on a 4.7+ Claude fails the build.

    At a value the provider library already refuses this would prove nothing —
    the first gate would fire. The value here is one the library accepts and
    the model does not, so what stops the build is this service's own rule.
    """
    with pytest.raises(ModelGateError) as excinfo:
        Deployment.from_env(env=ANTHROPIC_ENV | STATED_BASE).pipeline(
            DEFAULT_FRAMEWORKS
        )

    message = str(excinfo.value)
    assert "tiers.base" in message
    assert "Claude 4.7 and later do not accept 'temperature'" in message
    # The message has to name where the value actually lives, and an override
    # is not a line anyone can delete from the file.
    assert "config/sampling.toml" in message
    assert BASE_TEMPERATURE_VAR in message


def test_the_shipped_sampling_builds_on_a_claude_that_removed_temperature():
    """The same selection, with nothing stated: no param, so no gate to fail.

    The pair this service ships for is a current Claude on the shipped file,
    and that pair has to build. A pinned temperature would make every Anthropic
    deployment that names a model newer than the pinned LiteLLM map fail here.
    """
    pipeline = Deployment.from_env(
        env=ANTHROPIC_ENV
        | {
            "KATRA_MODEL_BASE_MODEL": CLAUDE_NATIVE,
            "KATRA_MODEL_STRONG_MODEL": CLAUDE_NATIVE,
        }
    ).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[CRITIC_NODE] == f"anthropic/{CLAUDE_NATIVE}"


def test_the_temperature_gate_is_keyed_on_the_model_not_the_vendor():
    """Vertex-hosted Claude is the same model under the same removal.

    A vendor-keyed rule would pass exactly the configuration the check exists
    to stop, so the selection here is deliberately `vertex` + a Claude.
    """
    env = (
        VERTEX_ENV
        | STATED_BASE
        | {
            "KATRA_MODEL_BASE_VENDOR": "vertex",
            "KATRA_MODEL_BASE_MODEL": CLAUDE_5,
        }
    )

    with pytest.raises(ModelGateError, match="temperature"):
        Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)


def test_unsetting_temperature_lets_the_same_selection_build(tmp_path):
    """The fix the error message names, end to end."""
    path = tmp_path / "sampling.toml"
    path.write_text(NO_TEMPERATURE, encoding="utf-8")
    env = ANTHROPIC_ENV | {
        "KATRA_SAMPLING": str(path),
        "KATRA_MODEL_BASE_MODEL": CLAUDE_NATIVE,
        "KATRA_MODEL_STRONG_MODEL": CLAUDE_NATIVE,
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[CRITIC_NODE] == f"anthropic/{CLAUDE_NATIVE}"


def test_asking_for_more_output_than_the_model_serves_fails_the_build():
    """The truncation failure fails the build, not a request.

    Every provider accepts ``max_output_tokens``, so the supported-param gate
    passes an over-ceiling value and the serving model rejects it on node one.
    Gemini 2.5 publishes 65,535, so this asks for more.
    """
    env = VERTEX_ENV | {"KATRA_SAMPLING_BASE_MAX_OUTPUT_TOKENS": "200000"}

    with pytest.raises(ModelGateError) as excinfo:
        Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    message = str(excinfo.value)
    assert "tiers.base" in message
    assert "65535" in message and "200000" in message
    # The message has to name the file to edit, like every other build wall.
    assert "config/sampling.toml" in message


def _tiers_env(vendor: VendorName, model: str) -> dict[str, str]:
    """Both tiers on ``model`` of ``vendor``, with a placeholder credential."""
    entry = vendor_for(vendor)
    mode = entry.credential_modes[0]
    env = {
        "KATRA_MODEL_BASE_VENDOR": vendor,
        "KATRA_MODEL_BASE_MODEL": model,
        "KATRA_MODEL_STRONG_VENDOR": vendor,
        "KATRA_MODEL_STRONG_MODEL": model,
    }
    if len(entry.credential_modes) > 1:
        env[f"KATRA_MODEL_CREDENTIALS_{vendor.upper()}"] = mode.value
    if vendor == "openrouter":
        env["KATRA_MODEL_CHARGES_OPENROUTER"] = "direct"
    return env | declared_env(vendor, mode)


#: For each vendor row, a model whose output ceiling is below the target of
#: one tier or more, and one whose ceiling is at or above each target. The
#: model map holds no Anthropic model below the base target.
_CEILING_MODELS = {
    "vertex": ("mistral-large-2411", "claude-opus-4-7"),
    "anthropic": ("claude-sonnet-4-5", "claude-opus-5-5"),
    "openai": ("gpt-4o", "gpt-5.6"),
    "bedrock": ("meta.llama3-8b-instruct-v1:0", "anthropic.claude-opus-4-7"),
    "gemini": ("gemma-4-31b-it", "gemini-2.5-pro"),
    "openrouter": ("openai/gpt-4o", "anthropic/claude-opus-4.7"),
}


def test_each_vendor_row_has_ceiling_models():
    assert set(_CEILING_MODELS) == set(VENDORS)


@pytest.mark.parametrize(
    ("vendor", "model"),
    [(vendor, model) for vendor, pair in _CEILING_MODELS.items() for model in pair],
)
def test_a_silent_cap_is_the_tier_target_bounded_by_the_ceiling(vendor, model):
    """A tier that sets no ``max_output_tokens`` gets the lower of its target
    and the output ceiling of its model."""
    ceiling = output_ceiling(vendor_for(vendor), model)
    assert ceiling is not None, f"{vendor}/{model} left the cost map"

    deployment = Deployment.from_env(env=_tiers_env(vendor, model))

    for tier in get_args(TierName):
        cap = deployment.sampling.for_binding(tier).max_output_tokens
        assert cap == min(output_target(tier), ceiling)


@pytest.mark.parametrize(
    ("vendor", "model"),
    [(vendor, model) for vendor, pair in _CEILING_MODELS.items() for model in pair],
)
def test_a_tier_below_its_target_is_a_low_ceiling(vendor, model):
    """Each tier whose model serves less than the tier's target is a
    :class:`LowCeiling` on its vendor, and on no other vendor."""
    ceiling = output_ceiling(vendor_for(vendor), model)
    deployment = Deployment.from_env(env=_tiers_env(vendor, model))
    expected = tuple(
        LowCeiling(tier, model, ceiling, output_target(tier))
        for tier in get_args(TierName)
        if ceiling < output_target(tier)
    )

    found = low_ceilings(deployment.sampling, deployment.tiers, vendor)
    other = next(name for name in VENDORS if name != vendor)

    assert found == expected
    assert low_ceilings(deployment.sampling, deployment.tiers, other) == ()


def test_each_vendor_row_has_a_low_ceiling_case():
    lows = {
        vendor: output_ceiling(vendor_for(vendor), below) < output_target("strong")
        for vendor, (below, _) in _CEILING_MODELS.items()
    }
    assert all(lows.values()), lows


def test_a_ceiling_of_8192_warns_on_both_tiers_with_its_numbers():
    model = "meta.llama3-8b-instruct-v1:0"
    deployment = Deployment.from_env(env=_tiers_env("bedrock", model))

    found = low_ceilings(deployment.sampling, deployment.tiers, "bedrock")

    assert found == (
        LowCeiling("base", model, 8192, 49152),
        LowCeiling("strong", model, 8192, 65536),
    )
    assert low_ceiling_warning(found[0]) == (
        f"The model {model} writes at most 8192 output tokens, and the target of"
        " the base tier is 49152. The output limit of the base tier is 8192, so a"
        ' large description can stop with "truncated" on this model. To analyze'
        " a large description, choose a model with a higher output limit."
    )


def test_an_unknown_ceiling_is_no_low_ceiling():
    deployment = Deployment.from_env(env=_tiers_env("openrouter", "openrouter/auto"))

    assert low_ceilings(deployment.sampling, deployment.tiers, "openrouter") == ()


def test_a_stated_cap_is_no_low_ceiling():
    model = "meta.llama3-8b-instruct-v1:0"
    env = _tiers_env("bedrock", model) | {
        "KATRA_SAMPLING_BASE_MAX_OUTPUT_TOKENS": "8192"
    }
    deployment = Deployment.from_env(env=env)

    found = low_ceilings(deployment.sampling, deployment.tiers, "bedrock")

    assert found == (LowCeiling("strong", model, 8192, 65536),)


def test_an_override_below_its_target_names_the_override():
    env = VERTEX_ENV | {
        "KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR": "openai",
        "KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL": "gpt-4o",
    }
    env |= declared_env("openai", vendor_for("openai").credential_modes[0])
    deployment = Deployment.from_env(env=env)

    [found] = low_ceilings(deployment.sampling, deployment.tiers, "openai")

    assert found == LowCeiling("critic/stride", "gpt-4o", 16384, 65536)
    assert "the target of the override of critic/stride is 65536" in (
        low_ceiling_warning(found)
    )


def test_an_unknown_ceiling_gives_the_tier_target():
    """``openrouter/auto`` has no output ceiling in the model map."""
    env = _tiers_env("openrouter", "openrouter/auto")
    assert output_ceiling(vendor_for("openrouter"), "openrouter/auto") is None

    sampling = Deployment.from_env(env=env).sampling

    for tier in get_args(TierName):
        assert sampling.for_binding(tier).max_output_tokens == output_target(tier)


def test_an_override_takes_its_own_model_ceiling():
    """An override with no block of its own gets its node tier's target,
    bounded by the ceiling of the override's model, not of the tier's."""
    env = (
        _tiers_env("vertex", "gemini-2.5-pro")
        | VERTEX_ENV
        | {
            "KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR": "openai",
            "KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL": "gpt-4o",
        }
        | declared_env("openai", vendor_for("openai").credential_modes[0])
    )

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.tier_sampling["critic/stride"].max_output_tokens == 16384
    assert pipeline.tier_sampling["strong"].max_output_tokens == 65535


def test_an_explicit_cap_stays_as_written():
    env = VERTEX_ENV | {"KATRA_SAMPLING_BASE_MAX_OUTPUT_TOKENS": "1000"}

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.tier_sampling["base"].max_output_tokens == 1000
    assert pipeline.tier_sampling["strong"].max_output_tokens == 65535


@pytest.mark.parametrize(
    ("vendor", "model", "base", "strong"),
    [
        ("vertex", "gemini-3.8-flash", 49152, 65536),
        ("anthropic", "claude-opus-5-5", 49152, 65536),
        ("openai", "gpt-4.1", 32768, 32768),
        ("openrouter", "deepseek/deepseek-chat-v3.1", 32768, 32768),
    ],
)
def test_the_shipped_config_builds_on_each_vendor(vendor, model, base, strong):
    """The shipped sampling file sets no cap, so a model of each vendor builds
    with no value set by hand."""
    env = _tiers_env(vendor, model) | {
        "KATRA_VERTEX_PROJECT": "test-project",
        "KATRA_VERTEX_LOCATION": "us-central1",
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.tier_sampling["base"].max_output_tokens == base
    assert pipeline.tier_sampling["strong"].max_output_tokens == strong


def test_a_value_exactly_at_the_ceiling_still_builds():
    """The gate bounds the ask at the ceiling, not below it."""
    env = VERTEX_ENV | {"KATRA_SAMPLING_STRONG_MAX_OUTPUT_TOKENS": "65535"}

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.tier_sampling["strong"].max_output_tokens == 65535


def _image_reader(monkeypatch, env):
    """The model that ``read_image`` runs on in the Deployment of ``env``, as
    the web app builds it."""
    monkeypatch.setattr(cell, "DECODER", Path(__file__))
    reader = cell.image_upload(Deployment.from_env(env=env))
    assert isinstance(reader, ImageModel), reader
    return reader


@pytest.mark.parametrize(
    ("env", "cap"),
    [
        (_tiers_env("vertex", "gemini-3.8-flash") | VERTEX_ENV, 16384),
        (_tiers_env("openai", "gpt-4-turbo"), 4096),
        (
            VERTEX_ENV
            | {
                "KATRA_MODEL_NODE_READ_IMAGE_VENDOR": "vertex",
                "KATRA_MODEL_NODE_READ_IMAGE_MODEL": "gemini-3.8-flash",
            },
            16384,
        ),
    ],
    ids=["shared-base", "ceiling-below-target", "override"],
)
def test_read_image_takes_its_own_target_bounded_by_the_ceiling(monkeypatch, env, cap):
    """``read_image`` with no stated cap reserves at its own target, or at the
    ceiling of its model where that is lower."""
    reader = _image_reader(monkeypatch, env)

    assert reader.sampling.max_output_tokens == cap
    assert reading_tokens(reader, LARGEST_SENT) == reserved_tokens(
        reader.selection.vendor, cap, LARGEST_SENT
    )


def test_a_stated_cap_of_read_image_stays_as_written(monkeypatch):
    env = VERTEX_ENV | {"KATRA_SAMPLING_BASE_MAX_OUTPUT_TOKENS": "40000"}

    reader = _image_reader(monkeypatch, env)

    assert reader.sampling.max_output_tokens == 40000


def test_the_emulated_fixture_still_emulates():
    """The property the two tests below are built on, asserted in its own right.

    They do not fail silently without this — if the library learns to constrain
    Vertex-hosted Claude natively they both fail, because the build they expect
    to be refused succeeds. What they fail *as* is the problem: `DID NOT RAISE
    ModelGateError` reads as a broken gate and sends the reader to `binding.py`,
    which is the wrong file. Nothing there changed; the fixture stopped
    demonstrating the gate.

    So this asserts the property directly and says so in its message. Its value
    is the diagnosis, not the detection.
    """
    assert emulates_structured_output(vendor_for("vertex"), EMULATED_MODEL), (
        f"vertex/{EMULATED_MODEL} now takes the native structured-output path,"
        " so it no longer exercises the schema gate. Pick another"
        " (vendor, model) the pinned litellm emulates and repoint EMULATED_MODEL."
    )


def _sampling_file(tmp_path, text: str) -> str:
    path = tmp_path / "sampling.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _extract_executor(pipeline):
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}
    return nodes[graph.EXTRACT_NODE].model


def test_native_refuses_a_model_without_native_schema_support(tmp_path):
    """A deployment that asked for the guarantee is told this pair cannot give it.

    Temperature is unset so the 4.7 rule cannot fire first and mask which check
    is under test.
    """
    env = EMULATED_ENV | {"KATRA_SAMPLING": _sampling_file(tmp_path, NATIVE_ONLY)}

    with pytest.raises(ModelGateError) as excinfo:
        Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    message = str(excinfo.value)
    assert "tiers.base" in message
    assert 'structured_output = "native"' in message


def test_auto_sends_an_emulated_pair_s_schema_as_a_tool_call(tmp_path):
    """ADR 0058: the model builds, and the tier runs the forced tool path."""
    env = EMULATED_ENV | {"KATRA_SAMPLING": _sampling_file(tmp_path, NO_TEMPERATURE)}

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    adapter = _extract_executor(pipeline)
    kwargs = translator_of(adapter)._additional_args
    assert kwargs["response_format"] is None
    assert kwargs["tool_choice"]["function"]["name"] == OUTPUT_TOOL_NAME
    assert rungs_of(adapter) == ["forced_tool", "offered_tool", "prompt"]


def test_vertex_hosted_claude_is_emulated_and_so_takes_the_tool_path(tmp_path):
    """Why the path is asked as a call: the model alone does not decide it.

    Under the pinned library, Vertex-hosted Claude takes the emulated path for
    every generation, including ones the direct vendor serves natively.
    """
    env = VERTEX_ENV | {
        "KATRA_MODEL_BASE_MODEL": "claude-sonnet-4-6",
        "KATRA_SAMPLING": _sampling_file(tmp_path, NO_TEMPERATURE),
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert _extract_executor(pipeline).executor.ladder.rung == "forced_tool"


def test_tool_forces_the_tool_path_on_a_model_with_native_output(tmp_path):
    """The case the map gets wrong: it marks a model native that a provider refuses."""
    env = ANTHROPIC_ENV | {
        "KATRA_SAMPLING": _sampling_file(tmp_path, TOOL_ONLY),
        "KATRA_MODEL_BASE_MODEL": CLAUDE_NATIVE,
        "KATRA_MODEL_STRONG_MODEL": CLAUDE_NATIVE,
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    adapter = _extract_executor(pipeline)
    assert rungs_of(adapter) == ["forced_tool", "offered_tool"]
    assert translator_of(adapter)._additional_args["response_format"] is None


def test_a_tier_with_thinking_does_not_force_the_tool(tmp_path):
    """Anthropic refuses a forced tool together with extended thinking."""
    thinking = TOOL_ONLY.replace(
        "max_output_tokens = 8192\n", 'max_output_tokens = 8192\nthinking = "low"\n'
    )
    env = ANTHROPIC_ENV | {
        "KATRA_SAMPLING": _sampling_file(tmp_path, thinking),
        "KATRA_MODEL_BASE_MODEL": CLAUDE_NATIVE,
        "KATRA_MODEL_STRONG_MODEL": CLAUDE_NATIVE,
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    kwargs = translator_of(_extract_executor(pipeline))._additional_args
    assert "tool_choice" not in kwargs
    assert kwargs["response_format"] is None


def test_auto_keeps_a_native_pair_on_the_native_path():
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)

    adapter = _extract_executor(pipeline)
    assert rungs_of(adapter) == ["native", "forced_tool", "offered_tool", "prompt"]
    assert "tool_choice" not in translator_of(adapter)._additional_args


def test_gemini_and_openai_are_untouched_by_the_schema_gate():
    """No false positives: both constrain schemas natively and must still build."""
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[CRITIC_NODE] == "vertex_ai/gemini-2.5-pro"


UNCONSTRAINED_BASE = """\
version = 6
[tiers.base]
max_output_tokens = 8192
constrain_output = false
[tiers.strong]
max_output_tokens = 8192
constrain_output = false
"""


def test_an_unconstrained_tier_suppresses_the_schema_on_the_adapter(tmp_path):
    """The seam: an explicit None over the one ADK derived from output_schema.

    Read off the built adapter rather than asserted about the config, because
    the value only does anything if it survives into ``_additional_args``.
    """
    path = tmp_path / "sampling.toml"
    path.write_text(UNCONSTRAINED_BASE, encoding="utf-8")
    env = ANTHROPIC_ENV | {
        "KATRA_SAMPLING": str(path),
        "KATRA_MODEL_BASE_MODEL": CLAUDE_NATIVE,
        "KATRA_MODEL_STRONG_MODEL": CLAUDE_NATIVE,
    }

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}
    extract = nodes[graph.EXTRACT_NODE]

    assert "response_format" in translator_of(extract.model)._additional_args
    assert translator_of(extract.model)._additional_args["response_format"] is None
    # The node keeps its schema, so the response is still validated on arrival.
    assert extract.output_schema is not None


def test_a_constrained_tier_leaves_the_derived_schema_alone():
    """The default must not carry the key at all — None would suppress it."""
    pipeline = Deployment.from_env(env=VERTEX_ENV).pipeline(DEFAULT_FRAMEWORKS)
    nodes = {node.name: node for node in pipeline.workflow.graph.nodes}

    assert (
        "response_format"
        not in translator_of(nodes[graph.EXTRACT_NODE].model)._additional_args
    )


def test_the_schema_gate_is_scoped_to_tiers_that_send_a_schema(tmp_path):
    """The narrowing: a pair refused under ``native`` is fine unconstrained.

    Vertex-hosted Claude takes the emulated path, so ``native`` stops it, but
    only because a schema would be sent. Turn that off and there is no request
    to object to, so the same selection must build.
    """
    unconstrained = UNCONSTRAINED_BASE.replace(
        "constrain_output = false\n",
        'constrain_output = false\nstructured_output = "native"\n',
    )

    with pytest.raises(ModelGateError, match='structured_output = "native"'):
        Deployment.from_env(
            env=EMULATED_ENV | {"KATRA_SAMPLING": _sampling_file(tmp_path, NATIVE_ONLY)}
        ).pipeline(DEFAULT_FRAMEWORKS)

    pipeline = Deployment.from_env(
        env=EMULATED_ENV | {"KATRA_SAMPLING": _sampling_file(tmp_path, unconstrained)}
    ).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[graph.EXTRACT_NODE] == f"vertex_ai/{EMULATED_MODEL}"


def test_claude_4_6_still_accepts_a_stated_temperature():
    """The floor is 4.7, and it is a floor rather than a ban on the family.

    4.6 serves the param, so a deployment that states one keeps it there. A
    vendor-wide rule would take it away and would be wrong about the model.
    """
    env = (
        ANTHROPIC_ENV
        | STATED_BASE
        | {
            "KATRA_MODEL_BASE_MODEL": "claude-sonnet-4-6",
            "KATRA_MODEL_STRONG_MODEL": "claude-sonnet-4-6",
        }
    )

    pipeline = Deployment.from_env(env=env).pipeline(DEFAULT_FRAMEWORKS)

    assert pipeline.node_models[CRITIC_NODE] == "anthropic/claude-sonnet-4-6"


# --- One manifest, one gate -------------------------------------------------


def test_the_gate_is_built_once():
    """Two jobs in one process can never be certified against two manifests."""
    deployment = Deployment.from_env(env=VERTEX_TIERS)

    assert deployment.gate is deployment.gate


def test_the_runner_is_built_once():
    deployment = Deployment.from_env(env=VERTEX_ENV)

    assert deployment.runner(DEFAULT_FRAMEWORKS) is deployment.runner(
        DEFAULT_FRAMEWORKS
    )


def test_a_replaced_deployment_starts_with_an_empty_runner_cache():
    """The eval path swaps the sampling in with ``replace``; a copied cache
    would hand the new deployment a graph built by other adapters."""
    from dataclasses import replace

    deployment = Deployment.from_env(env=VERTEX_ENV)
    runner = deployment.runner(DEFAULT_FRAMEWORKS)

    swapped = replace(deployment, sampling=deployment.sampling)

    assert swapped.runner(DEFAULT_FRAMEWORKS) is not runner
    assert swapped.gate is not deployment.gate


def test_the_route_enforces_the_gate_the_runner_certified_with():
    """The route reads the gate from the deployment, not from the runner."""
    deployment = Deployment.from_env(env=VERTEX_ENV)

    app = create_app(
        deployment=deployment, store=memory_store(*TOKENS.values()), verifier=object()
    )

    assert app.state.certification is deployment.gate
    # The app holds a *function* from a selection to its runner, not one runner:
    # a graph is built for one selection, so a runner is too, and a selection
    # nobody has asked for builds nothing.
    assert app.state.runner_for(DEFAULT_FRAMEWORKS) is deployment.runner(
        DEFAULT_FRAMEWORKS
    )


def test_the_app_enforces_the_bounds_its_deployment_configured():
    """The wiring the shipped service runs on: config file to app state.

    An injected bound has to be stated, so every route test names its own. This
    is the path nothing else covers — a deployment's file reaching the route.
    """
    deployment = Deployment.from_env(env=VERTEX_ENV)

    app = create_app(
        deployment=deployment, store=memory_store(*TOKENS.values()), verifier=object()
    )

    assert app.state.max_active_jobs == deployment.resilience.max_active_jobs
    assert app.state.job_deadline_seconds == deployment.job_deadline_seconds()
    assert app.state.job_deadline_seconds == 900.0
    assert app.state.limits == deployment.resilience.source_limits()


def test_require_certified_is_off_unless_explicitly_affirmative():
    assert Deployment.from_env(env=VERTEX_TIERS).gate.require_certified is False
    assert (
        Deployment.from_env(
            env=VERTEX_TIERS | {"KATRA_REQUIRE_CERTIFIED": "no"}
        ).gate.require_certified
        is False
    )
    assert (
        Deployment.from_env(
            env=VERTEX_TIERS | {"KATRA_REQUIRE_CERTIFIED": "true"}
        ).gate.require_certified
        is True
    )


def test_the_carried_variable_replaces_the_list_of_the_file():
    assert Deployment.from_env(env=VERTEX_TIERS).carried_frameworks == (
        "asvs",
        "stride",
    )
    narrowed = Deployment.from_env(env=VERTEX_TIERS | {CARRIED_VAR: "stride"})
    assert narrowed.carried_frameworks == ("stride",)


def test_the_v1_service_carries_what_the_variable_names(monkeypatch):
    for var, value in (VERTEX_ENV | {CARRIED_VAR: "stride"}).items():
        monkeypatch.setenv(var, value)

    app = create_app(store=memory_store(*TOKENS.values()), verifier=object())

    # The app builds its Deployment from the settings rows at its start.
    with TestClient(app):
        assert app.state.carried_frameworks == ("stride",)


@pytest.mark.parametrize(
    "value",
    ["stride,stride", "asvs, stride", "asvs,,stride", "stride,owasp", ""],
    ids=["duplicate", "space", "empty name", "unknown", "empty"],
)
def test_a_wrong_carried_value_is_refused_by_its_variable(value):
    with pytest.raises(FrameworkConfigError, match=CARRIED_VAR):
        Deployment.from_env(env=VERTEX_TIERS | {CARRIED_VAR: value})


def test_config_paths_are_repo_relative_by_default():
    paths = ConfigPaths.from_env({})

    # Three text roots: the prompts, the shared domains root, and each
    # package's own text under KATRA_FRAMEWORKS_DIR. The knowledge corpus
    # lives in its package and has no root of its own.
    assert paths.prompts == REPO_ROOT / "prompts"
    assert paths.domains == REPO_ROOT / "domains"
    assert paths.frameworks == REPO_ROOT / "frameworks"
    assert paths.frameworks_file == REPO_ROOT / "config/frameworks.toml"
    assert paths.blessed_fingerprints == (
        REPO_ROOT / "config/blessed-fingerprints.toml"
    )
