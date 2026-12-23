"""The settings directory, the value rule and the settings rows of the job
store under the process environment (ADRs 0092, 0153).

The loader tests drive the reader, the value rule and the merge. The app
tests drive :func:`webapp.main.create_app` with an environment mapping and a
settings directory, and read only the HTTP response.
"""

from __future__ import annotations

import os
import socket
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from katra.config_files import (
    MAX_VALUE_CHARS,
    SETTINGS_DIR_VAR,
    create_private,
    data_dir,
    read_secret,
    settings_dir,
    value_refusal,
)
from katra.deployment import Deployment
from katra.errors import ConfigError
from katra.jobs import JobRecord
from katra.secret_key import (
    LoadedKeys,
    SecretKey,
    SecretKeyError,
    encrypt,
    stored_secrets,
)
from katra.settings_variables import (
    RETIRED_EXPERIMENTS,
    SettingsRowError,
    deployment_variables,
    overridden,
    settings_env,
)
from katra.sources import Source
from tests.factories import (
    TEST_CREDENTIAL_ENV,
    TEST_TIER_ENV,
    admit,
    in_thread,
    memory_store,
    sample_report,
    sample_selection,
)
from tests.test_webapp import LOOPBACK
from webapp.cell import Startup, build_startup
from webapp.main import create_app
from webapp.settings_page import SETTINGS
from webapp.workspace import Workspace

#: A model that no fixture sets and that the model list suggests, so a page
#: that names it read the file, and a save of it builds.
OTHER_MODEL = "gpt-4.1"

#: Each value form that the value rule refuses, with a marker that a message
#: must never repeat.
REFUSED_VALUES = {
    "backslash": "SECRET\\x",
    "dollar": "SECRET$HOME",
    "leading space": " SECRET",
    "trailing space": "SECRET ",
    "tab": "SE\tCRET",
    "single quote": "'SECRET'",
    "double quote": '"SECRET"',
    "too long": "SECRET" + "x" * MAX_VALUE_CHARS,
}

KEY = SecretKey(bytes(range(32)))


def private_file(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    path.chmod(mode)
    return path


def env_in(directory: Path, **process: str) -> dict[str, str]:
    """A process environment whose settings directory is ``directory``."""
    return {SETTINGS_DIR_VAR: str(directory), **process}


def fail_directory_fsync(monkeypatch, after: Path) -> None:
    """Make each ``fsync`` of a directory raise once ``after`` exists."""
    fsync = os.fsync

    def failing_on_a_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) and after.exists():
            raise OSError(5, "Input/output error")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_on_a_directory)


class TestPrivateFiles:
    def test_a_new_file_is_private_and_never_replaces_one(self, tmp_path):
        path = tmp_path / "katra" / "key"

        create_private(path, b"first")
        with pytest.raises(FileExistsError):
            create_private(path, b"second")

        assert path.read_bytes() == b"first"
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700

    def test_a_failed_directory_fsync_keeps_the_whole_file(self, tmp_path, monkeypatch):
        """A reader can hold the file once it has its name, so it stays."""
        path = tmp_path / "key"
        fail_directory_fsync(monkeypatch, after=path)

        with pytest.raises(OSError, match="Input/output error"):
            create_private(path, b"first")

        assert path.read_bytes() == b"first"


class TestTheSettingsDirectory:
    def test_the_variable_moves_it(self, tmp_path):
        assert settings_dir({SETTINGS_DIR_VAR: str(tmp_path)}) == tmp_path

    def test_it_sits_under_an_absolute_xdg_config_home(self, tmp_path):
        assert settings_dir({"XDG_CONFIG_HOME": str(tmp_path)}) == tmp_path / "katra"

    @pytest.mark.parametrize("xdg", [None, "", "relative/config"])
    def test_it_falls_back_to_dot_config(self, xdg):
        env = {} if xdg is None else {"XDG_CONFIG_HOME": xdg}
        assert settings_dir(env) == Path.home() / ".config" / "katra"


class TestTheDataDirectory:
    def test_it_sits_under_an_absolute_xdg_data_home(self, tmp_path):
        assert data_dir({"XDG_DATA_HOME": str(tmp_path)}) == tmp_path / "katra"

    @pytest.mark.parametrize("xdg", [None, "", "relative/data"])
    def test_it_falls_back_to_dot_local_share(self, xdg):
        env = {} if xdg is None else {"XDG_DATA_HOME": xdg}
        assert data_dir(env) == Path.home() / ".local" / "share" / "katra"


