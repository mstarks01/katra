"""What the Controls page reads, and what its routes answer (#2157, ADR 0127).

The page renders each value from here: the units each Framework Package
offers, with the labels its catalog gives at run time, the facts each scope
type takes, the evidence classes and the limits. A save sends a document
with the text of each new evidence file, and :func:`saved_control` builds the
Control the store keeps.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import TypeVar, get_args
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from katra.api import max_control_body_bytes
from katra.authorization import caller_of, granted_owner
from katra.claims import FrameworkName, UnknownRef
from katra.controls import (
    ALIASES_FULL,
    ATTRIBUTE_STATEMENTS,
    EVIDENCE_ID,
    EVIDENCE_ID_PATTERN,
    MAX_CONTROL_ALIASES,
    MAX_CONTROL_EVIDENCE_CEILING,
    MAX_CONTROL_ROWS,
    ROWS_FULL,
    SCOPE_FACT_KINDS,
    SCOPE_WORDS,
    Control,
    ControlDocument,
    ControlFactKind,
    ControlLimits,
    ControlRow,
    ControlScope,
    EvidenceFile,
    EvidenceRefusal,
    RowOffer,
    ScopeType,
    evidence_full,
    evidence_too_large,
    scope_phrase,
)
from katra.errors import refusal_text
from katra.fact_answers import FactAnswer
from katra.frameworks import PACKAGES, FrameworkPackage, framework_names
from katra.job_controls import current_row
from katra.jobs import WorkStore
from katra.owner_files import NO_TEXT, NOT_PLAIN_TEXT, NOT_UTF_8
from katra.question_kinds import QUESTION_KINDS
from katra.sources import MAX_LABEL_CHARS, EvidenceClass, text_digest
from katra.system_model import (
    CONTROL_VALUE_MAX_CHARS,
    Element,
    ZonedElement,
    attribute_names,
)
from webapp.cell import Cell, Current
from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    brand_of,
    client_scripts,
    fields_refusal,
    json_message,
    model_body,
    render,
    response,
    script_json,
)
from webapp.uploads import SOURCE_FORMATS, FileRefusal

#: How the page names each evidence class.
EVIDENCE_LABELS: Mapping[EvidenceClass, str] = MappingProxyType(
    {"config": "Configuration", "code": "Code", "people": "People"}
)


def _element_types(scope_type: ScopeType) -> tuple[type[Element], ...]:
    """The element classes whose facts a scope of ``scope_type`` writes: its
    own class, each class a zone holds, or none for the whole application."""
    zoned = get_args(ZonedElement)
    if scope_type == "boundary":
        return zoned
    return tuple(kind for kind in zoned if kind.id_prefix == scope_type)


def _key(*, attribute: str = "", question: str = "") -> list:
    """A fact's key with no element: the scope supplies it."""
    ref = UnknownRef(attribute=attribute, question=question)
    return list(ref.key)


def _statement(
    key: list, label: str, topic: str, *, answer: str | None, facet: str = ""
) -> dict[str, object]:
    """One protection the page offers as a tick: the fact's key, the facet it
    answers, and the answer it writes, or ``None`` where the owner writes how."""
    return {
        "key": key,
        "facet": facet,
        "answer": answer,
        "label": label,
        "topic": topic,
    }


def _attribute_statements(scope_type: ScopeType) -> list[dict[str, object]]:
    held = {
        attribute
        for element_type in _element_types(scope_type)
        for attribute in attribute_names(element_type.model_construct())
    }
    return [
        _statement(
            _key(attribute=attribute),
            statement.statement,
            statement.topic,
            answer=statement.value,
        )
        for attribute, statement in ATTRIBUTE_STATEMENTS.items()
        if attribute in held
    ]


