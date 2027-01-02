"""The save of the Settings page: the body, the refusals and the new rows
(ADRs 0093, 0150, 0153).

A save of the Settings page is a JSON object of at most
:data:`MAX_SETTINGS_SAVE_BYTES`, and a save of the Sign-in page and of the
Frameworks page of at most :data:`MAX_SAVE_BYTES`. The Settings save is::

    {"revision": 7,
     "changes": {"tiers.strong.model": "<value>", "resilience.attempts": null},
     "remove": ["KATRA_OLD_NAME"],
     "confirmed_deletions": ["KATRA_ANTHROPIC_API_KEY_FILE"],
     "logo": "<base64 of the uploaded file>"}

``revision`` is the settings revision that the page loaded. ``changes`` names
each value by its **Deployment Setting** key. A ``null`` value is a reset:
the save deletes the row, and the shipped value applies. ``remove`` names the
stored rows that this version does not read. ``confirmed_deletions`` names
the variable of each stored key that the administrator confirms the save
deletes. ``logo`` is absent where the save keeps the logo, ``null`` where it
restores the default icon, and else the base64 of an uploaded file, which the
save decodes and stores as a PNG (:func:`~katra.brand.logo_upload`). A
refusal names the setting and the rule, and never the value.

The value of a key setting is the key text. The save encrypts it under the
secret key (:mod:`katra.secret_key`), and the first ciphertext of an install
with no key makes ``secret.key``. A save deletes the key of each vendor that
no tier uses (:func:`_unused_keys`).

:func:`check_save` runs the check of a save and writes nothing: it gives the
effects of the changes (:class:`Checked`). :func:`apply_save` is the one save
operation. It runs the same check, and the value that the check builds becomes
the instance's cell (ADR 0093). It writes only where the save confirms each
key that it deletes.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import math
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Generic, Literal, Protocol, TypeVar

from katra.account_model import TIMEOUT_RANGES, timeout_refusal
from katra.audit import Actor, AuditEntry, AuditRow
from katra.brand import (
    BRAND_NAME_VAR,
    MAX_LOGO_BYTES,
    Brand,
    logo_upload,
    logo_value,
    name_refusal,
    read_brand,
)
from katra.config_files import secret_refusal, value_refusal
from katra.errors import ConfigError
from katra.framework_config import FrameworkConfigError
from katra.model_gate import (
    ModelGateError,
    SamplingRefused,
    list_failure,
    reads_images,
)
from katra.model_tiers import (
    READ_IMAGE_NODE,
    Binding,
    Breach,
    IndependenceBreach,
    ModelConfigError,
    ModelTierConfig,
    tier_named,
)
from katra.rego_rules import RuleFault
from katra.resilience import ResilienceConfigError
from katra.sampling import (
    OFFERED_PARAMS,
    OVERRIDE_PARAMS,
    SamplingConfigError,
    SamplingParam,
    read_override,
)
from katra.secret_key import (
    CIPHERTEXT_FIELD,
    SECRET_KEY_FILE_VAR,
    LoadedKeys,
    SecretKeyError,
    encrypt,
    encrypting_key,
    stored_secrets,
)
from katra.settings_rows import (
    AlsoWrites,
    KeyMismatch,
    SettingsConflict,
    SettingsRows,
    StoredSettings,
)
from katra.settings_variables import (
    SettingsRowError,
    deployment_variables,
    overrides,
    secret_vars,
    settings_env,
)
from katra.vendors import VENDORS, ProviderAuthError, VendorName, VendorSdkError
from webapp.cell import LoadedTiers
from webapp.settings_page import (
    FRAMEWORKS_PATH,
    LOGO_PAGE_ROW,
    PAGE_ROWS,
    REVIEW_INDEPENDENCE_KEY,
    SETTINGS,
    node_setting_key,
    row_path,
    sampling_key,
    section_place,
    tier_setting_key,
    variable_label,
)
from webapp.settings_view import shown_value

logger = logging.getLogger(__name__)

#: The largest save body that the server reads.
MAX_SAVE_BYTES = 64 * 1024
#: The largest save body of the Settings page, which can also hold the base64
#: of a logo file.
MAX_SETTINGS_SAVE_BYTES = MAX_SAVE_BYTES + 4 * math.ceil(MAX_LOGO_BYTES / 3)

#: What a save does to the logo: it keeps it, restores the default icon, or
#: stores the uploaded file of these bytes.
LogoChange = Literal["keep", "restore"] | bytes

#: What a save tells an install whose stored key ID no loaded key matches.
_KEY_REFUSAL = (
    "no loaded secret key matches the key ID that the job store holds, so a"
    f" key cannot be saved: set {SECRET_KEY_FILE_VAR} to the key of this"
    " install, or reset the lost secrets"
)


class SaveShapeError(ValueError):
    """A save body that is not the object this module reads."""


@dataclass(frozen=True)
class Save:
    """One save: the revision the page loaded, the changes, the removals and
    the variable of each stored key that the administrator confirms the save
    deletes."""

    revision: int
    changes: dict[str, str | None]
    remove: tuple[str, ...]
    confirmed_deletions: frozenset[str]
    logo: LogoChange = "keep"


@dataclass(frozen=True)
class SaveRefusal:
    """Why the save refuses one key. ``key`` is ``None`` for a refusal of the
    whole save, such as a loader's message. ``breaches`` holds each breach of
    review independence, which the page words from its fields."""

    key: str | None
    message: str
    breaches: tuple[Breach, ...] = ()


class Built(Protocol):
    """What a build of the test Deployment gives: the tiers and the sampling
    that it loaded, and the error that stopped it, or ``None``. A build with
    no error loaded its tiers: :func:`~webapp.cell.build_startup` is the one
    build."""

    @property
    def loaded(self) -> LoadedTiers | None: ...

    @property
    def error(self) -> ConfigError | None: ...


BuiltT = TypeVar("BuiltT", bound=Built)


@dataclass(frozen=True)
class Saved:
    """The store holds the save at ``revision``, and the swap ran. ``keys``
    are the loaded keys after the save, with a key that it made. ``audit``
    holds the rows that the save wrote, for :func:`~katra.audit.emit`."""

    revision: int
    keys: LoadedKeys
    audit: list[AuditRow]


@dataclass(frozen=True)
class SaveConflict:
    """The revision changed after the page loaded it: before the save or
    while the check ran. The save changed nothing."""


@dataclass(frozen=True)
class SaveRefused:
    """A rule or a loader refused the save. The save changed nothing."""

    refusals: tuple[SaveRefusal, ...]


#: Each outcome of :func:`apply_save`.
SaveOutcome = Saved | SaveConflict | SaveRefused


@dataclass(frozen=True)
class Deletion:
    """A stored key that a save deletes: its variable, its label, and the
    vendor that no tier and no override uses after the save. ``vendor`` is
    ``None`` where the save deletes the key for another reason, such as a
    reset of its row."""

    variable: str
    label: str
    vendor: VendorName | None


@dataclass(frozen=True)
class Checked:
    """The check of a save passed, and the save wrote nothing. ``uncertified``
    holds the key of each change that warns that runs become uncertified
    (:func:`~webapp.settings_page.warned_keys`), ``key_changes``
    what the save does to the row of each key that it changes, in the words
    of its Audit Record, and ``deletions`` each stored key that the save
    deletes. ``key_changes`` also holds the logo row where the save changes
    it."""

    uncertified: tuple[str, ...]
    key_changes: dict[str, HiddenChange]
    deletions: tuple[Deletion, ...]


#: Each outcome of :func:`check_save`.
CheckOutcome = Checked | SaveConflict | SaveRefused


def parse_save(body: object) -> Save:
    """The save that ``body``, a parsed JSON value, holds, or raise
    :class:`SaveShapeError`."""
    if not isinstance(body, dict):
        raise SaveShapeError("the body is not an object")
    changes = body.get("changes", {})
    revision = body.get("revision")
    remove = body.get("remove", [])
    confirmed = body.get("confirmed_deletions", [])
    if not isinstance(changes, dict) or not all(
        isinstance(value, str | None) for value in changes.values()
    ):
        raise SaveShapeError("changes is not an object of text or null values")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise SaveShapeError("revision is not a number")
    if not isinstance(remove, list) or not all(isinstance(var, str) for var in remove):
        raise SaveShapeError("remove is not a list of text")
    if not isinstance(confirmed, list) or not all(
        isinstance(var, str) for var in confirmed
    ):
        raise SaveShapeError("confirmed_deletions is not a list of text")
    return Save(
        revision,
        changes,
        tuple(dict.fromkeys(remove)),
        frozenset(confirmed),
        _logo_change(body),
    )


def _logo_change(body: dict) -> LogoChange:
    """The change of the logo that ``body`` holds: no ``logo`` key keeps
    it, ``null`` restores the default icon, and a text value is the base64
    of an uploaded file. Each other shape raises :class:`SaveShapeError`."""
    if "logo" not in body:
        return "keep"
    value = body["logo"]
    if value is None:
        return "restore"
    if not isinstance(value, str):
        raise SaveShapeError("logo is not text or null")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise SaveShapeError("logo is not base64") from None


def _refusals(
    save: Save, process_env: Mapping[str, str], stored: StoredSettings
) -> list[SaveRefusal]:
    """Each refusal of the keys of ``save``, in the order of the body.

    A change must name an entry of :data:`~webapp.settings_page.SETTINGS`
    marked ``changes``, whose variable is not set in the process environment,
    and its value must pass :func:`~katra.config_files.value_refusal`, or
    :func:`~katra.config_files.secret_refusal` for a key. The value of a
    session timeout or of a sampling param must also pass its loader
    (:func:`_loader_refusal`), so the refusal names its row.
    A removal must name
    a stored row that this version does not read. A refusal names a key the
    caller made up by its position, never by the key.
    """
    found = []
    secrets = secret_vars()
    process = overrides(process_env)
    for at, (key, value) in enumerate(save.changes.items()):
        setting = SETTINGS.get(key)
        if setting is None:
            found.append(
                SaveRefusal(
                    None, f"changes key {at} is not a setting that this page changes"
                )
            )
            continue
        if setting.mark != "changes":
            found.append(
                SaveRefusal(key, f"{key} is not a setting that this page changes")
            )
            continue
        var = setting.variable
        rule = secret_refusal if var in secrets else value_refusal
        if var in process:
            message = (
                f"{setting.label}: the process environment sets {var}; unset it"
                " to change this here"
            )
        elif value is not None and (
            refusal := rule(value) or _loader_refusal(var, value)
        ):
            message = f"{setting.label} {refusal}"
        else:
            continue
        found.append(SaveRefusal(key, message))
    known = set(deployment_variables())
    stored_vars = stored.values.keys() | stored.ciphertexts.keys()
    found += [
        SaveRefusal(
            var, f"{var} is not a stored setting that this version does not read"
        )
        if var in known
        else SaveRefusal(
            None,
            f"remove[{at}] is not a stored setting that this version does not read",
        )
        for at, var in enumerate(save.remove)
        if var in known or var not in stored_vars
    ]
    return found


def _loader_refusal(var: str, value: str) -> str | None:
    """Why the loader of ``var`` refuses ``value``, or ``None``: the range of
    a session timeout (:func:`~katra.account_model.timeout_refusal`), the
    name rule of the display name (:func:`~katra.brand.name_refusal`), or the
    parse and the check of a sampling param
    (:func:`~katra.sampling.read_override`). The build checks every other
    setting."""
    if var in TIMEOUT_RANGES:
        return timeout_refusal(var, value)
    if var == BRAND_NAME_VAR:
        return name_refusal(value)
    if var in OVERRIDE_PARAMS:
        try:
            read_override(OVERRIDE_PARAMS[var], value)
        except ValueError as exc:
            return str(exc)
    return None


def _unused_keys(tiers: ModelTierConfig) -> dict[str, VendorName]:
    """The key variables of each vendor that no tier and no override of
    ``tiers`` selects, each with its vendor.

    An override's vendor is in use, so a save keeps its key. The page shows
    each key that this rule deletes only from the answer of
    :func:`check_save`.
    """
    used = {
        selection.vendor for selection in (*tiers.tiers.values(), *tiers.nodes.values())
    }
    return {
        var: name
        for name, vendor in VENDORS.items()
        if name not in used
        for var in vendor.all_secret_env_vars()
    }


def _image_refusal(tiers: ModelTierConfig) -> SaveRefusal | None:
    """The refusal of a save that leaves ``read_image`` on a model that
    reads no image (ADR 0166). It names the model row of the tier, where
    ``read_image`` runs on a tier."""
    binding = tiers.binding_of(READ_IMAGE_NODE)
    selection = tiers.selection_for(binding)
    if reads_images(selection.vendor_entry, selection.model):
        return None
    tier = tier_named(binding)
    failure = list_failure(selection.vendor)
    message = (
        f"{selection.model} on {selection.vendor} reads no image, and"
        " read_image runs on it. Choose a model from the list, which holds"
        " only the models that read images."
        if failure is None
        else f"The service cannot confirm that {selection.model} on"
        f" {selection.vendor} reads images: the list of models of"
        f" {selection.vendor} could not be read ({failure}). Save again in"
        " a minute."
    )
    return SaveRefusal(
        None if tier is None else tier_setting_key(tier, "model"), message
    )


def _sampling_row(binding: Binding, param: SamplingParam | None) -> str | None:
    """The row of a sampling value that the model of ``binding`` refuses.

    A tier's param has its own row where the page offers the param; else the
    tier's model row holds the refusal. A node override's sampling is its
    tier's or the sampling file's, so the node's model row holds it. A
    binding with no such row, such as a lane override, gives ``None``.
    """
    tier = tier_named(binding)
    if tier is None:
        key = node_setting_key(binding, "model")
    elif param in OFFERED_PARAMS:
        key = sampling_key(tier, param)
    else:
        key = tier_setting_key(tier, "model")
    return key if key in SETTINGS else None


def _refusal_of(error: ConfigError) -> SaveRefusal:
    """The refusal of a build error, on the row that it names where one does:
    a sampling value that the model refuses, or a critic that review
    independence refuses. The message is the loader's own."""
    match error:
        case SamplingRefused(binding=binding, param=param):
            return SaveRefusal(_sampling_row(binding, param), str(error))
        case IndependenceBreach(breaches=breaches):
            return SaveRefusal(REVIEW_INDEPENDENCE_KEY, str(error), breaches)
    return SaveRefusal(None, str(error))


