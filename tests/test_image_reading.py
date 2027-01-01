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
import struct
import threading
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from evals.harness.paths import REPO_ROOT
from katra import image_reading, image_requests
from katra.binding import build_tier_adapters
from katra.budgets import BYTES_PER_TOKEN, BudgetPolicy, tokens_of
from katra.conformance import REFERENCE_MODELS
from katra.image_reading import (
    ImageModel,
    ImageReaderMissing,
    decode_upload,
    read_image,
    reading_refusal,
)
from katra.image_requests import (
    IMAGE_TOKENS,
    call_tokens,
    image_request,
    reserved_tokens,
)
from katra.images import (
    LARGEST_SENT,
    PNG_SIGNATURE,
    DecodedImage,
    ImageDecoderMissing,
    ImageRefusal,
    Size,
    sent_bound,
)
from katra.jobs import JobRecord, UsageRow, check_bounds
from katra.ladder import MAX_REASKS
from katra.model_gate import SamplingRefused
from katra.model_tiers import (
    SUPPORTED_VERSION,
    ModelTierConfig,
    TierSelection,
    load_model_tiers,
)
from katra.provider import (
    REASK_ERRORS_MAX_BYTES,
    GenerationRequest,
    reask_text,
    sent_schema,
)
from katra.reading_lifecycle import DecodeTurns
from katra.readings import (
    RETRY_CAN_SUCCEED,
    ImageRead,
    ReadingRefusal,
    ReadingRefusalCause,
    ReadingRow,
    is_reading_id,
    new_reading_id,
)
from katra.resilience import load_resilience
from katra.retry import RefusedCompletionError, TruncatedCompletionError
from katra.sampling import TierSampling, load_sampling
from katra.sources import Source
from katra.vendors import VENDOR_NAMES, vendor_for
from tests.factories import HANG_SECONDS, declared_env, sample_selection
from tests.image_checks import png_chunk
from tests.memory_job_store import InMemoryJobStore

SAMPLING = TierSampling(max_output_tokens=16_384)
SELECTION = TierSelection(vendor="anthropic", model="claude-sonnet-5")
PNG = b"\x89PNG\r\n\x1a\nnot-decoded-here"
DECODED = DecodedImage(
    png=PNG,
    source_size=Size(width=3000, height=1500),
    sent_size=Size(width=2576, height=1288),
)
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


class SilentModel(ScriptedModel):
    """A model that gives no answer."""

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(llm_request)
        return
        yield


#: A model that fails each reading with the cause of its key: the causes
#: that a model call gives.
FAILING_MODELS: dict[ReadingRefusalCause, Callable[[], ScriptedModel]] = {
    "no_dfd": lambda: scripted({"outcome": "no_dfd", "reason": "unreadable"}),
    "refused": lambda: scripted(error=RefusedCompletionError("stopped", "", "cyber")),
    "truncated": lambda: scripted(error=TruncatedCompletionError("cut", "{")),
    "vendor": lambda: scripted(error=ValueError("the service is busy")),
    "schema": lambda: scripted({"outcome": "maybe"}),
}

#: The causes after which a second reading gives the same outcome and costs
#: a second model call, so "Read again" may not run.
NO_RETRY = frozenset({"image", "file", "refused", "truncated", "no_dfd"})


class Decodes(list[bytes]):
    """A decoder in the place of the sandbox: it keeps each image that it
    decodes, in order, and gives ``outcome``, or raises ``fault``. It holds
    each decode of the bytes ``held`` until the test sets ``release``."""

    def __init__(
        self,
        outcome: DecodedImage | ImageRefusal = DECODED,
        *,
        held: bytes | None = None,
    ) -> None:
        super().__init__()
        self.outcome = outcome
        self.fault: Exception | None = None
        self.held = held
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, data: bytes) -> DecodedImage | ImageRefusal:
        if data == self.held:
            self.started.set()
            assert self.release.wait(HANG_SECONDS), (
                "the test did not release the decode"
            )
        if self.fault is not None:
            raise self.fault
        self.append(data)
        return self.outcome


@pytest.fixture
def decode():
    """A decoder that gives ``DECODED``, and keeps each image."""
    return Decodes()


