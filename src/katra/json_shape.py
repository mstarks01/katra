"""The bounds on the shape of a JSON body, asked before the body is read.

``json.loads`` holds the interpreter for its whole call, on each thread, and
it builds an object for each value. So a body of many small values stops the
event loop for longer than one long string of the same size, and a worker
thread does not help. A body model works in the same way: it makes one error
for each key and each item that it does not take. So the keys of one object and
of the whole body have a bound. Each list of a body model states its own
``max_length``, which stops the model before it reads the items, and a list
inside the items of another list stops at its first error (``fail_fast``).
"""

from __future__ import annotations

import json
import re
from itertools import islice

__all__ = [
    "MAX_BODY_KEYS",
    "MAX_JSON_PARTS",
    "MAX_OBJECT_KEYS",
    "TOO_MANY_KEYS",
    "TOO_MANY_PARTS",
    "excess",
]

#: The most parts of one body: its strings, lists, objects and commas. The
#: largest honest body, an edited reading at each of its limits, holds about
#: 25,000. Measured with short values, a body at the bound parses in less than
#: 50 ms.
MAX_JSON_PARTS = 200_000

#: The most keys of one object of a body. The largest honest object, the changes
#: of a Settings save, names each setting once.
MAX_OBJECT_KEYS = 200

#: The most keys of all the objects of one body. The largest honest body, one
#: save of a paused job at each of its limits, holds about 5,700.
MAX_BODY_KEYS = 20_000

#: What a refused body holds, for the words of each refusal.
TOO_MANY_PARTS = f"more than {MAX_JSON_PARTS:,} JSON strings, lists, objects and commas"
TOO_MANY_KEYS = (
    f"more than {MAX_OBJECT_KEYS:,} keys in one JSON object, or more than"
    f" {MAX_BODY_KEYS:,} in all"
)

#: One part. A string takes its text with it, so a comma of a text is no part.
#: The end quote is optional and nothing backtracks, so the read of a string
#: with no end is linear too.
_PART = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[\[{,]', re.DOTALL)


def excess(data: bytes) -> str | None:
    """What the JSON body ``data`` holds over a bound of this module, in the
    words of :data:`TOO_MANY_PARTS` or :data:`TOO_MANY_KEYS`, or ``None``.

    Both HTTP surfaces ask it before they read a body, on a worker thread. A
    body that is not JSON is not refused here: the parser refuses it.
    """
    if _holds_too_many_parts(data):
        return TOO_MANY_PARTS
    return TOO_MANY_KEYS if _holds_too_many_keys(data) else None


def _holds_too_many_parts(data: bytes) -> bool:
    if sum(map(data.count, (b'"', b"[", b"{", b","))) <= MAX_JSON_PARTS:
        return False
    try:
        # As ``json.loads`` decodes, so that no encoding hides a part.
        text = data.decode(json.detect_encoding(data), "surrogatepass")
    except UnicodeDecodeError:
        return False
    return any(True for _ in islice(_PART.finditer(text), MAX_JSON_PARTS, None))


class _TooManyKeys(Exception):
    """One object of the body, or the whole body, holds too many keys."""


def _holds_too_many_keys(data: bytes) -> bool:
    # Each key has a colon, in each encoding that the parser reads.
    if data.count(b":") <= MAX_OBJECT_KEYS:
        return False
    total = 0

    def count(pairs: list[tuple[str, object]]) -> None:
        nonlocal total
        total += len(pairs)
        if len(pairs) > MAX_OBJECT_KEYS or total > MAX_BODY_KEYS:
            raise _TooManyKeys

    try:
        # The calls for each object and each number give the event loop its
        # turns, and the parse keeps no object. A number stays text.
        json.loads(data, object_pairs_hook=count, parse_int=len, parse_float=len)
    except _TooManyKeys:
        return True
    except (ValueError, RecursionError):
        return False
    return False
