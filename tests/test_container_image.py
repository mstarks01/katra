"""The container image of the web app has a fixed set of stages and layers.

The ``Dockerfile`` builds the image (#2447, ADR 0141). This machine builds no
image, so the image workflow in CI builds and runs it, and these tests read
the ``Dockerfile`` and the ``.dockerignore`` as text. A stage, a layer or an
instruction that the lists below do not name fails here, so the image does
not get more layers or more size by an edit that nobody reads against them.

The final stage holds six layers, in this order: the base image, the system
packages, the Node runtime, the Python dependencies, the Node dependencies and
the application code. A change to the code rebuilds only the last layer. The
build stages install the locked dependencies, and the final stage copies only
their result, so it holds no build tool, no package manager and no cache.
"""

import json
import re

import pytest

from tests.source_tree import REPO_ROOT

pytestmark = pytest.mark.lint

#: Each stage of the ``Dockerfile`` in order, with the pattern of each
#: instruction that makes a layer in it. The last stage is the image.
STAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "node",
        (
            r"FROM node:22\.12\.0-bookworm-slim@sha256:[0-9a-f]{64} AS node",
            r"COPY diagram_reader/package\.json diagram_reader/package-lock\.json \./",
            r"RUN npm ci --ignore-scripts && npm cache clean --force",
        ),
    ),
    (
        "python-deps",
        (
            r"FROM python:3\.13-slim-bookworm@sha256:[0-9a-f]{64} AS python-deps",
            (
                r"COPY --from=ghcr\.io/astral-sh/uv:[0-9.]+@sha256:[0-9a-f]{64}"
                r" /uv /usr/local/bin/uv"
            ),
            (
                r"COPY pyproject\.toml uv\.lock LICENSE LICENSE-CC-BY-SA-4\.0\.txt"
                r" NOTICE \./"
            ),
            (
                r"RUN mkdir -p .+"
                r" && for extra in \$KATRA_EXTRAS;"
                r' do set -- "\$@" --extra "\$extra"; done'
                r" && uv sync --frozen --no-cache --no-default-groups --group web"
                r' "\$@"'
            ),
        ),
    ),
    (
        "image",
        (
            # The base image.
            r"FROM python:3\.13-slim-bookworm@sha256:[0-9a-f]{64}",
            # The system packages, the user and its two directories.
            r"RUN .+",
            # The Node runtime, without npm.
            r"COPY --from=node /usr/local/bin/node /usr/local/bin/node",
            # The Python dependencies.
            r"COPY --from=python-deps /app/\.venv /app/\.venv",
            # The Node dependencies.
            r"COPY --from=node /reader/node_modules /app/diagram_reader/node_modules",
            # The application code.
            r"COPY \. /app",
        ),
    ),
)

#: The instructions that make a layer. Each other instruction sets only the
#: metadata of the image, and must be in :data:`METADATA`.
LAYER_INSTRUCTIONS = frozenset({"FROM", "RUN", "COPY", "ADD"})
METADATA = frozenset({"ARG", "ENV", "WORKDIR", "USER", "EXPOSE", "CMD"})

#: The one build argument: the extras of the Python dependencies. Only the
#: stage that installs them declares it, so it changes no other layer.
BUILD_ARGUMENT = ("python-deps", 'ARG KATRA_EXTRAS=""')

#: The digest of an image reference.
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")

#: The text in an instruction of the final stage that names a build tool or a
#: package manager.
_BUILD_TOOL = re.compile(
    r"\b(uv|pip|pip3|npm|npx|gcc|g\+\+|make|build-essential|git)\b"
)

#: For each package manager, the text that its ``RUN`` must hold so that the
#: layer keeps no package list and no cache.
_CLEANUP = {
    "apt-get": "rm -rf /var/lib/apt/lists/*",
    "npm ci": "npm cache clean --force",
    "uv sync": "--no-cache",
    "pip install": "--no-cache-dir",
}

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
        "frameworks",
        "prompts",
        "src",
        "webapp",
    }
)

#: The local state inside the paths of :data:`CONTEXT`, which the
#: ``.dockerignore`` must exclude again.
EXCLUDED_AGAIN = (
    "diagram_reader/node_modules",
    "**/__pycache__",
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
)


def instructions(text: str) -> list[str]:
    """The instructions of ``text``, each on one line, with no comment.

    A line that ends in ``\\`` continues on the next line.
    """
    joined = re.sub(r"\\\n", " ", text)
    lines = (line.strip() for line in joined.splitlines())
    return [
        " ".join(line.split()) for line in lines if line and not line.startswith("#")
    ]


