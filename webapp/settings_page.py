"""The facts of the Settings page that no loader holds (ADR 0091).

Each entry of :data:`SETTINGS` is one **Deployment Setting**, keyed by the
setting, such as ``tiers.strong.model``. An entry holds the variable that sets
it, its part of the page (:data:`PARTS`), its label, its mark, and the key of
the shipped TOML file that holds its base value. The mark says what the page does with
the setting: it ``changes`` it, it ``shows`` it with a reason, or it leaves it
out (``excluded``) with a reason.

The loaders stay the only source of each type, closed set and bound, so no
entry holds one. Each family of entries walks the loader's own export: the
tiers and the vendors of :mod:`~katra.model_tiers`, the credential
variables of each ``VENDORS`` row, the offered params of
:mod:`~katra.sampling`, the overrides of
:mod:`~katra.resilience`, the optional passes and the config paths
of :mod:`~katra.deployment`, the carried frameworks of
:mod:`~katra.framework_config`, and the store settings of
:mod:`~katra.store_backends`. The test of this module holds the
variables of :data:`SETTINGS` against
:func:`~katra.settings_variables.deployment_variables`.

These files make the page. This module holds the sections
(:data:`SECTIONS`) and the parts (:data:`PARTS`) in the order of the page,
and the part of each row. :func:`webapp.settings_view.settings_view` puts
each section, each part and each row in the data of the page. In
``webapp/static/settings.js``, the ``parts`` table holds one function that
draws each kind of part (:data:`PartKind`). ``webapp/settings.html`` holds
the CSS of the page, after the shared ``WORKSPACE_STYLE`` of
``webapp/static/workspace.css``. :data:`webapp.admin_pages._PAGE_AFTER`
holds an entry for each section, and the Settings menu opens each section and
the page that the entry names. :mod:`webapp.deployment_settings` serves the
page and its routes, and :mod:`webapp.settings_save` reads a save.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar, Literal, TypeVar

from katra import (
    deployment,
    framework_config,
    network,
    resilience,
    sampling,
    store_backends,
)
from katra.account_model import SESSION_IDLE_VAR, SESSION_LIFETIME_VAR
from katra.binding import LowCeiling
from katra.brand import BRAND_NAME_VAR, LOGO_ROW
from katra.certification import certified_bindings
from katra.config_files import refused_var
from katra.graph import tier_node_by_graph_node
from katra.host_needs import reader_status
from katra.jobs import NewestCertification
from katra.model_tiers import (
    REVIEW_INDEPENDENCE_VAR,
    TIER_NAMES,
    VARIABLE_OVERRIDE_NODES,
    ModelConfigError,
    ModelTierConfig,
    charges_env_var_for,
    credentials_env_var_for,
    env_vars_for,
    node_env_vars_for,
    tier_named,
    upstreams_env_var_for,
)
from katra.sampling import SamplingConfig, SamplingConfigError
from katra.vendor_access import AccessResult
from katra.vendors import (
    APPLICATION_CREDENTIALS_VAR,
    VENDOR_NAMES,
    VENDORS,
    VERTEX_LOCATIONS,
    VendorName,
)

#: What the page does with a setting.
Mark = Literal["changes", "shows", "excluded"]

#: Each section of the Settings page, by the id of its anchor.
Section = Literal["models", "analysis", "limits", "brand", "environment", "reader"]


#: The key of the display name on the page.
BRAND_NAME_KEY = "brand.name"

#: The path of the Frameworks page, which shows the carried frameworks.
FRAMEWORKS_PATH = "/frameworks"

#: The path of the Sign-in page, which shows the identity sources and the
#: session timeouts.
SIGN_IN_PATH = "/sign-in"


@dataclass(frozen=True)
class PageSection:
    """A section of the Settings page: its heading, its one lead sentence, a
    link to the page that holds a setting of the section, as its words and
    its path, or ``None``, and the reader of a line of the host's state that
    the section shows under its lead, or ``None``."""

    heading: str
    lead: str
    link: tuple[str, str] | None = None
    status: Callable[[], str] | None = None


#: The sections of the Settings page, in the order of the page.
SECTIONS: dict[Section, PageSection] = {
    "models": PageSection(
        "Models and vendors",
        "Each LLM node runs on the model of its tier. Choose the vendor and the"
        " model of each tier, then connect each vendor below.",
    ),
    "analysis": PageSection(
        "Analysis",
        "The optional passes of each analysis.",
        (
            (
                "Choose the frameworks that this deployment carries on the"
                " Frameworks page."
            ),
            FRAMEWORKS_PATH,
        ),
    ),
    "limits": PageSection(
        "Limits",
        "How large one job can be, what one owner keeps, and how many jobs and"
        " tokens the deployment takes.",
    ),
    "brand": PageSection(
        "Brand",
        "The display name and the logo of this deployment.",
    ),
    "environment": PageSection(
        "Environment",
        "The process environment sets these settings, and this page only shows"
        " them. The job store holds the settings, so it cannot set itself. A"
        " change takes effect after a restart.",
    ),
    "reader": PageSection(
        "Diagram reader",
        "The diagram reader reads the structure of each diagram Source in a"
        " sandbox. The kernel of this host decides whether Landlock is a limit"
        " of that sandbox.",
        status=reader_status,
    ),
}


def section_path(name: Section) -> str:
    """The path of the section ``name`` of the Settings page."""
    return f"/settings#{name}"


def row_path(key: str) -> str:
    """The path of the row ``key`` on the Settings page."""
    return f"/settings#{row_anchor(key)}"


def section_place(name: Section) -> tuple[str, str]:
    """The words and the path of a link to the section ``name`` of the
    Settings page."""
    return f"{SECTIONS[name].heading} on the Settings page", section_path(name)


#: How the page draws a part of a section: a grid of the tiers, a card of the
#: rows of each vendor that a tier or an override uses, rows under a
#: sub-heading, rows in a closed disclosure, a grid of the tiers in a closed
#: disclosure, rows and the model of each LLM node in a closed disclosure,
#: one bordered list of values that the page only shows, or rows that another
#: page shows and saves.
PartKind = Literal[
    "tiers",
    "vendors",
    "heading",
    "disclosure",
    "tiers_disclosure",
    "nodes",
    "facts",
    "other_page",
]

#: Each part of a section, by its id.
PartName = Literal[
    "tiers",
    "sampling",
    "certification",
    "vendors",
    "nodes",
    "passes",
    "frameworks",
    "job_size",
    "owner_storage",
    "throughput",
    "each_owner",
    "all_owners",
    "retries",
    "sessions",
    "brand",
    "storage",
    "network",
]


@dataclass(frozen=True)
class Part:
    """A part of a section of the Settings page, or of no section where only
    another page shows its rows. ``summary`` is the line that a closed
    disclosure shows, and ``certified_warning`` the warning that the part
    shows while "Require a certified configuration" applies and a row of the
    part has the note of :data:`UNCERTIFIED_NOTE`."""

    section: Section | None
    kind: PartKind
    title: str = ""
    summary: str = ""
    certified_warning: str = ""


#: The parts of the Settings page, in the order of the page.
PARTS: dict[PartName, Part] = {
    "tiers": Part("models", "tiers"),
    "sampling": Part(
        "models",
        "tiers_disclosure",
        "Advanced sampling",
        "Temperature, top p, seed, the output limit and the output format of"
        " each tier.",
        "A certified configuration is required, so the service withholds the"
        " report of each uncertified run.",
    ),
    "certification": Part("models", "heading"),
    "vendors": Part("models", "vendors"),
    "nodes": Part(
        "models",
        "nodes",
        "Advanced: node overrides",
        "Open to run a node on a model other than its tier's.",
    ),
    "passes": Part("analysis", "heading"),
    # The Frameworks page shows and saves the carried frameworks (ADR 0171).
    "frameworks": Part("analysis", "other_page"),
    "job_size": Part("limits", "heading", "Size of one job"),
    "owner_storage": Part("limits", "heading", "Storage for each owner"),
    "throughput": Part("limits", "heading", "Throughput"),
    "each_owner": Part("limits", "heading", "Each owner"),
    "all_owners": Part("limits", "heading", "All owners"),
    "retries": Part(
        "limits",
        "disclosure",
        "Retries and timeouts",
        "Attempts, timeout of one call, job deadline, deadline allowance for"
        " each wave and retry budget ratio.",
    ),
    # The Sign-in page shows and saves the session timeouts.
    "sessions": Part(None, "other_page"),
    "brand": Part("brand", "heading"),
    "storage": Part("environment", "facts", "Storage"),
    "network": Part("environment", "facts", "Network"),
}


@dataclass(frozen=True)
class Limit:
    """Where the page puts one resilience field: its part, its label, the
    unit that its field shows, or ``""``, and the help under its label, or
    ``""``."""

    part: PartName
    label: str
    unit: str = ""
    help: str = ""


#: Each field of :data:`~katra.resilience.ENV_OVERRIDES` on the page. A test
#: holds the keys to that table.
LIMIT_FIELDS: dict[str, Limit] = {
    "max_source_bytes": Limit("job_size", "Max source size", "bytes"),
    "max_sources": Limit("job_size", "Max sources"),
    "max_owner_files": Limit("owner_storage", "Max owner files"),
    "max_controls": Limit("owner_storage", "Max controls"),
    "budget_window_seconds": Limit(
        "throughput",
        "Budget window",
        "seconds",
        'The window of each "per window" limit below.',
    ),
    "max_active_jobs": Limit("each_owner", "Max active jobs"),
    "max_jobs_per_window": Limit("each_owner", "Max jobs per window", "jobs"),
    "max_tokens_per_window": Limit("each_owner", "Max tokens per window", "tokens"),
    "install_running_jobs": Limit("all_owners", "Install running jobs"),
    "global_max_tokens_per_window": Limit(
        "all_owners", "Global max tokens per window", "tokens"
    ),
    "attempts": Limit("retries", "Attempts"),
    "timeout_ms": Limit("retries", "Timeout of one call", "ms"),
    "job_deadline_ms": Limit("retries", "Job deadline", "ms"),
    "wave_allowance_ms": Limit("retries", "Deadline allowance for each wave", "ms"),
    "retry_budget_ratio": Limit("retries", "Retry budget ratio"),
}


@dataclass(frozen=True)
class Setting:
    """One Deployment Setting, with the facts about it that no loader holds."""

    #: The variable that sets it.
    variable: str
    part: PartName
    label: str
    mark: Mark
    #: Why the page does not change it. Empty where the mark is ``changes``.
    reason: str
    #: Where the shipped TOML file holds its base value: the field of
    #: :data:`~katra.deployment.CONFIG_PATHS` that names the file,
    #: and the path of keys in it. ``None`` where no file holds one.
    file_key: tuple[deployment.ConfigPathName, tuple[str, ...]] | None = None
    #: The unit that the field of a number shows, such as ``bytes``.
    unit: str = ""
    #: The name of its line in a grid of the tiers, such as ``Model``. Empty
    #: for a setting outside a grid.
    line: str = ""
    #: The label that the card of its vendor shows, without the vendor name,
    #: such as ``Project`` (:func:`_vendor_changes`). Empty for a setting
    #: outside a vendor card.
    short_label: str = ""
    #: The help under its label, which says what it does. Empty where the
    #: label says enough.
    help: str = ""

    @property
    def stored_row(self) -> str:
        """The key of the settings row that holds its value: its variable."""
        return self.variable


@dataclass(frozen=True)
class ImageRow:
    """A row of the page that holds an image, which no variable sets. Its
    settings row ``stored_row`` holds the PNG that the image decoder wrote, and
    its key on the page is the same key. A save carries the uploaded file in a
    field of its own (:mod:`webapp.settings_save`), because a file is not a
    text value."""

    stored_row: str
    part: PartName
    label: str
    mark: ClassVar[Mark] = "changes"
    reason: ClassVar[str] = ""
    unit: ClassVar[str] = ""
    short_label: ClassVar[str] = ""
    help: ClassVar[str] = ""


@dataclass(frozen=True)
class IamSetup:
    """What the page tells the integrator for a vendor in the ``iam`` mode,
    which reads no key: the note and the login command of the vendor, and the
    remedies of the access results that depend on the vendor."""

    note: str
    command: str
    #: The remedy where the login chain finds no credentials (``no_login``).
    login: str
    #: The remedy where the login expired or the vendor refused it
    #: (``login_refused``).
    refused: str
    #: The remedy where the vendor refuses the permission
    #: (``permission_refused``).
    permission: str
    #: The remedy where the saved place does not exist for the vendor
    #: (``not_found``).
    place: str


#: The label of the row of a vendor card that shows the note and the login
#: command of the ``iam`` mode (:data:`IAM_SETUP`).
IAM_ROW_LABEL = "Credentials"

#: The ``iam`` setup of each vendor whose row allows the ``iam`` mode, and
#: ``None`` for each other vendor. ``docs/First-Run.md`` gives the commands.
IAM_SETUP: dict[VendorName, IamSetup | None] = {
    "vertex": IamSetup(
        note=(
            "Uses the Google identity of the app, so this page stores no key: an"
            " attached service account, a key file in"
            f" {APPLICATION_CREDENTIALS_VAR}, or your login. For a login, run"
            " this once on this machine:"
        ),
        command="gcloud auth application-default login",
        login=(
            "Run this command as the user that runs the app, or attach a"
            " service account, then test again:"
        ),
        refused=(
            "If the app runs as a service account, check that the account and"
            " its key are still active. Otherwise log in again with this"
            " command. Then test again:"
        ),
        permission=(
            "Give the account the Vertex AI User role (roles/aiplatform.user) on"
            " the project, and enable the Vertex AI API (aiplatform.googleapis.com)"
            " in it. Also check the project ID."
        ),
        place="Check the project ID and the location, then save them again.",
    ),
    "anthropic": None,
    "openai": None,
    "bedrock": IamSetup(
        note=(
            "Uses your AWS identity, so this page stores no key: an attached"
            " role, AWS_PROFILE or SSO. For SSO, run:"
        ),
        command="aws sso login",
        login=(
            "Attach a role, or check AWS_PROFILE for the user that runs the app."
            " For SSO, run this command, then test again:"
        ),
        refused=(
            "Check that the role or the profile is still valid. For SSO, log in"
            " again with this command, then test again:"
        ),
        permission=(
            "Give the role the permission bedrock:ListFoundationModels in the"
            " saved region. AWS also refuses temporary credentials that expired,"
            " so check them too."
        ),
        place="Check the region, then save it again.",
    ),
    "gemini": None,
    "openrouter": None,
}


@dataclass(frozen=True)
class AccessWords:
    """What the page says for one result of an access test: what the test
    found, and what to do. A remedy that depends on the vendor is the field
    of :class:`IamSetup` that ``setup`` names, and ``command`` shows the login
    command of the vendor after the remedy."""

    message: str
    remedy: str | None = None
    setup: Literal["login", "refused", "permission", "place"] | None = None
    command: bool = False


#: The words of each result of an access test of a vendor, as the page shows
#: them below the "Test connection" button of its card.
ACCESS_WORDS: dict[AccessResult, AccessWords] = {
    "works": AccessWords(
        "The connection works. The vendor accepted the saved credentials."
    ),
    "key_not_accepted": AccessWords(
        "The vendor does not accept the key.", "Check the key, then save it again."
    ),
    "key_no_access": AccessWords(
        "The vendor accepted the key, but the key has no access to this model or"
        " project.",
        "Check the key's permissions with the vendor, and check that the key is"
        " still active.",
    ),
    "no_network": AccessWords(
        "The app could not reach the vendor.",
        "Check the network of this machine and the saved region or location.",
    ),
    "timeout": AccessWords("The vendor did not answer in time.", "Try again later."),
    "other": AccessWords(
        "The vendor gave an error.",
        "The log of the app has the status code or the type of the error.",
    ),
    "model_not_served": AccessWords(
        "The vendor does not serve the model {model}, which a tier or an override"
        " selects.",
        "Choose another model for it on this page, then save and test again.",
    ),
    "offline": AccessWords(
        "Offline mode (KATRA_OFFLINE) or a setting that the service does not"
        " read refused the call, so the test sent no request.",
        "The log of the app names the cause.",
    ),
    "not_available": AccessWords(
        "The test is not available for this vendor in the saved credential mode."
    ),
    "not_saved": AccessWords(
        "The saved settings hold no credentials for this vendor.",
        "Save them, then test.",
    ),
    "no_settings": AccessWords(
        "No vendor and model are saved for each tier yet, so the test has nothing"
        " to read.",
        "Click Check and save, then test the connection.",
    ),
    "not_loaded": AccessWords(
        "The saved settings did not load, so the test cannot read them.",
        "Correct the error at the top of the page.",
    ),
    "no_login": AccessWords(
        "The login chain of the vendor found no credentials for the app.",
        setup="login",
        command=True,
    ),
    "login_refused": AccessWords(
        "The login of the app expired, or the vendor refused it.",
        setup="refused",
        command=True,
    ),
    "permission_refused": AccessWords(
        "The vendor refused this request with the login of the app.",
        setup="permission",
    ),
    "not_found": AccessWords(
        "The saved project, location or region does not exist for this vendor.",
        setup="place",
    ),
    "no_library": AccessWords(
        "The app could not load the login library of the vendor.",
        "Install the library that the log of the app names, then restart the app.",
    ),
}


#: The warning of a test that works, for each binding whose model writes
#: fewer output tokens than the target of the binding (:class:`LowCeiling`).
LOW_CEILING_WORDS = (
    "The model {model} writes at most {ceiling} output tokens, and the target"
    " of {binding} is {target}. The output limit of {binding} is {ceiling}, so a"
    ' large description can stop with "truncated" on this model. To analyze a'
    " large description, choose a model with a higher output limit."
)


def low_ceiling_warning(low: LowCeiling) -> str:
    """The words of :data:`LOW_CEILING_WORDS` for ``low``. A tier is "the
    <tier> tier", and an override is "the override of <node>"."""
    tier = tier_named(low.binding)
    binding = f"the override of {low.binding}" if tier is None else f"the {tier} tier"
    return LOW_CEILING_WORDS.format(
        model=low.model, ceiling=low.ceiling, binding=binding, target=low.target
    )


