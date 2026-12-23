"""A save on the Settings page, the settings revision of each request, the
stored keys and the reset of the lost secrets (#1776, ADRs 0093, 0150, 0153, 0154).

Each test builds the app on a ``memory`` store that holds the settings rows,
with a settings directory in ``tmp_path`` and a process environment of its
own, and reads the HTTP surface and the store. The build checks each mapping
with the real loaders and the real runner, which makes no provider call, and
then runs each job on a stub runner, so a test reads which Deployment ran a
job.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from evals.harness.paths import REPO_ROOT
from katra import model_gate, secret_key
from katra.audit import AuditRow
from katra.audit_records import stored_row
from katra.certification import CertifyResult, UncertifiedNode
from katra.claims import FRAMEWORK_NAMES
from katra.model_gate import ModelGateError, SamplingRefused, tool_models
from katra.model_tiers import REVIEW_INDEPENDENCE_VAR, node_env_vars_for
from katra.offline import OFFLINE_ENV
from katra.secret_key import SecretKey, decrypt, encrypt, key_id_of
from katra.settings_variables import RETIRED_EXPERIMENTS
from katra.sql_store import audit_records as audit_records_table
from katra.sql_store import sessions as sessions_table
from katra.vendors import VENDOR_NAMES
from tests.factories import TEST_TIER_ENV, refuse_to_make_a_key
from tests.test_runtime_certification import FP_A, CertifyingRunner
from tests.test_settings_env import (
    KEY,
    OTHER_MODEL,
    TEST_KEYS,
    env_in,
    key_in,
    seeded_store,
)
from tests.test_settings_env import hand_written as _hand_written
from tests.test_webapp import LOOPBACK, SAME_ORIGIN, posted, run_to_completion
from tests.test_webapp_cell import Recording
from tests.test_webapp_questions import PausingRunner, shown_list, start
from tests.test_webapp_settings import page_data, rows_of
from webapp import settings_save
from webapp.cell import Startup, build_startup
from webapp.main import create_app
from webapp.settings_save import MAX_SETTINGS_SAVE_BYTES
from webapp.settings_view import RESET_WORDS
from webapp.workspace import Workspace

#: The ``strong`` tier on Anthropic, so a tier uses the Anthropic key that most
#: tests here save and keep.
STRONG_ON_ANTHROPIC = {
    "KATRA_MODEL_STRONG_VENDOR": "anthropic",
    "KATRA_MODEL_STRONG_MODEL": "claude-opus-5",
}
ANTHROPIC = "KATRA_ANTHROPIC_API_KEY_FILE"
OPENAI = "KATRA_OPENAI_API_KEY_FILE"
#: A key that no fixture holds, so a page, a log or a row that carries it
#: leaked it.
NEW_KEY = "sk-ant-a-new-key-the-page-never-shows"
#: The certification of a run whose every fingerprint is blessed.
CERTIFIED = CertifyResult(certified=True)


def hand_written(**overrides: str) -> dict[str, str]:
    """The rows with a tier on each vendor whose key a test keeps."""
    return _hand_written(**(STRONG_ON_ANTHROPIC | overrides))


BASE_MODEL = TEST_TIER_ENV["KATRA_MODEL_BASE_MODEL"]


def test_the_other_model_is_one_the_list_suggests():
    assert OTHER_MODEL != BASE_MODEL
    assert OTHER_MODEL in tool_models("openai")


class Builds:
    """The build of each Deployment: the real one, then a stub runner from
    ``runner()`` in place of the real runner.

    The real runner of each selection is still built, so the check of the
    selection holds. ``models`` holds the base model of each Deployment that
    built, and ``runners`` its stub runner.
    """

    def __init__(self, runner=Recording) -> None:
        self.runner = runner
        self.models: list[str] = []
        self.runners: list = []

    def __call__(self, env) -> Startup:
        startup = build_startup(env)
        if startup.settings is None:
            return startup
        assert startup.loaded is not None
        real, stub = startup.settings.runner_for, self.runner()
        self.models.append(startup.loaded.config.tiers["base"].model)
        self.runners.append(stub)

        def runner_for(selection, entry):
            real(selection, entry)
            return stub

        return replace(
            startup, settings=replace(startup.settings, runner_for=runner_for)
        )


class App:
    """A client of the app, the builds of its Deployments and its store."""

    def __init__(self, tmp_path, rows=None, builds=None, store=None, **process):
        self.builds = Builds() if builds is None else builds
        env = env_in(tmp_path, **process)
        if store is None:
            key_in(tmp_path)
            rows = hand_written() if rows is None else rows
            store = seeded_store(rows, TEST_KEYS, process_env=env)
        self.store = store
        self.app = create_app(
            workspace=Workspace(store=store), env=env, build=self.builds
        )
        self.client = TestClient(self.app, base_url=LOOPBACK)

    def stored(self):
        return asyncio.run(self.store.settings.read())

    def records(self) -> list[AuditRow]:
        """Each Audit Record of the store, in the order of the chain."""

        async def read():
            async with self.store._transaction() as connection:
                return (
                    await connection.execute(
                        select(audit_records_table).order_by(audit_records_table.c.seq)
                    )
                ).all()

        return [stored_row(row._mapping) for row in asyncio.run(read())]

    def audit(self) -> list[tuple[str, dict]]:
        """Each Audit Record of the store: its event and its detail."""
        return [(row.entry.event, dict(row.entry.detail)) for row in self.records()]

    def changed(self) -> list[dict]:
        return [
            detail["changes"]
            for event, detail in self.audit()
            if event == "settings_changed"
        ]


def revision(client) -> int:
    return page_data(client.get("/settings"))["revision"]


def age_the_sessions(store) -> None:
    """Move the login of each Session 16 minutes back, past the recent-login
    window."""

    async def age() -> None:
        async with store._transaction(writes=True) as connection:
            await connection.execute(
                update(sessions_table).values(
                    login_at=datetime.now(UTC) - timedelta(minutes=16)
                )
            )

    asyncio.run(age())


def save(client, changes=None, remove=(), rev=None, confirmed=(), path="/settings"):
    body = {
        "revision": revision(client) if rev is None else rev,
        "changes": changes or {},
        "remove": list(remove),
        "confirmed_deletions": list(confirmed),
    }
    return client.post(path, json=body, headers=SAME_ORIGIN)


def check(client, changes=None, rev=None):
    """The check of a save of ``changes``, which writes nothing."""
    return save(client, changes, rev=rev, path="/settings/check")


class TestASaveThatPasses:
    def test_it_writes_the_row_and_the_next_job_runs_on_it(self, tmp_path):
        app = App(tmp_path)

        saved = save(app.client, {"tiers.base.model": OTHER_MODEL})
        run_to_completion(app.client)

        assert saved.status_code == 200, saved.text
        stored = app.stored()
        assert stored.values["KATRA_MODEL_BASE_MODEL"] == OTHER_MODEL
        assert stored.revision == 2
        assert app.builds.models == [BASE_MODEL, OTHER_MODEL]
        assert app.builds.runners[1].jobs and not app.builds.runners[0].jobs

    def test_the_response_holds_the_new_page_data(self, tmp_path):
        app = App(tmp_path)

        data = save(app.client, {"tiers.base.model": OTHER_MODEL}).json()["settings"]

        row = next(row for row in data["rows"] if row["key"] == "tiers.base.model")
        assert (row["value"], row["source"]) == (OTHER_MODEL, "page")
        assert data["revision"] == revision(app.client) == 2

    def test_a_job_in_flight_finishes_on_the_deployment_that_admitted_it(
        self, tmp_path
    ):
        app = App(tmp_path, builds=Builds(lambda: Recording(delay=0.3)))
        client = app.client
        with client:
            started = client.post("/analyze", json=posted("A"), headers=SAME_ORIGIN)
            assert started.status_code == 200, started.text
            assert save(client, {"tiers.base.model": OTHER_MODEL}).status_code == 200
            run = started.json()["run"]
            events = client.get(f"/events/{run}").text
            after = run_to_completion(client)

        assert '"status":"completed"' in events, events
        assert [runner.jobs for runner in app.builds.runners] == [[run], [after]]

    def test_a_removed_framework_refuses_a_later_resume(self, tmp_path):
        app = App(tmp_path, builds=Builds(PausingRunner))
        paused = start(app.client, questions=True)
        shown_list(app.client, paused)

        saved = save(app.client, {"frameworks.carried": "asvs"})
        refused = app.client.post(
            f"/answer/{paused}",
            json={"links": [], "facts": [], "revision": 0},
            headers=SAME_ORIGIN,
        )

        assert saved.status_code == 200, saved.text
        assert refused.status_code == 422, refused.text
        assert "does not carry stride" in refused.json()["message"]

    def test_require_certified_changes_whether_an_older_report_serves(self, tmp_path):
        uncertified = CertifyResult(
            certified=False, uncertified=({"node": "critic", "fingerprint": FP_A},)
        )
        app = App(tmp_path, builds=Builds(lambda: CertifyingRunner(uncertified)))
        run = run_to_completion(app.client)
        served = app.client.get(f"/report/{run}")

        saved = save(app.client, {"certification.require_certified": "true"})
        withheld = app.client.get(f"/report/{run}")

        assert saved.status_code == 200, saved.text
        assert (served.status_code, withheld.status_code) == (200, 404)

    def test_no_save_writes_a_file(self, tmp_path):
        app = App(tmp_path)
        before = sorted(path.name for path in tmp_path.iterdir())

        saved = save(app.client, {"resilience.timeout_ms": "5000"})

        assert saved.status_code == 200, saved.text
        assert sorted(path.name for path in tmp_path.iterdir()) == before

    def test_it_writes_one_log_line_with_the_keys_and_no_value(self, tmp_path, caplog):
        app = App(tmp_path)
        caplog.set_level(logging.INFO, logger="webapp")

        save(
            app.client,
            {"tiers.base.model": OTHER_MODEL, "resilience.timeout_ms": "5000"},
        )

        lines = [
            r.getMessage() for r in caplog.records if "settings saved" in r.message
        ]
        assert lines == [
            "settings saved at revision 2: tiers.base.model, resilience.timeout_ms"
        ]
        assert OTHER_MODEL not in caplog.text

    def test_a_thinking_level_writes_its_row_and_a_reset_deletes_it(self, tmp_path):
        app = App(tmp_path)

        saved = save(app.client, {"sampling.strong.thinking": "medium"})

        assert saved.status_code == 200, saved.text
        assert app.stored().values["KATRA_SAMPLING_STRONG_THINKING"] == "medium"
        assert rows_of(app.client)["sampling.strong.thinking"]["value"] == "medium"
        assert len(app.builds.models) == 2
        reset = save(app.client, {"sampling.strong.thinking": None})
        assert reset.status_code == 200, reset.text
        assert "KATRA_SAMPLING_STRONG_THINKING" not in app.stored().values

    @pytest.mark.parametrize(
        ("param", "value"),
        [
            ("temperature", "0.5"),
            ("top_p", "0.9"),
            ("seed", "7"),
            ("max_output_tokens", "8000"),
            ("constrain_output", "false"),
            ("structured_output", "tool"),
        ],
    )
    def test_a_sampling_value_writes_its_row(self, tmp_path, param, value):
        app = App(tmp_path)
        key = f"sampling.base.{param}"

        saved = save(app.client, {key: value})

        assert saved.status_code == 200, saved.text
        assert app.stored().values[f"KATRA_SAMPLING_BASE_{param.upper()}"] == value
        assert rows_of(app.client)[key]["value"] == value

    @pytest.mark.parametrize(
        ("param", "value"),
        [
            ("temperature", "2.5"),
            ("top_p", "0"),
            ("seed", "1.5"),
            ("max_output_tokens", "0"),
            ("constrain_output", "yes"),
            ("structured_output", "json"),
            ("thinking", "highest"),
        ],
    )
    def test_a_sampling_value_its_loader_refuses_is_refused_on_its_row(
        self, tmp_path, param, value
    ):
        app = App(tmp_path)
        key = f"sampling.base.{param}"

        refused = save(app.client, {key: value})

        assert refused.status_code == 422, refused.text
        # The page names what it did not save, so the answer holds no title.
        assert list(refused.json()) == ["errors"]
        [error] = refused.json()["errors"]
        assert error["key"] == key
        assert error["message"].startswith(f"Base tier {param.replace('_', ' ')}")
        assert app.stored().revision == 1
        assert len(app.builds.models) == 1

    def test_a_level_on_a_model_that_takes_none_is_refused_on_its_row(self, tmp_path):
        app = App(tmp_path)

        refused = save(
            app.client,
            {
                "tiers.strong.vendor": TEST_TIER_ENV["KATRA_MODEL_STRONG_VENDOR"],
                "tiers.strong.model": "gpt-4o-2024-08-06",
                "sampling.strong.thinking": "high",
            },
        )

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] == "sampling.strong.thinking"
        assert "gpt-4o" not in error["message"]

    def test_the_removal_of_an_unknown_row_fills_the_cell(self, tmp_path):
        app = App(tmp_path, rows=hand_written(KATRA_RENAMED="1"))
        assert app.client.get("/").status_code == 503

        saved = save(app.client, remove=["KATRA_RENAMED"])

        assert saved.status_code == 200, saved.text
        assert "KATRA_RENAMED" not in app.stored().values
        assert app.client.get("/").status_code == 200

    @pytest.mark.parametrize("retired", sorted(RETIRED_EXPERIMENTS))
    def test_the_row_of_a_retired_experiment_shows_and_a_save_removes_it(
        self, tmp_path, retired
    ):
        """The app is ready with the row, the Settings page lists it, another
        save keeps working beside it, and "Remove the setting" deletes it."""
        app = App(tmp_path, rows=hand_written(**{retired: "true"}))
        ready = app.client.get("/").status_code
        listed = page_data(app.client.get("/settings"))

        beside = save(app.client, {"resilience.max_sources": "7"})
        removed = save(app.client, remove=[retired])

        assert ready == 200
        assert (listed["unknown"], listed["error"]) == ([{"key": retired}], None)
        assert beside.status_code == 200, beside.text
        assert removed.status_code == 200, removed.text
        assert retired not in app.stored().values
        assert app.client.get("/").status_code == 200


class TestASamplingValueTheModelRefuses:
    """A refusal that the build makes of a sampling value for one model lands
    on the row of its tier and param, or of its node: each shape of
    :class:`~katra.model_gate.SamplingRefused`."""

    @pytest.mark.parametrize(
        ("changes", "key", "said"),
        [
            pytest.param(
                {"sampling.strong.temperature": "0.5"},
                "sampling.strong.temperature",
                "do not accept 'temperature'",
                id="a temperature on a Claude that removed it",
            ),
            pytest.param(
                {
                    "tiers.base.model": "gpt-5.6-terra",
                    "sampling.base.temperature": "0.5",
                },
                "sampling.base.temperature",
                "OpenAI reasoning model",
                id="a temperature other than 1 on a reasoning model",
            ),
            pytest.param(
                {
                    "tiers.strong.vendor": "openai",
                    "tiers.strong.model": "gpt-4o-2024-08-06",
                    "sampling.strong.thinking": "high",
                },
                "sampling.strong.thinking",
                "takes no thinking level",
                id="a thinking level on a model that takes none",
            ),
            pytest.param(
                {"sampling.strong.seed": "7"},
                "sampling.strong.seed",
                "does not support parameters: ['seed']",
                id="a param that litellm refuses for the model",
            ),
            pytest.param(
                {"sampling.base.max_output_tokens": "1000000"},
                "sampling.base.max_output_tokens",
                "serves at most 32768 output tokens",
                id="an output limit over the model's ceiling",
            ),
            pytest.param(
                {
                    "tiers.strong.vendor": "vertex",
                    "sampling.strong.structured_output": "native",
                },
                "sampling.strong.structured_output",
                "cannot constrain",
                id="a native schema on a model without one",
            ),
            pytest.param(
                {
                    "sampling.strong.max_output_tokens": "64000",
                    "nodes.critic/stride.vendor": "openai",
                    "nodes.critic/stride.model": "gpt-4o-2024-08-06",
                },
                "nodes.critic/stride.model",
                "serves at most 16384 output tokens",
                id="an override model under its tier's stated output limit",
            ),
        ],
    )
    def test_the_refusal_lands_on_its_row(self, tmp_path, changes, key, said):
        app = App(tmp_path)

        refused = save(app.client, changes)

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert (error["key"], error["breaches"]) == (key, [])
        assert said in error["message"]
        assert app.stored().revision == 1

    def test_a_tool_format_on_a_model_with_no_tool_call(self, tmp_path, monkeypatch):
        monkeypatch.setattr("katra.ladder.would_send", lambda *_: False)
        app = App(tmp_path)

        refused = save(app.client, {"sampling.base.structured_output": "tool"})

        [error] = refused.json()["errors"]
        assert error["key"] == "sampling.base.structured_output"
        assert "takes no tool call" in error["message"]

    def test_a_set_that_no_one_param_explains_lands_on_the_model_row(
        self, tmp_path, monkeypatch
    ):
        def refuse_the_set(vendor, model, params, source):
            if len(params) > 1:
                raise ModelGateError(f"{source}: the set is refused")

        monkeypatch.setattr("katra.binding.check_supported", refuse_the_set)
        app = App(tmp_path)

        refused = save(app.client, {"sampling.base.top_p": "0.5"})

        [error] = refused.json()["errors"]
        assert error["key"] == "tiers.base.model"
        assert "the set is refused" in error["message"]

    @pytest.mark.parametrize(
        ("binding", "param", "key"),
        [
            ("base", "seed", "sampling.base.seed"),
            ("strong", "presence_penalty", "tiers.strong.model"),
            ("strong", None, "tiers.strong.model"),
            ("critic/asvs", "max_output_tokens", "nodes.critic/asvs.model"),
            ("analyze/stride/spoofing", "temperature", None),
        ],
    )
    def test_each_binding_and_param_has_one_row(self, binding, param, key):
        """A param the page does not offer, and a refusal of the request as a
        whole, land on the model row; a lane override has no row."""
        refusal = settings_save._refusal_of(SamplingRefused(binding, param, "no"))

        assert (refusal.key, refusal.message) == (key, "no")


class TestARefusedSave:
    def test_a_model_that_reads_no_image_is_refused_on_the_row_of_read_image(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("webapp.settings_save.reads_images", lambda *_: False)
        app = App(tmp_path)

        refused = save(app.client, {"tiers.base.model": OTHER_MODEL})

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] == "tiers.base.model"
        assert "reads no image" in error["message"]
        assert app.stored().revision == 1

    def test_a_failed_list_read_names_its_reason_in_the_refusal(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("webapp.settings_save.reads_images", lambda *_: False)
        monkeypatch.setattr(
            "webapp.settings_save.list_failure", lambda _: "the list took too long"
        )
        app = App(tmp_path)

        refused = save(app.client, {"tiers.base.model": OTHER_MODEL})

        [error] = refused.json()["errors"]
        assert "cannot confirm" in error["message"]
        assert "the list took too long" in error["message"]

    def test_the_row_of_read_image_suggests_only_image_models(self, tmp_path):
        data = page_data(App(tmp_path).client.get("/settings"))

        assert data["image_node"] == "read_image"
        assert data["image_models"]["openai"]
        assert set(data["image_models"]["openai"]) <= set(data["models"]["openai"])

    def test_the_page_reads_the_list_of_a_bound_vendor_only(
        self, tmp_path, monkeypatch
    ):
        """The page reads a vendor's own list of image models only for a
        vendor that a binding selects. Each other vendor gets the image models
        of the pinned map, with no read."""
        monkeypatch.delenv(OFFLINE_ENV, raising=False)
        monkeypatch.setattr(model_gate, "_listed", {})
        monkeypatch.setattr(model_gate, "_failures", {})
        read: list[str] = []
        for name in VENDOR_NAMES:
            monkeypatch.setitem(
                model_gate.IMAGE_MODEL_LISTS,
                name,
                lambda name=name: read.append(name) or frozenset(),
            )

        data = page_data(App(tmp_path).client.get("/settings"))

        assert sorted(read) == ["anthropic", "openai"]
        assert data["image_models"]["openrouter"] == list(
            model_gate.image_models("openrouter", read_list=False)
        )

    def test_each_value_rule_refusal_is_listed_once_with_no_value(self, tmp_path):
        app = App(tmp_path)

        refused = save(
            app.client,
            {"resilience.timeout_ms": " 5000", "resilience.attempts": "3$HOME"},
        )

        assert refused.status_code == 422
        errors = refused.json()["errors"]
        assert [error["key"] for error in errors] == [
            "resilience.timeout_ms",
            "resilience.attempts",
        ]
        assert "5000" not in refused.text and "HOME" not in refused.text
        assert app.stored().revision == 1

    @pytest.mark.parametrize(
        ("changes", "names"),
        [
            ({"tiers.base.model": "not-a-model!"}, "tiers.base.model"),
            ({"resilience.timeout_ms": "-1"}, "timeout_ms"),
        ],
    )
    def test_a_loader_refusal_writes_nothing_and_keeps_the_cell(
        self, tmp_path, changes, names
    ):
        app = App(tmp_path)

        refused = save(app.client, changes)
        run_to_completion(app.client)

        assert refused.status_code == 422, refused.text
        (error,) = refused.json()["errors"]
        assert names in error["message"]
        assert app.stored().revision == 1
        assert app.builds.runners[0].jobs

    @pytest.mark.parametrize(
        ("key", "named"),
        [
            ("paths.model_tiers", "paths.model_tiers"),
            ("store.job_store", "store.job_store"),
            ("store.database_url", "store.database_url"),
            ("no.such.setting", None),
        ],
    )
    def test_a_key_that_the_page_does_not_change_is_refused(self, tmp_path, key, named):
        """A key the page lists is named; a key the caller made up is not. A
        store setting comes only from the process environment."""
        app = App(tmp_path)

        refused = save(app.client, {key: "x"})

        assert refused.status_code == 422, refused.text
        assert [error["key"] for error in refused.json()["errors"]] == [named]
        assert app.stored().revision == 1

    def test_a_key_that_the_process_environment_sets_is_refused(self, tmp_path):
        app = App(tmp_path, KATRA_TIMEOUT_MS="5000")

        refused = save(app.client, {"resilience.timeout_ms": "6000"})

        assert refused.status_code == 422
        assert "KATRA_TIMEOUT_MS" in refused.json()["errors"][0]["message"]

    def test_a_body_over_the_limit_is_refused(self, tmp_path):
        app = App(tmp_path)
        body = b'{"revision": "' + b"a" * MAX_SETTINGS_SAVE_BYTES + b'"}'

        refused = app.client.post(
            "/settings",
            content=body,
            headers=SAME_ORIGIN | {"Content-Type": "application/json"},
        )

        assert refused.status_code == 413

    @pytest.mark.parametrize(
        ("body", "media_type", "status"),
        [
            (b"not json", "application/json", 400),
            (b"[]", "application/json", 400),
            (b'{"revision": "1"}', "application/json", 400),
            (b'{"revision": true}', "application/json", 400),
            (b'{"revision": 1, "changes": {"k": 1}}', "application/json", 400),
            (b"[" * 10_000, "application/json", 400),
            (b'{"revision": 1}', "text/plain", 415),
        ],
    )
    def test_a_body_that_is_not_a_save_is_refused(
        self, tmp_path, body, media_type, status
    ):
        app = App(tmp_path)

        refused = app.client.post(
            "/settings",
            content=body,
            headers=SAME_ORIGIN | {"Content-Type": media_type},
        )

        assert refused.status_code == status, refused.text

    def test_a_cross_origin_save_is_refused(self, tmp_path):
        app = App(tmp_path)

        refused = app.client.post(
            "/settings",
            json={"revision": 1, "changes": {}},
            headers={"Sec-Fetch-Site": "cross-site"},
        )

        assert refused.status_code == 403


class TestAStaleSave:
    def test_a_stale_revision_is_a_409_that_says_to_reload(self, tmp_path):
        app = App(tmp_path)
        old = revision(app.client)
        assert save(app.client, {"resilience.timeout_ms": "5000"}).status_code == 200

        stale = save(app.client, {"resilience.attempts": "2"}, rev=old)

        assert stale.status_code == 409
        assert "Reload the page" in stale.json()["message"]
        assert "KATRA_RETRY_ATTEMPTS" not in app.stored().values

    def test_two_saves_at_the_same_time_do_not_interleave(self, tmp_path):
        """The second save waits for the first, then reads its revision as
        stale."""
        inside = threading.Lock()
        overlaps: list[bool] = []
        builds = Builds()

        def slow(env) -> Startup:
            overlaps.append(not inside.acquire(blocking=False))
            try:
                time.sleep(0.2)
                return builds(env)
            finally:
                inside.release()

        app = App(tmp_path, builds=slow)
        client = app.client
        loaded = revision(client)

        async def both() -> list[int]:
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(
                transport=transport, base_url=LOOPBACK, cookies=client.cookies
            ) as c:
                responses = await asyncio.gather(
                    *(
                        c.post(
                            "/settings",
                            json={"revision": loaded, "changes": change},
                            headers=SAME_ORIGIN,
                        )
                        for change in (
                            {"resilience.timeout_ms": "5000"},
                            {"resilience.attempts": "2"},
                        )
                    )
                )
            return sorted(response.status_code for response in responses)

        assert asyncio.run(both()) == [200, 409]
        assert not any(overlaps)


def other_save(app: App, changes) -> None:
    """A save of another instance: it writes the rows and the revision."""
    asyncio.run(app.store.settings.save(app.stored().revision, changes, entry=None))


class TestTheRevisionOfEachRequest:
    def test_a_newer_revision_builds_the_cell_once(self, tmp_path):
        app = App(tmp_path)
        assert app.client.get("/").status_code == 200

        other_save(app, {"KATRA_MODEL_BASE_MODEL": OTHER_MODEL})
        for _ in range(3):
            assert app.client.get("/").status_code == 200
        run_to_completion(app.client)

        assert app.builds.models == [BASE_MODEL, OTHER_MODEL]
        assert app.builds.runners[1].jobs

    def test_a_revision_that_does_not_build_empties_the_cell(self, tmp_path, caplog):
        app = App(tmp_path)
        assert app.client.get("/").status_code == 200

        other_save(app, {"KATRA_TIMEOUT_MS": "-1"})
        with caplog.at_level(logging.ERROR, logger="webapp"):
            page = app.client.get("/")

        assert page.status_code == 503
        [line] = [r.getMessage() for r in caplog.records if "revision 2" in r.message]
        assert socket.gethostname() in line
        assert "timeout_ms" in line

    def test_a_request_between_the_commit_and_the_swap_builds_nothing(
        self, tmp_path, monkeypatch
    ):
        """A request that reads the saved revision before the save swaps the
        cell waits for the swap, so the revision builds once."""
        app = App(tmp_path)
        client = app.client
        loaded = revision(client)
        committed = asyncio.Event()
        save_rows = app.store.settings.save

        async def slow_save(*args, **kwargs):
            written = await save_rows(*args, **kwargs)
            committed.set()
            await asyncio.sleep(0.3)
            return written

        monkeypatch.setattr(app.store.settings, "save", slow_save)

        async def both() -> list[int]:
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(
                transport=transport, base_url=LOOPBACK, cookies=client.cookies
            ) as c:

                async def read_after_the_commit():
                    await committed.wait()
                    return await c.get("/")

                responses = await asyncio.gather(
                    c.post(
                        "/settings",
                        json={
                            "revision": loaded,
                            "changes": {"tiers.base.model": OTHER_MODEL},
                        },
                        headers=SAME_ORIGIN,
                    ),
                    read_after_the_commit(),
                )
            return [response.status_code for response in responses]

        assert asyncio.run(both()) == [200, 200]
        assert app.builds.models == [BASE_MODEL, OTHER_MODEL]

    def test_a_save_holds_its_own_cell_with_no_second_build(self, tmp_path):
        app = App(tmp_path)

        save(app.client, {"tiers.base.model": OTHER_MODEL})
        app.client.get("/")

        assert app.builds.models == [BASE_MODEL, OTHER_MODEL]


class TestAKeySave:
    def test_the_key_is_a_ciphertext_of_the_secret_key_for_its_row(self, tmp_path):
        app = App(tmp_path)

        saved = save(app.client, {"credentials.anthropic.api_key": NEW_KEY})

        assert saved.status_code == 200, saved.text
        sealed = app.stored().ciphertexts[ANTHROPIC]
        assert key_id_of(sealed) == KEY.key_id
        assert NEW_KEY.encode() not in sealed
        assert decrypt(KEY, ANTHROPIC, "ciphertext", sealed) == NEW_KEY

    def test_a_stale_session_cannot_save_a_key(self, tmp_path):
        """A save of a vendor key needs a recent login (ADR 0139)."""
        app = App(tmp_path)
        rev = revision(app.client)
        age_the_sessions(app.store)

        refused = save(app.client, {"credentials.anthropic.api_key": NEW_KEY}, rev=rev)

        assert refused.status_code == 401
        assert refused.json()["reason"] == "reauth-required"
        assert (
            decrypt(KEY, ANTHROPIC, "ciphertext", app.stored().ciphertexts[ANTHROPIC])
            == TEST_KEYS[ANTHROPIC]
        )

    def test_the_key_reaches_no_response_page_record_or_log(self, tmp_path, caplog):
        caplog.set_level(logging.DEBUG)
        app = App(tmp_path)

        saved = save(app.client, {"credentials.anthropic.api_key": NEW_KEY})

        assert NEW_KEY not in saved.text
        assert NEW_KEY not in app.client.get("/settings").text
        assert NEW_KEY not in caplog.text
        assert app.changed() == [{ANTHROPIC: "replaced"}]

    def test_the_built_deployment_reads_the_saved_key(self, tmp_path):
        seen: list[str] = []

        def reading(env) -> Startup:
            from katra.config_files import read_secret

            seen.append(read_secret(env, ANTHROPIC, ValueError))
            return Builds()(env)

        app = App(tmp_path, builds=reading)

        save(app.client, {"credentials.anthropic.api_key": NEW_KEY})

        assert seen == [TEST_KEYS[ANTHROPIC], NEW_KEY]

    def test_a_key_that_the_secret_rule_refuses_names_the_setting(self, tmp_path):
        app = App(tmp_path)

        refused = save(app.client, {"credentials.anthropic.api_key": " sk-x"})

        assert refused.status_code == 422
        assert "Anthropic API key" in refused.text
        assert "sk-x" not in refused.text

    def test_a_save_that_leaves_no_tier_on_the_vendor_deletes_its_key(self, tmp_path):
        app = App(tmp_path)

        saved = save(app.client, LEAVE_ANTHROPIC, confirmed=[ANTHROPIC])

        assert saved.status_code == 200, saved.text
        assert set(app.stored().ciphertexts) == {OPENAI}
        assert app.changed()[-1][ANTHROPIC] == "removed"

    @pytest.mark.parametrize("confirmed", [[], [OPENAI], [ANTHROPIC, OPENAI]])
    def test_a_save_that_does_not_confirm_exactly_its_deletions_writes_nothing(
        self, tmp_path, confirmed
    ):
        app = App(tmp_path)

        refused = save(app.client, LEAVE_ANTHROPIC, confirmed=confirmed)

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] is None
        assert "deletes the saved Anthropic API key" in error["message"]
        stored = app.stored()
        assert stored.revision == 1
        assert set(stored.ciphertexts) == {ANTHROPIC, OPENAI}

    def test_a_save_that_deletes_no_key_refuses_a_confirmed_deletion(self, tmp_path):
        app = App(tmp_path)

        refused = save(app.client, {"resilience.attempts": "2"}, confirmed=[OPENAI])

        assert refused.status_code == 422, refused.text
        assert "deletes no saved key" in refused.text
        assert app.stored().revision == 1


#: The changes that leave no tier and no override on anthropic.
LEAVE_ANTHROPIC = {
    "tiers.strong.vendor": "vertex",
    "tiers.strong.model": "gemini-2.5-pro",
}


def certified_app(tmp_path, result=CERTIFIED) -> App:
    """An app whose newest finished run holds ``result``."""
    app = App(tmp_path, builds=Builds(lambda: CertifyingRunner(result)))
    run_to_completion(app.client)
    return app


def unblessed(*nodes: str) -> CertifyResult:
    """The certification of a run where each graph node of ``nodes`` presented
    an unblessed fingerprint."""
    return CertifyResult(
        certified=False,
        uncertified=tuple(
            UncertifiedNode(node=node, fingerprint=FP_A) for node in nodes
        ),
    )


#: A change of each scope: the strong tier, the base tier's sampling, the
#: critic of STRIDE, which runs on the strong tier, and a pass switch.
SCOPED_CHANGES = {
    "tiers.strong.model": "claude-sonnet-5",
    "sampling.base.temperature": "0.5",
    "nodes.critic/stride.model": "claude-opus-5",
    "passes.assertions": "false",
}


class TestTheUncertifiedWarning:
    """A change warns that runs become uncertified only where the newest
    finished run was certified for the part that the change moves, and the
    row note and the check give the same rows."""

    def warned(self, app: App) -> tuple[list[str], set[str]]:
        """The keys under "uncertified" of a check of each scoped change,
        and the keys of the rows with a note."""
        changes = SCOPED_CHANGES | {"nodes.critic/stride.vendor": "anthropic"}
        checked = check(app.client, changes)
        assert checked.status_code == 200, checked.text
        noted = {key for key, row in rows_of(app.client).items() if row["note"]}
        return checked.json()["uncertified"], noted

    def test_a_certified_run_warns_for_each_scope(self, tmp_path):
        uncertified, noted = self.warned(certified_app(tmp_path))

        assert uncertified == [*SCOPED_CHANGES, "nodes.critic/stride.vendor"]
        assert set(uncertified) <= noted

    def test_an_unblessed_critic_stops_the_warning_of_its_tier(self, tmp_path):
        """The critic runs on the strong tier, so the strong tier, the critic
        override and each pass switch do not warn, and the base tier does."""
        app = certified_app(tmp_path, unblessed("critic_stride"))

        uncertified, noted = self.warned(app)

        assert uncertified == ["sampling.base.temperature"]
        assert "tiers.base.model" in noted
        assert not {"tiers.strong.model", "passes.assertions"} & noted

    @pytest.mark.parametrize("seed", ["no run", "no certification"])
    def test_no_certified_run_warns_for_no_row(self, tmp_path, seed):
        app = App(tmp_path)
        if seed == "no certification":
            run_to_completion(app.client)

        assert self.warned(app) == ([], set())

    def test_the_newest_run_decides(self, tmp_path):
        """A later uncertified run takes the warning away."""
        results = [CERTIFIED, unblessed("extract")]
        app = App(
            tmp_path,
            builds=Builds(
                lambda: CertifyingRunner(
                    results.pop(0) if len(results) > 1 else results[0]
                )
            ),
        )
        run_to_completion(app.client)
        save(app.client, {"resilience.attempts": "2"})
        run_to_completion(app.client)

        uncertified, _ = self.warned(app)

        assert "sampling.base.temperature" not in uncertified
        assert "tiers.strong.model" in uncertified

    def test_a_newest_run_with_no_certification_warns_for_no_row(self, tmp_path):
        """The older run is certified, and the newer run has no
        certification, so the state is not certified."""
        results = [CERTIFIED, None]
        app = App(
            tmp_path,
            builds=Builds(
                lambda: CertifyingRunner(
                    results.pop(0) if len(results) > 1 else results[0]
                )
            ),
        )
        run_to_completion(app.client)
        save(app.client, {"resilience.attempts": "2"})
        run_to_completion(app.client)

        assert self.warned(app) == ([], set())


class TestTheCheck:
    """The check of a save runs the save's own check, writes nothing, and
    gives the effects of the changes."""

    def test_it_writes_nothing_and_builds_no_cell(self, tmp_path):
        app = App(tmp_path)

        checked = check(app.client, LEAVE_ANTHROPIC)

        assert checked.status_code == 200, checked.text
        stored = app.stored()
        assert stored.revision == 1
        assert set(stored.ciphertexts) == {ANTHROPIC, OPENAI}
        assert app.changed() == []
        assert app.client.get("/settings").status_code == 200
        assert len(app.builds.models) == 2

    def test_each_key_of_a_vendor_that_no_tier_uses_is_a_deletion(self, tmp_path):
        """A deletion names the vendor that no tier and no override uses
        after the save (``_unused_keys``), with its display name."""
        app = App(tmp_path)

        checked = check(app.client, LEAVE_ANTHROPIC).json()

        assert checked["deletions"] == [
            {
                "variable": ANTHROPIC,
                "label": "Anthropic API key",
                "words": "No tier and no override uses Anthropic after this save,"
                " so the save deletes the saved Anthropic API key.",
            }
        ]

    def test_a_key_that_an_override_vendor_keeps_is_no_deletion(self, tmp_path):
        app = App(tmp_path)

        checked = check(
            app.client,
            {
                **LEAVE_ANTHROPIC,
                "nodes.critic/stride.vendor": "anthropic",
                "nodes.critic/stride.model": "claude-opus-5",
            },
        ).json()

        assert checked["deletions"] == []

    @pytest.mark.parametrize(
        "key",
        [
            "sampling.base.temperature",
            "sampling.strong.thinking",
            "nodes.critic/stride.model",
            "resilience.attempts",
            "tiers.base.model",
            "tiers.review_independence",
        ],
    )
    def test_a_change_warns_where_its_row_has_a_scope(self, tmp_path, key):
        """After a certified run, ``uncertified`` holds each change whose
        row has a scope in :data:`~webapp.settings_page.SCOPES`, and the
        row's note shows for the same rows."""
        from webapp.settings_page import SCOPES

        app = certified_app(tmp_path)
        values = {
            "sampling.base.temperature": "0.5",
            "sampling.strong.thinking": "medium",
            "nodes.critic/stride.model": "gpt-5.6-sol",
            "resilience.attempts": "2",
            "tiers.base.model": OTHER_MODEL,
            "tiers.review_independence": "shared",
        }
        changes = {key: values[key]}
        if key.startswith("nodes."):
            changes["nodes.critic/stride.vendor"] = "openai"

        checked = check(app.client, changes)

        assert checked.status_code == 200, checked.text
        expected = [changed for changed in changes if changed in SCOPES]
        assert checked.json()["uncertified"] == expected
        assert (key in expected) == (key in SCOPES)
        assert bool(rows_of(app.client)[key]["note"]) == (key in SCOPES)

    @pytest.mark.parametrize(
        "changes",
        [{"tiers.strong.vendor": "vertex"}, {"tiers.base.model": OTHER_MODEL}],
        ids=["vendor", "model"],
    )
    def test_a_tier_vendor_or_model_change_warns(self, tmp_path, changes):
        """The route of a tier is in the fingerprint of each node that runs on
        it, so after a certified run each changed row of a tier is under
        "uncertified"."""
        app = certified_app(tmp_path)

        checked = check(app.client, changes)

        assert checked.status_code == 200, checked.text
        assert checked.json()["uncertified"] == list(changes)

    def test_a_key_change_is_named_in_the_words_of_its_audit_record(self, tmp_path):
        app = App(tmp_path)

        checked = check(app.client, {"credentials.anthropic.api_key": NEW_KEY})

        assert checked.status_code == 200, checked.text
        assert checked.json()["key_changes"] == {
            "credentials.anthropic.api_key": "replaced"
        }
        assert NEW_KEY not in checked.text
        saved = save(app.client, {"credentials.anthropic.api_key": NEW_KEY})
        assert saved.status_code == 200, saved.text
        assert app.changed()[-1] == {ANTHROPIC: "replaced"}

    @pytest.mark.parametrize("mode", ["api_key", "iam"])
    def test_a_bedrock_region_that_aws_does_not_list_refuses_the_save(
        self, tmp_path, mode
    ):
        app = App(tmp_path)
        changes = {
            "tiers.base.vendor": "bedrock",
            "tiers.base.model": "anthropic.claude-haiku-4-5-20251001-v1:0",
            "credentials.bedrock.mode": mode,
            "credentials.bedrock.region": "us-nowhere-1",
        }
        if mode == "api_key":
            changes["credentials.bedrock.api_key"] = NEW_KEY

        refused = save(app.client, changes)

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert "needs KATRA_BEDROCK_REGION" in error["message"]
        assert app.stored().revision == 1

    def test_a_router_that_picks_the_model_refuses_the_save(self, tmp_path):
        app = App(tmp_path)
        changes = {
            "tiers.base.vendor": "openrouter",
            "tiers.base.model": "openrouter/auto",
            "credentials.openrouter.api_key": NEW_KEY,
        }

        for path in ("/settings/check", "/settings"):
            refused = save(app.client, changes, path=path)

            assert refused.status_code == 422, refused.text
            [error] = refused.json()["errors"]
            assert "tiers.base.model: is not a model build" in error["message"]
            assert "write the full name of one model" in error["message"]
        assert app.stored().revision == 1

    def test_a_new_key_of_a_vendor_that_no_tier_uses_is_refused_on_its_row(
        self, tmp_path
    ):
        """The save would not keep the key, so the check refuses it, and a
        save never answers 200 for a key that it does not write."""
        app = App(tmp_path)

        for path in ("/settings/check", "/settings"):
            refused = save(
                app.client, {"credentials.gemini.api_key": NEW_KEY}, path=path
            )

            assert refused.status_code == 422, refused.text
            [error] = refused.json()["errors"]
            assert error["key"] == "credentials.gemini.api_key"
            assert (
                "no tier and no override uses Gemini Developer API" in error["message"]
            )
            assert NEW_KEY not in refused.text
        stored = app.stored()
        assert stored.revision == 1
        assert set(stored.ciphertexts) == {ANTHROPIC, OPENAI}

    def test_a_refusal_is_the_refusal_of_the_save(self, tmp_path):
        app = App(tmp_path)

        refused = check(app.client, {"tiers.review_independence": "distinct_model"})

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] == "tiers.review_independence"

    def test_a_stale_revision_is_a_409(self, tmp_path):
        app = App(tmp_path)
        old = revision(app.client)
        assert save(app.client, {"resilience.timeout_ms": "5000"}).status_code == 200

        stale = check(app.client, {"resilience.attempts": "2"}, rev=old)

        assert stale.status_code == 409
        assert "Reload the page" in stale.json()["message"]