@pytest.fixture
def store():
    return ReadingStore()


class HeldModel(ScriptedModel):
    """The scripted model, which answers only after the test releases it."""

    started: threading.Event = Field(default_factory=threading.Event)
    release: threading.Event = Field(default_factory=threading.Event)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        async for response in super().generate_content_async(llm_request, stream):
            yield response


class ReadingStore(InMemoryJobStore):
    """The in-memory store, with the reading rows that the ``sql`` store
    keeps."""

    def __init__(self) -> None:
        super().__init__()
        self.readings: list[ReadingRow] = []

    async def add_reading(self, row: ReadingRow) -> None:
        self.readings.append(row)


async def _read(
    model: BaseLlm,
    store,
    *,
    decode,
    selection=SELECTION,
    budget=BUDGET,
    data=b"the uploaded bytes",
):
    turn = await DecodeTurns().take("owner-1")
    assert turn is not None
    return await read_image(
        data,
        reading_id=new_reading_id(),
        owner_id="owner-1",
        owner_file_id=None,
        name="diagram.png",
        reader=ImageModel(model=model, selection=selection, sampling=SAMPLING),
        store=store,
        budget=budget,
        source_size=DECODED.source_size,
        turn=turn,
        decode=decode,
        now=lambda: datetime.now(UTC),
    )


def run(
    model: BaseLlm,
    store,
    *,
    decode,
    selection: TierSelection = SELECTION,
    budget=BUDGET,
    data=b"the uploaded bytes",
):
    return asyncio.run(
        _read(
            model,
            store,
            decode=decode,
            selection=selection,
            budget=budget,
            data=data,
        )
    )


def png_header(width: int, height: int) -> bytes:
    """The first bytes of a PNG whose ``IHDR`` chunk states ``width`` and
    ``height``."""
    return PNG_SIGNATURE + png_chunk(b"IHDR", struct.pack(">II", width, height))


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

    def test_rule_1_leaves_a_network_cloud_to_rule_3(self):
        instruction = image_request(PNG, SAMPLING).config.system_instruction
        assert isinstance(instruction, str)

        rule_1 = instruction.split("\n1. ")[1].split("\n2. ")[0]
        assert "cloud shape that stands for a network is not a node" in " ".join(
            rule_1.split()
        )

    def test_the_instruction_states_the_dfd_values_of_reason_and_note(self):
        """The sent schema requires both keys, and a DFD with a reason fails."""
        instruction = image_request(PNG, SAMPLING).config.system_instruction
        assert isinstance(instruction, str)

        assert (
            "set `outcome` to `dfd`, `reason` to null and `note` to an empty string"
            in " ".join(instruction.split())
        )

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
            "base": {"vendor": vendor, "model": base},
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
    sampling = REPO_ROOT / "config" / "sampling.toml"
    if sampling_toml is not None:
        sampling = tmp_path / "sampling.toml"
        sampling.write_text(sampling_toml)
    vendor = tiers.tiers["base"].vendor
    return build_tier_adapters(
        tiers,
        load_sampling(sampling, env={}),
        load_resilience(REPO_ROOT / "config" / "resilience.toml"),
        env=declared_env(vendor, tiers.credential_mode(vendor)),
    )


class TestTheBuildCheck:
    """At the build, offline, the request that LiteLLM gets for each Vendor
    holds one ``image_url`` part in a user message, where the model of
    ``read_image`` reads images."""

    @pytest.fixture(autouse=True)
    def every_model_reads_images(self, monkeypatch):
        monkeypatch.setattr("katra.binding.reads_images", lambda *_: True)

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

        with pytest.raises(SamplingRefused, match="holds 0 image_url part") as refused:
            _build(_tiers("anthropic"))
        assert (refused.value.binding, refused.value.param) == ("base", None)

    def test_a_model_that_reads_no_image_skips_the_check(self, monkeypatch, tmp_path):
        monkeypatch.setattr("katra.binding.reads_images", lambda *_: False)
        bare = "version = 6\n[tiers.base]\n[tiers.strong]\n"

        assert _build(_tiers("openai"), bare, tmp_path)


