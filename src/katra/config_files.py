"""One reader each for the TOML files, the boolean flags, the closed settings
and the secret files.

Four loaders refuse the same two failures the same way: a file that cannot
be read, and a file that is not TOML. Each one names its own error class, so
the caller that handles that loader's failures keeps catching what it caught.
The loader of the framework list keeps its own read, because it names a missing
file on its own.

The settings directory holds only the generated secret key (ADR 0153).
:func:`create_private` makes a new file in it. :func:`value_refusal` is the
one value rule of a Deployment Setting, from the process environment or from
the job store (ADR 0092).

:func:`private_fd` is the one permission rule, in the manner of OpenSSH. The
service opens the settings directory and each secret file through it.
:func:`secret_refusal` is the one rule for the content of a secret.
:class:`SettingsEnv` gives a secret that the job store holds to
:func:`read_secret_file`, the one reader of a secret.
"""

from __future__ import annotations

import logging
import os
import stat
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar

from pydantic import ValidationError

from katra.errors import ConfigError
from katra.file_writes import create_file, make_directory

logger = logging.getLogger(__name__)

#: The variable that moves the settings directory. The app reads it from the
#: process environment only (ADR 0153).
SETTINGS_DIR_VAR = "KATRA_SETTINGS_DIR"
MAX_VALUE_CHARS = 4096


class SettingsFileError(ConfigError):
    """A settings directory or a file in it that the service cannot use. A
    message names the path and never the content."""


class SettingsEnv(Mapping[str, str]):
    """The settings that a Deployment reads: each value by its variable, and
    each secret that the job store holds by the variable of its secret file.

    A stored secret is not a value of the mapping and is not in the repr.
    Only :func:`stored_secret` reads it, so a copy of the mapping, a log
    line or a job summary never holds it.
    """

    def __init__(self, values: Mapping[str, str], secrets: Mapping[str, str]) -> None:
        self._values = dict(values)
        self._secrets = dict(secrets)

    def __getitem__(self, var: str) -> str:
        return self._values[var]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"SettingsEnv({len(self._values)} values, {len(self._secrets)} secrets)"

    def stored_secret(self, var: str) -> str | None:
        """The secret of ``var`` that the job store gives, or ``None``."""
        return self._secrets.get(var)


def read_toml(path: Path | str, error: type[Exception]) -> dict[str, Any]:
    """Parse one TOML file, or raise ``error`` naming the file and the cause."""
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise error(f"{path}: invalid TOML: {exc}") from exc
    except OSError as exc:
        raise error(f"{path}: cannot be read: {exc}") from exc


def validation_problems(exc: ValidationError) -> str:
    """Each problem of a config model's ``exc``, by its key path, without the
    input value, so a message never repeats a value."""
    return "; ".join(
        f"{'.'.join(str(step) for step in error['loc']) or '(root)'}:"
        f" {error['msg'].removeprefix('Value error, ')}"
        for error in exc.errors(include_input=False, include_url=False)
    )


class NumericBounds(NamedTuple):
    """The range of one numeric setting. ``least`` is an inclusive floor and
    ``above`` an exclusive floor; a setting has one of the two at most."""

    least: float | None
    above: float | None
    most: float | None


def schema_bounds(schema: Mapping[str, Any]) -> NumericBounds:
    """The range that the JSON schema of one number takes. ``None`` where a
    bound is absent. An exclusive floor of an integer is the next integer, so
    only a decimal has an exclusive floor."""
    least = schema.get("minimum")
    above = schema.get("exclusiveMinimum")
    if above is not None and schema["type"] == "integer":
        least, above = above + 1, None
    return NumericBounds(least, above, schema.get("maximum"))


