# A token-endpoint check of an OIDC client's credentials (#2427)

Read 2026-11-28 from the documentation of each provider, from RFC 6749,
RFC 9126, OpenID Connect Core 1.0 and OpenID Connect Dynamic Client
Registration 1.0, and from the Keycloak 26.8.2 source code on GitHub. Nothing
was called, tested or paid for. No request went to a live tenant. This file
records facts and rules nothing. The design decision stays with decision 6 of
#2425.

## The question

Katra wants to check the client ID, the client secret and the client
authentication method of an OIDC source from the config screen, with no
person's login. The candidate check sends one `authorization_code` token
request with a fake code. If the provider authenticates the client before it
checks the code, a wrong pair gets `invalid_client` and a right pair gets
`invalid_grant`.

For Microsoft Entra ID, Okta, Auth0, Keycloak, PingOne, PingFederate and
Google, the ticket asks four things:

1. The error code and the HTTP status for (a) a wrong secret with a fake
   code, (b) a right secret with a fake code, (c) an unknown client ID, and
   (d) the wrong client authentication method (`client_secret_post` to a
   client registered for `client_secret_basic`, and the reverse).
2. Whether the provider authenticates the client before it checks the code.
3. Whether the request has a side effect: a lockout, an alert, an audit event
   or a rate limit.
4. Whether a server-side request can tell a registered redirect URI from an
   unregistered one, without a browser.

## The standards

### RFC 6749, The OAuth 2.0 Authorization Framework

Source: <https://www.rfc-editor.org/rfc/rfc6749.html>

- **Client password** (Section 2.3.1): "Clients in possession of a client
  password MAY use the HTTP Basic authentication scheme". The request-body
  method is "NOT RECOMMENDED". "The client MUST NOT use more than one
  authentication method in each request." The server "MUST protect any
  endpoint utilizing it against brute force attacks."
- **Invalid redirect URI** (Section 4.1.2.1): the server "SHOULD inform the
  resource owner of the error" and "MUST NOT automatically redirect the
  user-agent to the invalid redirection URI."
- **Token request** (Section 4.1.3): the server MUST require client
  authentication for confidential clients, MUST "authenticate the client if
  client authentication is included", MUST ensure that the code was issued to
  the authenticated client, MUST "verify that the authorization code is
  valid", and MUST check `redirect_uri` against the authorization request.
  The section gives these duties as a list. It does not state that the server
  does them in that order.
- **Error codes** (Section 5.2): the default status is "HTTP 400 (Bad
  Request)".
  - `invalid_client`: "Client authentication failed (e.g., unknown client, no
    client authentication included, or unsupported authentication method)."
    The server "MAY return an HTTP 401". When the client used the
    `Authorization` header, the server "MUST respond with an HTTP 401
    (Unauthorized) status code and include the "WWW-Authenticate" response
    header field".
  - `invalid_grant`: the grant "is invalid, expired, revoked, does not match
    the redirection URI used in the authorization request, or was issued to
    another client."
  - `unauthorized_client`: "The authenticated client is not authorized to use
    this authorization grant type."
  - `invalid_request` covers a request that "utilizes more than one mechanism
    for authenticating the client".
- **Guessing** (Section 10.10): the server "MUST prevent attackers from
  guessing access tokens, authorization codes, refresh tokens, resource owner
  passwords, and client credentials."

### OpenID Connect Core 1.0 and Dynamic Client Registration 1.0

Sources: <https://openid.net/specs/openid-connect-core-1_0.html>,
<https://openid.net/specs/openid-connect-registration-1_0.html>

- **Token request validation** (Core, Section 3.1.3.2) repeats the RFC 6749
  duties: authenticate the client, ensure that the code was issued to that
  client, verify the code, and check `redirect_uri`. It also gives them as a
  list with no stated order.
- **Token error response** (Core, Section 3.1.3.4) uses the RFC 6749
  Section 5.2 parameters.
- **Client authentication** (Core, Section 9): `client_secret_basic` sends
  the secret "using the HTTP Basic authentication scheme".
  `client_secret_post` sends it "by including the Client Credentials in the
  request body". "If no method is registered, the default method is
  client_secret_basic."