#: The place of a repair: the words of a link and its path.
RepairPlace = tuple[str, str]

#: What failed, in the words of the diagnostic page, and the place of its
#: repair, for each kind of build error, the most specific kind first. A
#: missing client library or rule engine has no place in the app: the install
#: adds it.
BUILD_FAILURES: tuple[tuple[type[ConfigError], str, RepairPlace | None], ...] = (
    (VendorSdkError, "The client library of a vendor is not installed.", None),
    (RuleFault, "The rules of a framework do not run.", None),
    (
        ProviderAuthError,
        "A credential of a vendor is missing, or the service cannot use it.",
        section_place("models"),
    ),
    (
        ModelGateError,
        "A vendor does not accept the model or the sampling of a tier.",
        section_place("models"),
    ),
    (
        IndependenceBreach,
        "A critic runs closer to its analysis than review independence allows.",
        section_place("models"),
    ),
    (ModelConfigError, "The model settings do not load.", section_place("models")),
    (
        SamplingConfigError,
        "The sampling settings do not load.",
        section_place("models"),
    ),
    (
        ResilienceConfigError,
        "A limit setting does not load.",
        section_place("limits"),
    ),
    (
        FrameworkConfigError,
        "The framework settings do not load.",
        ("the Frameworks page", FRAMEWORKS_PATH),
    ),
    (ConfigError, "A setting does not load.", ("the Settings page", "/settings")),
)


