"""What the Settings page shows: each Deployment Setting, its value and where
the value comes from (#1775).

A value comes from one of four sources. The process environment wins, then a
settings row of the job store ("this page"), then the shipped TOML file that
the entry's ``file_key`` names, then the default. A value that a row sets
carries the shipped value beside it. The page locates each TOML file with
the loader's reader, and where the loader refuses the path or the file, a row
of that file shows the refusal in place of a value.

The page shows a store row only where a loader reads it: the store rows
follow the ``reads`` of the selected job store, object store and database.
It shows the TLS key file only where a certificate file or a key file is
set. The data carries every store row and network row, and the keys of the
shown ones (``environment_shown``). Only the process environment sets a store
setting or a network setting, so the page only shows it (ADRs 0153, 0154). A vendor row
carries its vendor, and a credential row also the modes that read it, from
the ``VENDORS`` rows. The page's script shows a vendor row where a tier names
the vendor and the mode reads the row, with the unsaved
changes applied, so one save sets a tier and its key. An entry marked
``excluded`` never shows.

A row that the page changes carries the closed set of its setting where the
loader holds one, so the page offers a choice, and the example of a free-text
setting from :data:`~webapp.settings_page.EXAMPLES`. The data carries the
settings revision, which a save sends back (:mod:`webapp.settings_save`), and
the lost secrets that the reset clears where no loaded key matches the stored
key ID.

The data also holds one row for each LLM node (``nodes``): the keys of the
rows of its tier and of its override, and the node whose setting a re-ask
follows. The page's script shows, with the unsaved changes applied, whether a
node runs on its tier or on an override (ADR 0170). A lane override has no
variable, so its row holds the vendor and the model that the model tier file
gives it, and the page only shows it.

No row carries a secret. A secret row carries only whether the store or a key
file holds a key, and this module never opens a key file or decrypts a key. A
value that holds a URL password is withheld.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, TypedDict, get_args

from katra import resilience
from katra.account_model import TIMEOUT_RANGES
from katra.brand import (
    BRAND_NAME_VAR,
    DEFAULT_NAME,
    LOGO_FORMATS,
    LOGO_RULE,
    MAX_LOGO_BYTES,
    MAX_NAME_CHARS,
    TOO_LARGE_LOGO,
    read_logo,
)
from katra.config_files import (
    MAX_VALUE_CHARS,
    NumericBounds,
    data_dir,
    env_flag,
    read_toml,
    schema_bounds,
)
from katra.deployment import (
    CONFIG_PATHS,
    PASS_FLAGS,
    REQUIRE_CERTIFIED_DEFAULT,
    REQUIRE_CERTIFIED_VAR,
    ConfigPathName,
    config_path,
)
from katra.errors import ConfigError
from katra.model_gate import (
    ProbedParam,
    image_models,
    models_without,
    only_value,
    tool_models,
)
from katra.model_tiers import (
    LLM_NODES,
    READ_IMAGE_NODE,
    TIER_NAMES,
    VARIABLE_OVERRIDE_NODES,
    ModelTierConfig,
    ReviewIndependence,
    TierName,
    charges_env_var_for,
    credentials_env_var_for,
    framework_of_lane_key,
    is_override_key,
    load_model_tiers,
    setting_node,
    tier_key,
    tier_of_node,
    upstreams_env_var_for,
)
from katra.network import (
    TLS_KEY_FILE_VAR,
    network_defaults,
    network_variables,
    tls_files,
)
from katra.objects import OBJECT_ROOT_VAR, OBJECT_STORE_VAR, object_reads
from katra.sampling import (
    OFFERED_PARAMS,
    OVERRIDE_PARAMS,
    SamplingConfig,
    SamplingParam,
    load_sampling,
    read_override,
    value_schema,
)
from katra.secret_key import LoadedKeys
from katra.settings_rows import StoredSettings
from katra.settings_variables import (
    deployment_variables,
    overridden,
    overrides,
    secret_vars,
)
from katra.store_backends import (
    AUDIT_RETENTION_DAYS_VAR,
    JOB_STORE_VAR,
    JOB_STORES,
    RETENTION_DAYS_VAR,
    WorkStore,
    build_store,
    job_store_name,
    store_variables,
)
from katra.store_settings import (
    DATABASE_URL_VAR,
    DATABASE_VARIABLES,
    StoreConfigError,
    holds_password,
)
from katra.vendor_access import ACCESS_CALLS
from katra.vendors import VENDOR_NAMES, VENDORS, VendorName
from webapp.cell import CellShape
from webapp.page import LOGO_PATH, logo_url
from webapp.settings_page import (
    ACCESS_WORDS,
    BRAND_NAME_KEY,
    EXAMPLES,
    IAM_ROW_LABEL,
    IAM_SETUP,
    LOGO_PAGE_ROW,
    PARTS,
    REVIEW_INDEPENDENCE_KEY,
    SAMPLING_UNSET,
    SECTIONS,
    SETTINGS,
    UNCERTIFIED_NOTE,
    ImageRow,
    PartName,
    Setting,
    node_setting_key,
    row_anchor,
    sampling_key,
    tier_label,
    tier_setting_key,
    variable_label,
)

#: The words that a person types to confirm the reset of the lost secrets.
RESET_WORDS = "reset the secrets"

#: Where a row's value comes from. ``refused`` is a file the loader refuses,
#: which a row shows in place of a value. ``settings.js`` shows each one.
ValueOrigin = Literal["process", "page", "file", "refused", "default"]

#: The numbers a numeric row takes. ``settings.js`` checks each one.
Numeric = Literal["integer", "decimal"]


def store_defaults(env: Mapping[str, str]) -> dict[str, str]:
    """The value of each store setting that this app gives where ``env`` sets
    none (ADR 0111).

    A first run keeps its jobs in a ``sql`` store on SQLite, with a
    ``filesystem`` object root, both in the :func:`data_dir`. A default
    applies only where ``env`` selects the row that reads it, so the app never
    gives a setting that the selected rows refuse.

    **The one reader of the app's store defaults.**
    """
    directory = data_dir(env)
    chosen = dict(env)
    chosen.setdefault(JOB_STORE_VAR, "sql")
    if chosen[JOB_STORE_VAR] == "sql":
        chosen.setdefault(DATABASE_URL_VAR, _default_database(directory))
        chosen.setdefault(OBJECT_STORE_VAR, "filesystem")
        if chosen[OBJECT_STORE_VAR] == "filesystem":
            chosen.setdefault(OBJECT_ROOT_VAR, str(_default_root(directory)))
    return {var: value for var, value in chosen.items() if var not in env}


def _default_database(directory: Path) -> str:
    return f"sqlite+aiosqlite:///{directory / 'jobs.db'}"


def _default_root(directory: Path) -> Path:
    return directory / "objects"


def with_store_defaults(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` over :func:`store_defaults`: the settings that this app's store
    is built from."""
    return {**store_defaults(env), **env}


