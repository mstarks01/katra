"""The identity of a caller, and the in-process engine's own principals.

An :class:`Identity` is the pair of an issuer and the ``sub`` claim that the
issuer states. The ``/v1`` verifier gives one for a bearer token, and the store
links it through a **Principal** row to an **Account** (ADR 0146).

The in-process engine has no token and no job store. It names each caller
under :data:`LOCAL_ISSUER`, which no OIDC issuer can be, because an OIDC issuer
is an ``https`` URL, and it keeps a :class:`Principal` for each caller in a
:class:`PrincipalTable`, which gives the caller a random UUIDv4 owner ID.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

logger = logging.getLogger(__name__)

#: The issuer of every principal the in-process engine names. No source row
#: holds it, so no ``/v1`` token names it.
LOCAL_ISSUER = "local:"


@dataclass(frozen=True)
class Identity:
    """Who a caller is: the issuer, and the ``sub`` claim that issuer states."""

    issuer: str
    sub: str

    @classmethod
    def local(cls, caller: str) -> Identity:
        """The identity of an in-process engine caller, under the reserved issuer."""
        return cls(issuer=LOCAL_ISSUER, sub=caller)


@dataclass(frozen=True)
class Principal:
    """One identity the service knows, and the owner ID that stands for it.

    It holds these four fields and nothing more. The identity provider owns
    the account status, so a principal has no name, no email and no flag.
    """

    owner_id: str
    issuer: str
    sub: str
    created_at: datetime

    @classmethod
    def new(cls, identity: Identity) -> Principal:
        """A principal for ``identity`` with a new random owner ID.

        A UUIDv4, never a UUIDv7, which shows when it was made, and never a
        hash, which anyone who knows the ``sub`` can compute.
        """
        return cls(
            owner_id=str(uuid4()),
            issuer=identity.issuer,
            sub=identity.sub,
            created_at=datetime.now(UTC),
        )

    @property
    def identity(self) -> Identity:
        return Identity(issuer=self.issuer, sub=self.sub)


def log_created(principal: Principal) -> None:
    """Write the one log line that carries a ``sub``: the creation of a principal.

    Every other log line names the owner by its owner ID. The ``repr`` of each
    claim keeps a line break in it from forging a second record (CWE-117).
    """
    logger.info(
        "principal %s created for issuer %r, sub %r",
        principal.owner_id,
        principal.issuer,
        principal.sub,
    )


class PrincipalTable:
    """Principals held in process memory, keyed by identity."""

    def __init__(self) -> None:
        self._by_identity: dict[Identity, Principal] = {}
        self._owner_ids: set[str] = set()

    def find(self, identity: Identity) -> Principal | None:
        return self._by_identity.get(identity)

    def holds(self, owner_id: str) -> bool:
        """Whether a principal here has ``owner_id``."""
        return owner_id in self._owner_ids

    def add(self, principal: Principal) -> None:
        """Keep ``principal``. Its identity and its owner ID must be new here."""
        if principal.identity in self._by_identity or self.holds(principal.owner_id):
            raise ValueError(f"principal {principal.owner_id} is already held")
        self._by_identity[principal.identity] = principal
        self._owner_ids.add(principal.owner_id)
