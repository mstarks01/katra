"""The rule readers of ADR 0091, and the page module that walks them.

The loaders stay the only source of each type, closed set and bound. These
tests hold the joined variables against the page module, the secret rule
against the loaders that read a secret, and the storage rows against the
settings that their stores read.
"""

from __future__ import annotations

import ast
import inspect
from collections import Counter
from dataclasses import fields
from typing import get_args

import pytest

from evals.harness.paths import REPO_ROOT
from katra import network, sampling, store_backends
from katra.account_model import session_timeouts
from katra.brand import read_brand
from katra.certification import CertifyResult, UncertifiedNode
from katra.claims import FRAMEWORK_NAMES
from katra.deployment import (
    ASSERTIONS_VAR,
    BLESSED_FINGERPRINTS_VAR,
    CAPABILITY_READER_VAR,
    CONFIG_PATHS,
    PASS_FLAGS,
    ConfigPathName,
    ConfigPaths,
    identity_env_variables,
)
from katra.graph import tier_node_by_graph_node
from katra.jobs import NewestCertification
from katra.model_tiers import (
    LLM_NODES,
    REVIEW_INDEPENDENCE_VAR,
    TIER_NAMES,
    ReviewIndependence,
    load_model_tiers,
    node_env_vars_for,
    tier_key,
)
from katra.objects import GCS_KEY_FILE_VAR, S3_KEY_FILES
from katra.resilience import load_resilience
from katra.sampling import SamplingConfigError, load_sampling
from katra.settings_variables import deployment_variables, secret_vars
from katra.sql_store import DATABASE_CREDENTIALS, DATABASE_IAM, DATABASES
from katra.store_settings import (
    DATABASE_PASSWORD_FILE_VAR,
    DATABASE_VARIABLES,
)
from katra.vendors import VENDORS, CredentialMode, vendor_for
from tests.factories import TEST_TIER_ENV, declared_env
from webapp import settings_page
from webapp.admin_pages import ADMIN_MENU
from webapp.settings_page import (
    EXAMPLES,
    IAM_ROW_LABEL,
    IAM_SETUP,
    LIMIT_FIELDS,
    PAGE_ROWS,
    PARTS,
    SCOPES,
    SECTIONS,
    SETTINGS,
    Scope,
    Setting,
    pass_setting_key,
    section_path,
    tier_label,
    warned_keys,
)
from webapp.settings_view import _CONTROLS

pytestmark = pytest.mark.lint


def test_numeric_controls_follow_the_loader_parsers():
    assert _CONTROLS["resilience.attempts"]["numeric"] == "integer"
    assert _CONTROLS["resilience.retry_budget_ratio"]["numeric"] == "decimal"


def test_each_control_belongs_to_a_row_that_the_page_changes():
    """The page builds an input only for a row that it changes, so a choice
    or a number bound of any other row has no reader."""
    assert {key for key in _CONTROLS if SETTINGS[key].mark != "changes"} == set()


def test_no_name_on_the_settings_page_is_the_name_of_a_page_in_the_menu():
    """Each label, short label and grid line of a row that a page shows, each
    tier label, the label of the ``iam`` row, each section heading and each
    part title differs from the name of each page that the Settings menu
    opens, so one word names one thing. A menu entry that opens a section of
    the Settings page is not a page, and an ``excluded`` row never shows."""
    sections = {section_path(name) for name in SECTIONS}
    pages = {
        label.casefold()
        for _, entries in ADMIN_MENU
        for label, path in entries
        if path not in sections
    }
    shown = [row for row in PAGE_ROWS.values() if row.mark != "excluded"]
    names = {
        IAM_ROW_LABEL,
        *(name for row in shown for name in (row.label, row.short_label)),
        *(row.line for row in shown if isinstance(row, Setting)),
        *(tier_label(tier) for tier in TIER_NAMES),
        *(section.heading for section in SECTIONS.values()),
        *(part.title for part in PARTS.values()),
    }
    assert pages
    assert {name for name in names if name.casefold() in pages} == set()


class TestSecretVars:
    def test_it_names_each_secret_that_a_loader_reads(self):
        vendor_secrets = {
            var for vendor in VENDORS.values() for var in vendor.all_secret_env_vars()
        }
        assert vendor_secrets
        assert secret_vars() == {
            *vendor_secrets,
            *S3_KEY_FILES.values(),
            GCS_KEY_FILE_VAR,
            DATABASE_PASSWORD_FILE_VAR,
        }

    @pytest.mark.parametrize(
        "var",
        [
            "KATRA_TIERS_FILE",
            "KATRA_FRAMEWORKS_FILE",
            "KATRA_DATABASE_CA_FILE",
            "KATRA_VERTEX_PROJECT",
            "KATRA_BEDROCK_REGION",
        ],
    )
    def test_a_file_or_an_address_is_not_a_secret(self, var):
        assert var in deployment_variables()
        assert var not in secret_vars()


