"""The bound on the parts of a JSON body, asked before the parse.

``json.loads`` holds the interpreter for its whole call, on each thread, and
it builds an object for each value. So a body of many small values stops the
event loop for longer than one long string of the same size, and a worker
thread does not help.
"""

from __future__ import annotations

import json
import re
from itertools import islice

__all__ = ["MAX_JSON_PARTS", "TOO_MANY_PARTS", "holds_too_many_parts"]

#: The most parts of one body: its strings, lists, objects and commas. The
#: largest honest body, an edited reading at each of its limits, holds about
#: 25,000. Measured with short values, a body at the bound parses in less than
#: 50 ms.
MAX_JSON_PARTS = 200_000

#: What a refused body holds, for the words of each refusal.
TOO_MANY_PARTS = f"more than {MAX_JSON_PARTS:,} JSON strings, lists, objects and commas"

#: One part. A string takes its text with it, so a comma of a text is no part.
#: The end quote is optional and nothing backtracks, so the read of a string
#: with no end is linear too.
_PART = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[\[{,]', re.DOTALL)


def holds_too_many_parts(data: bytes) -> bool:
    """Whether the JSON body ``data`` holds more than :data:`MAX_JSON_PARTS`
    parts.

    Both HTTP surfaces ask it before they parse a body. A body that is not
    text is not refused here: the parser refuses it before it reads a part.
    """
    if sum(map(data.count, (b'"', b"[", b"{", b","))) <= MAX_JSON_PARTS:
        return False
    try:
        # As ``json.loads`` decodes, so that no encoding hides a part.
        text = data.decode(json.detect_encoding(data), "surrogatepass")
    except UnicodeDecodeError:
        return False
    return any(True for _ in islice(_PART.finditer(text), MAX_JSON_PARTS, None))
