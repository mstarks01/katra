"""Each deploy environment that the guides give passes the start checks.

The test reads each environment from the text of the guide, the
``Dockerfile`` and ``compose.yaml``. It builds the web app on each one with
:func:`~webapp.main.create_app`, which runs each check of a start before the
app takes a request: among them the secret key, the network settings
(:func:`~katra.network.network_settings`) and the build of the job store,
which reads each ``KATRA_JOB_STORE``, ``KATRA_DATABASE_*`` and
``KATRA_OBJECT_*`` setting and refuses each one that the selected rows do not
read. The migration job runs the check of the database settings
(:func:`~katra.sql_store.engine_for`). No check opens a connection.

Each environment holds the ``KATRA_*`` lines of ``ENV`` in the final stage of
the ``Dockerfile``, because each container of the guides runs that image, and
the lines of the guide over them. Where a guide gives a staged recipe, each
stage that an operator deploys is an environment of its own.

The test replaces what it cannot use as the guide gives it:

- each placeholder, such as ``<dns-name>``, by a value of
  :data:`PLACEHOLDERS`;
- each ``*_FILE`` setting by a file that the test makes in a temporary
  directory, by :data:`FILE_MAKERS`;
- the home directory of the image, ``/home/katra``, by a temporary directory,
  through ``XDG_DATA_HOME`` and ``XDG_CONFIG_HOME``;
- the metadata server of Google Cloud by a credential of the platform, so the
  ``iam`` mode of the ``gcs`` object store and the ``cloudsql`` IAM token of
  the database build with no server;
- ``migrate_first_run_database`` by ``create_database``, which makes the
  database file, so no connection opens.

An unknown placeholder or ``*_FILE`` setting fails the test, and so does a
setting that the test cannot read: an ``--env-file``, an ``env_file`` of
Compose, an ``envFrom`` of Kubernetes, or a ``-e`` flag with no value. A heading or a
block that the test cannot find fails it too, so a change to a guide is red
and never skipped. No block of the guides names a TLS certificate file.
"""

from __future__ import annotations

import os
import re
import shlex
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from evals.harness.paths import REPO_ROOT
from katra.errors import ConfigError
from katra.network import TLS_CERT_FILE_VAR
from katra.sql_store import create_database, engine_for
from katra.store_settings import StoreConfigError
from tests.sql_stores import PLATFORM_CREDENTIAL
from tests.test_container_image import docker_runs, stages
from tests.test_network import tls_files
from webapp.main import create_app

CONFIGURATION = "docs/Configuration.md"
FIRST_RUN = "docs/First-Run.md"
DOCKERFILE = "Dockerfile"
COMPOSE = "compose.yaml"
SOURCES = (CONFIGURATION, FIRST_RUN, DOCKERFILE, COMPOSE)

#: The value of each placeholder of the guides.
PLACEHOLDERS = {
    "<dns-name>": "db.internal",
    "<bucket>": "katra-jobs",
    "<host>": "katra.example.com",
    "<project>": "my-project",
}


def _secret_key(path: Path) -> None:
    path.write_bytes(os.urandom(32))
    path.chmod(0o400)


def _password(path: Path) -> None:
    path.write_text("hunter2\n", encoding="utf-8")
    path.chmod(0o600)


def _ca(path: Path) -> None:
    path.parent.joinpath("ca").mkdir()
    cert = tls_files(path.parent / "ca", PLACEHOLDERS["<dns-name>"])[TLS_CERT_FILE_VAR]
    Path(cert).rename(path)


#: The file that the test makes for each ``*_FILE`` setting of a guide.
FILE_MAKERS: dict[str, Callable[[Path], None]] = {
    "KATRA_SECRET_KEY_FILE": _secret_key,
    "KATRA_SECRET_OLD_KEY_FILE": _secret_key,
    "KATRA_DATABASE_PASSWORD_FILE": _password,
    "KATRA_DATABASE_CA_FILE": _ca,
}


def _app_start(env: Mapping[str, str]) -> None:
    """The checks of a start of the web app."""
    create_app(env=env)


def _migration_start(env: Mapping[str, str]) -> None:
    """The check of the database settings of ``python -m katra.migrations``.

    ``migrate_database`` runs ``create_database`` and then connects, so this
    runs ``engine_for``, the check of each database setting before the
    connection. A check that ``migrate_database`` adds before the connection
    is not in it.
    """
    engine_for(env)


