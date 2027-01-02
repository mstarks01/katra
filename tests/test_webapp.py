"""The first-run web app's offline lane.

Everything here runs credential-free against a stub runner. That is deliberate
and it is the point #28 closes on: the app's whole failure surface — the
diagnostic page, the CSRF check, the run gate, and the escape at the injection
point — is decidable without a model, so it is exercised on every pull request
that changes more than research records, rather than only when someone has Vertex
configured.

The escape test is the load-bearing one. #29 made the injection point the entire
trust boundary: the template renders the submitter's own prose, so anything that
can close the ``<script>`` block turns the route's payoff page into stored XSS.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient
from pydantic import create_model

from evals.harness.paths import REPO_ROOT
from katra import FrameworkName, PipelineCompleted, Source, SourceLimits
from katra.answer_shares import SharedAnswer
from katra.answer_state import ANSWER_LIMITS, AlreadyResumed
from katra.api import (
    JOB_REFUSAL_STATUS,
    max_body_bytes,
    max_control_body_bytes,
)
from katra.brand import DEFAULT_BRAND, DEFAULT_NAME
from katra.budgets import BudgetPolicy
from katra.claims import UNKNOWN_KEY_FIELDS
from katra.controls import ControlLimits
from katra.deployment import Deployment
from katra.fact_answers import (
    FactAnswer,
    kept_after,
    key_ref,
    merged_facts,
    without_part,
)
from katra.frameworks import FrameworkPackageError, option_choices
from katra.job_answers import OWNER_FILE_GONE
from katra.jobs import (
    JOB_ID_PATTERN,
    JobRecord,
    RefusalOutcome,
)
from katra.owner_files import (
    CONTROL_CHARACTER,
    NO_TEXT,
    NOT_PLAIN_TEXT,
    NOT_UTF_8,
    FileFormat,
    OwnerFile,
    name_in_use,
    over_limit,
    too_large,
)
from katra.question_kinds import QUESTION_KINDS
from katra.sources import ANSWERS_LABEL, FORMATS
from katra.vendors import ProviderAuthError
from tests.factories import (
    A_FACT_ANSWER,
    ALONE,
    TEST_TIER_ENV,
    WEB_OWNER,
    GatedRunner,
    LookupSpy,
    StubPipelineRunner,
    admit,
    assert_each_route_checks_the_job_id,
    assert_job_ids_read_as_missing,
    held_image,
    kept_reading,
    memory_store,
    reading_row,
    reading_source,
    report_state,
    sample_selection,
    secret_env,
    seed_account,
)
from webapp.accounts_page import MAX_ACCOUNTS_BODY_BYTES
from webapp.cell import LoadedTiers, Settings, Startup, images_off
from webapp.files_page import FilesLimits, file_refusals
from webapp.identity_sources import MAX_SOURCE_BODY_BYTES
from webapp.image_files import IMAGE_BODY_LIMIT, UPLOAD_ITEMS
from webapp.login import MAX_LOGIN_BODY_BYTES, ROUTES
from webapp.main import create_app
from webapp.oidc_login import MAX_START_BODY_BYTES
from webapp.report_page import render_report
from webapp.settings_save import MAX_SAVE_BYTES, MAX_SETTINGS_SAVE_BYTES
from webapp.uploads import PAGE_SOURCE_LABELS, FileRefusal
from webapp.workspace import Workspace

SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}

#: The app accepts only the host of its Public Origin, ``localhost`` by
#: default, so the client has to wear it. ``testserver``, the TestClient
#: default, is the shape a DNS-rebound request arrives in.
LOOPBACK = "http://localhost:8000"

# The payload that breaks a naive injection: it closes the JSON block and the
# rest of the page parses as HTML.
BREAKOUT = "</script><img src=x onerror=alert(1)>"


@pytest.fixture
def tiers():
    """The tiers and the sampling of the shipped config under the test
    selection; needs no credentials."""
    return LoadedTiers.of(Deployment.from_env(env=TEST_TIER_ENV))


# What the offline lane's install "carries", and so what its picker offers and
# its allow list admits. Both packages, because one of them declares a required
# option and the other declares none — which is the whole of what the picker
# has to tell apart.
CARRIED: tuple[FrameworkName, ...] = ("stride", "asvs")

# The complete option set for each carried package, for a test that needs a
# submission to be accepted rather than to be about the options. Keyed by
# framework and not branched on: a package added to CARRIED without an entry
# here raises rather than quietly submitting without its options.
COMPLETE_OPTIONS: dict[FrameworkName, dict] = {"stride": {}, "asvs": {"level": 2}}


#: The cell of a service whose model reads no image.
MODEL_OFF = images_off(needs=(), decoder_built=True, model_reads=False)


def stub_settings(runner=None, catalog: bool = False, images=MODEL_OFF) -> Settings:
    """The deployment's settings over a stub runner, as ``build_startup`` reads
    them off a real one.

    The runner serves every selection, so the whole selection path —
    allow list, options validation, one report block per picked framework —
    runs with no model and no cost. The selection's own resolver is what
    refuses a missing option, so that refusal is exercised here rather than
    mocked out.
    """
    runner = StubPipelineRunner() if runner is None else runner
    return Settings(
        runner_for=lambda selection, entry: runner,
        limits=WEBAPP_LIMITS,
        budget=WEBAPP_BUDGET,
        ceiling=1,
        places=WEBAPP_PLACES,
        deadline_seconds=TEST_DEADLINE,
        wave_seconds=0.0,
        carries_catalog=catalog,
        max_owner_files=WEBAPP_MAX_OWNER_FILES,
        control_limits=WEBAPP_CONTROL_LIMITS,
        images=images,
    )


def startup_for(tiers, runner=None, catalog: bool = False) -> Startup:
    return Startup(
        settings=stub_settings(runner, catalog),
        carried_frameworks=CARRIED,
        loaded=tiers,
        error=None,
    )


@pytest.fixture
def client(tiers):
    """The app wired to a stub runner — no models, no credentials, no cost."""
    return TestClient(create_app(startup_for(tiers)), base_url=LOOPBACK)


@pytest.fixture
def broken_client(tiers):
    """The app as it comes up when the vendor's credentials are missing."""
    startup = Startup(
        settings=None,
        carried_frameworks=(),
        loaded=tiers,
        error=ProviderAuthError(
            "vendor 'vertex' needs KATRA_VERTEX_PROJECT; it is unset or empty"
        ),
    )
    return TestClient(create_app(startup), base_url=LOOPBACK)


# The demo app has one textarea, so it posts one description-kind source. Its
# label is the app's, not the user's: the form asks for text, not a citation key.
WEBAPP_LIMITS = SourceLimits(max_total_bytes=100 * 1024, max_sources=10)
WEBAPP_MAX_OWNER_FILES = 3
#: The install limit on running jobs in the webapp tests.
WEBAPP_PLACES = 10
#: The bounds on the operator's Controls in the webapp tests.
WEBAPP_CONTROL_LIMITS = ControlLimits(max_controls=50)

# The local operator's own spend: no test here is about a window, and the
# descriptions some tests send are a hundred kilobytes.
WEBAPP_BUDGET = BudgetPolicy(
    window_seconds=3600,
    max_jobs_per_window=10_000,
    max_tokens_per_window=10**9,
    global_max_tokens_per_window=10**9,
)

# Ample: no test here is exercising the deadline, and a tight one would make
# an unrelated slow run flake. The bound itself is covered in test_engine.py.
TEST_DEADLINE = 30.0


def posted(text: str, frameworks: Sequence[FrameworkName] = CARRIED) -> dict:
    """The body the app's own page sends: the textarea, and the ticked boxes.

    Every carried framework by default, which is the state the form ships in.
    Each one carries the complete options for its package, so a body from here
    is one the allow list and the options models both accept.
    """
    return {
        "sources": [
            {"kind": "description", "label": "Pasted description", "text": text}
        ],
        "frameworks": [
            {"name": name, "options": COMPLETE_OPTIONS[name]} for name in frameworks
        ],
    }


def run_to_completion(client, text: str = "A web app talks to a database.") -> str:
    """Submit, drain the event stream, and return the finished run's id."""
    started = client.post("/analyze", json=posted(text), headers=SAME_ORIGIN)
    assert started.status_code == 200, started.text
    run_id = started.json()["run"]
    # Draining the stream is what lets the background task make progress.
    events = client.get(f"/events/{run_id}").text
    assert '"status":"completed"' in events, events
    return run_id


def test_the_form_page_omits_run_configuration():
    page = (REPO_ROOT / "webapp/workspace.html").read_text()
    assert "Run configuration" not in page
    assert 'class="configuration"' not in page


def test_the_transcript_input_carries_the_deployment_s_byte_limit(client):
    """The page refuses an oversize file with the bound ``/analyze`` holds."""
    limit = WEBAPP_LIMITS.max_total_bytes
    assert f'data-max-bytes="{limit}"' in client.get("/").text


def _island(page: str, name: str) -> Any:
    """The JSON value of the island ``name`` that a page carries."""
    (sent,) = re.findall(
        rf'<script type="application/json" id="{name}"[^>]*>(.*?)</script>',
        page,
        re.DOTALL,
    )
    return json.loads(sent)


def test_the_form_page_reads_the_service_s_element_type_nouns(client):
    """The form page names an element type with the words the server sends."""
    from katra.system_model import ELEMENT_TYPE_NOUNS

    page = client.get("/").text
    assert _island(page, "element_type_nouns") == dict(ELEMENT_TYPE_NOUNS)
    assert re.search(
        r'const TYPE_NOUNS = JSON\.parse\(document\.getElementById\("element_type_nouns"\)',
        page_javascript("first_run.js"),
    )


def test_the_form_page_reads_its_word_tables_from_the_service(client):
    """The form page carries each table of ``FORM_WORDS`` and the facet
    answers, and its scripts read them from the islands."""
    from katra.assertions import FACET_ANSWERS
    from webapp.page_words import FORM_WORDS, island_tables

    page = client.get("/").text
    assert _island(page, "form_words") == island_tables(FORM_WORDS)
    assert _island(page, "facet_answers") == list(FACET_ANSWERS)
    scripts = page_javascript("workspace.js") + page_javascript("first_run.js")
    assert not [name for name in FORM_WORDS if f".{name}" not in scripts]
    assert 'getElementById("facet_answers")' in page_javascript("answer_editor.js")


#: The format and the ``accept`` list of each upload item of a page.
_UPLOAD_ITEM = re.compile(r'data-format="([^"]+)" data-accept="([^"]+)"')


def upload_items(page: str) -> dict[str, str]:
    """The ``accept`` list of each upload item of ``page``, by format."""
    return dict(_UPLOAD_ITEM.findall(page))


def test_the_page_reads_the_format_table_the_server_renders(client):
    """The form page gets the format table and the ``accept`` list of each
    upload item from :data:`FORMATS`, and no page file holds a copy of an
    extension (ADR 0120)."""
    page = client.get("/").text
    rendered = re.search(r'id="source_formats"[^>]*>(.*?)</script>', page, re.DOTALL)
    extensions = [ext for row in FORMATS.values() for ext in row.extensions]

    assert json.loads(rendered.group(1)) == {
        name: {
            **asdict(row),
            "extensions": list(row.extensions),
            "kinds": list(row.kinds),
        }
        for name, row in FORMATS.items()
    }
    for listed in (page, client.get("/files").text):
        assert upload_items(listed) == {
            name: ",".join(row.extensions) for name, row in FORMATS.items()
        }
    for name in (
        "workspace.html",
        "files.html",
        "static/first_run.js",
        "static/files.js",
    ):
        held = (REPO_ROOT / "webapp" / name).read_text()
        assert not [ext for ext in extensions if ext in held], name


def test_each_file_format_has_an_upload_item():
    """The upload menu names each format of an Owner File."""
    assert set(UPLOAD_ITEMS) == set(get_args(FileFormat))


def test_no_form_control_can_influence_which_model_runs(client, tiers):
    """The picker chooses what is analysed; nothing chooses what analyses it.

    Model identity stays config-only (A01, LLM10), so no form control can
    carry a tier, vendor or model name.
    """
    controls = re.findall(r"<(?:input|select|textarea)\b[^>]*>", client.get("/").text)
    named = {tier for tier in tiers.config.tiers}
    named |= {selection.vendor for selection in tiers.config.tiers.values()}
    named |= {selection.model for selection in tiers.config.tiers.values()}

    assert controls, "the form page should carry controls"
    for control in controls:
        assert not any(name in control for name in named), control


def test_the_only_controls_are_the_picker_and_the_description(client):
    """One textarea, a checkbox per carried framework and the question toggle,
    one select per option, and the earlier analysis whose answers to reuse.
    The analyses list adds its select-all checkbox and its two filters."""
    page = client.get("/").text

    assert page.count("<textarea") == 1
    assert page.count('type="checkbox"') == len(CARRIED) + 2
    assert 'id="ask"' in page
    assert 'id="select-shown"' in page
    # ASVS declares a level and STRIDE declares nothing, so one option select.
    assert page.count("<select") == 4
    assert 'id="analysis-status"' in page
    assert 'id="analysis-framework"' in page
    assert 'data-option="level"' in page
    assert 'id="answers-from"' in page


def _reusing(tiers):
    """A client, and a finished run of its own that holds one answer."""
    from katra.answer_sets import AnswerSet

    startup = startup_for(tiers)
    workspace = Workspace(store=memory_store())
    reusing = TestClient(create_app(startup, workspace), base_url=LOOPBACK)
    earlier = run_to_completion(reusing)
    record = asyncio.run(workspace.store.get(earlier))
    answer = FactAnswer(
        key=("store:orders-db", "encryption_at_rest", "", "", "", ""), value="AES"
    )
    asyncio.run(
        workspace.store.save(
            record.model_copy(update={"answers": AnswerSet(facts=(answer,))})
        )
    )
    return reusing, workspace, earlier, answer


def test_a_new_run_carries_the_answers_of_the_run_it_names(tiers):
    client, workspace, earlier, answer = _reusing(tiers)
    body = posted("A web app.") | {"questions": True, "answers_from": earlier}

    started = client.post("/analyze", json=body, headers=SAME_ORIGIN)

    assert started.status_code == 200, started.text
    record = asyncio.run(workspace.store.get(started.json()["run"]))
    assert record.carried.facts == (answer,)


def test_a_run_that_names_an_earlier_run_is_refused_what_it_cannot_read(tiers):
    client, _, earlier, _ = _reusing(tiers)
    off = posted("A web app.") | {"answers_from": earlier}
    missing = posted("A web app.") | {"questions": True, "answers_from": "job-x"}
    shaped = posted("A web app.") | {"questions": True, "answers_from": 7}

    assert client.post("/analyze", json=off, headers=SAME_ORIGIN).status_code == 400
    assert client.post("/analyze", json=missing, headers=SAME_ORIGIN).status_code == 404
    assert client.post("/analyze", json=shaped, headers=SAME_ORIGIN).status_code == 400


def test_load_example_serves_the_same_file_the_examples_run(client):
    from webapp.analysis_form import SAMPLE

    response = client.get("/example")
    assert response.status_code == 200
    assert response.text == SAMPLE.read_text(encoding="utf-8")


def test_analyze_refuses_a_request_that_is_not_same_origin(client):
    """CSRF: any page you visit could otherwise spend your vendor budget."""
    for headers in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "none"}):
        response = client.post("/analyze", json=posted("x"), headers=headers)
        assert response.status_code == 403, headers


def test_every_write_route_refuses_a_request_that_is_not_same_origin(client):
    """Each POST, PUT and DELETE route asks the one gate before it reads the
    body, so a new write route without it fails here."""
    writes = [
        (
            method,
            route.path.replace("{run_id}", "job-missing")
            .replace("{file_id}", "file-" + "0" * 32)
            .replace("{control_id}", "control-" + "0" * 32)
            .replace("{vendor}", "openai"),
        )
        for route in client.app.routes
        for method in sorted(getattr(route, "methods", None) or ())
        if ROUTES[(method, route.path)].needs_same_origin(method)
    ]
    assert len(writes) == 77, writes
    for method, path in writes:
        response = client.request(
            method, path, json={}, headers={"Sec-Fetch-Site": "cross-site"}
        )
        assert response.status_code == 403, (method, path)
        assert response.json() == {
            "message": "This request did not come from the app's own page."
        }