class TestDeploymentVariables:
    def test_each_name_is_listed_once(self):
        names = deployment_variables()
        assert len(names) == len(set(names))

    def test_each_secret_is_a_deployment_variable(self):
        assert secret_vars() <= set(deployment_variables())

    @pytest.mark.parametrize("var", sampling.sampling_variables())
    def test_each_sampling_name_is_one_the_loader_folds(self, var):
        """The loader parses each name it reads; the export spells each one.
        No offered param takes ``?``, so the loader refuses it for each name,
        and the refusal is about the value, not the name."""
        with pytest.raises(SamplingConfigError) as refused:
            sampling.load_sampling(REPO_ROOT / "config" / "sampling.toml", {var: "?"})
        assert "unknown tier" not in str(refused.value)
        assert "is not overridable" not in str(refused.value)


class TestStorageRows:
    def test_the_database_rows_read_every_database_setting(self):
        """The rows need the ``sql`` extra; the list does not. Each must hold
        the other."""
        read = {var for database in DATABASES.values() for var in database.reads}
        read |= {var for mode in DATABASE_CREDENTIALS.values() for var in mode.reads}
        read |= {var for provider in DATABASE_IAM.values() for var in provider.reads}
        assert read == set(DATABASE_VARIABLES)


class TestThePageModule:
    def test_one_entry_for_each_variable_and_one_variable_for_each_entry(self):
        named = Counter(
            setting.variable for setting in SETTINGS.values() if setting.variable
        )
        assert set(named) == set(deployment_variables())
        assert max(named.values()) == 1

    def test_each_network_variable_has_one_label(self):
        """The label table answers for each variable that the network loader
        reads, and for no other."""
        assert set(settings_page._NETWORK_LABELS) == set(network.network_variables())

    def test_each_node_but_a_re_ask_has_an_override_vendor_and_model(self):
        """The node rows come from ``LLM_NODES`` and the framework registry,
        so a new framework gets its rows with no edit here."""
        keyed = {
            key.removeprefix("nodes.").rsplit(".", 1)[0]
            for key in SETTINGS
            if key.startswith("nodes.")
        }
        re_asks = {tier_key("recritic", name) for name in FRAMEWORK_NAMES}
        assert keyed == set(LLM_NODES) - re_asks
        for node in keyed:
            for field, var in zip(
                ("vendor", "model"), node_env_vars_for(node), strict=True
            ):
                setting = SETTINGS[f"nodes.{node}.{field}"]
                assert (setting.variable, setting.part) == (var, "nodes")
                assert setting.mark == "changes"
                assert SCOPES[f"nodes.{node}.{field}"] == Scope("node", node)

    def test_each_row_whose_variable_moves_the_identity_has_a_scope(self):
        """A variable that chooses a model, sets a sampling value or switches
        an optional pass can move the Execution Identity, so its row has a
        scope. Each other variable of the Deployment has none."""
        moving = set(identity_env_variables())
        scoped = {SETTINGS[key].variable for key in SCOPES}

        assert moving <= set(deployment_variables())
        assert scoped == moving
        assert len(SCOPES) == len(moving)

    def test_each_sampling_value_changes_with_a_note(self):
        sampling_keys = {key for key in SETTINGS if key.startswith("sampling.")}
        assert len(sampling_keys) == len(sampling.sampling_variables())
        for key in sampling_keys:
            assert SETTINGS[key].mark == "changes", key
            assert key in SCOPES, key

    def test_review_independence_changes_under_the_node_overrides(self):
        setting = SETTINGS["tiers.review_independence"]
        assert (setting.variable, setting.part) == (REVIEW_INDEPENDENCE_VAR, "nodes")
        assert setting.mark == "changes"
        assert _CONTROLS["tiers.review_independence"]["options"] == list(
            get_args(ReviewIndependence)
        )

    def test_each_optional_sampling_param_has_the_words_of_its_empty_field(self):
        """The loader lets a param go unset where its schema allows ``null``."""
        optional = {
            param
            for param in sampling.OFFERED_PARAMS
            if sampling.value_schema(param)["optional"]
        }
        assert set(settings_page.SAMPLING_UNSET) == optional

    def test_a_row_with_a_scope_is_a_row_the_page_changes(self):
        for key in SCOPES:
            assert SETTINGS[key].mark == "changes", key

    def test_the_config_paths_and_the_blessed_fingerprints_are_excluded(self):
        excluded = {
            setting.variable: setting
            for setting in SETTINGS.values()
            if setting.mark == "excluded"
        }
        assert set(excluded) == {var for var, _ in CONFIG_PATHS.values()}
        assert "Promotion" in excluded[BLESSED_FINGERPRINTS_VAR].reason

    def test_each_file_key_names_a_config_path(self):
        """``_Files.lookup`` reads ``CONFIG_PATHS`` by the field a file key
        names, and the Literal of the names spans the same fields."""
        names = {field.name for field in fields(ConfigPaths)}
        assert set(get_args(ConfigPathName)) == set(CONFIG_PATHS) == names
        for key, setting in SETTINGS.items():
            if setting.file_key is not None:
                assert setting.file_key[0] in CONFIG_PATHS, key

    def test_a_reason_comes_with_each_mark_but_changes(self):
        for key, setting in SETTINGS.items():
            assert bool(setting.reason) is (setting.mark != "changes"), key

    def test_each_tier_has_its_model_and_its_vendor(self):
        for tier in TIER_NAMES:
            assert SETTINGS[f"tiers.{tier}.model"].mark == "changes"
            assert SETTINGS[f"tiers.{tier}.vendor"].mark == "changes"

    def test_the_models_section_holds_each_setting_of_a_tier(self):
        """The tiers grid, the sampling, the certified switch, the vendor cards
        and the node overrides, in this order."""
        held = [name for name, part in PARTS.items() if part.section == "models"]
        assert held == ["tiers", "sampling", "certification", "vendors", "nodes"]
        certified = SETTINGS["certification.require_certified"]
        assert certified.part == "certification"
        assert certified.help == (
            "While it is on, the service withholds the report of each uncertified run."
        )

    def test_the_analysis_section_holds_only_the_optional_passes(self):
        analysis = {
            key
            for key, setting in SETTINGS.items()
            if PARTS[setting.part].section == "analysis"
        }
        passes = {pass_setting_key(var) for var in PASS_FLAGS}
        assert analysis == passes | {"frameworks.carried"}

    def test_each_limit_is_in_the_group_of_its_scope(self):
        """One job, one owner's stored items, the window, each owner, all
        owners, and the retries, in this order."""
        groups = [name for name, part in PARTS.items() if part.section == "limits"]
        assert groups == [
            "job_size",
            "owner_storage",
            "throughput",
            "each_owner",
            "all_owners",
            "retries",
        ]
        assert {field: limit.part for field, limit in LIMIT_FIELDS.items()} == {
            "max_source_bytes": "job_size",
            "max_sources": "job_size",
            "max_owner_files": "owner_storage",
            "max_controls": "owner_storage",
            "budget_window_seconds": "throughput",
            "max_active_jobs": "each_owner",
            "max_jobs_per_window": "each_owner",
            "max_tokens_per_window": "each_owner",
            "install_running_jobs": "all_owners",
            "global_max_tokens_per_window": "all_owners",
            "attempts": "retries",
            "timeout_ms": "retries",
            "job_deadline_ms": "retries",
            "wave_allowance_ms": "retries",
            "retry_budget_ratio": "retries",
        }
        assert SETTINGS["resilience.budget_window_seconds"].help == (
            'The window of each "per window" limit below.'
        )

    def test_each_environment_row_is_a_storage_row_or_a_network_row(self):
        """The store family and the network family each give their part, so a
        new row of either family falls into its group, and a row of another
        family in the section fails here."""
        shown = {
            setting.variable: setting.part
            for setting in SETTINGS.values()
            if PARTS[setting.part].section == "environment"
            and setting.mark != "excluded"
        }
        assert shown == dict.fromkeys(store_backends.store_variables(), "storage") | (
            dict.fromkeys(network.network_variables(), "network")
        )

    def test_a_vendor_card_shows_each_row_label_without_the_vendor_name(self):
        rows = {key: s for key, s in SETTINGS.items() if s.part == "vendors"}
        for key, setting in rows.items():
            name = VENDORS[key.split(".")[1]]
            assert name.display_name.removesuffix(" API") not in setting.short_label
            assert setting.label.lower().endswith(setting.short_label.lower()), key
        shown = {key: rows[key].short_label for key in rows}
        assert shown["credentials.vertex.project"] == "Project"
        assert shown["credentials.openai.api_key"] == "API key"
        assert shown["credentials.bedrock.region"] == "Region"
        assert shown["charges.openrouter"] == "Charges"
        assert shown["upstreams.openrouter"] == "Upstream providers"
        assert shown["credentials.gemini.mode"] == "Credential mode"
        assert rows["credentials.gemini.api_key"].label == "Gemini Developer API key"
        assert rows["credentials.vertex.project"].label == "Vertex AI project"

    def test_each_vendor_with_the_iam_mode_has_its_setup(self):
        assert set(IAM_SETUP) == set(VENDORS)
        for name, vendor in VENDORS.items():
            has_iam = CredentialMode.IAM in vendor.credential_modes
            assert (IAM_SETUP[name] is not None) is has_iam, name

    def test_the_module_holds_no_rule_of_a_loader(self):
        """No regex, and no Literal but the mark, the layout of the page and
        the kind of a row's scope: a type, a closed set or a bound stays in
        its loader."""
        tree = ast.parse(inspect.getsource(settings_page))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
        }
        assert "re" not in imported
        literals = [
            node.targets[0].id
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Subscript)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "Literal"
        ]
        assert literals == ["Mark", "Section", "PartKind", "PartName", "ScopeKind"]


