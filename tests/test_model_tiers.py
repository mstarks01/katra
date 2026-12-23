"""Tests for model-tier config loading, env overrides, and pin validation."""

import dataclasses
import os
import tempfile
from pathlib import Path
from typing import ClassVar
from unittest.mock import ANY

import pytest
from pydantic import ValidationError

from evals.harness.paths import REPO_ROOT
from katra.charges import records_reported_charge
from katra.claims import FRAMEWORK_NAMES
from katra.frameworks import FrameworkPackageError, validate_packages
from katra.graph_state import (
    FrameworkNodes,
    Lane,
)
from katra.install_paths import DEFAULT_FRAMEWORKS_DIR
from katra.model_tiers import (
    FRAMEWORK_NODES,
    LLM_NODES,
    NODE_TIERS,
    REVIEW_INDEPENDENCE_VAR,
    SUPPORTED_VERSION,
    TIER_NAMES,
    VARIABLE_OVERRIDE_NODES,
    Breach,
    IndependenceBreach,
    ModelConfigError,
    ModelTierConfig,
    NoVendorSelected,
    TierSelection,
    env_vars_for,
    is_binding_name,
    lane_key,
    load_model_tiers,
    model_variables,
    node_env_vars_for,
    tier_key,
    tiers_in_use,
    validate_model_string,
)
from katra.settings_variables import settings_env
from katra.vendors import (
    VENDOR_NAMES,
    VENDORS,
    ChargeMode,
    CredentialMode,
    vendor_for,
)
from tests.factories import secret_env

REPO_CONFIG = REPO_ROOT / "config" / "model_tiers.toml"

BASE = "gemini-2.5-flash"
STRONG = "gemini-2.5-pro"
VENDOR = "vertex"
# A second vendor for a critic override, so an independence test has something
# to be independent *of* without inventing a config the rest of the module does
# not use.
CRITIC = "claude-opus-5"
CRITIC_VENDOR = "anthropic"

#: Each node of the ``base`` tier.
BASE_NODES = tuple(node for node, tier in NODE_TIERS.items() if tier == "base")


def config_toml(
    base=BASE,
    strong=STRONG,
    base_vendor=VENDOR,
    strong_vendor=VENDOR,
    overrides=None,
    version=SUPPORTED_VERSION,
    independence="shared",
):
    """A tier file. ``overrides`` maps a node key to its ``(vendor, model)``."""
    tables = "".join(
        f'[nodes."{node}"]\nvendor = "{vendor}"\nmodel = "{model}"\n\n'
        for node, (vendor, model) in (overrides or {}).items()
    )
    return (
        f"version = {version}\n"
        f'review_independence = "{independence}"\n\n'
        f'[tiers.base]\nvendor = "{base_vendor}"\nmodel = "{base}"\n\n'
        f'[tiers.strong]\nvendor = "{strong_vendor}"\nmodel = "{strong}"\n\n'
        f"{tables}"
    )


def _openrouter_toml() -> str:
    """A file whose bound tiers both select the one vendor that reports a charge."""
    return config_toml(
        base_vendor="openrouter",
        base="anthropic/claude-sonnet-4.6",
        strong_vendor="openrouter",
        strong="anthropic/claude-opus-4.7",
    )


@pytest.fixture
def config_path(tmp_path):
    def write(text):
        path = tmp_path / "model_tiers.toml"
        path.write_text(text)
        return path

    return write


class TestNodeInventory:
    def test_llm_nodes_are_the_service_nodes_plus_three_keys_per_framework(self):
        """The four shared nodes and read_image, then each package's own three.

        Six ``analyze/<category>`` keys collapsed to one ``analyze/<framework>``
        in v5: a lane is a framework's internal fact, and every lane runs the
        same judgement on the same tier. What is per framework is the triple,
        because an operator may point one package's critic at a different vendor
        from another's.
        """
        assert LLM_NODES[:5] == (
            "extract",
            "repair",
            "assert",
            "capabilities",
            "read_image",
        )
        assert FRAMEWORK_NODES == (
            "analyze/asvs",
            "critic/asvs",
            "recritic/asvs",
            "analyze/stride",
            "critic/stride",
            "recritic/stride",
        )
        assert LLM_NODES[5:] == FRAMEWORK_NODES

    def test_every_framework_the_build_can_spell_has_its_three_nodes(self):
        """``LLM_NODES`` derives from ``FrameworkName``, which names what this
        build can spell rather than what an install runs, so each framework has
        its three nodes in the code whatever the install carries."""
        assert {name.split("/", 1)[1] for name in FRAMEWORK_NODES} == set(
            FRAMEWORK_NAMES
        )

    def test_the_tiers_are_named_on_a_capability_axis(self):
        # Not flash/pro: those are one vendor's product names and would be an
        # active lie under a Claude or GPT model string. A critic that must sit
        # off the model it checks is an override, not a third tier.
        assert TIER_NAMES == ("base", "strong")


