"""The routes of the Teams page and of the Framework access page (ADR 0148).

Each route checks a permission of the ``install`` scope (ADR 0149):
``teams.read`` and ``teams.change``, ``framework_restrictions.read`` and
``framework_restrictions.change``. Each change writes an Audit Record in the
transaction of the change.

The Framework access page shows one card for each framework that the
Deployment carries (#2426 D6). Its routes need the Deployment, so they answer
"not ready" while the cell is empty (ADR 0152). The Teams page reads only the
store.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from katra.account_model import MAX_ACCOUNT_NAME_CHARS, Account, Audience, TeamName
from katra.audiences import AudienceRefusal
from katra.audit import emit
from katra.authorization import Caller
from katra.claims import FrameworkName
from webapp.accounts_page import answer_change, read_body
from webapp.login import access
from webapp.page import json_message

#: The most entries of one kind that an audience holds.
MAX_AUDIENCE_ENTRIES = 500


class _TeamBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TeamName


class _AudienceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    teams: list[str] = Field(max_length=MAX_AUDIENCE_ENTRIES)
    accounts: list[str] = Field(max_length=MAX_AUDIENCE_ENTRIES)


#: The answer to each refusal of a change of a Team or an audience.
_REFUSED: dict[AudienceRefusal, tuple[int, str]] = {
    "no-team": (404, "No Team has this ID."),
    "no-account": (404, "No account has this ID."),
    "name-in-use": (409, "Another Team has this name. Choose another name."),
}

_NAME_RULE = (
    f"Send only a name of 1 to {MAX_ACCOUNT_NAME_CHARS} characters on one line."
)


def _account_row(account: Account) -> dict[str, object]:
    return {
        "owner_id": account.owner_id,
        "name": account.name,
        "web_login": account.web_login,
    }


def add_audience_routes(
    app: FastAPI, carried: Callable[[], Sequence[FrameworkName]]
) -> None:
    """Add the JSON routes of the Teams page and of the Framework access page
    to ``app``. ``carried`` gives the frameworks of the cell's Deployment, and
    raises where the cell is empty."""

    @app.get("/teams/list")
    async def team_list(request: Request) -> Response:
        """Each Team with its members and the frameworks whose audience names
        it, and each account that a Team can hold, a Machine Account too."""
        gate = access(request)
        restrictions = await gate.audiences.restrictions()
        return JSONResponse(
            {
                "teams": [
                    {
                        "id": team.id,
                        "name": team.name,
                        "members": list(team.members),
                        "frameworks": sorted(
                            name
                            for name, audience in restrictions.items()
                            if team.id in audience.teams
                        ),
                    }
                    for team in await gate.audiences.teams()
                ],
                "accounts": [
                    _account_row(account)
                    for account in await gate.accounts.all_accounts()
                ],
                "max_name_chars": MAX_ACCOUNT_NAME_CHARS,
            }
        )

    @app.post("/teams")
    async def make_team(request: Request) -> Response:
        """Make a Team with no member."""
        body = await read_body(request, _TeamBody)
        if not isinstance(body, _TeamBody):
            return json_message(400, _NAME_RULE)
        caller: Caller = request.state.caller
        made = await access(request).audiences.make_team(body.name, caller.actor)
        if not isinstance(made, tuple):
            status, message = _REFUSED[made]
            return json_message(status, message)
        team_id, rows = made
        emit(rows)
        return JSONResponse({"id": team_id}, status_code=201)

    @app.put("/teams/{team_id}/name")
    async def rename_team(team_id: str, request: Request) -> Response:
        """Rename a Team."""
        body = await read_body(request, _TeamBody)
        if not isinstance(body, _TeamBody):
            return json_message(400, _NAME_RULE)
        caller: Caller = request.state.caller
        return answer_change(
            await access(request).audiences.rename_team(
                team_id, body.name, caller.actor
            ),
            _REFUSED,
        )

    @app.put("/teams/{team_id}/members/{owner_id}")
    async def add_member(team_id: str, owner_id: str, request: Request) -> Response:
        """Put an account in a Team."""
        caller: Caller = request.state.caller
        return answer_change(
            await access(request).audiences.add_member(team_id, owner_id, caller.actor),
            _REFUSED,
        )

    @app.delete("/teams/{team_id}/members/{owner_id}")
    async def remove_member(team_id: str, owner_id: str, request: Request) -> Response:
        """Take an account out of a Team. Its work stays."""
        caller: Caller = request.state.caller
        rows = await access(request).audiences.remove_member(
            team_id, owner_id, caller.actor
        )
        if rows is None:
            return json_message(404, "The Team does not hold this account.")
        emit(rows)
        return Response(status_code=204)

    @app.delete("/teams/{team_id}")
    async def delete_team(team_id: str, request: Request) -> Response:
        """Delete a Team. Each restriction whose audience named it stays,
        also where the delete leaves its audience empty (ADR 0148)."""
        caller: Caller = request.state.caller
        rows = await access(request).audiences.delete_team(team_id, caller.actor)
        if rows is None:
            return json_message(404, "No Team has this ID.")
        emit(rows)
        return Response(status_code=204)

    @app.get("/framework-access/list")
    async def framework_list(request: Request) -> Response:
        """One entry for each carried framework, with its restriction or
        ``None``, and the Teams and accounts that an audience can hold."""
        gate = access(request)
        restrictions = await gate.audiences.restrictions()
        return JSONResponse(
            {
                "frameworks": [
                    {
                        "name": name,
                        "restriction": None
                        if (audience := restrictions.get(name)) is None
                        else {
                            "teams": sorted(audience.teams),
                            "accounts": sorted(audience.accounts),
                        },
                    }
                    for name in carried()
                ],
                "teams": [
                    {"id": team.id, "name": team.name}
                    for team in await gate.audiences.teams()
                ],
                "accounts": [
                    _account_row(account)
                    for account in await gate.accounts.all_accounts()
                ],
            }
        )

    @app.put("/framework-access/{framework}")
    async def set_audience(framework: str, request: Request) -> Response:
        """Restrict a carried framework to an audience, or change its
        audience. An empty audience leaves it to administrators (ADR 0148)."""
        body = await read_body(request, _AudienceBody)
        if not isinstance(body, _AudienceBody):
            return json_message(
                400,
                "Send a 'teams' list of Team IDs and an 'accounts' list of"
                f" account IDs, each of at most {MAX_AUDIENCE_ENTRIES} entries.",
            )
        if framework not in carried():
            return json_message(404, "This install does not carry the framework.")
        caller: Caller = request.state.caller
        audience = Audience(
            teams=frozenset(body.teams), accounts=frozenset(body.accounts)
        )
        return answer_change(
            await access(request).audiences.set_audience(
                framework, audience, caller.actor
            ),
            _REFUSED,
        )

    @app.delete("/framework-access/{framework}")
    async def remove_restriction(framework: str, request: Request) -> Response:
        """Remove the restriction of a carried framework, which opens it to
        every account again: the one action that does so (ADR 0148)."""
        if framework not in carried():
            return json_message(404, "This install does not carry the framework.")
        caller: Caller = request.state.caller
        rows = await access(request).audiences.remove_restriction(
            framework, caller.actor
        )
        if rows is None:
            return json_message(404, "The framework has no restriction.")
        emit(rows)
        return Response(status_code=204)
