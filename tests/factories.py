"""Shared factories: a small, fully valid System Model, plus claims and a
complete report built against it.

Topology: customer (internet zone) -> web app -> orders db (both internal),
one cross-boundary flow and one intra-zone flow, one recorded assumption.

The claim-shaped factories here are **STRIDE's**, because STRIDE is the package
this repository carries and a fixture has to build something concrete. What they
are built *into* is neutral: :func:`sample_analysis` fills one
:class:`~katra.frameworks.threat.ThreatAnalysis` block and
:func:`sample_report` wraps it in the envelope beside the job's own selection,
so a test that means to talk about the envelope can hold a second block without
going through here.

Also home to :class:`ScriptedLlm`, the offline stand-in every graph-driving
test binds its nodes to. It lives here rather than in one test module because
the service tests and the eval tests must drive the graph through the *same*
stand-in. A copy that reported no ``model_version`` would let a whole class of
provenance defect stay invisible to the eval lane.
"""

import asyncio
import atexit
import contextlib
import hashlib
import inspect
import json
import secrets
import shutil
import tempfile
import threading
import time
import tomllib
from collections.abc import (
    AsyncGenerator,
    Callable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, cast
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import BaseModel, Field

from katra import frameworks as framework_registry
from katra.answer_sets import AnswerSet
from katra.answer_state import AnswerState
from katra.assertions import (
    PROJECTION_EFFECT,
    AssertionCatalog,
    AssertionRecord,
    Projection,
    ProjectionOutcome,
    apply_projection,
    project,
    projection_rejections,
)
from katra.binding import NodeBinding
from katra.budgets import BudgetPolicy
from katra.certification import MANIFEST_VERSION, BlessedManifest
from katra.charges import CHARGE_METADATA_KEY, UPSTREAM_METADATA_KEY
from katra.claims import (
    FrameworkAnalysis,
    Ground,
    Mitigation,
    ProposedVerdict,
    Rating,
    Severity,
    UnknownKey,
    UnknownRef,
    Verdict,
)
from katra.conformance import REFERENCE_MODELS
from katra.critic import CriticNotReconciled, CriticOutputError
from katra.critic_round import CriticBatchLimit
from katra.engine import Engine
from katra.execution import AnswerFailureKind, GraphFailed, ModelAnswerFailed
from katra.fact_answers import FactAnswer
from katra.frameworks import (
    PACKAGES,
    SCHEMAS,
    FrameworkName,
    FrameworkPackage,
    option_fields,
    package_for,
    schemas_for,
)
from katra.frameworks.requirement import (
    DraftRequirementRuling,
    RequirementAnalysis,
    RequirementProposal,
    RequirementRuling,
    RequirementRulingProposal,
)
from katra.frameworks.threat import (
    DraftThreat,
    Threat,
    ThreatAnalysis,
    ThreatProposal,
    ThreatRuling,
)
from katra.graph import (
    CAPABILITIES_NODE,
    ENTRY_EXTRACT,
    Entry,
    Pipeline,
    build_pipeline,
)
from katra.graph_api import SystemGraph
from katra.identity import build_identity, execution_fingerprint
from katra.images import Size
from katra.jobs import (
    NO_ADDITIONS,
    Checkpoint,
    JobRecord,
    NodeCallback,
    PipelineCompleted,
    PipelineOutcome,
    PipelineRunner,
)
from katra.links import LinkAnswer
from katra.markdown_loader import MarkdownLoader
from katra.model_tiers import (
    ModelTierConfig,
    charges_env_var_for,
    credentials_env_var_for,
    load_model_tiers,
)
from katra.pipeline import AdkPipelineRunner
from katra.principals import Identity
from katra.prompt_bounds import PromptBounds
from katra.provider import (
    ExecutedLlm,
    GenerationRequest,
    GenerationResult,
    InProcessExecutor,
    ProviderCallFailed,
    ProviderExecutor,
)
from katra.readings import (
    ImageFacts,
    ReadingRow,
    ReadingState,
    TypedDfd,
    reading_mermaid,
)
from katra.report import (
    FrameworkSelection,
    InputRef,
    Job,
    NodeRun,
    Report,
)
from katra.retry import (
    ATTEMPTS_METADATA_KEY,
    CallPlace,
    FailureKind,
    ProviderFailure,
    RetryBudget,
    RetryPolicy,
)
from katra.sampling import SamplingConfig, load_sampling
from katra.sources import DEFAULT_DESCRIPTION_LABEL, Source, SourceLimits
from katra.system_model import (
    CONTROL_FIELDS,
    Assumption,
    Citation,
    DataFlow,
    DataStore,
    Element,
    ElementControl,
    ExternalEntity,
    Process,
    SystemModel,
    TrustBoundary,
    control_from_text,
    emitted_model,
    make_element_id,
    make_flow_id,
)
from katra.vendors import (
    ChargeMode,
    CredentialMode,
    VendorName,
    join_served,
    vendor_for,
)
from webapp.joined_reports import JoinedReports

ASVS = PACKAGES["asvs"]
#: The classes that the folder of ASVS gives, and its catalog.
ASVS_DRAFT = cast(type[DraftRequirementRuling], ASVS.record)
ASVS_RULING = cast(type[RequirementRuling], SCHEMAS["asvs"].ruled_record)
ASVS_BLOCK = cast(type[RequirementAnalysis], SCHEMAS["asvs"].block)
CATALOG = ASVS_DRAFT.catalog

STRIDE = PACKAGES["stride"]
#: The classes that the folder of STRIDE gives: a draft, a ruled threat, a block.
STRIDE_DRAFT = cast(type[DraftThreat], STRIDE.record)
STRIDE_THREAT = cast(type[Threat], SCHEMAS["stride"].ruled_record)
STRIDE_BLOCK = cast(type[ThreatAnalysis], SCHEMAS["stride"].block)

#: The checkout root, for this module and ``tests/image_checks.py``. The image
#: check runs in an image that holds no ``evals`` package, so neither module can
#: import ``evals.harness.paths.REPO_ROOT``.
CHECKOUT_ROOT = Path(__file__).resolve().parents[1]

#: The one framework this repository carries, as a one-name selection. Spelled
#: here rather than inline so a test that means "the default selection" and a
#: test that means "the ``stride`` package specifically" are distinguishable.
DEFAULT_FRAMEWORKS: tuple[FrameworkName, ...] = ("stride",)

#: The wall-clock limit of a test wait that turns a hang into a failure. It
#: stays far above one full garbage collection of a test worker, which takes
#: up to 4.2 s on CI, so a collection in the wait does not fail the test.
HANG_SECONDS = 30.0

# Router strings, not bare names: every route a node holds in production comes
# from the tier config through ``Vendor.prefix``, and a bare stand-in left the
# join that reattaches a vendor untested. Two vendors, so the offline suite
# reaches both ``served_trust`` values.
BASE_MODEL = "vertex_ai/fake-base-001"
STRONG_MODEL = "anthropic/fake-strong-001"

#: The place of an adapter that a test builds by hand.
TEST_PLACE = CallPlace(
    node=None,
    binding="strong",
    vendor="anthropic",
    model="fake-strong-001",
    host="api.anthropic.com",
    location=None,
)

#: The single route the eval harness's stand-ins answer on. One name, so the
#: three modules that drive a sweep offline cannot disagree about what a sweep
#: requested.
EVAL_MODEL = "vertex_ai/fake-pro-001"

# The shipped config selects no vendor, so a test that needs a resolvable tier
# config has to choose one. Deliberately **mixed**: the two tiers select
# independently, and a same-vendor pair on both sides would leave that path
# untested everywhere but here. Nothing downstream of this reaches a network;
# the vendors are
# named so the binding and the gate see a realistic pair, not so a model runs.
TEST_TIER_ENV: dict[str, str] = {
    "KATRA_MODEL_BASE_VENDOR": "openai",
    "KATRA_MODEL_BASE_MODEL": "gpt-4.1-mini",
    "KATRA_MODEL_STRONG_VENDOR": "vertex",
    "KATRA_MODEL_STRONG_MODEL": "gemini-2.5-pro",
    # The assertion pass runs by default (ADR 0075). The scripted sweeps that
    # read this env script the lanes and the critic and no ``assert`` node, so
    # they turn it off; a test of the pass sets it on.
    "KATRA_ASSERTIONS": "false",
    "KATRA_CAPABILITY_READER": "false",
}

_KEY_DIR = Path(tempfile.mkdtemp(prefix="analysis-test-keys-"))
atexit.register(shutil.rmtree, _KEY_DIR, ignore_errors=True)

#: What a report page shows of its assessment, where the test makes no store.
ALONE = JoinedReports(additions=NO_ADDITIONS, analyses=(), answers=None)


def wheel_includes() -> dict[str, str]:
    """Each path that the wheel bundles, against its place in the wheel: the
    ``force-include`` table of ``pyproject.toml``."""
    manifest = tomllib.loads(
        (CHECKOUT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    return manifest["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]


def secret_env(var: str, value: str) -> dict[str, str]:
    """The env that sets the secret file setting ``var`` to a file holding ``value``."""
    path = _KEY_DIR / hashlib.sha256(f"{var}={value}".encode()).hexdigest()[:16]
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)
    return {var: str(path)}


def declared_env(vendor: VendorName, mode: CredentialMode) -> dict[str, str]:
    """A placeholder for every variable ``vendor`` needs under ``mode``.

    Each secret arrives through a file, as :func:`secret_env` writes it. Each
    other variable gets ``placeholder-1``, which matches each shape, or
    ``us-east-1`` where the vendor's library lists the values.
    """
    entry = vendor_for(vendor)
    secrets = entry.secret_env_vars(mode)
    listed = {
        one.var for one in entry.credential_sources[mode].env if one.known is not None
    }
    env: dict[str, str] = {}
    for var in entry.required_env_vars(mode):
        if var in secrets:
            env |= secret_env(var, f"not-a-real-{var.lower()}")
        else:
            env[var] = "us-east-1" if var in listed else "placeholder-1"
    return env


# What the selection above implies: two API keys and one addressing pair,
# because the three tiers sit on vendors with different credential modes.
# Placeholders — the loader checks that a variable is *declared*, never that it
# authenticates, and no test here reaches a provider. Kept beside the selection
# so the two cannot drift; a tier moved to another vendor needs its variables
# added here too.
#
# No Google credentials file. Vertex runs under platform identity and passes no
# credential material, so the registry names none to declare.
TEST_CREDENTIAL_ENV: dict[str, str] = {
    **secret_env("KATRA_ANTHROPIC_API_KEY_FILE", "sk-ant-not-a-real-key"),
    **secret_env("KATRA_OPENAI_API_KEY_FILE", "sk-not-a-real-key"),
    "KATRA_VERTEX_PROJECT": "test-project",
    "KATRA_VERTEX_LOCATION": "us-central1",
}


def adk_runner(pipeline: Pipeline) -> AdkPipelineRunner:
    """A runner for ``pipeline`` with no certification gate, for a test that
    drives the graph and asks nothing of certification."""
    return AdkPipelineRunner(pipeline, certification=None)


def blessed_manifest(tiers: dict[str, set[str]]) -> BlessedManifest:
    """A manifest at the current version, blessing the prints given per binding."""
    return BlessedManifest(
        version=MANIFEST_VERSION,
        tiers={tier: frozenset(prints) for tier, prints in tiers.items()},
    )


def repo_tiers() -> ModelTierConfig:
    """The shipped tier config, resolved under the canonical test selection.

    One place, so the selection cannot drift between the nine modules that need
    it. Tests assert about topology, binding and provenance rather than about
    which vendor answered, so *which* pair this is remains a fixture detail.
    """
    return load_model_tiers(
        CHECKOUT_ROOT / "config" / "model_tiers.toml", env=TEST_TIER_ENV
    )


def tiers_for(
    vendor: VendorName,
    mode: CredentialMode | None = None,
    charge_mode: ChargeMode | None = None,
    models: tuple[str, str] | None = None,
) -> ModelTierConfig:
    """The shipped node -> tier map, with both tiers on one vendor's pair.

    Built from the real ``config/model_tiers.toml`` rather than a hand-made
    object, so the node table under test is the one that ships. Only the two
    selections and the credential declaration are substituted, which is exactly
    what a deployment does.

    Lives here rather than in one test module because three modules need the
    same thing: the conformance matrix, the model gate and the docs check all
    ask "does the shipped config work on this vendor's reference pair", and a
    second copy of the answer is a second thing to keep in step.

    ``mode`` picks the credential mode for a vendor that allows more than one.
    Absent, the vendor's first allowed mode is declared — a value rather than a
    guess, because the loader refuses to build without one and the choice is
    what a deployment makes.

    ``charge_mode`` is the same for the arrangement a vendor that states what it
    charged is used under, and it defaults the same way. Both declarations are
    made from the registry rather than from a vendor's name, so a row that gains
    a second mode of either kind needs no edit here.

    ``models`` replaces the reference pair, for a test about a model the
    reference matrix does not list.
    """
    base, strong = models or REFERENCE_MODELS[vendor]
    entry = vendor_for(vendor)
    env = {
        "KATRA_MODEL_BASE_VENDOR": vendor,
        "KATRA_MODEL_BASE_MODEL": base,
        "KATRA_MODEL_STRONG_VENDOR": vendor,
        "KATRA_MODEL_STRONG_MODEL": strong,
    }
    if len(entry.credential_modes) > 1:
        chosen = entry.credential_modes[0] if mode is None else mode
        env[credentials_env_var_for(vendor)] = chosen.value
    if len(entry.charge_modes) > 1:
        arrangement = entry.charge_modes[0] if charge_mode is None else charge_mode
        env[charges_env_var_for(vendor)] = arrangement.value
    return load_model_tiers(CHECKOUT_ROOT / "config" / "model_tiers.toml", env=env)


# Far above any bound a test configures, so seeding never refuses.
_SEEDING_CEILING = 1_000_000
SEEDING_BUDGET = BudgetPolicy(
    window_seconds=3600,
    max_jobs_per_window=_SEEDING_CEILING,
    max_tokens_per_window=_SEEDING_CEILING,
    global_max_tokens_per_window=_SEEDING_CEILING,
)


# A stand-in instruction digest for a test that is not exercising the digest
# itself. Any 64-hex value works: the identity hashes it opaquely.
SAMPLE_INSTRUCTIONS = "1c" * 32


def sample_fingerprint(
    served: str,
    sampling: Any,
    *,
    requested: str | None = None,
    instructions: str = SAMPLE_INSTRUCTIONS,
    build: Any = None,
) -> str:
    """One execution fingerprint, with the parts a test does not care about filled.

    ``requested`` defaults to ``served``, which is what an offline stand-in
    produces: the scripted model echoes the route it was bound to, so the two
    routes agree. A test about the requested/served split passes both.
    """
    return execution_fingerprint(
        requested_route=served if requested is None else requested,
        served_route=served,
        sampling=sampling.identity_params()
        if hasattr(sampling, "identity_params")
        else sampling,
        instruction_sha256=instructions,
        build=build_identity() if build is None else build,
    )


#: The issuer of every principal a test names.
TEST_ISSUER = "https://issuer.example"


def identity_for(sub: str) -> Identity:
    """The identity a test names by its ``sub``, under :data:`TEST_ISSUER`."""
    return Identity(issuer=TEST_ISSUER, sub=sub)


async def seed_account(
    store: Any,
    owner_id: str,
    *,
    role: str = "member",
    kind: str = "person",
    name: str | None = None,
) -> None:
    """Give a test owner an Account where ``store`` keeps accounts and holds
    none for ``owner_id``.

    A test names an owner by one string, and it is the owner ID. Only the
    ``sql`` store keeps accounts (#2428): a job, a file or a Control of an
    owner with no account is a defect there. ``store`` is a ``sql`` store or
    a store of its account tables. The in-memory store keeps no account, so
    the seed does nothing there. No store call makes an account, so the seed
    writes the row through the store's own transaction.
    """
    from sqlalchemy import insert, select

    from katra.sql_store import accounts as accounts_table

    # The sql store and each store of its account tables share one
    # transaction helper; the in-memory store has none.
    if not hasattr(store, "_transaction"):
        return
    async with store._transaction(writes=True) as connection:
        held = await connection.scalar(
            select(accounts_table.c.owner_id).where(
                accounts_table.c.owner_id == owner_id
            )
        )
        if held is None:
            await connection.execute(
                insert(accounts_table).values(
                    owner_id=owner_id,
                    kind=kind,
                    role=role,
                    name=owner_id if name is None else name,
                    made_by_recovery=False,
                    created_at=datetime.now(UTC),
                )
            )


async def seed_teams(store: Any, count: int) -> None:
    """Write ``count`` Teams with no member straight to the rows, named
    ``Seed 0`` and on, with the IDs ``seed-0`` and on."""
    from sqlalchemy import insert

    from katra.sql_store import teams as teams_table

    async with store._transaction(writes=True) as connection:
        await connection.execute(
            insert(teams_table),
            [
                {
                    "id": f"seed-{n}",
                    "name": f"Seed {n}",
                    "created_at": datetime.now(UTC),
                }
                for n in range(count)
            ],
        )


async def seed_members(store: Any, team_id: str, count: int) -> None:
    """Write ``count`` new accounts straight to the rows, and put each in the
    Team ``team_id``."""
    from sqlalchemy import insert

    from katra.sql_store import accounts as accounts_table
    from katra.sql_store import team_members as team_members_table

    owners = [f"seed-account-{n}" for n in range(count)]
    async with store._transaction(writes=True) as connection:
        await connection.execute(
            insert(accounts_table),
            [
                {
                    "owner_id": owner,
                    "kind": "person",
                    "role": "member",
                    "name": owner,
                    "made_by_recovery": False,
                    "created_at": datetime.now(UTC),
                }
                for owner in owners
            ],
        )
        await connection.execute(
            insert(team_members_table),
            [{"team_id": team_id, "owner_id": owner} for owner in owners],
        )


#: The owner ID of the account that each web app test client logs in as
#: (``tests/conftest.py``).
WEB_OWNER = "operator"

#: The ``sub`` that each test bearer token names.
TOKENS = {
    "alice-token": "alice",
    "bob-token": "bob",
    "carol-token": "carol",
    "dave-token": "dave",
}

#: The API audience of the test OIDC source.
TEST_API_AUDIENCE = "katra-api"


async def seed_machine(store: Any, sub: str, *, owner_id: str | None = None) -> None:
    """Give the ``sub`` of :data:`TEST_ISSUER` a Machine Account, whose owner
    ID is ``owner_id`` or else ``sub``, through an OIDC source row and a
    Principal (ADR 0146).

    No route makes a ``/v1`` caller, so a test
    writes the rows, as the ``verify`` skill does.
    """
    from sqlalchemy import insert, select

    from katra.sql_store import identity_sources as identity_sources_table
    from katra.sql_store import principals as principals_table

    owner_id = sub if owner_id is None else owner_id
    await seed_account(store, owner_id, kind="machine")
    async with store._transaction(writes=True) as connection:
        source_id = await connection.scalar(
            select(identity_sources_table.c.id).where(
                identity_sources_table.c.issuer == TEST_ISSUER
            )
        )
        if source_id is None:
            source_id = f"source-{TEST_API_AUDIENCE}"
            await connection.execute(
                insert(identity_sources_table).values(
                    id=source_id,
                    kind="oidc",
                    admits="invitation",
                    enabled=True,
                    name="Test issuer",
                    issuer=TEST_ISSUER,
                    api_audience=TEST_API_AUDIENCE,
                    jwks_url=f"{TEST_ISSUER}/jwks",
                    created_at=datetime.now(UTC),
                )
            )
        held = await connection.scalar(
            select(principals_table.c.id).where(
                principals_table.c.source_id == source_id, principals_table.c.sub == sub
            )
        )
        if held is None:
            await connection.execute(
                insert(principals_table).values(
                    id=f"principal-{sub}",
                    owner_id=owner_id,
                    source_id=source_id,
                    sub=sub,
                    linked_at=datetime.now(UTC),
                    link_method="link_code",
                )
            )


async def seed_login(
    store: Any, owner_id: str = "operator", *, role: str = "administrator"
) -> str:
    """Give ``owner_id`` an account with a passkey of the host ``localhost``
    and a new Session, and return the session ID for the cookie.

    The rows stand for a finished setup and a passkey login, which
    ``tests/test_login.py`` drives through the routes.
    """
    from sqlalchemy import insert, select, update

    from katra.account_model import new_token, secret_digest
    from katra.sql_store import accounts as accounts_table
    from katra.sql_store import identity_sources as identity_sources_table
    from katra.sql_store import passkeys as passkeys_table
    from katra.sql_store import principals as principals_table
    from katra.sql_store import sessions as sessions_table

    await seed_account(store, owner_id, role=role)
    now = datetime.now(UTC)
    token = new_token()
    async with store._transaction(writes=True) as connection:
        await connection.execute(
            update(accounts_table)
            .where(accounts_table.c.owner_id == owner_id)
            .values(role=role)
        )
        source_id = await connection.scalar(
            select(identity_sources_table.c.id).where(
                identity_sources_table.c.kind == "passkey"
            )
        )
        if source_id is None:
            source_id = "source-passkey"
            await connection.execute(
                insert(identity_sources_table).values(
                    id=source_id,
                    kind="passkey",
                    admits="invitation",
                    enabled=True,
                    name="Passkey",
                    created_at=now,
                )
            )
        principal_id = await connection.scalar(
            select(principals_table.c.id).where(principals_table.c.owner_id == owner_id)
        )
        if principal_id is None:
            principal_id = f"principal-{owner_id}"
            await connection.execute(
                insert(principals_table).values(
                    id=principal_id,
                    owner_id=owner_id,
                    source_id=source_id,
                    sub=owner_id,
                    linked_at=now,
                    link_method="setup",
                )
            )
            await connection.execute(
                insert(passkeys_table).values(
                    id=f"passkey-{owner_id}",
                    principal_id=principal_id,
                    credential_id=owner_id.encode(),
                    public_key=b"seeded",
                    sign_count=0,
                    transports="[]",
                    name="Seeded",
                    rp_id="localhost",
                    created_at=now,
                )
            )
        await connection.execute(
            insert(sessions_table).values(
                id_sha256=secret_digest(token),
                owner_id=owner_id,
                principal_id=principal_id,
                login_at=now,
                last_used_at=now,
                browser_label="A test client",
            )
        )
    return token


@contextlib.contextmanager
def another_writer(store: Any) -> Iterator[None]:
    """Hold the write lock of the SQLite database of ``store`` on a second
    connection, as another writer does, and never wait for it."""
    import sqlite3

    writer = sqlite3.connect(
        store._engine.url.database, isolation_level=None, timeout=0
    )
    try:
        writer.execute("BEGIN IMMEDIATE")
        yield
    finally:
        writer.close()


def memory_store(*subs: str, **process_env: str) -> Any:
    """A ``memory`` job store, which keeps accounts, with a Machine Account
    for each of ``subs`` (:func:`seed_machine`), built from a process
    environment that holds ``process_env``."""
    from katra.store_backends import JOB_STORE_VAR, build_store

    store = build_store({JOB_STORE_VAR: "memory", **process_env})
    return with_machines(store, *subs)


def with_machines(store: Any, *subs: str) -> Any:
    """``store``, after :func:`seed_machine` for each of ``subs``."""

    async def seed() -> None:
        for sub in subs:
            await seed_machine(store, sub)

    in_thread(seed())
    return store


async def admit(store: Any, record: Any) -> Any:
    """Put ``record`` in ``store`` without exercising the ceiling.

    :meth:`~katra.jobs.JobStore.reserve` is the only way in, by
    design — the protocol carries no unconditional create, so a backend cannot
    offer one the API might race on. A test that is seeding rather than
    measuring a bound passes bounds it cannot reach. A refused seed fails
    here, so the test does not fail later on a record that is not there. The
    record's owner gets its account on its first seed (:func:`seed_account`).
    """
    await seed_account(store, record.owner_id)
    admission = await store.reserve(
        record, ceiling=_SEEDING_CEILING, budget=SEEDING_BUDGET, places=_SEEDING_CEILING
    )
    assert admission.outcome == "admitted", admission
    return admission


def wait_until_ended(store: Any, job_id: str) -> Any:
    """Wait until the job ``job_id``, which a task of an app runs, is no
    longer ``queued`` or ``running``, and give its record. A claimed job runs
    as a task on the app's event loop, so no request waits for it."""
    limit = time.monotonic() + HANG_SECONDS
    while (record := in_thread(store.get(job_id))).status in ("queued", "running"):
        assert time.monotonic() < limit, f"job {job_id} is still {record.status}"
        time.sleep(0.02)
    return record


#: A job ID of the minted shape that no store holds.
MISSING_JOB = "job-" + "0" * 32
#: Job IDs of another shape than
#: :meth:`~katra.jobs.JobRecord.create` mints. A ``$``-anchored
#: match passes the last one, and only ``fullmatch`` refuses it.
MALFORMED_JOB_IDS = (
    "job-missing",
    "JOB-" + "0" * 32,
    "job-" + "A" * 32,
    MISSING_JOB + "0",
    MISSING_JOB + "\n",
)
#: A fact answer that validates, for a route body that must name one.
A_FACT_ANSWER = FactAnswer(
    key=UnknownRef(element_id="a-flow", attribute="encryption_in_transit").key,
    value="TLS 1.3",
).model_dump(mode="json")


class LookupSpy:
    """A store that records each argument a caller passes to a method of it
    or of a store of its account tables: a ``memory`` store, which keeps accounts, with
    a Machine Account for each ``sub`` of ``subs``."""

    def __init__(self, *subs: str, wrapped: Any = None, arguments: Any = None) -> None:
        self._wrapped = memory_store(*subs) if wrapped is None else wrapped
        self.arguments: list[object] = [] if arguments is None else arguments

    def __getattr__(self, name: str) -> Any:
        from katra.account_tables import AccountTables

        attribute = getattr(self._wrapped, name)
        if name == "account_tables" or isinstance(self._wrapped, AccountTables):
            return LookupSpy(wrapped=attribute, arguments=self.arguments)
        if not inspect.ismethod(attribute) or name.startswith("_"):
            return attribute

        def recorded(*args: Any, **kwargs: Any) -> Any:
            self.arguments.extend([*args, *kwargs.values()])
            return attribute(*args, **kwargs)

        return recorded


def assert_job_ids_read_as_missing(
    send: Callable[[str], httpx.Response],
    store: LookupSpy,
    *,
    foreign: str,
    label: object,
) -> None:
    """Send each malformed job ID, a missing job and the ``foreign`` job of
    another owner through ``send``.

    Each malformed ID must get the status, type and body that the missing job
    and the foreign job get, and ``store`` must receive no malformed ID.
    ``label`` names the request in a failure.
    """
    store.arguments.clear()
    missing, alien, *malformed = (
        (response.status_code, response.headers.get("content-type"), response.content)
        for response in map(send, (MISSING_JOB, foreign, *MALFORMED_JOB_IDS))
    )
    assert missing[0] == 404, label
    assert alien == missing, label
    assert malformed == [missing] * len(MALFORMED_JOB_IDS), label
    reached = [job for job in store.arguments if job in MALFORMED_JOB_IDS]
    assert reached == [], label


def assert_each_route_checks_the_job_id(
    client: TestClient,
    store: LookupSpy,
    *,
    parameter: str,
    foreign: str,
    bodies: Mapping[tuple[str, str], object],
    headers: Mapping[str, str],
    others: Collection[str] = (),
) -> None:
    """Apply :func:`assert_job_ids_read_as_missing` to each route of the app
    that has the path parameter ``parameter``.

    Every other path parameter of the app must be in ``others``, which a test
    of its own checks, so a route that takes a job ID under another name fails
    here. ``bodies`` holds the body that a route validates before its lookup.
    """
    app = client.app
    assert isinstance(app, FastAPI)
    routes = [
        (method, route.path, name)
        for route in app.routes
        if isinstance(route, APIRoute)
        for name in route.param_convertors
        for method in sorted(route.methods or ())
    ]
    assert {name for _, _, name in routes} == {parameter, *others}
    routes = [route for route in routes if route[2] == parameter]

    def send(method: str, path: str, job: str) -> httpx.Response:
        return client.request(
            method,
            path.replace(f"{{{parameter}}}", quote(job, safe="")),
            headers=headers,
            json=bodies.get((method, path)),
        )

    for method, path, _ in routes:
        assert_job_ids_read_as_missing(
            partial(send, method, path), store, foreign=foreign, label=(method, path)
        )


def sample_selection(
    frameworks: Sequence[FrameworkName] = DEFAULT_FRAMEWORKS,
) -> list[FrameworkSelection]:
    """One job's framework selection, with each package's options left empty.

    ``frameworks`` is required and non-empty everywhere a job exists — on the
    submission, on the record and on the engine — with no default on any path,
    which is what stops a caller's omission meaning two different things on two
    installs. So a test that is about something else still has to state one, and
    states it here.

    STRIDE's options model is empty, so ``{}`` is a *complete* selection for it
    rather than a stub. A package with required options needs its own values
    here.
    """
    return [FrameworkSelection(name=name) for name in frameworks]


def stand_in_engine(
    runner: PipelineRunner,
    *,
    limits: SourceLimits,
    deadline_seconds: float,
    frameworks: Sequence[FrameworkSelection],
) -> Engine:
    """An engine that runs ``runner`` for each selection and entry, and holds
    the selection to every package this build carries."""
    return Engine(
        lambda selection, entry: runner,
        carried_frameworks=tuple(PACKAGES),
        limits=limits,
        deadline_seconds=deadline_seconds,
        wave_seconds=0.0,
        frameworks=frameworks,
        assertion_pass=True,
    )


def package_whose_precondition(
    precondition: Any, name: FrameworkName = "stride"
) -> FrameworkPackage:
    """This install's package, with its precondition member replaced.

    **The one thing this repository cannot otherwise test.** STRIDE's
    precondition is total, so a gate that never runs and a gate that always
    passes look identical from every seam — so a member declared, checked on
    the corpus side and never called in ``src/`` shows nothing at any seam. A package
    that can refuse is what tells the two apart, and until a second framework
    lands there is no such package to select.

    Everything else is the shipped package: the same lanes, the same rules and
    the same text on disk. So a graph built over this is the shipped topology,
    and what the precondition answers is the only difference.

    The parameter is ``Any`` because the defect cases are the point. A caller
    hands this a member that is not callable at all, or one that raises, and the
    gate has to refuse both.
    """
    return replace(PACKAGES[name], precondition=precondition)


def package_answering(result: Any, name: FrameworkName = "stride") -> FrameworkPackage:
    """The same, for a precondition that answers ``result`` about any model.

    ``result`` is ``Any`` rather than a ``PreconditionResult``: one caller hands
    it a value outside the three states, because refusing that is the run-time
    gate's own fail-closed rule.
    """
    return package_whose_precondition(lambda graph: result, name)


def carrying(monkeypatch: Any, package: FrameworkPackage) -> None:
    """Register one package under its own name for the length of a test.

    Patches the registry rather than the name it is read through:
    :func:`~katra.frameworks.package_for` reads the module global, and
    the graph holds no package of its own.
    """
    monkeypatch.setattr(
        framework_registry,
        "PACKAGES",
        MappingProxyType({**PACKAGES, package.name: package}),
    )


def repo_package_loaders(
    frameworks: Sequence[FrameworkName] = DEFAULT_FRAMEWORKS,
) -> dict[FrameworkName, MarkdownLoader]:
    """One loader per selected package, rooted where this repo ships its text.

    The third of :func:`~katra.graph.build_pipeline`'s three roots, and
    the only one that is per framework. Built here so a test naming a selection
    does not also have to know that a package's text lives at
    ``frameworks/<name>/``.
    """
    return {
        name: MarkdownLoader(CHECKOUT_ROOT / "frameworks" / name) for name in frameworks
    }


DESCRIPTION_TEXT = (
    "Customers log in to the web app; customers log in from the browser."
    " The web app runs on Cloud Run, and orders are stored in Postgres."
)
"""The submitted text every scripted job carries.

Every ``source_excerpt`` in :func:`valid_model` and the quote ground in
:func:`sample_threat` are verbatim spans of *this string*, because the gate
checks an excerpt against the source it cites the same way the fan-in checks a
threat's quote. A fixture citing words its own job never carried is the exact
defect that check exists to catch, and one used by 29 tests would have failed
all of them.
"""


#: A process three hops from the login flow the sample draft's grounds name:
#: it reads the orders store, which is itself two hops from the login. So it
#: sits past the fan-in bound (:data:`~katra.fan_in.BOUND_HOPS`).
REPORTING_JOB = "process:reporting-job"


def three_hop_model(source_label: str = DEFAULT_DESCRIPTION_LABEL) -> SystemModel:
    """:func:`valid_model` with a reporting job that reads the orders store."""
    model = valid_model(source_label)
    job = Process(
        id=REPORTING_JOB,
        name="Reporting Job",
        technology="cron",
        trust_zone="boundary:internal-network",
        exposure="unknown",
        interface_kind="non-web",
        citations=[
            Citation(excerpt="orders are stored in Postgres", label=source_label)
        ],
    )
    read = DataFlow(
        id=f"flow:{REPORTING_JOB}>store:orders-db>read-orders",
        name="Read Orders",
        source=REPORTING_JOB,
        destination="store:orders-db",
        protocol="unknown",
        authentication=ElementControl(state="unknown"),
        data_description="orders",
        encryption_in_transit=ElementControl(state="unknown"),
        operations="read",
        citations=[
            Citation(excerpt="orders are stored in Postgres", label=source_label)
        ],
    )
    return model.model_copy(
        update={
            "processes": [*model.processes, job],
            "data_flows": [*model.data_flows, read],
        }
    )


def emitted(model: SystemModel) -> str:
    """``model`` as the extraction and repair nodes emit it: no capabilities."""
    return json.dumps(emitted_model(model.model_dump(mode="json")))


def write_text(element: Element, attribute: str, text: str) -> None:
    """Write ``text`` into ``attribute``, as a control where the field is one."""
    value = control_from_text(text) if attribute in CONTROL_FIELDS else text
    setattr(element, attribute, value)


def scope_graph_of(model: SystemModel) -> SystemGraph:
    """The :meth:`~katra.jobs.Checkpoint.scope_graph` of ``model``."""
    return Checkpoint(system_model=model, assertions=None).scope_graph()


def valid_model(source_label: str = DEFAULT_DESCRIPTION_LABEL) -> SystemModel:
    """The shared gate-passing model.

    ``source_label`` is a parameter because the citation rule checks it against
    the *job's* labels: a model whose excerpts cite a source the job did not
    carry is invalid, so a test submitting its own labels must say so here too.
    Its excerpts are spans of :data:`DESCRIPTION_TEXT`, so it also passes the
    rule that the excerpt is really *in* that source.
    """
    return SystemModel(
        external_entities=[
            ExternalEntity(
                id="entity:customer",
                name="Customer",
                kind="human",
                trust_zone="boundary:internet",
                citations=[
                    Citation(
                        excerpt="customers log in from the browser", label=source_label
                    )
                ],
                assets=["pii"],
            )
        ],
        processes=[
            Process(
                id="process:web-app",
                name="Web App",
                technology="Python/FastAPI on Cloud Run",
                trust_zone="boundary:internal-network",
                exposure="internet-facing",
                interface_kind="web",
                citations=[
                    Citation(
                        excerpt="the web app runs on Cloud Run", label=source_label
                    )
                ],
            )
        ],
        data_stores=[
            DataStore(
                id="store:orders-db",
                name="Orders DB",
                technology="Cloud SQL Postgres",
                trust_zone="boundary:internal-network",
                data_classification="confidential",
                encryption_at_rest=ElementControl(state="unknown"),
                citations=[
                    Citation(
                        excerpt="orders are stored in Postgres", label=source_label
                    )
                ],
                assets=["business-critical-data", "pii"],
            )
        ],
        data_flows=[
            DataFlow(
                id="flow:entity:customer>process:web-app>login",
                name="Login",
                source="entity:customer",
                destination="process:web-app",
                protocol="HTTPS",
                authentication=ElementControl(state="stated", detail="session cookie"),
                data_description="credentials in, session out",
                encryption_in_transit=ElementControl(state="stated", detail="TLS 1.3"),
                operations="unknown",
                citations=[
                    Citation(
                        excerpt="customers log in from the browser", label=source_label
                    )
                ],
            ),
            DataFlow(
                id="flow:process:web-app>store:orders-db>store-order",
                name="Store Order",
                source="process:web-app",
                destination="store:orders-db",
                protocol="Postgres wire protocol",
                authentication=ElementControl(
                    state="stated", detail="IAM database auth"
                ),
                data_description="order rows",
                encryption_in_transit=ElementControl(state="unknown"),
                operations="write",
                citations=[
                    Citation(
                        excerpt="orders are stored in Postgres", label=source_label
                    )
                ],
            ),
        ],
        trust_boundaries=[
            TrustBoundary(
                id="boundary:internet",
                name="Internet",
                kind="network",
                citations=[
                    Citation(
                        excerpt="customers log in from the browser", label=source_label
                    )
                ],
            ),
            TrustBoundary(
                id="boundary:internal-network",
                name="Internal Network",
                kind="network",
                citations=[
                    Citation(
                        excerpt="the web app runs on Cloud Run", label=source_label
                    )
                ],
            ),
        ],
        assumptions=[
            Assumption(
                assumption="web app is internet-facing",
                element_id="process:web-app",
                attribute="exposure",
                basis="customers reach it directly from the browser",
            )
        ],
    )


def without_processes(*protocols: str) -> SystemModel:
    """A model with no process: the two flows of :func:`valid_model` run between
    its entity and its store, one in each direction, and state ``protocols``."""
    model = valid_model()
    ends = (model.external_entities[0].id, model.data_stores[0].id)
    flows = [
        flow.model_copy(
            update={
                "id": f"flow:{source}>{destination}>{flow.id.rpartition('>')[2]}",
                "source": source,
                "destination": destination,
                "protocol": protocol,
            }
        )
        for flow, protocol, (source, destination) in zip(
            model.data_flows, protocols, (ends, ends[::-1]), strict=True
        )
    ]
    return model.model_copy(
        update={"processes": [], "data_flows": flows, "assumptions": []}
    )


#: A drawn network: the trust boundaries, each element as its name, its type
#: and its trust boundary (``None`` is no trust boundary), and each one-way
#: data flow as its source, its destination and its label.
DrawnNetwork = tuple[
    tuple[str, ...],
    tuple[tuple[str, str, str | None], ...],
    tuple[tuple[str, str, str], ...],
]

#: The firewall of #2638: one element with an interface in each of three
#: networks, which no single trust boundary holds.
FIREWALL: DrawnNetwork = (
    ("Internet", "DMZ", "LAN"),
    (
        ("Client", "entity", "Internet"),
        ("Router", "process", "Internet"),
        ("Firewall", "process", None),
        ("Web Server", "process", "DMZ"),
        ("App Server", "process", "LAN"),
        ("Database", "store", "LAN"),
    ),
    (
        ("Client", "Router", "request"),
        ("Router", "Firewall", "forward traffic"),
        ("Firewall", "Web Server", "https request"),
        ("Web Server", "Firewall", "api call"),
        ("Firewall", "App Server", "api call"),
        ("App Server", "Database", "query"),
    ),
)


def drawn_model(network: DrawnNetwork) -> SystemModel:
    """``network`` as a System Model, with each control ``unknown``, as a
    diagram gives it, and ``unknown`` as the zone of each element in no
    trust boundary."""
    zones, elements, flows = network
    unknown = ElementControl(state="unknown")
    ids = {name: make_element_id(kind, name) for name, kind, _ in elements}

    def zone(boundary: str | None) -> str:
        return "unknown" if boundary is None else make_element_id("boundary", boundary)

    def build(name: str, kind: str, boundary: str | None) -> Element:
        element_id, trust_zone = ids[name], zone(boundary)
        if kind == "entity":
            return ExternalEntity(
                id=element_id, name=name, trust_zone=trust_zone, kind="external-system"
            )
        if kind == "store":
            return DataStore(
                id=element_id,
                name=name,
                trust_zone=trust_zone,
                technology="unknown",
                data_classification="unknown",
                encryption_at_rest=unknown,
            )
        return Process(
            id=element_id,
            name=name,
            trust_zone=trust_zone,
            technology="unknown",
            exposure="unknown",
            interface_kind="unknown",
        )

    built = [build(*element) for element in elements]
    return SystemModel(
        external_entities=[e for e in built if isinstance(e, ExternalEntity)],
        processes=[e for e in built if isinstance(e, Process)],
        data_stores=[e for e in built if isinstance(e, DataStore)],
        data_flows=[
            DataFlow(
                id=make_flow_id(ids[source], ids[destination], label),
                name=label,
                source=ids[source],
                destination=ids[destination],
                protocol="unknown",
                authentication=unknown,
                data_description="unknown",
                encryption_in_transit=unknown,
                operations="unknown",
            )
            for source, destination, label in flows
        ],
        trust_boundaries=[
            TrustBoundary(id=zone(name), name=name, kind="network") for name in zones
        ],
    )


def sample_draft(
    threat_id: str = "S-01",
    category: str = "spoofing",
    **overrides: Any,
) -> DraftThreat:
    """One lane agent's draft against valid_model(), before the critic rules."""
    threat = sample_threat(threat_id, category, **overrides)
    # Exactly the fields a draft declares, read off the draft, for the reason
    # :func:`sample_proposal` gives: naming the ruling's fields here is a second
    # reader of what a ruling adds.
    ruled = threat.model_dump()
    return STRIDE_DRAFT.model_validate(
        {
            name: value
            for name, value in ruled.items()
            if name in DraftThreat.model_fields
        }
    )


def asvs_claim_id(requirement: str) -> str:
    """The composed ASVS claim ID of a requirement: ``V1.2.4`` gives
    ``v5.0.0-1.2.4``."""
    return f"v5.0.0-{requirement.removeprefix('V')}"


def asvs_draft(**overrides: Any) -> DraftRequirementRuling:
    """One ASVS lane's draft on requirement 6.2.1, built from sample_draft()."""
    threat = sample_draft("S-01").model_dump(
        exclude={"category", "verb", "attacker_position", "severity", "mitigations"}
    )
    return ASVS_DRAFT.model_validate(
        {
            **threat,
            "framework": "asvs",
            "framework_version": PACKAGES["asvs"].version,
            "id": "v5.0.0-6.2.1",
            "chapter": "authentication",
            **overrides,
        }
    )


def sample_proposal(
    threat_id: str = "S-01",
    category: str = "spoofing",
    **overrides: Any,
) -> ThreatProposal:
    """What a lane agent emits for sample_draft(), before resolution.

    The same two facts the draft is grounded on, *named* rather than
    serialized: the quote as a candidate, the crossing as a catalog ID. So
    resolving this against ``valid_model()``'s catalog, in the lane the second
    argument names, reproduces ``sample_draft()`` exactly — the property the
    two fixtures exist together to let a test assert.

    ``framework`` and ``framework_version`` are excluded alongside ``id``: all
    three are the *service's* to stamp, composed by
    :func:`~katra.evidence.resolve_proposals` from the package it is
    resolving for, so a proposal carrying them would be an agent asserting its
    own provenance.
    """
    threat = sample_threat(threat_id, category)
    # Exactly the fields the proposal declares, read off the proposal. A
    # hand-kept list of what to drop is a second reader of "which fields does a
    # ruling add", and it breaks on the day the ruling adds one.
    ruled = threat.model_dump(mode="json")
    fields: dict[str, Any] = {
        name: value
        for name, value in ruled.items()
        if name in ThreatProposal.model_fields
    }
    # Called with the threat ID the resolved draft will carry, because that is
    # what a test is talking about — the proposal itself names only the number,
    # and the lane supplies the letter.
    fields["sequence"] = int(threat_id.split("-")[1])
    fields["quotes"] = [
        {
            "text": "Customers log in to the web app",
            "source_label": DEFAULT_DESCRIPTION_LABEL,
        }
    ]
    fields["evidence_refs"] = ["crossing:flow:entity:customer>process:web-app>login"]
    fields.update(overrides)
    return ThreatProposal.model_validate(fields)


def severity(likelihood: Rating = "medium", impact: Rating = "high") -> Severity:
    return Severity(
        likelihood=likelihood, impact=impact, justification="Stated model fact."
    )


def sample_ruling(threat_id: str = "S-01", **overrides: Any) -> ThreatRuling:
    """The critic's ruling on one sample_draft(), overridable per test.

    Carries no ``severity``, which is the common case: the agent's rating
    stands unless the calibration step replaced it.
    """
    fields: dict[str, Any] = {
        "id": threat_id,
        "confidence": "high",
        "verdict": ProposedVerdict(),
    }
    fields.update(overrides)
    return ThreatRuling(**fields)


def sample_threat(
    threat_id: str = "S-01",
    category: str = "spoofing",
    **overrides: Any,
) -> Threat:
    """One valid confirmed threat against valid_model(), overridable per test."""
    fields: dict[str, Any] = {
        "id": threat_id,
        "framework": "stride",
        "framework_version": PACKAGES["stride"].version,
        "category": category,
        "title": "Session cookie theft enables account takeover",
        "description": "Stolen session cookies let an attacker impersonate"
        " the customer against the web app.",
        "affected_element_ids": ["flow:entity:customer>process:web-app>login"],
        # The default draft's action, matching its title: a stolen session used
        # against the web app. In another lane, the first verb the lane may
        # file, so a default draft is never misfiled. Tests that care about
        # identity override it.
        "verb": (
            "use-credential"
            if category == "spoofing"
            else next(
                verb
                for verb, lanes in STRIDE_DRAFT.lanes_of_verb.items()
                if category in lanes
            )
        ),
        # A stolen cookie replayed from the attacker's own machine.
        "attacker_position": "outside",
        # One quote and one derived fact, so a default draft exercises two
        # branches rather than the cheapest one. The quote is a verbatim span of
        # the source ``sample_report`` submits, so it verifies through the
        # ladder; tests that need a failing quote override this field.
        "grounds": [
            Ground(
                kind="quote",
                text="Customers log in to the web app",
                source_label=DEFAULT_DESCRIPTION_LABEL,
            ),
            Ground(
                kind="derived-fact",
                flow_id="flow:entity:customer>process:web-app>login",
            ),
        ],
        "severity": Severity(
            likelihood="medium",
            impact="high",
            justification="Commodity attack against exposed sessions.",
        ),
        "confidence": "high",
        "mitigations": [Mitigation(summary="Set HttpOnly and Secure on cookies")],
        "verdict": Verdict(status="confirmed"),
    }
    fields.update(overrides)
    return STRIDE_THREAT(**fields)


def asking_threat(*refs: UnknownRef) -> Threat:
    """A ``needs-info`` threat whose verdict names ``refs``, so a report asks them."""
    return sample_threat(
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=list(refs),
        )
    )


def sample_analysis(
    threats: list[Threat] | None = None,
    rejected_threats: list[Threat] | None = None,
    **marks: Any,
) -> ThreatAnalysis:
    """One STRIDE analysis block over valid_model(), summary already computed.

    ``marks`` passes this block's own mark lists straight through, so a test
    about mark placement states only the mark it is about. The summary is not
    among them: the block recounts its own contents, so a fixture that let a
    caller pass one would let a test assert against a number the schema is about
    to reject.
    """
    if threats is None:
        threats = [sample_threat()]
    if rejected_threats is None:
        rejected_threats = []
    return STRIDE_BLOCK(
        framework="stride",
        framework_version=PACKAGES["stride"].version,
        disclaimer=STRIDE_DISCLAIMER,
        claims=[*threats],
        rejected_claims=[*rejected_threats],
        summary=STRIDE_BLOCK.summarize(threats, rejected_threats),
        **marks,
    )


def applied_projection(
    model: SystemModel, catalog: AssertionCatalog
) -> tuple[SystemModel, tuple[Projection, ...]]:
    """What :func:`~katra.assertions.apply_projection` gives where ``prepare``
    reads the refusals of the gate for the same two records."""
    return apply_projection(model, catalog, projection_rejections(model, catalog))


def refused_projections(record: AssertionRecord) -> AssertionRecord:
    """``record`` as ``prepare`` keeps it where the validity gate refuses each
    projection that writes an attribute, so the model holds each value that
    extraction wrote, as ``valid_model()`` does in :func:`sample_report`."""
    outcomes = [
        ProjectionOutcome(
            element_id=found.element_id, attribute=found.attribute, status="held-back"
        )
        if PROJECTION_EFFECT[found.reason] == "leave"
        else ProjectionOutcome(
            element_id=found.element_id,
            attribute=found.attribute,
            status="rejected",
            gate_codes=("invalid-reference",),
        )
        for found in project(record.catalog)
    ]
    return record.model_copy(update={"projections": outcomes})


def sample_report(
    threats: list[Threat] | None = None,
    rejected_threats: list[Threat] | None = None,
    *,
    analyses: list[Any] | None = None,
    **marks: Any,
) -> Report:
    """A complete, internally consistent report over valid_model().

    One STRIDE block by default, built from ``threats`` and ``rejected_threats``.
    ``analyses`` replaces that block outright, for the tests that are about the
    envelope rather than about STRIDE — a second framework's block, or two, or
    none. The job's own ``frameworks`` list follows whatever the blocks are,
    since the envelope checks the two agree and a fixture that let them drift
    would fail every test for one reason.

    ``marks`` are routed by **which model declares the field**: the envelope
    carries exactly one mark list (``shared_element_names``, which annotates the
    shared model) and every other mark belongs to a block. So a test still names
    a mark once, and the schema decides where it lands. Passing block marks
    alongside an explicit ``analyses`` is refused rather than silently dropped.
    """
    model = valid_model()
    block_marks = {key: value for key, value in marks.items() if key not in _ENVELOPE}
    envelope_marks = {key: value for key, value in marks.items() if key in _ENVELOPE}
    if analyses is None:
        analyses = [sample_analysis(threats, rejected_threats, **block_marks)]
    elif block_marks or threats is not None or rejected_threats is not None:
        raise TypeError(
            "sample_report(analyses=...) builds the blocks itself;"
            f" pass {sorted({*block_marks, 'threats', 'rejected_threats'})} to"
            " sample_analysis() instead"
        )
    created = datetime(2026, 7, 18, 14, 3, 21, tzinfo=UTC)
    return Report(
        job=Job(
            id="job-8f3a2c91",
            created_at=created,
            completed_at=datetime(2026, 7, 18, 14, 4, 9, tzinfo=UTC),
            frameworks=[FrameworkSelection(name=block.framework) for block in analyses],
        ),
        input=InputRef.of(
            system_name="Order Service",
            sources=[Source.description(DESCRIPTION_TEXT)],
        ),
        nodes=[
            NodeRun(node="extract", model="gemini-2.5-flash", duration_ms=3200),
            NodeRun(node="critic_stride", model="gemini-2.5-pro", duration_ms=14500),
            NodeRun(node="assemble", duration_ms=20),
        ],
        system_model=model,
        boundary_crossings=model.boundary_crossings(),
        elements_analyzed=len(model.elements()),
        analyses=analyses,
        **envelope_marks,
    )


#: The mark lists the *envelope* declares. Everything else a caller names is a
#: block's, which is what :func:`sample_report` routes on. Derived from the
#: schema rather than listed, so a mark that moves between the two moves here
#: with it.
_ENVELOPE = frozenset(Report.model_fields)

#: What ``frameworks/stride/disclaimer.md`` says, read once. The block's
#: ``disclaimer`` is the package's own text, so a fixture spelling its own would
#: be asserting against a sentence the service never serves.
STRIDE_DISCLAIMER = (
    MarkdownLoader(CHECKOUT_ROOT / "frameworks" / "stride").load("disclaimer").strip()
)

EMPTY_CLAIMS = '{"claims": []}'


def claims_json(*claims: BaseModel) -> str:
    """A lane-agent or critic node's emission: the list inside its ``claims`` key.

    The wrapper is the node's output-schema shape, not the domain's, so tests
    build it here rather than each spelling it out. A bare array is invalid,
    because the output schema must be convertible.

    The key is ``claims`` rather than ``threats`` because one shared
    ``prompts/analyze.md`` serves every registered framework's lane agents; see
    :class:`~katra.claims.ProposalBatch`.
    """
    return json.dumps({"claims": [claim.model_dump(mode="json") for claim in claims]})


def translator_of(model):
    """The configured ``LiteLlm`` behind one bound tier's adapter.

    One reader for what is otherwise a chain every test would spell for itself.
    ``build_tier_adapters`` returns an
    :class:`~katra.provider.ExecutedLlm`, and the translator holding
    the credential, the constructor kwargs and the client sits on the provider
    side of its seam. A test asking what reached LiteLLM is asking about that
    object.
    """
    executor = model.executor
    assert isinstance(executor, InProcessExecutor), (
        "this tier runs somewhere other than in process, so there is no"
        f" translator here to inspect: {type(executor).__name__}"
    )
    return executor.translator


#: The key the injected OpenAI SDK client below holds. Deliberately unlike any
#: credential a test declares: that client composes the ``Authorization`` header
#: from its own key rather than from the one the adapter resolved, so a test
#: whose declared key equalled this string would read its own scaffolding back
#: and call it evidence about the adapter.
SDK_CLIENT_KEY = "not-a-real-sdk-client-key"

#: The variables litellm reads a key out of on its own, per vendor that takes
#: one. Written down rather than derived from the vendor's name, because
#: litellm's spelling is not this registry's: Bedrock's bearer token is
#: ``AWS_BEARER_TOKEN_BEDROCK``, and the Gemini Developer API reads two names. A
#: derived ``{NAME}_API_KEY`` matches none of those.
#:
#: One table for two readers. ``tests/test_vendors.py`` asks whether the
#: registry refuses such a variable, and ``tests/test_transport_conformance.py``
#: asks what one of them puts on the wire. Spelled twice, a renamed variable
#: would leave one of those two asserting about a name litellm no longer reads.
AMBIENT_KEY_VARS: Mapping[VendorName, tuple[str, ...]] = MappingProxyType(
    {
        "anthropic": ("ANTHROPIC_API_KEY",),
        "openai": ("OPENAI_API_KEY",),
        "bedrock": ("AWS_BEARER_TOKEN_BEDROCK",),
        "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        "openrouter": ("OPENROUTER_API_KEY", "OR_API_KEY"),
    }
)


def _injecting_client_class(
    client_cls: type, client_for: Callable[[Mapping[str, list] | None], Any]
) -> type:
    """``client_cls``, handing litellm the client of ``client_for`` instead of
    a real connection.

    Takes the class rather than naming one, the way
    :func:`katra.charges.charge_capturing_client_class` does — the
    translator under test may be carrying either ADK's own client or the
    charge-capturing subclass, and this must not care which.

    Each call gets the event hooks that the tier's own client gives a call
    to its model (:func:`katra.connect_limit.connect_bounding_client_class`),
    or no hooks where that client gives none.
    """

    class _Injecting(client_cls):
        async def acompletion(self, model, messages, tools, **kwargs):
            hooks_for = getattr(self, "event_hooks_for", None)
            hooks = hooks_for(model) if hooks_for is not None else None
            return await super().acompletion(
                model, messages, tools, client=client_for(hooks), **kwargs
            )

    return _Injecting


#: Each vendor row that :func:`inject_transport` reaches: through the OpenAI
#: SDK for ``openai``, and through litellm's ``AsyncHTTPHandler`` for the rest.
_INJECTABLE_VENDORS = frozenset(
    {"openai", "openrouter", "anthropic", "vertex", "gemini", "bedrock"}
)


def inject_transport(
    adapter: Any,
    vendor: VendorName,
    handle: Callable[[httpx.Request], httpx.Response],
) -> None:
    """Point one built adapter's client at ``handle`` instead of a network.

    litellm reaches a vendor through one of two clients, and which one is its
    decision rather than the registry's: the OpenAI SDK where the provider is
    OpenAI-compatible and it has an SDK for it, and its own ``AsyncHTTPHandler``
    where it composes the request itself — which is the path every
    OpenRouter, Anthropic, Vertex, Gemini Developer API and Bedrock call
    takes. The injection therefore has to know which, and a vendor litellm
    reaches a third way raises here rather than quietly running against
    nothing.

    Each rung of the adapter's ladder gets the injection. Each call gets a new
    client over ``handle``, with the event hooks that the
    tier's own client gives that call, so the call log times it as it times a
    real call.

    The seam is the client ADK already exposes for testability, so nothing in
    ``src/`` learns that a test is running, and the kwargs the adapter was built
    with reach litellm unchanged.

    **The two routes do not carry the same evidence about a credential.** On the
    OpenAI path the SDK client this builds holds a key of its own, and that key
    is what reaches the header, so nothing there says which key the adapter
    resolved. On the OpenRouter and Anthropic path litellm composes the request
    itself from the key it resolved, so the header is evidence. One reader for
    both, in this file, because two copies of this chain would answer that
    differently.
    """
    # Deferred, and not a style choice: importing ``litellm`` at module level
    # here would sort above ``katra`` and so could pull the library
    # in before ``model_gate`` pins its model-cost map to the installed copy.
    # ``binding`` defers its own ADK import for the same ordering.
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
    from openai import AsyncOpenAI

    if vendor not in _INJECTABLE_VENDORS:  # pragma: no cover - reached another way
        raise NotImplementedError(
            f"no transport seam for {vendor!r}: litellm reaches it through a"
            " client this file has not met, and a call that fell through here"
            " would reach the real provider"
        )

    def client_for(hooks: Mapping[str, list] | None) -> Any:
        connection = httpx.AsyncClient(
            transport=httpx.MockTransport(handle), event_hooks=hooks
        )
        if vendor == "openai":
            return AsyncOpenAI(api_key=SDK_CLIENT_KEY, http_client=connection)
        client = AsyncHTTPHandler()
        client.client = connection
        return client

    # One layer in: the adapter is an ``ExecutedLlm`` over the seam, and the
    # translators holding the tier's credential are on the provider side of it.
    # Each rung has its own, and a rung with no injection would reach the
    # network.
    for translator in adapter.executor.translators.values():
        inner = translator.llm_client
        injecting = _injecting_client_class(type(inner), client_for)
        # ADK's own client takes no arguments; the charge-capturing one carries
        # the vendor and the arrangement its tier declared. Asked of the instance
        # being replaced rather than decided from the vendor, so the two stay one
        # seam.
        translator.llm_client = (
            injecting(inner.vendor, inner.mode)
            if hasattr(inner, "vendor")
            else injecting()
        )


def served_build(requested_route: str) -> str:
    """The **bare** build a scripted model claims answered.

    Bare, because that is what a provider returns: the vendor prefix belongs to
    the router, and nothing in a response carries it. Use :func:`served_route`
    for what the recorded served identity should be.
    """
    return f"{requested_route.rpartition('/')[2]}-served"


def served_route(requested_route: str) -> str:
    """The vendor-prefixed served identity, as ``join_served`` builds it."""
    return join_served(requested_route, served_build(requested_route))


def scripted_usage() -> types.GenerateContentResponseUsageMetadata:
    """The usage block a scripted model reports, in the provider's own spelling.

    Five distinct values, none of them a sum of the others, so a test can tell
    which neutral field each provider counter landed in — a block of equal
    numbers would pass a mapping that transposed two of them. ``thoughts`` sits
    outside ``candidates`` here, which is the Gemini-family reading; the
    recorded fields are deliberately not cross-checked, so the OpenAI-family
    reading is equally recordable.
    """
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=1100,
        cached_content_token_count=700,
        candidates_token_count=300,
        thoughts_token_count=9000,
        total_token_count=10400,
    )


def report_state(
    report: Report,
    *,
    answered: Sequence[FactAnswer] = (),
    links: Sequence[LinkAnswer] = (),
    final: bool = False,
    shown: Sequence[UnknownKey] = (),
    skipped: Sequence[UnknownKey] = (),
    corrections: Sequence[FactAnswer] = (),
) -> AnswerState:
    """The Answer State of a finished run whose report is ``report``."""
    return AnswerState(
        checkpoint=Checkpoint(
            system_model=report.system_model, assertions=report.assertions
        ),
        frameworks={s.name: s.options for s in report.job.frameworks},
        analyses=report.analyses,
        asks=True,
        waiting=False,
        final=final,
        sources=(),
        answers=AnswerSet(facts=tuple(answered), links=tuple(links)),
        shown=shown,
        skipped=skipped,
        corrections=corrections,
        revision=0,
        resumed_by=None,
    )


def rungs_of(adapter) -> list[str]:
    """The rungs of one built tier adapter's format ladder, best first."""
    return list(adapter.executor.ladder.rungs)


async def collected(responses: AsyncGenerator[LlmResponse, None]) -> list[LlmResponse]:
    """Every response an adapter yields, in order."""
    return [response async for response in responses]


class ScriptedLlm(BaseLlm):
    """One node's model: replays a fixed emission and records the request.

    It reports a ``model_version`` distinct from the configured ``model``, the
    way a real provider does — the pinned string names a family, the served
    build names what answered. Keeping them different is what lets a test tell
    "recorded what was asked for" apart from "recorded what ran", and it is
    what makes the execution-identity path reachable at all without a live
    provider.

    It reports ``usage_metadata`` for the same reason: a stand-in that
    answered for free would leave the token-accounting path unreachable
    offline, and the one number the accounting exists to surface — reasoning
    tokens — is the one no visible output would reveal.
    """

    reply: str
    seen: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.seen.append(llm_request.config.system_instruction or "")
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=self.reply)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