- **`token_endpoint_auth_method`** (Registration, Section 2) is the client
  metadata field that names the method. "If omitted, the default is
  client_secret_basic".

### RFC 9126, OAuth 2.0 Pushed Authorization Requests (PAR)

Source: <https://www.rfc-editor.org/rfc/rfc9126.html>

- The PAR endpoint takes a server-side POST of the authorization request.
- The server MUST "Authenticate the client in the same way as at the token
  endpoint" (Section 2.1).
- The server MUST "Validate the pushed request as it would an authorization
  request sent to the authorization endpoint". This includes a check of
  "whether the redirect URI matches one of the redirect URIs configured for
  the client". The server "MAY allow" some clients to send unregistered
  redirect URIs (Section 2.4).
- A success returns HTTP 201 with a `request_uri` (Section 2.2). Errors use
  the token endpoint error format (Section 2.3).

## Summary by provider

The columns hold (a) a wrong secret with a fake code, (b) a right secret with
a fake code, (c) an unknown client ID, (d) the wrong secret method, and the
order of the two checks. "Not documented" means that no source that this
research read states the fact.

| Provider | (a) Wrong secret | (b) Right secret, fake code | (c) Unknown client ID | (d) Wrong method | Client before code? |
| --- | --- | --- | --- | --- | --- |
| Microsoft Entra ID | `invalid_client`; `AADSTS7000215` "Invalid client secret is provided". Status not documented. | `invalid_grant`. Sub-code for a fake code not documented. Status not documented. | `unauthorized_client` with `AADSTS700016` ("The application wasn't found in the directory/tenant"). Status not documented. | No case. Entra accepts the secret in the body or in the Basic header. | Not documented. |
| Okta | `invalid_client`, "The client secret supplied for a confidential client is invalid." Status not documented. | `invalid_grant`, "The authorization code is invalid or has expired." Status not documented. | `invalid_client`, "Invalid value for 'client_id' parameter." Status not documented. | `invalid_client`; a support article lists the wrong method as a cause. A separate `invalid_token_endpoint_auth_method` error exists. | Not documented. |
| Auth0 | Not documented for this grant. For the passwordless OTP grant on the same `/oauth/token`: 401 `invalid_client`. | Not documented. | Not documented. | Not documented. The configured method is the one the client "must" use. | Not documented. |
| Keycloak 26.8.2 (source) | 401 `unauthorized_client`, "Invalid client or Invalid client credentials". | 400 `invalid_grant`, "Code not valid". | 401 `invalid_client`, "Invalid client or Invalid client credentials". | 401 `unauthorized_client`, "Invalid method used to get client secret...", only when an administrator restricts the method. The default is "Any". | Yes, in the code. |
| PingOne | Not documented. | Not documented. | Not documented. | Not documented. The application sets one `tokenEndpointAuthMethod`. | Not documented. |
| PingFederate 13.1 | Not documented for the token endpoint. The device authorization endpoint returns 401 `invalid_client`, "Invalid client or client credentials." | Not documented. | Not documented for the token endpoint. The authorization endpoint returns 400 and logs "Unknown or invalid client_id". | No case. The token endpoint takes the secret in the Basic header or in the body. | Not documented. |
| Google | Not documented for the token endpoint. The authorization error list gives `invalid_client`, "The OAuth client secret is incorrect." | `invalid_grant`, "The supplied authorization code is invalid or in the wrong format." Status not documented. | Not documented. | Not documented. The discovery example lists both secret methods. | Not documented. |

## Microsoft Entra ID

**Client authentication.** The `client_secret` parameter is "required for
confidential web apps". The same row states: "The Basic auth pattern of
instead providing credentials in the Authorization header, per RFC 6749 is
also supported." The pages that this research read show no per-application
setting that limits the secret to one of the two methods.
<https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow>

**Token endpoint errors.** The token error table gives:

- `invalid_grant`: "The authorization code or PKCE code verifier is invalid
  or has expired."
- `invalid_client`: "Client authentication failed." The client action reads
  "The client credentials aren't valid."
- `unauthorized_client`: "The authenticated client isn't authorized to use
  this authorization grant type." The client action states that "This error
  usually occurs when the client application isn't registered in Microsoft
  Entra ID or isn't added to the user's Microsoft Entra tenant."

