"""The account tables of one ``sql`` store, by area.

The account tables exist only in the ``sql`` store (#2428). Each area of them
has its own store class, and :class:`AccountTables` holds one store of each
area, all on the transactions of :class:`~katra.sql_store.SqlJobStore`.
"""

from __future__ import annotations

from dataclasses import dataclass

from katra.account_rows import Transaction
from katra.accounts import AccountStore
from katra.audit_records import AuditRecords
from katra.identity_sources import IdentitySources
from katra.install_setup import Setup
from katra.invitations import Invitations
from katra.link_codes import LinkCodes
from katra.login_records import LoginRecords
from katra.machine_accounts import MachineAccounts
from katra.passkeys import Passkeys
from katra.sessions import Sessions


@dataclass(frozen=True)
class AccountTables:
    """The store of each area of the account tables of one ``sql`` store.

    Each store reads and writes in the transactions of the job store, so a
    change and its Audit Record commit together (ADR 0145). Each method that
    writes returns the audit rows that it wrote, and the caller writes their
    lines with :func:`~katra.audit.emit` after the commit.
    """

    audit_records: AuditRecords
    setup: Setup
    login_records: LoginRecords
    passkeys: Passkeys
    sessions: Sessions
    invitations: Invitations
    link_codes: LinkCodes
    machine_accounts: MachineAccounts
    identity_sources: IdentitySources
    accounts: AccountStore

    @classmethod
    def of(cls, transaction: Transaction) -> AccountTables:
        """The store of each area on ``transaction``."""
        return cls(
            audit_records=AuditRecords(transaction),
            setup=Setup(transaction),
            login_records=LoginRecords(transaction),
            passkeys=Passkeys(transaction),
            sessions=Sessions(transaction),
            invitations=Invitations(transaction),
            link_codes=LinkCodes(transaction),
            machine_accounts=MachineAccounts(transaction),
            identity_sources=IdentitySources(transaction),
            accounts=AccountStore(transaction),
        )
