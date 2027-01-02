"""The words a page shows for each value of a closed service set.

Each table is keyed by the ``Literal`` that names the set, and a test holds its
keys to that ``Literal``. A page reads its tables from a JSON island, so a page
script holds no copy of the words and a value the service adds cannot render as
a raw key.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal

from katra.answer_state import EmptyListReason
from katra.claims import (
    VERDICT_LABELS,
    FrameworkName,
    GroundKind,
    ScopeState,
    SeverityLevel,
    UnitRuling,
    VerdictStatus,
)
from katra.fact_answers import FactStatus
from katra.framework_views import UnitState, WaitingState
from katra.frameworks import PACKAGES, PreconditionResult, framework_names
from katra.job_state import (
    AnalysisState,
    PageStatus,
)
from katra.jobs import JobFailure, JobFailureKind
from katra.newer_answers import AnswerOrder
from katra.report_changes import Change, FindingChange
from katra.retry import FailureKind
from katra.sources import SourceKind
from katra.validation import (
    COVERING_ZONE_NOT_HELD,
    EDGE_NOT_HELD,
    ENDPOINT_NOT_HELD,
    NO_TRUST_ZONES,
    READING_ZONE_DIFFERS,
    READING_ZONE_NOT_HELD,
)
from katra.vendors import VENDORS
from katra.view_frameworks import RequirementState

#: The name a page shows for each framework. A URL, a form value, stored data
#: and the ``/v1`` API keep the registry name.
FRAMEWORK_DISPLAY_NAMES: Mapping[FrameworkName, str] = MappingProxyType(
    framework_names(PACKAGES)
)

#: The credit under the texts of a framework's units, or ``None`` where this
#: repository wrote them. The browser writes it as plain text.
UNIT_TEXT_CREDITS: Mapping[FrameworkName, str | None] = MappingProxyType(
    {name: package.unit_text_credit for name, package in PACKAGES.items()}
)

#: Why an open fact is still open, as the owner reads it under a finding.
WHY_OPEN: Mapping[FactStatus, str] = MappingProxyType(
    {
        "unknown": 'nobody knew: an answer said "I don\'t know"',
        "partial": (
            "you answered part of it, and the parts left open keep it conditional"
        ),
        "skipped": "skipped before the analysis",
        "unanswered": "shown before the analysis and left blank",
        "answered": "you answered it, and the analysis still did not find it settled",
        "open": "not asked yet",
    }
)

#: What became of a question before this report, in the words its row shows.
QUESTION_HISTORY: Mapping[FactStatus, str] = MappingProxyType(
    {
        "open": "New question from this analysis",
        "unanswered": "Earlier answer: left blank",
        "skipped": "Earlier answer: skipped",
        "partial": "Earlier answer: answered in part",
        "unknown": "Earlier answer: I don't know",
        "answered": "Earlier answer: given, and the analysis did not find it settled",
    }
)

#: The label and the meaning of each scope state on a unit's row. No entry
#: says "satisfied", and ``not-raised`` does not read as "applies": the only
#: fact is that no lane filed on the unit (#659).
SCOPE_STATE_WORDS: Mapping[ScopeState, tuple[str, str]] = MappingProxyType(
    {
        "not-raised": (
            "No claim filed",
            (
                "The lane ran and raised nothing on this unit. That is not a"
                " finding that it is met, and not a ruling that it applies."
            ),
        ),
        "not-applicable": ("Does not apply", "Ruled out for a system of this shape."),
        "undecidable": (
            "Never decided",
            (
                "The input never said whether this framework applies at all, so"
                " no lane ran."
            ),
        ),
        "needs-other-evidence": (
            "Needs other evidence",
            (
                "The unit applies and this input cannot settle it. Supplying the"
                " evidence named below can."
            ),
        ),
    }
)

#: The label and the meaning of a rejected claim that rules on its unit, by the
#: step that ended it. The page says which reader ruled.
UNIT_RULING_WORDS: Mapping[UnitRuling, tuple[str, str]] = MappingProxyType(
    {
        "evidence": (
            "Excluded by review",
            "A lane excluded it and the critic agreed. The rule's own answer is above.",
        ),
    }
)

#: What a view of a framework that the job did not select says of a group of
#: units: its label, and what it means. No entry says that a unit is met.
VIEW_UNIT_WORDS: Mapping[UnitState, tuple[str, str]] = MappingProxyType(
    {
        "applicable": (
            "Applies",
            (
                "Each of these has a subject in this system. No one checked whether"
                " the system meets it."
            ),
        ),
        "not-read": (
            "Not read yet",
            (
                "Each of these waits on a fact that this analysis did not ask the"
                " sources for. The sources can state it."
            ),
        ),
        "open": (
            "Not decided",
            (
                "Each of these waits on a fact that the sources do not state, or that"
                " they state in two ways."
            ),
        ),
        "not-applicable": (
            "Does not apply",
            (
                "The facts of this assessment say that each of these has no subject"
                " in this system."
            ),
        ),
    }
)

#: What the view of a **View Framework** says of a requirement, and of each subject of
#: one: its label, and what the reader does next, in the order of the page. No entry
#: says that a requirement is met, because a rule reads only what the sources state.
VIEW_REQUIREMENT_WORDS: Mapping[RequirementState, tuple[str, str]] = MappingProxyType(
    {
        "problem": (
            "Problem found",
            "A fact goes against each of these. Change the system, or correct the fact.",
        ),
        "review": (
            "For a person to decide",
            "No rule can decide these. Read the facts of each one, and decide.",
        ),
        "not-read": (
            VIEW_UNIT_WORDS["not-read"][0],
            VIEW_UNIT_WORDS["not-read"][1]
            + " Submit the description again with a framework that uses the fact.",
        ),
        "open": (
            VIEW_UNIT_WORDS["open"][0],
            VIEW_UNIT_WORDS["open"][1]
            + " Add the answer to the description, and submit it again.",
        ),
        "clear": (
            "No problem found",
            (
                "The rules found no problem in what the sources state. This does not"
                " show that the system meets these."
            ),
        ),
        "no-subject": (
            "Nothing to check here",
            "The system model holds nothing that one of these is about.",
        ),
        "not-checked": (
            "Not checked by a rule",
            "No rule can check these. A person must check each one.",
        ),
    }
)

#: The label over the facts that a unit of a view waits on, by the state that
#: such a fact puts the unit in.
VIEW_FACT_LABELS: Mapping[WaitingState, str] = MappingProxyType(
    {"not-read": "Not read yet", "open": "Not settled by the sources"}
)

#: What a view says of a framework whose **Precondition** is not satisfied.
#: ``{name}`` stands for the framework.
VIEW_GATE_NOTES: Mapping[PreconditionResult, str | None] = MappingProxyType(
    {
        "satisfied": None,
        "refuted": "The system model shows that {name} does not apply to this system.",
        "undecidable": (
            "The facts of this assessment do not say whether {name} applies to"
            " this system."
        ),
    }
)

#: Each kind of ground in its own words. The two attribute kinds carry the same
#: fields, and so do the two assertion kinds, so these words tell "nobody said"
#: from "somebody said".
GROUND_KIND_WORDS: Mapping[GroundKind, str] = MappingProxyType(
    {
        "quote": "Quoted from the submission",
        "unknown-attribute": "Unstated in the submission",
        "absent-attribute": "Stated absent in the submission",
        "derived-fact": "Derived from the model",
        "absent-element": "Named nowhere in the submission",
        "assertion": "Stated as a fact in the submission",
        "unknown-assertion": "Left open by the submission",
    }
)

#: The label of each severity level.
SEVERITY_LABELS: Mapping[SeverityLevel, str] = MappingProxyType(
    {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
)

#: The heading over a finding's recommendations, by its verdict. Those of a
#: conditional finding are not actions yet, and those of a dismissed finding
#: are not actions at all.
RECOMMENDATION_HEADINGS: Mapping[VerdictStatus, str] = MappingProxyType(
    {
        "confirmed": "Recommended actions",
        "needs-info": "Potential mitigations · if confirmed",
        "rejected": "Original proposed mitigations · not active actions",
    }
)

#: What the tally of a follow-up says for each kind of change. ``{before}`` and
#: ``{after}`` stand for the two verdict labels.
CHANGE_LINES: Mapping[Change, str] = MappingProxyType(
    {
        "new": "new",
        "unchanged": "unchanged",
        "changed": "{before} → {after}",
        "gone": "no longer raised",
        "ambiguous": "match unclear",
    }
)

#: What the tally says for a ``changed`` finding that two or more earlier
#: findings merge into. No single verdict comes before it.
MERGE_LINE = "merged → {after}"


def change_line(change: FindingChange) -> str:
    """The tally line of one finding's change, with its verdict labels."""
    line = CHANGE_LINES[change.change]
    if change.merged and change.change == "changed":
        line = MERGE_LINE
    return line.format(
        **{
            name: VERDICT_LABELS[status]
            for name, status in (("before", change.before), ("after", change.after))
            if status is not None
        }
    )


