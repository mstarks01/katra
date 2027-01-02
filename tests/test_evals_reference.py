"""``ReferenceThreat`` and the corpus loader.

The loader is checked against the shipped corpus, not a synthetic fixture:
fitting the real corpus layout is the requirement, and only the real files test
it. Fail-closed behaviour gets its own tempdir cases.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals import build_review_docs, verify_corpus
from evals.adversarial import model as adversarial
from evals.adversarial import verify as adversarial_verify
from evals.harness.identity import endpoint_form, endpoint_subset
from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import (
    MAX_CORPUS_SOURCE_BYTES,
    CaseMetadata,
    CorpusError,
    ReferenceThreat,
    case_graph,
    flows_by_case,
    load_case,
    load_corpus,
)
from evals.harness.sitting import SittingError, moved, read_records
from katra.claims import derive_severity_level
from katra.frameworks import PACKAGES
from katra.report import InputRef
from katra.resilience import MAX_SOURCE_BYTES_VAR
from katra.sources import Source
from katra.system_model import SystemModel, normalize_element_ids

STRIDE = PACKAGES["stride"]


@pytest.fixture(scope="module")
def corpus():
    return load_corpus(CORPUS_DIR)


def test_loads_every_shipped_case(corpus):
    assert len(corpus) == 22
    assert [case.id for case in corpus] == sorted(case.id for case in corpus)


# One near case per exemplar system, and the pairing is definitional rather
# than a judgement about resemblance: each near case's domain is the domain its
# exemplar system was written in. `docs/adr/0006-two-exemplar-systems.md` has
# the reasoning; the short version is that "near" means "an architecture the
# exemplars actually demonstrate", so adding an exemplar system without adding
# its near case leaves the delta measuring the wrong thing.
NEAR_CASES = ["01-payments-checkout", "02-iot-fleet-telemetry"]


def test_one_near_case_per_exemplar_system(corpus):
    # Without a near case there is nothing to subtract from, and the
    # exemplar-domain-bias delta is unmeasurable.
    near = [
        case.id
        for case in corpus
        if case.declaration("stride").exemplar_proximity == "near"
    ]
    assert near == NEAR_CASES


def test_the_near_cases_are_outnumbered_by_far_cases(corpus):
    """The delta compares two populations, so neither may be most of the corpus.

    A guard on the instrument rather than on the corpus: `far_recall` is what
    the honest question is asked of, and each near case taken out of the far
    population removes a case from it. At two of thirteen that is comfortable;
    the check exists so a third exemplar system cannot quietly make it not.
    """
    near = sum(
        1 for case in corpus if case.declaration("stride").exemplar_proximity == "near"
    )
    assert near * 2 < len(corpus) - near


def test_every_case_carries_must_find_references(corpus):
    for case in corpus:
        must_find = case.must_find_for("stride")
        assert must_find, f"{case.id} would make tier 2 recall vacuous"
        assert len(case.claims_for("stride")) >= len(must_find)


def test_references_span_every_lane(corpus):
    for case in corpus:
        lanes = {reference.category for reference in case.claims_for("stride")}
        assert lanes == set(STRIDE.lanes), f"{case.id} misses lanes"


def test_reference_severity_band_uses_shipped_arithmetic(corpus):
    for case in corpus:
        for reference in case.claims_for("stride"):
            assert reference.severity.level == derive_severity_level(
                reference.severity.likelihood, reference.severity.impact
            )


def test_blessed_models_are_small_enough_to_enumerate(corpus):
    """Ground truth is only exhaustively enumerable by a person on small systems.

    The band comes from ``verify_corpus`` rather than being spelled again here.
    Two readers of one rule disagree eventually, and a ceiling written in both
    places is the shape that lets them: move one and the corpus is legal to one
    reader and illegal to the other, with each reader's own test agreeing with
    it.
    """
    for case in corpus:
        assert (
            verify_corpus.MIN_ELEMENTS
            <= len(case.model.elements())
            <= verify_corpus.MAX_ELEMENTS
        )


def test_reference_threat_rejects_unknown_fields():
    with pytest.raises(ValueError):
        ReferenceThreat.model_validate(
            {
                "category": "spoofing",
                "affected_element_ids": ["entity:x"],
                "claim": "An attacker does a thing.",
                "tier": "must-find",
                "severity": {"likelihood": "high", "impact": "high"},
                "mitigations": [],  # a DraftThreat field, never graded here
            }
        )


def test_reference_threat_rejects_unknown_tier():
    with pytest.raises(ValueError):
        ReferenceThreat.model_validate(
            {
                "category": "spoofing",
                "affected_element_ids": ["entity:x"],
                "claim": "An attacker does a thing.",
                "tier": "nice-to-have",
                "severity": {"likelihood": "high", "impact": "high"},
            }
        )


_THREAT = {
    "category": "spoofing",
    "affected_element_ids": ["entity:x"],
    "claim": "An attacker does a thing.",
    "tier": "must-find",
    "severity": {"likelihood": "high", "impact": "high"},
}


def test_reference_threat_loads_an_action_verb():
    assert ReferenceThreat.model_validate(_THREAT | {"verb": "forge"}).verb == "forge"


def test_reference_threat_rejects_a_verb_outside_the_vocabulary():
    with pytest.raises(ValidationError, match="steal"):
        ReferenceThreat.model_validate(_THREAT | {"verb": "steal"})


def _copy_case(source: Path, destination: Path) -> Path:
    case_dir = destination / source.name
    case_dir.mkdir(parents=True)
    for name in ("source.md", "model.json", "case.json"):
        (case_dir / name).write_bytes((source / name).read_bytes())
    claims = case_dir / "claims"
    claims.mkdir()
    for path in (source / "claims").glob("*.json"):
        (claims / path.name).write_bytes(path.read_bytes())
    return case_dir


def test_dangling_element_reference_fails_closed(tmp_path):
    # Mirrors the exemplar lint: a reference citing an element the blessed
    # model lacks is unscoreable, and dropping it silently would lower the
    # recall denominator without anyone noticing.
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    claims_file = case_dir / "claims" / "stride.json"
    threats = json.loads(claims_file.read_text())
    threats[0]["affected_element_ids"] = ["process:does-not-exist"]
    claims_file.write_text(json.dumps(threats))

    with pytest.raises(CorpusError, match="absent from model.json"):
        load_case(case_dir)


def test_invalid_blessed_model_fails_closed(tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "02-iot-fleet-telemetry", tmp_path)
    model = json.loads((case_dir / "model.json").read_text())
    model["processes"][0]["trust_zone"] = "boundary:not-declared"
    (case_dir / "model.json").write_text(json.dumps(model))

    with pytest.raises(CorpusError, match="model.json is not valid"):
        load_case(case_dir)


def test_a_source_symlinked_out_of_the_case_is_refused_unread(tmp_path):
    """A stranger's corpus PR cannot make CI read a file out of the tree.

    `_load_sources` reads over an untrusted pull request tree in CI, so a
    `source.md` symlinked at `/proc/self/pagemap` -- or any path outside the
    case -- must be refused rather than followed. `is_file()` alone follows the
    link; the loader shares `sitting.moved`'s resolve-and-bound rule instead.
    """
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET\n", encoding="utf-8")
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    source = case_dir / "source.md"
    source.unlink()
    source.symlink_to(outside)

    with pytest.raises(CorpusError, match="inside the case directory"):
        load_case(case_dir)


def test_the_two_readers_agree_the_escaping_source_is_out(tmp_path):
    """The loader and the digest reader answer "outside" the same way.

    Tested against each other, not each against its own expectation: `moved`
    treats the escaping symlink as stale, and `load_case` refuses it. A change
    that relaxes one without the other fails here.
    """
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET\n", encoding="utf-8")
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    source = case_dir / "source.md"
    source.unlink()
    source.symlink_to(outside)

    assert moved(case_dir, {"source.md": "0" * 64}) == ["source.md"]
    with pytest.raises(CorpusError):
        load_case(case_dir)


def _escaping(shape: str, case_dir: Path, outside: Path) -> str:
    """A source name of ``case_dir`` that leads to ``outside``."""
    if shape == "symlink":
        (case_dir / "linked.md").symlink_to(outside)
        return "linked.md"
    return str(outside) if shape == "absolute" else f"../{outside.name}"


@pytest.mark.parametrize("shape", ["parent", "absolute", "symlink"])
def test_each_reader_of_a_declared_source_stays_in_the_case(shape, tmp_path):
    """The reading document, the corpus check and the adversarial corpus read
    a declared file through the loader's reader."""
    outside = tmp_path / "outside.md"
    outside.write_text("SECRET\n", encoding="utf-8")
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    meta = json.loads((case_dir / "case.json").read_text())
    meta["sources"][0]["file"] = _escaping(shape, case_dir, outside)
    (case_dir / "case.json").write_text(json.dumps(meta))

    for build in (build_review_docs.part_one_blocks, build_review_docs.build_doc):
        with pytest.raises(CorpusError, match="inside the case directory"):
            build(case_dir)
    with pytest.raises(CorpusError, match="inside the case directory"):
        build_review_docs.closing(case_dir, meta)
    assert set(verify_corpus.declared_sources(case_dir, meta).values()) == {""}
    assert any(
        "inside the case directory" in problem
        for problem in verify_corpus._check_sources(case_dir, meta)
    )
    with pytest.raises(CorpusError, match="inside the case directory"):
        verify_corpus.source_sha256(case_dir, meta["sources"][0]["file"])