def build_failure(error: ConfigError) -> tuple[str, RepairPlace | None]:
    """What failed in ``error``, and the place of its repair: the row that
    the refusal of a save names (:func:`_refusal_of`), else the place of its
    kind in :data:`BUILD_FAILURES`."""
    words, place = next(
        (words, place)
        for kind, words, place in BUILD_FAILURES
        if isinstance(error, kind)
    )
    key = _refusal_of(error).key
    if key is not None:
        place = ("the setting on the Settings page", row_path(key))
    return words, place


#: What an Audit Record says of a change whose value the page does not show.
HiddenChange = Literal["set", "replaced", "removed"]


def _hidden_change(old: str | None, new: str | None) -> HiddenChange:
    """What a record says of a row whose value the page does not show."""
    if old is None:
        return "set"
    if new is None:
        return "removed"
    return "replaced"


#: What an Audit Record says of one changed row: its value before and after
#: the save, or only :data:`HiddenChange`.
RecordedChange = HiddenChange | dict[str, str | None]


def settings_changes(
    before: Mapping[str, str], after: Mapping[str, str]
) -> dict[str, RecordedChange]:
    """Each variable whose row a save changes, for its Audit Record (ADR
    0145). The record never holds more than the page shows
    (:func:`~webapp.settings_view.shown_value`): it holds the value before
    and after the save (``old`` and ``new``) where the page shows both, and
    else only ``set``, ``replaced`` or ``removed``. So a key, a password in a
    database URL and an unknown row never reach the record."""
    changes: dict[str, RecordedChange] = {}
    for var in sorted(before.keys() | after.keys()):
        old, new = before.get(var), after.get(var)
        if old == new:
            continue
        shown = [
            None if value is None else shown_value(var, value) for value in (old, new)
        ]
        hidden = any(
            value is not None and seen is None
            for value, seen in zip((old, new), shown, strict=True)
        )
        changes[var] = (
            _hidden_change(old, new) if hidden else {"old": shown[0], "new": shown[1]}
        )
    return changes