def access_answer(
    vendor: VendorName,
    result: AccessResult,
    model: str | None,
    low: Sequence[LowCeiling],
) -> dict[str, str | None | list[str]]:
    """The answer of an access test of ``vendor`` with ``result``: its words,
    its remedy and the login command, from :data:`ACCESS_WORDS` and, where the
    words name it, the :data:`IAM_SETUP` row of the vendor. The words of
    ``model_not_served`` name ``model``. ``warnings`` holds the words of each
    of ``low``."""
    words = ACCESS_WORDS[result]
    setup = IAM_SETUP[vendor]
    remedy = words.remedy
    if words.setup is not None and setup is not None:
        remedy = getattr(setup, words.setup)
    return {
        "result": result,
        "message": words.message
        if model is None
        else words.message.replace("{model}", model),
        "remedy": remedy,
        "command": setup.command if words.command and setup is not None else None,
        "warnings": [low_ceiling_warning(each) for each in low],
    }


#: The note of a row whose change warns that runs become uncertified
#: (:func:`warned_keys`), and the effect of that change in the confirmation of
#: a save.
UNCERTIFIED_NOTE = (
    "The newest run was certified for this setting. A change can make runs"
    " uncertified until a sweep blesses the new fingerprints."
)
_CONFIG_PATH = (
    "A config path chooses the base file, and the page writes each change as an"
    " override on that base."
)
_PROMOTION = "Only Promotion writes the blessed fingerprints."
_STORE = (
    "Only the process environment sets the job store, because the settings"
    " live in it. A change takes effect after a restart."
)