@dataclass(frozen=True)
class Deploy:
    """One environment of a guide, and the start that runs on it."""

    env: dict[str, str]
    start: Callable[[Mapping[str, str]], None]


def _section(text: str, heading: str) -> str:
    """The text under ``heading``, up to the next heading of its level or a
    higher one. A line in a code fence is no heading."""
    lines = text.splitlines()
    assert heading in lines, f"no heading {heading!r}"
    start = lines.index(heading) + 1
    level = len(heading.split()[0])
    body: list[str] = []
    fenced = False
    for line in lines[start:]:
        fenced ^= line.lstrip().startswith("```")
        if not fenced and re.match(rf"#{{1,{level}}} ", line):
            break
        body.append(line)
    return "\n".join(body)


def code_blocks(text: str, language: str) -> list[str]:
    """Each code block of ``language`` in ``text``, without its indent."""
    found = re.findall(
        rf"^( *)```{language}\n(.*?)^\1```", text, re.DOTALL | re.MULTILINE
    )
    return [textwrap.dedent(body) for _, body in found]


def _block(text: str, language: str, index: int = 0) -> str:
    blocks = code_blocks(text, language)
    assert len(blocks) > index, f"no {language} block {index} in the section"
    return blocks[index]


def _yaml_env(block: str) -> dict[str, str]:
    return {name: str(value) for name, value in yaml.safe_load(block).items()}


def _image_env(dockerfile: str) -> dict[str, str]:
    """The ``KATRA_*`` settings of each ``ENV`` of the final stage."""
    words = [
        word
        for line in stages(dockerfile)[-1]
        if line.startswith("ENV ")
        for word in line.split()[1:]
    ]
    pairs = (word.partition("=") for word in words)
    env = {name: value for name, _, value in pairs if name.startswith("KATRA_")}
    assert env, "the final stage of the Dockerfile sets no KATRA_ setting"
    return env


def _flag_env(command: str) -> dict[str, str]:
    """The settings of each ``-e`` and ``--env`` flag of a ``docker run``:
    ``-e NAME=value``, ``-eNAME=value``, ``--env NAME=value`` and
    ``--env=NAME=value``, each one quoted or not."""
    words = shlex.split(command)
    values = []
    for index, word in enumerate(words):
        assert not word.startswith("--env-file"), f"the test cannot read {word!r}"
        if word in ("-e", "--env"):
            values.append(words[index + 1])
        elif word.startswith("--env="):
            values.append(word.removeprefix("--env="))
        elif word.startswith("-e"):
            values.append(word.removeprefix("-e"))
    for value in values:
        assert "=" in value, f"{value!r} takes its value from the host"
    return dict(value.split("=", 1) for value in values)


def _compose_env(compose: str) -> dict[str, str]:
    """The ``environment`` of the service, a mapping or a list of lines."""
    service = (yaml.safe_load(compose).get("services") or {}).get("katra")
    assert service, "compose.yaml has no service katra"
    assert "env_file" not in service, "the test cannot read an env_file"
    environment = service.get("environment", {})
    if isinstance(environment, list):
        environment = dict(line.split("=", 1) for line in environment)
    return {name: str(value) for name, value in environment.items()}


def _pod_env(first_run: str) -> dict[str, str]:
    """The ``env`` of the container of the one pod of the guide."""
    blocks = code_blocks(first_run, "yaml")
    assert len(blocks) == 1, "the first-run guide does not give exactly one yaml block"
    (container,) = yaml.safe_load(blocks[0])["spec"]["containers"]
    assert "envFrom" not in container, "the test cannot read an envFrom"
    return {row["name"]: str(row["value"]) for row in container.get("env", [])}


def _replaced_lines(section: str) -> list[str]:
    """The settings that the sentence "in place of the lines" names."""
    sentence = re.search(r"in place of the lines(.*?)[:.]\n", section, re.DOTALL)
    assert sentence, "no sentence names the lines that the setup replaces"
    names = re.findall(r"`(KATRA_\w+)`", sentence.group(1))
    assert names, "the sentence names no setting"
    return names


