"""The checks that run inside the built image (ADR 0161).

The image job of CI runs :mod:`tests.image_checks` in the built image. These
tests hold the check of the cut list to its result, and run each run-time
check on the installed packages of the suite, so a check that breaks fails
here before it fails in the image job.
"""

from __future__ import annotations

import pytest

from tests import image_checks


def test_a_listed_path_that_is_still_installed_fails_the_check(tmp_path):
    """The image check names each listed path that is still installed, and
    passes when no listed path is."""
    kept, *_ = image_checks.cuts()
    (tmp_path / kept).parent.mkdir(parents=True)
    (tmp_path / kept).write_bytes(b"")

    assert image_checks.kept_cuts(tmp_path) == [kept]
    (tmp_path / kept).unlink()
    assert image_checks.kept_cuts(tmp_path) == []


def test_each_cut_states_its_reason():
    reasons = image_checks.cuts()

    assert reasons
    assert all(
        isinstance(reason, str) and reason.strip() for reason in reasons.values()
    )


@pytest.mark.parametrize("name", list(image_checks.RUN_TIME_CHECKS))
def test_each_run_time_check_passes_on_the_installed_packages(name):
    image_checks.RUN_TIME_CHECKS[name]()
