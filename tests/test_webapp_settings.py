"""The Settings page of the first-run app (#1775), at its HTTP surface.

Each test builds the app on a settings directory in ``tmp_path`` with a
process environment of its own, and reads the page and its script data as the
browser gets them.
"""

from __future__ import annotations

import errno
import logging
from typing import get_args

import pytest
from fastapi.testclient import TestClient

from evals.harness.paths import REPO_ROOT
from katra import sandbox
from katra.brand import LOGO_ROW
from katra.certification import CertifyResult
from katra.claims import FRAMEWORK_NAMES
from katra.deployment import (
    REQUIRE_CERTIFIED_VAR,
    RESILIENCE_VAR,
    ConfigPaths,
    Deployment,
)
from katra.errors import ConfigError
from katra.host_needs import reader_status
from katra.install_paths import (
    DEFAULT_MODEL_TIERS_PATH,
    DEFAULT_RESILIENCE_PATH,
    DEFAULT_SAMPLING_PATH,
)
from katra.model_gate import ProbedParam, models_without, tool_models
from katra.model_tiers import (
    LLM_NODES,
    TIER_NAMES,
    ReviewIndependence,
    env_vars_for,
    lane_key,
    tier_key,
    tier_of_node,
)
from katra.network import (
    BIND_VAR,
    PUBLIC_ORIGIN_VAR,
    TLS_CERT_FILE_VAR,
    TLS_KEY_FILE_VAR,
    TLS_TERMINATION_VAR,
    network_variables,
)
from katra.secret_key import SecretKey
from katra.settings_rows import StoredSettings
from katra.settings_variables import secret_vars
from katra.store_backends import store_variables
from katra.vendors import VENDOR_NAMES, VENDORS, VERTEX_LOCATIONS
from tests.factories import memory_store, secret_env
from tests.test_model_gate import build_refuses
from tests.test_settings_env import (
    TEST_KEYS,
    env_in,
    hand_written,
    key_in,
    seed_finished_run,
    seeded_store,
    settings_client,
)
from tests.test_webapp import (
    LOOPBACK,
    SAME_ORIGIN,
    TEST_TIER_ENV,
    _island,
    startup_for,
)
from webapp import settings_view as settings_view_module
from webapp.cell import LoadedTiers
from webapp.main import create_app
from webapp.settings_page import (
    LIMIT_FIELDS,
    PAGE_ROWS,
    PARTS,
    SECTIONS,
    SETTINGS,
    UNCERTIFIED_NOTE,
    sampling_key,
    tier_label,
    tier_setting_key,
)
from webapp.workspace import Workspace

#: A key that no fixture holds, so a page that carries it leaked the file.
KEY = "sk-ant-page-must-never-show-this"


def client_for(tmp_path, rows: dict | None = None, **process: str) -> TestClient:
    return settings_client(tmp_path, process, rows=rows)


def memory_client(tmp_path, **process: str) -> TestClient:
    """The app on a memory store of its own, so a store setting that the
    startup would refuse still reaches the page."""
    key_in(tmp_path)
    app = create_app(
        workspace=Workspace(store=seeded_store(hand_written(), TEST_KEYS)),
        env=env_in(tmp_path, **process),
    )
    return TestClient(app, base_url=LOOPBACK)


def page_data(response) -> dict:
    """The data the page's script draws from."""
    return _island(response.text, "settings")


def rows_of(client) -> dict[str, dict]:
    return {row["key"]: row for row in page_data(client.get("/settings"))["rows"]}


