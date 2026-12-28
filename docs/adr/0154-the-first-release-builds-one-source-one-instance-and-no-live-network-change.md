# 154. The first release builds one source, one instance and no live network change

- **Status**: accepted
- **Date**: 2026-11-29
- **Effort**: the spec [#2432](https://github.com/mstarks01/katra/issues/2432)
  of the multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amends**: [ADR 0138](0138-the-first-administrator-presents-a-setup-code.md),
  [ADR 0139](0139-a-web-app-session-is-a-server-side-record.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0142](0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md),
  [ADR 0143](0143-an-accounts-work-outlives-each-administrative-change.md),
  [ADR 0144](0144-a-change-of-identity-provider-links-each-account-and-moves-no-work.md),
  [ADR 0145](0145-an-audit-record-is-a-chained-row-and-a-json-log-line.md),
  [ADR 0147](0147-a-link-replaces-a-principal-on-the-same-source-and-a-removal-keeps-a-mark.md),
  [ADR 0151](0151-a-person-logs-in-with-a-passkey-and-a-program-with-an-api-key.md),
  [ADR 0152](0152-katra-starts-when-an-administrator-can-log-in-to-repair-a-setting.md),
  [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md)
- **Amended by**: the maintainer's two rulings on
  [#2436](https://github.com/mstarks01/katra/issues/2436) (2026-11-30),
  [#2441](https://github.com/mstarks01/katra/issues/2441), and
  the maintainer's ruling on
  [#2440](https://github.com/mstarks01/katra/issues/2440) (2026-12-01)

## Context

The first need is that a team shares one install securely, with two roles and
the work of each **Account** kept apart. ADRs 0137 to 0153 also design a live
change of the network settings, many identity sources at the same time, a
self-service link, a move of work, a **Legal Hold** and more than one
**Instance**. Each of these adds failure modes: a security review of the
design found races and stale state in most of them, and each fix adds code
that the first need does not use. This ADR sets the scope of the first
release. The designs of the deferred features stay in their ADRs as the plan
for a later release.

## Decision

**The network settings come only from the process environment.** These are the
**Public Origin**, the bind, the certificate file, the key file and the
trusted proxy list. The Settings page shows them read-only with their source,
and a change needs a restart. The start checks of ADR 0141 stay, and a wrong
value stops the start (ADR 0152). HSTS goes on each response of an `https`
origin. A passkey row records its RP ID, and only the passkeys of the current
host log in or count for the guard of ADR 0143. A change of the host ends each
passkey of the old host. At that restart the operator sets a new
`KATRA_RECOVERY` number (ADR 0138), and each other passkey account comes back
through a **Link Code**. An OIDC login needs only the new redirect URI at the
provider. The guide tells the operator to set the final origin before the
setup.

**An install has at most one identity source for people.** It is the
**Passkey** source or one OIDC source. A source through which nobody logs in to
the web app, such as a source that only checks `/v1` tokens (ADR 0146), has no
such limit. The passkeys of an `administrator` account log in also while an
OIDC source is the source for people (ADR 0151), so they stay the way in
during a provider outage. The first release builds none of the self-service
link of ADR 0147, and none of the change of provider of ADR 0144 except the
check of a new source and the Link Code for a lost passkey.

**The first release has no move of work and no Legal Hold.** A disable keeps
the work of an account. An account delete deletes the work after the typed
job count, and the form states that a disable keeps it. The delete refuses
while a job of the account runs or is queued. Retention, each delete
and the audit sweep apply as if no account has a hold.

**The first release supports one instance on one job store.** The settings
rows, their revision, the secret key ID and the Setup Code digest stay in the
job store (ADR 0153), so a container that loses its disk keeps them. The
instance rows, their heartbeat, the instance column on `jobs` and the claim of
a queued job by any instance are not built. A start fails each `running` job,
keeps each `queued` job, and starts the oldest queued job when a place is
free. Each write of a job's end state requires the state `running`, so a job
that a later start failed stays failed. Each start with no administrator makes
a new Setup Code and replaces the stored digest, as ADR 0138 states. The guide for Cloud Run sets the
minimum and the maximum number of instances to 1.

> **Amended by the maintainer's ruling on [#2436](https://github.com/mstarks01/katra/issues/2436) (2026-11-30).**
> Each save of a job's status follows the lifecycle table of the job module.
> A save keeps the status or moves it along an edge of the table. So an end
> state needs `running`, except `queued -> failed` for a job that never
> started. A job that a later start failed stays failed.

> **Amended by the maintainer's second ruling on [#2436](https://github.com/mstarks01/katra/issues/2436) (2026-11-30).**
> The web app start keeps each `queued` job and starts it. Ticket 7 builds the
> claim of a free place. Until then, a `/v1` start fails each `queued` job with
> the message that the job never started, so that no queued job holds a place
> that nothing starts.

> **Amended by the maintainer's ruling on [#2440](https://github.com/mstarks01/katra/issues/2440) (2026-12-01).**
> Ticket 7 builds the claim of a free place in both apps. The web app and
> `/v1` each keep each `queued` job at their start, so no start fails a queued
> job. The places are for the whole install. An admission counts the waiting
> jobs of both apps, so a new job waits while the running jobs and the waiting
> jobs of both apps fill every place. A free place goes to the oldest waiting
> job of both apps. Each app starts only the jobs that it submitted, so where
> the oldest waiting job is of the other app, the claim starts nothing, and
> the other app starts it at its next claim. Where the other app does not
> start it in 15 seconds, for example because that app does not run, the claim
> passes over it and starts the oldest job of its own app. The pass-over lasts
> 15 seconds. Then the next free place goes to that job for up to 15 seconds
> and one claim interval of 5 seconds again, so the job starts soon after its
> app runs again. While that app does not run, the wait and the pass-over
> repeat until the job starts, fails or leaves the queue. A start takes back
> only the places of the queued jobs of its own app, and only the app that
> submitted a job continues it at a pause or stops it.

**The test login of a new OIDC source confirms the source and makes no
account.** On a source with a group mapping, the mapping gives the role at the
first login. On an invitation-only source, the administrator sends an
**Invitation** with the `administrator` role to their own identity.

> **Amended by [#2441](https://github.com/mstarks01/katra/issues/2441).** The
> setup asks which source logs other people in. The OIDC choice turns the
> passkey source off, and the administrator then adds the OIDC source. A
> turn-off of a source ends only the sessions whose Principal then logs in no
> more, so the sessions of a passkey `administrator` account stay. An edit
> that gives a source a new client ID turns the source off until a new test
> login.

> **Amended by the maintainer's ruling on [#2441](https://github.com/mstarks01/katra/issues/2441) (2026-12-01).**
> Each new OIDC source is off at its save. A source that only checks `/v1`
> tokens has no web login to test, so the administrator turns it on with one
> click and no test login. `/v1` refuses a valid token of a source that is off
> with `401` and the detail `source-off`.

## Considered options

- **The full design in the first release.** Rejected: each deferred feature
  serves a need that nobody has yet, and each one needs its own safeguards
  against races and stale state.
- **A live network change with a Pending Change (ADR 0141).** Deferred: it
  swaps the listener, runs a timer, moves the administrators' passkeys to a new
  host and races with a revert, for a change that an operator makes rarely.
- **A start that opens a recovery when the host changes.** Rejected: it adds a
  second way to open a recovery, beside `KATRA_RECOVERY`.
- **One identity source with a self-service link.** Rejected: a link needs two
  sources for people, so it brings back the overlap that this ADR removes.
- **One instance with no job store rows for the settings.** Rejected: a
  container that loses its disk then loses each setting.
- **A test login that makes an `administrator` account.** Rejected: a login
  with the wrong identity then gives that identity the role.

## Consequences

An install that a person tries on `localhost` and then serves on a DNS name
goes through a recovery at that restart. A change of the source for people
after members exist leaves their accounts with no way in until a later release
builds the link of ADR 0147. The accounts and their work stay. A team that
needs a leaver's work in a colleague's account waits for the move of ADR 0143.
A later release that builds a deferred feature removes its sentence from this
ADR.
