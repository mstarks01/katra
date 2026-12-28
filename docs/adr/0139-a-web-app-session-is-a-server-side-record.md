# 139. A web app session is a server-side record

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2410](https://github.com/mstarks01/katra/issues/2410), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amended by**: [ADR 0152](0152-katra-starts-when-an-administrator-can-log-in-to-repair-a-setting.md),
  [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  [#2438](https://github.com/mstarks01/katra/issues/2438), by a ruling of the
  maintainer, [#2441](https://github.com/mstarks01/katra/issues/2441),
  [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md),
  [#2510](https://github.com/mstarks01/katra/issues/2510), by a ruling of the maintainer
- **Amended by**: [#2444](https://github.com/mstarks01/katra/issues/2444), by a
  ruling of the maintainer, under which an account delete needs a recent login

## Context

The web app serves more than one person, and a login is required on every
bind. An administrator can disable an account or change its role, and a source
with a group mapping sets the role at each login (ADR 0137). Many company
providers, such as Entra ID, AD FS and PingOne, cannot tell the app about a
logout or a disable. So the app's own **Session** is the control that ends
access. The target is ASVS 5.0 level 2, plus the level 3 rows that cost almost
nothing.

## Decision

**A session is a row in the job store, and each request reads the row and the
Account.** The cookie holds only a random 256-bit session ID, and the row holds
a SHA-256 digest of it. The row records the Account, the Principal that logged
in, the passkey that logged in on the passkey source, the `amr` and `acr` of an
OIDC login, the login time, the last-use time, the provider's `sid` and `sub`,
and a short browser label such as "Firefox on Windows". With the `memory` job store,
a restart ends all sessions.

**Two cookies carry the login.** Both are `__Host-`, `Secure`, `HttpOnly`,
`Path=/` and `SameSite=Lax`. `__Host-katra-login` holds the ID of a login
record for 10 minutes. `__Host-katra-session` holds the session ID and has no
`Max-Age`. Each login makes a new session ID and ends the old one. The
`Sec-Fetch-Site: same-origin` check on each write stays the CSRF control.

**The server enforces two timeouts.** The idle timeout is 1 hour by default and
5 minutes to 1 hour in range. A request writes the last-use time of its
session only where the stored one is a minute old or older. So most requests
take no write lock of the database. A session can end up to a minute before
its idle timeout. The absolute lifetime is 8 hours by default and
1 to 24 hours in range. An administrator sets both as `install` Deployment
Settings, and the service refuses a value outside the range. At the end of a
session the person goes back to the provider, which applies its own policy
again.

> **Amended by [ADR 0152](0152-katra-starts-when-an-administrator-can-log-in-to-repair-a-setting.md).**
> A value outside the range takes the strictest value in the
> range, and the Settings page shows it for a repair.

**An end of a session never stops a job.** The job belongs to the Account. The
event stream reads the session row before each event and every 30 seconds, and
it closes with a `session-ended` event when the session has ended. A refused
submit gets `401` with the reason `session-ended`. The page keeps the typed
form in the tab, with the account ID, and restores it after a new login of the
same account only. Before each batch of events, the stream also runs the check
of ADR 0149 for its job again, so a role change, a disable or a move of the
work closes it too.

**A change takes effect at the next request.** A disable or a delete of an
account deletes all its session rows. A disable of an identity source, or the
removal of a Principal, ends each session that came through it. A link that
binds the account to a source with a group mapping ends each session of the
account's other Principals (ADR 0147). A role change by an administrator
applies at the next request. A group mapping sets the role at the next login.

**The `administrator` role needs a session whose login met the MFA rule of its
source.** The check of ADR 0149 gives a session the `administrator`
permissions only when the session's `amr` and `acr` meet the current MFA rule
of its source (ADR 0137). A passkey login always meets it (ADR 0151). Another
session of an `administrator` account acts with the `member` permissions, and
an administrator page asks for a new login. So a promotion, or a stricter MFA
rule, never raises a session whose login did not pass the rule.

**Logout ends the Katra session only.** Each page has a "Log out" control. The
logged-out page links to the provider's `end_session_endpoint` when one exists,
and the provider asks the person to confirm. Each identity source has a
back-channel logout endpoint, which ends only the sessions of that source
that match the token's `sid`, or its `sub`. A `sid` from one provider never
ends a session of another source.

> **Amended by [#2441](https://github.com/mstarks01/katra/issues/2441).** A
> logout token that holds both a `sid` and a `sub` ends only the sessions of
> its source that match both. The session keeps the `sid` as the provider sent
> it, and a login whose `sid` is longer than 1,024 characters is refused.

**Each account holds at most 10 sessions.** The 11th login ends the oldest. A
person sees their sessions on a Sessions page and can end them. An
administrator can end the sessions of one account, or of the whole install.

**Some actions need a login in the last 15 minutes.** These are a change to an
identity source (with its group mapping and MFA rule), a Principal link or
unlink, a passkey addition or removal, and the "End" buttons of the
Sessions page. Each action that makes a way in that outlives the session also
needs one: an Invitation, a Link Code, an API Key, a role change and a change
of the network settings (ADR 0141). Without it, a stolen session could make a
lasting way in for the thief. A refused write gets `401` with the reason
`reauth-required`. Katra then sends the person through the provider with
`prompt=login` (ADR 0140), or asks for a passkey again on the passkey source
(ADR 0151). A page with such a write asks for the login when it opens if less
than 5 minutes remain. No other Deployment Setting needs a recent login.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has no network change on the Settings page, so the list
> holds no change of the network settings, and no permission `network.change`
> exists.

> **Amended by [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md).**
> The reset of the lost secrets on the Settings page also needs a recent
> login: the permission `settings.delete` requires one.

> **Amended by [#2438](https://github.com/mstarks01/katra/issues/2438).** By a
> ruling of the maintainer, the disable and the re-enable of an account also
> need a login in the last 15 minutes: the permission `accounts.status.change`
> holds both.

> **Amended by [#2441](https://github.com/mstarks01/katra/issues/2441).** A
> provider can log a person in with no prompt while its own session lasts. So
> the 15 minutes of an OIDC session start at the earlier of the login and the
> ID Token's `auth_time`, and an ID Token with no `auth_time` gives no recent
> login. The idle timeout and the lifetime still start at the login.

> **Amended by [#2444](https://github.com/mstarks01/katra/issues/2444).** By a
> ruling of the maintainer, an account delete also needs a login in the last
> 15 minutes: the permission `accounts.delete` holds it.

> **Amended by [#2510](https://github.com/mstarks01/katra/issues/2510).** By a ruling of the maintainer, each
> administrator action needs a login in the last 15 minutes, except a read and
> a revoke. So a change of any Deployment Setting needs one. A change of a
> vendor or a vendor key sends each later job to the account of that vendor. A revoke of an Invitation, a Link Code or an API Key needs
> none, so an administrator revokes a leaked credential at once. A stop of a
> running job is a revoke too, because the job spends paid model calls until
> it ends (ADR 0149). The end of
> another account's sessions and the removal of its passkey are not revokes:
> they take a person's login away, and they still need the recent login. Each
> permission states its effect, a read, a change or a revoke, and code derives
> the rule from the effect and the roles. So a new administrator permission
> needs a recent login unless its row says otherwise.

## Documented deviations

- **No new session ID at a role change.** The OWASP Session Management Cheat
  Sheet asks for one. That rule stops session fixation. Katra makes a session ID
  only after a provider login, so nobody can plant one.
- **A logout token without `typ` is accepted.** ASVS 10.5.5 requires the type
  `logout+jwt`, and the Back-Channel Logout spec notes that many providers leave
  it out. The endpoint refuses a wrong `typ` and accepts an absent one.
- **A login in the last 15 minutes counts as the new login that ASVS 7.5.2
  asks for before a session ends.** Without the window, each "End" click needs
  a full provider login.

## Considered options

- **A signed cookie (Starlette `SessionMiddleware`).** Rejected: an early end
  needs a "not before" time for each account, a role stays in the cookie, and
  it signs with HMAC-SHA1 by default.
- **A `Strict` session cookie, or a `Lax` and `Strict` pair.** Rejected: the
  provider's callback and a link from email are cross-site, so a `Strict`
  cookie does not arrive. The `Sec-Fetch-Site` check already covers each write.
- **A provider logout at each Katra logout.** Rejected: with a company provider
  it also ends the person's other company apps in that browser.
- **A recent login for each Deployment Setting.** Rejected: ASVS puts it at
  level 3, and the maintainer wants the friendliest design within level 2.

  > **Amended by [#2510](https://github.com/mstarks01/katra/issues/2510).** The maintainer chose this option: each
  > administrator action but a read and a revoke needs a recent login.

## Consequences

A non-loopback bind must serve `https`, or the browser refuses the cookies and
nobody can log in. With a group mapping, a person removed from the
administrator group can keep the role until the absolute lifetime ends, unless
the provider sends a back-channel logout. Each session event writes an audit
record in the format that the audit ticket decides.