class TestTheRows:
    def test_each_shown_entry_is_in_its_part_and_no_excluded_one_is(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written()))

        excluded = {key for key, s in SETTINGS.items() if s.mark == "excluded"}
        assert excluded
        assert not excluded & rows.keys()
        assert rows[LOGO_ROW]["part"] == "brand"
        for key, row in rows.items():
            entry = PAGE_ROWS[key]
            assert (row["section"], row["part"], row["label"], row["mark"]) == (
                PARTS[entry.part].section,
                entry.part,
                entry.label,
                entry.mark,
            )

    def test_each_numeric_entry_carries_the_bounds_the_loader_takes(self, tmp_path):
        from katra.config_files import MAX_VALUE_CHARS

        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))
        rows = {row["key"]: row for row in data["rows"]}
        bounds = ("min", "above", "max")
        assert data["value_chars"] == MAX_VALUE_CHARS
        assert [rows["resilience.attempts"][key] for key in bounds] == [1, None, 10]
        ratio = [rows["resilience.retry_budget_ratio"][key] for key in bounds]
        assert ratio == [None, 0, 1]

    def test_each_entry_that_no_selection_hides_shows(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written()))

        follows = {
            key
            for key, s in SETTINGS.items()
            if s.variable in store_variables()
            or key.startswith(("credentials.", "charges.", "upstreams."))
        }
        always = {key for key, s in SETTINGS.items() if s.mark != "excluded"} - follows
        assert always <= rows.keys()

    def test_a_thinking_row_offers_each_level(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["sampling.strong.thinking"]

        assert row["mark"] == "changes"
        assert row["options"] == ["low", "medium", "high"]

    def test_a_thinking_row_offers_the_model_default(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["sampling.base.thinking"]

        assert row["unset"] == "Model default"

    @pytest.mark.parametrize("param", get_args(ProbedParam))
    def test_a_probed_row_names_its_tier_and_the_rows_of_that_tier(
        self, tmp_path, param
    ):
        """The server states the param and the tier of each sampling row whose
        param a model may not take, and the keys of that tier's vendor row and
        model row, so the page parses no key."""
        rows = rows_of(client_for(tmp_path, hand_written()))

        for tier in TIER_NAMES:
            vendor_var, model_var = env_vars_for(tier)
            row = rows[sampling_key(tier, param)]
            assert row["param"] == param
            assert row["tier"] == tier
            assert SETTINGS[row["tier_vendor_key"]].variable == vendor_var
            assert SETTINGS[row["tier_model_key"]].variable == model_var
            assert rows[row["tier_model_key"]]["vendor_key"] == row["tier_vendor_key"]
            assert "vendor_key" not in row

    def test_each_sampling_row_has_the_control_of_its_loader(self, tmp_path):
        """A number with its kind and its range, a switch for a boolean, and a
        choice of a closed set. An optional number names its empty field."""
        rows = rows_of(client_for(tmp_path, hand_written()))
        numeric = ("numeric", "min", "above", "max", "unset")

        def control(param, fields):
            return [rows[f"sampling.base.{param}"].get(field) for field in fields]

        model_default = "Model default"
        assert control("temperature", numeric) == ["decimal", 0, None, 2, model_default]
        assert control("top_p", numeric) == ["decimal", None, 0, 1, model_default]
        assert control("seed", numeric) == ["integer", None, None, None, "None"]
        assert control("max_output_tokens", numeric) == [
            "integer",
            1,
            None,
            None,
            "Fits the model",
        ]
        assert control("constrain_output", ("switch", "value")) == [True, "true"]
        assert control("structured_output", ("options", "value", "unset")) == [
            ["auto", "native", "tool"],
            "auto",
            None,
        ]

    def test_a_sampling_switch_shows_the_value_its_loader_reads(self, tmp_path):
        rows = rows_of(
            client_for(
                tmp_path, hand_written(), KATRA_SAMPLING_BASE_CONSTRAIN_OUTPUT="FALSE"
            )
        )

        assert rows["sampling.base.constrain_output"]["value"] == "false"

    def test_each_grid_has_one_column_for_each_tier(self, tmp_path):
        """The server states the line of each tier's row, so the page parses no
        key; the warning of the sampling panel follows the certified switch."""
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert set(data["grids"]) == {"tiers", "sampling"}
        for lines in data["grids"].values():
            for line in lines:
                labels = [SETTINGS[key].label for key in line["keys"]]
                assert labels == [
                    f"{tier_label(tier)} {line['label'].lower()}" for tier in TIER_NAMES
                ]
        sampling_lines = {line["label"] for line in data["grids"]["sampling"]}
        assert "Thinking level" not in sampling_lines
        assert SETTINGS[data["certified_row"]].variable == REQUIRE_CERTIFIED_VAR
        [part] = [part for part in data["parts"] if part["id"] == "sampling"]
        assert "withholds the report" in part["certified_warning"]

    def test_the_data_names_each_tier_vendor_row(self, tmp_path):
        """The server states which rows choose a tier's vendor, so the page
        parses no key to find them."""
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert data["vendor_rows"] == [
            tier_setting_key(tier, "vendor") for tier in TIER_NAMES
        ]
        for tier, key in zip(TIER_NAMES, data["vendor_rows"], strict=True):
            assert SETTINGS[key].variable == env_vars_for(tier)[0]

    def test_the_data_lists_each_suggested_model_that_does_not_take_a_param(
        self, tmp_path
    ):
        """The page hides a field by these lists, so each list is the answer
        of ``models_without``, and each model in it maps to the one value that
        it takes (``only_value``). ``test_model_gate`` holds that answer to
        the checks of the build."""
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert set(data["models_without"]) == set(get_args(ProbedParam))
        for param, lists in data["models_without"].items():
            assert set(lists) == set(VENDOR_NAMES)
            for vendor, names in lists.items():
                assert list(names) == list(models_without(vendor, param)), (
                    param,
                    vendor,
                )
                assert set(names) <= set(data["models"][vendor]), (param, vendor)
        without = data["models_without"]
        assert without["thinking"]["openai"]["gpt-4o-2024-08-06"] is None
        assert without["temperature"]["openai"]["gpt-5.6-terra"] == 1

    @pytest.mark.parametrize("value", [1.0, 0.2])
    def test_the_page_refuses_a_saved_temperature_where_the_build_does(
        self, tmp_path, value
    ):
        """Over each suggested model, the page data refuses a saved
        temperature exactly where the build refuses it: the model does not
        take the param, and the value is not the one value that it takes."""
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        for vendor in VENDOR_NAMES:
            without = data["models_without"]["temperature"][vendor]
            page = {
                model
                for model in tool_models(vendor)
                if model in without and without[model] != value
            }
            build = {
                model
                for model in tool_models(vendor)
                if build_refuses(vendor, model, "temperature", value)
            }
            assert page == build, (vendor, value, page ^ build)

    def test_each_node_row_names_its_tier_and_whether_it_uses_its_sampling(
        self, tmp_path
    ):
        """An override uses its tier's sampling unless the sampling file gives
        its node a block of its own. A re-ask reads the block of its critic."""
        sampling = tmp_path / "sampling.toml"
        sampling.write_text(
            DEFAULT_SAMPLING_PATH.read_text()
            + '\n[nodes."critic/stride"]\nmax_output_tokens = 900\n'
        )
        data = page_data(
            client_for(tmp_path, hand_written(), KATRA_SAMPLING=str(sampling)).get(
                "/settings"
            )
        )
        rows = {row["node"]: row for row in data["nodes"]["rows"]}

        assert rows["critic/stride"]["tier_sampling"] is False
        assert rows["recritic/stride"]["tier_sampling"] is False
        assert rows["critic/asvs"]["tier_sampling"] is True
        for node, row in rows.items():
            assert row["tier"] == tier_of_node(node), node

    def test_a_shown_only_entry_carries_its_reason(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["store.job_store"]

        assert row["mark"] == "shows"
        assert row["reason"] == SETTINGS["store.job_store"].reason

    def test_a_vendor_choice_shows_each_display_name_and_sends_the_name(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written()))
        names = {vendor: VENDORS[vendor].display_name for vendor in VENDOR_NAMES}

        for key in ("tiers.base.vendor", "nodes.critic/stride.vendor"):
            assert rows[key]["options"] == list(VENDOR_NAMES)
            assert rows[key]["labels"] == names
        assert "labels" not in rows["tiers.review_independence"]

    def test_review_independence_offers_each_policy(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["tiers.review_independence"]

        assert row["options"] == list(get_args(ReviewIndependence))
        assert (row["value"], row["source"]) == ("shared", "file")

    def test_the_vertex_location_row_suggests_the_reference_locations(self, tmp_path):
        """The Vertex location row carries the locations of
        :data:`~katra.vendors.VERTEX_LOCATIONS` as suggestions, and no other
        row carries suggestions."""
        rows = rows_of(client_for(tmp_path, hand_written()))

        suggesting = {key for key, row in rows.items() if "suggestions" in row}
        assert suggesting == {"credentials.vertex.location"}
        assert rows["credentials.vertex.location"]["suggestions"] == list(
            VERTEX_LOCATIONS
        )


class TestTheSource:
    def test_each_source_shows(self, tmp_path):
        settings = hand_written(KATRA_TIMEOUT_MS="1000")
        rows = rows_of(client_for(tmp_path, settings, KATRA_MAX_SOURCES="5"))

        assert (
            rows["resilience.max_sources"].items()
            >= {
                "value": "5",
                "source": "process",
                "variable": "KATRA_MAX_SOURCES",
            }.items()
        )
        assert (
            rows["resilience.timeout_ms"].items()
            >= {
                "value": "1000",
                "source": "page",
                "shipped": "300000",
            }.items()
        )
        assert (
            rows["resilience.attempts"].items()
            >= {
                "value": "3",
                "source": "file",
            }.items()
        )
        assert (
            rows["certification.require_certified"].items()
            >= {
                "value": "false",
                "source": "default",
            }.items()
        )

    def test_only_a_process_value_names_its_variable(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written(), KATRA_MAX_SOURCES="5"))

        named = {key for key, row in rows.items() if "variable" in row}
        assert named == {"resilience.max_sources"}

    def test_a_tier_shows_none_shipped(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["tiers.base.model"]

        assert row["source"] == "page"
        assert row["shipped"] is None

    def test_a_config_path_moves_the_file_a_value_comes_from(self, tmp_path):
        moved = tmp_path / "resilience.toml"
        moved.write_text(
            DEFAULT_RESILIENCE_PATH.read_text(encoding="utf-8").replace(
                "attempts = 3", "attempts = 4"
            ),
            encoding="utf-8",
        )
        rows = rows_of(
            client_for(tmp_path, hand_written(), KATRA_RESILIENCE=str(moved))
        )

        assert rows["resilience.attempts"]["value"] == "4"
        assert rows["resilience.attempts"]["source"] == "file"

    def test_a_config_path_moves_as_the_loader_reads_it(self, tmp_path):
        """The page reads a config path with the loader's reader, so a path
        with spaces around it names the same file at both."""
        padded = f"  {DEFAULT_RESILIENCE_PATH}  "
        rows = rows_of(client_for(tmp_path, hand_written(), KATRA_RESILIENCE=padded))

        assert ConfigPaths.from_env({RESILIENCE_VAR: padded}).resilience.is_file()
        assert rows["resilience.attempts"]["source"] == "file"

    def test_a_config_path_the_loader_refuses_shows_the_refusal(self, tmp_path):
        """A set-but-empty path stops the startup, and a row of its file shows
        that refusal in place of a value of the shipped file."""
        rows = rows_of(client_for(tmp_path, hand_written(), KATRA_RESILIENCE=""))

        with pytest.raises(ConfigError) as refusal:
            ConfigPaths.from_env({RESILIENCE_VAR: ""})
        row = rows["resilience.attempts"]
        assert (
            row.items()
            >= {
                "value": None,
                "source": "refused",
                "refusal": str(refusal.value),
            }.items()
        )
        assert "file" not in row


class TestSecrets:
    def test_no_key_and_no_key_path_reaches_the_page_or_a_log(self, tmp_path, caplog):
        key_env = secret_env("KATRA_ANTHROPIC_API_KEY_FILE", KEY)
        path = key_env["KATRA_ANTHROPIC_API_KEY_FILE"]
        caplog.set_level(logging.DEBUG)
        client = client_for(tmp_path, hand_written(), **key_env)

        response = client.get("/settings")

        assert KEY not in response.text
        assert path not in response.text
        assert KEY not in caplog.text
        row = {r["key"]: r for r in page_data(response)["rows"]}[
            "credentials.anthropic.api_key"
        ]
        assert row["secret"] is True
        assert row["key_saved"] is True
        assert "value" not in row

    def test_each_secret_row_holds_only_its_state(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written()))

        secret = [
            row
            for key, row in rows.items()
            if PAGE_ROWS[key].stored_row in secret_vars()
        ]
        assert secret
        for row in secret:
            assert {"value", "shipped", "file"}.isdisjoint(row)

    def test_a_missing_key_file_reads_as_no_key(self, tmp_path):
        absent = str(tmp_path / "absent")
        rows = rows_of(
            client_for(tmp_path, hand_written(), KATRA_ANTHROPIC_API_KEY_FILE=absent)
        )

        assert rows["credentials.anthropic.api_key"]["key_saved"] is False

    def test_a_stored_key_reads_as_saved_and_never_shows(self, tmp_path):
        response = client_for(tmp_path, hand_written()).get("/settings")

        row = {r["key"]: r for r in page_data(response)["rows"]}[
            "credentials.anthropic.api_key"
        ]
        assert (row["secret"], row["key_saved"], row["source"]) == (
            True,
            True,
            "page",
        )
        assert TEST_KEYS["KATRA_ANTHROPIC_API_KEY_FILE"] not in response.text

    @pytest.mark.parametrize(
        "url",
        [
            "postgresql+asyncpg://user:PASSWORD@db/jobs",
            "postgresql+asyncpg://user@db/jobs?password=PASSWORD",
            "postgresql+asyncpg://user:PASSWORD@[::1/jobs",
            "postgresql+asyncpg://user:PASS/WORD@db/jobs",
            "postgresql+asyncpg://user:PASS?WORD@db/jobs",
            "postgresql+asyncpg://user:PASS#WORD@db/jobs",
            "postgresql+asyncpg://user:PASS@WORD@db/jobs",
            "postgresql+asyncpg://user:PASS%40WORD@db/jobs",
            "postgresql+asyncpg://user@db/jobs?Password=PASSWORD",
            "postgresql+asyncpg://user:PASSWORD@db:port/jobs",
            "not a scheme://user:PASSWORD@db/jobs",
        ],
    )
    def test_a_url_password_is_withheld(self, tmp_path, url):
        client = memory_client(tmp_path, KATRA_JOB_STORE="sql", KATRA_DATABASE_URL=url)

        response = client.get("/settings")

        assert "PASSWORD" not in response.text
        row = {r["key"]: r for r in page_data(response)["rows"]}["store.database_url"]
        assert row["value"] is None

    def test_a_url_with_no_password_is_shown(self, tmp_path):
        url = "postgresql+asyncpg://user@db/jobs?ssl=require"
        client = memory_client(tmp_path, KATRA_JOB_STORE="sql", KATRA_DATABASE_URL=url)

        response = client.get("/settings")

        row = {r["key"]: r for r in page_data(response)["rows"]}["store.database_url"]
        assert row["value"] == url


#: The store rows that the page shows with no store setting: the default
#: ``sql`` store on SQLite with a filesystem root (ADR 0111).
DEFAULT_SHOWN = [
    "store.job_store",
    "store.retention_days",
    "store.audit_retention_days",
    "store.database_url",
    "store.object_store",
    "store.object_root",
]


class TestWhatTheSelectionShows:
    def test_each_vendor_row_carries_its_vendor_and_the_modes_that_read_it(
        self, tmp_path
    ):
        rows = rows_of(client_for(tmp_path, hand_written()))

        marks = {
            key: (row["vendor"], row.get("modes"))
            for key, row in rows.items()
            if "vendor" in row
        }
        assert marks["credentials.bedrock.mode"] == ("bedrock", None)
        assert marks["credentials.bedrock.api_key"] == ("bedrock", ["api_key"])
        assert marks["credentials.bedrock.region"] == ("bedrock", ["api_key", "iam"])
        assert marks["credentials.vertex.project"] == ("vertex", ["iam"])
        assert marks["charges.openrouter"] == ("openrouter", None)
        assert "credentials.vertex.mode" not in rows
        assert {key for key in rows if key.startswith("credentials.")} <= marks.keys()

    def test_the_data_carries_the_modes_of_each_vendor(self, tmp_path):
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert data["modes"]["bedrock"] == ["api_key", "iam"]
        assert data["modes"]["vertex"] == ["iam"]

    def test_each_iam_vendor_carries_its_setup_command(self, tmp_path):
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        setups = {setup["vendor"]: setup["command"] for setup in data["iam"]}
        assert setups.keys() == {"bedrock", "vertex"}
        assert setups["vertex"] == "gcloud auth application-default login"

    def test_the_default_store_shows_its_database_and_object_root(self, tmp_path):
        """With no store setting, the page shows the SQLite store in the data
        directory, each value marked as a default (ADR 0111)."""
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))
        rows = {row["key"]: row for row in data["rows"]}

        assert store_rows(data["environment_shown"]) == DEFAULT_SHOWN
        assert rows["store.job_store"]["value"] == "sql"
        database = rows["store.database_url"]
        assert database["source"] == "default"
        assert database["value"].startswith("sqlite+aiosqlite:///")
        assert database["value"].endswith("/katra/jobs.db")
        assert rows["store.object_store"]["value"] == "filesystem"

    def test_the_memory_store_shows_no_database_or_object_setting(self, tmp_path):
        data = page_data(
            client_for(tmp_path, hand_written(KATRA_JOB_STORE="memory")).get(
                "/settings"
            )
        )

        assert store_rows(data["environment_shown"]) == [
            "store.job_store",
            "store.retention_days",
            "store.audit_retention_days",
        ]

    def test_the_data_carries_every_store_row(self, tmp_path):
        rows = rows_of(client_for(tmp_path, hand_written()))

        environment = {key for key, row in rows.items() if row["environment"]}
        assert environment == {
            key
            for key, setting in SETTINGS.items()
            if setting.variable in {*store_variables(), *network_variables()}
            and setting.mark != "excluded"
        }
        assert all("restart" not in row for row in rows.values())

    def test_the_sql_store_shows_the_reads_of_its_object_store(self, tmp_path):
        shown = store_shown_of(
            memory_client(
                tmp_path,
                KATRA_JOB_STORE="sql",
                KATRA_OBJECT_STORE="filesystem",
            )
        )

        assert {"store.database_url", "store.object_store", "store.object_root"} <= (
            shown
        )
        assert "store.object_bucket" not in shown

    def test_the_gcs_store_shows_only_the_settings_it_reads(self, tmp_path):
        client = memory_client(
            tmp_path, KATRA_JOB_STORE="sql", KATRA_OBJECT_STORE="gcs"
        )

        assert {
            key for key in store_shown_of(client) if key.startswith("store.object_")
        } == {
            "store.object_store",
            "store.object_bucket",
            "store.object_credentials",
        }