def _replaced(env: Mapping[str, str], section: str) -> dict[str, str]:
    """``env`` with the first yaml block of ``section`` in place of the lines
    that the section names."""
    replaced = _replaced_lines(section)
    kept = {name: value for name, value in env.items() if name not in replaced}
    return kept | _yaml_env(_block(section, "yaml"))


def _job_env(section: str) -> dict[str, str]:
    """The settings of ``--set-env-vars`` in the ``gcloud run jobs create``
    command of ``section``."""
    match = re.search(r"--set-env-vars=(\S+)", section)
    assert match, "the migration job sets no environment"
    return dict(pair.split("=", 1) for pair in match.group(1).split(","))


def _cloud_run(text: str, image: dict[str, str]) -> dict[str, Deploy]:
    """The two stages of each setup of the Cloud Run guide, and the job of
    the migration. The setup with no database password changes no setting of
    the second stage, so its first stage is enough."""
    guide = _section(text, "### One instance on Cloud Run")
    migration = _section(guide, "#### 5. Run the migration as a Cloud Run job")
    first = _yaml_env(_block(_section(guide, "#### 6. Deploy the service"), "yaml"))
    final = re.search(
        r"`(KATRA_PUBLIC_ORIGIN): (\S+)`",
        _section(guide, "#### 7. Set the final origin, then open the setup"),
    )
    assert final, "step 7 gives no origin"
    one = _section(guide, "#### The one-container setup")
    one_first = _replaced(first, one)
    login = _section(guide, "#### Cloud Run with no database password")
    no_password = _replaced(first, login)
    return {
        "Cloud Run, the migration job": Deploy(
            image | _job_env(migration), _migration_start
        ),
        "Cloud Run, no password, the migration job": Deploy(
            image | _job_env(login), _migration_start
        ),
        "Cloud Run, no password, step 6": Deploy(image | no_password, _app_start),
        "Cloud Run, no password, one container, step 6": Deploy(
            image | _replaced(one_first, login), _app_start
        ),
        "Cloud Run, two containers, step 6": Deploy(image | first, _app_start),
        "Cloud Run, two containers, step 7": Deploy(
            image | first | {final[1]: final[2]}, _app_start
        ),
        "Cloud Run, one container, step 6": Deploy(image | one_first, _app_start),
        "Cloud Run, one container, step 7": Deploy(
            image | one_first | _yaml_env(_block(one, "yaml", 1)), _app_start
        ),
    }


def documented_deploys(texts: Mapping[str, str]) -> dict[str, Deploy]:
    """Each deploy environment of the guides in ``texts``, by a name that
    says where the guide gives it."""
    image = _image_env(texts[DOCKERFILE])
    runs = docker_runs(texts[FIRST_RUN])
    assert runs, "the first-run guide gives no docker run command"
    return {
        "the image": Deploy(image, _app_start),
        COMPOSE: Deploy(image | _compose_env(texts[COMPOSE]), _app_start),
        "the Kubernetes pod": Deploy(image | _pod_env(texts[FIRST_RUN]), _app_start),
        **{
            f"docker run {number}": Deploy(image | _flag_env(run), _app_start)
            for number, run in enumerate(runs, 1)
        },
        **_cloud_run(texts[CONFIGURATION], image),
    }


def _texts() -> dict[str, str]:
    return {path: (REPO_ROOT / path).read_text(encoding="utf-8") for path in SOURCES}


def _controlled(env: Mapping[str, str], directory: Path) -> dict[str, str]:
    """``env`` with each placeholder, each file and the home of the image
    replaced by one that the test controls."""
    directory.mkdir()
    controlled = {
        "XDG_DATA_HOME": str(directory / "data"),
        "XDG_CONFIG_HOME": str(directory / "config"),
    }
    for name, value in env.items():
        value = re.sub(r"<[^>]+>", lambda found: PLACEHOLDERS[found.group()], value)
        if name.endswith("_FILE"):
            path = directory / Path(value).name
            FILE_MAKERS[name](path)
            value = str(path)
        controlled[name] = value
    return controlled


@pytest.fixture
def no_connection(monkeypatch):
    """No start in the test reaches a server or migrates a database."""
    monkeypatch.setattr("google.auth.default", lambda **_: (PLATFORM_CREDENTIAL, None))
    monkeypatch.setattr("katra.sql_store.migrate_first_run_database", create_database)


