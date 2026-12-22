"""The variables of a deployment's settings, joined from each loader family.

Each loader stays the only source of the variables it reads, and exports them
from one function named for its family, such as ``network_variables()``
(ADR 0091). This module joins the exports, names the variables that hold a
secret file, and merges the settings rows of the job store under the process
environment (ADR 0153). It imports no module that needs an optional extra,
so a process without the ``sql`` or the ``aws`` extra can call it.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from katra import (
    account_model,
    brand,
    deployment,
    framework_config,
    model_tiers,
    network,
    resilience,
    sampling,
    store_backends,
    vendors,
)
from katra.brand import Brand, read_brand
from katra.config_files import SettingsEnv, value_refusal
from katra.errors import ConfigError
from katra.objects import GCS_KEY_FILE_VAR, S3_KEY_FILES
from katra.secret_key import LoadedKeys, load_keys, stored_secrets
from katra.store_settings import DATABASE_PASSWORD_FILE_VAR

if TYPE_CHECKING:
    from katra.settings_rows import StoredSettings

logger = logging.getLogger(__name__)
T = TypeVar("T")


class SettingsRead(Protocol):
    """The read of the settings rows that :func:`build_revision` needs."""

    async def read(self) -> StoredSettings: ...


def deployment_variables() -> tuple[str, ...]:
    """Every variable that a loader of a Deployment Setting reads, once each.

    The Settings page holds one entry for each. A loader that reads a new
    variable exports it, or the test of the page module fails. The ``/v1``
    auth settings and ``KATRA_OFFLINE`` are not here: no Deployment reads
    them.
    """
    return tuple(
        dict.fromkeys(
            (
                *deployment.deployment_own_variables(),
                *framework_config.framework_variables(),
                *model_tiers.model_variables(),
                *vendors.credential_variables(),
                *sampling.sampling_variables(),
                *resilience.resilience_variables(),
                *store_backends.store_variables(),
                *network.network_variables(),
                *account_model.session_timeout_variables(),
                *brand.brand_variables(),
            )
        )
    )


def secret_vars() -> frozenset[str]:
    """Every variable that names a secret file.

    **The one reader of that fact.** The Settings page and its write-only key
    field call it. Each loader reads the file of one of these variables
    through :func:`~katra.config_files.read_secret_file`, which
    applies the permission rule of a secret file. It collects the secret
    credential variables of each vendor and mode, the key files of the ``s3``
    and ``gcs`` object stores, and the database password file. A ``_FILE``
    suffix does not make a secret: ``KATRA_TIERS_FILE`` names a config file, and
    ``KATRA_DATABASE_CA_FILE`` names a certificate.
    """
    vendor_secrets = {
        var
        for vendor in vendors.VENDORS.values()
        for var in vendor.all_secret_env_vars()
    }
    return frozenset(
        {
            *vendor_secrets,
            *S3_KEY_FILES.values(),
            GCS_KEY_FILE_VAR,
            DATABASE_PASSWORD_FILE_VAR,
        }
    )


#: Each retired experiment flag whose row a store can hold. The build ignores
#: the row, as it ignores the variable in the process environment
#: (``docs/Configuration.md``, "Optional passes"), and the Settings page lists
#: the row with a button that removes it.
RETIRED_EXPERIMENTS: frozenset[str] = frozenset({"KATRA_COMPACT_EXTRACTION"})


class SettingsRowError(ConfigError):
    """A settings row or a process value that the service cannot run on. A
    message names the variable and never the value."""


def overrides(process_env: Mapping[str, str]) -> dict[str, str]:
    """The value in ``process_env`` of each variable of
    :func:`deployment_variables` that it sets.

    **The one rule of the environment override** (ADR 0153). Such a value
    replaces the row and the stored secret of its variable. The Deployment
    reads it through :func:`overridden` and :func:`settings_env`, the
    Settings page reads it to show the source of each value, and the save
    refusal in ``webapp.settings_save`` reads it to refuse a change to a
    variable that the process sets.
    """
    known = set(deployment_variables())
    return {var: process_env[var] for var in known & process_env.keys()}


def overridden(
    process_env: Mapping[str, str], rows: Mapping[str, str]
) -> dict[str, str]:
    """``rows`` under the process environment, by :func:`overrides`."""
    return {**rows, **overrides(process_env)}


def settings_env(
    process_env: Mapping[str, str],
    rows: Mapping[str, str],
    secrets: Mapping[str, str],
) -> SettingsEnv:
    """The settings that a Deployment reads: the process environment over
    ``rows``, the values of the settings rows, and ``secrets``, the plain
    text of each stored secret, by its variable (ADR 0153).

    A variable of the process environment overrides its row and its stored
    secret. It refuses, and names the variable and never the value:

    - a value that :func:`value_refusal` refuses, of a process variable of
      :func:`deployment_variables` or of a row;
    - a row whose variable is not one of those variables and is not one of
      :data:`RETIRED_EXPERIMENTS`.
    """
    known = set(deployment_variables())
    process = overrides(process_env)
    for var in sorted(process):
        if refusal := value_refusal(process[var]):
            raise SettingsRowError(f"{var} in the process environment {refusal}")
    for var, value in rows.items():
        if model_tiers.is_retired_review_variable(var):
            raise SettingsRowError(model_tiers.retired_review_message([var]))
        if var in RETIRED_EXPERIMENTS:
            continue
        if var not in known:
            raise SettingsRowError(
                f"the stored setting {var} is not a setting that this version"
                " reads; remove it on the Settings page"
            )
        if refusal := value_refusal(value):
            raise SettingsRowError(f"the stored {var} {refusal}")
    return SettingsEnv(
        {**process_env, **overridden(process_env, rows)},
        {var: secret for var, secret in secrets.items() if var not in process},
    )


@dataclass(frozen=True)
class RevisionBuild(Generic[T]):
    """What one build of a stored settings revision gives an app.

    ``values`` are the values of the rows of the revision. ``env`` is the
    process environment over the rows, or the process environment alone
    where the rows do not merge. ``brand`` is the brand of ``env`` and the
    stored logo (:func:`~katra.brand.read_brand`). ``built`` is what the
    app's build gave, or ``None`` where it raised. ``error`` is the error of
    the merge or of the build, or ``None`` where the revision built.
    """

    revision: int
    keys: LoadedKeys
    values: Mapping[str, str]
    env: Mapping[str, str]
    brand: Brand
    built: T | None
    error: ConfigError | None


async def build_revision(
    settings: SettingsRead,
    process_env: Mapping[str, str],
    keys: LoadedKeys,
    build: Callable[[Mapping[str, str]], T],
    *,
    after: int | None,
    error_of: Callable[[T], ConfigError | None],
) -> RevisionBuild[T] | None:
    """Build the stored settings revision where it is newer than ``after``,
    or give ``None`` (ADR 0153).

    **The one build of a stored revision**, which each app calls under the
    lock of its cell. Where the store names a key ID that no loaded key
    matches, it reads the key files of ``process_env`` again, because the web
    app can make ``secret.key`` after this app started. It merges the rows
    and the stored secrets under ``process_env``
    (:func:`~katra.settings_variables.settings_env`) and runs ``build`` in a
    thread. ``error_of`` reads the error that a build gives without a raise.
    A revision that does not build writes one error line that names the host
    name and the setting.
    """
    stored = await settings.read()
    if after is not None and stored.revision <= after:
        return None
    env: Mapping[str, str] = process_env
    built: T | None = None
    try:
        if stored.key_id is not None and keys.for_id(stored.key_id) is None:
            keys = load_keys(process_env)
        env = settings_env(
            process_env, stored.values, stored_secrets(stored.ciphertexts, keys)
        )
        built = await asyncio.to_thread(build, env)
        error = error_of(built)
    except ConfigError as exc:
        error = exc
    if error is not None:
        logger.error(
            "host %s: settings revision %d did not build: %s",
            socket.gethostname(),
            stored.revision,
            error,
        )
    return RevisionBuild(
        stored.revision,
        keys,
        stored.values,
        env,
        read_brand(env, stored.logo),
        built,
        error,
    )