def test_a_certified_run_puts_the_note_on_the_rows_of_its_selection():
    """The app over the tiers and the sampling of one Deployment notes each
    row whose change makes runs uncertified, after a certified run."""
    store = memory_store()
    seed_finished_run(store, CertifyResult(certified=True))
    tiers = LoadedTiers.of(Deployment.from_env(env=TEST_TIER_ENV))
    app = create_app(startup_for(tiers), Workspace(store=store))
    client = TestClient(app, base_url=LOOPBACK)

    rows = rows_of(client)
    noted = {key for key, row in rows.items() if row["note"]}

    assert tier_setting_key("strong", "model") in noted
    assert sampling_key("strong", "temperature") in noted
    assert {row["note"] for row in rows.values()} == {
        "",
        UNCERTIFIED_NOTE,
    }


def test_the_page_places_each_resilience_field_and_each_menu_anchor():
    """``LIMIT_FIELDS`` places each field of ``resilience.ENV_OVERRIDES``, and the
    Deployment entries of the Settings menu open each section of the page.
    Each section has a part, or a status line in its place. A part of no
    section shows only on another page."""
    from katra import resilience
    from webapp.admin_pages import ADMIN_MENU

    assert LIMIT_FIELDS.keys() == resilience.ENV_OVERRIDES.keys()
    anchors = {
        path.partition("#")[2]
        for _, entries in ADMIN_MENU
        for _, path in entries
        if path.startswith("/settings#")
    }
    assert anchors == SECTIONS.keys()
    assert {part.section for part in PARTS.values()} - {None} == {
        name for name, section in SECTIONS.items() if section.status is None
    }
    assert all(
        part.kind == "other_page" for part in PARTS.values() if part.section is None
    )


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        (
            sandbox.Landlock("on", 8),
            (
                "The diagram reader runs under the seccomp filter, the Node"
                " permission model and Landlock (ABI 8)."
            ),
        ),
        (
            sandbox.Landlock("off", errno.EOPNOTSUPP),
            (
                "The diagram reader runs under the seccomp filter and the Node"
                " permission model. Landlock is not available: the kernel of"
                " this host has Landlock, but does not turn it on at boot."
            ),
        ),
    ],
)
def test_the_reader_section_shows_the_limits_of_the_reader(
    tmp_path, monkeypatch, answer, shown
):
    """The Diagram reader section shows the line of
    :func:`katra.host_needs.reader_status`, which the start log also writes."""
    monkeypatch.setattr(sandbox, "landlock", lambda: answer)
    data = page_data(client_for(tmp_path).get("/settings"))

    [reader] = [section for section in data["sections"] if section["id"] == "reader"]
    assert reader["status"] == shown == reader_status()
    assert all(
        section["status"] is None
        for section in data["sections"]
        if section is not reader
    )