_NETWORK = (
    "Only the process environment sets the network settings. A change takes"
    " effect after a restart."
)

#: The label of each network setting, by its variable.
#: The keys are variable names, which the lint of one spelling keeps out of a
#: ``Literal``.
_NETWORK_LABELS: dict[str, str] = {
    network.PUBLIC_ORIGIN_VAR: "Public Origin",
    network.BIND_VAR: "Bind address",
    network.PORT_VAR: "Port",
    network.TLS_CERT_FILE_VAR: "Certificate file",
    network.TLS_KEY_FILE_VAR: "Key file",
    network.TLS_TERMINATION_VAR: "TLS termination",
    network.TRUSTED_PROXIES_VAR: "Trusted proxies",
}


def _words(name: str) -> str:
    """A label from a variable stem or a field name: ``max_active_jobs`` gives
    ``Max active jobs``."""
    return name.replace("_", " ").lower().capitalize()


def _changes(
    key: str,
    variable: str,
    part: PartName,
    label: str,
    file_key: tuple[deployment.ConfigPathName, tuple[str, ...]] | None = None,
    line: str = "",
    help: str = "",
) -> tuple[str, Setting]:
    return key, Setting(
        variable,
        part,
        label,
        "changes",
        "",
        file_key,
        line=line,
        help=help,
    )


