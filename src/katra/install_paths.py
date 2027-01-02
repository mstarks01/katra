"""The default path of each file and directory that the service reads.

A leaf module: :mod:`katra.deployment` pairs each default with its variable,
and the image decoder (:mod:`katra.images`), the diagram reader
(:mod:`katra.diagrams`) and the rule engine (:mod:`katra.rego_rules`) find their
programs here. It imports no katra module.

Two layouts resolve to the same defaults, and neither fetches a file at run
time. A wheel built from this project bundles ``prompts/``, ``domains/``,
``frameworks/``, ``diagram_reader/``, ``rule_engine/`` and ``config/`` under
``katra/_bundled/`` (``force-include`` in ``pyproject.toml``). A wheel holds no
image decoder: the decoder is a program that ``cargo build`` writes in
``image_decoder/`` of the checkout, so a ``pip install katra`` reads no uploaded
image. It holds the source of the rule engine and no built program, because each
analysis needs the engine and a wheel serves each platform, so the install
builds it. An editable install imports this package from ``src/katra``, which
holds no ``_bundled/``. hatchling copies the bundle beside the link, and no code
reads that copy. So the tests, the evals and CI of this repository use the
top-level directories of the checkout. Either way a variable picks a different
file outright; it never layers a second file over the default.
"""

from __future__ import annotations

from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent
_BUNDLED_DIR = _PACKAGE_DIR / "_bundled"
_REPO_ROOT = _PACKAGE_DIR.parents[1]


def _default_dir(name: str) -> Path:
    bundled = _BUNDLED_DIR / name
    return bundled if bundled.is_dir() else _REPO_ROOT / name


def _default_config_path(filename: str) -> Path:
    bundled = _BUNDLED_DIR / "config" / filename
    return bundled if bundled.is_file() else _REPO_ROOT / "config" / filename


DEFAULT_PROMPTS_DIR = _default_dir("prompts")
DEFAULT_DOMAINS_DIR = _default_dir("domains")
DEFAULT_FRAMEWORKS_DIR = _default_dir("frameworks")
DEFAULT_DIAGRAM_READER_DIR = _default_dir("diagram_reader")
DEFAULT_IMAGE_DECODER_DIR = _default_dir("image_decoder")
DEFAULT_RULE_ENGINE_DIR = _default_dir("rule_engine")
DEFAULT_MODEL_TIERS_PATH = _default_config_path("model_tiers.toml")
DEFAULT_SAMPLING_PATH = _default_config_path("sampling.toml")
DEFAULT_RESILIENCE_PATH = _default_config_path("resilience.toml")
DEFAULT_BLESSED_FINGERPRINTS_PATH = _default_config_path("blessed-fingerprints.toml")
DEFAULT_FRAMEWORKS_PATH = _default_config_path("frameworks.toml")