@pytest.mark.parametrize(
    ("value", "shown"), [("1", "true"), ("TRUE", "true"), ("0", "false")]
)
def test_a_switch_shows_the_state_that_the_loader_reads(tmp_path, value, shown):
    """A process value of an on/off setting reaches the page as ``"true"`` or
    ``"false"``, as ``env_flag`` reads it."""
    rows = rows_of(client_for(tmp_path, hand_written(), KATRA_REQUIRE_CERTIFIED=value))

    assert rows["certification.require_certified"]["value"] == shown


def store_rows(keys: list[str]) -> list[str]:
    return [key for key in keys if key.startswith("store.")]


def store_shown_of(client) -> set[str]:
    return set(store_rows(page_data(client.get("/settings"))["environment_shown"]))


@pytest.mark.parametrize(
    ("env", "key_file_shown"),
    [
        ({}, False),
        ({TLS_CERT_FILE_VAR: "/etc/katra/cert.pem"}, True),
        ({TLS_KEY_FILE_VAR: "/etc/katra/key.pem"}, True),
    ],
)
def test_the_tls_key_file_shows_only_beside_a_tls_file(env, key_file_shown):
    shown = settings_view_module._environment_keys(env)

    assert ("network.tls_key_file" in shown) is key_file_shown
    assert "network.tls_cert_file" in shown


