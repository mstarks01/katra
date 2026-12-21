"""The fixed paths of the checkout that the eval tools read.

A leaf module: a script that runs before the harness loads (for example
``evals/verify_corpus.py``) can import it.
"""

from __future__ import annotations

from pathlib import Path

#: The checkout this harness is part of. Every reader of the tree's identity
#: asks about this directory, so the commit an artifact stops on and the tree
#: its provenance records name one checkout wherever the sweep was launched
#: from. The process working directory is not that fact: a sweep run from
#: another clone would have recorded that clone's HEAD.
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The ``evals`` directory of the checkout.
EVALS_ROOT = REPO_ROOT / "evals"

#: Where the golden corpus sits in a checkout, from the checkout's root. A
#: reader of another tree, such as a pull request's checkout, joins it to that
#: tree's root.
CORPUS_PATH = Path("evals", "corpus")

#: The golden corpus of this checkout: one directory for each case.
CORPUS_DIR = REPO_ROOT / CORPUS_PATH
