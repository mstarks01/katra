"""The one reader of whether a model reads images (ADR 0166)."""

from __future__ import annotations

import json
from functools import partial

import httpx
import pytest

from katra import model_gate
from katra.model_gate import (
    image_models,
    listed_image_models,
    reads_images,
)
from katra.offline import OFFLINE_ENV
from katra.vendors import vendor_for

#: A model that the pinned map does not hold.
UNMAPPED = "openai/a-model-the-map-does-not-hold"


def _row(model_id: str, inputs: object, parameters: object) -> dict[str, object]:
    return {
        "id": model_id,
        "architecture": {"input_modalities": inputs},
        "supported_parameters": parameters,
    }


@pytest.fixture
def online(monkeypatch):
    """A process that reads lists: offline mode off, and no list read yet."""
    monkeypatch.delenv(OFFLINE_ENV, raising=False)
    monkeypatch.setattr(model_gate, "_listed", {})


def _serve(monkeypatch, body: bytes, status: int = 200) -> list[httpx.Request]:
    """Answer the list's address with ``body``; give each request sent."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status, content=body)

    client = partial(httpx.Client, transport=httpx.MockTransport(answer))
    monkeypatch.setattr(httpx, "Client", client)
    return sent


class TestTheMapAnswersFirst:
    def test_a_model_the_map_marks_reads_images(self):
        assert reads_images(vendor_for("anthropic"), "claude-sonnet-5")

    def test_an_unmapped_model_reads_no_image_offline(self):
        """The suite runs offline, so no list is read."""
        assert not reads_images(vendor_for("openrouter"), UNMAPPED)

    def test_a_vendor_with_no_list_reads_none(self, online):
        assert listed_image_models("openai") == frozenset()


class TestTheVendorList:
    def test_the_list_answers_for_an_unmapped_model(self, online, monkeypatch):
        sent = _serve(
            monkeypatch,
            json.dumps(
                {"data": [_row(UNMAPPED, ["text", "image"], ["tools"])]}
            ).encode(),
        )

        assert reads_images(vendor_for("openrouter"), UNMAPPED)
        assert reads_images(vendor_for("openrouter"), UNMAPPED)
        assert [str(request.url) for request in sent] == [
            model_gate.OPENROUTER_MODELS_URL
        ]
        assert "authorization" not in sent[0].headers

    def test_a_model_needs_image_input_and_tools(self, online, monkeypatch):
        rows = [
            _row("a/both", ["text", "image"], ["tools", "seed"]),
            _row("a/no-tools", ["text", "image"], ["seed"]),
            _row("a/text-only", ["text"], ["tools"]),
            _row("a/odd-shapes", "image", None),
            {"id": "a/no-architecture", "supported_parameters": ["tools"]},
            {"architecture": {"input_modalities": ["image"]}},
            "not a row",
        ]
        _serve(monkeypatch, json.dumps({"data": rows}).encode())

        assert listed_image_models("openrouter") == {"a/both"}

    @pytest.mark.parametrize(
        ("body", "status"),
        [
            (b"[]", 200),
            (b'{"data": {}}', 200),
            (b"not json", 200),
            (b'{"data": []}', 503),
        ],
    )
    def test_a_failed_read_reads_no_model_and_is_not_kept(
        self, online, monkeypatch, body, status
    ):
        _serve(monkeypatch, body, status)

        assert not reads_images(vendor_for("openrouter"), UNMAPPED)
        assert model_gate._listed == {}

    def test_a_list_larger_than_the_bound_is_refused(self, online, monkeypatch):
        monkeypatch.setattr(model_gate, "MODEL_LIST_MAX_BYTES", 8)
        _serve(monkeypatch, b'{"data": []}')

        assert listed_image_models("openrouter") == frozenset()

    def test_a_read_over_the_deadline_is_refused(self, online, monkeypatch):
        monkeypatch.setattr(model_gate, "MODEL_LIST_TOTAL_SECONDS", -1)
        _serve(monkeypatch, b'{"data": []}')

        assert listed_image_models("openrouter") == frozenset()
        assert model_gate._listed == {}

    def test_the_settings_list_holds_the_listed_models(self, online, monkeypatch):
        _serve(
            monkeypatch,
            json.dumps({"data": [_row(UNMAPPED, ["image"], ["tools"])]}).encode(),
        )

        assert UNMAPPED in image_models("openrouter")


def test_each_suggested_image_model_reads_images():
    for name in ("anthropic", "openai", "gemini"):
        vendor = vendor_for(name)
        models = image_models(name)
        assert models
        assert all(reads_images(vendor, model) for model in models)