#: The words of a failed job that stores no failure, on each page that shows
#: it: the stream of the job and its status payload. A job stores no failure
#: only where it failed for an internal error, and the server log then holds
#: the cause.
FAILED_WORDS = (
    "The analysis failed. Open an earlier paused run to retry, or start a new analysis."
)

#: What a failed job's page says about each kind of failure: what failed,
#: where, and the next step. ``{brand}`` is the deployment's display name.
#: Each kind of a failed model call or answer also takes ``{during}``, the
#: work of the step that failed or nothing, ``{vendor}``, the vendor's display
#: name, ``{model}``, ``{host}`` and ``{at}``, the saved location after
#: " at the location " or nothing. ``critic_unreconciled`` and
#: ``critic_batch_limit`` also take ``{framework}``, the framework's display
#: name, and ``critic_batch_limit`` takes ``{draft_count}``.
FAILURE_WORDS: Mapping[JobFailureKind, str] = MappingProxyType(
    {
        FailureKind.NETWORK: (
            "{brand} could not connect to {host}{during}"
            " ({vendor}, model {model}). Check the network or the proxy of the"
            " server."
        ),
        FailureKind.TIMEOUT: (
            "{vendor} did not answer in time{during} (model {model})."
            " Try again later, or ask the administrator to raise the timeout of"
            " one call on the Settings page."
        ),
        FailureKind.INVALID_REQUEST: (
            "{vendor} refused the request{during} (model {model})."
            " Ask the administrator to check the model of this tier on the"
            " Settings page."
        ),
        FailureKind.INPUT_TOO_LARGE: (
            "This analysis is too large for the model{during} ({vendor}, model"
            " {model}). Split the system into smaller parts, and submit each"
            " part, or ask the administrator to choose a model with a larger"
            " input limit for this tier on the Settings page."
        ),
        FailureKind.MODEL_NOT_SERVED: (
            "{vendor} does not serve the model {model}{at}{during}. Ask the"
            " administrator to check the model of this tier and the saved"
            " settings of {vendor} on the Settings page, then to test the"
            " connection."
        ),
        FailureKind.AUTHENTICATION: (
            "{vendor} refused the credential{during} (model {model})."
            " Ask the administrator to check the {vendor} credential on the"
            " Settings page."
        ),
        FailureKind.QUOTA_EXHAUSTED: (
            "{vendor} refused the request{during}, because a quota or"
            " a spend limit is used up (model {model}). Ask the administrator to"
            " raise the limit at {vendor}, or try again after the limit resets."
        ),
        FailureKind.THROTTLED: (
            "{vendor} limited the rate of requests{during}"
            " (model {model}). Try again in a few minutes."
        ),
        FailureKind.UNAVAILABLE: (
            "{vendor} had a server error{during} (model {model}). Try again later."
        ),
        FailureKind.UNKNOWN: (
            "The call to {vendor} failed{during} (model {model})."
            " The server log names the cause."
        ),
        "truncated": (
            "{vendor} stopped the answer at the output limit{during}"
            " (model {model}). Ask the administrator to raise the output limit"
            " of this tier on the Settings page, or to choose a model with a"
            " higher output limit."
        ),
        "content_filter": (
            "{vendor} stopped the answer at its content filter{during}"
            " (model {model}). Ask the administrator to choose another model"
            " for this tier on the Settings page."
        ),
        "empty_answer": (
            "{vendor} sent an empty answer{during} (model {model})."
            " Submit the analysis again. If each run fails in the same way,"
            " ask the administrator to choose another model for this tier on"
            " the Settings page."
        ),
        "unmatched_rows": (
            "{vendor} sent rows that do not describe each node and edge of the"
            " diagrams{during} (model {model}). Submit the analysis again. If"
            " each run fails in the same way, ask the administrator to choose"
            " another model for this tier on the Settings page."
        ),
        "invalid_answer": (
            "{vendor} sent an answer in the wrong form{during} (model {model}),"
            " also after a second request. Submit the analysis again. If each"
            " run fails in the same way, ask the administrator to choose another"
            " model for this tier on the Settings page."
        ),
        "deadline": (
            "The analysis took longer than the time limit of {brand}, and"
            " {brand} stopped it. Try again, or ask the administrator to raise"
            " the job deadline on the Settings page."
        ),
        "critic_unreconciled": (
            "{brand} asked the {framework} review two times, and the review did"
            " not rule on each finding. Submit the analysis again."
        ),
        "critic_batch_limit": (
            "The {framework} analysis found {draft_count} findings, more than"
            " {brand} reviews in one analysis. Split the system into smaller"
            " parts, and submit each part."
        ),
        "join_roster_limit": (
            "The sections of the description name more elements than {brand}"
            " joins in one analysis. Split the system into smaller parts, and"
            " submit each part."
        ),
        "join_flow_limit": (
            "The sections of the description name more data flows than {brand}"
            " joins in one analysis. Split the system into smaller parts, and"
            " submit each part."
        ),
        "join_input_limit": (
            "The input limit of the model of the extraction is too small to join"
            " the sections of this description in {brand}. Ask the administrator"
            " to choose a model with a larger input limit for this tier on the"
            " Settings page, or split the system into smaller parts."
        ),
        "section_answer_invalid": (
            "{brand} asked the extraction model two times about one section,"
            " and its answer gave no system model. Submit the analysis again."
            " If each run fails in the same way, ask the administrator to"
            " choose another model for this tier on the Settings page."
        ),
        "section_answers_invalid": (
            "{brand} could not merge the answers of the extraction model to"
            " the sections of the description into one system model. Submit"
            " the analysis again."
            " If each run fails in the same way, ask the administrator to"
            " choose another model for this tier on the Settings page."
        ),
        "join_answer_invalid": (
            "{brand} asked the extraction model to join the sections of the"
            " description, and its answer gave no system model. Submit the"
            " analysis again."
            " If each run fails in the same way, ask the administrator to"
            " choose another model for this tier on the Settings page."
        ),
        "service_restarted": (
            "{brand} restarted during the analysis, and the analysis stopped."
            " Submit the analysis again."
        ),
        "never_started": (
            "The analysis never started, because {brand} cannot run it. Submit"
            " the analysis again. If it fails in the same way, ask the"
            " administrator to read the server log, which names the cause."
        ),
        "account_disabled": (
            "The analysis never started, because an administrator of {brand}"
            " disabled your account. Ask the administrator to enable it."
        ),
    }
)


