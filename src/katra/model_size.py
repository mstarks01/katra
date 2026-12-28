"""The size limits of one System Model and of the text its elements hold.

A leaf module: the System Model (:mod:`katra.system_model`), the validity gate
(:mod:`katra.validation`) and a reading (:mod:`katra.readings`) all read these
limits, and a reading imports no module that imports :mod:`katra.sources`.
:func:`max_length_of` reads the bound that a field of a model class declares, and
:func:`clipped` cuts a text to a limit with a sign.
"""

from __future__ import annotations

from pydantic import BaseModel

# The most elements a System Model may hold, flows and trust boundaries
# included. The gate refuses a larger model before any lane runs. This limit
# guards the cost of a job; it is not a quality threshold. Each lane agent
# reads the whole model, and the critic reads every draft, so the work of a
# job grows with the count of elements. The gate counts elements and
# not tokens, because a person can act on the count: split the system.
#
# Nobody measured where quality falls with the size of a model. The golden
# corpus holds 8 to 20 elements by design. So this number is a guard, and no
# run calibrated it.
MAX_ELEMENTS = 150

#: The longest name of an element or a stub.
NAME_MAX_CHARS = 200

#: The longest ``technology`` or ``protocol`` value. The element fields and
#: :class:`~katra.basis.UnbasedAttribute` read this one bound.
ATTRIBUTE_VALUE_MAX_CHARS = 200

#: The longest ``data_description`` of a data flow.
DATA_DESCRIPTION_MAX_CHARS = 1000


def max_length_of(model_class: type[BaseModel], field: str) -> int | None:
    """The field's ``max_length``, which pydantic keeps in its metadata."""
    metadata = model_class.model_fields[field].metadata
    return next(
        (bound.max_length for bound in metadata if hasattr(bound, "max_length")),
        None,
    )


def clipped(text: str, limit: int) -> str:
    """``text`` in ``limit`` characters or fewer, with an ellipsis where the cut
    drops words. **The one reader of the rule**: each site that cuts a text with
    a sign gives its own limit."""
    return text if len(text) <= limit else f"{text[: limit - 1]}…"
