"""CI lints over every package's local corpus.

A corpus is retrieved by rule ID out of a closed table on the **Framework
Package**, and the two halves are edited in different files — a document on
disk, its applicability in code. Nothing in the runtime notices when they
disagree: a document nobody selects is simply never read, and a table entry
naming a file that does not exist raises at the first job that fires the rule,
which is a live failure for a repository edit.

The package gate (:func:`~katra.frameworks.validate_package`) checks both
directions: each document a table names is on disk, each document on disk is
in a table, and each rule a table names is a rule of the package.
:func:`test_each_package_passes_the_gate` runs it for each package. The checks
here are the structure the composition depends on, the rule that each rule
retrieves something, the rule that the count cap drops no matched document, and
the token caps that bound the text of each lane.

**Over :data:`~katra.frameworks.PACKAGES`, not over one directory.**
Both packages ship a corpus and every check below runs over both, so a new
package's corpus is linted with no edit here (#272). A check that names one
package's directory would leave another package's documents unlinted.
"""

from __future__ import annotations

import pytest

from evals.harness.paths import REPO_ROOT
from katra.frameworks import PACKAGES, FrameworkName, validate_package
from katra.knowledge import MAX_DOCUMENTS
from katra.markdown_loader import (
    MarkdownLoader,
    estimate_tokens,
    split_sections,
)
from tests.source_tree import MODEL_TEXT, source_files

pytestmark = pytest.mark.lint

FRAMEWORKS_DIR = REPO_ROOT / "frameworks"

# A note's three fixed H2 sections, in order — the same three a domain pack
# carries, because a note is the same kind of thing selected a different way:
# when it applies, what to ask, and what it may not be used for.
NOTE_SECTION_HEADINGS = ("When this applies", "What to look for", "Guardrails")

# A case's five, which are the shape the issue that asked for the library
# named: the architecture pattern, the threat considered, the ruling, the
# reasoning, and the evidence that decided it. "Ruling" is third rather than
# last on purpose — a reader who stops after two sections has the answer.
CASE_SECTION_HEADINGS = ("Pattern", "Considered", "Ruling", "Why", "What decided it")

# Per document, and deliberately not in ``katra.token_caps``. That
# table alarms on drift over the *static* instruction, where a file growing is
# only a thing to look at. These two are a real ceiling: a note rides in the
# job-varying block, lanes retrieve independently, and what one job sends is
# this number times MAX_DOCUMENTS times the lanes that fired. The two halves bound
# one retrieval, so they belong beside each other and answer to ADR 0008.
NOTE_TOKEN_CAP = 700
CASE_TOKEN_CAP = 700

# What one lane may add to its instruction by retrieving, at every cap at once.
# It has no room above the present caps, so raising MAX_DOCUMENTS or a token cap
# is a decision somebody makes here.
RETRIEVED_CORPUS_CEILING = 4200


def documents(framework: str, kind: str) -> list[str]:
    """The document stems on disk for one package's notes or cases."""
    directory = FRAMEWORKS_DIR / framework / kind
    return sorted(
        path.stem
        for path in source_files(*MODEL_TEXT, suffixes=(".md",))
        if path.parent == directory
    )


def loader_for(framework: str) -> MarkdownLoader:
    return MarkdownLoader(FRAMEWORKS_DIR / framework)


#: ``(framework, kind, name)`` for every document any package ships, so the
#: per-document checks parametrize across the registry rather than one tree.
ALL_DOCUMENTS = [
    (framework, kind, name)
    for framework in PACKAGES
    for kind in ("notes", "cases")
    for name in documents(framework, kind)
]
NOTE_DOCUMENTS = [entry for entry in ALL_DOCUMENTS if entry[1] == "notes"]
CASE_DOCUMENTS = [entry for entry in ALL_DOCUMENTS if entry[1] == "cases"]


def document_id(entry: tuple[str, str, str]) -> str:
    framework, _, name = entry
    return f"{framework}/{name}"


@pytest.mark.parametrize("framework", list(PACKAGES))
def test_each_package_passes_the_gate(framework):
    """The gate holds the corpus tables and the files to each other."""
    validate_package(PACKAGES[framework], FRAMEWORKS_DIR / framework)


@pytest.mark.parametrize("framework", list(PACKAGES))
def test_every_rule_can_retrieve_something(framework):
    """A lead with no reference material behind it is a gap in the corpus.

    Not a hard requirement of the design — retrieval is allowed to return
    nothing — but a corpus is written against the rule table as it stands,
    so a rule with neither a note nor a case means one was added and its
    material was not.
    """
    package = PACKAGES[framework]
    rule_ids = {rule.rule_id for rule in package.rules}
    assert rule_ids <= package.knowledge.rule_ids(), (
        f"no material for: {sorted(rule_ids - package.knowledge.rule_ids())}"
    )


