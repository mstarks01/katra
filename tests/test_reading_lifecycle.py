"""The life of a Reading through :class:`~katra.reading_lifecycle.ReadingLifecycle`
(ADR 0164): the two turns of an owner, the remove of a reading during its
call, and the lifetime of a direct upload.

Each test runs offline, with no HTTP, on the ``memory`` store, the scripted
model of ``tests/test_image_reading.py``, a fake decoder and a fixed clock.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from katra.image_reading import ImageModel
from katra.images import DecodedImage, ImageRefusal
from katra.reading_lifecycle import (
    DecodeTurns,
    ImageSettings,
    ImageStatus,
    ReadingLifecycle,
)
from katra.readings import (
    DIRECT_READING_LIFETIME,
    DirectImage,
    ReadingRefusal,
    ReadingRow,
)
from tests.factories import WEB_OWNER, memory_store, seed_account
from tests.test_image_reading import (
    BUDGET,
    DECODED,
    SAMPLING,
    SELECTION,
    Decodes,
    HeldModel,
    scripted,
)

#: How long a test waits for a reading or a decode.
WAIT_SECONDS = 5.0
#: The wait for a decode turn in a test that meets the busy refusal.
SHORT_WAIT = 0.05


class Clock:
    """A fixed clock that a test moves on."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 11, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def image_settings(model=None) -> ImageSettings:
    """The settings of a reading by ``model``, the scripted model by
    default."""
    reader = ImageModel(
        model=scripted() if model is None else model,
        selection=SELECTION,
        sampling=SAMPLING,
    )
    return ImageSettings(reader, BUDGET)


async def lifecycle(
    model=None,
    decoder=None,
    *,
    wait_seconds: float = 30.0,
    clock=None,
    settings: Callable[[], ImageSettings | ReadingRefusal] | None = None,
) -> ReadingLifecycle:
    """A lifecycle over a new store with the web owner's account."""
    store = memory_store()
    await seed_account(store, WEB_OWNER)
    fixed = image_settings(model)
    return ReadingLifecycle(
        store,
        (lambda: fixed) if settings is None else settings,
        Decodes() if decoder is None else decoder,
        Clock() if clock is None else clock,
        DecodeTurns(wait_seconds),
    )


async def upload(
    readings: ReadingLifecycle, data: bytes = b"an image", *, limit: int = 10
) -> str:
    """Upload an image of the form, and give its reading ID."""
    added = await readings.add_form_image(WEB_OWNER, "net.png", data, limit=limit)
    assert isinstance(added, DirectImage), added
    return added.id


async def settled(
    readings: ReadingLifecycle, reading_id: str
) -> ReadingRow | ImageStatus | None:
    """The status of a direct upload once its reading ends."""
    async with asyncio.timeout(WAIT_SECONDS):
        while True:
            status = await readings.direct_status(reading_id, WEB_OWNER)
            if status != ImageStatus("reading", None):
                return status
            await asyncio.sleep(0.01)


async def until(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, WAIT_SECONDS), "no event came"


class TestTheQueueOfReadings:
    def test_two_starts_of_one_owner_read_one_at_a_time_in_order(self):
        """The second reading of an owner waits for the end of the first,
        and the readings write their rows in the order of their starts."""
        model = HeldModel(model="held", answer=scripted().answer)
        decoder = Decodes()

        async def scenario():
            readings = await lifecycle(model, decoder)
            kept: list[str] = []
            add_reading = readings.store.add_reading

            async def logged(row: ReadingRow) -> None:
                kept.append(row.id)
                await add_reading(row)

            readings.store.add_reading = logged
            first, second = await upload(readings), await upload(readings)
            assert await readings.start_direct(first, WEB_OWNER, "first")
            assert await readings.start_direct(second, WEB_OWNER, "first")
            await until(model.started)
            await asyncio.sleep(0.05)
            waiting = await readings.direct_status(second, WEB_OWNER)
            # Two uploads decoded; one reading decoded the stored PNG.
            decodes = decoder.count(DECODED.png)
            model.release.set()
            ends = [await settled(readings, each) for each in (first, second)]
            return waiting, decodes, ends, kept, [first, second]

        waiting, decodes, ends, kept, started = asyncio.run(scenario())
        assert waiting == ImageStatus("reading", None)
        assert decodes == 1
        assert [end.state for end in ends] == ["draft", "draft"]
        assert kept == started

    def test_a_second_start_of_a_running_reading_reads_nothing(self):
        model = HeldModel(model="held", answer=scripted().answer)

        async def scenario():
            readings = await lifecycle(model)
            reading_id = await upload(readings)
            first = await readings.start_direct(reading_id, WEB_OWNER, "first")
            again = await readings.start_direct(reading_id, WEB_OWNER, "retry")
            model.release.set()
            await settled(readings, reading_id)
            return first, again

        assert asyncio.run(scenario()) == (True, False)
        assert len(model.requests) == 1

    def test_a_remove_during_a_read_deletes_its_row_before_the_next_reading(self):
        """The form removes a reading during its call: the reading answers
        as missing at once, and its run deletes the row that it wrote before
        the owner's next reading decodes."""
        model = HeldModel(model="held", answer=scripted().answer)
        events: list[str] = []

        class Logged(Decodes):
            def __call__(self, data: bytes) -> DecodedImage | ImageRefusal:
                events.append("decode")
                return super().__call__(data)

        async def scenario():
            readings = await lifecycle(model, Logged())
            delete = readings.store.remove_direct_reading

            async def logged_delete(*args) -> bool:
                deleted = await delete(*args)
                events.append("row deleted")
                return deleted

            readings.store.remove_direct_reading = logged_delete
            removed, following = await upload(readings), await upload(readings)
            events.clear()
            assert await readings.start_direct(removed, WEB_OWNER, "first")
            await until(model.started)
            assert await readings.remove_direct(removed, WEB_OWNER)
            gone = await readings.direct_status(removed, WEB_OWNER)
            held = await readings.holds_direct(removed, WEB_OWNER)
            assert await readings.start_direct(following, WEB_OWNER, "first")
            model.release.set()
            end = await settled(readings, following)
            row = await readings.store.direct_reading(
                removed, WEB_OWNER, readings.now()
            )
            return gone, held, end, row

        gone, held, end, row = asyncio.run(scenario())
        assert (gone, held, row) == (None, False, None)
        assert isinstance(end, ReadingRow)
        assert events == ["decode", "row deleted", "decode"]