@pytest.mark.parametrize("name", ["case.json", "model.json", "claims/stride.json"])
def test_the_reading_document_follows_no_link_out_of_the_case(name, tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    outside = tmp_path / "outside.json"
    (case_dir / name).rename(outside)
    (case_dir / name).symlink_to(outside)

    with pytest.raises(CorpusError, match="inside the case directory"):
        build_review_docs.build_doc(case_dir)


@pytest.mark.parametrize("shape", ["parent", "absolute", "symlink"])
def test_an_adversarial_case_reads_only_its_own_folder(shape, tmp_path, monkeypatch):
    outside = tmp_path / "outside.md"
    outside.write_text("SECRET\n", encoding="utf-8")
    kept = adversarial.load_adversarial_cases()[0]
    case_dir = tmp_path / kept.id
    case_dir.mkdir()
    monkeypatch.setattr(adversarial, "CASES_DIR", tmp_path)
    case = kept.model_copy(update={"source_file": _escaping(shape, case_dir, outside)})

    with pytest.raises(CorpusError, match="inside the case directory"):
        case.source_text()
    extra = adversarial.ExtraSource(
        file="extra.md", kind="description", label="Extra", sha256="0" * 64
    ).model_copy(update={"file": case.source_file})
    with pytest.raises(CorpusError, match="inside the case directory"):
        case.extra_text(extra)
    (case_dir / "case.json").write_text(case.model_dump_json(), encoding="utf-8")
    with pytest.raises(CorpusError, match="inside the case directory"):
        adversarial_verify.write_digests(tmp_path)


@pytest.mark.parametrize("name", ["case.json", "model.json", "claims/stride.json"])
def test_the_loader_follows_no_link_out_of_the_case(name, tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    outside = tmp_path / "outside.json"
    (case_dir / name).rename(outside)
    (case_dir / name).symlink_to(outside)

    with pytest.raises(CorpusError, match="inside the case directory"):
        load_case(case_dir)
    with pytest.raises(SittingError, match="not in the case directory"):
        read_records(case_dir, [name])


def test_a_digest_stamp_is_written_over_no_link(tmp_path, monkeypatch):
    """Each stamp command replaces a linked manifest, and its target stays."""
    corpus, cases = tmp_path / "corpus", tmp_path / "adversarial"
    corpus.mkdir()
    golden = _copy_case(CORPUS_DIR / "01-payments-checkout", corpus)
    kept = adversarial.load_adversarial_cases()[0]
    poisoned = cases / kept.id
    shutil.copytree(kept.directory, poisoned)
    monkeypatch.setattr(verify_corpus, "case_dirs", lambda: [golden])
    held = {}
    for case_dir in (golden, poisoned):
        manifest = case_dir / "case.json"
        outside = tmp_path / f"{case_dir.name}.json"
        raw = json.loads(manifest.read_text("utf-8")) | {"source_sha256": "0" * 64}
        outside.write_text(json.dumps(raw), encoding="utf-8")
        manifest.unlink()
        manifest.symlink_to(outside)
        held[manifest] = outside, outside.read_bytes()

    verify_corpus.write_shas()
    assert adversarial_verify.write_digests(cases) == [kept.id]

    for manifest, (outside, before) in held.items():
        assert outside.read_bytes() == before
        assert not manifest.is_symlink()
        assert json.loads(manifest.read_text("utf-8"))["source_sha256"] != "0" * 64


def test_the_reading_document_is_written_over_no_link(tmp_path, monkeypatch):
    """A document that is a symlink is replaced, and its target stays."""
    case_dir = _copy_case(CORPUS_DIR / "02-iot-fleet-telemetry", tmp_path)
    held = tmp_path / "held.txt"
    held.write_text("held\n", encoding="utf-8")
    document = case_dir / build_review_docs.GENERATED_DOCUMENT
    document.symlink_to(held)
    monkeypatch.setattr(build_review_docs, "documents", lambda: [case_dir])

    assert build_review_docs.main() == 0
    assert held.read_text(encoding="utf-8") == "held\n"
    assert document.read_text("utf-8") == build_review_docs.build_doc(case_dir)


def test_a_source_over_the_ceiling_is_refused_unread(tmp_path):
    """An oversize source raises rather than buffering the whole file.

    The bound turns a symlink to a very large readable file from an
    out-of-memory into a clean corpus error.
    """
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    (case_dir / "source.md").write_bytes(b"x" * (MAX_CORPUS_SOURCE_BYTES + 1))

    with pytest.raises(CorpusError, match="source ceiling"):
        load_case(case_dir)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("case.json", b"\xff\xfe not UTF-8", "is not UTF-8 text"),
        ("model.json", b"\xff\xfe not UTF-8", "is not UTF-8 text"),
        ("claims/stride.json", b"[" * 100_000, "nested too deep"),
        ("model.json", b"[" * 100_000, "nested too deep"),
        ("source.md", b"\xff\xfe not UTF-8", "is not UTF-8 text"),
    ],
    ids=["case-not-utf8", "model-not-utf8", "claims-deep", "model-deep", "source"],
)
def test_an_unreadable_corpus_file_is_a_corpus_error(name, content, message, tmp_path):
    """A corpus file that is not UTF-8 text, or JSON nested too deep to read,
    is a :class:`CorpusError` that names the file."""
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    (case_dir / name).write_bytes(content)

    with pytest.raises(CorpusError, match=f"{name.rsplit('/', 1)[-1]}.*{message}"):
        load_case(case_dir)