#: A key for each vendor that a tier of :func:`hand_written` uses.
BOTH_KEYS = {
    "credentials.anthropic.api_key": NEW_KEY,
    "credentials.openai.api_key": "sk-o-1",
}


class TestReviewIndependence:
    """A save runs the loader, so its review-independence check refuses a
    critic too close to its analysis, on the row of review independence
    (ADR 0170)."""

    #: A critic override for each framework on another model and another
    #: source vendor than the ``strong`` tier.
    CRITICS: ClassVar[dict[str, str]] = {
        f"nodes.critic/{framework}.{field}": value
        for framework in FRAMEWORK_NAMES
        for field, value in (("vendor", "openai"), ("model", "gpt-5.6-sol"))
    }

    def test_a_breach_is_refused_on_its_row_with_its_data_and_the_loader_message(
        self, tmp_path
    ):
        app = App(tmp_path)

        refused = save(app.client, {"tiers.review_independence": "distinct_model"})

        assert refused.status_code == 422, refused.text
        [error] = refused.json()["errors"]
        assert error["key"] == "tiers.review_independence"
        for framework in FRAMEWORK_NAMES:
            assert f"critic/{framework} are not independent" in error["message"]
            assert f"Give critic/{framework} an override" in error["message"]
        assert error["breaches"] == [
            {
                "framework": framework,
                "analysis": f"analyze/{framework}",
                "critic": f"critic/{framework}",
                "shared": "model",
            }
            for framework in FRAMEWORK_NAMES
        ]
        assert app.stored().revision == 1

    def test_a_critic_override_that_fixes_the_breach_saves(self, tmp_path):
        app = App(tmp_path)

        saved = save(
            app.client, {"tiers.review_independence": "distinct_model", **self.CRITICS}
        )

        assert saved.status_code == 200, saved.text
        stored = app.stored().values
        assert stored[REVIEW_INDEPENDENCE_VAR] == "distinct_model"
        for framework in FRAMEWORK_NAMES:
            vendor_var, model_var = node_env_vars_for(f"critic/{framework}")
            assert (stored[vendor_var], stored[model_var]) == ("openai", "gpt-5.6-sol")
        rows = rows_of(app.client)
        assert rows["nodes.critic/stride.model"]["source"] == "page"