def _tiers_file(*keys: str) -> tuple[deployment.ConfigPathName, tuple[str, ...]]:
    return "model_tiers", keys


def row_anchor(key: str) -> str:
    """The id of the element of the row ``key`` on the Settings page: the
    target of a link to the row."""
    return "setting-" + key.replace(".", "-")


def tier_label(tier: str) -> str:
    """The name of a tier on the page, such as ``Base tier``."""
    return f"{tier.capitalize()} tier"


def tier_setting_key(tier: str, field: str) -> str:
    """The settings key of one tier's vendor or model row, as every page spells it."""
    return f"tiers.{tier}.{field}"


def node_setting_key(node: str, field: str) -> str:
    """The settings key of one node override's vendor or model row, as every
    page spells it."""
    return f"nodes.{node}.{field}"


#: The settings key of review independence.
REVIEW_INDEPENDENCE_KEY = "tiers.review_independence"


def _node_settings() -> list[tuple[str, Setting]]:
    """Review independence, and the vendor and the model of each node that a
    variable pair can give an override (ADR 0170). An override chooses the
    route of its node, and the route is in each fingerprint."""
    entries = [
        _changes(
            REVIEW_INDEPENDENCE_KEY,
            REVIEW_INDEPENDENCE_VAR,
            "nodes",
            "Review independence",
            _tiers_file("review_independence"),
        )
    ]
    for node in VARIABLE_OVERRIDE_NODES:
        entries += [
            (
                node_setting_key(node, field),
                Setting(
                    var,
                    "nodes",
                    f"{node} {field}",
                    "changes",
                    "",
                    _tiers_file("nodes", node, field),
                ),
            )
            for field, var in zip(
                ("vendor", "model"), node_env_vars_for(node), strict=True
            )
        ]
    return entries


