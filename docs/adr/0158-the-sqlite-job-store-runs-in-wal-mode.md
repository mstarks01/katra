# 158. The SQLite job store runs in WAL mode

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: [#2540](https://github.com/mstarks01/katra/issues/2540)
- **Relates to**: [ADR 0110](0110-the-first-run-app-migrates-a-sqlite-job-store.md),
  [ADR 0111](0111-the-first-run-app-keeps-its-runs-in-sqlite-by-default.md),
  whose SQLite store this sets

## Context

In the rollback-journal mode of SQLite, a read transaction keeps a write
from its commit. Each open event stream reads the events of its job in a
transaction every 0.2 s. A request that writes waits for those reads, and
the driver stops the wait after 5 s with "database is locked". In CI and
under CPU load on one host, a few open streams made other requests fail.

## Decision

**Each SQLite connection runs in WAL mode.** `_prepare_sqlite` sets
`PRAGMA journal_mode = WAL` on each new connection. In WAL mode a read never
keeps a write from its commit, and a write waits only for another write.
SQLite keeps the mode in the database file, so the first connection after
an upgrade changes the file.

**A database that cannot take WAL mode stops the connection** (fail closed).
SQLite answers the pragma with the mode that the database has after it. A
database on a file system with no shared memory, such as a network file
system, keeps its old mode. `_require_wal_mode` then raises a store error
that names `KATRA_DATABASE_URL`, and the startup stops.

**A connection waits 30 s for the write lock** (`SQLITE_BUSY_SECONDS`). Only
a write waits for a write, and each write transaction of the store holds
the lock for a few statements. Under CPU load (6 busy loops on 8 cores),
200 writes at one time beside 6 readers waited 1.3 s at most. A write behind
a writer that holds the lock and does not end failed after 30.0 s. So a
write fails only when another writer does not end.

**The `-wal` and `-shm` files are private.** SQLite makes them beside the
database file with the owner and the mode of that file, `0600`. The
startup checks the file and its directory with `check_private`: the
service user must own the directory, and a group or others must not be able
to open it. So only the service user can make, replace or read the two
files, and the startup does not check them one by one.

**A backup copies the database with SQLite, or copies the three files with
the service stopped.** A committed write can stay in the `-wal` file until
a checkpoint moves it into the database file. A copy of the database file
alone, while the service runs, can miss committed writes. Use
`sqlite3 jobs.db ".backup <copy>"`, or stop the service and copy
`jobs.db`, `jobs.db-wal` and `jobs.db-shm` together.

The `memory` store is the `sql` store on a SQLite file, so it runs in WAL
mode too. PostgreSQL is not affected.

## Considered options

- **Keep the rollback journal and set a longer busy timeout.** Rejected:
  each open stream still keeps each write from its commit, so the wait
  grows with the count of streams.
- **Read each stream outside a transaction.** Rejected: a statement still
  takes a shared lock in the rollback-journal mode, so the write still
  waits.

## Consequences

The data directory holds two more files while a connection is open. When
the last connection closes, SQLite moves the log into the database file
and removes the `-wal` and `-shm` files.

The `-wal` file grows until a checkpoint can start it again from the
beginning. A checkpoint can do that only at a moment when no read
transaction is open. The reads of the store are short, so such moments
come often. No run measured the size of the `-wal` file.