class TestTheTokenTable:
    def test_each_vendor_counts_the_largest_image_the_decoder_sends(self):
        for vendor in VENDOR_NAMES:
            assert IMAGE_TOKENS[vendor](2576, 2576) > 0

    @pytest.mark.parametrize(
        ("vendor", "size", "tokens"),
        [
            # 92 x 92 squares of 28 px, held at the 4,784-token shrink.
            ("anthropic", (2576, 2576), 4_784),
            # 1920 x 1080: the 28 px rule gives 69 x 39 squares, 2,691; the
            # width x height / 750 rule gives 2,765. The larger rule counts.
            ("anthropic", (1920, 1080), 2_765),
            # 36 x 36 squares are 1,296; the width x height / 750 rule
            # gives 1,334.
            ("anthropic", (1000, 1000), 1_334),
            # 81 x 81 patches of 32 px, times 1.2.
            ("openai", (2576, 2576), 7_874),
            # The tile rule is the larger one for a small image: one tile.
            ("openai", (100, 100), 255),
            # The Gemini 3 default of 1,120 is larger than 4 tiles of 258.
            ("gemini", (1536, 800), 1_120),
            # 4 x 4 tiles of 768 px are larger than the Gemini 3 default.
            ("gemini", (2576, 2576), 16 * 258),
            ("vertex", (2576, 2576), 7_874),
        ],
    )
    def test_the_rule_of_each_vendor_page(self, vendor, size, tokens):
        assert IMAGE_TOKENS[vendor](*size) == tokens

    @pytest.mark.parametrize(
        "size",
        [
            (28, 28),
            (400, 300),
            (1000, 1000),
            (1092, 1092),
            (1568, 1568),
            (1920, 1080),
            (2000, 2000),
            (2576, 300),
            (2576, 2576),
        ],
    )
    def test_claude_counts_no_fewer_tokens_than_either_claude_rule(self, size):
        """The Claude rule is never below the 28 px rule of Claude 4.7 and
        later, up to the 4,784 tokens at which those models shrink an image.
        It is never below the width x height / 750 rule of an earlier
        Claude, up to the 1,568 tokens at which that model shrinks it."""
        width, height = size
        tokens = IMAGE_TOKENS["anthropic"](width, height)
        assert tokens >= min(math.ceil(width / 28) * math.ceil(height / 28), 4_784)
        assert tokens >= min(math.ceil(width * height / 750), 1_568)

    @pytest.mark.timeout(HANG_SECONDS)
    @pytest.mark.parametrize("size", [(28, 28), (384, 384), (1536, 800), (2576, 2576)])
    def test_gemini_counts_no_fewer_tokens_than_either_gemini_rule(self, size):
        """The Gemini rule is never below the 1,120 tokens that Gemini 3 and
        later count for one image at the default media resolution. It is
        never below the 768 px tile rule of Gemini 2.5."""
        width, height = size
        tokens = IMAGE_TOKENS["gemini"](width, height)
        assert tokens >= 1_120
        assert tokens >= math.ceil(width / 768) * math.ceil(height / 768) * 258

    def test_the_reservation_holds_the_image_the_text_and_the_output_bound(self):
        tokens = reserved_tokens("anthropic", 16_384, LARGEST_SENT)

        assert tokens > IMAGE_TOKENS["anthropic"](2576, 2576) + 16_384

    def test_a_reservation_builds_no_schema(self, monkeypatch):
        """The text of the first request is fixed, so a reservation reads its
        size from one build and builds no schema of its own."""
        reserved_tokens("anthropic", 16_384, LARGEST_SENT)
        built: list[object] = []
        monkeypatch.setattr(image_requests, "sent_schema", built.append)

        reserved_tokens("anthropic", 16_384, LARGEST_SENT)

        assert built == []

    def test_a_call_counts_the_request_text_of_a_fresh_build(self):
        """The tokens of a call hold the size of the first request text, built
        again from the instruction, the user text and the schema."""
        text = (
            image_requests._INSTRUCTION
            + image_requests._USER_TEXT
            + json.dumps(sent_schema(ImageRead))
        )
        turn = tokens_of(len(reask_text("x" * REASK_ERRORS_MAX_BYTES).encode()))

        assert call_tokens("anthropic", 16_384, 1, LARGEST_SENT) == (
            IMAGE_TOKENS["anthropic"](LARGEST_SENT.width, LARGEST_SENT.height)
            + tokens_of(len(text.encode()))
            + (16_384 + turn)
            + 16_384
        )

    def test_the_reservation_covers_the_call_and_each_re_ask(self):
        """A re-ask sends the image and the first answer again, so the
        reservation is the first call and each re-ask that the adapter can
        make."""
        first = call_tokens("anthropic", 16_384, 0, LARGEST_SENT)
        again = call_tokens("anthropic", 16_384, 1, LARGEST_SENT)

        assert MAX_REASKS == 1
        assert reserved_tokens("anthropic", 16_384, LARGEST_SENT) == first + again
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

        assert sent <= call_tokens("anthropic", bound, 1, LARGEST_SENT)

    def test_a_row_that_serves_several_families_takes_the_largest_rule(self):
        for vendor in ("bedrock", "openrouter", "vertex"):
            for size in ((2576, 2576), (100, 100), (384, 384)):
                assert IMAGE_TOKENS[vendor](*size) == max(
                    IMAGE_TOKENS[family](*size)
                    for family in ("anthropic", "openai", "gemini")
                )