class TestAnOverrideVendor:
    def test_a_save_keeps_the_key_of_a_page_override_vendor(self, tmp_path):
        app = App(tmp_path, rows=_hand_written())

        saved = save(
            app.client,
            {
                "nodes.critic/stride.vendor": "anthropic",
                "nodes.critic/stride.model": "claude-opus-5",
            },
        )

        assert saved.status_code == 200, saved.text
        assert set(app.stored().ciphertexts) == {ANTHROPIC, OPENAI}

    def test_a_save_keeps_the_key_of_a_vendor_only_an_override_uses(self, tmp_path):
        tiers = tmp_path / "model_tiers.toml"
        tiers.write_text(
            (REPO_ROOT / "config" / "model_tiers.toml").read_text(encoding="utf-8")
            + '\n[nodes."critic/stride"]\nvendor = "anthropic"\n'
            'model = "claude-opus-5"\n',
            encoding="utf-8",
        )
        app = App(tmp_path, KATRA_TIERS_FILE=str(tiers))

        saved = save(
            app.client,
            {"tiers.strong.vendor": "vertex", "tiers.strong.model": "gemini-2.5-pro"},
        )

        assert saved.status_code == 200, saved.text
        assert set(app.stored().ciphertexts) == {ANTHROPIC, OPENAI}


