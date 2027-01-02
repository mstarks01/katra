"""The report page of the web app: ``report_view.html``, the payload that it
draws, and the report's three exports as Markdown, JSON and CSV.

:func:`render_report` fills the viewer with the report and with what the page
still asks of its owner. :func:`add_report_routes` adds the page and the
exports to the app. The report carries the submitter's own prose, so each
value goes into the page through :func:`~webapp.page.script_json`.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import cast, get_args

from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)

from katra import FrameworkName, Report, view_frameworks
from katra.answer_forms import answer_form
from katra.answer_sets import SentAnswers
from katra.answer_shares import SharedAnswer
from katra.answer_state import ANSWER_LIMITS, AnswerState
from katra.assertions import FACET_ANSWERS
from katra.authorization import (
    PERMISSIONS,
    caller_of,
    granted_owner,
    runnable_frameworks,
    scoped_permission,
)
from katra.brand import Brand
from katra.characters import visible_values
from katra.claims import (
    SETTLED_UNRECONCILED_KINDS,
    SEVERITY_ORDER,
    UNIT_VERDICT_WORDS,
    VERDICT_LABELS,
    UnknownKey,
)
from katra.element_hues import element_hues
from katra.fact_answers import (
    ControlLines,
    FactAnswer,
    SkipKey,
    asked_facets,
    attribute_place,
    fact_label,
    merged_facts,
)
from katra.fixes import fixes_by_framework
from katra.framework_views import (
    START_REFUSALS,
    FrameworkView,
    UnitState,
    framework_views,
)
from katra.frameworks import PACKAGES, option_choices, package_for
from katra.graph_api import SystemGraph, graph_element_names
from katra.job_answers import (
    Answerable,
    NoSuchJob,
    NotCompleted,
    Withheld,
    built_off_loop,
)
from katra.job_controls import (
    MITIGATION_HEADING,
    SectionEntry,
    control_lines,
    controls_section,
    row_names,
    section_summary,
)
from katra.jobs import (
    Checkpoint,
    JobRecord,
    UnreadableSchema,
)
from katra.links import LinkAnswer, fold_principal, link_options
from katra.mermaid import styled_mermaid
from katra.newer_answers import newer_answers
from katra.open_facts import gaps, reference_labels
from katra.parsing import natural_order
from katra.questions import question_fallback
from katra.report_changes import report_changes
from katra.report_conditions import conditions, corrected_findings
from katra.report_marks import (
    ADDED_BY_ANALYST,
    ANSWERED_HEADING,
    ANSWERED_NOTE,
    LeadInWords,
    answered_leads,
    dropped_candidate_lines,
    first_claims,
    lead_in_words,
    open_elsewhere,
    refused_count_line,
    rest_only_lines,
    sources_by_claim,
    sources_line,
    unbased_attribute_line,
    unbased_line,
    unverified_by_claim,
)
from katra.sources import ANSWERS_LABEL
from katra.system_model import ELEMENT_TYPE_NOUNS
from katra.view_frameworks import (
    ViewFramework,
    check_report,
    load_view,
    view_display_name,
)
from webapp.cell import Cell
from webapp.joined_reports import JoinedReports, joined_reports
from webapp.login import RecentLoginFields, recent_login_fields, shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    RenderedPage,
    brand_of,
    client_scripts,
    render,
    response,
    script_json,
)
from webapp.page_words import (
    REPORT_WORDS,
    change_line,
    island_tables,
)
from webapp.report_export import report_csv, report_markdown
from webapp.workspace import Workspace, job_or_none, name_of, served

#: Takes one line for each view and each comparison that the page could not
#: compute. A test that expects none fails on such a line (``tests/conftest.py``).
VIEW_LOGGER = logging.getLogger("webapp.framework_views")

VIEWER = Path(__file__).resolve().parent / "report_view.html"

#: The report page loads nothing external. It reaches its own origin to post
#: answers to ``/answer/{run}``, corrections to ``/correct/{run}`` and the
#: start of an added framework to ``/add-framework/{run}``.
_REPORT_GRANTS = Grants(script=True, style=True, connect=True)


def unit_rows(report: Report) -> dict[str, list[dict[str, str]]]:
    """Per framework, the units its block answers for, with each one's own text.

    **The join is here because the knowledge is here.** Which claim rules on
    which unit is a package's answer (the record hook ``unit_of``) and what a
    unit says is a package's answer (``text_of_unit``); the report page holds
    neither and must not learn them. So the server pairs them and the page
    renders what it is handed.

    A framework whose claims are an open set contributes an empty list: no
    claim names a unit and no unit has text, so the page renders no table for
    it rather than a table of nothing.

    The rows carry the unit, its text and the claim ruling on it. Everything
    else a row shows — the state, the reason, the evidence a unit still needs —
    the page reads off ``scope`` and the claim, which it already holds.
    """
    rows: dict[str, list[dict[str, str]]] = {}
    for block in report.analyses:
        record = package_for(block.framework).record
        by_unit = {
            unit: claim.id
            for claim in block.all_claims()
            if (unit := record.unit_of(claim))
        }
        units = sorted(
            {entry.unit for entry in block.scope} | set(by_unit), key=natural_order
        )
        rows[block.framework] = [
            {
                "unit": unit,
                "text": record.text_of_unit(unit),
                "claim_id": by_unit.get(unit, ""),
            }
            for unit in units
            if record.text_of_unit(unit) or unit in by_unit
        ]
    return rows


def _page_json(value: object) -> str:
    """``value`` as :func:`~webapp.page.script_json` writes it, with each
    string :func:`~katra.characters.visible`."""
    return script_json(visible_values(value))


def render_report(
    report: Report,
    state: AnswerState,
    previous: Report | None,
    parent: str | None,
    controls: Sequence[SectionEntry],
    recent_login: RecentLoginFields | None,
    *,
    runnable: Sequence[str],
    brand: Brand,
    adds: FrameworkName | None,
    joined: JoinedReports,
    certified_only: bool,
) -> RenderedPage:
    """``report_view.html``, carrying this run's report, in the app of the
    **Brand** ``brand``.

    ``previous`` is the report a follow-up's answers came from. The page then
    shows how each finding moved since it. ``parent`` is the ID of the run
    whose answers started this one, or ``None``. Where the run is a **Linked
    Job**, ``adds`` is the framework that it adds, and ``parent`` is the run
    that it adds the framework to, or ``None`` where that run was deleted.

    ``state`` is the run's :class:`~katra.answer_state.AnswerState`:
    its answers, whether a follow-up wrote its report, what the pause showed,
    what its owner corrected since and the run its follow-up started. It
    decides what the page still asks and how it labels each question, from
    the same Question Set the answer route admits against.

    ``recent_login`` holds the fields of :func:`~webapp.login.recent_login_fields`
    where a save of the page needs a recent login, and is ``None`` where it
    needs none; the page then reads an empty object.

    ``runnable`` holds the frameworks that the caller can run. The page shows
    a view of each one that the job did not select
    (:mod:`katra.framework_views`), and starts its analysis from there. It also
    holds the **View Framework**s that the caller can see, and the page shows what
    their rules say (:mod:`katra.view_frameworks`).
    ``certified_only`` says whether the service shows only certified reports,
    which can refuse a start. ``joined`` holds the other analyses of the
    assessment (:mod:`webapp.joined_reports`). The page names each one and loads
    its report on request. So it shows no view of a framework whose analysis runs
    or has a report.
    A Linked Job and its follow-up hold the facts of their own framework only,
    so their pages show no view.

    The template is a self-contained renderer for the report schema — no build
    step, no framework, its own inline CSS and JS. It sits in the workspace
    layout, so it carries the workspace styles and the sidebar script too. This
    fills its payload placeholders and its per-response CSP nonce, and serves
    the result.

    **The escape is the contract.** The report carries the submitter's own
    prose, so a description containing ``</script>`` would close the JSON block
    and everything after it would parse as HTML — a stored-input XSS on the one
    page the first-run route sends people to. The payload goes through
    :func:`~webapp.page.script_json`, the same function every other value
    landing in a script block goes through, rather than through a rule this
    file keeps for itself. Each string of a payload that the page only shows
    goes through :func:`~katra.characters.visible` first, so the page shows
    each character of :data:`~katra.characters.SHOWN_AS_CODE_POINT`, such
    as an invisible character or an emoji, as its code point.
    The questions and the answers stay exact, because the page posts their
    values back to the answer and correction routes.

    The page builds one typed graph of the report, and each part of the
    payload reads it (:meth:`~katra.report.Report.graph`).

    A viewer that lost its payload placeholder raises at
    :func:`~webapp.page.render` rather than serving a report of nothing.
    """
    asked = state.questions.to_json()
    graph = report.graph()
    additions = joined.additions
    return render(
        VIEWER.read_text(encoding="utf-8"),
        _REPORT_GRANTS,
        brand=brand,
        script=client_scripts(
            "dom.js",
            "sidebar.js",
            "service_answer.js",
            "passkey.js",
            "recent_login.js",
            "answer_editor.js",
            "question_list.js",
            "model_diagram.js",
            "report_analyses.js",
            "report_view.js",
        ),
        workspace_style=WORKSPACE_STYLE,
        sidebar=SIDEBAR,
        theme=THEME_SCRIPT,
        answer_limits=_page_json(dict(ANSWER_LIMITS)),
        facet_answers=_page_json(list(FACET_ANSWERS)),
        report=_page_json(report.model_dump(mode="json")),
        controls=_page_json([entry.model_dump(mode="json") for entry in controls]),
        controls_summary=_page_json(section_summary(controls)),
        mitigation=_page_json(
            {
                "heading": MITIGATION_HEADING,
                "rows": row_names(controls),
            }
        ),
        report_marks=_page_json(_marks_payload(report, graph)),
        units=_page_json(unit_rows(report)),
        framework_views=_page_json(
            []
            if additions.linked
            else list(
                _views(
                    report,
                    graph,
                    [name for name in runnable if joined.shows_view(name)],
                    certified_only,
                )
            )
        ),
        additions=_page_json(dict(additions.jobs)),
        joined=_page_json(
            [analysis.to_json() for analysis in joined.analyses]
            if len(joined.analyses) > 1
            else []
        ),
        newer=_page_json(list(_newer_payload(report, graph, joined))),
        adds=_page_json(adds),
        fixes=_page_json(fixes_by_framework(report.analyses, graph)),
        fact_questions=script_json(asked["fact_questions"]),
        question_fallback=_page_json(question_fallback(report.analyses).to_json()),
        link_questions=script_json(asked["link_questions"]),
        final=_page_json(asked["final"]),
        settled_kinds=_page_json(sorted(SETTLED_UNRECONCILED_KINDS)),
        asks=_page_json(state.asks),
        resumed_by=_page_json(asked["resumed_by"]),
        parent_run=_page_json(parent),
        recent_login=_page_json(recent_login or {}),
        corrections=script_json(
            _corrections_payload(
                report,
                graph,
                state.answers.facts,
                state.corrections,
                state.revision,
                state.answers.shares,
                control_lines(state.control_facts),
            )
            if state.final
            else {}
        ),
        earlier=script_json(
            _earlier_payload(
                graph, state.answers.facts, state.answers.links, state.questions.asked
            )
            | _draft_payload(state)
            if not state.final and state.resumed_by is None
            else {}
        ),
        provenance=_page_json(
            _provenance_payload(
                report, graph, state.answers.facts, state.shown, state.skipped
            )
        ),
        changes=_page_json(
            {
                "findings": [
                    change.to_json() | {"line": change_line(change)}
                    for change in report_changes(previous, report, graph)
                ]
            }
            if previous is not None
            else {}
        ),
        severity_order=_page_json(list(SEVERITY_ORDER)),
        verdict_labels=_page_json(dict(VERDICT_LABELS)),
        unit_verdict_words=_page_json(dict(UNIT_VERDICT_WORDS)),
        report_words=_page_json(island_tables(REPORT_WORDS)),
        element_type_nouns=_page_json(dict(ELEMENT_TYPE_NOUNS)),
        assumed_zones=_page_json(sorted(graph.assumed_zones())),
        mermaid=_page_json(styled_mermaid(graph)),
        element_hues=_page_json(element_hues(graph)),
        lanes=_page_json(
            {name: package.id_rule.lane_field for name, package in PACKAGES.items()}
        ),
        gaps=_page_json([gap.to_json() for gap in gaps(graph)]),
        names=_page_json(reference_labels(graph)),
    )


def _log_fault(report: Report, what: str, fault: Exception) -> None:
    """Log that the page could not compute ``what``. The line names the job, the
    type and the place of the fault. It leaves the message out, because a
    message can quote the submitted text."""
    cause = fault.__cause__ or fault
    # A cause that nothing raised has no traceback.
    raised = cause.__traceback__ or fault.__traceback__
    place = traceback.extract_tb(raised)[-1]
    VIEW_LOGGER.error(
        "job %s: %s failed: %s at %s:%s in %s",
        report.job.id,
        what,
        type(cause).__name__,
        Path(place.filename).name,
        place.lineno,
        place.name,
    )


def _newer_payload(
    report: Report, graph: SystemGraph, joined: JoinedReports
) -> Iterator[dict[str, object]]:
    """Each answer of another report of the assessment that ``report`` did not
    read (:mod:`katra.newer_answers`), with the run of that report. A fault in
    the comparison with one report fails that comparison and not the page."""
    for analysis in joined.analyses:
        if joined.answers is None or analysis.answers is None:
            continue
        if analysis.report == report.job.id:
            continue
        source: dict[str, object] = {
            "run": analysis.report,
            "frameworks": analysis.frameworks,
            "own": analysis.own,
        }
        try:
            mine, other = joined.answers(), analysis.answers()
            for mark in newer_answers(report, graph, mine, other):
                yield source | asdict(mark)
        except Exception as fault:  # noqa: BLE001 -- the docstring states why
            _log_fault(report, f"the comparison with {analysis.report}", fault)
            yield source | {"failed": True}


def _views(
    report: Report,
    graph: SystemGraph,
    frameworks: Sequence[str],
    certified_only: bool,
) -> Iterator[dict[str, object]]:
    """The payload of the view of each of ``frameworks`` that the job of
    ``report`` did not select, and of each **View Framework** of them.

    **A fault in the rules of a framework that did not run fails its view and
    not the report.** The page then says that it could not compute the view.
    """
    for name in frameworks:
        try:
            if name in view_frameworks.VIEW_NAMES:
                yield _requirements_payload(load_view(name), report, graph)
                continue
            views = framework_views(
                report,
                graph,
                [cast(FrameworkName, name)],
                certified_only=certified_only,
            )
            yield from map(_view_payload, views)
        except Exception as fault:  # noqa: BLE001 -- the docstring states why
            _log_fault(report, f"the view of {name}", fault)
            yield {
                "framework": name,
                "display_name": view_display_name(name),
                "failed": True,
            }


def _requirements_payload(
    framework: ViewFramework, report: Report, graph: SystemGraph
) -> dict[str, object]:
    """The view of ``framework``, with each of its requirements and its state."""
    return {
        "framework": framework.name,
        **framework.file.model_dump(include={"display_name", "version", "categories"}),
        "requirements": [
            one.model_dump(mode="json")
            for one in check_report(framework, report, graph)
        ],
    }


def _view_payload(view: FrameworkView) -> dict[str, object]:
    """One view as the page draws it: its leads under the question of their
    rule, and its units under their state, in the order of
    :data:`~katra.framework_views.UnitState`."""
    package = package_for(view.framework)
    leads: dict[str, list[dict[str, object]]] = {}
    for lead in view.leads:
        words = asdict(lead_in_words(lead.question, lead.candidate))
        leads.setdefault(lead.question, []).append(
            words | {"open_facts": lead.open_facts}
        )
    states: tuple[UnitState, ...] = get_args(UnitState)
    units = {
        state: [
            {
                "unit": unit.entry.unit,
                "text": package.record.text_of_unit(unit.entry.unit),
                "band": unit.band,
                # The reason of an open unit says that the input does not state
                # a fact, which nobody knows of a fact that no reader read.
                "reason": "" if unit.entry.missing else unit.entry.reason,
                "not_read": unit.not_read,
                "unsettled": unit.unsettled,
            }
            for unit in view.units
            if unit.state == state
        ]
        for state in states
    }
    return {
        "framework": view.framework,
        "version": package.version,
        "precondition": view.precondition,
        "deciding": view.deciding,
        "leads": [
            {"question": question, "places": places}
            for question, places in leads.items()
        ],
        "units": [
            {"state": state, "rows": rows} for state, rows in units.items() if rows
        ],
        "not_read": view.not_read,
        # What the start of the analysis asks for, and why none can start.
        "options": option_choices(view.framework),
        "refusal": None if view.refusal is None else START_REFUSALS[view.refusal],
    }


def _answered_payload(
    answered: Mapping[str, Sequence[LeadInWords]],
) -> dict[str, object]:
    """Each lead that a claim answers, once, with the claim that shows its
    comparisons, and for each claim the places of its leads in that list."""
    first = first_claims(answered)
    place = {lead: index for index, lead in enumerate(first)}
    return {
        "leads": [
            asdict(lead) | {"shown_in": claim, "elsewhere": open_elsewhere(claim)}
            for lead, claim in first.items()
        ],
        "by_claim": {
            claim: [place[lead] for lead in found] for claim, found in answered.items()
        },
    }


def _marks_payload(report: Report, graph: SystemGraph) -> dict[str, object]:
    """The words of each mark the page shows, from :mod:`katra.report_marks`.

    By framework, the payload holds the "Based on" line of each claim, the
    marks of the quotes that left each claim's grounds, the count of those
    quotes, the Sources that some findings rest on alone, and the questions
    that a lane agent says each claim answers. It also holds
    the mark of each stated control that no Source states, and the words of
    the mark on each element that the analyst added.
    """
    sources = {
        block.framework: sources_by_claim(block, graph) for block in report.analyses
    }
    return {
        "analyst_added": ADDED_BY_ANALYST,
        "sources": {
            framework: {claim: sources_line(entry) for claim, entry in found.items()}
            for framework, found in sources.items()
        },
        "answered_heading": ANSWERED_HEADING,
        "answered_note": ANSWERED_NOTE,
        "answered": {
            block.framework: _answered_payload(answered_leads(block, graph))
            for block in report.analyses
        },
        "dropped_candidates": {
            block.framework: dropped_candidate_lines(block) for block in report.analyses
        },
        "unverified": {
            block.framework: unverified_by_claim(block) for block in report.analyses
        },
        "refused_count": {
            block.framework: refused_count_line(len(block.unverified_grounds))
            for block in report.analyses
        },
        "rest_only": {
            block.framework: rest_only_lines(
                block.claims, list(sources[block.framework].values())
            )
            for block in report.analyses
        },
        "unbased": [
            {
                "element_id": flag.element_id,
                "attribute": flag.attribute,
                "line": unbased_line(flag),
            }
            for flag in report.unbased_controls or ()
        ]
        + [
            {
                "element_id": flag.element_id,
                "attribute": flag.attribute,
                "line": unbased_attribute_line(flag),
            }
            for flag in report.unbased_attributes or ()
        ],
    }


def _provenance_payload(
    report: Report,
    graph: SystemGraph,
    answered: Sequence[FactAnswer],
    shown: Sequence[UnknownKey],
    skipped: Sequence[SkipKey],
) -> dict[str, object]:
    """What the page needs to tell the owner's answers from the sources, and to
    say why each conditional finding is still open (#1289, PR 4)."""
    return {
        "answers_label": ANSWERS_LABEL,
        "answered_attributes": [
            list(attribute_place(answer.key))
            for answer in answered
            if answer.kind == "attribute" and answer.known
        ],
        "conditions": {
            finding: [
                {"key": list(key), "label": label, "status": status}
                for key, label, status in rows
            ]
            for finding, rows in conditions(
                report.analyses,
                graph,
                answered,
                shown,
                skipped,
            ).items()
        },
    }


def _answer_payloads(
    graph: SystemGraph, answers: Sequence[FactAnswer]
) -> list[dict[str, object]]:
    """Each answer with its label and the form, choices and limit it is changed in.

    Read by the same helpers that build a question.
    """
    return [
        {
            "key": list(answer.key),
            "label": fact_label(answer.key, graph),
            **answer_form(answer.key, graph).to_json(),
            "asks": list(asked_facets(answer.key)),
            "answer": answer.model_dump(mode="json"),
        }
        for answer in answers
    ]


def _corrections_payload(
    report: Report,
    graph: SystemGraph,
    answered: Sequence[FactAnswer],
    corrections: Sequence[FactAnswer],
    revision: int,
    shares: Sequence[SharedAnswer],
    controls: ControlLines,
) -> dict[str, object]:
    """A final report's answers as it is corrected in, what corrections reach,
    the shares its run read, and the revision a correction names (ADR 0090,
    ADR 0114).

    Each answer carries its current value with every correction in. A
    corrected answer is its element's own, whatever share covered the element.
    """
    corrected = {fact.key for fact in corrections}
    answers = merged_facts(answered, corrections)
    payloads = _answer_payloads(graph, answers)
    return {
        "answers": [
            payload | {"corrected": answer.key in corrected}
            for payload, answer in zip(payloads, answers, strict=True)
        ],
        "findings": list(
            corrected_findings(
                report.analyses,
                answered,
                corrections,
                graph,
                controls,
            )
        ),
        "shares": [share.model_dump(mode="json") for share in shares],
        "revision": revision,
    }


def draft_answers(draft: SentAnswers) -> dict[str, object]:
    """A report's draft as its page reads it, at the load and after a save."""
    return {
        "links": [
            link.model_dump(mode="json") | {"key": fold_principal(link.principal)}
            for link in draft.links
        ],
        # A row shows the answer of its share, so each covered element has one.
        "facts": [fact.model_dump(mode="json") for fact in draft.written().facts],
        "shares": [share.model_dump(mode="json") for share in draft.shares],
    }


def _draft_payload(state: AnswerState) -> dict[str, object]:
    """A report's follow-up draft and the revision a save names (ADR 0070)."""
    return {
        "draft": draft_answers(state.draft),
        # The shares the report's run read, which a follow-up share of the
        # same question replaces (ADR 0114).
        "shares": [share.model_dump(mode="json") for share in state.answers.shares],
        "revision": state.revision,
    }


def _earlier_payload(
    graph: SystemGraph,
    answered: Sequence[FactAnswer],
    links: Sequence[LinkAnswer],
    asked: Collection[UnknownKey],
) -> dict[str, object]:
    """The answers a first report read, so its follow-up can take new ones.

    The follow-up admits a new answer to an earlier fact or link
    (:func:`~katra.links.check_answers`), so the page offers it.
    A fact the follow-up still ``asked``, such as a facet answer with facets
    left out, is left to its question, because one submission answers a fact
    once. Its answer is ``retained``, so that question starts from it.
    """
    names = graph_element_names(graph)
    options = [{"id": option, "name": names[option]} for option in link_options(graph)]
    return {
        "answers": _answer_payloads(
            graph, [answer for answer in answered if answer.key not in asked]
        ),
        "retained": [
            answer.model_dump(mode="json") for answer in answered if answer.key in asked
        ],
        "links": [
            {
                "key": fold_principal(link.principal),
                "principal": link.principal,
                "options": options,
                "answer": link.model_dump(mode="json"),
            }
            for link in links
        ],
    }


def _section(record: JobRecord, report: Report) -> list[SectionEntry]:
    """The report's Controls section, from the job's copy and the report's
    mitigating rows (ADR 0172). ``record`` holds the copy that
    :meth:`~katra.job_answers.JobAnswers.answerable` read."""
    return controls_section(
        record.controls,
        record.control_scopes,
        record.control_facts,
        Checkpoint.of_report(report).scope_graph(),
        report.analyses,
    )


def _recent_login(request: Request, owner_id: str) -> RecentLoginFields | None:
    """The recent-login fields of the page (ADR 0139) where a save of the
    page needs a recent login, else ``None``. A save to the job of ``owner_id``
    needs the ``work.change`` permission that :func:`scoped_permission`
    picks, and the row of that permission decides."""
    caller = caller_of(request)
    permission = scoped_permission(caller, "work", "change", owner_id)
    if not PERMISSIONS[permission].recent_login:
        return None
    return recent_login_fields(caller)


def _page(
    answerable: Answerable,
    report: Report,
    previous: Report | None,
    recent_login: RecentLoginFields | None,
    runnable: Sequence[str],
    brand: Brand,
    parent: str | None,
    joined: JoinedReports,
    certified_only: bool,
) -> RenderedPage:
    """The report page of ``answerable``'s job. ``previous`` is the report of
    the job whose answers started this one, where the page may show it.
    ``recent_login`` is what :func:`_recent_login` gives for the caller, and
    ``runnable`` is the frameworks that the caller can run or see. ``parent`` is the
    run that this one names, and ``joined`` is the analyses of the assessment.
    ``certified_only`` says whether the service shows only certified reports."""
    return render_report(
        report,
        answerable.state(),
        previous,
        parent,
        _section(answerable.record, report),
        recent_login,
        runnable=runnable,
        brand=brand,
        adds=answerable.record.adds,
        joined=joined,
        certified_only=certified_only,
    )


def add_report_routes(app: FastAPI, cell: Cell, workspace: Workspace) -> None:
    """Add the report page and its three exports to ``app``."""

    async def report_of(run_id: str, owner_id: str) -> tuple[Answerable, Report] | None:
        """The run's answerable state and its report, or ``None`` where the
        app serves no report of it."""
        current = cell.read()
        answers = current.answers
        try:
            answerable = await answers.answerable(run_id, owner_id)
        except (NoSuchJob, NotCompleted, Withheld):
            return None
        if answerable.report is None:
            return None
        return answerable, answerable.report

    @app.get("/report/{run_id}", response_class=HTMLResponse)
    async def report_page(run_id: str, request: Request) -> Response:
        served_report = await report_of(run_id, granted_owner(request))
        if served_report is None:
            return PlainTextResponse("no such report", status_code=404)
        answerable, report = served_report
        current = cell.read()
        answers = current.answers
        owner_id = answerable.record.owner_id
        # The page compares with the report before it where the store holds
        # that report under this service's schema version,
        # :meth:`~katra.job_answers.JobAnswers.servable` lets it be served and
        # it loads, and else shows none, as for a parent that is gone. The
        # parent of a Linked Job analysed other frameworks, so no finding of it
        # moved, and the page links to it while it exists.
        resumption = answerable.record.resumption
        adds = answerable.record.adds is not None
        parent = (
            None
            if resumption is None
            else await job_or_none(answers.owned(resumption.parent_id, owner_id))
        )
        previous = None
        if parent is not None and not adds and served(answers, parent):
            with suppress(UnreadableSchema):
                previous = await workspace.store.report(parent.id, owner_id)
        recent_login = _recent_login(request, owner_id)
        role = caller_of(request).role
        runnable = (
            *await answers.runnable(owner_id, caller_role=role),
            *await runnable_frameworks(
                answers.audiences, owner_id, current.carried_views, caller_role=role
            ),
        )
        brand = brand_of(request)
        named = None if resumption is None else resumption.parent_id
        shown_parent = None if adds and parent is None else named
        joined = await joined_reports(workspace, answers, answerable)
        page = await built_off_loop(
            owner_id,
            lambda: _page(
                answerable,
                report,
                previous,
                recent_login,
                runnable,
                brand,
                shown_parent,
                joined,
                answers.certified_only,
            ),
        )
        return response(shown(page, request))

    @app.get("/report/{run_id}/export.md")
    async def report_markdown_export(run_id: str, request: Request) -> Response:
        """The report as one Markdown file, with its Controls section."""
        served_report = await report_of(run_id, granted_owner(request))
        if served_report is None:
            return PlainTextResponse("no such report", status_code=404)
        answerable, report = served_report
        record = answerable.record
        text = await built_off_loop(
            record.owner_id,
            lambda: report_markdown(name_of(record), report, _section(record, report)),
        )
        return PlainTextResponse(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="report.md"'},
        )

    @app.get("/report/{run_id}/export.json")
    async def report_json_export(run_id: str, request: Request) -> Response:
        """The report and its Controls section as one JSON object."""
        served_report = await report_of(run_id, granted_owner(request))
        if served_report is None:
            return PlainTextResponse("no such report", status_code=404)
        answerable, report = served_report
        record = answerable.record
        exported = await built_off_loop(
            record.owner_id,
            lambda: {
                "report": report.model_dump(mode="json"),
                "controls": [
                    entry.model_dump(mode="json") for entry in _section(record, report)
                ],
            },
        )
        return JSONResponse(
            exported,
            headers={"Content-Disposition": 'attachment; filename="report.json"'},
        )

    @app.get("/report/{run_id}/export.csv")
    async def report_csv_export(run_id: str, request: Request) -> Response:
        """The report's findings as one CSV file, a row for each."""
        served_report = await report_of(run_id, granted_owner(request))
        if served_report is None:
            return PlainTextResponse("no such report", status_code=404)
        answerable, report = served_report
        record = answerable.record
        text = await built_off_loop(
            record.owner_id, lambda: report_csv(report, _section(record, report))
        )
        # The byte order mark tells a spreadsheet that the file is UTF-8.
        return Response(
            "\ufeff" + text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="report.csv"'},
        )
