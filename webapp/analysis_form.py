"""The form page of a new analysis: its route, the picker of frameworks, and
the sample description."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import get_args

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from katra import FrameworkName
from katra.answer_state import ANSWER_LIMITS
from katra.assertions import FACET_ANSWERS
from katra.authorization import caller_of, granted_owner
from katra.frameworks import ElementCategories, framework_display_name, package_for
from katra.sources import MAX_SYSTEM_NAME_CHARS
from katra.system_model import ELEMENT_TYPE_NOUNS
from webapp.cell import Cell
from webapp.files_page import file_refusals
from webapp.image_files import SELECT_FROM_FILES, form_image_fields, upload_items
from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    brand_of,
    client_scripts,
    escape,
    render,
    response,
    script_json,
)
from webapp.page_words import FORM_WORDS, island_tables
from webapp.uploads import PAGE_SOURCE_LABELS, SOURCE_FORMATS
from webapp.workspace import Workspace

_REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE = _REPO_ROOT / "examples" / "orders.md"


#: The form page calls ``/example``, ``/analyze``, ``/answer/{run}``,
#: ``/amend/{run}``, ``/events/{run}``, ``/workspace/runs`` and the routes of
#: its diagram readings, so it needs its own origin. It shows the PNG of an
#: image from Files in the review of its reading, so it shows images of its own
#: origin. ``form-action`` stays closed even though the page carries a
#: ``<form>`` — the submit handler is ``preventDefault()``-ed and posts through
#: fetch, so a navigation away from this form is something going wrong.
_FORM_GRANTS = Grants(script=True, style=True, connect=True, image=True)


#: The form page's note for a store that a restart clears. A durable store
#: shows no note.
_MEMORY_STORE_NOTE = (
    "This app keeps your runs in memory, so a restart clears them."
    " To keep them, reset the job store on the Settings page."
)


_FORM_PAGE = (Path(__file__).parent / "workspace.html").read_text(encoding="utf-8")

#: The question toggle. Every install can pause: one with no catalog asks its
#: early questions and no link question.
_QUESTIONS_FIELD = """<p class="ask-option"><label><input type="checkbox" id="ask" name="ask" checked>
    Ask me questions to make the report better.</label></p>"""


def add_form_routes(app: FastAPI, cell: Cell, workspace: Workspace) -> None:
    """Add the form of a new analysis and its sample description to ``app``.
    The form reads the Deployment from ``cell`` and the job store of
    ``workspace``."""

    @app.get("/", response_class=HTMLResponse)
    async def form_page(request: Request) -> Response:
        """The form of a new analysis. The picker offers only the frameworks
        that the caller can run, with no note about the others (ADR 0148).
        With none, the page says so and its submit is disabled, so the Enter
        key submits nothing either."""
        current = cell.read()
        runnable = await current.answers.runnable(
            granted_owner(request), caller_role=caller_of(request).role
        )
        return response(
            shown(
                render(
                    _FORM_PAGE,
                    _FORM_GRANTS,
                    brand=brand_of(request),
                    script=client_scripts(
                        "dom.js",
                        "sidebar.js",
                        "service_answer.js",
                        "passkey.js",
                        "recent_login.js",
                        "confirm_dialog.js",
                        "workspace.js",
                        "answer_editor.js",
                        "question_list.js",
                        "text_file.js",
                        "form_controls.js",
                        "model_diagram.js",
                        "reading_editor.js",
                        "reading_review.js",
                        "form_diagrams.js",
                        "first_run.js",
                    ),
                    account=script_json(caller_of(request).account.owner_id),
                    answer_limits=script_json(dict(ANSWER_LIMITS)),
                    facet_answers=script_json(list(FACET_ANSWERS)),
                    form_words=script_json(island_tables(FORM_WORDS)),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                    frameworks=_framework_fields(runnable),
                    no_framework="" if runnable else _NO_FRAMEWORK,
                    go_state="" if runnable else _SUBMIT_OFF,
                    questions=_QUESTIONS_FIELD,
                    name_limit=str(MAX_SYSTEM_NAME_CHARS),
                    source_limit=str(current.answers.limits.max_total_bytes),
                    source_formats=SOURCE_FORMATS,
                    file_refusals=script_json(
                        file_refusals(
                            current.answers.limits.max_total_bytes,
                            current.max_owner_files,
                        )
                    ),
                    upload_items=upload_items(current),
                    select_from_files=SELECT_FROM_FILES,
                    diagram_images=script_json(form_image_fields(current)),
                    page_labels=script_json(PAGE_SOURCE_LABELS),
                    element_type_nouns=script_json(dict(ELEMENT_TYPE_NOUNS)),
                    store_note=""
                    if workspace.store.durable
                    else escape(_MEMORY_STORE_NOTE),
                ),
                request,
            )
        )

    @app.get("/example", response_class=PlainTextResponse)
    async def example() -> Response:
        """The sample description, read from the file the examples also run."""
        return PlainTextResponse(SAMPLE.read_text(encoding="utf-8"))


#: The line of the form page where no framework is open to the caller.
_NO_FRAMEWORK = (
    '<p class="problem" id="no-framework" role="status">No framework is open'
    " to your account. Ask an administrator.</p>"
)

#: The attribute of the submit of the form page with no framework open. A
#: hidden submit still submits by the Enter key; a disabled one does not.
_SUBMIT_OFF = " disabled"


def categories_json(table: ElementCategories) -> dict[str, object]:
    """A package's table of element categories in the shape that the reading
    editor (``reading_editor.js``) takes."""
    return {
        "categories": [asdict(category) for category in table.categories],
        "types": {kind: asdict(row) for kind, row in table.by_type.items()},
    }


def _categories_attribute(table: ElementCategories | None) -> str:
    """The ``data-element-categories`` attribute of the box of a package, with
    the package's table as JSON, or nothing where the package has no table.
    The review step of the form (``form_diagrams.js``) reads it."""
    if table is None:
        return ""
    return f' data-element-categories="{escape(json.dumps(categories_json(table)))}"'


def _framework_fields(frameworks: Sequence[FrameworkName]) -> str:
    """The picker: a checkbox per framework that the caller can run, and a
    control per option.

    Each box shows the display name of its framework and sends the registry
    name.

    **Nothing here names a framework or an option.** The rows come from what
    this install carries and the controls from each package's own options
    model, so a package registered later gets its controls without an edit
    here — and a package that needs no options gets a bare checkbox, because
    an empty options model has no fields to walk.

    Every box starts unticked so the submitter chooses the analyses to run. The
    :func:`~katra.selection.resolve_selection` allow list over the same
    frameworks is what rules on the answer, in
    :meth:`~katra.job_answers.JobAnswers.submit`.

    The box of a package with element categories carries its table in
    ``data-element-categories`` (:func:`_categories_attribute`).
    """
    rows = []
    for name in frameworks:
        options = "".join(
            option_control(name, field, annotation)
            for field, annotation in _option_fields(name)
        )
        categories = _categories_attribute(package_for(name).element_categories)
        rows.append(
            f'<div class="pick"><label><input type="checkbox" name="framework"'
            f' value="{escape(name)}"{categories}>'
            f" <b>{escape(framework_display_name(name))}</b></label>"
            f'<span class="opts">{options}</span></div>'
        )
    return "\n".join(rows)


def _option_fields(name: FrameworkName) -> list[tuple[str, object]]:
    """One ``(field, annotation)`` per option the named package declares."""
    return [
        (field, spec.annotation)
        for field, spec in package_for(name).options.model_fields.items()
    ]


def option_control(name: FrameworkName, field: str, annotation: object) -> str:
    """One option's ``<select>``, its choices read off the field's own type.

    **A closed set is the only option this app can render.** A package declares
    its options as a Pydantic model and this walks the declaration, so the
    choices offered and the choices accepted are one source rather than two
    that drift. A field annotated as anything but a ``Literal`` raises rather
    than rendering a control that cannot be filled in — the same fail-loud
    :func:`~webapp.report_page.render_report` takes when its template has no
    block to inject into.

    Each choice carries its **JSON** in ``value``, and the page parses it back
    before posting. A level is ``Literal[1, 2, 3]``, so a control posting the
    string ``"1"`` would hand the options model a value of the wrong type and
    turn a filled-in form into a 400.
    """
    choices = get_args(annotation)
    if not choices:
        raise RuntimeError(
            f"framework {name!r} declares option {field!r} as {annotation!r},"
            " which is not a closed set of choices this form can offer"
        )
    rendered = "".join(
        f'<option value="{escape(json.dumps(choice))}">{escape(str(choice))}</option>'
        for choice in choices
    )
    return (
        f'<label> {escape(field)} <select data-framework="{escape(name)}"'
        f' data-option="{escape(field)}">{rendered}</select></label>'
    )
