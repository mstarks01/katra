"""The folder of ASVS, and the closed sets of its catalog that its record spells.

The catalog holds the 345 requirements of ASVS 5.0.0 (``frameworks/asvs/``).
:class:`~katra.frameworks.folder.Catalog` reads it. The standard publishes the
chapter, the section, the identifier, the description and the level of a
requirement. So ``applicability.json`` and ``questions.json`` are this repository's
own.

**An applicability row answers "is there a subject", never "is it met".** A password
rule applies because users sign in with a password, and its minimum length is the
conformance question that a lane asks later. ``always`` marks a subject that each web
application or service has, such as TLS. A subject that a real application can lack is
a capability, also where the description rarely says so: an unknown is a true answer,
and ``always`` would include the requirement for an application with no such subject.
"""

from __future__ import annotations

from typing import Literal, get_args

from katra.bands import Band, band_of
from katra.frameworks import FrameworkPackageError
from katra.frameworks.folder import RequirementLevel, load_folder

__all__ = [
    "ASVS_LEVELS",
    "ASVS_VERSION",
    "CATALOG",
    "DOCUMENTATION_REQUIREMENTS",
    "FOLDER",
    "REQUIREMENT_BANDS",
    "AsvsChapter",
    "AsvsLevel",
    "requirement_band",
]

#: The level that an organization chooses. A run at level 2 rules on the requirements
#: of level 1 and level 2. ASVS 5.0 tells the organization to choose, so nothing in a
#: **Valid System Model** picks one, and the level is an option of the job.
AsvsLevel = RequirementLevel
ASVS_LEVELS: tuple[AsvsLevel, ...] = get_args(AsvsLevel)

#: One lane, which the record and the report hold as a closed set. The package does not
#: load where it differs from the chapters of the catalog.
AsvsChapter = Literal[
    "encoding-and-sanitization",
    "validation-and-business-logic",
    "web-frontend-security",
    "api-and-web-service",
    "file-handling",
    "authentication",
    "session-management",
    "authorization",
    "self-contained-tokens",
    "oauth-and-oidc",
    "cryptography",
    "secure-communication",
    "configuration",
    "data-protection",
    "secure-coding-and-architecture",
    "security-logging-and-error-handling",
    "webrtc",
]

FOLDER = load_folder("asvs")
if FOLDER.catalog is None:
    raise FrameworkPackageError("the folder of asvs has no catalog")
CATALOG = FOLDER.catalog
ASVS_VERSION = FOLDER.file.version

#: Each requirement that asks for a document, so its evidence kind is ``prose``. The
#: docstring of a proposal names this constant, and that docstring is in the answer
#: schema that a lane reads. So a new name changes each request.
DOCUMENTATION_REQUIREMENTS = CATALOG.documents

#: ASVS's bands, the highest first: level 1, the first layer of defence, down to level
#: 3, then a claim that names no published requirement.
REQUIREMENT_BANDS: tuple[str, ...] = (
    *(f"level {level}" for level in sorted(ASVS_LEVELS)),
    "",
)


def requirement_band(requirement: str) -> Band:
    """The band of a requirement: level 1 is the highest.

    ASVS grades no harm, and 5.0 defines a level as the priority of a requirement. An
    ID that the catalog does not hold ranks last. This is the one reader of how ASVS
    ranks a requirement, for a claim and for a capability question alike.
    """
    found = CATALOG.by_id.get(requirement)
    return band_of(REQUIREMENT_BANDS, f"level {found.level}" if found else "")
