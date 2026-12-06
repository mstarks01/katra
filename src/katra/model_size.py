"""The size limit of one System Model.

A leaf module: the validity gate (:mod:`katra.validation`) and the confirm
of a reading (:mod:`katra.readings`) both read the limit, and a reading
imports no module that imports :mod:`katra.sources`.
"""

from __future__ import annotations

# The most elements a System Model may hold, flows and trust boundaries
# included. The gate refuses a larger model before any lane runs. This limit
# guards the cost of a job; it is not a quality threshold. Each lane agent
# reads the whole model, and the critic reads every draft in one pass, so the
# work of a job grows with the count of elements. The gate counts elements and
# not tokens, because a person can act on the count: split the system.
#
# Nobody measured where quality falls with the size of a model. The golden
# corpus holds 8 to 20 elements by design. So this number is a guard, and no
# run calibrated it.
MAX_ELEMENTS = 150
