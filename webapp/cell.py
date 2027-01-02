"""What the routes of the web app run on: the cell of one settings revision.

:func:`build_startup` builds the Deployment from the settings and proves its
credentials, or keeps the failure. :class:`Cell` holds the result, and each
route reads :class:`Current` from it one time, at its start (ADRs 0093, 0153).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

from katra import ConfigError, FrameworkName
from katra.api import max_body_bytes
from katra.authorization import Restrictions
from katra.binding import build_tier_adapters
from katra.brand import DEFAULT_BRAND, Brand
from katra.budgets import BudgetPolicy
from katra.certification import CertificationGate
from katra.controls import ControlLimits
from katra.deployment import Deployment
from katra.host_needs import DECODER_BUILD_NEEDS, Need, fix_list, image_needs
from katra.image_reading import ImageModel
from katra.images import DECODER
from katra.job_answers import JobAnswers, RunnerFor
from katra.job_deadline import DeadlinePolicy
from katra.jobs import WorkStore
from katra.model_gate import reads_images
from katra.model_tiers import READ_IMAGE_NODE, ModelTierConfig, NoVendorSelected
from katra.sampling import SamplingConfig
from katra.sources import SourceLimits
from katra.view_frameworks import log_view_faults

logger = logging.getLogger("webapp")


#: Why image upload is off where the image decoder is not built and each
#: need of its build (:data:`~katra.host_needs.DECODER_BUILD_NEEDS`) is met:
#: the start log of the app names the fault of the build.
DECODER_NOT_BUILT = (
    "The image decoder of this service is not built. The start log of the app"
    " names the cause."
)
#: Why image upload is off where the model of read_image reads no image.
MODEL_READS_NO_IMAGE = (
    "The service cannot confirm that the model that reads diagram images reads"
    " images: an administrator can choose a model that reads images on the"
    " Settings page."
)


@dataclass(frozen=True)
class ImagesOff:
    """Why image upload is off: the text of the image pages and of each
    image route that refuses."""

    reason: str


def images_off(
    *, needs: tuple[Need, ...], decoder_built: bool, model_reads: bool
) -> ImagesOff | None:
    """Why image upload is off, naming each cause, or ``None`` where it is
    on. ``needs`` are the unmet needs of the host, and the fix list of
    :func:`~katra.host_needs.fix_list` names each one."""
    causes = [
        text
        for applies, text in (
            (bool(needs), fix_list(needs)),
            (
                not decoder_built and DECODER_BUILD_NEEDS.isdisjoint(needs),
                DECODER_NOT_BUILT,
            ),
            (not model_reads, MODEL_READS_NO_IMAGE),
        )
        if applies
    ]
    return ImagesOff(" ".join(["Image upload is off.", *causes])) if causes else None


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
    #: What a job deadline adds for each wave beyond the one-call path.
    wave_seconds: float
    carries_catalog: bool
    #: How many Owner Files each account keeps in Files (ADR 0118).
    max_owner_files: int
    #: The bounds on the Controls of each account (ADR 0127).
    control_limits: ControlLimits
    #: The model of ``read_image``, or why image upload is off: the image
    #: pages then offer no image (ADR 0164).
    images: ImageModel | ImagesOff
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
    images: ImageModel | ImagesOff
    carried_views: tuple[str, ...]

    def body_limit(self) -> int:
        """The most bytes of a route's JSON body under the deployment's source
        limits: the raw-body guard, :func:`~katra.api.max_body_bytes`."""
        return max_body_bytes(self.answers.limits)


#: The state of a cell: it holds a Deployment (``ready``); no tier names a
#: vendor and a model yet, the state of a new install (``no_vendor``); or the
#: Deployment did not build (``failed``).
CellShape = Literal["ready", "no_vendor", "failed"]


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

    ``brand`` is the **Brand** of the revision
    (:func:`~katra.brand.read_brand`), also where the Deployment did not
    build. Each page, route and line that shows the name or the logo reads
    it here.
    """

    current: Current | None
    startup: Startup
    env: Mapping[str, str]
    revision: int | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    brand: Brand = DEFAULT_BRAND

    def swap(
        self,
        startup: Startup,
        env: Mapping[str, str],
        store: WorkStore,
        audiences: Restrictions,
        revision: int,
        brand: Brand,
    ) -> None:
        """Hold ``startup``, built on ``env``, and ``brand`` as the cell of
        ``revision``. A build of a revision older than the cell's changes
        nothing."""
        if self.revision is not None and revision < self.revision:
            return
        self.current = startup.current(store, audiences)
        self.startup = startup
        self.env = env
        self.revision = revision
        self.brand = brand

    def empty(self) -> bool:
        """Whether the cell holds no :class:`Current`: the Deployment did not
        build (ADR 0152)."""
        return self.current is None

    def shape(self) -> CellShape:
        """The state of the cell, from the type of its error: the one reader
        of whether a cell holds a new install."""
        if not self.empty():
            return "ready"
        if isinstance(self.startup.error, NoVendorSelected):
            return "no_vendor"
        return "failed"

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
class LoadedTiers:
    """The Model Tiers that a Deployment loaded and the sampling of each tier.

    The two come from one Deployment, so a start state holds both or neither.
    """

    config: ModelTierConfig
    sampling: SamplingConfig

    @classmethod
    def of(cls, deployment: Deployment) -> LoadedTiers:
        """The tiers and the sampling of ``deployment``."""
        return cls(deployment.tiers, deployment.sampling)