def test_missing_file_fails_closed(tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "03-batch-data-pipeline", tmp_path)
    (case_dir / "claims" / "stride.json").unlink()

    with pytest.raises(CorpusError, match="claims/stride.json does not exist"):
        load_case(case_dir)


def test_case_id_must_match_directory(tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "04-ml-inference-service", tmp_path)
    meta = json.loads((case_dir / "case.json").read_text())
    meta["id"] = "renamed"
    (case_dir / "case.json").write_text(json.dumps(meta))

    with pytest.raises(CorpusError, match="does not match the directory name"):
        load_case(case_dir)


def test_empty_corpus_fails_closed(tmp_path):
    with pytest.raises(CorpusError, match="no cases"):
        load_corpus(tmp_path)


def test_an_unknown_field_is_refused_by_name(tmp_path):
    """The refusal is a sentence the reader can act on, not a pydantic frame."""
    case_dir = _copy_case(CORPUS_DIR / "02-iot-fleet-telemetry", tmp_path)
    meta = json.loads((case_dir / "case.json").read_text())
    meta["reviewer"] = "ada"
    (case_dir / "case.json").write_text(json.dumps(meta))

    with pytest.raises(CorpusError, match="reviewer is not a field case.json has"):
        load_case(case_dir)


def test_a_field_with_a_wrong_value_still_names_the_field(tmp_path):
    """The plain form covers every rejection, not the extra field alone."""
    case_dir = _copy_case(CORPUS_DIR / "02-iot-fleet-telemetry", tmp_path)
    meta = json.loads((case_dir / "case.json").read_text())
    del meta["title"]
    (case_dir / "case.json").write_text(json.dumps(meta))

    with pytest.raises(CorpusError, match="title: Field required"):
        load_case(case_dir)