class TestModelSuggestions:
    def test_the_suggestions_come_from_the_model_gate(self, tmp_path):
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert data["models"] == {
            vendor: list(tool_models(vendor)) for vendor in VENDOR_NAMES
        }

    def test_each_suggestion_is_a_chat_model_that_calls_tools(self):
        import litellm

        names = tool_models("anthropic")

        assert names
        for name in names:
            info = (
                litellm.model_cost.get(name) or litellm.model_cost[f"anthropic/{name}"]
            )
            assert info["mode"] == "chat"
            assert info["supports_function_calling"]

    def test_no_suggestion_names_a_variant_only_the_batch_api_serves(self):
        names = [name for vendor in VENDOR_NAMES for name in tool_models(vendor)]

        assert not [name for name in names if name.lower().endswith(":batch")]

    def test_a_model_outside_the_map_serves_without_a_refusal(self, tmp_path):
        settings = hand_written(
            KATRA_MODEL_STRONG_VENDOR="anthropic",
            KATRA_MODEL_STRONG_MODEL="claude-sonnet-5-5",
        )
        client = client_for(tmp_path, settings)

        assert "claude-sonnet-5-5" not in tool_models("anthropic")
        assert client.get("/").status_code == 200
        assert rows_of(client)["tiers.strong.model"]["value"] == "claude-sonnet-5-5"