class SlowLlm(ScriptedLlm):
    """A stand-in that takes measurable time to answer.

    Every other stand-in replies instantly, which makes a whole class of timing
    defect invisible: a model's latency can be charged to the wrong node and
    every offline duration still reads as ~0 ms either way. This one waits long
    enough to land on one side of a millisecond-resolution assertion.
    """

    delay_s: float = 0.05

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        await asyncio.sleep(self.delay_s)
        async for response in super().generate_content_async(llm_request, stream):
            yield response


class RulingByIdLlm(ScriptedLlm):
    """A review node's model that rules on each draft ID its request names.

    Each call answers ``rulings[id]`` for each ID that the call's instruction
    quotes, in the order of ``rulings``, less the IDs in ``drop``. So a
    critic call that reads one batch rules on that batch alone, as a model
    that reads only its own drafts does. ``extra`` is returned by every call
    beside them. ``seen`` holds each call's instruction.
    """

    reply: str = ""
    rulings: dict[str, dict[str, Any]] = Field(default_factory=dict)
    drop: frozenset[str] = frozenset()
    extra: list[dict[str, Any]] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        answer = [
            ruling
            for claim_id, ruling in self.rulings.items()
            if f'"{claim_id}"' in instruction and claim_id not in self.drop
        ]
        text = json.dumps({"claims": [*answer, *self.extra]})
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def on_ruling_by_id(
    pipeline: Pipeline, node: str, rulings: dict[str, dict[str, Any]], **fields: Any
) -> RulingByIdLlm:
    """Bind ``node`` of ``pipeline`` to a :class:`RulingByIdLlm`, and return it."""
    agent = pipeline.model_agents()[node]
    model = RulingByIdLlm(model=agent.canonical_model.model, rulings=rulings, **fields)
    agent.model = model
    return model


