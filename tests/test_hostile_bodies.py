"""The work that one request body can cause, by count and not by time.

A body of many small values costs a parse, and a body model makes one error for
each value and each key that it refuses. So each route refuses a body over a
bound of :mod:`katra.json_shape` before a model reads it. Each list of a body
model has a bound that stops the model before it reads the items, and a list
inside another list stops at its first error.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import re
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, get_args, get_origin

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import BaseModel, TypeAdapter, ValidationError
from typing_extensions import TypeAliasType

import webapp
from katra import answer_bodies, api
from katra.account_model import MAX_GROUP_ROLES
from katra.authorization import WRITE_METHODS
from katra.json_shape import (
    MAX_BODY_KEYS,
    MAX_JSON_PARTS,
    MAX_OBJECT_KEYS,
    TOO_MANY_KEYS,
    excess,
)
from katra.sources import SourceLimits
from tests.factories import in_thread, memory_store, seed_login
from tests.test_api import auth, make_client
from tests.test_webapp import SAME_ORIGIN, startup_for, tiers  # noqa: F401
from webapp import login, runs
from webapp.login import SESSION_COOKIE
from webapp.main import create_app
from webapp.settings_page import SETTINGS
from webapp.workspace import Workspace

#: The modules of the two loopback apps of the eval tools, which one person
#: runs on their own machine.
LOOPBACK = {"offline_sitting", "review", "sitting", "sitting_base", "__main__"}


def own_models(module: Any) -> Iterator[type[BaseModel]]:
    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, BaseModel)
            and value.__module__ == module.__name__
        ):
            yield value


def body_types() -> dict[str, Any]:
    """Each type that reads a request body, by name: every model of a module of
    the web app and of :mod:`katra.answer_bodies`, the one list that a route
    reads by itself, and the body of each ``/v1`` route."""
    modules = [
        importlib.import_module(f"webapp.{found.name}")
        for found in pkgutil.iter_modules(webapp.__path__)
        if found.name not in LOOPBACK
    ]
    types: dict[str, Any] = {
        model.__name__: model
        for module in (*modules, answer_bodies)
        for model in own_models(module)
    }
    types["control_scopes"] = runs._CONTROL_SCOPES._type
    client, _ = make_client()
    assert isinstance(client.app, FastAPI)
    for route in client.app.routes:
        if isinstance(route, APIRoute) and route.body_field is not None:
            model: Any = route.body_field.field_info.annotation
            types[model.__name__] = model
    return types


BODY_TYPES = body_types()


def open_lists(
    kind: Any, place: str, bounds: tuple = (), above: tuple = (), inner: bool = False
) -> Iterator[str]:
    """The place of each list under ``kind`` that states no ``max_length``, and
    of each list ``inner`` to another list that does not stop at its first
    error: the errors of two lists multiply. An object needs neither, because
    :data:`MAX_OBJECT_KEYS` and :data:`MAX_BODY_KEYS` bound its keys."""
    origin, parts = get_origin(kind), get_args(kind)
    if origin is Annotated:
        yield from open_lists(parts[0], place, (*bounds, *parts[1:]), above, inner)
    elif isinstance(kind, TypeAliasType):
        yield from open_lists(kind.__value__, place, bounds, above, inner)
    elif isinstance(kind, type) and issubclass(kind, BaseModel):
        if kind not in above:
            for name, field in kind.model_fields.items():
                yield from open_lists(
                    field.annotation,
                    f"{place}.{name}",
                    tuple(field.metadata),
                    (*above, kind),
                    inner,
                )
    else:
        fixed = origin is tuple and Ellipsis not in parts
        many = origin in (list, set, frozenset, tuple) and not fixed
        if many and not _states(bounds, "max_length"):
            yield f"{place} has no bound"
        if many and inner and not _states(bounds, "fail_fast"):
            yield f"{place} is inside a list and does not fail fast"
        for part in parts:
            # A union hands its own bounds on; the items of a list start anew.
            keeps = () if many or fixed or origin is dict else bounds
            yield from open_lists(part, place, keeps, above, inner or many)


def _states(bounds: Iterable[Any], name: str) -> bool:
    return any(
        getattr(bound, name, None) or _states(getattr(bound, "metadata", ()), name)
        for bound in bounds
    )


def test_each_list_of_a_body_states_a_bound():
    found = [
        place for name, kind in BODY_TYPES.items() for place in open_lists(kind, name)
    ]
    assert len(BODY_TYPES) > 30
    assert found == []


@pytest.mark.parametrize("name", BODY_TYPES)
def test_a_long_list_makes_no_error_for_each_item(name):
    """The bound of a list stops the model before it reads the items."""
    kind = BODY_TYPES[name]
    adapter = TypeAdapter(kind)
    fields = getattr(kind, "model_fields", None)
    items = [0] * 10_000
    bodies = [items] if fields is None else [{field: items} for field in fields]
    for body in bodies:
        try:
            adapter.validate_python(body)
        except ValidationError as refused:
            assert refused.error_count() <= len(fields or ()) + 1, body.keys()


def test_the_errors_of_a_nested_body_stay_near_the_count_of_its_keys():
    """Many items, each with many keys that no model takes, inside the bounds."""
    wide = {f"k{number}": 0 for number in range(MAX_OBJECT_KEYS - 1)}
    most = MAX_BODY_KEYS // len(wide)
    over = {"renames": [wide] * (most + 1), "facts": []}
    assert excess(json.dumps(over).encode()) == TOO_MANY_KEYS

    admitted = {"renames": [wide] * (most - 1), "facts": []}
    assert excess(json.dumps(admitted).encode()) is None
    with pytest.raises(ValidationError) as refused:
        answer_bodies.AnswersSubmission.model_validate(admitted)
    assert refused.value.error_count() < 1.1 * MAX_BODY_KEYS


def test_a_list_inside_a_list_makes_one_error():
    scopes = [{"control": "x", "ticked": [0] * 190}] * 1000
    with pytest.raises(ValidationError) as refused:
        runs._CONTROL_SCOPES.validate_python(scopes)
    # One for the control and one for the first ticked element, in each scope.
    assert refused.value.error_count() == 2 * len(scopes)


def test_the_widest_honest_object_is_admitted():
    assert max(len(SETTINGS), MAX_GROUP_ROLES) <= MAX_OBJECT_KEYS


@pytest.fixture
def long_parses(monkeypatch) -> list[int]:
    """The length of each long text that ``json.loads`` gets."""
    lengths: list[int] = []
    parse = json.loads

    def kept(text, **options):
        if len(text) > MAX_JSON_PARTS:
            lengths.append(len(text))
        return parse(text, **options)

    monkeypatch.setattr(json, "loads", kept)
    return lengths


MANY_PARTS = b"[" + b",".join([b"0"] * (MAX_JSON_PARTS + 1)) + b"]"
JSON = {"Content-Type": "application/json"}


def writes(table) -> list[tuple[str, str]]:
    return [route for route in table if route[0] in WRITE_METHODS]


def test_no_web_route_parses_a_body_of_too_many_parts(tiers, long_parses):  # noqa: F811
    """Each write of the route table, as an administrator with a new login."""
    from fastapi.testclient import TestClient

    store = memory_store()
    app = create_app(startup_for(tiers), Workspace(store=store))
    statuses = {}
    with TestClient(app, base_url="https://localhost:8000") as client:
        for method, path in writes(login.ROUTES):
            # The ID is also the user handle of the passkey, which is hex.
            session = in_thread(seed_login(store, "ab12"))
            client.cookies.set(SESSION_COOKIE, session)
            answer = client.request(
                method,
                re.sub(r"\{\w+\}", "x", path),
                content=MANY_PARTS,
                headers=SAME_ORIGIN | JSON,
                follow_redirects=False,
            )
            statuses[method, path] = answer.status_code
    assert {401, 500}.isdisjoint(statuses.values()), statuses
    assert statuses["POST", "/analyze"] == 413
    assert statuses["POST", "/workspace/controls"] == 413
    assert long_parses == []


def test_no_v1_route_parses_a_body_of_too_many_parts(long_parses):
    client, _ = make_client(limits=SourceLimits(max_total_bytes=10**6, max_sources=3))
    for method, path in writes(api.ROUTES):
        answer = client.request(
            method,
            path.replace("{job_id}", "job-x"),
            content=MANY_PARTS,
            headers=auth() | JSON,
        )
        assert answer.status_code == (413 if method == "POST" else 404), path
    assert long_parses == []


@pytest.mark.parametrize("path", ["/v1/jobs", "/v1/account/link"])
def test_a_v1_body_of_too_many_keys_reaches_no_model(path):
    client, _ = make_client(limits=SourceLimits(max_total_bytes=10**6, max_sources=3))
    wide = {f"k{number}": 0 for number in range(MAX_OBJECT_KEYS + 1)}
    answer = client.post(path, json=wide, headers=auth())
    assert answer.status_code == 413
    assert f"more than {MAX_OBJECT_KEYS} keys" in answer.json()["detail"]
