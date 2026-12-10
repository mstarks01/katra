# 171. The Frameworks page saves the carried set and the restrictions in one transaction

- **Status**: accepted
- **Date**: 2026-12-10
- **Effort**: [#2670](https://github.com/mstarks01/katra/issues/2670), map
  [#2665](https://github.com/mstarks01/katra/issues/2665)
- **Amends**: [ADR 0148](0148-a-framework-is-open-to-every-account-until-an-administrator-restricts-it.md),
  whose "Remove the restriction" action becomes the choice "Every account",
  and [ADR 0152](0152-katra-starts-when-an-administrator-can-log-in-to-repair-a-setting.md),
  whose framework page answers "not ready" while the cell is empty
- **Relates to**: [ADR 0093](0093-the-first-run-app-swaps-its-deployment-live.md),
  [ADR 0145](0145-an-audit-record-is-a-chained-row-and-a-json-log-line.md),
  [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md)
- **Evidence**: `tests/test_frameworks_page.py` (`TestOneSave`,
  `TestTheCheck`), `tests/test_browser.py`
  (`test_one_save_confirms_both_kinds_of_change_and_writes_them`)

## Context

Two pages held the frameworks. The Settings page held "Frameworks carried", a
Deployment Setting in the settings rows. The Framework access page held each
**Framework Restriction**, a record of the audience tables, and wrote each
change at once. The map #2665 merges them into one Frameworks page with one
save bar. One save then holds two kinds of change, and they live in two
stores of one database: the settings rows, with a revision and a swap of the
cell, and the restriction tables. A save that wrote one kind and not the other
would leave a state that the administrator never confirmed.

## Decision

**One save writes the carried set and each restriction in one transaction,
or writes nothing.** `POST /frameworks` takes the settings revision that the
page loaded, the new carried set or no carried change, and the new access
rule of each framework that changes: an audience, or `null` for "every
account". A save that changes the carried set runs the check of a Settings
save, under the lock of the cell (`webapp.settings_save.apply_save`). The
transaction of `SettingsRows.save` then writes the settings row, the revision
and the `settings_changed` record, and after them each restriction and its
`restriction_changed` or `restriction_removed` record
(`katra.audiences.write_restrictions`). A refusal in the second write raises, and
the whole transaction rolls back; the swap does not run. A save of access
rules alone writes them in one transaction of the audience store, and keeps
the settings revision.

**A save with no change of a settings row keeps the revision.**
`SettingsRows.save` with no row change writes only the other rows and raises
no revision, so another open Settings page does not get a needless conflict.

**The check writes nothing and gives each change with its value now.**
`POST /frameworks/check` checks each audience against the stored Teams and
accounts, runs the check of a Settings save for a carried change, and gives
the audience now of each restriction that changes, with the effects of the
Settings check. The page shows each change as old → new before the save.

**A carried change also needs `settings.change`.** The route row of the save
names `framework_restrictions.change`. Where the body changes the carried
set, the route checks `settings.change` too, through the same check as the
route guard. Both are administrator changes, so each needs a recent login
(ADR 0139).

**The Frameworks page reads the store and the settings rows, never the
cell.** The family `framework_restrictions` leaves `DEPLOYMENT_FAMILIES`. An
administrator can repair a carried set that does not load while the
Deployment is empty. This amends ADR 0152, where the framework page answered
"not ready".

**The page shows each framework of the registry.** A section exists for each
name of `FRAMEWORK_NAMES`, carried or not. A save refuses a framework name
that the registry does not hold. A restriction of a framework that the
deployment does not carry stays, as ADR 0148 decides, and the page shows no
"Who can run it" for that framework.

**"Every account" removes the restriction.** It is the one action that opens
a restricted framework again, in place of "Remove the restriction". The save
confirmation shows it as "Only … → Every account".

**A restriction has no revision.** A save names the settings revision, so a
carried change over a newer settings save is a `409`. Two saves of one access
rule keep the last one, as the separate writes did before.

Code decides each part of this rule. No model decides any part of it.

## Considered options

- **Two saves in a row, the settings first.** Rejected: a refusal of the
  second write leaves the first written, which the administrator did not
  confirm alone.
- **The restrictions as settings rows.** Rejected: a restriction is keyed by a
  framework name that can outlive the registry (ADR 0148), and the audience
  references Teams and accounts by foreign key.
- **A revision for the restrictions.** Rejected for now: no earlier page had
  one, and the page reads the audience now in the check.
