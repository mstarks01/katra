"""The facts of an Account, a Session and a passkey, with no store code.

:mod:`katra.accounts` keeps these facts in the ``sql`` store. This module
imports no SQLAlchemy, so ``import katra`` works without the ``sql`` extra
(ADR 0023).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

#: How long a Session lasts with no request, and in all (ADR 0139).
SESSION_IDLE = timedelta(hours=1)
SESSION_LIFETIME = timedelta(hours=8)
#: How many passkeys the passkey Principal of one account holds (ADR 0151).
MAX_PASSKEYS = 10
#: How many Sessions one account holds (ADR 0139).
MAX_SESSIONS = 10
#: How long a login record lasts: the life of ``__Host-katra-login``.
LOGIN_RECORD_LIFE = timedelta(minutes=10)
#: How old a login may be and still count as a recent login (ADR 0139).
RECENT_LOGIN = timedelta(minutes=15)

#: The kinds of object whose owner
#: :meth:`katra.accounts.AccountStore.owner_of` reads.
TargetKind = Literal["job", "control", "file", "account"]
#: What a login record is for.
LoginPurpose = Literal["setup", "login", "passkey"]
#: The two Roles (ADR 0149).
Role = Literal["administrator", "member"]
#: The two kinds of Account.
AccountKind = Literal["person", "machine"]


def digest(secret: str | bytes) -> str:
    """The SHA-256 of ``secret`` as hex: the one form in which the store
    holds a code or an ID that a person presents."""
    data = secret.encode() if isinstance(secret, str) else secret
    return hashlib.sha256(data).hexdigest()


def new_token() -> str:
    """A new 256-bit random value from the operating system, as URL-safe text."""
    return secrets.token_urlsafe(32)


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


@dataclass(frozen=True)
class LoginRecord:
    """One login in progress, which the browser holds by its ID."""

    purpose: LoginPurpose
    challenge: bytes | None
    name: str | None
    user_handle: bytes | None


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


@dataclass(frozen=True)
class InstallState:
    """The facts of the ``install`` row that a start reads."""

    recovery_number: int
    setup_code_sha256: str | None


@dataclass(frozen=True)
class ApiSource:
    """An OIDC source whose tokens ``/v1`` accepts."""

    issuer: str
    audience: str
    jwks_url: str
