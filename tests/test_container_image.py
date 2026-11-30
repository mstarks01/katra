"""The container image of the web app has a fixed set of stages and layers.

The ``Dockerfile`` builds the image (#2447, ADR 0141). This machine builds no
image, so the image workflow in CI builds and runs it, and these tests read
the ``Dockerfile`` and the ``.dockerignore`` as text. A stage, a layer or an
instruction that the lists below do not name fails here, so the image does
not get more layers or more size by an edit that nobody reads against them.

The final stage holds six layers, in this order: the base image, the system
packages, the Node runtime, the Python dependencies, the Node dependencies and
the application code. A change to the code rebuilds only the last layer. The
build stages install the locked dependencies. The final stage installs
nothing and copies only the result of the build stages.
"""

import json
import re

import pytest

from tests.source_tree import REPO_ROOT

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

#: Each stage of the ``Dockerfile`` in order, with the pattern of each
#: instruction that makes a layer in it. The last stage is the image.
STAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "node",
        (
            (
                rf"FROM node:{re.escape(NODE_VERSION)}-bookworm-slim"
                r"@sha256:[0-9a-f]{64} AS node"
            ),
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
                r"RUN mkdir -p src/katra config diagram_reader domains frameworks"
                r" prompts"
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
            # The system packages: none. The user and its directories.
            re.escape(_IMAGE_USER),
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

#: For each package manager: its name, the pattern of its command, and the
#: text that its ``RUN`` must hold after the last command, so that the layer
#: keeps no package list and no cache. The ``apt`` pattern needs a space
#: after the name, so the path ``/var/lib/apt/lists`` does not match it.
_CLEANUP = (
    ("apt", re.compile(r"\bapt(?:-get)?\s"), "rm -rf /var/lib/apt/lists/*"),
    ("npm", re.compile(r"\bnpm (?:ci|install|i)\b"), "npm cache clean --force"),
    ("uv", re.compile(r"\buv sync\b"), "--no-cache"),
    ("pip", re.compile(r"\bpip3? install\b"), "--no-cache-dir"),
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
        "prompts",
        "src",
        "webapp",
    }
)

#: The local state inside the paths of :data:`CONTEXT`, which the
#: ``.dockerignore`` must exclude again. The credential patterns of the
#: ``.gitignore`` come in addition, through :func:`credential_patterns`.
EXCLUDED_AGAIN = ("diagram_reader/node_modules", "**/__pycache__")

#: The comment of the ``.gitignore`` that starts its block of credential
#: patterns. The block ends at the next blank line.
_CREDENTIALS = "# Credentials and keys"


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
    declared: set[str] = set()
    for stage in built:
        for line in stage:
            faults.extend(_pin_faults(line, declared))
            faults.extend(_cleanup_faults(line))
        words = stage[0].split()
        if len(words) == 4 and words[2].upper() == "AS":
            declared.add(words[3])
    if built:
        faults.extend(_final_faults(built[-1]))
    return faults


def _pin_faults(line: str, declared: set[str]) -> list[str]:
    """A base image or a copied image that ``line`` names without a digest.

    A source is a stage only when an earlier ``FROM … AS`` in ``declared``
    names it. Each other source is an image.
    """
    words = line.split()
    sources = [
        word.removeprefix("--from=") for word in words if word.startswith("--from=")
    ]
    if words[0] == "FROM":
        sources.append(words[1])
    return [
        f"an image that is not pinned by digest: {source}"
        for source in sources
        if source not in declared and not _DIGEST.search(source)
    ]


def _cleanup_faults(line: str) -> list[str]:
    """A ``RUN`` that leaves a package list or a cache in its layer."""
    if not line.startswith("RUN "):
        return []
    faults = []
    for name, command, cleanup in _CLEANUP:
        found = list(command.finditer(line))
        if found and cleanup not in line[found[-1].end() :]:
            faults.append(
                f"a RUN of {name} that does not hold {cleanup!r} after its last"
                f" command: {line}"
            )
    return faults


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
    binds = re.findall(r"\bKATRA_BIND=(\S+)", env)
    if not binds or binds[-1] != "0.0.0.0":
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


def credential_patterns(gitignore: str) -> list[str]:
    """The credential patterns of ``gitignore``: each rule of the block that
    starts with the comment :data:`_CREDENTIALS`."""
    _, found, rest = gitignore.partition(_CREDENTIALS)
    if not found:
        raise ValueError(f"the .gitignore has no block {_CREDENTIALS!r}")
    block = rest.split("\n\n", 1)[0].splitlines()[1:]
    return instructions("\n".join(block))


def dockerignore_faults(text: str, gitignore: str) -> list[str]:
    """Each way that ``text`` lets a path into the build context that the
    image does not use, or keeps out a path that it uses."""
    rules = instructions(text)
    faults = []
    if not rules or rules[0] != "*":
        faults.append("the first rule must exclude each path: *")
    let_in = [rule for rule in rules if rule.startswith("!")]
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
        (index for index, rule in enumerate(rules) if rule.startswith("!")),
        default=-1,
    )
    after = rules[last + 1 :]
    excluded = EXCLUDED_AGAIN + tuple(
        f"**/{pattern}" for pattern in credential_patterns(gitignore)
    )
    faults.extend(
        f"the context must exclude {path} after the last ! rule"
        for path in excluded
        if path not in after
    )
    return faults


def _gitignore() -> str:
    return (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")


def test_the_dockerfile_keeps_the_fixed_stages_and_layers():
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert dockerfile_faults(text) == []


def test_the_build_context_holds_only_what_the_image_uses():
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert dockerignore_faults(text, _gitignore()) == []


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
            f"FROM node:{NODE_VERSION}-",
            "FROM node:22.11.0-",
            "stage node: layer 1 is not on the list",
            id="a Node version that is not the diagram reader's",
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
            "a RUN of apt that does not hold",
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
            "stage image: layer 2 is not on the list",
            id="a script from the network",
        ),
        pytest.param(
            "RUN mkdir -p src/katra config diagram_reader domains frameworks prompts",
            "RUN mkdir -p src/katra config diagram_reader domains frameworks prompts"
            " && pip install --no-cache-dir requests",
            "stage python-deps: layer 4 is not on the list",
            id="a pip install after the mkdir",
        ),
        pytest.param(
            "RUN groupadd",
            "RUN npm install -g pnpm && groupadd",
            "stage image: layer 2 is not on the list",
            id="a global npm install",
        ),
        pytest.param(
            "USER katra",
            "ENV KATRA_BIND=127.0.0.1\nUSER katra",
            "the image does not bind 0.0.0.0",
            id="a later loopback bind",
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
    ],
)
def test_a_dockerignore_that_lets_in_another_path_fails(old, new, fault):
    text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert old in text

    faults = dockerignore_faults(text.replace(old, new, 1), _gitignore())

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


def test_each_file_that_the_web_app_reads_from_the_repo_is_in_the_context():
    """A ``REPO_ROOT / ...`` path in ``webapp/`` names a file that the image
    must hold, so the context lets in that path or a folder above it."""
    named = {
        "/".join(re.findall(r'"([^"]+)"', match))
        for path in (REPO_ROOT / "webapp").rglob("*.py")
        for match in re.findall(
            r'\bREPO_ROOT((?:\s*/\s*"[^"]+")+)', path.read_text(encoding="utf-8")
        )
    }
    outside = {
        path
        for path in named
        if not any(path == entry or path.startswith(f"{entry}/") for entry in CONTEXT)
    }

    assert named
    assert outside == set()