class SilentLlm(ScriptedLlm):
    """A stand-in whose response carries no ``model_version``.

    Stands for a provider that reported no served build. Such a node must end
    up with no fingerprint rather than one keyed on what was merely requested.

    It still reports usage, which is the point of keeping the two apart: a
    token count is a fact about the call whether or not the provider also named
    the build that served it, so the missing build must affect the fingerprint
    and nothing else.
    """

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.seen.append(llm_request.config.system_instruction or "")
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=self.reply)]),
            usage_metadata=scripted_usage(),
        )


class UnmeteredLlm(ScriptedLlm):
    """A stand-in whose response carries no usage block at all.

    The other half of :class:`SilentLlm`: a provider that named its build and
    metered nothing. Such a node must carry no ``usage`` rather than a zeroed
    one, so a roll-up cannot read an unmeasured call as a free call.
    """

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.seen.append(llm_request.config.system_instruction or "")
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=self.reply)]),
            model_version=served_build(self.model),
        )


class RetriedLlm(ScriptedLlm):
    """A stand-in whose answer says two attempts failed before it.

    The stamp is what the retry driver writes on a response it had to retry,
    so this stands for a node that cost three prompts and metered one.
    """

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        async for response in super().generate_content_async(llm_request, stream):
            response.custom_metadata = {ATTEMPTS_METADATA_KEY: 3}
            yield response