The error body carries `error`, `error_description`, `error_codes`,
`timestamp`, `trace_id` and `correlation_id`. The page states no HTTP status
for each error.
<https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow>

**AADSTS codes.** The error code reference lists these codes:

- `AADSTS7000215`: "Invalid client secret is provided."
- `AADSTS70002`: "InvalidClient - Error validating the credentials. The
  specified client_secret does not match the expected value for this client."
- `AADSTS7000222`: the client secret keys "are expired".
- `AADSTS700016`: "UnauthorizedClient_DoesNotMatchRequest - The application
  wasn't found in the directory/tenant."
- `AADSTS54005`: "OAuth2 Authorization code was already redeemed".
- `AADSTS9002313`: "InvalidRequest - Request is malformed or invalid."
- `AADSTS50011`: "InvalidReplyTo - The reply address is missing,
  misconfigured, or doesn't match reply addresses configured for the app."

The reference does not name the code for a code value that Entra never
issued. The page also warns that "Error codes are subject to change at any
time" and that apps "that take a dependency on text or error code numbers
will be broken over time."
<https://learn.microsoft.com/en-us/entra/identity-platform/reference-error-codes>

**Order of the checks.** Not documented.

**Side effects.** The service principal sign-in log records sign-ins "by any
nonuser account". Its examples include "An application uses a client secret
to authenticate in the OAuth Client Credentials flow." The page does not
state whether a failed `authorization_code` redemption by a confidential
client gets an entry. `AADSTS50196` ("LoopDetected") and `AADSTS90055`
("TenantThrottlingError") show that Entra throttles some request patterns.
The pages do not state a lockout or an alert for a wrong client secret.
<https://learn.microsoft.com/en-us/entra/identity/monitoring-health/concept-service-principal-sign-ins>
<https://learn.microsoft.com/en-us/entra/identity-platform/reference-error-codes>

**Redirect URI.** At the authorization endpoint, `redirect_uri` "must exactly
match one of the redirect URIs you registered". A mismatch gives
`AADSTS50011`. The troubleshooting article states that the check runs "Once
the user is authorized successfully". So the article does not show whether a
request with no session gets the error page or the sign-in page first. The
pages that this research read name no PAR endpoint.
<https://learn.microsoft.com/en-us/troubleshoot/entra/entra-id/app-integration/error-code-aadsts50011-redirect-uri-mismatch>

## Okta

**Client authentication.** "The `/token` endpoint requires client
authentication. The method is configured per client app." For
`client_secret_basic` the client sends the pair "in the Authorization
header". For `client_secret_post` it sends them "as additional parameters in
the POST request body". "If you don't specify a method when registering your
client, the default method is `client_secret_basic`." The guide does not
state the response to a request that uses the other method.
<https://developer.okta.com/docs/api/openapi/okta-oauth/oauth/orgas/token>
<https://developer.okta.com/docs/api/openapi/okta-oauth/guides/client-auth>

**Token endpoint statuses.** The API reference lists 200, 400, 401 and 429
for `/token`. It gives no error body for 400, 401 or 429, and it does not
pair a status with an error code.
<https://developer.okta.com/docs/api/openapi/okta-oauth/oauth/orgas/token>

**`invalid_client`.** An Okta support article gives three bodies:

- Invalid client ID: `"errorCode": "invalid_client"`, `"errorSummary":
  "Invalid value for 'client_id' parameter."`
- Invalid client secret: `"error": "invalid_client"`, `"error_description":
  "The client secret supplied for a confidential client is invalid."`
- General: `"error": "invalid_client"`, `"error_description": "Client
  authentication failed. Either the client or the client credentials are
  invalid."`

Its list of causes includes a request where "the /token endpoint call uses an
incorrect client authentication method". The article states no HTTP status.
<https://support.okta.com/help/s/article/invalid-client-error-returned-during-client-authentication-failure?language=en_US>

A second support article describes `invalid_token_endpoint_auth_method`. The
error "is returned if the application made within Okta does not support the
client authentication method used in the request."
<https://support.okta.com/help/s/article/invalid-token-endpoint-auth-method-error?language=en_US>

