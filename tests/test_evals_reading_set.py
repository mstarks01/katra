"""The reading eval set: its entries load, a reading converts through the one
slug function, and the score and the gate read a reading from a fake model.
No test calls a model or runs the set."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from evals.harness import reading_set
from evals.harness.reading_set import (
    GATED_KINDS,
    READING_GATE,
    ReadingSetError,
    load_reading,
    load_readings,
    read_gate,
    reading_model,
    render,
    score_reading,
)
from evals.harness.reference import CorpusError, development_cases, load_corpus
from katra.readings import ImageRead, TypedDfd, flatten
from katra.system_model import (
    UNKNOWN,
    DataStore,
    ExternalEntity,
    SystemModel,
)

CORPUS = reading_set.CORPUS
CASE = "01-payments-checkout"
HOLDOUT = "21-partner-export-api"
PNG = b"\x89PNG\r\n\x1a\n"


def _entry(root: Path, name: str, entry: dict, *, image: str = "image.png") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "entry.json").write_text(json.dumps(entry), encoding="utf-8")
    (folder / image).write_bytes(PNG)
    return folder


def _type(element) -> str:
    if isinstance(element, ExternalEntity):
        return "external_entity"
    if isinstance(element, DataStore):
        return "data_store"
    return "process"


def fake_read(model: SystemModel, **changes) -> ImageRead:
    """What a fake model returns for an image of ``model``: each element, each
    trust boundary and each data flow, read whole. ``changes`` maps an
    element ID to the fields that the fake model reads differently."""
    zones = {zone.id: zone.name for zone in model.trust_boundaries}
    names = {element.id: element.name for element in model.zoned_elements()}
    nodes = []
    for element in model.zoned_elements():
        node = {
            "name": element.name,
            "technology": getattr(element, "technology", ""),
            "type": _type(element),
            "group": zones.get(element.trust_zone),
            "name_stated": True,
        }
        node.update(changes.get(element.id, {}))
        if node.get("drop"):
            continue
        nodes.append(node)
    kept = {node["name"] for node in nodes}
    return ImageRead.model_validate(
        {
            "outcome": "dfd",
            "nodes": nodes,
            "groups": [
                {
                    "name": zone.name,
                    "kind": "trust_zone",
                    "parent": None,
                    "name_stated": True,
                }
                for zone in model.trust_boundaries
            ],
            "edges": [
                {
                    "source": {"kind": "node", "name": names[flow.source]},
                    "target": {"kind": "node", "name": names[flow.destination]},
                    "direction": "one_way",
                    "data": flow.name,
                    "protocol": "" if flow.protocol == UNKNOWN else flow.protocol,
                }
                for flow in model.data_flows
                if {names[flow.source], names[flow.destination]} <= kept
            ],
        }
    )


@pytest.fixture
def case_entry(tmp_path):
    folder = tmp_path / "readings"
    _entry(folder, "01-checkout-export", {"kind": "export", "case": CASE})
    return load_reading(folder / "01-checkout-export", CORPUS)


class TestTheLoader:
    def test_a_case_answer_is_the_blessed_model_and_its_digest(self, case_entry):
        """A case ID answer reads the case's blessed model.json, and the entry
        records the SHA-256 of that file."""
        blessed = CORPUS / CASE / "model.json"
        assert (
            case_entry.answer_sha256 == hashlib.sha256(blessed.read_bytes()).hexdigest()
        )
        assert case_entry.case is not None and case_entry.case.id == CASE
        assert case_entry.answer == case_entry.case.model
        assert case_entry.gated
        assert case_entry.image_sha256 == hashlib.sha256(PNG).hexdigest()

    def test_a_model_json_beside_the_image_is_the_answer(self, tmp_path):
        """With no case ID, the model.json beside the image is the answer; the
        entry records its digest and does not gate."""
        folder = _entry(tmp_path / "r", "22-outside", {"kind": "export"})
        shutil.copy(CORPUS / CASE / "model.json", folder / "model.json")
        loaded = load_reading(folder, CORPUS)
        assert loaded.case is None
        assert (
            loaded.answer_sha256
            == hashlib.sha256((folder / "model.json").read_bytes()).hexdigest()
        )
        assert not loaded.gated

    @pytest.mark.parametrize(
        ("name", "entry", "files", "said"),
        [
            ("01-a", {"kind": "photo", "case": CASE}, {}, "kind"),
            ("01-a", {"kind": "export"}, {}, "holds no model.json"),
            (
                "01-a",
                {"kind": "export", "case": CASE},
                {"model.json": b"{}"},
                "one answer",
            ),
            ("01-a", {"kind": "export", "case": "99-no-case"}, {}, "no corpus case"),
            ("01-a", {"kind": "export", "case": "../corpus"}, {}, "case"),
            ("01-a", {"kind": "export", "case": CASE}, {"image.jpg": PNG}, "2 images"),
            ("1-a", {"kind": "export", "case": CASE}, {}, "<NN>-<slug>"),
            ("01-a", {"kind": "export", "case": CASE, "note": ""}, {}, "note"),
        ],
    )
    def test_an_entry_out_of_shape_is_refused(self, tmp_path, name, entry, files, said):
        """The kind is from the closed set, the answer is one case ID or one
        model.json, the folder holds one image, and the name is <NN>-<slug>."""
        folder = _entry(tmp_path / "r", name, entry)
        for file, data in files.items():
            (folder / file).write_bytes(data)
        with pytest.raises(ReadingSetError, match=said):
            load_reading(folder, CORPUS)

    def test_an_image_drawn_from_another_model_is_refused(self, tmp_path):
        """An entry that states the digest of the model its image shows loads
        while the answer has that digest, and is refused once the answer
        changes, with the command that draws the image again."""
        digest = hashlib.sha256((CORPUS / CASE / "model.json").read_bytes()).hexdigest()
        same = {"kind": "export", "case": CASE, "drawn_sha256": digest}
        assert load_reading(_entry(tmp_path / "r", "01-a", same), CORPUS).gated
        stale = {**same, "drawn_sha256": "0" * 64}
        with pytest.raises(ReadingSetError, match="build_reading_exports.py"):
            load_reading(_entry(tmp_path / "r", "01-b", stale), CORPUS)

    def test_an_entry_of_a_holdout_case_is_refused(self, tmp_path):
        """No diagnosis reads a holdout case, so an entry that names one is
        refused by name, as a replay of the case is."""
        entry = {"kind": "export", "case": HOLDOUT}
        with pytest.raises(CorpusError, match=f"{HOLDOUT} is a holdout"):
            load_reading(_entry(tmp_path / "r", "21-a", entry), CORPUS)

    def test_the_kinds_are_the_closed_set_and_two_gate(self):
        assert reading_set.ReadingKind.__args__ == (
            "export",
            "screenshot",
            "whiteboard",
            "network",
        )
        assert frozenset({"export", "screenshot"}) == GATED_KINDS


class TestTheConversion:
    def test_each_id_comes_from_the_one_deriver(self, monkeypatch):
        """The conversion takes the ID of each element, trust boundary and
        data flow from ``derive_element_id``."""
        derived = []
        real = reading_set.derive_element_id

        def spy(element):
            derived.append(real(element))
            return derived[-1]

        monkeypatch.setattr(reading_set, "derive_element_id", spy)
        model = load_corpus(CORPUS)[0].model
        converted = reading_model(fake_read(model))
        assert sorted(e.id for e in converted.model.elements()) == sorted(derived)
        assert len(derived) == len(model.elements())

    def test_a_whole_read_converts_to_the_ids_of_its_model(self):
        model = load_corpus(CORPUS)[0].model
        converted = reading_model(fake_read(model))
        assert {e.id for e in converted.model.elements()} >= {
            e.id for e in model.zoned_elements()
        } | {z.id for z in model.trust_boundaries}
        assert converted.dropped == ()
        assert converted.unknown_types == frozenset()

    def test_what_the_shape_cannot_hold_is_listed(self):
        """An ``unknown`` type converts to a process and is listed; a data
        flow of two directions or none is listed as undirected; a name with
        no slug and an open end convert to nothing and are listed."""
        dfd = TypedDfd.model_validate(
            {
                "trust_boundaries": [
                    {"name": "Cloud", "name_stated": True, "origin": "read"},
                    {"name": "Office", "name_stated": True, "origin": "read"},
                ],
                "elements": [
                    {
                        "name": "Box",
                        "technology": "",
                        "type": "unknown",
                        "trust_boundary": "Cloud",
                        "name_stated": False,
                        "origin": "read",
                    },
                    {
                        "name": "DB",
                        "technology": "Postgres",
                        "type": "data_store",
                        "trust_boundary": None,
                        "name_stated": True,
                        "origin": "read",
                    },
                    {
                        "name": "???",
                        "technology": "",
                        "type": "process",
                        "trust_boundary": None,
                        "name_stated": True,
                        "origin": "read",
                    },
                    {
                        "name": "A",
                        "technology": "",
                        "type": "process",
                        "trust_boundary": "Office",
                        "name_stated": True,
                        "origin": "read",
                    },
                    {
                        "name": "B",
                        "technology": "",
                        "type": "process",
                        "trust_boundary": "Office",
                        "name_stated": True,
                        "origin": "read",
                    },
                ],
                "data_flows": [
                    {
                        "source": {"kind": "element", "name": "Box"},
                        "destination": {"kind": "element", "name": "DB"},
                        "direction": "two_ways",
                        "data": "rows",
                        "protocol": "",
                        "origin": "read",
                    },
                    {
                        "source": {"kind": "element", "name": "Box"},
                        "destination": {"kind": "trust_boundary", "name": "Office"},
                        "direction": "one_way",
                        "data": "",
                        "protocol": "",
                        "origin": "read",
                    },
                ],
                "end_marks": [],
                "added_elements": [],
                "open_groups": [],
            }
        )
        converted = reading_model(dfd)
        assert converted.unknown_types == {"process:box"}
        assert converted.undirected == {"flow:process:box>store:db>rows"}
        assert converted.dropped == ("???", "Box -> Office: data flow")
        db = converted.model.get("store:db")
        assert db is not None and db.trust_zone == UNKNOWN

    def test_a_read_that_the_flatten_refuses_converts_to_an_empty_model(self):
        """A name of emoji alone has no text after the flatten removes the
        emoji, so the flatten refuses the read; the conversion lists the
        refusal and holds no element."""
        read = ImageRead.model_validate(
            {
                "outcome": "dfd",
                "nodes": [
                    {
                        "name": "\U0001f600",
                        "technology": "",
                        "type": "process",
                        "group": None,
                        "name_stated": True,
                    }
                ],
            }
        )
        converted = reading_model(read)
        assert converted.model == SystemModel()
        assert converted.dropped[0].startswith("the flatten refuses the read")

    def test_an_image_with_no_dfd_converts_to_an_empty_model(self):
        read = ImageRead(outcome="no_dfd", reason="not_a_diagram")
        assert reading_model(read).model == SystemModel()


class TestTheScore:
    def test_a_whole_reading_finds_everything(self, case_entry):
        score = score_reading(case_entry, fake_read(case_entry.answer))
        assert (
            len(score.found)
            == score.elements
            == len(case_entry.answer.zoned_elements())
        )
        assert score.flows_found == score.flows == len(case_entry.answer.data_flows)
        assert score.crossings_found == score.crossings > 0
        assert score.types == {"right": score.elements, "wrong": 0, "unknown": 0}
        assert score.zones == {"right": score.elements, "wrong": 0, "unknown": 0}
        assert score.extraction is not None
        assert score.extraction.missing == ()

    def test_an_unknown_type_or_zone_is_not_a_wrong_one(self, case_entry):
        """A reading that states no type or no zone of a found element is
        ``unknown``; a reading that states another one is wrong. Both still
        find the element."""
        store, entity = "store:orders-db", "entity:shopper"
        assert case_entry.answer.get(store) and case_entry.answer.get(entity)
        process = case_entry.answer.processes[0]
        read = fake_read(
            case_entry.answer,
            **{
                store: {"type": "unknown", "group": None},
                entity: {"type": "process"},
                process.id: {
                    "group": next(
                        z.name
                        for z in case_entry.answer.trust_boundaries
                        if z.id != process.trust_zone
                    )
                },
            },
        )
        score = score_reading(case_entry, read)
        assert len(score.found) == score.elements
        assert score.types == {"right": score.elements - 2, "wrong": 1, "unknown": 1}
        assert score.zones["unknown"] == 1
        assert score.zones["wrong"] >= 1
        assert score.wrong == 1 + score.zones["wrong"]
        assert score.flows_found == score.flows

    def test_a_missed_element_costs_it_and_its_flows(self, case_entry):
        entity = "entity:shopper"
        score = score_reading(
            case_entry, fake_read(case_entry.answer, **{entity: {"drop": True}})
        )
        lost = [
            flow
            for flow in case_entry.answer.data_flows
            if entity in (flow.source, flow.destination)
        ]
        assert entity not in score.found
        assert len(score.found) == score.elements - 1
        assert score.flows_found == score.flows - len(lost)

    def test_a_two_way_flow_finds_the_answer_in_either_order(self, case_entry):
        answer = case_entry.answer
        flow = answer.data_flows[0]
        read = fake_read(answer).model_dump()
        names = {e.id: e.name for e in answer.zoned_elements()}
        read["edges"][0].update(
            source={"kind": "node", "name": names[flow.destination]},
            target={"kind": "node", "name": names[flow.source]},
            direction="two_ways",
        )
        score = score_reading(case_entry, ImageRead.model_validate(read))
        assert score.flows_found == score.flows
        read["edges"][0]["direction"] = "one_way"
        score = score_reading(case_entry, ImageRead.model_validate(read))
        assert score.flows_found == score.flows - 1

    def test_a_typed_dfd_scores_as_its_image_read(self, case_entry):
        read = fake_read(case_entry.answer)
        assert (
            score_reading(case_entry, flatten(read)).found
            == score_reading(case_entry, read).found
        )


class TestTheGate:
    def test_the_gate_is_declared(self):
        assert READING_GATE.element_recall == 0.90
        assert READING_GATE.flow_recall == 0.80
        assert READING_GATE.wrong_share == 0.05

    def test_only_a_gated_entry_reads_the_gate(self, case_entry, tmp_path):
        """A whiteboard, a network diagram and an outside image are reported
        and do not gate; a set with no gated entry leaves the gate unread."""
        whiteboard = load_reading(
            _entry(tmp_path / "w", "02-board", {"kind": "whiteboard", "case": CASE}),
            CORPUS,
        )
        empty = ImageRead(outcome="no_dfd", reason="unreadable")
        reported = score_reading(whiteboard, empty)
        assert not reported.gated
        assert read_gate([reported], READING_GATE).passed is None
        whole = score_reading(case_entry, fake_read(case_entry.answer))
        reading = read_gate([whole, reported], READING_GATE)
        assert reading.entries == 1
        assert reading.passed is True
        assert reading.element_recall == 1.0
        text = render([whole, reported])
        assert "02-board" in text and "reported" in text
        assert "gate of 2026-12-06 over 1 gated entries: passes" in text

    def test_a_wrong_share_over_the_bound_fails(self, case_entry):
        answer = case_entry.answer
        retyped = {e.id: {"type": "data_store"} for e in answer.processes}
        score = score_reading(case_entry, fake_read(answer, **retyped))
        reading = read_gate([score], READING_GATE)
        assert reading.element_recall == 1.0
        assert reading.wrong_share is not None and reading.wrong_share > 0.05
        assert reading.passed is False


def test_the_committed_set_holds_an_export_of_each_development_case():
    """Each development case has one ``export`` entry whose image is a PNG
    drawn from the case's current blessed model, no holdout case has one, and
    every entry of the set loads."""
    loaded = load_readings()
    exports = [entry for entry in loaded if entry.kind == "export"]
    cases = {case.id for case in development_cases(load_corpus(CORPUS))}
    assert HOLDOUT not in cases
    assert sorted(e.case.id for e in exports if e.case) == sorted(cases)
    for entry in exports:
        drawn = json.loads((entry.image.parent / "entry.json").read_text())
        if entry.case is not None and entry.name == f"{entry.case.id}-export":
            assert drawn["drawn_sha256"] == entry.answer_sha256, entry.name
        assert entry.image.suffix == ".png"
        assert entry.image.read_bytes().startswith(PNG), entry.name


def test_the_command_scores_one_saved_read_for_each_entry(tmp_path, capsys):
    """``run.py readings --reads`` scores the read of each entry and reads the
    gate; a missing read refuses the command by its entry."""
    from evals.harness.run import main

    entries = load_readings()
    for entry in entries:
        (tmp_path / f"{entry.name}.json").write_text(
            fake_read(entry.answer).model_dump_json(), encoding="utf-8"
        )
    assert main(["readings", "--reads", str(tmp_path)]) == 0
    printed = capsys.readouterr().out
    assert f"over {len(entries)} gated entries: passes" in printed

    (tmp_path / f"{entries[-1].name}.json").unlink()
    assert main(["readings", "--reads", str(tmp_path)]) == 1
    assert entries[-1].name in capsys.readouterr().err


def test_a_rebuild_removes_only_the_export_of_a_case_that_is_no_development_case(
    tmp_path,
):
    """The export builder removes the export folder of a case that is no
    development case, such as a holdout case or a case that the corpus lost,
    and keeps every other entry, such as an owner's export of an outside
    diagram."""
    from evals.build_reading_exports import _stale

    lost = _entry(
        tmp_path, "98-gone-case-export", {"kind": "export", "case": "98-gone-case"}
    )
    kept = _entry(tmp_path, CASE + "-export", {"kind": "export", "case": CASE})
    owner = _entry(tmp_path, "22-drawio-export", {"kind": "export"})
    held_out = _entry(
        tmp_path, f"{HOLDOUT}-export", {"kind": "export", "case": HOLDOUT}
    )
    assert _stale(held_out, {CASE})
    assert _stale(lost, {CASE})
    assert not _stale(kept, {CASE})
    assert not _stale(owner, {CASE})
