"""A ``diagram`` Source's structure, as Mermaid's own parsers read it (ADR 0121).

Mermaid has no specification apart from its grammars, so the service does not
write a parser: ``diagram_reader/read.mjs`` runs Mermaid's flowchart grammar
or the ``architecture-beta`` grammar of ``@mermaid-js/parser`` in Node, and
:func:`read_diagram` runs it as a subprocess. Node runs the bundle
``dist/read.mjs`` that ``npm run build`` writes, which holds each package in
one file (ADR 0160).

**The structure is syntax, never meaning.** An architecture service keeps its
icon as written. A flowchart node carries no shape, because a flowchart shape
is a drawing choice with no fixed meaning, and the diagram text still shows
it. Whether a node is an External Entity, or a group a trust zone, is
extraction's judgement, because a person can draw the wrong shape as they can
write the wrong word.

**Two readings, and an install fault that is neither.** A diagram the parsers
read is a :class:`DiagramStructure`. One they cannot read, through a syntax
error or another diagram type, is a :class:`DiagramRefusal`, and extraction
reads that diagram as text. A missing bundle, a missing file beside it, a
missing Node, a Node older than :data:`NODE_FLOOR`, a Node that cannot run,
or a sandbox that cannot start raises :class:`DiagramReaderMissing`, because
reading the diagram another way would make the same job run two ways on two
deployments. Its message names the install and the build.

**Node runs in a sandbox** (ADR 0165). The seccomp launcher
:mod:`katra.sandbox` refuses each socket, each new process, each call that
acts on another process, each open of a file for a write and each call that
makes, changes or deletes a file or a folder. So the reader writes no file,
also where Node or V8 writes a file that the permission model does not check,
such as a trace log or a heap snapshot. Node's permission model lets the
reader read only the directory of its bundle, and start no child process,
worker, addon or WASI instance. The permission model does not check the
files of ``node:sqlite``, so Node runs with ``--no-experimental-sqlite`` and
loads no such module. Where the kernel has Landlock, the launcher also puts
on a Landlock rule set, so the kernel refuses each read outside the bundle's
directory, Node and the system files. The kernel also refuses such a read
from native code.
:func:`reader_limits` names the limits in force on this host.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Literal, Self, assert_never

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from katra import install_paths, sandbox, sandbox_runner
from katra.errors import refusal_text
from katra.readings import TypedDfd

__all__ = [
    "BUNDLE",
    "NODE_FLOOR",
    "READ_TIMEOUT_SECONDS",
    "Arrow",
    "DiagramEdges",
    "DiagramPart",
    "DiagramReaderMissing",
    "DiagramReading",
    "DiagramRefusal",
    "DiagramRefusalCause",
    "DiagramStructure",
    "PartType",
    "install_reader",
    "node_meets_floor",
    "node_names",
    "read_diagram",
    "reader_fault",
    "reader_limits",
]

#: The longest that the readings of all diagrams of one job may take together,
#: and the most memory Node may hold for one reading. Measured on 8 cores: ten
#: flowcharts, the shipped limit of a job's Sources, that fill the shipped
#: 102,400 bytes read in 7.3 s, and one Source of that size in about 2 s. The
#: limit is four times the first figure, for a slower host.
READ_TIMEOUT_SECONDS = 30
READ_MEMORY_MB = 256

#: The most bytes of the reader's stdout for each byte of the diagram, and the
#: bytes that the limit adds for any diagram. The largest reading measured is
#: 18.3 bytes for each byte of the diagram: a flowchart of 102,396 bytes with
#: one short node ID on each line gives 1,878,824 bytes. A refusal holds at
#: most 500 characters, at most 3,020 bytes as JSON.
_STDOUT_PER_BYTE = 32
_STDOUT_BASE = 4_096

#: The most bytes of the reader's stderr. A correct reader writes there only
#: the message of a missing file, or Node's message of an option that it
#: does not know or of the end of its memory.
_STDERR_LIMIT = 65_536

#: The reader's bundle, under the reader's directory. ``npm run build`` writes
#: it.
BUNDLE = Path("dist", "read.mjs")

#: The exit code ``read.mjs`` gives when a file of the reader is missing.
_MISSING_FILE = 3

#: The exit code Node gives for a command-line option that it does not know.
_BAD_OPTION = 9

#: The first Node release that knows the ``--permission`` flag.
NODE_FLOOR = "22.13"

#: The longest the install of the locked packages, or the build, may take.
INSTALL_TIMEOUT_SECONDS = 300

#: What the ends of an edge say about its direction: ``forward`` from source
#: to target, ``backward`` from target to source, ``both`` and ``none`` either.
Arrow = Literal["forward", "backward", "both", "none"]


class _Reading(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


#: What a part of a diagram is: a flowchart node or an architecture service, a
#: flowchart subgraph or an architecture group, or an architecture junction.
PartType = Literal["node", "group", "junction"]


class DiagramPart(_Reading):
    """One node, group or junction of a diagram, by its diagram ID.

    ``label`` is the index of its label in :attr:`DiagramStructure.labels`,
    and ``None`` where the diagram gives the part no label but its ID.
    ``shape`` is the architecture icon as written, and ``None`` for every
    other part. ``group`` is the index of the group part that holds it.
    """

    type: PartType
    id: str
    label: int | None = Field(ge=0)
    shape: str | None
    group: int | None = Field(ge=0)
    line: int | None


class DiagramEdges(_Reading):
    """The edges of one diagram line that share a label and an arrow.

    Each pair of ``ends`` is the index of the source part and of the target
    part. ``label`` is an index into :attr:`DiagramStructure.labels`, and
    ``None`` for an edge with no label.
    """

    label: int | None = Field(ge=0)
    arrow: Arrow
    line: int | None
    ends: tuple[tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]], ...]


class DiagramStructure(_Reading):
    """What Mermaid's parser read from a diagram.

    **Each label and each diagram ID is written once** (ADR 0156). A part
    names its label and its group by index, and an edge names its label and
    its two parts by index. So the structure grows with the diagram text,
    also where Mermaid makes one edge for each pair of ``a & b --> c & d``.
    """

    kind: Literal["flowchart", "architecture"]
    labels: tuple[str, ...]
    parts: tuple[DiagramPart, ...]
    edges: tuple[DiagramEdges, ...]

    @model_validator(mode="after")
    def _each_index_names_its_row(self) -> Self:
        """Each index names a row of its table, and each group index a group."""
        labels = [part.label for part in self.parts]
        labels += [edges.label for edges in self.edges]
        if any(index is not None and index >= len(self.labels) for index in labels):
            raise ValueError("a label index names no label")
        if any(
            part.group is not None
            and (
                part.group >= len(self.parts) or self.parts[part.group].type != "group"
            )
            for part in self.parts
        ):
            raise ValueError("a group index names no group")
        ends = (index for edges in self.edges for pair in edges.ends for index in pair)
        if any(index >= len(self.parts) for index in ends):
            raise ValueError("an edge end names no part")
        return self

    def name(self, index: int) -> str:
        """The label of the part at ``index``, or its ID where it has none."""
        part = self.parts[index]
        return part.id if part.label is None else self.labels[part.label]


#: Why a diagram has no structure: the reader gave none, or the reading ran
#: past its time.
DiagramRefusalCause = Literal["reader", "timeout"]


class DiagramRefusal(_Reading):
    """A diagram Mermaid's parsers cannot read, the reason, and its cause.
    ``slowest`` is the label of the diagram that took the most of the time of
    a job, where the time of the job's diagrams ended."""

    refused: str
    cause: DiagramRefusalCause
    slowest: str | None = None