def _model_settings() -> list[tuple[str, Setting]]:
    """The vendor and the model of each tier, the node rows, and the rows of
    each vendor. A tier's vendor and model make the route of each of its
    nodes, and the route is in each fingerprint."""
    entries = []
    for tier in TIER_NAMES:
        vendor_var, model_var = env_vars_for(tier)
        entries += [
            _changes(
                tier_setting_key(tier, field),
                var,
                "tiers",
                f"{tier_label(tier)} {field}",
                _tiers_file("tiers", tier, field),
                line=field.capitalize(),
            )
            for field, var in (("vendor", vendor_var), ("model", model_var))
        ]
    entries += _node_settings()
    for vendor in VENDOR_NAMES:
        entries += [
            _vendor_changes(
                f"credentials.{vendor}.mode",
                credentials_env_var_for(vendor),
                vendor,
                "credential mode",
                _tiers_file("credentials", vendor),
            ),
            _vendor_changes(
                f"charges.{vendor}",
                charges_env_var_for(vendor),
                vendor,
                "charges",
                _tiers_file("charges", vendor),
            ),
            _vendor_changes(
                f"upstreams.{vendor}",
                upstreams_env_var_for(vendor),
                vendor,
                "upstream providers",
                _tiers_file("upstreams", vendor),
            ),
        ]
    return entries


