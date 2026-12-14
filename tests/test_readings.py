"""The typed DFD of a Reading: the model's output schema, the flatten and the
edge-end rules (ADR 0162)."""

from __future__ import annotations

import re
from typing import get_args

import pytest
from pydantic import ValidationError

from katra.model_size import MAX_ELEMENTS
from katra.readings import (
    GROUP_RULES,
    MAX_READ_ITEMS,
    DfdEnd,
    EndMark,
    GroupKind,
    ImageRead,
    NotConfirmable,
    OpenGroup,
    ReadingRow,
    TypedDfd,
    confirmed,
    flatten,
    require_confirmable,
)
from katra.system_model import DataFlow, ExternalEntity, Process
from tests.factories import reading_row, valid_reading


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

    def test_a_line_to_an_empty_network_ends_at_an_external_entity_in_it(self):
        """The instruction reads a cloud such as the Internet as a ``network``
        group, also where it holds no item. A line to the empty network ends
        at the element that the flatten makes in it, and code types that
        element as an external entity."""
        dfd = flatten(
            read(
                [node("Router")],
                [group("Internet", kind="network")],
                [edge("group:Internet", "node:Router", direction="two_ways")],
            )
        )
        assert [b.name for b in dfd.trust_boundaries] == ["Internet"]
        assert [(e.name, e.type, e.trust_boundary) for e in dfd.elements] == [
            ("Router", "process", None),
            ("Internet", "external_entity", "Internet"),
        ]
        assert dfd.added_elements == ("Internet",)
        assert ends(dfd) == [(element_end("Internet"), element_end("Router"))]

    def test_a_network_is_a_trust_boundary_as_a_trust_zone_is(self):
        """A node takes its nearest ``network`` group, and a line to a plain
        group inside a network moves to the network."""
        dfd = flatten(
            read(
                [node("User"), node("Partner API", group="Hosts")],
                [
                    group("WAN", kind="network"),
                    group("Hosts", kind="group", parent="WAN"),
                ],
                [edge("node:User", "group:Hosts")],
            )
        )
        assert [b.name for b in dfd.trust_boundaries] == ["WAN"]
        assert dfd.elements[1].trust_boundary == "WAN"
        assert dfd.end_marks[0].drawn_kind == "trust_boundary"
        assert ends(dfd) == [(element_end("User"), element_end("Partner API"))]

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

    def test_each_group_kind_has_one_rule(self):
        assert set(GROUP_RULES) == set(get_args(GroupKind))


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

    def test_an_end_at_an_empty_plain_group_adds_one_unknown_element(self):
        dfd = flatten(
            read(
                [node("User")],
                [group("G", kind="group")],
                [edge("node:User", "group:G"), edge("group:G", "node:User")],
            )
        )
        added = dfd.elements[-1]
        assert (added.name, added.type, added.trust_boundary) == ("G", "unknown", None)
        assert ends(dfd) == [
            (element_end("User"), element_end("G")),
            (element_end("G"), element_end("User")),
        ]

    def test_an_end_at_a_plain_group_with_two_elements_stays_for_the_analyst(self):
        dfd = flatten(
            read(
                [node("User"), node("A", group="G"), node("B", group="G")],
                [group("G", kind="group")],
                [edge("node:User", "group:G")],
            )
        )
        assert [e.name for e in dfd.elements] == ["User", "A", "B"]
        assert ends(dfd) == [(element_end("User"), DfdEnd(kind="group", name="G"))]
        assert dfd.open_ends() == 1

    def test_an_empty_plain_group_whose_name_an_element_holds_stays_open(self):
        dfd = flatten(
            read(
                [node("G")],
                [group("G", kind="group")],
                [edge("node:G", "group:G")],
            )
        )
        assert dfd.open_ends() == 1