class TestTheReading:
    def test_the_call_writes_a_draft_row_after_the_flatten(self, decode, store):
        row = run(scripted(), store, decode=decode)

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
        row = run(scripted(total_tokens=9_000), store, decode=decode)

        (usage,) = usage_of(store)
        assert is_reading_id(usage.job_id)
        assert usage.reserved_tokens == row.reserved_tokens
        assert row.reserved_tokens == reserved_tokens("anthropic", 16_384, LARGEST_SENT)
        assert (usage.measured_tokens, usage.status) == (9_000, "completed")

    def test_a_reading_reserves_for_the_size_of_its_stored_png(self, decode, store):
        """The stored PNG is the decoder's output, so its header states the
        size that each call sends, the first one and each re-ask."""
        run(scripted(), store, decode=decode, data=png_header(2576, 2576))
        run(scripted(), store, decode=decode, data=png_header(400, 300))

        large, small = usage_of(store)
        image = IMAGE_TOKENS["anthropic"]
        assert large.reserved_tokens - small.reserved_tokens == (MAX_REASKS + 1) * (
            image(2576, 2576) - image(400, 300)
        )

    @pytest.mark.parametrize(
        ("png", "bound"),
        [
            (png_header(400, 300), Size(width=400, height=300)),
            (png_header(9_000, 300), Size(width=2_576, height=300)),
            (b"not a PNG", LARGEST_SENT),
            (png_header(400, 300)[:20], LARGEST_SENT),
        ],
        ids=["stated", "an edge past the bound", "no PNG", "a cut header"],
    )
    def test_the_sent_bound_of_each_shape_of_a_stored_png(self, png, bound):
        assert sent_bound(png) == bound

    def test_an_image_with_no_dfd_gives_its_reason_and_writes_no_row(
        self, decode, store
    ):
        answer = {"outcome": "no_dfd", "reason": "other_diagram", "note": "a chart"}

        refusal = run(scripted(answer), store, decode=decode)

        assert refusal == ReadingRefusal(
            "The model found no data flow diagram (other_diagram). a chart", "no_dfd"
        )
        assert store.readings == []
        assert usage_of(store)[0].status == "completed"

    def test_an_answer_outside_the_schema_writes_no_row(self, decode, store):
        refusal = run(scripted({"outcome": "maybe"}), store, decode=decode)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "schema"
        assert store.readings == []

    def test_a_model_that_reads_no_image_makes_no_call(
        self, decode, store, monkeypatch
    ):
        monkeypatch.setattr("katra.image_reading.reads_images", lambda *_: False)
        model = scripted()

        refusal = run(model, store, decode=decode)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "model"
        assert (model.requests, decode, usage_of(store)) == ([], [], [])

    def test_an_image_the_decoder_refuses_makes_no_call_and_spends_nothing(self, store):
        """The stored PNG decoded once at upload, so a decode that fails at
        read time is a timeout, a crash or the memory limit: a cause that
        may read again, at no model cost."""
        refused = ImageRefusal("The image took longer than 20 s to decode.", "timeout")
        decode = Decodes(refused)
        model = scripted()

        refusal = run(model, store, decode=decode)

        assert refusal == ReadingRefusal(refused.message, "decode")
        assert refusal.retry
        (usage,) = usage_of(store)
        assert model.requests == []
        assert (usage.measured_tokens, usage.status) == (0, "completed")

    def _decode(self, store, decode, budget=BUDGET):
        """The outcome of an upload: its check, then its decode in the
        decode turn of its owner. Gives the outcome and the turns."""
        reader = ImageModel(model=scripted(), selection=SELECTION, sampling=SAMPLING)
        turns = DecodeTurns()

        async def upload():
            refusal = await reading_refusal(
                "owner-1", reader=reader, store=store, budget=budget
            )
            if refusal is not None:
                return refusal
            turn = await turns.take("owner-1")
            assert turn is not None
            return await decode_upload(b"the uploaded bytes", turn=turn, decode=decode)

        return asyncio.run(upload())

    def test_an_upload_decode_makes_no_call_and_reserves_nothing(self, decode, store):
        """The decode of an upload refuses a bad image at once. It reserves
        no tokens, so no model call can follow it."""
        assert self._decode(store, decode) == DECODED
        assert usage_of(store) == []

    def test_an_upload_decode_gives_the_refusal_of_a_bad_image(self, store):
        refused = ImageRefusal("HEIC images are not supported.", "heic")

        outcome = self._decode(store, Decodes(refused))

        assert outcome == ReadingRefusal(refused.message, "image")

    def test_a_spent_window_decodes_no_upload(self, decode, store):
        """An account whose token window does not take a reading decodes
        nothing, so it cannot hold a place of the decoder pool."""
        small = BUDGET.model_copy(update={"max_tokens_per_window": 1_000})

        outcome = self._decode(store, decode, small)

        assert isinstance(outcome, ReadingRefusal)
        assert outcome.cause == "window"
        assert (decode, usage_of(store)) == ([], [])

    def test_each_outcome_gives_the_decode_turn_back(self, decode, store):
        """A reading gives the turn of its owner back where no decode starts,
        and when its decode thread ends."""
        small = BUDGET.model_copy(update={"max_tokens_per_window": 1_000})
        turns = DecodeTurns(wait_seconds=0.05)

        async def read(budget):
            turn = await turns.take("owner-1")
            assert turn is not None
            await read_image(
                b"the uploaded bytes",
                reading_id=new_reading_id(),
                owner_id="owner-1",
                owner_file_id=None,
                name="diagram.png",
                reader=ImageModel(
                    model=scripted(), selection=SELECTION, sampling=SAMPLING
                ),
                store=store,
                budget=budget,
                source_size=DECODED.source_size,
                turn=turn,
                decode=decode,
                now=lambda: datetime.now(UTC),
            )
            # The thread gives the turn back on the loop after the decode.
            await asyncio.sleep(0.01)
            following = await turns.take("owner-1")
            assert following is not None and not following.waited
            following.release()

        asyncio.run(read(small))
        asyncio.run(read(BUDGET))
        assert decode == [b"the uploaded bytes"]

    def test_a_decode_that_fails_another_way_is_logged_by_its_type(
        self, decode, store, caplog
    ):
        decode.fault = OSError("decoder words")

        with pytest.raises(OSError):
            run(scripted(), store, decode=decode)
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

        refusal = run(scripted(total_tokens=9_000), store, decode=decode)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == "store"
        assert "Owner File" not in refusal.message
        assert usage_of(store)[0].measured_tokens == 9_000

    def test_a_missing_decoder_raises_with_no_word_of_the_decoder(
        self, decode, store, caplog
    ):
        decode.fault = ImageDecoderMissing(
            "decoder says: secret-from-stderr\nforged line"
        )

        with pytest.raises(ImageReaderMissing) as raised:
            run(scripted(), store, decode=decode)
        assert "secret-from-stderr" not in str(raised.value)
        assert raised.value.__cause__ is None
        assert "secret-from-stderr" in caplog.text
        assert "\nforged line" not in caplog.text


