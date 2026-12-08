# 153. Each instance reads the Deployment Settings from the job store

- **Status**: accepted
- **Date**: 2026-11-29
- **Effort**: [#2430](https://github.com/mstarks01/katra/issues/2430), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Relates to**: [ADR 0092](0092-the-settings-directory-and-its-strict-env-file.md),
  [ADR 0093](0093-the-first-run-app-swaps-its-deployment-live.md),
  [ADR 0138](0138-the-first-administrator-presents-a-setup-code.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0142](0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md),
  [ADR 0150](0150-a-client-secret-is-encrypted-under-a-key-that-the-database-does-not-hold.md),
  [ADR 0151](0151-a-person-logs-in-with-a-passkey-and-a-program-with-an-api-key.md),
  [ADR 0152](0152-katra-starts-when-an-administrator-can-log-in-to-repair-a-setting.md)
- **Amends**: [ADR 0108](0108-the-gcs-row-reads-a-service-account-key-in-its-api-key-mode.md),
  [ADR 0139](0139-a-web-app-session-is-a-server-side-record.md)
- **Amended by**: [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md)

## Context

More than one **Instance** can serve one **Public Origin** and share one job
store, for example on a platform that adds and removes instances for the load.
The sessions, the accounts, the queue and the Pending Change timer are rows in
the job store, so each instance reads the same values. Five other kinds of
state were local to one instance:

- a save on the Settings page wrote `settings.env` and the vendor key files in
  one instance's settings directory, and replaced the Deployment of that
  instance only;
- each instance generated its own `secret.key` (ADR 0150);
- each instance generated its own Setup Code (ADR 0138);
- each start failed every `queued` and `running` job in the store (ADR 0142),
  also the jobs that another instance runs;
- each instance keeps its own rate-limit table (ADR 0151).

## Decision

**The Deployment Settings that the Settings page edits are rows in the job
store, with one revision number.** A save writes the changed rows and increases
the revision in one transaction. The save sends the revision that the page
loaded, and the transaction refuses the save with a 409 when the revision
changed. A vendor key is encrypted under the secret key, with the key ID and
the associated data of ADR 0150. A database backup then holds each setting.

**Katra reads no `settings.env`.** Only the process environment gives the
settings that cannot be rows: the job store settings, `KATRA_SECRET_KEY_FILE`,
`KATRA_SECRET_OLD_KEY_FILE`, `KATRA_SETUP_CODE`, `KATRA_RECOVERY` and
`KATRA_SETTINGS_DIR`. The launcher loads the operator's file, for example
`docker run --env-file` or systemd `EnvironmentFile=`. The value rule of ADR
0092 applies to each value from the environment. The settings directory holds
only the generated `secret.key`.

**An environment variable overrides the row of its setting.** The Settings
page shows that setting read-only, with its source, and a save refuses its key.
The operator repairs a bad value in force, such as a network setting that stops
the start, through the environment.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The network settings come only from the process environment, so they have no
> row.

**Each request reads the revision.** A web request reads it with its session
row (ADR 0139), and a `/v1` request reads it with its token check. When the
revision is newer than the instance's cell, the request builds the new cell
under a lock. The instance builds each revision one time, and the other requests
wait for that build. The instance that saves already holds the new cell,
because the check is the build (ADR 0093).

**A revision that does not build in an instance empties that instance's
cell**, as a failure at the start does (ADR 0152). The error line names the
instance's host name and the setting. An environment override, a missing
certificate file or a missing secret key can cause this in one instance only.

**The job store records the ID of the current secret key.** An instance
generates `secret.key` only when the store holds no key ID. It writes the key
ID in the transaction of the first ciphertext, so only one instance can write
it. Each later write of a ciphertext reads the stored key ID in its
transaction and refuses when that ID is not the ID of the key that encrypted
the value. So an instance with an old key never stores a value that the
current key cannot read. An instance that has no key, or whose key does not match the stored key ID,
never generates a key. Its cell stays empty, and its error tells the operator
to give each instance the same key through `KATRA_SECRET_KEY_FILE`.

**At a key change, the first instance that starts with both keys re-encrypts
the rows** and writes the new key ID (ADR 0150). The settings revision does not
change, so an instance that holds only the old key keeps its cell. Until the
platform replaces that instance, a login through an OIDC source fails there
with "source unavailable".

**A lost key has a reset on the Settings page.** When no loaded key matches the
stored key ID, and no live instance row names the stored key ID, the page
offers the reset to an administrator with a recent login. When another live
instance holds the right key, the page shows the key error of this instance
and no reset.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> With one instance and no instance rows, the page offers the reset when no
> loaded key matches the stored key ID. The page lists each value that the reset clears: each vendor key and
each client secret. On a typed confirmation, one transaction deletes those
values and the key ID and writes an Audit Record. The next save of a secret
generates a new key. A passkey login needs no secret key, and a new
`KATRA_RECOVERY` number makes an administrator passkey when no administrator
has one (ADR 0138).

**The job store holds the digest of the one generated Setup Code.** An instance
that starts with no administrator and no stored digest generates the code,
stores its SHA-256 digest and logs the link. An instance that finds a digest
logs that the link is in the log of the instance with that host name. Each
instance checks a code against the stored digest. A start with a new
`KATRA_RECOVERY` number (ADR 0138), or a start that finds no live instance
row, replaces the digest.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> With one instance and no instance rows, each start with no administrator
> makes a new code and replaces the digest. The end of the setup deletes the digest in its transaction.

**Each instance writes a row that shows it is alive.** At its start, the
instance writes a random instance ID, its host name and the ID of the secret
key that it loaded, and it updates the time on the row every 30 seconds. A
`running` job names the instance that runs it. Any instance fails a `running`
job when the time on its instance's row is older than 2 minutes, with a
message that the job's instance stopped. A job that reads `failed` on its own
row stops its work. Each write of a job's end state, and each settlement of
its tokens, is one conditional update that requires the state `running` and
the writer's instance ID. An update that changes no row means that another
instance failed the job, so the job stops and writes nothing more. At `SIGTERM`, an instance
fails its own running jobs at once, with the same message. A start fails no job
of another instance. The sweep deletes an instance row one day after its last
update. The `memory` store has one instance, so it keeps the scan at the start.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release supports one instance. The instance rows, their heartbeat
> and the instance column on `jobs` are not built. A start fails each
> `running` job, and each write of a job's end state requires the state
> `running`. The guide for Cloud Run sets the minimum and the maximum number
> of instances to 1.

**Any instance starts the oldest queued job.** The submission runs each check
and stores a job that must wait as `queued`. When a place is free, an instance
claims the oldest `queued` row and admits it under its own cell through
`JobAnswers.admit`, the admission of a Resumed Job. A selected framework that
the cell does not carry fails the job with "the job never started" and the
reason, and the job settles to zero tokens. An instance that holds a free place
reads the queue every 5 seconds, and at once when one of its own jobs ends. A
queued job survives a restart and the stop of any instance.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> With one instance, a free place goes to the oldest waiting job of the web
> app and `/v1` together, and a queued job survives a restart. Each app starts
> only the jobs that it submitted. Where the oldest waiting job is of the
> other app, the claim starts nothing, and the other app starts it at its next
> claim. Where the other app does not start it in 15 seconds, for example
> because that app does not run, the claim passes over it and starts the
> oldest job of its own app. The pass-over lasts 15 seconds. Then the next
> free place goes to that job for up to 15 seconds and one claim interval of 5
> seconds again, so the job starts soon after its app runs again. While that
> app does not run, the wait and the pass-over repeat until the job starts,
> fails or leaves the queue.

**Each instance keeps its own rate-limit table** (ADR 0151). With N instances,
the limit for the origin is N times the limit of one instance. The build spec
states this and names a rate limit at the edge as the option for one limit.

## Considered options

- **Settings in files, and a read-only Settings page for an install with more
  than one instance.** Rejected: it adds a second mode, and that install loses
  the save without a restart.
- **A shared volume for the settings directory.** Rejected: a GCS FUSE volume
  on Cloud Run does not rename a file atomically and does not keep the `0700`
  and `0600` modes that the permission check requires.
- **Network settings in the environment only.** Rejected: it removes the
  Pending Change of ADR 0141.
- **`settings.env` as the operator's file, read like the environment.**
  Rejected: each launcher already loads such a file, and a second reader adds a
  parser and the bad-line rules of ADR 0152 for no gain.
- **A one-time import of `settings.env` into the store.** Rejected: the schema
  change already edits `r0001` in place with no migration, so an old install
  starts with a new database.
- **A background read of the revision every few seconds.** Rejected: a person
  who saves and then reloads can reach an instance that shows the old values.
- **PostgreSQL `LISTEN` and `NOTIFY`.** Rejected: it works on one database
  product only, and it holds a connection.
- **An instance that keeps its old cell when a revision does not build.**
  Rejected: two instances then serve different settings with no time limit.
- **A save that waits until each instance confirms its build.** Rejected: an
  instance that stops during the save blocks it.
- **`KATRA_SECRET_KEY_FILE` required on PostgreSQL.** Rejected: a single
  instance on PostgreSQL then needs a setup step outside the web app.
- **A re-encryption that an administrator starts on the Settings page.**
  Rejected: nothing tells the administrator when each instance holds both keys.
- **The generated key in the data directory.** Rejected: a copy of the data
  directory then shows each secret, and a PostgreSQL install has no data
  directory.
- **A reset of a lost key by an environment variable.** Rejected: a page action
  names the administrator in an Audit Record.
- **A start fails the jobs of its own host name.** Rejected: Cloud Run gives a
  new instance a new name, so the jobs of a stopped instance stay `running` and
  hold their places in the install limit.
- **Only the instance that admitted a queued job starts it.** Rejected: a
  platform that scales in then fails the queued jobs, and it scales in when the
  load drops, which is when jobs wait.
- **The rate-limit table in the job store.** Rejected: each refused attempt
  then writes a row, and no code that the limit guards can be guessed (ADR
  0151).

## Consequences

A queued job can run on a Deployment that changed after the submission, such
as a new model tier, as a Resumed Job already can. The report records the
tiers that ran it.

A running job ends when its instance stops, and the sweep marks it `failed`
within about 2 minutes. On one instance, a restart fails the jobs of the
earlier start after that time, not at once. Uninterrupted jobs across
instances stay out of scope.

A plain `docker run` with no volume for the settings directory loses the
generated key at a restart. With a database that survives, each vendor key and
client secret then waits for the reset. The start message and the guide tell
the operator to put the settings directory on a volume, or to set
`KATRA_SECRET_KEY_FILE`.

An operator who runs Katra from a shell must export the start settings, because
Katra reads no file for them.

On Cloud Run, the service needs instance-based billing. With request-based
billing, Cloud Run gives CPU only while a request runs, so a job and the
30-second update stop after each response. With instance-based billing,
Cloud Run still removes an instance whose CPU use stays under 10% for one
minute, and it scales to zero when no request runs. A job mostly waits for a
model, so its CPU use is low, and Cloud Run can remove the instance while the
job runs. Cloud Run sends `SIGTERM` 10 seconds before it stops an instance.
The guide for Cloud Run therefore sets the minimum number of instances equal
to the maximum, so that the scaler has no reason to remove an instance. Cloud
Run can still stop an instance at any time, and the instance then fails its
running jobs at the `SIGTERM`.

The `/healthz` route accepts any `Host` header, because it is exempt from the
`Host` allow list (ADR 0146). Cloud Run does not document the header that its
probe sends.
