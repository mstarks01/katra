"""The routes of the identity sources on the Sign-in page (ADRs 0137, 0144,
0150, 0154).

An administrator adds, edits, turns on, turns off and removes OIDC sources,
and turns the passkey source on and off. Each change needs a recent login
(``identity_sources.change``, ADR 0139).

**The save checks the source first** (ADR 0144). It loads the discovery
document and checks the exact issuer, PKCE ``S256`` and the signing keys, and
where discovery names a pushed authorization request endpoint, it sends one
such request. A failed check changes nothing.

**A new source for people stays off until a test login** of an administrator
(ADR 0154). The test login starts from the administrator's session, confirms
the source, makes no account, and keeps the group claim, ``amr`` and ``acr``
only in that session. A new MFA rule is saved only where the claims of a test
login through the source in this session pass it.

**The client secret is write only** (ADR 0150). The store holds it as
AES-256-GCM under the secret key; the page shows only that it is set and
when it changed, and an empty field on an edit keeps it. A secret that does
not decrypt takes only its source out of use.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from katra.account_model import (
    MAX_GROUP_ROLES,
    MAX_MFA_VALUES,
    Admits,
    LoginClaims,
    MfaClaim,
    MfaRule,
    Role,
    SourceRow,
    SourceSettings,
    TokenAuthMethod,
    mfa_met,
)
from katra.account_tables import AccountTables
from katra.audit import SERVICE, AuditEntry, emit
from katra.authorization import caller_of
from katra.identity_sources import SourceRefusal
from katra.login_records import OidcStart
from katra.secret_key import (
    CLIENT_SECRET_FIELD,
    LoadedKeys,
    SecretKeyError,
    SecretUnreadable,
    decrypt,
    encrypt,
    encrypting_key,
    key_id_of,
    key_not_made,
)
from katra.source_requests import SourceRequests
from katra.sources import plain_name
from webapp import oidc
from webapp.accounts_page import answer_change
from webapp.client_files import read_client_file
from webapp.login import access, recent_login_fields, session_of, set_login_cookie
from webapp.page import json_message, model_body
from webapp.settings_page import SIGN_IN_PATH

logger = logging.getLogger(__name__)

#: The most bytes that a body of an identity source route holds.
MAX_SOURCE_BODY_BYTES = 32 * 1024


@dataclass
class OidcState:
    """What the OIDC routes share, kept on ``app.state.oidc``: the request
    function of the sources, the key client of each JWKS, the ``jti`` of each
    accepted logout token, and the secret keys of the app, which a save can
    make."""

    requests: SourceRequests
    source_keys: oidc.SourceKeys
    logout_ids: oidc.LogoutTokenIds
    keys: Callable[[], LoadedKeys]
    keep_keys: Callable[[LoadedKeys], None]


def oidc_state(request: Request) -> OidcState:
    state: OidcState = request.app.state.oidc
    return state


def redirect_uri(request: Request) -> str:
    """The redirect URI of each source: the Public Origin and the callback."""
    return access(request).origin.rstrip("/") + oidc.CALLBACK_PATH


def plain_secret(row: SourceRow, keys: LoadedKeys) -> str | None:
    """The client secret of ``row`` as plain text, or ``None`` where it does
    not decrypt: no loaded key made it, or it fails its check (ADR 0150).
    Each use of a stored client secret calls it."""
    if row.client_secret is None:
        return None
    key = keys.for_id(key_id_of(row.client_secret))
    if key is None:
        return None
    try:
        return decrypt(key, row.id, CLIENT_SECRET_FIELD, row.client_secret)
    except SecretUnreadable:
        return None


def source_client(row: SourceRow, keys: LoadedKeys) -> oidc.Client | None:
    """The client of Katra at the OIDC source ``row``, or ``None`` where the
    source has no web client or its secret does not decrypt."""
    secret = plain_secret(row, keys)
    method = row.token_endpoint_auth_method
    if row.client_id is None or method is None or secret is None:
        return None
    return oidc.Client(client_id=row.client_id, method=method, secret=secret)


_Text = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(plain_name)]


class _MfaBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    claim: MfaClaim
    values: list[_Text] = Field(min_length=1, max_length=MAX_MFA_VALUES)


class _SourceBody(BaseModel):
    """The settings of an OIDC source that an administrator sends.

    **The switch decides the use of the source.** ``logs_people_in`` on: the
    source logs people in to the web app, and needs a client ID. Off: the
    source only checks ``/v1`` tokens, needs an API audience, and takes no
    client ID, client secret, open admission, group claim, group mapping or
    MFA rule. The check runs on each body, whatever fields the page shows.
    The store then holds the switch as the client ID
    (:attr:`SourceRow.for_people`), and a turn-off removes the stored secret.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    name: Annotated[
        str, Field(min_length=1, max_length=100), AfterValidator(plain_name)
    ]
    logs_people_in: bool
    client_id: _Text | None = None
    #: Empty or absent on an edit keeps the stored secret.
    client_secret: Annotated[str, Field(max_length=4096)] | None = None
    api_audience: _Text | None = None
    admits: Admits = "invitation"
    group_claim: _Text | None = None
    group_roles: dict[_Text, Role] = Field(
        default_factory=dict, max_length=MAX_GROUP_ROLES
    )
    mfa_rule: _MfaBody | None = None

    @model_validator(mode="after")
    def _one_use(self) -> _SourceBody:
        if self.logs_people_in and self.client_id is None:
            raise ValueError("a source that logs people in needs a client ID")
        if not self.logs_people_in:
            login_fields = (
                self.client_id,
                self.client_secret,
                self.group_claim,
                self.group_roles,
                self.mfa_rule,
                self.admits == "open",
            )
            if any(login_fields):
                raise ValueError(
                    "a source that only checks /v1 tokens takes no client ID,"
                    " client secret, open admission, group claim, group mapping or"
                    " MFA rule"
                )
            if self.api_audience is None:
                raise ValueError(
                    "a source that only checks /v1 tokens needs an API audience"
                )
        if self.api_audience is not None and self.api_audience == self.client_id:
            # A web ID Token would then pass as a /v1 token (ADR 0146).
            raise ValueError("the API audience must not be the client ID")
        if bool(self.group_claim) != bool(self.group_roles):
            raise ValueError("a group mapping needs a claim and at least one group")
        return self

    def settings(self, method: TokenAuthMethod | None) -> SourceSettings:
        """The settings of the body, with the client authentication
        ``method`` that discovery gave. A source with a group mapping is
        always open (ADR 0137)."""
        return SourceSettings(
            name=self.name,
            client_id=self.client_id,
            token_endpoint_auth_method=method,
            api_audience=self.api_audience,
            admits="open" if self.group_claim else self.admits,
            group_claim=self.group_claim,
            group_roles=dict(self.group_roles),
            mfa_rule=self.mfa(),
        )

    def mfa(self) -> MfaRule | None:
        """The MFA rule of the body."""
        if self.mfa_rule is None:
            return None
        return MfaRule(self.mfa_rule.claim, tuple(self.mfa_rule.values))


