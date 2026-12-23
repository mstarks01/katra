"""The variables that choose the part of the suite that a pytest run keeps
(tests/conftest.py). CI's offline suite runs in parts (.github/workflows/ci.yml).

This module loads no fixture, so a command can import it before ``pytest.main``.
"""

#: ``k/n`` runs only part ``k`` (from 0) of ``n`` parts of the collected tests.
SHARD_VAR = "KATRA_TEST_SHARD"
#: Where one worker writes the collected and the kept test IDs of its part,
#: which .github/scripts/suite_parts.py compares across the parts.
SHARD_IDS_VAR = "KATRA_TEST_SHARD_IDS"
#: The xdist worker of a run: worker ``gw0`` writes the IDs of the part.
XDIST_WORKER_VAR = "PYTEST_XDIST_WORKER"