def _question_statements() -> list[dict[str, object]]:
    statements = []
    for name, kind in QUESTION_KINDS.items():
        key = _key(question=name)
        if kind.statement is not None:
            statements.append(
                _statement(key, kind.statement, kind.topic, answer=kind.protects)
            )
        statements.extend(
            _statement(
                key, facet.statement, kind.topic, answer=facet.protects, facet=facet.id
            )
            for facet in kind.facets
        )
    return statements


#: The statements the page offers of each kind of fact that a scope writes
#: (:data:`~katra.controls.SCOPE_FACT_KINDS`).
_FACT_OFFERS: Mapping[
    ControlFactKind, Callable[[ScopeType], list[dict[str, object]]]
] = MappingProxyType(
    {
        "attribute": _attribute_statements,
        "question": lambda scope_type: _question_statements(),
    }
)


_PART_HINT = (
    "The name must match the part after case and punctuation. A similar name"
    " matches nothing."
)

#: What the editor says of the name of each scope type. The whole
#: application has no name.
SCOPE_HINTS: Mapping[ScopeType, str] = MappingProxyType(
    {
        "application": "",
        "boundary": (
            f"The name must match the {SCOPE_WORDS['boundary'].noun} after case"
            " and punctuation. The Control applies to each part the description"
            " places in it."
        ),
        "process": _PART_HINT,
        "store": _PART_HINT,
        "entity": _PART_HINT,
    }
)


def scope_types() -> list[dict[str, object]]:
    """Each scope type, with its words and the protections a Control of that
    scope may state.

    The kinds come from :data:`~katra.controls.SCOPE_FACT_KINDS`.
    """
    return [
        {
            "type": scope_type,
            "label": words.label,
            "hint": SCOPE_HINTS[scope_type],
            "statements": [
                statement
                for kind in sorted(SCOPE_FACT_KINDS[scope_type])
                for statement in _FACT_OFFERS[kind](scope_type)
            ],
        }
        for scope_type, words in SCOPE_WORDS.items()
    ]


def _names_an_element(package: FrameworkPackage) -> bool:
    """Whether each finding of ``package`` names an element of the System
    Model, as its record's bound on ``affected_element_ids`` says."""
    metadata = package.record.model_fields["affected_element_ids"].metadata
    return any(getattr(bound, "min_length", 0) > 0 for bound in metadata)


def units(
    runnable: Collection[FrameworkName], rows: Iterable[ControlRow]
) -> dict[str, dict[str, object]]:
    """The version and units of each package, with the label its catalog
    gives each unit at run time, and whether each finding names an element.
    It holds each unit of a framework of ``runnable``, and of each other
    package only the units that ``rows`` name, so a member never sees a unit
    of a framework that the member cannot run and has no row of (ADR 0148)."""
    held: dict[str, set[str]] = {}
    for row in rows:
        held.setdefault(row.framework, set()).add(row.unit)
    return {
        name: {
            "version": package.version,
            "names_an_element": _names_an_element(package),
            "units": [
                {
                    "id": unit.id,
                    "grain": unit.grain,
                    "inside": unit.inside,
                    "label": package.record.text_of_unit(unit.id),
                }
                for unit in package.units
                if name in runnable or unit.id in held[name]
            ],
        }
        for name, package in PACKAGES.items()
        if name in runnable or name in held
    }


def controls_full(limits: ControlLimits) -> str:
    """The refusal of a new Control where the owner holds the most Controls
    the deployment keeps."""
    return (
        f"Controls holds {limits.max_controls} Controls, the most it can keep."
        " Delete a Control before you add another."
    )


