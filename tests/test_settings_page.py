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

from katra import model_tiers, network, sampling
from katra.account_model import session_timeouts
from katra.claims import FRAMEWORK_NAMES
from katra.deployment import (
    BLESSED_FINGERPRINTS_VAR,
    CONFIG_PATHS,
    ConfigPathName,
    ConfigPaths,
)
from katra.model_tiers import (
    LLM_NODES,
    REVIEW_INDEPENDENCE_VAR,
    TIER_NAMES,
    VARIABLE_OVERRIDE_NODES,
    ReviewIndependence,
    env_vars_for,
    load_model_tiers,
    node_env_vars_for,
    tier_key,
)
from katra.objects import GCS_KEY_FILE_VAR, S3_KEY_FILES
from katra.resilience import load_resilience
from katra.sampling import SamplingConfigError
from katra.settings_variables import deployment_variables, secret_vars
from katra.sql_store import DATABASE_CREDENTIALS, DATABASES
from katra.store_settings import (
    DATABASE_PASSWORD_FILE_VAR,
    DATABASE_VARIABLES,
)
from katra.vendors import VENDORS, CredentialMode, vendor_for
from tests.factories import PROJECT_ROOT, TEST_TIER_ENV, declared_env
from webapp import settings_page
from webapp.settings_page import EXAMPLES, IAM_SETUP, PARTS, SETTINGS
from webapp.settings_view import _CONTROLS

pytestmark = pytest.mark.lint


def test_numeric_controls_follow_the_loader_parsers():
    assert _CONTROLS["resilience.attempts"]["numeric"] == "integer"
    assert _CONTROLS["resilience.retry_budget_ratio"]["numeric"] == "decimal"


def test_each_control_belongs_to_a_row_that_the_page_changes():
    """The page builds an input only for a row that it changes, so a choice
    or a number bound of any other row has no reader."""
    assert {key for key in _CONTROLS if SETTINGS[key].mark != "changes"} == set()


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

    @pytest.mark.parametrize("var", sampling.env_variables())
    def test_each_sampling_name_is_one_the_loader_folds(self, var):
        """The loader parses each name it reads; the export spells each one.
        No offered param takes ``?``, so the loader refuses it for each name,
        and the refusal is about the value, not the name."""
        with pytest.raises(SamplingConfigError) as refused:
            sampling.load_sampling(
                PROJECT_ROOT / "config" / "sampling.toml", {var: "?"}
            )
        assert "unknown tier" not in str(refused.value)
        assert "is not overridable" not in str(refused.value)


class TestStorageRows:
    def test_the_database_rows_read_every_database_setting(self):
        """The rows need the ``sql`` extra; the list does not. Each must hold
        the other."""
        read = {var for database in DATABASES.values() for var in database.reads}
        read |= {var for mode in DATABASE_CREDENTIALS.values() for var in mode.reads}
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
        assert set(settings_page._NETWORK_LABELS) == set(network.env_variables())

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
                assert "uncertified" in setting.note

    def test_each_row_that_chooses_the_model_of_a_node_uncertifies(self):
        """Each tier pair and each node pair of the loader chooses the route
        that a node requests, and the route is in each fingerprint. Each other
        variable of the loader chooses no model, so a new variable fails here
        until it takes a side."""
        choosing = {
            *(var for tier in TIER_NAMES for var in env_vars_for(tier)),
            *(
                var
                for node in VARIABLE_OVERRIDE_NODES
                for var in node_env_vars_for(node)
            ),
        }
        by_variable = {setting.variable: setting for setting in SETTINGS.values()}

        assert choosing <= set(by_variable)
        for var in model_tiers.env_variables():
            assert by_variable[var].uncertifies == (var in choosing), var

    def test_each_sampling_value_changes_with_a_note(self):
        sampling_keys = {key for key in SETTINGS if key.startswith("sampling.")}
        assert len(sampling_keys) == len(sampling.env_variables())
        for key in sampling_keys:
            assert SETTINGS[key].mark == "changes", key
            assert "uncertified" in SETTINGS[key].note, key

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

    def test_a_note_comes_only_with_a_row_the_page_changes(self):
        for key, setting in SETTINGS.items():
            if setting.note:
                assert setting.mark == "changes", key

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

    def test_each_vendor_with_the_iam_mode_has_its_setup(self):
        assert set(IAM_SETUP) == set(VENDORS)
        for name, vendor in VENDORS.items():
            has_iam = CredentialMode.IAM in vendor.credential_modes
            assert (IAM_SETUP[name] is not None) is has_iam, name

    def test_the_module_holds_no_rule_of_a_loader(self):
        """No regex, and no Literal but the mark and the layout of the page:
        a type, a closed set or a bound stays in its loader."""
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
        assert literals == ["Mark", "Section", "PartKind", "PartName"]


def _passes_its_loader(key: str, example: str) -> None:
    """Run ``example`` through the loader that reads ``key``; raise where the
    loader refuses it."""
    var = SETTINGS[key].variable
    if key.startswith(("tiers.", "nodes.")):
        for vendor in VENDORS.values():
            vendor.validate_model(example, key)
    elif key.startswith("upstreams."):
        tiers = PROJECT_ROOT / "config" / "model_tiers.toml"
        load_model_tiers(tiers, TEST_TIER_ENV | {var: example})
    elif key.startswith("credentials."):
        vendor = vendor_for(key.split(".")[1])
        for mode in vendor.credential_modes:
            if var in vendor.required_env_vars(mode):
                env = declared_env(vendor.name, mode) | {var: example}
                vendor.credential_kwargs(env, mode)
    elif key.startswith("resilience."):
        load_resilience(PROJECT_ROOT / "config" / "resilience.toml", {var: example})
    elif key.startswith("sessions."):
        assert session_timeouts({var: example}).refused == (), key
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