class ChargedLlm(ScriptedLlm):
    """A stand-in whose answer carries what the provider said it charged.

    The stamp is what an adapter on a charge-reporting vendor writes, so this
    stands for a node whose cost is a figure rather than an arithmetic.
    """

    #: The charge every node of this stand-in reports, in USD. A ClassVar,
    #: because ``ScriptedLlm`` is a pydantic model and an annotated attribute
    #: there would be a field.
    charge: ClassVar[float] = 0.0037

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        async for response in super().generate_content_async(llm_request, stream):
            response.custom_metadata = {CHARGE_METADATA_KEY: self.charge}
            yield response


class UpstreamNamingLlm(ScriptedLlm):
    """A stand-in whose answer names the upstream that served it.

    The stamp an adapter writes for a gateway route. A direct vendor names
    none, which is what every other stand-in here represents.
    """

    #: What the provider says answered. A serving organisation, not a build.
    upstream: ClassVar[str] = "DeepInfra"

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        async for response in super().generate_content_async(llm_request, stream):
            response.custom_metadata = {UPSTREAM_METADATA_KEY: self.upstream}
            yield response


#: What the capability reader says where a test scripts nothing: no capability.
EMPTY_CAPABILITIES = '{"capabilities": []}'


def scripted_pipeline(
    replies: dict[str, str],
    *,
    llm_class: type[ScriptedLlm] = ScriptedLlm,
    entry: Entry = ENTRY_EXTRACT,
    sampling: SamplingConfig | None = None,
    frameworks: Sequence[FrameworkName] = DEFAULT_FRAMEWORKS,
    assertions: bool = False,
    capability_reader: bool = False,
) -> tuple[Pipeline, dict[str, ScriptedLlm]]:
    """The real graph, with every LLM node bound to its own scripted stand-in.

    Repo package text, repo prompts, repo tier and sampling config — only the
    model's text is faked, so the topology, the per-tier binding and the
    provenance stamping under test are the shipped ones. The tier adapters are
    short-circuited by passing ``resolve_model`` directly: building them would
    run the credential check, which an offline test has no credentials to pass.

    ``replies`` and the returned map are both keyed by **graph node name** —
    ``analyze_stride_spoofing``, ``critic_stride`` — which is what a test talks
    about. A node with no scripted reply emits an empty claim list, and the
    capability reader an empty reading.

    ``frameworks`` is the selection the graph is built for, because a graph is
    built for one selection (:func:`~katra.graph.build_pipeline`). The returned
    map covers whatever LLM nodes that selection produced.

    ``sampling`` substitutes another *legal* deployment's decoding params for
    the shipped ones. The shipped file leaves several offered params unset, so
    without this the only values any test ever stamps are the ones this
    repository happens to ship — and a param no test sets is a param whose
    journey to the report nothing checks.

    **The stand-ins are named by walking the built graph, not by inverting the
    tier map.** That map is not invertible: every lane a node map does not
    set resolves on one ``analyze/<framework>`` key, so a tier name does not
    identify a node. The resolver therefore mints a fresh stand-in per
    call — one per node, where production shares one adapter per tier — and the
    walk afterwards is what learns which node got which. Per-node rather than
    per-tier is also what keeps ``seen`` a record of one node's prompts.
    """
    minted: list[ScriptedLlm] = []
    tiers = repo_tiers()

    def resolve(tier_node: str) -> BaseLlm:
        model = llm_class(
            model=BASE_MODEL if tiers.binding_of(tier_node) == "base" else STRONG_MODEL,
            reply=EMPTY_CLAIMS,
            seen=[],
        )
        minted.append(model)
        return model

    sampling = sampling or load_sampling(
        CHECKOUT_ROOT / "config" / "sampling.toml", env={}
    )
    pipeline = build_pipeline(
        prompt_loader=MarkdownLoader(CHECKOUT_ROOT / "prompts"),
        domain_loader=MarkdownLoader(CHECKOUT_ROOT / "domains"),
        package_loaders=repo_package_loaders(frameworks),
        binding=NodeBinding.from_configs(tiers, sampling, resolve),
        frameworks=frameworks,
        entry=entry,
        assertions=assertions,
        capability_reader=capability_reader,
    )

    models = {
        name: node.model
        for name, node in pipeline.model_agents().items()
        if isinstance(node.model, ScriptedLlm)
    }
    if len(models) != len(minted):
        raise AssertionError(
            f"scripted {len(minted)} stand-ins but found {len(models)} on the"
            " built graph: a node was bound to something else"
        )
    unknown = sorted(set(replies) - set(models))
    if unknown:
        raise AssertionError(
            f"scripted replies for {unknown}, which the graph built for"
            f" {list(frameworks)} has no LLM node called. It has {sorted(models)}"
        )
    for name, model in models.items():
        empty = EMPTY_CAPABILITIES if name == CAPABILITIES_NODE else EMPTY_CLAIMS
        model.reply = replies.get(name, empty)
    return pipeline, models