def page_data(
    limits: ControlLimits,
    runnable: Sequence[FrameworkName],
    rows: Sequence[ControlRow],
) -> dict[str, object]:
    """Everything the Controls page reads of the service. ``units`` holds
    the units of ``runnable``, the frameworks that the owner can run, which a
    new row offers, and each unit that ``rows``, the rows of the owner's
    Controls, name, so an old row of a framework that the owner lost keeps
    its labels (ADR 0148). ``framework_names`` holds the name the page shows
    for each of those frameworks."""
    return {
        "units": units(runnable, rows),
        "runnable": list(runnable),
        "framework_names": framework_names(
            {*runnable, *(row.framework for row in rows)}
        ),
        "scope_types": scope_types(),
        "evidence_classes": [
            {"id": evidence_class, "label": label}
            for evidence_class, label in EVIDENCE_LABELS.items()
        ],
        "limits": {
            "max_controls": limits.max_controls,
            "max_evidence": limits.max_evidence,
            "max_evidence_bytes": limits.max_evidence_bytes,
            "max_aliases": MAX_CONTROL_ALIASES,
            "max_rows": MAX_CONTROL_ROWS,
            "name_chars": MAX_LABEL_CHARS,
            "value_chars": CONTROL_VALUE_MAX_CHARS,
        },
        # The sentences a save over a count gets, which the page shows before
        # it sends one.
        "at_limit": {
            "aliases": ALIASES_FULL,
            "rows": ROWS_FULL,
            "evidence": evidence_full(limits.max_evidence),
        },
    }


class NewEvidence(BaseModel):
    """An evidence file the save adds, with its text. The page reads the file
    and sends its text, so no route takes a file."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=MAX_LABEL_CHARS)
    evidence_class: EvidenceClass = Field(alias="class")
    text: str


class HeldEvidence(BaseModel):
    """An evidence file the Control holds, which the save keeps with its text
    and gives the class the owner chose."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=EVIDENCE_ID)
    evidence_class: EvidenceClass = Field(alias="class")


class ControlBody(BaseModel):
    """The fields of each Control save: a Control as the editor wrote it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    scope: ControlScope
    facts: list[FactAnswer]
    rows: list[ControlRow]


class ControlSave(ControlBody):
    """The body of ``POST /workspace/controls``. The service gives each new
    Control and each new evidence file its ID."""

    evidence: list[NewEvidence] = Field(max_length=MAX_CONTROL_EVIDENCE_CEILING)


class ControlEdit(ControlBody):
    """The body of ``PUT /workspace/controls/{id}``: each held file by its ID,
    each new file, and the ``updated_at`` the editor read."""

    evidence: list[HeldEvidence | NewEvidence] = Field(
        max_length=MAX_CONTROL_EVIDENCE_CEILING
    )
    updated_at: datetime


def saved_control(
    save: ControlSave | ControlEdit,
    *,
    owner_id: str,
    control_id: str | None = None,
    held: Sequence[EvidenceFile] = (),
) -> tuple[Control, dict[str, str]]:
    """The Control a save writes, and the text of each new evidence file by
    its ID. ``control_id`` is the edited Control's ID, or ``None`` for a new
    one, and ``held`` is the evidence the store holds for it. Raises
    :class:`ValueError` where the save names a file the Control does not hold,
    or where the document breaks a rule of :class:`ControlDocument`."""
    kept = {file.id: file for file in held}
    files: list[EvidenceFile] = []
    texts: dict[str, str] = {}
    for sent in save.evidence:
        if isinstance(sent, HeldEvidence):
            if sent.id not in kept:
                raise ValueError("The save names an evidence file this Control lacks.")
            files.append(
                kept[sent.id].model_copy(update={"evidence_class": sent.evidence_class})
            )
            continue
        # The digest encodes strict UTF-8 before the store applies
        # control_refusal, so a lone surrogate is refused here, in the words
        # text_refusal gives it.
        try:
            data = sent.text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(NOT_UTF_8) from None
        evidence_id = f"evidence-{uuid4().hex}"
        files.append(
            EvidenceFile.model_validate(
                {
                    "id": evidence_id,
                    "name": sent.name,
                    "class": sent.evidence_class,
                    "sha256": text_digest(sent.text),
                    "size_bytes": len(data),
                }
            )
        )
        texts[evidence_id] = sent.text
    document = ControlDocument(
        id=control_id or f"control-{uuid4().hex}",
        name=save.name,
        scope=save.scope,
        facts=save.facts,
        rows=save.rows,
        evidence=files,
    )
    return Control.create(owner_id=owner_id, document=document), texts


def save_refusal(exc: ValueError) -> str:
    """What the page shows for a refused save of a Control: the sentence of
    the first rule that a validator of the document states for the owner,
    else each place and rule of :func:`refusal_text`."""
    if isinstance(exc, ValidationError):
        for error in exc.errors(include_input=False):
            if error["type"] == "value_error":
                return str(error["ctx"]["error"])
    return refusal_text(exc)


def control_view(control: Control) -> dict[str, object]:
    """What the page shows of a Control: the document, its last save, whether
    each row names the version this service carries, the name the page shows
    for the framework of each row, and no evidence text."""
    return control.document.model_dump(mode="json") | {
        "updated_at": control.updated_at.isoformat(),
        "scope_phrase": scope_phrase(control.document.scope),
        "current_rows": [current_row(row) for row in control.document.rows],
        "framework_names": framework_names(
            {row.framework for row in control.document.rows}
        ),
    }


class _AliasBody(BaseModel):
    """The body of ``POST /workspace/controls/{id}/aliases``: the element
    name that "keep this name" appends to the Control's scope (ADR 0124)."""

    model_config = ConfigDict(extra="forbid")

    alias: str


