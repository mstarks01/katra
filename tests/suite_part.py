"""The variables that choose the part of the suite that a pytest run keeps
(tests/conftest.py). CI's offline suite runs in parts (.github/workflows/ci.yml).
Also the arguments and the environment of a pytest run that a command starts.

This module loads no fixture, so a command can import it before ``pytest.main``.
"""

from __future__ import annotations

import os

#: ``k/n`` runs only part ``k`` (from 0) of ``n`` parts of the collected tests.
SHARD_VAR = "KATRA_TEST_SHARD"
#: Where one worker writes the collected and the kept test IDs of its part,
#: which .github/scripts/suite_parts.py compares across the parts.
SHARD_IDS_VAR = "KATRA_TEST_SHARD_IDS"
#: The xdist worker of a run: worker ``gw0`` writes the IDs of the part.
XDIST_WORKER_VAR = "PYTEST_XDIST_WORKER"
#: The variables of a pytest run that a child run must not inherit: the CI part
#: that the child would run and write the test IDs of.
PARENT_RUN_VARS = (SHARD_VAR, SHARD_IDS_VAR, XDIST_WORKER_VAR)

#: The arguments of each pytest run that a command starts.
PYTEST = ("-q", "-p", "no:cacheprovider")


def child_env() -> dict[str, str]:
    """The environment that a child pytest inherits."""
    return {
        var: value for var, value in os.environ.items() if var not in PARENT_RUN_VARS
    }
