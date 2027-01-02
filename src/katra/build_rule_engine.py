"""Build the rule engine for this host: ``python -m katra.build_rule_engine``.

The web app runs the same build at its start. Each other install runs this
command one time after the install and after each update (ADR 0187).
"""

from __future__ import annotations

import sys

from katra.cargo_build import build_program
from katra.install_paths import DEFAULT_RULE_ENGINE_DIR
from katra.rego_rules import RULE_ENGINE, RULE_ENGINE_FLAGS

if __name__ == "__main__":
    fault = build_program(DEFAULT_RULE_ENGINE_DIR, RULE_ENGINE, *RULE_ENGINE_FLAGS)
    sys.exit(f"{fault.output}{fault.reason}" if fault else 0)