@dataclass(frozen=True)
class _Plan:
    """The rows after a save: each value, and each key as plain text."""

    values: dict[str, str]
    secrets: dict[str, str]
    #: The variable of each key that the save itself gives.
    new_secrets: frozenset[str]


def _plan(save: Save, stored: StoredSettings, plain: Mapping[str, str]) -> _Plan:
    """The rows that ``save`` leaves, over ``stored`` and ``plain``, the plain
    text of its stored keys."""
    secrets_of = secret_vars()
    values = {
        var: value for var, value in stored.values.items() if var not in save.remove
    }
    secrets = {var: text for var, text in plain.items() if var not in save.remove}
    new_secrets = set()
    for key, value in save.changes.items():
        var = SETTINGS[key].variable
        rows = secrets if var in secrets_of else values
        if value is None:
            rows.pop(var, None)
        else:
            rows[var] = value
            if var in secrets_of:
                new_secrets.add(var)
    return _Plan(values, secrets, frozenset(new_secrets))


def _audit_form(
    values: Mapping[str, str], sealed: Collection[str], logo: str | None
) -> dict[str, str]:
    """The rows as :func:`settings_changes` reads them: a key is a marker,
    and the page shows no value of the logo row, so the record says only
    ``set``, ``replaced`` or ``removed`` of each."""
    rows = {**values, **dict.fromkeys(sealed, "kept")}
    if logo is not None:
        rows[LOGO_PAGE_ROW.stored_row] = logo
    return rows


