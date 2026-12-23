"""The job store backends, and what runs over the store a deployment selects.

:func:`build_store` builds the job store that ``KATRA_JOB_STORE`` names,
from a row of :data:`JOB_STORES`. :func:`store_lifespan` checks it, fails each
running job, and runs the retention, audit and orphan sweeps while an app
serves.
:func:`audited_delete` is the one delete that the routes and the sweeps call,
and :func:`audited_account_delete` is the one account delete.
"""

from __future__ import annotations

import asyncio
import atexit
import logging
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from katra.account_model import Actor
from katra.audit import SERVICE, emit
from katra.authorization import Caller, owns
from katra.config_files import closed_setting
from katra.jobs import DeleteRefusal, JobStore, Surface, WorkStore
from katra.objects import (
    OBJECT_ROOT_VAR,
    OBJECT_STORE_VAR,
    OBJECT_STORES,
    ObjectStore,
    build_object_store,
)
from katra.parsing import ascii_int
from katra.store_settings import (
    DATABASE_URL_VAR,
    DATABASE_VARIABLES,
    StoreConfigError,
    refuse_unread,
)

if TYPE_CHECKING:
    from katra.account_tables import AccountTables
    from katra.accounts import AccountDeletion, AccountRefusal

logger = logging.getLogger(__name__)


JobStoreName = Literal["memory", "sql"]

#: The setting that selects a row of :data:`JOB_STORES`.
JOB_STORE_VAR = "KATRA_JOB_STORE"
#: The setting of the retention period, which :func:`retention_days` reads.
RETENTION_DAYS_VAR = "KATRA_RETENTION_DAYS"
#: The setting of the retention period of an Audit Record, which
#: :func:`audit_retention_days` reads, and its default (ADR 0145).
AUDIT_RETENTION_DAYS_VAR = "KATRA_AUDIT_RETENTION_DAYS"
DEFAULT_AUDIT_RETENTION_DAYS = 365


@dataclass(frozen=True)
class JobStoreBackend:
    """One ``KATRA_JOB_STORE`` value: a row of :data:`JOB_STORES`.

    No field has a default, so a new row states every fact.
    """

    #: Builds the store from the environment and the object store, which is
    #: ``None`` where :attr:`objects` is False.
    build: Callable[[Mapping[str, str], ObjectStore | None], WorkStore]
    #: Whether the store keeps sources and reports in an object store. Where
    #: True, ``KATRA_OBJECT_STORE`` is required; where False, it is refused,
    #: so a half-durable configuration cannot start.
    objects: bool
    #: The ``KATRA_DATABASE_*`` and ``KATRA_OBJECT_*`` settings that this
    #: store reads itself. A store that keeps objects leaves each other one to
    #: the rows of the object store and the database, which refuse what they do
    #: not read. A store that keeps none refuses each other one. The Settings
    #: page shows only these.
    reads: tuple[str, ...]
    #: Builds the store for the first-run app, from the same two inputs as
    #: :attr:`build`. It migrates a database that one person owns first
    #: (ADR 0110).
    first_run: Callable[[Mapping[str, str], ObjectStore | None], WorkStore]


def _memory_store(env: Mapping[str, str], objects: ObjectStore | None) -> WorkStore:
    """The ``memory`` store: the ``sql`` store on a SQLite database and an
    object root in a new private directory, which the process removes when
    it exits (#2428). So the account tables have one home, and a restart
    ends every job, account and Session of the store.

    The directory, not an in-memory SQLite database: an in-memory database
    belongs to one connection, and one connection cannot hold the parallel
    transactions of the store.
    """
    directory = Path(tempfile.mkdtemp(prefix="katra-memory-"))
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    root = directory / "objects"
    root.mkdir(mode=0o700)
    settings = {
        DATABASE_URL_VAR: f"sqlite+aiosqlite:///{directory / 'jobs.db'}",
        OBJECT_STORE_VAR: "filesystem",
        OBJECT_ROOT_VAR: str(root),
    }
    # The migration runs event loops of its own, so a thread of its own runs
    # it, also where the caller already runs a loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            _sql_store,
            settings,
            build_object_store(settings),
            env,
            first_run=True,
            durable=False,
        ).result()


