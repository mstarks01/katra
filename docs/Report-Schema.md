# Report Schema

A successful analysis returns a `Report` from `katra.report`. The
report keeps the result and the system model it was based on in one payload.
Code verifies that referenced element IDs exist, boundary crossings match the
embedded model, summary counts match the claims, and the framework blocks match
the job's request. A report that fails those checks cannot be constructed.

This structural consistency is useful but limited. It does not establish that
the extraction or security judgement is correct. Start with
[Concepts](Concepts.md) for the plain-language meaning of the fields below.

Get one from either [the engine](Integration-Guide.md) (`outcome.report`) or the
[`/v1/jobs/{id}/report`](HTTP-API.md) endpoint.

## Seeing one rendered

Run the [web app](Web-App.md) — [First-Run](First-Run.md) step 3. It renders a
real report of your own: finding cards, a severity summary, the extracted DFD,
and the per-node provenance panel.

There is no checked-in static sample report. The local app renders the current
schema directly from a real run.

## One envelope, N framework blocks

A job names the security frameworks it wants (`frameworks`, required and
non-empty — see [HTTP-API](HTTP-API.md)), and the report answers **exactly that
set**. The envelope carries what the job and the shared system model are; each
framework's own findings sit in its own block under `analyses`.

```python
class Report:
    schema_version: str  # "4.13"
    disclaimer: str  # the SERVICE's: AI-generated, not human-reviewed
    job: Job  # id, status="completed", timestamps, revise_rounds, frameworks
    input: InputRef  # system_name + one ref per submitted source
    nodes: list[
        NodeRun
    ]  # per-node model, execution fingerprint, duration_ms, token usage
    sampling: dict[str, dict]  # per-tier resolved decoding params (provenance)
    system_model: SystemModel  # the ONE canonical model every framework ran on
    # each control field holds {state, detail}; state is stated | absent | unknown
    boundary_crossings: list[BoundaryCrossing]
    shared_element_names: list[
        SharedElementName
    ]  # different-typed elements sharing one name slug
    analyst_added: list[str]  # IDs of the items the analyst added to a confirmed reading
    unbased_controls: (
        list[UnbasedControl] | None
    )  # stated controls no word of their Source states; null before 4.2
    unbased_attributes: (
        list[UnbasedAttribute] | None
    )  # stated technology or protocol values no Source states; null before 4.3
    elements_analyzed: int
    model_repair: ModelRepair | None  # what the repair pass could change, and did
    assertions: (
        AssertionRecord | None
    )  # the assertion catalog the lanes read, and the rows refused
    analysis_context: (
        AnalysisContext | None
    )  # what informed the analysis (never what proves it)
    analyses: list[FrameworkAnalysis]  # one block per framework, in the job's own order
    execution: ExecutionEnvelope | None  # identity version, served trust, build versions
```

**A field sits where the thing it describes sits.** A field that describes the
job or the shared model sits on the envelope. A field that describes one
framework's output sits on the block. `analysis_context` follows the same rule: the
instruction digest describes the built graph and the domain packs describe the
model, so both sit on the envelope, while `fired_rules`,
`candidate_rules_version` and `knowledge_docs` name *one package's* rules, their
version and what they retrieved, so they sit on the block.

**`analyses` is an ordered list, not a map.** It is ordered by the job's own
selection, and the envelope re-checks that the blocks answer exactly the
frameworks the job named — a report that answered half a selection would make
every consumer check which half it holds.

**One shared model, never a second copy of it.** The alternative — one whole
report per framework — was refused because it duplicates nine fields including
the largest block after the findings, and nothing could check that two embedded
copies of one model agreed.

### A framework block

```python
class FrameworkAnalysis:
    framework: str  # "asvs" | "stride" — the name the job selected
    framework_version: str  # the ruleset version that produced these claims
    disclaimer: str  # the PACKAGE's: what this framework's claims assert
    claims: list[RuledClaim]  # the actionable findings
    mitigated_claims: list[RuledClaim]  # findings a Control row covers
    rejected_claims: list[RuledClaim]  # the audit trail of drafts the critic ruled out
    scope: list[ScopeEntry]  # units this framework considered and raised nothing about
    applicability: list[ApplicabilityEntry]  # whether each selected unit applies
    coverage: list[LaneCoverage]  # per-lane account of what each agent was offered
    quotes_checked: bool | None  # whether the quote check ran; null before 3.5
    unverified_grounds: list[UnverifiedGround]
    unreconciled_rulings: list[
        UnreconciledRuling
    ]  # how the first critic pass failed, before the re-ask
    repaired_quotes: list[RepairedQuote]
    unresolved_references: list[UnresolvedReference]
    unresolved_mentions: list[UnresolvedMention]
    unresolved_evidence: list[UnresolvedEvidence]
    answered_candidates: (
        list[AnsweredCandidate] | None
    )  # the candidates each claim answers, as the agent stated them
    unresolved_candidates: list[UnresolvedCandidate]  # candidate IDs that named none
    unknown_claim_identities: list[UnknownClaimIdentity]
    dropped_claims: list[DroppedClaim]
    returned_claims: list[ReturnedClaim]  # kept, no row covers it, unit deferred
    mitigating_rows: list[MitigatingRow]  # {claim_id, control, unit}; one or more per mitigated claim
    claim_sources: list[ClaimSources] | None  # the Sources each claim rests on; null before 4.2
    fired_rules: list[str]  # this package's deterministic rules that matched
    candidate_rules_version: int | None  # the version of those rules; null before 4.13
    knowledge_docs: list[str]  # local-corpus documents those rules retrieved
    catalog_leads: int | None  # leads only the assertion catalog gave; null with no pass
    summary: BlockSummary
```

`claims` holds the actionable findings; `rejected_claims` is the audit trail.
`mitigated_claims` holds each finding the critic kept that a ticked row of an
applied Control covers, and `mitigating_rows` names each row that covers one
(ADR 0172). Code decides coverage with no model call: a row covers a finding
on the finest unit only (one ASVS requirement, one STRIDE category), where the
Control's scope names an element or a trust boundary of the finding, or is the
whole application. A covered finding sits in no other array, and the report
lists it under "Mitigation applied". The service verifies no Control. All three
arrays are the same type — placement is decided by the verdict and by the
rows.

**Two disclaimers, and they say different things.** The envelope's is about the
*service*; a block's is about *that framework* — what its claims assert. The two
stop being one sentence the moment a report carries a framework that rules on
requirement applicability rather than on attacks.

**A block may narrow its arrays.** STRIDE's block is a `StrideAnalysis`, whose
`claims` are `Threat`s and whose `summary` carries `by_category` and
`by_severity`. A consumer that does not know a framework reads the base shape —
an ID, the `(framework, version)` pair, a title, a description, the elements and
the grounds — which is the honest outcome and what the viewer's fallback card
renders.

### A claim

`Claim` is the neutral supertype: **exactly what the service constructs on an
agent's behalf, plus what says which framework the conclusion is of.** Anything
a framework *judges* — a category, a severity, a mitigation — belongs to that
framework's own record.

```python
class Claim:
    id: str  # unique within its own block
    framework: str  # which framework this is a conclusion of
    framework_version: str  # required, non-empty
    title: str
    description: str
    affected_element_ids: list[str]  # element IDs in system_model — always resolve
    verb: ActionVerb | None  # the action; a package with an open claim set requires it
    grounds: list[Ground]  # why it was raised — at least one, never empty


class RuledClaim(Claim):
    verdict: Verdict  # the critic's ruling
```

**`(framework, framework_version)` is one pair and both halves are required.** A
framework identifier with no version is uninterpretable one release later — the
standard a claim cites may renumber every requirement between major releases, and
nothing recovers the intent from an old report.

**`id` has no shared grammar.** Each package composes its own from its own ID
rule, so it is unique within its block and says nothing across blocks: two
packages composing `S-01` are naming two different claims, not colliding.

**`affected_element_ids` may be empty on the base**, because a framework can
raise a claim about a property of code rather than a position in the graph. The
referential check still runs over whatever IDs are there. STRIDE narrows it to
require at least one.

### STRIDE's own record

```python
class Threat(RuledClaim):
    category: StrideCategory  # spoofing | tampering | repudiation | ...
    attacker_position: AttackerPosition | None  # outside | on-path | ...
    severity: Severity
    mitigations: list[Mitigation]  # {summary, detail}
    confidence: Rating | None  # low | medium | high (critic-calibrated)
    recommendation: RecommendationReading | None  # {sound, note}
```

Six fields, and nothing else. `attacker_position` is where the attacker stands
when it acts: `outside`, `on-path`, `storage-copy`, `in-component` or
`authorized-principal`. It is `null` only on a stored threat that holds no
position. `confidence` is `null` only on a threat that
code rejected for its lane, because nobody rated it. `recommendation` is the
critic's reading of the threat's `mitigations`. It is `null` where the critic
made none, and on every rejected threat.

Category letters: `S` spoofing, `T` tampering, `R` repudiation,
`I` information-disclosure, `D` denial-of-service, `E` elevation-of-privilege.
A threat's `id` carries its category letter — **composed by the service** from
the package's own ID rule, and stamped with the lane in the same call, so the
letter and the lane cannot disagree. Nothing re-validates the composed string,
because a check would hide a bad composition rather than catch it.

`StrideAnalysis` adds `missing_mitigations` to the block, and its `summary` adds
`by_category`, `by_severity` and `by_severity_confirmed` to the neutral three
counts. The severity map is cut twice on purpose. A block's claims are the
confirmed and the `needs-info` together, and the rubric rates a claim resting on
an unstated control *as if the control were absent* — so a conditional claim can
reach the top band on a fact nobody described, and one pooled map let "three
critical" read as three settled findings. Subtract for the conditional count
rather than reading a third map that could disagree with these two.

### ASVS's own record

```python
class RequirementRuling(RuledClaim):
    chapter: AsvsChapter  # encoding-and-sanitization | authentication | ...
    direction: Literal["", "gap", "question", "excluded"] = ""
```

Two fields, and nothing else. `direction` is the lane's statement of what the
claim is: a gap, a question or an exclusion. The service copies it from the
lane's proposal, which must state one, so `""` appears only on a claim read
back from a report that does not carry the field. **ASVS grades nothing**: no
severity, no confidence and no mitigation, so the package carries no
`severity_rubric.md` and the block's `summary` adds `by_chapter` alone. A claim's `id` is the standard's own
version-safe reference — `v5.0.0-1.2.5` — composed by the service from the lane's
chapter number and the `<section>.<requirement>` key the agent supplied, so the
chapter in the ID, in the lane and in the record cannot disagree.

