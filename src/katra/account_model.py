"""The facts of an Account, a Session and a passkey, with no store code.

:mod:`katra.accounts` keeps these facts in the ``sql`` store. This module
imports no SQLAlchemy, so ``import katra`` works without the ``sql`` extra
(ADR 0023).
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator

from katra.sources import plain_name

#: The Deployment Settings of the two session timeouts (ADR 0139).
SESSION_IDLE_VAR = "KATRA_SESSION_IDLE_MINUTES"
SESSION_LIFETIME_VAR = "KATRA_SESSION_LIFETIME_HOURS"


@dataclass(frozen=True)
class TimeoutRange:
    """The range of one session timeout, in its unit, and its default. The
    strictest value is the low end (ADR 0152)."""

    unit: Literal["minutes", "hours"]
    low: int
    high: int
    default: int

    def of(self, count: int) -> timedelta:
        """The span of ``count`` of the unit of the range."""
        return timedelta(**{self.unit: count})


#: The range of each session timeout, by its variable.
TIMEOUT_RANGES: dict[str, TimeoutRange] = {
    SESSION_IDLE_VAR: TimeoutRange("minutes", 5, 60, 60),
    SESSION_LIFETIME_VAR: TimeoutRange("hours", 1, 24, 8),
}
#: How many passkeys the passkey Principal of one account holds (ADR 0151).
MAX_PASSKEYS = 10
#: How many Sessions one account holds (ADR 0139).
MAX_SESSIONS = 10
#: How long a login record lasts: the life of ``__Host-katra-login``.
LOGIN_RECORD_LIFE = timedelta(minutes=10)
#: How old a login may be and still count as a recent login (ADR 0139).
RECENT_LOGIN = timedelta(minutes=15)
#: A page with a recent-login write asks for a login at open when less than
#: this time of the window is left (ADR 0139).
RECENT_LOGIN_PROMPT = timedelta(minutes=5)
#: The most characters of the name of a passkey.
MAX_PASSKEY_NAME_CHARS = 100
#: How many API Keys one Machine Account holds (ADR 0151).
MAX_API_KEYS = 2
#: The lives in days that an administrator can give an API Key, and the
#: default (ADR 0151).
KeyDays = Literal[30, 90, 365]
DEFAULT_KEY_DAYS: KeyDays = 90
#: The Accounts page lists each key that expires within this time (ADR 0151).
KEY_WARNING = timedelta(days=14)
#: The start of each API Key. ``/v1`` tells a key from a JWT by it.
API_KEY_PREFIX = "katra_api_"
#: An API Key: the prefix and 256 random bits as 52 lowercase base32
#: characters.
API_KEY_SHAPE = re.compile(API_KEY_PREFIX + "[a-z2-7]{52}")
#: How many of the last characters of a key the store keeps as its hint.
KEY_HINT_CHARS = 4
#: The most characters of an account name, after the trim.
MAX_ACCOUNT_NAME_CHARS = 200
#: How long an Invitation lasts (ADR 0137).
INVITATION_LIFE = timedelta(days=7)
#: The most characters of the note of an Invitation.
MAX_NOTE_CHARS = 200
#: How long a Link Code lasts (ADR 0144).
LINK_CODE_LIFE = timedelta(days=7)

#: The kinds of object whose owner
#: :meth:`katra.accounts.AccountStore.owner_of` reads.
TargetKind = Literal["job", "control", "file", "account"]
#: What a login record is for.
LoginPurpose = Literal["setup", "login", "passkey", "invitation", "link_code"]
#: The two Roles (ADR 0149).
Role = Literal["administrator", "member"]
#: The two kinds of Account.
AccountKind = Literal["person", "machine"]
#: How a Principal joined its account: the CHECK ``principal_link_method``.
LinkMethod = Literal["setup", "invitation", "link_code", "open_source"]


def digest(secret: str | bytes) -> str:
    """The SHA-256 of ``secret`` as hex: the one form in which the store
    holds a code or an ID that a person presents."""
    data = secret.encode() if isinstance(secret, str) else secret
    return hashlib.sha256(data).hexdigest()


def new_token() -> str:
    """A new 256-bit random value from the operating system, as URL-safe text."""
    return secrets.token_urlsafe(32)


def account_name(value: str) -> str:
    """The name of an account as a person gives it: trimmed, then at most
    :data:`MAX_ACCOUNT_NAME_CHARS` characters on one line with no control
    or formatting character. It is the one reader of the rule of an account
    name, for the setup and for a Machine Account.
    ``tests/test_one_reader_lints.py`` holds this rule."""
    name = plain_name(value.strip())
    if not 1 <= len(name) <= MAX_ACCOUNT_NAME_CHARS:
        raise ValueError(f"must hold 1 to {MAX_ACCOUNT_NAME_CHARS} characters")
    return name


#: A body field that holds an account name (:func:`account_name`).
AccountName = Annotated[str, AfterValidator(account_name)]
#: A body field that holds the name of a Team, which follows the rule of an
#: account name.
TeamName = AccountName


def passkey_name(value: str) -> str:
    """The name of a passkey as a person gives it: trimmed, then at most
    :data:`MAX_PASSKEY_NAME_CHARS` characters on one line with no control or
    formatting character."""
    name = plain_name(value.strip())
    if not 1 <= len(name) <= MAX_PASSKEY_NAME_CHARS:
        raise ValueError(f"must hold 1 to {MAX_PASSKEY_NAME_CHARS} characters")
    return name


#: A body field that holds a passkey name (:func:`passkey_name`).
PasskeyName = Annotated[str, AfterValidator(passkey_name)]


def new_api_key() -> str:
    """A new API Key: :data:`API_KEY_PREFIX` and 256 random bits from the
    operating system, as 52 lowercase base32 characters (ADR 0151)."""
    text = base64.b32encode(secrets.token_bytes(32)).decode().rstrip("=").lower()
    return API_KEY_PREFIX + text


def key_expired(expires_at: datetime, now: datetime) -> bool:
    """Whether an API Key that expires at ``expires_at`` has expired at
    ``now`` (ADR 0151). Each check of a key's expiry calls it.
    ``tests/test_one_reader_lints.py`` holds this rule."""
    return expires_at <= now


def is_api_key(bearer: str) -> bool:
    """Whether ``/v1`` reads the bearer value ``bearer`` as an API Key and
    not as a JWT: the prefix decides (ADR 0151)."""
    return bearer.startswith(API_KEY_PREFIX)


@dataclass(frozen=True)
class Actor:
    """Who acted, as the person was at the event, and from where."""

    owner_id: str | None = None
    name: str | None = None
    email: str | None = None
    client_address: str | None = None
    request_id: str | None = None
    #: The issuer and ``sub`` of a refused identity with no account.
    issuer: str | None = None
    sub: str | None = None


@dataclass(frozen=True)
class Account:
    """One Account, as a request reads it."""

    owner_id: str
    kind: AccountKind
    role: Role
    name: str
    email: str | None
    disabled_at: datetime | None
    made_by_recovery: bool

    @property
    def web_login(self) -> bool:
        """Whether a person can log in to the web app with the account. A
        Machine Account has no web login and no Session, and only ``/v1``
        serves it (ADR 0146). It is the one reader of the account's kind.
        ``tests/test_one_reader_lints.py`` holds this rule."""
        return self.kind == "person"

    def actor(self, client_address: str | None, request_id: str | None) -> Actor:
        """The account as the actor of an Audit Record."""
        return Actor(
            owner_id=self.owner_id,
            name=self.name,
            email=self.email,
            client_address=client_address,
            request_id=request_id,
        )


@dataclass(frozen=True)
class SessionView:
    """One live Session and its Account."""

    id_sha256: str
    account: Account
    principal_id: str
    passkey_id: str | None
    login_at: datetime
    last_used_at: datetime
    #: The settings revision that the store held at the read (ADR 0153).
    settings_revision: int


@dataclass(frozen=True)
class SessionRow:
    """One live Session as the Sessions page lists it."""

    id_sha256: str
    browser_label: str
    login_at: datetime
    last_used_at: datetime


@dataclass(frozen=True)
class LoginRecord:
    """One login in progress, which the browser holds by its ID."""

    purpose: LoginPurpose
    challenge: bytes | None
    name: str | None
    user_handle: bytes | None
    #: The digest of the Invitation of an ``invitation`` record.
    invitation_digest: str | None = None
    #: The digest of the Link Code of a ``link_code`` record.
    link_code_digest: str | None = None


@dataclass(frozen=True)
class NewPasskey:
    """A passkey that a registration verified."""

    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: Sequence[str]
    name: str
    rp_id: str


@dataclass(frozen=True)
class PasskeyHolder:
    """A stored passkey with its Principal and Account."""

    passkey_id: str
    public_key: bytes
    sign_count: int
    principal_id: str
    account: Account
    #: Whether the passkey's Principal logs in to the account
    #: (:func:`katra.accounts.way_in`).
    logs_in: bool


@dataclass(frozen=True)
class InvitationView:
    """One open Invitation as the Accounts page shows it: never its code.
    The digest of the code is its ID."""

    digest: str
    role: Role
    note: str | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class IssuedInvitation:
    """A new Invitation. ``code`` leaves the service once, in the link of the
    create response."""

    code: str
    view: InvitationView


@dataclass(frozen=True)
class LinkCodeView:
    """One open Link Code as the account page shows it: never its code. The
    digest of the code is its ID."""

    digest: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class IssuedLinkCode:
    """A new Link Code. ``code`` leaves the service once, in the link of the
    create response."""

    code: str
    view: LinkCodeView


@dataclass(frozen=True)
class PasskeyView:
    """One passkey as the account page shows it: never its key."""

    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None


@dataclass(frozen=True)
class LinkStart:
    """What the page of an open Link Code shows, and what its registration
    needs: the account's name, the WebAuthn user handle of its passkey
    Principal and each passkey that the person can check for removal."""

    digest: str
    account_name: str
    user_handle: bytes
    passkeys: tuple[PasskeyView, ...]
    #: The credential ID of each passkey of the Principal, which the
    #: registration excludes.
    credential_ids: tuple[bytes, ...]


@dataclass(frozen=True)
class PrincipalView:
    """One way into an account, as the account page shows it."""

    source_name: str
    link_method: LinkMethod
    linked_at: datetime
    last_login_at: datetime | None
    passkeys: tuple[PasskeyView, ...]


@dataclass(frozen=True)
class AccountDetail:
    """One account as its page shows it."""

    account: Account
    created_at: datetime
    principals: tuple[PrincipalView, ...]
    sessions: int
    link_codes: tuple[LinkCodeView, ...]
    #: Whether the account holds a passkey Principal, which a Link Code
    #: needs.
    passkey_principal: bool


@dataclass(frozen=True)
class InstallState:
    """The facts of the ``install`` row that a start reads."""

    recovery_number: int
    setup_code_sha256: str | None


@dataclass(frozen=True)
class Audience:
    """The audience of a Framework Restriction (ADR 0148): the IDs of its
    Teams and the owner IDs of its accounts. An empty audience leaves the
    framework to administrators."""

    teams: frozenset[str]
    accounts: frozenset[str]

    def opens_to(self, owner_id: str, teams: frozenset[str]) -> bool:
        """Whether the account ``owner_id``, in the Teams ``teams``, is in
        the audience. The audience is a union: no entry denies."""
        return owner_id in self.accounts or bool(teams & self.teams)


@dataclass(frozen=True)
class FrameworkAccess:
    """What decides the frameworks that one account can run (ADR 0148): its
    role, its Teams, and each Framework Restriction by its framework name,
    which is a plain string, so a record of a framework that the install no
    longer carries still loads."""

    role: Role
    teams: frozenset[str]
    restrictions: Mapping[str, Audience]


@dataclass(frozen=True)
class TeamView:
    """One Team as the Teams page shows it."""

    id: str
    name: str
    #: The owner IDs of the members.
    members: tuple[str, ...]


#: The two kinds of ``/v1`` credential of a Machine Account (ADR 0146).
CredentialKind = Literal["api_key", "principal"]


@dataclass(frozen=True)
class Credential:
    """The credential that a ``/v1`` request presented, and its Account."""

    kind: CredentialKind
    #: The ID of the ``api_keys`` row or of the ``principals`` row.
    id: str
    account: Account


@dataclass(frozen=True)
class KeyCheck:
    """What the store found for a presented API Key. ``credential`` is
    ``None`` for an unknown key, which a revoked key is too."""

    credential: Credential | None
    expired: bool


@dataclass(frozen=True)
class IssuedKey:
    """A new API Key. ``key`` leaves the service once, in the response of
    its create."""

    id: str
    key: str
    hint: str
    expires_at: datetime


@dataclass(frozen=True)
class KeyView:
    """One API Key as the Accounts page shows it: never the key itself."""

    id: str
    owner_id: str
    hint: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None

    @property
    def label(self) -> str:
        """The key as a page names it: the prefix and the hint."""
        return f"{API_KEY_PREFIX}…{self.hint}"

    def expired(self, now: datetime) -> bool:
        """Whether the key expired at or before ``now``."""
        return key_expired(self.expires_at, now)

    def expiring(self, now: datetime) -> bool:
        """Whether the key is still valid at ``now`` and expires in the next
        :data:`KEY_WARNING`."""
        return not key_expired(self.expires_at, now) and (
            self.expires_at <= now + KEY_WARNING
        )


@dataclass(frozen=True)
class ApiSource:
    """An OIDC source whose tokens ``/v1`` accepts."""

    issuer: str
    audience: str
    jwks_url: str


def timeout_refusal(var: str, value: str) -> str | None:
    """Why ``value`` is no value of the session timeout ``var``, or ``None``.

    :func:`session_timeouts` and the save of the Settings page call it.
    """
    span = TIMEOUT_RANGES[var]
    if value.isascii() and value.isdigit() and span.low <= int(value) <= span.high:
        return None
    return f"must be a whole number of {span.unit} from {span.low} to {span.high}"


@dataclass(frozen=True)
class SessionTimeouts:
    """The idle timeout and the lifetime of each Session, and the variable of
    each value outside its range, which took the strictest value."""

    idle: timedelta
    lifetime: timedelta
    refused: tuple[str, ...]


def session_timeouts(env: Mapping[str, str]) -> SessionTimeouts:
    """The session timeouts of ``env``. An unset variable takes its default,
    and a value outside its range takes the strictest value of the range:
    5 minutes idle and 1 hour in all (ADR 0152)."""
    counts: dict[str, int] = {}
    refused = []
    for var, span in TIMEOUT_RANGES.items():
        value = env.get(var, "").strip()
        if not value:
            counts[var] = span.default
        elif timeout_refusal(var, value) is None:
            counts[var] = int(value)
        else:
            counts[var] = span.low
            refused.append(var)
    return SessionTimeouts(
        idle=TIMEOUT_RANGES[SESSION_IDLE_VAR].of(counts[SESSION_IDLE_VAR]),
        lifetime=TIMEOUT_RANGES[SESSION_LIFETIME_VAR].of(counts[SESSION_LIFETIME_VAR]),
        refused=tuple(refused),
    )


def env_variables() -> tuple[str, ...]:
    """The variables of the session timeouts."""
    return tuple(TIMEOUT_RANGES)