@dataclass(frozen=True)
class ScriptedFramework:
    """One package's scripted answers for a run of the real graph.

    ``lane`` names the one lane agent that drafts; ``proposal`` is that agent's
    whole emission and ``ruling`` is the critic's, both in the package's own
    node schema. ``claim_id`` is the ID the graph composes for that draft, so a
    test can find it on the finished block. ``options`` is a complete selection
    for the package. ``second_key`` is another key the same lane can propose,
    for a test that needs a second draft beside the first.
    """

    lane: str
    options: Mapping[str, Any]
    claim_id: str
    proposal: str
    ruling: str
    second_key: str | int


#: One scripted fixture per package, keyed by framework and checked against
#: :data:`~katra.frameworks.PACKAGES` in ``test_framework_neutrality``.
#: A test that runs the real graph over every pair reads this rather than
#: naming a package, so a new package joins the run by adding an entry.
SCRIPTED_FRAMEWORKS: Mapping[FrameworkName, ScriptedFramework] = MappingProxyType(
    {
        "stride": ScriptedFramework(
            lane="spoofing",
            options={},
            claim_id="S-01",
            second_key=2,
            proposal=claims_json(sample_proposal("S-01", "spoofing")),
            ruling=claims_json(sample_ruling("S-01")),
        ),
        "asvs": ScriptedFramework(
            lane="authentication",
            options={"level": 1},
            claim_id="v5.0.0-6.2.1",
            second_key="2.2",
            proposal=claims_json(
                RequirementProposal(
                    requirement="2.1",
                    title="No password length policy is stated",
                    description="The requirement applies and the input does not settle it.",
                    # The agent ruled, which is the ordinary answer and the one
                    # that keeps this scripted claim a claim rather than a
                    # scope entry.
                    direction_and_kind="gap",
                    evidence_refs=[
                        "crossing:flow:entity:customer>process:web-app>login"
                    ],
                )
            ),
            ruling=claims_json(
                RequirementRulingProposal.model_validate(
                    {"id": "v5.0.0-6.2.1", "verdict": {}}
                )
            ),
        ),
    }
)


