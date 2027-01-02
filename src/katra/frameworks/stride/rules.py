"""STRIDE's deterministic candidate rules.

A **Candidate** is not a finding. It is a mechanically evaluated condition over
the typed graph of a job, such as "this flow crosses a trust boundary and its
``authentication`` is unverified". A lane agent gets it as something to look at.
Whether it is a threat, and what the attacker achieves, is the judgement of the
agent.

The rules are in the two files of ``lead_rules`` (:mod:`katra.rego_rules`).
``rules.rego`` holds the condition of each rule and the facts that a lead
shows. ``rules.toml`` holds its lane, its question and its other texts. To add a
rule, write both parts under one rule ID. Where the rule reads an assertion
predicate, also name it in :data:`PREDICATE_READERS`, and class the predicate
``required`` in :data:`PREDICATE_CLASSES`.

The retrieval tables that select a **Reference Note** or a **Worked Case** key on
the rule IDs, and they are this package's for the same reason as the rules: a
rule decides which lane sees a lead, and a lane is a framework's own unit.

A candidate is never evidence. It carries no severity, no attacker story and no
claim that anything is wrong, and it cannot become a
:class:`~katra.frameworks.stride.record.Threat`. Its whole contribution is
attention.

Two rules may fire on one attribute from different lanes, and that is correct.
An unverified ``authentication`` on a boundary-crossing flow is a spoofing
question and an attribution question, and the two agents answer differently.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from katra.frameworks import ReadClass
from katra.rego_rules import load_rules

__all__ = [
    "PREDICATE_CLASSES",
    "PREDICATE_READERS",
    "RULES",
    "stride_precondition",
    "stride_precondition_facts",
]

RULES, stride_precondition, stride_precondition_facts = load_rules(
    "stride", Path(__file__).with_name("lead_rules")
)

#: Each assertion predicate with no graph field that a rule here reads, and
#: that rule, which turns a row of it into a lead. A fact of these kinds reaches
#: a lane as an evidence row whatever this table says.
PREDICATE_READERS: Mapping[str, str] = MappingProxyType(
    {
        "mfa-requirement": "spoofing-second-factor-stated-absent",
        "origin-verification": "spoofing-origin-stated-unverified",
        "signature-verification": "tampering-signature-stated-unverified",
        "destination-verification": (
            "information-disclosure-destination-stated-unverified"
        ),
        "credential-sharing": "repudiation-shared-credential",
        "record-attribution": "repudiation-record-names-intermediary",
        "content-validation": "tampering-content-stated-unvalidated",
        "credential-rotation": "spoofing-standing-credential",
        "credential-expiry": "spoofing-standing-credential",
        "credential-revocation": "spoofing-standing-credential",
    }
)

#: How this framework reads each predicate with no graph field (ADR 0182,
#: rule 3), each written out rather than generated, so a predicate added to the
#: registry fails the package gate until somebody classes it here.
PREDICATE_CLASSES: Mapping[str, ReadClass] = MappingProxyType(
    {
        # A rule of PREDICATE_READERS reads it.
        "mfa-requirement": "required",
        "origin-verification": "required",
        "signature-verification": "required",
        "destination-verification": "required",
        "credential-sharing": "required",
        "record-attribution": "required",
        "content-validation": "required",
        "credential-rotation": "required",
        "credential-expiry": "required",
        "credential-revocation": "required",
        # The rules read it to place each other fact about a principal.
        "represented-by": "required",
        # A rule names it in `informed_by`, and the early list ranks its
        # question kind from it.
        "capacity-limits-rate": "required",
        "capacity-limits-size": "required",
        "capacity-limits-concurrency": "required",
        "capacity-limits-quota": "required",
        "audit-evidence-record-protected": "required",
        "authorization-scope-checks-each-request": "required",
        "authorization-scope-least-privilege": "required",
        "authorization-scope-checks-ownership": "required",
        "stored-copy-integrity": "required",
        "stored-copy-access-encrypted": "required",
        "stored-copy-access-restricted": "required",
        "reachability-named-callers": "required",
        "provenance-sender": "required",
        "provenance-integrity": "required",
        "code-execution": "required",
        "physical-access": "required",
        "content-validation-validates": "required",
        "content-validation-encodes": "required",
        "destination": "required",
        "security-configuration-cookies": "required",
        "security-configuration-headers": "required",
        "security-configuration-cross-origin": "required",
        "security-configuration-secret-store": "required",
        "failure-handling-fails-closed": "required",
        "failure-handling-alerts": "required",
        "failure-handling-recovers": "required",
        "update-process-scheduled": "required",
        "update-process-vulnerability-alerts": "required",
        "update-process-tested": "required",
        "data-exposure-minimal-fields": "required",
        "data-exposure-clean-logs": "required",
        "data-exposure-restricted-readers": "required",
        # Its value is free text, or it names a role, an owner or a resource
        # that the graph often has no element for, and a rule reads structure,
        # never prose. Only the lane reads the row.
        "credential-lifetime": "evidence",
        "credential-custody": "evidence",
        "authorization-grant": "evidence",
        "administrative-authority": "evidence",
        "tenant-ownership": "evidence",
    }
)