def _sql_store(
    settings: Mapping[str, str],
    objects: ObjectStore | None,
    process_env: Mapping[str, str],
    *,
    first_run: bool,
    durable: bool = True,
) -> WorkStore:
    """The ``sql`` store, from the ``sql`` extra (ADR 0023), on the database
    and migrator ``settings``, built from ``process_env``. ``first_run`` is
    whether the first-run app builds it, which
    :func:`~katra.sql_store.migrator` reads. ``durable`` is False only for the
    ``memory`` row, whose files the process removes."""
    try:
        from katra.sql_store import (
            SqlJobStore,
            engine_for,
            migrate_first_run_database,
            migrator,
        )
    except ModuleNotFoundError as missing:
        raise StoreConfigError(
            f"the sql job store needs the sql extra ({missing.name} is not installed):"
            " install katra[sql]"
        ) from None
    if objects is None:
        raise StoreConfigError("the sql job store needs an object store")
    by = migrator(settings, first_run=first_run)
    if by == "the first-run app":
        migrate_first_run_database(settings)
    return SqlJobStore(
        engine_for(settings),
        objects,
        migrator=by,
        durable=durable,
        process_env=process_env,
    )


def _sql_row(
    env: Mapping[str, str], objects: ObjectStore | None, *, first_run: bool
) -> WorkStore:
    """The store of the ``sql`` row: ``env`` holds its settings and is the
    process environment that it is built from."""
    return _sql_store(env, objects, env, first_run=first_run)


#: Each job store a deployment can select. The table answers for every name of
#: :data:`JobStoreName`.
JOB_STORES: dict[JobStoreName, JobStoreBackend] = {
    "memory": JobStoreBackend(
        build=_memory_store,
        objects=False,
        reads=(),
        first_run=_memory_store,
    ),
    "sql": JobStoreBackend(
        build=partial(_sql_row, first_run=False),
        objects=True,
        reads=(DATABASE_URL_VAR, OBJECT_STORE_VAR),
        first_run=partial(_sql_row, first_run=True),
    ),
}


def job_store_name(env: Mapping[str, str]) -> JobStoreName:
    """The row of :data:`JOB_STORES` that ``env`` selects; fail closed.

    **The one reader of which job store an env selects.**
    """
    return closed_setting(
        env.get(JOB_STORE_VAR, ""), JOB_STORE_VAR, JOB_STORES, StoreConfigError
    )


def build_store(
    env: Mapping[str, str] = os.environ, *, first_run: bool = False
) -> WorkStore:
    """Select and construct the configured job store; fail closed.

    The backend is chosen by ``KATRA_JOB_STORE`` at deploy time — never by the
    request — so an empty or unknown value raises rather than silently falling
    back to non-durable, per-instance ``memory`` storage that loses every job on
    restart and isolates jobs behind a load balancer. The object store follows
    the row: ``KATRA_OBJECT_STORE`` is required where the row keeps objects
    and refused, with each database setting, where it does not. This builds the
    store and opens no connection; :meth:`JobStore.startup_check` checks what
    the store reaches.

    Only the first-run app passes ``first_run``: it builds the store with the
    row's :attr:`~JobStoreBackend.first_run`, after the object store. The
    ``/v1`` service never migrates (ADR 0110).
    """
    name = job_store_name(env)
    backend = JOB_STORES[name]
    if backend.objects:
        objects = build_object_store(env)
    else:
        refuse_unread(
            env,
            ("KATRA_DATABASE_", "KATRA_OBJECT_"),
            backend.reads,
            f"the {name} job store",
        )
        objects = None
    build = backend.first_run if first_run else backend.build
    return build(env, objects)


#: Why a job is deleted: its owner asked, an administrator asked, its
#: retention period passed, the web app's workspace deleted it to make room
#: for a new job, or an administrator deleted its account (ADR 0149).
DeleteCause = Literal[
    "owner", "administrator", "retention", "workspace", "account-delete"
]


def requested_cause(caller: Caller, owner_id: str) -> DeleteCause:
    """The cause of a delete that ``caller`` asks for: ``owner`` where the
    caller's account owns the job of ``owner_id``, else ``administrator``
    (ADR 0149)."""
    return "owner" if owns(caller, owner_id) else "administrator"


async def audited_delete(
    store: JobStore,
    job_id: str,
    owner_id: str,
    cause: DeleteCause,
    *,
    updated_before: datetime | None = None,
) -> int | DeleteRefusal:
    """Delete the owned job with :meth:`JobStore.delete`, and log the delete
    (:func:`_log_delete`). The delete route and the retention sweep both
    delete through it. ``updated_before`` goes to :meth:`JobStore.delete`. Returns what
    :meth:`JobStore.delete` returns.
    """
    removed = await store.delete(job_id, owner_id, updated_before=updated_before)
    if not isinstance(removed, DeleteRefusal):
        _log_delete(job_id, owner_id, cause, removed)
    return removed


