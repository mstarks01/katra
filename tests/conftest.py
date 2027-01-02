"""Session-wide fixtures.

The one thing here exists because the shipped ``config/model_tiers.toml``
selects no vendor: see :data:`tests.factories.TEST_TIER_ENV`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from evals.harness.paths import CORPUS_DIR
from katra import rego_rules
from katra.audit import ENCODERS, AuditRow
from katra.config_files import SETTINGS_DIR_VAR, refused_var, retired_settings
from katra.offline import OFFLINE_ENV
from katra.vendors import VENDORS

# The shared assertion helpers in ``tests.factories`` show their values in a
# failure only where pytest rewrites the module before its first import.
pytest.register_assert_rewrite("tests.factories")

from tests.factories import TEST_CREDENTIAL_ENV, TEST_TIER_ENV
from tests.ocsf_schema import ocsf_faults
from tests.suite_part import SHARD_IDS_VAR, SHARD_VAR, XDIST_WORKER_VAR


def shard_of(test_id: str, parts: int) -> int:
    """The part of ``test_id``: a hash, so it is the same in each process."""
    digest = hashlib.sha256(test_id.encode()).digest()
    return int.from_bytes(digest[:8], "big") % parts


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[Any]) -> None:
    """Keep only the tests of the part that ``KATRA_TEST_SHARD`` names. It
    runs last, so it sees the tests that ``-m`` and ``-k`` leave."""
    shard = os.environ.get(SHARD_VAR)
    if not shard:
        return
    part, parts = (int(number) for number in shard.split("/"))
    collected = [item.nodeid for item in items]
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in items:
        (kept if shard_of(item.nodeid, parts) == part else dropped).append(item)
    config.hook.pytest_deselected(items=dropped)
    items[:] = kept
    path = os.environ.get(SHARD_IDS_VAR)
    # Each xdist worker collects the same tests, so one worker writes them.
    if path and os.environ.get(XDIST_WORKER_VAR, "gw0") == "gw0":
        with open(path, "w", encoding="utf-8") as ids:
            json.dump({"collected": collected, "kept": [i.nodeid for i in kept]}, ids)


@pytest.fixture(autouse=True)
def _selected_tiers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give ``Deployment.from_env()`` a vendor selection to find.

    Autouse and process-wide because the eval harness resolves its deployment
    from the ambient environment rather than taking one — so without this, every
    harness-driving test would stop on the onboarding error instead of the
    behaviour it means to assert.

    A test that passes ``env=`` explicitly is untouched: the loaders read the
    mapping they are given, never both. That is what keeps the tests asserting
    the *unselected* case honest — they pass ``env={}`` and still see it.
    """
    for var, value in (TEST_TIER_ENV | TEST_CREDENTIAL_ENV).items():
        monkeypatch.setenv(var, value)
    # A key the developer's shell exports would make every build refuse it.
    for vendor in VENDORS.values():
        for var in vendor.all_secret_env_vars():
            monkeypatch.delenv(refused_var(var), raising=False)
    # So would a setting with the prefix that the service does not read.
    for var in retired_settings(os.environ):
        monkeypatch.delenv(var)


@pytest.fixture(scope="session")
def _empty_settings_dir(tmp_path_factory: pytest.TempPathFactory) -> str:
    return str(tmp_path_factory.mktemp("settings"))


@pytest.fixture(autouse=True)
def _isolate_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Point the first-run app's default store at a new data directory, so no
    test writes to or reads the runs of the developer's machine (ADR 0111).

    The app reads the directory from the mapping it is given, and many tests
    give one with no ``XDG_DATA_HOME``, so the app's reader is replaced too.
    """
    base = tmp_path_factory.mktemp("data")
    monkeypatch.setenv("XDG_DATA_HOME", str(base))
    monkeypatch.setattr("webapp.settings_view.data_dir", lambda env: base / "katra")


@pytest.fixture
def view_faults(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """The log of a test that expects a Framework View or a comparison of the
    answers of two reports to fail; see ``_no_view_fault``."""
    return caplog


@pytest.fixture(autouse=True)
def _no_view_fault(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail each test in which the report page could not compute a Framework View or
    compare the answers of two reports. The page shows such a fault as words and
    logs it, so without this guard a fault in those rules passes. A test that
    expects one takes ``view_faults``."""
    faults: list[str] = []
    handler = logging.Handler(logging.ERROR)
    handler.emit = lambda record: faults.append(record.getMessage())  # type: ignore[method-assign]
    logger = logging.getLogger("webapp.framework_views")
    logger.addHandler(handler)
    yield
    logger.removeHandler(handler)
    if "view_faults" not in request.fixturenames:
        assert faults == []


