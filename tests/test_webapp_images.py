"""Diagram images in the Files section and the review of their readings,
through the HTTP surface of the web app (ADR 0164).

Each test runs offline on the ``sql`` store over SQLite. The model is the
scripted model of ``tests/test_image_reading.py``, and a test that needs a
PNG gives the app a fake decode (``Decodes``). The HEIC and size refusals run
the real ``decode_image``, which refuses them before it looks for the decoder
binary. Only the TIFF refusal runs the binary.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import time
from collections.abc import Callable
from typing import Any, Self, get_args

import httpx
import pytest
from fastapi.testclient import TestClient

from katra import api
from katra.image_reading import ImageModel
from katra.images import (
    IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    DecodedImage,
    DecodeOutcome,
    ImageDecoderMissing,
    ImageRefusal,
    Size,
    decode_image,
)
from katra.job_answers import OWNER_FILE_GONE
from katra.json_shape import MAX_JSON_PARTS, TOO_MANY_PARTS
from katra.owner_files import IMAGE_FORMAT
from katra.reading_lifecycle import UPLOAD_BUSY
from katra.readings import DfdEnd, ReadingRefusalCause
from tests import test_webapp
from tests.factories import (
    HANG_SECONDS,
    WEB_OWNER,
    dfd_element,
    dfd_flow,
    in_thread,
    memory_store,
    seed_account,
    seed_login,
)
from tests.test_image_reading import (
    DECODED,
    FAILING_MODELS,
    NO_RETRY,
    SAMPLING,
    SELECTION,
    Decodes,
    HeldModel,
    scripted,
)
from tests.test_webapp import (
    CARRIED,
    LOOPBACK,
    MODEL_OFF,
    SAME_ORIGIN,
    posted,
    stub_settings,
    uploaded,
)
from webapp import page
from webapp.cell import Startup
from webapp.image_files import IMAGE_BODY_LIMIT, READING_REFUSAL_STATUS
from webapp.login import NOT_FOUND, SESSION_COOKIE
from webapp.main import create_app
from webapp.workspace import Workspace

tiers = test_webapp.tiers

#: The bytes that a person uploads. The fixed decode never reads them.
UPLOAD = b"\xff\xd8\xff\xe0 a JPEG of a test"
#: The bytes of a HEIC file, by its first bytes.
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"
MISSING_FILE = NOT_FOUND["file"]
MISSING_READING = (
    "This reading is no longer on the file. Reload the page to see its readings."
)


def image_body(name: str = "Network diagram", data: bytes = UPLOAD) -> dict:
    """The body that the Files page sends for an image upload."""
    return {"name": name, "data": base64.b64encode(data).decode()}


class OpenClient:
    """A test app whose client opens as a context, so a reading runs on the
    loop of the app between two requests. The app decodes with
    ``decoder``: the sandbox decode, or the ``Decodes`` of the ``decode``
    fixture."""

    client: TestClient
    store: Any
    startup: Startup
    decoder: Callable[[bytes], DecodeOutcome] = staticmethod(decode_image)

    def app(self):
        """A new app over the store of the test."""
        return create_app(
            self.startup,
            workspace=Workspace(store=self.store),
            image_decoder=self.decoder,
        )

    def restart(self) -> None:
        """Start a new app over the same store, as a new process does: each
        reading that runs ends with the app that ran it."""
        self.client.__exit__(None, None, None)
        self.client = TestClient(self.app(), base_url=LOOPBACK)
        self.client.__enter__()

    def __enter__(self) -> Self:
        self.client.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        self.client.__exit__(*exc)


class Images(OpenClient):
    """The web app over a store and the scripted model of ``read_image``."""

    def __init__(self, tiers, model=None, reads_images: bool = True) -> None:
        self.store = memory_store()
        asyncio.run(seed_account(self.store, WEB_OWNER))
        self.model = scripted() if model is None else model
        reader = ImageModel(model=self.model, selection=SELECTION, sampling=SAMPLING)
        self.startup = Startup(
            settings=stub_settings(images=reader if reads_images else MODEL_OFF),
            carried_frameworks=CARRIED,
            loaded=tiers,
            error=None,
        )
        self.client = TestClient(self.app(), base_url=LOOPBACK)

    def upload(self, **body) -> dict:
        added = self.client.post(
            "/workspace/files/images", json=image_body(**body), headers=SAME_ORIGIN
        )
        assert added.status_code == 201, added.text
        return added.json()

    def view(self, file_id: str) -> dict:
        """The state of the file's reading and its rows."""
        listed = self.client.get(f"/workspace/files/{file_id}/readings")
        assert listed.status_code == 200, listed.text
        return listed.json()

    def readings(self, file_id: str) -> list[dict]:
        return self.view(file_id)["readings"]

    def settled(self, file_id: str) -> dict:
        """The view of the file once its reading ends."""
        deadline = time.monotonic() + HANG_SECONDS
        while (view := self.view(file_id))["state"] == "reading":
            assert time.monotonic() < deadline, "the reading did not end"
            time.sleep(0.02)
        return view

    def start(self, file_id: str):
        """The answer of the start of the file's first reading."""
        return self.client.post(f"/workspace/files/{file_id}/read", headers=SAME_ORIGIN)

    def read_upload(self, **body) -> dict:
        """Upload an image, read it, and give the file with its draft."""
        added = self.upload(**body)
        assert self.start(added["id"]).status_code == 202
        [draft] = self.settled(added["id"])["readings"]
        return added | {"reading": draft}

    def reading_url(self, file_id: str, reading_id: str) -> str:
        return f"/workspace/files/{file_id}/readings/{reading_id}"

    def confirm(self, file_id: str, reading: dict, dfd: dict | None = None):
        return self.client.post(
            self.reading_url(file_id, reading["id"]) + "/confirm",
            json={"dfd": reading["dfd"] if dfd is None else dfd},
            headers=SAME_ORIGIN,
        )

    def read_again(self, file_id: str) -> dict:
        """Read the image again, and give the new draft."""
        again = self.client.post(
            f"/workspace/files/{file_id}/readings", headers=SAME_ORIGIN
        )
        assert again.status_code == 202, again.text
        view = self.settled(file_id)
        assert view["state"] == "read", view
        [draft] = [row for row in view["readings"] if row["state"] == "draft"]
        return draft

    def analyze(self, reading_id: str):
        body = posted("A web app.") | {"readings": [reading_id]}
        return self.client.post("/analyze", json=body, headers=SAME_ORIGIN)