def overrides_file(tmp_path, overrides: str):
    """A copy of the shipped model tier file with ``overrides`` after it."""
    tiers = tmp_path / "model_tiers.toml"
    shipped = REPO_ROOT / "config" / "model_tiers.toml"
    tiers.write_text(shipped.read_text(encoding="utf-8") + overrides, encoding="utf-8")
    return tiers


def nodes_of(client) -> dict:
    return page_data(client.get("/settings"))["nodes"]


class TestTheNodeRows:
    """One row for each LLM node, with the keys of its tier rows and of its
    override rows (ADR 0170), and one shown-only row for each lane override."""

    def test_each_node_has_the_keys_of_its_tier_and_its_override(self, tmp_path):
        nodes = nodes_of(client_for(tmp_path, hand_written()))

        rows = {row["node"]: row for row in nodes["rows"]}
        assert list(rows) == list(LLM_NODES)
        assert nodes["file"] == str(DEFAULT_MODEL_TIERS_PATH)
        assert nodes["refusal"] is None
        assert rows["extract"] == {
            "node": "extract",
            "tier_label": "Base tier",
            "tier_vendor_key": "tiers.base.vendor",
            "tier_model_key": "tiers.base.model",
            "vendor_key": "nodes.extract.vendor",
            "model_key": "nodes.extract.model",
            "follows": None,
            "tier": "base",
            "tier_sampling": True,
        }

    @pytest.mark.parametrize("framework", FRAMEWORK_NAMES)
    def test_a_re_ask_follows_its_critic_and_has_no_override_rows(
        self, tmp_path, framework
    ):
        rows = {
            row["node"]: row
            for row in nodes_of(client_for(tmp_path, hand_written()))["rows"]
        }

        critic, recritic = (
            tier_key(role, framework) for role in ("critic", "recritic")
        )
        assert rows[critic]["vendor_key"] == f"nodes.{critic}.vendor"
        assert rows[critic]["follows"] is None
        assert rows[recritic]["follows"] == critic
        assert rows[recritic]["vendor_key"] is rows[recritic]["model_key"] is None

    def test_a_file_override_is_the_value_of_its_rows(self, tmp_path):
        tiers = overrides_file(
            tmp_path,
            '\n[nodes."critic/stride"]\nvendor = "anthropic"\n'
            'model = "claude-opus-5"\n',
        )
        rows = rows_of(
            client_for(tmp_path, hand_written(), KATRA_TIERS_FILE=str(tiers))
        )

        vendor, model = (
            rows["nodes.critic/stride.vendor"],
            rows["nodes.critic/stride.model"],
        )
        assert (vendor["value"], vendor["source"]) == ("anthropic", "file")
        assert (model["value"], model["source"]) == ("claude-opus-5", "file")
        assert rows["nodes.critic/asvs.vendor"]["value"] is None

    def test_a_lane_shows_only_with_an_override_after_its_analysis(self, tmp_path):
        lane = lane_key("stride", "spoofing")
        tiers = overrides_file(
            tmp_path,
            f'\n[nodes."{lane}"]\nvendor = "openai"\nmodel = "gpt-4.1"\n',
        )
        plain = [
            row["node"]
            for row in nodes_of(client_for(tmp_path, hand_written()))["rows"]
        ]
        client = client_for(tmp_path, hand_written(), KATRA_TIERS_FILE=str(tiers))

        data = page_data(client.get("/settings"))

        nodes = [row["node"] for row in data["nodes"]["rows"]]
        assert lane not in plain
        assert nodes.index(lane) == nodes.index("analyze/stride") + 1
        assert data["nodes"]["rows"][nodes.index(lane)] == {
            "node": lane,
            "lane": {"vendor": "openai", "model": "gpt-4.1"},
            "tier": "strong",
            "tier_sampling": True,
        }
        assert data["lane_vendors"] == ["openai"]

    def test_a_file_the_loader_refuses_shows_the_refusal_and_no_lane(self, tmp_path):
        nodes = nodes_of(client_for(tmp_path))

        assert [row["node"] for row in nodes["rows"]] == list(LLM_NODES)
        assert "no vendor selected" in nodes["refusal"]
        assert nodes["file"] == str(DEFAULT_MODEL_TIERS_PATH)

    def test_a_path_the_loader_refuses_names_no_file(self, tmp_path):
        nodes = nodes_of(client_for(tmp_path, hand_written(), KATRA_TIERS_FILE=""))

        assert nodes["refusal"]
        assert nodes["file"] is None