async def until_queued(readings: ReadingLifecycle, count: int) -> None:
    """Wait until ``count`` decodes of the owner hold or wait for the turn."""
    async with asyncio.timeout(WAIT_SECONDS):
        while readings.turns._turns.get(WEB_OWNER, (None, 0))[1] < count:
            await asyncio.sleep(0.001)


class TestTheDecodeTurn:
    def test_the_waiters_decode_in_the_order_of_arrival(self):
        """A decode of an owner waits while another one runs, and starts when
        it ends; the waiters go in the order of arrival."""
        decoder = Decodes(held=b"first")

        async def scenario():
            readings = await lifecycle(decoder=decoder)
            tasks = [asyncio.create_task(upload(readings, b"first"))]
            await until(decoder.started)
            for count, data in enumerate((b"second", b"third"), start=2):
                tasks.append(asyncio.create_task(upload(readings, data)))
                await until_queued(readings, count)
            decoder.release.set()
            return await asyncio.gather(*tasks)

        added = asyncio.run(scenario())
        assert len(set(added)) == 3
        assert decoder == [b"first", b"second", b"third"]

    def test_a_decode_past_the_wait_gets_the_busy_refusal(self):
        decoder = Decodes(held=b"first")

        async def scenario():
            readings = await lifecycle(decoder=decoder, wait_seconds=SHORT_WAIT)
            first = asyncio.create_task(upload(readings, b"first"))
            await until(decoder.started)
            busy = await readings.add_form_image(
                WEB_OWNER, "net.png", b"second", limit=10
            )
            decoder.release.set()
            await first
            return busy

        busy = asyncio.run(scenario())
        assert busy == ReadingRefusal(
            "An image of yours is in the decode. Wait for it, then send the next one.",
            "busy",
        )
        assert decoder == [b"first"]

    def test_a_reading_waits_while_an_upload_of_its_owner_decodes(self):
        """A reading that starts while an upload of the same owner decodes
        waits for the decode, and ends in a draft, not in a failure."""
        decoder = Decodes(held=b"slow")

        async def scenario():
            readings = await lifecycle(decoder=decoder)
            reading_id = await upload(readings)
            slow = asyncio.create_task(upload(readings, b"slow"))
            await until(decoder.started)
            assert await readings.start_direct(reading_id, WEB_OWNER, "first")
            await asyncio.sleep(0.05)
            decoder.release.set()
            await slow
            return await settled(readings, reading_id)

        end = asyncio.run(scenario())
        assert isinstance(end, ReadingRow)
        assert end.state == "draft"

    def test_a_cancelled_upload_holds_the_turn_until_its_decode_ends(self):
        """A cancelled request does not stop its decode thread, so the turn
        ends with the thread."""
        decoder = Decodes(held=b"first")

        async def scenario():
            readings = await lifecycle(decoder=decoder, wait_seconds=SHORT_WAIT)
            first = asyncio.create_task(upload(readings, b"first"))
            await until(decoder.started)
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            during = await readings.add_form_image(
                WEB_OWNER, "net.png", b"second", limit=10
            )
            decoder.release.set()
            async with asyncio.timeout(WAIT_SECONDS):
                while (turn := await readings.turns.take(WEB_OWNER)) is None:
                    pass
            turn.release()
            after = await readings.add_form_image(
                WEB_OWNER, "net.png", b"third", limit=10
            )
            return during, after

        during, after = asyncio.run(scenario())
        assert isinstance(during, ReadingRefusal)
        assert during.cause == "busy"
        assert isinstance(after, DirectImage)

    def test_a_reading_removed_during_its_wait_spends_nothing(self):
        """The checks before the turn run again after a wait, so a reading
        that the form removed while it waited makes no decode and no model
        call. The next reading of the owner runs after it, in the queue."""
        decoder = Decodes(held=b"slow")
        model = scripted()

        async def scenario():
            readings = await lifecycle(model, decoder)
            removed = await upload(readings)
            slow = asyncio.create_task(upload(readings, b"slow"))
            await until(decoder.started)
            assert await readings.start_direct(removed, WEB_OWNER, "first")
            await asyncio.sleep(0.05)
            assert await readings.remove_direct(removed, WEB_OWNER)
            decoder.release.set()
            await slow
            following = await upload(readings, b"after")
            assert await readings.start_direct(following, WEB_OWNER, "first")
            return await settled(readings, following)

        end = asyncio.run(scenario())
        assert isinstance(end, ReadingRow)
        assert len(model.requests) == 1
        assert decoder == [b"an image", b"slow", b"after", DECODED.png]

    def test_a_check_after_a_wait_past_the_limit_comes_before_busy(self):
        """A reading whose wait ends past the limit runs its checks again,
        so images turned off during the wait fail it with the cause
        ``off``, not ``busy``."""
        decoder = Decodes(held=b"slow")
        settings: list[ImageSettings | ReadingRefusal] = [image_settings()]
        off = ReadingRefusal("The service reads no image.", "off")

        async def scenario():
            readings = await lifecycle(
                decoder=decoder, wait_seconds=0.5, settings=lambda: settings[0]
            )
            reading_id = await upload(readings)
            slow = asyncio.create_task(upload(readings, b"slow"))
            await until(decoder.started)
            assert await readings.start_direct(reading_id, WEB_OWNER, "first")
            await asyncio.sleep(0.2)
            settings[0] = off
            end = await settled(readings, reading_id)
            settings[0] = image_settings()
            decoder.release.set()
            await slow
            return end

        assert asyncio.run(scenario()) == ImageStatus("failed", off)


