"""The commands of ``docs/Vertex-Sweeps.md`` run as the guide gives them.

The test runs each ``bash`` block of the guide, in order and in one shell, so
the settings, the functions and the tiers files are those that a reader gets.
A shell function stands in for each program that the guide calls. The one for
``uv`` records the arguments and the ``KATRA_*`` environment of each call. It
runs the command only where ``KATRA_OFFLINE`` is ``1``, which is the machine
check, so no block can reach a provider.

The shell starts in a folder that holds only the ``config`` folder of the
repository, as a new clone holds no ``evals/runs``. It stops at the first
command that fails and at a variable that no block sets. A placeholder with no
value in :data:`PLACEHOLDERS` fails the test.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.prices import unit_prices
from katra.deployment import Deployment
from katra.errors import ConfigError
from katra.model_tiers import SUPPORTED_VERSION, load_model_tiers
from tests.markdown_blocks import code_blocks
from tests.test_doc_command_lints import MODULE, command_parsers

GUIDE = (REPO_ROOT / "docs" / "Vertex-Sweeps.md").read_text(encoding="utf-8")

#: The value of each placeholder of the commands.
PLACEHOLDERS = {
    "<project>": "my-project",
    "<location>": "us",
    "<cap>": "5",
    "<base model>": "gemini-3.5-flash-lite",
    "<base level>": "low",
    "<strong model>": "gemini-3.8-flash",
}

#: The start of the script. ``$1`` is the Python that runs the machine check,
#: ``$2`` the repository and ``$3`` the file of the recorded calls: the fields
#: of a call end with a NUL, and an empty field ends the call.
PRELUDE = """\
set -eu
python=$1 repository=$2 calls=$3
git() { :; }
npm() { :; }
gcloud() { :; }
cd() { :; }
uv() {
  { env -0 | grep -z '^KATRA_' || true; printf '%s\\0' -- "$@" ''; } >> "$calls"
  if [ "${KATRA_OFFLINE:-}" = 1 ]; then
    PYTHONPATH=$repository/src:$repository "$python" "${@:3}"
  fi
}
"""


@dataclass(frozen=True)
class Call:
    """One call of ``uv`` by the guide."""

    env: dict[str, str]
    argv: list[str]


@dataclass(frozen=True)
class GuideRun:
    """What the shell printed, and the calls of the harness that it made."""

    printed: str
    sweeps: list[Call]


def _script(guide: str) -> str:
    """The ``bash`` blocks of ``guide`` as one script, with a value for each
    placeholder outside a comment line."""
    commands = "\n".join(code_blocks(guide, "bash"))
    return re.sub(
        r"<[a-z][a-z ]*>",
        lambda found: PLACEHOLDERS[found.group()],
        re.sub(r"^#.*$", "", commands, flags=re.MULTILINE),
    )


def _calls(recorded: str) -> list[Call]:
    calls = []
    for call in recorded.split("\0\0")[:-1]:
        fields = call.split("\0")
        split = fields.index("--")
        env = dict(field.split("=", 1) for field in fields[:split])
        calls.append(Call(env, fields[split + 1 :]))
    return calls


@pytest.fixture(scope="module")
def guide_run(tmp_path_factory: pytest.TempPathFactory) -> GuideRun:
    folder = tmp_path_factory.mktemp("clone")
    home = tmp_path_factory.mktemp("home")
    calls = home / "calls"
    shutil.copytree(REPO_ROOT / "config", folder / "config")
    done = subprocess.run(
        ["bash", "-c", PRELUDE + _script(GUIDE), "guide"]
        + [sys.executable, str(REPO_ROOT), str(calls)],
        cwd=folder,
        env={"HOME": str(home), "TMPDIR": str(home), "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    harness = ["run", "python", "-m", MODULE]
    sweeps = [
        Call(call.env, call.argv[len(harness) :])
        for call in _calls(calls.read_text(encoding="utf-8"))
        if call.argv[: len(harness)] == harness
    ]
    return GuideRun(done.stdout, sweeps)


def _parsed(argv: Sequence[str]) -> argparse.Namespace:
    return command_parsers()[argv[0]].parse_args(argv[1:])


def test_the_machine_check_ends_at_the_refused_model_call(guide_run):
    """The machine check is the one call with output, and it prints the one
    name that the guide gives for a machine that works."""
    assert guide_run.printed == "LiveInferenceRefused\n"


def test_each_command_parses_and_names_a_corpus_case(guide_run):
    """The parser of the harness takes each command, and the guide runs each
    mode that its sections name."""
    parsed = [_parsed(call.argv) for call in guide_run.sweeps]

    assert {args.mode for args in parsed} == {"analysis", "extraction", "end-to-end"}
    for args in parsed:
        for case in args.case:
            assert (CORPUS_DIR / case).is_dir(), case


def test_each_sweep_writes_its_own_artifact(guide_run):
    """``run`` refuses an ``--out`` that an earlier sweep used."""
    outs = [_parsed(call.argv).out for call in guide_run.sweeps]

    assert len(set(outs)) == len(outs)


def test_each_sweep_starts_on_its_settings(guide_run):
    """The deployment of each sweep builds: its tiers file and its sampling
    load, and both tiers run on Vertex AI at a price that the cap can count."""
    for call in guide_run.sweeps:
        deployment = Deployment.from_env(call.env)
        for tier in deployment.tiers.bound_tiers:
            route = deployment.tiers.selection_for(tier).route
            assert route.startswith("vertex_ai/")
            assert unit_prices(route) is not None, route


def _refused_models(guide: str, folder: Path) -> dict[str, str]:
    """Each Gemini model that ``guide`` names and the tiers loader refuses,
    with the reason."""
    refused = {}
    path = folder / "tiers.toml"
    for model in set(re.findall(r"\bgemini-\d[\w.-]*\w", guide)):
        path.write_text(
            f'version = {SUPPORTED_VERSION}\nreview_independence = "shared"\n'
            + "".join(
                f'[tiers.{tier}]\nvendor = "vertex"\nmodel = "{model}"\n'
                for tier in ("base", "strong")
            ),
            encoding="utf-8",
        )
        try:
            load_model_tiers(path, env={})
        except ConfigError as error:
            refused[model] = str(error)
    return refused


def test_the_settings_check_takes_each_model_of_the_guide(tmp_path):
    """The tables and the prose name models too, and not only the commands."""
    assert _refused_models(GUIDE, tmp_path) == {}


def test_a_preview_model_in_the_guide_is_refused(tmp_path):
    guide = GUIDE.replace("gemini-3.8-flash-cyber", "gemini-3.1-pro-preview")

    assert list(_refused_models(guide, tmp_path)) == ["gemini-3.1-pro-preview"]