def _passes_its_loader(key: str, example: str) -> None:
    """Run ``example`` through the loader that reads ``key``; raise where the
    loader refuses it."""
    var = SETTINGS[key].variable
    if key.startswith(("tiers.", "nodes.")):
        for vendor in VENDORS.values():
            vendor.validate_model(example, key)
    elif key.startswith("upstreams."):
        tiers = REPO_ROOT / "config" / "model_tiers.toml"
        load_model_tiers(tiers, TEST_TIER_ENV | {var: example})
    elif key.startswith("credentials."):
        vendor = vendor_for(key.split(".")[1])
        for mode in vendor.credential_modes:
            if var in vendor.required_env_vars(mode):
                env = declared_env(vendor.name, mode) | {var: example}
                vendor.credential_kwargs(env, mode)
    elif key.startswith("resilience."):
        load_resilience(REPO_ROOT / "config" / "resilience.toml", {var: example})
    elif key.startswith("sessions."):
        assert session_timeouts({var: example}).refused == (), key
    elif key.startswith("brand."):
        assert read_brand({var: example}, None).name == example, key
    else:
        raise AssertionError(f"{key} has an example and no loader check")


class TestTheExamples:
    @pytest.mark.parametrize("key", sorted(EXAMPLES))
    def test_each_example_passes_the_loader_of_its_setting(self, key):
        _passes_its_loader(key, EXAMPLES[key])

    def test_each_free_text_field_has_one(self):
        """A key field, a choice, a field whose empty state has a meaning
        (``unset``) and a row that another page shows have none. A setting
        that no value passes has none: the upstreams of a vendor that routes
        to one provider and the charges of a vendor with one charge mode."""
        no_example = {
            f"upstreams.{name}"
            for name, vendor in VENDORS.items()
            if vendor.upstream_pin is None
        }
        no_example |= {
            f"charges.{name}"
            for name, vendor in VENDORS.items()
            if len(vendor.charge_modes) < 2
        }
        free_text = {
            key
            for key, setting in SETTINGS.items()
            if setting.mark == "changes"
            and PARTS[setting.part].kind != "other_page"
            and setting.variable not in secret_vars()
            and "options" not in _CONTROLS.get(key, {})
            and "switch" not in _CONTROLS.get(key, {})
            and "unset" not in _CONTROLS.get(key, {})
        }
        assert set(EXAMPLES) == free_text - no_example


