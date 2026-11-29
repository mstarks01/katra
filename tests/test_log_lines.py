"""Each log line of both apps is one JSON object with fixed fields (ADR 0145).

The tests read the text that the configured handler writes, not the log
records, so a line that is not JSON fails them.
"""

import io
import json
import logging
import logging.config
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from katra.jobs import InMemoryJobStore
from katra.log_lines import LOG_CONFIG, JsonLines
from tests.test_api import IssuerVerifier, auth, make_client
from tests.test_webapp import LOOPBACK, startup_for, tiers  # noqa: F401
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
    [line] = [line for line in lines if line["logger"] == logger]
    return line


def test_a_v1_line_is_one_json_object_with_the_fixed_fields(log_lines):
    client, _ = make_client(verifier=IssuerVerifier())

    client.get(f"/v1/jobs/{JOB_ID}", headers=auth("local-token"))

    line = only(log_lines(), "katra.api")
    assert list(line) == FIELDS
    assert line["severity"] == "WARNING"
    assert "reserved local one" in line["message"]
    assert re.fullmatch(r"[0-9a-f]{32}", line["request_id"])
    stamp = datetime.fromisoformat(line["time"])
    assert stamp.utcoffset() == UTC.utcoffset(None)


class BrokenStore(InMemoryJobStore):
    async def principal(self, identity):
        raise RuntimeError("the store\nis down")


def test_a_traceback_stays_inside_the_one_line(log_lines):
    client, _ = make_client(store=BrokenStore(), raise_server_exceptions=False)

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


def test_each_logger_sends_its_lines_to_the_root_handler():
    """A library handler writes in its own format; litellm gives itself one."""
    writers = {
        name: (logger.handlers, logger.propagate)
        for name, logger in logging.root.manager.loggerDict.items()
        if isinstance(logger, logging.Logger)
        and (
            not logger.propagate
            or any(not isinstance(h, logging.NullHandler) for h in logger.handlers)
        )
    }

    assert writers == {}
