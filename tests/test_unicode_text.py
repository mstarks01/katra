"""Caller text holds no surrogate code point, at each entry (#2826).

A JSON escape such as ``"\\ud800"`` decodes to a surrogate, and
``str.encode`` raises on it. :func:`~katra.characters.carries_surrogate` is
the one rule. ``Source``, :func:`~katra.characters.plain_name` and the web
app's JSON body reader call it, so each entry refuses the text before
admission encodes it, and no entry replaces a code point.
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest
from pydantic import ValidationError

from katra.characters import NOT_UNICODE, carries_surrogate, plain_name
from katra.engine import EngineInputError
from katra.sources import Source
from tests.factories import WEB_OWNER, StubPipelineRunner
from tests.test_api import auth, make_client, one_framework
from tests.test_engine import analyze, engine_for
from tests.test_pause import waiting
from tests.test_webapp import SAME_ORIGIN, posted, tiers  # noqa: F401
from tests.test_webapp_questions import seeded_client
from webapp.page import NOT_UNICODE_BODY, _holds_surrogate

SURROGATE = "\ud800"


def _encodes(char: str) -> bool:
    try:
        char.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def test_the_rule_agrees_with_the_encoder_over_every_code_point():
    """The rule and ``str.encode`` answer one question, so the test holds
    them against each other."""
    refused = [
        code
        for code in range(sys.maxunicode + 1)
        if carries_surrogate(chr(code)) == _encodes(chr(code))
    ]
    assert refused == []


@pytest.mark.parametrize("kind", ["description", "transcript", "diagram"])
def test_a_source_refuses_a_surrogate_in_its_text(kind):
    text = f"flowchart LR\n  A[{SURROGATE}] --> B" if kind == "diagram" else "x\udc00"
    with pytest.raises(ValidationError, match="not valid Unicode"):
        Source(kind=kind, label="Notes", text=text)


def test_a_name_refuses_a_surrogate():
    with pytest.raises(ValueError, match="not valid Unicode"):
        plain_name("Orders" + SURROGATE)


def test_the_engine_refuses_a_surrogate_in_the_system_name():
    engine = engine_for(StubPipelineRunner())
    with pytest.raises(EngineInputError, match="not valid Unicode"):
        analyze(engine, "text", system_name="Orders" + SURROGATE)


def test_the_body_walk_reaches_a_string_past_the_recursion_limit():
    """The walk keeps its own stack, so a deep body gets the refusal and not
    a ``RecursionError``."""
    deep: object = SURROGATE
    for _ in range(sys.getrecursionlimit() * 2):
        deep = [deep]
    assert _holds_surrogate(deep)
    assert not _holds_surrogate({"key": [1, 2.5, True, None, "text"]})


def _raw_post(client, path, body, headers):
    """``body`` as JSON with each surrogate as an escape, as a client sends it."""
    return client.post(
        path,
        content=json.dumps(body).encode(),
        headers=headers | {"content-type": "application/json"},
    )


class TestV1:
    def _submit(self, **fields):
        client, _ = make_client()
        body = {
            "sources": [{"kind": "description", "label": "Notes", "text": "abc"}],
            "frameworks": one_framework(),
        }
        source = body["sources"][0] | fields.pop("source", {})
        return _raw_post(
            client, "/v1/jobs", body | {"sources": [source]} | fields, auth()
        )

    @pytest.mark.parametrize("kind", ["description", "transcript"])
    def test_a_surrogate_in_a_source_text_is_a_422_that_names_the_field(self, kind):
        response = self._submit(source={"kind": kind, "text": "abc" + SURROGATE})
        assert response.status_code == 422, response.text
        assert response.headers["content-type"] == "application/problem+json"
        (error,) = response.json()["errors"]
        assert error["loc"] == "body.sources.0.text"
        assert NOT_UNICODE in error["msg"]

    def test_a_surrogate_in_the_system_name_is_a_422(self):
        response = self._submit(system_name="Orders" + SURROGATE)
        assert response.status_code == 422, response.text
        (error,) = response.json()["errors"]
        assert error["loc"] == "body.system_name"
        assert NOT_UNICODE in error["msg"]


class TestTheWebApp:
    def _refused(self, response):
        assert response.status_code == 400, response.text
        assert response.json() == {"message": NOT_UNICODE_BODY}

    def test_a_surrogate_in_a_source_text_is_refused(self, tiers):  # noqa: F811
        client, _ = seeded_client(tiers)
        body = posted("A web app talks to a database.")
        body["sources"][0]["text"] += SURROGATE
        self._refused(_raw_post(client, "/analyze", body, SAME_ORIGIN))

    def test_a_surrogate_in_the_name_is_refused(self, tiers):  # noqa: F811
        client, _ = seeded_client(tiers)
        body = posted("A web app talks to a database.") | {"name": "N" + SURROGATE}
        self._refused(_raw_post(client, "/analyze", body, SAME_ORIGIN))

    def test_a_surrogate_in_a_title_is_refused(self, tiers):  # noqa: F811
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        response = client.put(
            f"/workspace/runs/{job}/title",
            content=json.dumps({"title": "T" + SURROGATE}).encode(),
            headers=SAME_ORIGIN | {"content-type": "application/json"},
        )
        self._refused(response)
        assert asyncio.run(store.get(job)).title is None

    def test_a_surrogate_in_a_key_of_an_answer_is_refused(self, tiers):  # noqa: F811
        """A key of an object is text too: ``facets`` takes any key."""
        client, store = seeded_client(tiers)
        job = waiting(store, owner=WEB_OWNER)
        fact = {"key": ["store:orders-db", "encryption_at_rest", "", "", "", ""]}
        body = {"facts": [fact | {"facets": {SURROGATE: "yes"}}], "revision": 0}
        self._refused(_raw_post(client, f"/answer/{job}", body, SAME_ORIGIN))

    def test_a_surrogate_in_an_upload_is_refused(self, tiers):  # noqa: F811
        client, _ = seeded_client(tiers)
        body = {
            "name": "Notes",
            "kind": "description",
            "format": "text/plain",
            "text": "abc" + SURROGATE,
        }
        self._refused(_raw_post(client, "/workspace/files", body, SAME_ORIGIN))
