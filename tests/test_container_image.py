"""The container image of the web app keeps its security properties.

The ``Dockerfile`` builds the image (#2447, ADR 0141). This machine builds no
image, so the image workflow in CI builds and runs it, and these tests read the
``Dockerfile``, the ``.dockerignore`` and ``compose.yaml`` as text. Each test
checks one property of a file, so an edit that keeps each property passes:

- each base image and each image that a stage copies from has a digest, no
  ``ADD`` fetches a file, and no ``SHELL`` changes what a ``RUN`` runs;
- each package install reads its lock file, runs no install script, and
  keeps no package list and no cache in its layer;
- the final stage has only the ``RUN`` that makes the user, its ``COPY``
  layers keep the owner and the mode of each file, its last layer is the
  application code, its user is ``katra``, its command is one ``CMD`` of
  Python in exec form, and the bind is the only setting of the app that it
  sets;
- the ``node`` stage has the Node version of the diagram reader;
- ``compose.yaml`` builds the image from the ``Dockerfile``, publishes the
  one port on the loopback address of the host, keeps each state directory on
  its named volume, and has each run-time setting and no other key.

The image job checks what only a built image shows. No test holds the order of
the layers, which only the layer cache needs.
"""

import ast
import csv
import json
import re
import shlex
import sys
import textwrap
from collections.abc import Iterable
from itertools import takewhile
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from evals.harness.paths import REPO_ROOT
from image_cuts import read_cuts
from katra import install_paths
from tests.factories import wheel_includes
from tests.source_tree import (
    PYTHON,
    WHOLE_TREE,
    closure_files,
    declared_subset,
    held_files,
    import_closure,
    imports,
    matching,
    parse,
    source_files,
    workflow_paths,
)

pytestmark = pytest.mark.lint

#: The Node version of the diagram reader. The image of the ``node`` stage
#: has this version.
NODE_VERSION = (
    (REPO_ROOT / "diagram_reader" / ".node-version").read_text(encoding="utf-8").strip()
)

#: The one ``RUN`` of the final stage: the user of the app, and the
#: directories under its home that keep the state of the app. Each directory
#: belongs to the user. A ``RUN`` that installs a package changes this text.
_IMAGE_USER = (
    "RUN groupadd --system --gid 10001 katra"
    " && useradd --system --uid 10001 --gid katra --create-home"
    " --home-dir /home/katra --shell /usr/sbin/nologin katra"
    " && install -d -m 0700 -o katra -g katra /home/katra/.config"
    " /home/katra/.config/katra /home/katra/.local /home/katra/.local/share"
    " /home/katra/.local/share/katra"
)

#: The last layer of the final stage: the application code. So a change to
#: the code rebuilds only this layer.
_IMAGE_CODE = "COPY . /app"

#: The one setting of the app that the final stage sets. The app binds each
#: address of the container and keeps the default Public Origin (ADR 0141).
IMAGE_SETTINGS = {"KATRA_BIND": "0.0.0.0"}

#: The instructions that make a layer.
LAYER_INSTRUCTIONS = frozenset({"FROM", "RUN", "COPY", "ADD"})

#: A parser directive, such as ``# syntax=``, which selects a BuildKit
#: frontend, or ``# escape=``, which changes how the parser reads each line.
_DIRECTIVE = re.compile(r"#\s*(?:syntax|escape|check)\s*=", re.IGNORECASE)

#: A character that is not printable ASCII and not a line end. Python reads
#: some of these characters, such as ``\r`` and ``\x1f``, as white space or as
#: a line end, and BuildKit does not. So the lint refuses each of them, and
#: reads only text on which the two agree.
_FOREIGN = re.compile(r"[^\n -~]")

#: The digest of an image reference.
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")

#: The end of one command of a shell line.
_COMMAND_END = re.compile(r"&&|\|\||[;|]")

#: A word that names a package tool in a ``RUN``, with or without a path in
#: front of the name. Each such word starts a command that
#: :data:`_TOOL_COMMANDS` must allow.
_TOOL = re.compile(
    r"(?<![\w.-])(?:[\w./$-]*/)?(?:npm|npx|uv|uvx|pip[\w.]*|cargo)(?![\w.-])"
)

#: The commands of the tools of :data:`_TOOL` that a ``RUN`` may run: the
#: first words of each command, and the flags that it holds. So each install
#: reads its lock file, runs no install script and keeps no cache. Each other
#: command of these tools, such as ``pip install``, ``npm install`` or
#: ``npm rebuild``, fails. The lint cannot read a command that a variable
#: names.
_TOOL_COMMANDS = {
    ("npm", "ci"): {"--ignore-scripts"},
    ("npm", "cache", "clean"): {"--force"},
    ("npm", "run", "build"): set(),
    ("npm", "sbom"): set(),
    ("uv", "sync"): {"--frozen", "--no-cache"},
    ("cargo", "build"): {"--locked"},
}

#: For each package manager whose install leaves files in its layer: its name,
#: the pattern of its command, and the text that its ``RUN`` must hold after
#: the last command, so that the layer keeps no package list and no cache. The
#: ``apt`` pattern needs a space after the name, so the path
#: ``/var/lib/apt/lists`` does not match it.
_CLEANUP = (
    ("apt", re.compile(r"\bapt(?:-get)?\s"), "rm -rf /var/lib/apt/lists/*"),
    ("npm", re.compile(r"\bnpm ci\b"), "npm cache clean --force"),
)

#: The paths that the build context may hold. Each other path, such as
#: ``.git``, ``tests``, ``evals``, ``docs`` and local state, stays out.
CONTEXT = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "LICENSE",
        "LICENSE-CC-BY-SA-4.0.txt",
        "NOTICE",
        "config",
        "diagram_reader",
        "domains",
        "examples/orders.md",
        "frameworks",
        "image_decoder",
        "prompts",
        "src",
        "webapp",
    }
)

#: The local state inside the paths of :data:`CONTEXT`, which the
#: ``.dockerignore`` must exclude again. The credential patterns of the
#: ``.gitignore`` come in addition, through :func:`credential_patterns`.
EXCLUDED_AGAIN = (
    "diagram_reader/node_modules",
    "diagram_reader/dist",
    "image_decoder/target",
    "**/__pycache__",
)

#: The comment of the ``.gitignore`` that starts its block of credential
#: patterns. The block ends at the next blank line.
_CREDENTIALS = "# Credentials and keys"