class TestCaseFlowsServesTheCitationsItIsAskedAbout:
    """``flows_by_case`` against an analysed model that renames a flow (#949).

    ``endpoint_form`` resolves a cited flow by looking its ID up in this map and
    keeps the raw ID when the lookup misses. A map holding only blessed flows
    therefore leaves an end-to-end candidate's citation opaque, so it matches
    nothing — and that is invisible in every mode that injects the blessed
    model, which is every scored sweep to date.
    """

    @staticmethod
    def _renamed(case):
        """The typed graph of the case's model with one flow's label changed and
        nothing else, with the ID of that flow before and after the change."""
        raw = case.model.model_dump(mode="json")
        blessed = raw["data_flows"][0]
        original = blessed["id"]
        source, destination = blessed["source"], blessed["destination"]
        blessed["name"] = f"{blessed['name']} differently put"
        model = normalize_element_ids(SystemModel.model_validate(raw))
        moved = next(
            flow
            for flow in model.data_flows
            if (flow.source, flow.destination) == (source, destination)
        )
        assert moved.id != original, "the fixture must actually move the ID"
        return case_graph(model), original, moved.id

    def test_a_renamed_flow_resolves_to_the_same_endpoints_as_the_blessed_one(self):
        corpus = load_corpus(CORPUS_DIR)
        case = corpus[0]
        analysed, blessed_id, renamed_id = self._renamed(case)

        flows = flows_by_case(corpus, {case.id: analysed})[case.id]

        assert flows[renamed_id] == flows[blessed_id]

    def test_without_the_analysed_model_the_renamed_id_is_unknown(self):
        """The defect, driven: the map cannot answer for the citation."""
        corpus = load_corpus(CORPUS_DIR)
        case = corpus[0]
        _, _, renamed_id = self._renamed(case)

        assert renamed_id not in flows_by_case(corpus)[case.id]

    def test_the_two_citations_then_carry_one_resolved_place(self):
        """What the identity rule reads, rather than what this function returns."""
        corpus = load_corpus(CORPUS_DIR)
        case = corpus[0]
        analysed, blessed_id, renamed_id = self._renamed(case)
        flows = flows_by_case(corpus, {case.id: analysed})[case.id]

        assert endpoint_form([blessed_id], flows) == endpoint_form([renamed_id], flows)
        # And without it, the candidate's citation stays opaque and cannot match.
        bare = flows_by_case(corpus)[case.id]
        assert endpoint_form([renamed_id], bare) == frozenset({renamed_id})

    def test_a_renamed_flow_is_one_place_with_the_flow_it_names(self):
        """ADR 0099: the rename is not a sibling of the blessed flow, so the
        place half of the identity rule matches a citation of one to the other."""
        corpus = load_corpus(CORPUS_DIR)
        case = corpus[0]
        analysed, blessed_id, renamed_id = self._renamed(case)

        flows = flows_by_case(corpus, {case.id: analysed})[case.id]

        assert endpoint_subset([blessed_id], [renamed_id], flows)

    def test_two_blessed_siblings_stay_two_places(self):
        """ADR 0061 still holds where the corpus itself draws two flows."""
        corpus = load_corpus(CORPUS_DIR)
        case, first, second = next(
            (case, one.id, other.id)
            for case in corpus
            for one in case.model.data_flows
            for other in case.model.data_flows
            if one.id < other.id
            and {one.source, one.destination} == {other.source, other.destination}
        )

        flows = flows_by_case(corpus, {case.id: case.graph()})[case.id]

        assert not endpoint_subset([first], [second], flows)

    def test_a_blessed_entry_wins_a_shared_id(self):
        """A collision resolves the reference against its own graph, never the
        extraction's — the substitution the identity module refuses."""
        corpus = load_corpus(CORPUS_DIR)
        case = corpus[0]
        blessed = case.model.data_flows[0]
        raw = case.model.model_dump(mode="json")
        # Same ID, endpoints swapped: a graph that disagrees about the flow.
        raw["data_flows"][0]["source"] = blessed.destination
        raw["data_flows"][0]["destination"] = blessed.source
        conflicting = SystemModel.model_validate(raw)

        flows = flows_by_case(corpus, {case.id: case_graph(conflicting)})[case.id]

        assert flows[blessed.id] == (blessed.source, blessed.destination)

    def test_a_case_with_no_analysed_model_is_unchanged(self):
        """Every other case's map is what it was, so one run cannot reach another."""
        corpus = load_corpus(CORPUS_DIR)
        analysed, _, _ = self._renamed(corpus[0])

        widened = flows_by_case(corpus, {corpus[0].id: analysed})
        bare = flows_by_case(corpus)

        assert [case.id for case in corpus[1:]]
        for case in corpus[1:]:
            assert widened[case.id] == bare[case.id]


