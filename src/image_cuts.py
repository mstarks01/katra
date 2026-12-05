"""The listed paths: the package files that the image build deletes (ADR 0161).

``[tool.katra.image-cuts]`` in ``pyproject.toml`` holds them. Each key is a
path under ``site-packages``, and its value has one of two shapes:

- a string, the reason: the key lists the file or the folder at that path;
- a table with ``reason`` and ``keep``: the key lists each folder inside the
  folder at that path, except each name in ``keep``. The files inside that
  folder stay. ``keep`` maps each kept name to its reason.

``read_cuts`` is the one reader of the table. The ``python-deps`` stage of
the ``Dockerfile`` runs this module as a script after ``uv sync``, and
``tests/image_checks.py`` calls :func:`installed_cuts` in the built image. It
imports nothing outside the standard library, because the build stage has no
app code.
"""

from __future__ import annotations

import shutil
import sysconfig
import tomllib
from collections.abc import Mapping
from pathlib import Path


def read_cuts(pyproject: Path) -> dict[str, object]:
    """The table ``[tool.katra.image-cuts]`` of the file ``pyproject``."""
    with pyproject.open("rb") as file:
        return tomllib.load(file)["tool"]["katra"]["image-cuts"]


def _is_reason(value: object) -> bool:
    """Whether ``value`` is a reason: a string that is not blank."""
    return isinstance(value, str) and bool(value.strip())


def _require_kept_folders(site: Path, key: str, keep: Mapping[str, object]) -> None:
    """Raise where the folder ``key`` or a kept folder in it is not installed,
    because a stale entry must stop the build."""
    missing = [
        path
        for path in (key, *(f"{key}/{name}" for name in keep))
        if not (site / path).is_dir()
    ]
    if missing:
        raise FileNotFoundError(f"the folders {missing} are not installed")


def installed_cuts(site: Path, cuts: Mapping[str, object]) -> list[Path]:
    """Each listed path that is installed under ``site``.

    Raises :class:`FileNotFoundError` where a key with a ``keep`` table, or a
    name in ``keep``, names no installed folder, and :class:`ValueError` for a
    value of another shape or a blank reason.
    """
    found: list[Path] = []
    for key, value in cuts.items():
        match value:
            case str() if _is_reason(value):
                if (site / key).exists():
                    found.append(site / key)
            case {"reason": reason, "keep": dict() as keep, **rest} if (
                not rest and _is_reason(reason) and all(map(_is_reason, keep.values()))
            ):
                _require_kept_folders(site, key, keep)
                found.extend(
                    sorted(
                        child
                        for child in (site / key).iterdir()
                        if child.is_dir() and child.name not in keep
                    )
                )
            case _:
                raise ValueError(
                    f"the listed path {key!r} needs a reason, or a table of"
                    f" a `reason` and a `keep` table of reasons; it has {value!r}"
                )
    return found


def delete_cuts(site: Path, cuts: Mapping[str, object]) -> None:
    """Delete each listed path under ``site``.

    Raises, and deletes nothing, as :func:`installed_cuts` does. Raises
    :class:`FileNotFoundError` too where a key with a reason names no
    installed path, or where no listed path is installed.
    """
    paths = installed_cuts(site, cuts)
    absent = [
        key
        for key, value in cuts.items()
        if isinstance(value, str) and site / key not in paths
    ]
    if absent:
        raise FileNotFoundError(f"the listed paths {absent} are not installed")
    if not paths:
        raise FileNotFoundError("no listed path is installed")
    for path in paths:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


if __name__ == "__main__":
    delete_cuts(Path(sysconfig.get_path("purelib")), read_cuts(Path("pyproject.toml")))
