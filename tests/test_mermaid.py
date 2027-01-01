"""The System Model as Mermaid text, and the report page's link to it."""

from __future__ import annotations

import json
import re

import pytest

from katra.brand import DEFAULT_BRAND
from katra.diagrams import read_diagram
from katra.graph_api import RecordGraph
from katra.jobs import NO_ADDITIONS
from katra.mermaid import model_mermaid, styled_mermaid
from katra.mermaid_labels import UNKNOWN_DETAIL
from katra.readings import DfdEnd, TypedDfd, reading_mermaid
from katra.system_model import UNKNOWN, SystemModel
from tests.factories import (
    dfd_element,
    dfd_flow,
    report_state,
    sample_report,
    sample_threat,
    valid_model,
)
from tests.test_report_page import run_report_page, two_findings
from webapp.report_page import render_report

HOSTILE = (
    'end"]; click n0 call alert(1)\n<img src=x onerror=alert(1)> `x` a|b #quot; &'
    " %%{init: {'theme': 'dark'}}%%"
)


def test_each_zone_is_a_subgraph_and_each_kind_its_shape():
    assert model_mermaid(RecordGraph.of_projected(valid_model(), None)) == (
        "flowchart LR\n"
        "    %% Shapes: id[name] is an external entity, id(name) a process,"
        " id[(name)] a data store.\n"
        '    subgraph z0["Trust zone: Internet"]\n'
        '        n0["Customer"]\n'
        "    end\n"
        '    subgraph z1["Trust zone: Internal Network"]\n'
        '        n1("Web App")\n'
        '        n2[("Orders DB")]\n'
        "    end\n"
        '    n0 -->|"Login (HTTPS)"| n1\n'
        "    linkStyle 0 stroke:#c0392b,stroke-width:2px\n"
        '    n1 -->|"Store Order (Postgres wire protocol)"| n2\n'
    )


def test_an_unplaced_element_sits_outside_every_zone_and_its_flow_may_cross():
    model = valid_model().model_copy(deep=True)
    model.data_stores[0].trust_zone = UNKNOWN
    text = model_mermaid(RecordGraph.of_projected(model, None))
    assert '\n    n2[("Orders DB")]\n' in text
    assert "    linkStyle 1 stroke-dasharray:3 3\n" in text


def test_a_flow_with_no_stated_protocol_shows_its_name_alone():
    model = valid_model().model_copy(deep=True)
    model.data_flows[0].protocol = UNKNOWN
    assert '    n0 -->|"Login"| n1\n' in model_mermaid(
        RecordGraph.of_projected(model, None)
    )


def test_a_model_with_no_element_writes_nothing():
    assert model_mermaid(RecordGraph.of_projected(SystemModel(), None)) == ""


def test_a_submitted_name_stays_inside_its_label():
    """A name reaches Mermaid only as a quoted label on one line, with each
    character Mermaid or HTML reads as syntax written as an entity code."""
    model = valid_model().model_copy(deep=True)
    model.external_entities[0].name = HOSTILE
    model.trust_boundaries[0].name = HOSTILE
    model.data_flows[0].name = HOSTILE
    text = model_mermaid(RecordGraph.of_projected(model, None))
    labels = re.findall(r'"([^"]*)"', text)
    hostile = [label for label in labels if "end#34;" in label]
    assert len(hostile) == 3
    for label in hostile:
        assert not set(label) & set("<>`|&%"), label
        assert "#35;quot;" in label
    assert len(text.splitlines()) == len(
        model_mermaid(RecordGraph.of_projected(valid_model(), None)).splitlines()
    )


def test_the_report_page_carries_the_mermaid_text():
    report = sample_report([sample_threat()])
    (carried,) = re.findall(
        r'id="mermaid"[^>]*>(.*?)</script>',
        render_report(
            report,
            report_state(report),
            previous=None,
            parent=None,
            controls=(),
            recent_login=None,
            runnable=(),
            brand=DEFAULT_BRAND,
            adds=None,
            additions=NO_ADDITIONS,
        ).html,
    )
    assert json.loads(carried) == styled_mermaid(
        RecordGraph.of_projected(report.system_model, report.assertion_catalog)
    )