#: The write routes that take no JSON body. A provider sends the back-channel
#: logout as a form body, which ``tests/test_oidc_login.py`` drives.
NO_BODY = {
    ("POST", "/workspace/runs/{run_id}/stop"),
    ("POST", "/login/options"),
    ("POST", "/logout"),
    ("POST", "/account/passkeys/options"),
    ("POST", "/account/confirm/options"),
    ("POST", "/accounts/{owner_id}/link-codes"),
    ("POST", "/audit/check"),
    ("PUT", "/teams/{team_id}/members/{owner_id}"),
    ("POST", "/identity-sources/{source_id}/test-login"),
    ("POST", "/settings/vendors/{vendor}/test"),
    ("POST", "/login/sources/{source_id}"),
    ("POST", "/logout/backchannel/{source_id}"),
    ("DELETE", "/accounts/invitations/{invitation_id}"),
    ("DELETE", "/accounts/{owner_id}/api-keys/{key_id}"),
    ("DELETE", "/accounts/{owner_id}/link-codes/{link_code_id}"),
    ("DELETE", "/accounts/{owner_id}/passkeys/{passkey_id}"),
    ("DELETE", "/accounts/{owner_id}/sessions"),
    ("DELETE", "/identity-sources/{source_id}"),
    ("DELETE", "/sessions"),
    ("DELETE", "/sessions/{session_id}"),
    ("DELETE", "/settings/secrets"),
    ("DELETE", "/teams/{team_id}"),
    ("DELETE", "/teams/{team_id}/members/{owner_id}"),
    ("DELETE", "/workspace/files/{file_id}"),
    ("POST", "/workspace/files/{file_id}/read"),
    ("POST", "/workspace/files/{file_id}/read-again"),
    ("POST", "/workspace/files/{file_id}/readings"),
    ("POST", "/workspace/readings/{reading_id}/read"),
    ("POST", "/workspace/readings/{reading_id}/read-again"),
    ("DELETE", "/workspace/files/{file_id}/readings/{reading_id}"),
    ("DELETE", "/workspace/readings/{reading_id}"),
    ("DELETE", "/workspace/runs/{run_id}"),
}


def _body_routes(client) -> list[tuple[str, str, int]]:
    """Each POST, PUT and DELETE route that reads a body, as a request path, with the
    most bytes it reads.

    A route of a run names a run of the client's own account, because the
    guard answers a missing run before the route reads its body. A route of
    a Control is left to ``tests/test_webapp_controls.py`` for that reason, and
    a route of a reading to ``tests/test_webapp_images.py``.
    """
    limits = {
        "/settings": MAX_SETTINGS_SAVE_BYTES,
        "/settings/check": MAX_SETTINGS_SAVE_BYTES,
        "/workspace/controls": max_control_body_bytes(),
        "/setup/options": MAX_LOGIN_BODY_BYTES,
        "/setup/passkey": MAX_LOGIN_BODY_BYTES,
        "/login": MAX_LOGIN_BODY_BYTES,
        "/account/passkeys": MAX_LOGIN_BODY_BYTES,
        "/invitation/options": MAX_LOGIN_BODY_BYTES,
        "/invitation/passkey": MAX_LOGIN_BODY_BYTES,
        "/link/options": MAX_LOGIN_BODY_BYTES,
        "/link/passkey": MAX_LOGIN_BODY_BYTES,
        "/account/passkeys/{passkey_id}": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/machines": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/{owner_id}/api-keys": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/invitations": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/{owner_id}/role": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/{owner_id}/status": MAX_ACCOUNTS_BODY_BYTES,
        "/teams": MAX_ACCOUNTS_BODY_BYTES,
        "/teams/{team_id}/name": MAX_ACCOUNTS_BODY_BYTES,
        "/frameworks": MAX_SAVE_BYTES,
        "/frameworks/check": MAX_SAVE_BYTES,
        "/sign-in/sessions": MAX_SAVE_BYTES,
        "/sign-in/sessions/check": MAX_SAVE_BYTES,
        "/identity-sources": MAX_SOURCE_BODY_BYTES,
        "/identity-sources/{source_id}": MAX_SOURCE_BODY_BYTES,
        "/identity-sources/{source_id}/status": MAX_SOURCE_BODY_BYTES,
        "/invitation/oidc": MAX_START_BODY_BYTES,
        "/account/confirm/oidc": MAX_START_BODY_BYTES,
        "/accounts/{owner_id}/limits": MAX_ACCOUNTS_BODY_BYTES,
        "/accounts/{owner_id}": MAX_ACCOUNTS_BODY_BYTES,
        "/workspace/files/images": IMAGE_BODY_LIMIT,
        "/workspace/readings": IMAGE_BODY_LIMIT,
    }
    routes = [
        (method, route.path)
        for route in client.app.routes
        for method in sorted(getattr(route, "methods", None) or ())
        if method in {"POST", "PUT", "DELETE"}
        and (method, route.path) not in NO_BODY
        and "{control_id}" not in route.path
        and "{reading_id}" not in route.path
    ]
    run = run_to_completion(client) if any("{run_id}" in p for _, p in routes) else ""
    return [
        (
            method,
            path.replace("{run_id}", run),
            limits.get(path, max_body_bytes(WEBAPP_LIMITS)),
        )
        for method, path in routes
    ]


def test_each_body_route_is_counted(client):
    assert len(_body_routes(client)) == 39


def test_each_write_route_refuses_a_body_that_is_not_json(client):
    """The one body reader refuses another media type before it reads a byte."""
    for method, path, _ in _body_routes(client):
        response = client.request(
            method,
            path,
            content=b"{}",
            headers=SAME_ORIGIN | {"Content-Type": "text/plain"},
        )
        assert response.status_code == 415, (method, path)
        assert response.json() == {"message": "This request takes a JSON body."}


def test_each_write_route_reads_a_body_at_its_limit_and_refuses_one_over(client):
    """A body of the route's limit is read and refused because it is not an
    object; one byte more is refused for its size."""
    for method, path, limit in _body_routes(client):
        at_limit = b'["' + b"a" * (limit - len(b'[""]')) + b'"]'
        for body, status in ((at_limit, 400), (at_limit + b" ", 413)):
            response = client.request(
                method,
                path,
                content=body,
                headers=SAME_ORIGIN | {"Content-Type": "application/json"},
            )
            assert response.status_code == status, (method, path, response.text)
        assert response.json() == {
            "message": f"This request is at most {limit:,} bytes."
        }


def test_each_write_route_refuses_a_body_too_deep_to_parse(client):
    """A nesting past the parser's recursion limit is a body that is not JSON."""
    for method, path, _ in _body_routes(client):
        response = client.request(
            method,
            path,
            content=b"[" * 10_000,
            headers=SAME_ORIGIN | {"Content-Type": "application/json"},
        )
        assert response.status_code == 400, (method, path, response.text)


def test_the_stream_of_a_run_ends_on_its_terminal_status(client):
    started = client.post("/analyze", json=posted("A web app."), headers=SAME_ORIGIN)
    run_id = started.json()["run"]
    events = client.get(f"/events/{run_id}").text

    assert '"status":"completed"' in events, "the stream ends on the terminal status"


def test_the_run_gate_admits_one_at_a_time(tiers):
    """The account limit holds one job (LLM10): a second submission of the
    account is refused with a message rather than queued, and admitted once
    the first run ends."""
    runner = GatedRunner()
    with TestClient(
        create_app(startup_for(tiers, runner)), base_url=LOOPBACK
    ) as client:
        first = client.post("/analyze", json=posted("A"), headers=SAME_ORIGIN)
        assert first.status_code == 200, first.text
        second = client.post("/analyze", json=posted("B"), headers=SAME_ORIGIN)
        assert second.status_code == 409
        assert "as many analyses as its limit allows" in second.json()["message"]
        runner.gate.set()
        events = client.get(f"/events/{first.json()['run']}").text
        assert '"status":"completed"' in events, events
        third = client.post("/analyze", json=posted("C"), headers=SAME_ORIGIN)
        assert third.status_code == 200, third.text


def report_of(client, run_id: str) -> dict:
    """The report the viewer was handed, read back out of its JSON block."""
    return _island(client.get(f"/report/{run_id}").text, "report")


def frameworks_of(client, body: dict) -> list[str]:
    """Submit ``body``, run it out, and return the report's blocks in order."""
    started = client.post("/analyze", json=body, headers=SAME_ORIGIN)
    assert started.status_code == 200, started.text
    run_id = started.json()["run"]
    assert '"status":"completed"' in client.get(f"/events/{run_id}").text
    return [block["framework"] for block in report_of(client, run_id)["analyses"]]


def test_the_offline_lanes_tables_cover_the_whole_registry():
    """``CARRIED`` and ``COMPLETE_OPTIONS`` are checked against ``TEXT_PACKAGES``.

    Both are tables keyed by framework, and a table nobody compares to the
    registry fails as quietly as a branch: a new package would leave this
    lane testing the picker against a set that does not match what an install
    can carry. Comparing here is what makes that a failure at the next run
    rather than a gap nobody sees.
    """
    from katra.frameworks import TEXT_PACKAGES

    assert set(CARRIED) == set(TEXT_PACKAGES), (
        "TEXT_PACKAGES has changed. Widen CARRIED so this lane still exercises the"
        " picker against everything an install can carry."
    )
    assert set(COMPLETE_OPTIONS) == set(TEXT_PACKAGES), (
        "TEXT_PACKAGES has changed. Give the new package a complete option set here,"
        " read off its own options model."
    )


def test_a_framework_box_carries_the_category_table_of_its_package(client):
    """The form's box of a package with element categories carries the
    package's table in ``data-element-categories``, and no other box does."""
    from katra.frameworks import PACKAGES
    from webapp.analysis_form import categories_json

    marked = {
        name: json.loads(html.unescape(value))
        for name, value in re.findall(
            r'value="([^"]+)" data-element-categories="([^"]*)">',
            client.get("/").text,
        )
    }

    assert marked == {
        name: json.loads(json.dumps(categories_json(table)))
        for name in CARRIED
        if (table := PACKAGES[name].element_categories) is not None
    }


def test_every_complete_option_set_really_is_complete():
    """Each entry satisfies its own package's options model, not this lane's idea of it.

    Validated against the model rather than eyeballed, so an entry that stops
    being complete — a package that adds a required field — fails here instead
    of turning every submission in this file into a 400.
    """
    from katra.frameworks import package_for

    for name, options in COMPLETE_OPTIONS.items():
        package_for(name).options.model_validate(options)


def test_the_picker_offers_every_framework_this_install_carries(client):
    """The rows come from the carried list, so a package added gets a row."""
    page = client.get("/").text
    for name in CARRIED:
        assert f'name="framework" value="{name}"' in page


def test_a_package_that_declares_an_option_gets_a_control_for_it(client):
    """The choices offered are the choices its own options model declares.

    Read off the package rather than spelled here, so this asks the question of
    whichever package declares a closed-set option rather than of one by name.
    """
    from katra.frameworks import package_for

    page = client.get("/").text
    for name in CARRIED:
        for field, spec in package_for(name).options.model_fields.items():
            assert f'data-framework="{name}" data-option="{field}"' in page
            for choice in get_args(spec.annotation):
                assert f'<option value="{json.dumps(choice)}">' in page
        assert package_for(name).options is not None


def test_picking_both_frameworks_returns_one_report_with_both_blocks(client):
    """The whole point: two frameworks, one submission, one shared model."""
    assert frameworks_of(client, posted("A web app talks to a database.")) == [
        "stride",
        "asvs",
    ]


@pytest.mark.parametrize("name", CARRIED)
def test_picking_one_framework_runs_only_that_one(client, name):
    """Unticking a box drops its nodes, so it must actually leave it out."""
    body = posted("A web app talks to a database.", frameworks=[name])
    assert frameworks_of(client, body) == [name]


def test_a_framework_named_twice_is_refused(client):
    """As the HTTP route refuses it, through the one reader both share.

    Collapsing a repeat answers a submission with a selection nobody made,
    and the route already says so; the page never
    sends a repeat, so nothing legitimate is affected.
    """
    body = posted("A web app talks to a database.", frameworks=["asvs", "asvs"])
    assert client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 422


@pytest.mark.parametrize("kind", ["description", "answers"])
def test_a_source_with_the_reserved_label_is_refused(client, kind):
    """The service composes the answers Source, so a caller submits none."""
    body = posted("A web app talks to a database.")
    body["sources"].append(
        {
            "kind": kind,
            "label": ANSWERS_LABEL,
            "text": 'Asked "x", the answer is "yes".',
        }
    )
    refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)
    assert refused.status_code == 400, refused.text


def test_a_framework_this_install_does_not_carry_is_refused(tiers):
    """The allow list's real job, which the closed type does not do for it.

    A name this repo cannot spell is refused by ``FrameworkName`` before this
    app sees it. A name it *can* spell, on an install that does not carry it,
    reaches the allow list — and only the allow list refuses it. So this drives
    an install narrowed to one package and posts the other.
    """
    narrow, withheld = CARRIED[0], CARRIED[1]
    client = TestClient(
        base_url=LOOPBACK,
        app=create_app(
            Startup(
                settings=stub_settings(),
                carried_frameworks=(narrow,),
                loaded=tiers,
                error=None,
            )
        ),
    )

    def submit(*names):
        return client.post(
            "/analyze",
            json=posted("A web app talks to a database.", frameworks=names),
            headers=SAME_ORIGIN,
        )

    assert f'value="{withheld}"' not in client.get("/").text, (
        "the picker offered a framework this install cannot run"
    )
    assert submit(withheld).status_code == 422

    # The decisive one. Dropping the check rather than refusing on it leaves
    # this a 200 that quietly runs `narrow` alone — a submission answered by a
    # selection nobody made, which is the failure the allow list exists to stop.
    assert submit(narrow, withheld).status_code == 422


@pytest.mark.parametrize(
    ("frameworks", "status"),
    [
        pytest.param([{"name": "stride"}, {"name": "nope"}], 422, id="not-a-framework"),
        pytest.param([], 422, id="nothing-ticked"),
        pytest.param("stride", 400, id="not-a-list-of-selections"),
        pytest.param([{"level": 2}], 400, id="no-name"),
    ],
)
def test_a_submission_this_install_cannot_serve_is_refused(client, frameworks, status):
    """Deny by default (A01): the allow list runs before an engine exists. A
    selection refusal is a 422, as on ``/v1`` (ADR 0148); a body of another
    shape is a 400."""
    body = posted("A web app talks to a database.")
    body["frameworks"] = frameworks

    refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)

    assert refused.status_code == status, refused.text


def test_an_empty_selection_is_refused_by_the_selection_rule(client):
    body = posted("A web app talks to a database.")
    body["frameworks"] = []

    refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)

    assert refused.status_code == 422
    assert "a job must select at least one framework" in refused.text


def test_a_submission_missing_a_required_option_is_refused_by_name(client):
    """The package's own options model refuses it, and says which field.

    Not the app's check and not a name spelled here: the engine's constructor
    validates against the package's model, so the message names the field that
    package declares.
    """
    body = posted("A web app talks to a database.")
    body["frameworks"] = [{"name": "asvs", "options": {}}]

    refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)

    assert refused.status_code == 422
    assert "asvs" in refused.json()["message"]
    assert "level" in refused.json()["message"]


def test_an_option_outside_its_declared_set_is_refused(client):
    """A page can post any number; the closed set is what decides."""
    body = posted("A web app talks to a database.")
    body["frameworks"] = [{"name": "asvs", "options": {"level": 9}}]

    refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)

    assert refused.status_code == 422


def test_a_refused_selection_leaves_the_gate_open_for_the_next_submitter(client):
    """The engine is built before the gate is claimed, so a 422 locks nobody out."""
    body = posted("A web app talks to a database.")
    body["frameworks"] = [{"name": "asvs", "options": {}}]
    assert client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 422

    run_to_completion(client)


def test_an_option_that_is_not_a_closed_set_fails_loudly(monkeypatch):
    """The form can list no value of such an option, and a view of a framework
    can cover none, so the reader of the choices raises."""
    package = SimpleNamespace(options=create_model("Budget", budget=(int, ...)))
    monkeypatch.setattr("katra.frameworks.package_for", lambda name: package)
    with pytest.raises(FrameworkPackageError, match="closed set"):
        option_choices("stride")