@dataclass(frozen=True)
class Startup:
    """What starting up produced: what the app can offer, or the failure.

    The app serves either way. If construction raised, the cell is empty and
    every route that would run a model is replaced by the diagnostic page, so
    no analysis can run on a model nobody chose — fail-closed, but explained.

    ``carried_frameworks`` is what this install carries, which is what the picker
    offers and what the one submission checks against. It is not itself a
    selection and it is never used as one: a submission names its own, and the
    form ships with every box unticked.
    """

    settings: Settings | None
    carried_frameworks: tuple[FrameworkName, ...]
    #: The tiers and the sampling that the Deployment loaded, or ``None``
    #: where its config did not load.
    loaded: LoadedTiers | None
    error: ConfigError | None
    #: The **View Framework**s that this install carries. No submission names one.
    carried_views: tuple[str, ...] = ()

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
                deadline=DeadlinePolicy(
                    settings.deadline_seconds, settings.wave_seconds
                ),
                carried_frameworks=self.carried_frameworks,
                audiences=audiences,
                carries_catalog=settings.carries_catalog,
                gate=settings.gate,
                surface="web",
            ),
            deadline_seconds=settings.deadline_seconds,
            max_owner_files=settings.max_owner_files,
            control_limits=settings.control_limits,
            images=settings.images,
            carried_views=self.carried_views,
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

    The load of the View Frameworks is first. So no page runs one on the event
    loop, also where the Deployment does not build.
    """
    log_view_faults()
    loaded = None
    try:
        deployment = Deployment.from_env(env)
        loaded = LoadedTiers.of(deployment)
        deployment.runner(deployment.carried_frameworks)
        images = image_upload(deployment)
    except ConfigError as exc:
        logger.error("the Deployment did not build: %s", exc)
        return replace(not_built(exc), loaded=loaded)
    return Startup(
        settings=Settings(
            runner_for=deployment.runner,
            limits=deployment.resilience.source_limits(),
            budget=deployment.resilience.budget_policy(),
            ceiling=deployment.resilience.max_active_jobs,
            places=deployment.resilience.install_running_jobs,
            max_owner_files=deployment.resilience.max_owner_files,
            control_limits=deployment.resilience.control_limits(),
            images=images,
            deadline_seconds=deployment.job_deadline_seconds(),
            wave_seconds=deployment.wave_allowance_seconds(),
            carries_catalog=deployment.carries_catalog,
            gate=deployment.gate,
        ),
        carried_frameworks=deployment.carried_frameworks,
        loaded=loaded,
        error=None,
        carried_views=deployment.carried_views,
    )


def image_upload(deployment: Deployment) -> ImageModel | ImagesOff:
    """The model that ``read_image`` runs on in ``deployment``, or why image
    upload is off: a need of the host is not met, the image decoder is not
    built (ADR 0167), or the model reads no image (ADR 0166). The build of its
    adapter runs the checks of each binding, the image-request check too. The
    sampling is the sampling of the node ``read_image``, so it holds the cap of
    its own target."""
    binding = deployment.tiers.binding_of(READ_IMAGE_NODE)
    selection = deployment.tiers.selection_for(binding)
    built = DECODER.is_file()
    off = images_off(
        # The cell holds no build output, so the start log alone names a
        # network fault.
        needs=image_needs(decoder_built=built, build_output=""),
        decoder_built=built,
        model_reads=reads_images(selection.vendor_entry, selection.model),
    )
    if off is not None:
        return off
    adapters = build_tier_adapters(
        deployment.tiers, deployment.sampling, deployment.resilience, env=deployment.env
    )
    return ImageModel(
        model=adapters[binding],
        selection=selection,
        sampling=deployment.sampling.for_node(
            READ_IMAGE_NODE, deployment.tiers.binding_of
        ),
    )


def not_built(error: ConfigError | None) -> Startup:
    """The start state of a cell that holds no Deployment."""
    return Startup(settings=None, carried_frameworks=(), loaded=None, error=error)