def stages(text: str) -> list[list[str]]:
    """The instructions of ``text``, one list for each ``FROM``."""
    found: list[list[str]] = []
    for line in instructions(text):
        if line.split()[0].upper() == "FROM":
            found.append([])
        if not found:
            raise ValueError(f"an instruction comes before the first FROM: {line}")
        found[-1].append(line)
    return found


def dockerfile_faults(text: str) -> list[str]:
    """Each way that ``text`` breaks the rules of the image."""
    faults: list[str] = []
    built = stages(text)
    if len(built) != len(STAGES):
        faults.append(f"{len(built)} stages, and the list names {len(STAGES)}")
    for (name, patterns), stage in zip(STAGES, built, strict=False):
        layers = [line for line in stage if line.split()[0] in LAYER_INSTRUCTIONS]
        others = [line for line in stage if line.split()[0] not in LAYER_INSTRUCTIONS]
        if len(layers) != len(patterns):
            faults.append(
                f"stage {name}: {len(layers)} layers, and the list names"
                f" {len(patterns)}"
            )
        faults.extend(
            f"stage {name}: layer {index} is not on the list: {line}"
            for index, (pattern, line) in enumerate(
                zip(patterns, layers, strict=False), start=1
            )
            if not re.fullmatch(pattern, line)
        )
        faults.extend(
            f"stage {name}: an instruction that is not on the list: {line}"
            for line in others
            if line.split()[0] not in METADATA
        )
    arguments = [
        (name, line)
        for (name, _), stage in zip(STAGES, built, strict=False)
        for line in stage
        if line.startswith("ARG ") or "KATRA_EXTRAS" in line
    ]
    stage_name, declaration = BUILD_ARGUMENT
    faults.extend(
        f"stage {name}: KATRA_EXTRAS feeds only the build stage's sync: {line}"
        for name, line in arguments
        if name != stage_name or not (line == declaration or line.startswith("RUN "))
    )
    if BUILD_ARGUMENT not in arguments:
        faults.append(f"stage python-deps lacks {BUILD_ARGUMENT[1]}")
    for stage in built:
        for line in stage:
            faults.extend(_pin_faults(line))
            faults.extend(_cleanup_faults(line))
    if built:
        faults.extend(_final_faults(built[-1]))
    return faults


def _pin_faults(line: str) -> list[str]:
    """A base image or a copied image that ``line`` names without a digest."""
    words = line.split()
    sources = [
        word.removeprefix("--from=") for word in words if word.startswith("--from=")
    ]
    if words[0] == "FROM":
        sources.append(words[1])
    # A stage name has no ":" and no "/"; each other source is an image.
    images = [source for source in sources if ":" in source or "/" in source]
    return [
        f"an image that is not pinned by digest: {image}"
        for image in images
        if not _DIGEST.search(image)
    ]


def _cleanup_faults(line: str) -> list[str]:
    """A ``RUN`` that leaves a package list or a cache in its layer."""
    if not line.startswith("RUN "):
        return []
    return [
        f"a RUN of {tool} that does not hold {cleanup!r}: {line}"
        for tool, cleanup in _CLEANUP.items()
        if tool in line and cleanup not in line
    ]


def _final_faults(stage: list[str]) -> list[str]:
    """Each way that the final stage breaks the rules of the image."""
    faults = [
        f"the image holds a build tool: {line}"
        for line in stage
        if line.startswith("RUN ") and _BUILD_TOOL.search(line)
    ]
    users = [line.split()[1] for line in stage if line.startswith("USER ")]
    if not users or users[-1].split(":")[0] in {"root", "0"}:
        faults.append("the image runs as root")
    env = " ".join(line for line in stage if line.startswith("ENV "))
    if "KATRA_BIND=0.0.0.0" not in env:
        faults.append("the image does not bind 0.0.0.0")
    if "KATRA_PUBLIC_ORIGIN" in env:
        faults.append("the image sets the Public Origin")
    commands = [line for line in stage if line.startswith("CMD ")]
    if len(commands) != 1 or not _is_exec_form(commands[0].removeprefix("CMD ")):
        faults.append("the image needs one CMD in exec form, so SIGTERM reaches it")
    return faults


def _is_exec_form(arguments: str) -> bool:
    """Whether ``arguments`` is a JSON list of strings."""
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, list) and all(isinstance(arg, str) for arg in parsed)