class TestTheFirstKey:
    def test_the_first_ciphertext_makes_the_key_and_writes_its_id(
        self, tmp_path, caplog
    ):
        directory = tmp_path / "katra"
        store = seeded_store(hand_written())
        app = App(directory, store=store)
        assert app.stored().key_id is None

        with caplog.at_level(logging.WARNING, logger="katra.secret_key"):
            saved = save(app.client, BOTH_KEYS)

        assert saved.status_code == 200, saved.text
        made = SecretKey((directory / "secret.key").read_bytes())
        assert (directory / "secret.key").stat().st_mode & 0o777 == 0o600
        assert app.stored().key_id == made.key_id
        assert str(directory / "secret.key") in caplog.text
        again = save(app.client, {"credentials.openai.api_key": "sk-o-2"})
        assert again.status_code == 200, again.text
        assert key_id_of(app.stored().ciphertexts[OPENAI]) == made.key_id

    def test_a_save_after_a_failed_first_save_uses_the_key_it_made(
        self, tmp_path, monkeypatch
    ):
        """The first save makes ``secret.key`` and its transaction fails. The
        next save in the same process encrypts under that file, and never
        makes another key (#2464, F7)."""
        from katra import settings_rows

        directory = tmp_path / "katra"
        app = App(directory, store=seeded_store(hand_written()))
        append = settings_rows.append

        async def failing(connection, entry):
            raise RuntimeError("the audit write failed")

        monkeypatch.setattr(settings_rows, "append", failing)
        with pytest.raises(RuntimeError):
            save(app.client, BOTH_KEYS)
        made = SecretKey((directory / "secret.key").read_bytes())
        assert app.stored().key_id is None

        monkeypatch.setattr(settings_rows, "append", append)
        saved = save(app.client, BOTH_KEYS)

        assert saved.status_code == 200, saved.text
        assert SecretKey((directory / "secret.key").read_bytes()) == made
        assert app.stored().key_id == made.key_id
        assert key_id_of(app.stored().ciphertexts[OPENAI]) == made.key_id

    def test_a_key_file_that_fails_its_rules_refuses_the_save(self, tmp_path):
        directory = tmp_path / "katra"
        app = App(directory, store=seeded_store(hand_written()))
        directory.mkdir(mode=0o700, exist_ok=True)
        (directory / "secret.key").write_bytes(b"short")
        (directory / "secret.key").chmod(0o600)

        refused = save(app.client, BOTH_KEYS)

        assert refused.status_code == 422, refused.text
        assert "32 bytes" in refused.text
        assert (directory / "secret.key").read_bytes() == b"short"
        assert app.stored().key_id is None

    def test_an_instance_whose_key_does_not_match_never_makes_one(self, tmp_path):
        store = seeded_store(hand_written(), TEST_KEYS, key=SecretKey(b"o" * 32))
        app = App(tmp_path / "katra", store=store)

        refused = save(app.client, {"credentials.anthropic.api_key": NEW_KEY})

        assert refused.status_code == 422
        assert "KATRA_SECRET_KEY_FILE" in refused.text
        assert not (tmp_path / "katra").exists()
        assert app.stored().key_id == SecretKey(b"o" * 32).key_id

    def test_a_named_key_never_makes_a_file(self, tmp_path):
        named = tmp_path / "named.key"
        named.write_bytes(b"n" * 32)
        named.chmod(0o600)
        app = App(
            tmp_path / "katra",
            store=seeded_store(hand_written()),
            KATRA_SECRET_KEY_FILE=str(named),
        )

        saved = save(app.client, BOTH_KEYS)

        assert saved.status_code == 200, saved.text
        assert not (tmp_path / "katra").exists()
        assert app.stored().key_id == SecretKey(b"n" * 32).key_id

    def test_a_key_that_cannot_be_written_is_a_500_that_names_the_reason(
        self, tmp_path, monkeypatch
    ):
        """The operating system's reason reaches the page, and nothing is
        written."""

        monkeypatch.setattr(secret_key, "generate_key", refuse_to_make_a_key)
        app = App(tmp_path / "katra", store=seeded_store(hand_written()))

        refused = save(app.client, BOTH_KEYS)

        assert refused.status_code == 500, refused.text
        assert refused.json()["message"] == (
            "The secret key could not be made: Permission denied"
        )
        assert app.stored().key_id is None