def instructions(text: str) -> list[str]:
    """The instructions of the ``Dockerfile`` ``text``, each on one line, with
    its keyword in upper case.

    Docker removes each comment line and each blank line first, so a ``\\``
    at the end of a comment continues nothing. Then Docker removes each ``\\``
    at the end of a line, with the line end, and puts nothing in its place.
    Docker reads a keyword in any case. The text holds only the characters
    that :data:`_FOREIGN` lets through.
    """
    code = "\n".join(
        line
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )
    joined = re.sub(r"\\ *\n", "", code)
    found = []
    for line in joined.splitlines():
        keyword, *rest = line.split()
        found.append(" ".join([keyword.upper(), *rest]))
    return found


def rules(text: str) -> list[str]:
    """The rules of an ignore file ``text``: each line that is not blank and not
    a comment. An ignore file has no continuation line."""
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    ]


def stages(text: str) -> list[list[str]]:
    """The instructions of ``text``, one list for each ``FROM``.

    An ``ARG`` before the first ``FROM`` gives only a value that a ``FROM``
    can read. The pin check reads each ``FROM`` as written, so it refuses a
    ``FROM`` that takes its image from an ``ARG``, and such an ``ARG`` is in
    no stage.
    """
    found: list[list[str]] = []
    for line in instructions(text):
        if line.startswith("FROM "):
            found.append([])
        if found:
            found[-1].append(line)
        elif not line.startswith("ARG "):
            raise ValueError(f"an instruction comes before the first FROM: {line}")
    return found


def _flags(line: str) -> list[str]:
    """The flags of the instruction ``line``, such as ``--from=node``: each
    word after the keyword that starts with ``--``, up to the first word that
    does not."""
    return list(takewhile(lambda word: word.startswith("--"), line.split()[1:]))


def _arguments(line: str) -> list[str]:
    """The words of the instruction ``line`` after its keyword and its flags."""
    return line.split()[1 + len(_flags(line)) :]


def _stage_name(stage: list[str]) -> str | None:
    """The name that the ``FROM … AS <name>`` of ``stage`` gives, in lower
    case as Docker reads it, or ``None``."""
    match _arguments(stage[0]):
        case [_, word, name] if word.upper() == "AS":
            return name.lower()
    return None


def _sources(line: str) -> list[str]:
    """Each image or stage that the instruction ``line`` reads: the image of a
    ``FROM``, and the source of each ``--from`` flag and each ``from`` option
    of a ``--mount`` flag. BuildKit reads the options of a mount as one CSV
    line, and reads each key in any case."""
    flags = _flags(line)
    found = [
        flag.removeprefix("--from=") for flag in flags if flag.startswith("--from=")
    ]
    found.extend(
        value
        for flag in flags
        if flag.startswith("--mount=")
        for option in next(csv.reader([flag.removeprefix("--mount=")]))
        for key, _, value in [option.partition("=")]
        if key.lower() == "from"
    )
    if line.startswith("FROM "):
        found.append(_arguments(line)[0])
    return found


def image_settings(stage: list[str]) -> dict[str, str]:
    """The ``KATRA_*`` settings that the ``ENV`` instructions of ``stage`` set,
    with the last value of each.

    An ``ENV`` has two forms: ``ENV <name>=<value> …``, whose words Docker
    splits as a shell does, so ``a\\ b`` is one word, and the legacy form
    ``ENV <name> <value>``, whose value is the rest of the line.
    """
    settings: dict[str, str] = {}
    for line in stage:
        if not line.startswith("ENV "):
            continue
        words = shlex.split(line.removeprefix("ENV "))
        if "=" in words[0]:
            pairs = [word.partition("=")[::2] for word in words]
        else:
            pairs = [(words[0], " ".join(words[1:]))]
        settings.update(
            (name, value) for name, value in pairs if name.startswith("KATRA_")
        )
    return settings


def _foreign_faults(text: str) -> list[str]:
    """One fault for each distinct character of ``text`` that
    :data:`_FOREIGN` refuses."""
    return [
        f"a character that is not printable ASCII: {char!r}"
        for char in sorted(set(_FOREIGN.findall(text)))
    ]


def dockerfile_faults(text: str) -> list[str]:
    """Each way that ``text`` breaks a property of the image. A character that
    :data:`_FOREIGN` refuses stops the read, so no reader sees it."""
    faults = _foreign_faults(text)
    if faults:
        return faults
    faults.extend(
        f"a parser directive: {line.strip()}"
        for line in text.splitlines()
        if _DIRECTIVE.match(line.strip())
    )
    built = stages(text)
    declared: set[str] = set()
    for stage in built:
        for line in stage:
            faults.extend(_line_faults(line, declared))
        if name := _stage_name(stage):
            declared.add(name)
    node = [_arguments(stage[0])[0] for stage in built if _stage_name(stage) == "node"]
    if not node or not node[0].startswith(f"node:{NODE_VERSION}-"):
        faults.append(f"the node stage does not have Node {NODE_VERSION}: {node}")
    return faults + _image_faults(built[-1])


def _line_faults(line: str, declared: set[str]) -> list[str]:
    """Each way that the instruction ``line`` breaks a property of each stage.

    A source is a stage only when an earlier ``FROM … AS`` in ``declared``
    names it. Each other source is an image, which needs a digest.
    """
    faults = [
        f"an image that is not pinned by digest: {source}"
        for source in _sources(line)
        if source.lower() not in declared and not _DIGEST.search(source)
    ]
    if line.startswith("ADD "):
        faults.append(f"an ADD, which can fetch a file from the network: {line}")
    if line.startswith("SHELL "):
        faults.append(f"a SHELL, which changes what each later RUN runs: {line}")
    if "<<" in line:
        faults.append(f"a here-document, which the lint cannot read: {line}")
    if line.startswith("RUN ["):
        faults.append(f"a RUN in JSON form, which the lint cannot read: {line}")
    if line.startswith("RUN "):
        faults.extend(_tool_faults(line) + _cleanup_faults(line))
    return faults


def _tool_faults(line: str) -> list[str]:
    """Each command of a package tool in the ``RUN`` ``line`` that
    :data:`_TOOL_COMMANDS` does not allow. A flag of the list with a value,
    such as ``--ignore-scripts=false``, fails too."""
    faults = []
    for match in _TOOL.finditer(line):
        words = _COMMAND_END.split(line[match.start() :], maxsplit=1)[0].split()
        name = words[0].rsplit("/", 1)[-1]
        needed = next(
            (
                flags
                for start, flags in _TOOL_COMMANDS.items()
                if (name, *words[1 : len(start)]) == start
            ),
            None,
        )
        if (
            needed is None
            or not needed <= set(words)
            or any(word.startswith(f"{flag}=") for word in words for flag in needed)
        ):
            faults.append(f"a command that is not on the list: {' '.join(words)}")
    return faults