def _refusals(deploys: Mapping[str, Deploy], directory: Path) -> dict[str, str]:
    refused = {}
    for number, (name, deploy) in enumerate(deploys.items()):
        try:
            deploy.start(_controlled(deploy.env, directory / str(number)))
        except (ConfigError, StoreConfigError) as error:
            refused[name] = str(error)
    return refused


def test_each_documented_deploy_passes_the_start_checks(no_connection, tmp_path):
    deploys = documented_deploys(_texts())

    assert _refusals(deploys, tmp_path) == {}


def test_the_one_container_setup_replaces_the_lines_of_the_proxy():
    """The one container listens on the port of Cloud Run, and trusts no proxy."""
    env = documented_deploys(_texts())["Cloud Run, one container, step 6"].env

    assert "KATRA_TRUSTED_PROXIES" not in env
    assert (env["KATRA_BIND"], env["KATRA_PORT"]) == ("0.0.0.0", "8080")


def test_each_shape_of_a_docker_env_flag_is_read():
    command = 'docker run -e "KATRA_A=1" --env=KATRA_B=2 -eKATRA_C=3 --env KATRA_D=4'

    assert _flag_env(command + " --name my-e image") == {
        "KATRA_A": "1",
        "KATRA_B": "2",
        "KATRA_C": "3",
        "KATRA_D": "4",
    }


def test_a_documented_deploy_that_a_start_refuses_fails(no_connection, tmp_path):
    """An ``https`` origin on ``0.0.0.0`` with no TLS file stops the start."""
    texts = _texts()
    texts[CONFIGURATION] = texts[CONFIGURATION].replace(
        "KATRA_BIND: 127.0.0.1", "KATRA_BIND: 0.0.0.0", 1
    )

    refused = _refusals(documented_deploys(texts), tmp_path)

    assert list(refused) == ["Cloud Run, two containers, step 7"]
    assert "needs the app's own TLS" in refused["Cloud Run, two containers, step 7"]


#: The flags of a ``docker run`` command of the guide, which a case changes.
_RUN_FLAGS = "--tmpfs /tmp --memory 2g"


@pytest.mark.parametrize(
    ("path", "old", "new", "message"),
    [
        (CONFIGURATION, "### One instance on Cloud Run", "", "no heading"),
        (CONFIGURATION, "#### 6. Deploy the service", "", "no heading"),
        (CONFIGURATION, "#### The one-container setup", "", "no heading"),
        (CONFIGURATION, "#### Cloud Run with no database password", "", "no heading"),
        (CONFIGURATION, "--set-env-vars=", "", "sets no environment"),
        (CONFIGURATION, "for example `KATRA_PUBLIC_ORIGIN", "", "gives no origin"),
        (CONFIGURATION, "in place of the lines", "", "names the lines"),
        (
            CONFIGURATION,
            "  ```yaml\n  KATRA_PUBLIC_ORIGIN",
            "  ```sh\n  KATRA_PUBLIC_ORIGIN",
            "no yaml block 1",
        ),
        (FIRST_RUN, "docker run", "", "gives no docker run"),
        (FIRST_RUN, "```yaml\nspec:", "", "exactly one yaml block"),
        (FIRST_RUN, "      image: katra-web\n", "      envFrom: []\n", "an envFrom"),
        (FIRST_RUN, _RUN_FLAGS, f"--env-file katra.env {_RUN_FLAGS}", "cannot read"),
        (FIRST_RUN, _RUN_FLAGS, f"-e KATRA_BIND {_RUN_FLAGS}", "from the host"),
        (COMPOSE, "services:", "spare:", "no service katra"),
        (COMPOSE, "    read_only: true", "    env_file: katra.env", "an env_file"),
        (DOCKERFILE, "KATRA_BIND=0.0.0.0", "", "sets no KATRA_ setting"),
    ],
)
def test_a_block_that_the_test_cannot_find_or_read_fails(path, old, new, message):
    texts = _texts()
    assert old in texts[path]
    texts[path] = texts[path].replace(old, new or "changed")

    with pytest.raises(AssertionError, match=message):
        documented_deploys(texts)
