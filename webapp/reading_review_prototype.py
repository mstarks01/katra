"""PROTOTYPE for ticket #2572 on map #2573: the review page of a Reading.

Throwaway. This module lives only on the branch ``prototype/reading-review-2572``
and never merges. It answers one question: how does a person check a model's
typed DFD of a diagram image, correct it and confirm it?

Three variants, switchable via ``?variant=A|B|C``. ``?host=files|form`` shows
the component on the Files page or on the analysis form. ``?scenario=`` picks
the stub reading. The image is an inline SVG drawing, because the page policy
grants no image source. Nothing reaches a store, and a confirm runs no job.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    client_scripts,
    render,
    response,
)

_GRANTS = Grants(script=True, style=True)

_PAGE = (Path(__file__).parent / "reading_review_prototype.html").read_text(
    encoding="utf-8"
)


def page_html() -> str:
    """The prototype page with no login, for a screenshot outside the app."""
    return render(
        _PAGE,
        _GRANTS,
        script=client_scripts("sidebar.js", "reading_review_diagram.js", "reading_review_prototype.js"),
        workspace_style=WORKSPACE_STYLE,
        sidebar=SIDEBAR,
        theme=THEME_SCRIPT,
    ).html


def mount(app: FastAPI) -> None:
    """Add ``GET /prototype/reading-review`` to ``app``."""

    @app.get("/prototype/reading-review", response_class=HTMLResponse)
    async def reading_review(request: Request) -> Response:
        """The review page of a stub Reading, in three variants."""
        return response(
            shown(
                render(
                    _PAGE,
                    _GRANTS,
                    script=client_scripts("sidebar.js", "reading_review_diagram.js", "reading_review_prototype.js"),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                ),
                request,
            )
        )