def test_a_fault_of_a_keep_still_runs_the_next_reading_of_the_owner():
    """Where the store cannot keep the outcome of a reading, the next
    reading in the owner's queue still runs."""
    model = HeldModel(model="held", answer=scripted({"outcome": "no_dfd"}).answer)

    async def scenario():
        readings = await lifecycle(model)
        store = readings.store

        async def down(*args) -> None:
            raise RuntimeError("the store is down")

        first, second = await upload(readings), await upload(readings)
        store.fail_direct_image = down
        assert await readings.start_direct(first, WEB_OWNER, "first")
        assert await readings.start_direct(second, WEB_OWNER, "first")
        model.release.set()
        return [await settled(readings, each) for each in (first, second)]

    ends = asyncio.run(scenario())
    assert len(model.requests) == 2
    assert ends == [ImageStatus("unread", None), ImageStatus("unread", None)]


def test_the_clock_of_the_lifecycle_dates_the_reading_row():
    """The clock of the lifecycle dates the row that a reading writes."""
    clock = Clock()
    clock.now = datetime(2001, 2, 3, 4, 5, tzinfo=UTC)

    async def scenario():
        readings = await lifecycle(clock=clock)
        reading_id = await upload(readings)
        assert await readings.start_direct(reading_id, WEB_OWNER, "first")
        return await settled(readings, reading_id)

    end = asyncio.run(scenario())
    assert isinstance(end, ReadingRow)
    assert end.created_at == clock.now


def test_a_failure_past_the_lifetime_frees_its_place():
    """A failure holds the place of its upload until Remove or the lifetime
    of a reading, so an owner whose failures are old can upload again."""
    clock = Clock()
    model = scripted({"outcome": "no_dfd", "reason": "unreadable"})

    async def scenario():
        readings = await lifecycle(model, clock=clock)
        for _ in range(2):
            reading_id = await upload(readings, limit=2)
            assert await readings.start_direct(reading_id, WEB_OWNER, "first")
            failed = await settled(readings, reading_id)
            assert isinstance(failed, ImageStatus) and failed.state == "failed"
        full = await readings.add_form_image(WEB_OWNER, "net.png", b"x", limit=2)
        clock.now += DIRECT_READING_LIFETIME
        later = await readings.add_form_image(WEB_OWNER, "net.png", b"x", limit=2)
        return full, later

    full, later = asyncio.run(scenario())
    assert full == "over_limit"
    assert isinstance(later, DirectImage)