_NO_SUCH_CONTROL = "This Control is no longer in Controls."


_NO_SUCH_EVIDENCE = "This evidence file is no longer in the Control."


_CONTROL_STALE = "This Control changed in another tab or window after you opened it."


_CONTROL_ALIAS_IN_USE = (
    "Another Control protects a scope with one of these names. Remove the alias,"
    " or change the name."
)


_CONTROL_BODY = "Expected a JSON object with a name, a scope, facts, rows and evidence."


#: The model of a Control save's body.
_ControlBodyT = TypeVar("_ControlBodyT", bound=ControlBody)


def evidence_refusals(limits: ControlLimits) -> dict[FileRefusal, str]:
    """Each :data:`FileRefusal` of the Controls page. The file refusals are
    those of an evidence file, in the words of
    :func:`~katra.controls.control_refusal`, and ``at_limit`` is
    the refusal of a new Control where the owner holds the most Controls."""
    return {
        "too_large": evidence_too_large(limits.max_evidence_bytes),
        "not_utf_8": NOT_UTF_8,
        "not_plain_text": NOT_PLAIN_TEXT,
        "no_text": NO_TEXT,
        "at_limit": controls_full(limits),
    }


def _name_taken(name: str) -> str:
    """The refusal of a Control save whose name the owner already uses."""
    return (
        f"You already have a Control named “{name}”. Give this Control a"
        " different name."
    )


#: The Controls page calls ``/workspace/controls`` to list, add, replace and
#: delete Controls.
_CONTROLS_GRANTS = Grants(script=True, style=True, connect=True)


_CONTROLS_PAGE = (Path(__file__).parent / "controls.html").read_text(encoding="utf-8")