@dataclass(frozen=True)
class _Passed(Generic[BuiltT]):
    """A check that passed: the value that it built, the rows that the save
    leaves, the keys that it keeps, each stored key that it deletes, the
    change of each row for its Audit Record (:func:`settings_changes`), the
    logo row that the save leaves, and the brand after the save."""

    built: BuiltT
    plan: _Plan
    kept: frozenset[str]
    deletions: tuple[Deletion, ...]
    changes: dict[str, RecordedChange]
    logo: str | None
    brand: Brand


def _new_logo(change: LogoChange, stored: str | None) -> str | SaveRefusal | None:
    """The logo row that ``change`` leaves over the stored row ``stored``, or
    the refusal of an uploaded file on the logo row. It runs the image
    decoder, so a caller runs it in a thread."""
    match change:
        case "keep":
            return stored
        case "restore":
            return None
    found = logo_upload(change)
    if isinstance(found, str):
        return SaveRefusal(LOGO_PAGE_ROW.stored_row, found)
    return logo_value(found)


async def _check(
    save: Save,
    stored: StoredSettings,
    *,
    process_env: Mapping[str, str],
    keys: LoadedKeys,
    build: Callable[[Mapping[str, str]], BuiltT],
) -> _Passed[BuiltT] | SaveRefused:
    """The check of ``save`` over ``stored``, which writes nothing.

    The value rule, the secret rule and the test Deployment must pass.
    ``build`` builds the test Deployment in a thread, on the process
    environment over the rows that the save leaves. A save keeps the key of
    each vendor that a tier or an override uses after it
    (:func:`_unused_keys`), and deletes each other stored key. A new key for
    a vendor that it does not keep is refused on its row, so the save writes
    each key that it names.
    """
    found = _refusals(save, process_env, stored)
    logo = await asyncio.to_thread(_new_logo, save.logo, stored.logo)
    if isinstance(logo, SaveRefusal):
        return SaveRefused((*found, logo))
    if found:
        return SaveRefused(tuple(found))
    try:
        plan = _plan(save, stored, stored_secrets(stored.ciphertexts, keys))
        env = settings_env(process_env, plan.values, plan.secrets)
    except (SecretKeyError, SettingsRowError) as exc:
        return SaveRefused((SaveRefusal(None, str(exc)),))
    built = await asyncio.to_thread(build, env)
    if built.error is not None:
        return SaveRefused((_refusal_of(built.error),))
    loaded = built.loaded
    assert loaded is not None, "a build with no error loaded its tiers"
    # The answer can read a vendor's list of models, so a thread asks.
    if refusal := await asyncio.to_thread(_image_refusal, loaded.config):
        return SaveRefused((refusal,))
    unused = _unused_keys(loaded.config)
    kept = frozenset(var for var in plan.secrets if var not in unused)
    if dropped := [
        key
        for key in save.changes
        if SETTINGS[key].variable in unused.keys() & plan.new_secrets
    ]:
        return SaveRefused(
            tuple(
                SaveRefusal(
                    key,
                    f"{SETTINGS[key].label}: no tier and no override uses"
                    f" {VENDORS[unused[SETTINGS[key].variable]].display_name}"
                    " after this save, so the"
                    " save cannot keep the key. Choose the vendor first.",
                )
                for key in dropped
            )
        )
    deletions = tuple(
        Deletion(var, variable_label(var), unused.get(var))
        for var in sorted(stored.ciphertexts.keys() - kept)
    )
    before = _audit_form(stored.values, stored.ciphertexts.keys(), stored.logo)
    after = _audit_form(plan.values, kept - plan.new_secrets, logo) | dict.fromkeys(
        kept & plan.new_secrets, "new"
    )
    changes = settings_changes(before, after)
    brand = read_brand(env, logo)
    return _Passed(built, plan, kept, deletions, changes, logo, brand)


