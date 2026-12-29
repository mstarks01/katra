# 186. The cloudsql token reads only the metadata server identity, with the login scope

- **Status**: accepted
- **Date**: 2026-12-29
- **Effort**: [#3136](https://github.com/mstarks01/katra/issues/3136)
- **Amends**: [ADR 0105](0105-the-gcs-row-accepts-only-the-metadata-server-identity.md):
  `gcp_identity` has a second reader, and the caller gives the scope;
  [ADR 0091](0091-the-settings-page-reads-the-loaders-own-rules.md):
  `DATABASE_IAM` is one more table whose rows declare `reads`

## Context

The `sql` store connects to PostgreSQL with `verify-full` TLS and refuses a Unix
socket. The Cloud SQL Auth Proxy listens on a Unix socket or on plain TCP, so it
cannot put an IAM token in the connection of the store. A deployment that
allows no password user of a database therefore needs the store to get the token
itself.

Google documents these facts of the login
([IAM authentication](https://docs.cloud.google.com/sql/docs/postgres/iam-authentication),
[IAM logins](https://docs.cloud.google.com/sql/docs/postgres/iam-logins)):

- The password is an OAuth access token, and it lasts one hour. A new login with
  an expired token fails.
- The database user of a service account is its email address without
  `.gserviceaccount.com`.
- The login works only over TLS.

Google's own connectors ask for the scope
`https://www.googleapis.com/auth/sqlservice.login`
([source](https://github.com/GoogleCloudPlatform/cloud-sql-python-connector/blob/main/google/cloud/sql/connector/refresh_utils.py)).

The metadata server does not honour a requested scope on each platform. The docs
of Knative serving name App Engine, Cloud Run functions, Cloud Run and Knative
serving
([service identity](https://cloud.google.com/kubernetes-engine/enterprise/knative-serving/docs/securing/service-identity)).
The docstring of `google.auth.compute_engine.Credentials` says that the metadata
server of Compute Engine ignores the request. There, the token has the access
scopes of the instance. No page that we found states the rule for GKE.

## Decision

**`KATRA_DATABASE_IAM=cloudsql` accepts only a credential from the metadata
server, and asks for the login scope only.**

- `platform_credentials(setting, scope)` stays the one reader of that identity.
  The `gcs` row gives `STORAGE_SCOPE`, and the `cloudsql` row gives
  `SQL_LOGIN_SCOPE`. The reasons of ADR 0105 apply to the database too: a key
  file or a user login would read and write each job.
- The connections of a process share one token. A connection that opens less than
  five minutes before the expiry refreshes it first, and connections that open
  together wait for one refresh. The metadata server of Compute Engine
  [gives the same token until five minutes before its expiry](https://docs.cloud.google.com/compute/docs/access/authenticate-workloads),
  so a longer margin gets no new token.
- Each row of `DATABASE_IAM` states the settings that it reads. `rds` reads
  `KATRA_DATABASE_REGION`. `cloudsql` reads no more settings, so a region stops
  its startup.
- The `gcp` extra holds `google-auth` and its `requests` transport, and the `gcs`
  extra includes it. A deployment with another object store does not install the
  storage client.

## Considered options

- **The Cloud SQL Auth Proxy or the Cloud SQL connector.** Rejected: the proxy
  needs a connection with no TLS, and the connector replaces the TLS context and
  the host check of the store.
- **The `cloud-platform` scope.** Rejected: a token that leaks then reaches each
  API that the identity can use.
- **A service account key file, as the `api_key` mode of the `gcs` row reads.**
  Rejected: it is a long-lived secret, and the `password` mode already serves a
  deployment that holds one.

## Consequences

- On Compute Engine, the scope of the token is wider than the login where the
  instance has the `cloud-platform` access scope. The IAM roles of the service
  account are the limit there.
- A process that sets `GOOGLE_APPLICATION_CREDENTIALS` for the Vertex row cannot
  use the `cloudsql` provider.
- Google documents that a new login with an expired token fails, and says nothing
  of a connection that is open at that time. PostgreSQL checks a password only
  when a connection opens, so the pool keeps its connections.
- No live run checked the login. #3136 keeps that check open.
- AlloyDB has a similar IAM login. It is not in this decision. It would be a row of
  its own, with its own scope and its own check of the facts.