def failure_line(failure: JobFailure, brand: str, work: str | None) -> str:
    """The words of ``failure`` on its job's page, with the display name
    ``brand`` and the work of the step that failed, where one is known."""
    names = {"brand": brand}
    place = failure.place
    if place is not None:
        names |= {
            "during": "" if work is None else f" during {work}",
            "vendor": VENDORS[place.vendor].display_name,
            "model": place.model,
            "host": place.host,
            "at": (
                "" if place.location is None else f" at the location {place.location}"
            ),
        }
    if failure.framework is not None:
        names["framework"] = FRAMEWORK_DISPLAY_NAMES[failure.framework]
    if failure.draft_count is not None:
        names["draft_count"] = str(failure.draft_count)
    return FAILURE_WORDS[failure.kind].format(**names)


#: What a rejected job's page says for each message of the validity gate that
#: names a trust boundary or a data flow with another word than the
#: **Element** entry of ``GLOSSARY.md``. The names in braces are the names of
#: the message.
ISSUE_WORDS: Mapping[str, str] = MappingProxyType(
    {
        NO_TRUST_ZONES: (
            "the system model holds no trust boundary, and it needs at least one"
        ),
        COVERING_ZONE_NOT_HELD: (
            "the system model does not hold the trust boundary {zone}, which"
            " covers the system"
        ),
        READING_ZONE_NOT_HELD: (
            "the confirmed reading {label} places {element} in the trust boundary"
            " {zone}, and the system model holds no trust boundary of that name"
        ),
        READING_ZONE_DIFFERS: (
            "the confirmed reading {label} places {element} in the trust boundary"
            " {zone}, and the system model does not"
        ),
        ENDPOINT_NOT_HELD: (
            "the {field} {endpoint} of a data flow is not an external entity, a"
            " process or a data store of the system model"
        ),
        EDGE_NOT_HELD: (
            "the system model holds no data flow from {start} to {end}{either}"
            " for the edge{line} of {label}"
        ),
    }
)

