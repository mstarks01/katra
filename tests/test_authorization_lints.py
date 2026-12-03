"""Only the one check reads the owner of a target (ADR 0149), and each rule
of a role reads the Permissions of the role."""

from __future__ import annotations

import ast
from typing import get_args

import pytest

from katra.account_model import ROLE_WITHOUT_MFA, Role
from katra.authorization import held
from tests.source_tree import PYTHON, REPO_ROOT, parse, source_files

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