class TestAnEngineThatDoesNotBuild:
    def test_a_new_install_serves_the_page_with_no_error(self, tmp_path):
        """The shipped config selects no vendor: the page shows the steps of
        a new install, not the error of the loader."""
        client = client_for(tmp_path)

        response = client.get("/settings")

        assert response.status_code == 200
        assert page_data(response)["engine"] == "no_vendor"
        assert page_data(response)["error"] is None

    def test_a_failed_build_serves_the_page_with_the_loader_message(self, tmp_path):
        client = client_for(tmp_path, hand_written(), KATRA_TIERS_FILE="")

        data = page_data(client.get("/settings"))

        assert data["engine"] == "failed"
        assert data["error"]
        assert data["failure"] == {
            "words": "A setting does not load.",
            "place": {"words": "the Settings page", "path": "/settings"},
        }

    def test_a_built_engine_shows_no_banner(self, tmp_path):
        client = client_for(tmp_path, hand_written())

        data = page_data(client.get("/settings"))

        assert data["engine"] == "ready"
        assert data["error"] is None

    def test_a_new_install_sends_the_form_to_the_models_section(self, tmp_path):
        response = client_for(tmp_path).get("/", follow_redirects=False)

        assert response.status_code == 303
        assert response.headers["location"] == "/settings#models"

    def test_each_row_carries_an_anchor_of_its_own(self, tmp_path):
        """A link to a row, such as the one of the diagnostic page, reaches
        one row."""
        rows = rows_of(client_for(tmp_path, hand_written()))

        assert len({row["anchor"] for row in rows.values()}) == len(rows)

    def test_an_unknown_row_shows_its_key(self, tmp_path):
        client = client_for(tmp_path, hand_written(KATRA_RENAMED="1"))

        data = page_data(client.get("/settings"))

        assert data["unknown"] == [{"key": "KATRA_RENAMED"}]
        assert "KATRA_RENAMED" in data["error"]
        assert rows_of(client)["tiers.base.model"]["source"] == "page"


