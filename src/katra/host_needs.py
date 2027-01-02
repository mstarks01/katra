"""What the rule engine, image upload and the diagram reader need of the host,
and the fix of each need that the host does not meet (ADRs 0122, 0165, 0167, 0187).

:func:`build_needs`, :func:`image_needs` and :func:`diagram_needs` give the unmet
needs. The start log, the Files page and the analysis form show the text of
:func:`fix_list`, so each names every unmet need with its fix.

Each check is quick and makes no network call. A check that runs a program
waits at most :data:`CHECK_TIMEOUT_SECONDS`. Only the output of a build or of
an install shows a network fault, so only the start log, which holds that
output, names one.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping
from functools import cache
from typing import Literal, get_args

from katra import sandbox, sandbox_runner
from katra.cargo_build import rustup_installed
from katra.diagrams import NODE_FLOOR, node_meets_floor, reader_limits

__all__ = [
    "CHECK_TIMEOUT_SECONDS",
    "DECODER_BUILD_NEEDS",
    "FIXES",
    "Need",
    "build_needs",
    "diagram_needs",
    "fix_list",
    "image_needs",
    "kernel_accepts_limits",
    "reader_status",
    "shows_network_fault",
    "start_warning",
]

#: A need of the host: rustup's cargo, a C linker for the build of the rule engine
#: and of the image decoder, Node and npm for the diagram reader, a kernel that
#: accepts the limits of :mod:`katra.sandbox`, and a network connection for a
#: first build or install. The order is the order of :func:`fix_list`.
Need = Literal["rustup", "linker", "node", "npm", "kernel", "network"]

#: The needs of a build of the image decoder, which :func:`image_needs`
#: checks for a decoder that is not built.
# partial: the reader needs Node and npm, and a decoder needs the kernel only to run
DECODER_BUILD_NEEDS: frozenset[Need] = frozenset({"rustup", "linker", "network"})

#: The longest wait of one check that runs a program, in seconds.
CHECK_TIMEOUT_SECONDS = 10

#: What is missing for each need, then the fix. The text holds no path of the
#: host and no value of the environment, because a page shows it.
FIXES: Mapping[Need, str] = {
    "rustup": (
        "Rust from rustup is not installed. Install Rust from https://rustup.rs,"
        " not from a package of the Linux distribution."
    ),
    "linker": (
        'No C linker ("cc") is installed, and Rust needs one to build the'
        ' programs of the app. On Debian or Ubuntu, run "sudo apt install build-essential".'
    ),
    "node": (
        f"Node {NODE_FLOOR} or newer is not installed. Install it with nvm"
        ' ("nvm install 22") or from NodeSource'
        " (https://github.com/nodesource/distributions)."
    ),
    "npm": (
        "npm is not installed, and the app needs it to install the diagram"
        " reader. Install npm with Node: nvm and NodeSource install both."
    ),
    "kernel": (
        "The kernel does not accept the limits of the sandbox: the seccomp"
        " filter, which needs x86_64 Linux, or, for the diagram reader, the"
        " Landlock rule set."
        ' On WSL 1, run "wsl --set-version <distro> 2"'
        " in Windows."
    ),
    "network": (
        "The first build or install could not download its files. Connect this"
        " computer to the internet."
    ),
}

#: The words of a network fault in the output of rustup, cargo or npm, in
#: lower case.
_NETWORK_WORDS = (
    "could not resolve host",
    "couldn't resolve host",
    "could not connect to server",
    "failed to connect to",
    "could not download file",
    "error sending request",
    "connection refused",
    "operation timed out",
    "err! network",
    "error network",
    "enotfound",
    "eai_again",
    "econnrefused",
    "econnreset",
    "etimedout",
)


def shows_network_fault(output: str) -> bool:
    """Whether the output of a failed build or install names a network
    fault."""
    lowered = output.lower()
    return any(words in lowered for words in _NETWORK_WORDS)


@cache
def kernel_accepts_limits(parser: sandbox.Parser) -> bool:
    """Whether the kernel accepts the limits of ``parser``: the launcher of
    :mod:`katra.sandbox` runs an empty Python program under them. The limits
    of the diagram reader hold a Landlock rule set where the kernel has
    Landlock, and those of the image decoder hold none.

    The launcher exits with :data:`~katra.sandbox.FAULT_EXIT` only where it
    cannot put on a limit. The filter of the image decoder lets no Python
    start, so the program ends there with another code, and the kernel accepts
    the limits. A program that does not start or does not end
    in time says nothing of the kernel, so it counts as a kernel that accepts
    the limits, and the parser's own run names its fault. The kernel does not
    change while the app runs, so the check runs one time for each parser.
    """
    try:
        done = sandbox_runner.run(
            parser,
            [sys.executable, "-I", "-S", "-c", ""],
            b"",
            sandbox_runner.RunLimits(CHECK_TIMEOUT_SECONDS, 4_096, 4_096),
            env={},
        )
    except (OSError, subprocess.TimeoutExpired, sandbox_runner.OutputTooLarge):
        return True
    return done.returncode != sandbox.FAULT_EXIT


def reader_status() -> str:
    """The limits that the diagram reader runs under on this host, as the start
    log and the Settings page show them (ADR 0165)."""
    return reader_limits(kernel_accepts_limits("diagram-reader"))


def _unmet(checks: Iterable[tuple[Need, bool]]) -> tuple[Need, ...]:
    """The needs of ``checks`` that are not met."""
    return tuple(need for need, met in checks if not met)


def build_needs(*, built: bool, build_output: str) -> tuple[Need, ...]:
    """The unmet needs of the build of a Rust program. A program that is not
    built needs rustup, a C linker and, where ``build_output`` shows a network
    fault, a network connection."""
    if built:
        return ()
    return _unmet(
        (
            ("rustup", rustup_installed()),
            ("linker", shutil.which("cc") is not None),
            ("network", not shows_network_fault(build_output)),
        )
    )


def image_needs(*, decoder_built: bool, build_output: str) -> tuple[Need, ...]:
    """The unmet needs of image upload: those of the build of the decoder, and
    the kernel of the sandbox."""
    return (
        *build_needs(built=decoder_built, build_output=build_output),
        *_unmet((("kernel", kernel_accepts_limits("image-decoder")),)),
    )


def diagram_needs(install_output: str) -> tuple[Need, ...]:
    """The unmet needs of a diagram reader that cannot read: Node, npm, the
    kernel of the sandbox and, where ``install_output`` shows a network
    fault, a network connection."""
    return _unmet(
        (
            ("node", node_meets_floor(CHECK_TIMEOUT_SECONDS)),
            ("npm", shutil.which("npm") is not None),
            ("kernel", kernel_accepts_limits("diagram-reader")),
            ("network", not shows_network_fault(install_output)),
        )
    )


def fix_list(needs: Iterable[Need]) -> str:
    """The fix of each need of ``needs``, numbered in the order of
    :data:`Need`, then the restart."""
    named = set(needs)
    ordered = [need for need in get_args(Need) if need in named]
    items = " ".join(f"({n}) {FIXES[need]}" for n, need in enumerate(ordered, 1))
    return f"Do each fix, then start the app again: {items}"


def start_warning(unmet: Mapping[str, tuple[Need, ...]]) -> str | None:
    """The one start warning that names each part of ``unmet`` that has an unmet
    need, with the fix of each need, or ``None`` where each need is met."""
    off = [name for name, needs in unmet.items() if needs]
    if not off:
        return None
    verb = "are" if len(off) > 1 else "is"
    named = " and ".join(filter(None, (", ".join(off[:-1]), off[-1])))
    needs = [need for held in unmet.values() for need in held]
    return f"{named} {verb} off. {fix_list(needs)}"