class TestRepoConfig:
    """What ships, and what it deliberately does not ship.

    The selection is empty on purpose: "no privileged default" is meant to be
    true of the shipped values, not only of the mechanism. These are the tests
    that would fail if a vendor crept back into the file.
    """

    SELECTED: ClassVar[dict[str, str]] = {
        "KATRA_MODEL_BASE_VENDOR": "openai",
        "KATRA_MODEL_BASE_MODEL": "gpt-4.1-mini",
        "KATRA_MODEL_STRONG_VENDOR": "anthropic",
        "KATRA_MODEL_STRONG_MODEL": "claude-opus-5",
    }

    def test_shipped_config_selects_no_vendor(self):
        """The shipped config raises :class:`NoVendorSelected`: the state of a
        new install, which the web app reads by its type."""
        with pytest.raises(NoVendorSelected, match="no vendor selected") as excinfo:
            load_model_tiers(REPO_CONFIG, env={})

        message = str(excinfo.value)
        assert "base" in message and "strong" in message
        # The error is the onboarding instruction, so it has to name every
        # vendor available and both places a selection can be made.
        for vendor in VENDOR_NAMES:
            assert vendor in message
        assert "KATRA_MODEL_BASE_VENDOR" in message
        assert "docs/First-Run.md" in message

    def test_a_tier_every_node_overrides_needs_no_selection(self):
        """A tier whose every node has an override runs nothing, so
        ``build_tier_adapters`` binds no adapter for it and it needs no pair."""
        tables = "".join(
            f'\n[nodes."{node}"]\nvendor = "anthropic"\nmodel = "{CRITIC}"\n'
            for node in BASE_NODES
        )
        path = self.written(REPO_CONFIG.read_text(encoding="utf-8") + tables)
        selected = {key: v for key, v in self.SELECTED.items() if "BASE" not in key}

        config = load_model_tiers(path, env=selected)

        assert config.bound_tiers == {"strong"}
        assert "base" not in config.tiers

    def test_a_tier_a_node_uses_is_still_required(self):
        selected = {key: v for key, v in self.SELECTED.items() if "BASE" not in key}

        with pytest.raises(NoVendorSelected, match="no vendor selected") as excinfo:
            load_model_tiers(REPO_CONFIG, env=selected)

        assert "base" in str(excinfo.value)

    def written(self, text: str) -> Path:
        directory = Path(tempfile.mkdtemp())
        path = directory / "model_tiers.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_shipped_config_names_no_vendor_anywhere_uncommented(self):
        """A commented example is guidance; an uncommented one is a default."""
        live = [
            line
            for line in REPO_CONFIG.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        assert not [line for line in live if "vendor" in line or "model =" in line]

    def test_shipped_config_has_no_override(self):
        config = load_model_tiers(REPO_CONFIG, env=self.SELECTED)
        assert config.nodes == {}

    def test_shipped_config_tier_assignment(self):
        config = load_model_tiers(REPO_CONFIG, env=self.SELECTED)
        for node in BASE_NODES:
            assert config.binding_of(node) == "base"
        for node in FRAMEWORK_NODES:
            assert config.binding_of(node) == "strong"

    def test_the_shipped_review_is_shared_and_says_so(self):
        # No critic override ships. That is the cheaper default and the honest
        # one: the policy states it rather than leaving a reader to work it out.
        config = load_model_tiers(REPO_CONFIG, env=self.SELECTED)
        assert config.review_independence == "shared"
        assert config.independence_breaches() == []


class TestResolution:
    def test_resolve_model_returns_a_vendor_model_pair(self, config_path):
        config = load_model_tiers(config_path(config_toml()), env={})
        assert config.resolve_model("extract") == TierSelection(
            vendor=VENDOR, model=BASE
        )
        assert config.resolve_model("critic/stride").model == STRONG

    def test_the_route_joins_the_vendor_prefix_to_the_model(self, config_path):
        config = load_model_tiers(config_path(config_toml()), env={})
        assert config.resolve_model("extract").route == "vertex_ai/gemini-2.5-flash"

    def test_the_two_tiers_may_run_different_vendors_at_once(self, config_path):
        text = config_toml(strong_vendor="anthropic", strong="claude-opus-5")
        config = load_model_tiers(config_path(text), env={})
        assert config.resolve_model("extract").vendor == "vertex"
        assert config.resolve_model("critic/stride").vendor == "anthropic"

    def test_resolve_model_unknown_node_raises(self, config_path):
        config = load_model_tiers(config_path(config_toml()), env={})
        with pytest.raises(ModelConfigError, match="unknown LLM node"):
            config.resolve_model("assemble")


class TestBindings:
    """Every node runs on a binding: its tier, or its own override key."""

    def test_each_node_runs_on_its_tier_with_no_override(self, config_path):
        config = load_model_tiers(config_path(config_toml()), env={})
        for node in LLM_NODES:
            assert config.binding_of(node) == NODE_TIERS[node]
            assert config.selection_for(config.binding_of(node)) == (
                config.resolve_model(node)
            )

    def test_the_bindings_are_the_bound_tiers_then_the_overrides(self, config_path):
        text = config_toml(
            overrides={
                "critic/stride": (CRITIC_VENDOR, CRITIC),
                "assert": (CRITIC_VENDOR, CRITIC),
            }
        )
        config = load_model_tiers(config_path(text), env={})
        assert config.bindings == ("base", "strong", "assert", "critic/stride")

    def test_an_override_changes_that_node_only(self, config_path):
        text = config_toml(overrides={"analyze/asvs": (CRITIC_VENDOR, CRITIC)})
        config = load_model_tiers(config_path(text), env={})
        assert config.binding_of("analyze/asvs") == "analyze/asvs"
        assert config.resolve_model("analyze/asvs").vendor == CRITIC_VENDOR
        others = [node for node in LLM_NODES if node != "analyze/asvs"]
        assert all(config.binding_of(node) == NODE_TIERS[node] for node in others)

    @pytest.mark.parametrize("framework", FRAMEWORK_NAMES)
    def test_a_critic_override_also_moves_its_recritic(self, config_path, framework):
        critic = f"critic/{framework}"
        text = config_toml(overrides={critic: (CRITIC_VENDOR, CRITIC)})
        config = load_model_tiers(config_path(text), env={})
        assert config.binding_of(f"recritic/{framework}") == critic
        assert config.resolve_model(f"recritic/{framework}") == TierSelection(
            vendor=CRITIC_VENDOR, model=CRITIC
        )

    @pytest.mark.parametrize("binding", ["critic/stride", "eval/judge", ""])
    def test_a_binding_with_no_selection_is_refused(self, config_path, binding):
        config = load_model_tiers(config_path(config_toml()), env={})
        with pytest.raises(ModelConfigError, match="no model selection for binding"):
            config.selection_for(binding)


class TestTheOverrideShape:
    """The loader refuses the node -> tier map and a review tier by name."""

    def test_a_tier_name_under_nodes_names_the_override_shape(self, config_path):
        text = config_toml() + '[nodes]\nextract = "base"\n'
        with pytest.raises(ModelConfigError, match="holds tier names") as excinfo:
            load_model_tiers(config_path(text), env={})
        assert '[nodes."<node>"]' in str(excinfo.value)

    def test_a_review_tier_names_the_critic_override(self, config_path):
        text = config_toml() + '[tiers.review]\nvendor = "vertex"\nmodel = "x"\n'
        with pytest.raises(ModelConfigError, match="not a tier") as excinfo:
            load_model_tiers(config_path(text), env={})
        assert '[nodes."critic/<framework>"]' in str(excinfo.value)

    def test_the_old_file_gets_the_shape_message_and_not_only_its_version(
        self, config_path
    ):
        old = config_toml(version=9) + '[nodes]\n"critic/stride" = "strong"\n'
        with pytest.raises(ModelConfigError, match="holds tier names") as excinfo:
            load_model_tiers(config_path(old), env={})
        assert f"version = {SUPPORTED_VERSION}" in str(excinfo.value)

    def test_a_review_variable_names_the_critic_override(self, config_path):
        env = {"KATRA_MODEL_REVIEW_VENDOR": "vertex"}
        with pytest.raises(ModelConfigError, match="review tier is not in"):
            load_model_tiers(config_path(config_toml()), env=env)

    @pytest.mark.parametrize("framework", FRAMEWORK_NAMES)
    def test_a_recritic_takes_no_override(self, config_path, framework):
        text = config_toml(overrides={f"recritic/{framework}": (VENDOR, STRONG)})
        with pytest.raises(ModelConfigError, match="re-ask runs on its critic"):
            load_model_tiers(config_path(text), env={})

    @pytest.mark.parametrize("node", ["assemble", "review", "critic"])
    def test_a_key_of_no_llm_node_is_refused(self, config_path, node):
        text = config_toml(overrides={node: (VENDOR, STRONG)})
        with pytest.raises(ModelConfigError, match="no LLM node has this key"):
            load_model_tiers(config_path(text), env={})

    def test_an_override_model_is_pin_checked(self, config_path):
        text = config_toml(overrides={"extract": (VENDOR, "gemini-latest")})
        with pytest.raises(ModelConfigError, match="extract"):
            load_model_tiers(config_path(text), env={})


class TestEnvOverrides:
    def test_model_alone_overrides_one_tier_only(self, config_path):
        # The real ops case: retune a tier's model on a deployed revision.
        _, model_var = env_vars_for("strong")
        config = load_model_tiers(
            config_path(config_toml()), env={model_var: "gemini-3.0-pro"}
        )
        assert config.resolve_model("critic/stride").model == "gemini-3.0-pro"
        assert config.resolve_model("extract").model == BASE

    def test_vendor_and_model_together_switch_vendor(self, config_path):
        vendor_var, model_var = env_vars_for("base")
        env = {vendor_var: "anthropic", model_var: "claude-opus-5"}
        config = load_model_tiers(config_path(config_toml()), env=env)
        assert config.resolve_model("extract").route == ("anthropic/claude-opus-5")

    def test_the_path_variable_can_actually_be_set(self, config_path):
        """``KATRA_TIERS_FILE`` points the loader at a valid file and is read.

        Named against a *valid* file on purpose: a nonexistent path fails the
        read before the override check, so it would pass for the wrong reason.
        """
        path = config_path(config_toml())
        config = load_model_tiers(path, env={"KATRA_TIERS_FILE": str(path)})

        assert config.resolve_model("extract").model == BASE

    def test_vendor_without_model_is_a_build_time_error(self, config_path):
        # The one half-set case nothing downstream catches: anthropic +
        # gemini-2.5-pro passes the denylist and passes the sampling gate, so it
        # would die on node one of a paid-for job instead.
        vendor_var, _ = env_vars_for("base")
        with pytest.raises(ModelConfigError, match="is set without"):
            load_model_tiers(config_path(config_toml()), env={vendor_var: "anthropic"})

    def test_an_unrecognised_override_is_rejected_not_ignored(self, config_path):
        # Any KATRA_MODEL_* name outside the four the loader knows: silently
        # ignoring one would leave the tier quietly running the file's model.
        with pytest.raises(ModelConfigError, match="unrecognised model override"):
            load_model_tiers(
                config_path(config_toml()), env={"KATRA_MODEL_FLASH": BASE}
            )

    def test_env_alias_rejected(self, config_path):
        _, model_var = env_vars_for("base")
        with pytest.raises(ModelConfigError, match="latest"):
            load_model_tiers(
                config_path(config_toml()), env={model_var: "gemini-2.5-flash-latest"}
            )

    def test_env_preview_build_rejected(self, config_path):
        _, model_var = env_vars_for("strong")
        with pytest.raises(ModelConfigError, match="pre-GA"):
            load_model_tiers(
                config_path(config_toml()),
                env={model_var: "gemini-2.5-pro-preview-06-05"},
            )

    def test_env_batch_variant_rejected(self, config_path):
        _, model_var = env_vars_for("strong")
        with pytest.raises(ModelConfigError, match="batch API"):
            load_model_tiers(
                config_path(config_toml()), env={model_var: "gemini-2.5-pro:batch"}
            )

    def test_env_set_but_empty_rejected(self, config_path):
        _, model_var = env_vars_for("base")
        with pytest.raises(ModelConfigError, match="set but empty"):
            load_model_tiers(config_path(config_toml()), env={model_var: "  "})

    def test_env_var_names(self):
        assert env_vars_for("base") == (
            "KATRA_MODEL_BASE_VENDOR",
            "KATRA_MODEL_BASE_MODEL",
        )
        assert env_vars_for("strong") == (
            "KATRA_MODEL_STRONG_VENDOR",
            "KATRA_MODEL_STRONG_MODEL",
        )


class TestNodeVariables:
    """The variable pair of a node override and the review independence
    variable, folded as a tier pair is (ADR 0170)."""

    CRITIC_ENV: ClassVar[dict[str, str]] = dict(
        zip(node_env_vars_for("critic/stride"), (CRITIC_VENDOR, CRITIC), strict=True)
    )

    def test_a_variable_pair_sets_an_override_that_the_re_ask_follows(
        self, config_path
    ):
        config = load_model_tiers(config_path(config_toml()), env=self.CRITIC_ENV)

        assert config.nodes == {
            "critic/stride": TierSelection(vendor=CRITIC_VENDOR, model=CRITIC)
        }
        assert config.binding_of("recritic/stride") == "critic/stride"
        assert config.resolve_model("critic/asvs").model == STRONG

    def test_a_vendor_with_no_model_is_refused(self, config_path):
        vendor_var, model_var = node_env_vars_for("critic/stride")
        with pytest.raises(
            ModelConfigError, match=f"{vendor_var} is set without {model_var}"
        ):
            load_model_tiers(
                config_path(config_toml()), env={vendor_var: CRITIC_VENDOR}
            )

    def test_a_model_alone_needs_the_vendor_of_a_file_override(self, config_path):
        _, model_var = node_env_vars_for("critic/stride")
        alone = {model_var: CRITIC}
        with pytest.raises(ModelConfigError, match=r"nodes\.critic/stride\.vendor"):
            load_model_tiers(config_path(config_toml()), env=alone)
        text = config_toml(
            overrides={"critic/stride": (CRITIC_VENDOR, "claude-sonnet-5")}
        )
        config = load_model_tiers(config_path(text), env=alone)
        assert config.nodes["critic/stride"].model == CRITIC

    def test_review_independence_comes_from_its_variable(self, config_path):
        env = {REVIEW_INDEPENDENCE_VAR: "distinct_source_vendor", **self.CRITIC_ENV}
        env |= dict(
            zip(node_env_vars_for("critic/asvs"), (CRITIC_VENDOR, CRITIC), strict=True)
        )

        config = load_model_tiers(config_path(config_toml()), env=env)

        assert config.review_independence == "distinct_source_vendor"

    def test_a_policy_outside_the_closed_set_is_refused(self, config_path):
        with pytest.raises(ModelConfigError, match="review_independence"):
            load_model_tiers(
                config_path(config_toml()), env={REVIEW_INDEPENDENCE_VAR: "strict"}
            )

    def test_a_breach_from_a_variable_is_an_independence_breach(self, config_path):
        env = {REVIEW_INDEPENDENCE_VAR: "distinct_model", **self.CRITIC_ENV}
        with pytest.raises(IndependenceBreach) as refused:
            load_model_tiers(config_path(config_toml()), env=env)
        message = str(refused.value)
        assert "analyze/asvs and critic/asvs are not independent" in message
        assert "critic/stride are not independent" not in message
        assert " and ".join(node_env_vars_for("critic/asvs")) in message

    def test_a_breach_beside_another_problem_is_a_plain_error(self, config_path):
        text = config_toml(independence="distinct_model")
        text += '[upstreams]\nvertex = ["google"]\n'
        with pytest.raises(ModelConfigError) as refused:
            load_model_tiers(config_path(text), env={})
        assert not isinstance(refused.value, IndependenceBreach)
        assert "are not independent" in str(refused.value)
        assert "upstreams.vertex is set" in str(refused.value)

    def test_another_load_error_is_no_independence_breach(self, config_path):
        with pytest.raises(ModelConfigError) as refused:
            load_model_tiers(config_path(config_toml(strong="gemini-latest")), env={})
        assert not isinstance(refused.value, IndependenceBreach)

    def test_the_process_wins_then_the_page_row_then_the_file(self, config_path):
        vendor_var, model_var = node_env_vars_for("critic/stride")
        text = config_toml(
            overrides={
                "critic/stride": ("openai", "gpt-4.1"),
                "critic/asvs": (CRITIC_VENDOR, CRITIC),
            },
            independence="shared",
        )
        path = config_path(text)
        rows = {
            vendor_var: CRITIC_VENDOR,
            model_var: "claude-sonnet-5",
            REVIEW_INDEPENDENCE_VAR: "distinct_model",
        }
        process = {model_var: CRITIC, REVIEW_INDEPENDENCE_VAR: "distinct_source_vendor"}

        on_file = load_model_tiers(path, settings_env({}, {}, {}))
        on_rows = load_model_tiers(path, settings_env({}, rows, {}))
        on_both = load_model_tiers(path, settings_env(process, rows, {}))

        assert (on_file.nodes["critic/stride"].model, on_file.review_independence) == (
            "gpt-4.1",
            "shared",
        )
        assert on_rows.nodes["critic/stride"] == TierSelection(
            vendor=CRITIC_VENDOR, model="claude-sonnet-5"
        )
        assert on_rows.review_independence == "distinct_model"
        assert on_both.nodes["critic/stride"].model == CRITIC
        assert on_both.review_independence == "distinct_source_vendor"

    def test_each_node_but_a_re_ask_and_a_lane_has_its_own_pair(self):
        re_asks = {tier_key("recritic", name) for name in FRAMEWORK_NAMES}
        assert set(VARIABLE_OVERRIDE_NODES) == set(LLM_NODES) - re_asks
        pairs = [
            var for node in VARIABLE_OVERRIDE_NODES for var in node_env_vars_for(node)
        ]
        assert len(set(pairs)) == len(pairs)
        assert set(pairs) <= set(model_variables())
        assert node_env_vars_for("critic/stride") == (
            "KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR",
            "KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL",
        )
        assert REVIEW_INDEPENDENCE_VAR in model_variables()

    def test_a_lane_key_has_no_variable(self, config_path):
        lane = node_env_vars_for(lane_key("stride", "spoofing"))[0]
        with pytest.raises(ModelConfigError, match="unrecognised model override"):
            load_model_tiers(config_path(config_toml()), env={lane: VENDOR})


class TestPinValidation:
    """ "Pinned" is per-family: a denylist, plus a shape where one is published.

    The denylist half stays deliberately weak, and the guarantee lives on the
    served-build readback rather than here: an allow list of numbered builds
    breaks when a vendor retires a build, and that risk runs against three
    catalogs. Claude's half is a *shape*, not a list of builds, so a model
    released tomorrow already satisfies it.
    """

    @pytest.mark.parametrize("value", [" gemini-2.5-pro", ""])
    def test_a_non_identifier_is_rejected(self, value):
        with pytest.raises(ModelConfigError):
            validate_model_string(value, "vertex", source="tiers.strong.model")

    @pytest.mark.parametrize(
        "value", ["gemini 2.5-pro", "gemini-*", "gemini~2.5", "g" * 129]
    )
    def test_a_name_outside_the_charset_stops_the_load(self, config_path, value):
        with pytest.raises(ModelConfigError, match="is not a model identifier"):
            load_model_tiers(config_path(config_toml(strong=value)), env={})

    def test_the_registrys_refusal_arrives_as_a_config_error(self):
        """What this seam adds over ``Vendor.validate_model`` is the type.

        Which identifiers float is asserted once, in
        ``test_vendors.py::TestPinnedFormRule``. Restating that table here
        would give one rule a second reader that agrees with it by copying.
        """
        with pytest.raises(ModelConfigError, match="latest"):
            validate_model_string(
                "gemini-2.5-pro-latest", "vertex", source="tiers.strong.model"
            )

    @pytest.mark.parametrize("value", ["gemini-2.5-pro", "gemini-2.5-flash"])
    def test_bare_stable_gemini_accepted(self, value):
        # Gemini 2.5+ ships no numbered stable builds, so the bare name is the
        # most specific identifier that exists.
        assert validate_model_string(value, "vertex", source="t") == value

    @pytest.mark.parametrize("vendor", ["anthropic", "vertex"])
    def test_the_dateless_claude_id_is_the_pinned_form(self, vendor):
        # Both vendors that serve Claude spell 4.6-and-later identically, and
        # the dateless ID is the snapshot rather than a pointer at one.
        assert (
            validate_model_string("claude-opus-5", vendor, source="t")
            == "claude-opus-5"
        )

    @pytest.mark.parametrize("vendor", ["anthropic", "vertex"])
    def test_the_pre_generation_dated_forms_are_rejected(self, vendor):
        for value in ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5@20250929"):
            with pytest.raises(ModelConfigError, match="not pinned"):
                validate_model_string(value, vendor, source="t")

    def test_an_older_generation_in_the_pinned_form_is_accepted(self):
        # Well-formed and of an older generation. The rule reads the identifier's shape,
        # never its version, so which model is worth running stays the deployment's
        # call.
        assert (
            validate_model_string("claude-haiku-4-5", "anthropic", source="t")
            == "claude-haiku-4-5"
        )

    def test_the_vertex_rule_branches_on_model_family(self):
        # One vendor entry, two families: vertex_ai/ is not one provider. The
        # dated Claude is the case that proves the branch — under the
        # catch-all it would pass, since it is neither an alias nor pre-GA.
        assert validate_model_string("gemini-2.5-pro", "vertex", source="t")
        with pytest.raises(ModelConfigError, match="not pinned"):
            validate_model_string("claude-sonnet-4-5-20250929", "vertex", source="t")

    def test_openai_has_no_canonical_form_to_require(self):
        # The o-series ships none at all, so only the shared denylist applies.
        assert validate_model_string("o3", "openai", source="t") == "o3"

    def test_unknown_vendor_rejected(self):
        with pytest.raises(ModelConfigError, match="unknown vendor"):
            validate_model_string("whatever", "cohere", source="t")

    def test_alias_in_file_rejected(self, config_path):
        path = config_path(config_toml(strong="gemini-2.5-pro-latest"))
        with pytest.raises(ModelConfigError, match="latest"):
            load_model_tiers(path, env={})


class TestDeclaredChargeMode:
    """A deployment declares an arrangement only where the vendor reports a charge.

    The same shape as the credential rule below, and it exists for a different
    hazard: a figure recorded under the wrong arrangement is not a refusal to
    start but a number on the record that reads as a cost and covers a
    twentieth of one. Both halves read ``Vendor.charge_modes``, so the rule
    follows the registry.
    """

    def test_a_vendor_that_reports_no_charge_needs_no_declaration(self, config_path):
        tiers = load_model_tiers(config_path(config_toml()), env={})
        assert tiers.charges == {}
        assert tiers.charge_mode("vertex") is None

    def test_declaring_an_arrangement_for_such_a_vendor_is_an_error(self, config_path):
        """There is no figure to describe, so the key describes nothing."""
        path = config_path(config_toml() + '\n[charges]\nvertex = "direct"\n')
        with pytest.raises(ModelConfigError, match="states no charge"):
            load_model_tiers(path, env={})

    def test_a_selected_reporting_vendor_must_declare_one(self, config_path):
        """The state that would record a fee as though it were a cost."""
        path = config_path(_openrouter_toml())
        with pytest.raises(ModelConfigError, match="charges.openrouter"):
            load_model_tiers(path, env={})

    @pytest.mark.parametrize("mode", list(ChargeMode))
    def test_the_file_declares_the_arrangement(self, config_path, mode):
        path = config_path(
            _openrouter_toml() + f'\n[charges]\nopenrouter = "{mode.value}"\n'
        )
        assert load_model_tiers(path, env={}).charge_mode("openrouter") is mode

    def test_the_environment_declares_the_arrangement(self, config_path):
        tiers = load_model_tiers(
            config_path(config_toml()),
            env={
                "KATRA_MODEL_BASE_VENDOR": "openrouter",
                "KATRA_MODEL_BASE_MODEL": "anthropic/claude-sonnet-4.6",
                "KATRA_MODEL_CHARGES_OPENROUTER": "direct",
            },
        )
        assert tiers.charge_mode("openrouter") is ChargeMode.DIRECT

    def test_an_empty_environment_declaration_is_an_error(self, config_path):
        with pytest.raises(ModelConfigError, match="set but empty"):
            load_model_tiers(
                config_path(config_toml()),
                env={"KATRA_MODEL_CHARGES_OPENROUTER": "  "},
            )

    def test_an_unknown_arrangement_is_an_error(self, config_path):
        path = config_path(_openrouter_toml() + '\n[charges]\nopenrouter = "free"\n')
        with pytest.raises(ModelConfigError):
            load_model_tiers(path, env={})

    def test_declaring_an_arrangement_for_a_vendor_with_one_is_an_error(
        self, config_path, monkeypatch
    ):
        """A vendor that reports a charge and offers no choice.

        No row in the registry is that shape today, so the registry entry is
        substituted to make one. The branch is not hypothetical: a gateway that
        issues its own keys and nothing else is an ordinary row to add, and
        without this the rule would accept a key that states what the registry
        already knows and can later contradict.
        """
        entry = vendor_for("openrouter")
        one_arrangement = dataclasses.replace(
            entry, charges={ChargeMode.DIRECT: entry.charges[ChargeMode.DIRECT]}
        )
        monkeypatch.setitem(VENDORS, "openrouter", one_arrangement)
        path = config_path(_openrouter_toml() + '\n[charges]\nopenrouter = "direct"\n')
        with pytest.raises(ModelConfigError, match="nothing to choose"):
            load_model_tiers(path, env={})

    def test_a_reporting_vendor_nobody_selects_needs_no_declaration(self, config_path):
        """Adding a row that reports a charge cannot break an existing file."""
        tiers = load_model_tiers(config_path(config_toml()), env={})
        assert "openrouter" not in tiers.charges

    def test_the_declaration_decides_whether_a_figure_is_recorded(self, config_path):
        """The rule's whole consequence, read through its one reader.

        Both arrangements load. They differ in what the deployment then records,
        which is what the declaration is for.
        """
        vendor = vendor_for("openrouter")
        for mode, recorded in (
            (ChargeMode.DIRECT, True),
            (ChargeMode.OWN_UPSTREAM_KEY, False),
        ):
            path = config_path(
                _openrouter_toml() + f'\n[charges]\nopenrouter = "{mode.value}"\n'
            )
            tiers = load_model_tiers(path, env={})
            assert (
                records_reported_charge(vendor, tiers.charge_mode("openrouter"))
                is recorded
            )


class TestDeclaredUpstreams:
    """A deployment may pin which upstreams a gateway request reaches.

    Optional where the credential and charge tables are required: an analysis
    is an analysis whichever upstream answers, and what a pin gives is a
    Baseline. Both halves read ``Vendor.upstream_pin``, so the rule follows the
    registry.
    """

    CHARGES = '\n[charges]\nopenrouter = "direct"\n'

    def test_no_declaration_pins_nothing(self, config_path):
        tiers = load_model_tiers(config_path(_openrouter_toml() + self.CHARGES), env={})
        assert tiers.upstreams == {}
        assert tiers.upstreams_for("openrouter") == ()

    def test_the_file_declares_the_upstreams(self, config_path):
        path = config_path(
            _openrouter_toml()
            + self.CHARGES
            + '\n[upstreams]\nopenrouter = ["openai"]\n'
        )
        assert load_model_tiers(path, env={}).upstreams_for("openrouter") == ("openai",)

    def test_the_environment_declares_them_as_a_comma_separated_list(self, config_path):
        tiers = load_model_tiers(
            config_path(config_toml()),
            env={
                "KATRA_MODEL_BASE_VENDOR": "openrouter",
                "KATRA_MODEL_BASE_MODEL": "anthropic/claude-sonnet-4.6",
                "KATRA_MODEL_CHARGES_OPENROUTER": "direct",
                "KATRA_MODEL_UPSTREAMS_OPENROUTER": "openai/flex, azure",
            },
        )
        assert tiers.upstreams_for("openrouter") == ("openai/flex", "azure")

    def test_an_empty_environment_declaration_is_an_error(self, config_path):
        with pytest.raises(ModelConfigError, match="set but empty"):
            load_model_tiers(
                config_path(config_toml()),
                env={"KATRA_MODEL_UPSTREAMS_OPENROUTER": " "},
            )

    def test_an_empty_list_is_an_error(self, config_path):
        path = config_path(
            _openrouter_toml() + self.CHARGES + "\n[upstreams]\nopenrouter = []\n"
        )
        with pytest.raises(ModelConfigError, match="names no upstream"):
            load_model_tiers(path, env={})

    @pytest.mark.parametrize("bad", ["OpenAI", "openai/", "a b", "openai/flex/x"])
    def test_a_string_that_is_not_a_slug_is_an_error(self, config_path, bad):
        path = config_path(
            _openrouter_toml()
            + self.CHARGES
            + f'\n[upstreams]\nopenrouter = ["{bad}"]\n'
        )
        with pytest.raises(ModelConfigError, match="not a provider slug"):
            load_model_tiers(path, env={})

    @pytest.mark.parametrize(
        "name", [name for name, v in VENDORS.items() if v.upstream_pin is None]
    )
    def test_pinning_a_vendor_with_nothing_to_pin_is_an_error(self, config_path, name):
        path = config_path(config_toml() + f'\n[upstreams]\n{name} = ["openai"]\n')
        with pytest.raises(ModelConfigError, match="no upstream to pin"):
            load_model_tiers(path, env={})

    def test_every_vendor_that_can_be_pinned_routes_to_more_than_one_provider(self):
        """The two registry answers are one fact seen from two sides."""
        for name, vendor in VENDORS.items():
            assert (vendor.upstream_pin is not None) == (
                not vendor.routes_to_one_provider
            ), name


class TestDeclaredCredentialMode:
    """A deployment declares a mode only where the vendor gives it a choice.

    Both rules read ``Vendor.credential_modes``, so they follow the registry
    rather than a second copy of it. The shipped table is empty because no shipped
    file selects a vendor at all; a deployment that selects a vendor with a
    choice fills it, from the file or from the environment.
    """

    def test_a_single_mode_vendor_needs_no_declaration(self, config_path):
        tiers = load_model_tiers(config_path(config_toml()), env={})
        assert tiers.credentials == {}
        assert tiers.credential_mode("vertex") is CredentialMode.IAM

    def test_the_mode_comes_from_the_registry_not_from_a_default(self):
        # Not "whatever the first vendor uses": each one answers for itself.
        assert vendor_for("anthropic").sole_credential_mode is CredentialMode.API_KEY
        assert vendor_for("vertex").sole_credential_mode is CredentialMode.IAM

    def test_declaring_a_mode_for_a_single_mode_vendor_is_an_error(self, config_path):
        """It is not a choice, so stating it can only go stale.

        A file that names a mode the registry has since replaced would otherwise
        keep asserting it, and the loader would keep accepting it.
        """
        path = config_path(config_toml() + '\n[credentials]\nvertex = "iam"\n')
        with pytest.raises(ModelConfigError, match="nothing to choose"):
            load_model_tiers(path, env={})

    def test_a_mode_the_vendor_does_not_allow_is_an_error(self, config_path):
        path = config_path(config_toml() + '\n[credentials]\nvertex = "api_key"\n')
        with pytest.raises(ModelConfigError):
            load_model_tiers(path, env={})

    def test_an_unknown_mode_is_an_error(self, config_path):
        path = config_path(config_toml() + '\n[credentials]\nvertex = "sudo"\n')
        with pytest.raises(ModelConfigError):
            load_model_tiers(path, env={})

    def test_an_unknown_vendor_is_an_error(self, config_path):
        path = config_path(config_toml() + '\n[credentials]\ncohere = "api_key"\n')
        with pytest.raises(ModelConfigError):
            load_model_tiers(path, env={})

    def test_a_selected_multi_mode_vendor_must_declare_one(self, config_path):
        """The half a single-mode registry could never exercise.

        A vendor with a choice and no declaration is the state that would let a
        build authenticate under a mode nobody chose, so it is a load error
        naming the key to add.
        """
        path = config_path(
            config_toml(
                base_vendor="bedrock",
                base="anthropic.claude-sonnet-4-6",
                strong_vendor="bedrock",
                strong="anthropic.claude-opus-5",
            )
        )
        with pytest.raises(ModelConfigError, match="credentials.bedrock"):
            load_model_tiers(path, env={})

    def test_the_missing_mode_message_names_the_tier_and_the_setting(self, config_path):
        path = config_path(
            config_toml(
                base_vendor="bedrock",
                base="anthropic.claude-sonnet-4-6",
            )
        )
        with pytest.raises(ModelConfigError) as refused:
            load_model_tiers(path, env={})
        message = str(refused.value)
        assert "selected by: base)" in message
        assert "KATRA_MODEL_CREDENTIALS_BEDROCK" in message
        assert "input_value" not in message

    def test_a_multi_mode_vendor_nobody_selects_needs_no_declaration(self, config_path):
        """A vendor no tier calls needs no identity.

        The rule is scoped to what a deployment actually runs, so adding a
        vendor row cannot make every existing config file fail to load.
        """
        tiers = load_model_tiers(config_path(config_toml()), env={})
        assert "bedrock" not in tiers.credentials

    @pytest.mark.parametrize("mode", [CredentialMode.API_KEY, CredentialMode.IAM])
    def test_the_file_declares_the_mode(self, config_path, mode):
        path = config_path(
            config_toml(
                base_vendor="bedrock",
                base="anthropic.claude-sonnet-4-6",
                strong_vendor="bedrock",
                strong="anthropic.claude-opus-5",
            )
            + f'\n[credentials]\nbedrock = "{mode.value}"\n'
        )
        assert load_model_tiers(path, env={}).credential_mode("bedrock") is mode

    def test_the_environment_declares_the_mode(self, config_path):
        """A deployment configured entirely by environment can select this vendor.

        Every other half of a selection already moves that way. A mode that
        moved only in the file would mean rebuilding an image to run a vendor
        it already carries.
        """
        tiers = load_model_tiers(
            config_path(config_toml()),
            env={
                "KATRA_MODEL_BASE_VENDOR": "bedrock",
                "KATRA_MODEL_BASE_MODEL": "anthropic.claude-sonnet-4-6",
                "KATRA_MODEL_CREDENTIALS_BEDROCK": "iam",
            },
        )
        assert tiers.credential_mode("bedrock") is CredentialMode.IAM

    def test_an_unbound_tiers_vendor_needs_no_declaration(self, config_path):
        """A vendor no adapter is built for needs no identity.

        Every ``base`` node runs on an override here, so a ``base`` tier naming
        Bedrock needs no credential, no SDK and no declaration, and the loader
        starts without one.

        Both readers are :attr:`ModelTierConfig.bound_vendors`, so the loader
        cannot demand what the build does not need.
        """
        overrides = {node: (VENDOR, STRONG) for node in BASE_NODES}
        tiers = load_model_tiers(
            config_path(
                config_toml(
                    base_vendor="bedrock",
                    base="anthropic.claude-opus-5",
                    overrides=overrides,
                )
            ),
            env={},
        )

        assert "bedrock" not in tiers.bound_vendors
        assert tiers.bound_tiers == frozenset({"strong"})

    def test_an_overrides_vendor_must_declare(self, config_path):
        """An override's vendor is called, so it declares a mode like a tier's."""
        overrides = {"critic/stride": ("bedrock", "anthropic.claude-opus-5")}
        with pytest.raises(ModelConfigError, match="credentials.bedrock") as refused:
            load_model_tiers(config_path(config_toml(overrides=overrides)), env={})
        assert "selected by: critic/stride)" in str(refused.value)

    @pytest.mark.parametrize(
        "overridden",
        [
            (),
            ("extract",),
            ("critic/stride",),
            BASE_NODES,
            FRAMEWORK_NODES[:2] + FRAMEWORK_NODES[3:5],
        ],
    )
    def test_the_raw_reader_names_the_tiers_the_config_binds(
        self, config_path, overridden
    ):
        """``tiers_in_use`` reads the override table before validation, and
        ``bound_tiers`` reads it after, so each table is put to both."""
        overrides = {node: (VENDOR, STRONG) for node in overridden}

        tiers = load_model_tiers(config_path(config_toml(overrides=overrides)), env={})

        assert tiers_in_use(overrides) == tiers.bound_tiers

    def test_the_environment_wins_over_the_file(self, config_path):
        """One rule, and the environment is the later reader of it.

        Same precedence as a tier's own vendor and model override, so an
        operator does not have to remember which keys behave differently.
        """
        path = config_path(
            config_toml(
                base_vendor="bedrock",
                base="anthropic.claude-sonnet-4-6",
                strong_vendor="bedrock",
                strong="anthropic.claude-opus-5",
            )
            + '\n[credentials]\nbedrock = "api_key"\n'
        )
        tiers = load_model_tiers(path, env={"KATRA_MODEL_CREDENTIALS_BEDROCK": "iam"})
        assert tiers.credential_mode("bedrock") is CredentialMode.IAM

    def test_an_environment_declaration_meets_the_same_rules(self, config_path):
        """The loader judges the result, wherever the value arrived from."""
        with pytest.raises(ModelConfigError, match="nothing to choose"):
            load_model_tiers(
                config_path(config_toml()),
                env={"KATRA_MODEL_CREDENTIALS_VERTEX": "iam"},
            )

    def test_an_empty_environment_declaration_is_an_error(self, config_path):
        with pytest.raises(ModelConfigError, match="set but empty"):
            load_model_tiers(
                config_path(config_toml()),
                env={"KATRA_MODEL_CREDENTIALS_BEDROCK": "  "},
            )

    def test_an_unrecognised_credentials_variable_still_raises(self, config_path):
        """The namespace check covers the new keys too.

        A typo'd vendor name would otherwise be ignored while the tier ran
        under a mode nobody declared.
        """
        with pytest.raises(ModelConfigError, match="unrecognised"):
            load_model_tiers(
                config_path(config_toml()),
                env={"KATRA_MODEL_CREDENTIALS_BEDR0CK": "iam"},
            )


class TestFileValidation:
    def test_a_file_on_another_version_fails_closed(self, config_path):
        with pytest.raises(ModelConfigError, match="unsupported version"):
            load_model_tiers(config_path(config_toml(version=2)), env={})

    def test_an_override_table_takes_only_vendor_and_model(self, config_path):
        text = config_toml() + (
            '[nodes."extract"]\nvendor = "vertex"\nmodel = "gemini-2.5-pro"\n'
            'tier = "strong"\n'
        )
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(text), env={})

    def test_unknown_tier_name_rejected(self, config_path):
        text = config_toml() + '[tiers.turbo]\nvendor = "vertex"\nmodel = "x"\n'
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(text), env={})

    def test_unknown_vendor_in_file_rejected(self, config_path):
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(config_toml(base_vendor="cohere")), env={})

    def test_missing_tier_rejected(self, config_path):
        text = config_toml().replace(
            f'[tiers.strong]\nvendor = "{VENDOR}"\nmodel = "{STRONG}"\n', ""
        )
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(text), env={})

    def test_missing_version_rejected(self, config_path):
        text = config_toml().replace(f"version = {SUPPORTED_VERSION}\n", "")
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(text), env={})

    def test_extra_top_level_key_rejected(self, config_path):
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(config_toml() + 'fallback = "auto"\n'), env={})

    def test_extra_tier_key_rejected(self, config_path):
        text = config_toml().replace(
            f'[tiers.base]\nvendor = "{VENDOR}"',
            f'[tiers.base]\napi_key = "sk-nope"\nvendor = "{VENDOR}"',
        )
        # Auth is derived from the vendor, never configured alongside it.
        with pytest.raises(ModelConfigError):
            load_model_tiers(config_path(text), env={})

    def test_invalid_toml_rejected(self, config_path):
        with pytest.raises(ModelConfigError, match="invalid TOML"):
            load_model_tiers(config_path("version = [unclosed"), env={})

    def test_config_is_frozen(self, config_path):
        config = load_model_tiers(config_path(config_toml()), env={})
        with pytest.raises(ValidationError):
            config.version = 2

    def test_os_environ_overrides_apply(self, config_path, monkeypatch):
        monkeypatch.setenv("KATRA_MODEL_STRONG_MODEL", "gemini-3.0-pro")
        config = load_model_tiers(config_path(config_toml()), env=os.environ)
        assert config.resolve_model("critic/stride").model == "gemini-3.0-pro"