#: What extraction and the gate read beside a diagram's text: the structure
#: Mermaid's parser read, the reason it read none, or the typed DFD of a
#: confirmed image reading, for which the parser does not run (ADR 0162).
DiagramReading = DiagramStructure | DiagramRefusal | TypedDfd

#: Where a label's detail starts: its first colon or opening bracket.
_DETAIL = re.compile(r"[:(\[]")


def node_names(label: str) -> tuple[str, ...]:
    """The names an element drawn as this node may take: the whole label, or
    the part before its first colon or bracket, as in ``Orders DB (Postgres)``.
    """
    head = _DETAIL.split(label, maxsplit=1)[0].strip()
    return tuple(dict.fromkeys(name for name in (label, head) if name))


class DiagramReaderMissing(RuntimeError):
    """An install fault: the reader's bundle, a file beside it or Node is not
    installed, Node is too old, or Node or its sandbox cannot run."""


def read_diagram(text: str, *, seconds: float | None = None) -> DiagramReading:
    """The structure of one diagram, or why it has none. ``seconds`` is what
    is left of :data:`READ_TIMEOUT_SECONDS` for a diagram that a job reads
    after others, and ``None`` gives the reading all of it.

    Raises :class:`DiagramReaderMissing` where the reader's bundle, a file
    beside it or Node is missing, where Node is older than
    :data:`NODE_FLOOR`, where Node cannot run, or where the sandbox cannot
    start. A reading that runs past its time, that
    writes past its output limit, that Node ends with no JSON object on its
    last line, or that gives a structure of a shape that
    :class:`DiagramStructure` refuses, is a refusal. The fault is in the
    diagram, and extraction can still read its text.
    """
    # Node checks each read at the real path of the file, so the script and
    # the directory that Node may read are real paths.
    script = (install_paths.DEFAULT_DIAGRAM_READER_DIR / BUNDLE).resolve()
    install = " && ".join(" ".join(step) for step in _install_steps())
    if not script.is_file():
        raise DiagramReaderMissing(
            f"the diagram reader is not installed: {script} does not exist;"
            f" run: {install}"
        )
    path, node = _node()
    if node is None:
        raise DiagramReaderMissing(
            f"a diagram Source needs Node to read it; install Node, then run: {install}"
        )
    data = text.encode()
    limits = _limits(data, READ_TIMEOUT_SECONDS if seconds is None else seconds)
    try:
        done = sandbox_runner.run(
            "diagram-reader",
            [
                node,
                "--permission",
                f"--allow-fs-read={script.parent}/",
                f"--max-old-space-size={READ_MEMORY_MB}",
                "--no-experimental-sqlite",
                str(script),
            ],
            data,
            limits,
            # Node gets PATH alone: it sees no secret of the service, and no
            # NODE_OPTIONS loads code before the reader.
            env={"PATH": path},
            cwd=script.parent,
            reads=(script.parent,),
        )
    except OSError as exc:
        raise DiagramReaderMissing(
            f"the diagram reader cannot start ({exc.strerror}); check the"
            " install of Python and Node"
        ) from exc
    except subprocess.TimeoutExpired:
        return DiagramRefusal(
            refused="to read the diagrams took longer than the"
            f" {READ_TIMEOUT_SECONDS} s that all diagrams of one analysis have",
            cause="timeout",
        )
    except sandbox_runner.OutputTooLarge:
        return DiagramRefusal(
            refused=f"the reader wrote more than {limits.stdout:,} bytes on stdout"
            f" or {limits.stderr:,} bytes on stderr, and no reading",
            cause="reader",
        )
    stdout = done.stdout.decode(errors="replace")
    stderr = done.stderr.decode(errors="replace").strip()
    if done.returncode == _MISSING_FILE:
        raise DiagramReaderMissing(
            f"a file of the diagram reader is missing; run: {install}"
        )
    if done.returncode == sandbox.FAULT_EXIT:
        raise DiagramReaderMissing(stderr)
    if done.returncode == _BAD_OPTION:
        raise DiagramReaderMissing(
            f"the diagram reader needs Node {NODE_FLOOR} or newer: {node}"
            f" refused its options; {stderr}"
        )
    # A line feed alone ends a line: ``splitlines`` also splits a label at
    # U+0085 and U+2028.
    try:
        found = json.loads(stdout.strip().split("\n")[-1])
    except (json.JSONDecodeError, RecursionError):
        found = None
    if not isinstance(found, dict):
        return DiagramRefusal(
            refused=f"the reader ended with code {done.returncode} and no reading",
            cause="reader",
        )
    if "structure" in found:
        try:
            return DiagramStructure.model_validate(found["structure"])
        except ValidationError as exc:
            return DiagramRefusal(
                refused="the reader gave a structure of the wrong shape:"
                f" {refusal_text(exc)}",
                cause="reader",
            )
    return DiagramRefusal(
        refused=str(found.get("refused", "the reader gave no reading")),
        cause="reader",
    )