`affected_element_ids` is **empty on most ASVS claims**, and that is correct
rather than a gap: the majority of the standard's requirements address a coding
practice with no position in the graph, which is why the neutral `Claim` allows
an empty list where STRIDE narrows it.

**An ASVS claim never reports a pass.** `confirmed` means the requirement applies
and the input does not show it satisfied; `needs-info` means the input does not
settle it; `rejected` with `rejected_because` of `evidence` means the requirement does not apply; a rejection for `reasoning` or `lane` answers nothing about it, and the requirement stays listed in `scope` as `not-raised`. Verification needs
source code, configuration and the people who built the system, and a job here
carries prose. See
[ADR 0013](adr/0013-asvs-rules-applicability-and-never-a-pass.md).

`AsvsAnalysis` adds one more field to the block:

```python
    level: 1 | 2 | 3  # the requirement set this run was ruled against
```

It arrives from the job's own options, which the report also carries on `job`,
and it makes the block self-contained: a reader holding one block can tell which
requirement set produced the answer, and the block's own checks verify that every
requirement in that set appears exactly once. **A level-filtered run rules on the
standard's own cumulative set for that level**, and no output of one is a compliance result.

### `scope` — what a framework considered and raised nothing about

```python
class ScopeEntry:
    unit: str  # the requirement, lane or unit considered
    state: "not-raised" | "not-applicable" | "undecidable" | "needs-other-evidence"
    reason: str  # required unless applicable
    needs: (
        str  # the kind of evidence that would settle it; set iff needs-other-evidence
    )
```

A framework whose own presence tests rule a unit out has to **say so**: dropping
it silently leaves a reader unable to tell "considered and cleared" from "never
looked". The complement is not derived — every unit appears.

**Four states, and none is a weaker spelling of another.**

- `not-applicable` — the unit does not apply to a system of this shape. A
  finished answer, with the reason: either the framework's **Precondition**
  refused the model, or the package's own rules ruled the unit out before its
  lane ran. A draft the lane files on such a unit anyway is refused at the
  fan-in and listed in `dropped_claims`. **No shipped package rules a unit out
  this way.** A package may not rule a unit out from vocabulary, because
  absence of a word is not absence of the thing (ADR 0027). The hook is for a
  package that can refute a unit from a *stated* fact.
- `undecidable` — the framework's **Precondition** could not tell whether the
  framework applies to this system at all, so no lane ran. The remedy is more
  input, which is why it is not folded into `not-applicable`.
- `not-raised` — no lane filed a claim on the unit. A fact about the output,
  not a verdict that the unit applies: the lanes were handed the unit and
  filed nothing, and nothing in the report certifies that they weighed it.
  Where the package's own rule applied the unit, the entry says so in its
  reason, so a reader can tell a gap in the output from an open question.
- `needs-other-evidence` — a lane raised the unit, and the service withheld
  the claim because settling it needs evidence of a kind the job does not
  carry: `code`, `config` or `people`, where a job carries `prose`. The
  kind sits in `needs` as a field rather than a phrase in `reason`, so a reader
  can group by it. The answer is actionable by supplying that kind of input.

Every state but `not-raised` must state a reason, which is the rule `Verdict`
already applies to its two non-confirmed states. `needs` is set if and only if
the state is `needs-other-evidence`.

**The unit is the framework's own.** The neutral answer is the lane, because a
lane is the only unit the service knows without reading a catalog it does not
own. A package that holds one answers in its own units instead: an ASVS block
lists requirement identifiers, which at level 1 is 70 entries and at level 3 is
345. Every requirement in the selected level is either a claim in the block or an
entry here.

A framework whose **Precondition** refuses the system fills this list and nothing
else. Its block carries no claims and no coverage, and every unit appears here in
the precondition's own state with its reason: `not-applicable` when the
framework does not apply to a system of this shape, `undecidable` when the input
never said. The two stay apart as states, not only as reasons, because the
remedy differs. A refusal is not a job failure — a job naming two frameworks, one
of them refused, still carries the other's analysis.

**How `schema_version` moves.** A new field with a default keeps the version:
a consumer that reads the fields it already knows is unaffected, and a stored
report without the field loads with the default. A new field without a default,
a removed field or a renamed field needs a bump, because a stored report that
lacks the field, or holds a field the model refuses, no longer loads. A change
to the *meaning* or the *spelling* of a value in the report also needs a bump,
because a consumer cannot detect that change from the fields it reads. A removed
value and a narrower limit on what a field may contain need a bump too. One bump
covers a whole cutover, however many changes it carries.