def test_direct_construction_validates_completeness():
    with pytest.raises(ValueError, match="tiers missing entries"):
        ModelTierConfig(
            version=SUPPORTED_VERSION,
            tiers={"base": TierSelection(vendor=VENDOR, model=BASE)},
            review_independence="shared",
        )


class TestReviewIndependence:
    """How far a framework's criticism has to sit from its own analysis (#506).

    The point is bounded *correlated* failure, never accuracy: an analysis and a
    critic on one model share that model's blind spots, so the critic improves
    consistency and cannot notice what the model does not know. Nothing here
    claims a second source vendor finds more.
    """

    #: Declared wherever a case selects the vendor that reports a charge, so
    #: these tests fail on the rule they are about rather than on that one.
    CHARGES = '\n[charges]\nopenrouter = "direct"\n'

    def critic_on(
        self,
        independence: str,
        critic_vendor: str = CRITIC_VENDOR,
        critic: str = CRITIC,
        *,
        override: bool = True,
        **kwargs,
    ):
        """A config with an override on every framework's critic, or with
        every critic on ``strong`` where ``override`` is false."""
        overrides = (
            {f"critic/{name}": (critic_vendor, critic) for name in FRAMEWORK_NAMES}
            if override
            else {}
        )
        return config_toml(overrides=overrides, independence=independence, **kwargs)

    def test_shared_admits_a_critic_on_the_analysis_tier(self, config_path):
        config = load_model_tiers(
            config_path(self.critic_on("shared", override=False)), env={}
        )
        assert config.review_independence == "shared"

    @pytest.mark.parametrize(
        "independence", ["distinct_model", "distinct_source_vendor"]
    )
    def test_a_policy_beyond_shared_refuses_a_critic_on_the_analysis_tier(
        self, config_path, independence
    ):
        # Fails closed at load, and names the framework. A deployment that asked
        # for an independent reviewer and did not get one has a configuration to
        # fix, not a run to annotate — annotating it would put the finding in an
        # artifact somebody already paid for.
        with pytest.raises(ModelConfigError, match="critic/stride are not independent"):
            load_model_tiers(
                config_path(self.critic_on(independence, override=False)), env={}
            )

    @pytest.mark.parametrize(
        "independence", ["distinct_model", "distinct_source_vendor"]
    )
    def test_a_critic_override_satisfies_both_policies(self, config_path, independence):
        # The override selects anthropic/claude-opus-5 against strong's
        # vertex/gemini-2.5-pro, so it differs in model and in vendor.
        config = load_model_tiers(config_path(self.critic_on(independence)), env={})
        assert config.independence_breaches() == []
        assert config.resolve_model("critic/stride").vendor == CRITIC_VENDOR

    def test_a_distinct_model_from_one_source_vendor_fails_the_strict_policy(
        self, config_path
    ):
        # The two policies are not the same test. A second model from one
        # source vendor removes a build's blind spots and keeps its maker's, so
        # a deployment that asked for a distinct source vendor must not read as
        # satisfied by it.
        text = self.critic_on(
            "distinct_source_vendor",
            critic_vendor=VENDOR,
            critic="gemini-2.5-flash",
        )
        with pytest.raises(ModelConfigError, match="source vendor 'google'"):
            load_model_tiers(config_path(text), env={})

        relaxed = self.critic_on(
            "distinct_model", critic_vendor=VENDOR, critic="gemini-2.5-flash"
        )
        assert (
            load_model_tiers(config_path(relaxed), env={}).independence_breaches() == []
        )

    def test_an_override_on_the_analysis_pair_is_not_independence(self, config_path):
        # Independence is about the selection, not the binding name. An
        # override configured with strong's own pair is the shared case wearing
        # a second label.
        text = self.critic_on("distinct_model", critic_vendor=VENDOR, critic=STRONG)
        with pytest.raises(IndependenceBreach, match="both run one model") as refused:
            load_model_tiers(config_path(text), env={})
        assert refused.value.breaches == tuple(
            Breach(name, f"analyze/{name}", f"critic/{name}", "model", ANY)
            for name in FRAMEWORK_NAMES
        )

    def test_an_aggregator_critic_passes_when_the_source_vendor_differs(
        self, config_path
    ):
        """The maker of the model decides, not the vendor that serves it."""
        text = self.critic_on(
            "distinct_source_vendor",
            critic_vendor="openrouter",
            critic="anthropic/claude-opus-4.7",
        )
        config = load_model_tiers(config_path(text + self.CHARGES), env={})

        assert config.independence_breaches() == []

    def test_one_source_vendor_through_two_vendors_is_a_breach(self, config_path):
        """Claude on Vertex and Claude through OpenRouter share one maker."""
        text = self.critic_on(
            "distinct_source_vendor",
            strong="claude-opus-5",
            critic_vendor="openrouter",
            critic="anthropic/claude-opus-4.7",
        )
        with pytest.raises(
            IndependenceBreach, match="source vendor 'anthropic'"
        ) as refused:
            load_model_tiers(config_path(text + self.CHARGES), env={})
        assert {breach.shared for breach in refused.value.breaches} == {"source_vendor"}

    def test_an_aggregator_on_the_analysis_side_is_read_by_its_slug(self, config_path):
        text = self.critic_on(
            "distinct_source_vendor",
            base_vendor="openrouter",
            base="anthropic/claude-sonnet-4.6",
            strong_vendor="openrouter",
            strong="openai/gpt-5.6",
            critic_vendor="anthropic",
            critic="claude-opus-5",
        )
        config = load_model_tiers(config_path(text + self.CHARGES), env={})

        assert config.independence_breaches() == []

    def test_a_model_whose_source_vendor_is_unknown_is_a_breach(self, config_path):
        """Fail closed: an unknown maker may be the analysis model's maker."""
        text = self.critic_on(
            "distinct_source_vendor",
            critic_vendor="openrouter",
            critic="unknown-lab/model-1",
        )
        with pytest.raises(
            IndependenceBreach, match="'openrouter/unknown-lab/model-1'"
        ) as refused:
            load_model_tiers(config_path(text + self.CHARGES), env={})
        assert {breach.shared for breach in refused.value.breaches} == {
            "unknown_source_vendor"
        }

    def test_a_gateway_route_to_the_same_model_is_not_a_distinct_model(
        self, config_path
    ):
        """Two strings, one model. A slug pins the build whichever route carries it.

        ``openai/gpt-5.6`` through an aggregator and ``gpt-5.6`` direct are the
        same weights, so a critic on the second removes none of the first's
        blind spots — and by vendor key alone the pair read as independent.
        """
        text = self.critic_on(
            "distinct_model",
            base_vendor="openai",
            base="gpt-4o-2024-08-06",
            strong_vendor="openai",
            strong="gpt-5.6",
            critic_vendor="openrouter",
            critic="openai/gpt-5.6",
        )
        with pytest.raises(ModelConfigError, match="both run one model"):
            load_model_tiers(config_path(text + self.CHARGES), env={})

    def test_a_gateway_route_to_another_model_is_still_distinct(self, config_path):
        """A gateway is not a refusal under this policy, because the slug decides."""
        text = self.critic_on(
            "distinct_model",
            critic_vendor="openrouter",
            critic="anthropic/claude-opus-4.7",
        )
        assert (
            load_model_tiers(
                config_path(text + self.CHARGES), env={}
            ).independence_breaches()
            == []
        )

    def test_an_unknown_policy_is_refused(self, config_path):
        with pytest.raises(ModelConfigError):
            load_model_tiers(
                config_path(config_toml(independence="mostly_distinct")), env={}
            )

    def test_the_policy_is_required(self, config_path):
        # No default, because inheriting "shared" is how an install that meant
        # to review itself independently ends up not doing so.
        text = config_toml().replace('review_independence = "shared"\n', "")
        with pytest.raises(ModelConfigError, match="review_independence"):
            load_model_tiers(config_path(text), env={})


