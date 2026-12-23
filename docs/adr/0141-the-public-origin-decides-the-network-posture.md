# 141. The public origin decides the network posture, and a change of it is a Pending Change

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2411](https://github.com/mstarks01/katra/issues/2411), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amended by**: [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md),
  [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  [ADR 0177](0177-a-platform-that-terminates-tls-is-a-stated-network-setting.md),
  the maintainer's ruling on
  [#2437](https://github.com/mstarks01/katra/issues/2437) (2026-11-30),
  the maintainer's ruling on
  [#2464](https://github.com/mstarks01/katra/issues/2464) (2026-12-01),
  the maintainer's ruling on
  [#2513](https://github.com/mstarks01/katra/issues/2513) (2026-12-04)

## Context

The web app serves the network itself, and a login is required on every bind.
The session cookies are `__Host-` and `Secure` (ADR 0139). A browser sends a
`Secure` cookie and the `Sec-Fetch-Site` header only to an `https` origin or to
`localhost`. A plain `docker run` must work with setup in the web UI and no
required CLI step. In a container, the app must listen on `0.0.0.0`, but the
browser on the host still opens `http://localhost:<port>`. So the listen
address does not tell the app whether the browser has `https`. The target is
ASVS 5.0 level 2.

## Decision

**The Public Origin is the one setting that starts the posture.** It is the
scheme, the host and the port at which people reach the web app. The bind is a
separate setting, and it chooses only where the socket listens. The default
origin is `http://localhost:<port>`, and the default bind is `127.0.0.1`. A
container image binds `0.0.0.0` and keeps the `localhost` origin. The
documented quick-start command publishes the port on the host's loopback only,
as `docker run -p 127.0.0.1:8000:8000`, so only the host computer reaches a
first install. The `Host` allow list is the origin's host, and the OIDC redirect URI is the origin plus the
callback path. No forwarded header sets the scheme or the host.

**The app can serve TLS itself, and a proxy is optional.** The app reads a
certificate file and a key file under the `*_FILE` rules, with TLS 1.2 as the
minimum version. An `https` origin with a non-loopback bind requires the app's
own TLS, so the hop from a proxy to the app is TLS too (ASVS 12.3.3). An
`https` origin with a loopback bind can run plain `http` behind a proxy on the
same host. A new certificate takes effect when the listener starts again.

> **Amended by [ADR 0177](0177-a-platform-that-terminates-tls-is-a-stated-network-setting.md).**
> `KATRA_TLS_TERMINATION=platform` states that a platform in front of the
> app, such as Cloud Run, terminates TLS. With it, an `https` origin on a bind
> that is not loopback runs plain `http` with no certificate file and no key
> file, and the start logs a warning. ADR 0177 records the hop into the
> container as an exception to ASVS 12.3.3.

**The app trusts one forwarded header, from listed peers only.** The app turns
off the `uvicorn` `proxy_headers`. One module reads `X-Forwarded-For` only when
the TCP peer is on the trusted proxy list. It takes the rightmost address that
is not a listed proxy. The list is empty by default.

**The startup refuses a wrong configuration.** The process exits with a message
that names the setting, unless each of these is true:

1. The origin is `http` or `https`, with a host, an optional port and nothing
   else.
2. An `http` origin has the host `localhost`, and an `https` origin has a DNS
   name as its host. A passkey cannot belong to an IP address (ADR 0151).
3. An `https` origin with a non-loopback bind has a certificate file and a key
   file that match. The group and other users cannot read the key file.
4. The trusted proxy list does not hold `0.0.0.0/0` or `::/0`.
5. The certificate names the origin's host.

> **Amended by the maintainer's ruling on [#2437](https://github.com/mstarks01/katra/issues/2437) (2026-11-30).**
> The key file follows the rule of each other secret file (ADR 0092): other
> users cannot read it, and the group and other users cannot write it. The
> group can read it, so that a Kubernetes `fsGroup` mount works. The app loads
> the certificate and the key that the check read, and does not open the
> paths again.
>
> A sixth check stops the start, by the same ruling: an `http` origin with a
> certificate file or a key file. The browser opens `http`, and the app then
> serves only TLS, so no page loads.

An `http` `localhost` origin with a non-loopback bind is allowed, because a
container needs it. The startup writes one log line that names the bind and
the origin.

> **Amended by the maintainer's ruling on [#2513](https://github.com/mstarks01/katra/issues/2513) (2026-12-04).**
> The startup also logs a warning for an `http` origin with a non-loopback
> bind: publish the port on `127.0.0.1` only, or set an `https` origin. The
> app cannot see how the host publishes the port, because the address
> translation of Docker gives a local client and a remote client the same
> peer address. The `compose.yaml` of the repository publishes the port on
> `127.0.0.1:8000`, and the first-run guide gives it as the first way to run
> the image.

**A change of the network settings on the Settings page is a Pending Change.** The
network settings are the origin, the bind, the certificate file, the key file
and the trusted proxy list. The save runs the same check function as the
startup. The app then swaps its listener in the same process, and the swap
stops no job. The page shows the new URL and a 10-minute timer. The
administrator confirms the change by an administrator login on the new origin.
A passkey belongs to the old host, so the page gives a one-time code, and
the administrator registers a passkey on the new origin with it (ADR 0151).
That login proves DNS, TLS, the proxy and the identity provider's redirect URI
together. The guide for a network install states that each browser must trust
the certificate, because a browser refuses a passkey on a page with a
certificate warning. Without the confirmation, the app goes back to the last confirmed
settings, which it keeps in a separate record, and logs the revert. A process
start ignores unconfirmed values. A network change needs the permission
`network.change`, which needs a recent login (ADR 0139), because its one-time
code registers an administrator passkey. The one-time code names its pending
row. A confirmation and a revert each change that row only while it is
pending, so only one of them takes effect, and a code for an earlier change
fails.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has no network change on the Settings page. The network
> settings come only from the process environment, the page shows them
> read-only, and a change needs a restart. The Pending Change, the one-time
> code, the origin that serves only the confirmation, the revert and
> `network.change` are not built. A change of the host ends each passkey of
> the old host, and the operator recovers through a new `KATRA_RECOVERY`
> number and Link Codes (ADR 0151). A network variable in the environment
overrides the page, and the page shows that setting read-only.

> **Amended by [ADR 0153](0153-each-instance-reads-the-deployment-settings-from-the-job-store.md).**
> The network settings are rows in the job store. Each instance applies a new
> network revision when it reads it, and a confirmation or a revert writes a new
> revision. An environment variable overrides the row.

**Until the confirmation, the new origin serves only the confirmation.** The
confirmation page and its passkey registration work there. Each other login
gets a page that says that the address is changing and asks the person to try
again in a few minutes. While the change is pending, each administrator page
shows a banner. The banner names the change, the one action that keeps it, the
time that is left and the settings that come back without it.

**The CSRF and frame controls stay.** Each write requires `Sec-Fetch-Site:
same-origin`, with no `Origin` fallback. Each page sends `frame-ancestors
'none'`. A table in code exempts the back-channel logout route and names its
own credential, the logout token. A test fails on a writing route that has
neither the check nor a row in that table.

> **Amended by the maintainer's ruling on [#2464](https://github.com/mstarks01/katra/issues/2464) (2026-12-01).**
> The table also exempts each `/v1` write, and names its credentials: the
> bearer token, and the `/v1` token that links a Principal to a Machine
> Account. A browser does not attach a bearer token to a request by itself,
> so another site cannot send one for the person. A machine client does not
> send `Sec-Fetch-Site`. The guard of each app reads the table, and a test
> holds each `/v1` write to the exemption and each other write, except the
> back-channel logout, to the check.

**HSTS follows the confirmation.** On a confirmed `https` origin, each response
carries `Strict-Transport-Security: max-age=31536000; includeSubDomains`. A
Pending Change sends no HSTS, so a reverted change leaves no HSTS record in a
browser.
The app never sends `preload`.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> HSTS goes on each response of an `https` origin, because no change waits for
> a confirmation.

## Considered options

- **The bind starts the posture: a non-loopback bind requires `https`.**
  Rejected: a container must bind `0.0.0.0`, so a plain `docker run` on
  `localhost` then needs a certificate.
- **TLS at a proxy only.** Rejected: the hop from a proxy in another container
  to the app is then plain `http`, and ASVS 12.3.3 refuses it at level 2.
- **`X-Forwarded-Proto` and `X-Forwarded-Host` from a trusted proxy.**
  Rejected: the origin already states both, and a second source of the scheme
  or the host can disagree with it.
- **The network settings in the environment only.** Rejected: an install
  outside a container then needs a restart for each network change, and the
  Pending Change removes the lockout risk that made this option attractive.
- **A quick-start command that publishes the port on all host interfaces.**
  Rejected: a program on the network can then send `Host: localhost` and reach
  the setup and login pages over plain `http`.
- **An `Origin` header check where `Sec-Fetch-Site` is absent.** Rejected: each
  current browser sends `Sec-Fetch-Site`, and a second accepted path is a
  second rule to keep correct.

## Consequences

The app cannot use a private key that only an HSM holds, because Python's `ssl`
module loads a key from a file. Such a key needs a PKCS#11 proxy on the same
host, with a loopback bind. A tool such as Keyfactor that delivers the
certificate and the key as files works. In a container, a move to the network
needs a new `docker run` that publishes the port on the network and passes the
certificate settings. An operator who publishes the port on all host
interfaces with an `http` origin exposes the login and setup pages over plain
`http`, and the `Host` check refuses only a request that names another host. A proxy must append the
peer address to `X-Forwarded-For`, and the documentation gives the line for
each common proxy. Each change and each revert of the network settings writes
an audit record in the format that the audit ticket decides.