@pytest.fixture
def decode(monkeypatch):
    """Give each test app a ``Decodes`` in the place of the sandbox
    decode."""
    decoder = Decodes()
    monkeypatch.setattr(OpenClient, "decoder", decoder)
    return decoder


@pytest.fixture
def images(tiers, decode):
    with Images(tiers) as app:
        yield app


def test_each_refusal_of_a_reading_has_a_status():
    assert set(READING_REFUSAL_STATUS) == set(get_args(ReadingRefusalCause))


class TestTheUpload:
    def test_the_page_offers_images_only_where_the_row_reads_them(self, tiers):
        """The Files page and the analysis form each offer the image item,
        with each image extension as its ``accept`` list, only where the
        service reads images."""
        for reads in (True, False):
            client = Images(tiers, reads_images=reads).client
            page = client.get("/files")
            assert page.status_code == 200
            for listed in (page.text, client.get("/").text):
                accepts = test_webapp.upload_items(listed)
                assert accepts.get(IMAGE_FORMAT) == (
                    ",".join(IMAGE_EXTENSIONS) if reads else None
                )
            assert f'"reads_images": {str(reads).lower()}' in page.text
            assert (MODEL_OFF.reason in page.text) is not reads

    def test_an_upload_is_refused_where_the_row_does_not_read_images(self, tiers):
        app = Images(tiers, reads_images=False)
        refused = app.client.post(
            "/workspace/files/images", json=image_body(), headers=SAME_ORIGIN
        )
        assert (refused.status_code, refused.json()["message"]) == (
            409,
            MODEL_OFF.reason,
        )
        assert app.client.get("/workspace/files").json() == []

    def test_an_upload_of_many_small_values_is_not_parsed(self, images):
        body = b"[" + b",".join([b"{}"] * MAX_JSON_PARTS) + b"]"
        assert len(body) < IMAGE_BODY_LIMIT
        refused = images.client.post(
            "/workspace/files/images",
            content=body,
            headers=SAME_ORIGIN | {"Content-Type": "application/json"},
        )
        assert (refused.status_code, refused.json()["message"]) == (
            413,
            f"This request holds {TOO_MANY_PARTS}.",
        )

    def test_an_upload_keeps_the_decoded_png_and_makes_no_model_call(self, images):
        """The upload decodes the image and keeps its PNG as an Owner File.
        The model reads it only when the review page starts its reading."""
        added = images.upload()
        assert set(added) == {"id", "name"}
        [listed] = images.client.get("/workspace/files").json()
        assert (listed["kind"], listed["format"], listed["format_label"]) == (
            "diagram",
            "image/png",
            "PNG image",
        )
        assert listed["readings"] == {"confirmed": None, "draft": None}
        assert listed["size_bytes"] == len(DECODED.png)
        kept = asyncio.run(images.store.file_png(added["id"], WEB_OWNER))
        assert kept is not None and kept[1] == DECODED.png
        assert images.view(added["id"]) == {
            "state": "unread",
            "message": None,
            "retry": None,
            "readings": [],
        }
        assert images.model.requests == []

    def test_the_first_start_reads_once_and_reports_the_upload_size(self, images):
        added = images.upload()
        assert images.start(added["id"]).status_code == 202
        view = images.settled(added["id"])
        [reading] = view["readings"]
        assert (view["state"], reading["state"]) == ("read", "draft")
        assert reading["source_size"] == [3000, 1500]
        assert reading["sent_size"] == [2576, 1288]
        [listed] = images.client.get("/workspace/files").json()
        assert listed["readings"] == {"confirmed": None, "draft": reading["id"]}
        assert len(images.model.requests) == 1

    def test_a_second_start_reads_nothing(self, tiers, decode):
        """A start during the reading, and a start after it, answer the state
        and make no second model call: a reload of the review page never
        reads again."""
        model = HeldModel(model="held", answer=scripted().answer)
        with Images(tiers, model) as app:
            added = app.upload()
            first = app.start(added["id"])
            during = app.start(added["id"])
            model.release.set()
            app.settled(added["id"])
            after = app.start(added["id"])
            assert (first.status_code, first.json()["state"]) == (202, "reading")
            assert (during.status_code, during.json()["state"]) == (200, "reading")
            assert (after.status_code, after.json()["state"]) == (200, "read")
            assert len(model.requests) == 1

    def test_a_failed_reading_keeps_the_file_and_shows_its_reason(self, tiers, decode):
        note = "<img src=x onerror=alert(1)> a photo of a cat"
        model = scripted({"outcome": "no_dfd", "reason": "other", "note": note})
        with Images(tiers, model=model) as app:
            added = app.upload()
            app.start(added["id"])
            failed = app.settled(added["id"])
            # The page shows the note as text (file_reading.js sets
            # textContent); the answer carries it as JSON.
            assert (failed["state"], failed["readings"]) == ("failed", [])
            assert note in failed["message"]
            assert [f["id"] for f in app.client.get("/workspace/files").json()] == [
                added["id"]
            ]
            # The open of the review page reads no failed image again, and
            # an image with no DFD gives the same outcome on a second read.
            again = app.start(added["id"])
            assert (again.status_code, again.json()["state"]) == (200, "failed")
            new_draft = app.client.post(
                f"/workspace/files/{added['id']}/readings", headers=SAME_ORIGIN
            )
            assert (new_draft.status_code, new_draft.json()["state"]) == (
                200,
                "failed",
            )
            assert len(model.requests) == 1

    def test_read_again_of_a_failed_file_reads_only_a_failed_image(self, tiers, decode):
        """ "Read again" of a failed image reads it again, and reads nothing
        where another page read the image since, so a stale page starts no
        second paid reading."""
        model = FAILING_MODELS["schema"]()
        with Images(tiers, model=model) as app:
            added = app.upload()
            app.start(added["id"])
            assert app.settled(added["id"])["state"] == "failed"
            retry = f"/workspace/files/{added['id']}/read-again"
            assert app.client.post(retry, headers=SAME_ORIGIN).status_code == 202
            assert app.settled(added["id"])["state"] == "failed"
            model.answer = scripted().answer
            assert app.client.post(retry, headers=SAME_ORIGIN).status_code == 202
            assert app.settled(added["id"])["state"] == "read"
            stale = app.client.post(retry, headers=SAME_ORIGIN)
            assert (stale.status_code, stale.json()["state"]) == (200, "read")
            assert len(model.requests) == 3

    @pytest.mark.parametrize("cause", ["no_dfd", "vendor"])
    def test_a_failed_reading_stays_failed_over_a_restart(self, tiers, decode, cause):
        """The store keeps the failure of a file's reading and its cause, so
        after a restart the open of the review page still reads nothing
        again, and "Read again" follows the retry rule of the cause."""
        model = FAILING_MODELS[cause]()
        with Images(tiers, model=model) as app:
            added = app.upload()
            app.start(added["id"])
            assert app.settled(added["id"])["state"] == "failed"
            app.restart()
            kept = app.view(added["id"])
            opened = app.start(added["id"])
            assert (opened.status_code, opened.json()["state"]) == (200, "failed")
            assert len(model.requests) == 1
            assert kept["retry"] is (cause not in NO_RETRY)

    @pytest.mark.parametrize("cause", sorted(FAILING_MODELS))
    def test_read_again_runs_only_where_a_retry_can_succeed(self, tiers, decode, cause):
        """A failed reading says in ``retry`` whether "Read again" may read
        it. The server refuses each other start, and makes no model call. Where
        a retry runs, the model holds its answer until both "Read again" routes
        answered, so the second route meets the retry while it runs."""
        failing = FAILING_MODELS[cause]()
        model = HeldModel(model="held", answer=failing.answer, error=failing.error)
        with Images(tiers, model=model) as app:
            added = app.upload()
            app.start(added["id"])
            model.release.set()
            failed = app.settled(added["id"])
            model.release.clear()
            answers = [
                app.client.post(
                    f"/workspace/files/{added['id']}/{route}", headers=SAME_ORIGIN
                )
                for route in ("read-again", "readings")
            ]
            model.release.set()
            app.settled(added["id"])
            retry = cause not in NO_RETRY
            assert (failed["state"], failed["retry"]) == ("failed", retry)
            if retry:
                assert [a.status_code for a in answers] == [202, 200]
                assert len(model.requests) == 2
            else:
                assert [a.status_code for a in answers] == [200, 200]
                assert [a.json()["retry"] for a in answers] == [False, False]
                assert len(model.requests) == 1

    def test_a_failed_read_again_of_a_read_file_blocks_no_later_read_again(
        self, tiers, decode
    ):
        """A file that holds a reading keeps the failure of its last "Read
        again", and the answer shows it beside the reading. "Read again" of a
        file that holds a reading reads whatever the cause, because the model
        already found a DFD in the image."""
        model = scripted()
        with Images(tiers, model=model) as app:
            added = app.read_upload()
            model.answer = json.dumps({"outcome": "no_dfd", "reason": "unreadable"})
            again = f"/workspace/files/{added['id']}/readings"
            assert app.client.post(again, headers=SAME_ORIGIN).status_code == 202
            failed = app.settled(added["id"])
            model.answer = scripted().answer
            next_read = app.client.post(again, headers=SAME_ORIGIN)
            cleared = app.settled(added["id"])
            assert (failed["state"], failed["retry"]) == ("read", True)
            assert "no data flow diagram" in failed["message"]
            assert next_read.status_code == 202
            assert (cleared["message"], cleared["retry"]) == (None, None)
            assert len(model.requests) == 3

    def test_a_failed_read_again_that_may_retry_reads_and_then_clears(
        self, tiers, decode
    ):
        model = scripted()
        with Images(tiers, model=model) as app:
            added = app.read_upload()
            model.answer = json.dumps({"outcome": "maybe"})
            again = f"/workspace/files/{added['id']}/readings"
            app.client.post(again, headers=SAME_ORIGIN)
            failed = app.settled(added["id"])
            model.answer = scripted().answer
            assert app.client.post(again, headers=SAME_ORIGIN).status_code == 202
            cleared = app.settled(added["id"])
            assert (failed["state"], failed["retry"]) == ("read", True)
            assert (cleared["message"], cleared["retry"]) == (None, None)
            assert len(model.requests) == 3

    def test_a_decode_that_fails_at_read_time_may_read_again(self, tiers, decode):
        """A decode at read time that fails, such as one past its time limit
        on a busy host, may read again."""
        with Images(tiers) as app:
            added = app.upload()
            timeout = ImageRefusal("The image took longer than 20 s.", "timeout")
            decode.outcome = timeout
            app.start(added["id"])
            failed = app.settled(added["id"])
            decode.outcome = DECODED
            retry = app.client.post(
                f"/workspace/files/{added['id']}/read-again", headers=SAME_ORIGIN
            )
            assert (failed["state"], failed["retry"]) == ("failed", True)
            assert retry.status_code == 202
            assert app.settled(added["id"])["state"] == "read"

    def test_a_name_in_use_is_refused_before_the_model_call(self, images):
        images.client.post(
            "/workspace/files",
            json=uploaded(name="Network diagram"),
            headers=SAME_ORIGIN,
        )
        refused = images.client.post(
            "/workspace/files/images", json=image_body(), headers=SAME_ORIGIN
        )
        assert refused.status_code == 409
        assert "already have a file named" in refused.json()["message"]
        assert images.model.requests == []

    @pytest.mark.parametrize("name", ["Uploaded diagram", "white\u202eboard", ""])
    def test_a_name_that_a_source_refuses_is_refused(self, images, name):
        refused = images.client.post(
            "/workspace/files/images", json=image_body(name), headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        assert images.model.requests == []

    def test_a_heic_file_is_refused_with_the_export_message(self, tiers):
        app = Images(tiers)
        refused = app.client.post(
            "/workspace/files/images", json=image_body(data=HEIC), headers=SAME_ORIGIN
        )
        assert refused.status_code == 422
        assert "Export the image as JPEG or PNG" in refused.json()["message"]
        assert app.model.requests == []
        assert app.client.get("/workspace/files").json() == []

    def test_a_tiff_file_is_refused_with_the_accepted_formats(self, tiers):
        """The pages send a TIFF file to the service, and the service refuses
        it, names each format that it reads and stores no file."""
        assert {".tif", ".tiff"} <= set(IMAGE_EXTENSIONS)
        app = Images(tiers)
        tiff = image_body(data=b"II\x2a\x00\x08\x00\x00\x00" + bytes(32))
        refused = app.client.post(
            "/workspace/files/images", json=tiff, headers=SAME_ORIGIN
        )
        assert refused.status_code == 422
        assert "PNG, JPEG, WebP, GIF or BMP" in refused.json()["message"]
        assert app.model.requests == []
        assert app.client.get("/workspace/files").json() == []

    def test_a_file_over_the_limit_never_reaches_the_decoder(self, tiers):
        app = Images(tiers)
        over = image_body(data=b"BM" + bytes(MAX_IMAGE_BYTES - 1))
        refused = app.client.post(
            "/workspace/files/images", json=over, headers=SAME_ORIGIN
        )
        assert refused.status_code == 422
        assert "larger than 10 MB" in refused.json()["message"]
        assert app.model.requests == []

    def test_a_body_over_its_limit_is_refused_before_it_is_read(self, images):
        body = b'{"name": "x", "data": "' + b"A" * IMAGE_BODY_LIMIT + b'"}'
        refused = images.client.post(
            "/workspace/files/images",
            content=body,
            headers=SAME_ORIGIN | {"Content-Type": "application/json"},
        )
        assert refused.status_code == 413

    def test_data_that_is_not_base64_is_refused(self, images):
        refused = images.client.post(
            "/workspace/files/images",
            json={"name": "Diagram", "data": "not base64!"},
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400
        assert images.model.requests == []

    def test_a_missing_decoder_shows_no_word_of_the_fault(
        self,
        tiers,
        decode,
        caplog,
    ):
        decode.fault = ImageDecoderMissing("the sandbox said <secret words>")
        with Images(tiers) as app, caplog.at_level(logging.ERROR):
            refused = app.client.post(
                "/workspace/files/images", json=image_body(), headers=SAME_ORIGIN
            )
            listed = app.client.get("/workspace/files").json()
        assert refused.status_code == 503
        assert "secret" not in refused.text
        assert "'the sandbox said <secret words>'" in caplog.text
        assert listed == []


#: The two routes that take the body of an image.
IMAGE_ROUTES = ("/workspace/files/images", "/workspace/readings")
#: The owner of a second account.
OTHER_OWNER = "another-account"


class HeldBody:
    """A request body that sends its first half, and then waits for
    ``release`` before it sends the rest. ``opened`` is set when the
    app reads the first chunk."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.opened = asyncio.Event()
        self.release = asyncio.Event()

    async def __aiter__(self):
        half = len(self._body) // 2
        yield self._body[:half]
        self.opened.set()
        await self.release.wait()
        yield self._body[half:]


class WatchedBody:
    """A request body that records whether the app reads it."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.read = False

    async def __aiter__(self):
        self.read = True
        yield self._body


async def _sent(client, path: str, body) -> httpx.Response:
    return await client.post(
        path,
        content=body,
        headers=SAME_ORIGIN | {"Content-Type": "application/json"},
    )


def _image_json(name: str = "Network diagram") -> bytes:
    return json.dumps(image_body(name)).encode()


@pytest.mark.parametrize("path", IMAGE_ROUTES)
class TestTheUploadSlot:
    """Each owner sends one image body at a time: a second upload of the
    owner gets the busy refusal before the app reads its body. Each body
    read ends at its time limit."""

    @staticmethod
    def _run(app: Images, steps) -> None:
        async def run() -> None:
            transport = httpx.ASGITransport(app=app.client.app)
            async with (
                asyncio.timeout(HANG_SECONDS),
                httpx.AsyncClient(
                    transport=transport, base_url=LOOPBACK, cookies=app.client.cookies
                ) as client,
            ):
                await steps(client)

        asyncio.run(run())

    def test_a_second_upload_of_an_owner_is_refused_before_its_body_is_read(
        self, tiers, decode, path
    ):
        app = Images(tiers)
        held = HeldBody(_image_json())
        watched = WatchedBody(_image_json())
        answers: dict[str, httpx.Response] = {}

        async def steps(client) -> None:
            first = asyncio.create_task(_sent(client, path, held))
            await held.opened.wait()
            answers["second"] = await _sent(client, path, watched)
            held.release.set()
            answers["first"] = await first
            answers["after"] = await _sent(client, path, _image_json("Later diagram"))

        self._run(app, steps)
        second = answers["second"]
        assert (second.status_code, second.json()["message"]) == (
            409,
            UPLOAD_BUSY.message,
        )
        assert not watched.read
        assert answers["first"].status_code == 201, answers["first"].text
        assert answers["after"].status_code == 201, answers["after"].text

    def test_an_upload_of_another_owner_is_not_held(self, tiers, decode, path):
        app = Images(tiers)
        held = HeldBody(_image_json())
        answers: dict[str, httpx.Response] = {}
        asyncio.run(seed_account(app.store, OTHER_OWNER))
        accounts = app.client.app.state.access.tables.accounts
        other = in_thread(seed_login(accounts, OTHER_OWNER, role="member"))

        async def steps(client) -> None:
            first = asyncio.create_task(_sent(client, path, held))
            await held.opened.wait()
            client.cookies.set(SESSION_COOKIE, other)
            answers["other"] = await _sent(client, path, _image_json("Other diagram"))
            held.release.set()
            answers["first"] = await first

        self._run(app, steps)
        assert answers["other"].status_code == 201, answers["other"].text
        assert answers["first"].status_code == 201, answers["first"].text

    def test_a_refused_body_gives_the_slot_back(self, tiers, decode, path):
        app = Images(tiers)
        answers: dict[str, httpx.Response] = {}

        async def steps(client) -> None:
            answers["refused"] = await _sent(client, path, b"not json")
            answers["after"] = await _sent(client, path, _image_json("Later diagram"))

        self._run(app, steps)
        assert answers["refused"].status_code == 400
        assert answers["after"].status_code == 201, answers["after"].text

    def test_a_body_past_its_time_limit_is_refused_and_gives_the_slot_back(
        self, tiers, decode, path, monkeypatch
    ):
        monkeypatch.setattr(api, "BODY_GRACE_SECONDS", 0.2)
        monkeypatch.setattr(api, "BODY_MIN_RATE", IMAGE_BODY_LIMIT * 1_000)
        app = Images(tiers)
        held = HeldBody(_image_json())
        answers: dict[str, httpx.Response] = {}

        async def steps(client) -> None:
            answers["late"] = await _sent(client, path, held)
            held.release.set()
            answers["after"] = await _sent(client, path, _image_json("Later diagram"))

        self._run(app, steps)
        late = answers["late"]
        assert (late.status_code, late.json()["message"]) == (408, page.BODY_LATE)
        assert answers["after"].status_code == 201, answers["after"].text


class TestTheImage:
    def test_the_png_is_served_as_a_png_with_no_sniff(self, images):
        added = images.upload()
        served = images.client.get(f"/workspace/files/{added['id']}/image")
        assert served.status_code == 200
        assert served.content == DECODED.png
        assert served.headers["content-type"] == "image/png"
        assert served.headers["x-content-type-options"] == "nosniff"

    def test_a_text_file_has_no_image(self, images):
        text = images.client.post(
            "/workspace/files", json=uploaded(), headers=SAME_ORIGIN
        ).json()
        for path in ("image", "readings"):
            missing = images.client.get(f"/workspace/files/{text['id']}/{path}")
            assert (missing.status_code, missing.json()["message"]) == (
                404,
                MISSING_FILE,
            )

    def test_the_review_page_grants_img_src_self_and_escapes_the_name(self, images):
        added = images.upload(name="<b>Network</b>")
        page = images.client.get(f"/files/{added['id']}/reading")
        assert page.status_code == 200
        policy = page.headers["content-security-policy"]
        assert "img-src 'self'" in policy
        assert "blob:" not in policy and "data:" not in policy
        assert "unsafe-inline" not in policy
        assert "&lt;b&gt;Network&lt;/b&gt;" in page.text
        assert "<b>Network</b>" not in page.text.split("<main")[1].split("</h1>")[0]


class TestTheReview:
    def test_an_edit_writes_the_draft_and_the_confirm_makes_a_source(self, images):
        added = images.read_upload()
        file_id, draft = added["id"], added["reading"]
        dfd = draft["dfd"]
        dfd["elements"][0]["name"] = "Web browser"
        dfd["data_flows"][0]["source"]["name"] = "Web browser"
        edited = images.client.put(
            images.reading_url(file_id, draft["id"]),
            json={"dfd": dfd},
            headers=SAME_ORIGIN,
        )
        assert edited.status_code == 200, edited.text
        [held] = images.readings(file_id)
        assert held["dfd"]["elements"][0]["name"] == "Web browser"
        done = images.confirm(file_id, held)
        assert done.status_code == 200, done.text
        assert done.json()["state"] == "confirmed"
        started = images.analyze(held["id"])
        assert started.status_code == 200, started.text
        run = started.json()["run"]
        sources = asyncio.run(images.store.sources(run, WEB_OWNER))
        assert (sources[-1].kind, sources[-1].label) == ("diagram", "Network diagram")

    def test_the_server_decides_the_origin_of_each_item(self, images):
        """The page sends ``added`` for each item that the model read and
        ``read`` for an item the analyst adds. The server ignores both, and
        the edited draft and the confirmed reading hold its own origins."""
        added = images.read_upload()
        file_id, draft = added["id"], added["reading"]
        dfd = draft["dfd"]
        for key in ("trust_boundaries", "elements", "data_flows"):
            for item in dfd[key]:
                item["origin"] = "added"
        dfd["elements"].append(dfd_element("Cache", "data_store", None))
        dfd["data_flows"].append(dfd_flow("API", "Cache", "Sessions"))
        expected = {
            "trust_boundaries": ["read"],
            "elements": ["read", "read", "added"],
            "data_flows": ["read", "added"],
        }

        def origins(answer) -> dict[str, list[str]]:
            assert answer.status_code == 200, answer.text
            held = answer.json()["dfd"]
            return {key: [item["origin"] for item in held[key]] for key in expected}

        url = images.reading_url(file_id, draft["id"])
        edited = images.client.put(url, json={"dfd": dfd}, headers=SAME_ORIGIN)
        assert origins(edited) == expected
        assert origins(images.confirm(file_id, draft, dfd)) == expected
        [held] = images.readings(file_id)
        assert {key: [i["origin"] for i in held["dfd"][key]] for key in expected} == (
            expected
        )

    #: The refusal of a character that a plain name refuses.
    REFUSED = "carries a control, formatting, invisible or emoji character"

    @pytest.mark.parametrize(
        ("field", "text", "reason"),
        [
            ("technology", "Chrome \U0001f600", REFUSED),
            ("technology", "Chrome\ufe0f", REFUSED),
            ("name", "Web\tbrowser", REFUSED),
            ("data", "Orders\nand keys", "carries a line break"),
        ],
        ids=["emoji", "stray-selector", "tab", "newline"],
    )
    def test_a_text_that_is_no_plain_name_is_refused_with_its_reason(
        self, images, field, text, reason
    ):
        added = images.read_upload()
        draft = added["reading"]
        dfd = copy.deepcopy(draft["dfd"])
        items = dfd["data_flows" if field == "data" else "elements"]
        items[0][field] = text
        for send in (images.client.put, images.client.post):
            url = images.reading_url(added["id"], draft["id"])
            if send == images.client.post:
                url += "/confirm"
            refused = send(url, json={"dfd": dfd}, headers=SAME_ORIGIN)
            assert refused.status_code == 400
            assert reason in refused.json()["message"]
        assert images.readings(added["id"])[0]["dfd"] == added["reading"]["dfd"]

    def test_a_confirm_with_an_open_end_is_refused_with_its_reason(self, images):
        added = images.read_upload()
        draft = added["reading"]
        dfd = draft["dfd"]
        boundary = dfd["trust_boundaries"][0]["name"]
        dfd["data_flows"][0]["source"] = DfdEnd(
            kind="trust_boundary", name=boundary
        ).model_dump()
        refused = images.confirm(added["id"], draft, dfd)
        assert refused.status_code == 422
        assert "point each end at an element" in refused.json()["message"]
        assert images.readings(added["id"])[0]["state"] == "draft"

    def test_read_again_confirm_and_discard_follow_adr_0164(self, images):
        added = images.read_upload()
        file_id = added["id"]
        first = images.confirm(file_id, added["reading"]).json()
        draft = images.read_again(file_id)
        assert [r["state"] for r in images.readings(file_id)] == ["confirmed", "draft"]
        # Until the confirm, the confirmed reading's ID still starts a job.
        assert images.analyze(first["id"]).status_code == 200
        # A second "read again" replaces the draft.
        second = images.read_again(file_id)
        assert [r["id"] for r in images.readings(file_id)] == [
            first["id"],
            second["id"],
        ]
        gone = images.client.put(
            images.reading_url(file_id, draft["id"]),
            json={"dfd": draft["dfd"]},
            headers=SAME_ORIGIN,
        )
        assert (gone.status_code, gone.json()["message"]) == (404, MISSING_READING)
        # A discard deletes the draft, and the confirmed reading stays.
        url = images.reading_url(file_id, second["id"])
        assert images.client.delete(url, headers=SAME_ORIGIN).status_code == 204
        assert [r["id"] for r in images.readings(file_id)] == [first["id"]]
        url = images.reading_url(file_id, first["id"])
        assert images.client.delete(url, headers=SAME_ORIGIN).status_code == 404
        # The confirm of a draft deletes the confirmed row, so its ID is gone.
        third = images.read_again(file_id)
        assert images.confirm(file_id, third).status_code == 200
        assert [r["id"] for r in images.readings(file_id)] == [third["id"]]
        refused = images.analyze(first["id"])
        assert (refused.status_code, refused.json()["message"]) == (
            400,
            OWNER_FILE_GONE,
        )

    def test_a_read_again_keeps_the_size_of_the_upload(self, images, decode):
        """A "read again" decodes the stored PNG, which the decoder shrank, so
        the reading takes the upload's size from its Owner File and still
        reports the shrink."""
        added = images.read_upload()
        stored = DecodedImage(
            png=DECODED.png, source_size=DECODED.sent_size, sent_size=DECODED.sent_size
        )
        decode.outcome = stored
        draft = images.read_again(added["id"])
        assert draft["source_size"] == [3000, 1500]
        assert draft["sent_size"] == [2576, 1288]
        [listed] = images.client.get("/workspace/files").json()
        assert listed["readings"]["draft"] == draft["id"]

    def test_a_confirmed_reading_takes_an_edit_only_with_its_confirm(self, images):
        added = images.read_upload()
        held = images.confirm(added["id"], added["reading"]).json()
        url = images.reading_url(added["id"], held["id"])
        put = images.client.put(url, json={"dfd": held["dfd"]}, headers=SAME_ORIGIN)
        assert put.status_code == 404
        dfd = held["dfd"]
        dfd["elements"][0]["technology"] = "Firefox"
        again = images.confirm(added["id"], held, dfd)
        assert again.status_code == 200
        assert again.json()["dfd"]["elements"][0]["technology"] == "Firefox"

    def test_a_draft_stays_until_a_confirm_a_discard_or_the_delete(self, images):
        added = images.read_upload()
        file_id = added["id"]
        assert images.readings(file_id)[0]["id"] == added["reading"]["id"]
        url = images.reading_url(file_id, added["reading"]["id"])
        assert images.client.delete(url, headers=SAME_ORIGIN).status_code == 204
        assert images.readings(file_id) == []
        [listed] = images.client.get("/workspace/files").json()
        assert listed["readings"] == {"confirmed": None, "draft": None}
        draft = images.read_again(file_id)
        assert images.readings(file_id) == [draft]

    def test_the_delete_of_the_image_deletes_its_readings(self, images):
        added = images.read_upload()
        held = images.confirm(added["id"], added["reading"]).json()
        draft = images.read_again(added["id"])
        gone = images.client.delete(
            f"/workspace/files/{added['id']}", headers=SAME_ORIGIN
        )
        assert gone.status_code == 204
        for reading in (held, draft):
            refused = images.analyze(reading["id"])
            assert refused.json()["message"] == OWNER_FILE_GONE
        rows = asyncio.run(images.store.file_readings(added["id"], WEB_OWNER))
        assert rows == []

    def test_a_malformed_reading_id_reads_as_missing(self, images):
        added = images.read_upload()
        url = images.reading_url(added["id"], "reading-x")
        for method in ("PUT", "DELETE"):
            missing = images.client.request(
                method, url, json={"dfd": added["reading"]["dfd"]}, headers=SAME_ORIGIN
            )
            assert (missing.status_code, missing.json()["message"]) == (
                404,
                MISSING_READING,
            )

    def test_an_image_file_goes_into_a_job_only_as_its_reading(self, images):
        added = images.read_upload()
        body = posted("A web app.") | {"owner_files": [added["id"]]}
        refused = images.client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert (refused.status_code, refused.json()["message"]) == (
            400,
            OWNER_FILE_GONE,
        )


@pytest.mark.member
def test_another_accounts_file_reads_as_a_missing_one(tiers, decode):
    """Each route checks the file's Account: a member who names another
    account's file or reading gets the answer to a missing file."""
    app = Images(tiers)
    other = "another-account"
    asyncio.run(seed_account(app.store, other))
    from katra.owner_files import OwnerFile
    from tests.factories import reading_row

    file = OwnerFile.create_image(
        owner_id=other,
        name="Theirs",
        png=DECODED.png,
        source_size=Size(width=3000, height=1500),
    )
    assert asyncio.run(app.store.add_image(file, DECODED.png, limit=10)) == "added"
    row = reading_row(other, state="draft", owner_file_id=file.id)
    asyncio.run(app.store.add_reading(row))
    missing = f"file-{'0' * 32}"
    for file_id in (file.id, missing):
        base = f"/workspace/files/{file_id}"
        requests = [
            ("GET", f"{base}/image", None),
            ("GET", f"/files/{file_id}/reading", None),
            ("GET", f"{base}/readings", None),
            ("POST", f"{base}/read", None),
            ("POST", f"{base}/readings", None),
            ("PUT", f"{base}/readings/{row.id}", {"dfd": {}}),
            ("POST", f"{base}/readings/{row.id}/confirm", {"dfd": {}}),
            ("DELETE", f"{base}/readings/{row.id}", None),
        ]
        for method, path, body in requests:
            answer = app.client.request(method, path, json=body, headers=SAME_ORIGIN)
            assert (answer.status_code, answer.json()) == (
                404,
                {"message": MISSING_FILE},
            ), (method, path)
    assert app.model.requests == []
    assert asyncio.run(app.store.file_readings(file.id, other)) == [row]
