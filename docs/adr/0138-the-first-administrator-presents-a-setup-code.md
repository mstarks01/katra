# 138. The first administrator presents a setup code

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2406](https://github.com/mstarks01/katra/issues/2406), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amended by**: [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md),
  [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  [#2511](https://github.com/mstarks01/katra/issues/2511)
- **Amended by**: the maintainer's ruling of 2026-12-22, under which each Setup
  Code expires after 24 hours

## Context

An operator must be able to launch the container with no settings and finish
the setup in the web app. Until an administrator exists, a stranger who reaches
the port first must not be able to connect their own identity provider and take
the install.

## Decision

**The first administrator presents a Setup Code, and until the setup ends the
service serves only the setup page.** The code reaches the operator through a
channel that a stranger cannot see:

- If the Deployment Setting `KATRA_SETUP_CODE` holds a value, the setup page
  requires that value. The service refuses to start when the value is shorter
  than 32 characters.
- Otherwise the service makes a 256-bit code from the operating system's secure
  random source at each start, and writes a link to the log in the form
  `/setup#code=…`. The browser does not send the part after `#`, so the code
  stays out of access logs. A restart makes the earlier code invalid.

The setup page compares the code in constant time, under a rate limit. The
operator then makes the first `administrator` account with a passkey, and
chooses the identity source for other people: the passkey source or an OIDC
source (ADR 0151). The code then stops working.

**Recovery uses the same path, once for each number.** When no administrator
can log in, the operator sets `KATRA_RECOVERY` to a number larger than the
number of the last recovery, such as `1` for the first one, and restarts. The
service makes a new setup code, and the transaction that stores the code's
digest also stores the number in the `install` row. A start with a number that
is not larger than the stored number logs `recovery_ignored` at `WARNING` and
serves the install as normal. So a value that stays set, or an instance that
starts with no value, never opens a second recovery.

> **Amended by [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md).**
> The job store holds the digest of the one generated code, so each instance
> accepts it. An instance that finds a digest makes no new code. A start with
> a new `KATRA_RECOVERY` number, or a start that finds no live instance,
> replaces the digest.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release runs one instance and keeps no instance rows. So each
> start that finds no administrator makes a new Setup Code and replaces the
> stored digest, whether or not the store holds a digest.

> **Amended by [#2511](https://github.com/mstarks01/katra/issues/2511).**
> The Setup Code of a recovery stops working 24 hours after the start that
> opened it, and the log line gives that time. While an administrator can log
> in, no later start replaces the code, except one with a larger number.

> **Amended by the maintainer's ruling of 2026-12-22.** Each Setup Code
> expires, not only the code of a recovery. A code stops working 24 hours
> after the start that opened it, and the log line gives that time. A stored
> code with no expiry does not work. A restart is the way out: a start with no
> administrator makes a new random code, or gives the value of
> `KATRA_SETUP_CODE` a new life. With no code that works and no administrator,
> `/setup` answers a page that asks for a restart.
>
> While an administrator can log in on the host of the Public Origin, the
> setup is closed, and only the code of a recovery works. The setup page, the
> options and the transaction that makes the account read this rule, so a code
> also stops between the two steps of a setup. A start with an administrator
> deletes the digest of a code that does not work, and keeps the digest of a
> recovery until its expiry.

## Considered options

- **The first visitor becomes the administrator.** Rejected: a stranger can
  arrive first.
- **A default login.** Rejected: everybody knows the default.
- **Setup only from loopback.** Rejected: a container's port mapping makes the
  operator's browser look remote.
- **`KATRA_RECOVERY=1` as a flag, with a record that a start without the flag
  clears.** Rejected: with more than one instance, an instance that starts
  without the flag clears the record, and the next start of an instance with
  the flag opens a second recovery and logs a new setup code.
- **A command on the host that makes the code.** Rejected: a container platform
  can give the operator no shell.
- **A Deployment Setting that names the first administrator's issuer and
  `sub`.** Rejected: many providers make `sub` an opaque value that the person
  does not know before the first login.

## Consequences

A log collector that reads the container log sees the code, and the code works
until the setup ends or the code expires. The identity source is data that the
setup writes, so the service stores the source's client secret, and that secret
needs encryption at rest.