def key_file(path, key: SecretKey):
    path.write_bytes(key.material)
    path.chmod(0o600)
    return str(path)


class TestAKeyChange:
    def test_a_start_with_the_old_key_re_encrypts_each_row_once(self, tmp_path):
        new = SecretKey(b"n" * 32)
        store = seeded_store(hand_written(), TEST_KEYS)
        process = {
            "KATRA_SECRET_KEY_FILE": key_file(tmp_path / "new.key", new),
            "KATRA_SECRET_OLD_KEY_FILE": key_file(tmp_path / "old.key", KEY),
        }
        for _ in range(2):
            app = App(tmp_path / "katra", store=store, **process)
            with app.client as client:
                assert client.get("/").status_code == 200

        stored = app.stored()
        assert stored.key_id == new.key_id
        assert (
            decrypt(new, OPENAI, "ciphertext", stored.ciphertexts[OPENAI])
            == (TEST_KEYS[OPENAI])
        )
        assert stored.revision == 1
        assert [event for event, _ in app.audit()].count("secret_key_rotated") == 1


class TestTheReset:
    def lost(self, tmp_path) -> App:
        store = seeded_store(hand_written(), TEST_KEYS, key=SecretKey(b"o" * 32))
        return App(tmp_path, store=store)

    def reset(self, client, words=RESET_WORDS):
        return client.request(
            "DELETE",
            "/settings/secrets",
            json={"confirm": words},
            headers=SAME_ORIGIN,
        )

    def test_it_clears_each_key_after_the_typed_words(self, tmp_path):
        app = self.lost(tmp_path)
        assert app.client.get("/").status_code == 503

        reset = self.reset(app.client)

        assert reset.status_code == 200, reset.text
        stored = app.stored()
        assert (stored.ciphertexts, stored.key_id) == ({}, None)
        assert reset.json()["settings"]["reset"] is None
        [(_, detail)] = [row for row in app.audit() if row[0] == "secrets_reset"]
        assert detail == {"vendor_keys": [ANTHROPIC, OPENAI], "client_secrets": 0}

    def test_other_words_change_nothing(self, tmp_path):
        app = self.lost(tmp_path)

        refused = self.reset(app.client, "reset")

        assert refused.status_code == 400
        assert set(app.stored().ciphertexts) == {ANTHROPIC, OPENAI}

    def test_it_needs_a_recent_login(self, tmp_path):
        app = self.lost(tmp_path)

        app.client.get("/settings")
        age_the_sessions(app.store)
        refused = self.reset(app.client)

        assert (refused.status_code, refused.json()["reason"]) == (
            401,
            "reauth-required",
        )
        assert set(app.stored().ciphertexts) == {ANTHROPIC, OPENAI}

    def test_a_key_that_matches_has_no_reset(self, tmp_path):
        app = App(tmp_path)

        refused = self.reset(app.client)

        assert refused.status_code == 409
        assert set(app.stored().ciphertexts) == {ANTHROPIC, OPENAI}

    @pytest.mark.member
    def test_a_member_has_no_reset(self, tmp_path):
        app = self.lost(tmp_path)

        assert self.reset(app.client).status_code == 403


