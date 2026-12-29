"""Each limit that accounts share has a test or a reason.

:data:`SHARED` holds each limiter, lock and pool of threads of the process that
more than one request can wait for. A row names the test that shows that a
second account does not wait for the first one, or the reason that no test is
needed. A new limit fails here until it has a row.

A default pool of threads has one row for all its callers, so a new caller with
long work passes: give such work a limiter of its own. The scan does not read
the pool of database connections, which SQLAlchemy keeps.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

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

#: The calls that make a limit.
MAKERS = {
    "CapacityLimiter",
    "Semaphore",
    "BoundedSemaphore",
    "Lock",
    "RLock",
    "Condition",
    "ThreadPoolExecutor",
    "ProcessPoolExecutor",
    "OwnerSlots",
}

#: The calls that wait for a default pool of threads, by the pool.
DEFAULT_POOLS = {
    "asyncio.to_thread": "the default pool of asyncio",
    "anyio.to_thread.run_sync": "the default pool of anyio",
}

_DIAGRAMS = "tests/test_execution.py::TestSourceRendering::test_the_reads_of_one_owner_hold_one_token_together"
_BUILDS = "tests/test_shared_limits.py::test_the_builds_of_one_account_leave_a_thread"
_DECODES = "tests/test_shared_limits.py::test_the_decodes_of_one_account_leave_a_thread"

#: Each limit, by its file and the name or the function that holds it, against
#: its test or its reason.
SHARED: dict[str, str] = {
    "src/katra/execution.py:_DIAGRAM_READS": _DIAGRAMS,
    "src/katra/execution.py:_OWNER_DIAGRAM_READS": _DIAGRAMS,
    "src/katra/job_answers.py:_ALL_BUILDS": _BUILDS,
    "src/katra/job_answers.py:_OWNER_BUILDS": _BUILDS,
    "src/katra/image_reading.py:_decoder_pool": _DECODES,
    "src/katra/reading_lifecycle.py:take": _DECODES,
    "src/katra/graph.py:_NODE_THREADS": (
        "A running job waits for one node body at a time, so an account holds at"
        " most as many of the 8 threads as it has running jobs. The shipped"
        " limit is 3 (`max_active_jobs`), and an administrator who raises it to"
        " 8 or more for an account lets the account hold each thread. Each job"
        " counts against the job and token budgets of the account."
    ),
    "the default pool of anyio": (
        "Its 40 threads run work on one request: the check of a token, the shape"
        " and the parse of a body, the removal of emoji, the base64 of an image"
        " and the split of prose sources. The limits of the body bound each one."
        " Only the check of a token waits for another service, for the signing"
        " keys, which a cooldown bounds."
    ),
    "the default pool of asyncio": (
        "Its threads read and write one object, call an identity source or a"
        " vendor that an administrator chose, or do one bounded piece of local"
        " work, such as the build of the settings. A thread is held for long"
        " only where a service is slow for every account. The rate limit of an"
        " address bounds the logins that an unknown person starts."
    ),
    "src/katra/batch_calls.py:job_places": "It belongs to one job.",
    "src/katra/owner_slots.py:of": "It belongs to one account.",
    "src/katra/execution.py:read": "It belongs to one call.",
    "src/katra/binding.py:_check_image_request": "It belongs to one load.",
    "src/katra/store_backends.py:_memory_store": "It belongs to one start.",
    "src/katra/sql_store.py:refreshing": (
        "Each new connection of the database needs the one login token that it"
        " guards, for every account. A refresh runs about once in an hour. While"
        " the metadata server does not answer, no account can open a new"
        " connection, and the connect timeout bounds each wait."
    ),
    "src/katra/brand.py:_ICON_LOCK": (
        "It guards the default icon, which the process renders one time."
    ),
    "webapp/audit_page.py:checking": (
        "Only an administrator checks the chain. A second check does not wait:"
        " it gets a 409."
    ),
}


def _dotted(node: ast.expr) -> str:
    match node:
        case ast.Name(id=name):
            return name
        case ast.Attribute(value=value, attr=name):
            return f"{_dotted(value)}.{name}"
    return ""


def limits_of(tree: ast.Module, path: str) -> Iterator[str]:
    """The key in :data:`SHARED` of each limit that ``tree`` makes or waits
    for: the name that it is assigned to, or else its function."""

    def walk(node: ast.AST, holder: str) -> Iterator[str]:
        for child in ast.iter_child_nodes(node):
            inner = holder
            match child:
                case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                    inner = name
                case ast.Assign(targets=[ast.Name(id=name)], value=ast.Call()):
                    inner = name
                case ast.Call(func=func, keywords=keywords):
                    called = _dotted(func)
                    own = any(keyword.arg == "limiter" for keyword in keywords)
                    if called.rpartition(".")[2] in MAKERS:
                        yield f"{path}:{holder}"
                    elif called in DEFAULT_POOLS and not own:
                        yield DEFAULT_POOLS[called]
            yield from walk(child, inner)

    yield from walk(tree, "")


def test_each_limit_of_the_process_has_a_test_or_a_reason():
    found = {
        limit
        for path in declared_subset(source_files(*PYTHON), NOT_THE_SERVICE)
        for limit in limits_of(parse(path), path.relative_to(REPO_ROOT).as_posix())
    }
    assert found == set(SHARED)


def test_each_named_test_exists():
    for named in set(SHARED.values()):
        if named.startswith("tests/"):
            path, *_, test = named.split("::")
            assert f"def {test}(" in (REPO_ROOT / path).read_text("utf-8"), named


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("LOCK = asyncio.Lock()", {"m.py:LOCK"}),
        ("def f():\n    return CapacityLimiter(2)", {"m.py:f"}),
        (
            "async def f():\n    await asyncio.to_thread(g)",
            {"the default pool of asyncio"},
        ),
        ("async def f():\n    await anyio.to_thread.run_sync(g, limiter=L)", set()),
        ("async def f(c):\n    await c.run_sync(g)", set()),
    ],
)
def test_the_scan_reads_each_shape_of_a_limit(source, found):
    assert set(limits_of(ast.parse(source), "m.py")) == found