class TestDocumentStructure:
    """Composition concatenates these files verbatim, so shape is contract."""

    @pytest.mark.parametrize("entry", NOTE_DOCUMENTS, ids=document_id)
    def test_a_note_has_the_three_fixed_sections_in_order(self, entry):
        framework, _, name = entry
        sections = split_sections(loader_for(framework).load(f"notes/{name}"))
        assert tuple(sections) == NOTE_SECTION_HEADINGS

    @pytest.mark.parametrize("entry", CASE_DOCUMENTS, ids=document_id)
    def test_a_case_has_the_five_fixed_sections_in_order(self, entry):
        framework, _, name = entry
        sections = split_sections(loader_for(framework).load(f"cases/{name}"))
        assert tuple(sections) == CASE_SECTION_HEADINGS

    @pytest.mark.parametrize("entry", NOTE_DOCUMENTS, ids=document_id)
    def test_a_note_says_it_is_not_evidence(self, entry):
        """The one sentence every note must carry.

        A retrieved note reads exactly like the System Model block above it
        unless something says otherwise, and the prompt saying so once is
        weaker than each document saying so where it is read.
        """
        framework, _, name = entry
        sections = split_sections(loader_for(framework).load(f"notes/{name}"))
        assert "not evidence" in sections["Guardrails"].lower()

    @pytest.mark.parametrize("entry", CASE_DOCUMENTS, ids=document_id)
    def test_a_case_states_its_ruling_in_one_word(self, entry):
        """Accepted or rejected, at the top, in the section named for it."""
        framework, _, name = entry
        sections = split_sections(loader_for(framework).load(f"cases/{name}"))
        assert sections["Ruling"].lower().startswith(("accepted", "rejected"))

    @pytest.mark.parametrize("framework", list(PACKAGES))
    def test_the_library_carries_rejections_as_well_as_findings(self, framework):
        """Half the reason the library exists.

        Exemplars are finished drafts, so every one of them ends in a claim. A
        corpus that only showed accepted reasoning would teach the same lesson
        twice and leave "investigate and reject" — the outcome the candidate
        design calls the system working — with no worked example at all.

        A package shipping no cases has no library to hold to this. That is the
        vacuous reading rather than a pass: it says nothing about whether the
        package should ship one.
        """
        names = documents(framework, "cases")
        if not names:
            pytest.skip(f"{framework} ships no worked cases")
        rulings = [
            split_sections(loader_for(framework).load(f"cases/{name}"))[
                "Ruling"
            ].lower()
            for name in names
        ]
        assert any(ruling.startswith("rejected") for ruling in rulings)


class TestBudget:
    """Lanes retrieve independently; a document's cost is paid per lane."""

    @pytest.mark.parametrize("kind", ["notes", "cases"])
    @pytest.mark.parametrize("framework", list(PACKAGES))
    def test_the_count_cap_drops_no_document(self, framework: FrameworkName, kind: str):
        """No lane can match more documents than the cap, on any model.

        Each rule of a lane fires here at once, so the count is the most that
        a lane can match. It includes the rules that read only the assertion
        catalog, which fire on no corpus case. A lane over the cap would lose a
        document that its own rules name, and no Report shows that loss.
        """
        package = PACKAGES[framework]
        dropped = {}
        for lane in package.lanes:
            rules = {rule.rule_id for rule in package.rules if rule.lane == lane}
            matched = [
                document
                for document, names in getattr(package.knowledge, kind).items()
                if rules.intersection(names)
            ]
            if len(matched) > MAX_DOCUMENTS:
                dropped[lane] = matched

        assert not dropped, (
            f"these lanes can match more than {MAX_DOCUMENTS} {kind}: {dropped}."
            " Raise MAX_DOCUMENTS, or let fewer documents name the rules of the lane."
        )

    @pytest.mark.parametrize("entry", NOTE_DOCUMENTS, ids=document_id)
    def test_a_note_is_within_its_cap(self, entry):
        framework, _, name = entry
        text = loader_for(framework).load(f"notes/{name}")
        assert estimate_tokens(text) <= NOTE_TOKEN_CAP

    @pytest.mark.parametrize("entry", CASE_DOCUMENTS, ids=document_id)
    def test_a_case_is_within_its_cap(self, entry):
        framework, _, name = entry
        text = loader_for(framework).load(f"cases/{name}")
        assert estimate_tokens(text) <= CASE_TOKEN_CAP

    def test_the_worst_lane_retrieves_under_the_ceiling(self):
        """What one lane's retrieved corpus can carry, at every cap at once.

        Retrieval is capped per lane rather than per corpus, so this is the real
        number: the most notes and the most cases, each at its own cap. The ceiling is
        stated here rather than derived from the domain-pack cap. That cap is
        a drift alarm (ADR 0016) and moves when a pack is edited, which is not
        a reason for a retrieval ceiling to move.

        Per lane, so it does not move when a package declares more lanes: ASVS's
        17 lanes each carry this ceiling and none of them carries it 17 times.
        """
        worst = MAX_DOCUMENTS * (NOTE_TOKEN_CAP + CASE_TOKEN_CAP)
        assert worst <= RETRIEVED_CORPUS_CEILING