class TestTheValueRule:
    @pytest.mark.parametrize("value", ["", "gpt-4.1", "a b", "/tmp/key", "x" * 4096])
    def test_it_passes_a_plain_value(self, value):
        assert value_refusal(value) is None

    @pytest.mark.parametrize("value", REFUSED_VALUES.values(), ids=REFUSED_VALUES)
    def test_it_refuses_each_form_and_never_repeats_the_value(self, value):
        refusal = value_refusal(value)
        assert refusal is not None
        assert "SECRET" not in refusal


class TestTheMerge:
    def test_a_row_adds_its_value(self):
        env = settings_env(
            {"PATH": "/usr/bin"}, {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL}, {}
        )
        assert env["KATRA_MODEL_BASE_MODEL"] == OTHER_MODEL
        assert env["PATH"] == "/usr/bin"

    def test_the_process_environment_overrides_a_row(self):
        env = settings_env(
            {"KATRA_MODEL_BASE_MODEL": "gpt-4.1-mini"},
            {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL},
            {},
        )
        assert env["KATRA_MODEL_BASE_MODEL"] == "gpt-4.1-mini"

    def test_an_unknown_row_is_refused_by_its_key(self):
        with pytest.raises(
            SettingsRowError,
            match="KATRA_RENAMED is not a setting that this version reads",
        ):
            settings_env({}, {"KATRA_TIMEOUT_MS": "1000", "KATRA_RENAMED": "1"}, {})

    def test_the_row_of_a_retired_experiment_stops_no_build(self):
        """A value left set is ignored, as in the process environment. No
        loader reads a retired variable."""
        rows = hand_written(**dict.fromkeys(RETIRED_EXPERIMENTS, "true"))

        assert RETIRED_EXPERIMENTS.isdisjoint(deployment_variables())
        assert Deployment.from_env(settings_env({}, rows, {})).carried_frameworks

    def test_a_row_cannot_move_the_settings_directory(self):
        with pytest.raises(SettingsRowError, match=f"{SETTINGS_DIR_VAR} is not"):
            settings_env({}, {SETTINGS_DIR_VAR: "/elsewhere"}, {})

    @pytest.mark.parametrize("value", REFUSED_VALUES.values(), ids=REFUSED_VALUES)
    def test_the_value_rule_refuses_a_row(self, value):
        with pytest.raises(
            SettingsRowError, match="the stored KATRA_MODEL_BASE_MODEL "
        ) as caught:
            settings_env({}, {"KATRA_MODEL_BASE_MODEL": value}, {})
        assert "SECRET" not in str(caught.value)

    @pytest.mark.parametrize("value", REFUSED_VALUES.values(), ids=REFUSED_VALUES)
    def test_the_value_rule_refuses_a_process_variable(self, value):
        with pytest.raises(
            SettingsRowError,
            match="KATRA_MODEL_BASE_MODEL in the process environment ",
        ) as caught:
            settings_env({"KATRA_MODEL_BASE_MODEL": value}, {}, {})
        assert "SECRET" not in str(caught.value)

    def test_the_value_rule_reads_only_the_deployment_variables(self):
        process = {"PS1": "\\u@\\h$ "}
        assert dict(settings_env(process, {}, {})) == process


class TestAStoredSecret:
    VAR = "KATRA_ANTHROPIC_API_KEY_FILE"

    def test_the_secret_reader_reads_it_and_no_value_holds_it(self):
        env = settings_env({}, {}, {self.VAR: "sk-stored"})

        assert read_secret(env, self.VAR, ConfigError) == "sk-stored"
        assert self.VAR not in env
        assert "sk-stored" not in repr(env)

    def test_a_process_file_overrides_the_stored_secret(self, tmp_path):
        path = private_file(tmp_path / "key", "sk-file\n")
        env = settings_env({self.VAR: str(path)}, {}, {self.VAR: "sk-stored"})

        assert read_secret(env, self.VAR, ConfigError) == "sk-file"

    def test_the_deployment_keeps_the_stored_secret(self):
        env = settings_env(TEST_TIER_ENV, {}, {self.VAR: "sk-stored"})

        deployment = Deployment.from_env(env)

        assert read_secret(deployment.env, self.VAR, ConfigError) == "sk-stored"

    def test_each_ciphertext_decrypts_under_its_key(self):
        sealed = encrypt(KEY, self.VAR, "ciphertext", "sk-1")
        keys = LoadedKeys(None, KEY, None)

        assert stored_secrets({self.VAR: sealed}, keys) == {self.VAR: "sk-1"}

    def test_a_ciphertext_with_no_loaded_key_names_the_setting_to_set(self):
        sealed = encrypt(KEY, self.VAR, "ciphertext", "sk-1")

        with pytest.raises(SecretKeyError, match="KATRA_SECRET_KEY_FILE") as caught:
            stored_secrets({self.VAR: sealed}, LoadedKeys(None, None, None))
        assert "reset" in str(caught.value)

    def test_a_copied_ciphertext_names_its_setting(self):
        sealed = encrypt(KEY, "KATRA_OPENAI_API_KEY_FILE", "ciphertext", "sk-1")

        with pytest.raises(SecretKeyError, match=f"{self.VAR} fails its check"):
            stored_secrets({self.VAR: sealed}, LoadedKeys(KEY, None, None))