def _https_url(value: str) -> str:
    if not value.lower().startswith("https://") or any(mark in value for mark in "?#"):
        raise ValueError("the issuer must be an https URL with no query")
    return value


class _NewSource(_SourceBody):
    """A new OIDC source. A ``client_file`` gives the issuer, the client ID
    and the client secret, and the body then holds none of the three
    (ADR 0168)."""

    issuer: Annotated[
        str, Field(min_length=9, max_length=2048), AfterValidator(_https_url)
    ]

    @model_validator(mode="before")
    @classmethod
    def _from_client_file(cls, raw: object) -> object:
        if not isinstance(raw, dict) or "client_file" not in raw:
            return raw
        typed = ("issuer", "client_id", "client_secret")
        if any(raw.get(name) for name in typed):
            raise ValueError(
                "a body with a client file holds no issuer, client ID or secret"
            )
        text = raw["client_file"]
        if not isinstance(text, str):
            raise ValueError("the client file must be text")  # noqa: TRY004 - pydantic reads only a ValueError
        found = read_client_file(text)
        rest = {name: value for name, value in raw.items() if name != "client_file"}
        return rest | {
            "issuer": found.issuer,
            "client_id": found.client_id,
            "client_secret": found.client_secret,
        }


#: The answer to each refusal of the store.
_SOURCE_REFUSED: dict[SourceRefusal, tuple[int, str]] = {
    "no-source": (404, "No identity source has this ID."),
    "passkey-source": (409, "The passkey source cannot be removed. Turn it off."),
    "issuer-taken": (409, "A source with this issuer exists."),
    "key-mismatch": (
        409,
        (
            "No loaded secret key matches the key ID that the job store holds."
            " Reset the lost secrets on the Settings page first."
        ),
    ),
    "unconfirmed": (
        409,
        "Run a test login through the source before you turn it on.",
    ),
    "another-source-on": (
        409,
        (
            "Another source logs people in. Turn it off first: an install has"
            " one source for people."
        ),
    ),
    "no-administrator": (
        409,
        "You cannot make this change: after it, no administrator could log in.",
    ),
}