def test_the_workspace_deletes_the_oldest_finished_job_and_stays_bounded(tiers):
    """Untrusted prose and its report never accumulate without bound."""
    workspace = Workspace(store=memory_store(), max_jobs=3)
    with TestClient(
        create_app(startup_for(tiers), workspace), base_url=LOOPBACK
    ) as client:
        runs = [run_to_completion(client) for _ in range(5)]
        listed = {row["run"] for row in client.get("/workspace/runs").json()}
        assert listed == set(runs[2:])
        assert client.get(f"/report/{runs[0]}").status_code == 404
        assert client.get(f"/report/{runs[4]}").status_code == 200


@pytest.mark.member
def test_each_run_route_answers_a_malformed_id_as_a_missing_run_before_the_store(
    tiers,
):
    """A run ID is a job ID, and each route checks its shape before the
    lookup (#1686)."""
    store = LookupSpy()
    workspace = Workspace(store=store)
    with TestClient(
        create_app(startup_for(tiers), workspace), base_url=LOOPBACK
    ) as client:
        assert JOB_ID_PATTERN.fullmatch(run_to_completion(client))
        foreign = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="another-owner",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        client.portal.call(admit, store, foreign)
        assert_each_route_checks_the_job_id(
            client,
            store,
            parameter="run_id",
            foreign=foreign.id,
            # A body that each POST route takes, so that a request reaches the
            # lookup. A route without an entry gets no body, and its 400 fails.
            bodies={
                ("POST", "/answer/{run_id}"): {"links": [], "facts": []},
                ("POST", "/amend/{run_id}"): {"text": "a CDN", "revision": 0},
                ("POST", "/add-framework/{run_id}"): {"framework": {"name": "stride"}},
                ("POST", "/correct/{run_id}"): {
                    "facts": [A_FACT_ANSWER],
                    "revision": 0,
                },
                ("PUT", "/workspace/runs/{run_id}/title"): {"title": "Orders"},
            },
            headers=SAME_ORIGIN,
            others=(
                "file_id",
                "control_id",
                "owner_id",
                "key_id",
                "reading_id",
                "invitation_id",
                "link_code_id",
                "passkey_id",
                "session_id",
                "team_id",
                "source_id",
                "vendor",
            ),
        )


def test_answers_from_reads_a_malformed_id_as_a_missing_run_before_the_store(tiers):
    """A submission's ``answers_from`` is a job ID, and the analysis checks
    its shape before the lookup (#1686)."""
    store = LookupSpy()
    workspace = Workspace(store=store)
    with TestClient(
        create_app(startup_for(tiers), workspace), base_url=LOOPBACK
    ) as client:
        run_to_completion(client)
        foreign = JobRecord.create(
            caller_role="member",
            assertion_pass=True,
            owner_id="another-owner",
            sources=[Source.description("an app")],
            frameworks=sample_selection(),
        )
        client.portal.call(admit, store, foreign)
        assert_job_ids_read_as_missing(
            lambda job: client.post(
                "/analyze",
                json=posted("An app.") | {"questions": True, "answers_from": job},
                headers=SAME_ORIGIN,
            ),
            store,
            foreign=foreign.id,
            label="answers_from",
        )


def test_the_admission_messages_and_the_literal_agree():
    """Every outcome the store can answer has a page message, or is a defect
    a page cannot cause."""
    from webapp.job_refusals import _ADMISSION_MESSAGES

    assert set(_ADMISSION_MESSAGES) == set(get_args(RefusalOutcome))


def test_a_refused_submission_deletes_no_finished_job(tiers):
    """The bound deletes a job only for a job the store admitted."""
    settings = replace(
        stub_settings(),
        budget=WEBAPP_BUDGET.model_copy(update={"max_jobs_per_window": 2}),
    )
    startup = replace(startup_for(tiers), settings=settings)
    with TestClient(
        create_app(startup, Workspace(store=memory_store(), max_jobs=2)),
        base_url=LOOPBACK,
    ) as client:
        runs = [run_to_completion(client) for _ in range(2)]
        refused = client.post("/analyze", json=posted("C"), headers=SAME_ORIGIN)
        assert refused.status_code == 409, refused.text
        assert client.get(f"/report/{runs[0]}").status_code == 200


def test_the_gate_reopens_once_a_run_finishes(client):
    run_to_completion(client)
    again = client.post("/analyze", json=posted("B"), headers=SAME_ORIGIN)
    assert again.status_code == 200


def test_the_report_page_is_the_viewer_with_this_run_injected(client):
    from webapp.report_page import VIEWER

    run_id = run_to_completion(client)
    page = client.get(f"/report/{run_id}").text
    viewer = VIEWER.read_text(encoding="utf-8")

    # Only the payload block differs; the template's chrome is served as-is.
    assert page.count("<script") == viewer.count("<script")
    assert "Stub System" in page


def test_an_unknown_run_has_no_report(client):
    assert client.get("/report/nope").status_code == 404
    assert client.get("/events/nope").status_code == 404


def test_the_injection_point_escapes_every_angle_bracket():
    """The whole trust boundary, tested directly.

    A submitted system name containing ``</script>`` must not close the JSON
    block. With the escape the payload lands inert, and the page still holds
    exactly the script tags the viewer shipped with.
    """
    import asyncio

    from webapp.report_page import VIEWER

    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="local",
        sources=[Source.description("A web app.")],
        frameworks=sample_selection(),
        system_name=BREAKOUT,
    )

    async def ignore(node: str) -> None:
        pass

    outcome = asyncio.run(StubPipelineRunner().run(record, ignore))
    assert isinstance(outcome, PipelineCompleted)
    page = render_report(
        outcome.report,
        report_state(outcome.report),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    ).html

    payload = re.search(
        r'<script type="application/json" id="report"[^>]*>(.*?)</script>',
        page,
        re.DOTALL,
    )
    assert payload is not None, "the injected block must still be one script block"

    # The dangerous substring never appears literally anywhere in the page...
    assert "</script><img" not in page
    # ...but it survives as data: the JSON still decodes to the original text.
    assert json.loads(payload.group(1))["input"]["system_name"] == BREAKOUT
    # ...and the page's script-tag count is unchanged from the viewer's own.
    viewer = VIEWER.read_text(encoding="utf-8")
    assert page.count("</script>") == viewer.count("</script>")


def test_a_config_failure_renders_the_diagnostic_instead_of_the_form(broken_client):
    response = broken_client.get("/")
    assert response.status_code == 503
    page = response.text

    # Fail closed: no textarea, no Analyze button, nothing that could run a model.
    assert "<textarea" not in page
    assert "Analyze" not in page
    # The raised message, and the vendor's *whole* required set.
    assert "KATRA_VERTEX_PROJECT" in page
    assert "KATRA_VERTEX_LOCATION" in page
    # The declared mode, and what the platform has to supply under it. Vertex
    # passes no credential material, so no credentials file is named: an
    # operator who sets one still gets it, through ADC's own chain.
    assert "iam" in page
    assert "platform supplies the identity" in page
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in page
    # Recovery is always fix-then-restart; there is no retry affordance.
    assert "restart" in page.lower()


def test_the_diagnostic_reports_the_client_library_a_vendor_needs():
    """The page's promise is that it names everything a run still needs.

    A vendor whose provider needs a client library can have every variable set
    and still fail at bind time. Without this row the page would mark the
    deployment ready and the run would refuse — which is the drift the section
    reads the registry to avoid.
    """
    from katra.model_tiers import load_model_tiers
    from webapp.not_ready_page import vendor_sections

    tiers = load_model_tiers(
        REPO_ROOT / "config" / "model_tiers.toml",
        env={
            "KATRA_MODEL_BASE_VENDOR": "bedrock",
            "KATRA_MODEL_BASE_MODEL": "anthropic.claude-sonnet-4-6",
            "KATRA_MODEL_STRONG_VENDOR": "bedrock",
            "KATRA_MODEL_STRONG_MODEL": "anthropic.claude-opus-5",
            "KATRA_MODEL_CREDENTIALS_BEDROCK": "api_key",
        },
    )
    section = vendor_sections(tiers, env={})
    assert "KATRA_BEDROCK_REGION" in section
    assert "boto3" in section
    assert "katra[bedrock]" in section


def test_the_diagnostic_reports_the_vendors_the_build_actually_binds():
    """The page and the build, tested against each other.

    ``build_tier_adapters`` walks bound tiers, and this section must walk the
    same tiers. A section that walked every tier would put an unused
    ``review`` tier's vendor on the page, with its variables marked NOT SET
    and its client library named to install, none of which a run needs. The
    diagnostic would then tell an operator to set a key for a provider no
    request reaches.

    The assertion is the agreement rather than either answer, because each
    answer alone agrees with its own code.
    """
    from katra.binding import build_tier_adapters
    from katra.model_tiers import load_model_tiers
    from katra.resilience import load_resilience
    from katra.sampling import load_sampling
    from webapp.not_ready_page import vendor_sections

    env = {
        "KATRA_MODEL_BASE_VENDOR": "anthropic",
        "KATRA_MODEL_BASE_MODEL": "claude-sonnet-4-6",
        "KATRA_MODEL_STRONG_VENDOR": "anthropic",
        "KATRA_MODEL_STRONG_MODEL": "claude-opus-5",
        # Bound to nothing by the shipped node map, and deliberately a vendor
        # the other two tiers do not use.
        **secret_env("KATRA_ANTHROPIC_API_KEY_FILE", "declared"),
    }
    config = REPO_ROOT / "config"
    tiers = load_model_tiers(config / "model_tiers.toml", env=env)

    # The build is the authority on what this deployment needs: it succeeds
    # holding no Bedrock credential at all.
    adapters = build_tier_adapters(
        tiers,
        load_sampling(config / "sampling.toml", env={}),
        load_resilience(config / "resilience.toml", env={}),
        env=env,
    )
    built = {tiers.tiers[tier].vendor for tier in adapters}

    section = vendor_sections(tiers, env=env)
    reported = {vendor for vendor in ("anthropic", "bedrock") if vendor in section}

    assert built == reported == {"anthropic"}
    assert "boto3" not in section


def test_the_diagnostic_names_no_library_for_a_vendor_that_needs_none():
    """An empty statement reads as a missing one, so there is no row at all."""
    from katra.model_tiers import load_model_tiers
    from webapp.not_ready_page import vendor_sections

    tiers = load_model_tiers(
        REPO_ROOT / "config" / "model_tiers.toml",
        env={
            "KATRA_MODEL_BASE_VENDOR": "anthropic",
            "KATRA_MODEL_BASE_MODEL": "claude-sonnet-4-6",
            "KATRA_MODEL_STRONG_VENDOR": "anthropic",
            "KATRA_MODEL_STRONG_MODEL": "claude-opus-5",
        },
    )
    assert "pip install" not in vendor_sections(tiers, env={})


def test_the_diagnostic_never_prints_a_credential_value(broken_client, monkeypatch):
    monkeypatch.setenv("KATRA_VERTEX_PROJECT", "super-secret-project-id")
    page = broken_client.get("/").text
    assert "super-secret-project-id" not in page
    assert "set" in page


def test_analyze_is_closed_while_the_config_is_broken(broken_client):
    response = broken_client.post("/analyze", json=posted("x"), headers=SAME_ORIGIN)
    assert response.status_code == 503


# --- render safety (#78) ----------------------------------------------------
#
# Two independent controls, and the tests below hold them apart because they
# fail differently. The *primary* control is that the viewer never interpolates
# a value into an HTML string — that is decision 1, and no offline test can
# execute the DOM, so it is guarded by a lint over the template. The *secondary*
# control is the server-side escape at the injection point, which is testable
# directly. The strict nonce CSP is defence in depth behind both.

# What a model-authored field looks like when the submitter engineered it.
MARKUP_PAYLOAD = "<img src=x onerror=alert(1)>"

# The sinks that take a string and parse it as markup. None may appear in the
# viewer's own code: decision 1 is that untrusted text reaches the DOM as
# textContent or as constructed nodes, so that forgetting shows junk on screen
# instead of executing script.
HTML_STRING_SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write")


def page_javascript(name: str) -> str:
    """One page's client script, with its comments stripped.

    Read through :func:`~webapp.page.client_script`, so a lint reads the bytes
    the app serves rather than a slice of a template that happens to hold them.

    Comments are removed so the lint reads what runs. The prose in these files
    names ``innerHTML`` precisely because it is explaining why there isn't one,
    and a substring check over the raw source would fail on its own docs.
    """
    from webapp.page import client_script

    body = re.sub(r"/\*.*?\*/", "", client_script(name), flags=re.DOTALL)
    return "\n".join(
        line for line in body.splitlines() if not line.lstrip().startswith("//")
    )


def viewer_javascript() -> str:
    """The report viewer's scripts: what draws a report, and its page."""
    return page_javascript("report_analyses.js") + page_javascript("report_view.js")


def _table_keys(page: str, table: str) -> set[str]:
    """The quoted keys of the object literal ``const <table> = {...};`` in a
    page's script, one key at the start of each line."""
    body = re.search(
        rf"const {table} = \{{(.*?)\n\s*\}};", page_javascript(page), re.DOTALL
    )
    assert body is not None, f"{page} holds no {table} table"
    return set(re.findall(r'^\s*"([\w-]+)"\s*:', body.group(1), re.MULTILINE))


def test_the_first_run_page_reads_each_carried_reason():
    """``first_run.js`` says for each
    :data:`~katra.answer_state.CarriedReason` whether a dropped
    answer waits for an element, and for no other reason."""
    from katra.answer_state import CarriedReason

    assert _table_keys("first_run.js", "waitsForElement") == set(
        get_args(CarriedReason)
    )


def test_the_settings_page_shows_each_source():
    """``settings.js`` shows each :data:`~webapp.settings_view.ValueOrigin` and no
    other. A source the table lacks throws, and the row does not render."""
    from webapp.settings_view import ValueOrigin

    assert _table_keys("settings.js", "sources") == set(get_args(ValueOrigin))


def test_the_settings_page_draws_each_kind_of_part():
    """``settings.js`` draws each :data:`~webapp.settings_page.PartKind` and
    no other."""
    from webapp.settings_page import PartKind

    assert _table_keys("settings.js", "parts") == set(get_args(PartKind))


def _compared(page: str, field: str) -> set[str]:
    """Each string that a page's script compares ``.<field>`` with."""
    return set(re.findall(rf'\.{field} [!=]== "([\w-]+)"', page_javascript(page)))


def test_the_first_run_page_listens_for_each_end_of_a_stream():
    """``first_run.js`` listens for each :data:`~webapp.runs.EndFrame`, for
    the node event, and for the connection's own ``error``. A frame it does
    not listen for leaves the page waiting."""
    from katra.jobs import EventKind
    from webapp.runs import EndFrame

    listened = set(
        re.findall(
            r'stream\.addEventListener\("(\w+)"', page_javascript("first_run.js")
        )
    )
    assert "node" in get_args(EventKind)
    assert listened == {*get_args(EndFrame), "node", "error"}


def test_the_review_page_draws_each_reason_kind():
    """``review_finding.js`` draws one group for each
    :data:`~webapp.review.ReasonKind`. A reason of a kind it lacks shows no
    button."""
    from webapp.review import ReasonKind

    drawn = re.search(
        r"\[([^\]]*)\]\.forEach\(kind =>", page_javascript("review_finding.js")
    )
    assert drawn is not None, "review_finding.js draws no reason groups"
    assert re.findall(r'"(\w+)"', drawn.group(1)) == list(get_args(ReasonKind))
    assert _compared("review_finding.js", "kind") <= set(get_args(ReasonKind))


def test_the_sitting_page_reads_only_a_contribution_mode():
    from webapp.sitting import ContributionMode

    assert _compared("sitting.js", "mode") == set(get_args(ContributionMode))


def test_the_settings_page_reads_only_a_numeric_kind():
    """``settings.js`` tests a row for ``integer`` and takes every other
    numeric row as a decimal."""
    from webapp.settings_view import Numeric

    assert _compared("settings.js", "numeric") == {"integer"}
    assert set(get_args(Numeric)) == {"integer", "decimal"}


@pytest.mark.parametrize("sink", HTML_STRING_SINKS)
def test_the_viewer_has_no_html_string_sink(sink):
    """Decision 1, as a lint: there is no sink left to forget to escape."""
    assert sink not in viewer_javascript(), (
        f"webapp/report_view.html uses {sink}. Every value in the report is "
        f"untrusted — build DOM nodes or set textContent instead."
    )


