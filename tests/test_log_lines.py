"""Each log line of both apps is one JSON object with fixed fields (ADR 0145).

The tests read the text that the configured handler writes, not the log
records, so a line that is not JSON fails them.
"""

import io
import json
import logging
import logging.config
import re
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from katra.log_lines import LOG_CONFIG, JsonLines
from tests.factories import TOKENS, StubPipelineRunner, memory_store
from tests.source_tree import REPO_ROOT
from tests.test_api import IssuerVerifier, auth, make_client, submission
from tests.test_webapp import (  # noqa: F401
    LOOPBACK,
    run_to_completion,
    startup_for,
    tiers,
)
from webapp.main import create_app as create_webapp

FIELDS = ["time", "severity", "message", "logger", "request_id"]
JOB_ID = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def log_lines():
    """The service's own log configuration, and a reader of the lines it writes.

    The configured handler writes to a buffer of the test, not to the stderr
    stream of a pytest phase. The reader parses each line it reads, so a line
    that is not JSON fails the test there.
    """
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