def build_app_store(env: Mapping[str, str]) -> WorkStore:
    """The job store of this app, from ``env`` over its defaults.

    **The one builder of this app's store**, at its startup and in the check
    of a Settings save. Where the store uses the default data directory or
    object root, it makes each one that does not exist with mode ``0700``,
    and a directory that it cannot make stops the startup with a
    :class:`StoreConfigError`. Then it builds the store with its first-run
    step (ADR 0110, ADR 0111).
    """
    store_env = with_store_defaults(env)
    directory = data_dir(env)
    root = _default_root(directory)
    in_root = store_env.get(OBJECT_ROOT_VAR) == str(root)
    try:
        if in_root or store_env.get(DATABASE_URL_VAR) == _default_database(directory):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if in_root:
            root.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise StoreConfigError(
            f"the app cannot make its data directory {directory}: {exc.strerror}"
        ) from None
    return build_store(store_env, first_run=True)


def lost_secrets(stored: StoredSettings, keys: LoadedKeys) -> bool:
    """Whether the store holds a key ID that no loaded key matches, so the
    page offers the reset of the lost secrets (ADR 0153)."""
    return stored.key_id is not None and keys.for_id(stored.key_id) is None


def settings_view(
    process_env: Mapping[str, str],
    stored: StoredSettings,
    keys: LoadedKeys,
    engine: CellShape,
    warned: frozenset[str],
) -> dict[str, Any]:
    """The page's data: the rows, each with its section and its part, the sections and
    the parts of the page in their order, the label and the vendor row of each tier
    (``tiers``), the lines of each grid of the tiers by part (``grids``), the key of
    "Require a certified configuration" (``certified_row``), the keys of the shown store
    rows and network rows (``environment_shown``), the stored rows that this version
    does not read, the state of the engine (``engine``), the reset of the lost secrets
    (``reset``), the modes of each vendor, the keys of the rows that choose a tier's
    vendor (``vendor_rows``), the vendors that the lane overrides select
    (``lane_vendors``), the row of each LLM node (``nodes``), the node that reads images
    (``image_node``), the key of the review independence row
    (``review_independence_row``), the display name (``vendor_names``), the label, the
    note and the command of the ``iam`` row of a vendor (``iam``), the model suggestions
    of each vendor, the credential modes of each vendor that have an access test
    (``access_tests``) and the words of a test that is not available
    (``access_unavailable``). A choice of a vendor carries the display name of each
    option (``labels``). The page's script picks the suggestions of a tier from the
    vendor that the unsaved changes choose for it.

    ``stored`` is the settings rows of one revision, and ``keys`` the keys
    that this instance loaded. Each row of ``warned`` has the note of
    :data:`~webapp.settings_page.UNCERTIFIED_NOTE`
    (:func:`~webapp.settings_page.warned_keys`), and each other row none.
    ``reset`` is ``None`` where no secret is lost, else the labels of the rows
    whose keys the reset clears.
    """
    page = _known(stored.values)
    merged = _merged(process_env, page)
    files = _Files(merged)
    tier_path, tiers = _tier_config(files, merged)
    value = _values(process_env, stored, page, merged, files)
    values = {key: value(key) for key in SETTINGS}
    owners = _vendor_rows()
    environment = {*store_variables(), *network_variables()}
    secrets = secret_vars()
    rowless = _rowless()
    rows = []
    for key, setting in SETTINGS.items():
        var = setting.variable
        if not _has_row(setting, rowless):
            continue
        row = (
            values[key]
            | _row_fields(
                key,
                setting,
                note=UNCERTIFIED_NOTE if key in warned else "",
                environment=var in environment,
            )
            | {**_CONTROLS.get(key, {}), **owners.get(var, {})}
        )
        if var in secrets:
            # shown_value gives no value of a key setting; the row shows only
            # whether a key is saved.
            row |= {"secret": True, "key_saved": row.get("key_saved", False)}
            row.pop("value")
            row.pop("shipped", None)
        if row.get("switch"):
            row["value"] = _flag_form(var, row["value"])
            if "shipped" in row:
                row["shipped"] = _flag_form(var, row["shipped"])
        rows.append(row)
    rows.append(_logo_page_row(stored))
    return {
        "engine": engine,
        "revision": stored.revision,
        "unknown": [{"key": var} for var in sorted(stored.values) if var not in page],
        "reset": _reset(stored) if lost_secrets(stored, keys) else None,
        "reset_words": RESET_WORDS,
        "rows": rows,
        # The longest value the value rule and the secret rule take.
        "value_chars": MAX_VALUE_CHARS,
        "environment_shown": _environment_keys(merged),
        "sections": [
            {
                "id": section,
                "heading": shown.heading,
                "lead": shown.lead,
                "link": None
                if shown.link is None
                else {"words": shown.link[0], "path": shown.link[1]},
                "status": None if shown.status is None else shown.status(),
            }
            for section, shown in SECTIONS.items()
        ],
        "parts": [
            {
                "id": part,
                "section": shown.section,
                "kind": shown.kind,
                "title": shown.title,
                "summary": shown.summary,
                "certified_warning": shown.certified_warning,
            }
            for part, shown in PARTS.items()
        ],
        "tiers": [
            {
                "label": tier_label(tier),
                "vendor": tier_setting_key(tier, "vendor"),
            }
            for tier in TIER_NAMES
        ],
        "grids": _GRIDS,
        "certified_row": _CERTIFIED_ROW,
        "vendor_names": _vendor_names(),
        "modes": {
            vendor: [mode.value for mode in VENDORS[vendor].credential_modes]
            for vendor in VENDOR_NAMES
        },
        "iam": [
            {
                "vendor": vendor,
                "label": IAM_ROW_LABEL,
                "note": setup.note,
                "command": setup.command,
            }
            for vendor in VENDOR_NAMES
            if (setup := IAM_SETUP[vendor]) is not None
        ],
        "access_tests": {
            vendor: [mode.value for mode in ACCESS_CALLS[vendor]]
            for vendor in VENDOR_NAMES
        },
        "access_unavailable": ACCESS_WORDS["not_available"].message,
        "vendor_rows": [tier_setting_key(tier, "vendor") for tier in TIER_NAMES],
        "lane_vendors": _lane_vendors(files),
        "nodes": _node_panel(tier_path, tiers, _sampling_config(files, merged)),
        "models": {vendor: list(tool_models(vendor)) for vendor in VENDOR_NAMES},
        "image_models": _image_models(tiers),
        "image_node": READ_IMAGE_NODE,
        "review_independence_row": REVIEW_INDEPENDENCE_KEY,
        "models_without": {
            param: {
                vendor: {
                    model: only_value(VENDORS[vendor], model, param)
                    for model in models_without(vendor, param)
                }
                for vendor in VENDOR_NAMES
            }
            for param in get_args(ProbedParam)
        },
    }