def in_thread(work: Any) -> Any:
    """Run the coroutine ``work`` on a loop in a thread of its own, so a test
    that runs a loop, as a browser test does, can call it too."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, work).result()


#: The prompt bounds of a stand-in runner: no LLM node, so nothing to measure.
NO_MODEL_NODES = PromptBounds(nodes=MappingProxyType({}))


class FailedCallRunner:
    """A lane whose model call failed with ``kind`` at ``place``, raised in the
    chain that the retry loop and the graph driver give."""

    prompt_bounds = NO_MODEL_NODES

    def __init__(
        self, kind: FailureKind = FailureKind.NETWORK, place: CallPlace = TEST_PLACE
    ) -> None:
        self.failure = ProviderFailure(
            kind=kind, retryable=False, retry_after_seconds=None, detail="Error"
        )
        self.place = place

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        try:
            try:
                raise ConnectionError("provider text that quotes hunter2")
            except ConnectionError as cause:
                raise cause from ProviderCallFailed(self.failure, self.place)
        except ConnectionError as raised:
            raise GraphFailed(raised, []) from raised


#: The problems of a critic that did not reconcile, as a model writes them:
#: a draft ID and a name of the model's own words.
CRITIC_PROBLEMS = "dropped draft 'T-hunter2'; ruling 'S-01' names attribute 'hunter2'"


class CriticFailedRunner:
    """A STRIDE critic whose re-ask did not reconcile, raised in the chain that
    ``fail_review`` and the graph driver give."""

    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        try:
            raise CriticNotReconciled(
                CRITIC_PROBLEMS, "stride", "recritic_stride"
            ) from CriticOutputError(CRITIC_PROBLEMS)
        except CriticNotReconciled as raised:
            raise GraphFailed(raised, []) from raised


class BatchLimitRunner:
    """A STRIDE fan-in with more drafts than its critic rules on in its most
    batches, raised in the chain that ``merge`` and the graph driver give."""

    prompt_bounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        try:
            raise CriticBatchLimit("stride", "critic_stride", 201)
        except CriticBatchLimit as raised:
            raise GraphFailed(raised, []) from raised


#: The node of :class:`AnswerFailedRunner`: a STRIDE lane.
ANSWER_FAILED_NODE = "analyze_stride_spoofing"


class AnswerFailedRunner:
    """A STRIDE lane whose answer ended the run with ``kind``, raised in the
    chain that the graph driver gives."""

    prompt_bounds = NO_MODEL_NODES

    def __init__(self, kind: AnswerFailureKind) -> None:
        self.kind: AnswerFailureKind = kind

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        place = replace(TEST_PLACE, node=ANSWER_FAILED_NODE)
        raised = RuntimeError("model text that quotes hunter2")
        typed = ModelAnswerFailed(self.kind, place)
        typed.__cause__ = raised
        raise GraphFailed(raised, []) from typed


def scripted_result(
    content: types.Content | None, finish_reason: str = "STOP"
) -> GenerationResult:
    """One answer of a provider, with ``content`` and ``finish_reason``."""
    return GenerationResult(
        content=content,
        served_model="served",
        usage=scripted_usage(),
        finish_reason=finish_reason,
        reported_charge_usd=None,
        served_upstream=None,
        cache_write_tokens=None,
        schema_path=None,
        refusal_category=None,
    )


class ScriptedExecutor:
    """An executor that gives each call the next of ``results``."""

    def __init__(self, *results: GenerationResult) -> None:
        self.results = list(results)
        self.calls = 0

    async def generate(self, request: GenerationRequest) -> list[GenerationResult]:
        self.calls += 1
        return [self.results[self.calls - 1]]


def on_executed_adapter(
    pipeline: Pipeline, node: str, executor: ProviderExecutor
) -> None:
    """Bind ``node`` of ``pipeline`` to an :class:`ExecutedLlm` at
    :data:`TEST_PLACE` over ``executor``, so the node takes the path of a
    production call: the retry loop, the finish-reason check and the schema
    re-ask."""
    agent = pipeline.model_agents()[node]
    agent.model = ExecutedLlm(
        model=STRONG_MODEL,
        executor=executor,
        retry_policy=RetryPolicy(attempts=1, budget=RetryBudget(capacity=1, ratio=0.1)),
        place=TEST_PLACE,
        input_limit=None,
    )


class StubPipelineRunner:
    """Stand-in runner: walks a few named nodes, returns an empty valid report.

    It answers the job's selection with one empty block per framework, because
    the envelope refuses a report whose blocks are not the job's frameworks in
    order — and that check is exactly the contract this stand-in exists to
    exercise. Each block is the package's own block type, because the envelope
    reads each block back as that type: a neutral block would be a report that
    a store which parses its reports again refuses. The block holds no claim,
    so it still asserts nothing about the system.

    The node names are the shared half of the topology only. A stub that spelled
    per-framework node names would be inventing graph structure it never built.
    """

    nodes: tuple[str, ...] = ("extract", "validate", "prepare", "assemble")
    prompt_bounds: PromptBounds = NO_MODEL_NODES

    async def run(self, job: JobRecord, on_node: NodeCallback) -> PipelineOutcome:
        for node in self.nodes:
            await on_node(node)
        return PipelineCompleted(report=self._stub_report(job))

    def _stub_report(self, job: JobRecord) -> Report:
        model = SystemModel(
            processes=[
                Process(
                    id="process:stub-system",
                    name="Stub System",
                    technology="unknown",
                    trust_zone="boundary:system",
                    exposure="unknown",
                    interface_kind="non-web",
                )
            ],
            trust_boundaries=[
                TrustBoundary(id="boundary:system", name="System", kind="other")
            ],
        )
        return Report(
            job=Job(
                id=job.id,
                created_at=job.created_at,
                completed_at=datetime.now(UTC),
                frameworks=list(job.whole_frameworks()),
            ),
            # Built through the same constructor the real runner uses: two
            # independent digest computations is how a fixture comes to carry
            # an InputRef production would never produce.
            input=InputRef.of(
                system_name=job.system_name or "Stub System",
                sources=job.whole_sources(),
            ),
            nodes=[NodeRun(node=node, duration_ms=0) for node in self.nodes],
            system_model=model,
            boundary_crossings=model.boundary_crossings(),
            elements_analyzed=len(model.elements()),
            analyses=[
                self._stub_block(selection) for selection in job.whole_frameworks()
            ],
        )

    def _stub_block(self, selection: FrameworkSelection) -> FrameworkAnalysis:
        # The version comes from the registered package rather than from a
        # literal: this stand-in runs in the build it is stubbing, and a report
        # carrying a version no package here declares is a fixture nothing could
        # be checked against.
        package = package_for(selection.name)
        block = schemas_for(selection.name).block
        return block(
            framework=selection.name,
            framework_version=package.version,
            disclaimer=(
                f"Stub run: no {selection.name} analysis was performed and this"
                " block asserts nothing about the system."
            ),
            # The scope the pipeline states for a run that raised no claim.
            scope=block.scope_entries(
                lanes=package.lanes,
                claims=(),
                options=selection.options,
                refusal=None,
                deferred={},
                ruled_out={},
                ruled_in={},
            ),
            # A stub runs no fan-in, so no quote check ran.
            quotes_checked=False,
            summary=block.summarize([], []),
            **option_fields(block, selection.options),
        )


class GatedRunner(StubPipelineRunner):
    """A stub runner whose runs wait until the test opens the gate. The test
    can open it before the run starts, so the open never races the start."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()

    async def run(self, job, on_node):
        while not self.gate.is_set():
            await asyncio.sleep(0.01)
        return await super().run(job, on_node)


