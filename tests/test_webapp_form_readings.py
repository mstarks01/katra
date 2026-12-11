"""Diagram images on the analysis form, through the HTTP surface of the web
app (ADR 0164).

Each test runs offline on the ``sql`` store over SQLite, with the scripted
model of ``tests/test_image_reading.py`` and a fixed decode in place of the
sandbox. The client runs as a context, so the reading that a direct upload
starts runs on the loop of the app between two requests.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from katra import image_reading, store_backends
from katra.image_reading import ImageModel
from katra.job_answers import OWNER_FILE_GONE
from katra.owner_files import OwnerFile
from katra.readings import DIRECT_READING_LIFETIME, Size
from tests import test_webapp, test_webapp_images
from tests.factories import (
    WEB_OWNER,
    kept_reading,
    memory_store,
    reading_row,
    seed_account,
)
from tests.test_image_reading import (
    DECODED,
    FAILING_MODELS,
    NO_RETRY,
    SAMPLING,
    SELECTION,
    HeldModel,
    scripted,
)
from tests.test_webapp import (
    CARRIED,
    LOOPBACK,
    MODEL_OFF,
    SAME_ORIGIN,
    WEBAPP_LIMITS,
    posted,
    stub_settings,
)
from tests.test_webapp_images import OpenClient, image_body
from webapp import image_files
from webapp.cell import Startup
from webapp.image_files import FORM_READINGS_FULL, MISSING_DIAGRAM
from webapp.main import create_app
from webapp.workspace import Workspace

tiers = test_webapp.tiers
decode = test_webapp_images.decode

#: How long a test waits for a reading that the app runs.
WAIT_SECONDS = 5.0


class Form(OpenClient):
    """The web app over a store and the scripted model of ``read_image``,
    with its client open as a context."""

    def __init__(self, tiers, model=None, *, rows=(), reads_images=True) -> None:
        self.store = memory_store()
        asyncio.run(seed_account(self.store, WEB_OWNER))
        asyncio.run(seed_account(self.store, "another-account"))
        for row in rows:
            asyncio.run(kept_reading(self.store, row))
        self.model = scripted() if model is None else model
        reader = ImageModel(model=self.model, selection=SELECTION, sampling=SAMPLING)
        self.startup = Startup(
            settings=stub_settings(images=reader if reads_images else MODEL_OFF),
            carried_frameworks=CARRIED,
            tiers=tiers,
            sampling=None,
            error=None,
        )
        app = create_app(self.startup, workspace=Workspace(store=self.store))
        self.client = TestClient(app, base_url=LOOPBACK)

    def upload(self, name: str = "whiteboard.jpg") -> str:
        """Upload an image to the form, and give its reading ID."""
        added = self.client.post(
            "/workspace/readings", json=image_body(name), headers=SAME_ORIGIN
        )
        assert added.status_code == 201, added.text
        assert added.json()["state"] == "unread"
        return added.json()["id"]

    def read(self, reading_id: str):
        """The answer of the start of the reading ``reading_id``."""
        return self.client.post(
            f"/workspace/readings/{reading_id}/read", headers=SAME_ORIGIN
        )

    def start(self, name: str = "whiteboard.jpg") -> str:
        """Upload an image and start its reading."""
        reading_id = self.upload(name)
        assert self.read(reading_id).status_code == 202
        return reading_id

    def get(self, reading_id: str):
        return self.client.get(f"/workspace/readings/{reading_id}")

    def settled(self, reading_id: str) -> dict:
        """The reading once the model call ends."""
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            answer = self.get(reading_id)
            assert answer.status_code == 200, answer.text
            if answer.json()["state"] != "reading":
                return answer.json()
            assert time.monotonic() < deadline, "the reading did not end"
            time.sleep(0.02)

    def confirm(self, reading: dict):
        return self.client.post(
            f"/workspace/readings/{reading['id']}/confirm",
            json={"dfd": reading["dfd"]},
            headers=SAME_ORIGIN,
        )

    def remove(self, reading_id: str):
        return self.client.delete(
            f"/workspace/readings/{reading_id}", headers=SAME_ORIGIN
        )

    def analyze(self, *reading_ids: str):
        body = posted("A web app.") | {"readings": list(reading_ids)}
        return self.client.post("/analyze", json=body, headers=SAME_ORIGIN)

    def call(self, function, *args):
        """Run the store's ``function`` on the loop of the app."""
        portal = self.client.portal
        assert portal is not None, "the client runs as a context"
        return portal.call(function, *args)

    def held(self, reading_id: str):
        """The direct upload's row that the store holds, or ``None``."""
        return self.call(
            self.store.direct_reading, reading_id, WEB_OWNER, datetime.now(UTC)
        )


