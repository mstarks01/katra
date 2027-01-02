"""``config/frameworks.toml``: the set of frameworks one install carries.

This is the fifth config file, and the thinnest. It holds one list. It fails
closed on a wrong version, as the other four do. It says nothing about which job
runs what: the **Deployment** carries the set, and the job selects from it.

It holds no default. A default set would make one submission mean different
things on two installs, and the caller would read no sign of it. That is worse
than the vendor-dependence this repository already refused when it bounded a job
in UTF-8 bytes rather than tokens, because it changes what the answer is rather
than whether the request is accepted.

``KATRA_FRAMEWORKS_CARRIED`` replaces the ``carried`` list of the file. Its
value is framework names separated by commas, with no spaces, such as
``asvs,stride`` (ADR 0092). :func:`load_frameworks` is its one reader.

The list holds the **Framework**s that a job can select, and the **View
Framework**s (:mod:`katra.view_frameworks`), which no job selects.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, cast

from katra import view_frameworks
from katra.claims import (
    FRAMEWORK_NAMES,
    FrameworkName,
)
from katra.errors import ConfigError
from katra.parsing import is_version, strings

__all__ = [
    "CARRIED_VAR",
    "SUPPORTED_VERSION",
    "Carried",
    "FrameworkConfigError",
    "framework_variables",
    "load_frameworks",
]

#: The only schema version this loader accepts. A file on any other version
#: fails its own check rather than being migrated in place.
SUPPORTED_VERSION = 1

#: The override of the ``carried`` list of the file.
CARRIED_VAR = "KATRA_FRAMEWORKS_CARRIED"


def framework_variables() -> tuple[str, ...]:
    """Every env override this loader reads."""
    return (CARRIED_VAR,)


class FrameworkConfigError(ConfigError):
    """The framework configuration is invalid or names something unavailable."""


class Carried(NamedTuple):
    """The carried list as its two kinds, each in the order of the list."""

    frameworks: tuple[FrameworkName, ...]
    views: tuple[str, ...]


def load_frameworks(path: Path, env: Mapping[str, str]) -> Carried:
    """The frameworks this install carries, in file order or in the order of
    :data:`CARRIED_VAR`.

    Raises rather than defaulting on every failure: a missing file, a wrong
    version, a list with no framework that a job can select, a repeated name, or
    a name outside the closed vocabulary. An install that has not chosen stops and
    says so.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FrameworkConfigError(f"{path}: no such file") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise FrameworkConfigError(f"{path}: {exc}") from exc

    version = raw.get("version")
    if not is_version(version, SUPPORTED_VERSION):
        raise FrameworkConfigError(
            f"{path}: unsupported version {version!r}; expected {SUPPORTED_VERSION}"
        )

    override = env.get(CARRIED_VAR)
    if override is not None:
        return _carried(_split(override), CARRIED_VAR)

    carried = raw.get("carried")
    if not isinstance(carried, list) or not carried:
        raise FrameworkConfigError(
            f"{path}: 'carried' must be a non-empty list of framework names"
        )
    if not strings(carried):
        raise FrameworkConfigError(f"{path}: 'carried' must hold strings")
    return _carried(carried, f"{path}: 'carried'")


def _split(value: str) -> list[str]:
    """The names of :data:`CARRIED_VAR`, which holds no space and no empty name."""
    if not value:
        raise FrameworkConfigError(
            f"{CARRIED_VAR} is empty; it must name at least one framework"
        )
    if any(char.isspace() for char in value):
        raise FrameworkConfigError(
            f"{CARRIED_VAR} holds a space; separate the names with commas only"
        )
    names = value.split(",")
    if not all(names):
        raise FrameworkConfigError(f"{CARRIED_VAR} holds an empty name")
    return names


def _carried(names: Sequence[str], where: str) -> Carried:
    """``names`` as the carried set, when no name repeats and each one is in
    the closed vocabulary. ``where`` opens each refusal."""
    if len(set(names)) < len(names):
        raise FrameworkConfigError(f"{where} names a framework more than once")
    known = {*FRAMEWORK_NAMES, *view_frameworks.VIEW_NAMES}
    if not set(names) <= known:
        raise FrameworkConfigError(
            f"{where} names a framework that this build cannot spell;"
            f" it knows {sorted(known)}"
        )
    frameworks = tuple(name for name in names if name in FRAMEWORK_NAMES)
    if not frameworks:
        raise FrameworkConfigError(f"{where} names no framework that a job can select")
    return Carried(
        cast(tuple[FrameworkName, ...], frameworks),
        tuple(name for name in names if name not in FRAMEWORK_NAMES),
    )