**`invalid_grant`.** A support article gives "The authorization code is
invalid or has expired." It also gives "The grant was issued to another
client. Please make sure the client_id matches the one used at the authorize
request." The article states no HTTP status.
<https://support.okta.com/help/s/article/invalid-grant-error-when-accessing-token-endpoint?language=en_US>

**Order of the checks.** Not documented.

**Side effects.** The System Log event catalog lists:

- `app.oauth2.token.grant`: "OIDC token request."
- `app.oauth2.as.token.grant`: "OAuth2 token request."
- `app.oauth2.invalid_client_credentials`: "Multiple requests with invalid
  client credentials for client id."
- `app.oauth2.client_id_rate_limit_warning`: "Requests from a single client
  ID consumed the majority of an organization's OAuth2 endpoint rate limit."

<https://developer.okta.com/docs/reference/api/event-types/>

The suspicious activity reference lists a failed token request with the query
`eventType eq "app.oauth2.token.grant" and outcome.result eq "FAILURE"`. Its
event text is "Token request for ${grant_type}-${code} rejected for client
${client_id}' with authentication type ${client_auth_type}". It also lists
`app.oauth2.invalid_client_credentials` with the text "Multiple requests with
invalid client credentials ${client_secrets} for client ${client_id}".
<https://help.okta.com/oie/en-us/Content/Topics/Reports/suspicious-activity-report.htm>

When a request exceeds a rate limit, "Additional requests are rejected with
an HTTP 429 Too Many Requests response until the counter resets." The pages
do not state a lockout of a client.
<https://developer.okta.com/docs/reference/rate-limits/>

**Redirect URI.** An unregistered URI at `/authorize` gives "400 Bad
Request" with "The 'redirect_uri' parameter must be a Login redirect URI in
the client app settings." The System Log reason is `illegal_redirect_uri`.
<https://support.okta.com/help/s/article/The-redirect-uri-parameter-must-be-an-absolute-URI>

Okta has a PAR endpoint, `/oauth2/v1/par`. The reference states that PAR
allows "the authorization server to authenticate the client before any user
interaction happens". The `redirect_uri` "must match the value preregistered
in Okta during client registration". The reference lists 200, 400, 401, 403
and 429 with no error bodies.
<https://developer.okta.com/docs/api/openapi/okta-oauth/oauth/orgas/par>

## Auth0

**Client authentication.** "The method you can use to send this data is
determined by the Token Endpoint Authentication Method configured for your
application." With **Post**, "you must send this data in the JSON body of
your request". With **Basic**, "you must send this data in the
`Authorization` header". The page does not state the response to the other
method.
<https://auth0.com/docs/api/authentication>

**Token endpoint errors.** The Get Token reference for the authorization code
flow lists only "200 | Successful token retrieval". It documents no error.
<https://auth0.com/docs/api/authentication/authorization-code-flow/get-token>

The passwordless OTP grant on the same `/oauth/token` endpoint documents
"401 | `invalid_client` | Confidential application missing or sent the wrong
`client_secret`." That table belongs to a different grant. This research
found no Auth0 page that gives the response for the `authorization_code`
grant.
<https://auth0.com/docs/authenticate/database-connections/auth-api-passwordless-db-connections>

**Order of the checks.** Not documented. The schema of the failure log
`feacft` states: "For failure logs, the client may not have authenticated."
<https://auth0.com/docs/tenant-logs/auth-token-exchange-fail/feacft>

**Side effects.** The tenant log has the event `feacft`, "Failed to Exchange
Authorization Code for Access Token". Its `client_id` field "may be a valid
ID, an invalid one, or any ID" in a failure log.
<https://auth0.com/docs/deploy-monitor/logs/log-event-type-codes>
<https://auth0.com/docs/tenant-logs/auth-token-exchange-fail/feacft>

The Free plan limits "Get Token" (`POST /oauth/token`) to a burst of 30 and
"30 per/sec" for "Any request". The events `api_limit` and
`api_limit_warning` record a reached limit.
<https://auth0.com/docs/troubleshoot/customer-support/operational-policies/rate-limit-policy/rate-limit-configurations/free-public>

