"""The build of a Rust program of this repository from its locked crates."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

__all__ = [
    "BUILD_TIMEOUT_SECONDS",
    "BUILD_VARIABLES",
    "NO_CARGO",
    "BuildFault",
    "build_program",
    "rustup_installed",
]

#: The longest wait for a build. A first build can install the
#: pinned Rust release of ``rust-toolchain.toml`` and fetch each
#: locked crate.
BUILD_TIMEOUT_SECONDS = 900


def _cargo() -> str | None:
    """Rustup's cargo in ``$CARGO_HOME/bin``, else the cargo on ``PATH``.

    Rustup's comes first: only it reads ``rust-toolchain.toml``, and a shell
    that has not read rustup's profile line, or that also has a
    distribution's cargo, does not find it on ``PATH``.
    """
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    rustup = home / "bin" / "cargo"
    return str(rustup) if rustup.is_file() else shutil.which("cargo")


def rustup_installed() -> bool:
    """Whether the cargo of :func:`_cargo` is rustup's: rustup puts each
    cargo that it installs beside ``rustup``. A distribution's cargo package
    ignores ``rust-toolchain.toml``, so it lacks the pinned release and the
    musl target."""
    cargo = _cargo()
    return cargo is not None and Path(cargo).with_name("rustup").is_file()


class BuildFault(NamedTuple):
    """Why a build of a program failed, and the output of cargo."""

    reason: str
    output: str


#: Each variable that a build gets: where cargo, its crates and the linker are,
#: and how to reach the crate registry. A build runs code of each crate, so it
#: gets no other variable of the app, such as an API key.
BUILD_VARIABLES: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "CARGO_HTTP_PROXY",
        "CARGO_HTTP_CAINFO",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)

#: The fault of :func:`build_program` where no cargo is installed.
NO_CARGO = BuildFault("cargo is not installed", "")


def build_program(folder: Path, program: Path, *flags: str) -> BuildFault | None:
    """Build ``program`` from the locked crates of ``folder`` with the rustc ``flags``,
    and give why the build failed, or ``None`` where it passed. Cargo builds
    again only what changed, so a build of a program that is up to date is
    quick."""
    cargo = _cargo()
    if cargo is None:
        return NO_CARGO
    try:
        subprocess.run(
            [
                *(cargo, "rustc", "--release", "--locked", "--bin", program.name),
                *("--", *flags),
            ],
            cwd=folder,
            env={
                name: value
                for name, value in os.environ.items()
                if name.upper() in BUILD_VARIABLES
            },
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        return BuildFault(f"cargo build failed: {_first_error(exc.stderr)}", exc.stderr)
    except subprocess.TimeoutExpired as exc:
        return BuildFault(
            f"cargo build took longer than {BUILD_TIMEOUT_SECONDS} seconds",
            _text(exc.stderr),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return BuildFault(f"cargo build did not run: {exc}", "")
    if program.is_file():
        return None
    return BuildFault(f"cargo build wrote no {program}", "")


def _text(output: str | bytes | None) -> str:
    """The output that a timeout kept: :mod:`subprocess` gives the bytes of
    a run with ``text=True`` too, or ``None`` where it kept none."""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output or ""


def _first_error(stderr: str) -> str:
    """The first ``error`` line of cargo's output, which names the cause; the
    last line only counts the errors. The last line where none starts with
    ``error``."""
    lines = stderr.strip().splitlines()
    errors = [line for line in lines if line.startswith("error")]
    return (errors or lines or ["no output"])[0 if errors else -1]
