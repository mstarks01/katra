"""ADR 0155: each write of a named file in the service goes through
:mod:`katra.file_writes`, so a reader never sees a part of a file."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    NOT_THE_SERVICE,
    PYTHON,
    declared_subset,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: The one module that writes a named file.
WRITER = "src/katra/file_writes.py"

#: Each other function that may write a file, with the reason.
ALLOWED: dict[tuple[str, str], str] = {
    ("src/katra/network.py", "_unnamed"): (
        "the file has no name, so no other reader can open it"
    ),
    ("src/katra/sql_store.py", "_create_sqlite"): (
        "it makes an empty file with mode 0600, and SQLite writes its content"
        " under its own journal"
    ),
}

#: The calls that write, rename, link or copy a file, by the module that
#: owns them. ``None`` names a method of any object, such as a ``Path``.
_WRITES: dict[str | None, frozenset[str]] = {
    None: frozenset(
        {"write_text", "write_bytes", "touch", "rename", "symlink_to", "hardlink_to"}
    ),
    "os": frozenset(
        {"replace", "rename", "renames", "link", "symlink", "truncate", "mknod"}
    ),
    "shutil": frozenset({"copy", "copy2", "copyfile", "copytree", "move"}),
    "tempfile": frozenset(
        {"mkstemp", "NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile"}
    ),
}

_WRITE_FLAGS = frozenset({"O_CREAT", "O_WRONLY", "O_RDWR", "O_TRUNC", "O_APPEND"})

#: A mode that opens to write. ``tarfile`` adds a compression after a ``:`` or
#: a ``|``, such as ``w:gz``.
_WRITE_MODE = re.compile(r"[rwxabt+]*[wxa+][rwxabt+]*([:|]\w*)?")


def _module(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id
    return None


def _opens_to_write(
    call: ast.Call, positions: tuple[int, ...], *, path_first: bool
) -> bool:
    """Whether an ``open`` call can write, by its ``mode`` keyword or else by
    its arguments at ``positions``. A value that the lint cannot read counts
    as a write, except at position 0 where ``path_first`` says that the
    function takes the path there.
    """
    keyword = [word.value for word in call.keywords if word.arg == "mode"]
    if keyword:
        return _can_write(keyword[0], unread=True)
    return any(
        _can_write(call.args[n], unread=n > 0 or not path_first)
        for n in positions
        if n < len(call.args)
    )


def _can_write(mode: ast.expr, *, unread: bool) -> bool:
    """Whether the mode argument ``mode`` opens to write. A string that is no
    mode, such as a path or a URL, does not. ``unread`` answers for a value
    that is no literal."""
    if not isinstance(mode, ast.Constant):
        return unread
    return isinstance(mode.value, str) and _WRITE_MODE.fullmatch(mode.value) is not None


def _flag_names(call: ast.Call, names: Mapping[str, list[ast.expr]]) -> set[str]:
    """Each name in the flags of an ``os.open`` call. A name that the module
    assigns gives the names of each value it takes."""
    found: set[str] = set()
    todo = call.args[1:2] + [
        word.value for word in call.keywords if word.arg == "flags"
    ]
    while todo:
        for node in ast.walk(todo.pop()):
            if isinstance(node, ast.Attribute):
                found.add(node.attr)
            elif isinstance(node, ast.Name) and node.id not in found:
                found.add(node.id)
                todo.extend(names.get(node.id, []))
    return found


def assigned(tree: ast.AST) -> dict[str, list[ast.expr]]:
    """Each value that ``tree`` assigns to a plain name, in any scope. An
    augmented assignment such as ``flags |= os.O_CREAT`` counts only where it
    names a write flag: another value, such as ``os.O_CLOEXEC``, does not show
    that the name opens to read."""
    names: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    names.setdefault(target.id, []).append(node.value)
        elif (
            isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Name)
            and any(
                isinstance(part, ast.Attribute) and part.attr in _WRITE_FLAGS
                for part in ast.walk(node.value)
            )
        ):
            names.setdefault(node.target.id, []).append(node.value)
    return names


def imported(tree: ast.AST) -> set[str]:
    """Each name that ``tree`` binds to a module by ``import``."""
    return {
        (alias.asname or alias.name).partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }


def writes(
    call: ast.Call, names: Mapping[str, list[ast.expr]], modules: set[str]
) -> bool:
    """Whether ``call`` writes, renames, links or copies a file. ``names``
    holds the values that the module assigns (:func:`assigned`), and
    ``modules`` the names it imports (:func:`imported`). A module function
    such as ``gzip.open`` takes the path at position 0, and a method such as
    ``Path.open`` takes the mode there."""
    func = call.func
    module = _module(func)
    if isinstance(func, ast.Name):
        return func.id == "open" and _opens_to_write(call, (1,), path_first=True)
    if not isinstance(func, ast.Attribute):
        return False
    if module == "os" and func.attr == "open":
        flags = _flag_names(call, names)
        return bool(flags & _WRITE_FLAGS) or not any(
            flag.startswith("O_") for flag in flags
        )
    if func.attr in _WRITES.get(module, frozenset()) | _WRITES[None]:
        return True
    return func.attr in ("open", "fdopen") and _opens_to_write(
        call, (0, 1), path_first=module in modules
    )


def _calls(tree: ast.AST, function: str = "") -> Iterator[tuple[str, ast.Call]]:
    """Each call in ``tree``, with the name of the function that holds it."""
    for node in ast.iter_child_nodes(tree):
        inner = function
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            inner = node.name
        if isinstance(node, ast.Call):
            yield function, node
        yield from _calls(node, inner)


def _found() -> dict[tuple[str, str], list[int]]:
    found: dict[tuple[str, str], list[int]] = {}
    for path in declared_subset(source_files(*PYTHON), NOT_THE_SERVICE):
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative == WRITER:
            continue
        tree = parse(path)
        names = assigned(tree)
        modules = imported(tree)
        for function, call in _calls(tree):
            if writes(call, names, modules):
                found.setdefault((relative, function), []).append(call.lineno)
    return found


@pytest.mark.per_file
def test_each_write_of_a_named_file_goes_through_the_one_writer():
    """A file that a reader can open while its writer fills it gives a part of
    the file, and a stop leaves the part. Use
    :func:`katra.file_writes.create_file` or
    :func:`katra.file_writes.replace_file`."""
    outside = {
        f"{path}:{line} ({function or 'module'})"
        for (path, function), lines in _found().items()
        if (path, function) not in ALLOWED
        for line in lines
    }
    assert not outside


def test_each_allowed_function_still_writes():
    assert set(ALLOWED) <= set(_found())


@pytest.mark.parametrize(
    "source",
    [
        'path.write_text("x")',
        'path.write_bytes(b"x")',
        'open(path, "w")',
        'open(path, mode="ab")',
        'path.open("r+")',
        'os.fdopen(fd, "wb")',
        "os.open(path, os.O_WRONLY | os.O_CREAT)",
        "flags = os.O_WRONLY | os.O_EXCL\nos.open(path, flags)",
        "def make(path, flags):\n    os.open(path, flags)",
        "open(path, mode)",
        "open(path, mode=mode)",
        'import gzip\ngzip.open(path, "wb")',
        "path.open(mode)",
        'import tarfile\ntarfile.open(path, "w")',
        "path.open(mode=mode)",
        "os.replace(a, b)",
        "os.link(a, b)",
        "shutil.copy(a, b)",
        "tempfile.NamedTemporaryFile()",
        "path.rename(other)",
        'import tarfile\ntarfile.open(path, "w:gz")',
        'import tarfile\ntarfile.open(path, mode="w|gz")',
        'import tarfile\ntarfile.open(path, "x:xz")',
        "flags = os.O_RDONLY\nflags |= os.O_CREAT\nos.open(path, flags)",
        "def make(path, flags):\n    flags |= os.O_CLOEXEC\n    os.open(path, flags)",
        "flags = 0o1101\nflags |= os.O_CLOEXEC\nos.open(path, flags)",
    ],
)
def test_the_lint_finds_each_kind_of_write(source):
    assert _write_in(source)


@pytest.mark.parametrize(
    "source",
    [
        "open(path)",
        'open(path, "rb")',
        'path.open("r")',
        "os.open(path, os.O_RDONLY | os.O_NOFOLLOW)",
        "flags = os.O_RDONLY\nos.open(path, flags)",
        'webbrowser.open("https://example.com/")',
        "import webbrowser\nwebbrowser.open(url, 2)",
        'import gzip\ngzip.open(path, "rb")',
        "import gzip\ngzip.open(path)",
        'text.replace("a", "b")',
        'import tarfile\ntarfile.open(path, "r:gz")',
        'import tarfile\ntarfile.open(path, "r|*")',
        'import tarfile\ntarfile.open(path, mode="r:xz")',
        "flags = os.O_RDONLY\nflags |= os.O_CLOEXEC\nos.open(path, flags)",
    ],
)
def test_the_lint_passes_each_read(source):
    assert not _write_in(source)


def _write_in(source: str) -> bool:
    tree = ast.parse(source)
    names = assigned(tree)
    modules = imported(tree)
    return any(writes(call, names, modules) for _, call in _calls(tree))
