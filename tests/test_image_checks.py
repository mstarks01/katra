"""The checks that run inside the built image (ADR 0161).

The image job of CI runs :mod:`tests.image_checks` in the built image. These
tests hold the check of the listed paths to its result, and run each run-time
check on the installed packages of the suite, so a check that breaks fails
here before it fails in the image job.
"""

from __future__ import annotations

import re
import sysconfig

import pytest

from tests import image_checks


def test_a_listed_path_that_is_still_installed_fails_the_check(tmp_path, monkeypatch):
    """The image check names each listed path that is still installed, and
    passes when no listed path is."""
    monkeypatch.setattr(sysconfig, "get_path", lambda name: tmp_path)
    kept, *_ = image_checks.listed_paths()
    (tmp_path / kept).parent.mkdir(parents=True)
    (tmp_path / kept).write_bytes(b"")

    with pytest.raises(image_checks.ImageCheckFailed, match=re.escape(kept)):
        image_checks.check_that_no_listed_path_is_installed()
    (tmp_path / kept).unlink()
    image_checks.check_that_no_listed_path_is_installed()


def test_each_listed_path_states_its_reason():
    reasons = image_checks.listed_paths()

    assert reasons
    assert all(
        isinstance(reason, str) and reason.strip() for reason in reasons.values()
    )


@pytest.mark.parametrize("name", list(image_checks.RUN_TIME_CHECKS))
def test_each_run_time_check_passes_on_the_installed_packages(name):
    image_checks.RUN_TIME_CHECKS[name]()
