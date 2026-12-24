"""Each log line of both apps is one JSON object with fixed fields (ADR 0145).

The tests read the text that the configured handler writes, not the log
records, so a line that is not JSON fails them.
"""

import asyncio
import io
import json
import logging
import logging.config
import re
import subprocess
import sys
from datetime import UTC, datetime
from weakref import WeakSet

import pytest
from fastapi.testclient import TestClient

import katra.log_lines
from evals.harness.paths import REPO_ROOT
from katra.brand import BRAND_NAME_VAR, DEFAULT_NAME
from katra.log_lines import LOG_CONFIG, JsonLines
from tests.factories import TOKENS, StubPipelineRunner, memory_store
from tests.test_api import IssuerVerifier, auth, make_client, submission
from tests.test_settings_save import App, hand_written, save, v1_app
from tests.test_webapp import (  # noqa: F401
    LOOPBACK,
    run_to_completion,
    startup_for,
    tiers,
)
from webapp.main import create_app as create_webapp

FIELDS = ["time", "severity", "service", "message", "logger", "request_id"]
JOB_ID = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def log_lines(monkeypatch):
    """The service's own log configuration, and a reader of the lines it writes.

    The configured handler writes to a buffer of the test, not to the stderr
    stream of a pytest phase. The reader parses each line it reads, so a line
    that is not JSON fails the test there. No app of an earlier test counts as
    an app that serves.
    """
    monkeypatch.setattr(katra.log_lines, "_SERVED", WeakSet())
    # The default configuration of uvicorn stops its lines before the root handler.
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", True)
    named = [logging.getLogger(name) for name in LOG_CONFIG["loggers"]]
    root = logging.getLogger()
    levels = [(logger, logger.level) for logger in (root, *named)]
    logging.config.dictConfig(LOG_CONFIG)
    [handler] = [h for h in root.handlers if isinstance(h.formatter, JsonLines)]
    buffer = io.StringIO()
    handler.setStream(buffer)

    def read() -> list[dict]:
        return [json.loads(line) for line in buffer.getvalue().splitlines()]

    yield read
    root.removeHandler(handler)
    for logger, level in levels:
        logger.setLevel(level)


def only(lines: list[dict], logger: str) -> dict:
    """The one line of ``logger``. An Audit Record's line is an OCSF event,
    which names no logger."""
    [line] = [line for line in lines if line.get("logger") == logger]
    return line


def test_a_v1_line_is_one_json_object_with_the_fixed_fields(log_lines):
    client, _ = make_client(verifier=IssuerVerifier())

    client.get(f"/v1/jobs/{JOB_ID}", headers=auth("one-token"))

    line = only(log_lines(), "katra.api")
    assert list(line) == FIELDS
    assert line["severity"] == "WARNING"
    assert "names no Machine Account" in line["message"]
    assert re.fullmatch(r"[0-9a-f]{32}", line["request_id"])
    stamp = datetime.fromisoformat(line["time"])
    assert stamp.utcoffset() == UTC.utcoffset(None)


def broken_store():
    """A store whose account read raises."""
    store = memory_store(*TOKENS.values())

    async def down():
        raise RuntimeError("the store\nis down")

    store.account_tables.machine_accounts.api_sources = down
    return store


def test_a_traceback_stays_inside_the_one_line(log_lines):
    client, _ = make_client(store=broken_store(), raise_server_exceptions=False)

    response = client.get(f"/v1/jobs/{JOB_ID}", headers=auth())

    assert response.status_code == 500
    line = only(log_lines(), "katra.api")
    assert line["severity"] == "ERROR"
    assert "Traceback" in line["message"]
    assert "the store\nis down" in line["message"]
    assert line["request_id"]