def _vendor_changes(
    key: str,
    variable: str,
    vendor: VendorName,
    phrase: str,
    file_key: tuple[deployment.ConfigPathName, tuple[str, ...]] | None = None,
) -> tuple[str, Setting]:
    """A row of the card of ``vendor``, named by ``phrase``, such as
    ``project``. The card shows ``Project``, and each other place shows the
    label ``Vertex AI project``, which names the vendor. A display name that
    ends in "API" says it one time before "API key"."""
    name = VENDORS[vendor].display_name
    if phrase.startswith("API "):
        name = name.removesuffix(" API")
    setting = Setting(
        variable,
        "vendors",
        f"{name} {phrase}",
        "changes",
        "",
        file_key,
        short_label=phrase[:1].upper() + phrase[1:],
    )
    return key, setting


def _credential_settings() -> list[tuple[str, Setting]]:
    """Each credential variable of each ``VENDORS`` row, once, under the stem
    that its vendor's prefix leaves: ``KATRA_BEDROCK_REGION`` is
    ``credentials.bedrock.region``."""
    entries = []
    for vendor, row in VENDORS.items():
        for var in row.all_env_vars():
            stem = refused_var(var).removeprefix(f"KATRA_{vendor.upper()}_")
            phrase = "API key" if stem == "API_KEY" else stem.replace("_", " ").lower()
            entries.append(
                _vendor_changes(
                    f"credentials.{vendor}.{stem.lower()}", var, vendor, phrase
                )
            )
    return entries


#: What the field of an optional sampling param shows while no value is set:
#: the request then carries no value, and the model's own default applies. A
#: test holds the keys to the params that the loader lets go unset.
# partial: another param is not offered, or its loader schema refuses null
SAMPLING_UNSET: dict[sampling.SamplingParam, str] = {
    "temperature": "Model default",
    "top_p": "Model default",
    "seed": "None",
    "max_output_tokens": "Fits the model",
    "thinking": "Model default",
}


def sampling_key(tier: str, param: sampling.SamplingParam) -> str:
    """The settings key of one tier's sampling field, as every page spells it."""
    return f"sampling.{tier}.{param}"


def _sampling_place(param: sampling.SamplingParam) -> tuple[PartName, str]:
    """The part of a sampling param and its line in that part's grid. The
    thinking level decides whether a job finishes and what it finds, so it sits
    beside the model; each other param sits under "Advanced sampling"."""
    if param == "thinking":
        return "tiers", "Thinking level"
    return "sampling", _words(param)


def _sampling_settings() -> list[tuple[str, Setting]]:
    """Each tier's sampling fields, which the page changes. The sampling is in
    each fingerprint. :func:`_sampling_place` puts each one."""
    entries = []
    for tier in TIER_NAMES:
        for param in sampling.OFFERED_PARAMS:
            part, line = _sampling_place(param)
            setting = Setting(
                sampling.env_var_for(tier, param),
                part,
                f"{tier_label(tier)} {line.lower()}",
                "changes",
                "",
                ("sampling", ("tiers", tier, param)),
                line=line,
            )
            entries.append((sampling_key(tier, param), setting))
    return entries


def pass_setting_key(var: str) -> str:
    """The settings key of the switch of one optional pass, by its variable:
    ``KATRA_ASSERTIONS`` gives ``passes.assertions``."""
    return f"passes.{var.removeprefix('KATRA_').lower()}"