#: The graph node of the critic of a run of STRIDE, on the ``strong`` tier.
STRONG_NODE = "critic_stride"
#: The LLM node keys that a run of STRIDE holds.
STRIDE_NODES = frozenset(tier_node_by_graph_node(("stride",)).values())


def _newest(
    frameworks=("stride",), *, uncertified=(), unexercised=()
) -> NewestCertification:
    """The certification of a newest run of ``frameworks``, with each node of
    ``uncertified`` unblessed."""
    result = CertifyResult(
        certified=not uncertified,
        uncertified=tuple(
            UncertifiedNode(node=node, fingerprint="f" * 64) for node in uncertified
        ),
        unexercised=unexercised,
    )
    return NewestCertification(tuple(frameworks), result)


def _tiers(**env: str):
    return load_model_tiers(
        REPO_ROOT / "config" / "model_tiers.toml", env=TEST_TIER_ENV | env
    )


def _sampling(*own: str):
    """The shipped sampling, where each node override of ``own`` has its own
    block, a copy of its tier's block."""
    shipped = load_sampling(REPO_ROOT / "config" / "sampling.toml", env={})
    nodes = {node: shipped.for_binding(node) for node in own}
    return shipped.model_copy(update={"nodes": nodes})


def _rows_of(keys, scope_kind: str, name: str) -> set[str]:
    return {
        key
        for key in keys
        if SCOPES[key].kind == scope_kind and SCOPES[key].name == name
    }