class TestTheAuditRecordOfASave:
    """ADR 0145: a row holds no more than the page shows: the value before and
    after the save where the page shows it, and else only set, replaced or
    removed."""

    def test_the_record_commits_with_the_rows(self, tmp_path):
        app = App(tmp_path)

        save(app.client, {"tiers.base.model": OTHER_MODEL})

        assert app.changed() == [
            {"KATRA_MODEL_BASE_MODEL": {"old": BASE_MODEL, "new": OTHER_MODEL}}
        ]

    def test_a_save_whose_record_fails_writes_nothing(self, tmp_path, monkeypatch):
        from katra import settings_rows

        async def failing(connection, entry):
            raise RuntimeError("the audit write failed")

        monkeypatch.setattr(settings_rows, "append", failing)
        app = App(tmp_path)

        with pytest.raises(RuntimeError):
            save(app.client, {"tiers.base.model": OTHER_MODEL})

        stored = app.stored()
        assert (stored.revision, stored.values["KATRA_MODEL_BASE_MODEL"]) == (
            1,
            BASE_MODEL,
        )

    def test_a_save_that_changes_nothing_writes_no_row(self, tmp_path):
        app = App(tmp_path)

        assert save(app.client, {}).status_code == 200

        assert app.stored().revision == 1
        assert app.changed() == []