def refuse_to_make_a_key(path):
    """A ``generate_key`` that the operating system refuses, as where the
    directory of ``secret.key`` cannot be written."""
    raise PermissionError(13, "Permission denied", str(path))


async def kept_reading(store: Any, row: ReadingRow) -> ReadingRow:
    """Keep ``row`` in ``store`` as the service does: the store adds only a
    draft, so a confirmed ``row`` goes in as a draft and then its confirm."""
    if row.state == "draft":
        await store.add_reading(row)
        return row
    assert row.confirmed_by is not None and row.confirmed_at is not None
    draft = row.model_copy(
        update={"state": "draft", "confirmed_by": None, "confirmed_at": None}
    )
    await store.add_reading(draft)
    held = await store.confirm_reading(
        row.id,
        row.owner_file_id,
        row.owner_id,
        row.dfd,
        confirmed_by=row.confirmed_by,
        now=row.confirmed_at,
    )
    assert held == row
    return row


def held_reading(store: Any, owner: str = "alice", **made: Any) -> ReadingRow:
    """Add a reading row of ``owner`` to ``store``, with an account where it
    holds none (:func:`reading_row`, :func:`kept_reading`)."""
    row = reading_row(owner, **made)
    asyncio.run(seed_account(store, owner))
    return asyncio.run(kept_reading(store, row))