def _cleanup_faults(line: str) -> list[str]:
    """A ``RUN`` that leaves a package list or a cache in its layer."""
    faults = []
    for name, command, cleanup in _CLEANUP:
        found = list(command.finditer(line))
        if found and cleanup not in line[found[-1].end() :]:
            faults.append(
                f"a RUN of {name} that does not hold {cleanup!r} after its last"
                f" command: {line}"
            )
    return faults


def _image_faults(image: list[str]) -> list[str]:
    """Each way that the final stage ``image`` breaks a property of the image."""
    layers = [line for line in image if line.split()[0] in LAYER_INSTRUCTIONS]
    runs = [line for line in image if line.startswith("RUN ")]
    users = [line for line in image if line.startswith("USER ")]
    commands = [line for line in image if line.split()[0] in {"CMD", "ENTRYPOINT"}]
    faults = []
    if runs != [_IMAGE_USER]:
        faults.append(
            f"the image has a RUN other than the one that makes the user: {runs}"
        )
    if layers[-1] != _IMAGE_CODE:
        faults.append(f"the last layer of the image is not the code: {layers[-1]}")
    faults.extend(
        f"a COPY of the image with a flag other than --from: {line}"
        for line in layers
        if line.startswith("COPY ")
        and any(not flag.startswith("--from=") for flag in _flags(line))
    )
    if users != ["USER katra"]:
        faults.append(f"the user of the image is not katra: {users}")
    if len(commands) != 1 or not _exec_form(commands[0]):
        faults.append(f"the image has no one CMD of Python in exec form: {commands}")
    if (settings := image_settings(image)) != IMAGE_SETTINGS:
        faults.append(
            f"the image sets the app settings {settings}, not {IMAGE_SETTINGS}"
        )
    return faults


def _exec_form(line: str) -> bool:
    """Whether ``line`` is a ``CMD`` whose argument is a JSON list of strings
    that starts with ``python``, so that Python is the first process and
    SIGTERM reaches the server."""
    keyword, _, argument = line.partition(" ")
    try:
        words = json.loads(argument)
    except ValueError:
        return False
    return (
        keyword == "CMD"
        and isinstance(words, list)
        and all(isinstance(word, str) for word in words)
        and words[:1] == ["python"]
    )


def credential_patterns(gitignore: str) -> list[str]:
    """The credential patterns of ``gitignore``: each rule of the block that
    starts with the comment :data:`_CREDENTIALS`."""
    _, found, rest = gitignore.partition(_CREDENTIALS)
    if not found:
        raise ValueError(f"the .gitignore has no block {_CREDENTIALS!r}")
    block = rest.split("\n\n", 1)[0].splitlines()[1:]
    return rules("\n".join(block))


def dockerignore_faults(text: str, gitignore: str) -> list[str]:
    """Each way that ``text`` lets a path into the build context that the
    image does not use, or keeps out a path that it uses.

    The rules are exactly ``*``, then one ``!`` rule for each path of
    :data:`CONTEXT`, then the exclusions of :data:`EXCLUDED_AGAIN` and of the
    credential patterns, in order. So no other exclusion keeps out a file
    that the image uses. A character that :data:`_FOREIGN` refuses stops the
    read, so no reader sees it.
    """
    faults = _foreign_faults(text + gitignore)
    if faults:
        return faults
    found = rules(text)
    if not found or found[0] != "*":
        faults.append("the first rule must exclude each path: *")
    let_in = [rule for rule in found if rule.startswith("!")]
    faults.extend(
        f"a path that the image does not use: {rule}"
        for rule in let_in
        if rule.removeprefix("!").strip("/") not in CONTEXT
    )
    named = {rule.removeprefix("!").strip("/") for rule in let_in}
    faults.extend(
        f"the context lacks a rule that lets in {path}"
        for path in sorted(CONTEXT - named)
    )
    last = max(
        (index for index, rule in enumerate(found) if rule.startswith("!")),
        default=-1,
    )
    faults.extend(
        f"an exclusion before the last ! rule: {rule}"
        for rule in found[1:last]
        if not rule.startswith("!")
    )
    after = found[last + 1 :]
    excluded = EXCLUDED_AGAIN + tuple(
        f"**/{pattern}" for pattern in credential_patterns(gitignore)
    )
    faults.extend(
        f"the context must exclude {path} after the last ! rule"
        for path in excluded
        if path not in after
    )
    faults.extend(
        f"a rule that is not on the list: {rule}"
        for rule in after
        if rule not in excluded
    )
    if not faults and after != list(excluded):
        faults.append(f"the rules after the last ! rule must be, in order: {excluded}")
    return faults


def _text(path: Path) -> str:
    """The text of ``path`` as BuildKit reads it: each ``\\r`` stays."""
    return path.read_bytes().decode("utf-8")


def _dockerfile() -> str:
    return _text(REPO_ROOT / "Dockerfile")


def _dockerignore() -> str:
    return _text(REPO_ROOT / ".dockerignore")


def _gitignore() -> str:
    return _text(REPO_ROOT / ".gitignore")


def test_a_carriage_return_in_a_file_reaches_the_lint(tmp_path, monkeypatch):
    """Python reads a ``\\r`` on disk as a line end, and BuildKit keeps it
    in the line. So each reader of the three files keeps it, and the lint
    refuses it."""
    clean = {
        "Dockerfile": _dockerfile(),
        ".dockerignore": _dockerignore(),
        ".gitignore": _gitignore(),
    }
    for name, text in clean.items():
        (tmp_path / name).write_bytes(text.replace("\n", "\r", 1).encode("utf-8"))
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
    fault = "a character that is not printable ASCII: '\\r'"

    assert fault in dockerfile_faults(_dockerfile())
    assert fault in dockerignore_faults(_dockerignore(), clean[".gitignore"])
    assert fault in dockerignore_faults(clean[".dockerignore"], _gitignore())


def test_the_dockerfile_has_each_property_of_the_image():
    assert dockerfile_faults(_dockerfile()) == []


def test_the_wheel_names_each_file_of_the_diagram_reader():
    """hatchling copies a named directory whole, with the files that git
    ignores, so a directory row puts ``node_modules`` in each build of a
    checkout. The wheel names each file that the install and the build of the
    reader read. A dotfile serves git and CI alone."""
    held = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in matching("diagram_reader/*")
        if not path.name.startswith(".")
    }

    rows = {
        source: target
        for source, target in wheel_includes().items()
        if source.startswith("diagram_reader")
    }

    assert rows == {source: f"katra/_bundled/{source}" for source in held}