class TestARefusalFailsTheReading:
    @pytest.mark.parametrize(
        ("error", "cause", "words"),
        [
            (
                RefusedCompletionError("stopped", "", "cyber"),
                "refused",
                "refused to read the image (refusal category: cyber)",
            ),
            (TruncatedCompletionError("cut", "{"), "truncated", "output limit"),
            (
                ValueError("the vendor said: no images"),
                "vendor",
                "did not read the image",
            ),
        ],
    )
    def test_a_vendor_refusal_gives_a_reason_and_keeps_the_reservation(
        self, decode, store, error, cause, words
    ):
        """A refusal of the model, a reading past the output limit and any
        other failure of the call each have a cause of their own."""
        refusal = run(scripted(error=error), store, decode=decode)

        assert isinstance(refusal, ReadingRefusal)
        assert refusal.cause == cause
        assert words in refusal.message
        assert "no images" not in refusal.message
        (usage,) = usage_of(store)
        assert (usage.measured_tokens, usage.status) == (None, "failed")

    def test_the_window_refuses_a_reading_over_the_owner_s_tokens(self, decode, store):
        small = BUDGET.model_copy(update={"max_tokens_per_window": 1_000})
        model = scripted()

        refusal = run(model, store, decode=decode, budget=small)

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
                "max_tokens_per_window": 2
                * reserved_tokens("anthropic", 16_384, LARGEST_SENT)
                - 1
            }
        )
        failing = scripted(error=ValueError("down"))

        run(failing, store, decode=decode, budget=tight)
        refusal = run(scripted(), store, decode=decode, budget=tight)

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
            adds=None,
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
    def test_the_file_states_no_reads_images(self):
        """The code decides whether a model reads images (ADR 0166)."""
        raw = {
            "version": SUPPORTED_VERSION,
            "review_independence": "shared",
            "tiers": {
                "base": {"vendor": "openai", "model": "gpt-4o", "reads_images": True},
                "strong": {"vendor": "openai", "model": "gpt-4o"},
            },
        }

        with pytest.raises(ValueError, match="reads_images"):
            ModelTierConfig.model_validate(raw)

    def test_an_environment_model_replaces_the_model_of_read_image(self, tmp_path):
        path = tmp_path / "model_tiers.toml"
        path.write_text(
            f'version = {SUPPORTED_VERSION}\nreview_independence = "shared"\n'
            '[tiers.base]\nvendor = "openai"\nmodel = "gpt-4o"\n'
            '[tiers.strong]\nvendor = "openai"\nmodel = "gpt-4o"\n'
        )

        tiers = load_model_tiers(path, env={"KATRA_MODEL_BASE_MODEL": "gpt-4.1"})

        assert tiers.resolve_model("read_image").model == "gpt-4.1"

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