_NEEDS_SECRET = "A source with a client ID needs its secret."
_NO_CLIENT_METHOD = (
    "The provider states none of these client authentication methods: "
    + " or ".join(get_args(TokenAuthMethod))
    + "."
)
_UNREADABLE = "The client secret of this source cannot be read. Give the secret again."


def _source_refusal(_raw: object, refused: ValidationError) -> str:
    """The words of a refused source: the rule of its first refused place."""
    return f"The source is not valid: {refused.errors()[0]['msg']}."


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.answer = json_message(status, message)


@dataclass(frozen=True)
class _Checked:
    """What the checks of a save found: the discovery and, for a source with
    a web login, Katra's client with the method that discovery gave."""

    found: oidc.Discovered
    client: oidc.Client | None


async def _discovered_source(
    request: Request, issuer: str, client_id: str | None, secret: str
) -> _Checked:
    """The discovery check and, for a web client, the pushed authorization
    request (ADR 0144), in a thread: each is a network call. The client
    authentication is the method that discovery gives (ADR 0168)."""
    state = oidc_state(request)
    client = None
    try:
        found = await asyncio.to_thread(oidc.discover, state.requests, issuer)
        if client_id is not None:
            if found.method is None:
                raise _Refused(422, _NO_CLIENT_METHOD)
            client = oidc.Client(client_id, method=found.method, secret=secret)
            await asyncio.to_thread(
                oidc.push_authorization,
                state.requests,
                found.endpoints,
                client,
                redirect_uri(request),
            )
    except oidc.SourceCheckFailed as failed:
        raise _Refused(422, str(failed)) from None
    return _Checked(found, client)


async def _sealed(request: Request, source_id: str, secret: str) -> bytes:
    """The ciphertext of a client secret for the row ``source_id``, under the
    key that :func:`~katra.secret_key.encrypting_key` gives (ADR 0150)."""
    state = oidc_state(request)
    keys = state.keys()
    stored = await access(request).tables.identity_sources.secret_key_id()
    try:
        key = encrypting_key(stored, keys)
    except OSError as exc:
        logger.error("the secret key could not be made: %s", exc)
        raise _Refused(500, key_not_made(exc)) from None
    except SecretKeyError as exc:
        logger.error("the secret key file fails its rules: %s", exc)
        raise _Refused(422, str(exc)) from None
    if key is None:
        status, message = _SOURCE_REFUSED["key-mismatch"]
        raise _Refused(status, message)
    if keys.current is None:
        state.keep_keys(LoadedKeys(key, keys.old, keys.generated))
    return encrypt(key, source_id, CLIENT_SECRET_FIELD, secret)


async def _test_claims(request: Request) -> tuple[str, LoginClaims] | None:
    session = session_of(request)
    return await access(request).tables.identity_sources.test_claims(session.id_sha256)