def add_control_routes(app: FastAPI, cell: Cell, store: WorkStore) -> None:
    """Add the Controls page and its JSON routes to ``app``. A route that
    needs the Deployment reads it from ``cell``. The list, the delete and the
    evidence read only ``store``, so they answer while the cell is empty."""

    @app.get("/controls", response_class=HTMLResponse)
    async def controls_page(request: Request) -> Response:
        """The Controls page: the Controls of the caller's account (ADR 0127).
        A new row offers only the frameworks that the caller can run
        (ADR 0148)."""
        current = cell.read()
        limits = current.control_limits
        owner_id = granted_owner(request)
        runnable = await current.answers.runnable(
            owner_id, caller_role=caller_of(request).role
        )
        rows = [
            row
            for control in await store.list_controls(owner_id)
            for row in control.document.rows
        ]
        return response(
            shown(
                render(
                    _CONTROLS_PAGE,
                    _CONTROLS_GRANTS,
                    brand=brand_of(request),
                    script=client_scripts(
                        "dom.js",
                        "sidebar.js",
                        "text_file.js",
                        "service_answer.js",
                        "confirm_dialog.js",
                        "controls.js",
                    ),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                    source_formats=SOURCE_FORMATS,
                    file_refusals=script_json(evidence_refusals(limits)),
                    controls_page=script_json(page_data(limits, runnable, rows)),
                ),
                request,
            )
        )

    @app.get("/workspace/controls")
    async def workspace_controls(request: Request) -> Response:
        """The caller's Controls, the latest save first, with no evidence
        text."""
        controls = await store.list_controls(granted_owner(request))
        return JSONResponse([control_view(control) for control in controls])

    async def control_body(
        request: Request,
        current: Current,
        model: type[_ControlBodyT],
        held: Sequence[ControlRow],
    ) -> _ControlBodyT:
        """The body of a Control save (:func:`~webapp.page.model_body`). A
        row of ``held``, the rows of the edited Control, stays, and each other
        row names a framework that the caller can run (ADR 0148)."""
        runnable = await current.answers.runnable(
            granted_owner(request), caller_role=caller_of(request).role
        )
        return await model_body(
            request,
            model,
            max_control_body_bytes(current.control_limits),
            fields_refusal(model, _CONTROL_BODY, save_refusal),
            RowOffer(runnable=runnable, held=frozenset(held)).context(),
        )

    @app.post("/workspace/controls")
    async def add_control(request: Request) -> Response:
        """Keep a new Control of the caller."""
        current = cell.read()
        save = await control_body(request, current, ControlSave, held=())
        try:
            control, texts = saved_control(save, owner_id=granted_owner(request))
        except ValueError as exc:
            return json_message(400, save_refusal(exc))
        limits = current.control_limits
        outcome = await store.add_control(control, texts, limits=limits)
        match outcome:
            case "added":
                return JSONResponse(control_view(control), status_code=201)
            case EvidenceRefusal(message=message):
                return json_message(400, message)
            case "name_in_use":
                return json_message(409, _name_taken(save.name))
            case "alias_in_use":
                return json_message(409, _CONTROL_ALIAS_IN_USE)
            case "over_limit":
                return json_message(409, controls_full(limits))

    def stale_control(latest: Control) -> JSONResponse:
        """The ``409`` of an edit that read an older version. It carries the
        version the store holds now, so the page can show what changed and
        keep the owner's draft. The route checks the version before the
        evidence list, because a stale draft can name a file that the newer
        version removed; the store checks it again under its lock."""
        return JSONResponse(
            {"message": _CONTROL_STALE, "current": control_view(latest)},
            status_code=409,
        )

    @app.put("/workspace/controls/{control_id}")
    async def replace_control(control_id: str, request: Request) -> Response:
        """Replace the Control in place, and keep no earlier
        version. The edit names the ``updated_at`` it read (ADR 0127)."""
        current = cell.read()
        stored = await store.get_control(control_id, granted_owner(request))
        if stored is None:
            return json_message(404, _NO_SUCH_CONTROL)
        edit = await control_body(
            request, current, ControlEdit, held=stored.document.rows
        )
        if stored.updated_at != edit.updated_at:
            return stale_control(stored)
        try:
            control, texts = saved_control(
                edit,
                owner_id=stored.owner_id,
                control_id=control_id,
                held=stored.document.evidence,
            )
        except ValueError as exc:
            return json_message(400, save_refusal(exc))
        outcome = await store.replace_control(
            control,
            texts,
            limits=current.control_limits,
            expected_updated_at=edit.updated_at,
        )
        match outcome:
            case "replaced":
                return JSONResponse(control_view(control))
            case EvidenceRefusal(message=message):
                return json_message(400, message)
            case "absent":
                return json_message(404, _NO_SUCH_CONTROL)
            case "stale":
                latest = await store.get_control(control_id, stored.owner_id)
                if latest is None:
                    return json_message(404, _NO_SUCH_CONTROL)
                return stale_control(latest)
            case "name_in_use":
                return json_message(409, _name_taken(edit.name))
            case "alias_in_use":
                return json_message(409, _CONTROL_ALIAS_IN_USE)

    @app.delete("/workspace/controls/{control_id}")
    async def delete_control(control_id: str, request: Request) -> Response:
        """Delete the Control and its evidence, and keep nothing.
        Each job that applied it keeps its own copy (ADR 0127)."""
        if not await store.delete_control(control_id, granted_owner(request)):
            return json_message(404, _NO_SUCH_CONTROL)
        return Response(status_code=204)

    @app.get("/workspace/controls/{control_id}/evidence/{evidence_id}")
    async def control_evidence(
        control_id: str, evidence_id: str, request: Request
    ) -> Response:
        """The text of one evidence file of the Control, as an
        attachment under the file's own name: only a text that matches the
        digest the Control lists."""
        if not EVIDENCE_ID_PATTERN.fullmatch(evidence_id):
            return json_message(404, _NO_SUCH_EVIDENCE)
        owner_id = granted_owner(request)
        stored = await store.get_control(control_id, owner_id)
        # read_evidence answers the text only, so the name comes from the
        # document of the same Control.
        file = None if stored is None else stored.document.file(evidence_id)
        if file is None:
            return json_message(404, _NO_SUCH_EVIDENCE)
        text = await store.read_evidence(control_id, evidence_id, owner_id)
        if text is None:
            return json_message(404, _NO_SUCH_EVIDENCE)
        # RFC 6266: the plain name is a fixed fallback, and filename* carries
        # the owner's name percent-encoded, so only letters, digits and
        # "_.-~" reach the header as themselves.
        disposition = (
            'attachment; filename="evidence.txt";'
            f" filename*=UTF-8''{quote(file.name, safe='')}"
        )
        return PlainTextResponse(text, headers={"Content-Disposition": disposition})

    @app.post("/workspace/controls/{control_id}/aliases")
    async def keep_this_name(control_id: str, request: Request) -> Response:
        """Append a name to the scope of the Control as an alias:
        "keep this name" (ADR 0124). Only the owner's click writes an alias;
        the service never writes one of its own."""
        current = cell.read()
        sent = await model_body(
            request,
            _AliasBody,
            current.body_limit(),
            fields_refusal(
                _AliasBody, "Expected a JSON object with an alias.", save_refusal
            ),
        )
        alias = sent.alias
        control = await store.get_control(control_id, granted_owner(request))
        if control is None:
            return json_message(404, _NO_SUCH_CONTROL)
        document = control.document
        scope = document.scope
        try:
            widened = ControlScope.model_validate(
                scope.model_dump() | {"aliases": [*scope.aliases, alias]}
            )
        except ValueError as exc:
            return json_message(400, save_refusal(exc))
        outcome = await store.replace_control(
            Control.create(
                owner_id=control.owner_id,
                document=document.model_copy(update={"scope": widened}),
            ),
            {},
            limits=current.control_limits,
            expected_updated_at=control.updated_at,
        )
        match outcome:
            case "replaced":
                return JSONResponse({"aliases": widened.aliases})
            case "absent":
                return json_message(404, _NO_SUCH_CONTROL)
            case "stale":
                return json_message(
                    409, "This Control changed at the same time. Try again."
                )
            case "alias_in_use":
                return json_message(
                    409, f"Another Control's scope already holds “{alias}”."
                )
            case "name_in_use":
                return json_message(409, "Another Control took this name. Try again.")
            case EvidenceRefusal(message=message):
                return json_message(409, message)