async def audited_account_delete(
    store: WorkStore, owner_id: str, *, typed_jobs: int, actor: Actor, rp_id: str
) -> AccountDeletion | AccountRefusal:
    """Delete the account ``owner_id`` with
    :meth:`~katra.jobs.WorkStore.delete_account`, and write the delete log
    line of each deleted job with the cause ``account-delete``. Returns what
    the store returns."""
    deleted = await store.delete_account(
        owner_id, typed_jobs=typed_jobs, actor=actor, rp_id=rp_id
    )
    if not isinstance(deleted, str):
        for job_id, removed in deleted.removed.items():
            _log_delete(job_id, owner_id, "account-delete", removed)
    return deleted


def _log_delete(job_id: str, owner_id: str, cause: DeleteCause, removed: int) -> None:
    """**The one writer of the delete log line** (ADR 0066). The line names
    the job ID, the owner ID, the cause and the number of objects removed,
    and no content."""
    logger.info(
        "deleted job %s of owner %s: cause %s, %d object(s) removed",
        job_id,
        owner_id,
        cause,
        removed,
    )


#: The shortest retention period, and the longest: a century. The longest
#: keeps the cutoff of a sweep inside the range of ``datetime``.
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 36_500


def _days(env: Mapping[str, str], var: str, unset: str) -> int | None:
    """The period in days that ``var`` sets, or ``None`` where it is unset.

    A value that is not a whole number from :data:`MIN_RETENTION_DAYS` to
    :data:`MAX_RETENTION_DAYS` raises, so the startup stops. ``unset`` says
    what an unset value does.
    """
    value = env.get(var)
    if value is None:
        return None
    days = ascii_int(value, max_digits=len(str(MAX_RETENTION_DAYS)))
    if days is None or not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
        raise StoreConfigError(
            f"{var} must be a whole number of days from"
            f" {MIN_RETENTION_DAYS} to {MAX_RETENTION_DAYS}, or unset {unset}"
        )
    return days


def retention_days(env: Mapping[str, str]) -> int | None:
    """The retention period from ``KATRA_RETENTION_DAYS``, in days.

    ``None`` where the setting is unset: the service keeps every job (#1530).
    """
    return _days(env, RETENTION_DAYS_VAR, "to keep every job")


def audit_retention_days(env: Mapping[str, str]) -> int:
    """The retention period of an Audit Record from
    ``KATRA_AUDIT_RETENTION_DAYS``, in days: 365 where it is unset
    (ADR 0145)."""
    days = _days(
        env,
        AUDIT_RETENTION_DAYS_VAR,
        f"to keep each Audit Record {DEFAULT_AUDIT_RETENTION_DAYS} days",
    )
    return DEFAULT_AUDIT_RETENTION_DAYS if days is None else days


def store_variables() -> tuple[str, ...]:
    """Every setting that the store loaders read, once each.

    The job store, the two retention periods, the reads of each row of
    :data:`JOB_STORES` and :data:`~katra.objects.OBJECT_STORES`,
    and the database settings. A change to any of them takes effect only
    after a restart (ADR 0093).
    """
    names = [JOB_STORE_VAR, RETENTION_DAYS_VAR, AUDIT_RETENTION_DAYS_VAR]
    for job_store in JOB_STORES.values():
        names += job_store.reads
    for object_store in OBJECT_STORES.values():
        names += object_store.reads
    names += DATABASE_VARIABLES
    return tuple(dict.fromkeys(names))


async def expire_jobs(store: JobStore, days: int, stop: asyncio.Event) -> None:
    """Delete each terminal job whose last update is more than ``days`` days old.

    One pass of the retention sweep (#1530). Each delete goes through
    :func:`audited_delete` with the cause ``retention``, so the job keeps its
    usage row and the log gets the line of the delete route. A ``queued`` or
    ``running`` job is never expired. Each delete carries the cutoff, so a
    job that its owner changed after the listing stays. The pass reads
    ``stop`` before each delete, and ends when it is set.
    """
    before = datetime.now(UTC) - timedelta(days=days)
    for job_id, owner_id in await store.expired(before):
        if stop.is_set():
            break
        await audited_delete(
            store, job_id, owner_id, "retention", updated_before=before
        )


async def expire_audit(tables: AccountTables, days: int) -> None:
    """One pass of the audit sweep (ADR 0145): check the full chain of the
    Audit Records, then delete the newest row older than ``days`` days and
    each row below it. The check runs first, so a break in a row that the
    pass deletes is still found. The check of the sweep only sets a break,
    and never clears it."""
    _, written = await tables.audit_records.check_audit(SERVICE, "sweep")
    emit(written)
    emit(
        await tables.audit_records.sweep_audit(datetime.now(UTC) - timedelta(days=days))
    )