@pytest.fixture
def default_store() -> None:
    """Run the first-run app on its default store; see ``_memory_app_store``."""


@pytest.fixture(autouse=True)
def _memory_app_store(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """Run the first-run app on ``memory`` where a test selects no job store.

    A ``TestClient`` outside its ``with`` block runs each request on a loop
    of its own, so a job task on the default SQLite store stops when its
    request ends. A test of the default store takes ``default_store``.
    """
    if "default_store" in request.fixturenames:
        return
    from katra.store_backends import JOB_STORE_VAR
    from webapp import main

    built = main.build_app_store
    monkeypatch.setattr(
        main, "build_app_store", lambda env: built({JOB_STORE_VAR: "memory", **env})
    )


@pytest.fixture(autouse=True)
def _web_clients(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[None]:
    """Give each test client one event loop for its life, and log each test
    client of the web app in as an administrator.

    **One loop.** A client outside its ``with`` block runs each request on a
    new event loop, and the loop ends with the request. A job task on a
    SQLite store awaits the database in a thread, so the end of the loop
    stops it (ADR 0111). The client here keeps one loop, which closes when
    the test ends, as a served app keeps its loop. The lifespan still runs
    only inside a ``with`` block.

    **One login.** Each route of the web app needs a Session (ADR 0139). A
    test of an analysis, a file or a Control drives its own route, not the
    login, so the client gets a seeded account and Session
    (``seed_login``), and its cookie, unless the test takes the
    ``no_login`` mark. The account is an ``administrator``, or a ``member``
    where the test takes the ``member`` mark. ``tests/test_login.py``
    drives the setup and the login through the routes.
    """
    from contextlib import ExitStack

    import anyio.from_thread
    from starlette.testclient import TestClient

    from tests.factories import in_thread, seed_login
    from webapp.login import SESSION_COOKIE

    login = request.node.get_closest_marker("no_login") is None
    role = "member" if request.node.get_closest_marker("member") else "administrator"
    built = TestClient.__init__
    loops = ExitStack()

    def served(self, app, *args, **kwargs):
        built(self, app, *args, **kwargs)
        self.portal = loops.enter_context(anyio.from_thread.start_blocking_portal())
        gate = getattr(getattr(app, "state", None), "access", None)
        if login and gate is not None:
            if role == "member":
                # An administrator who can log in finishes the setup.
                in_thread(seed_login(gate.tables.accounts, "administrator"))
            token = in_thread(seed_login(gate.tables.accounts, role=role))
            self.cookies.set(SESSION_COOKIE, token)

    monkeypatch.setattr(TestClient, "__init__", served)
    with loops:
        yield


@pytest.fixture(autouse=True)
def _isolate_settings_dir(
    monkeypatch: pytest.MonkeyPatch, _empty_settings_dir: str
) -> None:
    """Point the first-run app at an empty settings directory, so no test
    reads the ``secret.key`` of the developer's machine."""
    monkeypatch.setenv(SETTINGS_DIR_VAR, _empty_settings_dir)


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every live provider call, so a test that reaches one fails.

    A test that drives the real translator down to a transport it supplies
    asks for :func:`supplied_transport`, which turns the refusal off for that
    test alone.
    """
    monkeypatch.setenv(OFFLINE_ENV, "1")


#: The answer of the rule engine to each request that a test sends again. The same
#: request gives the same answer, because the engine reads nothing else.
_engine_answer = lru_cache(maxsize=256)(rego_rules._run)


@pytest.fixture(autouse=True)
def _one_engine_run(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start the rule engine once for each request. ``tests/test_rego_rules.py``
    tests the engine itself, so each of its requests starts it."""
    if request.path.name != "test_rego_rules.py":
        monkeypatch.setattr(rego_rules, "_run", _engine_answer)


@pytest.fixture(autouse=True)
def _ocsf_lines_conform(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Check each audit line that a test writes or exports against the pinned
    OCSF schema, so each real writer meets the class that its event names."""
    encode = ENCODERS["ocsf"]
    faults: list[str] = []

    def checked(row: AuditRow) -> dict[str, Any]:
        line = encode(row)
        faults.extend(ocsf_faults(json.loads(json.dumps(line))))
        return line

    monkeypatch.setitem(ENCODERS, "ocsf", checked)
    yield
    assert faults == []


@pytest.fixture(autouse=True)
def _no_cloud_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the ``boto3`` credential chain off the metadata endpoints of an
    instance and of a container, so a test that finds no credential never
    sends a request off the machine."""
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    for var in (
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def supplied_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Admit calls through the real translator to a transport the test supplies."""
    monkeypatch.delenv(OFFLINE_ENV)


@pytest.fixture
def moto_s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The S3 API, which moto serves in this process for one test.

    No request leaves the process, and ``boto3`` reads no configuration file
    and no profile of the machine. moto sets a fake key pair in the
    environment for the test.
    """
    from moto import mock_aws

    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    with mock_aws():
        yield


@pytest.fixture
def fake_gcs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The GCS JSON API, which ``fake-gcs-server`` serves at
    ``TEST_GCS_ENDPOINT``, for one test.

    ``google.auth.default`` gives a metadata server credential, so the
    settings path and the identity check of the ``gcs`` row stay real. The
    row's one client maker then reaches the emulator with no credential.

    The emulator returns no ``iamConfiguration`` in a bucket resource, and
    drops one that a request sends. So the client gives each bucket that
    ``get_bucket`` returns the access values that the startup check needs.
    """
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import storage

    from katra import gcs_objects
    from tests.sql_stores import PLATFORM_CREDENTIAL, gcs_endpoint

    endpoint = gcs_endpoint()

    class EmulatorClient(storage.Client):
        def get_bucket(self, *args, **kwargs) -> storage.Bucket:
            bucket = super().get_bucket(*args, **kwargs)
            bucket.iam_configuration.public_access_prevention = "enforced"
            bucket.iam_configuration.uniform_bucket_level_access_enabled = True
            return bucket

    def emulator_client(credentials: object) -> storage.Client:
        return EmulatorClient(
            project="test",
            credentials=AnonymousCredentials(),
            client_options={"api_endpoint": endpoint},
        )

    monkeypatch.setattr("google.auth.default", lambda **_: (PLATFORM_CREDENTIAL, None))
    monkeypatch.setattr(gcs_objects, "make_client", emulator_client)


@pytest.fixture
def no_static_key(moto_s3: None) -> Iterator[None]:
    """Remove the key pair that moto puts in the environment, and put it back
    before moto restores the environment."""
    names = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    held = {name: os.environ.pop(name) for name in names if name in os.environ}
    yield
    os.environ.update(held)


@pytest.fixture(scope="session")
def corpus_case():
    """The first corpus case, loaded once, for the tests that drive a real one.

    In the conftest rather than in either file that wants it: two modules each
    loading the corpus is two spellings of one fixture, and the duplicate-body
    lint is right to refuse them. Session-scoped because loading the corpus
    reads every case's files and nothing here mutates what it hands back.
    """
    from evals.harness.reference import load_corpus

    return load_corpus(CORPUS_DIR)[0]


@pytest.fixture(scope="session")
def key_info() -> dict[str, str]:
    """A service account key, as Google downloads it."""
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    return {
        "type": "service_account",
        "project_id": "katra",
        "private_key_id": "0" * 40,
        "private_key": pem,
        "client_email": "katra@katra.iam.gserviceaccount.com",
        "client_id": "1" * 21,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_x509_cert_url": (
            "https://www.googleapis.com/robot/v1/metadata/x509/"
            "katra%40katra.iam.gserviceaccount.com"
        ),
        "universe_domain": "googleapis.com",
    }


@pytest.fixture
def refused_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    """The projection that ``prepared_view`` runs applies nothing.

    It stands for a validity gate that refuses each projection, where
    :func:`~katra.assertions.apply_projection` returns the model
    unchanged with nothing applied, so a graph attribute keeps what extraction
    wrote beside the rows authoritative for it. A caller that imports
    ``apply_projection`` from ``assertions`` still projects.
    """
    from katra import evidence

    monkeypatch.setattr(
        evidence, "apply_projection", lambda model, catalog, rejected: (model, ())
    )
