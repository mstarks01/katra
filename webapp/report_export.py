"""A report of the web app as one Markdown file (#2157), and its findings as
one CSV file.

The Markdown file holds each framework's findings with the Sources each rests
on and the questions that its lane agent says it answers, the findings a
Control row covers, the findings it ruled out, the marks on the system model
and the report's Controls section. It names each framework by its display name.
Each value a submitter, an owner or a model wrote is escaped, so it forms no
Markdown markup, no HTML, no Markdown link and no GFM autolink. A viewer that
links any bare domain name can still link one.

The CSV file holds one row for each finding of each framework, the findings a
Control row covers and the findings it ruled out too. It names each framework
by its registry name. A cell that a spreadsheet can read as a formula starts
with an apostrophe, so the spreadsheet shows it as text.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from katra import Report
from katra.characters import visible
from katra.claims import (
    REJECTION_MEANINGS,
    VERDICT_LABELS,
    Claim,
    Mitigation,
    Severity,
    Verdict,
)
from katra.frameworks import framework_display_name, lane_of
from katra.graph_api import SystemGraph
from katra.job_controls import (
    MITIGATION_HEADING,
    SectionEntry,
    mitigating_controls,
    section_summary,
)
from katra.open_facts import element_names
from katra.report_marks import (
    ADDED_BY_ANALYST,
    ANSWERED_HEADING,
    ANSWERED_NOTE,
    AnsweredLead,
    answered_leads,
    dropped_candidate_lines,
    first_claims,
    open_elsewhere,
    refused_count_line,
    rest_only_lines,
    sources_by_claim,
    sources_line,
    unbased_attribute_line,
    unbased_line,
    unverified_by_claim,
)

#: The characters that start Markdown markup or an HTML tag inline.
_MARKUP = re.compile(r"([\\`*_\[\]<>#|!~&])")

#: The character that lets a viewer make an autolink of a URL, a ``www.``
#: name or an email address: the colon before ``//``, the dot after ``www``
#: and the ``@``.
_AUTOLINK = re.compile(r"(?i):(?=//)|(?<=www)\.|@")


def _text(value: str) -> str:
    """``value`` on one line in its visible form
    (:func:`~katra.characters.visible`), with each character that starts
    markup or an autolink escaped."""
    escaped = _MARKUP.sub(r"\\\1", " ".join(visible(value).split()))
    return _AUTOLINK.sub(lambda found: "\\" + found.group(0), escaped)


def _rejection_clause(verdict: Verdict) -> str:
    """Why the critic rejected the draft, or nothing where a report read back
    names no step."""
    step = verdict.rejected_because
    return "" if step is None else f", because {REJECTION_MEANINGS[step]}"


def _answered_lines(
    claim_id: str,
    leads: Sequence[AnsweredLead],
    dropped: Sequence[str],
    names: Mapping[str, str],
    first: Mapping[AnsweredLead, str],
) -> list[str]:
    """The questions that a finding answers, as the agent stated them, with what
    each leaves open, and the ones that the service dropped.

    ``first`` is the finding that shows the comparisons of each lead
    (:func:`~katra.report_marks.first_claims`).
    """
    lines = [f"  - {ANSWERED_HEADING}. {ANSWERED_NOTE}"] if leads else []
    for lead in leads:
        about = ", ".join(_text(names.get(one, one)) for one in lead.element_ids)
        lines.append(f"    - {_text(lead.question)} ({about})")
        lines += [f"      - {_text(line)}" for line in (lead.scopes,) if line]
        if first[lead] != claim_id and lead.comparisons:
            lines.append(f"      - {_text(open_elsewhere(first[lead]))}.")
            continue
        for each in lead.comparisons:
            lines.append(f"      - {_text(each.reason)}:")
            lines += [f"        - {_text(fact)}" for fact in each.facts]
        lines += [f"      - {_text(line)}." for line in (lead.left_out,) if line]
    return lines + [f"  - {_text(line)}" for line in dropped]


def _findings(
    report: Report, graph: SystemGraph, section: Sequence[SectionEntry]
) -> list[str]:
    lines: list[str] = []
    names = element_names(graph)
    for block in report.analyses:
        sources = sources_by_claim(block, graph)
        refused = unverified_by_claim(block)
        answered = answered_leads(block, graph)
        dropped = dropped_candidate_lines(block)
        first = first_claims(answered)
        questions = {
            claim.id: _answered_lines(
                claim.id,
                answered.get(claim.id, []),
                dropped.get(claim.id, []),
                names,
                first,
            )
            for claim in block.all_claims()
        }
        lines += [
            "",
            (
                f"## {_text(framework_display_name(block.framework))}"
                f" {_text(block.framework_version)}"
            ),
        ]
        lines += ["", "### Findings", ""]
        for claim in block.claims:
            lines.append(
                f"- **{_text(claim.id)}** {_text(claim.title)}"
                f" ({VERDICT_LABELS[claim.verdict.status]})."
                f" {_text(claim.description)}"
            )
            lines.append(f"  - {_text(sources_line(sources[claim.id]))}")
            lines += [f"  - {_text(line)}" for line in refused.get(claim.id, [])]
            lines += questions[claim.id]
        if not block.claims:
            lines.append("No finding.")
        if block.unverified_grounds:
            lines += ["", f"{refused_count_line(len(block.unverified_grounds))}."]
        rest = rest_only_lines(block.claims, list(sources.values()))
        if rest:
            lines += ["", *(f"- {_text(line)}." for line in rest)]
        if block.mitigated_claims:
            covering = mitigating_controls(block, section)
            lines += ["", f"### {MITIGATION_HEADING}", ""]
            for claim in block.mitigated_claims:
                lines.append(
                    f"- **{_text(claim.id)}** {_text(claim.title)}"
                    f" ({VERDICT_LABELS[claim.verdict.status]})."
                    f" {_text(claim.description)}"
                )
                lines += [f"  - Control: {_text(row)}" for row in covering[claim.id]]
                lines.append(f"  - {_text(sources_line(sources[claim.id]))}")
                lines += [f"  - {_text(line)}" for line in refused.get(claim.id, [])]
                lines += questions[claim.id]
        if block.rejected_claims:
            lines += ["", "### Ruled out", ""]
            for claim in block.rejected_claims:
                lines.append(
                    f"- **{_text(claim.id)}** {_text(claim.title)}: rejected"
                    f"{_rejection_clause(claim.verdict)}."
                    f" {_text(claim.verdict.reason)}"
                )
                lines.append(f"  - {_text(sources_line(sources[claim.id]))}")
                lines += [f"  - {_text(line)}" for line in refused.get(claim.id, [])]
                lines += questions[claim.id]
    return lines


def _model_marks(report: Report, graph: SystemGraph) -> list[str]:
    """Each stated control, technology or protocol that no word of its cited
    Source echoes, under the element and the attribute it names, and each
    element and data flow that the analyst added to a confirmed reading."""
    marks = [(flag, unbased_line(flag)) for flag in report.unbased_controls or ()] + [
        (flag, unbased_attribute_line(flag)) for flag in report.unbased_attributes or ()
    ]
    if not marks and not report.analyst_added:
        return []
    names = element_names(graph)
    return [
        "",
        "## Marks on the system model",
        "",
        *(
            f"- {_text(names.get(flag.element_id, flag.element_id))},"
            f" {_text(flag.attribute)}: {_text(flag.value)}."
            f" {_text(line)}"
            for flag, line in marks
        ),
        *(
            f"- {_text(names.get(element_id, element_id))}. {ADDED_BY_ANALYST}."
            for element_id in report.analyst_added
        ),
    ]


def controls_markdown(section: Sequence[SectionEntry]) -> list[str]:
    """The Controls section as Markdown lines."""
    lines = ["", "## Controls", ""]
    if not section:
        return [*lines, "This analysis applied no Control."]
    lines += [f"- {stage}: {line}" for stage, line in section_summary(section)]
    lines.append("")
    for entry in section:
        lines.append(f"### {_text(entry.name)}")
        lines.append("")
        phrase = _text(entry.scope_phrase)
        if entry.state == "applied":
            reached = ", ".join(_text(element.name) for element in entry.elements)
            lines.append(
                f"Protects {phrase}: {entry.meaning}"
                + (f", applied to {reached}." if reached else ".")
            )
        else:
            lines.append(
                f"Protects {phrase}: {entry.state_text}, because {entry.meaning}."
            )
        for fact in entry.facts:
            stated = (
                f" (the description states “{_text(fact.stated)}”)"
                if fact.stated
                else ""
            )
            lines.append(
                f"- Fact: {_text(fact.label)}: {_text(fact.value)} — {fact.meaning}{stated}"
            )
        for row in entry.rows:
            label = f" · {_text(row.label)}" if row.label else ""
            lines.append(f"- Row: {_text(row.title)}{label} — {_text(row.meaning)}")
            lines += [f"  - Finding: {_text(claim)}" for claim in row.findings]
        lines.append("")
    return lines


def report_markdown(name: str, report: Report, section: Sequence[SectionEntry]) -> str:
    """The report named ``name`` as one Markdown file."""
    graph = report.graph()
    lines = [
        f"# {_text(name)}",
        "",
        f"Generated {report.job.completed_at.isoformat()}. {_text(report.disclaimer)}",
        *_findings(report, graph, section),
        *_model_marks(report, graph),
        *controls_markdown(section),
    ]
    return "\n".join(lines).rstrip() + "\n"


#: The CSV file's columns, in order.
CSV_COLUMNS = (
    "framework",
    "id",
    "title",
    "status",
    "severity",
    "category",
    "affected elements",
    "description",
    "mitigation",
    "controls",
    "based on",
    "quotes removed",
)

#: Each place in a value where a spreadsheet can start a formula (OWASP, CSV
#: injection): a formula character at the start, or after a ``;``, a tab or a
#: line break. A spreadsheet that splits on ``;`` or on a tab starts a cell
#: there, and it does not read the quotes around a cell that starts after a
#: comma, so a line break in the value starts a row. A tab, a CR or an LF at
#: the start counts too. The full-width forms count because a spreadsheet
#: reads them as the ASCII characters. Quote marks and white space before the
#: formula character do not hide it: the writer doubles each quote mark, a
#: spreadsheet reads a doubled pair at the start of a cell as an empty quote,
#: and a spreadsheet can drop white space at the start of a cell, U+00A0 and
#: U+3000 too. The apostrophe goes before that white space.
_FORMULA_START = re.compile(
    r"^(?=[\t\r\n])|(?:^|(?<=[;\t\r\n]))(?=(?:[^\S\t\r\n]|\")*[=+\-@＝＋－＠])"
)


def _level(severity: Severity) -> str:
    # The type allows None, but the validator of a Severity always sets the
    # level. The page reads the same field with no fallback.
    return severity.level or ""


def _summaries(mitigations: Sequence[Mitigation]) -> str:
    return " | ".join(mitigation.summary for mitigation in mitigations)


#: A judgement field of a record that the CSV export reads into a cell.
JudgementField = Literal["severity", "mitigations"]

#: The CSV columns that read a judgement field a record may declare, keyed by
#: the field and never by a framework. A record that does not declare the
#: field leaves its cell empty.
#: ``test_the_judgement_cells_name_each_judgement_field_of_each_record`` holds
#: the keys to the judgement fields of each package's record, and
#: ``test_the_report_page_reads_the_judgement_cells_the_csv_writes`` holds the
#: report page's readers to these cells.
JUDGEMENT_CELLS: Mapping[JudgementField, Callable[[Any], str]] = MappingProxyType(
    {"severity": _level, "mitigations": _summaries}
)


def judgement_cells(claim: Claim) -> dict[JudgementField, str]:
    """The cell of each judgement field for ``claim``, empty where its record
    does not declare the field."""
    declared = type(claim).model_fields
    return {
        field: read(getattr(claim, field)) if field in declared else ""
        for field, read in JUDGEMENT_CELLS.items()
    }


def _cell(value: str) -> str:
    """``value`` in its visible form (:func:`~katra.characters.visible`),
    as a spreadsheet shows it as text, never as a formula."""
    return _FORMULA_START.sub("'", visible(value))


def report_csv(report: Report, section: Sequence[SectionEntry]) -> str:
    """The findings of ``report`` as one CSV file, with a row for each.

    The category is the claim's lane, as :func:`lane_of` reads it. The
    severity and the mitigation come from :func:`judgement_cells`. The
    controls cell names each Control row that covers the finding
    (:func:`~katra.job_controls.mitigating_controls`), and it is empty for a
    finding no row covers.
    """
    graph = report.graph()
    names = element_names(graph)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for block in report.analyses:
        sources = sources_by_claim(block, graph)
        refused = unverified_by_claim(block)
        covering = mitigating_controls(block, section)
        for claim in block.all_claims():
            judged = judgement_cells(claim)
            cells = (
                block.framework,
                claim.id,
                claim.title,
                claim.verdict.status,
                judged["severity"],
                str(lane_of(claim) or ""),
                " | ".join(
                    names.get(element, element)
                    for element in claim.affected_element_ids
                ),
                claim.description,
                judged["mitigations"],
                " | ".join(covering.get(claim.id, [])),
                sources_line(sources[claim.id]),
                " | ".join(refused.get(claim.id, [])),
            )
            writer.writerow([_cell(value) for value in cells])
    return out.getvalue()
