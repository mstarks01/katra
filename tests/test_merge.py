"""The merge of the models of the parts of one job, and the join's decisions
(#2804, ADR 0174)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from katra.jobs import JobFailure, failure_of
from katra.merge import (
    MAX_FLOW_ROWS,
    MAX_ROSTER_ROWS,
    JoinAnswerError,
    JoinFlowLimit,
    JoinInputLimit,
    JoinRosterLimit,
    MergeAnswerFailed,
    MergeFailureKind,
    MergeInput,
    assemble,
)
from katra.sections import SectionVoice, Turns
from katra.system_model import (
    DESCRIPTION_MAX_CHARS,
    Citation,
    SystemModel,
    cited_model,
    normalize_element_ids,
)
from katra.validation import validate
from webapp.page_words import failure_line


def _process(name: str, excerpt: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"process:{name.lower().replace(' ', '-')}",
        "name": name,
        "technology": "unknown",
        "trust_zone": "unknown",
        "exposure": "unknown",
        "interface_kind": "unknown",
        "source_excerpt": excerpt,
        "source_label": "Doc" if excerpt else "",
        **fields,
    }


def _store(name: str, excerpt: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": f"store:{name.lower().replace(' ', '-')}",
        "name": name,
        "technology": "unknown",
        "trust_zone": "unknown",
        "data_classification": "unknown",
        "encryption_at_rest": {"state": "unknown"},
        "source_excerpt": excerpt,
        "source_label": "Doc" if excerpt else "",
        **fields,
    }


def _flow(source: str, destination: str, name: str, excerpt: str) -> dict[str, Any]:
    return {
        "id": f"flow:{source}>{destination}>{name}",
        "name": name,
        "source": source,
        "destination": destination,
        "protocol": "unknown",
        "authentication": {"state": "unknown"},
        "data_description": "orders",
        "encryption_in_transit": {"state": "unknown"},
        "source_excerpt": excerpt,
        "source_label": "Doc",
    }


def _zone(name: str, excerpt: str, kind: str = "network") -> dict[str, Any]:
    return {
        "id": f"boundary:{name.lower()}",
        "name": name,
        "kind": kind,
        "source_excerpt": excerpt,
        "source_label": "Doc",
    }


def _unit(label: str = "Doc", **groups: list[dict[str, Any]]) -> MergeInput:
    model = SystemModel.model_validate(cited_model(groups, answer=True))
    return MergeInput(normalize_element_ids(model, [label]), label)


def test_equal_values_stay_and_unknown_takes_the_other_value():
    first = _unit(processes=[_process("API", "the API", technology="Go")])
    second = _unit(processes=[_process("API", "the API again", exposure="internal")])

    assembly = assemble([first, second], {})
    (api,) = assembly.model(None).processes

    assert (api.technology, api.exposure) == ("Go", "internal")
    assert [c.excerpt for c in api.citations] == ["the API", "the API again"]


def test_two_values_give_unknown_and_keep_both_quotes():
    first = _unit(processes=[_process("API", "in Go", technology="Go")])
    second = _unit(processes=[_process("API", "in Rust", technology="Rust")])

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.technology == "unknown"
    assert [c.excerpt for c in api.citations] == ["in Go", "in Rust"]


#: A transcript of three turns: Priya, Dan, and Priya again in a later
#: section.
CALL = (
    "Priya Shah: The API is internal.\n"
    "Dan: The API faces the internet.\n"
    "Priya Shah: No, the API faces the internet after all.\n"
)
LATER = CALL.index("Priya Shah: No")


def _spoken(excerpt: str, start: int, end: int, **fields: Any) -> MergeInput:
    """A unit of the section ``start`` to ``end`` of :data:`CALL`, with one
    process that quotes ``excerpt``."""
    unit = _unit(processes=[_process("API", excerpt, **fields)])
    return MergeInput(
        unit.model, "Doc", SectionVoice.of(CALL, start, end, Turns.of(CALL))
    )


def test_one_speaker_who_corrects_their_own_statement_gives_the_later_value():
    first = _spoken("The API is internal", 0, LATER, exposure="internal")
    second = _spoken(
        "the API faces the internet after all",
        LATER,
        len(CALL),
        exposure="internet-facing",
    )
    other = _spoken("The API faces the internet", 0, LATER, exposure="internet-facing")

    (corrected,) = assemble([first, second], {}).model(None).processes
    (disputed,) = assemble([first, other], {}).model(None).processes

    assert corrected.exposure == "internet-facing"
    assert disputed.exposure == "unknown"


def test_the_turn_and_not_the_model_says_who_spoke_a_quote():
    """A model that writes two spellings of one speaker, or none, does not
    change who spoke: the turn that holds the quote says it."""
    first = _spoken(
        "The API is internal", 0, LATER, exposure="internal", source_speaker="Priya"
    )
    second = _spoken(
        "the API faces the internet after all",
        LATER,
        len(CALL),
        exposure="internet-facing",
        source_speaker="Priya Shah",
    )
    unnamed = MergeInput(
        _unit(
            processes=[
                _process(
                    "API",
                    "the API faces the internet after all",
                    exposure="internet-facing",
                    source_speaker="Priya",
                )
            ]
        ).model,
        "Doc",
    )

    (corrected,) = assemble([first, second], {}).model(None).processes
    (disputed,) = assemble([first, unnamed], {}).model(None).processes

    assert corrected.exposure == "internet-facing"
    assert disputed.exposure == "unknown"


def test_a_control_follows_its_state_and_a_lost_detail_goes_to_notes():
    first = _unit(
        data_stores=[
            _store(
                "Orders",
                "encrypted",
                encryption_at_rest={"state": "stated", "detail": "AES"},
            )
        ]
    )
    second = _unit(
        data_stores=[
            _store(
                "Orders",
                "not encrypted",
                encryption_at_rest={"state": "absent", "detail": "plain disk"},
            )
        ]
    )

    (store,) = assemble([first, second], {}).model(None).data_stores

    assert store.encryption_at_rest.state == "unknown"
    assert "AES" in store.notes and "plain disk" in store.notes


def test_tags_take_the_union_and_prose_keeps_its_labels():
    first = _unit(
        "One",
        processes=[_process("API", "a", assets=["pii"], description="Serves orders.")],
    )
    second = _unit(
        "Two",
        processes=[
            _process("API", "b", assets=["financial"], description="Takes cards.")
        ],
    )

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.assets == ["pii", "financial"]
    assert api.description == "One: Serves orders.\nTwo: Takes cards."


def _described(*descriptions: str) -> str:
    """The description that the merge writes from one part of each text."""
    units = [
        _unit(f"D{n}", processes=[_process("API", f"quote {n}", description=text)])
        for n, text in enumerate(descriptions)
    ]
    (api,) = assemble(units, {}).model(None).processes
    return api.description


def test_joined_prose_at_the_limit_stays_whole():
    room = DESCRIPTION_MAX_CHARS - len("D0: \nD1: end")

    assert _described("x" * room, "end") == f"D0: {'x' * room}\nD1: end"


def test_joined_prose_over_the_limit_loses_only_the_part_that_does_not_fit():
    """Each part that fits stays in its order, and the text ends in an
    ellipsis, inside the limit."""
    first, last = (
        "x" * 1_000,
        "y" * (DESCRIPTION_MAX_CHARS - 1_000 - len("D0: \nD2: \n…")),
    )

    joined = _described(first, "z" * 1_500, last)

    assert joined == f"D0: {first}\nD2: {last}\n…"
    assert len(joined) == DESCRIPTION_MAX_CHARS
    assert _described(first, "z" * 1_500, f"{last}y") == f"D0: {first}\n…"


def test_long_notes_keep_each_claim_and_each_name_of_the_join():
    """The claims of a disagreement and the names that the join merged take
    their room in ``notes`` before the notes of the parts."""
    one = _unit(
        "One",
        processes=[_process("Orders API", "a", technology="Go", notes="n" * 1_950)],
    )
    two = _unit(
        "Two",
        processes=[_process("Orders API", "b", technology="Rust", notes="short")],
    )
    three = _unit("Three", processes=[_process("Order Service", "c")])
    assembly = assemble([one, two, three], {})
    refs = assembly.refs()
    pair = [refs["process:orders-api"], refs["process:order-service"]]

    (api,) = assembly.model({"same": {"process": [pair]}}).processes

    assert api.notes == (
        "Two: short\nOne: technology: Go\nTwo: technology: Rust\n"
        "Also named 'Order Service' in Three.\n…"
    )


def test_a_claim_with_no_other_text_takes_its_room_before_the_notes_of_the_join():
    """The names that the join merged pass the limit alone, and the one claim
    stays."""
    why = f"the wiki does not say {'x' * 170}"
    names = [f"Orders {'x' * 180} {n}" for n in range(12)]
    absent, unknown = {"state": "absent"}, {"state": "unknown", "detail": why}
    units = [
        _unit("Unit 0", data_stores=[_store(names[0], "a", encryption_at_rest=absent)]),
        *(
            _unit(
                f"Unit {n}",
                data_stores=[_store(name, f"q{n}", encryption_at_rest=unknown)],
            )
            for n, name in enumerate(names[1:], 1)
        ),
    ]
    assembly = assemble(units, {})
    refs = list(assembly.refs().values())

    (store,) = assembly.model({"same": {"store": [refs]}}).data_stores

    assert store.notes.startswith(f"{why}\nAlso named")
    assert store.notes.endswith("\n…")


def test_a_note_of_the_join_that_a_part_states_stays_once():
    same = "Also named 'Order Service' in Two."
    one = _unit("One", processes=[_process("Orders API", "a", notes=same)])
    two = _unit("Two", processes=[_process("Order Service", "b")])
    assembly = assemble([one, two], {})
    refs = assembly.refs()
    pair = [refs["process:orders-api"], refs["process:order-service"]]

    (api,) = assembly.model({"same": {"process": [pair]}}).processes

    assert api.notes == same


def test_the_join_reads_each_description_whole():
    text = f"The API. It serves orders. {'x' * 1_900}"
    assembly = assemble([_unit(processes=[_process("API", "a", description=text)])], {})

    assert text in assembly.join_input(lambda _: True)


def test_the_join_input_cuts_descriptions_with_a_sign_until_it_fits():
    """The input keeps the longest halved length that fits, and one character
    where none does."""
    text = "x" * DESCRIPTION_MAX_CHARS
    assembly = assemble([_unit(processes=[_process("API", "a", description=text)])], {})
    whole = len(assembly.join_input(lambda _: True))

    joined = assembly.join_input(lambda read: len(read) <= whole - 1_500)

    assert f'"{"x" * 499}…"' in joined
    assert '"description": "…"' in assembly.join_input(lambda _: False)


def test_a_stub_takes_the_cited_element_of_its_slug():
    stub = _unit(
        processes=[_process("API", "the API")],
        data_stores=[_store("Orders DB")],
        data_flows=[
            _flow("process:api", "store:orders-db", "read", "the API reads it")
        ],
    )
    cited = _unit(
        external_entities=[], data_stores=[_store("Orders DB", "the orders DB")]
    )

    assembly = assemble([stub, cited], {})
    model = assembly.model(None)

    assert not assembly.stubs
    assert [s.citations[0].excerpt for s in model.data_stores] == ["the orders DB"]
    assert model.data_flows[0].destination == "store:orders-db"


def test_a_stub_that_holds_a_value_keeps_its_name_and_type_with_a_mark():
    """Ruling M4: code removes the values of a stub, and records them."""
    stub = _unit(processes=[_process("API", technology="Go")])
    cited = _unit("Other", processes=[_process("API", "the API runs")])

    model = assemble([stub, cited], {}).model(None)

    (api,) = model.processes
    assert api.technology == "unknown"
    (mark,) = model.stripped_stubs
    assert (mark.name, mark.element_type, mark.label, mark.attributes) == (
        "API",
        "process",
        "Doc",
        ["technology"],
    )


def _stub_refs(assembly) -> dict[str, str]:
    return {stub_id: f"s{n}" for n, stub_id in enumerate(assembly.stubs, 1)}


def test_the_join_matches_a_stub_and_drops_one_with_no_match():
    left = _unit(
        processes=[_process("Web", "the web app"), _process("Billing")],
        data_stores=[_store("Ledger")],
        data_flows=[
            _flow("process:web", "process:billing", "charge", "the web app charges"),
            _flow("process:web", "store:ledger", "write", "the web app writes"),
        ],
    )
    right = _unit(processes=[_process("Payments", "the payments service")])
    assembly = assemble([left, right], {})
    refs = assembly.refs()
    stubs = _stub_refs(assembly)

    model = assembly.model(
        {
            "stubs": {
                stubs["process:billing"]: refs["process:payments"],
                stubs["store:ledger"]: "none",
            }
        }
    )

    assert [f.destination for f in model.data_flows] == ["process:payments"]
    (dropped,) = model.dropped_stubs
    assert (dropped.name, dropped.element_type, dropped.flows) == (
        "Ledger",
        "store",
        ["write"],
    )
    assert all(
        e.citations[0].excerpt for e in model.elements() if e.id != model.covering_zone
    )


def test_the_join_schema_requires_one_key_for_each_stub_and_each_conflict():
    """Ruling M2: the schema is closed in code. Each stub is a required key
    whose enum is the refs that a flow can run to and ``none``, and each
    conflict a required key whose enum is the letters of its options."""
    left = _unit(
        processes=[_process("Web", "the web app"), _process("Billing")],
        data_flows=[_flow("process:web", "process:billing", "charge", "it charges")],
        trust_boundaries=[_zone("Edge", "edge zone")],
    )
    right = _unit(
        "Other",
        processes=[_process("Pay", "pay")],
        trust_boundaries=[_zone("Edge", "the edge", kind="privilege")],
    )
    assembly = assemble([left, right], {})
    schema = assembly.join_schema()
    refs = assembly.refs()

    with pytest.raises(ValidationError):
        schema.model_validate({"stubs": {}, "conflicts": {"c1": "a"}})
    with pytest.raises(ValidationError):
        schema.model_validate(
            {"stubs": {"s1": refs["boundary:edge"]}, "conflicts": {"c1": "a"}}
        )
    with pytest.raises(ValidationError):
        schema.model_validate({"stubs": {"s1": "none"}, "conflicts": {"c1": "c"}})
    assert schema.model_validate({"stubs": {"s1": "none"}, "conflicts": {"c1": "b"}})


def test_the_join_answers_each_stub_once():
    left = _unit(
        processes=[_process("Web", "the web app"), _process("Billing")],
        data_flows=[_flow("process:web", "process:billing", "charge", "it charges")],
    )
    assembly = assemble([left, _unit(processes=[_process("Pay", "pay")])], {})

    with pytest.raises(JoinAnswerError, match="once"):
        assembly.model({"stubs": {}})


def test_the_join_merges_one_thing_under_two_names():
    one = _unit("One", processes=[_process("Orders API", "the orders API")])
    two = _unit(
        "Two",
        processes=[
            _process("Order Service", "the order service"),
            _process("Mail", "mail"),
        ],
    )
    assembly = assemble([one, two], {})
    refs = assembly.refs()

    assert assembly.needs_join()
    model = assembly.model(
        {
            "same": {
                "process": [[refs["process:orders-api"], refs["process:order-service"]]]
            }
        }
    )

    names = sorted(p.name for p in model.processes)
    assert names == ["Mail", "Orders API"]
    merged = next(p for p in model.processes if p.name == "Orders API")
    assert len(merged.citations) == 2
    assert "Order Service" in merged.notes


def test_the_join_lists_groups_for_each_type_alone():
    one = _unit(processes=[_process("A", "a")], data_stores=[_store("C", "c")])
    two = _unit(processes=[_process("B", "b")], data_stores=[_store("D", "d")])
    schema = assemble([one, two], {}).join_schema()
    refs = assemble([one, two], {}).refs()

    with pytest.raises(ValidationError):
        schema.model_validate(
            {"same": {"process": [[refs["process:a"], refs["store:c"]]]}}
        )
    assert schema.model_validate(
        {"same": {"process": [[refs["process:a"], refs["process:b"]]]}}
    )


def test_the_join_chooses_a_type_and_code_writes_the_assumption():
    one = _unit("One", processes=[_process("Billing", "billing runs", technology="Go")])
    two = _unit("Two", data_stores=[_store("Billing", "billing holds rows")])
    assembly = assemble([one, two], {})
    (conflict,) = assembly.conflicts

    model = assembly.model({"conflicts": {"c1": "b"}})

    assert conflict.attribute == "element_type"
    assert not model.processes
    (store,) = model.data_stores
    assert [c.excerpt for c in store.citations] == [
        "billing runs",
        "billing holds rows",
    ]
    (assumption,) = [a for a in model.assumptions if a.attribute == "element_type"]
    assert assumption.element_id == "store:billing"
    assert "One" in assumption.basis and "Two" in assumption.basis


def test_one_unit_that_holds_a_slug_in_two_types_keeps_both():
    """Ruling H3: two elements of one slug and two types in one section stay
    two elements, as on the path of one call; no conflict is raised."""
    one = _unit(
        processes=[_process("Billing", "billing runs")],
        data_stores=[_store("Billing", "billing holds rows")],
    )
    two = _unit("Other", processes=[_process("Billing", "billing again")])

    assembly = assemble([one, two], {})
    model = assembly.model(None)

    assert not assembly.conflicts
    assert {e.id for e in model.elements()} >= {"process:billing", "store:billing"}


def test_a_conflict_choice_applies_to_the_final_id_of_its_group():
    """Ruling M1: the probe. The join groups two processes, and a type
    conflict names one of them. The choice lands on the group's final ID,
    and the note of the other name stays."""
    one = _unit("One", processes=[_process("Billing", "billing runs")])
    two = _unit(
        "Two",
        data_stores=[_store("Billing", "billing holds rows")],
        processes=[_process("Invoicer", "the invoicer")],
    )
    assembly = assemble([one, two], {})
    refs = assembly.refs()

    model = assembly.model(
        {
            "same": {"process": [[refs["process:billing"], refs["process:invoicer"]]]},
            "conflicts": {"c1": "b"},
        }
    )

    assert not model.processes
    (store,) = model.data_stores
    assert store.id == "store:billing"
    assert len(store.citations) == 3
    assert "Invoicer" in store.notes


@pytest.mark.parametrize("count", [10, 11])
def test_the_join_answers_ten_conflicts_or_more(count):
    """S3: the answer of each conflict is read by its key, in any order."""
    one = _unit(processes=[_process(f"P{n}", f"p{n}") for n in range(count)])
    two = _unit("Other", data_stores=[_store(f"P{n}", f"s{n}") for n in range(count)])
    assembly = assemble([one, two], {})

    model = assembly.model({"conflicts": {f"c{n}": "a" for n in range(count, 0, -1)}})

    assert len(assembly.conflicts) == count
    assert len(model.processes) == count and not model.data_stores


def test_values_equal_after_case_and_spaces_are_equal():
    """Ruling M3."""
    first = _unit(processes=[_process("API", "a", technology="Postgres  13")])
    second = _unit(processes=[_process("API", "b", technology="postgres 13")])

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.technology == "Postgres  13"


def test_two_values_give_unknown_and_each_claim_goes_to_notes():
    """Ruling M3: code does not decide that one value refines another."""
    first = _unit("One", processes=[_process("API", "a", technology="Postgres")])
    second = _unit("Two", processes=[_process("API", "b", technology="Postgres 13")])

    (api,) = assemble([first, second], {}).model(None).processes

    assert api.technology == "unknown"
    assert "One: technology: Postgres" in api.notes
    assert "Two: technology: Postgres 13" in api.notes


def test_a_merge_with_no_zone_gets_one_that_covers_the_system_and_places_nothing():
    """F1, the probe: "the API" and "the DB", and no zone in any section.
    Code writes the zone that rule 2 asks for, cites no quote, records it in
    an Assumption, and leaves both elements unplaced (ADRs 0032, 0039)."""
    one = _unit(processes=[_process("API", "the API")])
    two = _unit("Other", data_stores=[_store("DB", "the DB")])

    model = assemble([one, two], {}).model(None)

    (zone,) = model.trust_boundaries
    assert model.covering_zone == zone.id
    assert (zone.kind, zone.citations) == ("other", [Citation()])
    assert {e.trust_zone for e in model.zoned_elements()} == {"unknown"}
    (assumption,) = model.assumptions
    assert (assumption.element_id, assumption.attribute) == (zone.id, "kind")
    assert "Code wrote" in assumption.assumption
    issues = validate(model, sources={"Doc": "the API", "Other": "the DB"})
    assert not [i for i in issues if i.element_id == zone.id]


def test_a_union_of_tags_above_the_bound_is_a_validation_error():
    """B: a vendor that does not enforce the tag enum can write 24 tags in
    each section, and their union is above the bound of ``assets``."""
    one = _unit(
        processes=[_process("API", "a", assets=[f"one-{n}" for n in range(24)])]
    )
    two = _unit(
        "Other",
        processes=[_process("API", "b", assets=[f"two-{n}" for n in range(24)])],
    )

    with pytest.raises(ValidationError, match="assets"):
        assemble([one, two], {}).model(None)


def test_a_merge_needs_no_join_where_each_element_comes_from_one_part():
    one = _unit(processes=[_process("A", "a")])
    two = _unit(data_stores=[_store("B", "b")])

    assert not assemble([one, two], {}).needs_join()


@pytest.mark.parametrize("rows", [MAX_ROSTER_ROWS, MAX_ROSTER_ROWS + 1])
def test_the_roster_limit_counts_the_stubs(rows):
    """S1: the roster rows and the stubs together."""
    stubs = 20
    elements = rows - stubs
    one = _unit(processes=[_process(f"P{n}", f"p{n}") for n in range(elements)])
    two = _unit(processes=[_process(f"Q{n}") for n in range(stubs)])

    if rows > MAX_ROSTER_ROWS:
        with pytest.raises(JoinRosterLimit, match="stubs"):
            assemble([one, two], {})
    else:
        assembly = assemble([one, two], {})
        assert len(assembly.roster) + len(assembly.stubs) == rows


@pytest.mark.parametrize("rows", [MAX_FLOW_ROWS, MAX_FLOW_ROWS + 1])
def test_the_flows_and_stubs_of_all_units_are_bounded_first(rows):
    """S1: the distinct flows and stubs of all units, before any work for
    each stub, so a crafted job cannot spend the event loop."""
    flows = [
        _flow("process:web", f"process:s{n}", "call", "the web app calls")
        for n in range(rows // 2)
    ]
    stubs = [_process(f"S{n}") for n in range(rows - rows // 2)]
    one = _unit(processes=[_process("Web", "the web app"), *stubs], data_flows=flows)

    if rows > MAX_FLOW_ROWS:
        with pytest.raises(JoinFlowLimit, match="data flows"):
            assemble([one], {})
    else:
        assert len(assemble([one], {}).stubs) == rows - rows // 2


def test_a_flow_that_many_sections_state_counts_once():
    """F2, the probe: 51 sections that state the same 6 flows give 6 flows."""
    flows = [
        _flow("process:web", f"process:p{n}", "call", "the web app calls")
        for n in range(6)
    ]
    ends = [_process(f"P{n}", f"p{n}") for n in range(6)]
    units = [
        _unit(
            f"Doc {n}",
            processes=[_process("Web", "the web app"), *ends],
            data_flows=flows,
        )
        for n in range(51)
    ]

    assert len(assemble(units, {}).model(None).data_flows) == 6


def test_a_roster_over_its_limit_fails_the_job_with_a_typed_failure():
    """The job stores the kind and no text of a model, and its page says what
    to change."""
    assert failure_of(RuntimeError("extract failed")) is None
    error = RuntimeError("the node failed")
    error.__cause__ = JoinRosterLimit("over")

    failure = failure_of(error)

    assert failure == JobFailure(kind="join_roster_limit")
    assert "Split the system" in failure_line(failure, "Katra", None)


@pytest.mark.parametrize(
    ("error", "kind", "words"),
    [
        (JoinFlowLimit("over"), "join_flow_limit", "data flows"),
        (JoinInputLimit("over"), "join_input_limit", "input limit of the model"),
    ],
)
def test_each_join_limit_has_its_own_kind_and_words(error, kind, words):
    """F4: each cause names itself on the page."""
    raised = RuntimeError("the node failed")
    raised.__cause__ = error

    failure = failure_of(raised)

    assert failure == JobFailure(kind=kind)
    assert words in failure_line(failure, "Katra", None)


@pytest.mark.parametrize("kind", get_args(MergeFailureKind))
def test_a_merge_answer_that_gives_no_model_fails_the_job_with_a_typed_failure(kind):
    error = RuntimeError("the node failed")
    error.__cause__ = MergeAnswerFailed("no model", kind)

    failure = failure_of(error)

    assert failure == JobFailure(kind=kind)
    assert "Submit the analysis again" in failure_line(failure, "Katra", None)
