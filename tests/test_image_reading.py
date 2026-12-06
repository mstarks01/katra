"""The ``read_image`` node: its request, its build-time check, its token
reservation and the reading row it writes (ADRs 0162, 0164).

Each test runs offline. The model is a scripted ``BaseLlm`` or the build's
own translator over a client that sends nothing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import threading
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from katra import image_reading
from katra.binding import build_tier_adapters
from katra.budgets import BYTES_PER_TOKEN, BudgetPolicy, tokens_of
from katra.conformance import REFERENCE_MODELS
from katra.image_reading import ImageModel, ReadingRefusal, read_image
from katra.image_requests import (
    IMAGE_TOKENS,
    call_tokens,
    image_request,
    reserved_tokens,
)
from katra.images import DecodedImage, ImageDecoderMissing, ImageRefusal
from katra.jobs import JobRecord, UsageRow, check_bounds
from katra.ladder import MAX_REASKS
from katra.model_gate import ModelGateError
from katra.model_tiers import (
    SUPPORTED_VERSION,
    ModelConfigError,
    ModelTierConfig,
    TierSelection,
    load_model_tiers,
)
from katra.provider import REASK_ERRORS_MAX_BYTES, GenerationRequest
from katra.readings import ImageRead, ReadingRow, new_reading_id
from katra.resilience import load_resilience
from katra.retry import RefusedCompletionError, TruncatedCompletionError
from katra.sampling import TierSampling, load_sampling
from katra.sources import Source
from katra.vendors import VENDOR_NAMES, vendor_for
from tests.factories import PROJECT_ROOT, declared_env, sample_selection
from tests.memory_job_store import InMemoryJobStore

SAMPLING = TierSampling(max_output_tokens=16_384)
SELECTION = TierSelection(
    vendor="anthropic", model="claude-sonnet-5", reads_images=True
)
PNG = b"\x89PNG\r\n\x1a\nnot-decoded-here"
DECODED = DecodedImage(png=PNG, source_size=(3000, 1500), sent_size=(2576, 1288))
BUDGET = BudgetPolicy(
    window_seconds=3600,
    max_jobs_per_window=1,
    max_tokens_per_window=200_000,
    global_max_tokens_per_window=1_000_000,
)

A_DFD = {
    "outcome": "dfd",
    "nodes": [
        {
            "name": "Browser",
            "technology": "",
            "type": "external_entity",
            "group": None,
            "name_stated": True,
        },
        {
            "name": "API",
            "technology": "Go",
            "type": "process",
            "group": "Pods",
            "name_stated": True,
        },
    ],
    "groups": [
        {"name": "VPC", "kind": "trust_zone", "parent": None, "name_stated": True},
        {"name": "Pods", "kind": "group", "parent": "VPC", "name_stated": False},
    ],
    "edges": [
        {
            "source": {"kind": "node", "name": "Browser"},
            "target": {"kind": "group", "name": "VPC"},
            "direction": "one_way",
            "data": "orders",
            "protocol": "HTTPS",
        }
    ],
}


class ScriptedModel(BaseLlm):
    """A model that answers each request with ``answer`` and keeps it, or
    raises ``error``."""

    answer: str = ""
    error: Any = None
    total_tokens: int = 7_000
    requests: list[LlmRequest] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(llm_request)
        if self.error is not None:
            raise self.error
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=self.answer)]),
            model_version="claude-sonnet-5-served",
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=self.total_tokens - 1_000,
                candidates_token_count=1_000,
                total_token_count=self.total_tokens,
            ),
        )


def scripted(answer: object = A_DFD, **fields: Any) -> ScriptedModel:
    return ScriptedModel(model="scripted", answer=json.dumps(answer), **fields)


@pytest.fixture
def decode(monkeypatch):
    """Replace the sandbox decode with ``DECODED``, and count the decodes."""
    seen: list[bytes] = []

    def fake(data: bytes):
        seen.append(data)
        return DECODED

    monkeypatch.setattr(image_reading, "decode_image", fake)
    return seen


@pytest.fixture
def store():
    return ReadingStore()


class ReadingStore(InMemoryJobStore):
    """The in-memory store, with the reading rows that the ``sql`` store
    keeps."""

    def __init__(self) -> None:
        super().__init__()
        self.readings: list[ReadingRow] = []

    async def add_reading(self, row: ReadingRow) -> None:
        self.readings.append(row)


def _read(model: BaseLlm, store, *, selection=SELECTION, budget=BUDGET):
    return read_image(
        b"the uploaded bytes",
        reading_id=new_reading_id(),
        owner_id="owner-1",
        owner_file_id=None,
        name="diagram.png",
        reader=ImageModel(model=model, selection=selection, sampling=SAMPLING),
        store=store,
        budget=budget,
        keep_file=None,
        source_size=None,
    )


def run(model: BaseLlm, store, *, selection: TierSelection = SELECTION, budget=BUDGET):
    return asyncio.run(_read(model, store, selection=selection, budget=budget))


def usage_of(store) -> list[UsageRow]:
    return list(store._usage.values())


class TestTheRequest:
    def test_the_png_is_a_part_of_the_user_message_and_never_of_the_system(self):
        request = image_request(PNG, SAMPLING)

        (turn,) = request.contents
        images = [part.inline_data for part in turn.parts if part.inline_data]
        assert turn.role == "user"
        assert [(blob.mime_type, blob.data) for blob in images] == [("image/png", PNG)]
        assert isinstance(request.config.system_instruction, str)
        assert request.config.response_schema is ImageRead
        assert request.config.max_output_tokens == SAMPLING.max_output_tokens

    def test_the_model_fills_a_schema_of_closed_sets(self):
        schema = json.dumps(ImageRead.model_json_schema())

        for closed in ('"external_entity"', '"trust_zone"', '"two_ways"', '"other"'):
            assert closed in schema


def _tiers(vendor: str) -> ModelTierConfig:
    base, strong = REFERENCE_MODELS[vendor]
    raw: dict[str, Any] = {
        "version": SUPPORTED_VERSION,
        "review_independence": "shared",
        "tiers": {
            "base": {"vendor": vendor, "model": base, "reads_images": True},
            "strong": {"vendor": vendor, "model": strong},
        },
    }
    entry = vendor_for(vendor)
    if len(entry.credential_modes) > 1:
        raw["credentials"] = {vendor: entry.credential_modes[0]}
    if len(entry.charge_modes) > 1:
        raw["charges"] = {vendor: entry.charge_modes[0]}
    return ModelTierConfig.model_validate(raw)


def _build(tiers: ModelTierConfig, sampling_toml: str | None = None, tmp_path=None):
    sampling = PROJECT_ROOT / "config" / "sampling.toml"
    if sampling_toml is not None:
        sampling = tmp_path / "sampling.toml"
        sampling.write_text(sampling_toml)
    vendor = tiers.tiers["base"].vendor
    return build_tier_adapters(
        tiers,
        load_sampling(sampling, env={}),
        load_resilience(PROJECT_ROOT / "config" / "resilience.toml"),
        env=declared_env(vendor, tiers.credential_mode(vendor)),
    )


class TestTheBuildCheck:
    """At the build, offline, the request that LiteLLM gets for each Vendor
    with ``reads_images`` holds one ``image_url`` part in a user message."""

    @pytest.mark.parametrize("vendor", VENDOR_NAMES)
    def test_each_vendor_s_request_keeps_its_image(self, vendor):
        assert _build(_tiers(vendor))

    def test_a_request_that_loses_its_image_fails_the_build(self, monkeypatch):
        def no_image(png: bytes, sampling: TierSampling) -> LlmRequest:
            request = image_request(png, sampling)
            request.contents[0].parts = [
                types.Part(text="Read it."),
                types.Part(inline_data=types.Blob(data=png)),
            ]
            return request

        monkeypatch.setattr("katra.image_requests.image_request", no_image)

        with pytest.raises(ModelGateError, match="holds 0 image_url part"):
            _build(_tiers("anthropic"))

    def test_a_row_that_reads_images_needs_an_output_bound(self, tmp_path):
        bare = "version = 6\n[tiers.base]\n[tiers.strong]\n"

        with pytest.raises(ModelGateError, match="needs max_output_tokens"):
            _build(_tiers("openai"), bare, tmp_path)

    def test_the_check_reads_no_vision_flag_of_the_model_map(self, monkeypatch):
        """``supports_vision`` is a claim in a data file: the check builds the
        request instead, so a map that says no changes nothing."""
        import litellm

        monkeypatch.setattr(litellm, "supports_vision", lambda *_, **__: False)

        assert _build(_tiers("anthropic"))


class TestTheTokenTable:
    def test_each_vendor_counts_the_largest_image_the_decoder_sends(self):
        for vendor in VENDOR_NAMES:
            assert IMAGE_TOKENS[vendor](2576, 2576) > 0

    @pytest.mark.parametrize(
        ("vendor", "size", "tokens"),
        [
            # 92 x 92 squares of 28 px, held at the 4,784-token shrink.
            ("anthropic", (2576, 2576), 4_784),
            # 69 x 39 squares: 1920 x 1080 is not shrunk and costs 2,691.
            ("anthropic", (1920, 1080), 2_691),
            # 81 x 81 patches of 32 px, times 1.2.
            ("openai", (2576, 2576), 7_874),
            # The tile rule is the larger one for a small image: one tile.
            ("openai", (100, 100), 255),
            ("gemini", (384, 384), 258),
            ("gemini", (1536, 800), 4 * 258),
            ("vertex", (2576, 2576), 7_874),
        ],
    )
    def test_the_rule_of_each_vendor_page(self, vendor, size, tokens):
        assert IMAGE_TOKENS[vendor](*size) == tokens

    def test_the_reservation_holds_the_image_the_text_and_the_output_bound(self):
        tokens = reserved_tokens("anthropic", 16_384)

        assert tokens > IMAGE_TOKENS["anthropic"](2576, 2576) + 16_384

    def test_the_reservation_covers_the_call_and_each_re_ask(self):
        """A re-ask sends the image and the first answer again, so the
        reservation is the first call and each re-ask that the adapter can
        make."""
        first = call_tokens("anthropic", 16_384, 0)
        again = call_tokens("anthropic", 16_384, 1)

        assert MAX_REASKS == 1
        assert reserved_tokens("anthropic", 16_384) == first + again
        assert again >= first + 16_384 + tokens_of(REASK_ERRORS_MAX_BYTES)

    def test_a_real_re_ask_at_the_limits_fits_its_call_estimate(self):
        """The re-ask that the adapter builds, with the longest answer and
        the longest error text, counts no more tokens than call_tokens."""
        bound = SAMPLING.max_output_tokens
        assert bound is not None
        first = GenerationRequest.project(
            "anthropic/claude-sonnet-5", image_request(PNG, SAMPLING)
        )
        answer = types.Content(
            role="model",
            parts=[types.Part(text="x" * math.ceil(bound * BYTES_PER_TOKEN))],
        )
        request = first.reasked(answer, "e" * REASK_ERRORS_MAX_BYTES)

        texts = [
            part.text
            for content in request.contents
            for part in content.parts or ()
            if part.text
        ]
        text_bytes = sum(
            len(text.encode())
            for text in (
                request.system_instruction or "",
                json.dumps(request.output_schema),
                *texts,
            )
        )
        sent = IMAGE_TOKENS["anthropic"](2576, 2576) + tokens_of(text_bytes) + bound

        assert sent <= call_tokens("anthropic", bound, 1)

    def test_a_row_that_serves_several_families_takes_the_largest_rule(self):
        for vendor in ("bedrock", "openrouter", "vertex"):
            for size in ((2576, 2576), (100, 100), (384, 384)):
                assert IMAGE_TOKENS[vendor](*size) == max(
                    IMAGE_TOKENS[family](*size)
                    for family in ("anthropic", "openai", "gemini")
                )


class TestTheReading:
    def test_the_call_writes_a_draft_row_after_the_flatten(self, decode, store):
        row = run(scripted(), store)

        assert isinstance(row, ReadingRow)
        assert store.readings == [row]
        assert row.state == "draft"
        assert row.name == "diagram.png"
        assert row.image.model == "claude-sonnet-5-served"
        assert (row.image.sent_size.width, row.image.source_size.width) == (2576, 3000)
        # The flatten moved API to the VPC, and pointed the end at the VPC to
        # its one element.
        assert [e.trust_boundary for e in row.dfd.elements] == [None, "VPC"]
        assert row.dfd.data_flows[0].destination.name == "API"
        assert decode == [b"the uploaded bytes"]

    def test_the_measured_usage_replaces_the_reservation(self, decode, store):
        row = run(scripted(total_tokens=9_000), store)

        (usage,) = usage_of(store)
        assert usage.job_id == row.id
        assert usage.reserved_tokens == row.reserved_tokens
        assert row.reserved_tokens == reserved_tokens("anthropic", 16_384)
        assert (usage.measured_tokens, usage.status) == (9_000, "completed")

    def test_an_image_with_no_dfd_gives_its_reason_and_writes_no_row(
        self, decode, store
    ):
        answer = {"outcome": "no_dfd", "reason": "other_diagram", "note": "a chart"}

        refusal = run(scripted(answer), store)

        assert refusal == ReadingRefusal(
            "The model found no data flow diagram (other_diagram). a chart", "no_dfd"
        )
        assert store.readings == []
        assert usage_of(store)[0].status == "completed"

    def test_an_answer_outside_the_schema_writes_no_row(self, decode, store):
        refusal = run(scripted({"outcome": "maybe"}), store)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "schema"
        assert store.readings == []

    def test_a_row_that_does_not_read_images_makes_no_call(self, decode, store):
        model = scripted()

        refusal = run(
            model, store, selection=SELECTION.model_copy(update={"reads_images": False})
        )

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "model"
        assert (model.requests, decode, usage_of(store)) == ([], [], [])

    def test_an_image_the_decoder_refuses_makes_no_call_and_spends_nothing(
        self, monkeypatch, store
    ):
        refused = ImageRefusal("HEIC images are not supported.", "heic")
        monkeypatch.setattr(image_reading, "decode_image", lambda _: refused)
        model = scripted()

        assert run(model, store) == ReadingRefusal(refused.message, "image")
        (usage,) = usage_of(store)
        assert model.requests == []
        assert (usage.measured_tokens, usage.status) == (0, "completed")

    def _upload(self, model, store, keep_file):
        return asyncio.run(
            read_image(
                b"the uploaded bytes",
                reading_id=new_reading_id(),
                owner_id="owner-1",
                owner_file_id=None,
                name=None,
                reader=ImageModel(model=model, selection=SELECTION, sampling=SAMPLING),
                store=store,
                budget=BUDGET,
                keep_file=keep_file,
                source_size=None,
            )
        )

    def test_a_files_upload_keeps_the_png_before_the_call(self, decode, store):
        model = scripted()
        kept: list[DecodedImage] = []

        async def keep(image: DecodedImage) -> str:
            assert model.requests == []
            kept.append(image)
            return "file-" + "a" * 32

        row = self._upload(model, store, keep)

        assert isinstance(row, ReadingRow)
        assert (kept, row.owner_file_id, row.name) == (
            [DECODED],
            "file-" + "a" * 32,
            None,
        )

    def test_a_files_upload_names_its_file_through_keep_file_alone(self, decode, store):
        async def keep(_: DecodedImage) -> str:
            return "file-" + "a" * 32

        with pytest.raises(ValueError, match="keep_file alone"):
            asyncio.run(
                read_image(
                    b"the uploaded bytes",
                    reading_id=new_reading_id(),
                    owner_id="owner-1",
                    owner_file_id=None,
                    name="diagram.png",
                    reader=ImageModel(
                        model=scripted(), selection=SELECTION, sampling=SAMPLING
                    ),
                    store=store,
                    budget=BUDGET,
                    keep_file=keep,
                    source_size=None,
                )
            )
        assert usage_of(store) == []

    def test_a_refused_file_makes_no_call_and_spends_nothing(self, decode, store):
        model = scripted()
        refusal = ReadingRefusal("You already have a file named “A”.", "file")

        async def refuse(_: DecodedImage) -> ReadingRefusal:
            return refusal

        assert self._upload(model, store, refuse) == refusal
        (usage,) = usage_of(store)
        assert model.requests == []
        assert (usage.measured_tokens, usage.status) == (0, "completed")

    def test_an_owner_decodes_one_image_at_a_time(self, decode, store, monkeypatch):
        monkeypatch.setattr(image_reading, "_decoding", {"owner-1"})
        model = scripted()

        refusal = run(model, store)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "busy"
        assert (model.requests, decode, usage_of(store)) == ([], [], [])

    def test_two_requests_of_one_owner_at_once_decode_one_image(
        self, monkeypatch, store
    ):
        started, release = threading.Event(), threading.Event()

        def slow(_: bytes):
            started.set()
            release.wait(5)
            return DECODED

        monkeypatch.setattr(image_reading, "decode_image", slow)

        async def both():
            reads = [asyncio.ensure_future(_read(scripted(), store)) for _ in "ab"]
            await asyncio.to_thread(started.wait, 5)
            release.set()
            return await asyncio.gather(*reads)

        outcomes = asyncio.run(both())

        rows = [each for each in outcomes if isinstance(each, ReadingRow)]
        busy = [each.cause for each in outcomes if isinstance(each, ReadingRefusal)]
        assert (len(rows), busy) == (1, ["busy"])

    def test_a_cancelled_request_holds_its_owner_until_the_decode_ends(
        self, monkeypatch, store
    ):
        started, release = threading.Event(), threading.Event()

        def slow(_: bytes):
            started.set()
            release.wait(5)
            return DECODED

        monkeypatch.setattr(image_reading, "decode_image", slow)

        async def cancel_then_send():
            first = asyncio.ensure_future(_read(scripted(), store))
            await asyncio.to_thread(started.wait, 5)
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            during = await _read(scripted(), store)
            release.set()
            for _ in range(500):
                if "owner-1" not in image_reading._decoding:
                    break
                await asyncio.sleep(0.01)
            after = await _read(scripted(), store)
            return during, after

        during, after = asyncio.run(cancel_then_send())

        assert isinstance(during, ReadingRefusal)
        assert during.cause == "busy"
        assert isinstance(after, ReadingRow)

    def test_a_decode_that_fails_another_way_is_logged_by_its_type(
        self, monkeypatch, store, caplog
    ):
        def broken(_: bytes):
            raise OSError("decoder words")

        monkeypatch.setattr(image_reading, "decode_image", broken)

        with pytest.raises(OSError):
            run(scripted(), store)
        assert "an image decode failed (OSError)" in caplog.text
        assert "decoder words" not in caplog.text

    def test_the_decodes_run_on_a_pool_of_max_decodes_threads(self):
        """A cancelled request does not stop its decode thread, so the pool,
        not the request, holds each of the places."""
        assert image_reading._decoder_pool._max_workers == image_reading.MAX_DECODES

    def test_a_row_that_the_store_refuses_gives_a_fixed_reason(self, decode):
        class RefusingStore(ReadingStore):
            async def add_reading(self, row: ReadingRow) -> None:
                raise ValueError(
                    f"the reading {row.id} names no image Owner File of its owner"
                )

        store = RefusingStore()

        refusal = run(scripted(total_tokens=9_000), store)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "store"
        assert "Owner File" not in refusal.message
        assert usage_of(store)[0].measured_tokens == 9_000

    def test_a_missing_decoder_raises_with_no_word_of_the_decoder(
        self, monkeypatch, store, caplog
    ):
        def missing(_: bytes):
            raise ImageDecoderMissing("decoder says: secret-from-stderr\nforged line")

        monkeypatch.setattr(image_reading, "decode_image", missing)

        with pytest.raises(image_reading.ImageReaderMissing) as raised:
            run(scripted(), store)
        assert "secret-from-stderr" not in str(raised.value)
        assert raised.value.__cause__ is None
        assert "secret-from-stderr" in caplog.text
        assert "\nforged line" not in caplog.text


class TestARefusalFailsTheReading:
    @pytest.mark.parametrize(
        ("error", "words"),
        [
            (
                RefusedCompletionError("stopped", "", "cyber"),
                "refused to read the image (refusal category: cyber)",
            ),
            (TruncatedCompletionError("cut", "{"), "output limit"),
            (ValueError("the vendor said: no images"), "did not read the image"),
        ],
    )
    def test_a_vendor_refusal_gives_a_reason_and_keeps_the_reservation(
        self, decode, store, error, words
    ):
        refusal = run(scripted(error=error), store)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "vendor"
        assert words in refusal.message
        assert "no images" not in refusal.message
        (usage,) = usage_of(store)
        assert (usage.measured_tokens, usage.status) == (None, "failed")

    def test_the_window_refuses_a_reading_over_the_owner_s_tokens(self, decode, store):
        small = BUDGET.model_copy(update={"max_tokens_per_window": 1_000})
        model = scripted()

        refusal = run(model, store, budget=small)

        assert refusal == ReadingRefusal(
            "Your account has used its tokens for this window. Read the image"
            " again later.",
            "window",
        )
        assert (model.requests, decode, usage_of(store)) == ([], [], [])

    def test_a_failed_reading_keeps_its_tokens_in_the_window(self, decode, store):
        """The tokens of a failed reading leave less for the next one."""
        tight = BUDGET.model_copy(
            update={
                "max_tokens_per_window": 2 * reserved_tokens("anthropic", 16_384) - 1
            }
        )
        failing = scripted(error=ValueError("down"))

        run(failing, store, budget=tight)
        refusal = run(scripted(), store, budget=tight)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "window"


class TestTheRateLimitCountsNoReading:
    def test_a_reading_usage_row_starts_no_job(self, job_record):
        reading = UsageRow(
            job_id="reading-" + "a" * 32,
            owner_id=job_record.owner_id,
            created_at=datetime.now(UTC) - timedelta(seconds=5),
            reserved_tokens=10,
            measured_tokens=10,
            status="completed",
            parent_id=None,
        )
        common = {
            "other_tokens": 0,
            "ceiling": 5,
            "budget": BUDGET,
            "places": 5,
            "running": 0,
            "waiting": 0,
        }

        admitted = check_bounds(job_record, [reading], **common)
        a_job = check_bounds(
            job_record,
            [dataclasses.replace(reading, job_id="j")],
            **common,
        )

        assert admitted.outcome == "admitted"
        assert admitted.owner_tokens == 10
        assert a_job.outcome == "over_rate"


@pytest.fixture
def job_record():
    return JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="owner-1",
        sources=[Source.description("a web app storing orders")],
        frameworks=sample_selection(),
    )


class TestTheModelRow:
    def test_only_read_image_or_a_tier_row_states_reads_images(self):
        raw = {
            "version": SUPPORTED_VERSION,
            "review_independence": "shared",
            "tiers": {
                tier: {"vendor": "openai", "model": "gpt-4o"}
                for tier in ("base", "strong")
            },
            "nodes": {
                "extract": {"vendor": "openai", "model": "gpt-4o", "reads_images": True}
            },
        }

        with pytest.raises(ValueError, match='nodes."extract": reads_images'):
            ModelTierConfig.model_validate(raw)
        raw["nodes"] = {"read_image": raw["nodes"]["extract"]}
        assert (
            ModelTierConfig.model_validate(raw).resolve_model("read_image").reads_images
        )

    @pytest.mark.parametrize(
        ("tiers", "nodes"),
        [
            ({"strong": True}, {}),
            ({"base": True}, {"read_image": True}),
        ],
    )
    def test_a_row_that_read_image_does_not_run_on_cannot_state_it(self, tiers, nodes):
        raw = {
            "version": SUPPORTED_VERSION,
            "review_independence": "shared",
            "tiers": {
                tier: {
                    "vendor": "openai",
                    "model": "gpt-4o",
                    "reads_images": tiers.get(tier, False),
                }
                for tier in ("base", "strong")
            },
            "nodes": {
                node: {"vendor": "openai", "model": "gpt-4o", "reads_images": flag}
                for node, flag in nodes.items()
            },
        }

        with pytest.raises(ValueError, match="read_image runs on"):
            ModelTierConfig.model_validate(raw)

    def test_an_environment_model_of_another_row_is_accepted(self, tmp_path):
        path = tmp_path / "model_tiers.toml"
        path.write_text(
            f'version = {SUPPORTED_VERSION}\nreview_independence = "shared"\n'
            '[tiers.base]\nvendor = "openai"\nmodel = "gpt-4o"\nreads_images = true\n'
            '[tiers.strong]\nvendor = "openai"\nmodel = "gpt-4o"\n'
        )

        tiers = load_model_tiers(path, env={"KATRA_MODEL_STRONG_MODEL": "gpt-4.1"})

        assert tiers.resolve_model("read_image").reads_images

    def test_a_tier_with_no_pair_names_the_nodes_that_need_it(self):
        raw = {
            "version": SUPPORTED_VERSION,
            "review_independence": "shared",
            "tiers": {"strong": {"vendor": "openai", "model": "gpt-4o"}},
            "nodes": {
                node: {"vendor": "openai", "model": "gpt-4o"}
                for node in ("extract", "repair", "assert", "capabilities")
            },
        }

        with pytest.raises(ValueError, match=r"base \(run by read_image\)"):
            ModelTierConfig.model_validate(raw)

    def test_an_environment_model_cannot_take_the_file_s_reads_images(self, tmp_path):
        """reads_images states a fact of the model in the file, so a variable
        that replaces that model is refused."""
        path = tmp_path / "model_tiers.toml"
        path.write_text(
            f'version = {SUPPORTED_VERSION}\nreview_independence = "shared"\n'
            '[tiers.base]\nvendor = "openai"\nmodel = "gpt-4o"\nreads_images = true\n'
            '[tiers.strong]\nvendor = "openai"\nmodel = "gpt-4o"\n'
        )

        with pytest.raises(ModelConfigError, match="reads_images"):
            load_model_tiers(path, env={"KATRA_MODEL_BASE_MODEL": "gpt-4.1"})