def env_flag(env: Mapping[str, str], var: str, *, default: bool = False) -> bool:
    """A boolean env flag: ``default`` when unset or empty, else on only for an
    affirmative."""
    value = env.get(var, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


Name = TypeVar("Name", bound=str)


def closed_setting(
    value: str,
    setting: str,
    table: Mapping[Name, object],
    error: type[ValueError],
) -> Name:
    """The row of ``table`` that ``value`` names. An empty or unknown value
    raises ``error``.

    **The one reader of a closed setting**: the job store, the object store,
    the database, their credential modes and the TLS termination all read
    theirs here. ``setting`` names where the value comes from, for the
    message, which never repeats the value. The value is never read from a
    request.
    """
    value = value.strip().lower()
    if not value:
        raise error(f"set {setting}")
    for name in table:
        if name == value:
            return name
    known = ", ".join(sorted(table))
    raise error(f"unknown value for {setting}; known values: {known}")


#: The prefix of the settings of a deployment that does not use the ``KATRA_``
#: names. The service reads none of them, so a deployment that sets one, such
#: as the offline switch, would not get the behaviour it asks for.
RETIRED_PREFIX = "ANALYSIS_"


def retired_settings(env: Mapping[str, str]) -> list[str]:
    """The name of each variable in ``env`` with :data:`RETIRED_PREFIX`,
    sorted. Names only, never a value.

    **The one reader of that prefix.** ``Deployment.from_env`` stops the
    startup on it, and :func:`~katra.offline.refuse_live_inference` refuses
    each provider call on it.
    """
    return sorted(var for var in env if var.startswith(RETIRED_PREFIX))


def settings_dir(env: Mapping[str, str]) -> Path:
    """The settings directory of the first-run app (ADR 0092).

    ``KATRA_SETTINGS_DIR`` where set, else ``$XDG_CONFIG_HOME/katra``,
    else ``~/.config/katra`` where ``XDG_CONFIG_HOME`` is unset or not
    an absolute path.
    """
    if chosen := env.get(SETTINGS_DIR_VAR):
        return Path(chosen)
    return xdg_dir(env, "config")


def data_dir(env: Mapping[str, str]) -> Path:
    """The data directory of the first-run app, where its default store keeps
    the runs (ADR 0111).

    ``$XDG_DATA_HOME/katra``, else ``~/.local/share/katra`` where
    ``XDG_DATA_HOME`` is unset or not an absolute path.
    """
    return xdg_dir(env, "data")


#: Each XDG base directory that holds a ``katra`` directory.
XdgBase = Literal["config", "data", "state"]


class XdgPlace(NamedTuple):
    """The variable that names an XDG base directory, and its default."""

    var: str
    #: The directory in the home directory where ``var`` is unset or not an
    #: absolute path.
    default: str


#: The place of each :data:`XdgBase`, as the XDG Base Directory Specification
#: names it.
XDG_BASES: Mapping[XdgBase, XdgPlace] = {
    "config": XdgPlace("XDG_CONFIG_HOME", ".config"),
    "data": XdgPlace("XDG_DATA_HOME", ".local/share"),
    "state": XdgPlace("XDG_STATE_HOME", ".local/state"),
}


def xdg_dir(env: Mapping[str, str], base: XdgBase) -> Path:
    """The ``katra`` directory under the XDG base directory ``base``
    (:data:`XDG_BASES`)."""
    var, default = XDG_BASES[base]
    xdg = env.get(var, "")
    root = Path(xdg) if os.path.isabs(xdg) else Path.home() / default
    return root / "katra"


@contextmanager
def private_fd(
    path: Path | str, error: type[Exception], *, secret: bool = False
) -> Iterator[int]:
    """A read-only descriptor of ``path``, a file or a directory, that passes
    the permission rule.

    **The one permission rule** (ADR 0092). The check reads the open
    descriptor and not the path, so a file that replaces ``path`` after the
    open does not pass. It raises ``error``, which names the path and its
    mode, when:

    - the group or other users can write ``path``;
    - ``secret`` is set and other users can read ``path``. Group read stays
      allowed, for a Kubernetes ``fsGroup`` mount;
    - the owner is not the process user or root.

    An ``OSError`` from the open goes to the caller.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        status = os.fstat(fd)
        mode = stat.S_IMODE(status.st_mode)
        if mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise error(
                f"{path}: mode {mode:04o} lets the group or other users write it"
            )
        if secret and mode & stat.S_IROTH:
            raise error(f"{path}: mode {mode:04o} lets other users read it")
        if status.st_uid not in (os.geteuid(), 0):
            raise error(
                f"{path}: the owner, uid {status.st_uid}, is not the process"
                f" user (uid {os.geteuid()}) or root"
            )
        yield fd
    finally:
        os.close(fd)


def read_private(path: Path | str, error: type[Exception]) -> bytes:
    """The content of the file ``path``, which is no secret, read through
    :func:`private_fd`."""
    with private_fd(path, error) as fd:
        return _content(fd)


def _content(fd: int) -> bytes:
    """The content of the open file ``fd``. The descriptor stays open."""
    with open(fd, "rb", closefd=False) as file:
        return file.read()


def create_private(path: Path, data: bytes) -> None:
    """Make the new file ``path`` with ``data`` (ADR 0092), or raise
    :class:`FileExistsError` where ``path`` exists.

    The first write makes the directory with mode ``0700``, and the directory
    must then pass :func:`private_fd`. :func:`~katra.file_writes.create_file`
    makes the file with mode ``0600``, so a reader sees no file or all of
    ``data`` (ADR 0155).
    """
    with _private_directory(path.parent) as directory:
        create_file(directory, path.name, data)


@contextmanager
def _private_directory(path: Path) -> Iterator[int]:
    os.makedirs(path.parent, exist_ok=True)
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        make_directory(parent, path.name)
    finally:
        os.close(parent)
    with private_fd(path, SettingsFileError) as directory:
        yield directory


def value_refusal(value: str) -> str | None:
    """Why the value rule refuses ``value``, or ``None`` where it passes.

    **The one value rule of a Deployment Setting** (ADRs 0092, 0153), from the
    process environment or from a settings row. Each refused form gives the
    operator's launcher file a different value or a second entry. systemd
    ``EnvironmentFile=`` removes whitespace at the ends, reads ``\\`` as an
    escape and a line continuation, and reads a value that starts with a
    quote as quoted text that can span lines. A shell that sources the file
    expands ``$``. The reason names the rule and never repeats the value.
    """
    if len(value) > MAX_VALUE_CHARS:
        return f"is longer than {MAX_VALUE_CHARS:,} characters"
    if not value.isprintable():
        return "holds a character that is not printable"
    if value != value.strip():
        return "has whitespace at an end"
    if "\\" in value or "$" in value:
        return "holds a \\ or a $"
    if value.startswith(("'", '"')):
        return "starts with a quote"
    return None


def secret_refusal(value: str) -> str | None:
    """Why the secret rule refuses ``value``, or ``None`` where it passes.

    **The one secret rule.** A secret is not empty, is printable, has no
    whitespace at either end and has 4,096 characters or fewer. A space, a
    ``\\`` or a ``$`` inside it passes, because a database password can hold
    them. The reason names the rule and never repeats the value.
    """
    if not value:
        return "is empty"
    if len(value) > MAX_VALUE_CHARS:
        return f"is longer than {MAX_VALUE_CHARS:,} characters"
    if not value.isprintable():
        return "holds a character that is not printable"
    if value != value.strip():
        return "has whitespace at an end"
    return None


# A secret arrives in a file, never in an environment variable: a variable
# passes to every child process and shows in ``/proc/<pid>/environ``, and a
# file can have mode ``0400``. The variable holds the file's path.
SECRET_FILE_SUFFIX = "_FILE"


def refused_var(secret_var: str) -> str:
    """The variable that would hold the secret itself, which the service refuses.

    **The one reader of the file suffix of a key variable.** A variable
    without the suffix comes back unchanged.
    """
    return secret_var.removesuffix(SECRET_FILE_SUFFIX)


def refuse_bare_secret(
    env: Mapping[str, str], var: str, error: type[Exception]
) -> None:
    """Raise ``error`` where the environment holds the secret of ``var`` itself.

    **The one reader of that refusal.** :func:`read_secret_file` asks it, and a
    store asks it early for each key file that its mode may not read.
    """
    bare = refused_var(var)
    if bare != var and env.get(bare, "").strip():
        raise error(
            f"{var} names the file that holds the secret;"
            f" unset {bare}, which this service refuses"
        )


def stored_secret(env: Mapping[str, str], var: str) -> str | None:
    """The secret of ``var`` that ``env`` holds where it is a
    :class:`SettingsEnv`, or ``None``. :func:`read_secret_file` reads a
    stored secret through it, and the diagnostic page asks it whether a
    variable is set."""
    return env.stored_secret(var) if isinstance(env, SettingsEnv) else None


def read_secret_file(
    env: Mapping[str, str], var: str, error: type[Exception]
) -> bytes | None:
    """The content of the secret file that ``var`` names, or the secret of
    ``var`` that a :class:`SettingsEnv` holds, or ``None`` if neither gives
    one.

    **The one reader of a secret file.** Raises ``error`` when the environment
    holds the secret itself (:func:`refuse_bare_secret`), when the file cannot
    be read, or when it fails :func:`private_fd` for a secret file. The message
    names the variable or the file, and never the content (OWASP A09).
    :func:`read_secret` reads a secret text through it, the ``api_key``
    mode of the ``gcs`` object store reads its JSON key (ADR 0108), and the
    app's own TLS reads its key (ADR 0141).
    """
    refuse_bare_secret(env, var, error)
    path = env.get(var, "").strip()
    if not path:
        stored = stored_secret(env, var)
        return None if stored is None else stored.encode()
    try:
        with private_fd(path, error, secret=True) as fd:
            return _content(fd)
    except OSError as exc:
        raise error(
            f"{var} names a file this service cannot read ({type(exc).__name__})"
        ) from exc


def read_secret(env: Mapping[str, str], var: str, error: type[Exception]) -> str:
    """The secret in the file that ``var`` names, or ``""`` if ``var`` is unset.

    The secret is the content of the file without one final ``\\n``. Raises
    ``error`` where :func:`read_secret_file` does, when the content is not
    UTF-8, or when the secret fails :func:`secret_refusal`. The message names
    the variable or the file, and never the content (OWASP A09).
    """
    content = read_secret_file(env, var, error)
    if content is None:
        return ""
    try:
        value = content.decode("utf-8").removesuffix("\n")
    except UnicodeDecodeError as exc:
        raise error(
            f"{var} names a file this service cannot read ({type(exc).__name__})"
        ) from exc
    if refusal := secret_refusal(value):
        raise error(f"the secret in the file that {var} names {refusal}")
    return value
