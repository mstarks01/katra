"""Only the one check reads the owner of a target (ADR 0149), and each rule
of a role reads the Permissions of the role."""

from __future__ import annotations

import ast
from typing import get_args

import pytest

from evals.harness.paths import REPO_ROOT
from katra.account_model import ROLE_WITHOUT_MFA, Role
from katra.authorization import held
from tests.source_tree import PYTHON, parse, source_files

pytestmark = pytest.mark.lint


def _calls_owner_of(node: ast.AST) -> bool:
    match node:
        case ast.Call(func=ast.Attribute(attr="owner_of")):
            return True
    return False


def test_only_the_check_reads_the_owner_of_a_target():
    """``owner_of`` has one caller: the decision of
    :func:`katra.authorization.authorize`, which the stream check shares."""
    found = [
        (str(path.relative_to(REPO_ROOT)), function.name)
        for path in source_files(*PYTHON)
        for function in ast.walk(parse(path))
        if isinstance(function, ast.AsyncFunctionDef | ast.FunctionDef)
        and any(_calls_owner_of(node) for node in ast.walk(function))
    ]
    assert found == [("src/katra/authorization.py", "_decide")]


def test_a_login_that_fails_the_mfa_rule_holds_no_more_permissions():
    """:data:`~katra.account_model.ROLE_WITHOUT_MFA` answers for each role,
    and its role holds no permission that the account's role does not hold
    (ADR 0139)."""
    assert set(ROLE_WITHOUT_MFA) == set(get_args(Role))
    for role, without in ROLE_WITHOUT_MFA.items():
        assert held(without) <= held(role), role


def test_a_role_with_more_permissions_holds_each_permission_of_the_other():
    """The group mapping of an OIDC source gives the mapped role that holds
    the most permissions (``webapp.oidc_login.mapped_role``). That choice
    is sound only where the roles nest: each role holds each permission of
    a role with fewer (ADR 0137)."""
    for one in get_args(Role):
        for other in get_args(Role):
            if len(held(one)) >= len(held(other)):
                assert held(other) <= held(one), (one, other)


#: The calls that build a collection of their argument's items.
_COLLECTIONS = frozenset({"frozenset", "set", "tuple", "list"})


def _names(part: ast.expr) -> set[object]:
    """The constants that ``part`` is: the constant itself, or the items of a
    tuple, a list or a set literal, or of a call that builds one."""
    match part:
        case ast.Constant(value=value):
            return {value}
        case ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items):
            return set().union(*(_names(item) for item in items))
        case ast.Call(func=ast.Name(id=name), args=[argument]) if name in _COLLECTIONS:
            return _names(argument)
    return set()


def _tests_a_role(node: ast.AST) -> bool:
    """A compare, or a membership test, of a value with a role name, or a
    ``case`` of a role name."""
    roles = set(get_args(Role))
    match node:
        case ast.Compare(left=left, comparators=comparators):
            return any(_names(part) & roles for part in (left, *comparators))
        case ast.MatchValue(value=ast.Constant(value=value)):
            return value in roles
    return False


@pytest.mark.per_file
def test_no_rule_compares_a_role_with_its_name():
    """A rule about a role reads the Permissions of the role (``held``, or
    the ``roles`` of a ``PERMISSIONS`` row), or a table that answers for
    each role, so a new role needs only new rows (ADR 0149). A compare with
    a role name splits when a third role comes."""
    found = [
        (str(path.relative_to(REPO_ROOT)), node.lineno)
        for path in source_files(*PYTHON)
        for node in ast.walk(parse(path))
        if _tests_a_role(node)
    ]
    assert found == []


@pytest.mark.parametrize(
    "source",
    [
        'role == "administrator"',
        '"member" != role',
        'role in ("administrator", "owner")',
        'role not in ["member"]',
        'role in {"administrator"}',
        'role in frozenset({"administrator"})',
        'match role:\n    case "administrator":\n        pass',
        'match role:\n    case "owner" | "member":\n        pass',
    ],
    ids=[
        "equal",
        "not equal",
        "in a tuple",
        "not in a list",
        "in a set",
        "in a frozenset",
        "match case",
        "match alternative",
    ],
)
def test_the_lint_finds_each_form_of_a_role_test(source):
    """The lint finds a compare with a role name, a membership test in a
    tuple, a list, a set or a ``frozenset`` of role names, and a ``case`` of a
    role name."""
    assert any(_tests_a_role(node) for node in ast.walk(ast.parse(source)))


@pytest.mark.parametrize(
    "source",
    ['kind in ("person", "machine")', 'held("administrator")', 'x = ("member",)'],
    ids=["other names", "a call", "an assignment"],
)
def test_the_lint_leaves_a_value_that_tests_no_role(source):
    """A test of other names, and a role name that no compare or ``case``
    reads, are not a role test."""
    assert not any(_tests_a_role(node) for node in ast.walk(ast.parse(source)))
