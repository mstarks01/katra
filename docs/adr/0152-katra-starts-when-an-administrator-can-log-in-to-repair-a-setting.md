# 152. Katra starts when an administrator can log in to repair a setting, and stops when nobody can

- **Status**: accepted
- **Date**: 2026-11-29
- **Effort**: [#2429](https://github.com/mstarks01/katra/issues/2429), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amends**: [ADR 0093](0093-the-first-run-app-swaps-its-deployment-live.md),
  [ADR 0139](0139-a-web-app-session-is-a-server-side-record.md)
- **Relates to**: [ADR 0092](0092-the-settings-directory-and-its-strict-env-file.md),
  [ADR 0138](0138-the-first-administrator-presents-a-setup-code.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0150](0150-a-client-secret-is-encrypted-under-a-key-that-the-database-does-not-hold.md)
- **Amended by**: [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md),
  the maintainer's rulings on
  [#2437](https://github.com/mstarks01/katra/issues/2437) (2026-11-30) and
  [#2446](https://github.com/mstarks01/katra/issues/2446) (2026-12-01),
  [ADR 0171](0171-the-frameworks-page-saves-the-carried-set-and-the-restrictions-in-one-transaction.md),
  [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md)

## Context

An administrator repairs a broken **Deployment** on the Settings page, and the
Settings page needs a login. The accounts, the sessions and the identity
sources are rows in the job store. So a setting that a login reads cannot be
repaired on a page that needs that login. When a line of `settings.env` is
bad, the web app uses the process environment alone. If that line held the
store settings, the app then opens the default SQLite file, which has no
accounts, and offers the setup page on the wrong database.

## Decision

**If an administrator can log in, Katra starts and the Settings page repairs
the setting. If not, Katra does not start.** The process then exits with a
message that names the setting. The operator corrects the value in the
environment or in `settings.env` and starts the process again. The operator
already needs that access for `KATRA_RECOVERY` (ADR 0138).

**Four settings stop the start, because a login reads each of them and none
has a safe replacement value.** They are the job store settings, the network
settings (ADR 0141), the secret key file (ADR 0150) and `KATRA_SETUP_CODE`
(ADR 0138). A failure of any other setting leaves the cell empty (ADR 0093),
and an administrator repairs it on the Settings page.

> **Amended by the maintainer's ruling on [#2437](https://github.com/mstarks01/katra/issues/2437) (2026-11-30).**
> `KATRA_RECOVERY` is a fifth setting that stops the start. A value that is not
> a whole number stops it, because the recovery of a lost administrator reads
> it and no other value is safe. So "the four" and "four settings" in this ADR
> mean these five settings.

**A bad line in `settings.env` stops the start only when it can hold one of
the four.** The parser gives the line number and the key of each bad line
(ADR 0092):

> **Amended by [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md).**
> Katra reads no `settings.env`, so this rule no longer applies. The four
> settings come only from the process environment, and the other settings are
> rows in the job store. So the operator corrects a setting that stops the
> start in the process environment, and each "Job storage" row of the
> Settings page tells the operator to set the value there.

- When the line names one of the four settings, Katra does not start.
- When the line has no key that the parser can read, such as a line with no
  `=`, Katra does not start, because the line can hold one of the four.
- When the line names any other key, Katra ignores the line and starts with the
  cell empty. The Settings page shows the line and its number, and a save
  removes it.

Katra never builds the store from the process environment alone when
`settings.env` exists.

**A session timeout outside its range takes the strictest value in its
range:** 5 minutes idle and 1 hour absolute (ADR 0139). A typing error can then
never make a session last longer than the operator wanted. Katra logs an error
line, the Settings page shows the bad value and the value in force, and each
administration page shows a banner until an administrator corrects it.

**The Settings page shows the job store settings and does not change them.**
Each "Job storage" row shows the value and its source, and a line that tells
the operator to set the value in the environment or in `settings.env` and to
start the process again. A save refuses a store key. Katra copies no data
between stores, so a new store setting opens a database that holds other
accounts or none.

**While the cell is empty, a login serves only the pages that read the
store.**

- Login and logout work for every role: the passkey login, the OIDC callback,
  back-channel logout, an Invitation, a Link Code, the Setup Code and
  `KATRA_RECOVERY`.
- A `member` gets a plain page on every other page. The page says that the
  service is not ready, tells the member to ask an administrator, and has a
  "Log out" control. It names no vendor and no variable.
- An `administrator` gets the Settings page with its diagnostic, and the
  Accounts, Machine Accounts, API Keys, Sign-in, Teams, Sessions and
  Audit pages. Each of these pages shows a banner that says the Deployment does
  not load and links to the Settings page. The framework page needs the
  carried frameworks, so it shows the plain page.
- The work pages answer "not ready" for each role: runs, reports, files,
  controls and `/analyze`. A running job keeps the runner that admitted it and
  ends normally (ADR 0093).

> **Amended by the maintainer's ruling on [#2437](https://github.com/mstarks01/katra/issues/2437) (2026-11-30).**
> The stop of a running job stays open while the cell is empty, because the
> job spends paid model calls until it ends. The stop reads only the job store
> and the running task, under the same ownership check. Each other work route
> answers "not ready", the delete and the event stream of a job too.

> **Amended by the maintainer's ruling on [#2446](https://github.com/mstarks01/katra/issues/2446) (2026-12-01).**
> The framework page needs the carried frameworks. While the cell is empty, an
> `administrator` gets the diagnostic page there, and its JSON routes answer
> "not ready". A `member` holds no permission of the page, so a `member` gets
> `403` there, as on each other administration page.

A first run has no tiers and no vendor keys, so its cell is empty. The setup
of ADR 0138 reads only the four settings, so the setup works, and the first
administrator then goes to the Settings page.

## Considered options

- **Stop the start on each bad setting.** Rejected: an administrator who can
  log in then needs the operator for each typing error in a model tier or a
  vendor key.
- **Stop the start on each bad line of `settings.env`.** Rejected: an upgrade
  that renames a variable then stops the start, although an administrator can
  log in and remove the line.
- **Start on the process environment when `settings.env` is bad.** Rejected: it
  can open the default store in place of the configured store, and offer the
  setup page on a database with no accounts.
- **A repair page for the store, behind the Setup Code.** Rejected: the
  operator who reads the code in the log can also set the environment, and the
  page would be a second way to change the store with no account.
- **The default session timeouts in place of a bad value.** Rejected: the
  default idle timeout is the longest one in its range, so a typing error in a
  strict policy would make the policy loose.
- **A member keeps the pages that read only the store**, such as the Sessions
  page and the passkeys. Rejected: a broken Deployment is short, and each such
  page needs a test of the empty cell for little use.

## Consequences

An operator who sets the store, the network or the secret key file wrong must
correct it outside Katra. A container platform with no shell still allows a
change of the environment. An administrator can repair each setting that the
Settings page shows, except two kinds. The page shows the store settings
read-only. The page changes the network settings through a Pending Change
(ADR 0141), but a bad network setting in force stops the start.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has no Pending Change of the network settings. The
> Settings page shows the network settings read-only, as it shows the store
> settings, and only the process environment sets them.

A test starts the app with a bad value for each of
the four settings and checks that the start stops, and with a bad value for
one other setting and checks that an administrator can log in.