class TestTheRetryRule:
    def test_each_cause_has_one_retry_answer(self):
        """The retry table answers for each cause of the closed set."""
        assert set(RETRY_CAN_SUCCEED) == set(get_args(ReadingRefusalCause))

    def test_a_retry_runs_only_where_it_can_give_another_outcome(self):
        """A second reading may run after a busy decoder, a failed call or an
        empty answer of the model service, an answer outside the schema, a
        store fault or a spent window. It may not run after the model's own
        answer about the image, its refusal, a reading past the output limit,
        or a bad or missing image."""
        refused = {cause for cause, retry in RETRY_CAN_SUCCEED.items() if not retry}
        assert refused == NO_RETRY

    @pytest.mark.parametrize("cause", sorted(FAILING_MODELS))
    def test_each_failing_model_fails_with_its_cause(self, decode, store, cause):
        refusal = run(FAILING_MODELS[cause](), store, decode=decode)

        assert isinstance(refusal, ReadingRefusal)
        assert (refusal.cause, refusal.retry) == (cause, cause not in NO_RETRY)

    def test_an_empty_answer_may_read_again(self, decode, store):
        refusal = run(SilentModel(model="silent"), store, decode=decode)

        assert refusal == ReadingRefusal("The model gave no answer.", "vendor")
        assert refusal.retry