class TestTheRevisionAndTheKey:
    def test_the_data_carries_the_settings_revision(self, tmp_path):
        data = page_data(client_for(tmp_path, hand_written()).get("/settings"))

        assert (data["revision"], data["reset"]) == (1, None)

    def test_a_key_that_does_not_match_the_stored_key_id_offers_the_reset(
        self, tmp_path
    ):
        store = seeded_store(hand_written(), TEST_KEYS, key=SecretKey(b"o" * 32))
        client = settings_client(tmp_path, store=store)

        data = page_data(client.get("/settings"))

        assert data["reset"] == [
            "Anthropic API key",
            "OpenAI API key",
            "Each client secret of an identity source",
        ]
        assert "KATRA_SECRET_KEY_FILE" in data["error"]
        assert client.get("/").status_code == 503

    def test_a_store_setting_shows_only(self, tmp_path):
        row = rows_of(client_for(tmp_path, hand_written()))["store.job_store"]

        assert (row["mark"], row["environment"]) == ("shows", True)
        assert "process environment" in row["reason"]


class TestLoopbackControls:
    def test_a_rebound_host_is_refused(self, tmp_path):
        client = TestClient(create_app(env=env_in(tmp_path)))

        assert client.get("/settings").status_code == 400

    def test_the_policy_grants_script_style_and_its_own_origin(self, tmp_path):
        csp = client_for(tmp_path).get("/settings").headers["Content-Security-Policy"]

        assert "script-src 'nonce-" in csp
        assert "connect-src 'self'" in csp

    @pytest.mark.parametrize("path", ["/", "/settings"])
    def test_the_first_run_nav_links_to_it(self, tmp_path, path):
        client = client_for(tmp_path, hand_written())

        assert '<a id="settings-nav" href="/settings"' in client.get(path).text


#: The page key of each network setting.
NETWORK_KEYS = {
    "network.public_origin",
    "network.bind",
    "network.port",
    "network.tls_cert_file",
    "network.tls_key_file",
    "network.trusted_proxies",
    "network.tls_termination",
}


class TestTheSettingsPage:
    """Only the process environment sets a network setting (ADR 0154)."""

    def test_each_network_setting_shows_read_only_with_its_source(self, tmp_path):
        rows = rows_of(client_for(tmp_path, KATRA_BIND="0.0.0.0"))
        network = {key: row for key, row in rows.items() if key.startswith("network.")}
        assert set(network) == NETWORK_KEYS
        assert {row["mark"] for row in network.values()} == {"shows"}
        shown = {key: (row["value"], row["source"]) for key, row in network.items()}
        assert shown["network.bind"] == ("0.0.0.0", "process")
        assert shown["network.public_origin"] == ("http://localhost:8000", "default")
        assert shown["network.port"] == ("8000", "default")
        assert shown["network.tls_termination"] == ("app", "default")

    def test_the_tls_termination_shows_its_process_value(self):
        """The page reads the value of the process environment, as the start
        check does (ADR 0154)."""
        stored = StoredSettings(1, {}, {}, None, None)
        env = {
            PUBLIC_ORIGIN_VAR: "https://katra.example.com",
            BIND_VAR: "0.0.0.0",
            TLS_TERMINATION_VAR: "platform",
        }
        row = settings_view_module.setting_values(
            env, stored, ["network.tls_termination"]
        )["network.tls_termination"]
        assert (row["value"], row["source"]) == ("platform", "process")

    def test_a_save_refuses_a_network_setting(self, tmp_path):
        client = client_for(tmp_path)
        revision = page_data(client.get("/settings"))["revision"]
        answer = client.post(
            "/settings",
            json={
                "revision": revision,
                "changes": {"network.public_origin": "https://katra.example.com"},
            },
            headers=SAME_ORIGIN,
        )
        assert answer.status_code == 422
        assert [error["key"] for error in answer.json()["errors"]] == [
            "network.public_origin"
        ]
