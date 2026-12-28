# 151. A person logs in with a passkey, and a program with an API Key

- **Status**: accepted
- **Date**: 2026-11-28
- **Effort**: [#2424](https://github.com/mstarks01/katra/issues/2424), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Relates to**: [ADR 0137](0137-an-identity-source-admits-people-by-invitation-or-by-group.md),
  [ADR 0138](0138-the-first-administrator-presents-a-setup-code.md),
  [ADR 0139](0139-a-web-app-session-is-a-server-side-record.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0143](0143-an-accounts-work-outlives-each-administrative-change.md),
  [ADR 0144](0144-a-change-of-identity-provider-links-each-account-and-moves-no-work.md),
  [ADR 0145](0145-an-audit-record-is-a-chained-row-and-a-json-log-line.md),
  [ADR 0146](0146-v1-serves-only-machine-accounts.md),
  [ADR 0147](0147-a-link-replaces-a-principal-on-the-same-source-and-a-removal-keeps-a-mark.md)
- **Amended by**: [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md),
  [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  the maintainer's ruling on
  [#2464](https://github.com/mstarks01/katra/issues/2464) (2026-12-01),
  the maintainer's ruling of 2026-12-03 on the limiter rows,
  [#2523](https://github.com/mstarks01/katra/issues/2523) (the `answer_posts` row)
- **Amended by**: [#2680](https://github.com/mstarks01/katra/issues/2680) (the
  `vendor_tests` row)

## Context

Katra must log a person in when the install has no external identity provider,
and it must let a **Machine Account** call `/v1` (ADR 0146). In both cases the
service is the provider: no other system checks the person or gives a second
factor. A secret that a person can copy works from any browser until somebody
replaces it, and a person can type it into a page that imitates Katra. A
**Passkey** gives no such secret: the person's device keeps the private key,
and the service stores only the public key. ASVS 5.0 level 2 is the target.

## Decision

**The passkey source logs a person in with WebAuthn.** The `webauthn` library
(py_webauthn) makes the options and checks each registration and each login,
and Katra stores the result. Each passkey row holds the credential ID, the
public key, the sign count, the transports, a name that the person gives, and
the times of the create and the last use. The RP ID is the host of the
**Public Origin**, and the service checks that each response names the Public
Origin, port included (ADR 0141). Each registration and each login uses a new
32-byte challenge from the operating system's secure random source. The
session record of ADR 0139 holds the challenge, and the service accepts it
once. The options require user verification and a discoverable credential, ask
for no attestation, and allow ES256, EdDSA and RS256. The login page has no
name field: the credential names the account. When the stored sign count or
the new sign count is above zero and the new count is not larger, the service
refuses the login and writes an Audit Record. A passkey that always sends zero
logs in. An update of the stored count never lowers it.

**The passkey source gives an account one Principal, which holds at most 10
passkeys.** A person can keep a passkey on each device, a phone and a security
key. An added or a removed passkey is a change of credential, so it keeps no
**Removal Mark**. The source is always invitation only and has no group
mapping, so it never binds an account (ADR 0137). An **Invitation** and a
**Link Code** each open a passkey registration for their account.

**A person adds and removes passkeys after a recent login.** For this source a
recent login is a passkey login (ADR 0139). Each session row names the
passkey that started it, and a removal ends each session that names the
removed passkey. After an add or a removal, the page offers to end
each other session of the account (ASVS 7.4.3). The service refuses to remove
the last passkey of an account that has no other Principal. An administrator
removes any passkey of any account directly, under the guard of ADR 0143. For
a lost device, the administrator makes a Link Code, and the person registers a
new passkey with it. A new `KATRA_RECOVERY` number on this source makes a new
`administrator` account through the setup of ADR 0138. The old account keeps its work and comes back
through a Link Code. The Account page marks an account that a recovery made.

**The first administrator makes a passkey at the setup.** The setup of ADR
0138 asks for a name and a passkey, then asks for a second passkey, which the
person can skip. The setup then asks which source logs other people in: the
passkey source or an OIDC source.

**An administrator can keep a passkey account beside an OIDC account.** The
passkeys of an `administrator` account log in also while the passkey source is
off, so an install with an OIDC source keeps a login that does not depend on
the provider. Any administrator can make such an account with an Invitation
that opens a passkey registration, and the install sets no limit on their
number. A person who holds both has two accounts: a login through an open
provider source makes its own account, so the provider's group mapping never
binds the passkey account (ADR 0137). The Account page and the Accounts page
mark a passkey administrator account and show its last login. Each login to
it writes an Audit Record and a log line that mark it for an alert. A person
leaves one way in by a delete of the passkey account, or by a removal of the
provider Principal, which keeps a Removal Mark so that the next provider login
gets no new account (ADR 0147). The guard of ADR 0143 refuses a removal after
which no administrator can log in.

**The passkey source and an OIDC source can be on at the same time, and an
administrator turns the old one off.** Both stay on while people link their
accounts by themselves (ADR 0144). A person who logs in through an OIDC source
registers a passkey after a recent login through the session's own Principal.
A passkey login does not go through the provider, so while both are on, a
person whom the provider disables can still log in with a passkey. Each
administrator page then shows a banner that states this, gives the number of
accounts with no Principal on the OIDC source, and links to the turn-off of
the passkey source. An install with the passkey source serves a program
through an API Key (ADR 0146).

> **Amended by the maintainer's ruling on [#2464](https://github.com/mstarks01/katra/issues/2464) (2026-12-01).**
> A passkey belongs only to a Principal on the passkey source. The service
> refuses a passkey registration for a Principal on an OIDC source, and a
> passkey whose Principal is on an OIDC source does not log in. This holds for
> each OIDC account, with or without a group mapping. So a person who logs in
> through an OIDC source registers no passkey on that account in the first
> release (ADR 0154), and a passkey login cannot skip the provider's check of
> that person. A passkey that an OIDC Principal registered before this ruling
> stays in the store and logs in nobody.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> An install has one identity source for people. The passkeys of an
> `administrator` account log in also while an OIDC source is that source, so
> the overlap of two sources for people and its banner are not built.

**A change of the Public Origin's host ends each passkey for the old host.** A
passkey belongs to a host, not to a port. The Pending Change of ADR 0141 gives
the administrator a one-time code on the old origin, and the administrator
registers a passkey on the new origin with it. That registration is the login
that confirms the change. When the change ends with the confirmation, the
service removes each passkey of the old host, and each person who then has no
Principal comes back through a Link Code. The Settings page states the number
of those accounts before the change.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has no Pending Change of the network settings. A passkey
> row records its RP ID, and only the passkeys of the current host log in or
> count for the guard of ADR 0143. A change of the host at a restart therefore
> ends each passkey of the old host. The operator recovers through a new
> `KATRA_RECOVERY` number, and each other passkey account comes back through
> a Link Code.

**An API Key is a random value that the service stores as a digest.** The key
is `katra_api_` and 256 bits from the operating system's secure random source,
as 52 lowercase base32 characters. The service stores the SHA-256 of the full
key under a unique index, and the last 4 characters as a hint, such as
`katra_api_…x7qd`. One function issues a key and one function resolves a
presented key. `/v1` reads the key from `Authorization: Bearer` and tells it
from a JWT by the prefix. An unknown key and a revoked key get the same
refusal. A key goes only in that header, never in a URL, a cookie or a log
line. The page shows a new key once, with a "Copy" button.

**Each Machine Account holds at most 2 API Keys, and each API Key expires.**
Two keys let a rotation run with no downtime. The administrator chooses 30,
90 or 365 days at the create, and 90 is the default. The administration page
shows each key that expires in the next 14 days, and `/v1` refuses an expired
key with the reason `key-expired`.

**A rate limit counts the calls of each client address in a sliding
window.** One limiter module holds a table keyed by route, and each row
allows its calls in 10 minutes:

- The `login` row counts each refused passkey response, Invitation, Link
  Code, Setup Code and OIDC callback of an open login, and allows 10 refused
  attempts.
- The `v1` row counts each refused `/v1` credential, and allows 30 refused
  attempts.
- The `backchannel_logout` row counts each refused back-channel logout, and
  allows 10 refused attempts. Each one can send a request to the provider.
- The `login_options` row counts each start of a login: a passkey login, a
  login or an Invitation through an OIDC source, and a recent login. Each
  start writes a login record, so the row allows 30 starts.
- The `access` row counts each refusal of a known caller, and bounds the
  Audit Records of these refusals to 10 (ADR 0145). It refuses no request.

The address comes from the module of ADR 0141, and an IPv6 address counts by
its `/64`. The limiter keeps the times of the last calls for each address. The
`login`, `v1`, `backchannel_logout` and `login_options` rows answer `429` with a `Retry-After` until
the oldest time leaves the window.
The table lives in memory and holds at most 100,000 addresses, and a full
table drops the oldest address. The summary Audit Record of ADR 0145 records
each window that fills a row. A slow attack under the limit shows only
in the log lines, and the build spec documents a log query that finds it.

**A request that another site can cause never locks a login.** A page of
another site can send a request from the address of its visitor. So an OIDC
callback that matches no open login and a `/v1` request with no bearer count
on no row: neither guesses at a secret. A back-channel logout takes no
same-origin check, so its refusals count on a row that no login reads. Each
other route that counts on the `login` row needs `Sec-Fetch-Site:
same-origin`, an open login or a bearer token.

> **Amended by [#2523](https://github.com/mstarks01/katra/issues/2523).**
> The row `answer_posts` counts each post of an answer, an amendment
> or a correction by one account. It counts the owner ID of the account, not
> the client address, so one account cannot spread its posts over many
> addresses. The row allows 120 posts in 60 seconds. The page sends one post
> at a time, so a person who answers each question by hand stays under it. A
> post past the bound gets `429` with a `Retry-After`, and the row writes no
> Audit Record. The table of each row holds at most 100,000 keys: addresses,
> or owner IDs on this row.
>
> The row limits the count of posts and does not bound their CPU. At the
> ceiling of the answers that one job holds, one answer check takes about
> 1.2 s of CPU, so one account at the bound can keep the process busy for
> the whole window. The maintainer ruled on 2026-12-05 to keep this bound:
> an account must hold a login, and it must first store about 1,000 answers
> before one check costs that much.

> **Amended by [#2680](https://github.com/mstarks01/katra/issues/2680).**
> The row `vendor_tests` counts each access test of a vendor on the
> Settings page by one account, by its owner ID. Each test sends one request
> to a vendor with a saved key. The row allows 10 tests in 60 seconds. A test
> past the bound gets `429` with a `Retry-After`, and the row writes no Audit
> Record.

**The passkey source meets ASVS 6.3.3 at level 2.** The person holds the
device, and the device checks the person's PIN, fingerprint or face before it
signs. The service stores no password, so the password rows of ASVS 6.2 do not
apply. A Link Code checks a person who lost a device the same way as the first
Invitation (6.4.4). The build spec lists each way in: a passkey, an
Invitation, a Link Code, the Setup Code, `KATRA_RECOVERY` and an API Key on
`/v1` (6.3.4).

## Considered options

- **A Login Key: a random secret that the service makes and shows once.**
  Rejected: a copy works from any browser until somebody replaces it, a person
  can type it into a page that imitates Katra, and as one factor it does not
  meet ASVS 6.3.3.
- **A password that the person chooses, with a second factor.** Rejected:
  Katra then stores password hashes, checks each password against a breached
  list, and builds a second factor too.
- **No login on a `localhost` origin.** Rejected: the client sets the `Host`
  header, and inside a container a request from another computer can come from
  the same address as a request from the host. Each process on the computer
  could also use the install.
- **A password or a key when a device cannot make a passkey.** Rejected: that
  path becomes the weakest way in. A password manager extension, a security
  key or another computer covers the case.
- **Attestation that allows only listed devices.** Rejected: it refuses
  passkeys that a password manager or a phone syncs, and Katra has no device
  policy to enforce.
- **Passkey administrator accounts end when an OIDC source turns on.**
  Rejected: during a provider outage the only way back is then
  `KATRA_RECOVERY`, which needs shell access to the container.
- **Passkeys on an account that a provider's group mapping binds.** Rejected:
  a passkey login would skip the directory that sets the account's role, which
  ADR 0137 refuses.
- **A limit on the number of passkey administrator accounts.** Rejected: no
  outside rule needs one. Microsoft's guidance for Entra ID asks for at least
  two emergency accounts and sets no maximum, and a personal account shows in
  the audit log who logged in.
- **A change window with an end date of at most 30 days, after which the old
  source turns off by itself.** Rejected: the guard of ADR 0143 can refuse the
  turn-off when no administrator is present, and the banner puts the same
  decision in front of an administrator.
- **A slow hash for an API Key, such as Argon2.** Rejected: it protects a
  secret with little entropy. Nobody can guess a 256-bit random key offline,
  and a slow hash costs CPU on each `/v1` request.
- **A checksum in an API Key.** Rejected: a mistyped key already fails the
  lookup, and a checksum is one more format rule for two readers.
- **An API Key with no expiry.** Rejected: many people and tools read a CI
  secret, and an expiry limits how long a leaked key works.
- **A fixed window for the rate limit.** Rejected: an attacker who sends
  attempts on both sides of a boundary passes two times the limit.
- **A counter in the job store.** Rejected: each refused attempt then costs a
  database write.

## Consequences

A network install needs a DNS name and a certificate that each browser trusts,
because a browser refuses a passkey on an IP address and on a page with a
certificate warning. Firefox on Linux has no passkey store of its own, so a
person there needs a security key or a password manager extension. A passkey
that a phone or a password manager syncs is as safe as the account that syncs
it, and at level 3 such a passkey may not count as a hardware factor. A passkey
administrator account does not go through the provider, so the offboarding of
its holder must name it. While the passkey source is on beside an OIDC source,
a person whom the provider disables keeps a working passkey until an
administrator turns the passkey source off. The tests drive Chromium with a virtual
authenticator. An expired API Key stops a CI pipeline, and Katra sends no
email (ADR 0137), so only an administrator who opens the page sees the warning
before the expiry. A restart clears the rate limit table. When more than one
instance serves one origin, each instance keeps its own table, so the limit
for the origin is that number of times the limit of one instance.