def test_the_viewer_reads_every_service_mark_the_report_carries():
    """A mark computed and never rendered is half a check.

    A mark can be validated, threaded through graph state and present in the
    payload, and still reach no reader if the viewer does not name it.

    The field list is *derived* rather than written down, so the next mark is
    caught by existing: a service mark is a list on an analysis block whose
    element type carries a ``claim_id``, which is what makes it a note about a
    finding rather than part of one.

    **Derived from the block, and from each package's own block type.** The
    marks moved off the envelope in the cutover — a mark annotates one
    framework's claims — and a package may add its own beside the neutral three,
    as STRIDE does with ``missing_mitigations``. Walking every registered
    block type is what keeps a second framework's mark covered by this test
    existing rather than by somebody remembering to extend it.
    """
    from typing import get_args, get_origin

    from katra.claims import FrameworkAnalysis
    from katra.frameworks import SCHEMAS

    block_types = {FrameworkAnalysis, *(schemas.block for schemas in SCHEMAS.values())}
    marks = set()
    for block_type in block_types:
        for name, field in block_type.model_fields.items():
            annotation = field.annotation
            if get_origin(annotation) is not list:
                continue
            (item,) = get_args(annotation)
            if hasattr(item, "model_fields") and "claim_id" in item.model_fields:
                marks.add(name)

    assert marks, "no service marks found on the analysis block — shape changed?"
    javascript = viewer_javascript()
    unread = sorted(name for name in marks if f"block.{name}" not in javascript)
    assert not unread, (
        f"the report carries {unread} and the viewer never reads them. A mark"
        " the service computes and nothing shows is a check that stops one step"
        " short of the person it was for."
    )


def test_the_viewer_carries_no_escape_helper():
    """The corollary. An escape helper would mean a sink somewhere to use it on.

    A rule of "remember to call esc()" fails when one call site forgets
    (#78, decision 1). Without the helper, that class of bug cannot be
    written.
    """
    assert "esc(" not in viewer_javascript()


# Enough DOM to run the viewer's helper block under ``node``: a node carries a
# tag and a list of children, ``textContent`` reads back the text a person sees,
# and ``codes`` reads back the identifiers that reached a `code` element.
VIEWER_DOM_SHIM = """
class Node {
  constructor(tag) { this.tag = tag; this.children = []; }
  append(...kids) { kids.forEach(k => this.children.push(k)); }
  set textContent(t) { this.children = [t]; }
  get textContent() {
    return this.children.map(k => (k instanceof Node ? k.textContent : k)).join("");
  }
  get codes() {
    return this.children.flatMap(k => k instanceof Node
      ? (k.tag === "code" ? [k.textContent] : k.codes) : []);
  }
}
globalThis.document = {
  createElement: (tag) => new Node(tag),
  createDocumentFragment: () => new Node("#fragment"),
  createTextNode: (t) => Object.assign(new Node("#text"), { children: [t] }),
};
"""

# The helpers of ``reportAnalyses`` run before this constant, and nothing before
# it touches the page. Splitting here is what lets the test drive the real source
# rather than a copy of it.
FIRST_VIEWER_CONSTANT = "const GROUND_KIND"


def run_viewer_helpers(script: str):
    """The viewer's helper block plus ``script``, run under ``node``.

    Skipped where ``node`` is absent, like the form page's parse check: the
    suite is worth keeping free of a JavaScript runtime.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH to run the viewer's helpers")

    javascript = viewer_javascript()
    assert FIRST_VIEWER_CONSTANT in javascript, (
        f"{FIRST_VIEWER_CONSTANT} is gone, so this test no longer knows where"
        " the viewer's helper block ends."
    )
    shared = page_javascript("dom.js") + page_javascript("question_list.js")
    helpers = shared + javascript.split(FIRST_VIEWER_CONSTANT)[0]
    # The script runs inside the factory, with each data block empty but the model.
    call = (
        "};\nreportAnalyses((id) =>"
        ' (id === "report" ? { system_model: { data_flows: [] } } : {}), {});'
    )
    with tempfile.NamedTemporaryFile("w", suffix=".mjs") as handle:
        handle.write(VIEWER_DOM_SHIM + helpers + script + call)
        handle.flush()
        run = subprocess.run(
            [node, handle.name], capture_output=True, text=True, check=False
        )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_viewer_renders_a_backticked_identifier_as_code():
    """A model writes `process:web-api`, and a reader must not see the ticks.

    The prompt hands identifiers to the lane agent in backticks and the agent
    writes them back the same way, so every description, rationale and
    mitigation carries them. `prose` turns each span into a `code` element.
    """
    written = "The `encryption_in_transit` state of `flow:process:a>process:b>sync` is unknown."
    rendered = run_viewer_helpers(
        f'const n = proseEl("div", null, {json.dumps(written)});'
        "console.log(JSON.stringify({ text: n.textContent, codes: n.codes }));"
    )

    assert "`" not in rendered["text"]
    assert rendered["text"] == (
        "The encryption_in_transit state of flow:process:a>process:b>sync is unknown."
    )
    assert rendered["codes"] == [
        "encryption_in_transit",
        "flow:process:a>process:b>sync",
    ]


def test_the_viewer_leaves_an_unpaired_backtick_alone():
    """The half-written case renders as itself rather than as a swallowed line.

    A model that opens a span and never closes it is writing a stray character,
    not markup, and a reader is better served by the character than by the rest
    of the sentence disappearing into a `code` element.
    """
    written = "The cost is 3 ` per unit"
    rendered = run_viewer_helpers(
        f'const n = proseEl("div", null, {json.dumps(written)});'
        "console.log(JSON.stringify({ text: n.textContent, codes: n.codes }));"
    )

    assert rendered["text"] == written
    assert rendered["codes"] == []


def test_the_viewer_renders_a_span_as_text_not_as_markup():
    """`prose` handles text, so it gets #86's payload too.

    A code span is still built as a `code` element with its content set as
    text. The payload must come back as the characters a reader sees, which is
    what says it never became markup.
    """
    rendered = run_viewer_helpers(
        f'const n = proseEl("div", null, {json.dumps(f"a `{MARKUP_PAYLOAD}` span")});'
        "console.log(JSON.stringify({ text: n.textContent, codes: n.codes }));"
    )

    assert rendered["codes"] == [MARKUP_PAYLOAD]


def model_with_markup_everywhere():
    """A System Model whose every free-text field carries the payload.

    These are exactly the ``str(max_length=200)`` fields extraction copies out
    of the submitter's prose — the ones the element table renders, and the ones
    the live bug (#86) put into ``innerHTML`` unescaped.
    """
    from tests.factories import valid_model

    model = valid_model()
    return model.model_copy(
        update={
            "processes": [
                model.processes[0].model_copy(
                    update={"technology": MARKUP_PAYLOAD, "name": MARKUP_PAYLOAD}
                )
            ],
            "data_stores": [
                model.data_stores[0].model_copy(
                    update={
                        "technology": MARKUP_PAYLOAD,
                        "data_classification": MARKUP_PAYLOAD,
                        "encryption_at_rest": MARKUP_PAYLOAD,
                        "assets": [MARKUP_PAYLOAD],
                    }
                )
            ],
            "data_flows": [
                flow.model_copy(
                    update={
                        "protocol": MARKUP_PAYLOAD,
                        "authentication": MARKUP_PAYLOAD,
                        "encryption_in_transit": MARKUP_PAYLOAD,
                    }
                )
                for flow in model.data_flows
            ],
        }
    )


def report_with_markup_everywhere():
    """A complete report carrying the payload in every free-text field.

    Grounds included: a quote's ``text`` is submitter prose copied verbatim by
    rule, and its ``source_label`` is a caller-chosen string, so the grounds
    rail is one more place on the page where untrusted text lands. An
    attribute ground carries no prose: its two fields are references the
    report refuses unless they resolve in the embedded model's catalog.
    """
    from katra.claims import (
        Ground,
        Mitigation,
        Severity,
        Verdict,
    )
    from tests.factories import sample_report, sample_threat

    threat = sample_threat(
        title=MARKUP_PAYLOAD,
        description=MARKUP_PAYLOAD,
        grounds=[
            Ground(kind="quote", text=MARKUP_PAYLOAD, source_label=MARKUP_PAYLOAD),
        ],
        severity=Severity(
            likelihood="medium", impact="high", justification=MARKUP_PAYLOAD
        ),
        mitigations=[Mitigation(summary=MARKUP_PAYLOAD)],
        verdict=Verdict(
            status="rejected",
            reason=MARKUP_PAYLOAD,
            rejected_because="evidence",
        ),
    )
    report = sample_report(threats=[], rejected_threats=[threat])
    return report.model_copy(update={"system_model": model_with_markup_everywhere()})


def test_no_free_text_field_reaches_the_page_as_markup():
    """#86's regression test, widened to every field that can carry prose.

    The payload must not appear as markup anywhere in the served bytes, and it
    must still survive as data — a report that renders the threat away is not a
    fix. This covers the server-side half; the client-side half is the sink
    lint above, since no offline test here can run the DOM.
    """
    report = report_with_markup_everywhere()
    page = render_report(
        report,
        report_state(report),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    ).html

    assert MARKUP_PAYLOAD not in page
    assert "<img" not in page

    decoded = _island(page, "report")
    assert decoded["analyses"][0]["rejected_claims"][0]["title"] == MARKUP_PAYLOAD
    assert (
        decoded["analyses"][0]["rejected_claims"][0]["grounds"][0]["text"]
        == MARKUP_PAYLOAD
    )
    assert decoded["system_model"]["processes"][0]["technology"] == MARKUP_PAYLOAD


def test_the_report_page_ships_a_strict_nonce_csp(client):
    """Decision 2, including the part that is easy to get subtly wrong.

    A nonce that authorises the policy but is missing from one of the page's
    own blocks would silently stop that block running, so the check walks every
    inline block rather than trusting the header alone.
    """
    run_id = run_to_completion(client)
    response = client.get(f"/report/{run_id}")
    csp = response.headers["Content-Security-Policy"]

    assert "default-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "form-action 'none'" in csp
    # Styles are nonced too — no 'unsafe-inline' anywhere, for either directive.
    assert "unsafe-inline" not in csp

    nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    assert f"style-src 'nonce-{nonce}'" in csp

    blocks = re.findall(r"<(script|style)([^>]*)>", response.text)
    assert blocks, "the viewer should carry inline blocks for the nonce to cover"
    for tag, attributes in blocks:
        assert f'nonce="{nonce}"' in attributes, (
            f"a <{tag}> block carries no nonce, so the CSP would block it"
        )
    # The placeholder is fully substituted; none of it survives into the page.
    assert "__CSP_NONCE__" not in response.text


def test_no_page_can_be_framed(client, broken_client):
    """``frame-ancestors`` is why the CSRF check on ``/analyze`` means anything.

    A press inside somebody else's frame reaches this app as same-origin,
    because it genuinely comes from this app's own page — so framing walks past
    the header check, and refusing to be framed is what closes it. The
    directive is asserted per page rather than once, because it does **not**
    fall back to ``default-src``: a policy can read as total, pass every other
    check in this file, and still leave the page framable.
    """
    run_id = run_to_completion(client)
    served = {
        "form": client.get("/"),
        "report": client.get(f"/report/{run_id}"),
        "diagnostic": broken_client.get("/"),
        "settings": broken_client.get("/settings"),
    }
    for page, response in served.items():
        csp = response.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in csp, f"the {page} page can be framed"


def test_every_render_gets_a_fresh_nonce(client):
    """A nonce reused across responses is not a nonce."""
    run_id = run_to_completion(client)
    first = client.get(f"/report/{run_id}").headers["Content-Security-Policy"]
    second = client.get(f"/report/{run_id}").headers["Content-Security-Policy"]
    assert first != second


def test_a_submitted_nonce_placeholder_is_not_substituted():
    """The nonce is stamped before the payload lands, so this stays inert data."""
    from tests.factories import sample_report, sample_threat

    report = sample_report(threats=[sample_threat(title="__CSP_NONCE__")])
    rendered = render_report(
        report,
        report_state(report),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    )

    nonce = re.search(r"script-src 'nonce-([^']+)'", rendered.csp).group(1)
    payload = re.search(
        r'<script type="application/json" id="report"[^>]*>(.*?)</script>',
        rendered.html,
        re.DOTALL,
    )
    assert (
        json.loads(payload.group(1))["analyses"][0]["claims"][0]["title"]
        == "__CSP_NONCE__"
    )
    assert nonce not in payload.group(1)


def test_the_page_carries_the_link_questions_its_catalog_raises():
    """The questions are computed server-side and handed over, like the units."""
    from katra.graph_api import RecordGraph
    from katra.links import link_questions
    from tests.factories import sample_report

    report = sample_report()
    rendered = render_report(
        report,
        report_state(report),
        previous=None,
        parent=None,
        controls=(),
        recent_login=None,
        runnable=(),
        brand=DEFAULT_BRAND,
        adds=None,
        joined=ALONE,
        certified_only=False,
    )

    graph = RecordGraph.of_projected(report.system_model, report.assertion_catalog)
    assert _island(rendered.html, "link_questions") == [
        question.to_json() for question in link_questions(graph)
    ]


def test_the_viewer_has_no_inline_style_attribute():
    """The CSP grants no 'unsafe-inline' for styles, so a style="" would break.

    Generated colours go through ``element.style.*``, a CSSOM write the policy
    does not govern; static ones are classes.
    """
    from webapp.report_page import VIEWER

    markup = VIEWER.read_text(encoding="utf-8")
    markup = re.sub(r"/\*.*?\*/", "", markup, flags=re.DOTALL)
    markup = re.sub(r"<!--.*?-->", "", markup, flags=re.DOTALL)
    assert "style=" not in markup


# --- the other two pages (#114) ---------------------------------------------
#
# These hold the same two rules over all three pages: untrusted text reaches
# the DOM as text, and every page carries a policy that authorises its own
# blocks and nothing else.


def form_javascript() -> str:
    """The first-run form page's own scripts: its question list and its page."""
    return page_javascript("question_list.js") + "\n" + page_javascript("first_run.js")


@pytest.mark.parametrize("sink", HTML_STRING_SINKS)
def test_the_form_page_has_no_html_string_sink(sink):
    """``fail()`` writes no ``innerHTML``, because submitter bytes reach it.

    A source label travels label → ``LimitBreach.message`` → the ``failed``
    event → the page, and a validator message travels the ``rejected`` event
    the same way. Neither is escaped by ``sources.py``, which excludes line
    breaks and control characters and says nothing about ``<``.
    """
    assert sink not in form_javascript(), (
        f"the form page uses {sink}. Source labels and validator messages carry"
        f" submitter bytes onto this page — build DOM nodes or set textContent."
    )


def test_the_form_page_javascript_parses():
    """A syntax error here serves a page whose Analyze button silently does nothing.

    The block is served as text and never compiled by anything in this lane, so
    without this the first thing to run it is a browser. Skipped rather than
    failed where ``node`` is absent: the check is worth having in CI and on a
    developer's machine, and it is not worth making the suite depend on a
    JavaScript runtime.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH to parse the form's script block")

    form_page = (REPO_ROOT / "webapp" / "workspace.html").read_text(encoding="utf-8")
    body = form_page.split('<script nonce="__CSP_NONCE__">')[-1].split("</script>")[0]
    with tempfile.NamedTemporaryFile("w", suffix=".js") as handle:
        handle.write(body)
        handle.flush()
        checked = subprocess.run(
            [node, "--check", handle.name],
            capture_output=True,
            text=True,
            check=False,
        )

    assert checked.returncode == 0, checked.stderr


def test_the_page_posts_the_selection_it_built_from_the_checkboxes():
    """The picker has to reach the body, or every submission runs the default set.

    A source-level check, which is what this lane can decide about JavaScript
    it does not execute. What the *server* does with the posted selection is
    covered for real, above, through the app.
    """
    javascript = form_javascript()

    assert "const frameworks = selection()" in javascript
    assert "frameworks," in javascript
    assert 'querySelectorAll("input[name=framework]")' in javascript


def test_an_options_value_is_parsed_as_json_not_read_as_text():
    """A level is ``Literal[1, 2, 3]``, so posting the string "1" is a 400.

    The control carries each choice's JSON and the page parses it back. This is
    the line that keeps a filled-in form from being refused, and it is one
    ``JSON.parse`` away from being wrong in a way no server-side test sees.
    """
    assert "JSON.parse(s.value)" in form_javascript()


def test_the_form_page_carries_no_escape_helper():
    """The corollary, the viewer's rule applied here.

    A helper works only while every call site remembers it, so the page
    carries none.
    """
    assert "escape(" not in form_javascript()


@pytest.mark.parametrize("page", ["form", "diagnostic", "report", "settings"])
def test_every_page_ships_a_nonce_csp(client, broken_client, page):
    """No page is served bare, and each nonce covers its own page's blocks."""
    if page == "form":
        response = client.get("/")
    elif page == "diagnostic":
        response = broken_client.get("/")
    elif page == "settings":
        response = broken_client.get("/settings")
    else:
        response = client.get(f"/report/{run_to_completion(client)}")

    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "form-action 'none'" in csp
    assert "unsafe-inline" not in csp
    assert "__CSP_NONCE__" not in response.text

    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    blocks = re.findall(r"<(script|style)([^>]*)>", response.text)
    assert blocks, f"the {page} page carries no inline block for a nonce to cover"
    for tag, attributes in blocks:
        assert f'nonce="{nonce}"' in attributes, (
            f"a <{tag}> block on the {page} page carries no nonce, so the CSP"
            " would block it"
        )


def test_the_form_page_may_reach_its_own_origin_and_no_further(client):
    """It fetches ``/example``, posts ``/analyze`` and opens ``/events``.

    ``default-src 'none'`` alone would block all three, so this is the one
    grant the form page needs that the report page does not.
    """
    csp = client.get("/").headers["Content-Security-Policy"]
    assert "connect-src 'self'" in csp


def test_the_diagnostic_page_runs_only_scripts_it_stamps(broken_client):
    """It runs the sidebar script, for "Log out", under the nonce of its
    policy, and no inline script without the nonce."""
    response = broken_client.get("/")
    csp = response.headers["Content-Security-Policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert "unsafe-inline" not in csp
    assert response.text.count("<script") == response.text.count(
        f'<script nonce="{nonce}"'
    )


def test_every_page_render_gets_a_fresh_nonce(client, broken_client):
    """A nonce reused across responses is not a nonce."""
    for page_client in (client, broken_client):
        for path in ("/", "/settings"):
            first = page_client.get(path).headers["Content-Security-Policy"]
            second = page_client.get(path).headers["Content-Security-Policy"]
            assert first != second


def test_a_config_error_spelling_the_placeholder_is_not_substituted(tiers):
    """The nonce is stamped before the fields are filled, as on the report page.

    An error message is content. One that happens to spell the placeholder must
    come back as those characters rather than become a live nonce.
    """
    from katra import ConfigError
    from webapp.not_ready_page import diagnostic_page

    page = diagnostic_page(
        Startup(
            settings=None,
            carried_frameworks=(),
            loaded=tiers,
            error=ConfigError("__CSP_NONCE__"),
        ),
        {},
        DEFAULT_BRAND,
    )

    nonce = re.search(r"'nonce-([^']+)'", page.csp).group(1)
    assert "__CSP_NONCE__" in page.html
    assert page.html.count(nonce) == page.html.count(' nonce="')


@pytest.mark.parametrize(
    "path", ["/", "/example", "/analyze", "/events/nope", "/report/nope"]
)
def test_every_response_carries_the_sniffing_and_referrer_headers(client, path):
    """Per response rather than per page, which is why they are not the CSP.

    ``/example`` serves prose as ``text/plain`` and sniffing is what would let a
    browser decide otherwise; a run id in an outbound ``Referer`` is the other
    half. ``no-store`` is the third: a page carries the process's own token and
    its client script inline, so a cached copy is a page from a dead process.
    The 404s and the 405 are included on purpose — an error response is still a
    response.
    """
    response = client.get(path)
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"


def test_the_event_stream_still_streams_under_the_header_middleware(client):
    """The headers are added to the frame, never by buffering the body.

    A middleware that collected the response before editing it would turn the
    per-node progress into one delivery at the end, which is the whole point of
    the stream.
    """
    started = client.post("/analyze", json=posted("An app."), headers=SAME_ORIGIN)
    with client.stream("GET", f"/events/{started.json()['run']}") as response:
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["content-type"].startswith("text/event-stream")
        assert '"status":"completed"' in "".join(response.iter_text())


# --- the client scripts live in files ----------------------------------------


#: Every page a local app serves, and the file holding its client script. The
#: page's own module is where a reader looks first, so the pairing is written
#: here rather than derived: a page added without an entry fails the sweep
#: below, which is the point.
PAGE_SCRIPTS = {
    "webapp/sitting.py": (
        "dom.js",
        "service_answer.js",
        "confirm_dialog.js",
        "sitting.js",
    ),
    "webapp/review.py": (
        "dom.js",
        "service_answer.js",
        "review_queue.js",
        "review_finding.js",
    ),
    "webapp/analysis_form.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "passkey.js",
        "recent_login.js",
        "confirm_dialog.js",
        "workspace.js",
        "answer_editor.js",
        "question_list.js",
        "text_file.js",
        "form_controls.js",
        "model_diagram.js",
        "reading_editor.js",
        "reading_review.js",
        "form_diagrams.js",
        "first_run.js",
    ),
    "webapp/not_ready_page.py": ("sidebar.js", "service_answer.js"),
    "webapp/deployment_settings.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "confirm_dialog.js",
        "leave_guard.js",
        "save_flow.js",
        "settings.js",
    ),
    "webapp/admin_pages.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "accounts.js",
        "account.js",
        "passkey.js",
        "recent_login.js",
        "confirm_dialog.js",
        "leave_guard.js",
        "save_flow.js",
        "audit.js",
        "frameworks.js",
        "sign_in.js",
    ),
    "webapp/own_account.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "passkey.js",
        "recent_login.js",
        "confirm_dialog.js",
        "save_flow.js",
        "own_account.js",
        "sessions.js",
    ),
    "webapp/files_page.py": (
        "dom.js",
        "sidebar.js",
        "text_file.js",
        "service_answer.js",
        "confirm_dialog.js",
        "files.js",
    ),
    "webapp/image_files.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "model_diagram.js",
        "reading_editor.js",
        "reading_review.js",
        "confirm_dialog.js",
        "file_reading.js",
    ),
    "webapp/controls_page.py": (
        "dom.js",
        "sidebar.js",
        "text_file.js",
        "service_answer.js",
        "confirm_dialog.js",
        "controls.js",
    ),
    "webapp/report_page.py": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "passkey.js",
        "recent_login.js",
        "answer_editor.js",
        "question_list.js",
        "model_diagram.js",
        "report_analyses.js",
        "report_view.js",
    ),
    "webapp/login.py": ("service_answer.js", "passkey.js"),
    "webapp/page.py": "theme.js",
    "webapp/offline_sitting.py": ("dom.js", "offline_sitting.js"),
    "webapp/report_view.html": (
        "dom.js",
        "sidebar.js",
        "service_answer.js",
        "passkey.js",
        "recent_login.js",
        "answer_editor.js",
        "question_list.js",
        "model_diagram.js",
        "report_analyses.js",
        "report_view.js",
    ),
}