def _deployment_settings() -> list[tuple[str, Setting]]:
    entries = [
        (
            f"resilience.{field}",
            Setting(
                var,
                LIMIT_FIELDS[field].part,
                LIMIT_FIELDS[field].label,
                "changes",
                "",
                ("resilience", (field,)),
                unit=LIMIT_FIELDS[field].unit,
                help=LIMIT_FIELDS[field].help,
            ),
        )
        for field, (var, _) in resilience.ENV_OVERRIDES.items()
    ]
    entries += [
        _changes(
            "sessions.idle_minutes",
            SESSION_IDLE_VAR,
            "sessions",
            "Idle timeout",
        ),
        _changes(
            "sessions.lifetime_hours",
            SESSION_LIFETIME_VAR,
            "sessions",
            "Lifetime",
        ),
    ]
    entries += [
        _changes(
            pass_setting_key(var),
            var,
            "passes",
            _words(var.removeprefix("KATRA_")),
        )
        for var in deployment.PASS_FLAGS
    ]
    entries.append(
        _changes(
            "frameworks.carried",
            framework_config.CARRIED_VAR,
            "frameworks",
            "Frameworks carried",
            ("frameworks_file", ("carried",)),
        )
    )
    entries.append(_changes(BRAND_NAME_KEY, BRAND_NAME_VAR, "brand", "Display name"))
    entries.append(
        _changes(
            "certification.require_certified",
            deployment.REQUIRE_CERTIFIED_VAR,
            "certification",
            "Require a certified configuration",
            help="While it is on, the service withholds the report of each"
            " uncertified run.",
        )
    )
    entries += [
        (
            f"paths.{field}",
            Setting(
                var,
                # A config path never shows; it names a file of the Deployment.
                "storage",
                _words(field),
                "excluded",
                _PROMOTION
                if var == deployment.BLESSED_FINGERPRINTS_VAR
                else _CONFIG_PATH,
            ),
        )
        for field, (var, _) in deployment.CONFIG_PATHS.items()
    ]
    entries += [
        (
            f"store.{var.removeprefix('KATRA_').lower()}",
            Setting(
                var,
                "storage",
                _words(var.removeprefix("KATRA_").removesuffix("_FILE")),
                "shows",
                _STORE,
            ),
        )
        for var in store_backends.store_variables()
    ]
    entries += [
        (
            f"network.{var.removeprefix('KATRA_').lower()}",
            Setting(var, "network", _NETWORK_LABELS[var], "shows", _NETWORK),
        )
        for var in network.network_variables()
    ]
    return entries


_RowT = TypeVar("_RowT", bound=Setting | ImageRow)


def _table(entries: list[tuple[str, _RowT]]) -> dict[str, _RowT]:
    """The entries as a table; a key that two families make raises."""
    table: dict[str, _RowT] = {}
    for key, setting in entries:
        if key in table:
            raise ValueError(f"two settings have the key {key!r}")
        table[key] = setting
    return table


#: Every Deployment Setting the page knows, keyed by the setting.
SETTINGS = _table(
    [
        *_model_settings(),
        *_credential_settings(),
        *_sampling_settings(),
        *_deployment_settings(),
    ]
)

#: The row of the logo, which no variable sets.
LOGO_PAGE_ROW = ImageRow(LOGO_ROW, "brand", "Logo")

#: Each row of the page, keyed by its key: each Deployment Setting, and each
#: row that no variable sets.
PAGE_ROWS: dict[str, Setting | ImageRow] = _table(
    [*SETTINGS.items(), (LOGO_PAGE_ROW.stored_row, LOGO_PAGE_ROW)]
)


#: What a change to a row moves: the binding of a tier, each binding that
#: uses a tier's sampling block, the binding that a node runs on, or each
#: binding of a run through an optional pass.
ScopeKind = Literal["tier", "sampling", "node", "pass"]


@dataclass(frozen=True)
class Scope:
    """The part of a run that a change to a row moves. ``name`` is a tier, a
    node key or the variable of an optional pass, as ``kind`` says. A
    ``sampling`` scope names the tier whose block the row sets."""

    kind: ScopeKind
    name: str