#: The keys of ``TEST_CREDENTIAL_ENV``, as the job store holds them.
TEST_KEYS = {
    "KATRA_ANTHROPIC_API_KEY_FILE": "sk-ant-not-a-real-key",
    "KATRA_OPENAI_API_KEY_FILE": "sk-not-a-real-key",
}


def hand_written(**overrides: str) -> dict[str, str]:
    """The settings rows that select every tier and its credentials, without
    the keys (:data:`TEST_KEYS`)."""
    return {
        **TEST_TIER_ENV,
        **{
            var: value
            for var, value in TEST_CREDENTIAL_ENV.items()
            if var not in TEST_KEYS
        },
        **overrides,
    }


def key_in(directory: Path) -> SecretKey:
    """:data:`KEY` as the generated ``secret.key`` of ``directory``."""
    path = directory / "secret.key"
    if not path.exists():
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(KEY.material)
        path.chmod(0o600)
    return KEY


def seeded_store(
    rows: Mapping[str, str],
    keys: Mapping[str, str] = MappingProxyType({}),
    key: SecretKey = KEY,
    process_env: Mapping[str, str] = MappingProxyType({}),
):
    """A ``memory`` store that holds ``rows`` and each key of ``keys``,
    encrypted under ``key``, at revision 1, built from ``process_env``."""
    store = memory_store(**process_env)
    changes: dict[str, str | bytes] = {
        **rows,
        **{var: encrypt(key, var, "ciphertext", text) for var, text in keys.items()},
    }
    if changes:
        in_thread(store.settings.save(0, changes, entry=None))
    return store


def settings_client(
    directory: Path,
    process: Mapping[str, str] = MappingProxyType({}),
    build: Callable[[Mapping[str, str]], Startup] = build_startup,
    *,
    rows: Mapping[str, str] | None = None,
    keys: Mapping[str, str] | None = None,
    store=None,
) -> TestClient:
    """A client of the app on the settings directory ``directory``, with the
    variables of ``process`` in the process environment. The store holds
    ``rows`` and ``keys``, by default :data:`TEST_KEYS` where ``rows`` is
    given, under :data:`KEY` as the generated key of ``directory``."""
    key_in(directory)
    env = env_in(directory, **process)
    if store is None:
        if keys is None:
            keys = {} if rows is None else TEST_KEYS
        store = seeded_store(rows or {}, keys, process_env=env)
    app = create_app(workspace=Workspace(store=store), env=env, build=build)
    return TestClient(app, base_url=LOOPBACK)


def settings_app(
    directory: Path,
    rows: Mapping[str, str],
    keys: Mapping[str, str] = TEST_KEYS,
    **process: str,
):
    """The app on the settings directory ``directory`` over a store that holds
    ``rows`` and ``keys``, with ``process`` in the process environment, and
    the store."""
    key_in(directory)
    env = env_in(directory, **process)
    store = seeded_store(rows, keys, process_env=env)
    app = create_app(workspace=Workspace(store=store), env=env)
    return app, store


def stored(store):
    """The settings rows that ``store`` holds."""
    return in_thread(store.settings.read())


def seed_finished_run(store, certification) -> None:
    """Put a completed job of the default selection, holding
    ``certification``, in ``store``: the newest finished run that the
    Settings page reads."""
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="alice",
        sources=[Source.description("A web app talks to a database.")],
        frameworks=sample_selection(),
    )
    record.transition("running")
    record.report = sample_report()
    record.certification = certification
    record.transition("completed")
    in_thread(admit(store, record))