@pytest.mark.parametrize(
    ("before", "after", "recorded"),
    [
        ({}, {ANTHROPIC: "new"}, "set"),
        ({ANTHROPIC: "kept"}, {ANTHROPIC: "new"}, "replaced"),
        ({ANTHROPIC: "kept"}, {}, "removed"),
        # The page names an unknown row only by its key.
        ({"KATRA_NOT_A_SETTING": "hunter2"}, {}, "removed"),
        # The page shows no row for an excluded setting.
        ({}, {"KATRA_PROMPTS_DIR": "/srv/hunter2"}, "set"),
        # The page withholds a database URL that holds a password.
        (
            {},
            {"KATRA_DATABASE_URL": "postgresql+asyncpg://u:hunter2@db.example/jobs"},
            "set",
        ),
    ],
)
def test_a_record_holds_no_value_that_the_page_withholds(before, after, recorded):
    from webapp.settings_save import settings_changes

    [(_, change)] = settings_changes(before, after).items()
    assert change == recorded
    assert "hunter2" not in json.dumps(change)


def test_the_page_reads_the_rule_that_the_record_reads(tmp_path, monkeypatch):
    """One rule, one reader: each row's value on the page comes from
    ``shown_value``, which the record of a save reads too."""
    from webapp import settings_view

    assert settings_save.shown_value is settings_view.shown_value
    app = App(tmp_path, rows=hand_written(KATRA_RETRY_ATTEMPTS="2"))
    monkeypatch.setattr(settings_view, "shown_value", lambda var, value: "ruled")
    saved = save(app.client, {"tiers.base.model": OTHER_MODEL})
    rows = {row["key"]: row for row in saved.json()["settings"]["rows"]}
    assert rows["tiers.base.model"]["value"] == "ruled"
    assert rows["resilience.attempts"]["source"] == "page"
    assert rows["resilience.attempts"]["shipped"] == "ruled"