#: A name in a message, as ``repr`` quotes it. The text of a name cannot move
#: its end, because ``repr`` escapes its own quote mark.
_QUOTED_NAME = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""


def _value_pattern(name: str) -> str:
    """The pattern of the value ``name`` of a message: one of the phrases that
    the gate writes there, or a quoted name."""
    match name:
        case "field":
            return "source|destination"
        case "line":
            return r"(?: on line \d+)?"
        case "either":
            return "(?: in either direction)?"
        case _:
            return _QUOTED_NAME


def _message_pattern(template: str) -> re.Pattern[str]:
    """The pattern of each message that ``template`` gives. A name that the
    template holds two times has one value."""
    text, *rest = re.split(r"\{(\w+)\}", template)
    pattern = re.escape(text)
    seen: set[str] = set()
    for name, text in zip(rest[::2], rest[1::2], strict=True):
        value = f"(?P<{name}>{_value_pattern(name)})"
        pattern += f"(?P={name})" if name in seen else value
        pattern += re.escape(text)
        seen.add(name)
    return re.compile(pattern)


_ISSUE_PATTERNS = tuple(
    (_message_pattern(template), words) for template, words in ISSUE_WORDS.items()
)


def issue_line(message: str) -> str:
    """The words of a page for one ``message`` of the validity gate: the row of
    :data:`ISSUE_WORDS` with the names of the message, or the message itself
    where no row has its template."""
    for pattern, words in _ISSUE_PATTERNS:
        if found := pattern.fullmatch(message):
            return words.format(**found.groupdict())
    return message


