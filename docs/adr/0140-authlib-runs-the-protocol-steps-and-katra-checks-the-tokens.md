# 140. Authlib runs the protocol steps, and Katra checks the tokens

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2410](https://github.com/mstarks01/katra/issues/2410), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Amends**: [ADR 0003](0003-no-privileged-vendor.md), whose algorithm allow
  list this fixes
- **Amended by**: [#2441](https://github.com/mstarks01/katra/issues/2441)

## Context

The web app becomes an OIDC relying party. Authlib is the one maintained Python
library with a Starlette integration, and Open WebUI, Airflow and Superset use
it. But Authlib does not compare the discovery `issuer` with the configured
issuer, it takes the ID Token algorithms from the provider's metadata, it does
not check the RFC 9207 `iss` parameter, and it has no code for a logout token.
Its Starlette client also keeps the login data in `request.session`. Katra's
`/v1` verifier in `src/katra/auth.py` already checks JWTs with PyJWT, with a
fixed algorithm allow list and keys from a configured JWKS. The maintainer
requires that the security code has review from outside this repository.

## Decision

**Authlib's low-level `httpx` client runs the protocol steps.** It builds the
authorization URL with `state`, `nonce` and a PKCE `S256` challenge, exchanges
the code and authenticates the client with `client_secret_basic` or
`client_secret_post`. Katra pins Authlib at 1.9.10 or later.

**Katra's session store holds the login record.** The record holds `state`,
`nonce`, the PKCE verifier, the identity source, the return page and a
reference to an Invitation or a setup mark. For a link or a test login of a
source, it also holds the session that starts it. It is single use and expires
after 10 minutes. Katra does not use `request.session`. The callback of a link
or a test login runs the check of ADR 0149 again for that session, and refuses
when the session ended or no longer holds the permission. So a person whom an
administrator demotes or disables during the provider login cannot finish it.

**A recent login checks the provider's login time.** The authorization request
of a recent login (ADR 0139) sends `prompt=login` and `max_age=0`. The
callback refuses an ID Token whose `auth_time` is absent, or more than 60
seconds earlier than the login record.

**The `/v1` PyJWT verifier checks each token.** One reader holds the algorithm
allow list and the key rules for both surfaces. The web app adds the `nonce`,
`azp` and exact `issuer` checks for an ID Token, and the `events` and absent
`nonce` checks for a logout token. The discovery `issuer` must equal the
configured issuer exactly, and the callback checks the RFC 9207 `iss` when the
provider advertises it.

**One function makes each request to an identity source.** The discovery
document, the JWKS, the token endpoint and the pushed authorization request
endpoint all go through it, also the JWKS fetch of the `/v1` verifier. The
function follows no redirect. It refuses a connection whose resolved address
is link-local (`169.254.0.0/16`, `fe80::/10`) or a cloud metadata address,
and it checks the address that the connection uses, so a DNS change after the
save does not pass. An administrator can point a source at a URL, so without
the check a source could reach the platform's metadata service and its
credentials. A private address stays allowed, because a company provider
often has one.

> **Amended by [#2441](https://github.com/mstarks01/katra/issues/2441).** The
> check also refuses a link-local or metadata IPv4 address inside a 6to4 or a
> NAT64 IPv6 address, and each address of the local-use NAT64 prefix
> `64:ff9b:1::/48` (RFC 8215), where the IPv4 address can sit at several
> places. A provider that resolves only to an address in `64:ff9b:1::/48`
> does not work. Give it an IPv4 address or an address in `64:ff9b::/96`. The
> function keeps no connection after a request, so a connection to an address
> never serves another host name with no check of its certificate. It reads
> at most 1 MiB of an answer, and refuses a compressed answer. It stops the
> read of the body at twice the request timeout after the start of the
> request. The time of the headers counts, but that deadline does not stop
> the read of the headers, which has only the timeout of each read. One more
> read of the body can also pass the deadline.

> **Amended by the maintainer's ruling on [#2441](https://github.com/mstarks01/katra/issues/2441) (2026-12-01).**
> Each login reads the UserInfo endpoint of the discovery document, through
> the same function, with the access token of the code exchange. A UserInfo
> `sub` that is not the ID Token's `sub` refuses the login with the reason
> `userinfo-sub`, as OpenID Connect Core 1.0 section 5.3.2 requires. A failed
> UserInfo request refuses the login. The name and the email come from
> UserInfo, and from the ID Token where UserInfo gives none. A source whose
> discovery document names no UserInfo endpoint reads the ID Token only.

**The OpenID Foundation relying-party conformance suite must pass before the
login ships.** It runs in Docker as a provider that sends bad responses on
purpose, and the login must refuse each one.

## Considered options

- **Authlib's Starlette client.** Rejected: Katra would override parts of a
  library it does not control, so a patch release could stop a Katra check
  without an error. It also needs a session before the login.
- **A refusal of each private address.** Rejected: a company provider such as
  AD FS or Keycloak often has only a private address.
- **`PyJWKClient`'s own fetch for the `/v1` JWKS.** Rejected: it uses
  `urllib`, which follows redirects, so a second reader would skip the address
  check.
- **Katra's own code for each step, over PyJWT and `httpx`.** Rejected: the
  protocol steps get less outside review than in a library.

## Consequences

Katra supports a client secret only. `private_key_jwt` and encrypted ID Tokens
can come later if a provider needs them. Entra ID, AD FS and the Ping products
all accept a client secret.
