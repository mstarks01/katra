"""The platform identity that each ``iam`` mode on Google Cloud reads.

``google.auth.default()`` reads ``GOOGLE_APPLICATION_CREDENTIALS`` first, then
the gcloud user file, then the metadata server, and no parameter limits that
chain. The type of the credential that it returns names its source.
:func:`platform_credentials` accepts only the type that the metadata server of
Cloud Run, GKE Workload Identity and GCE gives (ADR 0105), so a key file, a
user login, an impersonated credential and Workload Identity Federation each
stop the startup.

The ``gcp`` extra holds ``google-auth``. :func:`platform_credentials`
imports ``google.auth`` on each call, so a missing library raises
:class:`ModuleNotFoundError` in the caller's startup. The ``iam`` mode of the
``gcs`` object store and the ``cloudsql`` token of a database read this module
(ADR 0186). The Vertex vendor row keeps the ADC chain.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from katra.store_settings import StoreConfigError
from katra.vendors import APPLICATION_CREDENTIALS_VAR

if TYPE_CHECKING:
    from google.auth.compute_engine import Credentials

#: The one OAuth scope of the token of the ``gcs`` object store: read and write
#: of objects, and no other API of the identity.
STORAGE_SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"

#: The one OAuth scope of the ``cloudsql`` token of a database: a login to a
#: Cloud SQL instance.
SQL_LOGIN_SCOPE = "https://www.googleapis.com/auth/sqlservice.login"

#: The type that the metadata server gives, as the refusal names it.
ACCEPTED_TYPE = "google.auth.compute_engine.Credentials"


def platform_credentials(setting: str, scope: str) -> Credentials:
    """The credential of the metadata server, which asks for ``scope`` only.

    Cloud Run gives a token of that scope. On Compute Engine the metadata
    server ignores the request, and the token has the access scopes of the
    instance.

    Each other type that ``google.auth.default()`` returns stops the startup,
    and so does a chain that finds no credential. The error names ``setting``,
    the setting that asks for this identity. It names the accepted type and the
    type found, and no credential and no path.
    """
    import google.auth
    from google.auth import compute_engine
    from google.auth.exceptions import DefaultCredentialsError

    try:
        credentials, _ = google.auth.default(scopes=[scope])
    except DefaultCredentialsError:
        found = "no credential"
    else:
        if isinstance(credentials, compute_engine.Credentials):
            return credentials
        kind = type(credentials)
        found = f"{kind.__module__}.{kind.__qualname__}"
    source = (
        f"; it reads {APPLICATION_CREDENTIALS_VAR} first, so unset it"
        if os.environ.get(APPLICATION_CREDENTIALS_VAR, "").strip()
        else ""
    )
    raise StoreConfigError(
        f"{setting} reads only the identity of the metadata server"
        f" ({ACCEPTED_TYPE}), and google.auth found {found}{source}"
    )