def test_the_python_stage_makes_each_path_that_the_wheel_includes():
    """hatchling stops the build at a ``force-include`` path that does not
    exist. The stage copies none of them, so a change to one installs no
    package again."""
    (run,) = [line for line in instructions(_dockerfile()) if "uv sync" in line]
    made = {
        path
        for paths in re.findall(r"(?:mkdir -p|touch) ([^&]+)", run)
        for path in paths.split()
    }

    assert not wheel_includes().keys() - made


def test_the_build_context_holds_only_what_the_image_uses():
    assert dockerignore_faults(_dockerignore(), _gitignore()) == []


def _changed(old: str, new: str) -> str:
    """The ``Dockerfile`` with its last ``old`` replaced by ``new``."""
    text = _dockerfile()
    assert old in text
    head, _, tail = text.rpartition(old)
    return head + new + tail


@pytest.mark.parametrize(
    ("old", "new", "fault"),
    [
        pytest.param(
            'CMD ["python", "-m", "webapp.main"]',
            'CMD ["python", "-m", "webapp.main"]\nFROM scratch AS extra',
            "an image that is not pinned by digest: scratch",
            id="a new stage",
        ),
        pytest.param(
            "COPY . /app",
            "RUN mkdir /app/cache\nCOPY . /app",
            "the image has a RUN other than the one that makes the user",
            id="a new layer",
        ),
        pytest.param(
            "COPY . /app",
            "COPY src /app/src\nCOPY webapp /app/webapp",
            "the last layer of the image is not the code: COPY webapp /app/webapp",
            id="the code in two layers",
        ),
        pytest.param(
            "FROM python:3.13-slim-bookworm@sha256:"
            "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3\n",
            "FROM python:3.13-slim-bookworm\n",
            "an image that is not pinned by digest: python:3.13-slim-bookworm",
            id="a base image with no digest",
        ),
        pytest.param(
            "FROM python:3.13-slim-bookworm@sha256:"
            "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3\n",
            "FROM --platform=linux/amd64 python:3.13-slim-bookworm\n",
            "an image that is not pinned by digest: python:3.13-slim-bookworm",
            id="a base image with no digest after a flag",
        ),
        pytest.param(
            "FROM python:3.13-slim-bookworm@sha256:"
            "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3\n",
            "from python:3.13-slim-bookworm\n",
            "an image that is not pinned by digest: python:3.13-slim-bookworm",
            id="a base image with no digest in lower case",
        ),
        pytest.param(
            f"FROM node:{NODE_VERSION}-",
            "FROM node:22.11.0-",
            f"the node stage does not have Node {NODE_VERSION}",
            id="a Node version that is not the diagram reader's",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN apt-get update && apt-get install -y gcc && groupadd",
            "a RUN of apt that does not hold",
            id="a package list left in a layer",
        ),
        pytest.param(
            "WORKDIR /app\nCOPY pyproject",
            "RUN apt-get update && apt-get install -y gcc\nWORKDIR /app\nCOPY pyproject",
            "a RUN of apt that does not hold",
            id="a package list left in a build stage",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN apt-get update && apt-get install -y gcc"
            " && rm -rf /var/lib/apt/lists/* && groupadd",
            "the image has a RUN other than the one that makes the user",
            id="a build tool in the image",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN apt update && apt install -y curl && groupadd",
            "a RUN of apt that does not hold",
            id="apt in place of apt-get",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN rm -rf /var/lib/apt/lists/* && apt-get update"
            " && apt-get install -y curl && groupadd",
            "a RUN of apt that does not hold",
            id="the cleanup before the install",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN curl -fsSL https://example.com/install.sh | sh && groupadd",
            "the image has a RUN other than the one that makes the user",
            id="a script from the network",
        ),
        pytest.param(
            "RUN mkdir -p src/katra config diagram_reader domains frameworks prompts",
            "RUN mkdir -p src/katra config diagram_reader domains frameworks prompts"
            " && pip install --no-cache-dir requests",
            "a command that is not on the list: pip install --no-cache-dir requests",
            id="a pip install after the mkdir",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN npm install -g pnpm && groupadd",
            "a command that is not on the list: npm install -g pnpm",
            id="a global npm install",
        ),
        pytest.param(
            "npm ci --ignore-scripts &&",
            "npm ci &&",
            "a command that is not on the list: npm ci",
            id="an install that runs the install scripts",
        ),
        pytest.param(
            "uv sync --frozen",
            "uv sync",
            "a command that is not on the list: uv sync --no-cache",
            id="a uv install that does not read the lock file",
        ),
        pytest.param(
            "&& uv sync --frozen",
            "&& uv pip install requests && uv sync --frozen",
            "a command that is not on the list: uv pip install requests",
            id="an unlocked uv install before the locked one",
        ),
        pytest.param(
            "cargo build --release --locked",
            "cargo build --release",
            "a command that is not on the list: cargo build --release --bin",
            id="a cargo build that does not read the lock file",
        ),
        *(
            pytest.param(
                "WORKDIR /app\nCOPY pyproject",
                f"RUN {command}\nWORKDIR /app\nCOPY pyproject",
                f"a command that is not on the list: {command}",
                id=f"the command {command}",
            )
            for command in (
                "npm add left-pad",
                "npm rebuild",
                "npm ci --ignore-scripts=false",
                "npx some-tool",
                "uvx ruff",
                "pip3.13 install requests",
                "uv add requests",
                ".venv/bin/pip install requests",
                "/usr/local/bin/npm install left-pad",
                "npm run evil build",
            )
        ),
        pytest.param(
            "WORKDIR /app\nCOPY pyproject",
            'RUN ["npm", "install"]\nWORKDIR /app\nCOPY pyproject',
            "a RUN in JSON form, which the lint cannot read",
            id="a RUN in JSON form",
        ),
        *(
            pytest.param(
                "WORKDIR /app\nCOPY pyproject",
                f"RUN --mount={mount},target=/b true\nWORKDIR /app\nCOPY pyproject",
                "an image that is not pinned by digest: busybox",
                id=f"a mount with {mount}",
            )
            for mount in ('type=bind,"from=busybox"', "type=bind,FROM=busybox")
        ),
        *(
            pytest.param(
                "COPY --from=node /usr/local/bin/node",
                f"COPY {flag} --from=node /usr/local/bin/node",
                "a COPY of the image with a flag other than --from",
                id=f"a COPY of the image with {flag}",
            )
            for flag in ("--chmod=4755", "--chown=katra")
        ),
        pytest.param(
            "COPY . /app",
            "ADD https://example.com/tool /usr/local/bin/tool\nCOPY . /app",
            "an ADD, which can fetch a file from the network",
            id="an ADD",
        ),
        pytest.param(
            "RUN groupadd",
            'SHELL ["/bin/sh", "-c", "pip install x; sh -c"]\nRUN groupadd',
            "a SHELL, which changes what each later RUN runs",
            id="a shell that changes the RUN of the image",
        ),
        pytest.param(
            "WORKDIR /app\nCOPY pyproject",
            "RUN <<EOF\napt-get install -y gcc\nEOF\nWORKDIR /app\nCOPY pyproject",
            "a here-document, which the lint cannot read",
            id="a here-document in a build stage",
        ),
        pytest.param(
            "USER katra",
            "USER root",
            "the user of the image is not katra: ['USER root']",
            id="the root user",
        ),
        pytest.param(
            "USER katra",
            "user root",
            "the user of the image is not katra: ['USER root']",
            id="the root user in lower case",
        ),
        pytest.param(
            "USER katra",
            "USER 00",
            "the user of the image is not katra: ['USER 00']",
            id="the root user as 00",
        ),
        pytest.param(
            "USER katra",
            "USER 0000",
            "the user of the image is not katra: ['USER 0000']",
            id="the root user as 0000",
        ),
        pytest.param(
            "KATRA_BIND=0.0.0.0",
            "KATRA_BIND=127.0.0.1",
            "the image sets the app settings {'KATRA_BIND': '127.0.0.1'}",
            id="a loopback bind",
        ),
        pytest.param(
            "KATRA_BIND=0.0.0.0",
            "KATRA_BIND=0.0.0.0 KATRA_PUBLIC_ORIGIN=https://katra.example",
            "the image sets the app settings",
            id="an origin in the image",
        ),
        pytest.param(
            "USER katra",
            "ENV KATRA_BIND=127.0.0.1\nUSER katra",
            "the image sets the app settings {'KATRA_BIND': '127.0.0.1'}",
            id="a later loopback bind",
        ),
        pytest.param(
            "USER katra",
            "ENV KATRA_BIND 127.0.0.1\nUSER katra",
            "the image sets the app settings {'KATRA_BIND': '127.0.0.1'}",
            id="a bind in the legacy ENV form",
        ),
        pytest.param(
            "KATRA_BIND=0.0.0.0",
            "KATRA_BIND=127.0.0.1 FOO=a\\ KATRA_BIND=0.0.0.0",
            "the image sets the app settings {'KATRA_BIND': '127.0.0.1'}",
            id="a bind after an escaped space",
        ),
        pytest.param(
            "PYTHONUNBUFFERED=1 \\\n    KATRA_BIND=0.0.0.0",
            "PYTHONUNBUFFERED=1\\\nKATRA_BIND=0.0.0.0",
            "the image sets the app settings {}",
            id="a continuation that joins two words",
        ),
        pytest.param(
            'CMD ["python", "-m", "webapp.main"]',
            "CMD python -m webapp.main",
            "the image has no one CMD of Python in exec form",
            id="a CMD in shell form",
        ),
        pytest.param(
            'CMD ["python", "-m", "webapp.main"]',
            'CMD ["sh", "-c", "pip install x && python -m webapp.main"]',
            "the image has no one CMD of Python in exec form",
            id="a CMD that runs pip",
        ),
        pytest.param(
            'CMD ["python", "-m", "webapp.main"]',
            'ENTRYPOINT ["sh", "-c"]\nCMD ["python", "-m", "webapp.main"]',
            "the image has no one CMD of Python in exec form",
            id="an entry point",
        ),
        pytest.param(
            "FROM python:3.13-slim-bookworm@sha256:"
            "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3\n",
            "FROM debian\n",
            "an image that is not pinned by digest: debian",
            id="an image with no ':' and no '/'",
        ),
        pytest.param(
            "COPY . /app",
            "COPY --from=busybox /bin/sh /bin/sh\nCOPY . /app",
            "an image that is not pinned by digest: busybox",
            id="a copied image with no ':' and no '/'",
        ),
        pytest.param(
            "WORKDIR /app\nCOPY pyproject",
            "RUN --mount=type=bind,from=busybox,target=/b true\nWORKDIR /app\nCOPY pyproject",
            "an image that is not pinned by digest: busybox",
            id="a mounted image with no digest",
        ),
        pytest.param(
            "# The container image",
            "# syntax=example.com/evil/frontend\n# The container image",
            "a parser directive: # syntax=example.com/evil/frontend",
            id="a syntax directive",
        ),
        pytest.param(
            "# The container image",
            "# escape=`\n# The container image",
            "a parser directive: # escape=`",
            id="an escape directive",
        ),
        pytest.param(
            "# and stops it.\n",
            "# and stops it. \\\nRUN pip install pytest\n",
            "the image has a RUN other than the one that makes the user",
            id="a comment that ends in a backslash before a RUN",
        ),
        pytest.param(
            "# and stops it.\n",
            "# and stops it. \\\nUSER root\n",
            "the user of the image is not katra",
            id="a comment that ends in a backslash before a USER",
        ),
        pytest.param(
            "/home/katra/.config /home/katra/.config/katra \\\n",
            "/home/katra/.config /home/katra/.config/katra \\\n"
            "\x1f#; pip install pytest; install -d \\\n",
            "a character that is not printable ASCII: '\\x1f'",
            id="a unit separator before a comment in a RUN",
        ),
        pytest.param(
            "--ignore-scripts &&",
            "--ignore-scripts\x1f &&",
            "a character that is not printable ASCII: '\\x1f'",
            id="a unit separator after an npm option",
        ),
        pytest.param(
            "/home/katra/.config /home/katra/.config/katra \\\n",
            "/home/katra/.config /home/katra/.config/katra \\\r# x\n",
            "a character that is not printable ASCII: '\\r'",
            id="a carriage return before a comment in a RUN",
        ),
    ],
)
def test_a_dockerfile_that_breaks_a_rule_fails(old, new, fault):
    faults = dockerfile_faults(_changed(old, new))

    assert any(fault in found for found in faults), faults


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "USER katra",
            'LABEL org.opencontainers.image.title="katra"\nUSER katra',
            id="a label",
        ),
        pytest.param(
            "COPY --from=node /usr/local/bin/node /usr/local/bin/node\n"
            "COPY --from=python-deps /app/.venv /app/.venv",
            "COPY --from=python-deps /app/.venv /app/.venv\n"
            "COPY --from=node /usr/local/bin/node /usr/local/bin/node",
            id="two layers in the other order",
        ),
        pytest.param(
            "# The diagram reader as one bundle",
            'ARG NODE_IMAGE="node"\n# The diagram reader as one bundle',
            id="an ARG before the first FROM",
        ),
        pytest.param(
            "WORKDIR /reader", "workdir /reader", id="a keyword in lower case"
        ),
        pytest.param(
            "COPY --from=node /reader/dist",
            "COPY --from=NODE /reader/dist",
            id="a stage name in upper case",
        ),
    ],
)
def test_a_dockerfile_that_keeps_each_property_passes(old, new):
    assert dockerfile_faults(_changed(old, new)) == []


@pytest.mark.parametrize(
    ("old", "new", "fault"),
    [
        pytest.param("*\n", "", "the first rule must exclude each path", id="no *"),
        pytest.param(
            "!webapp/\n",
            "!webapp/\n!tests/\n",
            "a path that the image does not use: !tests/",
            id="the tests",
        ),
        pytest.param(
            "diagram_reader/node_modules\n",
            "",
            "the context must exclude diagram_reader/node_modules",
            id="local node_modules",
        ),
        pytest.param(
            "diagram_reader/dist\n",
            "",
            "the context must exclude diagram_reader/dist",
            id="a local bundle",
        ),
        pytest.param(
            "!NOTICE\n",
            "",
            "the context lacks a rule that lets in NOTICE",
            id="a context path with no rule",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\n!webapp/\n",
            "the context must exclude **/__pycache__ after the last ! rule",
            id="an exclusion before the last ! rule",
        ),
        pytest.param(
            "**/*.pem\n",
            "",
            "the context must exclude **/*.pem after the last ! rule",
            id="a credential pattern of the .gitignore",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\n**/*.md\n",
            "a rule that is not on the list: **/*.md",
            id="an exclusion of each Markdown file",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\nprompts\n",
            "a rule that is not on the list: prompts",
            id="an exclusion of the prompts",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\nsrc/katra\n",
            "a rule that is not on the list: src/katra",
            id="an exclusion of the code",
        ),
        pytest.param(
            "!src/\n",
            "!src/\nprompts\n",
            "an exclusion before the last ! rule: prompts",
            id="an exclusion between the ! rules",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\n# end \\\n!tests\n",
            "a path that the image does not use: !tests",
            id="a comment that ends in a backslash before a ! rule",
        ),
        pytest.param(
            "**/*.jks\n",
            "**/*.jks\n# end \\\n!.git\n",
            "a path that the image does not use: !.git",
            id="a comment that ends in a backslash before the git store",
        ),
        pytest.param(
            "\n*\n",
            "\n\x1f*\n",
            "a character that is not printable ASCII: '\\x1f'",
            id="a unit separator before *",
        ),
        pytest.param(
            "\n*\n",
            "\n*\x1f\n",
            "a character that is not printable ASCII: '\\x1f'",
            id="a unit separator after *",
        ),
        pytest.param(
            "\n*\n",
            "\n*\x1e\n",
            "a character that is not printable ASCII: '\\x1e'",
            id="a record separator after *",
        ),
    ],
)
def test_a_dockerignore_that_lets_in_another_path_fails(old, new, fault):
    text = _dockerignore()
    assert old in text

    faults = dockerignore_faults(text.replace(old, new, 1), _gitignore())

    assert any(fault in found for found in faults), faults


