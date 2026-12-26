"""The server decides the ``origin`` of each item of an edited reading from
the draft that ``flatten`` wrote from the model's read (story 16).

Each test runs offline and calls no model.
"""

from __future__ import annotations

import pytest

from katra import reading_origins, system_model
from katra.reading_origins import decided_origins
from katra.readings import MAX_READ_ITEMS, DfdEnd, OpenGroup, TypedDfd
from tests.factories import dfd_element, dfd_flow, valid_reading


def edited(read: TypedDfd, origin: str = "added") -> TypedDfd:
    """``read`` with each item sent with ``origin``."""
    data = read.model_dump(mode="json")
    for key in ("trust_boundaries", "elements", "data_flows"):
        data[key] = [item | {"origin": origin} for item in data[key]]
    return TypedDfd.model_validate(data)


def decide(read: TypedDfd, dfd: TypedDfd) -> TypedDfd:
    """The decision on ``dfd`` against the draft ``read``, sent twice: once
    with each item ``read`` and once with each item ``added``. The two
    decisions are equal, so only the draft gives each origin."""
    each = [decided_origins(read, edited(dfd, origin)) for origin in ("read", "added")]
    assert origins(each[0]) == origins(each[1])
    return each[1]


def origins(dfd: TypedDfd) -> tuple[list[str], list[str], list[str]]:
    return (
        [item.origin for item in dfd.trust_boundaries],
        [item.origin for item in dfd.elements],
        [item.origin for item in dfd.data_flows],
    )


READ = valid_reading()


def test_each_item_of_the_draft_is_read_whatever_origin_the_request_sends():
    assert origins(decide(READ, READ)) == (
        ["read", "read"],
        ["read", "read", "read"],
        ["read", "read"],
    )


def test_an_item_that_the_draft_does_not_hold_is_added_whatever_the_request_sends():
    data = READ.model_dump(mode="json")
    data["trust_boundaries"].append(
        {"name": "DMZ", "name_stated": True, "origin": "read"}
    )
    data["elements"].append(dfd_element("Cache", "data_store", "DMZ"))
    data["data_flows"].append(dfd_flow("Web App", "Cache", "Sessions"))
    decided = decide(READ, TypedDfd.model_validate(data))
    assert origins(decided) == (
        ["read", "read", "added"],
        ["read", "read", "read", "added"],
        ["read", "read", "added"],
    )


def test_only_the_origin_changes():
    sent = edited(READ)
    decided = decided_origins(READ, sent)
    assert decided.model_dump(
        exclude={"trust_boundaries", "elements", "data_flows"}
    ) == (sent.model_dump(exclude={"trust_boundaries", "elements", "data_flows"}))
    for key in ("trust_boundaries", "elements", "data_flows"):
        assert [
            item.model_dump(exclude={"origin"}) for item in getattr(decided, key)
        ] == [item.model_dump(exclude={"origin"}) for item in getattr(sent, key)]


def test_a_renamed_item_is_added_and_so_is_each_flow_at_a_renamed_element():
    """The draft holds no item of the new name. A flow is its two ends, so a
    flow at a renamed element is a flow the draft does not hold."""
    data = READ.model_dump(mode="json")
    data["trust_boundaries"][0]["name"] = "Public Internet"
    data["elements"][0] |= {"name": "Shopper", "trust_boundary": "Public Internet"}
    data["data_flows"][0]["source"]["name"] = "Shopper"
    assert origins(decide(READ, TypedDfd.model_validate(data))) == (
        ["added", "read"],
        ["added", "read", "read"],
        ["added", "read"],
    )


def test_a_name_that_spells_the_same_slug_is_the_same_item():
    data = READ.model_dump(mode="json")
    data["elements"][1]["name"] = "web-app"
    data["data_flows"][0]["destination"]["name"] = "web-app"
    data["data_flows"][1]["source"]["name"] = "web-app"
    assert origins(decide(READ, TypedDfd.model_validate(data)))[1:] == (
        ["read", "read", "read"],
        ["read", "read"],
    )


