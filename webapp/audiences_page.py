"""The routes of the Teams page (ADR 0148).

Each route checks a permission of the ``install`` scope (ADR 0149),
``teams.read`` or ``teams.change``. Each change writes an Audit Record in the
transaction of the change. The page reads only the store.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from katra.account_model import MAX_ACCOUNT_NAME_CHARS, Account, TeamName
from katra.audiences import AudienceRefusal
from katra.audit import emit
from katra.authorization import caller_of
from webapp.accounts_page import MAX_ACCOUNTS_BODY_BYTES, answer_change
from webapp.login import access, recent_login_fields
from webapp.page import json_message, model_body


class _TeamBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TeamName


#: The answer to each refusal of a change of a Team or an audience.
REFUSED: dict[AudienceRefusal, tuple[int, str]] = {
    "no-team": (404, "No Team has this ID."),
    "no-account": (404, "No account has this ID."),
    "name-in-use": (409, "Another Team has this name. Choose another name."),
}

_NAME_RULE = (
    f"Send only a name of 1 to {MAX_ACCOUNT_NAME_CHARS} characters on one line."
)


def account_row(account: Account) -> dict[str, object]:
    return {
        "owner_id": account.owner_id,
        "name": account.name,
        "web_login": account.web_login,
    }


def add_audience_routes(app: FastAPI) -> None:
    """Add the JSON routes of the Teams page to ``app``."""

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
                    account_row(account)
                    for account in await gate.tables.accounts.all_accounts()
                ],
                "max_name_chars": MAX_ACCOUNT_NAME_CHARS,
                **recent_login_fields(caller_of(request)),
            }
        )

    @app.post("/teams")
    async def make_team(request: Request) -> Response:
        """Make a Team with no member."""
        body = await model_body(request, _TeamBody, MAX_ACCOUNTS_BODY_BYTES, _NAME_RULE)
        caller = caller_of(request)
        made = await access(request).audiences.make_team(body.name, caller.actor)
        if not isinstance(made, tuple):
            status, message = REFUSED[made]
            return json_message(status, message)
        team_id, rows = made
        emit(rows)
        return JSONResponse({"id": team_id}, status_code=201)

    @app.put("/teams/{team_id}/name")
    async def rename_team(team_id: str, request: Request) -> Response:
        """Rename a Team."""
        body = await model_body(request, _TeamBody, MAX_ACCOUNTS_BODY_BYTES, _NAME_RULE)
        caller = caller_of(request)
        return answer_change(
            await access(request).audiences.rename_team(
                team_id, body.name, caller.actor
            ),
            REFUSED,
        )

    @app.put("/teams/{team_id}/members/{owner_id}")
    async def add_member(team_id: str, owner_id: str, request: Request) -> Response:
        """Put an account in a Team."""
        caller = caller_of(request)
        return answer_change(
            await access(request).audiences.add_member(team_id, owner_id, caller.actor),
            REFUSED,
        )

    @app.delete("/teams/{team_id}/members/{owner_id}")
    async def remove_member(team_id: str, owner_id: str, request: Request) -> Response:
        """Take an account out of a Team. Its work stays."""
        caller = caller_of(request)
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
        caller = caller_of(request)
        rows = await access(request).audiences.delete_team(team_id, caller.actor)
        if rows is None:
            return json_message(404, "No Team has this ID.")
        emit(rows)
        return Response(status_code=204)