def _limits(data: bytes, seconds: float) -> sandbox_runner.RunLimits:
    """The limits of one reading of the diagram ``data`` in ``seconds``."""
    return sandbox_runner.RunLimits(
        seconds,
        _STDOUT_BASE + _STDOUT_PER_BYTE * len(data),
        _STDERR_LIMIT,
    )


def reader_fault() -> str | None:
    """Why the diagram reader cannot read a valid flowchart, or ``None`` where
    it can.

    It reads one small flowchart, so it asks :func:`read_diagram` the same
    question that a diagram Source asks. Each outcome but a structure is a
    fault: an install fault, and a refusal, which includes a structure of the
    wrong shape.
    """
    try:
        reading = read_diagram("flowchart LR\n  a --> b\n")
    except DiagramReaderMissing as missing:
        return str(missing)
    if isinstance(reading, DiagramRefusal):
        return f"the diagram reader refused a valid flowchart: {reading.refused}"
    return None


#: Why the reader runs with no Landlock, by the state of the kernel's answer.
_NO_LANDLOCK: dict[sandbox.NoLandlock, str] = {
    "off": "the kernel of this host has Landlock, but does not turn it on at boot",
    "absent": (
        "the kernel of this host has no Landlock, or a seccomp profile hides"
        " the Landlock calls"
    ),
    "refused": (
        "a seccomp profile of this host or of its container refuses the Landlock calls"
    ),
}


