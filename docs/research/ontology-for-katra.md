# How an ontology could help katra: the literature of 2026-12-10 (#3159)

**Question.** Katra has two frameworks, STRIDE and ASVS. LINDDUN and corporate standards can
follow. Can an ontology relate the frameworks, and support attack paths, quantitative risk and
patterns over time? The maintainer prefers industry standards, and custom work only where needed.

**This file records evidence and ideas. It rules nothing.** The search is of 2026-12-10. It came
before the tests of #2913 and #3159. The section "What later records add or replace" names the later
record for each subject. Read that section before you use a finding.

**The findings come from published sources, not from tests of katra.** Automated sub-tasks did the
search and the checks. No person checked a claim. No finding shows that an ontology improves a
report of katra.

## Answer

**The author reads the sources as a case for small link tables that code reads.** No source compares
such tables with an ontology engine inside a job.

- Industry formats exist for the links between controls: OpenCRE and the OSCAL Control Mapping
  model.
- A published method maps STRIDE to CWE through two fields of CWE.
- Published designs derive attack paths from facts by rules: MulVAL and the Meta Attack Language.
- In one preprint, the chain from CWE to CAPEC to ATT&CK gives many labels for each CVE. The authors
  do not train on these labels.
- No checked source covers LINDDUN, loss amounts or patterns over time. The ideas on these
  subjects below are not tested.

## Method

| Step | What happened |
| --- | --- |
| Search | Five topics: links between frameworks, academic security ontologies, formats for standards, attack paths and quantitative risk, and the use of such data by a language model |
| Fetch | 19 pages from 18 sources, 88 claims. One page gave no claim |
| Check | 24 claims: the first 8 in the ranking, and 4 for each topic. Three separate checks tried to refute each claim |
| Result | A claim fails when two of its three checks refute it. 22 claims passed and 2 failed |

The other 64 claims got no check, and this file does not use them. A vote of 3–0 says that the
source supports the claim. It does not say that the claim holds for katra.

## Findings

The confidence is a judgement about the source and its fit. Numbers in brackets are the sources
at the end.

| # | Finding | Confidence | Vote | Source |
| --- | --- | --- | --- | --- |
| 1 | The OSCAL Control Mapping model records links between the controls of two catalogs. It refers to a control and does not copy its text | High | 3–0 | [1], [2] |
| 2 | OpenCRE links standards through a hub of common requirements. An organization can run a private instance with its own standards | High | 3–0 | [3] |
| 3 | STRIDE maps to CWE through the CWE fields Technical Impact and Scope. Of three routes in one paper, this one gave the best result | Medium | 3–0 | [4] |
| 4 | The map from STRIDE to CWE is many-to-many. CWE-79 maps to four STRIDE categories | Medium | 3–0 | [4] |
| 5 | ATT&CK, CAPEC and CWE merge into one graph from their own references, and most of the links are sparse | Medium | 3–0; the figures for sparse links 3–0 and 2–1 | [5], [6] |
| 6 | OWASP OdTM reads a Threat Dragon diagram, writes facts in OWL and derives threats with a reasoner | Medium | 3–0 | [5], [6] |
| 7 | MulVAL derives attacks of many steps across many hosts, by rules over logic facts | Medium | 3–0 | [7] |
| 8 | The Meta Attack Language samples a time to compromise for each step of an attack graph | Medium | 3–0 | [8] |
| 9 | The chain CWE to CAPEC to ATT&CK gives broad and noisy labels | Low | 3–0 | [9] |
| 10 | ATT&CK labels that a language model wrote made the rare classes of a classifier worse | Low | 3–0 | [9] |
| 11 | Hints from CWE and CAPEC in a prompt gave no gain | Low | 2–1 | [10] |

### Limits and figures

- **1.** The schema closes the list of six relationship values in the OSCAL namespace (2–1).
  Another namespace can add values. That a link without text avoids a licence question is an
  inference. NIST does not discuss it.
- **2.** OpenCRE does not hold STRIDE. Its gap analysis needs Neo4j. The private instance is off by
  default.