class TestTheMarksOfTheRules:
    """The draft marks each end that the edge-end rules pointed or left open,
    and each element that they added, for the review page (story 11)."""

    def test_each_pointed_end_is_marked_with_what_the_image_drew(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        assert dfd.end_marks == (
            EndMark(
                flow=0,
                end="destination",
                drawn_kind="trust_boundary",
                drawn_at="Z",
            ),
        )
        assert (dfd.added_elements, dfd.open_groups) == ((), ())

    def test_an_open_end_is_marked_with_the_elements_it_may_point_at(self):
        dfd = flatten(
            read(
                [node("User"), node("A", group="G"), node("B", group="G")],
                [group("G", kind="group")],
                [edge("group:G", "node:User")],
            )
        )
        assert dfd.end_marks == (
            EndMark(
                flow=0,
                end="source",
                drawn_kind="group",
                drawn_at="G",
            ),
        )
        assert dfd.open_groups == (OpenGroup(name="G", members=("A", "B")),)

    def test_each_added_element_is_marked(self):
        dfd = flatten(
            read(
                [node("API")],
                [group("Partner"), group("G", kind="group")],
                [edge("node:API", "group:Partner"), edge("group:G", "node:API")],
            )
        )
        assert dfd.added_elements == ("Partner", "G")
        assert ends(dfd) == [
            (element_end("API"), element_end("Partner")),
            (element_end("G"), element_end("API")),
        ]

    def test_a_node_end_has_no_mark(self):
        dfd = flatten(read([node("A"), node("B")], [], [edge("node:A", "node:B")]))
        assert (dfd.end_marks, dfd.added_elements) == ((), ())

    def test_the_confirm_drops_the_marks(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        held = confirmed(dfd)
        assert (held.end_marks, held.added_elements, held.open_groups) == ((), (), ())
        assert held.data_flows == dfd.data_flows

    def test_a_confirmed_row_holds_no_mark(self):
        dfd = flatten(
            read(
                [node("User"), node("API", group="Z")],
                [group("Z")],
                [edge("node:User", "group:Z")],
            )
        )
        row = reading_row("alice")
        with pytest.raises(ValidationError, match="mark"):
            ReadingRow.model_validate(row.model_dump() | {"dfd": dfd.model_dump()})
        draft = reading_row("alice", state="draft")
        assert ReadingRow.model_validate(draft.model_dump() | {"dfd": dfd.model_dump()})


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

    def test_confirm_is_refused_until_the_analyst_accepts_each_added_element(self):
        """The analyst accepts, changes or deletes each element that the
        edge-end rules added; the page then drops its mark."""
        dfd = flatten(
            read(
                [node("API")],
                [group("Partner"), group("Internet", kind="network")],
                [
                    edge("node:API", "group:Partner"),
                    edge("node:API", "group:Internet"),
                ],
            )
        )
        with pytest.raises(NotConfirmable, match="Partner, Internet"):
            require_confirmable(dfd)
        accepted = dfd.model_copy(update={"added_elements": ()})
        assert require_confirmable(accepted) is accepted

    def test_a_reading_whose_ends_are_elements_confirms(self):
        dfd = flatten(read([node("A"), node("B")], [], [edge("node:A", "node:B")]))
        assert require_confirmable(dfd) is dfd

    def test_confirm_is_refused_over_the_element_limit_of_a_model(self):
        """The gate counts each element, trust boundary and data flow."""
        boundaries = [group(f"Z{at}") for at in range(MAX_ELEMENTS // 3)]
        nodes = [node(f"N{at}", group=f"Z{at}") for at in range(MAX_ELEMENTS // 3)]
        edges = [edge(f"node:N{at}", f"node:N{at}") for at in range(MAX_ELEMENTS // 3)]
        dfd = flatten(read(nodes, boundaries, edges))
        assert require_confirmable(dfd) is dfd
        more = flatten(read([*nodes, node("One more")], boundaries, edges))
        with pytest.raises(ValueError, match="delete"):
            require_confirmable(more)

    @pytest.mark.parametrize(
        ("added", "refusal"),
        [
            (
                {"name": "Web-App"},
                "'Web App' and 'Web-App' have one normalized name, 'web-app'",
            ),
            ({"name": "Web-App", "type": "data_store"}, "'Web App' and 'Web-App'"),
            ({"name": "東京"}, "'東京' holds no letter A to Z and no digit"),
        ],
    )
    def test_confirm_is_refused_for_an_element_name_with_no_distinct_normalized_name(
        self, added, refusal
    ):
        """Each element name has a normalized name (``normalize_name``), and
        no two element names have one, of one type or of two."""
        reading = valid_reading().model_dump(mode="json")
        reading["elements"].append(reading["elements"][1] | added)
        with pytest.raises(NotConfirmable, match=re.escape(refusal)):
            confirmed(TypedDfd.model_validate(reading))

    @pytest.mark.parametrize(
        ("name", "refusal"),
        [
            ("internal network", "'Internal Network' and 'internal network'"),
            ("東京", "'東京' holds no letter A to Z and no digit"),
        ],
    )
    def test_confirm_is_refused_for_a_trust_boundary_name_with_no_distinct_normalized_name(
        self, name, refusal
    ):
        reading = valid_reading().model_dump(mode="json")
        reading["trust_boundaries"].append(
            reading["trust_boundaries"][0] | {"name": name}
        )
        with pytest.raises(NotConfirmable, match=re.escape(refusal)):
            confirmed(TypedDfd.model_validate(reading))

    def test_an_element_and_a_trust_boundary_may_share_a_name(self):
        reading = valid_reading().model_dump(mode="json")
        reading["elements"].append(reading["elements"][1] | {"name": "Internet"})
        dfd = TypedDfd.model_validate(reading)
        assert confirmed(dfd) == dfd

    def test_a_stored_confirmed_reading_of_such_names_still_loads(self):
        """Only the confirm reads the rule of normalized names."""
        reading = valid_reading().model_dump(mode="json")
        reading["elements"].append(reading["elements"][1] | {"name": "東京"})
        row = reading_row("alice")
        assert ReadingRow.model_validate(row.model_dump() | {"dfd": reading})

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
                    "end_marks": [],
                    "added_elements": [],
                    "open_groups": [],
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
    assert len(dfd.elements) == MAX_READ_ITEMS
    assert dfd.open_ends() == MAX_READ_ITEMS
    assert [len(group.members) for group in dfd.open_groups] == [MAX_READ_ITEMS]
    assert len(dfd.model_dump_json()) < 200_000


def test_open_groups_over_the_member_limit_fail_the_flatten():
    """Five nested groups that each hold every node, each named by an open
    end, would list five times the nodes."""
    groups = [group("G0", kind="group")] + [
        group(f"G{at}", kind="group", parent=f"G{at - 1}") for at in range(1, 5)
    ]
    nodes = [node(f"N{at}", group="G4") for at in range(MAX_READ_ITEMS)]
    edges = [edge(f"node:N{at}", f"group:G{at}") for at in range(5)]
    with pytest.raises(ValidationError, match="open groups list"):
        flatten(read(nodes, groups, edges))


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

    def test_the_flatten_removes_each_presentation_sequence(self):
        dfd = flatten(read([node("\u2764\ufe0f Vault \u2122\ufe0f")]))
        assert dfd.elements[0].name == "Vault"

    def test_the_flatten_removes_each_emoji_with_a_text_default(self):
        dfd = flatten(read([node("\U0001f5d1 Vault \u2194 DB \u00a9")]))
        assert dfd.elements[0].name == "Vault  DB \u00a9"

    def test_a_name_of_only_emoji_fails_the_flatten(self):
        with pytest.raises(ValidationError):
            flatten(read([node("\U0001f512")]))

    def test_two_names_that_differ_only_in_emoji_fail_the_flatten(self):
        with pytest.raises(ValidationError, match="unique"):
            flatten(read([node("\U0001f512 Vault"), node("\U0001f511 Vault")]))

    @pytest.mark.parametrize(
        "name",
        ["Vault \U0001f512", "Vault \u2764\ufe0f", "Vault \u2194 DB"],
        ids=["emoji", "presentation-sequence", "text-default"],
    )
    def test_a_reading_refuses_an_emoji(self, name):
        """A stored reading row with an emoji fails its load."""
        with pytest.raises(ValidationError, match="emoji"):
            TypedDfd.model_validate(
                {
                    "trust_boundaries": [],
                    "elements": [
                        {
                            "name": name,
                            "technology": "",
                            "type": "data_store",
                            "trust_boundary": None,
                            "name_stated": True,
                            "origin": "added",
                        }
                    ],
                    "data_flows": [],
                    "end_marks": [],
                    "added_elements": [],
                    "open_groups": [],
                }
            )


#: One character of each kind that a plain name refuses and that an emoji
#: check alone admits.
REFUSED_BY_A_PLAIN_NAME = {
    "tab": "\t",
    "control": "\x01",
    "newline": "\n",
    "line-separator": "\u2028",
    "bidi-override": "\u202e",
    "concatenation-mark": "\u0600",
    "stray-presentation-selector": "\ufe0f",
    "ideographic-selector": "\U000e0100",
    "grapheme-joiner": "\u034f",
    "hangul-filler": "\u3164",
    "khmer-vowel": "\u17b4",
}


def one_flow_reading(name="Vault", technology="", data="orders"):
    """The JSON of a typed DFD of two elements and one flow between them."""
    element = {
        "technology": technology,
        "type": "data_store",
        "trust_boundary": None,
        "name_stated": True,
        "origin": "added",
    }
    return {
        "trust_boundaries": [],
        "elements": [{**element, "name": name}, {**element, "name": "API"}],
        "data_flows": [
            {
                "source": {"kind": "element", "name": "API"},
                "destination": {"kind": "element", "name": name},
                "direction": "one_way",
                "data": data,
                "protocol": "",
                "origin": "added",
            }
        ],
        "end_marks": [],
        "added_elements": [],
        "open_groups": [],
    }


class TestPlainNames:
    """Each name, attribute and data text of a reading is a plain name."""

    @pytest.mark.parametrize(
        "char", REFUSED_BY_A_PLAIN_NAME.values(), ids=REFUSED_BY_A_PLAIN_NAME.keys()
    )
    @pytest.mark.parametrize("field", ["name", "technology", "data"])
    def test_a_reading_refuses_each_kind_that_a_plain_name_refuses(self, field, char):
        with pytest.raises(ValidationError, match="line break|control"):
            TypedDfd.model_validate(one_flow_reading(**{field: f"Va{char}ult"}))

    def test_a_reading_keeps_a_plain_text(self):
        dfd = TypedDfd.model_validate(
            one_flow_reading("Vault \u00a9", "Postgres  16", "orders, keys")
        )
        assert dfd.data_flows[0].data == "orders, keys"

    def test_the_flatten_spaces_each_line_break_and_tab_and_drops_the_rest(self):
        dfd = flatten(
            read(
                [node("Key\tvault\ufe0f", technology="Vault\u202e 1\u200b.15")],
                [],
                [
                    edge(
                        "node:Key\tvault\ufe0f",
                        "node:Key\tvault\ufe0f",
                        data="keys\nand\r\nsecrets\u2028 \x01",
                    )
                ],
            )
        )
        assert dfd.elements[0].name == "Key vault"
        assert dfd.elements[0].technology == "Vault 1.15"
        assert dfd.data_flows[0].data == "keys and secrets"