def _row_fields(
    key: str, setting: Setting | ImageRow, *, note: str, environment: bool
) -> dict[str, Any]:
    """The fields that each row of the page carries, from its key and its
    entry of :data:`~webapp.settings_page.PAGE_ROWS`: the one builder of
    them."""
    return {
        "key": key,
        "anchor": row_anchor(key),
        "section": PARTS[setting.part].section,
        "part": setting.part,
        "label": setting.label,
        "short_label": setting.short_label or setting.label,
        "mark": setting.mark,
        "reason": setting.reason,
        "note": note,
        "unit": setting.unit,
        "help": setting.help,
        "environment": environment,
        "example": EXAMPLES.get(key),
    }


def _logo_page_row(stored: StoredSettings) -> dict[str, Any]:
    """The row of the logo, which no variable sets: its value is the digest
    of the stored logo (:func:`~katra.brand.read_logo`), or ``None`` for
    the default icon. ``image`` holds the rule of a logo file, the media
    types that the upload offers, the most bytes and the refusal of a larger
    file, and the path and the size of the stored logo."""
    logo = read_logo(stored.logo)
    return {
        **_row_fields(
            LOGO_PAGE_ROW.stored_row, LOGO_PAGE_ROW, note="", environment=False
        ),
        **(
            _sourced("default", None) if logo is None else _sourced("page", logo.digest)
        ),
        "image": {
            "rule": LOGO_RULE,
            "accept": ",".join(row.media_type for row in LOGO_FORMATS.values()),
            "max_bytes": MAX_LOGO_BYTES,
            "too_large": TOO_LARGE_LOGO,
            "path": None if logo is None else logo_url(LOGO_PATH, logo),
            "width": None if logo is None else logo.width,
            "height": None if logo is None else logo.height,
        },
    }