async def check_save(
    settings: SettingsRows,
    save: Save,
    *,
    process_env: Mapping[str, str],
    keys: LoadedKeys,
    build: Callable[[Mapping[str, str]], Built],
    warned: frozenset[str],
) -> CheckOutcome:
    """Run the check of ``save`` (:func:`_check`) on the stored rows, and
    give the effects of its changes. It writes nothing and swaps nothing. The
    revision must be the one that the page loaded. ``warned`` holds the key
    of each row whose change warns that runs become uncertified."""
    stored = await settings.read()
    if save.revision != stored.revision:
        return SaveConflict()
    passed = await _check(save, stored, process_env=process_env, keys=keys, build=build)
    if isinstance(passed, SaveRefused):
        return passed
    secrets = secret_vars()
    # The page shows no value of a key row and of the logo row, so the
    # confirmation reads what the save does to each from its Audit Record.
    hidden = [
        *(key for key in save.changes if PAGE_ROWS[key].stored_row in secrets),
        LOGO_PAGE_ROW.stored_row,
    ]
    key_changes = {
        key: change
        for key in hidden
        if isinstance(change := passed.changes.get(PAGE_ROWS[key].stored_row), str)
    }
    return Checked(
        tuple(key for key in save.changes if key in warned),
        key_changes,
        passed.deletions,
    )