#: The pages of the two eval-side apps. Each other row of :data:`PAGE_SCRIPTS`
#: is a page of the first-run app's workspace.
EVAL_PAGES = frozenset(
    {"webapp/sitting.py", "webapp/review.py", "webapp/offline_sitting.py"}
)


#: Each name whose ``.message`` a page script may read itself, and why. Each
#: other read of a ``.message`` is a read of a body of this service, which
#: ``refusalMessage`` of service_answer.js reads.
OWN_MESSAGE_READS = {
    "error": "an Error that a ``catch`` of the page binds",
    "err": "an Error that a ``catch`` of the page binds",
    "row": "the message that form_diagrams.js keeps on a row of its own list",
}

#: The names that hold an Error only where a ``catch`` binds them.
CAUGHT_NAMES = frozenset({"error", "err"})

#: A read of a ``.message``, with the name or the call that it reads from.
MESSAGE_READ = re.compile(r"([\w\]\)]+)\??\.message\b")


def _bound_by_catch(script: str, name: str, at: int) -> bool:
    """Whether the last binding of ``name`` before ``at`` in ``script`` is a
    ``catch``: ``catch (name)`` or a ``.catch(`` handler with the parameter
    ``name``. These other bindings hold a value that is not an Error that the
    page caught, and the set is closed:

    - a ``const``, ``let`` or ``var`` of the name, also in a list whose
      earlier items hold no parenthesis, brace or bracket;
    - a ``const``, ``let`` or ``var`` that destructures an object or an
      array into the name, also with a default;
    - a parameter of a ``function``, also a destructured one;
    - a parameter of an arrow function, in a list, destructured or bare.

    A call argument and a key of an object do not bind the name."""
    word = rf"(?<![\w.$:]){name}\b(?!\s*:)"
    caught = re.compile(rf"catch\s*\(\s*{name}\s*\)|\.catch\(\s*\(?\s*{name}\b")
    other = re.compile(
        rf"(?:const|let|var)\s+(?:[^;(){{}}\[\]]*,\s*)?{word}"
        rf"|(?:const|let|var)\s*[{{\[][^;=]*{word}\s*[,}}\]=]"
        rf"|function\s*\w*\s*\([^)]*{word}\b"
        rf"|\([^()]*{word}[^()]*\)\s*=>"
        rf"|(?<![\w.$]){name}(?=\s*=>)"
    )
    spans = [match.span() for match in caught.finditer(script, 0, at)]
    bindings = [(start, True) for start, _ in spans] + [
        (match.start(), False)
        for match in other.finditer(script, 0, at)
        if not any(start <= match.start() < end for start, end in spans)
    ]
    return bool(bindings) and max(bindings)[1]


def _message_reads(script: str) -> list[str]:
    """Each read of a ``.message`` in ``script`` that is not one of
    :data:`OWN_MESSAGE_READS`, and each read of ``error.message`` or
    ``err.message`` whose name a ``catch`` does not bind."""
    return [
        match.group(1)
        for match in MESSAGE_READ.finditer(script)
        if match.group(1) not in OWN_MESSAGE_READS
        or (
            match.group(1) in CAUGHT_NAMES
            and not _bound_by_catch(script, match.group(1), match.start())
        )
    ]


def test_the_message_lint_finds_a_body_read_through_an_error_name():
    """A body that a script names ``error`` is not an Error, so the lint finds
    its message; an Error that a ``catch`` binds passes."""
    caught = (
        "try { go(); } catch (error) {"
        " log(error); log(error, 1); report({ error });"
        " xs.forEach((errors) => errors.length);"
        " const { reading, error: failed } = answer;"
        " for (const row of rows) { send(row, error); }"
        " shown(error.message); }"
    )
    caught_err = "try { go(); } catch (err) { xs.forEach((error) => log(error)); show(err.message); }"
    handler = "go().catch((err) => shown(err.message));"
    bodies = [
        'errors.map((error) => h("li", {}, error.message))',
        caught + " const { error } = await jsonOf(answer); show(error.message);",
        caught + " const { error = null } = body; show(error.message);",
        caught + " const [error] = items; show(error.message);",
        caught + " let first, error = body; show(error.message);",
        caught + " const first = 1, error = body; show(error.message);",
        caught + " rows.map(({ error }) => error.message);",
        caught + " function shown(error) { show(error.message); }",
    ]

    assert [_message_reads(each) for each in (caught, caught_err, handler)] == [[]] * 3
    assert [_message_reads(body)[-1:] for body in bodies] == [["error"]] * len(bodies)


def test_each_workspace_script_reads_a_message_through_refusal_message():
    """A plain error page is not JSON, and a JSON body can hold an empty or a
    non-string message, so a message of this service has one reader:
    ``refusalMessage`` of service_answer.js, which ``messageOf`` calls. The
    lint finds each other read of a ``.message`` in each script of the
    workspace."""
    served = {
        name
        for page, scripts in PAGE_SCRIPTS.items()
        if page not in EVAL_PAGES
        for name in ((scripts,) if isinstance(scripts, str) else scripts)
    } - {"service_answer.js"}
    found = {name: _message_reads(page_javascript(name)) for name in served}
    assert {name: hits for name, hits in found.items() if hits} == {}


def test_the_login_pages_read_each_answer_through_service_answer():
    """The login pages load service_answer.js before their own script, so
    their script reads each answer through ``jsonOf`` and each message
    through ``messageOf`` or ``refusalMessage``: it holds no ``.json()`` and
    no other read of a ``.message``."""
    from webapp.login import _PASSKEY_SCRIPT
    from webapp.page import client_script

    own = _PASSKEY_SCRIPT.split(client_script("passkey.js"), 1)[1]
    assert (re.findall(r"\.json\(\)", own), _message_reads(own)) == ([], [])


def test_each_script_reads_next_through_next_of():
    """Each client script and the login pages' own script read the ``next``
    of an answer only through ``nextOf`` of service_answer.js."""
    found = {
        name: NEXT_READ.findall(script)
        for name, script in _client_and_login_scripts().items()
        if name != "service_answer.js"
    }
    assert {name: hits for name, hits in found.items() if hits} == {}


#: A call of the browser's WebAuthn API.
CREDENTIAL_CALL = re.compile(r"navigator\s*\.\s*credentials\s*\.\s*(?:create|get)\b")

#: The passkey steps of passkey.js whose bodies may call the browser's
#: WebAuthn API, each after ``expected`` reads its options.
PASSKEY_STEPS = ("created", "asserted")


def _without_function(script: str, name: str) -> str:
    """``script`` with the body of ``async function <name>`` removed."""
    start = script.index("{", script.index(f"async function {name}("))
    depth = 0
    for end, char in enumerate(script[start:], start):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            return script[:start] + script[end + 1 :]
    raise AssertionError(f"the body of {name} does not close")


def _credential_calls(scripts: dict[str, str]) -> dict[str, int]:
    """Each script that calls the browser's WebAuthn API outside the passkey
    steps of passkey.js, with the count of its calls."""
    found = {}
    for name, script in scripts.items():
        if name == "passkey.js":
            for step in PASSKEY_STEPS:
                script = _without_function(script, step)
        if calls := len(CREDENTIAL_CALL.findall(script)):
            found[name] = calls
    return found


def _client_and_login_scripts() -> dict[str, str]:
    """Each client script, and the login pages' own script as ``login.py``."""
    from webapp.login import _PASSKEY_SCRIPT
    from webapp.page import client_script

    own = _PASSKEY_SCRIPT.split(client_script("passkey.js"), 1)[1]
    return {name: page_javascript(name) for name in STATIC_SCRIPTS} | {"login.py": own}


def test_only_the_passkey_steps_call_the_browser_webauthn_api():
    """``created`` and ``asserted`` of passkey.js are the only callers of
    ``navigator.credentials.create`` and ``navigator.credentials.get``, so
    ``expected`` reads each set of WebAuthn options before the browser call."""
    scripts = _client_and_login_scripts()

    assert _credential_calls(scripts) == {}
    assert len(CREDENTIAL_CALL.findall(scripts["passkey.js"])) == len(PASSKEY_STEPS)


def test_the_webauthn_lint_finds_a_second_call():
    """A browser call outside the passkey steps, in passkey.js or in another
    script, fails the lint."""
    scripts = _client_and_login_scripts()
    planted = {
        "passkey.js": scripts["passkey.js"]
        + "\nconst again = () => navigator.credentials.get({publicKey: {}});",
        "own_account.js": "navigator.credentials . create({publicKey: {}});",
    }

    assert _credential_calls(planted) == {"passkey.js": 1, "own_account.js": 1}


#: A read of the ``next`` of an answer. A spread such as ``...next`` is not one.
NEXT_READ = re.compile(r"(?<!\.\.)\??\.next\b")


#: Each client component that no page loads, with the test that mounts it.
#: A page that loads one names it in :data:`PAGE_SCRIPTS`.
COMPONENT_SCRIPTS = {
    "reading_editor.js": "tests/test_browser.py",
}

#: Every client script the apps serve or mount, as :data:`PAGE_SCRIPTS` and
#: :data:`COMPONENT_SCRIPTS` name them.
#: :func:`~tests.test_reader_lints.test_every_client_script_belongs_to_a_page`
#: holds the set to the files in ``webapp/static``.
STATIC_SCRIPTS = sorted(
    {
        *COMPONENT_SCRIPTS,
        *(
            name
            for value in PAGE_SCRIPTS.values()
            for name in ((value,) if isinstance(value, str) else value)
        ),
    }
)


@pytest.mark.parametrize("script", sorted(COMPONENT_SCRIPTS))
def test_a_component_script_is_mounted_by_its_test(script):
    """A component that no page loads is mounted by the test it names, so
    the script is live code."""
    test = (REPO_ROOT / COMPONENT_SCRIPTS[script]).read_text(encoding="utf-8")
    assert f"client_script('{script}')" in test