#: The note beside a Source that a model read from an image.
ReadingNote = Literal["Read from an image"]

#: The note of a reading: in "Files used" and on the report's Source line.
READ_FROM_AN_IMAGE: ReadingNote = "Read from an image"

#: The note of each Source that "Files used" lists: the kind of a copy of a
#: text Owner File, or :data:`READ_FROM_AN_IMAGE` for a reading. The set holds
#: the kind ``answers`` too, which no Owner File has, so no entry shows it.
FilesUsedNote = Literal[SourceKind, ReadingNote]

#: A field of a :class:`~katra.report.SourceRef` that the report notes beside
#: its label.
NotedSourceField = Literal["image"]

#: The note beside the label of a Source on the report's Source line, by the
#: field of the Source that holds a value. A Source with no entry shows its label alone.
SOURCE_NOTES: Mapping[NotedSourceField, ReadingNote] = MappingProxyType(
    {"image": READ_FROM_AN_IMAGE}
)


#: The label of each page status, in the order the status filter lists them.
PAGE_STATUS_LABELS: Mapping[PageStatus, str] = MappingProxyType(
    {
        "waiting": "Waiting for a free place",
        "running": "In progress",
        "awaiting-answers": "Questions ready",
        "completed": "Report ready",
        "failed": "Failed",
        "stopped": "Stopped",
        "unreadable": "Cannot be read",
    }
)

#: The label of each state of an analysis beside the report of another one.
ANALYSIS_STATE_LABELS: Mapping[AnalysisState, str] = MappingProxyType(
    {
        **{status: PAGE_STATUS_LABELS[status] for status in PAGE_STATUS_LABELS},
        "withheld": "Report withheld",
        "deleted": "Deleted",
    }
)

#: What a report page says of the answers of another report of its assessment,
#: after the name of that report and before the questions.
ANSWER_ORDER_WORDS: Mapping[AnswerOrder, str] = MappingProxyType(
    {
        "newer": (
            "holds a newer answer to each question below. This report did not read"
            " that answer, and its analysis does not run again by itself."
        ),
        "unknown": (
            "holds a different answer to each question below. The service does not"
            " know which answer is later."
        ),
    }
)