"Brute-force protection applies to login attempts only." It acts on "multiple
failed attempts to log into a user account from a single IP address".
Suspicious IP throttling acts on an IP address "that rapidly attempts too many
logins or signups" and answers with HTTP 429. Both features are on by
default. The pages do not state that a wrong client secret counts toward
either feature.
<https://auth0.com/docs/secure/attack-protection/brute-force-protection>
<https://auth0.com/docs/secure/attack-protection/suspicious-ip-throttling>

**Redirect URI.** An unregistered URI gives "Callback URL mismatch. The
provided redirect_uri is not in the list of allowed callback URLs." in the
browser.
<https://auth0.com/docs/quickstart/native/maui>

Auth0 has a PAR endpoint, `POST /oauth/par`. It needs "an Enterprise Plan
with the Highly Regulated Identity add-on". The request must "Include an
additional parameter for application authentication". The reference lists
only "201 | Request successful". It does not state the error for an
unregistered `redirect_uri`.
<https://auth0.com/docs/api/authentication/authorization-code-flow-with-enhanced-privacy-protection/push-authorization-requests>

## Keycloak

All statements in this section come from the Keycloak 26.8.2 source code, tag
`26.8.2`, unless a docs URL follows.

**Order of the checks.** `TokenEndpoint.processGrantRequest` calls
`checkSsl()`, `checkRealm()` and `checkGrantType()`. It then calls
`checkClient()`, which runs client authentication. Only after that does it
call `grant.process(context)`, which reads the code. So Keycloak
authenticates the client before it checks the code.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/endpoints/TokenEndpoint.java>

**Wrong secret.** `ClientIdAndSecretAuthenticator.reportFailedAuth` returns
HTTP 401 with `"error": "unauthorized_client"` and `"error_description":
"Invalid client or Invalid client credentials"`. The response sets no
`WWW-Authenticate` header. The event error is `invalid_client_credentials`.
The error code differs from the `invalid_client` that RFC 6749 Section 5.2
names for this case. A missing secret gives the same 401 body.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/authentication/authenticators/client/ClientIdAndSecretAuthenticator.java>
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/authentication/ClientAuthenticationFlow.java>

**Unknown client ID.** The authenticator calls
`context.failure(AuthenticationFlowError.CLIENT_NOT_FOUND, null)`.
`AuthenticationProcessor.handleClientAuthException` then returns HTTP 401
with `"error": "invalid_client"` and `"error_description": "Invalid client
or Invalid client credentials"`. The event error is `client_not_found`. A
disabled client gets the same 401 body.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/authentication/AuthenticationProcessor.java>

**Right secret, fake code.** `AuthorizationCodeGrantType.process` parses the
code. An illegal code gives HTTP 400 with `"error": "invalid_grant"` and
`"error_description": "Code not valid"`. The event error is `invalid_code`. A
missing code gives 400 `invalid_request`, "Missing parameter: code".
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/grants/AuthorizationCodeGrantType.java>

**Secret method.** The "Client Id and Secret" authenticator accepts both
`client_secret_basic` and `client_secret_post`. The client attribute
`client.secret.authentication.allowed.method` can restrict it to one. The
admin console offers "Any", `client_secret_basic` and `client_secret_post`,
and "Any" is the default. When the attribute is set and the request uses the
other method, Keycloak returns HTTP 401 with `"error": "unauthorized_client"`
and `"error_description": "Invalid method used to get client secret. Client
requires method '<method>' to obtain client secret from the request"`.
Keycloak runs this check before it compares the secret. Dynamic client
registration sets the attribute from `token_endpoint_auth_method`.
<https://github.com/keycloak/keycloak/blob/26.8.2/js/apps/admin-ui/src/clients/credentials/Credentials.tsx>
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/services/clientregistration/oidc/DescriptionConverter.java>

The Server Administration Guide states the same rule: "You can configure the
Allowed authentication method to restrict only to one specified method".
<https://www.keycloak.org/docs/latest/server_admin/index.html>