#: A shipped case whose rulings file names reference 5.
RULED_CASE = "02-iot-fleet-telemetry"


def _ruled_case(tmp_path: Path, edit=lambda rulings: None) -> Path:
    case_dir = _copy_case(CORPUS_DIR / RULED_CASE, tmp_path)
    rulings = json.loads((CORPUS_DIR / RULED_CASE / "rulings.json").read_text())
    edit(rulings)
    (case_dir / "rulings.json").write_text(json.dumps(rulings))
    return case_dir


def test_a_ruled_reading_loads_beside_the_claim_it_names(tmp_path):
    case = load_case(_ruled_case(tmp_path))
    claim = case.stride_claims()[5]
    readings = case.stride_readings(5)
    assert readings[0] == (claim.verb, claim.affected_element_ids)
    assert len(readings) == 2


def test_a_case_without_rulings_reads_its_claims_alone(tmp_path):
    case = load_case(_copy_case(CORPUS_DIR / RULED_CASE, tmp_path))
    assert case.stride_readings(5) == (
        (case.stride_claims()[5].verb, case.stride_claims()[5].affected_element_ids),
    )


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda r: r["stride"][0]["reference"].update(verb="read"),
            "names 0 reference claims",
        ),
        (
            lambda r: r["stride"][0]["reading"].update(
                affected_element_ids=["process:does-not-exist"]
            ),
            "not in the model",
        ),
        (
            lambda r: r["stride"][0]["reading"].update(verb="flood"),
            "is not a repudiation verb",
        ),
        (
            lambda r: r["stride"][0]["reading"].update(verb="steal"),
            "steal",
        ),
        (lambda r: r.update(case="01-payments-checkout"), "names case"),
        (lambda r: r.update(asvs=[]), "rulings.json"),
    ],
    ids=[
        "claim-moved",
        "dangling-element",
        "verb-outside-lane",
        "verb-outside-vocabulary",
        "wrong-case",
        "asvs",
    ],
)
def test_a_ruling_that_no_longer_fits_its_claim_fails_closed(tmp_path, edit, message):
    with pytest.raises(CorpusError, match=message):
        load_case(_ruled_case(tmp_path, edit))


