"""What the routes of the web app run on: the cell of one settings revision.

:func:`build_startup` builds the Deployment from the settings and proves its
credentials, or keeps the failure. :class:`Cell` holds the result, and each
route reads :class:`Current` from it one time, at its start (ADRs 0093, 0153).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from katra import ConfigError, FrameworkName
from katra.api import max_body_bytes
from katra.authorization import Restrictions
from katra.binding import build_tier_adapters
from katra.budgets import BudgetPolicy
from katra.certification import CertificationGate
from katra.controls import ControlLimits
from katra.deployment import Deployment
from katra.image_reading import ImageModel
from katra.images import DECODER
from katra.job_answers import JobAnswers, RunnerFor
from katra.jobs import WorkStore
from katra.model_gate import reads_images
from katra.model_tiers import READ_IMAGE_NODE, ModelTierConfig
from katra.sources import SourceLimits

logger = logging.getLogger("webapp")


@dataclass(frozen=True)
class Settings:
    """What the routes read of the deployment: its runner, and the bounds a
    job is held to."""

    runner_for: RunnerFor
    limits: SourceLimits
    budget: BudgetPolicy
    #: How many jobs one account runs or queues at one time (ADR 0142).
    ceiling: int
    #: The install limit on running jobs (ADR 0142).
    places: int
    deadline_seconds: float
    carries_catalog: bool
    #: How many Owner Files each account keeps in Files (ADR 0118).
    max_owner_files: int
    #: The bounds on the Controls of each account (ADR 0127).
    control_limits: ControlLimits
    #: The model of ``read_image``, or ``None`` where that model reads no
    #: image: the Files page then offers no image (ADRs 0164, 0166).
    image_model: ImageModel | None
    gate: CertificationGate | None = None


@dataclass(frozen=True)
class Current:
    """What the routes run on now: the job operations of one Deployment on
    the running store, the job deadline, and what the pages show of it.

    ``answers`` holds the runner, the bounds, the carried frameworks that the
    picker offers, and the certification gate. The Deployment stays in memory
    through ``answers.runner_for`` while a request or a job holds it.
    """

    answers: JobAnswers
    deadline_seconds: float
    max_owner_files: int
    control_limits: ControlLimits
    image_model: ImageModel | None

    def body_limit(self) -> int:
        """The most bytes of a route's JSON body under the deployment's source
        limits: the raw-body guard, :func:`~katra.api.max_body_bytes`."""
        return max_body_bytes(self.answers.limits)


class CellEmpty(Exception):
    """The cell holds no :class:`Current`. The app answers it as its ``ready``
    check answers a route that needs the Deployment (ADR 0152)."""


@dataclass
class Cell:
    """Holds the :class:`Current` of one settings revision (ADRs 0093, 0153).

    ``current`` is ``None`` where the Deployment did not build, and the
    diagnostic page then serves ``startup``, built on ``env``. A swap
    replaces the fields in one step with no ``await`` between them. Each
    route reads ``current`` one time, at its start, and uses only that value,
    so one request never reads two Deployments. A route that needs a
    :class:`Current` reads it with :meth:`read`. ``revision`` is the settings
    revision of the cell, or ``None`` before the first build.
    """

    current: Current | None
    startup: Startup
    env: Mapping[str, str]
    revision: int | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def swap(
        self,
        startup: Startup,
        env: Mapping[str, str],
        store: WorkStore,
        audiences: Restrictions,
        revision: int,
    ) -> None:
        """Hold ``startup``, built on ``env``, as the cell of ``revision``. A
        build of a revision older than the cell's changes nothing."""
        if self.revision is not None and revision < self.revision:
            return
        self.current = startup.current(store, audiences)
        self.startup = startup
        self.env = env
        self.revision = revision

    def empty(self) -> bool:
        """Whether the cell holds no :class:`Current`: the Deployment did not
        build (ADR 0152)."""
        return self.current is None

    def error(self) -> ConfigError | None:
        """The error of the start state where the cell is empty, or ``None``."""
        return None if self.current is not None else self.startup.error

    def read(self) -> Current:
        """The current value, or :class:`CellEmpty`."""
        current = self.current
        if current is None:
            raise CellEmpty
        return current