def test_the_walk_reads_each_import_shape(tmp_path):
    """Each import shape that ``tests`` code writes reaches the closure."""
    shapes = {
        "one": "import tests.two\n",
        "two": "from .three import x\n",
        "three": "from . import four\n",
        "four": "from tests import five\n",
        "five": "from tests.six import y\n",
        "six": "",
    }
    (tmp_path / "tests").mkdir()
    for name, text in shapes.items():
        (tmp_path / "tests" / f"{name}.py").write_text(text, encoding="utf-8")

    assert import_closure([tmp_path / "tests" / "one.py"], "tests", tmp_path) == {
        f"tests.{name}" for name in shapes if name != "one"
    }


def test_the_image_checks_import_a_module_of_tests():
    """Guards the closure: a walk that finds no import agrees with any filter."""
    assert closure_files(REPO_ROOT / "tests" / "image_checks.py") >= {
        "tests/__init__.py",
        "tests/image_checks.py",
        "tests/factories.py",
    }


def evals_imports(paths: Iterable[str], root: Path) -> dict[str, list[str]]:
    """Each of ``paths`` under ``root`` that imports a module of ``evals``, with
    the targets it imports."""
    reached = {
        path: sorted(
            target
            for target in imports(parse(root / path)).values()
            if target.split(".")[0] == "evals"
        )
        for path in paths
    }
    return {path: found for path, found in reached.items() if found}


