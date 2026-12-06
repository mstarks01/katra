"""The typed DFD of a Reading: the model's output schema, the flatten and the
edge-end rules (ADR 0162)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from katra.readings import (
    MAX_READ_ITEMS,
    DfdEnd,
    ImageRead,
    TypedDfd,
    flatten,
    require_confirmable,
)
from katra.system_model import DataFlow, ExternalEntity, Process
from katra.validation import MAX_ELEMENTS


def node(name, group=None, type="process", technology="", stated=True):
    return {
        "name": name,
        "technology": technology,
        "type": type,
        "group": group,
        "name_stated": stated,
    }


def group(name, kind="trust_zone", parent=None, stated=True):
    return {"name": name, "kind": kind, "parent": parent, "name_stated": stated}


def edge(source, target, direction="one_way", data="orders", protocol=""):
    def end(name):
        kind, _, rest = name.partition(":")
        return {"kind": kind, "name": rest}

    return {
        "source": end(source),
        "target": end(target),
        "direction": direction,
        "data": data,
        "protocol": protocol,
    }


def read(nodes=(), groups=(), edges=()):
    return ImageRead.model_validate(
        {"outcome": "dfd", "nodes": nodes, "groups": groups, "edges": edges}
    )


def ends(dfd: TypedDfd) -> list[tuple[DfdEnd, DfdEnd]]:
    return [(flow.source, flow.destination) for flow in dfd.data_flows]


def element_end(name):
    return DfdEnd(kind="element", name=name)


class TestTheOutputSchema:
    def test_no_dfd_states_a_reason_and_holds_no_item(self):
        refused = ImageRead.model_validate(
            {"outcome": "no_dfd", "reason": "other_diagram", "note": "a Gantt chart"}
        )
        assert refused.reason == "other_diagram"
        with pytest.raises(ValidationError, match="reason"):
            ImageRead.model_validate({"outcome": "no_dfd"})
        with pytest.raises(ValidationError, match="no node"):
            ImageRead.model_validate(
                {"outcome": "no_dfd", "reason": "unreadable", "nodes": [node("A")]}
            )

    def test_the_reason_other_requires_the_note(self):
        with pytest.raises(ValidationError, match="note"):
            ImageRead.model_validate({"outcome": "no_dfd", "reason": "other"})

    def test_a_dfd_states_no_reason(self):
        with pytest.raises(ValidationError, match="reason"):
            ImageRead.model_validate({"outcome": "dfd", "reason": "unreadable"})

    @pytest.mark.parametrize(
        ("nodes", "groups", "edges", "words"),
        [
            ([node("A"), node("A")], [], [], "node name"),
            ([], [group("Z"), group("Z")], [], "group name"),
            ([node("A", group="Z")], [], [], "names no group"),
            ([], [group("Z", parent="Y")], [], "names no group"),
            ([], [group("Y", parent="Z"), group("Z", parent="Y")], [], "cycle"),
            ([node("A")], [], [edge("node:A", "node:B")], "names no node"),
            ([node("A")], [], [edge("node:A", "group:Z")], "names no group"),
        ],
    )
    def test_each_reference_names_one_item(self, nodes, groups, edges, words):
        with pytest.raises(ValidationError, match=words):
            read(nodes, groups, edges)

    def test_the_limits_are_the_system_models(self):
        def bound(model, field):
            return next(
                each.max_length
                for each in model.model_fields[field].metadata
                if hasattr(each, "max_length")
            )

        long = "x" * (bound(ExternalEntity, "name") + 1)
        with pytest.raises(ValidationError):
            read([node(long)])
        with pytest.raises(ValidationError):
            read([node("A", technology="x" * (bound(Process, "technology") + 1))])
        too_much = edge(
            "node:A", "node:A", data="x" * (bound(DataFlow, "data_description") + 1)
        )
        with pytest.raises(ValidationError):
            read([node("A")], [], [too_much])
        assert MAX_READ_ITEMS == MAX_ELEMENTS

    def test_a_read_holds_no_more_items_than_a_system_model(self):
        nodes = [node(f"N{at}") for at in range(MAX_READ_ITEMS + 1)]
        with pytest.raises(ValidationError):
            read(nodes)


class TestTheFlatten:
    def test_each_node_takes_its_nearest_trust_zone_and_a_plain_group_goes(self):
        dfd = flatten(
            read(
                [node("Web", group="Pods"), node("Laptop")],
                [
                    group("Cloud"),
                    group("VPC", parent="Cloud"),
                    group("Pods", kind="group", parent="VPC"),
                ],
            )
        )
        assert [b.name for b in dfd.trust_boundaries] == ["Cloud", "VPC"]
        assert [(e.name, e.trust_boundary) for e in dfd.elements] == [
            ("Web", "VPC"),
            ("Laptop", None),
        ]

    def test_each_item_records_that_it_was_read(self):
        dfd = flatten(read([node("A", group="Z")], [group("Z")]))
        assert {e.origin for e in (*dfd.elements, *dfd.trust_boundaries)} == {"read"}

    def test_a_node_in_a_plain_group_alone_is_unplaced(self):
        dfd = flatten(read([node("A", group="G")], [group("G", kind="group")]))
        assert dfd.trust_boundaries == ()
        assert dfd.elements[0].trust_boundary is None

    def test_an_end_at_a_plain_group_moves_to_its_trust_zone(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z")],
                [group("Z"), group("G", kind="group", parent="Z")],
                [edge("node:User", "group:G")],
            )
        )
        assert ends(dfd) == [(element_end("User"), element_end("API"))]

    def test_a_name_and_a_type_carry_over(self):
        dfd = flatten(read([node("A", type="unknown", technology="Go", stated=False)]))
        element = dfd.elements[0]
        assert (element.type, element.technology, element.name_stated) == (
            "unknown",
            "Go",
            False,
        )


class TestTheEdgeEnds:
    def test_an_end_at_a_zone_with_one_element_points_at_it(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        assert ends(dfd) == [(element_end("User"), element_end("API"))]

    def test_an_end_at_an_empty_zone_adds_an_unknown_element_named_after_it(self):
        dfd = flatten(
            read(
                [node("API")],
                [group("Partner", stated=False)],
                [edge("node:API", "group:Partner"), edge("group:Partner", "node:API")],
            )
        )
        added = dfd.elements[-1]
        assert (added.name, added.type, added.trust_boundary) == (
            "Partner",
            "unknown",
            "Partner",
        )
        assert (added.origin, added.name_stated) == ("read", False)
        assert len(dfd.elements) == 2
        assert ends(dfd) == [
            (element_end("API"), element_end("Partner")),
            (element_end("Partner"), element_end("API")),
        ]

    def test_an_end_at_a_zone_with_two_elements_stays_for_the_analyst(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z"), node("DB", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        assert ends(dfd) == [
            (element_end("User"), DfdEnd(kind="trust_boundary", name="Z"))
        ]
        assert dfd.open_ends() == 1

    def test_an_empty_zone_whose_name_an_element_holds_stays_for_the_analyst(self):
        dfd = flatten(
            read(
                [node("Partner")],
                [group("Partner")],
                [edge("node:Partner", "group:Partner")],
            )
        )
        assert dfd.open_ends() == 1

    def test_an_end_at_a_plain_group_with_no_zone_ends_at_its_one_node(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="G")],
                [group("G", kind="group")],
                [edge("node:User", "group:G")],
            )
        )
        assert ends(dfd) == [(element_end("User"), element_end("API"))]

    def test_an_end_at_a_plain_group_with_no_zone_and_two_nodes_adds_one(self):
        dfd = flatten(
            read(
                [node("User"), node("A", group="G"), node("B", group="G")],
                [group("G", kind="group")],
                [edge("node:User", "group:G")],
            )
        )
        assert (dfd.elements[-1].name, dfd.elements[-1].trust_boundary) == ("G", None)
        assert ends(dfd) == [(element_end("User"), element_end("G"))]

    def test_each_end_at_one_plain_group_points_at_one_added_element(self):
        dfd = flatten(
            read(
                [node("User"), node("A", group="G"), node("B", group="G")],
                [group("G", kind="group")],
                [edge("node:User", "group:G"), edge("group:G", "node:User")],
            )
        )
        assert [e.name for e in dfd.elements] == ["User", "A", "B", "G"]
        assert ends(dfd) == [
            (element_end("User"), element_end("G")),
            (element_end("G"), element_end("User")),
        ]


class TestTheConfirm:
    def test_confirm_is_refused_while_an_end_is_a_trust_boundary(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z"), node("DB", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        with pytest.raises(ValueError, match="trust boundary"):
            require_confirmable(dfd)

    def test_a_reading_whose_ends_are_elements_confirms(self):
        dfd = flatten(read([node("A"), node("B")], [], [edge("node:A", "node:B")]))
        assert require_confirmable(dfd) is dfd

    def test_a_flat_reading_refuses_a_reference_to_nothing(self):
        with pytest.raises(ValidationError, match="names no element"):
            TypedDfd.model_validate(
                {
                    "trust_boundaries": [],
                    "elements": [],
                    "data_flows": [
                        {
                            "source": {"kind": "element", "name": "A"},
                            "destination": {"kind": "element", "name": "A"},
                            "direction": "none",
                            "data": "",
                            "protocol": "",
                            "origin": "added",
                        }
                    ],
                }
            )


def test_a_read_at_the_limits_flattens_into_a_bounded_reading():
    """150 nested plain groups, 150 nodes in the innermost one and 150 edges
    at the outermost group: the longest walks of the flatten."""
    groups = [group("G0", kind="group")] + [
        group(f"G{at}", kind="group", parent=f"G{at - 1}")
        for at in range(1, MAX_READ_ITEMS)
    ]
    nodes = [
        node(f"N{at}", group=f"G{MAX_READ_ITEMS - 1}") for at in range(MAX_READ_ITEMS)
    ]
    edges = [edge(f"node:N{at}", "group:G0") for at in range(MAX_READ_ITEMS)]
    dfd = flatten(read(nodes, groups, edges))
    assert len(dfd.elements) == MAX_READ_ITEMS + 1
    assert {flow.destination.name for flow in dfd.data_flows} == {"G0"}


class TestNoEmoji:
    """Each name and text of a reading holds no emoji, as each other stored
    Source does (#2600)."""

    def test_the_flatten_removes_each_emoji_from_the_read(self):
        dfd = flatten(
            read(
                [node("\U0001f512 Vault", group="Core \U0001f3e0")],
                [group("Core \U0001f3e0")],
                [
                    edge(
                        "node:\U0001f512 Vault",
                        "node:\U0001f512 Vault",
                        data="keys \U0001f511",
                    )
                ],
            )
        )
        assert dfd.elements[0].name == "Vault"
        assert dfd.elements[0].trust_boundary == "Core"
        assert dfd.data_flows[0].data == "keys"

    def test_a_name_of_only_emoji_fails_the_flatten(self):
        with pytest.raises(ValidationError):
            flatten(read([node("\U0001f512")]))

    def test_two_names_that_differ_only_in_emoji_fail_the_flatten(self):
        with pytest.raises(ValidationError, match="unique"):
            flatten(read([node("\U0001f512 Vault"), node("\U0001f511 Vault")]))

    def test_a_reading_refuses_an_emoji(self):
        with pytest.raises(ValidationError, match="emoji"):
            TypedDfd.model_validate(
                {
                    "trust_boundaries": [],
                    "elements": [
                        {
                            "name": "Vault \U0001f512",
                            "technology": "",
                            "type": "data_store",
                            "trust_boundary": None,
                            "name_stated": True,
                            "origin": "added",
                        }
                    ],
                    "data_flows": [],
                }
            )