- **3 and 4.** The authors call their work a small trial and give no statistical analysis. CWE has
  no official view for STRIDE.
- **5.** The source counts 157 links from ATT&CK to CAPEC and 148 in the other direction. The union
  is 204. 25% of the ATT&CK techniques link to a CAPEC entry, 20% of the CAPEC entries link to
  ATT&CK, and 34% of the CWE entries link to a CAPEC entry. The links from CAPEC to CWE are not sparse: 67%
  of the CAPEC entries have one. The source is a preprint by one author, with the releases of 2021.
- **6.** OdTM is a small research prototype. It is the closest earlier design to a tool that reads a
  data flow diagram.
- **7.** The paper is of 2005 and is peer-reviewed.
- **8.** An OR step takes the shortest time of its parents, and an AND step the longest. The paper
  reports 1,000 samples over graphs of about half a million nodes in less than three minutes. A
  time to compromise is a likelihood and not a loss amount.
- **9.** The chain labels 88.3% of 39,156 CVEs. A labelled CVE gets 8 techniques in the median, and
  19% of all the CVEs get 20 or more. One technique is on 53% of the labelled CVEs. The source is a preprint.
- **10.** 984 added rows lowered the macro-F1 from 0.177 to 0.151. The micro-F1 rose from 0.410 to
  0.427, and the authors call no gain reliable.
- **11.** The first hit did not change. The hit rate in the first five fell from 78.3% to 73.3% on
  one data set, and from 74.2% to 73.8% on the other. The source is a preprint that the check
  read as a course project.
- **9 to 11** are about CVEs and not about elements of a design. Their use for katra is an
  inference.

### The table from STRIDE to CWE fields

This is the method of finding 3, from the paper [4].

| STRIDE category | CWE Technical Impact | CWE Scope |
| --- | --- | --- |
| Spoofing | Gain privileges or assume identity | Access Control, Authentication |
| Tampering | Modify data | Integrity |
| Repudiation | Hide activities | Non-Repudiation, Accountability |
| Information disclosure | Read data | Confidentiality |
| Denial of service | Unreliable execution, resource consumption | Availability |
| Elevation of privilege | Execute unauthorized code or commands | Confidentiality, Integrity, Availability, Access Control |
| Elevation of privilege | Bypass protection mechanism | Access Control, Authentication |

## Refuted claims

Do not use these two claims.

| Claim | Vote | Why it failed |
| --- | --- | --- |
| Each OSCAL map entry names one source, one target and one relationship from a closed set | 0–3 | An entry holds one or more sources and one or more targets, and another namespace can add relationship values |
| enterpriseLang turns ATT&CK into the Meta Attack Language mechanically | 1–2 | The authors took the data from ATT&CK by hand |

## Ideas that are not tested

**This section is analysis.** It is here so that later work can test an idea or drop it.

**Attack paths.** A rule can join facts that katra holds, but one necessary fact is missing: what the
attacker holds after a step. For example: a process is open to the
internet, a finding on it lets an attacker spoof a user, and a flow leads from it to a store with
secrets. Code computes the path, and a model judges only a step that the facts do not decide.

**Quantitative risk.** FAIR needs loss amounts, and katra has no source for them. A time to
compromise can rank paths and gives no loss. CVSS and EPSS rate known vulnerabilities, and most
findings on a design have no CVE. So a loss figure needs an owner who supplies the amounts.

**Patterns over time.** This record calls them meta threats. Each one needs findings from more than
one job.

| Pattern | What it shows |
| --- | --- |
| Recurrence | The same weakness comes back in the same system |
| Spread | The same weakness is in many systems, which can point to a shared library or habit |
| Drift | A new flow or a new crossing opens a new path |
| Decay | A requirement that a system met is not met in a later job |

Katra compares a follow-up report with the report before it (`src/katra/report_changes.py`). A pattern
across other jobs needs a store of findings. Drift also needs a comparison of two system models.

**Threats that need two frameworks.**

- A disclosure of personal data is also a privacy threat, such as the link of two records to one
  person.
- A privacy control can remove the audit data that a control against repudiation needs.
- A threat with no control in a corporate standard shows a gap in the standard.
- A requirement that is not met, on the path of a threat, can make two medium findings one serious
  one.