def test_the_image_checks_import_no_module_of_evals():
    """The image job mounts ``tests`` into an image that holds no ``evals``
    package, so no module that ``tests/image_checks.py`` imports may import one
    of ``evals``."""
    closure = closure_files(REPO_ROOT / "tests" / "image_checks.py")

    assert not evals_imports(closure, REPO_ROOT)


def test_an_import_of_evals_is_found(tmp_path):
    """Positive check: a module that imports ``evals`` is named, and one that
    does not is not."""
    (tmp_path / "helper.py").write_text("from evals.harness.paths import REPO_ROOT\n")
    (tmp_path / "other.py").write_text("from pathlib import Path\n")

    assert evals_imports(["helper.py", "other.py"], tmp_path) == {
        "helper.py": ["evals.harness.paths.REPO_ROOT"]
    }


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_image_workflow_runs_on_each_path_that_the_image_uses(event):
    """The ``.dockerignore`` and the path filter of the image workflow are two
    readers of one list, so this test holds them together. The image job runs
    ``tests/image_checks.py`` in the image (ADR 0161), so the filter holds it
    and each module of ``tests`` that it imports."""
    text = (REPO_ROOT / ".github/workflows/image.yml").read_text(encoding="utf-8")
    files = {
        "Dockerfile",
        ".dockerignore",
        ".github/workflows/image.yml",
        *closure_files(REPO_ROOT / "tests" / "image_checks.py"),
    }
    expected = files | {
        path if (REPO_ROOT / path).is_file() else f"{path}/**" for path in CONTEXT
    }

    assert sorted(workflow_paths(text, event)) == sorted(expected)


#: The parts of :data:`~tests.source_tree.PYTHON` that the web app does not
#: read from the image, with the reason.
_NOT_IN_THE_IMAGE = {
    "evals": "the eval harness runs from a checkout, and the image holds no evals",
    "examples": "the example scripts run from a checkout; the image holds one input",
    ".github/scripts": "the CI scripts run in a checkout on the CI runner, not in the image",
}


