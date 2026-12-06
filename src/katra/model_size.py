"""The size limit of one System Model.

A leaf module: the validity gate (:mod:`katra.validation`) and the confirm
of a reading (:mod:`katra.readings`) both read the limit, and a reading
imports no module that imports :mod:`katra.sources`.
"""

from __future__ import annotations

# Admission cap on model size. Deliberately loose: it is a
# blast-radius guard, not a quality threshold. Every artifact downstream
# scales with element count — every lane agent reads the whole model, and the
# critic reads every draft they produce in one pass — so an unbounded model
# means unbounded spend and a critic dedupeing hundreds of drafts with no
# error anywhere. Rejecting here costs one ``len()`` and happens before any
# category-agent call. Element count rather than a token estimate because it is the
# number a user can act on: "split the system" is advice they can follow.
#
# Where quality actually decays with model size is unmeasured — the golden
# corpus is 8-20 elements by design — so this number is a guard awaiting
# evidence, not a calibrated limit.
MAX_ELEMENTS = 150