@pytest.fixture
def form(tiers, decode):
    with Form(tiers) as app:
        yield app


class TestTheDirectUpload:
    def test_an_upload_and_its_remove_make_no_model_call(self, form):
        """The upload decodes and keeps the image. The model reads it only on
        a start, so a removed image costs no model call."""
        stored = form.upload()
        assert form.get(stored).json() == {"id": stored, "state": "unread"}
        assert form.remove(stored).status_code == 204
        assert form.get(stored).status_code == 404
        assert form.read(stored).status_code == 404
        assert form.model.requests == []

    def test_the_start_reads_once_and_a_second_start_reads_nothing(self, tiers, decode):
        """A start during the reading, and a start after it, answer the state
        and make no second model call: a reload of a page never reads
        again."""
        model = HeldModel(model="held", answer=scripted().answer)
        with Form(tiers, model) as app:
            stored = app.upload()
            first = app.read(stored)
            during = app.read(stored)
            model.release.set()
            app.settled(stored)
            after = app.read(stored)
            assert (first.status_code, first.json()["state"]) == (202, "reading")
            assert (during.status_code, during.json()["state"]) == (200, "reading")
            assert (after.status_code, after.json()["state"]) == (200, "draft")
            assert len(model.requests) == 1

    def test_a_failed_reading_reads_again_only_on_read_again(self, tiers, decode):
        model = FAILING_MODELS["schema"]()
        with Form(tiers, model) as app:
            failed = app.settled(app.start())
            assert failed["state"] == "failed"
            first = app.read(failed["id"])
            assert (first.status_code, first.json()["state"]) == (200, "failed")
            again = app.client.post(
                f"/workspace/readings/{failed['id']}/read-again", headers=SAME_ORIGIN
            )
            assert again.status_code == 202
            assert app.settled(failed["id"])["state"] == "failed"
            assert len(model.requests) == 2

    def test_an_unread_image_and_a_failure_outlive_a_restart(self, tiers, decode):
        """The store keeps the decoded PNG of an upload and the failure of a
        reading with its cause, so a restart keeps each image of the form, its
        state and whether "Read again" may read it."""
        model = scripted({"outcome": "no_dfd", "reason": "unreadable"})
        with Form(tiers, model) as app:
            unread = app.upload("a.png")
            failed = app.start("b.png")
            assert app.settled(failed)["state"] == "failed"
            app.restart()
            assert app.get(failed).json()["retry"] is False
            refused = app.client.post(
                f"/workspace/readings/{failed}/read-again", headers=SAME_ORIGIN
            )
            assert (refused.status_code, refused.json()["state"]) == (200, "failed")
            states = [app.get(each).json()["state"] for each in (unread, failed)]
            kept = app.call(
                app.store.direct_image_png, unread, WEB_OWNER, datetime.now(UTC)
            )
            assert states == ["unread", "failed"]
            assert kept is not None and kept[1] == DECODED.png
            assert app.read(unread).status_code == 202
            assert app.settled(unread)["state"] == "failed"

    @pytest.mark.parametrize("cause", sorted(FAILING_MODELS))
    def test_read_again_runs_only_where_a_retry_can_succeed(self, tiers, decode, cause):
        """A failed reading says in ``retry`` whether "Read again" may read
        it. The server refuses each other retry start, and makes no model
        call."""
        model = FAILING_MODELS[cause]()
        with Form(tiers, model) as app:
            failed = app.settled(app.start())
            again = app.client.post(
                f"/workspace/readings/{failed['id']}/read-again", headers=SAME_ORIGIN
            )
            after = app.settled(failed["id"])
            retry = cause not in NO_RETRY
            assert (failed["state"], failed["retry"]) == ("failed", retry)
            assert again.status_code == (202 if retry else 200)
            assert (after["state"], after["retry"]) == ("failed", retry)
            assert len(model.requests) == (2 if retry else 1)

    def test_a_file_id_is_no_direct_reading(self, tiers, decode):
        """The routes of the form never answer the held entry of a file."""
        with Form(tiers) as app:
            file_id = app.client.post(
                "/workspace/files/images", json=image_body("Kept"), headers=SAME_ORIGIN
            ).json()["id"]
            app.client.post(f"/workspace/files/{file_id}/read", headers=SAME_ORIGIN)
            for answer in (app.get(file_id), app.read(file_id), app.remove(file_id)):
                assert answer.status_code == 404

    def test_each_image_gets_its_own_row_and_model_call(self, form):
        first, second = form.start("a.png"), form.start("b.png")
        assert first != second
        readings = [form.settled(first), form.settled(second)]
        assert [reading["state"] for reading in readings] == ["draft", "draft"]
        assert len(form.model.requests) == 2
        # A direct upload puts nothing into Files.
        assert form.client.get("/workspace/files").json() == []

    def test_a_running_reading_shows_its_state(self, tiers, decode):
        model = HeldModel(model="held", answer=scripted().answer)
        with Form(tiers, model) as app:
            started = app.start()
            assert app.get(started).json() == {"id": started, "state": "reading"}
            model.release.set()
            assert app.settled(started)["state"] == "draft"

    def test_a_failed_reading_shows_its_reason(self, tiers, decode):
        note = "<img src=x onerror=alert(1)> a cat"
        model = scripted({"outcome": "no_dfd", "reason": "other", "note": note})
        with Form(tiers, model) as app:
            failed = app.settled(app.start())
            assert failed["state"] == "failed"
            assert note in failed["message"]

    def test_an_owner_holds_at_most_the_source_limit_of_readings(self, tiers, decode):
        """A reading that runs, waits or failed holds a place, so one account
        cannot queue more images than an analysis takes, and their bytes stay
        bounded. A reading that ends with a row frees its place."""
        model = HeldModel(model="held", answer=scripted().answer)
        with Form(tiers, model) as app:
            started = [app.start(f"{n}.png") for n in range(WEBAPP_LIMITS.max_sources)]
            refused = app.client.post(
                "/workspace/readings", json=image_body(), headers=SAME_ORIGIN
            )
            assert refused.status_code == 429, refused.text
            assert refused.json()["message"] == FORM_READINGS_FULL
            model.release.set()
            for reading_id in started:
                app.settled(reading_id)
            assert app.start() not in started

    def test_parallel_uploads_hold_at_most_the_source_limit(self, tiers, decode):
        """The count and the hold of a reading are one step, so uploads that
        arrive at once still hold at most the source limit."""
        model = HeldModel(model="held", answer=scripted().answer)
        limit = WEBAPP_LIMITS.max_sources
        with Form(tiers, model) as app:

            def post(_: int) -> int:
                return app.client.post(
                    "/workspace/readings", json=image_body(), headers=SAME_ORIGIN
                ).status_code

            with ThreadPoolExecutor(max_workers=limit + 5) as pool:
                statuses = sorted(pool.map(post, range(limit + 5)))
            model.release.set()
            assert statuses == [201] * limit + [429] * 5

    def test_a_failure_past_the_lifetime_frees_its_place(
        self, tiers, decode, monkeypatch
    ):
        """A failure holds its place until Remove or the lifetime of a
        reading, so an owner whose failures are old can upload again."""
        model = scripted({"outcome": "no_dfd", "reason": "unreadable"})
        with Form(tiers, model) as app:
            for n in range(WEBAPP_LIMITS.max_sources):
                assert app.settled(app.start(f"{n}.png"))["state"] == "failed"
            refused = app.client.post(
                "/workspace/readings", json=image_body(), headers=SAME_ORIGIN
            )
            assert refused.status_code == 429

            class Later(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime.now(tz) + DIRECT_READING_LIFETIME

            monkeypatch.setattr(image_files, "datetime", Later)
            assert app.start()

    def test_a_fault_of_the_delete_still_frees_the_place(self, tiers, decode):
        """A reading that the form removed during its call frees its place at
        the end, even where the delete of its row fails."""
        model = HeldModel(model="held", answer=scripted().answer)
        with Form(tiers, model) as app:

            async def broken(reading_id: str, owner_id: str, now: datetime) -> bool:
                raise RuntimeError("the store is down")

            app.store.remove_direct_reading = broken
            removed = app.start()
            assert model.started.wait(WAIT_SECONDS), "the call did not start"
            assert app.remove(removed).status_code == 204
            # The next reading ends after the removed one, in the owner's turn.
            following = app.start()
            model.release.set()
            app.settled(following)
            model.release.clear()
            for n in range(WEBAPP_LIMITS.max_sources):
                app.start(f"{n}.png")
            model.release.set()

    def test_the_upload_is_refused_where_the_row_does_not_read_images(
        self, tiers, decode
    ):
        with Form(tiers, reads_images=False) as app:
            refused = app.client.post(
                "/workspace/readings", json=image_body(), headers=SAME_ORIGIN
            )
            assert (refused.status_code, refused.json()["message"]) == (
                409,
                MODEL_OFF.reason,
            )

    @pytest.mark.parametrize("name", ["Uploaded diagram", "white\u202eboard", ""])
    def test_a_name_that_a_source_refuses_is_refused_before_the_call(self, form, name):
        refused = form.client.post(
            "/workspace/readings", json=image_body(name), headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        assert form.model.requests == []


class TestABusyDecode:
    def _slow_decode(self, monkeypatch):
        """Make the next decode wait for the test, and give the event that it
        started and the event that releases it."""
        decoding, release = threading.Event(), threading.Event()

        def slow_decode(_: bytes):
            decoding.set()
            assert release.wait(WAIT_SECONDS), "the test did not release the decode"
            return DECODED

        monkeypatch.setattr(image_reading, "decode_image", slow_decode)
        return decoding, release

    def test_a_form_reading_waits_while_a_files_upload_decodes(
        self, tiers, decode, monkeypatch
    ):
        """A form reading that starts while a Files upload of the same account
        decodes waits for the decode, and ends in Review, not Failed."""
        causes: list[str] = []
        read = image_files.read_image

        async def counted(*args, **fields):
            outcome = await read(*args, **fields)
            causes.append(getattr(outcome, "cause", "row"))
            return outcome

        monkeypatch.setattr(image_files, "read_image", counted)
        with Form(tiers) as app, ThreadPoolExecutor(max_workers=1) as pool:
            stored = app.upload()
            decoding, release = self._slow_decode(monkeypatch)
            upload = pool.submit(
                app.client.post,
                "/workspace/files/images",
                json=image_body("Kept image"),
                headers=SAME_ORIGIN,
            )
            assert decoding.wait(WAIT_SECONDS), "the Files decode did not start"
            assert app.read(stored).status_code == 202
            deadline = time.monotonic() + WAIT_SECONDS
            while "busy" not in causes:
                assert time.monotonic() < deadline, "the reading met no busy decode"
                time.sleep(0.01)
            monkeypatch.setattr(image_reading, "decode_image", lambda _: DECODED)
            release.set()
            assert upload.result(WAIT_SECONDS).status_code == 201
            assert app.settled(stored)["state"] == "draft"

    def test_a_form_upload_waits_while_a_files_upload_decodes(self, tiers, monkeypatch):
        """An upload of the form that arrives while a Files upload of the
        same account decodes waits for the decode, and is kept."""
        with Form(tiers) as app, ThreadPoolExecutor(max_workers=2) as pool:
            decoding, release = self._slow_decode(monkeypatch)
            upload = pool.submit(
                app.client.post,
                "/workspace/files/images",
                json=image_body("Kept image"),
                headers=SAME_ORIGIN,
            )
            assert decoding.wait(WAIT_SECONDS), "the Files decode did not start"
            monkeypatch.setattr(image_reading, "decode_image", lambda _: DECODED)
            form_upload = pool.submit(app.upload)
            time.sleep(0.1)
            assert not form_upload.done(), "the form upload did not wait"
            release.set()
            assert upload.result(WAIT_SECONDS).status_code == 201
            assert form_upload.result(WAIT_SECONDS)
            assert app.model.requests == []


class TestTheReview:
    def test_an_edit_and_a_confirm_give_a_source_with_the_image_name(self, form):
        draft = form.settled(form.start("whiteboard.jpg"))
        dfd = draft["dfd"]
        dfd["elements"][0]["name"] = "Web browser"
        dfd["data_flows"][0]["source"]["name"] = "Web browser"
        edited = form.client.put(
            f"/workspace/readings/{draft['id']}", json={"dfd": dfd}, headers=SAME_ORIGIN
        )
        assert edited.status_code == 200, edited.text
        held = form.get(draft["id"]).json()
        assert held["dfd"]["elements"][0]["name"] == "Web browser"
        done = form.confirm(held)
        assert (done.status_code, done.json()["state"]) == (200, "confirmed")
        # A confirmed row opens again, and takes a second confirm.
        assert form.confirm(form.get(draft["id"]).json()).status_code == 200
        started = form.analyze(draft["id"])
        assert started.status_code == 200, started.text
        sources = form.call(form.store.sources, started.json()["run"], WEB_OWNER)
        assert (sources[-1].kind, sources[-1].label) == ("diagram", "whiteboard.jpg")

    def test_a_draft_is_refused_by_the_analysis(self, form):
        draft = form.settled(form.start())
        refused = form.analyze(draft["id"])
        assert (refused.status_code, refused.json()["message"]) == (
            400,
            OWNER_FILE_GONE,
        )


class TestTheRemove:
    def test_a_remove_deletes_the_row_at_once(self, form):
        draft = form.settled(form.start())
        assert form.remove(draft["id"]).status_code == 204
        assert form.get(draft["id"]).status_code == 404
        assert form.held(draft["id"]) is None

    def test_a_remove_of_a_failed_reading_drops_its_reason(self, tiers, decode):
        model = scripted({"outcome": "no_dfd", "reason": "unreadable"})
        with Form(tiers, model) as app:
            failed = app.settled(app.start())
            assert app.remove(failed["id"]).status_code == 204
            assert app.get(failed["id"]).status_code == 404

    def test_a_remove_during_the_call_deletes_its_result_at_the_end(
        self, tiers, decode, monkeypatch
    ):
        """A reading that the form removed during its call deletes its row
        before the owner's turn ends, so the owner's next reading starts only
        after the delete, and no reader meets the removed row after it."""
        model = HeldModel(model="held", answer=scripted().answer)
        events: list[str] = []
        turn = image_files._RunningReadings.turn

        @asynccontextmanager
        async def logged_turn(readings, owner_id: str):
            async with turn(readings, owner_id):
                yield
            events.append("turn ended")

        monkeypatch.setattr(image_files._RunningReadings, "turn", logged_turn)
        with Form(tiers, model) as app:
            delete = app.store.remove_direct_reading

            async def logged_delete(*args) -> bool:
                deleted = await delete(*args)
                events.append("row deleted")
                return deleted

            app.store.remove_direct_reading = logged_delete
            started = app.start()
            assert model.started.wait(WAIT_SECONDS), "the call did not start"
            assert app.remove(started).status_code == 204
            assert app.get(started).status_code == 404
            # One owner's readings run one at a time, so the next one ends
            # after the removed one ends.
            following = app.start()
            model.release.set()
            assert app.settled(following)["state"] == "draft"
            assert len(model.requests) == 2
            assert app.held(started) is None
            assert app.get(started).status_code == 404
        assert events == ["row deleted", "turn ended", "turn ended"]

    def test_a_remove_during_the_end_of_a_reading_leaves_no_reading(
        self, tiers, decode
    ):
        """A remove that arrives while the reading keeps its outcome still
        deletes the reading row that the call wrote: a removed image never
        leaves a reading."""
        with Form(tiers) as app:
            ending, release = threading.Event(), threading.Event()
            remove_image = app.store.remove_direct_image
            calls: list[str] = []

            async def held_remove(*args) -> bool:
                calls.append("remove")
                if len(calls) == 1:
                    ending.set()
                    while not release.is_set():
                        await asyncio.sleep(0.01)
                return await remove_image(*args)

            app.store.remove_direct_image = held_remove
            started = app.start()
            assert ending.wait(WAIT_SECONDS), "the reading did not keep its row"
            assert app.remove(started).status_code == 204
            release.set()
            deadline = time.monotonic() + WAIT_SECONDS
            while app.held(started) is not None:
                assert time.monotonic() < deadline, "the reading row stayed"
                time.sleep(0.02)
            assert app.get(started).status_code == 404

    def test_no_route_answers_a_removed_reading_before_its_row_goes(
        self, tiers, decode
    ):
        """After Remove, each route of the form answers the reading as
        missing, also while the task still holds the row that it wrote."""
        model = HeldModel(model="held", answer=scripted().answer)
        with Form(tiers, model) as app:
            deleting, release = threading.Event(), threading.Event()
            delete = app.store.remove_direct_reading

            async def held_delete(*args):
                deleting.set()
                while not release.is_set():
                    await asyncio.sleep(0.01)
                return await delete(*args)

            app.store.remove_direct_reading = held_delete
            started = app.start()
            assert model.started.wait(WAIT_SECONDS), "the call did not start"
            assert app.remove(started).status_code == 204
            model.release.set()
            assert deleting.wait(WAIT_SECONDS), "the task did not delete its row"
            assert app.held(started) is not None, "the row is in the store"
            dfd = {"dfd": app.held(started).dfd.model_dump(mode="json")}
            base = f"/workspace/readings/{started}"
            answers = [
                app.client.get(base).status_code,
                app.client.put(base, json=dfd, headers=SAME_ORIGIN).status_code,
                app.client.post(
                    f"{base}/confirm", json=dfd, headers=SAME_ORIGIN
                ).status_code,
            ]
            release.set()
            assert answers == [404, 404, 404]
            following = app.start()
            assert app.settled(following)["state"] == "draft"
            assert app.held(started) is None

    def test_a_remove_never_deletes_a_reading_of_an_owner_file(self, tiers, decode):
        file = OwnerFile.create_image(
            owner_id=WEB_OWNER,
            name="Kept",
            png=DECODED.png,
            source_size=Size(width=30, height=15),
        )
        app = Form(tiers)
        assert asyncio.run(app.store.add_image(file, DECODED.png, limit=10)) == "added"
        row = reading_row(WEB_OWNER, owner_file_id=file.id)
        asyncio.run(kept_reading(app.store, row))
        with app:
            answer = app.remove(row.id)
            assert (answer.status_code, answer.json()) == (
                404,
                {"message": MISSING_DIAGRAM},
            )
            kept = app.call(app.store.file_readings, file.id, WEB_OWNER)
            assert kept == [row]


def test_a_foreign_an_expired_and_a_missing_reading_get_one_answer(
    tiers, decode, monkeypatch
):
    """A reading of another account, a direct upload's reading past its
    lifetime and an ID with no row get the answer to a missing diagram on
    each route of the form's readings, and a submission refuses each one as
    a missing Owner File. The expired row stays in the store, so the answer
    comes from its lifetime."""

    async def no_sweep(store) -> None:
        """The reading sweep of the app, stopped, so it keeps the expired row."""

    monkeypatch.setattr(store_backends, "expire_readings", no_sweep)
    foreign = reading_row("another-account")
    expired = reading_row(WEB_OWNER, created_at=datetime.now(UTC) - timedelta(hours=25))
    missing = f"reading-{'0' * 32}"

    def expired_is_held(app: Form) -> bool:
        held = app.call(
            app.store.confirmed_reading, expired.id, WEB_OWNER, expired.created_at
        )
        return held == (expired, expired.name)

    with Form(tiers, rows=[foreign, expired]) as app:
        assert expired_is_held(app), "the row is in the store"
        for reading_id in (foreign.id, expired.id, missing):
            base = f"/workspace/readings/{reading_id}"
            requests = [
                ("GET", base, None),
                ("PUT", base, {"dfd": foreign.dfd.model_dump(mode="json")}),
                (
                    "POST",
                    f"{base}/confirm",
                    {"dfd": foreign.dfd.model_dump(mode="json")},
                ),
                ("DELETE", base, None),
            ]
            for method, path, body in requests:
                answer = app.client.request(
                    method, path, json=body, headers=SAME_ORIGIN
                )
                assert (answer.status_code, answer.json()) == (
                    404,
                    {"message": MISSING_DIAGRAM},
                ), (method, path)
            refused = app.analyze(reading_id)
            assert refused.json()["message"] == OWNER_FILE_GONE
        assert expired_is_held(app), "the remove kept the expired row"
        held = app.call(
            app.store.confirmed_reading,
            foreign.id,
            "another-account",
            datetime.now(UTC),
        )
        assert held is not None and held[0] == foreign


def test_repeated_names_get_numbered_labels_in_list_order(tiers, decode):
    """The server labels each diagram from its file name, and numbers a
    repeated name in the order of the list, across Files rows and direct
    rows."""
    file = OwnerFile.create_image(
        owner_id=WEB_OWNER,
        name="net.png",
        png=DECODED.png,
        source_size=Size(width=30, height=15),
    )
    app = Form(tiers)
    assert asyncio.run(app.store.add_image(file, DECODED.png, limit=10)) == "added"
    in_files = reading_row(WEB_OWNER, owner_file_id=file.id)
    asyncio.run(kept_reading(app.store, in_files))
    with app:
        direct = []
        for _ in range(2):
            draft = app.settled(app.start("net.png"))
            assert app.confirm(draft).status_code == 200
            direct.append(draft["id"])
        started = app.analyze(direct[0], in_files.id, direct[1])
        assert started.status_code == 200, started.text
        sources = app.call(app.store.sources, started.json()["run"], WEB_OWNER)
        assert [s.label for s in sources if s.kind == "diagram"] == [
            "net.png",
            "net.png (2)",
            "net.png (3)",
        ]