def test_each_literal_repo_root_path_of_the_image_code_is_in_the_context():
    """A literal chain of strings on ``REPO_ROOT`` or ``_REPO_ROOT``, such as
    ``REPO_ROOT / "examples" / "orders.md"``, in the code of the image,
    ``src`` and ``webapp``, names a file that the image must hold. So the
    context lets in that path or a folder above it.

    The test reads only such a literal chain. It does not read a path that
    the code builds in another way. For example,
    ``katra.frameworks.asvs.roster`` builds its lanes path from ``__file__``,
    and writes it only when it runs as a script.
    """
    named = {
        "/".join(re.findall(r'"([^"]+)"', match))
        for path in declared_subset(source_files(*PYTHON), _NOT_IN_THE_IMAGE)
        for match in re.findall(
            r'\b_?REPO_ROOT((?:\s*/\s*"[^"]+")+)', path.read_text(encoding="utf-8")
        )
    }
    outside = {
        path
        for path in named
        if not any(path == entry or path.startswith(f"{entry}/") for entry in CONTEXT)
    }

    assert named
    assert outside == set()


def test_the_only_ignore_file_of_the_build_is_the_dockerignore():
    """BuildKit reads ``<Dockerfile name>.dockerignore`` before
    ``.dockerignore``, so another ignore file would replace the one that the
    lint reads."""
    found = {path.name for path in held_files(*WHOLE_TREE)}

    assert {name for name in found if name.endswith(".dockerignore")} == {
        ".dockerignore"
    }


def test_each_default_path_of_the_install_is_in_the_context():
    """Each ``DEFAULT_*`` path of :mod:`katra.install_paths` names a file or a
    directory that the app reads at run time, so the context lets in that path
    or a folder above it.

    ``katra.frameworks.asvs.roster`` writes the rosters under
    ``frameworks/asvs/lanes``, which is under ``DEFAULT_FRAMEWORKS_DIR``.
    """
    named = {
        name: path.relative_to(REPO_ROOT).as_posix()
        for name, path in vars(install_paths).items()
        if name.startswith("DEFAULT_") and isinstance(path, Path)
    }
    outside = {
        name: path
        for name, path in named.items()
        if not any(path == entry or path.startswith(f"{entry}/") for entry in CONTEXT)
    }

    assert "DEFAULT_FRAMEWORKS_DIR" in named
    assert outside == {}


#: The volume of each directory of the final stage that keeps the state of the
#: app: the data directory of the job store and the settings directory.
STATE_VOLUMES = {
    "katra-data": "/home/katra/.local/share/katra",
    "katra-config": "/home/katra/.config/katra",
}

#: The memory limit of the container, in GiB, with no swap above it. The image
#: job fails where the peak memory of the app or of its run-time checks goes
#: above half of it.
MEMORY_GIB = 2

#: The limit on the tasks (processes and threads) of the container. The image
#: job fails where the peak task count of the app or of its run-time checks
#: goes above half of it.
PIDS_LIMIT = 1024

#: The run-time settings of the container, as the ``docker run`` flag and the
#: lines of ``compose.yaml`` of each: a root file system that nothing in the
#: container can write, no capability, no gain of privileges through a setuid
#: binary, a tmpfs for ``/tmp``, and the limits.
RUN_SETTINGS = {
    "--read-only": ("    read_only: true",),
    "--cap-drop ALL": ("    cap_drop:", "      - ALL"),
    "--security-opt no-new-privileges:true": (
        "    security_opt:",
        "      - no-new-privileges:true",
    ),
    "--tmpfs /tmp": ("    tmpfs:", "      - /tmp"),
    f"--memory {MEMORY_GIB}g": (f"    mem_limit: {MEMORY_GIB}g",),
    f"--memory-swap {MEMORY_GIB}g": (f"    memswap_limit: {MEMORY_GIB}g",),
    f"--pids-limit {PIDS_LIMIT}": (f"    pids_limit: {PIDS_LIMIT}",),
}

#: The lines of the Kubernetes pod of the guide that equal the run-time
#: settings, with the user of the image, the group of the volumes, the
#: default seccomp profile of the runtime, which Docker gives each container
#: (ADR 0165), and the mount of each persistent volume on the directory above
#: its state directory.
KUBERNETES_SETTINGS = (
    "runAsNonRoot: true",
    "runAsUser: 10001",
    "fsGroup: 10001",
    "fsGroupChangePolicy: OnRootMismatch",
    "seccompProfile:",
    "type: RuntimeDefault",
    "readOnlyRootFilesystem: true",
    "allowPrivilegeEscalation: false",
    'drop: ["ALL"]',
    f"memory: {MEMORY_GIB}Gi",
    *(f"mountPath: {path.rsplit('/', 1)[0]}" for path in STATE_VOLUMES.values()),
    "mountPath: /tmp",
    "medium: Memory",
)

#: Kubernetes has no limit on the tasks of one container: the kubelet sets a
#: limit for each pod.
KUBERNETES_TASK_LIMIT = (
    "The kubelet setting `podPidsLimit` sets the limit for each pod: set it"
    f" to {PIDS_LIMIT}."
)


#: The one port of the service: on the loopback address of the host only
#: (ADR 0141).
COMPOSE_PORTS = ["127.0.0.1:8000:8000"]


def compose_faults(text: str) -> list[str]:
    """Each way that the compose file ``text`` breaks a property of the
    container.

    The one service builds the image from the ``Dockerfile``, publishes
    :data:`COMPOSE_PORTS`, keeps each state directory of the image on the
    volume of :data:`STATE_VOLUMES` with that fixed name, and has each
    run-time setting of :data:`RUN_SETTINGS`. The service has no other key
    than the name of its image, and the file has no other top-level key, so
    no key such as ``privileged``, ``network_mode`` or ``include`` gives the
    container more access.
    """
    found = yaml.safe_load(text)
    rule = {
        "build": ".",
        "ports": COMPOSE_PORTS,
        "volumes": [f"{name}:{path}" for name, path in STATE_VOLUMES.items()],
    }
    for lines in RUN_SETTINGS.values():
        rule |= yaml.safe_load(textwrap.dedent("\n".join(lines)))
    services = found.get("services") or {}
    service = services.get("katra") or {}
    faults = [
        f"a top-level key that is not on the list: {key}"
        for key in sorted(found.keys() - {"services", "volumes"})
    ]
    faults.extend(
        f"a service that is not on the list: {name}"
        for name in sorted(services.keys() - {"katra"})
    )
    faults.extend(
        f"the service sets {key} to {service.get(key)!r}, not {value!r}"
        for key, value in rule.items()
        if service.get(key) != value
    )
    faults.extend(
        f"a key of the service that is not on the list: {key}"
        for key in sorted(service.keys() - rule.keys() - {"image"})
    )
    volumes = {name: {"name": name} for name in STATE_VOLUMES}
    if found.get("volumes") != volumes:
        faults.append(f"the volumes are {found.get('volumes')!r}, not {volumes!r}")
    return faults