def _position(case_dir: Path, position: str = "outside") -> dict:
    """A position ruling on reference 5 of :data:`RULED_CASE`, by its own fields."""
    claim = load_case(case_dir).stride_claims()[5]
    return {
        "lane": claim.category,
        "reference": {
            "verb": claim.verb,
            "affected_element_ids": list(claim.affected_element_ids),
        },
        "position": position,
        "ruling": "The draft's attacker is the one the claim describes.",
        "reviewed_by": "mstarks01",
        "source": "a test",
    }


def test_a_ruled_position_loads_on_the_claim_it_names(tmp_path):
    case_dir = _ruled_case(tmp_path)
    ruled = _ruled_case(
        tmp_path / "ruled",
        lambda r: r.update(positions=[_position(case_dir)], any_positions=[]),
    )

    assert load_case(ruled).ruled_positions == {5: "outside"}
    assert 5 not in load_case(case_dir).ruled_positions


def _any_position(case_dir: Path) -> dict:
    """An any-position ruling on reference 5 of :data:`RULED_CASE`."""
    return {
        key: value for key, value in _position(case_dir).items() if key != "position"
    }


def test_an_any_position_ruling_loads_and_rules_no_position(tmp_path):
    case_dir = _ruled_case(tmp_path)
    ruled = _ruled_case(
        tmp_path / "ruled",
        lambda r: r.update(positions=[], any_positions=[_any_position(case_dir)]),
    )

    assert load_case(ruled).ruled_positions == {}


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda one, any_one: {"positions": [one], "any_positions": [any_one]},
            "a second position",
        ),
        (
            lambda one, any_one: {"positions": [], "any_positions": [any_one] * 2},
            "a second position",
        ),
        (
            lambda one, any_one: {
                "positions": [],
                "any_positions": [
                    {**any_one, "reference": {**any_one["reference"], "verb": "read"}}
                ],
            },
            "names 0 reference claims",
        ),
    ],
    ids=["position-and-any", "two-any", "claim-moved"],
)
def test_an_any_position_ruling_that_does_not_fit_fails_closed(tmp_path, edit, message):
    case_dir = _ruled_case(tmp_path)
    one, any_one = _position(case_dir), _any_position(case_dir)
    with pytest.raises(CorpusError, match=message):
        load_case(
            _ruled_case(tmp_path / "ruled", lambda r: r.update(edit(one, any_one)))
        )