def test_the_diagram_links_to_its_mermaid_text():
    drawn = run_report_page(two_findings(), "?view=about")["model-diagram"]
    assert "Download as Mermaid" in drawn


def a_reading():
    """A confirmed reading with each shape, each direction and an unplaced
    element."""

    return TypedDfd.model_validate(
        {
            "trust_boundaries": [
                {"name": "Internet", "name_stated": True, "origin": "read"},
                {"name": "Empty", "name_stated": True, "origin": "added"},
                {"name": "Core", "name_stated": True, "origin": "read"},
            ],
            "elements": [
                dfd_element("Shopper", "external_entity", "Internet"),
                dfd_element("API", "process", "Core", technology="Go"),
                dfd_element("Orders", "data_store", "Core", technology="unknown"),
                dfd_element("WAF box", "unknown", None),
            ],
            "data_flows": [
                dfd_flow("Shopper", "API", "order", "HTTPS"),
                dfd_flow("API", "Orders", "rows", "unknown", direction="two_ways"),
                dfd_flow("WAF box", "API", "", direction="none"),
            ],
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    )


def test_a_reading_is_written_with_the_one_convention():
    assert reading_mermaid(a_reading()) == (
        "flowchart LR\n"
        "    %% Shapes: id[name] is an external entity, id(name) a process,"
        " id[(name)] a data store. id{{name}} has no stated type.\n"
        '    subgraph z0["Trust zone: Internet"]\n'
        '        n0["Shopper"]\n'
        "    end\n"
        '    subgraph z2["Trust zone: Core"]\n'
        '        n1("API (Go)")\n'
        '        n2[("Orders")]\n'
        "    end\n"
        '    n3{{"WAF box"}}\n'
        '    n0 -->|"order (HTTPS)"| n1\n'
        '    n1 <-->|"rows"| n2\n'
        "    n3 --- n1\n"
    )


def test_each_diagram_leaves_out_the_unknown_sentinel_of_the_model():
    """:data:`~katra.mermaid_labels.UNKNOWN_DETAIL` is the ``unknown`` sentinel
    of the System Model, so a model diagram and a reading diagram leave out the
    same details."""
    assert UNKNOWN_DETAIL == UNKNOWN


def test_a_reading_with_an_open_end_has_no_text():
    reading = a_reading()
    open_flow = reading.data_flows[0].model_copy(
        update={"destination": DfdEnd(kind="trust_boundary", name="Core")}
    )
    reading = reading.model_copy(
        update={"data_flows": (open_flow, *reading.data_flows[1:])}
    )
    with pytest.raises(ValueError, match="trust boundary"):
        reading_mermaid(reading)


def test_a_reading_name_stays_inside_its_label():
    reading = a_reading()
    hostile = reading.elements[3].model_copy(update={"name": HOSTILE})
    flows = [
        flow.model_copy(
            update={"source": flow.source.model_copy(update={"name": HOSTILE})}
        )
        if flow.source.name == "WAF box"
        else flow
        for flow in reading.data_flows
    ]
    reading = reading.model_copy(
        update={
            "elements": (*reading.elements[:3], hostile),
            "data_flows": tuple(flows),
        }
    )
    line = next(
        each for each in reading_mermaid(reading).splitlines() if "n3{{" in each
    )
    assert line.startswith('    n3{{"end#34;]; click n0 call alert(1) #60;img')
    assert line.endswith('"}}')
    assert "\n" not in line and "<" not in line


def test_mermaids_parser_reads_each_shape_and_direction_of_a_reading():
    reading = read_diagram(reading_mermaid(a_reading()))
    assert [edges.arrow for edges in reading.edges] == ["forward", "both", "none"]
    assert [reading.name(at) for at, part in enumerate(reading.parts)][2:] == [
        "Shopper",
        "API (Go)",
        "Orders",
        "WAF box",
    ]
