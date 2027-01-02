"""The Permissions, the Roles and the one check of each access (ADR 0149).

:func:`authorize` is **the one check**. It reads the owner of a target through
:meth:`~katra.accounts.Accounts.owner_of`, which only its decision
(:func:`_decide`) calls, and returns a :class:`Grant`. A route takes an owner
ID only from a grant.

* An object of the caller's account needs the ``_own`` form of the
  permission, and a refusal there is a 403 (:class:`Forbidden`).
* An object of another account needs the ``_any`` form. Without it, the
  object reads as one that does not exist (:class:`NotFound`). With it, the
  check writes an Audit Record before the route reads the object, and
  refuses where that write fails.
* A permission whose row answers :attr:`PermissionRow.recent_login` needs a
  login in the last :data:`~katra.account_model.RECENT_LOGIN`
  (:class:`ReauthRequired`).

Each app keeps one route table of :class:`RouteRow`, keyed by method and
path, and one dependency on the whole app reads it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, TypeVar, get_args

from starlette.requests import HTTPConnection

from katra.account_model import (
    RECENT_LOGIN,
    RECENT_LOGIN_PROMPT,
    Account,
    FrameworkAccess,
    Role,
    SessionView,
    TargetKind,
    login_role,
    mfa_lowers,
)
from katra.audit import Actor, AuditEntry, AuditRow
from katra.controls import CONTROL_ID_PATTERN
from katra.jobs import JOB_ID_PATTERN, StreamClose
from katra.owner_files import OWNER_FILE_ID_PATTERN
from katra.rate_limit import LimitedRoute, RateLimiter

logger = logging.getLogger(__name__)

#: The shape of the ID of each kind of target. An ID of another shape reads
#: as missing before the check reads the store. The table answers for every
#: name of :data:`~katra.account_model.TargetKind`.
ID_PATTERNS: dict[TargetKind, re.Pattern[str]] = {
    "job": JOB_ID_PATTERN,
    "control": CONTROL_ID_PATTERN,
    "file": OWNER_FILE_ID_PATTERN,
    "account": re.compile(r"[0-9A-Za-z-]{1,64}"),
}

#: The family of each permission: the part of its name before the verb.
Family = Literal[
    "work",
    "controls",
    "files",
    "settings",
    "identity_sources",
    "principals",
    "sessions",
    "invitations",
    "link_codes",
    "api_keys",
    "accounts",
    "accounts.role",
    "accounts.status",
    "audit",
    "framework_restrictions",
    "teams",
    "accounts.limits",
]

#: Each permission that a Role can hold.
Permission = Literal[
    "work.create",
    "work.read_own",
    "work.read_any",
    "work.change_own",
    "work.change_any",
    "work.delete_own",
    "work.delete_any",
    "work.stop_own",
    "work.stop_any",
    "controls.create",
    "controls.read_own",
    "controls.read_any",
    "controls.change_own",
    "controls.change_any",
    "controls.delete_own",
    "controls.delete_any",
    "files.create",
    "files.read_own",
    "files.read_any",
    "files.change_own",
    "files.change_any",
    "files.delete_own",
    "files.delete_any",
    "settings.read",
    "settings.change",
    "settings.delete",
    "identity_sources.read",
    "identity_sources.change",
    "principals.change_own",
    "principals.delete_own",
    "principals.delete_any",
    "sessions.delete_own",
    "sessions.delete_any",
    "invitations.create",
    "invitations.delete",
    "link_codes.create",
    "link_codes.delete",
    "api_keys.create",
    "api_keys.delete",
    "accounts.read",
    "accounts.create",
    "accounts.role.change",
    "accounts.status.change",
    "accounts.delete",
    "audit.read",
    "framework_restrictions.read",
    "framework_restrictions.change",
    "teams.read",
    "teams.change",
    "accounts.limits.change",
]


#: What the action of a permission does. A ``read`` shows a thing. A ``revoke``
#: withdraws a credential that an administrator issued, an Invitation, a Link
#: Code or an API Key, or it stops a running job, which spends paid model calls
#: until it ends (ADR 0152). A revoke ends no Session. A ``change`` makes, changes or
#: deletes any other thing.
PermissionEffect = Literal["read", "change", "revoke"]


@dataclass(frozen=True)
class PermissionRow:
    """One row of :data:`PERMISSIONS`."""

    #: The roles that hold the permission.
    roles: frozenset[Role]
    #: What the action does: a read, a change or a revoke.
    effect: PermissionEffect
    #: Whether the action changes the caller's own passkeys or ends the
    #: caller's own Sessions (ADR 0139), which a ``member`` also does.
    own_login: bool = False

    @property
    def recent_login(self) -> bool:
        """Whether the action needs a login in the last 15 minutes (ADR 0139):
        a change of the caller's own login, and each ``change`` that not every
        role holds, such as each administrator change. A read and a revoke
        need none, so an administrator revokes a leaked credential or stops a
        running job at once (#2510). It is the one reader of the rule."""
        return self.own_login or (self.effect == "change" and self.roles != _EVERY_ROLE)


_EVERY_ROLE: frozenset[Role] = frozenset(get_args(Role))
# partial: the roles that hold an administrative permission
_ADMIN: frozenset[Role] = frozenset({"administrator"})

#: Each permission, with its roles and its effect (ADR 0149). The table
#: answers for every name of :data:`Permission`.
PERMISSIONS: dict[Permission, PermissionRow] = {
    "work.create": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "work.read_own": PermissionRow(roles=_EVERY_ROLE, effect="read"),
    "work.read_any": PermissionRow(roles=_ADMIN, effect="read"),
    "work.change_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "work.change_any": PermissionRow(roles=_ADMIN, effect="change"),
    "work.delete_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "work.delete_any": PermissionRow(roles=_ADMIN, effect="change"),
    "work.stop_own": PermissionRow(roles=_EVERY_ROLE, effect="revoke"),
    "work.stop_any": PermissionRow(roles=_ADMIN, effect="revoke"),
    "controls.create": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "controls.read_own": PermissionRow(roles=_EVERY_ROLE, effect="read"),
    "controls.read_any": PermissionRow(roles=_ADMIN, effect="read"),
    "controls.change_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "controls.change_any": PermissionRow(roles=_ADMIN, effect="change"),
    "controls.delete_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "controls.delete_any": PermissionRow(roles=_ADMIN, effect="change"),
    "files.create": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "files.read_own": PermissionRow(roles=_EVERY_ROLE, effect="read"),
    "files.read_any": PermissionRow(roles=_ADMIN, effect="read"),
    "files.change_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "files.change_any": PermissionRow(roles=_ADMIN, effect="change"),
    "files.delete_own": PermissionRow(roles=_EVERY_ROLE, effect="change"),
    "files.delete_any": PermissionRow(roles=_ADMIN, effect="change"),
    "settings.read": PermissionRow(roles=_ADMIN, effect="read"),
    "settings.change": PermissionRow(roles=_ADMIN, effect="change"),
    # The reset of the lost secrets (ADR 0153).
    "settings.delete": PermissionRow(roles=_ADMIN, effect="change"),
    "identity_sources.read": PermissionRow(roles=_ADMIN, effect="read"),
    "identity_sources.change": PermissionRow(roles=_ADMIN, effect="change"),
    "principals.change_own": PermissionRow(
        roles=_EVERY_ROLE, effect="change", own_login=True
    ),
    "principals.delete_own": PermissionRow(
        roles=_EVERY_ROLE, effect="change", own_login=True
    ),
    "principals.delete_any": PermissionRow(roles=_ADMIN, effect="change"),
    "sessions.delete_own": PermissionRow(
        roles=_EVERY_ROLE, effect="change", own_login=True
    ),
    "sessions.delete_any": PermissionRow(roles=_ADMIN, effect="change"),
    "invitations.create": PermissionRow(roles=_ADMIN, effect="change"),
    "invitations.delete": PermissionRow(roles=_ADMIN, effect="revoke"),
    "link_codes.create": PermissionRow(roles=_ADMIN, effect="change"),
    "link_codes.delete": PermissionRow(roles=_ADMIN, effect="revoke"),
    "api_keys.create": PermissionRow(roles=_ADMIN, effect="change"),
    "api_keys.delete": PermissionRow(roles=_ADMIN, effect="revoke"),
    "accounts.read": PermissionRow(roles=_ADMIN, effect="read"),
    "accounts.create": PermissionRow(roles=_ADMIN, effect="change"),
    "accounts.role.change": PermissionRow(roles=_ADMIN, effect="change"),
    # The disable and the re-enable (ADR 0143).
    "accounts.status.change": PermissionRow(roles=_ADMIN, effect="change"),
    # The account delete, which deletes the work (ADRs 0143, 0154).
    "accounts.delete": PermissionRow(roles=_ADMIN, effect="change"),
    # The Audit page: its list, its export and its chain check, and the last
    # change of each row on the Settings page (ADR 0145).
    "audit.read": PermissionRow(roles=_ADMIN, effect="read"),
    # A Framework Restriction and its audience, and a Team and its members
    # (ADR 0148).
    "framework_restrictions.read": PermissionRow(roles=_ADMIN, effect="read"),
    "framework_restrictions.change": PermissionRow(roles=_ADMIN, effect="change"),
    "teams.read": PermissionRow(roles=_ADMIN, effect="read"),
    "teams.change": PermissionRow(roles=_ADMIN, effect="change"),
    # The Limit Override of an account (ADR 0142).
    "accounts.limits.change": PermissionRow(roles=_ADMIN, effect="change"),
}

#: The roles whose passkeys log in also while the passkey source is off
#: (ADR 0151): the roles that can change an identity source, so an install
#: with an OIDC source keeps a way to change its sources that does not
#: depend on the provider. The rule of an Invitation, the SQL rule of a way
#: in and the Accounts and Teams page read it.
# partial: another role cannot change an identity source
PASSKEY_SOURCE_OFF_ROLES: frozenset[Role] = PERMISSIONS["identity_sources.change"].roles

#: The roles that run each carried framework (ADR 0148): the roles that can
#: change a restriction, which therefore controls nothing for them.
#: :func:`runnable_frameworks` reads it.
# partial: a restriction applies to each other role
UNRESTRICTED_ROLES: frozenset[Role] = PERMISSIONS["framework_restrictions.change"].roles

#: The roles of the accounts that the guard of ADR 0143 keeps one of that can
#: log in: the roles that can change the role of an account, so the install
#: keeps an account that can give each permission again.
# partial: another role cannot change the role of an account
GUARDED_ROLES: frozenset[Role] = PERMISSIONS["accounts.role.change"].roles

#: The recent-login permissions that no route checks. A route that checks one
#: removes it here.
# test-only: the test of unused permissions reads this set
AWAITING_ROUTES: frozenset[Permission] = frozenset()  # partial: a route checks the rest

#: The verbs of a family.
Verb = Literal["create", "read", "change", "delete", "stop"]


def granted_owner(request: HTTPConnection) -> str:
    """The owner ID of the request's grant, which the guard of each app
    keeps on the request: the one source of a route's owner."""
    grant: Grant = request.state.grant
    return grant.owner_id


def caller_of(request: HTTPConnection) -> Caller:
    """The caller that the guard of each app read for ``request`` and keeps on
    it: the one source of a route's caller."""
    caller: Caller = request.state.caller
    return caller


def held(role: Role) -> frozenset[Permission]:
    """The permissions that ``role`` holds. A page shows a link or a button
    only where this set holds the permission of its route."""
    return frozenset(name for name, row in PERMISSIONS.items() if role in row.roles)


@dataclass(frozen=True)
class Caller:
    """Who makes a request: the account, and the login that it rests on."""

    account: Account
    #: When the person of the web session last gave a credential
    #: (:attr:`~katra.account_model.SessionView.recent_login_at`), or
    #: ``None`` where no time is known and for a ``/v1`` token, which has no
    #: login.
    recent_login_at: datetime | None
    client_address: str | None
    request_id: str | None
    #: Whether the login of the session met the current MFA rule of its
    #: source (ADR 0139). A ``/v1`` token has no such rule.
    mfa_met: bool = True

    @classmethod
    def of_session(cls, session: SessionView, actor: Actor) -> Caller:
        """The caller of a web Session, with the Account and the login as
        ``session`` holds them, from the client address and the request ID of
        ``actor``. **The one reader of a Session for a caller**:
        each request, each check of an open event stream and the confirm of a
        test login call it, so each check reads the role and the MFA rule as
        the store holds them now. ``tests/test_one_reader_lints.py`` holds
        this rule."""
        return cls(
            account=session.account,
            recent_login_at=session.recent_login_at,
            client_address=actor.client_address,
            request_id=actor.request_id,
            mfa_met=session.mfa_met,
        )

    @property
    def actor(self) -> Actor:
        return self.account.actor(self.client_address, self.request_id)

    @property
    def role(self) -> Role:
        """The role whose permissions the caller holds: the account's role,
        except that a session of an ``administrator`` account whose login did
        not meet the current MFA rule of its source acts as a ``member``
        (ADR 0139), by :func:`~katra.account_model.login_role`. The check
        and the pages read it."""
        return login_role(self.account.role, self.mfa_met)

    @property
    def needs_mfa_login(self) -> bool:
        """Whether an administrator page asks the caller for a new login that
        meets the MFA rule of its source (ADR 0139)."""
        return mfa_lowers(self.account.role, self.mfa_met)


@dataclass(frozen=True)
class Target:
    """The object of a request: a kind and an ID."""

    kind: TargetKind
    id: str


@dataclass(frozen=True)
class Grant:
    """What :func:`authorize` allowed: the permission and the owner ID of the
    target. It serves one request."""

    permission: Permission
    owner_id: str
    #: The audit rows that the check wrote, for the log after the request.
    audit: tuple[AuditRow, ...] = ()


#: Why :func:`authorize` refused, as an Audit Record names it.
RefusalReason = Literal["not-found", "forbidden", "reauth-required"]


class Refusal(Exception):
    """A refusal of :func:`authorize`."""

    reason: RefusalReason


class NotFound(Refusal):
    """The target does not exist, or it is another account's and the caller
    holds no ``_any`` permission: both read the same."""

    reason = "not-found"


class Forbidden(Refusal):
    """The caller's role does not hold the permission for its own object."""

    reason = "forbidden"


class ReauthRequired(Refusal):
    """The permission needs a recent login, and the caller's login is older."""

    reason = "reauth-required"


class OwnerReads(Protocol):
    """What the check reads in the store of the Accounts."""

    async def owner_of(self, kind: TargetKind, object_id: str) -> str | None: ...


class AuditWrites(Protocol):
    """What the check writes in the store of the Audit Records."""

    async def audit(self, entry: AuditEntry) -> list[AuditRow]: ...


class Checks(Protocol):
    """What the check reads and writes in the account tables."""

    @property
    def accounts(self) -> OwnerReads: ...

    @property
    def audit_records(self) -> AuditWrites: ...


def _permission(
    family: Family, verb: Verb, scope: Literal["", "_own", "_any"]
) -> Permission:
    name = f"{family}.{verb}{scope}"
    if name not in PERMISSIONS:
        raise ValueError(f"no permission {name}")
    return name


def _install_permission(family: Family, verb: Verb) -> Permission:
    """The permission of a route with no target: the bare form, or the
    ``_any`` form where the family has no bare form. A route with no target
    acts on the whole install, so it reaches the objects of each account,
    as the end of each session of the install does."""
    bare = f"{family}.{verb}"
    return _permission(family, verb, "" if bare in PERMISSIONS else "_any")


def owns(caller: Caller, owner_id: str | None) -> bool:
    """Whether the caller's account owns an object of the account
    ``owner_id``. It is the one reader of ownership: every comparison of an
    owner with the caller's account calls it.
    ``tests/test_one_reader_lints.py`` holds this rule."""
    return owner_id == caller.account.owner_id


def scoped_permission(
    caller: Caller, family: Family, verb: Verb, owner_id: str
) -> Permission:
    """The permission of an access by ``caller`` to an object of the account
    ``owner_id``: the ``_own`` form where the caller's account owns the
    object, else the ``_any`` form (ADR 0149). It is the one reader of the
    scope: :func:`authorize` and each page that asks what a write needs call
    it. ``tests/test_one_reader_lints.py`` holds this rule."""
    scope: Literal["_own", "_any"] = "_own" if owns(caller, owner_id) else "_any"
    return _permission(family, verb, scope)


def recent_login_left(caller: Caller) -> timedelta:
    """How long the caller's login still counts as a recent login: below
    zero once it is older than :data:`~katra.account_model.RECENT_LOGIN`,
    and for a ``/v1`` token, which has no login (ADR 0139). It is the one
    reader of the window: the check of a write and the prompt of a page
    read it."""
    if caller.recent_login_at is None:
        return -RECENT_LOGIN
    return caller.recent_login_at + RECENT_LOGIN - datetime.now(UTC)


def confirm_login(caller: Caller) -> bool:
    """Whether a page with a recent-login write asks for a login at open:
    less than :data:`~katra.account_model.RECENT_LOGIN_PROMPT` of the window
    is left (ADR 0139)."""
    return recent_login_left(caller) < RECENT_LOGIN_PROMPT


def _recent(caller: Caller, permission: Permission) -> None:
    if PERMISSIONS[permission].recent_login and recent_login_left(caller) < timedelta():
        raise ReauthRequired(permission)


async def _decide(
    checks: Checks,
    caller: Caller,
    family: Family,
    verb: Verb,
    target: Target | None,
) -> tuple[Permission, str]:
    """The permission that allows the access and the owner ID of the target,
    or the refusal. It writes nothing."""
    held_now = held(caller.role)
    owner = caller.account.owner_id
    if target is None:
        permission = _install_permission(family, verb)
        if permission not in held_now:
            raise Forbidden(permission)
        _recent(caller, permission)
        return permission, owner
    if not ID_PATTERNS[target.kind].fullmatch(target.id):
        raise NotFound(target.id)
    found = await checks.accounts.owner_of(target.kind, target.id)
    if found is None:
        raise NotFound(target.id)
    permission = scoped_permission(caller, family, verb, found)
    if permission not in held_now:
        if not owns(caller, found):
            raise NotFound(target.id)
        raise Forbidden(permission)
    _recent(caller, permission)
    return permission, found


async def authorize(
    checks: Checks,
    caller: Caller,
    family: Family,
    verb: Verb,
    target: Target | None,
) -> Grant:
    """**The one check of each access** (ADR 0149).

    ``target`` is ``None`` for a ``create``, whose new object belongs to the
    caller's account, and for an administrative permission, whose scope is
    the install. A list of another account's objects names that account as
    its target. An access to another account's object writes its Audit
    Record before the route reads the object.
    """
    permission, owner = await _decide(checks, caller, family, verb, target)
    if target is None or owns(caller, owner):
        return Grant(permission=permission, owner_id=owner)
    rows = await checks.audit_records.audit(
        AuditEntry(
            event="access_any",
            outcome="allowed",
            actor=caller.actor,
            target_kind=target.kind,
            target_id=target.id,
            detail={"permission": permission, "owner_id": owner},
        )
    )
    return Grant(permission=permission, owner_id=owner, audit=tuple(rows))


async def record_refusal(
    checks: Checks,
    limiter: RateLimiter,
    caller: Caller,
    target: Target | None,
    refusal: Refusal,
) -> list[AuditRow]:
    """Write the Audit Record of a refusal of a known caller (ADR 0145),
    under the bound of :func:`bounded_record`, so a probe cannot grow the
    table without limit."""
    return await bounded_record(
        checks,
        limiter,
        AuditEntry(
            event="access_refused",
            outcome="refused",
            actor=caller.actor,
            target_kind=None if target is None else target.kind,
            target_id=None if target is None else target.id,
            detail={"reason": refusal.reason},
        ),
    )


async def refused_attempt(
    checks: Checks, limiter: RateLimiter, route: LimitedRoute, actor: Actor
) -> list[AuditRow]:
    """Count one refused attempt of ``actor``'s address on ``route``. The
    refusal that fills a window writes the summary Audit Record of the
    window (ADR 0145); each other refusal writes nothing. It is the one
    reader of the limiter's count of a refused attempt.
    ``tests/test_one_reader_lints.py`` holds this rule."""
    if not limiter.refused(route, actor.client_address):
        return []
    return await checks.audit_records.audit(
        AuditEntry(
            event="rate_limited",
            outcome="refused",
            actor=actor,
            detail={"route": route},
        )
    )


async def bounded_record(
    checks: Checks, limiter: RateLimiter, entry: AuditEntry
) -> list[AuditRow]:
    """Write ``entry``, the Audit Record of a refusal of a known caller,
    under the bound of such rows: the ``access`` row of the limiter for the
    address of ``entry``'s actor (ADR 0145). It is the one reader of that
    row. ``tests/test_one_reader_lints.py`` holds this rule.

    Past the bound, the refusal goes to the log stream and counts as a
    refused attempt of the ``access`` row, so :func:`refused_attempt` writes
    one summary Audit Record for each window, as for a login. A request with
    no client address has no window, so its refusal goes only to the log
    stream.
    """
    address = entry.actor.client_address
    if address is not None and limiter.retry_after("access", address) is None:
        limiter.hit("access", address)
        return await checks.audit_records.audit(entry)
    logger.warning(
        "refused %s of account %s: %s",
        "a target"
        if entry.target_kind is None
        else f"{entry.target_kind} {entry.target_id!r}",
        entry.actor.owner_id,
        entry.detail.get("reason"),
    )
    return await refused_attempt(checks, limiter, "access", entry.actor)


async def stream_check(
    checks: Checks,
    read_caller: Callable[[], Awaitable[Caller | None]],
    job_id: str,
    *,
    gone: str | None,
) -> StreamClose | None:
    """The check that an event stream of either app runs before each batch
    and at least each :data:`~katra.jobs.CHECK_SECONDS` (ADRs 0139, 0149).

    ``read_caller`` reads the caller again, as the store holds it now, or
    gives ``None`` where its session or its account ended; the stream then
    closes with the frame ``gone``. A refusal of the access closes it with no
    frame.
    An event stream is one request, so its opening check wrote the one
    Audit Record of an access to another account's job (ADR 0145), and this
    check writes none.
    """
    caller = await read_caller()
    if caller is None:
        return StreamClose(last_frame=gone)
    try:
        await _decide(checks, caller, "work", "read", Target("job", job_id))
    except Refusal:
        return StreamClose(last_frame=None)
    return None


#: The name of a framework or of a View Framework.
_Framework = TypeVar("_Framework", bound=str)


class Restrictions(Protocol):
    """What :func:`runnable_frameworks` reads in the store."""

    async def framework_access(self, owner_id: str) -> FrameworkAccess | None: ...


async def runnable_frameworks(
    store: Restrictions,
    owner_id: str,
    carried: Sequence[_Framework],
    *,
    caller_role: Role,
) -> tuple[_Framework, ...]:
    """The frameworks that the account ``owner_id`` can run, in the order of
    ``carried`` (ADR 0148). **The one reader of a Framework Restriction**:
    the picker, the refusal text, the submission check, the check of a run
    from a paused job, the start of a queued job, the Controls editor and the
    views of the report page call it. The report page also gives it the carried
    **View Framework**s, which an account can see and no job can run.
    ``tests/test_one_reader_lints.py`` holds this rule.

    A role that can change a restriction runs each carried framework, because
    a restriction controls nothing for it. That holds where the stored role
    of the account holds ``framework_restrictions.change``, and where the
    caller's role (:attr:`Caller.role`) holds it too. So a session that acts
    with the ``member`` permissions (ADR 0139) gets the restrictions of a
    member. A run that no request starts, the claim of a queued job and the
    continue of a job at its pause, passes the role that the job stores
    (:attr:`~katra.jobs.JobRecord.caller_role`): the caller's role when the
    caller made the job.

    For another account it is the carried set, less each framework whose
    restriction has an audience that holds neither the account nor one of
    its Teams. An account that the store does not hold can run none.
    """
    access = await store.framework_access(owner_id)
    if access is None:
        return ()
    if access.role in UNRESTRICTED_ROLES and caller_role in UNRESTRICTED_ROLES:
        return tuple(carried)
    return tuple(
        name
        for name in carried
        if (audience := access.restrictions.get(name)) is None
        or audience.opens_to(owner_id, access.teams)
    )


#: Which credential a route takes. ``none`` is a public route; ``probe`` is
#: the health check, which no check of the setup or of the ``Host`` header
#: refuses (ADR 0141); ``setup`` is a route of the setup, which the Setup
#: Code guards; ``login`` is a step of a login; ``session`` is a web Session;
#: ``token`` is a ``/v1`` bearer token; ``logout_token`` is the signed logout
#: token of a provider's back-channel logout (ADR 0139); ``link_token`` is a
#: valid ``/v1`` token that needs no Account, for the link of a Machine
#: Account (ADR 0146).
PresentedCredential = Literal[
    "none",
    "probe",
    "setup",
    "login",
    "session",
    "token",
    "logout_token",
    "link_token",
]

#: The credentials whose writes need no ``Sec-Fetch-Site: same-origin``
#: (ADR 0141). A provider, not a browser page, sends a back-channel logout. A
#: browser does not attach a ``/v1`` bearer token to a request by itself, and
#: a machine client sends no ``Sec-Fetch-Site``.
#: :meth:`RouteRow.needs_same_origin` reads it.
# partial: only a browser page sends a write with another credential
SAME_ORIGIN_EXEMPT: frozenset[PresentedCredential] = frozenset(
    {"logout_token", "token", "link_token"}
)

#: The methods of a write, which each need ``Sec-Fetch-Site: same-origin``
#: unless the credential of the route is in :data:`SAME_ORIGIN_EXEMPT`.
WriteMethod = Literal["POST", "PUT", "PATCH", "DELETE"]
WRITE_METHODS: tuple[WriteMethod, ...] = get_args(WriteMethod)


#: The families whose routes need the Deployment (ADR 0152). The Frameworks
#: page reads the carried frameworks from the settings rows, so its family
#: reads only the store (ADR 0171).
# partial: the routes of another family read only the store
DEPLOYMENT_FAMILIES: tuple[Family, ...] = ("work", "controls", "files")


@dataclass(frozen=True)
class RouteRow:
    """One row of an app's route table."""

    credential: PresentedCredential
    #: The family and verb that the route checks, or ``None`` where the
    #: credential alone admits it.
    family: Family | None = None
    verb: Verb | None = None
    #: The path parameter that holds the target, and the target's kind. The
    #: ``account`` kind with no parameter is the caller's own account, such
    #: as a list of the caller's jobs; no kind is a ``create`` or an install
    #: permission.
    target: str | None = None
    kind: TargetKind | None = None
    #: Whether a route of a family that needs the Deployment stays open while
    #: the Deployment does not load: the stop of a running job, which spends
    #: paid model calls until it ends (ADR 0152).
    open_while_empty: bool = False

    def __post_init__(self) -> None:
        # Only the caller's own account is a target with no path parameter.
        if self.kind not in (None, "account") and self.target is None:
            raise ValueError(f"a {self.kind} target needs a path parameter")

    def target_of(
        self,
        path_params: Mapping[str, str],
        owner_id: str,
        listed: str | None = None,
    ) -> Target | None:
        """The target of a request on this row: the object that its path
        parameter names, the caller's own account where the row names the
        ``account`` kind and no parameter, or ``None`` for a ``create`` or an
        install permission. The guard of each app reads the target here.

        A ``read`` of the ``account`` kind with no path parameter is a list.
        ``listed``, the list's ``account`` parameter, names the account whose
        objects it lists, the caller's own where it is ``None`` (ADR 0149).
        """
        if self.kind is None:
            return None
        if self.target is None:
            account = listed if listed and self.verb == "read" else owner_id
            return Target(kind="account", id=account)
        return Target(kind=self.kind, id=path_params.get(self.target, ""))

    def needs_same_origin(self, method: str) -> bool:
        """Whether a request of ``method`` on this route needs
        ``Sec-Fetch-Site: same-origin``: a write whose credential is not in
        :data:`SAME_ORIGIN_EXEMPT`. The guard of each app reads it."""
        return method in WRITE_METHODS and self.credential not in SAME_ORIGIN_EXEMPT

    @property
    def is_probe(self) -> bool:
        """Whether the route is the health check, which no check of the
        credential, the setup or the ``Host`` header refuses (ADR 0141)."""
        return self.credential == "probe"

    @property
    def needs_deployment(self) -> bool:
        """Whether the route answers "not ready" while the Deployment does
        not load (ADR 0152)."""
        return self.family in DEPLOYMENT_FAMILIES and not self.open_while_empty

    @property
    def permissions(self) -> frozenset[Permission]:
        """Each permission that the row can check."""
        if self.family is None or self.verb is None:
            return frozenset()
        if self.kind is None:
            return frozenset({_install_permission(self.family, self.verb)})
        forms = {f"{self.family}.{self.verb}{scope}" for scope in ("_own", "_any")}
        held = frozenset(name for name in PERMISSIONS if name in forms)
        if not held:
            raise ValueError(f"no permission {self.family}.{self.verb}_own")
        return held


# test-only: the type of what route_permissions reads
RouteTable = Mapping[tuple[str, str], RouteRow]


# test-only: the test holds the permissions of the routes to the permission table
def route_permissions(*tables: RouteTable) -> frozenset[Permission]:
    """Each permission that a row of ``tables`` checks."""
    return frozenset(
        permission
        for table in tables
        for row in table.values()
        for permission in row.permissions
    )