def test_a_change_of_type_or_of_a_text_keeps_an_element_read():
    """The model read the element; the analyst corrects its facts."""
    data = READ.model_dump(mode="json")
    data["elements"][1] |= {"type": "data_store", "technology": "Lambda"}
    data["elements"][2]["type"] = "unknown"
    data["data_flows"][0] |= {"data": "Credentials", "protocol": "gRPC"}
    assert origins(decide(READ, TypedDfd.model_validate(data)))[1:] == (
        ["read", "read", "read"],
        ["read", "read"],
    )


@pytest.mark.parametrize(
    ("drawn", "sent", "origin"),
    [
        ("one_way", "one_way", "read"),
        ("two_ways", "one_way", "read"),
        ("none", "two_ways", "read"),
        ("one_way", "two_ways", "added"),
        ("one_way", "none", "added"),
    ],
)
def test_a_flow_is_read_where_the_draft_runs_each_way_that_it_runs(drawn, sent, origin):
    """The directions come from ``arrow_pairs``, the gate's reading of an
    arrow."""
    read = TypedDfd.model_validate(
        READ.model_dump(mode="json")
        | {"data_flows": [dfd_flow("Customer", "Web App", "Login", direction=drawn)]}
    )
    dfd = read.model_dump(mode="json")
    dfd["data_flows"][0]["direction"] = sent
    decided = decide(read, TypedDfd.model_validate(dfd))
    assert decided.data_flows[0].origin == origin


def test_a_name_with_no_slug_matches_its_exact_text():
    """``make_element_id`` gives such a name no Element ID."""
    data = READ.model_dump(mode="json")
    data["trust_boundaries"].append({"name": "内网", "name_stated": True})
    data["elements"].append(dfd_element("数据库", "data_store", "内网"))
    data["data_flows"].append(dfd_flow("Web App", "数据库", "Rows"))
    for key in ("trust_boundaries", "elements", "data_flows"):
        data[key][-1]["origin"] = "read"
    read = TypedDfd.model_validate(data)
    assert origins(decide(read, read)) == (
        ["read", "read", "read"],
        ["read", "read", "read", "read"],
        ["read", "read", "read"],
    )
    renamed = read.model_dump(mode="json")
    renamed["elements"][-1]["name"] = "表"
    renamed["data_flows"][-1]["destination"]["name"] = "表"
    decided = decide(read, TypedDfd.model_validate(renamed))
    assert origins(decided)[1:] == (
        ["read", "read", "read", "added"],
        ["read", "read", "added"],
    )


def test_a_reversed_one_way_flow_is_added():
    data = READ.model_dump(mode="json")
    flow = data["data_flows"][0]
    flow["source"], flow["destination"] = flow["destination"], flow["source"]
    decided = decide(READ, TypedDfd.model_validate(data))
    assert decided.data_flows[0].origin == "added"


def test_an_open_end_that_the_analyst_points_at_an_element_in_it_stays_read():
    """The draft drew the end at a trust boundary or a plain group; each
    element in it is an end that the draft holds."""
    data = READ.model_dump(mode="json")
    data["data_flows"][0]["destination"] = {
        "kind": "trust_boundary",
        "name": "Internal Network",
    }
    data["data_flows"][1]["destination"] = {"kind": "group", "name": "Backend"}
    data["open_groups"] = [{"name": "Backend", "members": ["Orders DB"]}]
    read = TypedDfd.model_validate(data)
    pointed = read.model_copy(
        update={
            "data_flows": (
                read.data_flows[0].model_copy(
                    update={"destination": DfdEnd(kind="element", name="Orders DB")}
                ),
                read.data_flows[1].model_copy(
                    update={"destination": DfdEnd(kind="element", name="Orders DB")}
                ),
            ),
            "open_groups": (OpenGroup(name="Backend", members=("Orders DB",)),),
        }
    )
    assert origins(decide(read, pointed))[2] == ["read", "read"]
    outside = pointed.model_copy(
        update={
            "data_flows": (
                pointed.data_flows[0].model_copy(
                    update={"destination": DfdEnd(kind="element", name="Customer")}
                ),
                *pointed.data_flows[1:],
            )
        }
    )
    assert origins(decide(read, outside))[2] == ["added", "read"]


def test_the_match_calls_the_function_that_builds_element_ids(monkeypatch):
    seen: list[str] = []
    make = system_model.make_element_id

    def spy(prefix, name):
        seen.append(name)
        return make(prefix, name)

    monkeypatch.setattr(reading_origins, "make_element_id", spy)
    decide(READ, READ)
    assert {"Web App", "Internet"} <= set(seen)