def test_each_web_app_request_gets_its_own_request_id(log_lines, tiers):  # noqa: F811
    client = TestClient(create_webapp(startup_for(tiers)), base_url=LOOPBACK)

    for _ in range(2):
        client.post("/analyze", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    logging.getLogger("webapp").warning("a line outside a request")

    lines = log_lines()
    assert all(list(line) == FIELDS for line in lines)
    *_, outside = lines
    refusals = [line for line in lines if "not same-origin" in line["message"]]
    first, second = (line["request_id"] for line in refusals)
    assert first and second and first != second
    assert outside["request_id"] is None


class LoggingRunner(StubPipelineRunner):
    async def run(self, job, on_node):
        logging.getLogger("katra.test").info("the job runs")
        return await super().run(job, on_node)


def test_a_job_line_carries_the_id_of_the_request_that_started_the_job(log_lines):
    client, _ = make_client(runner=LoggingRunner())

    client.post("/v1/jobs", json=submission(), headers=auth())

    lines = log_lines()
    job = only(lines, "katra.test")
    accepted = only(lines, "katra.api")
    assert "of Machine Account alice" in accepted["message"]
    assert job["request_id"] and job["request_id"] == accepted["request_id"]


def test_a_web_app_job_line_carries_a_request_id(
    log_lines,
    tiers,  # noqa: F811
):
    client = TestClient(
        create_webapp(startup_for(tiers, runner=LoggingRunner())), base_url=LOOPBACK
    )

    run_to_completion(client)

    # Only the POST of /analyze starts the job.
    assert only(log_lines(), "katra.test")["request_id"]


def test_a_litellm_line_holds_no_secret(log_lines):
    key = "sk-ant-api03-" + "a1B2" * 20

    logging.getLogger("LiteLLM").warning("calling with key %s", key)

    [line] = log_lines()
    assert key not in line["message"]
    assert "REDACTED" in line["message"]


#: Reads, in a new process, each logger that has a handler of its own or sends
#: no line up, after both apps are imported. A new process, because a test
#: that starts uvicorn with its default configuration gives uvicorn's loggers
#: handlers of their own.
_WRITERS = """
import logging
import katra.api
import webapp.main

print(sorted(
    name
    for name, logger in logging.root.manager.loggerDict.items()
    if isinstance(logger, logging.Logger)
    and (
        not logger.propagate
        or any(not isinstance(h, logging.NullHandler) for h in logger.handlers)
    )
))
"""


def test_each_logger_sends_its_lines_to_the_root_handler():
    """A library handler writes in its own format; litellm gives itself one."""
    result = subprocess.run(
        [sys.executable, "-c", _WRITERS],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )

    assert result.stdout.strip() == "[]"


#: Writes one line in a new process that imports no app, with the service's
#: log configuration.
_NO_APP_LINE = """
import logging
import logging.config
from katra.log_lines import LOG_CONFIG

logging.config.dictConfig(LOG_CONFIG)
logging.getLogger("katra.test").warning("a line of no app")
"""


def test_a_line_of_a_process_with_no_app_carries_the_default_name():
    result = subprocess.run(
        [sys.executable, "-c", _NO_APP_LINE],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )

    line = json.loads(result.stderr.splitlines()[-1])
    assert (line["service"], line["logger"]) == (DEFAULT_NAME, "katra.test")


#: The header of a request that the web app refuses with a line.
CROSS_SITE = {"Sec-Fetch-Site": "cross-site"}


def web_app_line(client: TestClient) -> None:
    """Make the web app write one line: it refuses a cross-site POST."""
    client.post("/analyze", json={}, headers=CROSS_SITE)


def v1_line(client: TestClient) -> None:
    """Make ``/v1`` write one line: it refuses a token of no Machine Account."""
    client.get(f"/v1/jobs/{JOB_ID}", headers=auth("one-token"))


def services(lines: list[dict], words: str) -> list[str]:
    """The ``service`` of each line whose message holds ``words``."""
    return [line["service"] for line in lines if words in line.get("message", "")]


def test_a_web_app_line_before_the_settings_read_carries_the_default_name(
    log_lines, tmp_path
):
    """The web app reads the settings at its start. A line before the start
    carries the default name, and a line of the app after it the stored name."""
    app = App(tmp_path, rows=hand_written(**{BRAND_NAME_VAR: "Acme Security"}))
    logging.getLogger("katra.test").warning("before the start")

    with app.client:
        web_app_line(app.client)

    lines = log_lines()
    assert services(lines, "before the start") == [DEFAULT_NAME]
    assert services(lines, "not same-origin") == ["Acme Security"]


def test_a_save_that_changes_the_name_changes_the_next_web_app_line(
    log_lines, tmp_path
):
    app = App(tmp_path)
    web_app_line(app.client)

    saved = save(app.client, {"brand.name": "Acme Security"})
    web_app_line(app.client)

    assert saved.status_code == 200, saved.text
    assert services(log_lines(), "not same-origin") == [DEFAULT_NAME, "Acme Security"]


def test_a_new_revision_changes_the_name_of_the_next_v1_line(
    log_lines, tmp_path, monkeypatch
):
    """``/v1`` reads the name of each newer settings revision, with no
    restart, and the ``logger`` field keeps the module path."""
    app, store = v1_app(
        tmp_path, monkeypatch, hand_written(**{BRAND_NAME_VAR: "Acme Security"})
    )

    with TestClient(app) as client:
        client.get(f"/v1/jobs/{JOB_ID}", headers=auth())
        asyncio.run(store.settings.save(1, {BRAND_NAME_VAR: "Other Name"}, entry=None))
        # The token check of a request reads the newer revision.
        client.get(f"/v1/jobs/{JOB_ID}", headers=auth())
        client.get(f"/v1/jobs/{JOB_ID}", headers=auth())

    lines = [line for line in log_lines() if line.get("logger") == "katra.api"]
    first, *_, last = services(lines, "accepted the")
    assert (first, last) == ("Acme Security", "Other Name")


def test_two_apps_in_one_process_each_name_their_own_lines(log_lines, tmp_path):
    """The Brand of a line comes from the app that writes it, so an app that
    a process builds later does not rename the lines of an earlier app."""
    web = App(tmp_path, rows=hand_written(**{BRAND_NAME_VAR: "Acme Security"}))
    v1, _ = make_client(verifier=IssuerVerifier())

    with web.client:
        web_app_line(web.client)
        v1_line(v1)
        web_app_line(web.client)
    logging.getLogger("katra.test").warning("a line of no app")

    lines = log_lines()
    assert services(lines, "not same-origin") == ["Acme Security", "Acme Security"]
    assert services(lines, "names no Machine Account") == [DEFAULT_NAME]
    assert services(lines, "a line of no app") == [DEFAULT_NAME]


def test_an_adc_login_with_no_project_writes_no_warning(
    log_lines, tmp_path, monkeypatch
):
    """``google.auth.default()`` with a login that carries no project writes no
    WARNING line. The service reads the Vertex project from its own setting,
    never from the login."""
    import google.auth

    login = tmp_path / "application_default_credentials.json"
    login.write_text(
        json.dumps(
            {
                "type": "authorized_user",
                "client_id": "a-client",
                "client_secret": "a-secret",
                "refresh_token": "a-token",
            }
        )
    )
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(login))
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path / "gcloud"))
    for name in ("GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT"):
        monkeypatch.delenv(name, raising=False)

    _, project = google.auth.default()

    assert project is None
    assert [line for line in log_lines() if line["severity"] == "WARNING"] == []


def test_the_server_lines_carry_the_name_of_the_one_app(log_lines, tmp_path):
    """``uvicorn`` writes its start and stop lines outside the call of the
    app. Once the one app of the process serves, they carry its name."""
    app = App(tmp_path, rows=hand_written(**{BRAND_NAME_VAR: "Acme Security"}))
    server = logging.getLogger("uvicorn.error")

    server.info("Started server process")
    with app.client:
        server.info("Uvicorn running")
    server.info("Finished server process")

    lines = log_lines()
    assert services(lines, "Started server process") == [DEFAULT_NAME]
    assert services(lines, "Uvicorn running") == ["Acme Security"]
    assert services(lines, "Finished server process") == ["Acme Security"]
