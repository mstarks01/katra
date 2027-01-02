"""The **Precondition** of ASVS, which ``lead_rules/rules.rego`` of its folder
decides.

The docstring of :class:`~katra.system_model.Process` names ``asvs_precondition``, and
that docstring is in the answer schema that the extraction model reads. So a new name
changes each request.
"""

from __future__ import annotations

from katra.frameworks.asvs.catalog import FOLDER

__all__ = ["asvs_precondition"]

# test-only: the docstring of Process names it, and a model reads that docstring.
asvs_precondition = FOLDER.rules.precondition