#: The keys of the ``report_words`` island, as ``report_analyses.js``
#: and ``report_view.js`` read them.
ReportTable = Literal[
    "why_open",
    "question_history",
    "scope_state",
    "unit_ruling",
    "ground_kind",
    "severity",
    "recommendations",
    "source_notes",
    "framework_names",
    "view_units",
    "view_facts",
    "view_requirements",
    "view_gate_notes",
    "unit_text_credits",
    "analysis_states",
    "answer_order",
]

#: Every table the report page reads, by its key in the ``report_words`` island.
REPORT_WORDS: Mapping[ReportTable, Mapping[Any, object]] = MappingProxyType(
    {
        "why_open": WHY_OPEN,
        "question_history": QUESTION_HISTORY,
        "scope_state": SCOPE_STATE_WORDS,
        "unit_ruling": UNIT_RULING_WORDS,
        "ground_kind": GROUND_KIND_WORDS,
        "severity": SEVERITY_LABELS,
        "recommendations": RECOMMENDATION_HEADINGS,
        "source_notes": SOURCE_NOTES,
        "framework_names": FRAMEWORK_DISPLAY_NAMES,
        "view_units": VIEW_UNIT_WORDS,
        "view_facts": VIEW_FACT_LABELS,
        "view_requirements": VIEW_REQUIREMENT_WORDS,
        "view_gate_notes": VIEW_GATE_NOTES,
        "unit_text_credits": UNIT_TEXT_CREDITS,
        "analysis_states": ANALYSIS_STATE_LABELS,
        "answer_order": ANSWER_ORDER_WORDS,
    }
)

#: What the pause says about a selected analysis, by the state of its
#: **Precondition**. ``{name}`` stands for the framework. A satisfied
#: precondition gets no note.
GATE_NOTES: Mapping[PreconditionResult, str | None] = MappingProxyType(
    {
        "satisfied": None,
        "refuted": (
            "The system model rules out the {name} analysis, so it will not run"
            " and none of its questions are asked."
        ),
        "undecidable": (
            "The {name} analysis runs only once the system model shows that it"
            " applies. Any question that decides this comes first; its other"
            " questions follow once an answer settles it. If no question decides"
            " it, submit more about the system."
        ),
    }
)

#: Why the pause's list is empty, as the page says it. ``{held_back}`` stands
#: for the count of questions the limit holds back, with its noun and verb.
EMPTY_LIST_REASONS: Mapping[EmptyListReason, str] = MappingProxyType(
    {
        "budget-exhausted": (
            "The question limit is reached, so {held_back} not in the list."
        ),
        "below-floor": "No recommended question is left.",
        "skipped": "You skipped every question that is left.",
        "nothing-left": "No question is left to ask.",
    }
)

#: A line of the progress panel that the page chooses: the count of complete
#: stages, and the time on one step.
ProgressPanelLine = Literal["stages-complete", "still-working"]

#: The words of each line of the progress panel that the page chooses.
#: ``{complete}`` and ``{count}`` stand for the complete stages and the stages
#: of a run, and ``{clock}`` for the minutes and seconds on the step.
PROGRESS_PANEL_WORDS: Mapping[ProgressPanelLine, str] = MappingProxyType(
    {
        "stages-complete": "{complete} of {count} stages complete",
        "still-working": (
            "Still working on this step · {clock}. Some steps take a few minutes."
        ),
    }
)

#: The keys of the ``form_words`` island, as the form scripts read them.
FormTable = Literal[
    "page_status", "gate_notes", "empty_list", "progress_panel", "framework_names"
]

#: Every table the form page reads, by its key in the ``form_words`` island.
FORM_WORDS: Mapping[FormTable, Mapping[Any, object]] = MappingProxyType(
    {
        "page_status": PAGE_STATUS_LABELS,
        "gate_notes": GATE_NOTES,
        "empty_list": EMPTY_LIST_REASONS,
        "progress_panel": PROGRESS_PANEL_WORDS,
        "framework_names": FRAMEWORK_DISPLAY_NAMES,
    }
)


def island_tables(words: Mapping[Any, Mapping[Any, object]]) -> dict[str, dict]:
    """The tables of one island in the form that ``script_json`` takes."""
    return {name: dict(table) for name, table in words.items()}