@dataclass(frozen=True)
class Startup:
    """What starting up produced: what the app can offer, or the failure.

    The app serves either way. If construction raised, the cell is empty and
    every route that would run a model is replaced by the diagnostic page, so
    no analysis can run on a model nobody chose — fail-closed, but explained.

    ``carried_frameworks`` is what this install carries, which is what the picker
    offers and what the one submission allow-lists against. It is not itself a
    selection and it is never used as one: a submission names its own, and the
    form ships with every box unticked.
    """

    settings: Settings | None
    carried_frameworks: tuple[FrameworkName, ...]
    tiers: ModelTierConfig | None
    error: ConfigError | None

    def current(self, store: WorkStore, audiences: Restrictions) -> Current | None:
        """What the routes run on, with the job operations on ``store`` under
        the Framework Restrictions of ``audiences``, or ``None`` where the
        startup failed."""
        settings = self.settings
        if settings is None:
            return None
        return Current(
            answers=JobAnswers(
                store=store,
                runner_for=settings.runner_for,
                limits=settings.limits,
                ceiling=settings.ceiling,
                budget=settings.budget,
                places=settings.places,
                carried_frameworks=self.carried_frameworks,
                audiences=audiences,
                carries_catalog=settings.carries_catalog,
                gate=settings.gate,
                surface="web",
            ),
            deadline_seconds=settings.deadline_seconds,
            max_owner_files=settings.max_owner_files,
            control_limits=settings.control_limits,
            image_model=settings.image_model,
        )


def build_startup(env: Mapping[str, str]) -> Startup:
    """Resolve the config from ``env`` and prove the credentials, or convert
    the failure to a page.

    Two stages, and the split is the whole content of the diagnostic. Resolving
    the :class:`~katra.deployment.Deployment` reads the config files;
    building a runner off it resolves the vendor's credentials and runs every
    tier's ``(vendor, model, sampling)`` through LiteLLM's own check. So a
    *config* failure leaves no tiers to report, while a *credential* failure
    can still name the vendor the config selected — which is the case a first
    run overwhelmingly hits. One read either way: the tiers the diagnostic page
    reads are the tiers the runner was built from, not a second load of the same file.

    **Building the runner is the credential check, because binding the tier
    adapters is what resolves the credentials.** Binding does not depend on
    which frameworks a submission picks, so any selection proves the same
    thing, and the probe names the whole carried set.
    :meth:`~katra.deployment.Deployment.runner` memoizes per
    selection, so each other pick composes its own graph once and no
    submission binds the adapters twice.

    The bounds a job is held to are the deployment's own: the same source
    limits, budget and deadline ``/v1`` enforces.
    """
    deployment = None
    try:
        deployment = Deployment.from_env(env)
        deployment.runner(deployment.carried_frameworks)
        reader = image_model(deployment)
    except ConfigError as exc:
        logger.error("the Deployment did not build: %s", exc)
        tiers = deployment.tiers if deployment is not None else None
        return Startup(settings=None, carried_frameworks=(), tiers=tiers, error=exc)
    return Startup(
        settings=Settings(
            runner_for=deployment.runner,
            limits=deployment.resilience.source_limits(),
            budget=deployment.resilience.budget_policy(),
            ceiling=deployment.resilience.max_active_jobs,
            places=deployment.resilience.install_running_jobs,
            max_owner_files=deployment.resilience.max_owner_files,
            control_limits=deployment.resilience.control_limits(),
            image_model=reader,
            deadline_seconds=deployment.job_deadline_seconds(),
            carries_catalog=deployment.carries_catalog,
            gate=deployment.gate,
        ),
        carried_frameworks=deployment.carried_frameworks,
        tiers=deployment.tiers,
        error=None,
    )


def image_model(deployment: Deployment) -> ImageModel | None:
    """The model that ``read_image`` runs on in ``deployment``, or ``None``
    where that model reads no image or the image decoder is not built
    (ADR 0166). The build of
    its adapter runs the checks of each binding, the image-request check too."""
    binding = deployment.tiers.binding_of(READ_IMAGE_NODE)
    selection = deployment.tiers.selection_for(binding)
    if not DECODER.is_file() or not reads_images(
        selection.vendor_entry, selection.model
    ):
        return None
    adapters = build_tier_adapters(
        deployment.tiers, deployment.sampling, deployment.resilience, env=deployment.env
    )
    return ImageModel(
        model=adapters[binding],
        selection=selection,
        sampling=deployment.sampling.for_binding(binding),
    )


def not_built(error: ConfigError | None) -> Startup:
    """The start state of a cell that holds no Deployment."""
    return Startup(settings=None, carried_frameworks=(), tiers=None, error=error)
