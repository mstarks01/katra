"""One account at its limits leaves room for another account.

``tests/test_shared_limit_lints.py`` names each limit that accounts share, and
the test here that covers it.
"""

from __future__ import annotations

import asyncio
import threading

from katra import image_reading, job_answers
from katra.reading_lifecycle import DecodeTurns
from tests.factories import HANG_SECONDS


def test_the_builds_of_one_account_leave_a_thread():
    """An account that asks for more builds than the process has threads holds
    one thread, and the build of another account ends while it is held."""
    release = threading.Event()

    async def scenario():
        threads = int(job_answers._ALL_BUILDS.total_tokens)
        busy = [
            asyncio.create_task(job_answers.built_off_loop("busy", release.wait))
            for _ in range(threads + 1)
        ]
        try:
            async with asyncio.timeout(HANG_SECONDS):
                while not job_answers._ALL_BUILDS.borrowed_tokens:
                    await asyncio.sleep(0)
                return await job_answers.built_off_loop("other", lambda: "built")
        finally:
            release.set()
            await asyncio.gather(*busy)

    assert asyncio.run(scenario()) == "built"


def test_the_decodes_of_one_account_leave_a_thread():
    """An account that sends more images than the process has decode threads
    holds one thread, and the image of another account is decoded meanwhile."""
    release = threading.Event()
    started = threading.Semaphore(0)

    def held(data: bytes):
        started.release()
        release.wait(HANG_SECONDS)
        return data

    async def decoded(turns: DecodeTurns, owner_id: str, decode):
        turn = await turns.take(owner_id)
        assert turn is not None
        return await image_reading.decode_upload(b"", turn=turn, decode=decode)

    async def scenario():
        turns = DecodeTurns(wait_seconds=HANG_SECONDS)
        busy = [
            asyncio.create_task(decoded(turns, "busy", held))
            for _ in range(image_reading.MAX_DECODES + 1)
        ]
        try:
            async with asyncio.timeout(HANG_SECONDS):
                await asyncio.to_thread(started.acquire)
                return await decoded(turns, "other", lambda data: data)
        finally:
            release.set()
            await asyncio.gather(*busy)

    assert asyncio.run(scenario()) == b""
