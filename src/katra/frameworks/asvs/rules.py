"""ASVS's Candidate rules, and the precondition that the standard never states.

The rules are in the two files of ``lead_rules`` (:mod:`katra.rego_rules`), and all
of them are this repository's own. ASVS publishes the chapter, the section, the
identifier, the description and the level of a requirement, and no condition under
which it applies. So nothing selects a requirement for a system unless this
repository writes it.

Most rules look for terms in the text of an element, such as the name of a
database. ``rules.toml`` holds the terms. The other rules read the structure: a
channel with no stated protection, a write of an asset that no record names, and a
crossing from an external entity.

A **Candidate** is a lead rather than a gate, and it decides no applicability.
Whether one requirement applies is the rule in
:mod:`katra.frameworks.asvs.applicability`, which reads typed capabilities and
never a term. A lane agent still analyses its chapter when no rule fires.

Each lane has one rule or more, because the key of retrieval is the fired rule. A
lane with no rule would get no reference note and no worked case.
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
    "asvs_precondition",
    "asvs_precondition_facts",
]

#: The docstring of :class:`~katra.system_model.Process` names ``asvs_precondition``,
#: and that docstring is in the answer schema that the extraction model reads. So a
#: new name changes each request.
RULES, asvs_precondition, asvs_precondition_facts = load_rules(
    "asvs", Path(__file__).with_name("lead_rules")
)

#: How this framework reads each predicate with no graph field (ADR 0182,
#: rule 3), each written out rather than generated, so a predicate added to the
#: registry fails the package gate until somebody classes it here. The rules
#: here find where a requirement applies, by a technology or a structure that
#: the graph shows, so a stated fact changes how a lane rules a requirement and
#: never which requirements it is shown. A predicate that a rule names in its
#: ``informed_by`` is ``required``, because the code that ranks questions
#: reads it. Only the lane reads each other one.
PREDICATE_CLASSES: Mapping[str, ReadClass] = MappingProxyType(
    {
        "administrative-authority": "evidence",
        "audit-evidence-record-protected": "required",
        "authorization-grant": "evidence",
        "authorization-scope-checks-each-request": "required",
        "authorization-scope-checks-ownership": "required",
        "authorization-scope-least-privilege": "required",
        "capacity-limits-concurrency": "evidence",
        "capacity-limits-quota": "required",
        "capacity-limits-rate": "required",
        "capacity-limits-size": "required",
        "code-execution": "required",
        "content-validation": "evidence",
        "content-validation-encodes": "required",
        "content-validation-validates": "required",
        "credential-custody": "evidence",
        "credential-expiry": "evidence",
        "credential-lifetime": "evidence",
        "credential-revocation": "evidence",
        "credential-rotation": "evidence",
        "credential-sharing": "evidence",
        "data-exposure-clean-logs": "required",
        "data-exposure-minimal-fields": "required",
        "data-exposure-restricted-readers": "required",
        "destination": "required",
        "destination-verification": "evidence",
        "failure-handling-alerts": "required",
        "failure-handling-fails-closed": "evidence",
        "failure-handling-recovers": "evidence",
        "mfa-requirement": "evidence",
        "origin-verification": "evidence",
        "physical-access": "evidence",
        "provenance-integrity": "required",
        "provenance-sender": "required",
        "reachability-named-callers": "evidence",
        "record-attribution": "required",
        "represented-by": "evidence",
        "security-configuration-cookies": "required",
        "security-configuration-cross-origin": "required",
        "security-configuration-headers": "required",
        "security-configuration-secret-store": "required",
        "signature-verification": "evidence",
        "stored-copy-access-encrypted": "required",
        "stored-copy-access-restricted": "required",
        "stored-copy-integrity": "evidence",
        "tenant-ownership": "evidence",
        "update-process-scheduled": "required",
        "update-process-tested": "required",
        "update-process-vulnerability-alerts": "required",
    }
)

#: The rule here that turns a row of a predicate with no graph field into a
#: lead. No rule of this framework reads such a predicate.
PREDICATE_READERS: Mapping[str, str] = MappingProxyType({})