def test_the_reading_editor_knows_each_value_of_a_reading():
    """``reading_editor.js`` has a row for each element type, each
    direction, each kind of a data flow end, each kind of an open end and
    each origin of :mod:`katra.readings`, and a value with no row throws when
    the editor mounts."""
    from katra.readings import (
        Direction,
        DrawnKind,
        ElementType,
        EndKind,
        ItemOrigin,
    )

    tables = {
        "TYPES": ElementType,
        "DIRECTIONS": Direction,
        "ENDS": EndKind,
        "DRAWN": DrawnKind,
        "ORIGINS": ItemOrigin,
    }
    for table, values in tables.items():
        assert _table_keys("reading_editor.js", table) == set(get_args(values))


#: Each script that calls ``.json()``, with the count of its calls and the
#: count of them that have no ``.catch(`` directly on them. ``jsonOf`` of
#: service_answer.js is the one read, and each page that reads a refusal
#: loads that script.
JSON_READS: dict[str, tuple[int, int]] = {
    "service_answer.js": (1, 0),
}


def test_each_script_reads_json_through_json_of():
    """An answer of a proxy can be a plain page, and ``.json()`` of it throws.
    The lint counts each ``.json()`` of each script, and each one with no
    catch, against :data:`JSON_READS`. A script with no row holds none, and a
    row holds no more than its script does."""
    found = {}
    for name in STATIC_SCRIPTS:
        script = page_javascript(name)
        reads = len(re.findall(r"\.json\(\)", script))
        bare = len(re.findall(r"\.json\(\)(?!\s*\.catch\()", script))
        if reads:
            found[name] = (reads, bare)
    assert found == JSON_READS


#: A call of the browser's own ``confirm``: a bare call, or a call through
#: ``window``, ``globalThis`` or ``self``, by a dot or by a quoted key. A
#: method of another object, such as ``passkeys.confirm``, and the
#: declaration of a function of that name are not the browser's.
NATIVE_CONFIRM = re.compile(
    r"(?<![\w.$\]])(?<!function )confirm\s*\("
    r"|\b(?:window|globalThis|self)\s*"
    r"(?:\.\s*confirm|\[\s*([\"'])confirm\1\s*\])\s*\("
)


def test_the_confirm_lint_finds_each_spelling_of_the_native_call():
    calls = [
        'confirm("x")',
        "if (!confirm (a)) return;",
        "window.confirm(a)",
        "window . confirm(a)",
        "globalThis.confirm(a)",
        "self.confirm(a)",
        'window["confirm"](a)',
        "window['confirm'](a)",
        "globalThis[ 'confirm' ](a)",
    ]
    others = [
        "await passkeys.confirm();",
        "this.confirm(a)",
        "async function confirm() {}",
        "confirmAction({title})",
        "sendConfirm(dfd)",
        "return {post, confirm, add};",
        'rows["confirm"](a)',
    ]

    assert [bool(NATIVE_CONFIRM.search(call)) for call in calls] == [True] * len(calls)
    assert [NATIVE_CONFIRM.search(other) for other in others] == [None] * len(others)


def test_no_script_calls_the_native_confirm():
    """A page asks before an action that deletes or ends something saved
    through ``confirmAction`` of confirm_dialog.js. The browser's own
    ``confirm`` has another look, and a page cannot name its buttons. The
    lint reads each client script and the login pages' own script."""
    found = {
        name: [match[0] for match in NATIVE_CONFIRM.finditer(script)]
        for name, script in _client_and_login_scripts().items()
    }
    assert {name: calls for name, calls in found.items() if calls} == {}


#: A ``<script>`` block a page template is allowed to fill itself. Each one
#: holds values rather than code: a page's injected values keep their escape
#: at the template, where :func:`~webapp.page.script_json` decides how each is
#: spelled, and only the code moves to a file.
#:
#: Two shapes, and both are rules rather than a list of blessed names. A block
#: of ``const NAME = <!--field-->;`` lines is a page's injected values. A block
#: that is one placeholder and nothing else is a payload
#: (``<!--report-->``, ``<!--units-->``) or the code slot (``<!--script-->``).
#: A table of individual names would need an entry per payload, and a new
#: payload would fail a check that has nothing to say about it.
_VALUE_BLOCK = re.compile(r"^\s*(?:const \w+ = <!--\w+-->;\s*)+$")
_PAYLOAD_BLOCK = re.compile(r"^\s*<!--\w+-->\s*$")


@pytest.mark.parametrize("source", sorted(PAGE_SCRIPTS))
def test_a_page_template_carries_no_script_body(source):
    """A page's code lives in ``webapp/static``, never in a Python string.

    A script inside a template is readable only as a string, so the only
    assertion available over one is how it is spelled. In a file it is
    JavaScript that a linter can parse and ``node`` can run.

    Two block shapes stay legal, and both are stated as shapes rather than as
    a list of names. A block of nothing but ``const NAME = <!--field-->;``
    lines is the page's injected values, which keep their escape at the
    template. A block that is one ``<!--name-->`` placeholder and nothing else
    is the code slot :func:`~webapp.page.render` fills from a file, or a JSON
    payload it fills through :func:`~webapp.page.script_json`.
    """
    blocks = re.findall(
        # Anchored to the start of a line, which is where a template opens one.
        # Prose in these modules names ``<script>`` while explaining what goes
        # in one, and an unanchored pattern reads that as a block.
        r"^<script[^>]*>(.*?)</script>",
        Path(source).read_text(encoding="utf-8"),
        re.DOTALL | re.MULTILINE,
    )
    written = [
        block
        for block in blocks
        if not _PAYLOAD_BLOCK.fullmatch(block) and not _VALUE_BLOCK.fullmatch(block)
    ]
    assert written == [], (
        f"{source} writes a script block of its own. Move the code to"
        " webapp/static and fill the page's <!--script--> slot through"
        " page.client_script, so a linter and a test can read it."
    )


#: The pages that take an answer, and what builds an answer's input. Each
#: marker is a piece of an answer input that only the shared builder spells.
ANSWER_PAGES = ("report_view.js", "first_run.js", "question_list.js")
ANSWER_BUILDERS = ("answerEditor(", "facetSelect(")
ANSWER_INPUT_MARKERS = (
    "FACET_CHOICES",
    '"There is none"',
    '"A mechanism, in my own words:"',
    "` ${DONT_KNOW_WORDS}`",
    "datalist",
    "offersDontKnow",
)


def test_no_page_gives_a_finding_absent_from_needs_a_default():
    """``FactQuestion.to_json`` sends each waiting finding's facets as
    ``needed_facets`` reads them, so no page decides what a finding that
    names no facet needs."""
    for page in ANSWER_PAGES:
        source = page_javascript(page)
        assert not re.search(r"\.needs\s*\|\||!facets\.length", source), page


@pytest.mark.parametrize("page", ANSWER_PAGES)
def test_a_page_builds_an_answer_input_with_the_shared_builder(page):
    """Two answer editors keep two sets of rules, so there is one builder.

    Each page calls ``answer_editor.js`` for its inputs and spells no piece of
    one itself; what differs between the pages is an argument to the builder.
    """
    javascript = page_javascript(page)
    shared = page_javascript("answer_editor.js")

    assert any(b in javascript for b in ANSWER_BUILDERS)
    assert [m for m in ANSWER_INPUT_MARKERS if m not in shared] == []
    assert [m for m in ANSWER_INPUT_MARKERS if m in javascript] == [], (
        f"{page} builds a piece of an answer input itself. Build it with"
        " answerEditor or facetSelect in webapp/static/answer_editor.js."
    )


#: The rules the question list's pages share, each with the pages that read
#: it. question_list.js defines each one.
SHARED_ROW_RULES: dict[str, tuple[str, ...]] = {
    "questionKey": ("report_view.js", "first_run.js"),
    "rowKey": ("report_view.js", "first_run.js"),
    "sameAnswer": ("first_run.js",),
    "changedPart": ("question_list.js", "report_view.js"),
    "linkAnswerText": ("report_view.js", "first_run.js"),
    "keyRef": ("question_list.js", "first_run.js"),
    "shareKey": ("question_list.js", "first_run.js"),
    "sharesByKey": ("report_view.js", "first_run.js"),
    "boxShares": ("question_list.js", "report_view.js", "first_run.js"),
    "otherShares": ("report_view.js", "first_run.js"),
    "partOverShare": ("question_list.js",),
    "answersOfOthers": ("question_list.js",),
    "ownBeside": ("question_list.js",),
    "withHeld": ("question_list.js",),
    "nextRequest": ("report_view.js", "first_run.js"),
    "clash": ("first_run.js",),
    "holdsAnswer": ("first_run.js",),
    "coveredCount": ("question_list.js", "first_run.js"),
    "shareChanged": ("question_list.js",),
    "sameShare": ("question_list.js", "first_run.js"),
    "shareable": ("question_list.js",),
    "elementTag": ("question_list.js", "report_analyses.js", "report_view.js"),
}


@pytest.mark.parametrize("rule", SHARED_ROW_RULES)
def test_a_row_rule_is_defined_once_and_read_by_its_pages(rule):
    """A row's key, a share's key and whether two answers are one answer have
    one definition.

    question_list.js holds it, and each page that needs it calls it, because
    two copies drift.
    """
    definitions = [
        page for page in STATIC_SCRIPTS if f"const {rule} = " in page_javascript(page)
    ]

    assert definitions == ["question_list.js"], (
        f"{rule} is defined in {definitions}; define it once, in question_list.js."
    )
    for page in SHARED_ROW_RULES[rule]:
        assert f"{rule}(" in page_javascript(page), f"{page} does not call {rule}"


#: A read of a question's key by position: an index into a key, or a key
#: unpacked into names. A string key that a method splits is no question's key.
_KEY_BY_POSITION = re.compile(r"\bkey\s*\[|\[[\w\s,]*\]\s*=\s*[\w.]*\bkey\b(?!\s*\.)")

#: The definitions that read a key by position, both through ``KEY_FIELDS``:
#: ``keyRef`` names each part, and ``withElement`` writes a key in that order.
_KEY_LAYOUT = re.compile(
    r"^const (?:keyRef|withElement) = .*?;$", re.DOTALL | re.MULTILINE
)


def test_a_key_is_read_by_position_only_through_key_fields():
    """``keyRef`` is the one reader of which part of a key is which. A page
    that reads ``key[1]`` itself is a second reader of ``UNKNOWN_KEY_FIELDS``,
    and it reads the wrong part once the order moves."""
    layout = _KEY_LAYOUT.findall(page_javascript("question_list.js"))
    found = [
        (name, match)
        for name in STATIC_SCRIPTS
        for match in _KEY_BY_POSITION.findall(
            _KEY_LAYOUT.sub("", page_javascript(name))
        )
    ]

    assert len(layout) == 2 and all(_KEY_BY_POSITION.search(rule) for rule in layout)
    assert not found, (
        f"{found} read a question's key by position. Read it by name with keyRef."
    )


def test_the_key_position_lint_sees_a_positional_read():
    """A positive check on the lint above."""
    reads = "const attribute = row.q.key[1];\nconst [element] = q.key;\n"

    assert len(_KEY_BY_POSITION.findall(reads)) == 2