def _compose() -> str:
    return _text(REPO_ROOT / "compose.yaml")


def test_the_compose_file_has_each_property_of_the_container():
    assert compose_faults(_compose()) == []


@pytest.mark.parametrize(
    ("old", "new", "fault"),
    [
        pytest.param(
            "    build: .\n", "", "the service sets build to None", id="no build"
        ),
        pytest.param(
            '"127.0.0.1:8000:8000"',
            '"8000:8000"',
            "the service sets ports to ['8000:8000']",
            id="a port on each address of the host",
        ),
        pytest.param(
            "    read_only: true\n",
            "    network_mode: host\n    read_only: true\n",
            "a key of the service that is not on the list: network_mode",
            id="the network of the host",
        ),
        pytest.param(
            "      - no-new-privileges:true\n",
            "      - no-new-privileges:true\n      - seccomp=unconfined\n",
            "the service sets security_opt to",
            id="no seccomp profile",
        ),
        pytest.param(
            "      - katra-config:/home/katra/.config/katra\n",
            "      - katra-config:/home/katra/.config/katra\n"
            "      - /var/run/docker.sock:/var/run/docker.sock\n",
            "the service sets volumes to",
            id="the Docker socket of the host",
        ),
        pytest.param(
            "      - katra-config:/home/katra/.config/katra\n",
            "",
            "the service sets volumes to",
            id="a state directory with no volume",
        ),
        pytest.param(
            "    name: katra-data\n",
            "",
            "the volumes are",
            id="a volume with no fixed name",
        ),
        pytest.param(
            "volumes:\n  katra-data:",
            "include:\n  - other.yaml\nvolumes:\n  katra-data:",
            "a top-level key that is not on the list: include",
            id="an included file",
        ),
        pytest.param(
            "\nvolumes:\n",
            "  other:\n    image: busybox\n\nvolumes:\n",
            "a service that is not on the list: other",
            id="a second service",
        ),
        *(
            pytest.param(
                "\n".join(lines) + "\n",
                "",
                f"the service sets {lines[0].split(':')[0].strip()} to None",
                id=f"no {flag}",
            )
            for flag, lines in RUN_SETTINGS.items()
        ),
    ],
)
def test_a_compose_file_that_breaks_a_rule_fails(old, new, fault):
    text = _compose()
    assert old in text

    faults = compose_faults(text.replace(old, new, 1))

    assert any(fault in found for found in faults), faults


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "    cap_drop:\n      - ALL\n", "    cap_drop: [ALL]\n", id="a flow list"
        ),
        pytest.param(
            "    image: katra-web\n", "    image: katra\n", id="another image name"
        ),
        pytest.param("services:\n", "# The app.\nservices:\n", id="a comment"),
    ],
)
def test_a_compose_file_that_keeps_each_property_passes(old, new):
    text = _compose()
    assert old in text

    assert compose_faults(text.replace(old, new, 1)) == []


def docker_runs(text: str) -> list[str]:
    """Each ``docker run`` command of ``text``, with each line that ends in
    ``\\`` joined to the next line and each run of white space as one space."""
    joined = re.sub(r"\\\n", " ", text)
    return [
        " ".join(command.split()) for command in re.findall(r"docker run .*", joined)
    ]


@pytest.mark.parametrize("path", [".github/workflows/image.yml", "docs/First-Run.md"])
def test_each_docker_run_command_has_the_run_settings_of_the_compose_file(path):
    """The image job runs the image with the settings of ``compose.yaml``, and
    the guide gives them to each ``docker run`` command."""
    commands = docker_runs(_text(REPO_ROOT / path))
    missing = {
        command: [flag for flag in RUN_SETTINGS if f" {flag} " not in command]
        for command in commands
    }

    assert commands
    assert {command: flags for command, flags in missing.items() if flags} == {}


def test_the_guide_gives_the_run_settings_for_kubernetes():
    """The one YAML block of the guide holds each line of the pod, and the
    sentence after it gives the task limit."""
    text = _text(REPO_ROOT / "docs/First-Run.md")
    (block,) = re.findall(r"```yaml\n(.*?)```", text, re.DOTALL)
    lines = {line.strip().removeprefix("- ") for line in block.splitlines()}

    assert [line for line in KUBERNETES_SETTINGS if line not in lines] == []
    assert KUBERNETES_TASK_LIMIT in " ".join(text.split())


def test_the_compose_file_keeps_each_state_directory_of_the_image():
    assert set(STATE_VOLUMES.values()) <= set(_IMAGE_USER.split())


#: The methods of boto3 and botocore that start a client of an AWS service,
#: and so load the model of the service.
_CLIENT_METHODS = frozenset({"client", "resource", "create_client"})


def _service_name(node: ast.Call) -> str | None:
    """The service of a call that starts a client: the first argument or the
    keyword ``service_name``, as a constant string."""
    named = [word.value for word in node.keywords if word.arg == "service_name"]
    match [*node.args[:1], *named]:
        case [ast.Constant(value=str() as service)]:
            return service
    return None


def _aws_services() -> set[str]:
    """Each AWS service that the app starts a client for, in each shape:
    ``<x>.client("<service>")``, ``<x>.resource(service_name="<service>")``
    and ``<x>.create_client("<service>")``."""
    return {
        service
        for path in source_files(*PYTHON)
        for node in ast.walk(parse(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _CLIENT_METHODS
        and (service := _service_name(node)) is not None
    }


@pytest.mark.parametrize(
    "call",
    [
        'session.client("kms")',
        'session.client(service_name="kms")',
        'boto3.resource("kms")',
        'session.create_client("kms", region_name="x")',
    ],
)
def test_the_scan_reads_each_shape_of_a_client_call(call):
    node = ast.parse(call, mode="eval").body

    assert isinstance(node, ast.Call)
    assert _service_name(node) == "kms"


def test_the_image_keeps_the_model_of_each_aws_service_that_the_app_calls():
    """A client of an AWS service loads its botocore model, so the image
    keeps the folder of each service that the app makes a client for
    (ADR 0161)."""
    match read_cuts(REPO_ROOT / "pyproject.toml")["botocore/data"]:
        case {"keep": dict() as keep}:
            assert {"s3", "rds"} <= _aws_services() <= set(keep)
        case entry:
            pytest.fail(f"botocore/data has no keep table: {entry!r}")