def _unconfirmed(deletions: tuple[Deletion, ...]) -> str:
    """Why a save whose confirmed keys are not the keys that it deletes
    writes nothing."""
    named = ", ".join(f"the saved {item.label}" for item in deletions)
    return (
        f"The save deletes {named or 'no saved key'}, and it must confirm"
        " exactly the keys that it deletes. Check the save again."
    )


async def apply_save(
    lock: asyncio.Lock,
    settings: SettingsRows,
    save: Save,
    *,
    process_env: Mapping[str, str],
    keys: LoadedKeys,
    actor: Actor,
    build: Callable[[Mapping[str, str]], BuiltT],
    swap: Callable[[BuiltT, int, Brand], None],
    also: AlsoWrites | None,
) -> SaveOutcome:
    """Check ``save``, write it, and give the value that the check built to
    ``swap`` with the new revision and the brand after the save (ADRs 0093,
    0153).

    One save at a time holds ``lock``, the lock of the cell, so a request
    that reads the new revision before the swap waits for the swap and
    builds nothing. The revision must be the one that the page loaded, the
    check must pass (:func:`_check`), and ``save.confirmed_deletions`` must
    name exactly the stored keys that the save deletes. The save then
    encrypts each new key, and writes the rows, the new revision and the
    Audit Record of the changes (:func:`settings_changes`) in one
    transaction, with the rows of ``also`` (ADR 0171). A save that changes no
    settings row writes only the rows of ``also``, and keeps the revision.
    An exception from ``also`` rolls back the save and runs no swap.
    """
    async with lock:
        stored = await settings.read()
        if save.revision != stored.revision:
            return SaveConflict()
        passed = await _check(
            save, stored, process_env=process_env, keys=keys, build=build
        )
        if isinstance(passed, SaveRefused):
            return passed
        deleted = {item.variable for item in passed.deletions}
        if save.confirmed_deletions != deleted:
            return SaveRefused((SaveRefusal(None, _unconfirmed(passed.deletions)),))
        plan, kept = passed.plan, passed.kept
        changes = passed.changes
        writes = _writes(stored, plan, kept)
        if passed.logo != stored.logo:
            writes[LOGO_PAGE_ROW.stored_row] = passed.logo
        new_keys = plan.new_secrets & kept
        key = None
        if new_keys:
            try:
                key = encrypting_key(stored.key_id, keys)
            except SecretKeyError as exc:
                logger.error("the secret key file fails its rules: %s", exc)
                return SaveRefused((SaveRefusal(None, str(exc)),))
            if key is None:
                return SaveRefused((SaveRefusal(None, _KEY_REFUSAL),))
            if keys.current is None:
                keys = LoadedKeys(key, keys.old, keys.generated)
            writes |= {
                var: encrypt(key, var, CIPHERTEXT_FIELD, plan.secrets[var])
                for var in new_keys
            }
        audit: list[AuditRow] = []
        revision = stored.revision
        if changes or also is not None:
            try:
                revision, audit = await settings.save(
                    stored.revision,
                    writes if changes else {},
                    entry=AuditEntry(
                        event="settings_changed",
                        outcome="allowed",
                        actor=actor,
                        detail={"changes": changes},
                    )
                    if changes
                    else None,
                    also=also,
                )
            except SettingsConflict:
                return SaveConflict()
            except KeyMismatch:
                return SaveRefused((SaveRefusal(None, _KEY_REFUSAL),))
        swap(passed.built, revision, passed.brand)
    return Saved(revision, keys, audit)


def _writes(
    stored: StoredSettings, plan: _Plan, kept: frozenset[str]
) -> dict[str, str | bytes | None]:
    """Each row that the save writes, before its new keys: a changed value,
    and ``None`` for each row that it deletes, also a stored key that it
    drops. The caller adds the ciphertext of each new key."""
    writes: dict[str, str | bytes | None] = {
        var: plan.values.get(var)
        for var in stored.values.keys() | plan.values.keys()
        if stored.values.get(var) != plan.values.get(var)
    }
    writes |= dict.fromkeys(stored.ciphertexts.keys() - kept)
    return writes