def run_list_rules(program: str) -> object:
    """The JSON ``program`` prints, run in node after the rules
    question_list.js shares with both pages.

    Skipped where ``node`` is absent.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH to run the page's script")
    javascript = page_javascript("question_list.js")
    rules = javascript[javascript.index("const questionKey = ") :]
    editor = page_javascript("answer_editor.js").splitlines()
    helpers = ("const onlyNote = ", "const withDetail = ")
    rules += "\n".join(line for line in editor if line.startswith(helpers)) + "\n"
    done = subprocess.run(
        [node, "-"], input=rules + program, capture_output=True, text=True, check=True
    )
    return json.loads(done.stdout)


def test_the_page_reads_a_key_and_a_share_as_the_service_does():
    """``keyRef``, ``shapeOf`` and ``sharesByKey`` in question_list.js are
    second readers of ``UNKNOWN_KEY_FIELDS`` and :class:`SharedAnswer`,
    because the page reads a served key. Each is put to both."""
    question = next(iter(QUESTION_KINDS))
    shares = [
        SharedAnswer(
            answer=FactAnswer(key=("", "authentication", "", "", "", ""), value="mTLS"),
            covers=("flow:a>b", "process:api"),
        ),
        SharedAnswer(
            answer=FactAnswer(key=("", "", "", "", question, ""), value="yes"),
            covers=("datastore:db",),
        ),
    ]
    served = [share.model_dump(mode="json") for share in shares]
    keys = [key for share in shares for key in sorted(share.keys())]
    page = run_list_rules(
        f"const shares = {json.dumps(served)};\n"
        f"const keys = {json.dumps(keys)};\n"
        "console.log(JSON.stringify({\n"
        "  fields: KEY_FIELDS,\n"
        "  refs: keys.map(keyRef),\n"
        "  shapes: keys.map(shapeOf),\n"
        "  covered: shares.map((share) => [...sharesByKey([share]).keys()]"
        ".map((key) => JSON.parse(key)).sort()),\n"
        "}));"
    )

    assert page == {
        "fields": list(UNKNOWN_KEY_FIELDS),
        "refs": [
            {field: getattr(key_ref(key), field) for field in UNKNOWN_KEY_FIELDS}
            for key in keys
        ],
        "shapes": [list(share.shape) for share in shares for _ in share.covers],
        "covered": [sorted(map(list, share.keys())) for share in shares],
    }


def test_the_page_merges_an_answer_as_the_service_does():
    """``answeredOver``, ``withoutShare`` and ``withoutPart`` in question_list.js are
    second readers of :func:`merged_facts`, :func:`kept_after` and
    :func:`without_part`, because the page works out what a request with a lost
    response left. Each pair of answers is put to both."""
    key = ("datastore:db", "", "", "", "stored-copy-access", "")
    told = [
        {"value": "yes"},
        {"value": "no"},
        {"facets": {"encrypted": "yes"}},
        {"facets": {"encrypted": "no", "restricted": "yes"}},
        {"facets": {}},
    ]
    answers = [
        FactAnswer.model_validate({"key": key, "detail": note, **one})
        for one in told
        for note in ("", "we checked it", "since May")
    ]
    given = [
        (held, new)
        for held in (None, *(one for one in answers if not one.takes_note))
        for new in answers
    ]
    # A share goes only from an answer that it wrote.
    written = [
        (merged_facts([held] if held else [], [share])[0], share)
        for held, share in given
        if not share.takes_note
    ]

    held_facts = [one for one in answers if not one.takes_note]
    taken = [
        (held, facets)
        for held in held_facts
        for facets in ([], ["encrypted"], ["encrypted", "restricted"])
        if held.facets or not facets
    ]

    def parts(answer: FactAnswer | None) -> dict | None:
        if answer is None:
            return None
        said = answer.value if answer.facets is None else answer.facets
        return {"said": said, "detail": answer.detail}

    def served(pairs) -> str:
        return json.dumps(
            [[one and one.model_dump(mode="json") for one in pair] for pair in pairs]
        )

    page = run_list_rules(
        "const parts = (answer) => (!answer ? null"
        " : { said: answer.facets || answer.value, detail: answer.detail || '' });\n"
        "console.log(JSON.stringify({\n"
        f"  over: {served(given)}.map(([held, one]) => parts(answeredOver(held, one))),\n"
        f"  left: {served(written)}"
        ".map(([held, answer]) => parts(withoutShare(held, { answer }))),\n"
        f"  gone: {json.dumps([[one.model_dump(mode='json'), at] for one, at in taken])}"
        ".map(([held, takes]) => parts(withoutPart(held, takes))),\n"
        "}));"
    )

    merged = [merged_facts([held] if held else [], [new]) for held, new in given]
    assert page["over"] == [parts(one[0] if one else None) for one in merged]
    assert page["left"] == [parts(kept_after(held, share)) for held, share in written]
    assert page["gone"] == [parts(without_part(held, at)) for held, at in taken]


#: Every script the two pages that take answers load.
QUESTION_KEY_PAGES = (*ANSWER_PAGES, "answer_editor.js", "workspace.js", "sidebar.js")


@pytest.mark.parametrize("page", QUESTION_KEY_PAGES)
def test_a_question_key_is_spelled_by_question_key_only(page):
    """Every page map keys a question through ``questionKey``.

    A ``JSON.stringify`` of a key beside it is a second reader of the one
    rule, and a finding's link then misses the row it names.
    """
    spellings = re.findall(r"JSON\.stringify\([^()]*[kK]ey\)", page_javascript(page))
    definition = ["JSON.stringify(key)"] if page == "question_list.js" else []

    assert spellings == definition, f"{page} spells a question key as {spellings}"


@pytest.mark.parametrize("page", STATIC_SCRIPTS)
def test_a_key_and_a_share_are_read_by_the_shared_rules_only(page):
    """``keyRef`` is the one reader of which part of a key is which, and
    ``coveredCount`` the one count of a share's elements.

    An index or a slice of a key beside ``keyRef`` reads the layout a second
    time. The rules in question_list.js read a key part by name, so the lint
    holds for that file too.
    """
    javascript = page_javascript(page)
    positions = re.findall(r"\bkey\[[0-5]\]|\bkey\.slice\(", javascript)
    counts = re.findall(r"\.covers\.length", javascript)

    assert positions == [], f"{page} reads a key by position; read it with keyRef"
    if page != "question_list.js":
        assert counts == [], f"{page} counts a share's elements; call coveredCount"


def test_the_shared_modules_load_before_the_page_script_that_draws_the_list():
    """``first_run.js`` and ``report_view.js`` call ``questionList`` as they
    load, so ``question_list.js`` and ``answer_editor.js`` come first on each
    page. ``answer_editor.js`` reads ``questionKey`` and ``workspace.js`` reads
    ``indexGroups`` inside a function, so neither needs to load after
    ``question_list.js``.
    """
    served = [
        re.findall(r'"(\w+\.js)"', block)
        for module in ("report_page.py", "analysis_form.py")
        for block in re.findall(
            r"client_scripts\(([^)]*)\)",
            (REPO_ROOT / "webapp" / module).read_text(encoding="utf-8"),
        )
    ]
    lists = [names for names in served if "question_list.js" in names]

    assert [names[-1] for names in lists] == ["report_view.js", "first_run.js"]
    for names in lists:
        for shared in ("answer_editor.js", "question_list.js"):
            assert names.index(shared) < names.index(names[-1]), names


def test_the_link_group_heading_is_spelled_once():
    """The heading over the link questions has one spelling, in
    ``question_list.js``, and each page and the export read it there."""
    heading = "Match each user, team or account to an element of your system"
    spelled = {
        name: page_javascript(name).count(heading)
        for name in STATIC_SCRIPTS
        if heading in page_javascript(name)
    }

    assert spelled == {"question_list.js": 1}
    for page in ("report_view.js", "first_run.js"):
        assert "LINK_GROUP_HEADING" in page_javascript(page), page


#: The pages that word a count, each loaded beside ``answer_editor.js``.
COUNTED_PAGES = (
    "report_analyses.js",
    "report_view.js",
    "first_run.js",
    "question_list.js",
    "workspace.js",
)


@pytest.mark.parametrize("page", COUNTED_PAGES)
def test_a_count_of_one_is_worded_by_counted_only(page):
    """A ternary on a count of one is ``counted``'s own rule (#1878).

    A page that spells the singular itself is a second reader, and reads
    "1 units" where the two drift.
    """
    assert re.findall(r"=== 1 \?", page_javascript("answer_editor.js")) == ["=== 1 ?"]
    assert re.findall(r"=== 1 \?.*", page_javascript(page)) == [], (
        f"{page} words a count of one itself; word it with counted."
    )


def test_a_finding_anchor_is_spelled_once():
    """``findingId`` is the one spelling of a finding's anchor; a link built by
    hand beside it reaches nothing once the spelling moves."""
    assert viewer_javascript().count("finding-${") == 1


def test_the_question_index_is_built_once_for_both_pages():
    """``indexGroups`` in ``question_list.js`` builds the index on the report
    page and on the first-run page: it hides a box with no row that shows and
    counts the rows of each box that does. A page keeps only its click."""
    defined = [
        name
        for name in STATIC_SCRIPTS
        if "const indexGroups = " in page_javascript(name)
    ]
    spelled = [
        name for name in STATIC_SCRIPTS if "question-group-" in page_javascript(name)
    ]

    assert defined == spelled == ["question_list.js"]
    for page in ("report_view.js", "workspace.js"):
        assert "indexGroups(" in page_javascript(page), page


class TestTheReportPageGetsARowPerUnit:
    """#659 F18: grouped counts say how much, and never which or on what grounds."""

    def _asvs_report(self):
        """A sound ASVS report, built the way ``assemble`` builds one."""
        from tests.test_structural_readers import sound_report

        return sound_report("asvs")

    def test_every_unit_carries_the_standards_own_words(self):
        from webapp.report_page import unit_rows

        report = self._asvs_report()
        (block,) = [b for b in report.analyses if b.framework == "asvs"]

        rows = unit_rows(report)["asvs"]

        assert len(rows) == len(block.scope) + len({c.id for c in block.all_claims()})
        assert all(row["text"].startswith("Verify that") for row in rows)

    def test_the_rows_sort_into_the_standards_own_order(self):
        from webapp.report_page import unit_rows

        rows = unit_rows(self._asvs_report())["asvs"]
        units = [row["unit"] for row in rows]

        # Numeric, so V6.2.10 follows V6.2.9 rather than V6.2.1.
        assert units == sorted(
            units, key=lambda u: [int(p) for p in u.lstrip("V").split(".")]
        )

    def test_a_claim_names_the_unit_it_rules_on(self):
        from webapp.report_page import unit_rows

        report = self._asvs_report()
        (block,) = [b for b in report.analyses if b.framework == "asvs"]
        ruled = {row["unit"]: row["claim_id"] for row in unit_rows(report)["asvs"]}

        for claim in block.all_claims():
            unit = claim.id.split("-", 1)[1]
            assert ruled[f"V{unit}"] == claim.id

    def test_a_framework_with_an_open_claim_set_gets_no_rows(self):
        """STRIDE names no unit and quotes no catalog, so the page draws no table."""
        from tests.factories import sample_report, sample_threat
        from webapp.report_page import unit_rows

        report = sample_report(threats=[sample_threat()])

        assert unit_rows(report) == {"stride": []}

    def test_the_payload_reaches_the_page_escaped(self):
        from tests.factories import sample_report, sample_threat

        report = sample_report(threats=[sample_threat(title="</script>")])
        html = render_report(
            report,
            report_state(report),
            previous=None,
            parent=None,
            controls=(),
            recent_login=None,
            runnable=(),
            brand=DEFAULT_BRAND,
            adds=None,
            joined=ALONE,
            certified_only=False,
        ).html

        payload = re.search(
            r'<script type="application/json" id="units"[^>]*>(.*?)</script>',
            html,
            re.DOTALL,
        )
        assert payload is not None
        assert "</script>" not in payload.group(1)


def test_a_ruling_that_a_unit_does_not_apply_sits_on_the_units_row():
    """An `evidence` rejection rules on the unit its draft names, so the page
    shows it as "Excluded by review" on the requirement's row and keeps it out of
    the dismissed list. Only a block that answers in units reads it so: for an
    open-set framework an `evidence` rejection is a draft that failed on its
    own substance, and the page has no row to hang it on. The page draws into
    a DOM, so this holds the script's text to the rule the way the other page
    lints do."""
    from webapp.page import client_script

    script = client_script("report_analyses.js")
    assert "Object.hasOwn(UNIT_RULING, rulingStep(c))" in script
    assert "answersInUnits(block) &&" in script, "gated on the block answering in units"
    assert (
        "UNIT_RULING[rulingStep(claim)]"
        in script.split("function unitTable")[1].split("function renderBlock")[0]
    ), "the requirement row reads the words of the step that ruled"
    assert "block.rejected_claims.filter(c => !rulesOnUnit(block, c))" in script, (
        "the dismissed list is the rest"
    )
    assert "ruled out by review" in script.split("function frameworkNotes")[1], (
        "the analysis notes count the rulings, which exist only where units do"
    )


def test_a_run_whose_runner_cannot_be_built_names_the_setting(tiers, caplog):
    """A run's graph is built on first use. A missing credential then raises
    before the job is admitted: the page gets a fixed message, and the log
    names the setting and never its value (OWASP A10).
    """
    from dataclasses import replace

    message = "vendor 'vertex' needs KATRA_VERTEX_PROJECT; it is unset or empty"

    def unconfigured(selection, entry):
        raise ProviderAuthError(message)

    startup = Startup(
        settings=replace(stub_settings(), runner_for=unconfigured),
        carried_frameworks=CARRIED,
        loaded=tiers,
        error=None,
    )
    client = TestClient(create_app(startup), base_url=LOOPBACK)
    response = client.post("/analyze", json=posted("A"), headers=SAME_ORIGIN)

    assert response.status_code == 503
    assert "configuration is incomplete" in response.json()["message"]
    assert "KATRA_VERTEX_PROJECT" not in response.text
    assert message in caplog.text
    assert client.get("/workspace/runs").json() == []


def _driver_apps(tiers):
    from tests.test_api import make_client

    client, _ = make_client()
    return {"api": client.app, "webapp": create_app(startup_for(tiers))}


def _raised_by(module) -> set[type[Exception]]:
    """Each exception class that ``module`` raises by name: a ``raise X(...)``,
    and a bare ``raise`` in a handler that names the classes it passes on. A
    handler of ``Exception`` or ``BaseException`` passes on each error and
    names no refusal."""
    import ast
    import inspect

    def names(node: ast.expr | None) -> list[str]:
        if isinstance(node, ast.Call):
            node = node.func
        if isinstance(node, ast.Tuple):
            return [name for item in node.elts for name in names(item)]
        return [node.id] if isinstance(node, ast.Name) else []

    raised: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Raise) and node.exc is not None:
            raised.update(names(node.exc))
        elif isinstance(node, ast.ExceptHandler) and any(
            isinstance(line, ast.Raise) and line.exc is None for line in node.body
        ):
            raised.update(names(node.type))
    return {getattr(module, name) for name in raised - {"Exception", "BaseException"}}


#: The refusals that only the answer operations raise (``answer`` and
#: ``amend``), which only the web app serves (ADR 0146).
_ANSWER_REFUSALS = frozenset({AlreadyResumed})


def test_both_drivers_answer_every_refusal_of_the_module(tiers):
    """A driver answers a refusal that it does not handle with a 500, so each
    driver holds a handler for every exception the module exports or raises.
    The ``/v1`` driver serves no answer operation, so it needs no handler for
    a refusal that only those operations raise."""
    import katra.job_answers as module

    exported = {
        held
        for held in (getattr(module, name) for name in module.__all__)
        if isinstance(held, type) and issubclass(held, Exception)
    }
    refusals = exported | _raised_by(module)
    assert exported, "the module exports no refusal: the scan read nothing"
    assert refusals > exported, "the module passes no refusal on: the scan read nothing"
    assert set(JOB_REFUSAL_STATUS) <= refusals, "a row names no refusal of the module"
    assert _ANSWER_REFUSALS <= refusals
    needed = {"api": refusals - _ANSWER_REFUSALS, "webapp": refusals}
    for driver, app in _driver_apps(tiers).items():
        missing = needed[driver] - set(app.exception_handlers)
        assert not missing, f"{driver} has no handler for {missing}"


def test_the_first_run_belongs_to_the_account_of_the_session(tiers):
    """Before its first run the account owns nothing, and every run reads as
    missing; the run that it starts belongs to its account."""
    startup = startup_for(tiers)
    workspace = Workspace(store=memory_store())
    client = TestClient(create_app(startup, workspace), base_url=LOOPBACK)

    assert client.get("/workspace/runs").json() == []
    assert client.get("/workspace/runs/job-missing").status_code == 404

    run_id = run_to_completion(client)

    assert asyncio.run(workspace.store.get(run_id)).owner_id == WEB_OWNER
    assert [run["run"] for run in client.get("/workspace/runs").json()] == [run_id]


@pytest.mark.parametrize(
    "name", ["workspace.html", "settings.html", "report_view.html"]
)
def test_every_workspace_page_takes_the_one_sidebar(name):
    """Each page fills the shared sidebar and carries no copy of its own, so
    the copies cannot drift apart."""
    template = (REPO_ROOT / "webapp" / name).read_text(encoding="utf-8")
    assert "<!--sidebar-->" in template
    assert 'id="sidebar-navigation"' not in template


class TestOwnerFilesInAnAnalysis:
    """ADR 0119: ``/analyze`` copies each chosen Owner File into the job."""

    TEXT = "Ana: the API uses mTLS."

    def client_with_a_file(self, tiers) -> tuple[TestClient, OwnerFile]:
        store = memory_store()
        asyncio.run(seed_account(store, WEB_OWNER))
        file = OwnerFile.create(
            owner_id=WEB_OWNER,
            name="Kickoff call",
            kind="transcript",
            text=self.TEXT,
        )
        added = asyncio.run(store.add_file(file, self.TEXT, limit=100))
        assert added == "added"
        app = create_app(startup_for(tiers), workspace=Workspace(store=store))
        return TestClient(app, base_url=LOOPBACK), file

    def test_a_reopened_analysis_lists_each_copy_and_keeps_its_text_out(self, tiers):
        client, file = self.client_with_a_file(tiers)
        body = posted("A web app.") | {"owner_files": [file.id]}
        started = client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert started.status_code == 200, started.text
        run = started.json()["run"]
        client.get(f"/events/{run}")
        page = client.get(f"/workspace/runs/{run}").json()
        assert page["files_used"] == [{"label": "Kickoff call", "note": "transcript"}]
        assert page["description"] == "A web app."

    def test_a_file_that_is_gone_is_refused_with_one_sentence(self, tiers):
        client, _ = self.client_with_a_file(tiers)
        body = posted("A web app.") | {"owner_files": ["file-" + "0" * 32]}
        refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert refused.status_code == 400
        assert refused.json()["message"] == OWNER_FILE_GONE

    @pytest.mark.parametrize(
        "owner_files", [["job-" + "0" * 32], ["file-" + "0" * 32 + "x"], "file-0"]
    )
    def test_a_malformed_id_is_refused_by_the_body(self, tiers, owner_files):
        client, _ = self.client_with_a_file(tiers)
        body = posted("A web app.") | {"owner_files": owner_files}
        assert (
            client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 400
        )


class TestReadingsInAnAnalysis:
    """ADRs 0162, 0164: ``/analyze`` builds a ``diagram`` Source from the ID
    of a confirmed reading, and refuses a submitted typed DFD."""

    def client_with_a_reading(self, tiers) -> tuple[TestClient, Any, str]:
        store = memory_store()
        asyncio.run(seed_account(store, WEB_OWNER))
        row = reading_row(WEB_OWNER)
        asyncio.run(kept_reading(store, row))
        app = create_app(startup_for(tiers), workspace=Workspace(store=store))
        return TestClient(app, base_url=LOOPBACK), store, row.id

    def test_the_server_builds_the_source_from_the_reading_id(self, tiers):
        client, store, reading_id = self.client_with_a_reading(tiers)
        body = posted("A web app.") | {"readings": [reading_id]}
        started = client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert started.status_code == 200, started.text
        run = started.json()["run"]
        sources = asyncio.run(store.sources(run, WEB_OWNER))
        assert [(s.kind, s.label) for s in sources] == [
            ("description", "Pasted description"),
            ("diagram", "Whiteboard"),
        ]
        assert sources[1].reading is not None
        client.get(f"/events/{run}")
        page = client.get(f"/workspace/runs/{run}").json()
        assert page["description"] == "A web app."

    def test_a_reopened_analysis_lists_each_reading_from_its_own_copy(self, tiers):
        """A reading of a Files image and a reading of a direct upload both
        show under "Files used", and a later new reading or delete in Files
        changes nothing there (ADR 0119)."""
        client, store, direct_id = self.client_with_a_reading(tiers)
        image = held_image(store, WEB_OWNER, name="Network diagram")
        filed = reading_row(WEB_OWNER, owner_file_id=image.id)
        asyncio.run(kept_reading(store, filed))
        body = posted("A web app.") | {"readings": [filed.id, direct_id]}
        started = client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert started.status_code == 200, started.text
        run = started.json()["run"]
        client.get(f"/events/{run}")
        listed = [
            {"label": "Network diagram", "note": "Read from an image"},
            {"label": "Whiteboard", "note": "Read from an image"},
        ]
        assert client.get(f"/workspace/runs/{run}").json()["files_used"] == listed

        draft = reading_row(WEB_OWNER, state="draft", owner_file_id=image.id)
        asyncio.run(store.add_reading(draft))
        again = asyncio.run(
            store.confirm_reading(
                draft.id,
                image.id,
                WEB_OWNER,
                draft.dfd,
                confirmed_by=WEB_OWNER,
                now=datetime.now(UTC),
            )
        )
        assert again is not None
        assert client.get(f"/workspace/runs/{run}").json()["files_used"] == listed
        assert asyncio.run(store.delete_file(image.id, WEB_OWNER))

        page = client.get(f"/workspace/runs/{run}").json()
        assert page["files_used"] == listed
        assert page["description"] == "A web app."

    def test_a_submitted_typed_dfd_is_refused(self, tiers):
        client, _, _ = self.client_with_a_reading(tiers)
        forged = reading_source().model_dump(mode="json")
        body = posted("A web app.")
        body["sources"].append(forged)
        refused = client.post("/analyze", json=body, headers=SAME_ORIGIN)
        assert refused.status_code == 400
        assert "reading" in refused.json()["message"]

    @pytest.mark.parametrize(
        "readings", [["file-" + "0" * 32], ["reading-" + "0" * 32 + "x"], "reading-0"]
    )
    def test_a_malformed_id_is_refused_by_the_body(self, tiers, readings):
        client, _, _ = self.client_with_a_reading(tiers)
        body = posted("A web app.") | {"readings": readings}
        assert (
            client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 400
        )