**Compare the whole version, not its first number.** A bump of the second number
can change a value that you read. The service itself parses the parts of a stored
job that the version covers only where the two versions are equal. Before you
read a report of another version, read each entry between the two versions in
[Schema versions](#schema-versions).

**The version does not cover the values that the service reads from a job of any
version.** `RECORD_FIELDS` in `src/katra/jobs.py` marks their fields `always`.
They include the validation issue codes, the job statuses, the event kinds, the
failure kinds and the certification fields. A change to one of them does not
move the version. A stored job that holds a removed value is unreadable
([ADR 0095](adr/0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md)).

**There is no compatibility adapter, and that is the policy rather than an
omission.** `Report` keeps `extra="forbid"`, so it refuses a report that holds a
field it does not know, and a consumer learns at the first parse. An
adapter would turn that refusal into a translation, and a translated report
carries guarantees it was never written under. So an old report is readable by
the version that wrote it and by nothing else, and a reader who needs both keeps
both.

That is also the whole answer for the assertion layer. It is part of 3.0, so
each 3.0 report carries the field — `assertions: null` means a deployment that
ran no pass, never a file with no such field. A load refuses an assertion record
whose catalog holds a row with a predicate that the registry does not hold. The
refusal names the index, the subject and the predicate of the row. A load also
refuses an assertion record of another `projection_version` or of another
`scope_rule_version`, and a block of another `candidate_rules_version`. Each
refusal names the two versions. A load refuses a block with no
`candidate_rules_version` where `answered_candidates` or `unresolved_candidates`
holds an entry.

[Schema versions](#schema-versions), at the end of this page, states what each
version holds.

## What ties a report to its submission

`InputRef` ties the report to what was submitted without carrying the text:

```python
class SourceRef:
    kind: str  # description | transcript
    label: str  # the citation key an element citation's label names
    sha256: str  # digest of that one source's text


class InputRef:
    system_name: str
    sources: list[SourceRef]  # one per submitted source, in submitted order
    source_sha256: str  # aggregate, taken over the refs above
```

The aggregate is computed **over the refs**, not over the concatenated text, so
it stays recomputable from the report alone — the refs are in the report, the
text never is.

Every element in `system_model` carries `citations`, a list of the quotes it
cites. Each citation has `excerpt` (a verbatim quote), `label` (which source
the *quote* came from — it always names one of the refs above), and an
optional `speaker` (who said it, where the text attributes it). `speaker` is a
separate field precisely so a name can be stripped; a name inside a verbatim
excerpt cannot be. An element of a job of one `extract` call holds one
citation. An element that the merge of a job in sections builds holds the
citation of each section that states it, in section order
([ADR 0174](adr/0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md)):

```python
class Citation:
    excerpt: str  # the shortest span of the source that names the element
    label: str  # the Source the excerpt came from
    speaker: str  # who spoke the excerpt, or ""
```

A model writes the quote of an element as three fields, `source_excerpt`,
`source_label` and `source_speaker`, and the service holds them as one
citation.

`system_model.dropped_stubs` lists each **Stub** that the merge of a job in
sections dropped: an element that a section named and did not describe, which
the join matched to no cited element. The model never holds an uncited
element, so each flow that ran to the stub is dropped too:

```python
class DroppedStub:
    name: str  # the name that the section wrote
    element_type: str  # the ID prefix: "entity", "process" or "store"
    label: str  # the Source of the section
    flows: list[str]  # the name of each flow that ran to the stub
```

`system_model.stripped_stubs` lists each stub on which a section wrote values
other than its name, its type and its `kind`. Code kept the stub and removed
those values:

```python
class StrippedStub:
    name: str  # the name that the section wrote
    element_type: str  # the ID prefix: "entity", "process" or "store"
    label: str  # the Source of the section
    attributes: list[str]  # the name of each field whose value code removed
```

`system_model.dropped_citations` lists each citation that the repair pass did
not read and that the model after the repair does not hold. The repair reads
one citation of an element. Code removes another citation of that element that
the gate refused, because the repair could not mend it. The other citations of
an element also go where the repair removed the element, or gave it a new name
that code cannot follow. Code cannot tell these two apart, so it records both.
Where `model_repair.scope` is `whole`, code follows no new ID:

```python
class DroppedCitation:
    element_id: str  # the element that held it; for "element-removed", its ID before the repair
    citation: int  # its index in the element's citations before the repair
    label: str  # the Source it cited
    code: str  # the code of the issue that refused it, or "element-removed"
```

`system_model.answered` lists each attribute that a submitter's answer settled,
as an `element_id` and an `attribute`. The report leaves the list out where it
is empty. The projection of the catalog writes no attribute that it names
([ADR 0180](adr/0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md)).

`system_model.extracted_values` holds the value that extraction wrote on each
attribute that code writes, from a projection of the catalog or from an answer:

```python
class ExtractedValue:
    element_id: str
    attribute: str
    value: str  # the extracted value as text; it can equal the present value
```

The list also names the `notes` of an element that an answer writes a note on.
The report leaves the list out where it is empty. An attribute that the list
does not name holds the extracted value itself. A follow-up keeps the value of
the first extraction. A `value` is submitted text, as an excerpt is.

`assertions.projections` holds what the job did with each projection of the
catalog, in the order of the element and the attribute:

```python
class ProjectionOutcome:
    element_id: str
    attribute: str
    status: str  # applied | qualified | guarded | held-back | rejected | answered
    gate_codes: list[str]  # the codes of the validity gate, only on "rejected"
```

The proposed value, the reason and the assertion IDs of a projection are not in
the record, because `project` in `src/katra/assertions.py` gives them from
`assertions.catalog`. The effective value is the value of the attribute in
`system_model`. A load refuses a report whose record is missing, or does not
agree with the catalog and the model. A load cannot detect a change of an
extracted `value`, because the report holds that value only once.

`system_model.covering_zone` is the ID of the zone that code wrote to cover
the system, where no section of a merge states a zone, or `null`. That zone
cites no quote, its `kind` is `other`, an Assumption on its `kind` says that
code wrote it, and it holds no element that no Source places. An element's `notes` may
also quote submitted words — a speaker's hedge, or two sources disagreeing —
so both fields ship raw caller text in the report JSON, as does every `quote`
ground on a claim.

### Grounds — why the finding was raised

Every threat carries at least one `Ground`: the evidence the category agent that
drafted it says justifies it. `grounds` is never empty, and has no maximum.

**Chosen by an agent, constructed by the service.** A category agent names the
facts it relied on — an ID from the evidence catalog the service derives from
the validated model, or a quoted span and the source it came from — and the
service builds these records from that selection. No model writes a `Ground`,
which is why the flat encoding below is safe: the conditional relationship
between `kind` and the fields it requires never has to survive a schema
compiler. See [ADR 0004](adr/0004-evidence-references.md).

```python
class Ground:
    kind: (
        "quote"
        | "unknown-attribute"
        | "absent-attribute"
        | "derived-fact"
        | "absent-element"
        | "assertion"
        | "unknown-assertion"
    )
    text: str  # quote: the verbatim span, ≤1000 chars
    source_label: str  # quote: names one of input.sources
    element_id: str  # either attribute kind: resolves in system_model
    attribute: str  # either attribute kind: the attribute relied on
    flow_id: str  # derived-fact: a data flow in system_model
    term: str  # absent-element: a word no element's text names
    assertion: str  # either assertion kind: a row's identity in assertions.catalog
```

| `kind` | Carries | Reads as |
| --- | --- | --- |
| `quote` | `text` + `source_label` | the submitter's own words said this |
| `unknown-attribute` | `element_id` + `attribute` | this fact is open, so the threat stands unrefuted: the input never stated it, or the rows' projection qualifies it while the field still states a value |
| `absent-attribute` | `element_id` + `attribute` | the input states this control is not there, unless the unscoped assertion rows that state its value (the answers alone, where a submitter's answer makes it) all state the opposite, or the rows' projection qualifies it while the field still states a value |
| `derived-fact` | `flow_id` | this flow's boundary crossing is the fact relied on |
| `absent-element` | `term` | no element's text names this thing |
| `assertion` | `assertion` | the sources state this fact, and the model does not carry it in a field: it has no field for it, or the row is scoped, one of two compatible values, or a row whose value the model does not hold, unless the model's attribute states the opposite of the rows that state its value and no submitter's answer makes that value |
| `unknown-assertion` | `assertion` | an open row: the sources left it open, or another row disputes it, where the model has no field for it or where its projection qualifies the field and the field still states a value; or the model's attribute states the opposite of the rows that state its value, and no submitter's answer makes that value |

An `assertion` ground is a reference on the same terms as a `derived-fact`: it
names a row in `assertions.catalog` by the row's computed identity, and the
row's subject, predicate, value, basis, scope and support spans are read there.
On load the report checks the row is one the catalog *settles* — it holds a
value rather than `unknown`, its basis is support of some kind, no assessment
set it aside, and no other row disagrees at its subject, predicate and scope —
and that the embedded model's attribute does not state the opposite of the
rows that state its value, unless a submitter's answer makes that value, and
refuses the report otherwise. A
report whose `assertions` is `None` settles nothing, so a claim citing one is
refused the way a claim citing a crossing the model does not derive is.

**One flat model, not a discriminated union.** Fields belonging to the other
kinds are empty strings, and a record carrying a field its own kind does not
claim is rejected on construction rather than tolerated — so a consumer may read
the fields its `kind` names and ignore the rest. Why the shape is flat rather
than a tagged union, which it should be, is
[ADR 0002](adr/0002-finding-level-attribution.md).

**The two attribute kinds carry identical fields and different facts**, so a
consumer must switch on `kind` rather than on which fields are populated.
`unknown-attribute` is a question the submission left open — the threat resting
on it is conditional and typically routes to `needs-info`. `absent-attribute`
is the submission answering that question with *no*: `authentication` holds
`{"state": "absent", "detail": "accepted by network position"}`. Folding the
two would report a control the
input described as missing as a gap in the description
([ADR 0012](adr/0012-the-catalog-carries-a-stated-absence.md)).

A `derived-fact` names the flow and **never copies the zones it crosses**: they
recompute from `boundary_crossings`, which the report already carries, so a
renderer resolves them locally and there is no second copy to disagree with the
first. A crossing there carries `assumed_endpoints` as well as its two zones —
the endpoints whose `trust_zone` extraction inferred rather than read, empty
when the input stated both. It is derived from the embedded model's own
`assumptions` list, so the envelope check that the crossings are the derived
ones covers it too
([ADR 0032](adr/0032-a-derived-crossing-names-an-inferred-zone.md)). A `quote`'s `source_label` always names one of the `SourceRef`s in
`input.sources` — but the report never carries the source *text*, so a quote is
checkable against its origin only by whoever holds the submission.

The service does that check itself, at merge time, against the bytes that were
submitted: a quote is matched to the source it names through a fixed ladder
(whitespace runs collapse, typography and case fold, `…` marks an elision,
inline markdown is ignored). It proves a quote is **present**, never that it
supports the finding — that judgement stays the critic's.

```python
class UnverifiedGround:
    claim_id: str  # the claim it was a ground of, unique within this block
    text: str  # the quote as the agent wrote it
    source_label: str  # the Source it named
    reason: str
```

A quote that could not be found **leaves the claim's grounds, and this mark
keeps it**: the check proves the named source does not hold it, so it supports
nothing, and the reader still sees what the agent cited
([ADR 0157](adr/0157-code-refuses-what-it-can-prove-wrong-and-marks-the-rest.md)).
A report written before 4.2 keeps the quote in `grounds` and holds its
`index` there. A load reads such a block in the 4.2 shape: it removes the
quote from `grounds` and copies it into the mark. A claim
where *nothing* verified is dropped and recorded in
[`dropped_claims`](#dropped_claims--claims-the-service-dropped-for-a-fault-in-one-entry)
instead. So an entry in this list means "one citation on an otherwise justified
finding did not match", which is worth showing a reader and is not grounds for
hiding the finding. The list is also empty when no source text was available to
check against, so it is evidence of a *failed* check, never of a check having
run. The block's `quotes_checked` says whether the check ran. Where it is
`false`, no quote in the block was checked, and a quote with no mark is
unchecked, not verified. It is `null` only on a block written before 3.5. Read
such a block as unchecked, because no value says that a check ran.

## `unresolved_evidence` — references the catalog does not hold

```python
class UnresolvedEvidence:
    claim_id: str  # the claim that cited it
    reference: str  # the reference as written, e.g. "unknown:flow:ghost:authentication"
```

The [evidence catalog](#grounds--why-the-finding-was-raised) is closed and
derived, so a reference outside it names no fact and **no ground can be built
from it**. That is what separates this from `unverified_grounds`: an unverified
quote is a real ground whose text the service could not find, and it still
renders. Here there is nothing to render, so the entry is dropped and this mark
is the only trace.

**Marked per reference, dropped per claim.** A threat citing three facts, one
of them composed, is still justified by the two that resolve. A threat whose
evidence resolves to *nothing at all* has no justification left and is dropped
into [`dropped_claims`](#dropped_claims--claims-the-service-dropped-for-a-fault-in-one-entry),
because `grounds` is `min_length=1` and a finding resting on nothing is what
this schema refuses to represent. A dropped claim gets no entry here: this list
names a claim the block carries, and the groundless mark names the references
instead.

An unresolved reference costs its own entry, never the job. Agents compose
well-formed references — correct grammar, plausible element IDs, absent from the
set — and discarding the analysis of every lane because one threat named one fact
that does not exist is the trade `unresolved_mentions` refuses to make. See
[ADR 0009](adr/0009-a-bad-reference-costs-its-entry.md).

A returned job does not mean that every citation resolved. Read this list for
the references that did not.

## `answered_candidates` — the leads a claim answers, as the agent stated them

```python
class AnsweredCandidate:
    claim_id: str
    rule_id: str  # the candidate rule that fired
    element_ids: list[str]  # the elements it fired on, in the order of the rule


class UnresolvedCandidate:
    claim_id: str
    reference: str  # the ID as written, cut to 300 characters
    cause: str  # unknown | other-target-batch | over-limit
```

A lane agent reads the [candidates](#coverage--what-each-lane-was-offered) of its
lane and can say which ones a claim answers. Each entry of `answered_candidates`
is one such statement, for a claim in `claims`, `mitigated_claims` or
`rejected_claims`. Code checked that the agent read the candidate. **Code did not
check that the candidate led to the claim**, so read an entry as the word of the
agent. It is never evidence: `grounds` alone supports a claim, no critic reads
the entry, and a claim with no entry has equal standing.

`rule_id` and `element_ids` name one candidate in the lane of the claim. To read
its facts, its scopes and its open comparisons, compute the candidates again from
`system_model` and `assertions.catalog`, under `candidate_rules_version`
(`katra.report_marks.answered_leads`).

`answered_candidates` is `null` on a block with no record of the links, such as
the block of a report from before the field or of a stub. An empty list says that
no claim of the block names a candidate.

An ID that names no candidate of the call is dropped, and the claim stays as it
is. `unresolved_candidates` holds it with its cause: `unknown` names no
candidate of the lane, `other-target-batch` names one that only another call of
the lane read, and `over-limit` stands for each ID past the first 20 of a claim,
where the IDs of another call come last.
A text that the service does not store reads "(a text that this service does not
store)". See
[ADR 0185](adr/0185-a-lane-agent-states-which-candidates-a-claim-answers.md).

## `repaired_quotes` — quotes rewritten to the source's own span

```python
class RepairedQuote:
    claim_id: str  # the claim carrying it
    index: int  # position in that claim's `grounds` list
    written: str  # what the agent wrote
    similarity: float  # the ratio that licensed the replacement
    moved: list[str]  # what the span changed: "negation", "number", or nothing
    scan_complete: bool | None  # did the rung rank every window; None if not recorded
```

The ladder refused what the agent wrote, and the repair rung
(`katra.grounding.faithful_repair`) found a window of the named
source near enough to hand back, with no negation or number changed. The ground
carries that window — the submitter's words, whitespace collapsed — and this
mark carries the agent's, so the substitution is on the record. A repaired quote
verifies, so an entry here is never also in `unverified_grounds`.

The rung never accepts the agent's words: it replaces them. What can go wrong is
a replacement that says something different from what the claim rests on.
`moved` is the mechanical part of that: the negation tokens and the number
tokens of the two texts, compared as multisets. The rung refuses a span that
moves either, so the fan-in writes an empty `moved`, and an archived report can
carry `negation` or `number` (ADR 0130). It is computed from `written` and the
ground's text and checked against them on load. `similarity` says how near the
span was and never whether it supports the claim. The critic reads the replaced
span with `written` and `moved` beside it, and the viewer shows the difference
to a reader. `scan_complete` is `False` where the work budget or a deadline
stopped the scan before every window was ranked, so the span is the best found
by then. See [ADR 0018](adr/0018-the-repair-rung.md) and [ADR
0130](adr/0130-a-quote-repair-that-moves-a-negation-or-a-number-is-refused.md).

## `returned_claims` — claims a Control row kept that went back to the deferred set

```python
class ReturnedClaim:
    claim_id: str  # the claim the critic kept that no row covers
    unit: str  # the unit, now listed needs-other-evidence
    needs: str  # the kind of evidence the unit needs
```

A Control row keeps the unit it names from the deferred set, so a finding on it
can reach the critic and then the coverage rule (ADR 0172). Where the critic
keeps the draft and no row covers it, the job still carries no evidence of the
kind the unit needs. The claim leaves `claims`, and the unit is listed
`needs-other-evidence` with its kind.

## `dropped_claims` — claims the service dropped for a fault in one entry

```python
class DroppedClaim:
    claim_id: str  # the claim the service dropped
    title: str  # what the agent called the finding
    reason: str  # which fault, in the agent's own words
    cause: DropCause | None  # which fault, from a closed set; None before 4.8
```

One list for every reason a claim is dropped. `cause` names the reason from a
closed set, and code reads it. `reason` says it in words, bounded to 500
characters, and repeats what was wrong — the quote not found, the references
not held, the element IDs not in the model, the schema error — because nothing
else persists a draft. The causes are:

- `unsupported`: the package refuses the proposal on its own terms;
- `proposal-schema`: the proposal failed its own schema: a verb outside the
  closed set, a severity value the enum does not hold, neither a reference nor
  a quote;
- `outside-catalog`: every reference it cited is outside the catalog;
- `unverified-grounds`: no ground verifies: its only grounds are quotes the
  source it names does not contain, or name a source the job does not carry;
- `absent-elements`: every element it named in `affected_element_ids` is
  absent from the model;
- `unreached-elements`: its grounds reach no element it named;
- `untargeted`: it names no target of its record, such as a claim on trust
  zones alone;
- `off-element-facts`: it cites only facts about none of its elements;
- `duplicate-id`: its ID repeats an earlier draft's in the same framework;
- `ruled-out-unit`: the rules of its package settled its unit as not
  applicable;
- `ruled-in-unit`: it rules out a unit that the rules of its framework say
  applies;
- `other-target-batch`: it names a target of another target batch of its
  lane and none of its own.

`cause` is `null` only on a report written before schema 4.8.

Like `unknown_claim_identities`, the `claim_id` is deliberately absent from
`claims` and `rejected_claims`, and `title` is the only trace of what was found.
A proposal whose ID key was unreadable is keyed `<framework>:<lane>:proposal-<n>`.

None of these fails the job. See
[ADR 0017](adr/0017-a-groundless-claim-costs-its-entry.md) and
[ADR 0019](adr/0019-one-entry-never-costs-the-job.md).

## `unresolved_references` — element IDs a claim named that do not exist

```python
class UnresolvedReference:
    claim_id: str  # the claim that named it
    element_id: str  # the ID as written, e.g. "process:web-api"
    reason: str  # empty: not in the model; otherwise why an existing ID was dropped
```

The structural twin of `unresolved_mentions`: an ID in `affected_element_ids`
rather than in prose. The reference is dropped from the claim and recorded here,
and the claim stands on the elements that resolved. A claim that named elements
and lost every one is in `dropped_claims` instead.

`reason` is empty when the model does not contain the ID. It reads `more than
two hops from every place the claim's grounds name` when the ID exists and the
claim's own grounds do not reach it. One hop takes a cited flow to its two
endpoints, and a cited element to its flows and their far ends; the bound is
two such hops, and nothing further. A
claim resting on quotes alone is bounded by the IDs its own description cites,
with no hop. Reach belongs in the description; `affected_element_ids` is what
the action lands on.

## `unresolved_mentions` — IDs the prose cites that do not exist

A threat names the elements it acts on twice: structurally in
`affected_element_ids`, and in prose inside `description`, which the analyze
prompt asks agents to write with element and flow IDs cited inline. The two are
checked differently on purpose.

```python
class UnresolvedMention:
    claim_id: str  # the claim whose description cites it
    mention: str  # the ID as written, e.g. "process:web-api"
```

A structural reference that does not resolve is dropped from the claim and
recorded in `unresolved_references`; a claim left naming nothing is dropped. The
same ID written into the argument is **marked** here, for the reason an
unfindable quote is: merge has no re-ask path, and a whole report is too much to
trade for a mistyped ID in a sentence.

The mark is worth more than typo-catching. The analyze prompt is built around a
single worked exemplar system and uses a section to tell the agent never to
cite that system's IDs. A description arguing about `process:web-api` in a job
whose model has no such element is that contamination reaching the one field a
reader reads as ordinary analysis.

Detection is deliberately narrow: a token has to open with one of the five real
type prefixes and a colon, a shape ordinary English does not produce
(`"Process: the web app"` has a space and is not a mention). It errs toward
missing a citation rather than flagging prose, which is the right way round for
a mark that annotates a finding a human will read.

## `missing_mitigations` — findings with nothing to do about them

`mitigations` may be empty, but the prompt licenses that for exactly one case:
the threat is conditional on an `unknown`, and no countermeasure can be named
without first learning that fact.

```python
class MissingMitigation:
    claim_id: str  # the threat offering no countermeasure
```

That case is mechanically recognizable, so the report distinguishes it. A
threat triggered by an `unknown` carries an `unknown-attribute` ground —
the trigger dictates the branch — so an empty `mitigations` list *with* such a
ground is the licensed case and is not marked. An empty list *without* one is,
and an `absent-attribute` ground does not license one: the fact is already in
hand, so a countermeasure can always be named.

This is a **completeness** signal, not a correctness one, which is why it is a
mark rather than a failure: a finding with no recommended action is still a
finding. What it buys a reader is the ability to see which findings arrived
with nothing to do about them, and to tell those apart from the ones that
correctly said "answer this unknown first".

## `shared_element_names` — one name, two types

An element ID is `type:name-slug`, so a model that records one real thing twice
— once as `process:web-app`, once as `store:web-app` — holds two *distinct*
IDs. The validity gate's `duplicate-id` rule compares whole IDs and passes the
pair. `extract.md` tells the transcriber "nothing gets two types", and this is
what that rule is about.

```python
class SharedElementName:
    name_slug: str  # the slug both elements normalize to
    element_ids: list[str]  # the two or more IDs that share it
```

**Why a mark and not a gate failure.** The gate has exactly one severity —
every `ValidationIssue` is fatal, and an empty list *is* the definition of
ready-for-analysis the graph routes on — and this does not deserve that,
because it is not always wrong. A system can legitimately run a process and
keep a store of the same name. Failing extraction on the pair would reject a
valid model, and would use `repair`'s single pass to tell a transcriber to
rename something correct. So it is reported to the reader and to nobody else:
it never reaches `repair`, which is told to change nothing the issues do not
cite.

Only zoned elements are compared — external entities, processes and data
stores. A trust boundary is a zone rather than a thing in the system, and a
flow's ID is built from its endpoints rather than from a bare type-and-name
pair. Same-type collisions never appear here: two elements of one type sharing
a name hold the same ID, which is `duplicate-id`'s to report.

This is the first mark about the **model** rather than about the threats, which
is why it carries element IDs and no `claim_id` — and why it sits on the
envelope beside the model it describes rather than on any block. It is
recomputable from the
report's own embedded `system_model`, by design.

## `analyst_added` — the items that the analyst added to a reading

A list of Element IDs. Each names an element of `system_model` (an external
entity, a process, a data store, a trust boundary or a data flow) that the
analyst added to a confirmed **Reading** of the job, where no other item of the
job's readings has that name. Another Source, such as a description or a Mermaid
diagram, can still describe the element. Code decides the list (`katra.report_marks.analyst_added`),
and no model does.

- The server decides the `origin` of each item of a reading, and a request
  cannot set it. The store keeps the draft that `flatten` wrote from the
  model's read, and each edit and each confirm sets `read` where that draft
  holds the item and `added` where it does not
  (`katra.reading_origins.decided_origins`). An element or a trust boundary
  is held where the draft holds one of the same Element ID; a change of an
  element's type keeps it, and a new name does not. A name with no slug
  matches its exact text. A data flow is held where the draft runs each
  direction that it runs between the same two elements. An open end of the
  draft can be each element in its trust boundary or plain group, so an end
  that the analyst points at one of them stays held. An item matches each
  draft item of its key, so a second item of one key is `read` too; the
  mark then gives neither a mark. In the same way, one draft flow with an
  open end matches each element in its trust boundary or plain group, so
  each of several flows that the analyst draws from it to those elements is
  `read`, and none gets a mark.
- An element or a trust boundary gets the mark where exactly one item of the
  job's confirmed readings carries its Element ID, from `reading_element_id`,
  and that item has the `origin` `added`.
- A data flow gets the mark where exactly one data flow of the readings runs
  between the Element IDs of its two ends, and that flow has the `origin`
  `added`. A `one_way` flow runs in its direction, and a `two_ways` or `none`
  flow runs either way (`katra.validation.arrow_pairs`, which the gate also
  reads). A reading's flow has no label, so its two ends are the part of its
  flow identity that a reading holds.
- The gate pairs a reading's element with each model element of its name, of
  any type. So a second item of the same name blocks the mark, whatever its
  type, `unknown` too. A second flow of the readings that can be the data flow
  blocks it, and so does a reading flow that can be two data flows of the
  model. A missing mark is the safe error; a wrong mark is not.

The report page lists each item under "Added by the analyst", and the
Markdown export lists it under "Marks on the system model". The readings stay
out of the report, so a load checks only that each ID names an element of
`system_model`. The field defaults to an empty list, so the schema version
stays 4.3, as for `SourceRef.image` in
[ADR 0164](adr/0164-a-reading-is-a-row-in-both-uploads.md).

## `unbased_controls` — stated controls that no source states

```python
class UnbasedControl:
    element_id: str
    attribute: str  # authentication | encryption_in_transit | encryption_at_rest
    value: str  # the stated value
    source_label: str  # the Source the element's citation cites
    tokens: list[str]  # the words the check searched that Source for
```

The validity gate reads each stated control against the Source its element
cites (`katra.basis.unbased_controls`). A value that shares no word with that
Source gets this mark, which the report page shows beside the attribute as
"No source states this control". It is a mark and never a refusal: a word
match is not proof, so a person judges it
([ADR 0157](adr/0157-code-refuses-what-it-can-prove-wrong-and-marks-the-rest.md)).
The report keeps a mark only where `system_model` still states that value, and
its load check refuses any other mark. It is `null` where no gate read the
job's sources: a report written before 4.2, or a run that started from a
model.

## `unbased_attributes` — stated technology or protocol values that no source states

```python
class UnbasedAttribute:
    element_id: str
    attribute: str  # technology | protocol
    value: str  # the stated value
    source_label: str  # the Source the element's citation cites
    tokens: list[str]  # the words the check searched that Source for
```

The validity gate reads each stated `technology` and `protocol` against the
Source its element cites (`katra.basis.read_attributes`). A value gets this
mark where that Source holds none of its words and none of their equivalent
names, and no Assumption covers that element and that attribute. The report
page shows it beside the attribute as "No source states this value". It is a
mark and never a refusal
([ADR 0159](adr/0159-a-stated-technology-or-protocol-that-no-source-states-gets-a-mark.md)).
The report keeps a mark only where `system_model` still states that value with
no Assumption, and its load check refuses any other mark. It is `null` where
no gate read the job's sources: a report written before 4.3, or a run that
started from a model.

## `claim_sources` — the Sources each claim rests on

```python
class ClaimSources:
    claim_id: str
    quoted: list[str]  # Sources that the claim's quotes, or its rows' spans, name
    cited: list[str]  # other Sources that the excerpts of its cited elements quote
```

The report page and the exports show it beside each claim as "Based on:
<Source>", with "element cited from <Source>" for `cited`, and one line for
each Source that some findings rest on alone. Neither is a warning. Each block
carries it for `claims` and then `rejected_claims`, and the report checks it
against its one reader (`katra.report_marks.claim_sources`) on load. It is
`null` on a block written before 4.2.

## `model_repair` — what the repair pass was allowed to change

```python
class ModelRepair:
    scope: str  # "elements" or "whole"
    implicated: list[str]  # the elements the repair was allowed to change
    restored: list[str]  # elements the repair changed anyway, put back
```

`None` where no repair pass ran. The repair prompt asks for no change to an
element outside the scope, and the revalidate gate enforces it. When every
issue named an element, `scope` is `elements`, and `implicated` holds those
elements. After the repair, code compares the element IDs with those of the
model the issues were computed against. An element has a new ID where one added
element has the same name and another type, or, for a trust boundary, cites the
same quote. Each flow through it, and each element in it, then moves to the new
ID. Where the repair removed an element, or gave it a name that code cannot
follow, `implicated` also holds each flow through it. The repair may change the
elements of `implicated` and add elements, and every other element is restored
from the model the issues were computed against. `implicated` holds the IDs of
that model. `restored` holds the ID in the final model of each element that the
repair returned with a change.
When an issue named no element, a fault over the whole object, `scope` is
`whole` and nothing is restored, because no narrower patch could answer it. A
report whose `nodes` name the repair node and carry `None` here holds no
record of the repair.

## `coverage` — what each lane was offered

A claim count says how much a lane agent found. It cannot say whether a lane
that found nothing had examined the system and cleared it, or had never looked
at half of it. `coverage` carries one row **per lane** — every lane the package
declares, including one that filed nothing. A lane is a package's own unit, so
for STRIDE that is a category; the row is keyed by the lane slug rather
than by a category, because the categories are one package's lane list rather
than a fact about the report.

```python
class LaneCoverage:
    lane: str  # the lane slug the package declares
    drafts: int  # claims this lane filed, before the critic ruled
    rules: int  # deterministic triggers defined in this lane
    rules_fired: int  # of those, how many produced a candidate here
    candidates: int  # structural leads handed to this agent
    candidates_cited: int  # leads whose every element one draft cites
    elements: int  # elements in the system model
    elements_cited: int
    boundary_crossings: int
    boundary_crossings_cited: int
    unknown_controls: int  # attributes stating no verified control
    unknown_controls_cited: int  # of those, the pairs some draft grounds on
```

Two of the `*_cited` halves are counted at the grain their names promise.
`unknown_controls_cited` credits an `(element, attribute)` pair only where a
draft carries an attribute ground naming exactly that pair, so citing a store
does not credit every unstated control it holds. `candidates_cited` credits a
lead only where one draft cites every element the lead names, so two drafts
that between them mention a flow's two endpoints have not taken up the lead.

Every number is computed in code, from the system model, the deterministic
candidate triggers and the agent's own drafts. None of it is asserted by a
model, which is the reason it is worth recording at all.

**Read `*_cited` as cited, not as considered.** An agent that examined a flow
and correctly concluded there was no threat cites nothing, and is
indistinguishable here from one that never read it — there is no observable
that separates them, since a model's own claim to have looked is exactly the
assertion this design declines to trust. The fields are named for what they
measure. The honest use is the aggregate: a category citing two of forty
structural leads across a corpus is a signal, one agent's zero on one case is
not.

Counted over the **drafts**, not the ruled claims: coverage is a fact about what
the lane agents did with the system, and a draft the critic later rejects was
still part of the system being examined.

## `analysis_context` — what informed the run

```python
class AnalysisContext:  # on the ENVELOPE
    instruction_sha256: str  # digest of every LLM node's instruction and output schema
    domain_packs: list[str]  # the reference packs this model earned, in selection order
```

These fields answer the same question **per framework**, and sit on the block
for the reason the split gives above — they name one package's own rules:

```python
fired_rules: list[str]  # this package's deterministic rules that matched, sorted
candidate_rules_version: int | None  # the version of those rules
knowledge_docs: list[str]  # local-corpus documents those rules retrieved
catalog_leads: int | None  # leads only the assertion catalog gave; null where no pass ran
```

The report records what each node *ran on* (`nodes`, `sampling`) and what each
finding *rests on* (`grounds`). This is the third thing: what the service put in
front of the agents.

- **`instruction_sha256`** digests every LLM node's composed instruction with the
  `{placeholders}` still unexpanded, and the output schema that the node must
  fill. So it identifies the repo-authored text — prompts, category skills, the
  shared rubric, the schemas — and carries no submitted bytes.
  The submission's own digest is `input.source_sha256` and stays separate,
  because "which instructions ran" and "which text was analysed" are different
  questions. This digest is one of the seven parts of the **Execution
  Identity**, so a prompt or schema edit moves every fingerprint the run produced, and
  this field is what lets a reader recompute one and see which instruction set
  stood behind it.
- **`domain_packs`** are selected per job from the model's own technology fields,
  so the same deployment gives two submissions different reference material.
- **`fired_rules`** names the deterministic triggers that matched, where
  `coverage` counts them.
- **`candidate_rules_version`** is the version of the rules of the package. The
  report holds the facts of no candidate: a reader computes them again from
  `system_model` and `assertions.catalog`, under the version that wrote the
  report. It is `null` where the version is not known: on a report written before
  schema 4.13, and on the block of a stub. A block with an entry in
  `answered_candidates` or `unresolved_candidates` holds the version, and a load
  refuses one that does not. A service with other rules cannot
  load the report: the web app answers `409` and asks for a new submission. The
  report route of `/v1` returns the report as it is stored.
- **`knowledge_docs`** names what those rules retrieved from the local corpus —
  `notes/<id>` for reference material, `cases/<id>` for a worked judgement,
  unioned across that framework's lanes. A note and a case live **inside the
  package** whose rules select them, while a domain pack stays shared, because
  the retrieval key decides the home. Retrieval is local and deterministic, so
  this list plus the checkout reproduces exactly the text the agents were shown.
  See [ADR 0008](adr/0008-retrieval-by-fired-rule.md) and
  [ADR 0011](adr/0011-package-text-follows-its-retrieval-key.md).

**None of it is evidence, and the separation is the point.** A pack named here
did not ground anything and a rule named here did not find anything; what
supports a finding is its `grounds`, unchanged. Reference material informs
reasoning and is citable by nothing — a reader treating an entry here as support
for a threat has it exactly backwards.

`null` on a report from a runner that composes no analysis, which is the same
absence an empty `coverage` records.

## What is checked but never reported

Two things `grounds` is deliberately not:

- **Not an element's citation.** An excerpt says why an *element* is in
  the model; a ground says why a *threat* was raised. They quote the same
  submission and answer different questions, and the category agents cannot see
  the excerpts — those fields are stripped from the model rendered to them.
- **Not `verdict.related_unknowns`.** An `unknown-attribute` ground is
  backward-looking (the unknown that prompted the finding) and agent-authored;
  `related_unknowns` is forward-looking (the unknown that must be answered
  before the finding can be ruled on) and critic-authored. When they name the
  same attribute, that is agreement, not duplication.

### What a `needs-info` may name

`related_unknowns` holds at least one entry, in one of five spellings. Which one
is true of the fact, never a matter of taste:

```python
class UnknownRef:
    element_id: str  # with attribute: the fact has a place in the model
    attribute: str
    subject: str  # alone: the fact has no place in the model
    assertion: str  # alone: an open row of the job's assertion catalog
    question: str  # with element_id: a kind of question about that element
    facets: list[str]  # with question: the parts of the kind the argument rests on
    capability: str  # alone: a capability of the whole application
```

**The element spelling** points at a field a submitter can fill in, and is the
ordinary case for a claim about a specific element.

**The `subject` spelling** carries the question itself, for a fact the System
Model holds no slot for — whether a policy is documented, or what code does.
A framework ruling on requirements answers mostly that kind, so without this
spelling its commonest verdict has no field to point at.

**The `question` spelling** names a kind of question about the element in
`element_id`, from a closed list the provider schema states. The critic picks
it where a fact has no place in the model and a kind fits; `subject` is the
fallback. `facets` names the parts of that kind the argument rests on, and an
empty list means the whole question (ADR 0073).

**The `assertion` spelling** names one open row of the job's assertion catalog,
by its identity. **The `capability` spelling** names a **Capability** of the
whole application. A framework's applicability rule asks it, so no critic names
one, and the field is not on the provider schema.

A reader should treat an entry pointing at an attribute that exists on every
element type — `notes`, say — with suspicion. Such an entry often hides a
question about something the model does not describe, and it passes every check
while saying nothing.

**The schema that a critic receives** states the four spellings that a critic
writes as four closed objects in an `anyOf` (`katra.claims.REFERENCE_SHAPES`):
`element_id` with a `question` and optional `facets`, `element_id` with an
`attribute`, a `subject`, and an `assertion`. Each string field in a shape is
required and is not empty. So an entry that names no fact, or that mixes two
spellings, does not fit the schema. This applies to a framework whose claims
hold no question line (STRIDE). A framework whose claims hold a question line
(ASVS) keeps the flat shape. There, an entry that names only an element, or no
field, asks the claim's own question line. On a Claude model, `minLength`
becomes text in the field's `description`, so only the enums of `attribute`
and `question` refuse an empty value there. The report validates the flat
shape, so a report with an entry of any spelling loads.

### `unreconciled_rulings`

How the critic's rulings failed to reconcile with its drafts, one entry per
problem. A first-pass problem is one the bounded re-ask was asked to fix. An
`invented` or `repeated-ruling` entry is a ruling code dropped without a
re-ask, on either look. **Empty means the critic's rulings were clean**, which
is the reading that matters: a run that repaired itself is a successful run but
not a clean one, and this list is the only artifact that tells the two apart.

A framework whose first pass never reconciles is running on its single retry.
That is worth knowing from a report rather than from a live run.

```python
class UnreconciledRuling:
    claim_id: str  # the claim the problem is about
    kind: str  # which check found it, from the closed set below
    message: str  # the sentence: what the re-ask was asked to fix, or what code dropped
```

The kinds. Each is a check the service distinguishes in code:

| `kind` | What went wrong |
| --- | --- |
| `dropped` | The critic returned no ruling on a draft it was shown. |
| `invented` | It ruled on an ID no lane agent drafted. Code dropped the ruling without a re-ask. |
| `duplicate-id` | One ID carries two rulings that differ. |
| `repeated-ruling` | One ID carries a ruling twice, word for word. Code kept one without a re-ask. |
| `verdict-shape` | A rejection also names open facts, or a rejection or needs-info states no reason. |
| `unresolved-unknown` | An open fact of a `needs-info` cannot become a question. It names an element or attribute that the model does not hold, or a **Question Kind** that the critic did not get. Or it names one fact in two ways, names facets on an entry that is not a **Question Kind**, holds a subject that code cannot quote, leaves open which one element its question is about, or names nothing at all. |
| `refused-text` | A string of a ruling holds a control, formatting or invisible character, a web address or an e-mail address. |
| `unbriefed-change` | The re-ask changed a ruling no problem named; the first pass's ruling was kept. |

**Read `kind`, never the sentence.** `unbriefed-change` comes from the second
look, `invented` and `repeated-ruling` come from either look, and the others
come from the first pass. One ruling can produce more than one entry, so a
consumer counting causes reads the field, and a consumer counting distinct
rulings reads `claim_id`.

**A `claim_id` here need not be in the block.** An `invented` entry names an ID
no lane drafted, and a `dropped` entry names one the re-ask may have ruled
correctly afterwards.

### Severity is derived, never asserted

`Severity` carries a qualitative `likelihood` and `impact` (`low|medium|high`);
`level` (`low|medium|high|critical`) is computed from a fixed matrix, so a model
cannot inflate it. `justification` explains the two inputs.

```python
from katra import derive_severity_level

derive_severity_level("high", "high")  # "critical"
derive_severity_level("medium", "low")  # "low"
```

### Verdict

The critic's ruling on the threat:

```python
class Verdict:
    status: "confirmed" | "needs-info" | "rejected"
    reason: str  # required unless confirmed
    related_unknowns: list[UnknownRef]  # required iff needs-info
    immaterial_unknowns: list[UnknownRef]  # unknown grounds the critic dismissed
    rejected_because: "evidence" | "reasoning" | "lane" | "duplicate" | None
```

- `confirmed` — grounded in the model's facts.
- `needs-info` — plausible but hinges on an `unknown` attribute; each such
  attribute is named in `related_unknowns` (`{element_id, attribute}`). Stays in
  its block's `claims`.
- `rejected` — not grounded. Moves to `rejected_claims`.

**The service owns the shape; each package owns the question.** The three states
and the rules binding their fields are the service's, and every framework's
claims are ruled by its own critic — but what a state *asserts* is the
framework's. For STRIDE, `confirmed` means the threat holds. A framework that
rules on requirement applicability rather than on attacks uses the same three
words to answer a different question, which is why one shared rubric cannot
serve both.

Those three conditional rules hold on every verdict in a report, but they are
**not enforced on the critic's output** — that shape is checked at the review
seam, where a violation routes to a bounded re-ask instead of failing the job.
See [ADR 0005](adr/0005-verdict-shape-is-re-askable.md).

## Summary

Counts a UI can render without walking a block's claim list:

```python
class BlockSummary:  # on every framework block
    claim_count: int
    needs_info_count: int
    rejected_count: int


class StrideSummary(BlockSummary):  # what STRIDE's block carries
    by_category: dict[StrideCategory, int]
    by_severity: dict[SeverityLevel, int]  # every claim, both verdicts
    by_severity_confirmed: dict[SeverityLevel, int]  # of those, the confirmed
```

`summary` is computed from its own block's contents and must match them, so it
is safe to trust without recounting — a mismatched summary does not validate.

`elements_analyzed` is **on the envelope**, not here: it counts the one shared
model every framework ran against, so a per-block copy would be N copies of one
number.

## Authenticity

Every hash in this schema is **unkeyed**. `input.source_sha256`,
`analysis_context.instruction_sha256` and each node's `execution_fingerprint`
let a reader recompute a value and notice when the two disagree — and anyone who
edits the report recomputes them too. They establish internal consistency, and
nothing about who produced the report.

The service does not sign a report. So a report file alone cannot show that it
is genuine. While the service holds the job, compare the file with its report. A
person reads that report in the web app, and a program reads it through
`/v1/jobs/{id}/report`. The engine stores no report, so its caller must keep a
trusted copy.

## Provenance

The report records the configured and provider-reported model identifiers, the
resolved decoding parameters, and related run metadata. These values let a
consumer audit the generation setup without an outside log. They are not a
complete causal record of the output: input and instruction identity are stored
in separate fields, and provider behavior remains probabilistic.

```python
class NodeRun:
    node: (
        str  # graph node name: "extract", "analyze_stride_spoofing", "critic_stride", …
    )
    model: str | None  # the SERVED build, vendor-prefixed; None for code-only nodes
    requested_model: str | None  # the CONFIGURED route this node asked for
    binding: str | None  # the model setting the node ran on; None for code-only nodes
    instruction_sha256: (
        str | None
    )  # 64-hex digest of the instructions and output schemas of the graph
    execution_fingerprint: str | None  # 64-hex hash of the execution identity
    duration_ms: int
    usage: TokenUsage | None  # what the provider says the call cost; None if unmetered
    attempts: int  # provider calls this execution took; 1 unless the driver retried
    reasks: int  # 1 where the first answer failed its schema and the node asked once more
    schema_path: Literal["native", "tool", "prompt"] | None  # how the schema travelled
    schema_fallback: str | None  # a rule name from ladder.SCHEMA_REFUSALS
    answer_unwrapped: bool  # the tool call's answer came out of a lone `answer` key
    served_trust: (
        Literal["provider_reported", "requested_echo"] | None
    )  # what `model` is worth as evidence; None for code-only nodes
    reported_charge_usd: float | None  # what the provider said it charged; usually None
    served_upstream: str | None  # the serving organisation a gateway named; never identity


class TokenUsage:
    prompt_tokens: int
    cached_prompt_tokens: int  # the part of prompt_tokens served from cache
    cache_write_tokens: int  # the part of prompt_tokens written to cache, billed above input
    completion_tokens: int
    reasoning_tokens: int  # spent against max_output_tokens, absent from the output
    total_tokens: int
```

- **`sampling`** lists the decoding parameters each binding actually used, once
  per binding: `{"base": {"temperature": null, "max_output_tokens": 49152, ...},
  "strong": {...}}`. A deployment with an override also lists the override's
  key, such as `"critic/stride"`. A parameter left to the model's default shows as `null`,
  which is what the shipped `temperature` looks like here. Values are whatever the param resolves
  to — a number, a count, a boolean, or a string for `thinking`, whose values are
  `"low"`, `"medium"` and `"high"` — so a consumer reading this block must not
  assume numbers.
- **`model`** is what *answered* — the build the provider reported, joined to its
  vendor prefix, e.g. `vertex_ai/gemini-2.5-pro-002`.
- **`requested_model`** is what was *asked for* — the configured route, e.g.
  `vertex_ai/gemini-2.5-pro`. Gemini is the example because one had to be, and
  because it is the one profiled family whose two values differ. On Claude,
  both fields hold the same string.
- **`binding`** names the model setting that gave the node its model and its
  sampling: the node's tier, `base` or `strong`, or the node key of the
  override it ran on, such as `critic/stride`. A re-ask names its critic's
  binding. An archived report can also name `review`.
  The same value keys the node's block in `sampling`. It is `null` on a
  code-only node.
- **`instruction_sha256`** is the digest of every instruction and output schema
  the graph this node ran in carried, with the job-varying placeholders unexpanded. It contains
  no submitter bytes. On a report it repeats `analysis_context.instruction_sha256`,
  because a report holds one graph — but a `NodeRun` also travels alone in an
  eval sweep that folds several graphs into one list, and there the node's own
  copy is the only thing that says which instruction set produced its hash.
- **`execution_fingerprint`** is a hash of the versioned **execution identity**:
  the requested route, the served route, how far the served route is trusted,
  the tier's decoding parameters, the instruction digest, the installed
  versions of the distributions between the node and its provider, and the
  identity's schema version. One value identifying everything that decided what
  this call could answer. It can be recomputed from the artifact alone — the two
  routes and the digest are on the node, the parameters are in `sampling`, and
  the build versions are in `execution`. It does not hash the input or the
  output. Code-only nodes (like `assemble`) have all four as `null`.

  Both routes are in it because the served one is the *provider's claim* and
  nothing verifies it. With the served build alone, a compromised translator
  could name a build the deployment already blesses and certify whatever it
  liked; with the pair, the requested half comes from the deployment's own
  configuration and the translator has no say in it.

- **`execution`** is one block per report: `identity_version` (the schema the
  fingerprints hash) and `build` (the version of each distribution between a
  node and its provider). What a served build is *worth* is not here: it varies
  by vendor, and a deployment may select a different vendor per tier, so it
  rides on each node as `nodes[].served_trust`. It also carries `review_independence` — how far this
  deployment required each framework's critic to sit from the analysis it
  checks, so a reader of a `shared` run sees the review was same-domain rather
  than inferring it from two node rows naming one model. That field is a
  statement and never a warning: a deployment whose selections do not satisfy
  its own policy fails to load, so no report exists to warn on. It is `null`
  only on a report with no LLM provenance at all. And it carries
  `extraction_format` — the form that `extract` wrote the `SystemModel` in.
  The service writes `full`
  ([ADR 0175](adr/0175-the-full-system-model-is-the-one-extraction-format.md)).
  It is `null` when the run extracted nothing. Beside it,
  `extraction_strategy` says which *order* that node read in. `graph-first`
  writes a `SystemModel` in one pass and is the one order, and it is `null`
  under the same condition.

- **`usage`** is what the provider reported the call cost, in vendor-neutral
  field names. `null` for code-only nodes, and for any LLM node whose provider
  metered nothing — an *unmeasured* call is never recorded as a free one.
  Nothing here is derived: `total_tokens` is recorded rather than summed, and
  the parts are not cross-checked, because vendors disagree on whether
  `reasoning_tokens` sits inside `completion_tokens` or beside it. Sum them
  yourself only if you know who answered.
- **`served_trust`** says what this node's `model` is worth as evidence.
  `provider_reported` means the translator read the build's name out of the
  response body, so the provider named what answered. `requested_echo` means the
  translator filled it from the request, so the served half repeats the
  requested half and adds nothing. It is per node rather than per report,
  because a deployment may select a different vendor per tier and one report can
  then hold rows with different answers. It is derived from `requested_model`,
  so a value you edit in a stored file is recomputed on read.
- **`attempts`** is how many provider calls the node took, as the retry driver
  counted them. `usage` meters only the calls that answered; a failed attempt
  reports nothing. The budget settlement charges each failed attempt the
  answering calls' `prompt_tokens`, which is at least the prompt that attempt
  sent.
- **`reasks`** is 1 where the node's first answer failed its output schema and
  the service asked the same model once more, with the validation errors
  (ADR 0058). Both answers are metered, so `usage` covers both calls and
  `attempts` counts both. A second answer that fails the schema still fails
  the node.
- **`schema_path`** is how the node's schema reached the provider: `native`
  through the provider's own structured-output field, `tool` as a tool's
  parameters, or `prompt` stated in the request text (ADR 0058). It is `None` for a node that sent no schema. Read it
  beside `reasks`: the tool path relies on the re-ask, and the native path
  rarely needs it.
- **`schema_fallback`** names the rule that moved the node's tier down its
  ladder of formats, on the call where the provider refused the format above. It holds the rule's name and never the provider's message,
  which can quote the prompt back.
- **`answer_unwrapped`** is `true` where the node's tool call put its whole
  answer under a lone `answer` key that the node's schema does not have. The
  executor reads the object under that key as the answer, and the schema check
  then reads that object.

The report records both model fields and **compares neither**. It doesn't need
to: if the build moves, the fingerprint moves with it, and the run stops
matching any list of blessed fingerprints — so the drift surfaces there rather
than through comparison logic here.

The fingerprint is computed **per node execution**. One analysis cannot loop, so
a node appears once in it; across an eval sweep a node appears once per case, and
a build that moved partway through gives that one node two different
fingerprints. That is the signal, not a defect.

The fingerprint makes model-and-sampling drift visible; it does not make the
result reproducible. `seed` is best-effort, and some vendors do not accept it.
Whether the observed fingerprints match a baseline that a *particular
deployment* has blessed is a separate question, answered against that
deployment's `config/blessed-fingerprints.toml` and recorded on the job—never
on the report. See
[Architecture → Provenance and certification](Architecture.md#provenance-and-certification).

A report produced without live models (the in-memory stub runner, or eval
fixtures) simply has an empty `sampling` and no fingerprints.

## Serialising

`Report` is a Pydantic model. For JSON (dates as ISO strings, the shape a
front end consumes):

```python
report.model_dump_json()  # str
report.model_dump(mode="json")  # dict
```

## Rendering this report

**Every string in this document is untrusted.** It is either derived from the
prose someone submitted or supplied by the caller, and none of it is escaped for
your medium. The service does not sanitise it, because it cannot know whether
you are rendering to HTML, a terminal, a PDF or a Slack message.

So, wherever a value from this report reaches a user interface:

- Render it as **text**, never as markup — `textContent`, a templating engine
  with autoescape on, or your platform's equivalent.
- Never assign it to `innerHTML`, `outerHTML`, `insertAdjacentHTML`, or
  concatenate it into a string you then parse as markup.
- Set attributes by **property assignment** (`node.title = value`), not by
  building an attribute string.

This is a blanket rule rather than a per-field trust table, deliberately: a
table has to be maintained on every schema change or it silently starts lying,
and a field added later is exactly the one that gets missed.

`webapp/report_view.html` is a worked example — it builds DOM nodes throughout
and carries no escape helper at all, so there is nothing to forget to call.

## The other outcome

An input that cannot be modelled yields no report — the engine returns a
`PipelineRejected` carrying `list[ValidationIssue]` instead (see
[Integration-Guide](Integration-Guide.md)). Each issue has a `code`, a human `message`, and
optionally the `element_id` / `field` it concerns.

## Schema versions

Each entry states what a report of that `schema_version` holds beyond the
version before it. Read it when you load an archived report.

- **Version 1.1:** `requested_model` holds the configured route, and `model`
  holds the served build.
- **Version 2.0:** every threat carries
  [`grounds`](#grounds--why-the-finding-was-raised), and the report carries
  `unverified_grounds`. The category nodes in `nodes[].node` are
  `analyze_<category>`, not `analyst_<category>`. Not additive: a consumer that
  keys on `analyst_spoofing` matches nothing and raises no error.
- **Version 2.1:** `nodes[].usage`. Additive.
- **Version 2.2:** `unresolved_mentions`, an optional top-level list with the
  shape of `unverified_grounds`. Additive.
- **Version 2.3:** `missing_mitigations`, an optional top-level list of
  service-owned marks. Additive.
- **Version 2.4:** `coverage`, an optional top-level list that code computes.
  Additive.
- **Version 2.5:** `shared_element_names`, an optional top-level list of marks
  about the model. Additive, because what a consumer does with an unknown field
  does not depend on what the field describes.
- **Version 2.6:** the `sampling` block holds every type a resolved decoding
  param can hold, including the enum string of `thinking`. No field changes. In
  2.5 the block holds numbers only, so a 2.5 deployment that sets `thinking`
  runs its graph and then cannot assemble a report.
- **Version 2.7:** `analysis_context`: the instruction digest, the domain packs
  the job's model earned, and the deterministic rules that fired. Additive.
- **Version 2.8:** `analysis_context.knowledge_docs`: the local-corpus notes and
  cases the fired rules retrieved. Additive.
- **Version 2.9:** `unresolved_evidence`, an optional list of service-owned
  marks. A 2.9 job drops and marks an evidence reference the catalog does not
  hold, and only a groundless threat fails the job. A job under an earlier
  version fails on such a reference.
- **Version 2.10:** `coverage[].elements_cited` counts only IDs the model
  contains, and every `*_cited` half is at most the total beside it. No field
  changes. A stored 2.9 row with more cited than offered does not validate
  under 2.10, and a citation rate computed from such a row is above 1.0.
- **Version 3.0:** the framework cutover. Not additive: fields sit in new
  places, a field has a new spelling, and a field holds new content.
  - `analyses[].claims` and its per-framework siblings hold what `threats` and
    seven other top-level fields hold in 2.x. A consumer that reads
    `report.threats` reads nothing.
  - The four mark classes key on `claim_id`, not `threat_id`.
  - `coverage[].lane` and `LaneCoverage` hold what `coverage[].category` and
    `CategoryCoverage` hold in 2.x.
  - Every claim carries the required `(framework, framework_version)` pair.
    Each block carries a neutral `BlockSummary`, and `elements_analyzed` sits on
    the envelope.
  - The top-level type is `Report`, not `StrideReport`, and `analyses` is an
    ordered list, not a map.
  - Each block carries `unknown_claim_identities` and `dropped_claims`. Each
    records a claim the service dropped, so its `claim_id` names no claim in the
    block. A 3.0 job drops a claim that loses every ground, every element, its
    ID to an earlier draft, or its own schema; a 2.x job fails on it.
    `unresolved_references` records an element ID dropped from
    `affected_element_ids`.
  - Each block carries `repaired_quotes`. A quote ground's `text` can be the
    near span the source holds, and this list carries what the agent wrote.
  - The envelope carries `model_repair`. It is `None` where no repair ran, and
    on archived runs that ran one.
  - `repaired_quotes[]` carries `moved` and `scan_complete`. The 18 archived
    repairs carry a recomputed `moved` and `scan_complete: None`.
  - `coverage[].unknown_controls_cited` and `coverage[].candidates_cited` count
    at the grain [`coverage`](#coverage--what-each-lane-was-offered) defines.
    Archived rows carry larger numbers, credited from a union of what the
    lane's drafts cited.
  - The envelope carries `assertions`: the assertion catalog the job's lanes
    selected from, with each row's basis and assessment, and the rows the
    resolver and the gate refused. It is `None` on a job that ran no assertion
    pass, which is every job on a deployment that sets
    `KATRA_ASSERTIONS=false`. The `Ground` kind `assertion` references a row in it.
  - The `Ground` kind `unknown-assertion` references a catalog row whose value
    is the unknown sentinel, for a predicate the model has no field for. It is
    the assertion layer's `unknown-attribute`: a question the sources leave open
    reaches an agent as a fact it may raise a *conditional* claim on. It is a
    separate kind rather than a flag on `assertion`, because a settled row is a
    fact in hand and an open row is a question. `CONDITIONAL_GROUNDS` is the one
    reader of which kinds make a claim conditional, and both `unknown` kinds
    are in it.
  - `assertions[].projection_version` names the rules that turn the catalog's
    rows into graph attributes, and which rows `contradictions` compares with
    an attribute. It has its own number, not the catalog's
    `registry_version`, because the projection's loss rules live in `project`
    and can change with no registry change. A load refuses an assertion
    record of another projection version, because this service re-checks
    the contradictions with its own rules only. The ground check on load
    reads each record's grounds against today's evidence catalog.
    `assertions.issues` can say `graph-contradiction`, a code that refuses
    no row. It reports that a graph attribute and the rows authoritative for
    it state opposite things.

  **There is no version gate and none is needed.** `Report` forbids unknown
  fields, so this model refuses a 2.10 payload that carries `threats` at the
  top level, and the 2.10 model refuses a 3.0 payload that carries `analyses`.
  The refusal comes from the shapes, not from a reader of `schema_version`.
- **Version 3.1:** each statement in `system_model.capabilities` carries the
  required `origin`, which names the writer of the statement. `answer` is a
  submitter's answer, `field` is a closed field of the model, and `reader` is
  the capability reader's quote of a source. A `field` statement carries a
  `basis`, the element and the rule that prove it. A statement of another
  origin carries no `basis`. Additive for a consumer that reads only the 3.0
  fields. A route that parses a stored 3.0 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 3.2:** each row in `assertions.catalog.entries` carries the
  required `origin`, which names the writer of the row. `assertion-pass` is a
  row the resolver builds from the assertion pass's proposal, and `answer` is a
  row code writes from a submitter's answer. Every span of an `answer` row
  quotes the answers Source, and no span of another row quotes it. Additive
  for a consumer that reads only the 3.1 fields. A route that parses a stored
  3.1 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 3.3:** each STRIDE threat carries `attacker_position`, where the
  attacker stands when it acts: `outside`, `on-path`, `storage-copy`,
  `in-component` or `authorized-principal`. It is `null` only on a stored
  threat that holds no position. Additive for a consumer that reads only
  the 3.2 fields. A route that parses a stored 3.2 job record answers `409`
  (see [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 3.4:** `rejected_because` holds `control`: a row of the owner's
  Control covers the claim's unit, as the owner states it, and the service
  verified nothing. A verdict carries `control_row` exactly on a `control`
  rejection, and `refused_controls` for each row the critic refused. Each block
  carries `returned_claims`. Additive for a consumer that reads only the 3.3
  fields. A route that parses a stored 3.3 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 3.5:** each block carries `quotes_checked`, which says whether the
  fan-in ran the quote check. It is `false` on a block that no fan-in built: a
  refused framework or a stub run. A fan-in with an empty map of source texts
  also gives `false`, and only a caller with no job passes one. Then `unverified_grounds` is empty because no check ran. It is `null`
  only on a block written before 3.5. Additive for a consumer
  that reads only the 3.4 fields. A route that parses a stored 3.4 job record
  answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.0:** each control field of `system_model` holds an object, not a
  string: `authentication` and `encryption_in_transit` on a flow, and
  `encryption_at_rest` on a store. The object is `{state, detail}`. `state` is
  `stated`, `absent` or `unknown`. `detail` names the mechanism of a `stated`
  control and is not empty there; on an `absent` or `unknown` control it is an
  optional reason. Not additive: a consumer that read the string reads the
  object now ([ADR 0134](adr/0134-a-control-carries-its-state.md)). A route
  that parses a stored 3.5 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.1:** each `NodeRun` carries `binding`, the model setting that
  the node ran on. Additive for a consumer that reads only the 4.0 fields. A
  route that parses a stored 4.0 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.2:** a quote that fails its check leaves the claim's `grounds`,
  and its `unverified_grounds` mark holds the quote's `text` and
  `source_label` in place of an `index`. The envelope carries
  `unbased_controls`, and each block carries `claim_sources`
  ([ADR 0157](adr/0157-code-refuses-what-it-can-prove-wrong-and-marks-the-rest.md)).
  Not additive: a consumer that read the `index` reads the copy now. A route
  that parses a stored 4.1 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.3:** the envelope carries `unbased_attributes`
  ([ADR 0159](adr/0159-a-stated-technology-or-protocol-that-no-source-states-gets-a-mark.md)).
  Additive for a consumer that reads only the 4.2 fields. A route that parses a
  stored 4.2 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)). Two fields with a
  default joined 4.3 and kept the version: `SourceRef.image`, the image that a
  model read into a diagram Source
  ([ADR 0164](adr/0164-a-reading-is-a-row-in-both-uploads.md)), and
  `Report.analyst_added`, the items that the analyst added to a confirmed
  reading.
- **Version 4.4:** `rejected_because` holds no `control`, a verdict carries no
  `control_row` and no `refused_controls`, a returned claim carries no
  `refused_controls`, and each block carries `mitigated_claims` and
  `mitigating_rows`
  ([ADR 0172](adr/0172-a-ticked-control-row-is-true-and-code-decides-coverage.md)).
  Not additive: a covered finding leaves `claims` and `rejected_claims`. A route
  that parses a stored 4.3 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.13:** `assertions.scope_rule_version` names the rules that join
  the scopes of the facts of a candidate, and each block carries
  `candidate_rules_version`, the version of the candidate rules of its package
  ([ADR 0180](adr/0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md)).
  A load refuses a record of the assertion pass without `scope_rule_version`.
  Version 2 of these rules rejects a join only where two of the environments
  `production`, `staging`, `development` and `test` differ, and a load refuses a
  record of version 1.
  Additive for a consumer that reads only the 4.12 fields. A route that parses a
  stored 4.12 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)). Two fields of a
  block with a default joined 4.13 and kept the version: `answered_candidates`,
  the candidates that a claim answers, and `unresolved_candidates`, the
  candidate IDs that code dropped
  ([ADR 0185](adr/0185-a-lane-agent-states-which-candidates-a-claim-answers.md)).
- **Version 4.12:** `assertions.projections` holds the status and the gate codes
  of each projection of the catalog, and `system_model.extracted_values` holds
  the value that extraction wrote on each attribute that a projection or an
  answer writes. A load refuses a record of the assertion pass without
  `projections`. Additive for a consumer that reads only the 4.11 fields. A
  route that parses a stored 4.11 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.11:** a catalog row of a Source that an answer supersedes leaves
  `assertions.catalog.entries` and is in `assertions.catalog.superseded`, with
  its value. The list is left out where it is empty, and no row carries
  `superseded`. So each row of `entries` is a live fact, and a consumer that
  reads each row needs no rule for a superseded row. No
  `execution.extraction_format` is `compact-v4`, and no
  `unreconciled_rulings[].kind` is `confirmed-on-unknown`,
  `dismissal-off-grounds` or `duplicate-on-unit`. Not additive: a row that an
  answer superseded is not in `entries`. A route that parses a stored 4.10 job
  record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.10:** an answer keeps each catalog row of a Source that it
  supersedes, with `superseded: true`, and no entry of `assertions.issues` is
  `superseded-by-answer`. A row of an answer and a row of a Source can share
  one assertion ID. `system_model.answered` lists each attribute that an
  answer settled. Not additive: a row that an answer superseded stays in
  `assertions.catalog.entries`, so a consumer that reads each row must skip a
  row with `superseded: true`. A route that parses a stored 4.9 job record
  answers `409` (see [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.9:** a failed job whose answer of one section gave no model
  carries the kind `section_answer_invalid`, and no job carries the kind
  `merge_answer_invalid`. The kind is only on the job record, so the report
  holds the fields and the values of 4.8, and the rule for `schema_version` does
  not require this version. Not additive for a `/v1` consumer that
  reads `merge_answer_invalid`. A route that parses a stored 4.8 job record
  answers `409` (see [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.8:** an entry of `analyses[].dropped_claims` names its `cause`,
  one of `unsupported`, `proposal-schema`, `outside-catalog`,
  `absent-elements`, `unreached-elements`, `untargeted`, `off-element-facts`,
  `duplicate-id`, `unverified-grounds`, `ruled-out-unit`, `ruled-in-unit` or
  `other-target-batch`. The `cause` is `null` only on a report of an older
  schema version.
  A failed job can carry the kind `unmatched_rows`, `section_answers_invalid`,
  `join_answer_invalid`, `service_restarted`, `never_started` or
  `account_disabled`, and `merge_answer_invalid` names the answer of one
  section alone. A route that parses a stored 4.7 job record answers `409`
  (see [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.7:** an entry of `assertions.catalog.entries[].support` of a job
  in sections can name its `section`, the offsets of the section that holds
  its quote once, and an entry of `assertions.issues` can count its `rows` and
  name the identities that it `cut`. Each field is left out where it is not
  set. An assertion issue can carry the code `call-over-cap`,
  `superseded-by-speaker` or `catalog-cut`
  ([ADR 0174](adr/0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md)).
  A route that parses a stored 4.6 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.6:** an element holds the citation of each section of the job
  that states it, `system_model` carries `dropped_stubs`, `stripped_stubs`,
  `dropped_citations` and `covering_zone`, an entry of `system_model.excerpt_repairs` names its
  `citation`, and a failed job can carry the kind `join_roster_limit`,
  `join_flow_limit`, `join_input_limit` or `merge_answer_invalid`
  ([ADR 0174](adr/0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md)).
  Not additive: a consumer that read one citation reads a list. A route that
  parses a stored 4.5 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
- **Version 4.5:** each element of `system_model` holds its quotes as
  `citations`, a list of `excerpt`, `label` and `speaker`, in place of
  `source_excerpt`, `source_label` and `source_speaker` (#2804). Not
  additive: a consumer that read the three fields reads the first citation
  now. A route that parses a stored 4.4 job record answers `409` (see
  [HTTP-API](HTTP-API.md#a-job-from-an-older-schema-version)).
