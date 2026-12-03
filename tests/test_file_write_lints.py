"""ADR 0155: each write of a named file in the service goes through
:mod:`katra.file_writes`, so a reader never sees a part of a file."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping

import pytest

from tests.source_tree import PYTHON, REPO_ROOT, parse, source_files, without

pytestmark = pytest.mark.lint

#: The parts of :data:`~tests.source_tree.PYTHON` that the rule leaves out,
#: with the reason. The rule holds the service and its web app.
NOT_THE_SERVICE: dict[str, str] = dict.fromkeys(
    ("evals", "examples", ".github/scripts"),
    "a tool there writes a run artifact or a CI file that a new run makes"
    " again, and no service process reads it",
)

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

_WRITE_MODE = re.compile(r"[rwxabt+]*[wxa+][rwxabt+]*")


def _module(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id
    return None


def _mode(call: ast.Call, position: int) -> str | None:
    """The literal mode of an ``open`` call: the keyword, or the argument at
    ``position``."""
    found: ast.expr | None = next(
        (word.value for word in call.keywords if word.arg == "mode"), None
    )
    if found is None and len(call.args) > position:
        found = call.args[position]
    if isinstance(found, ast.Constant) and isinstance(found.value, str):
        return found.value
    return None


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
    """Each value that ``tree`` assigns to a plain name, in any scope."""
    names: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    names.setdefault(target.id, []).append(node.value)
    return names


def writes(call: ast.Call, names: Mapping[str, list[ast.expr]]) -> bool:
    """Whether ``call`` writes, renames, links or copies a file. ``names``
    holds the values that the module assigns (:func:`assigned`)."""
    func = call.func
    module = _module(func)
    if isinstance(func, ast.Name):
        mode = _mode(call, 1) if func.id == "open" else None
    elif not isinstance(func, ast.Attribute):
        return False
    elif module == "os" and func.attr == "open":
        return bool(_flag_names(call, names) & _WRITE_FLAGS)
    elif func.attr in _WRITES.get(module, frozenset()) | _WRITES[None]:
        return True
    elif func.attr in ("open", "fdopen"):
        mode = _mode(call, 1 if module in ("os", "io") else 0)
    else:
        mode = None
    return mode is not None and _WRITE_MODE.fullmatch(mode) is not None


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
    for path in without(source_files(*PYTHON), NOT_THE_SERVICE):
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative == WRITER:
            continue
        tree = parse(path)
        names = assigned(tree)
        for function, call in _calls(tree):
            if writes(call, names):
                found.setdefault((relative, function), []).append(call.lineno)
    return found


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
        "os.replace(a, b)",
        "os.link(a, b)",
        "shutil.copy(a, b)",
        "tempfile.NamedTemporaryFile()",
        "path.rename(other)",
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
        'text.replace("a", "b")',
    ],
)
def test_the_lint_passes_each_read(source):
    assert not _write_in(source)


def _write_in(source: str) -> bool:
    tree = ast.parse(source)
    names = assigned(tree)
    return any(writes(call, names) for _, call in _calls(tree))