class TestEmojiAtUpload:
    """Each upload path that stores a source removes each emoji first, and
    the answer counts the emoji for the page (#2600)."""

    PICTURED = "Ana: the API \U0001f512 uses mTLS \U0001f44d\U0001f3fd."
    PLAIN = "Ana: the API  uses mTLS ."

    def client_and_store(self, tiers):
        store = memory_store()
        asyncio.run(seed_account(store, WEB_OWNER))
        app = create_app(startup_for(tiers), workspace=Workspace(store=store))
        return TestClient(app, base_url=LOOPBACK), store

    def test_a_file_upload_stores_the_text_with_no_emoji(self, tiers):
        client, store = self.client_and_store(tiers)
        added = client.post(
            "/workspace/files", json=uploaded(text=self.PICTURED), headers=SAME_ORIGIN
        )
        assert added.status_code == 201, added.text
        view = added.json()
        assert view["removed_emoji"] == 2
        _, text = asyncio.run(store.file_text(view["id"], WEB_OWNER))
        assert text == self.PLAIN
        assert view["size_bytes"] == len(self.PLAIN.encode())

    def test_a_file_of_only_emoji_is_refused_as_no_text(self, tiers):
        client, _ = self.client_and_store(tiers)
        refused = client.post(
            "/workspace/files",
            json=uploaded(text="\U0001f512 \U0001f44d"),
            headers=SAME_ORIGIN,
        )
        assert refused.status_code == 400
        assert "no text" in refused.json()["message"]
        assert client.get("/workspace/files").json() == []

    def test_an_analysis_stores_its_sources_with_no_emoji(self, tiers):
        client, _ = self.client_and_store(tiers)
        started = client.post(
            "/analyze", json=posted(self.PICTURED), headers=SAME_ORIGIN
        )
        assert started.status_code == 200, started.text
        assert started.json()["removed_emoji"] == 2
        run = started.json()["run"]
        client.get(f"/events/{run}")
        assert client.get(f"/workspace/runs/{run}").json()["description"] == (
            self.PLAIN
        )

    def test_a_copy_of_an_owner_file_loses_its_emoji(self, tiers):
        """A file that the store holds with an emoji, from before the removal,
        reaches the job with no emoji."""
        client, store = self.client_and_store(tiers)
        file = OwnerFile.create(
            owner_id=WEB_OWNER,
            name="Kickoff call",
            kind="transcript",
            text=self.PICTURED,
        )
        assert asyncio.run(store.add_file(file, self.PICTURED, limit=100)) == "added"
        body = posted("A web app.") | {"owner_files": [file.id]}

        started = client.post("/analyze", json=body, headers=SAME_ORIGIN)

        assert started.status_code == 200, started.text
        assert started.json()["removed_emoji"] == 2
        record = asyncio.run(store.get(started.json()["run"]))
        assert [source.text for source in record.sources if source.owner_file_id] == [
            self.PLAIN
        ]

    def test_an_analysis_with_no_emoji_counts_none(self, client):
        started = client.post(
            "/analyze", json=posted("A web app."), headers=SAME_ORIGIN
        )
        assert started.json()["removed_emoji"] == 0

    def test_a_source_of_only_emoji_is_refused(self, tiers):
        client, _ = self.client_and_store(tiers)
        refused = client.post(
            "/analyze", json=posted("\U0001f512\U0001f44d"), headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        assert "holds only emoji" in refused.json()["message"]


def uploaded(name: str = "Kickoff call.vtt", **changes) -> dict:
    """The body the Files page sends for a plain text upload."""
    return {
        "name": name,
        "kind": "transcript",
        "format": "text/plain",
        "text": "Ana: the API uses mTLS.",
    } | changes


class TestTheFilesRoutes:
    """The Files section's routes (ADR 0118, #2062)."""

    def test_the_page_is_served_under_a_strict_policy(self, client):
        page = client.get("/files")
        assert page.status_code == 200
        policy = page.headers["content-security-policy"]
        assert "connect-src 'self'" in policy and "unsafe-inline" not in policy
        assert 'id="files_limits"' in page.text

    def test_an_upload_lists_and_deletes(self, client):
        assert client.get("/workspace/files").json() == []
        added = client.post("/workspace/files", json=uploaded(), headers=SAME_ORIGIN)
        assert added.status_code == 201, added.text
        view = added.json()
        assert view.pop("removed_emoji") == 0
        assert set(view) == {
            "id",
            "name",
            "kind",
            "format",
            "format_label",
            "size_bytes",
            "created_at",
        }
        assert client.get("/workspace/files").json() == [view]
        gone = client.delete(f"/workspace/files/{view['id']}", headers=SAME_ORIGIN)
        assert gone.status_code == 204
        assert client.get("/workspace/files").json() == []
        again = client.delete(f"/workspace/files/{view['id']}", headers=SAME_ORIGIN)
        assert again.status_code == 404

    def test_the_first_upload_and_the_first_analysis_share_one_owner(self, client):
        file = client.post(
            "/workspace/files", json=uploaded(), headers=SAME_ORIGIN
        ).json()
        body = posted("A web app.") | {"owner_files": [file["id"]]}
        assert (
            client.post("/analyze", json=body, headers=SAME_ORIGIN).status_code == 200
        )

    def test_a_name_in_use_and_the_count_limit_are_409(self, client):
        client.post("/workspace/files", json=uploaded(), headers=SAME_ORIGIN)
        repeated = client.post("/workspace/files", json=uploaded(), headers=SAME_ORIGIN)
        assert repeated.status_code == 409
        assert repeated.json()["message"] == name_in_use("Kickoff call.vtt")
        for n in range(2, WEBAPP_MAX_OWNER_FILES + 1):
            client.post(
                "/workspace/files", json=uploaded(f"Call {n}"), headers=SAME_ORIGIN
            )
        over = client.post(
            "/workspace/files", json=uploaded("One more"), headers=SAME_ORIGIN
        )
        assert over.status_code == 409
        assert over.json()["message"] == over_limit(WEBAPP_MAX_OWNER_FILES)

    @pytest.mark.parametrize(
        ("changes", "phrase"),
        [
            ({"kind": "diagram"}, "cannot be a diagram"),
            ({"format": "image/png"}, "format"),
            ({"text": "x" * (WEBAPP_LIMITS.max_total_bytes + 1)}, "larger than"),
            ({"text": "a\x00b"}, "control characters"),
            ({"text": "  \n"}, "no text"),
            ({"name": "Uploaded transcript"}, "for its own sources"),
            ({"name": "Answers to link questions"}, "for its own sources"),
            ({"name": "two\nlines"}, "on one line"),
            ({"name": ""}, "on one line"),
            (
                {
                    "format": "text/vnd.mermaid",
                    "kind": "diagram",
                    "text": "sequenceDiagram",
                },
                "architecture-beta",
            ),
            ({"owner_id": "someone"}, "only these fields"),
        ],
    )
    def test_a_refused_upload_is_400_and_keeps_nothing(self, client, changes, phrase):
        refused = client.post(
            "/workspace/files", json=uploaded(**changes), headers=SAME_ORIGIN
        )
        assert refused.status_code == 400
        assert phrase in refused.json()["message"]
        assert client.get("/workspace/files").json() == []

    @pytest.mark.parametrize(
        "file_id", ["file-" + "0" * 31, "FILE-" + "0" * 32, "..", "job-" + "0" * 32]
    )
    def test_a_malformed_file_id_is_404_before_the_store(self, tiers, file_id):
        store = LookupSpy()
        with TestClient(
            create_app(startup_for(tiers), Workspace(store=store)), base_url=LOOPBACK
        ) as client:
            gone = client.delete(f"/workspace/files/{file_id}", headers=SAME_ORIGIN)
        assert gone.status_code == 404
        assert file_id not in store.arguments


def test_the_page_and_the_server_refuse_one_control_class():
    """``text_file.js`` and ``owner_files.CONTROL_CHARACTER`` are two readers of
    one rule, because the browser checks a file before the server does."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH to run the page's script")
    script = (REPO_ROOT / "webapp/static/text_file.js").read_text()
    literal = re.search(r"const CONTROL = (/.*?/);", script).group(1)
    program = (
        f"const CONTROL = {literal};"
        "console.log(JSON.stringify([...Array(0x2100).keys()]"
        ".filter((c) => CONTROL.test(String.fromCharCode(c)))));"
    )
    done = subprocess.run(
        [node, "-e", program], capture_output=True, text=True, check=True
    )
    assert json.loads(done.stdout) == [
        point for point in range(0x2100) if CONTROL_CHARACTER.search(chr(point))
    ]


def test_no_page_script_words_a_refusal_the_server_words():
    """The server renders each refusal that the page's own checks of a file
    show (:func:`~webapp.files_page.file_refusals`), so the two cannot word one
    refusal two ways. A script that spells one again fails here."""
    sentences = [too_large(7), NOT_UTF_8, NOT_PLAIN_TEXT, NO_TEXT, over_limit(7)]
    fragments = [
        part for sentence in sentences for part in sentence.split("7") if len(part) > 12
    ]
    spelled = [
        (script, fragment)
        for script in STATIC_SCRIPTS
        for fragment in fragments
        if fragment
        in (REPO_ROOT / "webapp" / "static" / script).read_text(encoding="utf-8")
    ]
    assert not spelled


def test_the_file_scripts_read_only_a_file_refusal():
    """``text_file.js`` and ``files.js`` read each
    :data:`~webapp.uploads.FileRefusal` that :func:`~webapp.files_page.file_refusals`
    sends, and no other key. A key the server does not send shows nothing."""
    read = {
        key
        for script in STATIC_SCRIPTS
        for key in re.findall(r"\brefusals\.(\w+)", page_javascript(script))
    }
    assert set(file_refusals(7, 7)) == set(get_args(FileRefusal))
    assert read == set(get_args(FileRefusal))


def test_the_files_page_reads_only_a_files_limit():
    """``files.js`` reads each :class:`~webapp.files_page.FilesLimits` key and no
    other. A key the server does not send reads as ``undefined``."""
    read = set(re.findall(r"\blimits\.(\w+)", page_javascript("files.js")))
    assert read == FilesLimits.__required_keys__


def test_each_page_reads_only_an_answer_limit():
    """A script reads only a key of
    :data:`~katra.answer_state.ANSWER_LIMITS`. A key the server does
    not send reads as ``undefined``, and a cap of ``undefined`` caps nothing."""
    read = {
        key
        for script in STATIC_SCRIPTS
        for key in re.findall(r"\bANSWER_LIMITS\.(\w+)", page_javascript(script))
    }
    assert read
    assert read <= ANSWER_LIMITS.keys()


def test_the_page_names_a_label_for_each_source_it_makes():
    """The description and the default kind of each format row."""
    kinds = {"description", *(row.default_kind for row in FORMATS.values())}
    assert kinds <= PAGE_SOURCE_LABELS.keys()


@pytest.mark.member
def test_a_member_s_sidebar_has_no_settings_link(client):
    """ADR 0149: a page shows a link only where the caller's role holds the
    permission of the route that the link opens."""
    page = client.get("/files").text
    assert 'id="settings-nav"' not in page
    assert 'id="files-nav"' in page
    assert client.get("/settings").status_code == 403


def test_an_administrator_s_sidebar_has_the_settings_link(client):
    assert 'id="settings-nav"' in client.get("/files").text


class TestAFailedRun:
    """The page of a failed run shows the words of its stored failure, with the
    deployment's display name."""

    def started(self, tiers, runner=None) -> tuple[TestClient, str]:
        from katra.brand import BRAND_NAME_VAR
        from tests.factories import FailedCallRunner

        app = create_app(
            startup_for(tiers, runner or FailedCallRunner()),
            workspace=Workspace(store=memory_store()),
            env={BRAND_NAME_VAR: "Acme Review"},
        )
        client = TestClient(app, base_url=LOOPBACK)
        started = client.post(
            "/analyze", json=posted("A web app."), headers=SAME_ORIGIN
        )
        assert started.status_code == 200, started.text
        return client, started.json()["run"]

    def test_the_stream_and_the_snapshot_name_the_failure(self, tiers):
        client, run = self.started(tiers)
        stream = client.get(f"/events/{run}").text
        page = client.get(f"/workspace/runs/{run}").json()

        words = (
            "Acme Review could not connect to api.anthropic.com (Anthropic, model"
            " fake-strong-001). Check the network or the proxy of the server."
        )
        assert page["failure"] == words
        assert f"event: failed\ndata: {json.dumps({'message': words})}" in stream
        assert DEFAULT_NAME not in page["failure"]
        assert "hunter2" not in stream + json.dumps(page)

    def test_a_failure_with_no_kind_shows_one_line_on_the_stream_and_the_snapshot(
        self, tiers
    ):
        """A failed job that stores no failure shows the one general line of
        the pages, and never the error text of ``/v1``."""
        from tests.test_api import FailingRunner
        from webapp.page_words import FAILED_WORDS

        client, run = self.started(tiers, FailingRunner())
        stream = client.get(f"/events/{run}").text
        page = client.get(f"/workspace/runs/{run}").json()

        assert page["failure"] == FAILED_WORDS
        assert f"event: failed\ndata: {json.dumps({'message': FAILED_WORDS})}" in stream
        assert "hunter2" not in stream + json.dumps(page)

    def test_a_critic_that_did_not_reconcile_names_the_framework(self, tiers):
        """The line names the framework and the next step, and no draft ID or
        other text of the model."""
        from tests.factories import CriticFailedRunner

        client, run = self.started(tiers, CriticFailedRunner())
        stream = client.get(f"/events/{run}").text
        page = client.get(f"/workspace/runs/{run}").json()

        words = (
            "Acme Review asked the STRIDE review two times, and the review did"
            " not rule on each finding. Submit the analysis again."
        )
        assert page["failure"] == words
        assert f"event: failed\ndata: {json.dumps({'message': words})}" in stream
        assert "hunter2" not in stream + json.dumps(page)

    @pytest.mark.parametrize(
        ("kind", "start"),
        [
            ("truncated", "Anthropic stopped the answer at the output limit"),
            ("content_filter", "Anthropic stopped the answer at its content filter"),
            ("empty_answer", "Anthropic sent an empty answer"),
            ("invalid_answer", "Anthropic sent an answer in the wrong form"),
        ],
    )
    def test_a_failed_model_answer_names_the_step_and_the_model(
        self, tiers, kind, start
    ):
        """The line names the framework of the lane, the vendor and the model,
        and no text of the model."""
        from tests.factories import AnswerFailedRunner

        client, run = self.started(tiers, AnswerFailedRunner(kind))
        stream = client.get(f"/events/{run}").text
        page = client.get(f"/workspace/runs/{run}").json()

        assert page["failure"].startswith(
            f"{start} during the STRIDE analysis (model fake-strong-001)"
        )
        assert (
            f"event: failed\ndata: {json.dumps({'message': page['failure']})}" in stream
        )
        assert "hunter2" not in stream + json.dumps(page)