def test_the_shipped_config_builds_one_adapter_per_tier():
    """With no override, the build binds the two tiers and asks only their
    vendor's credential."""
    from katra.binding import build_tier_adapters
    from katra.resilience import load_resilience
    from katra.sampling import load_sampling

    tiers = load_model_tiers(
        REPO_CONFIG,
        env={
            "KATRA_MODEL_BASE_VENDOR": "openai",
            "KATRA_MODEL_BASE_MODEL": "gpt-4.1-mini",
            "KATRA_MODEL_STRONG_VENDOR": "openai",
            "KATRA_MODEL_STRONG_MODEL": "gpt-5.6",
            # A vendor whose key is deliberately absent from the env below.
        },
    )
    adapters = build_tier_adapters(
        tiers,
        load_sampling(REPO_ROOT / "config" / "sampling.toml", env={}),
        load_resilience(REPO_ROOT / "config" / "resilience.toml", env={}),
        env=secret_env("KATRA_OPENAI_API_KEY_FILE", "sk-not-a-real-key"),
    )
    assert set(adapters) == {"base", "strong"}


class TestLaneKeys:
    """A lane key moves one lane off its framework's ``analyze`` tier.

    The case it exists for: a strong model that refuses one lane at its content
    filter, while it runs the other lanes well.
    """

    DOS = lane_key("stride", "denial-of-service")

    def test_a_lane_key_moves_its_lane_and_no_other(self, config_path):
        text = config_toml(overrides={self.DOS: (CRITIC_VENDOR, CRITIC)})
        config = load_model_tiers(config_path(text), env={})
        assert config.binding_of(self.DOS) == self.DOS
        assert config.resolve_model(self.DOS).model == CRITIC
        assert config.binding_of(lane_key("stride", "spoofing")) == "strong"
        assert config.binding_of("critic/stride") == "strong"

    def test_a_lane_with_no_override_follows_its_framework_key(self, config_path):
        text = config_toml(overrides={"analyze/stride": (CRITIC_VENDOR, CRITIC)})
        config = load_model_tiers(config_path(text), env={})
        assert config.binding_of(self.DOS) == "analyze/stride"
        assert config.resolve_model(self.DOS).model == CRITIC

    @pytest.mark.parametrize(
        "key",
        [
            "analyze/nope/flood",
            "analyze/stride/",
            'analyze/stride/x"',
            "analyze/stride/x\ny",
            "analyze/stride/a/b",
            "analyze/stride/ñ",
        ],
    )
    def test_a_key_that_names_no_possible_lane_is_refused(self, config_path, key):
        assert not is_binding_name(key)
        with pytest.raises(ValidationError, match="no LLM node has this key"):
            ModelTierConfig(
                version=SUPPORTED_VERSION,
                tiers={
                    "base": TierSelection(vendor=VENDOR, model=BASE),
                    "strong": TierSelection(vendor=VENDOR, model=STRONG),
                },
                nodes={key: TierSelection(vendor=CRITIC_VENDOR, model=CRITIC)},
                review_independence="shared",
            )

    def test_the_package_check_refuses_a_lane_the_package_does_not_declare(self):
        keys = (lane_key("stride", "flooding"),)
        with pytest.raises(FrameworkPackageError, match="declares only the lanes"):
            validate_packages(("stride",), DEFAULT_FRAMEWORKS_DIR, keys)

    def test_a_lane_on_the_critic_model_breaches_independence(self, config_path):
        """Each lane is an analysis its critic must sit apart from."""
        overrides = {
            f"critic/{name}": (CRITIC_VENDOR, CRITIC) for name in FRAMEWORK_NAMES
        } | {self.DOS: (CRITIC_VENDOR, CRITIC)}
        text = config_toml(overrides=overrides, independence="distinct_model")
        with pytest.raises(
            ModelConfigError,
            match="analyze/stride/denial-of-service and critic/stride are not",
        ):
            load_model_tiers(config_path(text), env={})

    def test_the_graph_runs_the_lane_on_its_own_key(self):
        assert (
            FrameworkNodes("stride").tier_nodes[
                Lane("stride", "denial-of-service").node_name
            ]
            == self.DOS
        )
