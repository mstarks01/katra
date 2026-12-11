"""The Client File of an OIDC provider (ADR 0168).

An administrator pastes the file that the provider gives for a client, and
the add form of an OIDC source reads the issuer URL, the client ID and the
client secret from it. :data:`CLIENT_FILE_READERS` holds one reader for each
shape of :data:`ClientFileShape`. A reader returns ``None`` for a document of
another shape. Each value then passes the checks of a typed field, and the
save checks the source as it checks a typed one.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

#: The shapes of a Client File that Katra reads.
ClientFileShape = Literal["google", "keycloak", "azure_cli"]

#: The issuer of each Google client.
GOOGLE_ISSUER = "https://accounts.google.com"
#: The characters that a value refuses where Katra puts it in the path of an
#: issuer URL: it must stay one path segment with no query.
_NOT_IN_A_SEGMENT = frozenset("/?#\\")


class ClientFileRefused(ValueError):
    """A Client File that Katra does not read. The message names the rule
    and never holds a value of the file."""


@dataclass(frozen=True)
class ClientValues:
    """The values of a Client File that the add form takes."""

    issuer: str
    client_id: str
    client_secret: str


def _text(document: Mapping[str, Any], name: str) -> str | None:
    value = document.get(name)
    return value if isinstance(value, str) and value else None


def _segment(value: str) -> str:
    if _NOT_IN_A_SEGMENT & set(value):
        raise ClientFileRefused(
            "A value of the client file that names the issuer holds a"
            " character that an issuer path segment does not take."
        )
    return value


def _google(document: Mapping[str, Any]) -> ClientValues | None:
    """The OAuth client JSON that the Google Cloud console downloads for a
    client of the type "Web application"."""
    web = document.get("web")
    if not isinstance(web, dict):
        return None
    client_id, secret = _text(web, "client_id"), _text(web, "client_secret")
    if client_id is None or secret is None:
        return None
    return ClientValues(GOOGLE_ISSUER, client_id, secret)


def _keycloak(document: Mapping[str, Any]) -> ClientValues | None:
    """The OIDC adapter JSON that Keycloak gives for a confidential client:
    the issuer is the server URL, ``/realms/`` and the realm."""
    credentials = document.get("credentials")
    server = _text(document, "auth-server-url")
    realm = _text(document, "realm")
    client_id = _text(document, "resource")
    secret = _text(credentials, "secret") if isinstance(credentials, dict) else None
    if server is None or realm is None or client_id is None or secret is None:
        return None
    issuer = f"{server.rstrip('/')}/realms/{_segment(realm)}"
    return ClientValues(issuer, client_id, secret)


def _azure_cli(document: Mapping[str, Any]) -> ClientValues | None:
    """The output of ``az ad app credential reset``: the issuer is the
    Entra ID v2.0 issuer of the tenant."""
    client_id = _text(document, "appId")
    secret = _text(document, "password")
    tenant = _text(document, "tenant")
    if client_id is None or secret is None or tenant is None:
        return None
    issuer = f"https://login.microsoftonline.com/{_segment(tenant)}/v2.0"
    return ClientValues(issuer, client_id, secret)


#: The reader of each shape. ``tests/test_client_files.py`` holds the keys
#: to :data:`ClientFileShape`.
CLIENT_FILE_READERS: dict[
    ClientFileShape, Callable[[Mapping[str, Any]], ClientValues | None]
] = {
    "google": _google,
    "keycloak": _keycloak,
    "azure_cli": _azure_cli,
}

_NOT_READ = (
    "The page takes three client files: the OAuth client JSON of a Google web"
    " application, the OIDC adapter JSON of a Keycloak confidential client,"
    " and the output of az ad app credential reset."
)


def read_client_file(text: str) -> ClientValues:
    """The values of the Client File ``text``, or
    :class:`ClientFileRefused`."""
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        raise ClientFileRefused(f"The client file is not JSON. {_NOT_READ}") from None
    if isinstance(document, dict):
        for reader in CLIENT_FILE_READERS.values():
            found = reader(document)
            if found is not None:
                return found
    raise ClientFileRefused(f"The client file is not one of the three. {_NOT_READ}")