def _view(
    row: SourceRow, keys: LoadedKeys, tested: tuple[str, LoginClaims] | None
) -> dict[str, Any]:
    """One source as the page shows it: never its client secret."""
    claims = tested[1] if tested is not None and tested[0] == row.id else None
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "enabled": row.enabled,
        "for_people": row.for_people,
        "admits": row.admits,
        "issuer": row.issuer,
        "client_id": row.client_id,
        "api_audience": row.api_audience,
        "token_endpoint_auth_method": row.token_endpoint_auth_method,
        "group_claim": row.group_claim,
        "group_roles": dict(row.group_roles),
        "mfa_rule": None
        if row.mfa_rule is None
        else {"claim": row.mfa_rule.claim, "values": list(row.mfa_rule.values)},
        "waits_for_test_login": row.waits_for_test_login,
        "secret_set": row.client_secret is not None,
        "secret_changed_at": None
        if row.secret_changed_at is None
        else row.secret_changed_at.isoformat(),
        "secret_unreadable": row.client_id is not None
        and plain_secret(row, keys) is None,
        "test_login": None
        if claims is None
        else {
            "groups": list(claims.groups),
            "amr": list(claims.amr),
            "acr": claims.acr,
        },
    }


def add_identity_source_routes(app: FastAPI) -> None:
    """Add the JSON routes of the identity sources to ``app``."""

    @app.exception_handler(_Refused)
    async def refused(request: Request, exc: _Refused) -> Response:
        return exc.answer

    @app.get("/identity-sources/list")
    async def source_list(request: Request) -> Response:
        keys = oidc_state(request).keys()
        tested = await _test_claims(request)
        return JSONResponse(
            {
                "sources": [
                    _view(row, keys, tested)
                    for row in await access(
                        request
                    ).tables.identity_sources.identity_sources()
                ],
                "redirect_uri": redirect_uri(request),
                **recent_login_fields(caller_of(request)),
            }
        )

    @app.post("/identity-sources")
    async def add_source(request: Request) -> Response:
        """Check a new OIDC source and keep it, off and unconfirmed where it
        logs people in (ADR 0144)."""
        body: _NewSource = await model_body(
            request, _NewSource, MAX_SOURCE_BODY_BYTES, _source_refusal
        )
        if body.mfa_rule is not None:
            return json_message(
                409, "Add the MFA rule after a test login that passes it."
            )
        if body.client_id is not None and not body.client_secret:
            return json_message(400, _NEEDS_SECRET)
        checked = await _discovered_source(
            request, body.issuer, body.client_id, body.client_secret or ""
        )
        client, found = checked.client, checked.found
        settings = body.settings(None if client is None else client.method)
        source_id = str(uuid4())
        sealed = (
            None if client is None else await _sealed(request, source_id, client.secret)
        )
        caller = caller_of(request)
        made = await access(request).tables.identity_sources.add_source(
            source_id,
            issuer=body.issuer,
            settings=settings,
            client_secret=sealed,
            endpoints=found.endpoints.model_dump_json() if client else None,
            jwks_url=found.jwks_url,
            actor=caller.actor,
        )
        if not isinstance(made, list):
            return answer_change(made, _SOURCE_REFUSED)
        emit(made)
        return JSONResponse({"id": source_id}, status_code=201)

    @app.put("/identity-sources/{source_id}")
    async def change_source(source_id: str, request: Request) -> Response:
        """Change an OIDC source. The checks of the save run again, and an
        empty secret field keeps the stored secret."""
        body: _SourceBody = await model_body(
            request, _SourceBody, MAX_SOURCE_BODY_BYTES, _source_refusal
        )
        gate = access(request)
        row = await gate.tables.identity_sources.identity_source(source_id)
        if row is None or row.kind != "oidc" or row.issuer is None:
            return json_message(404, _SOURCE_REFUSED["no-source"][1])
        rule = body.mfa()
        if rule is not None and rule != row.mfa_rule:
            tested = await _test_claims(request)
            proven = (
                tested is not None
                and tested[0] == source_id
                and mfa_met(rule, tested[1].amr, tested[1].acr)
            )
            if not proven:
                return json_message(
                    409,
                    "Run a test login through this source that passes the new"
                    " MFA rule, then save the rule.",
                )
        secret = body.client_secret or None
        if secret is None and body.client_id is not None:
            if row.client_secret is None:
                return json_message(400, _NEEDS_SECRET)
            secret = plain_secret(row, oidc_state(request).keys())
            if secret is None:
                return json_message(409, _UNREADABLE)
        checked = await _discovered_source(
            request, row.issuer, body.client_id, secret or ""
        )
        client, found = checked.client, checked.found
        settings = body.settings(None if client is None else client.method)
        sealed = (
            await _sealed(request, source_id, body.client_secret)
            if body.client_secret
            else None
        )
        caller = caller_of(request)
        return answer_change(
            await gate.tables.identity_sources.change_source(
                source_id,
                settings,
                client_secret=sealed,
                endpoints=found.endpoints.model_dump_json() if client else None,
                jwks_url=found.jwks_url,
                actor=caller.actor,
                rp_id=gate.rp_id,
            ),
            _SOURCE_REFUSED,
        )

    class _Status(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

        enabled: bool

    @app.put("/identity-sources/{source_id}/status")
    async def set_status(source_id: str, request: Request) -> Response:
        """Turn a source on or off (ADRs 0139, 0154)."""
        body: _Status = await model_body(
            request, _Status, MAX_SOURCE_BODY_BYTES, _source_refusal
        )
        gate = access(request)
        row = await gate.tables.identity_sources.identity_source(source_id)
        if row is None:
            return json_message(404, _SOURCE_REFUSED["no-source"][1])
        keys = oidc_state(request).keys()
        if body.enabled and row.client_id is not None and not plain_secret(row, keys):
            return json_message(409, _UNREADABLE)
        caller = caller_of(request)
        return answer_change(
            await gate.tables.identity_sources.set_source_enabled(
                source_id, body.enabled, actor=caller.actor, rp_id=gate.rp_id
            ),
            _SOURCE_REFUSED,
        )

    @app.delete("/identity-sources/{source_id}")
    async def remove_source(source_id: str, request: Request) -> Response:
        gate = access(request)
        caller = caller_of(request)
        return answer_change(
            await gate.tables.identity_sources.remove_source(
                source_id, actor=caller.actor, rp_id=gate.rp_id
            ),
            _SOURCE_REFUSED,
        )

    @app.post("/identity-sources/{source_id}/test-login")
    async def start_test_login(source_id: str, request: Request) -> Response:
        """Start the test login of a source from the caller's session. The
        login record keeps that session (ADR 0140)."""
        gate = access(request)
        state = oidc_state(request)
        row = await gate.tables.identity_sources.identity_source(source_id)
        if row is None or row.endpoints is None:
            return json_message(404, "No source with a web login has this ID.")
        client = source_client(row, state.keys())
        if client is None:
            return json_message(409, _UNREADABLE)
        begun = await asyncio.to_thread(
            oidc.start,
            state.requests,
            oidc.endpoints_of(row.endpoints),
            client,
            redirect_uri(request),
        )
        token = await gate.tables.login_records.add_login_record(
            "test_login",
            oidc=OidcStart(
                state=begun.state,
                nonce=begun.nonce,
                pkce_verifier=begun.verifier,
                source_id=source_id,
                return_page=SIGN_IN_PATH,
            ),
            link_session=session_of(request).id_sha256,
        )
        answer = JSONResponse({"next": begun.url})
        set_login_cookie(answer, token)
        return answer


#: The Audit Record of a client secret that does not decrypt: a key that is
#: not loaded, or a ciphertext that fails its check, which shows a changed
#: row (ADR 0150).
UnreadableEvent = Literal["client_secret_unreadable", "client_secret_changed_outside"]


def unreadable_event(row: SourceRow, keys: LoadedKeys) -> UnreadableEvent:
    """Why the client secret of ``row`` does not decrypt."""
    if row.client_secret is None or keys.for_id(key_id_of(row.client_secret)) is None:
        return "client_secret_unreadable"
    return "client_secret_changed_outside"


async def report_unreadable_secrets(tables: AccountTables, keys: LoadedKeys) -> None:
    """At the start, write one error line and one Audit Record for each
    client secret that does not decrypt (ADR 0150), with the event of
    :func:`unreadable_event`. Only that source goes out of use; the app
    starts."""
    for row in await tables.identity_sources.identity_sources():
        if row.client_secret is None or plain_secret(row, keys) is not None:
            continue
        event = unreadable_event(row, keys)
        logger.error(
            "the client secret of the identity source %s is out of use (%s):"
            " give the secret again on the Sign-in page",
            row.id,
            event,
        )
        emit(
            await tables.audit_records.audit(
                AuditEntry(
                    event=event,
                    outcome="refused",
                    actor=SERVICE,
                    detail={"source_id": row.id},
                )
            )
        )
