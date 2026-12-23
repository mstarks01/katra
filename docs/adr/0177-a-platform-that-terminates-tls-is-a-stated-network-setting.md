# 177. A platform that terminates TLS in front of the app is a stated network setting

- **Status**: accepted
- **Date**: 2026-12-22
- **Effort**: the maintainer's ruling of 2026-12-22, which chose one setting
  over a proxy process inside a custom image
- **Amends**: [ADR 0141](0141-the-public-origin-decides-the-network-posture.md)

## Context

The operator must run Katra in one Cloud Run container. ADR 0141 refuses an
`https` Public Origin on a bind that is not loopback unless the app serves TLS
itself, so that the hop from a proxy to the app is TLS too (ASVS 12.3.3).

The Cloud Run container contract
(<https://docs.cloud.google.com/run/docs/container-contract>, read on
2026-12-22) gives three facts. Cloud Run terminates TLS for HTTPS and sends
each request to the container as HTTP/1 or gRPC with no TLS. The container
must not implement TLS itself. The ingress container must listen on
`0.0.0.0`, and must not listen on `127.0.0.1`.

So no configuration of ADR 0141 runs in one Cloud Run container with an
`https` origin. An `https` origin on `0.0.0.0` needs the app's own TLS, and
Cloud Run sends no TLS. A loopback bind receives no request from Cloud Run.
A second container in the same instance, a proxy on `0.0.0.0`, can send
requests to the app on a loopback bind, but the operator requires one
container.

Google does not document how it protects the last hop into the instance.
The security overview of Cloud Run
(<https://docs.cloud.google.com/run/docs/securing/security>) says that the
Google Front End sends the request to Cloud Run on an encrypted channel in the
region, and that a zonal HTTP proxy sends it to the instance. The page on
encryption in transit
(<https://docs.cloud.google.com/docs/security/encryption-in-transit>) says that
ALTS protects the hop from the Google Front End to a Google Cloud service. A
Cloud Run app is a customer application, not a Google Cloud service. This ADR
does not claim ALTS or any other protection for the hop from the zonal proxy
into the container.

## Decision

**`KATRA_TLS_TERMINATION` states where TLS terminates.** It is a network
setting. Only the process environment sets it, and the Settings page shows it
read-only with its source, as ADR 0154 says for each network setting. Its
values are a closed set:

- `app`, the default, and the value of an unset or empty variable. Each check
  of ADR 0141 holds.
- `platform`. A platform in front of the app, such as Cloud Run, terminates
  TLS. The app serves plain `http` on its bind.

Any other value stops the start. The value reads as each other closed
setting reads (`katra.store_settings.closed_setting`): the check strips white
space and ignores the case.

**Code decides each combination.** With `app`, the start check is the check of
ADR 0141. With `platform`:

| Public Origin | Bind | Certificate or key file | Result |
| --- | --- | --- | --- |
| `http` | any | any | The start stops. An `http` origin has no TLS for a platform to terminate. |
| `https` | any | one or both set | The start stops. The platform terminates TLS, so the app serves no TLS of its own. |
| `https` | not loopback | neither set | The start passes. The app serves plain `http`, and the start logs a warning. |
| `https` | loopback | neither set | The start passes with no warning. ADR 0141 already allows a plain `http` loopback bind behind a proxy on the same host, so the setting changes nothing there. |

**The start logs a warning on a bind that is not loopback.** The warning names
`KATRA_TLS_TERMINATION`, the bind and the port, and tells the operator to make
sure that only the platform can reach the port. The app cannot see who
reaches the port.

**The `https` origin keeps its other rules.** The `Host` check, HSTS, the
`__Host-` and `Secure` cookies and the passkey host all follow the origin,
because the browser opens `https` at the platform.

**The `/v1` app does not read the setting.** The `/v1` app reads only the
trusted proxy list of the network settings, and the operator starts its
`uvicorn` with the TLS options of `uvicorn`.

## The exception to ASVS 12.3.3

ASVS 12.3.3, at level 2, asks for encryption in transit, TLS or a different
suitable mechanism, on each connection between the internal HTTP services of
an application, with no fall back to plain text. With `platform`, the app
receives plain `http` in the container. The deployment then meets 12.3.3 only
where the platform encrypts the hop into the container, and the operator must
check that for each platform. For Cloud Run, Google does not document that protection, so this
ADR records the hop as an exception and does not claim that 12.3.3 holds.

On a normal server, `platform` exposes plain `http` on the network. Set it
only where the platform is the only path to the port, as on Cloud Run.

## Considered options

- **A second container in the same Cloud Run service, a proxy on `0.0.0.0`
  that sends requests to the app on a loopback bind.** It works under ADR 0141
  with no change, but it needs more than one container, and the operator
  requires one container. The proxy also terminates no TLS of the client.
- **A proxy process inside a custom image.** A proxy in the container
  terminates no TLS of the client, because Cloud Run sends plain `http`, so it
  adds a process and a hop and no protection. Rejected by the maintainer's
  ruling.
- **Accept an `https` origin on any bind with no TLS, and no setting.**
  Rejected: an operator on a normal server then exposes plain `http` with no
  step on purpose.
- **Read the `PORT` variable of Cloud Run.** Rejected: the app reads
  `KATRA_PORT`, and the operator sets it to the port of Cloud Run or deploys
  with `--port`. A second port variable is a second reader of one fact.

## Consequences

An operator can run the web app in one Cloud Run container with an `https`
origin. The operator sets `KATRA_TLS_TERMINATION=platform`, `KATRA_BIND=0.0.0.0`
and `KATRA_PORT` to the port of Cloud Run.

The client address of the rate limit behind the front end of Cloud Run is not
measured. The app reads `X-Forwarded-For` only from a peer on
`KATRA_TRUSTED_PROXIES`, and takes the rightmost address that is not a listed
proxy. Nobody has run Katra on Cloud Run, so the operator must check the peer
address and the header before wider use.