def dockerignore_faults(text: str) -> list[str]:
    """Each way that ``text`` lets a path into the build context that the
    image does not use."""
    rules = instructions(text)
    faults = []
    if not rules or rules[0] != "*":
        faults.append("the first rule must exclude each path: *")
    faults.extend(
        f"a path that the image does not use: {rule}"
        for rule in rules
        if rule.startswith("!") and rule.removeprefix("!").strip("/") not in CONTEXT
    )
    faults.extend(
        f"the context must exclude {path}"
        for path in EXCLUDED_AGAIN
        if path not in rules
    )
    return faults


def test_the_dockerfile_keeps_the_fixed_stages_and_layers():
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert dockerfile_faults(text) == []


def test_the_build_context_holds_only_what_the_image_uses():
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert dockerignore_faults(text) == []


def _dockerfile() -> str:
    return (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")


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
            "4 stages, and the list names 3",
            id="a new stage",
        ),
        pytest.param(
            "COPY . /app",
            "RUN mkdir /app/cache\nCOPY . /app",
            "stage image: 7 layers, and the list names 6",
            id="a new layer",
        ),
        pytest.param(
            "COPY . /app",
            "COPY src /app/src\nCOPY webapp /app/webapp",
            "stage image: layer 6 is not on the list: COPY src /app/src",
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
            "--group web",
            "--group web --group dev",
            "stage python-deps: layer 4 is not on the list",
            id="the dev group",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN apt-get update && apt-get install -y gcc && groupadd",
            "a RUN of apt-get that does not hold",
            id="a package list left in a layer",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN apt-get update && apt-get install -y gcc"
            " && rm -rf /var/lib/apt/lists/* && groupadd",
            "the image holds a build tool",
            id="a build tool in the image",
        ),
        pytest.param(
            "USER katra",
            "ARG KATRA_EXTRAS\nUSER katra",
            "stage image: KATRA_EXTRAS feeds only the build stage's sync",
            id="the extras in the image",
        ),
        pytest.param(
            'ARG KATRA_EXTRAS=""\n',
            "",
            'stage python-deps lacks ARG KATRA_EXTRAS=""',
            id="no build argument",
        ),
        pytest.param(
            "USER katra",
            "USER root",
            "the image runs as root",
            id="the root user",
        ),
        pytest.param(
            "EXPOSE 8000",
            "EXPOSE 8000\nHEALTHCHECK CMD true",
            "an instruction that is not on the list: HEALTHCHECK CMD true",
            id="an instruction that is not on the list",
        ),
        pytest.param(
            "KATRA_BIND=0.0.0.0",
            "KATRA_BIND=127.0.0.1",
            "the image does not bind 0.0.0.0",
            id="a loopback bind",
        ),
        pytest.param(
            "KATRA_BIND=0.0.0.0",
            "KATRA_BIND=0.0.0.0 KATRA_PUBLIC_ORIGIN=https://katra.example",
            "the image sets the Public Origin",
            id="an origin in the image",
        ),
        pytest.param(
            'CMD ["python", "-m", "webapp.main"]',
            "CMD python -m webapp.main",
            "one CMD in exec form",
            id="a CMD in shell form",
        ),
    ],
)
def test_a_dockerfile_that_breaks_a_rule_fails(old, new, fault):
    faults = dockerfile_faults(_changed(old, new))

    assert any(fault in found for found in faults), faults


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
    ],
)
def test_a_dockerignore_that_lets_in_another_path_fails(old, new, fault):
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert old in text

    faults = dockerignore_faults(text.replace(old, new, 1))

    assert any(fault in found for found in faults), faults


def workflow_paths(text: str, event: str) -> set[str]:
    """The ``paths`` filter of ``event`` in the workflow ``text``."""
    block = re.search(
        rf"^  {event}:\n(?:    .*\n)*?    paths:\n((?:      - .*\n)+)",
        text,
        re.MULTILINE,
    )
    if block is None:
        raise ValueError(f"the workflow has no paths filter for {event}")
    return {line.split("- ", 1)[1].strip() for line in block[1].splitlines()}


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_image_workflow_runs_on_each_path_that_the_image_uses(event):
    """The ``.dockerignore`` and the path filter of the image workflow are two
    readers of one list, so this test holds them together."""
    text = (REPO_ROOT / ".github/workflows/image.yml").read_text(encoding="utf-8")
    files = {"Dockerfile", ".dockerignore", ".github/workflows/image.yml"}
    expected = files | {
        path if (REPO_ROOT / path).is_file() else f"{path}/**" for path in CONTEXT
    }

    assert workflow_paths(text, event) == expected