def _scopes() -> dict[str, Scope]:
    """The scope of each row whose change moves the Execution Identity: a
    tier's vendor and model rows move its binding, a tier's sampling rows
    move each binding that uses the tier's block, a node's override rows move
    the binding that the node runs on, and a pass switch moves each binding
    of a run."""
    scopes: dict[str, Scope] = {}
    for tier in TIER_NAMES:
        keys = [tier_setting_key(tier, field) for field in ("vendor", "model")]
        scopes |= dict.fromkeys(keys, Scope("tier", tier))
        keys = [sampling_key(tier, param) for param in sampling.OFFERED_PARAMS]
        scopes |= dict.fromkeys(keys, Scope("sampling", tier))
    for node in VARIABLE_OVERRIDE_NODES:
        keys = [node_setting_key(node, field) for field in ("vendor", "model")]
        scopes |= dict.fromkeys(keys, Scope("node", node))
    for var in deployment.PASS_MOVES_IDENTITY:
        scopes[pass_setting_key(var)] = Scope("pass", var)
    moving = set(deployment.identity_env_variables())
    if {SETTINGS[key].variable for key in scopes} != moving:
        raise ValueError(
            "the rows of the scopes are not the rows of the variables that move"
            " the Execution Identity"
        )
    return scopes


#: The scope of each row whose change moves the Execution Identity, keyed by
#: the Deployment Setting. Its rows are exactly the rows of
#: :func:`~katra.deployment.identity_env_variables`, or the module raises.
SCOPES = _scopes()


def warned_keys(
    newest: NewestCertification | None,
    tiers: ModelTierConfig,
    sampling_config: SamplingConfig,
) -> frozenset[str]:
    """The key of each row whose change warns that runs become uncertified.

    The page, its row notes and the check of a save read the rule here. A row
    warns where the newest finished run (``newest``) was certified for the
    scope of the row (:data:`SCOPES`): for the binding of a tier row; for the
    tier's binding or a binding that uses the tier's sampling block
    (:meth:`~katra.sampling.SamplingConfig.tier_block_of`) for a sampling
    row; for the binding that the node of a node row runs on now, where the
    run's selection holds the node; and for the whole run for a pass switch
    whose change moves the identity of that run's selection. No run, no
    certification, or a node that ``tiers`` cannot resolve gives no warning.
    ``tiers`` and ``sampling_config`` are the model tier config and the
    sampling of the saved settings, which resolve each node of the run to its
    binding and each binding to its sampling block."""
    if newest is None:
        return frozenset()
    nodes = tier_node_by_graph_node(newest.frameworks)
    try:
        certified = certified_bindings(
            newest.certification, lambda node: tiers.binding_of(nodes[node]), nodes
        )
        held = set(nodes.values())
        bindings = {node: tiers.binding_of(node) for node in held}
        blocks = {sampling_config.tier_block_of(binding) for binding in certified}
    except (KeyError, ModelConfigError, SamplingConfigError):
        return frozenset()
    result = newest.certification
    whole = result.certified and result.complete

    def covered(scope: Scope) -> bool:
        match scope.kind:
            case "tier":
                return scope.name in certified
            case "sampling":
                return scope.name in blocks
            case "node":
                return scope.name in held and bindings[scope.name] in certified
            case "pass":
                moves = deployment.PASS_MOVES_IDENTITY[scope.name]
                return whole and moves(newest.frameworks)

    return frozenset(key for key, scope in SCOPES.items() if covered(scope))


def variable_label(var: str) -> str:
    """The label of the setting that ``var`` sets, or ``var`` where no
    setting names it."""
    return next(
        (setting.label for setting in SETTINGS.values() if setting.variable == var),
        var,
    )


#: The example value that the page shows in each free-text field, keyed by
#: the Deployment Setting. Each one passes the loader of its setting, which a
#: test checks. A key field, a choice and a setting that the page only shows
#: have none. A setting that no value passes has none: the upstreams of a
#: vendor that routes to one provider and the charges of a vendor with one
#: charge mode.
EXAMPLES: dict[str, str] = {
    **{tier_setting_key(tier, "model"): "gpt-4.1" for tier in TIER_NAMES},
    **{node_setting_key(node, "model"): "gpt-4.1" for node in VARIABLE_OVERRIDE_NODES},
    "upstreams.openrouter": "anthropic",
    BRAND_NAME_KEY: "Acme Security",
    "credentials.vertex.project": "my-project-123",
    "credentials.vertex.location": VERTEX_LOCATIONS[0],
    "credentials.bedrock.region": "us-east-1",
    "resilience.attempts": "3",
    "resilience.timeout_ms": "300000",
    "resilience.max_source_bytes": "102400",
    "resilience.max_sources": "10",
    "resilience.max_owner_files": "100",
    "resilience.max_controls": "50",
    "resilience.job_deadline_ms": "900000",
    "resilience.wave_allowance_ms": "120000",
    "resilience.retry_budget_ratio": "0.1",
    "resilience.max_active_jobs": "3",
    "resilience.install_running_jobs": "10",
    "resilience.budget_window_seconds": "3600",
    "resilience.max_jobs_per_window": "30",
    "resilience.max_tokens_per_window": "20000000",
    "resilience.global_max_tokens_per_window": "100000000",
}