class TestWarnedKeys:
    """The one reader of "a change warns that runs become uncertified"."""

    def test_no_run_warns_for_no_row(self):
        assert warned_keys(None, _tiers(), _sampling()) == frozenset()

    def test_a_certified_run_warns_for_each_row_of_its_selection(self):
        warned = warned_keys(_newest(), _tiers(), _sampling())

        other_nodes = {
            key
            for key, scope in SCOPES.items()
            if scope.kind == "node" and scope.name not in STRIDE_NODES
        }
        assert other_nodes
        assert "nodes.read_image.model" in other_nodes
        assert warned == set(SCOPES) - other_nodes - {
            pass_setting_key(CAPABILITY_READER_VAR)
        }

    def test_the_capability_reader_warns_for_a_run_that_reads_capabilities(self):
        warned = warned_keys(_newest(("asvs",)), _tiers(), _sampling())

        assert pass_setting_key(CAPABILITY_READER_VAR) in warned

    def test_an_uncertified_node_stops_the_warning_of_its_binding(self):
        warned = warned_keys(_newest(uncertified=(STRONG_NODE,)), _tiers(), _sampling())

        assert _rows_of(SCOPES, "tier", "base") <= warned
        assert not _rows_of(warned, "tier", "strong")
        assert not _rows_of(warned, "sampling", "strong")
        assert "nodes.critic/stride.model" not in warned
        assert "nodes.extract.model" in warned
        assert pass_setting_key(ASSERTIONS_VAR) not in warned

    def test_an_unexercised_binding_stops_its_warning(self):
        warned = warned_keys(_newest(unexercised=("base",)), _tiers(), _sampling())

        assert not _rows_of(warned, "tier", "base")
        assert not _rows_of(warned, "sampling", "base")
        assert _rows_of(SCOPES, "tier", "strong") <= warned
        assert pass_setting_key(ASSERTIONS_VAR) not in warned

    def test_a_node_row_reads_the_binding_that_the_node_runs_on_now(self):
        """With an override, the critic runs on its own binding, so an
        unblessed critic leaves the strong tier certified."""
        vendor, model = node_env_vars_for("critic/stride")
        tiers = _tiers(**{vendor: "openai", model: "gpt-5.6-sol"})

        warned = warned_keys(_newest(uncertified=(STRONG_NODE,)), tiers, _sampling())

        assert "nodes.critic/stride.model" not in warned
        assert _rows_of(SCOPES, "tier", "strong") <= warned

    def test_a_tier_sampling_row_warns_for_an_inheriting_certified_override(self):
        """The strong binding is uncertified, and the critic's override, which
        uses the strong tier's sampling, is certified."""
        vendor, model = node_env_vars_for("critic/stride")
        tiers = _tiers(**{vendor: "openai", model: "gpt-5.6-sol"})
        newest = _newest(uncertified=("analyze_stride_spoofing",))

        warned = warned_keys(newest, tiers, _sampling())

        assert _rows_of(SCOPES, "sampling", "strong") <= warned
        assert not _rows_of(warned, "tier", "strong")
        assert "nodes.critic/stride.model" in warned

    def test_an_override_with_its_own_sampling_does_not_warn_for_the_tier(self):
        vendor, model = node_env_vars_for("critic/stride")
        tiers = _tiers(**{vendor: "openai", model: "gpt-5.6-sol"})
        newest = _newest(uncertified=("analyze_stride_spoofing",))

        warned = warned_keys(newest, tiers, _sampling("critic/stride"))

        assert not _rows_of(warned, "sampling", "strong")
        assert _rows_of(SCOPES, "sampling", "base") <= warned
        assert "nodes.critic/stride.model" in warned

    def test_a_node_of_another_selection_warns_for_no_row(self):
        warned = warned_keys(
            _newest(uncertified=("critic_asvs",)), _tiers(), _sampling()
        )

        assert warned == frozenset()

    def test_a_binding_that_the_run_did_not_use_does_not_warn(self):
        """An ASVS override is no binding of a run of STRIDE."""
        vendor, model = node_env_vars_for("critic/asvs")
        tiers = _tiers(**{vendor: "openai", model: "gpt-5.6-sol"})

        warned = warned_keys(_newest(), tiers, _sampling())

        assert "nodes.critic/asvs.model" not in warned
        assert "nodes.critic/stride.model" in warned