## What later records add or replace

| Subject | Later record | What it says |
| --- | --- | --- |
| A link from a threat to a requirement through CWE and OpenCRE | [`framework-relationships.md`](framework-relationships.md), Part 3 | On one case the CWE chain found 12 of 15 expected links. The author wrote the expected links, and no person signed them. The test favours CWE. OpenCRE holds ASVS 4.0.3 and not 5.0.0 |
| Findings that share an element | The same, Part 3 | A shared element alone gives 13 right links and 110 wrong ones, against the same unsigned links |
| Attack paths | The same, Parts 1.5 and 10.1 | A path also needs what the attacker holds after a step, and no field states it. A design of steps and guards exists, with no prototype |
| D3FEND, which the search fetched and did not check | The same, Parts 4 and 8; [`ontology-alignment.md`](ontology-alignment.md) | The first says to use it as reference data and not as the internal model. The second, which is later, says to defer it |
| OSCAL for a corporate standard | [`ontology-alignment.md`](ontology-alignment.md) | Use it for import and export only |
| The relationship value of a mapping | [`mapping-relations.md`](mapping-relations.md) | Do not draw a conclusion from it. The [maintainer ruled](https://github.com/mstarks01/katra/issues/3159#issuecomment-8241636136) that a link is a suggestion and never a proof |
| An ontology as the stored record | [`neutral-record.md`](neutral-record.md) | A neutral graph can hold the record. It gave no gain over a small extension of the present record, in the 10 pairs tested |
| Structure and the discovery of threats | [`structured-knowledge-checks.md`](structured-knowledge-checks.md) | No offline test shows that the stored structure limits discovery. What a model finds is not measured |

No later record tests MulVAL, the Meta Attack Language, a loss figure or a pattern over time.

## Open questions

1. Does a maintained map exist from LINDDUN to a catalog of controls?
2. Which identity of an element or a finding stays stable across versions of a system, so that code
   can compute drift?
3. Do shared identifiers reduce repeated findings across frameworks in the reports of katra?

## Licensing

This file cites CWE, CAPEC, ATT&CK and ASVS by ID, by name of a field or by value of a
field. It holds no sentence from
a governed file.

## Provenance

The search and the first check are of 2026-12-10, and so are the second and third checks. No paid
model call of katra was made. No script recomputes a figure: each one comes from its source or from
the votes. The web pages can change.

1. NIST, OSCAL Control Mapping model.
   <https://pages.nist.gov/OSCAL/learn/concepts/layer/control/mapping>
2. NIST, OSCAL mapping model reference, v1.2.3.
   <https://pages.nist.gov/OSCAL-Reference/models/v1.2.3/mapping/>
3. OWASP OpenCRE. <https://github.com/OWASP/OpenCRE>
4. Honkaranta, Leppänen and Costin, "Towards Practical Cybersecurity Mapping of STRIDE and CWE",
   FRUCT 29, 2021. <https://old.fruct.org/publications/fruct29/files/Hon.pdf>
5. Brazhuk, "Towards automation of threat modeling based on a semantic model of attack patterns and
   weaknesses", 2021. <https://arxiv.org/pdf/2112.04231>
6. OWASP OdTM. <https://github.com/OWASP/OdTM>, with data at <https://github.com/nets4geeks/OdTM>
7. Ou, Govindavajhala and Appel, "MulVAL: A Logic-based Network Security Analyzer", USENIX Security
   2005. <https://www.cs.princeton.edu/~appel/papers/mulval.pdf>
8. Xiong, Legrand, Åberg and Lagerström, "Cyber security threat modeling based on the MITRE
   Enterprise ATT&CK Matrix", Software and Systems Modeling 21, 2022.
   <https://link.springer.com/article/10.1007/s10270-021-00898-7>
9. Bonhomme and Dulaunoy, 2026, preprint. <https://arxiv.org/pdf/2607.25572>
10. Radaideh and Khreis, "SMSI: System Model Security Inference", 2026, preprint.
    <https://arxiv.org/pdf/2604.23905>