**Side effects.** The token request fires a `CODE_TO_TOKEN` event, and a
failure fires `CODE_TO_TOKEN_ERROR`. "By default, Keycloak does not store or
display events in the Admin Console. Only the error events are logged to the
Admin Console and the server's log file." With the `jboss-logging` listener,
"Keycloak logs error events as WARN". Brute force detection "is disabled by
default", and "Keycloak applies it only to password, OTP and recovery codes".
The guide states no lockout of a client and no rate limit at the token
endpoint.
<https://www.keycloak.org/docs/latest/server_admin/index.html>

**Redirect URI at the token endpoint.** `AuthorizationCodeGrantType` compares
`redirect_uri` with the value saved from the authorization request only after
the code parses. A fake code therefore returns "Code not valid" for any
`redirect_uri`.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/grants/AuthorizationCodeGrantType.java>

**Redirect URI at the authorization endpoint.** `AuthorizationEndpoint`
checks the client ID, then calls `checker.checkRedirectUri()`. An
unregistered URI gives an error page with HTTP 400 and the message key
`invalidParameterMessage` for `redirect_uri`. The event error is
`invalid_redirect_uri`. This check does not authenticate the client.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/endpoints/AuthorizationEndpoint.java>
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/endpoints/AuthorizationEndpointChecker.java>

**Redirect URI at the PAR endpoint.** `ParEndpoint` calls `authorizeClient()`
first. It then calls `checker.checkRedirectUri()`. An unregistered URI gives
HTTP 400 with `"error": "invalid_request"` and `"error_description": "Invalid
parameter: redirect_uri"`. A valid request gives HTTP 201 and stores the
request behind a `request_uri`. So one PAR request checks the client secret
and the redirect URI together, with no browser.
<https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/par/endpoints/ParEndpoint.java>

## PingOne

**Client authentication.** "Authentication requirements to this endpoint are
configured by the application's `tokenEndpointAuthMethod` property."
<https://developer.pingidentity.com/pingone-api/auth/openid-connect-oauth-2/token/index.html>

The property takes one value: `NONE`, `CLIENT_SECRET_BASIC`,
`CLIENT_SECRET_POST`, `PRIVATE_KEY_JWT` or `CLIENT_SECRET_JWT`. When it is
not set, the default is "`CLIENT_SECRET_BASIC` for `WEB_APP` and `WORKER`
types".
<https://developer.pingidentity.com/pingone-api/platform/applications/applications-1/index.html>