@pytest.mark.parametrize("name", ["Web App", "the team's DB", "内网", "Orders DB 2"])
@pytest.mark.parametrize(
    ("element_type", "kind"),
    [
        ("external_entity", system_model.ExternalEntity),
        ("process", system_model.Process),
        ("data_store", system_model.DataStore),
    ],
)
def test_a_reading_item_has_the_id_of_its_element(element_type, kind, name):
    """An item of a reading takes the ID that ``derive_element_id`` gives an
    element of its class and its name, and a name with no slug takes none."""
    element = kind.model_construct(name=name)
    try:
        expected = system_model.derive_element_id(element)
    except ValueError:
        expected = None

    assert reading_origins.reading_element_id(element_type, name) == expected
    assert reading_origins.reading_element_id("unknown", name) is None
    boundary = system_model.TrustBoundary.model_construct(name=name)
    assert reading_origins.reading_boundary_id(name) == (
        expected and system_model.derive_element_id(boundary)
    )


def test_an_open_end_that_the_edit_keeps_open_stays_read():
    data = READ.model_dump(mode="json")
    data["data_flows"][0]["destination"] = {
        "kind": "trust_boundary",
        "name": "Internal Network",
    }
    read = TypedDfd.model_validate(data)
    assert origins(decide(read, read))[2] == ["read", "read"]


def test_the_decision_reads_each_flow_at_the_item_limits():
    """150 flows between two open trust boundaries of 150 elements each: the
    draft holds 22,500 element pairs for each flow, and the decision checks
    each pair of an edited flow by set lookups, so it builds none of them."""
    zones = ("Zone A", "Zone B")
    read = TypedDfd.model_validate(
        {
            "trust_boundaries": [
                {"name": zone, "name_stated": True, "origin": "read"} for zone in zones
            ],
            "elements": [
                dfd_element(f"{zone} {at}", "process", zone)
                for zone in zones
                for at in range(MAX_READ_ITEMS)
            ],
            "data_flows": [
                dfd_flow("Zone A 0", "Zone B 0", f"Data {at}", direction="two_ways")
                | {
                    "source": {"kind": "trust_boundary", "name": "Zone A"},
                    "destination": {"kind": "trust_boundary", "name": "Zone B"},
                }
                for at in range(MAX_READ_ITEMS)
            ],
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    )
    pointed = read.model_copy(
        update={
            "data_flows": tuple(
                flow.model_copy(
                    update={
                        "source": DfdEnd(kind="element", name=f"Zone B {at}"),
                        "destination": DfdEnd(kind="element", name=f"Zone A {at}"),
                    }
                )
                for at, flow in enumerate(read.data_flows)
            )
        }
    )
    decided = decide(read, pointed)
    assert {flow.origin for flow in decided.data_flows} == {"read"}


def test_a_second_item_of_the_key_of_a_read_item_is_read_too():
    """An item matches each draft item of its key. The report mark gives
    neither of two items of one key a mark."""
    data = READ.model_dump(mode="json")
    data["elements"].append(dfd_element("web-app", "process", None))
    data["data_flows"].append(dfd_flow("Customer", "Web App", "Cart"))
    decided = decide(READ, TypedDfd.model_validate(data))
    assert origins(decided)[1:] == (
        ["read", "read", "read", "read"],
        ["read", "read", "read"],
    )


def test_each_flow_to_an_element_in_one_open_end_of_the_draft_is_read():
    """One draft flow with an open end matches each element in its trust
    boundary or plain group. So each of several edited flows from it to
    those elements is ``read``, and the report mark gives none of them a
    mark: the safe error."""
    data = READ.model_dump(mode="json")
    data["data_flows"] = [
        dfd_flow("Customer", "Web App", "Login")
        | {"destination": {"kind": "trust_boundary", "name": "Internal Network"}}
    ]
    read = TypedDfd.model_validate(data)
    split = read.model_dump(mode="json")
    split["data_flows"] = [
        dfd_flow("Customer", "Web App", "Login"),
        dfd_flow("Customer", "Orders DB", "Login"),
    ]
    decided = decide(read, TypedDfd.model_validate(split))
    assert origins(decided)[2] == ["read", "read"]