#: How old an object must be before the orphan sweep can delete it.
#:
#: A store writes an object before the row that names it: ``reserve`` puts
#: the sources and then admits the job, and ``save`` puts the report and then
#: writes its digest. In that window no row names the object yet. The window
#: lasts seconds, and admission waits for its global lock in it. One day is
#: far longer than that window, and longer than a clock difference between
#: the service and the object store. A save can put a report over an older
#: orphan report, but only while its job is not terminal, and the sweep keeps
#: each object of a job that is not terminal.
ORPHAN_GRACE = timedelta(days=1)


async def remove_orphans(store: JobStore, stop: asyncio.Event) -> None:
    """One pass of the orphan sweep: delete each object older than
    :data:`ORPHAN_GRACE` that no row names, until ``stop`` is set, and log
    the count."""
    removed = await store.sweep_orphans(datetime.now(UTC) - ORPHAN_GRACE, stop)
    logger.info("the orphan sweep removed %d object(s)", removed)


async def expire_readings(store: WorkStore) -> None:
    """One pass of the reading sweep: delete each direct upload's reading row
    past its lifetime (ADR 0164), and log the count."""
    removed = await store.sweep_readings(datetime.now(UTC))
    logger.info("the reading sweep removed %d reading(s)", removed)


#: How often the sweeps run. A job outlives its retention period by one
#: interval at most.
SWEEP_SECONDS = 3600


async def _sweep(
    store: WorkStore, days: int | None, audit_days: int, stop: asyncio.Event
) -> None:
    """Run the sweeps now and then each :data:`SWEEP_SECONDS`, until ``stop``
    is set: the retention sweep where ``days`` is set, the audit sweep, the
    reading sweep, then the orphan sweep.

    A failed sweep is logged, and the next sweep runs. The loop reads ``stop``
    before each sweep, and each sweep reads it before each delete. So a pass
    ends at its next check, and no cancel stops a database call, which can
    leave its connection open.
    """
    while not stop.is_set():
        if days is not None:
            try:
                await expire_jobs(store, days, stop)
            except Exception:
                logger.exception("the retention sweep failed")
        if not stop.is_set():
            try:
                await expire_audit(store.account_tables, audit_days)
            except Exception:
                logger.exception("the audit sweep failed")
        if not stop.is_set():
            try:
                await expire_readings(store)
            except Exception:
                logger.exception("the reading sweep failed")
        if stop.is_set():
            break
        try:
            await remove_orphans(store, stop)
        except Exception:
            logger.exception("the orphan sweep failed")
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), SWEEP_SECONDS)


@asynccontextmanager
async def store_lifespan(
    store: WorkStore, env: Mapping[str, str], surface: Surface
) -> AsyncIterator[None]:
    """Check the store, then fail each running job, before an app takes a request.

    **The one startup of a job store**: the ``/v1`` service and the web app
    both run it as the lifespan of their app, after they built the store from
    the backend settings. ``env`` is the mapping that the app built the store
    from, and the two retention settings are read from it. ``surface`` names
    the app, and the restart scan takes back only the places of its queued
    jobs. The order is: the retention settings, the store's startup check (the
    schema revision, then the object store), the restart scan (#1529), the
    ``brand_changed`` Audit Record of a changed product name
    (:meth:`~katra.audit_records.AuditRecords.note_brand`), then requests. A
    failed check stops the startup. The sweeps start after the restart scan and
    stop with the app: the orphan sweep always, because an owner delete can
    also leave an orphan, the retention sweep where a retention period is set,
    and the audit sweep. When the app stops, a pass that runs ends at its next
    check of the stop. Then the app closes the store. The store closes on every
    path: also where the startup fails, and where the wait for the sweep raises
    or is cancelled.
    """
    try:
        days = retention_days(env)
        audit_days = audit_retention_days(env)
        await store.startup_check()
        # The scan is correct for a single instance only (ADR 0154). It fails
        # every running job in the store, so with a second live instance on
        # one store it would fail the jobs that instance still runs.
        failed = await store.fail_running(surface)
        if failed:
            logger.warning("restart scan failed %d job(s): %s", len(failed), failed)
        emit(await store.account_tables.audit_records.note_brand())
        stop = asyncio.Event()
        sweep = asyncio.create_task(_sweep(store, days, audit_days, stop))
        try:
            yield
        finally:
            stop.set()
            await sweep
    finally:
        await store.close()