@pytest.mark.parametrize(
    ("positions", "message"),
    [
        (lambda one: [one, {**one, "position": "on-path"}], "a second position"),
        (
            lambda one: [{**one, "reference": {**one["reference"], "verb": "read"}}],
            "names 0 reference claims",
        ),
        (lambda one: [{**one, "position": "inside"}], "rulings.json"),
    ],
    ids=["two-positions", "claim-moved", "unknown-position"],
)
def test_a_position_ruling_that_does_not_fit_fails_closed(tmp_path, positions, message):
    one = _position(_ruled_case(tmp_path))
    with pytest.raises(CorpusError, match=message):
        load_case(
            _ruled_case(
                tmp_path / "ruled",
                lambda r: r.update(positions=positions(one), any_positions=[]),
            )
        )


def test_a_repeated_source_label_is_refused_at_load(tmp_path):
    """The loader refuses the sources the service refuses: one rule, one reader."""
    case_dir = tmp_path / "16-library-lending-interview"
    shutil.copytree(CORPUS_DIR / case_dir.name, case_dir)
    meta = json.loads((case_dir / "case.json").read_text())
    meta["sources"][1]["label"] = meta["sources"][0]["label"]
    (case_dir / "case.json").write_text(json.dumps(meta))

    with pytest.raises(CorpusError, match="source labels must be unique"):
        load_case(case_dir)


def test_the_deployment_byte_limit_applies_at_load(tmp_path, monkeypatch):
    """The loader reads the limits the service reads, overrides included."""
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    monkeypatch.setenv(MAX_SOURCE_BYTES_VAR, "10")

    with pytest.raises(CorpusError, match="over the 10 byte limit"):
        load_case(case_dir)


@pytest.mark.parametrize(
    "title",
    ["Payments", "  Payments  ", "Payments\n", "   ", "Pay\u202ements", "x" * 500],
)
def test_the_case_title_and_the_report_name_agree(title):
    """The case title and a report's system name answer one rule alike.

    Tested against each other, so a title the loader accepts is a name the
    report accepts, and a title that would fail the report fails at load.
    """
    meta = json.loads((CORPUS_DIR / "01-payments-checkout" / "case.json").read_text())
    source = Source(kind="description", label="System description", text="x")

    def accepts(build) -> bool:
        try:
            build()
        except ValidationError:
            return False
        return True

    assert accepts(lambda: CaseMetadata.model_validate({**meta, "title": title})) == (
        accepts(lambda: InputRef.of(system_name=title, sources=[source]))
    )


def test_a_padded_title_is_refused_at_load(tmp_path):
    case_dir = _copy_case(CORPUS_DIR / "01-payments-checkout", tmp_path)
    meta = json.loads((case_dir / "case.json").read_text())
    meta["title"] = "  Payments  "
    (case_dir / "case.json").write_text(json.dumps(meta))

    with pytest.raises(CorpusError, match="title"):
        load_case(case_dir)
