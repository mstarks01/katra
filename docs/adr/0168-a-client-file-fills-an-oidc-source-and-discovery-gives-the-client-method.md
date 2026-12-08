# 168. A Client File fills an OIDC source, and discovery gives the client method

- **Status**: accepted
- **Date**: 2026-12-08
- **Effort**: [#2642](https://github.com/mstarks01/katra/issues/2642)
- **Relates to**: [ADR 0140](0140-authlib-runs-the-protocol-steps-and-katra-checks-the-tokens.md),
  [ADR 0144](0144-a-change-of-identity-provider-links-each-account-and-moves-no-work.md),
  [ADR 0150](0150-a-client-secret-is-encrypted-under-a-key-that-the-database-does-not-hold.md)

## Context

An administrator typed four values to add an OIDC source: the issuer URL, the
client ID, the client secret and the client authentication method. Each value
comes from a provider console. A wrong method fails only at the pushed
authorization request or at the test login, and Entra ID and Google name no
pushed authorization request endpoint. The provider states its methods in
`token_endpoint_auth_methods_supported`, so a fixed rule over that list gives
the method. Several providers also give a file that holds the client ID and
the secret.

## Decision

**The save takes the client authentication method from the discovery
document.** It uses the first value of `TokenAuthMethod`,
`client_secret_basic` and then `client_secret_post`, that the provider states.
A provider that states no list gets `client_secret_basic`, the default of
OpenID Connect Discovery 1.0. A source with a web client whose provider states
neither method is refused. A source that only checks `/v1` tokens needs no
method. An edit takes the method again. A body that names a method is refused.

**The add form takes a Client File in place of the issuer, the client ID and
the secret.** Katra reads three shapes:

- the OAuth client JSON of a Google web application, with the issuer
  `https://accounts.google.com`;
- the OIDC adapter JSON of a Keycloak confidential client, with the issuer
  `<auth-server-url>/realms/<realm>`;
- the output of `az ad app credential reset`, with the Entra ID v2.0 issuer
  `https://login.microsoftonline.com/<tenant>/v2.0`.

The server reads the file. Each value then passes the checks of the typed
field, and the save runs the checks of ADR 0144. A body with a file and a
typed issuer, client ID or secret is refused. A file of another shape is
refused with a message that names the three shapes and holds no value of the
file. A realm or a tenant that is not one path segment is refused. An edit
takes no file, because the issuer never changes.

**The page has a copy button beside the redirect URI and each back-channel
logout URI.**

## Considered options

- **Dynamic Client Registration (RFC 7591).** Rejected for now: Entra ID,
  Google and AD FS do not support it, Keycloak and Okta usually need an
  initial access token, and Katra would also have to store a registration
  access token.
- **A preset table of issuer templates and group claims for each provider.**
  Rejected: the Client File gives the issuer, and the test login shows the
  group claim (ADR 0137).
- **A reader of the file in the page script.** Rejected: the server would
  then need a second reader of the same field rules, and the tests run in
  Python.

## Consequences

An administrator of Google, Entra ID or Keycloak creates the client at the
provider, pastes one file, saves and runs the test login. A provider with no
Client File keeps the typed fields. A new file shape needs one row in
`CLIENT_FILE_READERS` and one value of `ClientFileShape`.