**Token endpoint errors.** The token pages show only a success. The platform
error code page lists top-level codes for the platform API, such as
`ACCESS_FAILED` (401, 403) and `INVALID_REQUEST` (400). It does not list the
OAuth `error` values of `/as/token`. It also warns that a request that
returned "`400 Bad Request`, might now return an error code of `403
Forbidden`".
<https://developer.pingidentity.com/pingone-api/auth/openid-connect-oauth-2/token/token-authorization_code-client-secret-basic.html>
<https://developer.pingidentity.com/pingone-api/platform/reference/error-codes.html>

**Order of the checks.** Not documented.

**Side effects.** The rate limit group "SSO API Rate (rlgAuthnRps)" allows
"300/second" and covers `/*/as/token` and `/*/as/par`. The group "SSO Start
Rate (rlgAuthnStartRps)" allows "50/second" and covers `/*/as/authorize`.
<https://developer.pingidentity.com/pingone-api/platform/rate-limiting/base-rate-limits.html>

This research found no event for a token request in the audit reporting
events reference. A token that a user's access control blocks publishes
`USER.ACCESS_DENIED`. That event concerns a user, not a client credential.
<https://developer.pingidentity.com/pingone-api/platform/reference/audit-reporting-events.html>
<https://developer.pingidentity.com/pingone-api/auth/openid-connect-oauth-2/index.html>

**Redirect URI.** The pages that this research read do not state the
response of `/as/authorize` to an unregistered `redirect_uri`.

PingOne has a PAR endpoint, `POST /{{envID}}/as/par`. It "accepts the same
request parameters as `/{{envID}}/as/authorize`, as well as any additional
parameters needed for client authentication." "After PingOne validates the
request and saves the payload, it returns the `request_uri`". "The default
lifetime is 60 seconds", and "PingOne accepts a particular request URI only
once." The pages do not state the PAR error for an unregistered URI.
<https://developer.pingidentity.com/pingone-api/auth/openid-connect-oauth-2/pushed-authorization-request/index.html>

## PingFederate

All statements come from PingFederate 13.1 documentation, unless the URL
names another version.

**Client authentication.** "Clients can present their client identifier and
client secret using the HTTP Basic authentication scheme". "Clients can
provide credentials using the request parameters `client_id` and
`client_secret`." The client setting "Client Secret" reads "Select this
option for HTTP Basic authentication." The docs show no setting that limits a
secret client to one of the two methods.
<https://docs.pingidentity.com/pingfederate/13.1/developers_reference_guide/pf_token_endpoint.html>
<https://docs.pingidentity.com/pingfederate/13.1/administrators_reference_guide/pf_configuring_oauth_clients.html>

**Token endpoint errors.** The token endpoint page and the grant type page
give no error for the `authorization_code` grant. The device authorization
endpoint, on the same authorization server, documents "HTTP/1.1 401
Unauthorized" with `"error": "invalid_client"` and `"error_description":
"Invalid client or client credentials."`.
<https://docs.pingidentity.com/pingfederate/13.1/developers_reference_guide/pf_oauth_grant_type_param.html>
<https://docs.pingidentity.com/pingfederate/13.0/developers_reference_guide/pf_device_auth_endpoint.html>

**Unknown client ID and redirect URI.** For an authorization request, "If the
client is not found, PingFederate denies the request, returns a 400 error to
the client". The server log records "Unknown or invalid client_id". A
`redirect_uri` that does not match the client's "Redirect URIs" also gives a
400 and the log line "Invalid redirect_uri".
<https://docs.pingidentity.com/pingfederate/13.1/administrators_reference_guide/pf_review_oauth_request_various_oauth_settings.html>

**Order of the checks.** Not documented.

**Side effects.** The security audit log, `audit.log`, records OAuth
transactions. Its `event` field takes values such as `OAuth`. Its
`connectionid` field holds "The OAuth client ID value for OAuth
transactions". Its `description` field covers "an authorization failure from
an erroneous OAuth authorization request". The page does not state which
token endpoint failures it records. "PingFederate logs requests and responses
to the server log." The pages state no lockout of a client and no rate limit.
<https://docs.pingidentity.com/pingfederate/13.1/administrators_reference_guide/pf_security_audit_logging.html>

**PAR.** The authorization server "can provide a pushed authorization
requests (PAR) endpoint /as/par.oauth2". It accepts the authorization
parameters "and any additional parameters needed for client authentication".
The sample response is "HTTP/1.1 201 Created", and "The default lifetime is
60 seconds." The page documents no error response and no `redirect_uri`
rule.
<https://docs.pingidentity.com/pingfederate/13.1/developers_reference_guide/pf_pushed_authoriz_request_endpoint.html>

## Google

**Client authentication.** The token request sends `client_id`,
`client_secret`, `code`, `grant_type` and `redirect_uri` as form fields. The
web server guide marks `client_secret` as "Optional". The OpenID Connect
guide shows `"token_endpoint_auth_methods_supported": ["client_secret_post",
"client_secret_basic"]` in a discovery example. It states that the example
values are "purely illustrative and might change." The pages show no
per-client method setting.
<https://developers.google.com/identity/protocols/oauth2/web-server>
<https://developers.google.com/identity/openid-connect/openid-connect>

**Token endpoint errors.** The code exchange section lists one error:
`invalid_grant`, "The supplied authorization code is invalid or in the wrong
format." It states no HTTP status. The authorization endpoint error list
gives `invalid_client`, "The OAuth client secret is incorrect.", and
`deleted_client`. That list does not state whether the token endpoint
returns these codes.
<https://developers.google.com/identity/protocols/oauth2/web-server>

**Order of the checks.** Not documented.

**Side effects.** Not documented.

**Redirect URI.** `redirect_uri_mismatch`: "The `redirect_uri` passed in the
authorization request does not match an authorized redirect URI for the OAuth
client ID." The authorization endpoint errors "may display user-facing error
messages instead of the expected authentication and authorization flows."
The match covers the scheme, the case and the trailing slash. The pages that
this research read name no PAR endpoint.
<https://developers.google.com/identity/protocols/oauth2/web-server>

## Facts across the providers

1. **Only Keycloak shows the order of the two checks.** The Keycloak source
   authenticates the client before it reads the code. RFC 6749 and OIDC Core
   give the duties as a list with no stated order. No other provider
   documents the order.
2. **Keycloak returns `unauthorized_client` for a wrong secret.** It returns
   `invalid_client` only for an unknown or disabled client. RFC 6749 names
   `invalid_client` for both cases. So a check that reads only
   `invalid_client` misses a wrong secret on Keycloak.
3. **The wrong-method case exists on three providers.** Okta, Auth0 and
   PingOne register one secret method for each client. Keycloak restricts the
   method only when an administrator sets it. Entra, PingFederate and Google
   accept the secret in the header or the body. Only Keycloak documents the
   response to the wrong method.
4. **The fake code hides the redirect URI.** RFC 6749 ties `redirect_uri`
   at the token endpoint to the code's own authorization request. The
   Keycloak source compares it only after the code parses. So the token
   request cannot test a redirect URI.
5. **The authorization endpoint can tell the two URIs apart, but without the
   secret.** RFC 6749 Section 4.1.2.1 forbids a redirect to an invalid URI.
   Keycloak, Okta and PingFederate document a 400 error for an unregistered
   URI. Google and Auth0 document an error message to the user. Entra
   documents `AADSTS50011` but places the check after the user signs in.
   PingOne does not document it. This request does not authenticate the
   client.
6. **PAR checks the secret and the redirect URI in one server-side
   request.** RFC 9126 requires both checks. Okta, Auth0, Keycloak, PingOne
   and PingFederate have a PAR endpoint. Auth0 offers it only with the
   Enterprise plan and an add-on. Only the Keycloak source shows the PAR
   error for an unregistered URI. A PAR success stores a single-use
   `request_uri`. PingOne and PingFederate keep it 60 seconds by default.
7. **No provider documents a lockout of a client.** Keycloak and Auth0
   document brute-force protection only for user credentials. Okta records failed
   token requests and repeated invalid client credentials as System Log
   events. Auth0 records `feacft`. Keycloak records `CODE_TO_TOKEN_ERROR` in
   its server log. Okta, Auth0 and PingOne document rate limits on the token
   endpoint.

## What the docs do not state

Each item names the test against a live tenant that would settle it. This
research ran none of these tests.

- **Entra ID:** the HTTP status of each token error; the AADSTS code for a
  code value that Entra never issued; whether a failed redemption appears in
  the sign-in logs; whether `/authorize` with an unregistered URI and no
  session shows `AADSTS50011` before the sign-in page. Test: send each case
  of question 1 to a test tenant, then read the sign-in logs.
- **Okta:** the HTTP status of each error body; the order of the checks;
  the error for each wrong method; the `/par` error for an unregistered URI.
  Test: send each case of question 1 and one PAR request with an
  unregistered URI to a developer org, then read the System Log.
- **Auth0:** every token endpoint response for the `authorization_code`
  grant; the order of the checks; the error for each wrong method; whether
  `feacft` records a wrong secret. Test: send each case of question 1 to a
  free tenant, then read the tenant logs.
- **Keycloak:** none for questions 1 and 2, because the source settles them.
  The response of a reverse proxy in front of Keycloak is outside the source.
  Test: none needed for the code paths. A local container run would confirm
  the code reading.
- **PingOne:** every token endpoint response; the order of the checks; the
  audit event for a failed token request; the `/as/authorize` and `/as/par`
  errors for an unregistered URI. Test: send each case of question 1 and a
  PAR request to a trial environment, then read the audit log.
- **PingFederate:** every token endpoint response for the
  `authorization_code` grant; the order of the checks; which token failures
  `audit.log` records; the `/as/par.oauth2` error for an unregistered URI.
  Test: send each case of question 1 to a lab instance with audit logging on.
- **Google:** the response to a wrong secret and to an unknown client at the
  token endpoint; the HTTP status of each error; the order of the checks;
  any audit record or rate limit. Test: send each case of question 1 with a
  test OAuth client, then read the Cloud audit logs.