def reader_limits(accepted: bool) -> str:
    """The limits that the diagram reader runs under on this host, as one
    line. :func:`~katra.host_needs.reader_status` gives it to the start log and
    to the Settings page (ADR 0165).

    It reads the answer of the kernel that the launcher reads. Where the
    answer is ``unknown``, or where the launcher cannot put on its limits, the
    launcher refuses each read, and the line says so. ``accepted`` is the answer
    of :func:`~katra.host_needs.kernel_accepts_limits`, whose module imports
    this one.
    """
    found = sandbox.landlock()
    if found.state != "unknown" and not accepted:
        return (
            "The diagram reader does not run: the launcher cannot put on its"
            " limits on this host. The kernel refuses the seccomp filter, which"
            " needs x86_64 Linux, or the Landlock rule set."
        )
    match found.state:
        case "on":
            return (
                "The diagram reader runs under the seccomp filter, the Node"
                f" permission model and Landlock (ABI {found.value})."
            )
        case "off" | "absent" | "refused":
            return (
                "The diagram reader runs under the seccomp filter and the Node"
                " permission model. Landlock is not available:"
                f" {_NO_LANDLOCK[found.state]}."
            )
        case "unknown":
            name = sandbox.errno_name(found.value)
            return (
                "The diagram reader does not run: the kernel gave the answer"
                f" {name} to the Landlock version query, which the launcher"
                " does not know."
            )
        case _:
            assert_never(found.state)


def _node() -> tuple[str, str | None]:
    """The ``PATH`` of the service, and the Node on it, or ``None``."""
    path = os.environ.get("PATH", os.defpath)
    return path, shutil.which("node", path=path)


def node_meets_floor(timeout: float) -> bool:
    """Whether the Node on ``PATH`` is :data:`NODE_FLOOR` or newer: it runs an
    empty program with ``--permission``, the option that an older Node
    refuses, as :func:`read_diagram` reads that refusal.

    A missing Node, or one that cannot start, does not meet the floor. A Node
    that does not end in ``timeout`` seconds says nothing of its release, so
    it counts as one that meets it, and a reading names its fault.
    """
    path, node = _node()
    if node is None:
        return False
    try:
        done = subprocess.run(
            [node, "--permission", "-e", ""],
            capture_output=True,
            timeout=timeout,
            env={"PATH": path},
            check=False,
        )
    except OSError:
        return False
    except subprocess.TimeoutExpired:
        return True
    return done.returncode != _BAD_OPTION


def _install_steps() -> tuple[list[str], list[str]]:
    """The install of the reader's locked packages, then the build of its
    bundle. ``--ignore-scripts`` runs no package's own install script."""
    prefix = ["--prefix", str(install_paths.DEFAULT_DIAGRAM_READER_DIR)]
    return ["npm", "ci", "--ignore-scripts", *prefix], ["npm", "run", "build", *prefix]


def install_reader() -> str:
    """Install the reader's locked packages and build its bundle (ADR 0122),
    and give the output of the step that failed, or ``""``.

    It does nothing where npm is missing or cannot run, and it stops at a
    failed step, because :func:`reader_fault` then names the steps for a
    person to run.
    """
    try:
        for step in _install_steps():
            subprocess.run(
                step,
                capture_output=True,
                timeout=INSTALL_TIMEOUT_SECONDS,
                check=True,
            )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return b"".join(part or b"" for part in (exc.stdout, exc.stderr)).decode(
            errors="replace"
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return ""