def test_a_value_that_the_page_shows_is_recorded_before_and_after():
    from webapp.settings_save import settings_changes

    var = "KATRA_MODEL_BASE_MODEL"
    assert settings_changes({var: "a"}, {var: "b"}) == {var: {"old": "a", "new": "b"}}
    assert settings_changes({var: "a"}, {var: "a"}) == {}


def v1_app(tmp_path, monkeypatch, rows):
    """A ``/v1`` app that builds its Deployment from the settings ``rows`` of
    its store, and the store."""
    from katra.api import create_app as create_v1_app
    from tests.factories import TOKENS, with_machines
    from tests.test_api import FakeVerifier

    for var, value in env_in(tmp_path).items():
        monkeypatch.setenv(var, value)
    key_in(tmp_path)
    store = with_machines(seeded_store(rows, TEST_KEYS), *TOKENS.values())
    return create_v1_app(store=store, verifier=FakeVerifier()), store


class TestTheV1Revision:
    """``/v1`` reads the settings revision with its token check, and builds the
    Deployment of a newer revision once (ADR 0153)."""

    def carried(self, client) -> tuple[str, ...]:
        from tests.test_api import auth

        assert client.get("/v1/jobs/job-x", headers=auth()).status_code == 404
        return client.app.state.carried_frameworks

    def test_a_newer_revision_builds_the_deployment_once(self, tmp_path, monkeypatch):
        app, store = v1_app(
            tmp_path, monkeypatch, hand_written(KATRA_FRAMEWORKS_CARRIED="stride")
        )
        with TestClient(app) as client:
            assert self.carried(client) == ("stride",)
            built = client.app.state.runner_for
            assert self.carried(client) == ("stride",)
            assert client.app.state.runner_for is built
            asyncio.run(
                store.settings.save(1, {"KATRA_FRAMEWORKS_CARRIED": "asvs"}, entry=None)
            )
            assert self.carried(client) == ("asvs",)

    def test_a_key_that_the_web_app_makes_later_is_read(self, tmp_path, monkeypatch):
        """``/v1`` starts with no secret key, and the process environment names
        each vendor key. The web app then makes ``secret.key`` in the shared
        settings directory and stores a ciphertext under it. ``/v1`` reads the
        key files again and builds the new revision."""
        from katra.api import create_app as create_v1_app
        from tests.factories import TOKENS, with_machines
        from tests.test_api import FakeVerifier, auth, submission

        named = {}
        for var, text in TEST_KEYS.items():
            path = tmp_path / var.lower()
            path.write_text(text)
            path.chmod(0o600)
            named[var] = str(path)
        settings_dir = tmp_path / "settings"
        settings_dir.mkdir(mode=0o700)
        for var, value in env_in(settings_dir, **named).items():
            monkeypatch.setenv(var, value)
        store = with_machines(seeded_store(hand_written()), *TOKENS.values())
        app = create_v1_app(store=store, verifier=FakeVerifier())

        with TestClient(app) as client:
            key = key_in(settings_dir)
            sealed = encrypt(key, ANTHROPIC, "ciphertext", NEW_KEY)
            asyncio.run(store.settings.save(1, {ANTHROPIC: sealed}, entry=None))
            submitted = client.post("/v1/jobs", json=submission(), headers=auth())

        assert submitted.status_code == 201, submitted.text

    def test_a_revision_that_does_not_build_refuses_each_new_job(
        self, tmp_path, monkeypatch, caplog
    ):
        from tests.test_api import auth, submission

        app, store = v1_app(tmp_path, monkeypatch, hand_written())
        with TestClient(app) as client:
            asyncio.run(store.settings.save(1, {"KATRA_TIMEOUT_MS": "-1"}, entry=None))
            with caplog.at_level(logging.ERROR):
                refused = client.post("/v1/jobs", json=submission(), headers=auth())

        assert refused.status_code == 503, refused.text
        assert socket.gethostname() in caplog.text
        assert "timeout_ms" in caplog.text


class TestTheLastChange:
    """Each row that a save of the page sets shows the account and the time of
    the newest ``settings_changed`` Audit Record that names its variable,
    only to a caller who may read the Audit page (ADR 0145)."""

    @staticmethod
    def saves(app: App) -> list[AuditRow]:
        """Each ``settings_changed`` Audit Record of the store."""
        return [r for r in app.records() if r.entry.event == "settings_changed"]

    def test_a_save_shows_its_account_and_time_on_the_row(self, tmp_path):
        app = App(tmp_path, rows=hand_written(KATRA_RETRY_ATTEMPTS="2"))
        save(app.client, {"tiers.base.model": "first-model"})
        save(app.client, {"tiers.base.model": OTHER_MODEL})

        rows = rows_of(app.client)

        record = self.saves(app)[-1]
        assert rows["tiers.base.model"]["changed_by"] == {
            "account": record.entry.actor.name,
            "time": record.time.astimezone(UTC).isoformat(),
            "seq": record.seq,
        }
        assert record.entry.actor.name
        # A row that no recorded save set shows no change, and no row that a
        # file or a default sets does.
        assert "changed_by" not in rows["resilience.attempts"]
        assert {row["source"] for row in rows.values() if "changed_by" in row} == {
            "page"
        }
        assert any(row["source"] == "default" for row in rows.values())

    def test_the_response_of_a_save_holds_its_change(self, tmp_path):
        app = App(tmp_path)

        data = save(app.client, {"tiers.base.model": OTHER_MODEL}).json()["settings"]

        row = next(row for row in data["rows"] if row["key"] == "tiers.base.model")
        assert row["changed_by"]["seq"] == self.saves(app)[-1].seq

    def test_a_row_older_than_the_records_read_shows_no_change(
        self, tmp_path, monkeypatch
    ):
        from webapp import deployment_settings

        monkeypatch.setattr(deployment_settings, "LAST_CHANGES_READ", 1)
        app = App(tmp_path)
        save(app.client, {"resilience.attempts": "2"})
        save(app.client, {"tiers.base.model": OTHER_MODEL})

        rows = rows_of(app.client)

        assert rows["resilience.attempts"]["source"] == "page"
        assert "changed_by" not in rows["resilience.attempts"]
        assert rows["tiers.base.model"]["changed_by"]["seq"] == self.saves(app)[-1].seq

    def test_a_row_that_the_environment_sets_shows_no_change(self, tmp_path):
        app = App(tmp_path)
        save(app.client, {"tiers.base.model": OTHER_MODEL})

        later = App(tmp_path, store=app.store, KATRA_MODEL_BASE_MODEL=BASE_MODEL)

        row = rows_of(later.client)["tiers.base.model"]
        assert row["source"] == "process"
        assert "changed_by" not in row

    def test_the_read_writes_its_audit_read_record(self, tmp_path):
        app = App(tmp_path)

        app.client.get("/settings")

        last = app.records()[-1]
        assert (last.entry.event, last.entry.detail) == (
            "audit_read",
            {"route": "/settings", "filter": {"event": "settings_changed"}},
        )

    def test_a_caller_who_may_not_read_the_audit_page_gets_no_change(
        self, tmp_path, monkeypatch
    ):
        from katra.authorization import PERMISSIONS, PermissionRow

        app = App(tmp_path)
        save(app.client, {"tiers.base.model": OTHER_MODEL})
        monkeypatch.setitem(
            PERMISSIONS, "audit.read", PermissionRow(roles=frozenset(), effect="read")
        )
        before = len(app.records())

        page = app.client.get("/settings")
        saved = save(app.client, {"tiers.base.model": BASE_MODEL})

        assert page.status_code == saved.status_code == 200
        for rows in (page_data(page)["rows"], saved.json()["settings"]["rows"]):
            assert not [row for row in rows if "changed_by" in row]
        later = app.records()[before:]
        assert "audit_read" not in [r.entry.event for r in later]