class TestTheFirstRunApp:
    def test_it_runs_on_the_stored_settings(self, tmp_path):
        client = settings_client(
            tmp_path, rows=hand_written(KATRA_MODEL_BASE_MODEL=OTHER_MODEL)
        )

        page = client.get("/")

        assert page.status_code == 200
        assert "Run configuration" not in page.text
        assert OTHER_MODEL in client.get("/settings").text

    def test_it_carries_what_the_rows_name(self, tmp_path):
        client = settings_client(
            tmp_path, rows=hand_written(KATRA_FRAMEWORKS_CARRIED="stride")
        )

        page = client.get("/")

        assert page.status_code == 200
        assert 'value="stride"' in page.text
        assert 'value="asvs"' not in page.text

    def test_the_process_environment_overrides_a_row(self, tmp_path):
        client = settings_client(
            tmp_path,
            {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL},
            rows=hand_written(KATRA_MODEL_BASE_MODEL="gpt-4.1-mini"),
        )

        rows = {row["key"]: row for row in page_rows(client)}

        assert client.get("/").status_code == 200
        assert rows["tiers.base.model"]["value"] == OTHER_MODEL
        assert rows["tiers.base.model"]["source"] == "process"

    def test_the_page_shows_the_override_that_the_deployment_reads(self, tmp_path):
        """The page marks a row ``process`` exactly where
        :func:`~katra.settings_variables.overridden` takes the process value,
        the rule that the Deployment reads through ``settings_env``."""
        process = {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL, "KATRA_TIMEOUT_MS": "5000"}
        rows = hand_written(KATRA_MODEL_BASE_MODEL="gpt-4.1-mini")
        client = settings_client(tmp_path, process, rows=rows)
        env = env_in(tmp_path, **process)

        from_process = {
            var
            for var, value in overridden(env, rows).items()
            if var in env and value == env[var]
        }
        shown = {
            SETTINGS[row["key"]].variable
            for row in page_rows(client)
            if row["source"] == "process"
        }

        assert shown == from_process == set(process)
        assert settings_env(env, rows, {})["KATRA_MODEL_BASE_MODEL"] == OTHER_MODEL

    def test_an_unknown_row_empties_the_cell_and_names_the_key(self, tmp_path, caplog):
        client = settings_client(tmp_path, rows=hand_written(KATRA_RENAMED="1"))

        page = client.get("/")

        assert page.status_code == 503
        assert "KATRA_RENAMED is not a setting" in page.text
        assert socket.gethostname() in caplog.text
        assert "KATRA_RENAMED" in caplog.text

    def test_a_saved_router_name_empties_the_cell_and_says_what_to_write(
        self, tmp_path
    ):
        """An install that saved the name before the rule refused it starts, and
        the administrator can open the Settings page to change the name."""
        rows = hand_written(
            KATRA_MODEL_BASE_VENDOR="openrouter",
            KATRA_MODEL_BASE_MODEL="openrouter/auto",
            KATRA_MODEL_CHARGES_OPENROUTER="direct",
        )
        client = settings_client(tmp_path, rows=rows)

        page = client.get("/")

        assert page.status_code == 503
        assert "tiers.base.model: is not a model build" in page.text
        assert "write the full name of one model" in page.text
        assert client.get("/settings").status_code == 200
        [row] = [row for row in page_rows(client) if row["key"] == "tiers.base.model"]
        assert row["value"] == "openrouter/auto"

    def test_a_refused_value_empties_the_cell_without_the_value(self, tmp_path):
        client = settings_client(
            tmp_path, rows=hand_written(KATRA_MODEL_BASE_MODEL="SECRET\\x")
        )

        page = client.get("/")

        assert page.status_code == 503
        assert "KATRA_MODEL_BASE_MODEL holds a" in page.text
        assert "SECRET" not in page.text

    def test_no_code_reads_a_settings_env_file(self, tmp_path):
        private_file(tmp_path / "settings.env", "KATRA_MODEL_BASE_MODEL=gpt-9-file\n")
        client = settings_client(tmp_path, rows=hand_written())

        assert client.get("/").status_code == 200
        assert "gpt-9-file" not in client.get("/settings").text


def page_rows(client) -> list[dict]:
    from tests.test_webapp import _island

    return _island(client.get("/settings").text, "settings")["rows"]