def _values(
    process_env: Mapping[str, str],
    stored: StoredSettings,
    page: Mapping[str, str],
    merged: Mapping[str, str],
    files: _Files,
) -> Callable[[str], dict[str, Any]]:
    """The reader of the value of each setting as the page shows it, and its
    source (:func:`_value`), over the rows of ``page`` under the process
    environment."""
    process = overrides(process_env)
    defaults = (
        store_defaults(merged)
        | network_defaults(merged)
        | _SAMPLING_DEFAULTS
        | {BRAND_NAME_VAR: DEFAULT_NAME}
    )
    return lambda key: _value(
        SETTINGS[key], process, page, stored.ciphertexts, files, defaults
    )


def setting_values(
    process_env: Mapping[str, str], stored: StoredSettings, keys: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The value of each setting of ``keys`` in the form of a row of the
    Settings page (:func:`_value`), with its source, the shipped value or the
    refusal of its file, and the variable that the process environment sets.
    The Frameworks page reads the carried frameworks here, and the Sign-in
    page the session timeouts."""
    page = _known(stored.values)
    merged = _merged(process_env, page)
    value = _values(process_env, stored, page, merged, _Files(merged))
    return {key: value(key) for key in keys}


def _reset(stored: StoredSettings) -> list[str]:
    """What the reset of the lost secrets clears: the label of each stored
    vendor key, and each client secret of an identity source."""
    return [
        *(variable_label(var) for var in sorted(stored.ciphertexts)),
        "Each client secret of an identity source",
    ]


def _known(values: Mapping[str, str]) -> dict[str, str]:
    """The rows of a variable that a Deployment Setting loader reads."""
    known = set(deployment_variables())
    return {var: value for var, value in values.items() if var in known}


def _merged(process_env: Mapping[str, str], page: Mapping[str, str]) -> dict[str, str]:
    """The settings that the loaders read: the rows of ``page`` under the
    process environment (:func:`~katra.settings_variables.overridden`). It
    reads rows that :func:`~katra.settings_variables.settings_env` refuses,
    because the page shows them."""
    return overridden(process_env, page)


def _environment_keys(merged: Mapping[str, str]) -> list[str]:
    """The keys of the store rows that the settings in ``merged`` read, and of
    each network row but the TLS key file where ``merged`` sets neither a
    certificate file nor a key file."""
    shown = _store_rows(merged) | set(network_variables())
    if not any(tls_files(merged)):
        shown.discard(TLS_KEY_FILE_VAR)
    return [key for key, setting in SETTINGS.items() if setting.variable in shown]


def _numeric(integer: bool) -> Numeric:
    return "integer" if integer else "decimal"


class NumericEntry(TypedDict):
    """A numeric setting's control: its kind and the range the loader takes.
    ``above`` is an exclusive floor."""

    numeric: Numeric
    min: float | None
    above: float | None
    max: float | None


def _numeric_entry(integer: bool, bounds: NumericBounds) -> NumericEntry:
    least, above, most = bounds
    return {"numeric": _numeric(integer), "min": least, "above": above, "max": most}


#: The default of each on/off setting, by its variable.
#: The keys are variable names, which the lint of one spelling keeps out of a
#: ``Literal``.
_FLAG_DEFAULTS: Mapping[str, bool] = {
    **PASS_FLAGS,
    REQUIRE_CERTIFIED_VAR: REQUIRE_CERTIFIED_DEFAULT,
}


def _flag_form(var: str, value: str | None) -> str | None:
    """An on/off value as ``"true"`` or ``"false"``, as its loader reads it, so
    the page's switch shows the state that applies: the sampling loader for a
    sampling override, else :func:`env_flag`. A value that the sampling loader
    refuses stays as it is, and the engine's error names it."""
    if value is None:
        return None
    if var not in OVERRIDE_PARAMS:
        return _override_form(env_flag({var: value}, var, default=_FLAG_DEFAULTS[var]))
    try:
        return _override_form(read_override(OVERRIDE_PARAMS[var], value))
    except ValueError:
        return value


def _sampling_defaults() -> dict[str, str]:
    """The default of each sampling override whose loader gives one where no
    source sets it, such as ``true`` for ``constrain_output``. An optional
    param has none: its model's default applies."""
    return {
        var: _override_form(default)
        for var, param in OVERRIDE_PARAMS.items()
        if (default := value_schema(param).get("default")) is not None
    }


def _sampling_control(param: SamplingParam) -> dict[str, object]:
    """The control of one sampling param, from the schema of its loader: a
    choice of its closed set, a switch for a boolean, or a number with its
    kind and its range. An optional param also gets the words of its empty
    field (``unset``): the page sends a reset for an empty field."""
    schema = value_schema(param)
    control: dict[str, object]
    if "enum" in schema:
        control = {"options": list(schema["enum"])}
    elif schema["type"] == "boolean":
        control = {"switch": True}
    elif schema["type"] in ("integer", "number"):
        control = {**_numeric_entry(schema["type"] == "integer", schema_bounds(schema))}
    else:
        raise TypeError(f"{param}: the page has no control for its schema")
    if schema["optional"]:
        control["unset"] = SAMPLING_UNSET[param]
    return control


def _controls() -> dict[str, Mapping[str, object]]:
    """The closed set of each Deployment Setting that the page changes and
    whose loader holds one, from that loader's table, so the page offers a
    choice in place of free text. A store row takes no input, so it gets no
    entry.
    ``multiple`` marks a list of names separated by commas. A tier's model row
    carries the key of its vendor row, and a tier's row of a param that a
    model may not take its tier and the keys of both
    (:func:`_tier_keys`), so the page parses no key."""
    vendor_keys = [
        *(tier_setting_key(tier, "vendor") for tier in TIER_NAMES),
        *(node_setting_key(node, "vendor") for node in VARIABLE_OVERRIDE_NODES),
    ]
    choices: dict[str, tuple[str, ...]] = {
        **dict.fromkeys(vendor_keys, VENDOR_NAMES),
        **{
            f"credentials.{vendor}.mode": tuple(VENDORS[vendor].credential_modes)
            for vendor in VENDOR_NAMES
        },
        **{
            f"charges.{vendor}": tuple(VENDORS[vendor].charge_modes)
            for vendor in VENDOR_NAMES
        },
        REVIEW_INDEPENDENCE_KEY: get_args(ReviewIndependence),
    }
    numeric: dict[str, NumericEntry] = {
        f"resilience.{field}": _numeric_entry(
            parser is int, resilience.numeric_bounds(field)
        )
        for field, (_, parser) in resilience.ENV_OVERRIDES.items()
    }
    numeric |= {
        key: {
            "numeric": "integer",
            "min": TIMEOUT_RANGES[setting.variable].low,
            "above": None,
            "max": TIMEOUT_RANGES[setting.variable].high,
        }
        for key, setting in SETTINGS.items()
        if setting.variable in TIMEOUT_RANGES
    }
    switches = {
        key: {"switch": True}
        for key, setting in SETTINGS.items()
        if setting.variable in _FLAG_DEFAULTS
    }
    vendor_names = _vendor_names()
    tier_keys = {
        sampling_key(tier, param): _tier_keys(tier, param)
        for tier in TIER_NAMES
        for param in get_args(ProbedParam)
    }
    return {
        BRAND_NAME_KEY: {"trims": True, "max_chars": MAX_NAME_CHARS},
        **numeric,
        **switches,
        **{
            key: {"options": list(options)}
            | ({"labels": vendor_names} if key in vendor_keys else {})
            for key, options in choices.items()
            if options
        },
        **{
            tier_setting_key(tier, "model"): {
                "vendor_key": tier_setting_key(tier, "vendor")
            }
            for tier in TIER_NAMES
        },
        **{
            node_setting_key(node, "model"): {
                "vendor_key": node_setting_key(node, "vendor")
            }
            for node in VARIABLE_OVERRIDE_NODES
        },
        **{
            sampling_key(tier, param): _sampling_control(param)
            | tier_keys.get(sampling_key(tier, param), {})
            for tier in TIER_NAMES
            for param in OFFERED_PARAMS
        },
    }


def _vendor_names() -> dict[VendorName, str]:
    """The display name of each vendor, keyed by its registry name."""
    return {vendor: VENDORS[vendor].display_name for vendor in VENDOR_NAMES}


def _tier_row_keys(tier: TierName) -> dict[str, str]:
    """The keys of the vendor row and the model row of ``tier``, so the page
    parses no key."""
    return {
        "tier_vendor_key": tier_setting_key(tier, "vendor"),
        "tier_model_key": tier_setting_key(tier, "model"),
    }


def _tier_keys(tier: TierName, param: ProbedParam) -> dict[str, str]:
    """What a tier's row of a param of :data:`~katra.model_gate.ProbedParam`
    carries beyond its control: the param, the words of its grid line, its
    tier, and the keys of the tier's vendor row and model row."""
    return {
        "param": param,
        "param_words": SETTINGS[sampling_key(tier, param)].line.lower(),
        "tier": tier,
        **_tier_row_keys(tier),
    }


_CONTROLS = _controls()


def _grids() -> dict[PartName, list[dict[str, Any]]]:
    """The lines of each grid of the tiers, by part: the name of each line and
    the key of its row on each tier, in the order of ``TIER_NAMES``."""
    grids: dict[PartName, dict[str, list[str]]] = {}
    for key, setting in SETTINGS.items():
        if setting.line:
            grids.setdefault(setting.part, {}).setdefault(setting.line, []).append(key)
    return {
        part: [{"label": line, "keys": keys} for line, keys in lines.items()]
        for part, lines in grids.items()
    }


_GRIDS = _grids()

#: The key of "Require a certified configuration", whose value shows or hides
#: the warning of a part.
_CERTIFIED_ROW = next(
    key
    for key, setting in SETTINGS.items()
    if setting.variable == REQUIRE_CERTIFIED_VAR
)


class _Files:
    """The shipped TOML files, read once each, at the paths ``merged`` names."""

    def __init__(self, merged: Mapping[str, str]) -> None:
        self._merged = merged
        self._read: dict[ConfigPathName, tuple[Path, dict[str, Any]] | ConfigError] = {}

    def lookup(
        self, field: ConfigPathName, keys: tuple[str, ...]
    ) -> tuple[Path, object]:
        """The file of ``field`` and the value at ``keys`` in it, or ``None``
        where the file does not hold one. Raises the loader's
        :class:`ConfigError` where the loader refuses the path or the file."""
        if field not in self._read:
            var, default = CONFIG_PATHS[field]
            try:
                path = config_path(self._merged, var, default)
                self._read[field] = (path, read_toml(path, ConfigError))
            except ConfigError as exc:
                self._read[field] = exc
        read = self._read[field]
        if isinstance(read, ConfigError):
            raise read
        path, found = read
        value: object = found
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return path, value


def _lane_vendors(files: _Files) -> list[str]:
    """The vendors that the lane overrides of the model tier file select,
    sorted.

    Only the file sets a lane override, so a save keeps the key of each of
    these vendors, and the page's ``chosenVendors`` reads this list. The rows
    of each other override carry their own vendor. It reads the raw
    ``[nodes]`` table, so a file that sets no tier still gives its lane
    vendors. A file that is missing or is not valid TOML gives none.
    """
    try:
        _, nodes = files.lookup("model_tiers", ("nodes",))
    except ConfigError:
        return []
    tables = (
        table
        for node, table in (nodes.items() if isinstance(nodes, dict) else ())
        if framework_of_lane_key(node) is not None
    )
    return sorted(
        {
            vendor
            for table in tables
            if isinstance(table, dict)
            and isinstance(vendor := table.get("vendor"), str)
            and vendor in VENDOR_NAMES
        }
    )


def _tier_config(
    files: _Files, merged: Mapping[str, str]
) -> tuple[Path | None, ModelTierConfig | ConfigError]:
    """The model tier file and its config, read from the settings in
    ``merged`` by the loader of the startup, or the refusal of the loader.
    The path is ``None`` where the loader refuses it or the file does not
    parse."""
    try:
        path, _ = files.lookup("model_tiers", ())
    except ConfigError as exc:
        return None, exc
    try:
        return path, load_model_tiers(path, merged)
    except ConfigError as exc:
        return path, exc


def _image_models(tiers: ModelTierConfig | ConfigError) -> dict[str, list[str]]:
    """The image models that the page suggests for each vendor. The page
    reads a vendor's own list only for a vendor that a binding selects
    (:attr:`~katra.model_tiers.ModelTierConfig.bound_vendors`), and reads no
    list where the loader refuses the config."""
    bound = () if isinstance(tiers, ConfigError) else tiers.bound_vendors
    return {
        vendor: list(image_models(vendor, read_list=vendor in bound))
        for vendor in VENDOR_NAMES
    }


def _sampling_config(files: _Files, merged: Mapping[str, str]) -> SamplingConfig | None:
    """The sampling config, read from the settings in ``merged`` by the loader
    of the startup, or ``None`` where the loader refuses its path or the
    file."""
    try:
        path, _ = files.lookup("sampling", ())
        return load_sampling(path, merged)
    except ConfigError:
        return None


def _node_panel(
    path: Path | None,
    tiers: ModelTierConfig | ConfigError,
    sampling: SamplingConfig | None,
) -> dict[str, Any]:
    """The model tier file (``file``), the refusal of the loader, and one row
    for each LLM node (:func:`_node_row`), then one row for each lane
    override of ``tiers``, after the ``analyze`` node of its framework.
    Each row names its tier (``tier``), and says whether an override on it
    uses the sampling of that tier (``tier_sampling``): it does unless the
    sampling file gives the node a block of its own
    (:meth:`~katra.sampling.SamplingConfig.tier_block_of`). Where the loader
    refuses the sampling file, each row says yes.

    Where the loader refuses the file or its path, the data holds the refusal
    and no lane row, and ``file`` is ``None`` where the file does not parse
    or its path is refused.
    """
    lanes: dict[str, list[dict[str, Any]]] = {}
    refusal = None
    if isinstance(tiers, ConfigError):
        refusal = str(tiers)
    else:
        for node, selection in sorted(tiers.nodes.items()):
            framework = framework_of_lane_key(node)
            if framework is not None:
                lanes.setdefault(tier_key("analyze", framework), []).append(
                    {"node": node, "lane": selection.model_dump()}
                )
    rows = []
    for node in LLM_NODES:
        row = _node_row(node)
        rows.append(row | _tier_sampling(node, sampling))
        rows.extend(
            lane | {"tier": row["tier"]} | _tier_sampling(lane["node"], sampling)
            for lane in lanes.get(node, ())
        )
    return {
        "file": None if path is None else str(path),
        "refusal": refusal,
        "rows": rows,
    }


def _tier_sampling(node: str, sampling: SamplingConfig | None) -> dict[str, bool]:
    """Whether ``node`` runs with its tier's sampling where it runs on an
    override. A re-ask runs on the binding of its critic, so it reads the
    block of its critic."""
    binding = setting_node(node)
    own = (
        sampling is not None
        and is_override_key(binding)
        and sampling.tier_block_of(binding) is None
    )
    return {"tier_sampling": not own}


def _node_row(node: str) -> dict[str, Any]:
    """The row of one LLM node: the name, the label and the row keys of its tier, the
    row keys of its override, and the node whose setting a re-ask follows. A
    re-ask has no override rows: it follows its critic."""
    tier = tier_of_node(node)
    follows = setting_node(node)
    own = node in VARIABLE_OVERRIDE_NODES
    return {
        "node": node,
        "tier_label": tier_label(tier),
        **_tier_row_keys(tier),
        "vendor_key": node_setting_key(node, "vendor") if own else None,
        "model_key": node_setting_key(node, "model") if own else None,
        "follows": None if follows == node else follows,
        "tier": tier,
    }


def _value(
    setting: Setting,
    process: Mapping[str, str],
    page: Mapping[str, str],
    sealed: Collection[str],
    files: _Files,
    defaults: Mapping[str, str],
) -> dict[str, Any]:
    """The value of one setting as the page shows it (:func:`_shown`) and its
    source, with the shipped value where a row sets it. ``process`` holds the
    process values that override their rows
    (:func:`~katra.settings_variables.overrides`), ``sealed`` holds the
    variable of each stored key, and ``defaults`` are the store defaults and
    the network defaults of the settings as merged."""
    var = setting.variable
    if var in process:
        return _shown(var, process[var], _sourced("process", None, variable=var))
    if var in sealed:
        return _sourced("page", None, key_saved=True)
    base = _base(setting, files, defaults)
    if var in page:
        shipped = None if base["value"] is None else shown_value(var, base["value"])
        return _shown(var, page[var], _sourced("page", None, shipped=shipped))
    if base["value"] is not None:
        return _shown(var, base["value"], base)
    return base


def _shown(var: str, value: str, row: dict[str, Any]) -> dict[str, Any]:
    """``row`` with what the page shows of ``value`` (:func:`shown_value`).
    A key setting also gets whether its key file exists (``key_saved``),
    which only the value itself tells."""
    row = row | {"value": shown_value(var, value)}
    if var in secret_vars():
        row["key_saved"] = _key_saved(value)
    return row


def _base(setting: Setting, files: _Files, defaults: Mapping[str, str]) -> dict:
    """The value of a setting with no override: from its TOML file, else the
    default, else ``None``. Where the loader refuses the file, the value is the
    refusal."""
    if setting.file_key is not None:
        try:
            _, value = files.lookup(*setting.file_key)
        except ConfigError as exc:
            return _sourced("refused", None, refusal=str(exc))
        if value is not None:
            return _sourced("file", _override_form(value))
    var = setting.variable
    default: str | None = None
    if var in _FLAG_DEFAULTS:
        default = _override_form(_FLAG_DEFAULTS[var])
    else:
        default = defaults.get(var)
    return _sourced("default", default)


def _sourced(
    source: ValueOrigin, value: str | None, **detail: str | bool | None
) -> dict[str, Any]:
    """A row's value, where it comes from, and the detail that source shows."""
    return {
        "value": value,
        "source": source,
        **detail,
    }


def _override_form(value: object) -> str:
    """A TOML value in the form of its override."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    return str(value)


#: The default of each sampling override that has one (:func:`_sampling_defaults`).
_SAMPLING_DEFAULTS = _sampling_defaults()


def shown_value(var: str, value: str) -> str | None:
    """What the page shows of the value ``value`` of ``var``, or ``None``
    where it shows no value. The page and the Audit Record of a save both
    read this rule. The page shows no value for:

    * the row of a variable that no loader reads, which the page names
      only by its key;
    * a variable with no row on the page (:func:`_has_row`);
    * a key setting, which the page shows only as saved or not;
    * a value that holds a password (:func:`_withheld`).
    """
    rowless = _rowless()
    shown = {
        setting.variable for setting in SETTINGS.values() if _has_row(setting, rowless)
    }
    if var not in shown or var in secret_vars():
        return None
    return _withheld(value)


def _has_row(setting: Setting, rowless: Collection[str]) -> bool:
    """Whether the page shows a row for ``setting``: not for an ``excluded``
    setting, nor for a variable of ``rowless`` (:func:`_rowless`)."""
    return setting.mark != "excluded" and setting.variable not in rowless


def _rowless() -> set[str]:
    """Each vendor variable that no vendor reads, which has no row."""
    return _vendor_variables() - _vendor_rows().keys()


def _withheld(value: str) -> str | None:
    """``value``, or ``None`` where :func:`holds_password` finds a password,
    which the page never shows."""
    return None if holds_password(value) else value


def _key_saved(path: str | None) -> bool:
    """Whether the secret variable names a file. The file is never opened."""
    return path is not None and Path(path).is_file()


def _vendor_variables() -> set[str]:
    """Every variable that belongs to one vendor."""
    return {
        var
        for vendor in VENDOR_NAMES
        for var in (
            credentials_env_var_for(vendor),
            charges_env_var_for(vendor),
            upstreams_env_var_for(vendor),
            *VENDORS[vendor].all_env_vars(),
        )
    }


def _vendor_rows() -> dict[str, dict[str, Any]]:
    """Each vendor variable that a vendor can read, with the vendor, and for a
    credential variable the modes that read it: a mode where the vendor allows
    more than one, a charge mode likewise, the upstreams where the vendor has
    one to pin, and the credentials of each mode. A credential variable with
    suggested values (:meth:`~katra.vendors.Vendor.env_suggestions`) carries
    them as ``suggestions``, and its field takes any other value that its
    shape takes."""
    rows: dict[str, dict[str, Any]] = {}
    for vendor in VENDOR_NAMES:
        row = VENDORS[vendor]
        if len(row.credential_modes) > 1:
            rows[credentials_env_var_for(vendor)] = {"vendor": vendor}
        if len(row.charge_modes) > 1:
            rows[charges_env_var_for(vendor)] = {"vendor": vendor}
        if row.upstream_pin is not None:
            rows[upstreams_env_var_for(vendor)] = {"vendor": vendor}
        for mode in row.credential_modes:
            for var in row.required_env_vars(mode):
                owner = rows.setdefault(var, {"vendor": vendor, "modes": []})
                owner["modes"].append(mode.value)
        for var, values in row.env_suggestions().items():
            rows[var]["suggestions"] = list(values)
    return rows


def _store_rows(merged: Mapping[str, str]) -> set[str]:
    """The store variables that the selected job store, object store and
    database read."""
    env = with_store_defaults(merged)
    shown = {JOB_STORE_VAR, RETENTION_DAYS_VAR, AUDIT_RETENTION_DAYS_VAR}
    try:
        job_store = JOB_STORES[job_store_name(env)]
    except StoreConfigError:
        return shown
    shown.update(job_store.reads)
    if job_store.objects:
        with contextlib.suppress(StoreConfigError):
            shown.update(object_reads(env))
    if DATABASE_URL_VAR in job_store.reads:
        try:
            from katra.sql_store import database_reads
        except ModuleNotFoundError:
            shown.update(DATABASE_VARIABLES)
        else:
            shown.update(database_reads(env))
    return shown
