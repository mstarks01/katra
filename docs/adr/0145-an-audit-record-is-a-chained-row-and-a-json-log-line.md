# 145. An audit record is a chained row and a JSON log line

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2415](https://github.com/mstarks01/katra/issues/2415), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Relates to**: [ADR 0139](0139-a-web-app-session-is-a-server-side-record.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0143](0143-an-accounts-work-outlives-each-administrative-change.md),
  [ADR 0144](0144-a-change-of-identity-provider-links-each-account-and-moves-no-work.md)
- **Amended by**: [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  [#2445](https://github.com/mstarks01/katra/issues/2445), the maintainer's
  ruling on [#2435](https://github.com/mstarks01/katra/issues/2435) (2026-12-03),
  [#2726](https://github.com/mstarks01/katra/issues/2726),
  [#2734](https://github.com/mstarks01/katra/issues/2734)

## Context

The service targets ASVS 5.0 level 2. Chapter V16 asks that each authentication
operation, each refused authorization and each attempt to bypass a control goes
to a log. It asks that nobody can change a log, and that a copy goes to a
separate system, so that a breach of the service does not compromise every copy.
An administrator of a plain `docker run` install often has no separate log
system and still needs to see the records in the web app. An administrator can
read and change every **Account**'s work, so the records must also show what
each administrator did.

## Decision

**Each Audit Record goes to two places.** The service writes a row in the
`audit_records` table of the job store database. After the commit, it writes
the same record as one JSON line to the log stream, which an operator can send
to a separate system. Every other log line of the service is a JSON line too.

**An audit line is an OCSF 1.10.0 event, and every other line has a fixed
shape.** An audit record or a security event becomes an event of the matching
OCSF class, with the Date/Time profile, and `time_dt` comes first so that a
log processor finds the time with no setup. Every other line carries `time`
(RFC 3339, UTC), `severity`, `message`, `logger` and `request_id`, which Cloud
Logging and Splunk read with no setup.

> **Amended by [#2726](https://github.com/mstarks01/katra/issues/2726).**
> Each line that is not an audit line also carries `service`, after
> `severity`. It holds the display name of the deployment's **Brand**, and
> `logger` keeps the Python module path. An audit line names the Brand as
> its product and vendor (`metadata.product`) and as the service. A rename
> changes these fields on each new audit line, so a log system rule that
> filters on `metadata.product.name` must change with it. A line in the log
> system keeps the product name that it had when the service wrote it.

> **Amended by [#2734](https://github.com/mstarks01/katra/issues/2734).**
> Each row stores the product name in force at its write, in
> `product_name`: the display name of the Brand that the settings row gives
> under the process environment. The writer reads it in the transaction of
> the row, under the lock on the `install` row. The line at the write and
> each export of the row read the stored name, never the name at the encode,
> so a rename does not change the product of an earlier record.
>
> The stored name is one of the row's own fields, so the chain hash covers
> it. A change of a stored name breaks the chain at that row, as a change of
> any other field does. The name is a fact about the event. If a person can
> change the product of a record with no trace, the record does not show
> which deployment wrote it. An exported line holds the name in
> `metadata.product.name`, so another system checks the chain from the line
> alone. The startup check refuses a database whose `audit_records` table
> has no `product_name` column.
>
> A change of the name in force writes a `brand_changed` row, with the old
> and the new name, and the row stores the new name, because it is the first
> record under that name. A Settings save writes it in its own transaction,
> before `settings_changed`, with the administrator as the actor. The start of
> each app compares the name in force with the name of the newest row, and
> writes the row with the service as the actor where they differ, before any
> other Audit Record of the start.

The row holds the service's own fields, and no log format decides them. A
table of encoders, keyed by format name, turns a row into a line, and it has
one row, `ocsf`. Another format, such as CEF, is one more row in that table.

**Only two writers touch the table.** The writer adds rows, and the retention
sweep deletes them. A test fails on any other `UPDATE` or `DELETE` of the
table, and a database trigger refuses each `UPDATE`. Each row holds the SHA-256
of the row before it, calculated over the row's own fields and never over an
encoded line. The sweep checks the full chain, and an administrator can
start a check from the Audit page. A break writes a security log line and a
row, and it shows a banner to each administrator. The service keeps running.

> **Amended by [#2445](https://github.com/mstarks01/katra/issues/2445).**
> The `install` row keeps the first broken row in `audit_break_seq`, and the
> banner shows while that column holds a value. A break writes its security
> log line and its `audit_chain_broken` row only when it differs from the
> stored break: a new break, or a break that moved to another row. A break
> that stays at the same row writes neither again. The check of the sweep
> only sets the stored break. Only a check that an administrator starts
> from the Audit page clears it, when that check finds no break.

**No row, no action.** A change and its row share one transaction. For an
event that changes nothing else, such as a login or a read, the service writes
the row first and refuses the action when the write fails.

**A row stays for `KATRA_AUDIT_RETENTION_DAYS`, 365 days by default.** No other
retention setting, no job expiry and no account delete removes a row. The sweep
deletes no row while any account has a **Legal Hold**. When it deletes rows, it
writes a row that holds the hash of the last deleted row, and the chain check
starts from that row.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has no Legal Hold, so the sweep reads no hold.

**A row names the person as the person was at the event.** It holds the account
ID, a copy of the account's name and email, the client address and the request
ID. A refused login with no account holds the issuer and `sub`. A settings
change holds the old and new value only where the Settings page shows the
value, and only `set`, `replaced` or `removed` for every other value. No row
holds a token, a cookie value, a code, an API Key or a secret value.

**The table holds the events that an administrator acts on.** A refusal writes
a row once the service knows the caller or the identity. The `access` row of the
rate limit (ADR 0151) bounds the rows of the refusals of a known caller for each
client address. Past that bound, the refusal goes to the log stream, and one
summary row records each window. A login path writes one summary row for each
rate-limit window that refuses an address. A request with no client address
has no window, so the refusal of a known caller with no address goes only to
the log stream. A refusal before the service knows the caller, an unexpected
error and a failed security control go only to the log stream. Each request
that returns another account's data writes a row, and so does each request to
the Audit page.

**Only an administrator reads the records**, through the permission
`audit.read`. The Audit page exports the filtered rows as JSON Lines through
the same encoder as the log stream, with the chain hashes.

## Considered options

- **The log stream only.** Rejected: the web app cannot show the records, and
  an install with no log system keeps them only as long as Docker keeps its
  logs.
- **The table only.** Rejected: an attacker who controls the database can
  change every copy.
- **A hash chain with a key.** Rejected: it adds a secret that each install
  must keep, and the log stream copy already protects the records from an
  attacker who controls the database.
- **IDs only, with the name resolved on the page.** Rejected: after an account
  delete, no record names the person.
- **One row for every refusal.** Rejected: a caller with no login can grow the
  table without a limit, and a size cap lets a flood push out older rows.
- **A best-effort write.** Rejected: an administrator could read or change work
  with no record of it.
- **Splunk CIM field names.** Rejected: Splunk needs no map, but every other
  SIEM needs a custom parser. OCSF reaches Splunk's CIM through the
  Splunk-supported OCSF-CIM add-on.
- **OpenTelemetry semantic conventions for every line.** Rejected: they have no
  security event classes, so no SIEM maps an audit record to its security
  model without a custom parser.
- **CEF over syslog.** Not built now: it is a text line, Splunk parses its
  header only through a community add-on, and the encoder table can add it
  later.
- **A refusal to start on a chain break.** Rejected: one bad row locks every
  person out, and an administrator repairs the install in the web UI.

## Consequences

The table keeps a person's name and email for up to the retention period after
an account delete, and the chain stops an earlier erasure. The log stream holds
more events than the table, and the log inventory states what each holds. In
PostgreSQL, two transactions that add rows take turns on the chain. A person who
reads the log stream in a terminal sees JSON. Google Security Operations maps
the OCSF classes up to version 1.1.0 for logins, sessions and API actions, so
it does not normalize a role change or an account change. Cloud Logging reads
`time` only as text, so it stamps an audit line with the time it received the
line. The service has no setting to choose a format until the encoder table
has a second row.