#: The bytes of an image Owner File: a store keeps them and checks their
#: digest, and no test decodes them.
IMAGE_PNG = b"\x89PNG\r\n\x1a\nan image file of a test"


def held_image(store: Any, owner: str = "alice", name: str = "Network diagram") -> Any:
    """Add an image Owner File of ``owner`` to ``store``, with an account
    where it holds none, and give its row."""
    from katra.owner_files import OwnerFile

    file = OwnerFile.create_image(
        owner_id=owner,
        name=name,
        png=IMAGE_PNG,
        source_size=Size(width=4032, height=3024),
    )
    asyncio.run(seed_account(store, owner))
    assert asyncio.run(store.add_image(file, IMAGE_PNG, limit=100)) == "added"
    return file


#: The digest of the image of :func:`valid_reading`.
READING_IMAGE_SHA256 = "ab" * 32


def dfd_element(name: str, type: str, zone: str | None, technology: str = "") -> dict:
    """An element of a reading, as JSON, that the reading read."""
    return {
        "name": name,
        "technology": technology,
        "type": type,
        "trust_boundary": zone,
        "name_stated": True,
        "origin": "read",
    }


def dfd_flow(
    source: str, destination: str, data: str, protocol: str = "", direction="one_way"
) -> dict:
    """A data flow of a reading between two elements, as JSON, that the
    reading read."""
    return {
        "source": {"kind": "element", "name": source},
        "destination": {"kind": "element", "name": destination},
        "direction": direction,
        "data": data,
        "protocol": protocol,
        "origin": "read",
    }


def valid_reading() -> TypedDfd:
    """A confirmed reading of the system :func:`valid_model` holds: each
    element with its type and its trust boundary, and each data flow."""
    element, flow = dfd_element, dfd_flow
    boundary = {"name_stated": True, "origin": "read"}
    return TypedDfd.model_validate(
        {
            "trust_boundaries": [
                {"name": "Internet"} | boundary,
                {"name": "Internal Network"} | boundary,
            ],
            "elements": [
                element("Customer", "external_entity", "Internet"),
                element("Web App", "process", "Internal Network", "Cloud Run"),
                element("Orders DB", "data_store", "Internal Network"),
            ],
            "data_flows": [
                flow("Customer", "Web App", "Login", "HTTPS"),
                flow("Web App", "Orders DB", "Store Order", "Postgres"),
            ],
            "end_marks": [],
            "added_elements": [],
            "open_groups": [],
        }
    )


def reading_row(
    owner_id: str,
    *,
    state: ReadingState = "confirmed",
    owner_file_id: str | None = None,
    created_at: datetime | None = None,
    sent_size: tuple[int, int] = (2576, 1932),
) -> ReadingRow:
    """A reading row of ``owner_id`` that holds :func:`valid_reading`: a
    direct upload's row, unless it names ``owner_file_id``."""
    created = created_at or datetime.now(UTC)
    held = state == "confirmed"
    return ReadingRow(
        id="reading-" + secrets.token_hex(16),
        owner_id=owner_id,
        owner_file_id=owner_file_id,
        name=None if owner_file_id else "Whiteboard",
        state=state,
        dfd=valid_reading(),
        image=ImageFacts(
            sha256=READING_IMAGE_SHA256,
            model="vision-model",
            source_size=Size(width=4032, height=3024),
            sent_size=Size(width=sent_size[0], height=sent_size[1]),
        ),
        reserved_tokens=1600,
        created_at=created,
        confirmed_by=owner_id if held else None,
        confirmed_at=created if held else None,
    )


def reading_source(label: str = "Whiteboard", dfd: TypedDfd | None = None) -> Source:
    """A ``diagram`` Source that a confirmed :func:`reading_row` builds, with
    ``dfd`` in the place of :func:`valid_reading` where it is given."""
    reading = reading_row("owner").source_reading()
    if dfd is not None:
        reading = reading.model_copy(update={"dfd": dfd})
    return Source(
        kind="diagram",
        label=label,
        text=reading_mermaid(reading.dfd),
        reading=reading,
    )
