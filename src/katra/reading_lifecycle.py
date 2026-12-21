"""The life of a **Reading** (ADRs 0162, 0164): the upload of a diagram
image, the start and the run of its reading, its confirm and its remove,
for an Owner File and for a direct upload of the analysis form, and the
turns of an owner.

An upload decodes the image at once, so a bad file fails at upload, and
makes no model call. A Files upload keeps the decoded PNG as an Owner File.
A direct upload keeps no file: the store keeps its decoded PNG as an object
under a new reading ID, until the reading writes its row or one day passes.
The store also keeps the failure of each last reading, so a restart keeps the
state of each image.

The model reads an image only on a start, where the one start rule
(:func:`starts`) reads from the image's state. Each reading runs on the loop
of the process, and a caller asks for its state. A reading of a file
(:meth:`ReadingLifecycle.start_file`) is known by the file's ID, and a
reading of a direct upload (:meth:`ReadingLifecycle.start_direct`) by its
reading ID. Each method reads the store under the caller's owner, so another
owner's file or reading reads as a missing one.

Three rules order the work of one owner, and this module holds each:

- **The upload slot** (:class:`UploadSlots`). An owner sends one image body
  at a time. The route takes the slot before it reads the body, and gives it
  back when the upload ends. A second upload of the owner gets the refusal
  of the cause ``busy`` at once, and the app does not read its body. So the
  process holds at most one image body of each owner, while it reads, decodes
  or waits for the decode turn.
- **The decode turn** (:class:`DecodeTurns`). An owner decodes one image at
  a time, so one Account cannot hold every place of the decoder pool. An
  upload and a reading take the turn before the decode. The turn ends when
  the decode thread ends, and not when the request ends, because a cancelled
  request does not stop its thread. A second decode of the owner waits for
  the turn, in the order of arrival, for at most :data:`BUSY_WAIT_SECONDS`,
  and then gets the refusal of the cause ``busy``. The checks before the
  turn run again after a wait, so a wait spends nothing.
- **The queue of readings.** One owner's readings run one at a time, in the
  order of their starts, each to the end of its outcome. A reading that the
  form removed during its call deletes its row before the owner's next
  reading starts (ADR 0164). No method answers a direct upload's reading
  while it runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, TypeVar

import anyio

from katra.budgets import BudgetPolicy
from katra.image_reading import (
    Decoder,
    ImageModel,
    ImageReaderMissing,
    decode_upload,
    read_image,
    reading_refusal,
    reading_tokens,
)
from katra.images import DECODE_TIMEOUT_SECONDS, DecodedImage, Size, sent_bound
from katra.jobs import WorkStore, object_digest
from katra.owner_files import FILE_GONE, OwnerFile
from katra.readings import (
    DirectImage,
    ReadingRefusal,
    ReadingRow,
    TypedDfd,
    is_reading_id,
    new_reading_id,
)

__all__ = [
    "BUSY_WAIT_SECONDS",
    "NO_DECODER",
    "START_READS",
    "UPLOAD_BUSY",
    "DecodeTurn",
    "DecodeTurns",
    "FileStatus",
    "ImageSettings",
    "ImageState",
    "ImageStatus",
    "ReadingLifecycle",
    "StartKind",
    "UploadSlots",
    "read_again_kind",
    "starts",
    "stored_state",
]

logger = logging.getLogger(__name__)

#: How long a decode waits for the decode turn of its owner: half again the
#: longest decode. A decode that waits in the queue of the decoder pool first
#: can hold the turn longer; the waiter then gets the busy refusal.
BUSY_WAIT_SECONDS = 1.5 * DECODE_TIMEOUT_SECONDS

#: The refusal of a decode that waited for the turn of its owner past
#: :data:`BUSY_WAIT_SECONDS`.
_BUSY = ReadingRefusal(
    "An image of yours is in the decode. Wait for it, then send the next one.",
    "busy",
)

#: The refusal of an image upload while another upload of its owner runs.
UPLOAD_BUSY = ReadingRefusal(
    "An image of yours is on its way to the service. Wait for it, then send"
    " the next one.",
    "busy",
)

#: The answer where the decoder cannot run. The log holds the fault.
NO_DECODER = "The service cannot read images now. Ask the operator."

#: The failure of a reading that failed with no refusal. The log holds the
#: type of the fault.
_READING_FAULT = ReadingRefusal(
    "The service could not read the image. Try again.", "fault"
)

#: The state of a stored diagram image (ADR 0164): ``unread`` where no
#: reading ran, ``reading`` while its call runs or waits for its turn,
#: ``failed`` where the last reading wrote no row, and ``read`` where the
#: store holds its reading row. The store holds each state but ``reading``,
#: so a restart keeps it.
ImageState = Literal["unread", "reading", "failed", "read"]
#: What a start asks for: the first reading of an image, a reading after a
#: failure ("Read again" of a failed image), or a new draft beside the
#: reading that an Owner File holds ("Read again" of a read file).
StartKind = Literal["first", "retry", "again"]

#: The states of an image that each kind of start reads from. No other
#: state starts a model call, so a second start, a reload of a page and a
#: reading that runs never read again, and only "Read again" reads a failed
#: image again. :func:`starts` is its one reader.
START_READS: dict[StartKind, frozenset[ImageState]] = {
    "first": frozenset({"unread"}),
    "retry": frozenset({"unread", "failed"}),
    "again": frozenset({"unread", "failed", "read"}),
}


def starts(kind: StartKind, state: ImageState, failure: ReadingRefusal | None) -> bool:
    """**The one start rule** of a reading: whether a start of ``kind``
    reads an image in ``state`` whose last reading failed with ``failure``.
    A failed image, which holds no reading, reads again only where its
    failure can give another outcome
    (:attr:`~katra.readings.ReadingRefusal.retry`), so a second model call
    never repeats a known outcome. A file that holds a reading reads again
    whatever the failure of its last "Read again": the model already found a
    DFD in the image."""
    if state not in START_READS[kind]:
        return False
    return state != "failed" or (failure is not None and failure.retry)


def read_again_kind(state: ImageState) -> StartKind:
    """The start that "Read again" of a Files image in ``state`` sends: a new
    draft beside the reading of a read file, else a retry."""
    return "again" if state == "read" else "retry"


def stored_state(failure: ReadingRefusal | None, *, read: bool) -> ImageState:
    """The state of an image whose reading does not run: ``read`` where the
    store holds a reading row of it, else ``failed`` where it holds the
    failure of its last reading, else ``unread``."""
    if read:
        return "read"
    return "unread" if failure is None else "failed"


@dataclass(frozen=True)
class ImageSettings:
    """What a reading runs on now: the model of ``read_image`` and the token
    budget of the Deployment."""

    reader: ImageModel
    budget: BudgetPolicy


@dataclass(frozen=True)
class ImageStatus:
    """The state of an image that holds no reading row, and the failure of
    its last reading."""

    state: ImageState
    failure: ReadingRefusal | None


@dataclass(frozen=True)
class FileStatus:
    """The state of an image file's reading, the failure of its last
    reading, and its reading rows: none, or its confirmed reading and its
    draft."""

    state: ImageState
    failure: ReadingRefusal | None
    rows: list[ReadingRow]


class DecodeTurn:
    """The decode turn of one owner, held. :meth:`release` gives it back,
    and a second release does nothing."""

    def __init__(
        self,
        lock: asyncio.Lock,
        leave: Callable[[], None],
        *,
        waited: bool,
    ) -> None:
        self._lock = lock
        self._leave = leave
        self._loop = asyncio.get_running_loop()
        self._held = True
        #: Whether the take waited for another decode of the owner.
        self.waited = waited

    def release(self) -> None:
        """Give the turn back, on the loop of its take."""
        if self._held:
            self._held = False
            self._lock.release()
            self._leave()

    def release_from_thread(self) -> None:
        """Give the turn back from the decode thread. A loop that closed
        holds no waiter."""
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self.release)


class DecodeTurns:
    """The decode turn of each owner: one decode of an owner at a time, and
    the waiters in the order of arrival."""

    def __init__(self, wait_seconds: float = BUSY_WAIT_SECONDS) -> None:
        self._wait_seconds = wait_seconds
        #: The lock of each owner with a decode, and how many hold or wait.
        self._turns: dict[str, tuple[asyncio.Lock, int]] = {}

    async def take(self, owner_id: str) -> DecodeTurn | None:
        """The decode turn of ``owner_id``, or ``None`` where another decode
        of the owner holds it past the wait."""
        lock, users = self._turns.get(owner_id, (asyncio.Lock(), 0))
        self._turns[owner_id] = (lock, users + 1)
        try:
            async with asyncio.timeout(self._wait_seconds):
                await lock.acquire()
        except TimeoutError:
            self._leave(owner_id)
            return None
        except BaseException:
            self._leave(owner_id)
            raise
        return DecodeTurn(lock, lambda: self._leave(owner_id), waited=users > 0)

    def _leave(self, owner_id: str) -> None:
        lock, users = self._turns[owner_id]
        if users == 1:
            del self._turns[owner_id]
        else:
            self._turns[owner_id] = (lock, users - 1)


class UploadSlots:
    """The upload slot of each owner: one image body of an owner in the
    process at a time."""

    def __init__(self) -> None:
        self._owners: set[str] = set()

    @contextlib.contextmanager
    def hold(self, owner_id: str) -> Iterator[ReadingRefusal | None]:
        """Hold the slot of ``owner_id`` for the block, and give ``None``; or
        give :data:`UPLOAD_BUSY` where another upload of the owner holds it.
        The block reads no body after the refusal."""
        if owner_id in self._owners:
            yield UPLOAD_BUSY
            return
        self._owners.add(owner_id)
        try:
            yield None
        finally:
            self._owners.discard(owner_id)


@dataclass(frozen=True)
class _ReadTarget:
    """What one reading reads: the stored PNG, the size of its upload, the
    ID of the new row, and the Owner File or the image name that it names."""

    reading_id: str
    png: bytes
    source_size: Size
    owner_file_id: str | None
    name: str | None


@dataclass
class _Running:
    """A reading whose call runs or waits for its turn."""

    owner_id: str
    kind: StartKind
    #: Whether the image is an Owner File, not a direct upload.
    file: bool
    #: Whether the form removed the image during its call.
    removed: bool = False


_Decoded = TypeVar("_Decoded")
_Stop = TypeVar("_Stop")


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ReadingLifecycle:
    """The readings of one process over ``store``. ``settings`` gives the
    model and the budget of a reading now, or the refusal of the cause
    ``off`` where the service reads no image. ``decode`` decodes an image in
    the sandbox. ``now`` dates each direct image, each reading row and each
    check of a lifetime. A process holds its own running readings, as it
    holds the jobs that it runs; the store holds the image and the outcome
    of each reading."""

    store: WorkStore
    settings: Callable[[], ImageSettings | ReadingRefusal]
    decode: Decoder
    now: Callable[[], datetime] = _utc_now
    turns: DecodeTurns = field(default_factory=DecodeTurns)
    uploads: UploadSlots = field(default_factory=UploadSlots)
    _running: dict[str, _Running] = field(default_factory=dict)
    _queues: dict[str, deque[str]] = field(default_factory=dict)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    # -- The uploads.

    async def add_file_image(
        self, owner_id: str, name: str, data: bytes, *, limit: int
    ) -> OwnerFile | ReadingRefusal | Literal["name_in_use", "over_limit"]:
        """Keep the uploaded image ``data`` as an image Owner File of
        ``owner_id``, as its decoded PNG, and give the file. Else the refusal
        of the decode, or the store's answer of a name in use or a count
        over ``limit``. Raises :class:`ImageReaderMissing` where the decoder
        cannot run."""
        decoded = await self._decoded_upload(owner_id, data)
        if isinstance(decoded, ReadingRefusal):
            return decoded
        file = OwnerFile.create_image(
            owner_id=owner_id,
            name=name,
            png=decoded.png,
            source_size=decoded.source_size,
        )
        match await self.store.add_image(file, decoded.png, limit=limit):
            case "added":
                return file
            case "name_in_use" | "over_limit" as refused:
                return refused

    async def add_form_image(
        self, owner_id: str, name: str, data: bytes, *, limit: int
    ) -> DirectImage | ReadingRefusal | Literal["over_limit"]:
        """Keep the image ``data`` that the analysis form uploads, decoded,
        under a new reading ID, and give it: its PNG goes to the object
        store, and its row lasts one day. Else the refusal of the decode, or
        ``over_limit`` where the owner holds ``limit`` direct images. Raises
        :class:`ImageReaderMissing` where the decoder cannot run."""
        decoded = await self._decoded_upload(owner_id, data)
        if isinstance(decoded, ReadingRefusal):
            return decoded
        image = DirectImage(
            id=new_reading_id(),
            owner_id=owner_id,
            name=name,
            sha256=object_digest(decoded.png),
            source_size=decoded.source_size,
            created_at=self.now(),
            failure=None,
        )
        match await self.store.add_direct_image(image, decoded.png, limit=limit):
            case "added":
                return image
            case "over_limit" as refused:
                return refused

    async def _decoded_upload(
        self, owner_id: str, data: bytes
    ) -> DecodedImage | ReadingRefusal:
        """The decoded PNG of an upload, or its refusal. The decode makes no
        model call; an account whose window does not take a reading decodes
        nothing. The upload reads the settings once, and checks the token
        window again after a wait."""
        settings = self.settings()
        if isinstance(settings, ReadingRefusal):
            return settings

        async def ready() -> ImageSettings | ReadingRefusal:
            refusal = await reading_refusal(
                owner_id,
                reader=settings.reader,
                store=self.store,
                budget=settings.budget,
            )
            return settings if refusal is None else refusal

        async def decoded(
            _: ImageSettings, turn: DecodeTurn
        ) -> DecodedImage | ReadingRefusal:
            return await decode_upload(data, turn=turn, decode=self.decode)

        return await self._in_turn(owner_id, ready, decoded)

    async def _in_turn(
        self,
        owner_id: str,
        ready: Callable[[], Awaitable[ImageSettings | _Stop]],
        decode: Callable[[ImageSettings, DecodeTurn], Awaitable[_Decoded]],
    ) -> _Decoded | _Stop | ReadingRefusal:
        """The outcome of ``decode`` in the decode turn of ``owner_id``.
        ``ready()`` gives the settings of the decode, or the outcome that
        stops it: a refusal, or ``None`` for a decode that is no longer asked
        for. It runs before the turn, and again after a wait for another
        decode, also a wait that ends in the busy refusal. So a refusal of a
        check comes before the busy refusal, and a wait spends nothing.
        ``decode`` owns the turn and gives it back."""
        go = await ready()
        if not isinstance(go, ImageSettings):
            return go
        turn = await self.turns.take(owner_id)
        if turn is None:
            go = await ready()
            return _BUSY if isinstance(go, ImageSettings) else go
        try:
            if turn.waited:
                go = await ready()
                if not isinstance(go, ImageSettings):
                    turn.release()
                    return go
        except BaseException:
            turn.release()
            raise
        return await decode(go, turn)

    # -- The state of an image.

    def _of(self, key: str, owner_id: str) -> _Running | None:
        """The running reading of ``key`` of ``owner_id``, or ``None``:
        another owner's reading reads as a missing one. A removed entry is
        given, so that each caller answers it as missing."""
        entry = self._running.get(key)
        if entry is None or entry.owner_id != owner_id:
            return None
        return entry

    async def _stored_file_status(self, file_id: str, owner_id: str) -> FileStatus:
        """The stored state of an image file (:func:`stored_state`), the
        failure of its last reading, and its reading rows."""
        rows = await self.store.file_readings(file_id, owner_id)
        failure = await self.store.file_read_failure(file_id, owner_id)
        return FileStatus(stored_state(failure, read=bool(rows)), failure, rows)

    async def file_status(self, file_id: str, owner_id: str) -> FileStatus:
        """The status of the reading of the image file ``file_id``."""
        # The running reading first: a reading keeps its outcome in the
        # store before its entry ends, so a read of the store after the check
        # never misses that outcome.
        running = self._of(file_id, owner_id) is not None
        status = await self._stored_file_status(file_id, owner_id)
        if running:
            return FileStatus("reading", status.failure, status.rows)
        return status

    async def direct_status(
        self, reading_id: str, owner_id: str
    ) -> ReadingRow | ImageStatus | None:
        """The reading row of a direct upload, or its state with the failure
        of its last reading, or ``None`` for a missing one: removed,
        expired, another account's, or a reading of a file."""
        if not is_reading_id(reading_id):
            return None
        entry = self._of(reading_id, owner_id)
        if entry is not None:
            return None if entry.removed else ImageStatus("reading", None)
        now = self.now()
        row = await self.store.direct_reading(reading_id, owner_id, now)
        if row is not None:
            return row
        image = await self.store.direct_image(reading_id, owner_id, now)
        if image is None:
            return None
        return ImageStatus(stored_state(image.failure, read=False), image.failure)

    # -- The starts.

    async def start_file(
        self, file_id: str, owner_id: str, kind: StartKind
    ) -> tuple[bool, FileStatus]:
        """Start a reading of the image file ``file_id`` where the start rule
        reads from its state. Gives whether it started, and the status that
        the rule read."""
        status = await self.file_status(file_id, owner_id)
        return self._start(file_id, owner_id, kind, status), status

    async def start_direct(
        self, reading_id: str, owner_id: str, kind: StartKind
    ) -> bool:
        """Start the reading of a direct upload where the start rule reads
        from its state. Gives whether it started."""
        status = await self.direct_status(reading_id, owner_id)
        if not isinstance(status, ImageStatus):
            return False
        return self._start(reading_id, owner_id, kind, status)

    def _start(
        self,
        key: str,
        owner_id: str,
        kind: StartKind,
        status: ImageStatus | FileStatus,
    ) -> bool:
        """Queue the reading of ``key`` where no reading of it runs and the
        start rule reads from ``status``. The check and the queue run with no
        ``await`` between them, so two starts never both pass. The run checks
        the stored state again, so a start that races the end of a reading
        spends nothing."""
        if self._of(key, owner_id) is not None or not starts(
            kind, status.state, status.failure
        ):
            return False
        self._running[key] = _Running(
            owner_id=owner_id, kind=kind, file=not is_reading_id(key)
        )
        queue = self._queues.get(owner_id)
        if queue is not None:
            queue.append(key)
            return True
        self._queues[owner_id] = deque([key])
        task = asyncio.get_running_loop().create_task(self._drain(owner_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _drain(self, owner_id: str) -> None:
        """Run the queued readings of ``owner_id``, one at a time, in the
        order of their starts. A reading's entry ends at the end of its run,
        with no ``await`` before the next run starts."""
        queue = self._queues[owner_id]
        try:
            while queue:
                try:
                    await self._run(queue[0])
                except Exception as exc:  # noqa: BLE001 -- no request waits
                    # The keep of the fault failed too; the next reading of
                    # the owner still runs.
                    logger.error(
                        "the keep of a reading failed (%s)", type(exc).__name__
                    )
                queue.popleft()
        finally:
            # A cancel ends each queued entry too.
            for key in queue:
                self._running.pop(key, None)
            del self._queues[owner_id]

    async def _run(self, key: str) -> None:
        """Read the image ``key``: a direct upload's reading ID, or an Owner
        File's ID. The store keeps the outcome: the row, or the failure. A
        reading that the form removed during its call deletes any row that
        it wrote before its run ends. Where that delete fails, the row stays
        until the sweep of its lifetime."""
        entry = self._running[key]
        try:
            try:
                outcome = await self._read(entry, key)
                await self._keep(entry, key, outcome)
            except Exception as exc:  # noqa: BLE001 -- no request waits
                logger.error("a reading failed (%s)", type(exc).__name__)
                await self._keep(entry, key, _READING_FAULT)
        finally:
            # A cancel, or a fault of the call, still ends the entry. The last
            # check of ``removed`` in _keep and this delete run with no await
            # between them, so a remove during the run sees the entry, and the
            # run deletes the row it wrote.
            del self._running[key]

    async def _keep(
        self,
        entry: _Running,
        key: str,
        outcome: ReadingRow | ReadingRefusal | None,
    ) -> None:
        """Keep the outcome of the reading of ``key`` in the store: the
        failure of its image, or the end of its stored image once its row is
        kept. A remove of the image can arrive during each write, so the
        last step checks ``removed`` again and deletes the row of a removed
        image. Each write runs to its end on a cancel too."""
        owner_id = entry.owner_id
        with anyio.CancelScope(shield=True):
            if entry.file:
                await self.store.set_file_read_failure(
                    key,
                    owner_id,
                    outcome if isinstance(outcome, ReadingRefusal) else None,
                )
            elif isinstance(outcome, ReadingRefusal) and not entry.removed:
                await self.store.fail_direct_image(key, owner_id, outcome)
            elif isinstance(outcome, ReadingRow):
                if not entry.removed:
                    await self.store.remove_direct_image(key, owner_id)
                if entry.removed:
                    await self._delete_removed(key, owner_id)

    async def _delete_removed(self, reading_id: str, owner_id: str) -> None:
        """Delete the row of a reading that the form removed during its call.
        Where the delete fails, the row stays until the sweep of its
        lifetime."""
        try:
            await self.store.remove_direct_reading(reading_id, owner_id, self.now())
        except Exception as exc:  # noqa: BLE001 -- no request waits
            logger.error(
                "the delete of a removed reading failed (%s)", type(exc).__name__
            )

    async def _target(
        self, key: str, entry: _Running
    ) -> _ReadTarget | ReadingRefusal | None:
        """What the reading of ``key`` reads, in its turn. ``None`` where the
        start rule no longer reads from the stored state, or the image is
        gone: a reading of the image ended between the start and the run,
        or the form removed it. The refusal of a file that is gone."""
        owner_id, kind = entry.owner_id, entry.kind
        if entry.file:
            status = await self._stored_file_status(key, owner_id)
            if not starts(kind, status.state, status.failure):
                return None
            found = await self.store.file_png(key, owner_id)
            if found is None:
                return ReadingRefusal(FILE_GONE, "file")
            owner_file, png = found
            if owner_file.source_size is None:
                raise ValueError(
                    f"the image file {owner_file.id} holds no size of its upload"
                )
            return _ReadTarget(
                reading_id=new_reading_id(),
                png=png,
                source_size=owner_file.source_size,
                owner_file_id=owner_file.id,
                name=None,
            )
        now = self.now()
        held = await self.store.direct_image_png(key, owner_id, now)
        read = await self.store.direct_reading(key, owner_id, now) is not None
        if held is None or not starts(
            kind, stored_state(held[0].failure, read=read), held[0].failure
        ):
            return None
        image, png = held
        return _ReadTarget(
            reading_id=key,
            png=png,
            source_size=image.source_size,
            owner_file_id=None,
            name=image.name,
        )

    async def _read(
        self, entry: _Running, key: str
    ) -> ReadingRow | ReadingRefusal | None:
        """The row of the reading of ``key`` in its run, or the refusal of
        its failure. ``None`` for a reading that spends nothing: the form
        removed it, or its image holds a reading now."""
        target = await self._target(key, entry)
        if not isinstance(target, _ReadTarget):
            return target

        async def ready() -> ImageSettings | ReadingRefusal | None:
            if entry.removed:
                return None
            settings = self.settings()
            if isinstance(settings, ReadingRefusal):
                return settings
            tokens = reading_tokens(settings.reader, sent_bound(target.png))
            return tokens if isinstance(tokens, ReadingRefusal) else settings

        async def read(
            settings: ImageSettings, turn: DecodeTurn
        ) -> ReadingRow | ReadingRefusal:
            return await read_image(
                target.png,
                reading_id=target.reading_id,
                owner_id=entry.owner_id,
                owner_file_id=target.owner_file_id,
                name=target.name,
                reader=settings.reader,
                store=self.store,
                budget=settings.budget,
                source_size=target.source_size,
                turn=turn,
                decode=self.decode,
                now=self.now,
            )

        try:
            return await self._in_turn(entry.owner_id, ready, read)
        except ImageReaderMissing:
            # image_reading logged the fault, quoted as one value.
            return ReadingRefusal(NO_DECODER, "off")

    # -- The confirms and the removes.

    async def holds_direct(self, reading_id: str, owner_id: str) -> bool:
        """Whether the owner holds the reading row of the direct upload
        ``reading_id``: not while its reading runs, and not after the form
        removed it during the call. It does not ask the store then."""
        if not is_reading_id(reading_id) or self._of(reading_id, owner_id):
            return False
        row = await self.store.direct_reading(reading_id, owner_id, self.now())
        return row is not None

    async def confirm(
        self,
        reading_id: str,
        file_id: str | None,
        owner_id: str,
        dfd: TypedDfd,
        *,
        confirmed_by: str,
    ) -> ReadingRow | None:
        """Confirm the edited ``dfd`` of the reading ``reading_id`` of the
        file ``file_id``, or of a direct upload where ``file_id`` is
        ``None``. The store checks the reading again and raises
        :class:`~katra.readings.NotConfirmable` with its reason. ``None``
        where the owner holds no such reading."""
        return await self.store.confirm_reading(
            reading_id,
            file_id,
            owner_id,
            dfd,
            confirmed_by=confirmed_by,
            now=self.now(),
        )

    async def discard(self, reading_id: str, file_id: str, owner_id: str) -> bool:
        """Discard the draft ``reading_id`` of the file ``file_id``. The
        confirmed reading stays. False where the owner holds no such
        draft."""
        if not is_reading_id(reading_id):
            return False
        return await self.store.discard_reading(reading_id, file_id, owner_id)

    async def remove_direct(self, reading_id: str, owner_id: str) -> bool:
        """Remove a direct upload of the form at once (ADR 0164): its stored
        image and its failure, and its row. A reading whose call runs deletes
        its row at the end. A reading of an Owner File stays. False where
        the owner holds no such direct upload."""
        if not is_reading_id(reading_id):
            return False
        entry = self._of(reading_id, owner_id)
        if entry is not None:
            if entry.removed:
                return False
            # The reading deletes the row that it writes at its end.
            entry.removed = True
            await self.store.remove_direct_image(reading_id, owner_id)
            return True
        image = await self.store.remove_direct_image(reading_id, owner_id)
        row = await self.store.remove_direct_reading(reading_id, owner_id, self.now())
        return image or row
